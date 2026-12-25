# -*- coding: utf-8 -*-
"""Translate one isolated worker's ordered events to a Console call."""

from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any, Awaitable, Callable, Iterable

from ..agents.context.scroll.continuation_summary import (
    ContinuationSummary,
    contains_secret,
)
from ..constant import QWENPAW_USER_CONTENT_KEY
from ..plugins.voice import VoiceState, VoiceUpdate, tell
from ..security.tool_guard.execution_level import ToolExecutionLevel
from ..utils.io_utils import run_async_to_completion
from .approvals import get_approval_service
from .chats.utils import clean_display_text, is_synthetic_user
from .task_tracker import RunUnavailableError
from .voice_dialogue import (
    Handoff,
    Row,
    Speech,
    VoiceDialogue,
    splits_secret,
)

logger = logging.getLogger(__name__)

MAX_REQUEST_CHARS = 2000
OMITTED = "[omitted]"
FINISH_SECONDS = 1  # that hanging up waits for the worker's last words


def history_text(
    snapshot: dict | None,
    unseen: Iterable[dict[str, str]] = (),
) -> list[dict[str, str]]:
    """Return recent dialogue without tool calls or file attachments.

    ``unseen`` is the speech after it that the chat context does not have.
    One limit holds for all of it and the summary: 20 entries, and 8000
    characters. The newest entries are kept.
    """
    agent = (snapshot or {}).get("agent") or {}
    scroll = agent.get("scroll") or {}
    context = (agent.get("state") or {}).get("context") or []
    synthetic = scroll.get("synthetic_ids") or ()
    budget = 8000
    prefix = []
    summary = scroll.get("continuation_summary")
    if summary and not scroll.get("summary_update_failed"):
        parsed = ContinuationSummary.from_dict(summary)
        if parsed:
            text = parsed.render()[:1600]
            prefix.append({"role": "assistant", "content": text})
            budget -= len(text)
    result: list[dict[str, str]] = []
    messages = [
        msg
        for group in context
        for msg in (group if isinstance(group, list) else [group])
        if isinstance(msg, dict) and msg.get("role") in ("assistant", "user")
        # Injected context and Scroll's eviction index are not dialogue.
        and msg.get("name") not in ("memory", "system")
        and msg.get("id") not in synthetic
        # Nor is what the runtime wrote in the user's place.
        and not is_synthetic_user(
            msg["role"],
            msg.get("name"),
            msg.get("metadata"),
        )
    ]
    for msg in reversed([*messages, *unseen]):
        if not budget or len(prefix) + len(result) == 20:
            break
        # What the model read for a voice handoff is not what the chat shows.
        original = (msg.get("metadata") or {}).get(QWENPAW_USER_CONTENT_KEY)
        content = original or msg.get("content")
        # As the chat shows it, without a headline or the body of a skill.
        # A skill is appended to the first text block, so each is cleaned.
        if isinstance(content, str):
            content = clean_display_text(content, msg["role"])
        elif isinstance(content, list):
            content = "\n".join(
                clean_display_text(block["text"], msg["role"])
                for block in content
                if isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            )
        if not isinstance(content, str) or not content.strip():
            continue
        if contains_secret(content):
            continue
        text = content.strip()[: min(budget, 1600)]
        result.append({"role": msg["role"], "content": text})
        budget -= len(text)
    return prefix + result[::-1]


def _unsafe(text: str) -> bool:
    commands = (line.lstrip()[:1] == "/" for line in text.splitlines())
    return any(commands) or contains_secret(text)


def _fit(lines: list[str], request: int) -> str | None:
    """Leave out whole utterances, oldest first, but not the request.

    The limit is on the result, with its speaker labels and marks. None
    means that the request does not fit even alone.
    """
    others = [i for i in range(len(lines)) if i != request]
    while True:
        kept = [
            line
            for i, line in enumerate(lines)
            if line != OMITTED or i == 0 or lines[i - 1] != OMITTED
        ]
        text = "\n".join(kept)
        if len(text) <= MAX_REQUEST_CHARS:
            return text
        if not others:
            return None
        lines[others.pop(0)] = OMITTED


def _turns(entries: list) -> list[str]:
    """The user utterances that these entries consist of."""
    users = (entry for entry in entries if entry["role"] == "user")
    return [turn for entry in users for turn in entry["sources"]]


def _checked(entries: list, inputs: dict[str, str]) -> list[Row] | None:
    """Check entries against what the call received, and make them safe."""
    rows = []
    for entry in entries:
        role, text, ids = entry["role"], entry["text"], entry["sources"]
        unsafe = _unsafe(text)
        if role == "user":
            if not ids or text != "".join(inputs[turn] for turn in ids):
                return None
            unsafe = unsafe or any(_unsafe(inputs[turn]) for turn in ids)
        elif role != "assistant":
            return None
        # A line break in the text must not look like another speaker.
        line = " ".join(text.splitlines())
        line = OMITTED if unsafe else line
        rows.append(Row(frozenset(ids), role, line, whole=True))
    return rows


def _request(
    entries: list,
    inputs: dict[str, str],
    reply: str,
    source: Any,
    recorded: set[str],
    start: list[Row],
) -> Handoff | None:
    """Check a transcript against what the call received, and render it.

    Its beginning may be ``recorded`` already, and ``start`` is what the
    agent still has to get of that. It then has every new user utterance, or
    repeats the latest recorded one if the user has said nothing since.
    """
    rows, heard = _checked(entries, inputs), _turns(entries)
    fresh = [turn for turn in inputs if turn not in recorded]
    if rows is None or not heard or heard[-1] != next(reversed(inputs)):
        return None
    if fresh and heard != fresh:
        return None
    last = max(i for i, row in enumerate(rows) if row.role == "user")
    # Being recorded in parts must not hide what several of them make up,
    # also if a typed message has taken some of them.
    said = [(row.role, row.text) for row in rows]
    before = [
        ("user", OMITTED if _unsafe(text) else text)
        for turn, text in inputs.items()
        if turn in recorded
    ]
    if (
        rows[last].text == OMITTED
        or splits_secret([*before, *said])
        or splits_secret([*((row.role, row.text) for row in start), *said])
    ):
        return None
    lines = [f"{row.role}: {row.text}" for row in rows]
    if recorded and fresh:
        lines[0] = f"{OMITTED}\n{lines[0]}"
    elif recorded:
        lines[last] += f"\n{OMITTED}"  # what was recorded after it
    delta = _fit(lines, last)
    if delta is None:
        return None
    # The agent gets what was left out for its length as background.
    overflow: list[Row] = []
    carried: set[str] = set()
    for row, line in zip(rows, lines):
        new = not row.sources <= recorded
        if line == OMITTED:
            if new:
                overflow.append(row)
        elif new or row.role == "user":
            # A repeated utterance is whole here. What Live said may not be.
            carried |= row.sources
    if overflow and not fresh:
        # Keep these after what was recorded since the repeated request.
        overflow = [*start, *overflow]
    matched = entries[last]["sources"] == [source]
    return Handoff(
        inputs[heard[-1]].strip(),
        reply,
        delta,
        frozenset(carried),
        # Empty means that the delta is the input.
        input=rows[last].text.strip() if matched else "",
        overflow=overflow,
    )


class VoiceCall:
    """One browser connection, one worker and the chat they talk about."""

    def __init__(
        self,
        socket: Any,
        worker: Any,
        dialogue: VoiceDialogue,
        validate: Callable[[], Awaitable[Any]],
        state: VoiceState,
    ):
        self.socket = socket
        self.worker = worker
        self.dialogue = dialogue
        self.validate = validate
        self.order = asyncio.Lock()
        self.state = state  # of the plugin, for this call only
        self._lines: dict[str, Speech] = {}  # what Live said, by its line IDs
        self._sent: set[str] = set()  # playing segments with audio sent
        # User speech received since the last handoff or mute, and its entry
        # in the chat. A handoff must account for all of it.
        self._inputs: dict[str, str] = {}
        self._said: dict[str, Speech] = {}
        # Utterances of these, and of Live, that the dialogue got before the
        # handoff that they belong to.
        self._recorded: set[str] = set()
        # Typed text, which a mute does not end, and the entries of it that
        # the browser has no receipt for yet.
        self._typed: set[str] = set()
        self._unconfirmed: list[Speech] = []
        self._generation = 0  # mutes so far, counted by the worker as well
        self._heard_turns: set[str] = set()
        self._handoffs: set[str] = set()
        self._closed = False
        self._ending = False  # see begin_ending
        self._announced: set[str] = set()
        self.accepts_text = False  # the worker says so once it is open
        self.finishes = False  # and so that it has voice.finish

    def admits(self, text: Any) -> bool:
        """Whether typed text may go to Live. Otherwise the chat takes it."""
        return (
            self.accepts_text
            and isinstance(text, str)
            and bool(text.strip())
            and len(f"user: {text}") <= MAX_REQUEST_CHARS
            and not _unsafe(text)
        )

    async def send(self, kind: str, **fields: Any) -> None:
        await self.socket.send_json({"type": kind, **fields})

    def _text(self, zh: str, en: str) -> str:
        return zh if self.dialogue.zh else en

    async def _feedback(self, reply: str, kind: str, **fields: str) -> None:
        """Report on a delegation. The chat keeps it if this fails."""
        await self._report("feedback", reply=reply, kind=kind, **fields)

    async def _report(self, method: str, **params: Any) -> None:
        try:
            await self.worker.call(f"voice.{method}", params, timeout=3)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(
                "Voice %s failed (%s)",
                method,
                type(exc).__name__,
            )

    # Worker events

    async def event(self, data: dict, _request: Any = None) -> dict:
        kind = data["type"]
        if kind in ("delegation", "delegation.dropped"):
            self._delegation(kind, data)  # must not wait for a submission
            return {}
        # One that came after the hang-up starts no work. One that was
        # waiting here before it is still what the user asked for.
        late = self._ending
        async with self.order:
            if self._closed or late and kind == "handoff":
                return {}
            if kind == "input.final":
                await self._heard(data)
            elif kind == "handoff":
                await self._handoff(data)
            elif kind == "transcript":
                self._record(data)
            elif kind.startswith("output."):
                await self._output(kind, data)
            elif kind in ("notice", "error"):
                await self.send(kind, message=data["message"])
        return {}

    async def _heard(self, data: dict) -> None:
        turn, text = data["turn"], data["text"]
        if turn in self._heard_turns:
            return
        self._heard_turns.add(turn)
        line = Speech("user", text)
        self.dialogue.say(line)
        self.dialogue.note([turn], "user", text)
        typed = data.get("typed") is True
        if typed or data.get("generation") == self._generation:
            self._inputs[turn] = text
            self._said[turn] = line
        # Otherwise said before the mute: a record, never a request.
        if typed:
            self._typed.add(turn)
            self._unconfirmed.append(line)
        else:
            await self.send("input.final", text=text)
        await self._store()

    async def _store(self) -> None:
        """Show new transcript in the chat, whatever plays or runs."""
        await self.dialogue.store()
        await self._announce_changes()

    async def _announce_changes(self) -> None:
        if self.dialogue.changed:
            self.dialogue.changed = False
            await self.send("history.changed")
        # This receipt lets the composer clear the text, so the chat must have
        # it first. Until then, every refresh looks again.
        for line in list(self._unconfirmed):
            if await self.dialogue.has(line):
                self._unconfirmed.remove(line)
                await self.send("input.final", text=line.text, typed=True)

    async def _output(self, kind: str, data: dict) -> None:
        ident = data["id"]
        fields: dict[str, str] = {}
        if self._ending and kind in ("output.start", "output.audio"):
            return  # nobody listens any more, so none of it was played
        if kind == "output.audio":
            # Segments never overlap: bytes belong to the last output.start.
            if ident in self.state.playing:
                pcm = base64.b64decode(data["pcm"])
                await self.socket.send_bytes(pcm)
                if pcm:
                    self._sent.add(ident)
            return
        if kind == "output.start":
            update = self.state.start(ident)
        elif kind == "output.transcript":
            fields["text"] = data["text"]
            update = self.state.caption(
                ident,
                data["text"],
                data["sources"],
                data["parts"],
            )
        elif kind == "output.end":
            update = self.state.end(ident, data["interrupted"])
        elif kind == "output.stop":
            # In order with the audio, so that it cannot stop a later clip.
            # The browser reports what was heard, as after any other stop.
            await self.send(kind, id=ident)
            return
        else:
            return
        self._show(update)
        if update.forward:
            await self.send(kind, id=ident, **fields)

    def _show(self, update: VoiceUpdate) -> None:
        """Apply what the plugin made of an event to the chat's entries."""
        for ident, text, playing, interrupted in update.lines:
            line = self._lines.get(ident)
            if line is None:
                line = self._lines[ident] = Speech("assistant")
            line.text, line.playing = text, playing
            line.interrupted = interrupted
            self.dialogue.say(line)
        for sources, text in update.heard:
            self.dialogue.note(sources, "assistant", text)

    # Handoffs

    def _record(self, data: dict) -> None:
        """Take the beginning of a long transcript. It asks for nothing.

        The agent's next input carries it as background. ``_inputs`` keeps the
        user's words, to check the handoff against all of them.
        """
        if data["generation"] != self._generation:
            return  # a mute overtook it, so none of it is for a handoff
        entries = data["entries"]
        turns = _turns(entries)
        fresh = [turn for turn in self._inputs if turn not in self._recorded]
        rows = None
        if turns == fresh[: len(turns)]:
            rows = _checked(entries, self._inputs)
        if rows is None:
            logger.warning("Voice transcript does not match what was said")
            return
        self.dialogue.record(rows, fresh[len(turns) :])
        known = self._recorded.union(*(row.sources for row in rows))
        left = self.dialogue.recorded(known)
        self._recorded = known & self._inputs.keys()
        self._recorded.update(*(row.sources for row in left))

    def _delegation(self, kind: str, data: dict) -> None:
        """Pass on which delegation is active. This authorizes nothing."""
        event, reply = data.get("event_id"), data.get("reply")
        if self._closed or not event:
            return
        if kind == "delegation.dropped":
            tell(self.state, "settle", event)
        elif self._ending:
            return  # its request starts no work either
        # The worker can be ahead by a mute that is still waiting here. Only
        # one that it had not seen makes the event old, except typed text.
        elif reply and (
            data.get("generation", -1) >= self._generation
            or data.get("typed") is True
        ):
            tell(self.state, "handoff", event, reply)

    async def _handoff(self, data: dict) -> None:
        event, reply = data.get("event_id"), data.get("reply")
        if not (event and reply and "entries" in data and "missing" in data):
            # Not an event of this protocol, so it moves no boundary either.
            logger.warning("Voice handoff without its fields ignored")
            return
        if event in self._handoffs:
            return
        self._handoffs.add(event)
        entries = data["entries"]
        if data.get("generation") != self._generation:
            # A mute overtook it. Only what was typed is still a request.
            entries = [
                entry
                for entry in entries
                if entry["role"] == "user"
                and self._typed.issuperset(entry["sources"])
            ]
            if not entries:
                logger.info("Voice handoff from before the mute ignored")
                tell(self.state, "settle", event)
                return
        # The boundary moves here, whatever becomes of this handoff.
        inputs, self._inputs = self._inputs, {}
        said, self._said = self._said, {}
        recorded, self._recorded = self._recorded, set()
        item = None
        try:
            if not data["missing"]:
                item = _request(
                    entries,
                    inputs,
                    reply,
                    data.get("input_source"),
                    recorded,
                    self.dialogue.recorded(recorded),
                )
            if item:
                await self.validate()
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice handoff invalid (%s)", type(exc).__name__)
            item = None
        if item is None:
            tell(self.state, "settle", event)
            await self._refuse(reply)
            return
        item.event, item.origin = event, data.get("origin")
        # The chat has every utterance as an entry of its own. The last one
        # is the request, and turns into the input instead of repeating it.
        item.speech = said[next(reversed(inputs))]
        try:
            # Cancelling the call must not leave a submitted request behind
            # as speech that still has to be stored.
            notice = await run_async_to_completion(self.dialogue.submit(item))
        except RunUnavailableError:
            # The chat was cleared, archived or removed since the grant was
            # checked. No run took the request, and that much is known.
            tell(self.state, "settle", event)
            await self._refuse(reply)
            return
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice request unknown (%s)", type(exc).__name__)
            tell(self.state, "settle", event)
            await self._feedback(
                reply,
                "question",
                text=self._text(
                    "无法确认这个要求是否已提交。不要说已经开始，也不要重复提交，" "请用户查看聊天。",
                    "It is unknown whether this request was submitted. Do not "
                    "say that it started and do not submit it again. Ask the "
                    "user to check the chat.",
                ),
            )
            return
        if notice:
            await self.send("notice", message=notice)
        self.dialogue.changed = True
        await self._announce_changes()

    async def _refuse(self, reply: str) -> None:
        """Tell Live, not the user, that nothing was submitted."""
        await self._feedback(
            reply,
            "question",
            text=self._text(
                "这次没有提交新的工作，之前的要求不受影响。不要说已经开始。"
                "确有必要时，只问清缺少的内容。命令、凭据或过长的要求请用户在聊天中输入。",
                "Nothing new was submitted. Earlier requests are not affected."
                " Do not say that work has started. Only if necessary, ask "
                "for what is missing. Commands, credentials and very long "
                "requests have to be typed in the chat.",
            ),
        )

    # Browser messages

    async def control(self, msg: dict) -> None:
        async with self.order:
            kind = msg["type"]
            if kind == "session.settings":
                # Browser only. Neither a provider event nor a spoken "yes"
                # can change the policy or resolve a pending approval.
                level = str(msg["approval_level"]).lower()
                self.dialogue.approval_level = ToolExecutionLevel(level).name
            elif kind == "output.done":
                self._sent.discard(msg["id"])
                self._show(self.state.finish(msg["id"], msg["played"]))
                if self.dialogue.wants_events:
                    await self._report("played", id=msg["id"])
                await self._store()
            elif kind == "interrupt":
                await self.worker.call("voice.interrupt", {}, timeout=2)
            elif kind == "input.discard":
                # The worker drops its transcript at this boundary too.
                self._generation += 1
                self._recorded &= self._typed
                for turn in self._inputs.keys() - self._typed:
                    del self._inputs[turn], self._said[turn]

    async def refresh(self) -> None:
        """Forward what the chat produced since the last time."""
        async with self.order:
            following = self.dialogue.turn
            if following and following.waiting:
                await self.validate()  # before a queued request goes out
            notice = await self.dialogue.poll()
            if notice:
                await self.send("notice", message=notice)
            if following and self.dialogue.turn is not following:
                self.dialogue.changed = True
            await self._announce_changes()
            while self.dialogue.steered:
                reply = self.dialogue.steered.popleft()
                await self._feedback(reply, "steered")
            while self.dialogue.run_events:
                event = self.dialogue.run_events.popleft()
                await self._report("run", **event)
            while self.dialogue.answers:
                reply, text, first, *phase = self.dialogue.answers.popleft()
                fields = {"text": text}
                if phase:  # the plugin decides what it means
                    fields["phase"] = phase[0]
                if not reply:  # typed, so no delegation may take it
                    await self._feedback("", "standalone", **fields)
                    continue
                await self._feedback(reply, "result", first=first, **fields)
            await self._announce_approvals()

    async def _announce_approvals(self) -> None:
        """Say that a tool is waiting, without its name or arguments."""
        turn, chat = self.dialogue.turn, self.dialogue.chat
        if turn is None or turn.latest is None:
            self._announced.clear()
            return
        pending = {
            item.request_id
            for item in (
                await get_approval_service().get_pending_by_root_session(
                    chat.session_id,
                )
            )
            if item.owner_agent_id == chat.agent_id
        }
        self._announced &= pending
        if pending <= self._announced or self.state.playing:
            return
        self._announced = pending
        text = self._text(
            "工具正在等待审批，请在应用内核对。",
            "A tool needs approval. Please review the request in the app.",
        )
        await self.send("notice", message=text)
        await self._feedback(
            turn.latest.reply,
            "approval",
            text=text,
            first=turn.replies.first,
        )

    def begin_ending(self) -> None:
        """The browser stopped or left, or the call failed.

        From here on no request starts work and no speech counts as played.
        What was said before is still recorded. Call it before anything
        that waits, as the worker's events go on until ``close`` is done.
        """
        self._ending = True
        self.socket = _Closed()

    async def _finish(self) -> None:
        """Take what the worker still has of what was said, if it can tell.

        Only the chat gets it. The worker's events need the order, so this
        must not hold it.
        """
        try:
            await self.worker.call("voice.finish", {}, timeout=FINISH_SECONDS)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice finish failed (%s)", type(exc).__name__)

    async def close(self) -> None:
        """Store what is left. A running chat turn continues in Console."""
        self.begin_ending()
        if self.finishes:
            await self._finish()
        async with self.order:
            self._closed = True
            try:
                # The state takes what still plays as partly heard. Nothing
                # was heard of a segment whose audio never left for the
                # browser.
                for segment in list(self.state.playing):
                    if segment not in self._sent:
                        self._show(self.state.finish(segment, "none"))
                self._show(self.state.close())
            finally:
                await self.dialogue.close()


class _Closed:
    """The browser may be gone while the last speech is stored."""

    async def send_json(self, _data: Any) -> None:
        return None

    send_bytes = send_json
