"""Private stdio transport to the macOS recorder bundled in the plugin ZIP."""

from __future__ import annotations

import asyncio
import json
import stat
import struct
import sys
from pathlib import Path
from uuid import uuid4

from .errors import RecordingProtocolError


_EXECUTABLE = (
    Path(__file__).resolve().parents[1]
    / "macos/QwenPaw Recorder.app/Contents/MacOS/qwenpaw-recorder"
)
_MAX_FRAME = 64 * 1024


class EventStreamClient:
    def __init__(self, context):
        # Register before the recording service, so it can finish/cancel capture
        # while the helper is still alive during SDK cleanup (LIFO).
        self._resources = context.resources.child()
        self._storage = context.storage
        self._process_scope = None
        self._process = None
        self._root = None
        self._lock = asyncio.Lock()

    @property
    def artifact_root(self) -> Path:
        if self._root is None:
            raise RecordingProtocolError("recording_helper_disconnected")
        return self._root

    async def available(self) -> bool:
        async with self._lock:
            try:
                await self._connect()
                return True
            except RecordingProtocolError:
                return False

    async def status(self, *, recording_id=None):
        params = {"recording_id": recording_id} if recording_id else {}
        return await self.request("event_stream.status", params)

    async def request(self, method, params=None, *, timeout=10):
        async with self._lock:
            if method in {"event_stream.cancel", "event_stream.release"}:
                if (
                    self._process is None
                    or self._process.returncode is not None
                ):
                    raise RecordingProtocolError(
                        "recording_helper_disconnected"
                    )
            else:
                await self._connect()
            request_id = uuid4().hex
            payload = json.dumps(
                {
                    "protocol_version": 2,
                    "request_id": request_id,
                    "method": method,
                    "params": params or {},
                }
            ).encode("utf-8")
            try:
                async with asyncio.timeout(timeout):
                    self._process.stdin.write(
                        struct.pack("<I", len(payload)) + payload
                    )
                    await self._process.stdin.drain()
                    response = await self._read()
                if response.get("request_id") != request_id:
                    raise ValueError("unexpected response ID")
            except asyncio.CancelledError:
                await self._close_locked()
                raise
            except (OSError, EOFError, TimeoutError, ValueError) as exc:
                await self._close_locked()
                raise RecordingProtocolError(
                    "recording_helper_disconnected"
                ) from exc
            if error := response.get("error"):
                raise RecordingProtocolError(
                    f"{error['code']}:{error['message']}"
                )
            if not isinstance(response.get("result"), dict):
                raise RecordingProtocolError("invalid_recording_response")
            return response["result"]

    async def _connect(self):
        if self._process is not None and self._process.returncode is None:
            return
        await self._close_locked()
        if sys.platform != "darwin":
            raise RecordingProtocolError("recording_platform_unsupported")

        def prepare():
            # The stock ZIP installer does not preserve POSIX execute bits.
            mode = _EXECUTABLE.stat().st_mode
            if not mode & stat.S_IXUSR:
                _EXECUTABLE.chmod(mode | stat.S_IXUSR)
            return self._storage.path("recorder/staging").resolve()

        try:
            staging = await self._resources.run_sync(prepare)
            self._process_scope = self._resources.child()
            self._process = await self._process_scope.async_process(
                [str(_EXECUTABLE), str(staging)],
                description="QwenPaw Recorder",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
            async with asyncio.timeout(10):
                hello = await self._read()
            root = Path(hello["artifact_root"])
            if (
                hello.get("protocol_version") != 2
                or hello.get("event_stream") != 1
                or hello.get("available") is not True
                or not root.is_absolute()
                or root.parent != staging
                or root.resolve() != root
            ):
                raise ValueError("invalid recorder handshake")
            self._root = root
        except asyncio.CancelledError:
            await self._close_locked()
            raise
        except (
            OSError,
            EOFError,
            TimeoutError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            await self._close_locked()
            raise RecordingProtocolError(
                "recording_helper_unavailable"
            ) from exc

    async def _read(self):
        stream = self._process.stdout
        (length,) = struct.unpack("<I", await stream.readexactly(4))
        if not 0 < length <= _MAX_FRAME:
            raise ValueError("invalid recorder frame")
        data = json.loads(await stream.readexactly(length))
        if not isinstance(data, dict):
            raise ValueError("invalid recorder response")
        return data

    async def close(self):
        async with self._lock:
            await self._close_locked()

    async def _close_locked(self):
        if self._process is not None:
            self._process.stdin.close()
        if self._process_scope is not None:
            await self._process_scope.close()
        self._process = self._process_scope = self._root = None
