# -*- coding: utf-8 -*-
"""Translate one isolated worker's ordered events to a Console call."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from uuid import uuid4

from ..agents.context.scroll.continuation_summary import (
    ContinuationSummary,
    contains_secret,
)
from ..security.tool_guard.execution_level import ToolExecutionLevel
from .approvals import get_approval_service
from .voice_dialogue import Handoff, VoiceDialogue

logger = logging.getLogger(__name__)

HANDOFF_WINDOW = 10  # seconds in which Live may still delegate an utterance
PROPOSAL_SECONDS = 30
MAX_REQUEST_CHARS = 2000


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
        content = msg.get("content")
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


@dataclass(eq=False)
class Exchange:
    """One utterance, and what Live said about it before any handoff."""

    turn: str
    text: str
    touched: float = field(default_factory=time.monotonic)
    replies: list[tuple[str, bool]] = field(default_factory=list)


@dataclass
class Clip:
    """One segment sent to the browser and not finished there yet."""

    exchange: Exchange | None
    text: str = ""
    interrupted: bool = False


@dataclass
class Proposal:
    """A request whose exact words the user has to confirm on screen."""

    item: Handoff
    exchanges: list[Exchange]
    command: str = field(default_factory=lambda: uuid4().hex)
    expiry: float = field(
        default_factory=lambda: time.monotonic() + PROPOSAL_SECONDS,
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
        self.exchanges: list[Exchange] = []
        self.clips: dict[str, Clip] = {}
        self.proposal: Proposal | None = None
        self._announced: set[str] = set()

    async def send(self, kind: str, **fields: Any) -> None:
        await self.socket.send_json({"type": kind, **fields})

    async def notice(self, zh: str, en: str) -> None:
        await self.send("notice", message=self._text(zh, en))

    def _text(self, zh: str, en: str) -> str:
        return zh if self.dialogue.zh else en

    async def _feedback(self, reply: str, kind: str, text: str) -> None:
        """Give Live something to say. The chat keeps it if this fails."""
        try:
            await self.worker.call(
                "voice.feedback",
                {"reply": reply, "kind": kind, "text": text},
                timeout=3,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice feedback failed (%s)", type(exc).__name__)

    # Worker events

    async def event(self, data: dict, _request: Any = None) -> dict:
        async with self.order:
            kind = data["type"]
            if kind == "input.final":
                await self._heard(data["turn"], data["text"])
            elif kind == "handoff":
                await self._handoff(data)
            elif kind.startswith("output."):
                await self._output(kind, data)
            elif kind in ("notice", "error"):
                await self.send(kind, message=data["message"])
        return {}

    async def _heard(self, turn: str, text: str) -> None:
        await self._dismiss()
        self.exchanges.append(Exchange(turn, text))
        self.dialogue.note(turn, "user", text)
        await self.send("input.final", text=text)

    async def _output(self, kind: str, data: dict) -> None:
        ident = data["id"]
        if kind == "output.start":
            latest = self.exchanges[-1] if self.exchanges else None
            self.clips[ident] = Clip(latest)
            await self.send(kind, id=ident)
            return
        clip = self.clips.get(ident)
        if clip is None:
            return  # interrupted in the browser
        if kind == "output.audio":
            # Segments never overlap: bytes belong to the last output.start.
            await self.socket.send_bytes(base64.b64decode(data["pcm"]))
            return
        clip.text = data["text"]
        if kind == "output.end":
            clip.interrupted = data["interrupted"]
            await self.send(kind, id=ident)
        else:
            await self.send(kind, id=ident, text=clip.text)

    def _played(self, ident: str, played: str) -> None:
        """Keep only speech that the user could hear."""
        clip = self.clips.pop(ident, None)
        if clip is None:
            return
        if clip.exchange:
            clip.exchange.touched = time.monotonic()
        if played == "none" or not clip.text or contains_secret(clip.text):
            return
        self.dialogue.note(ident, "assistant", clip.text)
        if clip.exchange:
            interrupted = clip.interrupted or played != "all"
            clip.exchange.replies.append((clip.text, interrupted))

    # Handoffs

    async def _handoff(self, data: dict) -> None:
        reply, turns = data["reply"], data["turns"]
        picked = [item for item in self.exchanges if item.turn in turns]
        text = "\n".join(item.text.strip() for item in picked)
        await self._dismiss()
        if not turns or len(picked) != len(turns):
            await self._refuse(
                reply,
                "没有收到完整的语音要求，请再说一遍。",
                "Incomplete request. Please repeat it.",
            )
        elif (
            text.startswith("/")
            or len(text) > MAX_REQUEST_CHARS
            or contains_secret(text)
        ):
            await self._refuse(
                reply,
                "这个要求不能通过语音提交，请在聊天中输入。",
                "This request cannot be sent by voice. Please type it.",
            )
        elif data["verified"]:
            await self._submit(Handoff(text, reply), picked)
        else:
            self.proposal = Proposal(Handoff(text, reply), picked)
            await self.send(
                "proposal",
                command_id=self.proposal.command,
                text=text,
            )

    async def _refuse(self, reply: str, zh: str, en: str) -> None:
        await self.notice(zh, en)
        await self._feedback(reply, "question", self._text(zh, en))

    async def _dismiss(self) -> None:
        """Drop an unconfirmed request. It stays an ordinary utterance."""
        card, self.proposal = self.proposal, None
        if card is None:
            return
        await self.send("proposal.closed")
        await self._feedback(
            card.item.reply,
            "question",
            self._text(
                "用户没有确认，这个要求没有提交。",
                "The user did not confirm. The request was not sent.",
            ),
        )

    async def _submit(self, item: Handoff, picked: list[Exchange]) -> None:
        await self.validate()
        # Speech from before the request belongs above it in the chat.
        await self._store(self.exchanges[: self.exchanges.index(picked[0])])
        self.dialogue.forget([exchange.turn for exchange in picked])
        try:
            notice = await self.dialogue.submit(item)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Voice request not sent (%s)", type(exc).__name__)
            for exchange in picked:
                self.dialogue.note(exchange.turn, "user", exchange.text)
            await self._refuse(
                item.reply,
                "没有提交成功，请在聊天中重试。",
                "The request was not sent. Please try again in the chat.",
            )
            return
        # From here on the chat owns these words and the answer to them.
        self._forget(picked)
        if notice:
            await self.send("notice", message=notice)
        await self.send("history.changed")

    # Undelegated speech

    def _forget(self, exchanges: list[Exchange]) -> None:
        self.exchanges = [e for e in self.exchanges if e not in exchanges]
        for clip in self.clips.values():
            if clip.exchange in exchanges:
                clip.exchange = None

    async def _store(self, exchanges: list[Exchange]) -> None:
        """Write speech that the chat did not receive as a request."""
        for exchange in exchanges:
            # The user went on before this clip had finished.
            for clip in self.clips.values():
                if clip.exchange is exchange and clip.text:
                    if not contains_secret(clip.text):
                        exchange.replies.append((clip.text, True))
            self._forget([exchange])
            if contains_secret(exchange.text):
                continue
            rows = [("user", exchange.text, False)]
            rows += [("assistant", *reply) for reply in exchange.replies]
            if await self.dialogue.chat.save(self.dialogue.workspace, rows):
                await self.send("history.changed")

    async def _store_settled(self) -> None:
        held = self.proposal.exchanges if self.proposal else []
        busy = [clip.exchange for clip in self.clips.values()]
        settled = []
        for exchange in self.exchanges:
            age = time.monotonic() - exchange.touched
            if exchange in held or exchange in busy or age < HANDOFF_WINDOW:
                break
            settled.append(exchange)
        await self._store(settled)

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
            elif kind == "interrupt":
                await self.worker.call("voice.interrupt", {}, timeout=2)
            elif kind == "input.discard":
                await self._dismiss()
                # The worker drops its delegations at this boundary too.
                for exchange in self.exchanges:
                    exchange.touched = -HANDOFF_WINDOW
            elif kind in ("confirm", "dismiss"):
                card = self.proposal
                if card is None or card.command != msg["command_id"]:
                    return
                if kind == "dismiss":
                    await self._dismiss()
                    return
                self.proposal = None
                await self.send("proposal.closed")
                await self._submit(card.item, card.exchanges)

    async def refresh(self) -> None:
        """Forward what the chat produced since the last tick."""
        async with self.order:
            if self.proposal and time.monotonic() >= self.proposal.expiry:
                await self._dismiss()
            await self._store_settled()
            following = self.dialogue.turn
            notice = await self.dialogue.poll()
            if notice:
                await self.send("notice", message=notice)
            if following and self.dialogue.turn is None:
                await self.send("history.changed")
            while self.dialogue.answers:
                reply, text = self.dialogue.answers.popleft()
                await self._feedback(reply, "result", text)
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
        if pending <= self._announced or self.clips or self.proposal:
            return
        self._announced = pending
        text = self._text(
            "工具正在等待审批，请在应用内核对。",
            "A tool needs approval. Please review the request in the app.",
        )
        await self.send("notice", message=text)
        await self._feedback(turn.latest.reply, "approval", text)

    async def close(self) -> None:
        """Store what is left. A running chat turn continues in Console."""
        async with self.order:
            self.proposal = None
            for ident in list(self.clips):
                self._played(ident, "part")
            self.socket = _Closed()
            try:
                await self._store(list(self.exchanges))
            finally:
                await self.dialogue.close()


class _Closed:
    """The browser may be gone while the last speech is stored."""

    async def send_json(self, _data: Any) -> None:
        return None

    send_bytes = send_json
