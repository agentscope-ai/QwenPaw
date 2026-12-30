"""Private stdio transport to the macOS recorder bundled in the plugin ZIP."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import struct
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from .errors import RecordingProtocolError


_APP = Path(__file__).resolve().parents[1] / "macos/QwenPaw Recorder.app"
_EXECUTABLE = _APP / "Contents/MacOS/qwenpaw-recorder"
_MAX_FRAME = 64 * 1024


class EventStreamClient:
    def __init__(self, context):
        # Register before the recording service, so it can finish/cancel capture
        # while the helper is still alive during SDK cleanup (LIFO).
        self._resources = context.resources.child()
        self._storage = context.storage
        self._process_scope = None
        self._process = None
        self._writer = None
        self._reader = None
        self._read_transport = None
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
                    frame = struct.pack("<I", len(payload)) + payload
                    # Each control request fits in a pipe, with one in flight.
                    if self._writer.write(frame) != len(frame):
                        raise OSError("incomplete recorder request")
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
            async with asyncio.timeout(10):
                hello = await self._launch(staging)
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

    async def _launch(self, staging):
        # LaunchServices gives TCC the Recorder bundle as its responsible app.
        # open(1) passes stream paths to LaunchServices, not inherited FDs.
        with tempfile.TemporaryDirectory(prefix="qwenpaw-recorder-") as tmp:
            command = Path(tmp) / "commands"
            replies = Path(tmp) / "replies"
            os.mkfifo(command, 0o600)
            os.mkfifo(replies, 0o600)
            with ExitStack() as bootstrap:
                # Keep both FIFOs connectable until the app opens its own ends.
                command_guard = os.open(command, os.O_RDONLY | os.O_NONBLOCK)
                bootstrap.callback(os.close, command_guard)
                self._writer = os.fdopen(
                    os.open(command, os.O_WRONLY | os.O_NONBLOCK), "wb", 0
                )
                reply_pipe = os.fdopen(
                    os.open(replies, os.O_RDONLY | os.O_NONBLOCK), "rb", 0
                )
                try:
                    reply_guard = os.open(replies, os.O_WRONLY | os.O_NONBLOCK)
                    bootstrap.callback(os.close, reply_guard)
                    self._reader = asyncio.StreamReader()
                    protocol = asyncio.StreamReaderProtocol(self._reader)
                    loop = asyncio.get_running_loop()
                    self._read_transport, _ = await loop.connect_read_pipe(
                        lambda: protocol, reply_pipe
                    )
                except BaseException:
                    reply_pipe.close()
                    raise
                self._process = await self._process_scope.async_process(
                    [
                        "/usr/bin/open",
                        "-W",
                        "-n",
                        "-g",
                        "-a",
                        str(_APP),
                        "--stdin",
                        str(command),
                        "--stdout",
                        str(replies),
                        "--args",
                        str(staging),
                    ],
                    description="QwenPaw Recorder",
                )
                # After the handshake only already-open FDs survive; their
                # pathnames and the two bootstrap FDs disappear on return.
                return await self._read()

    async def _read(self):
        stream = self._reader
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
        if self._writer is not None:
            self._writer.close()  # EOF exits the app, including on host death.
            self._writer = None
        if self._read_transport is not None:
            self._read_transport.close()
            self._read_transport = self._reader = None
        try:
            if self._process is not None:
                # -W exits only after the launched app exits.
                await asyncio.wait_for(self._process.wait(), 5)
        finally:
            if self._process_scope is not None:
                await self._process_scope.close()
        self._process = self._process_scope = self._root = None
