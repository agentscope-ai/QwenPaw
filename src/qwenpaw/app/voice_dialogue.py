# -*- coding: utf-8 -*-
"""Connect a live voice call to the Console chat it was opened from.

Console owns the transcript, tools, approvals and the run itself. A call can
start a turn or steer the running one, and it only follows the public answers.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Collection, Iterable
from uuid import uuid4

from ..agents.context.scroll.continuation_summary import contains_secret
from ..agents.context.scroll.serialize import strip_headline
from ..agents.middlewares import _MEMORY_SKIP_SOURCES
from ..agents.tools.agent_management import (
    extract_agent_text_content,
    parse_agent_sse_line,
)
from ..config.config import load_agent_config
from ..hooks.request_setup.contextvars_hook import _background_task_id
from ..plugins.voice import VoiceReplies, VoiceState
from ..runtime.message_convert import ModelInput, context_hint
from ..runtime.session_input import InputReceipt, SessionInput
from ..schemas import AgentRequest, Message, TextContent
from ..security.tool_guard.execution_level import ToolExecutionLevel
from ..services.session_thinking import decision_model_configured
from ..utils.io_utils import run_async_to_completion, run_sync_io
from .channels.console.channel import _started_by_agent
from .chats.utils import voice_message_id, voice_scope
from .sessions.registry import RunUnavailableError
from .sessions.delivery import prepare_channel_run

logger = logging.getLogger(__name__)

VOICE_SOURCE = "realtime_voice"
# What the task notifier and the mail monitor call their own requests,
# beside the sources that the memory middleware treats as automation.
_RUNTIME_SOURCES = {"task_notification", "mail_monitor", *_MEMORY_SKIP_SOURCES}
VOICE_METADATA_KEY = "qwenpaw_voice"
_ANSWER_CHARS = 2000


def _spoken(ident: str, row: tuple[str, str, bool] | None) -> Message:
    """A playing utterance reserves its ID and place with empty content."""
    role, text, interrupted = row or ("assistant", "", False)
    metadata: dict = {VOICE_METADATA_KEY: {"interrupted": interrupted}}
    if role == "assistant":
        metadata["display_only"] = True  # no answer of the agent
    return Message(
        id=ident,
        role=role,
        content=[TextContent(text=text)] if row else [],
        metadata=metadata,
    ).completed()


@dataclass(eq=False)
class Speech:
    """One entry of the call's transcript, and one message of the chat.

    As in the transcript of Codex, an entry has one speaker and an ID that it
    keeps from its first word on. It belongs to no other entry: neither the
    order of events nor a segment or a delegation tells what it answers.
    """

    role: str
    text: str = ""
    playing: bool = False
    interrupted: bool = False
    key: str = field(default_factory=lambda: uuid4().hex)
    home: Any = None  # the run whose turn has the row, or _OWN
    saved: Any = ()  # the row as it was stored last
    scope: str = ""

    @property
    def id(self) -> str:
        return voice_message_id(self.scope, self.key)

    @property
    def row(self) -> tuple[str, str, bool] | None:
        """What the chat shows. Until it was heard, that is only a place."""
        text = self.text.strip()
        if self.playing or not text or contains_secret(text):
            return None
        return self.role, text, self.interrupted

    def in_turn(self) -> Message:
        """The row, laid out for the turn of a running agent."""
        message = _spoken(self.id, self.row)
        message.object = "message"
        message.name = self.role
        if self.role == "user":
            # Shown where a correction would be, but the run did not get it.
            message.metadata = {"input_kind": "steer", "display_only": True}
        return message


_OWN = object()  # a completed turn that has nothing but the one row


@dataclass(frozen=True)
class Conversation:
    """The chat, and the context generation, that a call is bound to."""

    agent_id: str
    chat_id: str
    session_id: str
    user_id: str
    generation: int
    expected_approval: str = "inherited"

    @property
    def voice_scope(self) -> str:
        """A cleared, forked or replaced chat must not resume old speech."""
        return voice_scope(self.agent_id, self.chat_id, self.generation)

    @property
    def identity(self) -> dict[str, str]:
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "channel": "console",
        }

    async def current(self, workspace: Any) -> Any:
        """Return the chat unless it was removed, archived or cleared."""
        chat = await workspace.chat_manager.get_chat(self.chat_id)
        if (
            chat is None
            or chat.archived
            or chat.session_id != self.session_id
            or chat.user_id != self.user_id
            or await context_generation(workspace, self.identity)
            != self.generation
        ):
            return None
        return chat

    async def save(
        self,
        workspace: Any,
        row: tuple[str, str, bool] | None,
        key: str,
    ) -> bool:
        """Store speech as an ordinary completed turn.

        A retry with the same ``key`` updates the turn instead of adding one.
        Rows that a run has recorded in its own turn stay there. Nothing is
        stored for a chat that is gone, cleared or being deleted.
        """
        identity = self.identity
        turn = {**identity, "turn_id": f"voice:{key}"}
        message = _spoken(voice_message_id(self.voice_scope, key), row)
        store = workspace.transcript_store

        def write() -> None:
            store.start_turn(**turn)
            store.commit_turn(
                **turn,
                status="completed",
                messages=[(message, 0)] if message.content else [],
            )

        async def persist() -> bool:
            await run_sync_io(write)
            return True

        return await self._guard(workspace, persist)

    async def _guard(self, workspace: Any, persist: Callable) -> bool:
        identity = self.identity
        store = workspace.transcript_store

        async def can_start() -> bool:
            if await run_sync_io(
                store.has_pending_session_deletion,
                **identity,
            ):
                return False
            return await self.current(workspace) is not None

        async def guarded() -> bool:
            # A deletion stops the writers of the session and keeps new ones
            # out. A write that came later would bring the transcript back.
            try:
                with workspace.sessions.session_execution(workspace) as bind:
                    bind(tuple(identity.values()))
                    return await can_start() and await persist()
            except RunUnavailableError:
                return False
            except asyncio.CancelledError:
                # Only a deletion or a shutdown cancels this task of its own.
                return False

        # The writer is this short task, and not the one of the whole call.
        return await run_async_to_completion(guarded())

    def owns_run(self, workspace: Any, run: Any) -> bool:
        """Do not follow delegated work, automation or another workspace."""
        if run is None:
            return False
        work = run.request
        request = work.payload
        return (
            work.owner is workspace
            and work.envelope is not None
            and work.is_console_input
            and request.session_id == self.session_id
            and request.user_id == self.user_id
            and not _made_by_runtime(request, request.request_context or {})
        )

    async def append_context(self, workspace: Any, text: str) -> bool:
        """Add background to the current chat without a second display row."""
        message = context_hint(text)
        identity = self.identity

        async def persist() -> bool:
            run = workspace.sessions.active_run(self.chat_id)
            # Persist to this chat even when a notification or background
            # task owns the turn. Only a user turn receives it live.
            inbox = run.inbox if self.owns_run(workspace, run) else None
            stored = await run_sync_io(
                workspace.transcript_store.append_context,
                **identity,
                generation=self.generation,
                message=message.model_dump(mode="json"),
            )
            if stored and inbox and not inbox.closed:
                inbox.append_history(message)
            return stored

        return await self._guard(workspace, persist)


async def context_generation(workspace: Any, identity: dict) -> int:
    usage = await run_sync_io(
        workspace.transcript_store.read_current_usage,
        **identity,
    )
    return usage[0] if usage else 0


@dataclass(eq=False)
class Row:
    """One line of speech, and the utterances its words came from.

    Equal words can be said twice, so each row is only equal to itself.
    """

    sources: frozenset[str]
    role: str
    text: str
    whole: bool = False  # from the transcript, so nothing can follow
    held_by: str | None = field(default=None, init=False)  # unread input ID


class _Unseen:
    """Speech the chat agent has not received yet.

    It belongs to the conversation it was said in. No other chat, and no
    later context of the same chat, can read or remove it.

    An admitted input holds its rows in place until a run reads it.
    Releasing unread rows restores the original order even when receipts
    arrive out of order.
    """

    def __init__(self) -> None:
        self._log: list[Row] = []
        self._delivered: set[str] = set()  # utterances some input carried

    @property
    def rows(self) -> list[Row]:
        """What waits for the next input, in spoken order."""
        return [row for row in self._log if row.held_by is None]

    def _drop(self, rows: Iterable[Row]) -> None:
        gone = set(rows)
        self._log = [row for row in self._log if row not in gone]

    def note(self, row: Row) -> None:
        """Add provisional speech unless the agent has it, or will."""
        whole = (known.sources for known in self.rows if known.whole)
        if not row.sources <= self._delivered.union(*whole):
            self._log.append(row)

    def record(self, rows: list[Row], waiting: Collection[str]) -> None:
        """Replace provisional speech before the next waiting utterance."""
        rows = [row for row in rows if not row.sources <= self._delivered]
        if not rows:
            return
        # Playback can span a handoff. Its prefix may already be in the
        # agent's context and only its suffix in this transcript.
        taken = self._delivered.union(*(row.sources for row in rows))
        before: list[Row] = []
        after: list[Row] = []
        found = False
        for row in self._log:
            replaced = row.held_by is None and row.sources <= taken
            found |= replaced or not row.sources.isdisjoint(waiting)
            if not replaced:
                (after if found else before).append(row)
        self._log = [*before, *rows, *after]

    def commit(self, rows: list[Row]) -> None:
        """The chat context has these rows, without any input."""
        self._delivered.update(*(row.sources for row in rows))
        self._drop(rows)

    def background(self, own: frozenset[str]) -> list[Row]:
        """Earlier speech that the input will not already carry."""
        carried = self._delivered | own
        return [row for row in self.rows if not row.sources <= carried]

    def admit(self, item: Handoff) -> None:
        """The chat has this input. Hide what it carried, and only that."""
        self._delivered |= item.carried
        for row in self.rows:
            if row.sources <= self._delivered:
                row.held_by = item.id

    def give_back(self, item: Handoff, *, removed: bool) -> None:
        """Restore unread speech in place.

        Deleting a queue item removes just the request shown to the user.
        Earlier speech carried as background is still available.
        """
        back = item.carried
        taken = [row for row in self._log if row.held_by == item.id]
        if removed:
            back -= {item.source}  # stays delivered, so it cannot come back
            self._drop(row for row in taken if item.source in row.sources)
        for row in taken:
            row.held_by = None
        self._delivered -= back

    def settle(self, input_id: str) -> None:
        """Drop what this input still has. It is not coming back."""
        self._log = [row for row in self._log if row.held_by != input_id]


def _made_by_runtime(request: Any, context: dict) -> bool:
    """Whether the runtime made this request, and nobody typed it.

    No single mark tells. These are the ones that their makers set.
    """
    source = str(context.get("source") or "").strip().lower()
    return bool(
        getattr(request, "_trusted_tag", None)
        or source in _RUNTIME_SOURCES
        or _background_task_id(context)
        or _started_by_agent(request),
    )


@dataclass(eq=False)
class Handoff:
    """One delegation. The user utterance is final, its chat position may change."""

    speech: Speech  # the last user utterance, the only part the chat shows
    reply: str  # the provider's delegation ID
    event: str  # unique even when a provider reuses a reply ID
    delta: str = ""
    sources: frozenset[str] = frozenset()
    source: str = ""  # which of them is ``speech``
    id: str = field(default_factory=lambda: f"voice-{uuid4().hex}")
    earlier: list[Row] = field(default_factory=list)
    input: str = ""  # the matched user utterance, if there is one
    model_text: str = field(init=False)

    @property
    def text(self) -> str:
        return self.speech.text.strip()

    @property
    def carried(self) -> frozenset[str]:
        """The utterances that the agent gets with this input."""
        return self.sources.union(*(row.sources for row in self.earlier))


def _public_text(event: dict) -> str | None:
    """Message text without internal headers. None if it has a credential."""
    text = extract_agent_text_content({"output": [event]})
    text = (strip_headline(text) or "").strip()
    return None if contains_secret(text) else text


def _shortened(text: str) -> str:
    if len(text) > _ANSWER_CHARS:
        half = _ANSWER_CHARS // 2
        text = f"{text[:half]}\n…\n{text[-half:]}"
    return text


class ChatTurn:
    """Read the public, live tail of a Console run, never its replay."""

    def __init__(
        self,
        run: Any,
        on_answer: Callable[[str, str, str], None],
        replies: VoiceReplies,
        wake: Callable[[], None] = lambda: None,
        unapplied: dict[str, Handoff] | None = None,
    ):
        self._typed: set[str] = set()  # follow-ups accepted during the call
        self.replies = replies
        self.latest: Handoff | None = None
        self.live = False  # the run has sent something
        # Admitted requests that no run has read. The call shares them among
        # its runs, as one can also be read by a later run.
        self.unapplied = {} if unapplied is None else unapplied
        self.status: str | None = None
        # Public messages being written, and their phase or "".
        self._open: dict[str, str] = {}
        self.run = run
        self._on_answer = on_answer
        self._wake = wake  # there is something for ``poll`` or to forward
        self.ended = asyncio.Event()
        self._stop = run.events.observe(self._line)

    @property
    def done(self) -> bool:
        return self.ended.is_set()

    def join(self, item: Handoff) -> None:
        """The run read this request, or started with it.

        Never call it for one that was only accepted. If the run ends before
        it reads that, a later run answers the delegation.
        """
        self.replies.settle(item.event)
        self._wake()

    def typed(self, command: str) -> None:
        """Only follow corrections admitted after this call attached."""
        self._typed.add(command)
        self._wake()

    def _line(self, line: str | None) -> None:
        if line is None:
            self._end()
            return
        try:
            event = parse_agent_sse_line(line)
        except ValueError:
            return  # JSON numbers can exceed Python's integer limit.
        if isinstance(event, dict):
            self._observe(event)

    def _end(self) -> None:
        if self.done:
            return
        self.ended.set()
        self._open.clear()
        self.replies.finish()
        self._wake()

    def _observe(self, event: dict) -> None:
        first, self.live = not self.live, True
        if first:
            self._wake()
        if event.get("object") == "response":
            self.status = event.get("status")
            if self.status == "completed":
                self._wake()
            return
        # Content deltas are skipped, as only a complete message can be
        # checked for credentials.
        if event.get("object") != "message":
            return
        metadata = event.get("metadata") or {}
        if event.get("role") == "user":
            command = metadata.get("client_message_id")
            if command in self.unapplied:
                self.join(self.unapplied.pop(command))
            elif command in self._typed:
                self.replies.typed()
            return
        if event.get("role") != "assistant" or event.get("type") != "message":
            return  # tool and system text is not public
        if VOICE_METADATA_KEY in metadata:
            return  # Live must not read out what it said itself
        ident, status = event.get("id") or "", event.get("status")
        # Only an explicit mark counts. QwenPaw itself sets none.
        phase = event.get("phase")
        phase = phase if isinstance(phase, str) else ""
        if status == "in_progress":
            self._open[ident] = phase
            self._wake()
        elif status in ("completed", "cancelled", "failed"):
            begun = self._open.pop(ident, "")
            phase = phase or begun
            # This also keeps a cancelled one from being completed later.
            answered = self.replies.complete(ident)
            if status != "completed":
                return
            text = _public_text(event)
            if text and answered is not None:
                self._on_answer(answered, _shortened(text), phase)
            self._wake()

    def detach(self) -> None:
        """Stop following. The run itself continues in Console."""
        self._stop()
        self._end()


class VoiceDialogue:
    """Submit handoffs to the chat. Never wait for the agent to answer."""

    def __init__(
        self,
        workspace: Any,
        chat: Conversation,
        zh: bool,
        state: VoiceState,
    ):
        self.workspace = workspace
        self.chat = chat
        self.zh = zh
        self.state = state
        self.approval_level: str | None = None
        # Set on new run events, answers or work for poll().
        self.wake = asyncio.Event()
        self.turn: ChatTurn | None = None
        # Runs that started before ``turn`` was finished here.
        self._following: deque[ChatTurn] = deque()
        self._stop_mirror: Callable[[], None] = lambda: None
        self.answers: deque[tuple[str, str, str]] = deque()
        # Submitted requests that no run is known to have read.
        self._offered: dict[str, Handoff] = {}
        self._receipts: dict[str, InputReceipt] = {}
        self._unseen = _Unseen()
        # Transcript entries whose row may still change, in spoken order.
        self.lines: list[Speech] = []
        self.changed = False  # the chat has rows that no one announced yet

    # The transcript in the chat

    def say(self, line: Speech, *, before: Iterable[Speech] = ()) -> None:
        """Place a new entry. A visible message never changes its identity."""
        if line in self.lines:
            return
        line.scope = self.chat.voice_scope
        following = set(before)
        index = len(self.lines)
        # Before playback completes, rows can already have empty places in
        # a turn. Keep the places in order when a late ASR precedes them.
        while index and self.lines[index - 1] in following:
            prior = self.lines[index - 1]
            if prior.saved:
                break
            index -= 1
        self.lines.insert(index, line)
        for pos in range(len(self.lines) - 1, index, -1):
            left, right = self.lines[pos - 1 : pos + 1]
            left.key, right.key = right.key, left.key
            left.home, right.home = right.home, left.home
            left.saved, right.saved = right.saved, left.saved

    def _own_run(self, run: Any) -> bool:
        return self.chat.owns_run(self.workspace, run)

    def _home(self, final: bool) -> Any:
        run = self.workspace.sessions.active_run(self.chat.chat_id)
        if not self._own_run(run) or run.inbox is None:
            return _OWN
        recorder = run.inbox.recorder
        if recorder is None:
            return _OWN if final else None
        return run if recorder.ready else _OWN

    async def store(self, final: bool = False) -> None:
        """Write every entry that has changed since it was written last."""
        for line in list(self.lines):
            home = line.home
            if home is None:
                if not line.playing and line.row is None:
                    self.lines.remove(line)  # nothing to show
                    continue
                home = self._home(final)
                if home is None:
                    return  # rows after it have to wait as well
            try:
                await run_async_to_completion(self._write(line, home, final))
            except Exception as exc:  # pylint: disable=broad-except
                logger.warning("Voice record failed (%s)", type(exc).__name__)
                if line.home is None:
                    return

    async def _write(self, line: Speech, home: Any, final: bool) -> None:
        row = line.row
        if line.home is None or row != line.saved:
            if await self.chat.current(self.workspace) is None:
                home = _OWN  # the chat was cleared, so nothing is stored
            elif home is not _OWN:
                try:
                    message = line.in_turn()
                    recorder = home.inbox.recorder
                    await recorder.record_row(message)
                    if message.content and not home.events.closed:
                        home.events.publish(
                            f"data: {message.model_dump_json()}\n\n"
                        )
                    shown = True
                except Exception:
                    # An existing row cannot move to a different turn.
                    if not final or line.saved:
                        raise
                    shown = False
                if not shown:
                    home = _OWN  # the run ended in the meantime
            if home is _OWN:
                await self.chat.save(self.workspace, row, line.key)
            line.home, line.saved = home, row
            self.changed |= row is not None
        # More may have been said, or heard, during the write.
        if not line.playing and line.row == row and line in self.lines:
            self.lines.remove(line)

    async def flush_history(self, *, tail: bool = False) -> None:
        """Commit completed speech once, preserving any still-open utterance."""
        unseen = self._unseen
        rows = [r for r in unseen.rows if tail or r.whole]
        if not rows:
            return
        delta = "\n".join(
            f"{r.role}: {' '.join(r.text.splitlines())}" for r in rows
        )
        text = self.state.transcript.render(delta, "", tail=tail)
        if await self.chat.append_context(self.workspace, text):
            unseen.commit(rows)

    # Speech that no input has carried yet

    def note(self, sources: Iterable[str], role: str, text: str) -> None:
        """Remember speech checked by the call until the next input."""
        if text:
            self._unseen.note(Row(frozenset(sources), role, text))

    def record(self, rows: list[Row], waiting: Collection[str]) -> None:
        """Remember a completed part of the transcript as it was said.

        It takes the place of what ``note`` has of the same speech, and goes
        before that of the utterances still ``waiting`` in the transcript.
        """
        self._unseen.record(rows, waiting)

    def recorded(self, sources: Collection[str]) -> list[Row]:
        """The rows of these utterances that the agent still has to get."""
        rows = self._unseen.rows
        return [row for row in rows if row.sources.issubset(sources)]

    def history(self) -> list[dict[str, str]]:
        """Pending speech from this call, in spoken order."""
        return [
            {"role": row.role, "content": row.text}
            for row in self._unseen.rows
        ]

    def _freeze(self, item: Handoff) -> None:
        """Fix the background once. Waiting or retrying never changes it."""
        item.earlier = self._unseen.background(item.sources)
        item.model_text = self.state.transcript.handoff(
            item.delta,
            item.input,
            [(r.role, r.text) for r in item.earlier],
        )

    async def mirror_typed(self) -> None:
        """Subscribe without a gap between the current and future runs."""
        self._stop_mirror()
        sessions = self.workspace.sessions
        self._stop_mirror = sessions.observe_inputs(
            self.chat.chat_id, self._observe_input
        )
        run = sessions.active_run(self.chat.chat_id)
        if self._own_run(run) and self.turn is None:
            self.turn = self._follow(run)

    def _observe_input(self, run: Any, work: Any) -> None:
        if not self._own_run(run) or work.envelope is None:
            return
        command = work.envelope.input_id
        item = self._offered.get(command)
        started = run.request is work
        if started:
            self._offered.pop(command, None)
            turn = self._follow(run, typed=item is None)
            if self.turn is None:
                self.turn = turn
            else:
                self._following.append(turn)
        else:
            turn = self._following[-1] if self._following else self.turn
            if turn is None or turn.run is not run:
                return
            # Only an admitted correction on the call's own run can
            # interrupt sampling. Ordinary transcripts never come here.
            if run.inbox is not None:
                run.inbox.request_preemption(command)
        if item is not None:
            turn.latest = item
            if started:
                turn.join(item)
        elif not started:
            turn.typed(command)

    def _answer(self, reply: str, text: str, phase: str) -> None:
        self.answers.append((reply, text, phase))

    def _follow(self, run: Any, typed: bool = False) -> ChatTurn:
        if typed:
            self.wake.set()
        return ChatTurn(
            run,
            self._answer,
            self.state.replies(typed),
            self.wake.set,
            self._offered,
        )

    # Inputs

    async def submit(self, item: Handoff) -> str | None:
        """Use Console admission for starts, steering and queued follow-ups."""
        notice = await self.poll()
        self._freeze(item)
        if not item.speech.saved:  # it can have a place, but no row yet
            self.say(item.speech)
            await self.store(final=True)
        self._offered[item.id] = item
        try:
            receipt = await self._start(item)
        except BaseException:
            self._offered.pop(item.id, None)
            raise
        if receipt.disposition == "rejected":
            self._offered.pop(item.id, None)
            raise RunUnavailableError(receipt.reason or "not admitted")
        # If no write succeeded, the run's recorder owns the input.
        if item.speech in self.lines:
            self.lines.remove(item.speech)
        self._unseen.admit(item)
        self._receipts[item.id] = receipt
        return notice

    async def _start(self, item: Handoff) -> InputReceipt:
        ws, chat_id = self.workspace, self.chat.chat_id
        channel = await ws.channel_manager.get_channel("console")
        context = {
            "source": VOICE_SOURCE,
            "expected_session_backend": "qwenpaw",
            "expected_approval": self.chat.expected_approval,
        }
        if self.approval_level:
            context["approval_level"] = await self._checked_level(
                context["expected_session_backend"],
            )
        shown = Message(
            id=item.speech.id,
            role="user",
            content=[TextContent(text=item.text)],
        )
        request = AgentRequest(
            **self.chat.identity,
            input=[
                ModelInput.prepare(
                    shown, item.model_text, bool(item.speech.saved)
                )
            ],
            request_context=context,
        )
        envelope = SessionInput.from_request(chat_id, request)
        envelope.input_id = item.id
        # This chat can use QwenPaw even if the agent default is external.
        work = prepare_channel_run(
            ws, channel, envelope, request, steering=True
        )
        authorize = work.reauthorize
        chat = self.chat

        async def current():
            # Console checks the pinned selection last, at registration.
            return await chat.current(ws) is not None and await authorize()

        async def check():
            if not await current():
                return "authorization_changed"
            # Classify the owner after all async checks, at admission.
            active = ws.sessions.active_run(chat_id)
            if active and not self._own_run(active):
                envelope.intent = "follow_up"
            return None

        work.reauthorize = current
        receipt, _ = await ws.sessions.admit(
            work,
            resolve_chat=ws.chat_manager.get_chat,
            authorize=check,
            preempt_notification=True,
        )
        return receipt

    async def _checked_level(self, harness: str) -> str | None:
        """As in Console, a missing decision model must not run unreviewed."""
        if self.approval_level == ToolExecutionLevel.JEV.name:
            config = await run_sync_io(
                load_agent_config,
                self.workspace.agent_id,
            )
            if not await run_sync_io(
                decision_model_configured,
                config,
                harness,
            ):
                return ToolExecutionLevel.STRICT.name
        return self.approval_level

    async def poll(self) -> str | None:
        """Settle admissions using the same receipts as Console."""
        notice = None
        while self.turn and self.turn.done:
            turn = self.turn
            self.turn = self._following.popleft() if self._following else None
            turn.detach()
            for key, receipt in self._receipts.items():
                # It was read, but the run ended before it could show that.
                if self._read_by(turn, receipt) and key in self._offered:
                    turn.join(self._offered.pop(key))
            if turn.latest and turn.status != "completed":
                notice = self._missed()
        notice = self._settle_receipts() or notice
        await self.store()
        return notice

    def _settle_receipts(self) -> str | None:
        """Finish the inputs that no longer wait, and restore lost speech."""
        notice = None
        for key, receipt in list(self._receipts.items()):
            if receipt.awaiting_execution or receipt.status == "paused":
                continue
            if key in self._offered and any(
                self._read_by(turn, receipt)
                for turn in (self.turn, *self._following)
            ):
                continue  # the event that shows it is still on its way
            item = self._offered.pop(key, None)
            if item is not None:
                self.state.settle(item.event)
                if receipt.status not in ("applied", "completed"):
                    removed = receipt.status in ("deleted", "withdrawn")
                    self._unseen.give_back(item, removed=removed)
                    if not removed:
                        notice = self._missed()
            self._receipts.pop(key, None)
            self._unseen.settle(key)
        return notice

    @staticmethod
    def _read_by(turn: ChatTurn | None, receipt: InputReceipt) -> bool:
        return (
            turn is not None
            and receipt.status == "applied"
            and receipt.run_id == turn.run.run_id
        )

    def _missed(self) -> str:
        return (
            "没有确认刚才的补充已生效，请在聊天中核对。"
            if self.zh
            else "I couldn't verify the change. Please check the chat."
        )

    async def close(self) -> None:
        """Let go of the run and store what is left of the transcript."""
        self._stop_mirror()
        turn, self.turn = self.turn, None
        while self._following:
            self._following.popleft().detach()
        if turn:
            turn.detach()
        # There is no next poll to retry a late caption after hangup.
        await self.store()
        if self.lines:
            await self.store(final=True)
        # A request can be withdrawn until the last caption is written. The
        # speech it carried then has to go into the chat with the rest.
        self._settle_receipts()
        await self.flush_history(tail=True)
