# -*- coding: utf-8 -*-
"""Async JSON-RPC client for the Codex app-server process."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import AsyncIterator
from typing import Any, Awaitable, Callable

from qwenpaw.plugins import SDKError

from .io_helpers import finish, run_io, stop_process
from .discovery import (
    CODEX_RUNTIME_NOT_FOUND,
    CodexBinaryResolution,
    resolve_codex_binary_info,
)

logger = logging.getLogger(__name__)

# Large ``thread/read`` responses exceed asyncio's 64 KiB default line limit.
_STDIO_STREAM_LIMIT_BYTES = 128 * 1024 * 1024

ServerRequestHandler = Callable[
    [dict[str, Any]],
    Awaitable[dict[str, Any]],
]


class CodexAppServerError(SDKError):
    """Raised when the Codex app-server cannot satisfy a request."""

    def __init__(self, message: str, *, rpc_code: int | None = None):
        super().__init__(message)
        self.rpc_code = rpc_code


class _Notifications(asyncio.Queue):
    """Ordered frames for one reader, ended by the connection's error.

    Unbounded, so a slow reader neither loses frames nor delays RPC replies.
    """

    async def get(self) -> dict[str, Any]:
        message = await super().get()
        if isinstance(message, CodexAppServerError):
            self.put_nowait(message)
            raise CodexAppServerError(str(message))
        return message


class CodexAppServerClient:
    """Own one Codex app-server subprocess and correlate JSON-RPC calls."""

    def __init__(
        self,
        binary: str | None = None,
        config_overrides: tuple[str, ...] = (),
        environment: dict[str, str] | None = None,
    ) -> None:
        self._binary = binary
        self._resolution: CodexBinaryResolution | None = None
        self.runtime_version: str | None = None
        self._config_overrides = config_overrides
        self._runtime_environment = dict(environment or {})
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._subscribers: set[_Notifications] = set()
        self._server_tasks: set[asyncio.Task] = set()
        self._request_id = 0
        self.thread_usage: dict[str, dict] = {}
        self._write_lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._server_request_handler: ServerRequestHandler | None = None

    @property
    def connected(self) -> bool:
        return (
            self._process is not None
            and self._process.returncode is None
            and self._reader_task is not None
            and not self._reader_task.done()
        )

    @property
    def installed(self) -> bool:
        """Return whether the configured executable can be found."""
        return self.binary_resolution is not None

    @property
    def binary_resolution(self) -> CodexBinaryResolution | None:
        """Return the current executable resolution and source."""
        return self._resolution

    async def resolve(self) -> CodexBinaryResolution | None:
        """Perform bounded discovery only at an actual operation boundary."""
        if self.connected:
            return self._resolution
        self.runtime_version = None
        self._resolution = await run_io(
            resolve_codex_binary_info,
            self._binary,
        )
        return self._resolution

    async def start(self) -> None:
        """Start and initialize the app-server once."""
        async with self._start_lock:
            if self._process is not None and self._process.returncode is None:
                if (
                    self._reader_task is not None
                    and not self._reader_task.done()
                ):
                    return
                await self.stop()
            resolution = await self.resolve()
            if resolution is None:
                raise CodexAppServerError(CODEX_RUNTIME_NOT_FOUND)
            launch = asyncio.create_task(
                asyncio.create_subprocess_exec(
                    str(resolution.path),
                    "app-server",
                    *[
                        item
                        for override in self._config_overrides
                        for item in ("-c", override)
                    ],
                    # The host schedules each chat turn. A native Goal can
                    # otherwise submit further work without a host request.
                    "-c",
                    "features.goals=false",
                    "--listen",
                    "stdio://",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env={**os.environ, **self._runtime_environment},
                    limit=_STDIO_STREAM_LIMIT_BYTES,
                ),
            )
            try:
                try:
                    self._process = await finish(launch)
                except OSError as exc:
                    raise CodexAppServerError(
                        f"Could not launch Codex app-server: {exc}. "
                        "Repair the plugin or configure a valid executable.",
                    ) from exc
                self._reader_task = asyncio.create_task(self._read_stdout())
                self._stderr_task = asyncio.create_task(self._read_stderr())
                info = await self.request(
                    "initialize",
                    {
                        "clientInfo": {
                            "name": "qwenpaw",
                            "title": "QwenPaw",
                            "version": "1",
                        },
                    },
                )
                # The handshake identifies the CLI actually serving this
                # connection. Do not launch a second binary to get its version.
                agent = (info or {}).get("userAgent", "")
                version = re.search(r"/(\d+\.\d+\.\d+[\w.+-]*)", agent or "")
                self.runtime_version = version[1] if version else None
                await self.notify("initialized", {})
            except BaseException:
                if (
                    self._process is None
                    and launch.done()
                    and not launch.cancelled()
                ):
                    try:
                        self._process = launch.result()
                    except Exception:
                        pass
                await finish(self.stop())
                raise

    async def configure_runtime(
        self,
        config_overrides: tuple[str, ...],
        environment: dict[str, str],
    ) -> bool:
        """Apply launch configuration, restarting a running process."""
        next_environment = dict(environment)
        if (
            self._config_overrides == config_overrides
            and self._runtime_environment == next_environment
        ):
            return False
        was_running = (
            self._process is not None and self._process.returncode is None
        )
        if was_running:
            await self.stop()
        self._config_overrides = config_overrides
        self._runtime_environment = next_environment
        return was_running

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        start_if_needed: bool = True,
    ) -> Any:
        """Send a request and await its correlated response."""
        if not self.connected:
            if not start_if_needed or method == "initialize":
                raise CodexAppServerError("Codex app-server is not running")
            await self.start()
        self._request_id += 1
        request_id = self._request_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._pending[request_id] = future
        try:
            await self._send(
                {
                    "method": method,
                    "id": request_id,
                    "params": params or {},
                },
            )
            return await future
        finally:
            self._pending.pop(request_id, None)

    async def notify(
        self,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> None:
        """Send a client notification."""
        await self._send({"method": method, "params": params or {}})

    async def notifications(self) -> AsyncIterator[dict[str, Any]]:
        """Yield notifications for one temporary subscriber."""
        queue = self.subscribe()
        try:
            while True:
                yield await queue.get()
        finally:
            self.unsubscribe(queue)

    def subscribe(self) -> _Notifications:
        """Register and return a notification queue."""
        queue = _Notifications()
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: _Notifications) -> None:
        """Remove a notification queue."""
        self._subscribers.discard(queue)

    def set_server_request_handler(
        self,
        handler: ServerRequestHandler | None,
    ) -> None:
        """Set the callback used for app-server approval requests."""
        self._server_request_handler = handler

    async def stop(self) -> None:
        """Reap the process, readers, callbacks and outstanding RPC futures."""
        await finish(self._stop())

    async def _stop(self):
        process = self._process
        if process is not None:
            await stop_process(process)
            self._process = None
        tasks = [
            task
            for task in (
                self._reader_task,
                self._stderr_task,
                *self._server_tasks,
            )
            if task is not None and task is not asyncio.current_task()
        ]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._reader_task = self._stderr_task = None
        self._server_tasks.clear()
        for queue in tuple(self._subscribers):
            queue.put_nowait(CodexAppServerError("Codex app-server stopped"))
        self._subscribers.clear()
        self._fail_pending(CodexAppServerError("Codex app-server stopped"))
        self._pending.clear()

    async def _send(self, payload: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise CodexAppServerError("Codex app-server stdin unavailable")
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        async with self._write_lock:
            process.stdin.write(data + b"\n")
            await process.stdin.drain()

    async def _read_stdout(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        error = CodexAppServerError("Codex app-server exited")
        try:
            while line := await process.stdout.readline():
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("Codex emitted invalid JSON")
                    continue
                await self._dispatch(message)
        except Exception as exc:  # pylint: disable=broad-except
            logger.exception("Codex app-server stdout reader failed")
            detail = str(exc).strip() or type(exc).__name__
            error = CodexAppServerError(
                f"Codex app-server output reader failed: {detail}",
            )
        finally:
            self._fail_pending(error)
            for queue in tuple(self._subscribers):
                queue.put_nowait(error)

    async def _read_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        while line := await process.stderr.readline():
            if line.strip():
                logger.debug("Codex app-server emitted stderr output")

    async def _dispatch(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if request_id is not None and "method" not in message:
            future = self._pending.get(request_id)
            if future is None or future.done():
                return
            if "error" in message:
                error = message["error"]
                detail = error.get("message", "Unknown error")
                future.set_exception(
                    CodexAppServerError(
                        str(detail),
                        rpc_code=error.get("code"),
                    ),
                )
            else:
                future.set_result(message.get("result"))
            return
        if request_id is not None and "method" in message:
            task = asyncio.create_task(self._handle_server_request(message))
            self._server_tasks.add(task)
            task.add_done_callback(self._server_request_done)
            return
        # A resume can report usage before the turn starts subscribing.
        if message.get("method") == "thread/tokenUsage/updated":
            params = message.get("params") or {}
            thread, usage = params.get("threadId"), params.get("tokenUsage")
            if isinstance(thread, str) and isinstance(usage, dict):
                self.thread_usage[thread] = usage
        for queue in tuple(self._subscribers):
            queue.put_nowait(message)

    def _server_request_done(self, task):
        self._server_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("Codex server request handler failed")

    async def _deny_server_request(self, request_id: Any) -> None:
        await self._send({"id": request_id, "result": {"decision": "decline"}})

    async def _handle_server_request(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        handler = self._server_request_handler
        if handler is None:
            await self._deny_server_request(request_id)
            return
        try:
            result = await handler(message)
        except Exception:
            logger.exception("Failed to handle Codex server request")
            result = {"decision": "decline"}
        await self._send({"id": request_id, "result": result})

    def _fail_pending(self, error: Exception) -> None:
        for future in tuple(self._pending.values()):
            if not future.done():
                future.set_exception(error)


__all__ = ["CodexAppServerClient", "CodexAppServerError"]
