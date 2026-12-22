# -*- coding: utf-8 -*-
"""OpenAI GPT-Live through the AgentScope realtime client."""

import asyncio
import base64
from typing import Any

from agentscope import realtime as rt
from agentscope.credential import OpenAICredential

from live import LiveWorker
from worker import new_id

UTTERANCE_GAP = 0.6  # seconds without a delta that finish an utterance
SEGMENT_GAP = 0.65  # GPT-Live has no output-audio-done event
DELEGATION_LAG = 5000  # ms between the last transcript and its delegation


class _LiveModel(rt.OpenAILiveModel):
    async def control(self, kind: str, **fields: Any) -> None:
        """Send the few controls AgentScope 2.0.13 has no method for."""
        await self._send({"type": kind, **fields})


class OpenAILiveWorker(LiveWorker):
    def __init__(self) -> None:
        super().__init__()
        self._turn = ""
        self._words = ""
        self._last_end: float = -1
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
        await self._ws.connect(self._instructions(params))

    async def _push_audio(self, pcm: str) -> None:
        await self._ws.push_audio(base64.b64decode(pcm))

    async def _send(self, kind: str, **fields: Any) -> None:
        await self._ws.control(kind, **fields)

    async def _mute(self) -> None:
        if self._flush_timer:
            self._flush_timer.cancel()
        self._flush_timer, self._turn = None, ""
        await super()._mute()

    async def interrupt(self, _params: dict, _request: Any = None) -> dict:
        await super().interrupt(_params)
        await self._ws.interrupt_speech()
        return {}

    async def feedback(self, params: dict, _request: Any = None) -> dict:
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

    # GPT-Live transcribes word by word. Join the words of one utterance.

    def _flush(self) -> None:
        if self._flush_timer:
            self._flush_timer.cancel()
            self._flush_timer = None
            self._emit("input.final", turn=self._turn, text=self._words)

    def _transcript(self, event: Any) -> None:
        if self._muted or event.end_ms <= self._last_end:
            return
        if self._flush_timer:
            self._flush_timer.cancel()
        elif event.delta.strip():
            self._turn, self._words = new_id("asr_"), ""
        else:
            return
        self._last_end = event.end_ms
        self._words += event.delta
        self._flush_timer = asyncio.get_running_loop().call_later(
            UTTERANCE_GAP,
            self._flush,
        )

    async def _handoff(self, event: Any) -> None:
        reply = event.delegation_id
        if event.target != "client" or not reply or reply in self._seen:
            return
        # There is a timestamp but no verbatim source. Take only the latest
        # utterance, and let the host ask the user to confirm its text.
        lag = event.offset_ms - self._last_end
        if not self._turn or self._muted or not 0 <= lag <= DELEGATION_LAG:
            await self._reject(reply)
            return
        self._seen.append(reply)
        self._flush()
        self._emit("handoff", turns=[self._turn], reply=reply, verified=False)
        self._turn = ""

    async def _read_provider(self) -> None:
        async for event in self._ws.events():
            if isinstance(
                event,
                (rt.SessionEndedEvent, rt.SessionClosedEvent),
            ):
                return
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
                    self._transcript(event)
                elif not self._skip:
                    self._caption_delta(event.delta)
            elif isinstance(event, rt.DelegationCreatedEvent):
                await self._handoff(event)

    def _end_segment(self) -> None:
        self._finish()
        self._skip = False
