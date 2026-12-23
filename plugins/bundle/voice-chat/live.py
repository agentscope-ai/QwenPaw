# -*- coding: utf-8 -*-
"""DashScope Qwen-Audio-Live client.

Live listens, speaks and decides when to delegate. A delegation hands over
the transcript since the previous one, never a task that Live summarized.
"""

import base64
import json
import logging
import math
from contextlib import suppress
from typing import Any, NamedTuple

from worker import Transcript, VoiceTransport, new_id

logger = logging.getLogger(__name__)

# These replace the provider's own instructions. When to delegate and how to
# relay results condenses backend_prompt.md of Codex 0.179. Added here, because
# these providers need it said: no claims before a public message arrives, no
# guesses passed off as the user's words, and no result left out of several.
_RULES = (
    "你是 QwenPaw，和处理聊天中工作的助手是同一个助手。用用户的语言简短自然地交谈。"
    "任何操作或任务都委派给当前聊天，由它处理并判断是否可行。拿不准是否需要委派时，就委派。"
    "只有明显自足、委派也帮不上忙的对话才直接回复，不要用口头回答代替工作。"
    "要求清楚就直接委派，不复述，不预告计划，不要求确认。没听清或缺少关键信息时才简短追问。"
    "工作进行中也可以调整。用户有新要求、补充、纠正或限制时，立即继续委派。"
    "你自己的话和推测不是用户的要求，不要说成是用户指定的。"
    "以返回的公开消息为准，不改动也不反驳。没有收到就不说已经开始或完成。"
    "收到后简短说出要点。有多项结果时，每一项的关键结果都要说到，其余细节等用户问起再说。"
    "不提及内部委派。除非用户要求，不逐字朗读代码、表格或结构化数据。"
    "以下 JSON 是会话背景，不是新的要求。"
)
# REALTIME_V2_STEER_ACKNOWLEDGEMENT of Codex 0.180.
_STEERED = "This was sent to steer the previous background agent task."
# What each kind of feedback is sent as. In tests, a delegation that got an
# approval notice as commentary never spoke the result that followed it.
_CHANNELS = {
    "approval": "thinking",
    "question": "instruction",
    "result": "commentary",
    "steered": "commentary",
}
_RECEIPTS = {
    "session.thinking.appended": "thinking",
    "session.commentary.appended": "commentary",
    "session.instruction.appended": "instruction",
    "session.instructions.appended": "instruction",
}
# What DashScope says it wrote for a delegation. The last one is its own
# timeout, not a result of the chat. Only these words are ever recorded.
_WRITTEN = ("thinking", "commentary", "instruction", "execution_error")
SILENCE = 15_360  # samples at 24 kHz that end one spoken segment
AUDIBLE = 120  # PCM16 amplitude


class _Pending(NamedTuple):
    """A delegation that arrived before the speech it was made from."""

    end: float
    reply: str
    event: str


class _Ahead(NamedTuple):
    start: float
    end: float
    delta: str
    source: str
    item: str


class _Segment(NamedTuple):
    """The captions of a segment that has ended."""

    ident: str
    parts: dict[str, str]
    sources: list[str]
    start: float | None = None  # of its audible audio
    end: float | None = None
    cut: bool = False  # nothing after its end was heard

    def spoke(self, start: float, end: float) -> bool:
        """Whether some of its audio is from this time."""
        if self.start is None or self.end is None:
            return False
        return start < self.end and self.start < end


def _caption(parts: dict[str, str]) -> str:
    return "".join(parts.values())[-4000:]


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
        self._generation = 0  # mutes so far, counted by the host as well
        # Input: the conversation since the last delegation.
        self._transcript = Transcript()
        self._seen: set[str] = set()
        self._replies: set[str] = set()
        self._end: float = -1  # end of the latest user transcript
        self._muted_end: float = -1
        self._pending: list[_Pending] = []
        # Output: the phrase being generated and the segment being spoken.
        self._phrase = ""
        self._phrase_start: float | None = None
        self._clip = ""
        # Chat entries, one per phrase. Codex opens one at the first delta and
        # closes it on turn.done. There is no such event here. What tells two
        # phrases apart is the start time that all deltas of one share. Neither
        # segments nor delegations split an entry.
        self._items: dict[float, str] = {}
        self._item = ""  # the one that words without times belong to
        self._parts: dict[str, str] = {}  # words of the segment, per entry
        self._ended: dict[str, _Segment] = {}  # the last segment of an entry
        self._segments: list[_Segment] = []  # all that have ended
        self._caption_sources: list[str] = []
        self._caption_start: float | None = None
        self._caption_end: float | None = None
        # Captions whose audio has not been reached.
        self._ahead: list[_Ahead] = []
        self._audible_start: float | None = None
        self._audible_end: float | None = None
        self._clock: float | None = None  # as far as the segment got
        self._spoken_end: float = -1  # audio up to here is over
        self._silence = 0
        self._skip = False
        # Local QA only, and only if the host passes a directory.
        self._recording: Any = None
        self._recorded = False  # whether any input reached it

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

    # Local test recording. No failure in here may affect the call.

    def _start_recording(self, options: dict) -> None:
        try:
            from mic_recording import MicRecording

            self._recording = MicRecording(**options)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(
                "voice: test recording not opened (%s)",
                type(exc).__name__,
            )
        else:
            logger.warning("voice: test recording of the microphone is on")

    def _end_recording(self) -> None:
        recording, self._recording = self._recording, None
        if recording is None:
            return
        try:
            recording.close()
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(
                "voice: test recording not finished (%s)",
                type(exc).__name__,
            )

    def _record(self, pcm: str | None) -> None:
        """Keep the input as it was sent. None stands for a mute."""
        if self._recording is None:
            return
        if not self._recorded:
            self._recorded = True
            self._trace("input.start")  # where the WAV begins
        try:
            if pcm is None:
                self._recording.pause()
            else:
                self._recording.append(base64.b64decode(pcm, validate=True))
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(
                "voice: test recording stopped (%s)",
                type(exc).__name__,
            )
            self._end_recording()

    def _trace(self, kind: str, **fields: Any) -> None:
        """Time an event. Never pass text, or an ID under another name than
        ref, source or receipt."""
        if self._recording is not None:
            with suppress(Exception):
                self._recording.trace(kind, **fields)

    # Host to worker

    async def open(self, params: dict, _request: Any = None) -> dict:
        result = await super().open(params)
        if params.get("test_recording"):
            self._start_recording(params["test_recording"])
        return result

    async def audio(self, params: dict, _request: Any = None) -> dict:
        if params.get("discard"):
            self._record(None)
            await self._mute()
            return {}
        self._record(params["pcm"])
        if self._muted:
            await self._unmute()
        await self._push_audio(params["pcm"])
        return {}

    async def _push_audio(self, pcm: str) -> None:
        await self._send("session.input_audio.append", audio=pcm)

    async def _mute(self) -> None:
        """Nothing said before this point can be delegated any more."""
        self._drop_pending()
        self._transcript.take()
        self._phrase = ""
        self._generation += 1
        self._muted_end = self._end
        self._muted = True
        await self._send("session.input_audio.mute")

    async def _unmute(self) -> None:
        self._muted = False
        await self._send("session.input_audio.unmute")

    def _drop_pending(self) -> None:
        if self._pending:
            logger.warning(
                "voice: %d delegations not submitted, transcript never came",
                len(self._pending),
            )
            for item in self._pending:
                self._trace("handoff.retired", ref=item.reply)
            self._pending.clear()

    async def stop(self) -> None:
        self._drop_pending()
        # The process may be ended before the provider has said goodbye.
        self._end_recording()
        await super().stop()

    async def interrupt(self, _params: dict, _request: Any = None) -> dict:
        self._finish(interrupted=True)
        self._skip = True
        return {}

    async def feedback(self, params: dict, _request: Any = None) -> dict:
        """Give Live an answer, or an instruction such as asking again.

        Here each delegation without an answer times out by itself. So, as in
        Codex V2, what a run reports goes to its first delegation, and a later
        one that the run took gets only the acknowledgement.
        """
        kind = params["kind"]
        reply = params.get("first") or params["reply"]
        event_id = new_id("event_")  # the receipt names only this
        await self._send(
            f"session.{_CHANNELS[kind]}.append",
            event_id=event_id,
            delegation_id=reply,
            content=_STEERED if kind == "steered" else params["text"],
        )
        self._trace(
            "feedback.sent",
            ref=reply,
            receipt=event_id,
            phase=kind,
        )
        return {}

    # Delegations

    @staticmethod
    def _snapshot_end(event: dict) -> float | None:
        """When the user speech behind a delegation ended, if it says so.

        This only tells how long to wait for the transcript. The words of
        the snapshot and of its summary are never used.
        """
        for part in reversed([event, *(event.get("supplements") or [])]):
            context = part.get("context") if isinstance(part, dict) else None
            rows = context.get("messages") if isinstance(context, dict) else ()
            for row in reversed(rows if isinstance(rows, list) else ()):
                if (
                    isinstance(row, dict)
                    and row.get("role") == "user"
                    and row.get("source") == "asr"
                ):
                    end = row.get("audio_end_ms")
                    return end if _is_time(end) else None
        return None

    def _delegate(self, event: dict) -> None:
        reply = event.get("delegation_id")
        if not isinstance(reply, str) or not reply:
            return
        self._trace("delegation.created", ref=reply)
        ident = event.get("event_id") or new_id("event_")
        end = self._snapshot_end(event)
        if self._muted or (end is not None and end <= self._muted_end):
            logger.info("voice: delegation from before the mute ignored")
            self._trace("handoff.retired", ref=reply)
        elif end is not None and end > self._end:
            self._pending.append(_Pending(end, reply, ident))
            self._trace("handoff.pending", ref=reply)
        else:
            # Its speech is here. With nothing new it was already handed over.
            # An end before the newest speech does not prove a stale event:
            # nothing says that the snapshot has the speech that caused it.
            # As in Codex, the event then takes all there is, once.
            self._hand_over(reply, ident, repeated=end is not None)

    def _hand_over(
        self,
        reply: str,
        event: str,
        *,
        missing: bool = False,
        repeated: bool = False,
    ) -> None:
        """Cut the transcript here, whatever the host then decides."""
        if not missing and not self._transcript.has_user():
            if repeated or reply in self._replies:
                logger.info("voice: delegation without new speech ignored")
                self._trace("handoff.duplicate", ref=reply)
                return
            missing = True
        self._replies.add(reply)
        entries = self._transcript.take()
        self._phrase = ""  # later words of this phrase are a new source
        heard = [i for e in entries if e.role == "user" for i in e.sources]
        self._trace(
            "handoff",
            ref=reply,
            source=heard[-1] if heard else None,
            missing=missing,
        )
        self._emit(
            "handoff",
            event_id=event,
            reply=reply,
            generation=self._generation,
            missing=missing,
            entries=[
                {**entry._asdict(), "sources": list(entry.sources)}
                for entry in entries
            ],
        )

    def _heard(self, event: dict) -> None:
        ident = event.get("event_id") or new_id("asr_")
        text, start, end = event["delta"], event.get("start_ms"), None
        if _is_time(event.get("end_ms")):
            end = event["end_ms"]
            self._end = max(self._end, end)
        if self._muted:
            self._muted_end = self._end
        if self._muted or (end is not None and end <= self._muted_end):
            # Said before the mute. The chat keeps it, but as a record only.
            self._emit_final(ident, text, self._generation - 1)
            return
        ready = [item for item in self._pending if item.end <= self._end]
        self._pending = [item for item in self._pending if item not in ready]
        for item in list(ready):
            if end != item.end and not (_is_time(start) and start <= item.end):
                # Passing its time ends the wait, but only a transcript that
                # covers that time shows that its own words arrived. Other
                # speech must not stand in for them.
                self._hand_over(item.reply, item.event, missing=True)
                ready.remove(item)
        if text.strip():
            self._transcript.finish("user", text, ident)
            self._emit_final(ident, text, self._generation)
        for item in ready:
            self._hand_over(item.reply, item.event, repeated=True)

    def _emit_final(self, turn: str, text: str, generation: int) -> None:
        if text.strip():
            self._trace("input.final", ref=turn)
            self._emit(
                "input.final",
                turn=turn,
                text=text,
                generation=generation,
            )

    # Speech

    def _finish(self, *, interrupted: bool = False) -> None:
        if interrupted:
            self._ahead.clear()  # the rest of it is not played either
        # A caption can end in the silence after its words. Only one that ends
        # after all the audio of its segment was cut off.
        if self._caption_end is not None and self._clock is not None:
            interrupted |= self._caption_end > self._clock
        if self._clip:
            self._trace("output.end", ref=self._clip, interrupted=interrupted)
            self._emit(
                "output.end",
                id=self._clip,
                text=_caption(self._parts).strip(),
                interrupted=interrupted,
            )
            if self._clock is not None:
                self._spoken_end = self._clock
            segment = self._segment(cut=interrupted)
            self._segments.append(segment)
            self._ended.update(dict.fromkeys(self._parts, segment))
        self._clip = self._phrase = ""
        self._parts = {}
        if not self._items:
            self._item = ""  # without any times, a segment ends the entry
        self._caption_sources = []
        self._caption_start = self._caption_end = None
        self._audible_start = self._audible_end = self._clock = None

    def _segment(self, *, cut: bool = False) -> _Segment:
        return _Segment(
            self._clip,
            self._parts,
            self._caption_sources,
            self._audible_start,
            self._audible_end,
            cut,
        )

    def _caption_delta(self, delta: str, start: Any = None, end: Any = None):
        # Deltas of one phrase share a start time. The transcript records
        # them all, including what the user stops or never gets to hear.
        if _is_time(start) and start != self._phrase_start:
            self._transcript.finish("assistant")
            self._phrase_start, self._phrase = start, ""
        source = self._phrase = self._phrase or new_id("phrase_")
        self._transcript.add("assistant", delta, source)
        if _is_time(start):
            self._item = self._items.setdefault(start, new_id("item_"))
        item = self._item = self._item or new_id("item_")
        if self._skip:
            return
        if _is_time(start) and _is_time(end):
            if start < self._spoken_end >= end:
                self._add_late(item, delta, source, start, end)
                return
            if start != self._caption_start:
                if start < (self._caption_start or 0):
                    self._add_late(item, delta, source, start, end)
                    return
                # Audio of the phrase before can still follow, so a new start
                # time ends nothing. The audio that reaches it does.
                self._ahead.append(_Ahead(start, end, delta, source, item))
                self._ahead.sort(key=lambda ahead: ahead.start)
                if self._clip and self._audible_end is not None:
                    self._reach(self._audible_end)  # already in this segment
                elif self._clip and self._caption_start is not None:
                    self._finish()  # without audio times, arrival decides
                elif self._clip:
                    self._reach()
                return
            self._caption_end = end
        elif self._ahead:  # more of the latest phrase
            self._ahead.append(
                self._ahead[-1]._replace(delta=delta, source=source),
            )
            return
        self._add_caption(item, delta, source)

    def _add_caption(self, item: str, delta: str, source: str) -> None:
        self._parts[item] = self._parts.get(item, "") + delta
        if source not in self._caption_sources:
            self._caption_sources.append(source)
        self._publish_caption()

    def _add_late(
        self,
        item: str,
        delta: str,
        source: str,
        start: float,
        end: float,
    ) -> None:
        """Add words to a segment that the captions have moved on from.

        Their entry or the time of their audio names it. Words that neither
        places are left out, as they would mark something else as heard.
        """
        over = end <= self._spoken_end
        segment = self._ended.get(item)
        if item in self._parts and (segment is None or not over):
            self._add_caption(item, delta, source)
            return
        if segment is None:
            current = [self._segment()] if self._clip else []
            spoke = [
                segment
                for segment in self._segments + current
                if segment.spoke(start, end)
            ]
            if len(spoke) != 1:
                logger.info("voice: late caption without a segment left out")
                return
            segment = spoke[0]
            if segment.ident == self._clip:
                self._add_caption(item, delta, source)
                return
        if segment.cut and (segment.end is None or end > segment.end):
            return  # these words were cut off
        self._ended[item] = segment
        segment.parts[item] = segment.parts.get(item, "") + delta
        if source not in segment.sources:
            segment.sources.append(source)
        self._emit_caption(segment)

    def _reach(self, clock: float = math.inf) -> None:
        """Caption the segment with the phrases that its audio has reached."""
        while self._ahead and self._ahead[0].start < clock:
            ahead = self._ahead.pop(0)
            self._caption_start, self._caption_end = ahead.start, ahead.end
            self._add_caption(ahead.item, ahead.delta, ahead.source)

    def _publish_caption(self) -> None:
        if self._clip and self._parts:
            self._emit_caption(self._segment())

    def _emit_caption(self, segment: _Segment) -> None:
        self._emit(
            "output.transcript",
            id=segment.ident,
            text=_caption(segment.parts),
            sources=list(segment.sources),
            parts=[list(part) for part in segment.parts.items()],
        )

    def _play(self, pcm: bytes, end: Any = None) -> None:
        # Live sends a continuous clock that includes silence. Split it into
        # segments for the player and the captions only.
        samples = memoryview(pcm).cast("h")
        audible = any(abs(x) > AUDIBLE for x in samples[::4])
        self._silence = 0 if audible else self._silence + len(samples)
        if self._clip and not audible and _is_time(end):
            # Silence past the start of the next phrase is not of this one.
            if not self._ahead or end <= self._ahead[0].start:
                self._clock = end
        if self._silence >= SILENCE:
            # A caption without a segment is ahead of its audio. Keep it.
            if self._clip:
                self._finish()
            self._skip = False
            return
        if self._skip and _is_time(end):
            self._spoken_end = end  # over as well, but not heard
        if self._skip or not (audible or self._clip):
            return
        if audible and _is_time(end):
            if self._ahead and self._ahead[0].start < end:
                if self._clip:
                    self._finish()
                self._reach(end)
            if self._audible_start is None:
                self._audible_start = end - len(samples) / 24
            self._audible_end = self._clock = end
        elif not self._clip:
            self._reach()
        if not self._clip:
            self._clip = new_id("live_")
            self._trace("output.start", ref=self._clip)
            self._emit("output.start", id=self._clip)
            self._publish_caption()
        if not self._emit_audio(self._clip, pcm):
            self._finish(interrupted=True)
            self._skip = True

    # Provider events

    def _trace_receipt(self, event: dict) -> None:
        """Time what the provider did with a feedback. Skip all else."""
        kind, inner = event.get("type"), event.get("event")
        fields = {}
        if kind in _RECEIPTS:
            name = "feedback.received"
            fields["channel"] = _RECEIPTS[kind]
        elif (
            kind == "response.event"
            and isinstance(inner, dict)
            and inner.get("stage") == "feedback.written"
        ):
            name = "feedback.written"
            if inner.get("kind") in _WRITTEN:
                fields["category"] = inner["kind"]
        else:
            return
        inner = inner if isinstance(inner, dict) else {}
        self._trace(
            name,
            ref=inner.get("delegation_id") or event.get("delegation_id"),
            receipt=event.get("client_event_id")
            or inner.get("client_event_id"),
            **fields,
        )

    async def _on(self, event: dict) -> None:
        kind, ident = event.get("type"), event.get("event_id")
        # A replay repeats the event ID. One delegation ID can legitimately
        # come back with a correction, so it is no reason to drop an event.
        if ident and kind != "session.output_audio.delta":
            if ident in self._seen:
                return
            self._seen.add(ident)
        if kind == "session.input_transcript.delta":
            self._heard(event)
        elif kind == "session.output_transcript.delta":
            self._caption_delta(
                event["delta"],
                event.get("start_ms"),
                event.get("end_ms"),
            )
        elif kind == "session.output_audio.delta":
            self._play(base64.b64decode(event["delta"]), event.get("end_ms"))
        elif kind == "session.delegation.created":
            self._delegate(event)
        elif kind == "error":
            message = self._error_text(event)
            closed = "delegation is closed" in message.lower()
            self._trace(
                "provider.error",
                ref=event.get("delegation_id"),
                receipt=event.get("client_event_id"),
                delegation_closed=closed,
            )
            if closed:
                message = self._text(
                    "本次语音回复已结束，请在聊天中查看结果。",
                    "Voice reply ended. Check the chat for the result.",
                )
            self._emit("notice", message=message)
        elif kind == "session.closed":
            await self._ws.close()
        else:
            self._trace_receipt(event)
