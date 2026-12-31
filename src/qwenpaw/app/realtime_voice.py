# -*- coding: utf-8 -*-
"""Translate one isolated worker's ordered events to a Console call."""

from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any, Awaitable, Callable

from ..agents.context.scroll.continuation_summary import contains_secret
from ..plugins.voice import VoiceUpdate
from ..security.tool_guard.execution_level import ToolExecutionLevel
from ..utils.io_utils import run_async_to_completion
from .approvals import get_approval_service
from .sessions.registry import RunUnavailableError
from .voice_dialogue import Handoff, Row, Speech, VoiceDialogue

logger = logging.getLogger(__name__)

OMITTED = "[omitted]"
FINISH_SECONDS = 1  # that hanging up waits for the worker's last words
# That the browser has to take one message. Socket buffers absorb a brief
# stall before this starts. Every event behind the message waits as well, and
# the worker gives up on each of those after 30 seconds.
WRITE_SECONDS = 5


def _unsafe(text: str) -> bool:
    commands = (line.lstrip()[:1] == "/" for line in text.splitlines())
    return any(commands) or contains_secret(text)


def _turns(entries: list) -> list[str]:
    """The user utterances that these entries consist of."""
    users = (entry for entry in entries if entry["role"] == "user")
    return [turn for entry in users for turn in entry["sources"]]


def _checked(entries: list, inputs: dict[str, Speech]) -> list[Row] | None:
    """Check entries against what the call received, and make them safe."""
    rows = []
    for entry in entries:
        role, text, ids = entry["role"], entry["text"], entry["sources"]
        unsafe = _unsafe(text)
        if role == "user":
            if not ids or text != "".join(inputs[turn].text for turn in ids):
                return None
            if len(ids) > 1:
                unsafe = unsafe or any(_unsafe(inputs[i].text) for i in ids)
        elif role != "assistant":
            return None
        # A line break in the text must not look like another speaker.
        line = " ".join(text.splitlines())
        line = OMITTED if unsafe else line
        rows.append(Row(frozenset(ids), role, line, whole=True))
    return rows


class VoiceCall:
    """One browser connection, one worker and the chat they talk about."""

    def __init__(
        self,
        socket: Any,
        worker: Any,
        dialogue: VoiceDialogue,
        validate: Callable[[], Awaitable[Any]],
    ):
        self.socket = socket
        self.worker = worker
        self.dialogue = dialogue
        self.validate = validate
        self.order = asyncio.Lock()
        self.state = dialogue.state
        self._lines: dict[str, Speech] = {}  # what Live said, by its line IDs
        self._sent: set[str] = set()  # playing segments with audio sent
        # User speech received since the last handoff or mute, and its entry
        # in the chat. A handoff must account for all of it.
        self._inputs: dict[str, Speech] = {}
        # Utterances of these, and of Live, that the dialogue got before the
        # handoff that they belong to.
        self._recorded: set[str] = set()
        self._generation = 0  # mutes so far, counted by the worker as well
        self._heard_turns: set[str] = set()
        self._handoffs: set[str] = set()
        self._closed = False
        self._ending = False  # see begin_ending
        self.stalled = asyncio.Event()  # the browser takes no more messages
        self._writes: set[asyncio.Future] = set()
        self._announced: set[str] = set()

    async def send(self, kind: str, **fields: Any) -> None:
        await self._write(self.socket.send_json, {"type": kind, **fields})

    async def _write(
        self,
        send: Callable[[Any], Awaitable],
        data: Any,
    ) -> bool:
        """Send this once, and say whether the browser's socket took it.

        Only the write is ever given up, never what the caller goes on to
        store. The message may still have arrived, so nothing follows it.
        """
        if self._ending:
            return False  # the browser may be gone already
        write = asyncio.ensure_future(send(data))
        # If nobody waits for it any more, nobody needs its error either.
        write.add_done_callback(lambda t: t.cancelled() or t.exception())
        self._writes.add(write)
        try:
            await asyncio.wait({write}, timeout=WRITE_SECONDS)
            if write.cancelled():
                return False  # by begin_ending
            if write.done():
                write.result()
                return True
        finally:
            self._writes.discard(write)
            write.cancel()
        logger.warning("Voice browser takes no more messages")
        self.stalled.set()
        self.begin_ending()
        return False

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
                await self._record(data)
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
        following = self.state.following(data.get("before", ()))
        self.dialogue.say(line, before=(self._lines[i] for i in following))
        if not _unsafe(text):
            self.dialogue.note([turn], "user", text)
        if data.get("generation") == self._generation:
            self._inputs[turn] = line
        # Otherwise said before the mute: a record, never a request.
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

    async def _output(self, kind: str, data: dict) -> None:
        ident = data["id"]
        fields: dict[str, str] = {}
        if self._ending and kind in ("output.start", "output.audio"):
            return  # nobody listens any more, so none of it was played
        if kind == "output.audio":
            # Segments never overlap: bytes belong to the last output.start.
            if ident in self.state.playing:
                pcm = base64.b64decode(data["pcm"])
                if await self._write(self.socket.send_bytes, pcm) and pcm:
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
            if not _unsafe(text):
                self.dialogue.note(sources, "assistant", text)

    # Handoffs

    async def _record(self, data: dict) -> None:
        """Store speech without starting a task. Keep inputs for validation."""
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
        if not data.get("tail"):
            await self.dialogue.flush_history()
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
            self.state.settle(event)
        elif self._ending:
            return  # its request starts no work either
        elif reply and data.get("generation", -1) >= self._generation:
            self.state.handoff(event, reply)

    def _request(self, data: dict) -> Handoff | None:
        """Consume the transcript at this boundary, even on refusal."""
        inputs, self._inputs = self._inputs, {}
        recorded, self._recorded = self._recorded, set()
        if data["missing"]:
            return None

        entries = data["entries"]
        rows, heard = _checked(entries, inputs), _turns(entries)
        if rows is None or not heard or heard[-1] != next(reversed(inputs)):
            return None
        # Every new utterance must be present in order. A provider can
        # repeat the latest recorded one if the user said nothing since.
        fresh = [turn for turn in inputs if turn not in recorded]
        if fresh and heard != fresh:
            return None

        # One final entry can replace several provisional captions. If
        # withheld, its pieces must not return as background on the next turn.
        for row in rows:
            if row.text == OMITTED and len(row.sources) > 1:
                self.dialogue.record([row], ())
        last = max(i for i, row in enumerate(rows) if row.role == "user")
        if rows[last].text == OMITTED:
            return None
        matched = entries[last]["sources"] == [data.get("input_source")]
        # A repeated request stays the input without repeating its delta.
        remaining = [row for row in rows if not row.sources <= recorded]
        return Handoff(
            speech=inputs[heard[-1]],
            reply=data["reply"],
            event=data["event_id"],
            delta="\n".join(f"{r.role}: {r.text}" for r in remaining),
            sources=frozenset().union(*(row.sources for row in rows)),
            source=heard[-1],
            input=rows[last].text.strip() if matched or not fresh else "",
        )

    async def _handoff(self, data: dict) -> None:
        event, reply = data.get("event_id"), data.get("reply")
        if not (event and reply and "entries" in data and "missing" in data):
            # Not an event of this protocol, so it moves no boundary either.
            logger.warning("Voice handoff without its fields ignored")
            return
        if event in self._handoffs:
            return
        self._handoffs.add(event)
        if data.get("generation") != self._generation:
            self.state.settle(event)
            return
        try:
            item = self._request(data)
            if item:
                await self.validate()
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice handoff invalid (%s)", type(exc).__name__)
            item = None
        if item is None:
            self.state.settle(event)
            await self._refuse(reply)
            return
        try:
            # Cancelling the call must not leave a submitted request behind
            # as speech that still has to be stored.
            notice = await run_async_to_completion(self.dialogue.submit(item))
        except RunUnavailableError:
            # The chat was cleared, archived or removed since the grant was
            # checked. No run took the request, and that much is known.
            self.state.settle(event)
            await self._refuse(reply)
            return
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice request unknown (%s)", type(exc).__name__)
            self.state.settle(event)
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
                "确有必要时，只问清缺少的内容。命令或凭据请用户在聊天中输入。",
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
                await self._store()
            elif kind == "interrupt":
                # The worker drops its audio at once. Only telling the
                # provider can fail, which it never confirms either.
                await self._report("interrupt")
            elif kind == "input.discard":
                # The worker drops its transcript at this boundary too.
                self._generation += 1
                self._recorded.clear()
                self._inputs.clear()

    async def refresh(self) -> None:
        """Forward what the chat produced since the last time."""
        async with self.order:
            following = self.dialogue.turn
            notice = await self.dialogue.poll()
            if notice:
                await self.send("notice", message=notice)
            if following and self.dialogue.turn is not following:
                self.dialogue.changed = True
            await self._announce_changes()
            batch_size = len(self.dialogue.answers)
        # Let controls and audio through between replies. New answers wake
        # the next refresh instead of extending this one.
        for _ in range(batch_size):
            async with self.order:
                reply, text, phase = self.dialogue.answers.popleft()
                # Without a reply it was typed: no delegation may take it.
                kind = "result" if reply else "standalone"
                # The plugin decides what a phase means.
                marked = {"phase": phase} if phase else {}
                await self._feedback(reply, kind, text=text, **marked)
        async with self.order:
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
        )

    def begin_ending(self) -> None:
        """The browser stopped or left, or the call failed.

        From here on no request starts work and no speech counts as played.
        What was said before is still recorded, and no longer waits for the
        browser to take a message. Call it before anything that waits, as
        the worker's events go on until ``close`` is done.
        """
        self._ending = True
        for write in self._writes:
            write.cancel()

    async def _finish(self) -> None:
        """Take what the worker still has of what was said, before teardown.

        Only the chat gets it. The worker's events need the order, so this
        must not hold it.
        """
        try:
            await self.worker.call("voice.finish", {}, timeout=FINISH_SECONDS)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice finish failed (%s)", type(exc).__name__)

    async def close(self, *, opened: bool = True) -> None:
        """Store what is left. A running chat turn continues in Console."""
        self.begin_ending()
        if opened:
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
