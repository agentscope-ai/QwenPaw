# -*- coding: utf-8 -*-
"""OpenAI GPT-Live."""

import asyncio
import json
import logging
from typing import Any

from agentscope import realtime as rt
from agentscope.credential import OpenAICredential

from live_model import (
    DelegationEvent,
    LiveModel,
    UserSpeechEvent,
    as_id,
    new_id,
)
from worker import VoiceWorker

logger = logging.getLogger(__name__)

UTTERANCE_GAP = 0.6  # seconds without a delta that finish an utterance
SEGMENT_GAP = 0.65  # GPT-Live has no output-audio-done event
# The host gives the worker two seconds to stop, and then ends it. This and
# ``close_timeout`` below fit in, so that the connection closes properly.
CLOSE_SECONDS = 1.5  # for the service to confirm the end of a session
MAX_COMMENTARY_CHARS = 400


def _chunks(content: str) -> list[str]:
    """Split a result below the limit of an append, at spaces if possible."""
    rest, chunks = content.strip(), []
    while len(rest) > MAX_COMMENTARY_CHARS:
        cut = rest.rfind(" ", 0, MAX_COMMENTARY_CHARS + 1)
        if cut < MAX_COMMENTARY_CHARS // 2:
            cut = MAX_COMMENTARY_CHARS
        chunks.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return [*chunks, rest] if rest else chunks


class GPTLiveModel(LiveModel):
    type = "openai_live"
    started = "session.started"
    start_timeout = 15.0
    websocket_options = {"close_timeout": 0.3}
    supports_session_results = True

    def _url(self) -> str:
        base = self.credential.base_url or "https://api.openai.com/v1"
        return base.rstrip("/").replace("http", "ws", 1) + "/live/sessions"

    def _start(self, instructions: str, history: list[dict]) -> dict:
        return {
            "type": "session.start",
            "event_id": new_id("event_"),
            "session": {
                "model": self.model,
                "instructions": instructions,
                "input": [
                    {
                        "type": "message",
                        "role": item["role"],
                        "content": [
                            {
                                "type": "output_text"
                                if item["role"] == "assistant"
                                else "input_text",
                                "text": item["content"],
                            },
                        ],
                    }
                    for item in history
                ],
                "audio": {
                    "format": {
                        "type": "audio/pcm",
                        "rate": self.input_sample_rate,
                    },
                    "output": {"voice": "marin"},
                },
                "delegation": {"type": "client"},
                "store": False,
            },
        }

    async def _finalize(self) -> None:
        """Let the service settle the usage before the connection ends."""
        try:
            async with asyncio.timeout(CLOSE_SECONDS):
                await self._send("session.close")
                async for raw in self._ws:
                    if json.loads(raw).get("type") == "session.closed":
                        return
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(
                "voice: session close not confirmed (%s)",
                type(exc).__name__,
            )

    def _parse(self, data: dict) -> rt.ModelEvent | None:
        if str(data.get("type")).endswith(".delta") and not data.get("delta"):
            return None
        return super()._parse(data)

    def _parse_other(self, data: dict) -> rt.ModelEvent | None:
        if data.get("type") != "session.delegation.created":
            return None
        delegation = data.get("delegation") or {}
        reply = as_id(delegation.get("id"))
        if delegation.get("target") != "client" or not reply:
            return None
        return DelegationEvent(
            delegation_id=reply,
            event_id=as_id(data.get("event_id")),
        )

    async def send_delegation_result(
        self,
        delegation_id: str,
        content: str,
    ) -> None:
        if not delegation_id:
            raise ValueError("A delegation ID is required")
        await self._commentary(delegation_id, content)

    async def send_session_result(
        self,
        content: str,
    ) -> None:
        """Return a result without a delegation, for which the ID is null."""
        await self._commentary(None, content)

    async def send_progress(
        self,
        delegation_id: str,
        content: str,
    ) -> None:
        await self._commentary(delegation_id, content)

    async def send_instruction(
        self,
        delegation_id: str,
        content: str,
    ) -> None:
        await self.append(
            "instructions",
            content,
            event_id=new_id("event_"),
            delegation_id=delegation_id,
        )

    async def _commentary(
        self,
        delegation_id: str | None,
        content: str,
    ) -> None:
        for chunk in _chunks(content):
            await self.append(
                "commentary",
                chunk,
                event_id=new_id("event_"),
                delegation_id=delegation_id,
            )

    async def interrupt_speech(self) -> None:
        """Stop speaking. Work that was delegated goes on."""
        await self.append(
            "instructions",
            "Stop speaking now and listen to the user.",
            event_id=new_id("event_"),
            delegation_id=None,
        )


class OpenAILiveWorker(VoiceWorker):
    timed = False  # the audio has no end time to compare captions with

    def __init__(self) -> None:
        super().__init__()
        self._turn = ""
        self._words = ""
        self._heard_in = 0  # the generation that these words belong to
        # Where the latest words end, and up to where words are known to
        # be from before the latest mute. Its own time is not known.
        self._end: float = -1
        self._muted_end: float = -1
        self._flush_timer: asyncio.TimerHandle | None = None
        self._segment_timer: asyncio.TimerHandle | None = None

    def _build_model(self, params: dict) -> GPTLiveModel:
        name = params["model"]
        return GPTLiveModel(
            model=name,
            credential=OpenAICredential(
                api_key=self._key,
                base_url=self.config["url"],
            ),
            model_card=rt.RealtimeModelCard(
                name=name,
                label=name,
                input_sample_rate=24000,
                output_sample_rate=24000,
            ),
        )

    async def _mute(self) -> None:
        self._publish_words()
        await super()._mute()

    async def _unmute(self) -> None:
        self._publish_words()
        # No audio was sent while muted, so all words so far are older.
        self._muted_end = self._end
        await super()._unmute()

    async def interrupt(self, _params: dict, _request: Any = None) -> dict:
        await super().interrupt(_params)
        await self._model.interrupt_speech()
        return {}

    # GPT-Live transcribes word by word. Join the words of one utterance for
    # the subtitles and the chat. A delegation never waits for its end.

    def _publish_words(self) -> None:
        if self._flush_timer:
            self._flush_timer.cancel()
            self._flush_timer = None
        # Old words can come while the microphone is on, so the words keep
        # the generation that they were heard in.
        self._emit_final(self._turn, self._words, self._heard_in)
        self._turn = self._words = ""

    def _flush(self) -> None:
        """End an utterance in both chat and the delegation transcript."""
        self._publish_words()
        self._transcript.finish("user")
        self._emit_completed()

    def _flush_later(self) -> None:
        self._flush_timer = asyncio.get_running_loop().call_later(
            UTTERANCE_GAP,
            self._flush,
        )

    def _heard(self, event: UserSpeechEvent) -> None:
        delta, end = event.text, event.end_ms
        if end is not None:
            self._end = max(self._end, end)
        if not (self._turn or delta.strip()):
            return
        # Words that arrive while muted were said before. So were words
        # that end no later than some that were here when the microphone
        # came on again. They are a record, apart from what is said now.
        # Later words of old speech cannot be told from new speech.
        old = self._muted or (end is not None and end <= self._muted_end)
        generation = self._generation - old
        if self._turn and generation != self._heard_in:
            # A late word from before mute splits display rows, not the
            # current utterance in the provider transcript.
            self._publish_words()
        if self._flush_timer:
            self._flush_timer.cancel()
        self._turn = self._turn or new_id("asr_")
        self._heard_in = generation
        self._words += delta
        if not old:
            self._transcript.add("user", delta, self._turn)
        self._flush_later()

    def _delegate(self, event: DelegationEvent) -> None:
        if self._muted:
            logger.info("voice: delegation from before the mute ignored")
            return
        ident = event.event_id or new_id("event_")
        self._announce(event.delegation_id, ident)
        # The event has no text and its offset names no utterance. Hand over
        # the words that are here. Later ones belong to the next delegation.
        self._flush()
        self._hand_over(event.delegation_id, ident)

    async def _receive(self) -> None:
        try:
            await super()._receive()
        finally:
            self._flush()

    def _play(self, pcm: bytes, end: Any = None) -> None:
        super()._play(pcm, end)
        if self._segment_timer:
            self._segment_timer.cancel()
        self._segment_timer = asyncio.get_running_loop().call_later(
            SEGMENT_GAP,
            self._end_segment,
        )

    def _end_segment(self) -> None:
        self._finish()
        self._transcript.finish("assistant")
        self._emit_completed()
        self._skip = False  # after too much audio was queued
