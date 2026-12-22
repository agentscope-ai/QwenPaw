# -*- coding: utf-8 -*-
"""Provider socket and ordered host RPC shared by the voice workers."""

import asyncio
import base64
import json
import logging
import re
import uuid
from typing import Any

WINDOW = 8  # host.event calls in flight
MAX_QUEUED_AUDIO = 4_000_000

logger = logging.getLogger(__name__)


def new_id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:24]


class VoiceTransport:
    """One provider session per process, opened and fed by the host."""

    url = ""

    def __init__(self) -> None:
        self.ctx: Any = None
        self.config: dict = {}
        self._ws: Any = None
        self._key = ""
        self._zh = True
        self._send_lock = asyncio.Lock()
        self._out: asyncio.Queue = asyncio.Queue()
        self._queued_audio = 0
        self._tasks: set[asyncio.Task] = set()

    # PluginProcess component contract

    def bind(self, ctx: Any) -> None:
        self.ctx = ctx
        for name in ("open", "audio", "interrupt", "feedback"):
            ctx.peer.register_method("voice." + name, getattr(self, name))

    async def start(self, config: dict) -> None:
        self.config = dict(config or {})
        await self.ctx.set_state("ready")

    async def stop(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        ws, self._ws = self._ws, None
        if ws is not None:
            await asyncio.gather(ws.close(), return_exceptions=True)

    # Host to worker

    async def open(self, params: dict, _request: Any = None) -> dict:
        self._key = params["api_key"]
        self._zh = params.get("language") != "en"
        try:
            await self._connect(params)
        except Exception as exc:
            raise RuntimeError(
                self._safe(exc) or "voice open failed",
            ) from None
        self._spawn(self._sender())
        self._spawn(self._read())
        return {}

    async def _connect(self, params: dict) -> None:
        from websockets.asyncio.client import connect

        self._ws = await connect(
            self.config.get("url") or self.url,
            additional_headers={"Authorization": "Bearer " + self._key},
            open_timeout=12,
            close_timeout=1,
            max_size=2**23,
        )
        await self._handshake(params)

    async def _handshake(self, params: dict) -> None:
        raise NotImplementedError

    async def _expect_event(self, kind: str) -> dict:
        while True:
            event = json.loads(await asyncio.wait_for(self._ws.recv(), 12))
            if event.get("type") == "error":
                raise RuntimeError(self._error_text(event))
            if event.get("type") == kind:
                return event

    async def _send(self, kind: str, **fields: Any) -> None:
        event = {"type": kind, "event_id": new_id("event_"), **fields}
        async with self._send_lock:
            try:
                await self._ws.send(json.dumps(event, ensure_ascii=False))
            except Exception:  # pylint: disable=broad-except
                logger.warning("voice: provider send failed: %s", kind)
                raise ConnectionError("voice provider lost") from None

    async def _read_provider(self) -> None:
        async for raw in self._ws:
            try:
                await self._on(json.loads(raw))
            except (KeyError, TypeError, ValueError, AttributeError):
                logger.warning("voice: malformed provider event")

    async def _on(self, event: dict) -> None:
        raise NotImplementedError

    async def _read(self) -> None:
        try:
            await self._read_provider()
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("voice: provider lost (%s)", type(exc).__name__)
        self._emit(
            "error",
            message=self._text("实时语音连接已断开", "Voice connection lost"),
        )
        # With a muted microphone there may be no next upload to fail.
        await self.ctx.set_state("failed")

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
            window.release()

    # Helpers

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _text(self, zh: str, en: str) -> str:
        return zh if self._zh else en

    def _error_text(self, event: dict) -> str:
        error = event.get("error") or {}
        return self._safe(
            error.get("message") or error.get("code") or "voice service error",
        )

    def _safe(self, value: Any) -> str:
        text = str(value or "")
        if self._key:
            text = text.replace(self._key, "***")
        return re.sub(r"(sk-|Bearer\s+)[^\s\"']+", r"\1***", text)[:200]
