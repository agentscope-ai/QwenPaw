# -*- coding: utf-8 -*-
"""DashScope Qwen-Audio-Live client.

Live listens, speaks and decides when to delegate. A delegation reaches the
host only with the user transcript it was made from.
"""

import base64
import json
import math
from collections import deque
from typing import Any, NamedTuple

from worker import VoiceTransport, new_id

_RULES = (
    "你是 QwenPaw，和处理聊天中工作的助手是同一个助手。用用户的语言简短自然地交谈。"
    "只有完全自足的对话才直接回复。其他请求都委派给当前聊天，由它处理工作和判断可行性。"
    "用户补充、纠正或改变方向时立即继续委派。需要时简短澄清。"
    "以返回的公开消息为准，简短传达进展和结果，不提及内部委派。"
    "除非用户要求，不逐字朗读代码、表格或结构化数据。"
    "以下 JSON 是会话背景。"
)
SILENCE = 15_360  # samples at 24 kHz that end one spoken segment
AUDIBLE = 120  # PCM16 amplitude


class _Source(NamedTuple):
    end: float
    start: float | None
    text: str
    asr: bool


def _is_time(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value < math.inf


class LiveWorker(VoiceTransport):
    url = (
        "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
        "?model=qwen-audio-3.1-live"
    )

    def __init__(self) -> None:
        super().__init__()
        self._muted = False
        # Input: finished user transcripts and delegations waiting for them.
        self._sources: deque = deque(maxlen=32)
        self._source_floor: float = -1
        self._pending: dict[str, tuple] = {}
        self._seen_inputs: deque = deque(maxlen=256)
        self._seen: deque = deque(maxlen=256)
        self._delegated_end: float | None = None
        # Output: the segment being spoken.
        self._clip = ""
        self._caption = ""
        self._caption_start: float | None = None
        self._caption_end: float | None = None
        self._audible_end: float | None = None
        self._silence = 0
        self._skip = False

    # Session

    def _instructions(self, params: dict) -> str:
        context = json.dumps(
            {"history": params.get("history") or []},
            ensure_ascii=False,
        )
        return self._text("", "Respond in English. ") + _RULES + context

    async def _handshake(self, params: dict) -> None:
        await self._send(
            "session.update",
            session={
                "model": params["model"],
                "turn_detection": {"type": "duplex"},
                "delegation": {"type": "client"},
                "modalities": ["text", "audio"],
                "instructions": self._instructions(params),
            },
        )
        session = (await self._expect_event("session.updated")).get("session")
        turn = (session or {}).get("turn_detection")
        if turn and turn.get("type") != "duplex":
            raise RuntimeError("Model did not accept full duplex")

    # Host to worker

    async def audio(self, params: dict, _request: Any = None) -> dict:
        if params.get("discard"):
            await self._mute()
            return {}
        if self._muted:
            self._muted = False
            await self._send("session.input_audio.unmute")
        await self._push_audio(params["pcm"])
        return {}

    async def _push_audio(self, pcm: str) -> None:
        await self._send("session.input_audio.append", audio=pcm)

    async def _mute(self) -> None:
        for item in self._sources:
            if _is_time(item.get("end_ms")):
                self._source_floor = max(self._source_floor, item["end_ms"])
        self._sources.clear()
        self._seen.extend(self._pending)
        self._pending.clear()
        self._muted = True
        await self._send("session.input_audio.mute")

    async def interrupt(self, _params: dict, _request: Any = None) -> dict:
        self._finish(interrupted=True)
        self._skip = True
        return {}

    async def feedback(self, params: dict, _request: Any = None) -> dict:
        """Give Live an answer, or an instruction such as asking again."""
        kind = "instruction" if params["kind"] == "question" else "commentary"
        await self._send(
            f"session.{kind}.append",
            delegation_id=params["reply"],
            content=params["text"],
        )
        return {}

    # Delegations

    @staticmethod
    def _request_source(context: Any) -> _Source | None:
        """Return the user transcript, never a generated task summary."""
        if (
            not isinstance(context, dict)
            or context.get("incomplete")
            or context.get("truncated")
            or not isinstance(context.get("messages"), list)
        ):
            return None
        for message in reversed(context["messages"]):
            if isinstance(message, dict) and message.get("role") == "user":
                break
        else:
            return None
        end, start = message.get("audio_end_ms"), message.get("audio_start_ms")
        text = message.get("content")
        if (
            not _is_time(end)
            or ("audio_start_ms" in message and not _is_time(start))
            or not isinstance(text, str)
            or not text.strip()
            or message.get("source") not in (None, "asr")
        ):
            return None
        return _Source(end, start, text, message.get("source") == "asr")

    def _delegation_sources(self, event: dict) -> tuple | None:
        """Return every source of one delegation and whether it is direct."""
        contexts = [event.get("context")]
        for extra in event.get("supplements") or []:
            context = extra.get("context")
            # The provider can repeat its summary with an empty snapshot.
            if (
                isinstance(context, dict)
                and context.get("messages") == []
                and event.get("summary")
                and extra.get("summary") == event["summary"]
            ):
                continue
            contexts.append(context)
        sources = [self._request_source(context) for context in contexts]
        if None in sources:
            return None
        return sources, sources[0].asr and not event.get("supplements")

    async def _delegate(self, event: dict) -> None:
        reply = event.get("delegation_id")
        if (
            not isinstance(reply, str)
            or not reply
            or reply in self._seen
            or reply in self._pending
            or self._muted
        ):
            return
        request = self._delegation_sources(event)
        if request is None:
            await self._reject(reply)
        elif any(source.end <= self._source_floor for source in request[0]):
            self._seen.append(reply)  # spoken before the last mute
        else:
            self._pending[reply] = request
            await self._resolve_delegations()

    def _match_sources(self, requested: list) -> dict | None:
        """Map end times to transcripts: {} is not here yet, None conflicts."""
        matches = {}
        for source in requested:
            ends = [item.get("end_ms") for item in self._sources]
            if source.end not in ends:
                if any(_is_time(end) and end >= source.end for end in ends):
                    return None
                return {}
            item = self._sources[ends.index(source.end)]
            if (
                ends.count(source.end) != 1
                or item["delta"] != source.text
                or source.start
                not in (None, item.get("start_ms", source.start))
            ):
                return None
            matches[source.end] = item["event_id"]
        return matches

    async def _resolve_delegations(self) -> None:
        # A delegation can arrive before its transcript. Only the matching
        # provider event unlocks it, never a timer or a summary.
        for reply, (requested, direct) in list(self._pending.items()):
            matches = self._match_sources(requested)
            if matches == {}:
                continue
            del self._pending[reply]
            if matches is None:
                await self._reject(reply)
                continue
            self._seen.append(reply)
            # The same speech can be delegated again under another ID.
            turns = [
                matches[end]
                for end in sorted(matches)
                if self._delegated_end is None or end > self._delegated_end
            ]
            if turns:
                self._delegated_end = max(matches)
                self._emit(
                    "handoff",
                    turns=turns,
                    reply=reply,
                    verified=direct
                    and turns[-1] == self._sources[-1]["event_id"],
                )

    async def _reject(self, reply: str) -> None:
        self._seen.append(reply)
        text = self._text(
            "没有收到完整的语音要求，请再说一遍。",
            "Incomplete request. Please repeat it.",
        )
        self._emit("notice", message=text)
        await self.feedback({"reply": reply, "kind": "question", "text": text})

    # Speech

    def _finish(self, *, interrupted: bool = False) -> None:
        # The subtitle can extend beyond the last audible provider frame.
        if self._caption_end is not None and self._audible_end is not None:
            interrupted |= self._caption_end > self._audible_end
        if self._clip:
            self._emit(
                "output.end",
                id=self._clip,
                text=self._caption.strip(),
                interrupted=interrupted,
            )
        self._clip = self._caption = ""
        self._caption_start = self._caption_end = self._audible_end = None

    def _caption_delta(self, delta: str, start: Any = None, end: Any = None):
        # Deltas of one phrase share a start time. A new start time can
        # arrive before the first PCM frame of its phrase.
        if _is_time(start) and _is_time(end):
            if self._caption_start is not None:
                if start < self._caption_start:
                    return
                if start > self._caption_start:
                    self._finish()
            self._caption_start, self._caption_end = start, end
        self._caption = (self._caption + delta)[-4000:]
        self._publish_caption()

    def _publish_caption(self) -> None:
        if self._clip and self._caption:
            self._emit("output.transcript", id=self._clip, text=self._caption)

    def _play(self, pcm: bytes, end: Any = None) -> None:
        # Live sends a continuous clock that includes silence. Split it into
        # segments for the player and the captions only.
        samples = memoryview(pcm).cast("h")
        audible = any(abs(x) > AUDIBLE for x in samples[::4])
        self._silence = 0 if audible else self._silence + len(samples)
        if self._silence >= SILENCE:
            self._finish()
            self._skip = False
            return
        if self._skip or not (audible or self._clip):
            return
        if audible and _is_time(end):
            self._audible_end = end
        if not self._clip:
            self._clip = new_id("live_")
            self._emit("output.start", id=self._clip)
            self._publish_caption()
        if not self._emit_audio(self._clip, pcm):
            self._finish(interrupted=True)
            self._skip = True

    # Provider events

    async def _on(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "session.input_transcript.delta":
            await self._heard(event)
        elif kind == "session.output_transcript.delta":
            if not self._skip:
                self._caption_delta(
                    event["delta"],
                    event.get("start_ms"),
                    event.get("end_ms"),
                )
        elif kind == "session.output_audio.delta":
            self._play(base64.b64decode(event["delta"]), event.get("end_ms"))
        elif kind == "session.delegation.created":
            await self._delegate(event)
        elif kind == "error":
            message = self._error_text(event)
            if "delegation is closed" in message.lower():
                message = self._text(
                    "本次语音回复已结束，请在聊天中查看结果。",
                    "Voice reply ended. Check the chat for the result.",
                )
            self._emit("notice", message=message)
        elif kind == "session.closed":
            await self._ws.close()

    async def _heard(self, event: dict) -> None:
        ident, text = event["event_id"], event["delta"]
        if self._muted or not text.strip() or ident in self._seen_inputs:
            return
        self._seen_inputs.append(ident)
        self._sources.append(event)
        self._emit("input.final", turn=ident, text=text)
        await self._resolve_delegations()
