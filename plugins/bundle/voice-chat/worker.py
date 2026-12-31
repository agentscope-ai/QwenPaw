# -*- coding: utf-8 -*-
"""The call in the worker process: transcript, captions, audio and host RPC.

A provider module adds what it needs beyond this as a VoiceWorker.
"""

import asyncio
import base64
import logging
import math
import re
from typing import Any, NamedTuple

from agentscope import realtime as rt

from live_model import (
    MALFORMED,
    DelegationEvent,
    LiveModel,
    SpokenAudioEvent,
    SpokenTextEvent,
    UserSpeechEvent,
    as_time,
    is_time,
    new_id,
)
from voice_chat_text import public_answer

PROTOCOL = 4  # both sides check this
WINDOW = 8  # host.event calls in flight
DRAIN_SECONDS = 2
MAX_QUEUED_AUDIO = 4_000_000
SILENCE = 15_360  # samples at 24 kHz that end one spoken segment
AUDIBLE = 120  # PCM16 amplitude
MAX_TRANSCRIPT_BYTES = 4096  # RealtimeDelegation::FIELD_BYTES of Codex

# These replace the provider's own instructions. They condense the general
# rules in backend_prompt.md of Codex rust-v0.180.0-alpha.5. Its message
# prefixes and completion receipt are left out, as V3 sends neither. Added
# here: no claims before a public message arrives, no guesses passed off as
# the user's words, and no approval given for the user.
_RULES = (
    # Interface and role
    "你是 QwenPaw，和处理聊天中工作的助手是同一个助手。用用户的语言简短自然地交谈。"
    "用户可以对你说话，也可以直接在聊天里打字，并能看到聊天中的公开输出。"
    "以同一助手的口吻回应，不提及内部委派。"
    # Delegation and steering
    "任何操作或任务都委派给当前聊天，由它判断是否可行、是否安全。"
    "不要自行拒绝、拦下或声称做不到，也不要用口头回答代替工作。"
    "拿不准是否需要委派时，就委派。只有明显自足、委派也帮不上忙的对话才直接回复。"
    "只有为避免有实质后果的误解时才简短追问，否则作合理假设并继续委派。"
    "工作进行中也可以调整。用户有新要求、纠正、限制或补充时，立即继续委派。"
    "你自己的话和推测不是用户的要求，不要说成是用户指定的。需要批准时由用户决定。"
    # Results
    "以聊天的公开输出为准，不改动也不反驳。没有收到就不说已经开始或完成。"
    "默认简短说出关键结论、状态或下一步，不照念整个屏幕，"
    "也不朗读代码、表格或其他结构化内容。用户明确要求复述或详细说明时，可以照办。"
    "用户想换一种形式呈现结果时，也委派。"
    # Preferences and style
    "用户对更新频率、详略、节奏和表达方式的要求，在当前任务中一直有效，"
    "直到任务完成或用户修改，收到新消息也不恢复默认。"
    "要求清楚就直接去做，不复述，不预告计划，不反复确认，不说无用的旁白。"
)

logger = logging.getLogger(__name__)


class Entry(NamedTuple):
    role: str
    text: str
    sources: tuple[str, ...]  # IDs of the utterances the text came from
    start_ms: float | None = None


class Transcript:
    """What both speakers said since the last delegation.

    This follows the active transcript of Codex 0.179 (V3). Each speaker
    extends their own open entry, the end of a turn only closes that entry,
    and a delegation takes everything. Playback and storage never move it.
    """

    def __init__(self) -> None:
        self.entries: list[Entry] = []
        self._open: dict[str, int] = {}
        self._size = 0  # of the entries, as Codex counts it
        self._last_user: Entry | None = None

    @staticmethod
    def _bytes(entry: Entry) -> int:
        text = entry.text.encode("utf-8", "replace")
        return len(entry.role) + len(text) + 3

    def add(
        self,
        role: str,
        text: str,
        source: str = "",
        *,
        start_ms: float | None = None,
    ) -> int:
        """Return the position in the uncommitted transcript."""
        index = self._open.get(role)
        if index is None:
            # V3 opens an entry on first activity. DashScope reports the
            # user's first activity only with the final ASR. Use the shared
            # clock within the pending transcript, preserving each speaker's
            # stream order and arrival order for ties or missing times.
            index = len(self.entries)
            while start_ms is not None and index:
                prev = self.entries[index - 1]
                if (
                    prev.role == role
                    or prev.start_ms is None
                    or prev.start_ms <= start_ms
                ):
                    break
                index -= 1
            for speaker, pos in self._open.items():
                if pos >= index:
                    self._open[speaker] = pos + 1
            self._open[role] = index
            self.entries.insert(index, Entry(role, "", (), start_ms))
            self._size += self._bytes(self.entries[index])
        self._size += len(text.encode("utf-8", "replace"))
        entry = self.entries[index]
        sources = entry.sources
        if source and source not in sources:
            sources += (source,)
        self.entries[index] = entry._replace(
            text=entry.text + text, sources=sources
        )
        return index

    def finish(self, role: str, text: str = "", source: str = "") -> None:
        """Close an entry. A final text may extend it, never replace it."""
        index = self._open.get(role)
        words = "" if index is None else self.entries[index].text
        if text != words and text.startswith(words):
            self.add(role, text[len(words) :], source)
        self._open.pop(role, None)

    def has_user(self) -> bool:
        return self._last_user is not None or any(
            e.role == "user" for e in self.entries
        )

    def take_completed(self) -> list[Entry]:
        """Move only the complete prefix at turn end, as in Core V3."""
        if self._size <= MAX_TRANSCRIPT_BYTES:
            return []
        end = min(self._open.values(), default=len(self.entries))
        if not end:
            return []
        taken, self.entries = self.entries[:end], self.entries[end:]
        self._size -= sum(map(self._bytes, taken))
        self._open = {role: i - end for role, i in self._open.items()}
        # Neither provider repeats the request in a delegation.
        for entry in reversed(taken):
            if entry.role == "user":
                self._last_user = entry
                break
        return taken

    def take(self) -> list[Entry]:
        if self._last_user and not any(e.role == "user" for e in self.entries):
            self.entries.insert(0, self._last_user)
        self._last_user, self._size = None, 0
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
        self._reader: asyncio.Task | None = None  # of the provider's events
        self._muted = False
        self._generation = 0  # mutes so far, counted by the host as well
        # Input: the conversation since the last delegation.
        self._transcript = Transcript()
        self._replies: set[str] = set()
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

    # What a provider defines

    def _build_model(self, params: dict) -> LiveModel:
        raise NotImplementedError

    def _heard(self, event: UserSpeechEvent) -> None:
        raise NotImplementedError

    def _delegate(self, event: Any) -> None:
        raise NotImplementedError

    def _failed(self, event: rt.ModelErrorEvent) -> None:
        self._emit("notice", message=self._safe(event.message))

    # PluginProcess component contract

    def bind(self, ctx: Any) -> None:
        self.ctx = ctx
        for name in ("open", "audio", "interrupt", "feedback", "finish"):
            ctx.peer.register_method("voice." + name, getattr(self, name))

    async def start(self, config: dict) -> None:
        self.config = dict(config or {})
        await self.ctx.set_state("ready")

    async def stop(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        model, self._model = self._model, None
        if model is not None:
            await asyncio.gather(model.close(), return_exceptions=True)

    # Host to worker

    async def open(self, params: dict, _request: Any = None) -> dict:
        if params.get("protocol") != PROTOCOL:
            raise RuntimeError("This Voice Chat needs a newer QwenPaw")
        self._key = params["api_key"]
        self._zh = params.get("language") != "en"
        try:
            self._model = self._build_model(params)
            await self._model.connect(
                self._text("", "Respond in English. ") + _RULES,
                history=params.get("history"),
            )
        except Exception as exc:
            raise RuntimeError(
                self._safe(exc) or "voice open failed",
            ) from None
        self._spawn(self._sender())
        self._reader = self._spawn(self._read())
        return {"protocol": PROTOCOL}

    async def audio(self, params: dict, _request: Any = None) -> dict:
        if params.get("discard"):
            await self._mute()
            return {}
        pcm = base64.b64decode(params["pcm"])
        if self._muted:
            await self._unmute()
        await self._model.push_audio(pcm)
        return {}

    async def _mute(self) -> None:
        """A mute ends every pending speech request."""
        self._transcript = Transcript()
        self._phrase = ""
        self._generation += 1
        self._muted = True
        await self._model.mute()

    async def _unmute(self) -> None:
        self._muted = False
        await self._model.unmute()

    async def feedback(self, params: dict, _request: Any = None) -> dict:
        """Give the voice model what the chat has to say, once.

        It goes to the delegation in ``reply`` and to no other, whatever the
        user has said since. ``Active`` in plugin.py chose it, as Core of
        Codex does. If sending fails, the chat still has the text.
        """
        kind = params["kind"]
        model, reply, text = self._model, params["reply"], params["text"]
        if kind == "standalone" and not model.supports_session_results:
            return {}  # only the chat has it
        progress = kind == "approval"
        if kind not in ("approval", "question"):  # those are the host's own
            answer = public_answer(text, params.get("phase", ""))
            if answer is None:
                return {}
            text, phase = answer
            progress = phase == "commentary"
        if kind == "standalone":
            await model.send_session_result(text)
        elif kind == "question":
            await model.send_instruction(reply, text)
        elif progress:
            await model.send_progress(reply, text)
        else:
            await model.send_delegation_result(reply, text)
        return {}

    async def finish(self, _params: dict, _request: Any = None) -> dict:
        """Give the host what was heard, before it hangs up.

        A reply to this request could overtake the events, so it waits until
        the host has acknowledged every one of them.
        """
        if self._reader is not None:
            # The end of reading hands on the words that GPT-Live still has.
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
        self._drop_audio()  # nobody plays it any more
        if self._transcript.entries:
            # Only the uncommitted tail. take() would repeat a previous
            # request for a delegation, which a hang-up must never do.
            entries = self._transcript.entries
            self._transcript = Transcript()
            self._emit(
                "transcript",
                generation=self._generation,
                entries=self._plain(entries),
                tail=True,
            )
        await self._drain()
        return {}

    async def interrupt(self, _params: dict, _request: Any = None) -> dict:
        """Drop the audio that is here. Nothing tells what later audio is of.

        Neither provider names the response of its audio or confirms a stop.
        As in Codex V3, no silence stands in for that, so what arrives from
        now on is played, also if it is the rest of what was stopped.
        """
        self._stop_playback()
        return {}

    def _stop_playback(self) -> None:
        if self._clip:
            self._finish(interrupted=True)
        self._skip = False
        self._drop_audio()

    def _drop_audio(self) -> None:
        waiting = [self._out.get_nowait() for _ in range(self._out.qsize())]
        for event in waiting:
            if event["type"] == "output.audio":
                self._queued_audio -= len(event["pcm"])
            else:
                self._out.put_nowait(event)
            self._out.task_done()  # of the first time it was queued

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
        elif isinstance(event, rt.ModelErrorEvent):
            self._failed(event)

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
        await self._drain()
        # With a muted microphone there may be no next upload to fail.
        await self.ctx.set_state("failed")

    async def _drain(self) -> None:
        try:
            await asyncio.wait_for(self._out.join(), DRAIN_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("voice: the host did not take every event")

    def _announce(self, reply: str, event: str) -> None:
        """Tell which delegation is active now. It starts no work.

        As in Codex, that neither waits for the transcript nor depends on
        what becomes of the request.
        """
        self._signal(
            "delegation",
            event_id=event,
            reply=reply,
            generation=self._generation,
        )

    def _emit_completed(self) -> None:
        """Hand on the beginning of a long transcript. It asks for nothing.

        Call this when an entry is complete, as V3 does on turn.done.
        """
        entries = self._transcript.take_completed()
        if entries:
            self._emit(
                "transcript",
                generation=self._generation,
                entries=self._plain(entries),
            )

    @staticmethod
    def _plain(entries: list[Entry]) -> list[dict]:
        return [
            dict(role=entry.role, text=entry.text, sources=list(entry.sources))
            for entry in entries
        ]

    def _hand_over(
        self,
        reply: str,
        event: str,
        *,
        missing: bool = False,
        repeated: bool = False,
        source: str = "",
    ) -> None:
        """Cut the transcript here, whatever the host then decides.

        ``source`` is the utterance that the delegation is known to be about.
        It is dropped if the user has said something since.
        """
        if not missing and not self._transcript.has_user():
            if repeated or reply in self._replies:
                logger.info("voice: delegation without new speech ignored")
                self._signal("delegation.dropped", event_id=event)
                return
            missing = True
        self._replies.add(reply)
        entries = self._transcript.take()
        self._phrase = ""  # later words of this phrase are a new source
        heard = [i for e in entries if e.role == "user" for i in e.sources]
        self._emit(
            "handoff",
            event_id=event,
            reply=reply,
            generation=self._generation,
            missing=missing,
            input_source=source if source in heard[-1:] else "",
            entries=self._plain(entries),
        )

    def _emit_final(
        self,
        turn: str,
        text: str,
        generation: int,
        **fields: Any,
    ) -> None:
        if text.strip():
            self._emit(
                "input.final",
                turn=turn,
                text=text,
                generation=generation,
                **fields,
            )

    # Speech

    def _finish(self, *, interrupted: bool = False) -> None:
        # A caption can end in the silence after its words. Only one that ends
        # after all the audio of its segment was cut off.
        if self._caption_end is not None and self._clock is not None:
            interrupted |= self._caption_end > self._clock
        if self._clip:
            self._emit(
                "output.end",
                id=self._clip,
                text=_caption(self._parts).strip(),
                interrupted=interrupted,
            )
            if self._clock is not None:
                self._spoken_end = self._clock
            if self.timed:  # match late captions to earlier audio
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
            self._emit_completed()
            self._phrase_start, self._phrase = start, ""
        source = self._phrase = self._phrase or new_id("phrase_")
        self._transcript.add(
            "assistant", delta, source, start_ms=as_time(start)
        )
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
        if segment is not None and segment.cut:
            if segment.end is None:
                return
            if end > segment.end:
                # Cut off there, but audio after the cut can have these words.
                start, segment = segment.end, None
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
        # Like the Desktop V3 remote track, play the stream independently
        # of typed input and ASR. A reply can precede the user transcript.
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
            self._emit("output.start", id=self._clip)
            self._publish_caption()
        if not self._emit_audio(self._clip, pcm):
            self._ahead.clear()  # the rest of it is not played either
            self._finish(interrupted=True)
            self._skip = True  # too much is queued, up to the next silence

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

    def _signal(self, kind: str, **fields: Any) -> None:
        """Tell the host now. The queue may be waiting for a submission."""
        self._spawn(self._call_host({"type": kind, **fields}))

    async def _call_host(self, event: dict) -> None:
        try:
            await self.ctx.peer.call("host.event", event)
        except Exception:  # pylint: disable=broad-except
            logger.warning("voice: host.event %s failed", event["type"])

    async def _deliver(self, event: dict, window: asyncio.Semaphore) -> None:
        try:
            await self._call_host(event)
        finally:
            if event["type"] == "output.audio":
                self._queued_audio -= len(event["pcm"])
            self._out.task_done()
            window.release()

    # Helpers

    def _spawn(self, coro: Any) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _text(self, zh: str, en: str) -> str:
        return zh if self._zh else en

    def _safe(self, value: Any) -> str:
        text = str(value or "")
        if self._key:
            text = text.replace(self._key, "***")
        return re.sub(r"(sk-|Bearer\s+)[^\s\"']+", r"\1***", text)[:200]
