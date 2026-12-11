# -*- coding: utf-8 -*-
"""Serve the Console's content-hashed bundles without per-chunk overhead."""

from __future__ import annotations

import os
import stat

import anyio
from starlette.datastructures import Headers
from starlette.responses import FileResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

# Larger files keep Starlette's chunked streaming to bound memory per request.
_WHOLE_FILE_LIMIT = 16 * 1024 * 1024


class ConsoleAssetFiles(StaticFiles):
    """``StaticFiles`` with a fast path for files directly in the directory.

    Vite writes every bundle directly into ``assets/``. For a plain GET of
    such a regular file, one ``lstat`` replaces the resolved-path lookup on a
    worker thread, and the body goes out in one message instead of 64 KiB
    chunks that each cross the HTTP middleware. Status and headers come from
    the inherited ``file_response``, so they match ``StaticFiles``. Symlinks,
    nested paths, ranges, HEAD and misses take the inherited path.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await self._whole_file_response(path, scope)
        if response is None:
            response = await super().get_response(path, scope)
        return response

    async def _whole_file_response(
        self,
        path: str,
        scope: Scope,
    ) -> Response | None:
        # Only a bare file name: no separator and, on Windows, no drive such
        # as ``D:name``, which ``os.path.join`` would resolve outside.
        if (
            scope["method"] != "GET"
            or os.path.basename(path) != path
            or "range" in Headers(scope=scope)
        ):
            return None
        full_path = os.path.join(self.directory, path)
        try:
            stat_result = os.lstat(full_path)
        except (OSError, ValueError):
            return None
        if (
            not stat.S_ISREG(stat_result.st_mode)
            or stat_result.st_size > _WHOLE_FILE_LIMIT
        ):
            return None
        response = self.file_response(full_path, stat_result, scope)
        if not isinstance(response, FileResponse):
            # 304 Not Modified, decided exactly as StaticFiles decides it.
            return response
        try:
            # One byte past the size detects a file that grew since lstat
            # without reading more than that into memory.
            body = await anyio.to_thread.run_sync(
                _read_bytes,
                full_path,
                stat_result.st_size + 1,
            )
        except OSError:
            body = None
        if body is None or len(body) != stat_result.st_size:
            # Unreadable or replaced while being read; StaticFiles decides.
            return None
        return _LoadedFileResponse(response, body)


class _LoadedFileResponse(Response):
    """Send a file already read into memory with its ``FileResponse`` headers."""

    def __init__(self, file_response: FileResponse, body: bytes) -> None:
        self.status_code = file_response.status_code
        self.background = None
        self.body = body
        self.raw_headers = file_response.raw_headers
        # FileResponse marks a body of at least one chunk as continuing, and
        # middleware that rewrites complete bodies (compression) relies on
        # that, so the first message carries the same flag.
        self._more_body = len(body) >= file_response.chunk_size

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": self.status_code,
                "headers": self.raw_headers,
            },
        )
        await send(
            {
                "type": "http.response.body",
                "body": self.body,
                "more_body": self._more_body,
            },
        )
        if self._more_body:
            await send({"type": "http.response.body", "body": b""})


def _read_bytes(path: str, limit: int) -> bytes:
    with open(path, "rb") as stream:
        return stream.read(limit)
