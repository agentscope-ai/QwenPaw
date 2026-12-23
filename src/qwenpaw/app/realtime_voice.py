# -*- coding: utf-8 -*-
"""Translate one isolated worker's ordered events to a Console call."""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..agents.context.scroll.continuation_summary import (
    ContinuationSummary,
    contains_secret,
)
from ..constant import QWENPAW_USER_CONTENT_KEY
from ..security.tool_guard.execution_level import ToolExecutionLevel
from ..utils.io_utils import run_async_to_completion
from .approvals import get_approval_service
from .voice_dialogue import Handoff, Speech, VoiceDialogue, splits_secret

logger = logging.getLogger(__name__)

MAX_REQUEST_CHARS = 2000
OMITTED = "[omitted]"


def history_text(snapshot: dict | None) -> list[dict[str, str]]:
    """Return recent dialogue without tool calls or file attachments."""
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
    ]
    for msg in reversed(messages):
        # What the model read for a voice handoff is not what the chat shows.
        original = (msg.get("metadata") or {}).get(QWENPAW_USER_CONTENT_KEY)
        content = original or msg.get("content")
        if isinstance(content, list):
            content = "\n".join(
                block["text"]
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
        if not budget or len(result) == 20:
            break
    return prefix + result[::-1]


@dataclass
class Clip:
    """One audio segment sent to the browser and not finished there yet.

    It only tells how much was heard of the entries captioned in it.
    """

    lines: list[Speech]
    text: str = ""
    interrupted: bool = False
    ended: bool = False
    sources: list[str] = field(default_factory=list)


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


def _request(
    entries: list,
    inputs: dict[str, str],
    reply: str,
) -> Handoff | None:
    """Check a transcript against what the call received, and render it."""
    rows: list[tuple[str, str]] = []
    heard: list[str] = []
    sources: set[str] = set()
    for entry in entries:
        role, text, ids = entry["role"], entry["text"], entry["sources"]
        unsafe = _unsafe(text)
        if role == "user":
            if not ids or text != "".join(inputs[turn] for turn in ids):
                return None
            unsafe = unsafe or any(_unsafe(inputs[turn]) for turn in ids)
            heard += ids
        elif role != "assistant":
            return None
        sources.update(ids)
        # A line break in the text must not look like another speaker.
        line = " ".join(text.splitlines())
        rows.append((role, OMITTED if unsafe else line))
    if not heard or heard != list(inputs):
        return None
    last = max(i for i, (role, _) in enumerate(rows) if role == "user")
    if rows[last][1] == OMITTED or splits_secret(rows):
        return None
    delta = _fit([f"{role}: {text}" for role, text in rows], last)
    if delta is None:
        return None
    return Handoff(
        inputs[heard[-1]].strip(),
        reply,
        delta,
        frozenset(sources),
    )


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
        self.clips: dict[str, Clip] = {}
        # What Live said, by the entry IDs of the worker, and how much of
        # each audio segment was heard. That is "" while it plays.
        self._phrases: dict[str, Speech] = {}
        self._segments: dict[str, str] = {}
        # The entry that each segment opened, until its first words claim it.
        # It outlives the clip, as words can arrive after the audio.
        self._places: dict[str, Speech] = {}
        # User speech received since the last handoff or mute, and its entry
        # in the chat. A handoff must account for all of it.
        self._inputs: dict[str, str] = {}
        self._said: dict[str, Speech] = {}
        self._generation = 0  # mutes so far, counted by the worker as well
        self._heard_turns: set[str] = set()
        self._handoffs: set[str] = set()
        self._closed = False
        self._announced: set[str] = set()

    async def send(self, kind: str, **fields: Any) -> None:
        await self.socket.send_json({"type": kind, **fields})

    def _text(self, zh: str, en: str) -> str:
        return zh if self.dialogue.zh else en

    async def _feedback(self, reply: str, kind: str, **fields: str) -> None:
        """Report on a delegation. The chat keeps it if this fails."""
        try:
            await self.worker.call(
                "voice.feedback",
                {"reply": reply, "kind": kind, **fields},
                timeout=3,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice feedback failed (%s)", type(exc).__name__)

    # Worker events

    async def event(self, data: dict, _request: Any = None) -> dict:
        async with self.order:
            kind = data["type"]
            if self._closed:
                return {}
            if kind == "input.final":
                await self._heard(data)
            elif kind == "handoff":
                await self._handoff(data)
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
        line = Speech("user", {turn: text})
        self.dialogue.say(line)
        self.dialogue.note([turn], "user", text)
        if data.get("generation") == self._generation:
            self._inputs[turn] = text
            self._said[turn] = line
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
        if kind == "output.start":
            if ident in self._segments:
                return
            self._segments[ident] = ""
            line = Speech("assistant", playing={ident})
            self._places[ident] = line
            self.clips[ident] = Clip([line])
            self.dialogue.say(line)
            await self.send(kind, id=ident)
            return
        clip = self.clips.get(ident)
        if kind == "output.audio":
            # Segments never overlap: bytes belong to the last output.start.
            if clip:
                await self.socket.send_bytes(base64.b64decode(data["pcm"]))
            return
        if kind == "output.transcript":
            # Only these say which entries the words belong to.
            if clip:
                clip.text, clip.sources = data["text"], data["sources"]
            self._caption(ident, clip, data["parts"])
        if clip is None or clip.ended:
            return  # over in the browser, or late words for the chat only
        if kind == "output.end":
            clip.ended = True
            clip.interrupted = data["interrupted"]
            await self.send(kind, id=ident)
        else:
            await self.send(kind, id=ident, text=clip.text)

    def _caption(self, ident: str, clip: Clip | None, parts: list) -> None:
        """Put the words of a segment into the entries they belong to."""
        if clip is None and self._segments.get(ident) != "all":
            return  # unknown, or stopped before these words were heard
        for item, text in parts:
            line = self._phrases.get(item)
            if line is None:
                line = self._places.pop(ident, None) or Speech("assistant")
                self._phrases[item] = line
                if clip is None:
                    line.playing.discard(ident)  # it was heard already
            line.words[ident] = text
            if clip:
                line.playing.add(ident)
                if line not in clip.lines:
                    clip.lines.append(line)
            self.dialogue.say(line)

    def _played(self, ident: str, played: str) -> None:
        """Keep only speech that the user could hear."""
        clip = self.clips.pop(ident, None)
        if clip is None:
            return
        self._segments[ident] = played
        interrupted = clip.interrupted or played != "all"
        if played != "all":
            self._places.pop(ident, None)  # late words were not heard
        for line in clip.lines:
            if line is self._places.get(ident):
                continue  # still pending, so that ``store`` keeps its place
            line.playing.discard(ident)
            if played == "none":
                line.words.pop(ident, None)
            elif ident in line.words:
                line.interrupted |= interrupted
            self.dialogue.say(line)
        if played == "none" or not clip.text or contains_secret(clip.text):
            return
        self.dialogue.note(clip.sources, "assistant", clip.text)

    # Handoffs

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
            logger.info("Voice handoff from before the mute ignored")
            return
        # The boundary moves here, whatever becomes of this handoff.
        inputs, self._inputs = self._inputs, {}
        said, self._said = self._said, {}
        item = None
        try:
            if not data["missing"]:
                item = _request(data["entries"], inputs, reply)
            if item:
                await self.validate()
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice handoff invalid (%s)", type(exc).__name__)
            item = None
        if item is None:
            await self._refuse(reply)
            return
        # The chat has every utterance as an entry of its own. The last one
        # is the request, and turns into the input instead of repeating it.
        item.speech = said[next(reversed(inputs))]
        try:
            # Cancelling the call must not leave a submitted request behind
            # as speech that still has to be stored.
            notice = await run_async_to_completion(self.dialogue.submit(item))
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice request unknown (%s)", type(exc).__name__)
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
                self._played(msg["id"], msg["played"])
                await self._store()
            elif kind == "interrupt":
                await self.worker.call("voice.interrupt", {}, timeout=2)
            elif kind == "input.discard":
                # The worker drops its transcript at this boundary too.
                self._generation += 1
                self._inputs.clear()
                self._said.clear()

    async def refresh(self) -> None:
        """Forward what the chat produced since the last tick."""
        async with self.order:
            following = self.dialogue.turn
            if following and following.waiting:
                await self.validate()  # before a queued request goes out
            notice = await self.dialogue.poll()
            if notice:
                await self.send("notice", message=notice)
            if following and self.dialogue.turn is None:
                self.dialogue.changed = True
            await self._announce_changes()
            while self.dialogue.steered:
                reply = self.dialogue.steered.popleft()
                await self._feedback(reply, "steered")
            while self.dialogue.answers:
                reply, text, first = self.dialogue.answers.popleft()
                await self._feedback(reply, "result", text=text, first=first)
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
        if pending <= self._announced or self.clips:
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
            first=turn.replies[0],
        )

    async def close(self) -> None:
        """Store what is left. A running chat turn continues in Console."""
        async with self.order:
            self._closed = True
            for ident in list(self.clips):
                self._played(ident, "part")
            for line in self._places.values():
                line.playing.clear()  # no words can come any more
            self._places.clear()
            self.socket = _Closed()
            await self.dialogue.close()


class _Closed:
    """The browser may be gone while the last speech is stored."""

    async def send_json(self, _data: Any) -> None:
        return None

    send_bytes = send_json
