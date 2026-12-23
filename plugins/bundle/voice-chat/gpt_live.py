# -*- coding: utf-8 -*-
"""OpenAI GPT-Live through the AgentScope realtime client."""

import asyncio
import base64
import logging
from typing import Any

from agentscope import realtime as rt
from agentscope.credential import OpenAICredential

from live import LiveWorker
from worker import new_id

logger = logging.getLogger(__name__)

UTTERANCE_GAP = 0.6  # seconds without a delta that finish an utterance
SEGMENT_GAP = 0.65  # GPT-Live has no output-audio-done event


class _LiveModel(rt.OpenAILiveModel):
    seen: set[str]

    def _parse(self, data: dict) -> Any:
        # AgentScope drops the event ID, so replays have to stop here.
        ident = data.get("event_id")
        if ident:
            if ident in self.seen:
                return None
            self.seen.add(ident)
        return super()._parse(data)

    async def control(self, kind: str, **fields: Any) -> None:
        """Send the few controls AgentScope 2.0.13 has no method for."""
        await self._send({"type": kind, **fields})


class OpenAILiveWorker(LiveWorker):
    def __init__(self) -> None:
        super().__init__()
        self._turn = ""
        self._words = ""
        self._flush_timer: asyncio.TimerHandle | None = None
        self._segment_timer: asyncio.TimerHandle | None = None

    async def _connect(self, params: dict) -> None:
        name = params["model"]
        self._ws = _LiveModel(
            model=name,
            credential=OpenAICredential(
                api_key=self._key,
                base_url=self.config["url"],
            ),
            model_card=rt.RealtimeModelCard(
                name=name,
                label=name,
                input_sample_rate=24000,
                interaction_mode="full_duplex",
                delegation_backend="session_chat",
            ),
        )
        self._ws.seen = self._seen
        await self._ws.connect(self._instructions(params))

    async def _push_audio(self, pcm: str) -> None:
        await self._ws.push_audio(base64.b64decode(pcm))

    async def _send(self, kind: str, **fields: Any) -> None:
        await self._ws.control(kind, **fields)

    async def _mute(self) -> None:
        self._flush()
        await super()._mute()

    async def _unmute(self) -> None:
        self._flush()
        await super()._unmute()

    async def interrupt(self, _params: dict, _request: Any = None) -> dict:
        await super().interrupt(_params)
        await self._ws.interrupt_speech()
        return {}

    async def feedback(self, params: dict, _request: Any = None) -> dict:
        if params["kind"] == "steered":
            return {}  # only DashScope wants an answer to each delegation
        if params["kind"] == "question":
            await self._send(
                "session.instructions.append",
                delegation_id=params["reply"],
                content=params["text"],
            )
        else:
            await self._ws.send_delegation_result(
                params["reply"],
                params["text"],
            )
        return {}

    # GPT-Live transcribes word by word. Join the words of one utterance for
    # the subtitles and the chat. A delegation never waits for its end.

    def _flush(self) -> None:
        if self._flush_timer:
            self._flush_timer.cancel()
            self._flush_timer = None
        # Words that arrive while muted were said before. They are a record.
        generation = self._generation - self._muted
        self._emit_final(self._turn, self._words, generation)
        self._turn = self._words = ""

    def _words_heard(self, delta: str) -> None:
        if not (self._turn or delta.strip()):
            return
        if self._flush_timer:
            self._flush_timer.cancel()
        self._turn = self._turn or new_id("asr_")
        self._words += delta
        if not self._muted:
            self._transcript.add("user", delta, self._turn)
        self._flush_timer = asyncio.get_running_loop().call_later(
            UTTERANCE_GAP,
            self._flush,
        )

    def _handoff(self, event: Any) -> None:
        reply = event.delegation_id
        if event.target != "client" or not reply:
            return
        if self._muted:
            logger.info("voice: delegation from before the mute ignored")
            return
        # The event has no text and its offset names no utterance. Hand over
        # the words that are here. Later ones belong to the next delegation.
        self._flush()
        self._hand_over(reply, new_id("event_"))

    async def _read_provider(self) -> None:
        try:
            async for event in self._ws.events():
                if isinstance(
                    event,
                    (rt.SessionEndedEvent, rt.SessionClosedEvent),
                ):
                    return
                self._observe(event)
        finally:
            self._flush()

    def _observe(self, event: Any) -> None:
        if isinstance(event, rt.ModelErrorEvent):
            self._emit("notice", message=self._safe(event.message))
        elif isinstance(event, rt.TimelineAudioDeltaEvent):
            self._play(event.pcm)
            if self._segment_timer:
                self._segment_timer.cancel()
            self._segment_timer = asyncio.get_running_loop().call_later(
                SEGMENT_GAP,
                self._end_segment,
            )
        elif isinstance(event, rt.TimelineTranscriptDeltaEvent):
            if event.role == "user":
                self._words_heard(event.delta)
            else:
                self._caption_delta(event.delta)
        elif isinstance(event, rt.DelegationCreatedEvent):
            self._handoff(event)

    def _end_segment(self) -> None:
        self._finish()
        self._skip = False
