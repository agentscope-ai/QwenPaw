# -*- coding: utf-8 -*-
"""Own one LaunchServices helper and its authenticated local connection."""

import asyncio
import ctypes
import hmac
import json
import os
import secrets
import struct
import tempfile
from contextlib import suppress
from pathlib import Path

BUNDLE = Path(__file__).resolve().parents[1] / "native/QwenPaw PawLive.app"
EXECUTABLE = Path("Contents/MacOS/qwenpaw-pawlive-helper")
MAX_FRAME = 4 * 1024 * 1024


class NativeError(Exception):
    """An error returned by the native runtime or its local connection."""


async def _read(reader: asyncio.StreamReader) -> dict:
    (size,) = struct.unpack("!I", await reader.readexactly(4))
    if not 0 < size <= MAX_FRAME:
        raise NativeError("invalid_native_response")
    value = json.loads(await reader.readexactly(size))
    if not isinstance(value, dict):
        raise NativeError("invalid_native_response")
    return value


def _peer_is_helper(writer: asyncio.StreamWriter, executable: Path) -> bool:
    sock = writer.get_extra_info("socket")
    # Darwin SOL_LOCAL / LOCAL_PEERPID. Use the kernel's PID, not a PID
    # supplied in the handshake.
    (pid,) = struct.unpack("i", sock.getsockopt(0, 2, 4))
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
    path = ctypes.create_string_buffer(4096)
    return libproc.proc_pidpath(pid, path, len(path)) > 0 and (
        Path(os.fsdecode(path.value)).resolve() == executable.resolve()
    )


class Client:
    def __init__(self) -> None:
        self.closed = False
        self._writer = None
        self._process = None
        self._next_id = 0

    async def start(self) -> None:
        try:
            await self._connect()
        except NativeError as exc:
            if self.closed or str(exc) != "pawlive_helper_unavailable":
                raise
            await self._close_process()
            await self._connect()

    async def _connect(self) -> None:
        if self.closed:
            raise NativeError("pawlive_stopped")
        if not (BUNDLE / EXECUTABLE).is_file():
            raise NativeError("pawlive_helper_missing")
        token = secrets.token_hex(32)
        loop = asyncio.get_running_loop()
        ready = loop.create_future()
        pending = set()

        async def accept(reader, writer):
            pending.add(writer)
            try:
                hello = await asyncio.wait_for(_read(reader), 2)
                supplied = hello.get("token")
                if (
                    not ready.done()
                    and not self.closed
                    and isinstance(supplied, str)
                    and supplied.isascii()
                    and hmac.compare_digest(token, supplied)
                    and _peer_is_helper(writer, BUNDLE / EXECUTABLE)
                ):
                    if hello.get("protocol") != 7:
                        ready.set_exception(NativeError("protocol_mismatch"))
                        return
                    self._reader, self._writer = reader, writer
                    ready.set_result(None)
                    return
            except (
                OSError,
                ValueError,
                NativeError,
                asyncio.IncompleteReadError,
                TimeoutError,
            ):
                pass
            finally:
                pending.discard(writer)
                if writer is not self._writer:
                    writer.close()

        try:
            with tempfile.TemporaryDirectory(
                prefix="pl-",
                dir="/tmp",
            ) as directory:
                socket_path = str(Path(directory) / "control")
                server = await asyncio.start_unix_server(accept, socket_path)
                try:
                    self._process = await asyncio.create_subprocess_exec(
                        "/usr/bin/open",
                        "-g",
                        "-n",
                        "-W",
                        str(BUNDLE),
                        "--args",
                        socket_path,
                        env={"QWENPAW_PAWLIVE_CAPABILITY": token},
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    if self.closed:
                        await self.close()
                        raise NativeError("pawlive_stopped")
                    exited = asyncio.create_task(self._process.wait())
                    try:
                        done, _ = await asyncio.wait(
                            (ready, exited),
                            timeout=10,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if ready not in done:
                            raise NativeError("pawlive_helper_unavailable")
                        ready.result()
                    finally:
                        exited.cancel()
                finally:
                    # Keep the authenticated transport open across requests.
                    # On 3.12+ wait_closed() also waits for accepted clients.
                    server.close()
        finally:
            ready.cancel()
            for writer in pending:
                writer.close()

    def _write(self, request_id: int, method: str, params: dict) -> None:
        writer = self._writer
        if self.closed or writer is None or writer.is_closing():
            raise NativeError("pawlive_helper_unavailable")
        payload = json.dumps(
            {"id": request_id, "method": method, "params": params},
            ensure_ascii=False,
        ).encode()
        if len(payload) > MAX_FRAME:
            raise NativeError("invalid_action")
        writer.write(struct.pack("!I", len(payload)) + payload)

    def advance_local(self, version: int) -> None:
        try:
            self._write(0, "advance_local", {"version": version})
        except (OSError, NativeError) as exc:
            if self._writer is not None:
                self._writer.close()
            raise NativeError("native_connection_lost") from exc

    async def request(self, method: str, **params) -> dict:
        self._next_id += 1
        request_id = self._next_id
        try:
            timeout = {"begin_input": 60, "open_and_bind": 20}.get(method, 12)
            async with asyncio.timeout(timeout):
                self._write(request_id, method, params)
                await self._writer.drain()
                result = await _read(self._reader)
        except (
            OSError,
            ValueError,
            asyncio.IncompleteReadError,
            TimeoutError,
        ) as exc:
            raise NativeError("native_connection_lost") from exc
        if result.get("id") != request_id:
            raise NativeError("invalid_native_response")
        if "error" in result:
            raise NativeError(str(result["error"]))
        data = result.get("result")
        if not isinstance(data, dict):
            raise NativeError("invalid_native_response")
        return data

    async def close(self) -> None:
        self.closed = True
        if self._writer is not None:
            self._writer.transport.abort()
        await self._close_process()

    async def _close_process(self) -> None:
        process = self._process
        if process is not None and process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), 2)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 2)
                    return
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                await process.wait()
