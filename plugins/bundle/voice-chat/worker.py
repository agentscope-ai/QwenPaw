# -*- coding: utf-8 -*-
"""What the voice workers share: the Live model and the ordered host RPC.

A provider module adds its wire differences as a LiveModel, and what it needs
beyond the common flow as a VoiceWorker.
"""

import asyncio
import base64
import json
import logging
import math
import re
import uuid
from abc import abstractmethod
from contextlib import suppress
from typing import Any, AsyncIterator, NamedTuple

from agentscope import realtime as rt

PROTOCOL = 3  # both sides check this
WINDOW = 8  # host.event calls in flight
DRAIN_SECONDS = 2
MAX_QUEUED_AUDIO = 4_000_000
SILENCE = 15_360  # samples at 24 kHz that end one spoken segment
AUDIBLE = 120  # PCM16 amplitude
MALFORMED = (KeyError, TypeError, ValueError, AttributeError)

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

logger = logging.getLogger(__name__)


def new_id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:24]


def is_time(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value < math.inf


def as_time(value: Any) -> Any:
    return value if is_time(value) else None


def as_id(value: Any) -> str:
    return value if isinstance(value, str) else ""


# Model events. AgentScope 2.0.10 has no times and no delegations, so these
# add them to its own events. An item is the provider event it came from.


class UserSpeechEvent(rt.InputTranscriptionEvent):
    """A piece of what the user said. No provider event ends a user turn."""

    start_ms: int | float | None = None
    end_ms: int | float | None = None


class SpokenTextEvent(rt.TranscriptDeltaEvent):
    start_ms: int | float | None = None
    end_ms: int | float | None = None


class SpokenAudioEvent(rt.AudioDeltaEvent):
    end_ms: int | float | None = None


class DelegationEvent(rt.ModelEvent):
    """The voice model asks the application to do something."""

    delegation_id: str
    event_id: str = ""


class LiveErrorEvent(rt.ModelErrorEvent):
    delegation_id: str = ""
    client_event_id: str = ""


class TextRefused(ValueError):
    """The provider cannot take this text, and nothing was sent."""


class LiveModel(rt.RealtimeModelBase):
    """A full-duplex session with client delegation over one WebSocket.

    Both providers speak the same family of "session." events. Audio goes in
    and out all the time, so there are no turns to commit or to cancel.
    """

    supports_text_input = True
    interaction_mode = "full_duplex"

    started = ""  # the event that confirms the session
    start_timeout = 12.0  # to configure the session and see it confirmed
    websocket_options: dict[str, Any] = {}  # beyond the library's defaults
    unique_audio_ids = True  # whether a repeated ID marks replayed audio

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._ws: Any = None
        self._ready = False
        self._send_lock = asyncio.Lock()
        self._seen: set[str] = set()

    @property
    def input_transcription_enabled(self) -> bool:
        return True

    # What a provider defines

    @abstractmethod
    def _url(self) -> str:
        """The WebSocket address."""

    @abstractmethod
    def _start(self, instructions: str) -> dict:
        """The event that configures the session."""

    def _accept(self, data: dict) -> None:
        """Raise if the confirmed session is not the one asked for."""

    def _parse_other(self, data: dict) -> rt.ModelEvent | None:
        """Translate what is not common to the providers."""

    async def _finalize(self) -> None:
        """Say goodbye on a session that is still open."""

    @abstractmethod
    async def send_delegation_result(
        self,
        delegation_id: str,
        content: str,
        *,
        event_id: str = "",
    ) -> None:
        """Return a result of this delegation. The model may speak it."""

    @abstractmethod
    async def send_session_result(
        self,
        content: str,
        *,
        event_id: str = "",
    ) -> None:
        """Return a result that belongs to no delegation, unmarked."""

    @abstractmethod
    async def send_progress(
        self,
        delegation_id: str,
        content: str,
        *,
        event_id: str = "",
    ) -> None:
        """Say what a delegation is waiting for."""

    @abstractmethod
    async def send_instruction(
        self,
        delegation_id: str,
        content: str,
        *,
        event_id: str = "",
    ) -> None:
        """Tell the model how to go on with a delegation."""

    # Session

    async def connect(
        self,
        instructions: str,
        tools: list[dict] | None = None,
        **kwargs: Any,
    ) -> None:
        """Open the session. Tools are ignored, as the chat agent has them."""
        from websockets.asyncio.client import connect

        await self.close()
        self._seen.clear()
        # pylint: disable-next=no-member
        key = self.credential.api_key.get_secret_value()
        self._ws = await connect(
            self._url(),
            additional_headers={"Authorization": "Bearer " + key},
            **self.websocket_options,
        )
        try:
            async with asyncio.timeout(self.start_timeout):
                await self._send(**self._start(instructions))
                self._accept(await self._expect(self.started))
        except BaseException:
            with suppress(Exception):
                await self.close()
            raise
        self._ready = True

    async def close(self) -> None:
        if self._ws is None:
            return
        try:
            if self._ready:
                await self._finalize()
        finally:
            self._ready = False
            ws, self._ws = self._ws, None
            if ws is not None:
                await ws.close()

    async def _expect(self, kind: str) -> dict:
        while True:
            data = json.loads(await self._ws.recv())
            if data.get("type") == "error":
                raise RuntimeError(self._error(data).message)
            if data.get("type") == kind:
                return data

    async def _send(self, type: str, **fields: Any) -> None:
        # pylint: disable=redefined-builtin
        async with self._send_lock:
            try:
                await self._ws.send(
                    json.dumps({"type": type, **fields}, ensure_ascii=False),
                )
            except Exception:  # pylint: disable=broad-except
                logger.warning("voice: provider send failed: %s", type)
                raise rt.ModelDisconnectedError(
                    "voice provider lost",
                ) from None

    async def events(self) -> AsyncIterator[rt.ModelEvent]:
        ws = self._ws
        try:
            async for raw in ws:
                try:
                    data = json.loads(raw)
                    closed = data.get("type") == "session.closed"
                    event = None if closed else self._parse(data)
                except MALFORMED:
                    logger.warning("voice: malformed provider event")
                    continue
                if closed:
                    await ws.close()
                    break
                if event is not None:
                    yield event
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("voice: provider lost (%s)", type(exc).__name__)
        self._ready = False
        yield rt.SessionEndedEvent(reason="connection_closed")

    def _parse(self, data: dict) -> rt.ModelEvent | None:
        kind, ident = data.get("type"), data.get("event_id")
        audio = kind == "session.output_audio.delta"
        # A replay repeats the event ID. One delegation ID can legitimately
        # come back with a correction, so it is no reason to drop an event.
        if ident and (self.unique_audio_ids or not audio):
            if ident in self._seen:
                return None
            self._seen.add(ident)
        item = as_id(ident)
        if audio:
            pcm = base64.b64decode(data["delta"])
            if len(pcm) % 2:
                raise ValueError("incomplete PCM16 sample")
            return SpokenAudioEvent(
                item_id=item,
                pcm=pcm,
                sample_rate=self.output_sample_rate,
                end_ms=as_time(data.get("end_ms")),
            )
        times = {
            name: as_time(data.get(name)) for name in ("start_ms", "end_ms")
        }
        if kind == "session.input_transcript.delta":
            return UserSpeechEvent(item_id=item, text=data["delta"], **times)
        if kind == "session.output_transcript.delta":
            return SpokenTextEvent(item_id=item, delta=data["delta"], **times)
        if kind == "error":
            return self._error(data)
        return self._parse_other(data)

    @staticmethod
    def _error(data: dict) -> LiveErrorEvent:
        error = data.get("error") or {}
        code = str(error.get("code") or "")
        return LiveErrorEvent(
            code=code,
            message=str(error.get("message") or code or "voice service error"),
            delegation_id=as_id(data.get("delegation_id")),
            client_event_id=as_id(data.get("client_event_id")),
        )

    # Input

    async def push_audio(self, pcm: bytes) -> None:
        if len(pcm) % 2:
            raise ValueError("incomplete PCM16 sample")
        await self._send(
            "session.input_audio.append",
            audio=base64.b64encode(pcm).decode(),
        )

    async def mute(self) -> None:
        await self._send("session.input_audio.mute")

    async def unmute(self) -> None:
        await self._send("session.input_audio.unmute")

    @abstractmethod
    async def push_text(self, text: str, *, event_id: str = "") -> None:
        """Add typed text. TextRefused means that nothing was sent."""

    async def append(self, channel: str, content: str, **fields: Any) -> None:
        """Tell the voice model something on one of its channels."""
        kind = f"session.{channel}.append"
        await self._send(kind, **fields, content=content)

    # Turn-based control, which these sessions do not have

    async def push_tool_result(self, block: Any) -> None:
        raise NotImplementedError("Tools belong to the chat agent.")

    async def commit_turn(self) -> None:
        raise NotImplementedError("A full-duplex session has no turns.")

    async def request_response(self) -> None:
        raise NotImplementedError("The voice model decides when to speak.")

    async def cancel_response(self) -> None:
        raise NotImplementedError("A full-duplex session has no responses.")


class Entry(NamedTuple):
    role: str
    text: str
    sources: tuple[str, ...]  # IDs of the utterances the text came from


class Transcript:
    """What both speakers said since the last delegation.

    This follows the active transcript of Codex 0.179 (V3). Each speaker
    extends their own open entry, the end of a turn only closes that entry,
    and a delegation takes everything. Playback and storage never move it.
    """

    def __init__(self) -> None:
        self.entries: list[Entry] = []
        self._open: dict[str, int] = {}

    def add(self, role: str, text: str, source: str = "") -> None:
        index = self._open.get(role)
        if index is None:
            index = self._open[role] = len(self.entries)
            self.entries.append(Entry(role, "", ()))
        _, words, sources = self.entries[index]
        if source and source not in sources:
            sources += (source,)
        self.entries[index] = Entry(role, words + text, sources)

    def finish(self, role: str, text: str = "", source: str = "") -> None:
        """Close an entry. A final text may extend it, never replace it."""
        index = self._open.get(role)
        words = "" if index is None else self.entries[index].text
        if text != words and text.startswith(words):
            self.add(role, text[len(words) :], source)
        self._open.pop(role, None)

    def has_user(self) -> bool:
        return any(entry.role == "user" for entry in self.entries)

    def keep(self, sources: set[str]) -> None:
        """Drop all but the user entries that come only from these."""
        self.entries = [
            entry
            for entry in self.entries
            if entry.role == "user" and sources.issuperset(entry.sources)
        ]
        self._open.clear()

    def take(self, body: str = "") -> list[Entry]:
        """Cut here. The providers in this plugin never send a task body."""
        body = body.strip()
        if body and not any(
            entry.role == "user" and entry.text.strip() == body
            for entry in self.entries
        ):
            self.entries.append(Entry("user", body, ()))
        taken, self.entries = self.entries, []
        self._open.clear()
        return taken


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


class VoiceWorker:
    """One provider session per process, opened and fed by the host."""

    timed = True  # whether captions and audio share a clock

    def __init__(self) -> None:
        self.ctx: Any = None
        self.config: dict = {}
        self._model: Any = None
        self._key = ""
        self._zh = True
        self._out: asyncio.Queue = asyncio.Queue()
        self._queued_audio = 0
        self._tasks: set[asyncio.Task] = set()
        self._muted = False
        self._generation = 0  # mutes so far, counted by the host as well
        # Input: the conversation since the last delegation.
        self._transcript = Transcript()
        self._replies: set[str] = set()
        self._typed: set[str] = set()  # typed sources in the transcript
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

    # What a provider defines

    def _build_model(self, params: dict) -> LiveModel:
        raise NotImplementedError

    def _heard(self, event: UserSpeechEvent) -> None:
        raise NotImplementedError

    def _delegate(self, event: Any) -> None:
        raise NotImplementedError

    def _failed(self, event: LiveErrorEvent) -> None:
        self._emit("notice", message=self._safe(event.message))

    def _on_other(self, event: rt.ModelEvent) -> None:
        """Handle an event that only this provider has."""

    # PluginProcess component contract

    def bind(self, ctx: Any) -> None:
        self.ctx = ctx
        for name in ("open", "audio", "text", "interrupt", "feedback"):
            ctx.peer.register_method("voice." + name, getattr(self, name))

    async def start(self, config: dict) -> None:
        self.config = dict(config or {})
        await self.ctx.set_state("ready")

    async def stop(self) -> None:
        # The process may be ended before the provider has said goodbye.
        self._end_recording()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        model, self._model = self._model, None
        if model is not None:
            await asyncio.gather(model.close(), return_exceptions=True)

    # Host to worker

    def _instructions(self, params: dict) -> str:
        context = json.dumps(
            {"history": params.get("history") or []},
            ensure_ascii=False,
        )
        return self._text("", "Respond in English. ") + _RULES + context

    async def open(self, params: dict, _request: Any = None) -> dict:
        if params.get("protocol") != PROTOCOL:
            raise RuntimeError("This Voice Chat needs a newer QwenPaw")
        self._key = params["api_key"]
        self._zh = params.get("language") != "en"
        try:
            self._model = self._build_model(params)
            await self._model.connect(self._instructions(params))
        except Exception as exc:
            raise RuntimeError(
                self._safe(exc) or "voice open failed",
            ) from None
        self._spawn(self._sender())
        self._spawn(self._read())
        if params.get("test_recording"):
            self._start_recording(params["test_recording"])
        return {
            "protocol": PROTOCOL,
            "text": self._model.supports_text_input,
            "standalone": True,  # feedback without a delegation
        }

    async def audio(self, params: dict, _request: Any = None) -> dict:
        if params.get("discard"):
            self._record(None)
            await self._mute()
            return {}
        pcm = base64.b64decode(params["pcm"])
        self._record(pcm)
        if self._muted:
            await self._unmute()
        await self._model.push_audio(pcm)
        return {}

    async def text(self, params: dict, _request: Any = None) -> dict:
        """Add typed text to the session, as appendText of Codex does.

        It is one more utterance of the user. It does not interrupt the voice
        model, which decides whether to delegate it.
        """
        text, ident = params["text"], new_id("event_")
        try:
            await self._model.push_text(text, event_id=ident)
        except TextRefused:
            return {"refused": True}
        self._add_typed(text, ident)
        return {}

    def _add_typed(self, text: str, ident: str) -> None:
        self._transcript.finish("user")  # never part of what was being said
        self._transcript.finish("user", text, ident)
        self._typed.add(ident)
        self._emit_final(ident, text, self._generation, typed=True)

    async def _mute(self) -> None:
        """Nothing said before this point can be delegated any more.

        Text that was typed is not from the microphone, so it still can.
        """
        self._transcript.keep(self._typed)
        self._phrase = ""
        self._generation += 1
        self._muted = True
        await self._model.mute()

    async def _unmute(self) -> None:
        self._muted = False
        await self._model.unmute()

    async def feedback(self, params: dict, _request: Any = None) -> dict:
        """Give the voice model what the chat has to say.

        It goes to the delegation in ``reply`` and to no other. The host may
        also name the ``first`` one of the run, which has no use here.
        """
        kind = params["kind"]
        if kind == "steered":
            return {}  # V3 acknowledges no delegation
        model, reply, text = self._model, params["reply"], params["text"]
        ident = new_id("event_")  # a receipt may name only this
        if kind == "standalone":
            reply = None
            await model.send_session_result(text, event_id=ident)
        elif kind == "question":
            await model.send_instruction(reply, text, event_id=ident)
        elif kind == "approval":
            await model.send_progress(reply, text, event_id=ident)
        else:
            await model.send_delegation_result(reply, text, event_id=ident)
        self._trace("feedback.sent", ref=reply, receipt=ident, phase=kind)
        return {}

    async def interrupt(self, _params: dict, _request: Any = None) -> dict:
        self._finish(interrupted=True)
        self._skip = True
        return {}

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

    def _record(self, pcm: bytes | None) -> None:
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
                self._recording.append(pcm)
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

    # Provider events

    async def _receive(self) -> None:
        async for event in self._model.events():
            if isinstance(event, rt.SessionEndedEvent):
                return
            try:
                self._on(event)
            except MALFORMED:
                logger.warning("voice: malformed provider event")

    def _on(self, event: rt.ModelEvent) -> None:
        if isinstance(event, UserSpeechEvent):
            self._heard(event)
        elif isinstance(event, SpokenTextEvent):
            if self.timed:
                self._caption_delta(event.delta, event.start_ms, event.end_ms)
            else:
                self._caption_delta(event.delta)
        elif isinstance(event, SpokenAudioEvent):
            self._play(event.pcm, event.end_ms if self.timed else None)
        elif isinstance(event, DelegationEvent):
            self._delegate(event)
        elif isinstance(event, LiveErrorEvent):
            self._failed(event)
        else:
            self._on_other(event)

    async def _read(self) -> None:
        try:
            await self._receive()
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("voice: provider lost (%s)", type(exc).__name__)
        self._emit(
            "error",
            message=self._text("实时语音连接已断开", "Voice connection lost"),
        )
        # The host hangs up on "failed". Let it receive the last words first.
        try:
            await asyncio.wait_for(self._out.join(), DRAIN_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("voice: the host did not take every event")
        # With a muted microphone there may be no next upload to fail.
        await self.ctx.set_state("failed")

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
        self._typed.clear()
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

    def _emit_final(
        self,
        turn: str,
        text: str,
        generation: int,
        **fields: Any,
    ) -> None:
        if text.strip():
            self._trace("input.final", ref=turn)
            self._emit(
                "input.final",
                turn=turn,
                text=text,
                generation=generation,
                **fields,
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
        if is_time(start) and start != self._phrase_start:
            self._transcript.finish("assistant")
            self._phrase_start, self._phrase = start, ""
        source = self._phrase = self._phrase or new_id("phrase_")
        self._transcript.add("assistant", delta, source)
        if is_time(start):
            self._item = self._items.setdefault(start, new_id("item_"))
        item = self._item = self._item or new_id("item_")
        if self._skip:
            return
        if is_time(start) and is_time(end):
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
        if self._clip and not audible and is_time(end):
            # Silence past the start of the next phrase is not of this one.
            if not self._ahead or end <= self._ahead[0].start:
                self._clock = end
        if self._silence >= SILENCE:
            # A caption without a segment is ahead of its audio. Keep it.
            if self._clip:
                self._finish()
            self._skip = False
            return
        if self._skip and is_time(end):
            self._spoken_end = end  # over as well, but not heard
        if self._skip or not (audible or self._clip):
            return
        if audible and is_time(end):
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

    # Worker to host

    def _emit(self, kind: str, **fields: Any) -> None:
        self._out.put_nowait({"type": kind, **fields})

    def _emit_audio(self, ident: str, pcm: bytes) -> bool:
        data = base64.b64encode(pcm).decode()
        if self._queued_audio + len(data) > MAX_QUEUED_AUDIO:
            return False
        self._queued_audio += len(data)
        self._emit("output.audio", id=ident, pcm=data)
        return True

    async def _sender(self) -> None:
        window = asyncio.Semaphore(WINDOW)
        while True:
            event = await self._out.get()
            await window.acquire()
            self._spawn(self._deliver(event, window))

    async def _deliver(self, event: dict, window: asyncio.Semaphore) -> None:
        try:
            await self.ctx.peer.call("host.event", event)
        except Exception:  # pylint: disable=broad-except
            logger.warning("voice: host.event %s failed", event["type"])
        finally:
            if event["type"] == "output.audio":
                self._queued_audio -= len(event["pcm"])
            self._out.task_done()
            window.release()

    # Helpers

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _text(self, zh: str, en: str) -> str:
        return zh if self._zh else en

    def _safe(self, value: Any) -> str:
        text = str(value or "")
        if self._key:
            text = text.replace(self._key, "***")
        return re.sub(r"(sk-|Bearer\s+)[^\s\"']+", r"\1***", text)[:200]
