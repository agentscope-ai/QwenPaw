# -*- coding: utf-8 -*-
"""The full-duplex session that both providers share, and its events.

A provider module adds its wire differences as a LiveModel.
"""

import asyncio
import base64
import json
import logging
import math
import uuid
from abc import abstractmethod
from contextlib import suppress
from typing import Any, AsyncIterator

from agentscope import realtime as rt
from websockets.asyncio.client import connect
from websockets.exceptions import SecurityError
from websockets.uri import parse_uri

MALFORMED = (KeyError, TypeError, ValueError, AttributeError)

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


class Connector(connect):
    """Open the provider's socket, and follow redirects within its origin.

    websockets sends the headers again with every handshake, and the key
    is one of them.
    """

    def process_redirect(self, exc: Exception) -> Exception | str:
        target = super().process_redirect(exc)
        if isinstance(target, str):
            old, new = parse_uri(self.uri), parse_uri(target)
            if (old.secure, old.host, old.port) != (
                new.secure,
                new.host,
                new.port,
            ):
                return SecurityError("redirect to another origin refused")
        return target


class LiveModel(rt.RealtimeModelBase):
    """A full-duplex session with client delegation over one WebSocket.

    Both providers speak the same family of "session." events. Audio goes in
    and out all the time, so there are no turns to commit or to cancel.
    """

    supports_text_input = False
    interaction_mode = "full_duplex"

    started = ""  # the event that confirms the session
    start_timeout = 12.0  # to configure the session and see it confirmed
    websocket_options: dict[str, Any] = {}  # beyond the library's defaults
    unique_audio_ids = True  # whether a repeated ID marks replayed audio
    supports_session_results = False  # whether one needs no delegation

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._ws: Any = None
        self._ready = False
        self._send_lock = asyncio.Lock()
        self._seen: set[str] = set()

    @property
    def input_transcription_enabled(self) -> bool:
        return True

    async def push_text(self, text: str) -> None:
        # Required by RealtimeModelBase even with supports_text_input=False.
        raise NotImplementedError

    # What a provider defines

    @abstractmethod
    def _url(self) -> str:
        """The WebSocket address."""

    @abstractmethod
    def _start(self, instructions: str, history: list[dict]) -> dict:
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
    ) -> None:
        """Return a result of this delegation. The model may speak it."""

    async def send_session_result(
        self,
        content: str,
    ) -> None:
        """Return a result that belongs to no delegation, unmarked.

        Only if ``supports_session_results``.
        """
        raise NotImplementedError("A result needs a delegation.")

    @abstractmethod
    async def send_progress(
        self,
        delegation_id: str,
        content: str,
    ) -> None:
        """Say how a delegation is going, or what it is waiting for."""

    @abstractmethod
    async def send_instruction(
        self,
        delegation_id: str,
        content: str,
    ) -> None:
        """Tell the model how to go on with a delegation."""

    # Session

    async def connect(
        self,
        instructions: str,
        tools: list[dict] | None = None,
        *,
        history: list[dict] | None = None,
        **kwargs: Any,
    ) -> None:
        """Open the session. Tools are ignored, as the chat agent has them."""
        await self.close()
        self._seen.clear()
        # pylint: disable-next=no-member
        key = self.credential.api_key.get_secret_value()
        self._ws = await Connector(
            self._url(),
            additional_headers={"Authorization": "Bearer " + key},
            **self.websocket_options,
        )
        try:
            async with asyncio.timeout(self.start_timeout):
                await self._send(**self._start(instructions, history or []))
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
    def _error(data: dict) -> rt.ModelErrorEvent:
        error = data.get("error") or {}
        code = str(error.get("code") or "")
        return rt.ModelErrorEvent(
            code=code,
            message=str(error.get("message") or code or "voice service error"),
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
