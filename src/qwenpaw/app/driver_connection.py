# -*- coding: utf-8 -*-
"""Workspace-local connection attempts, independent of runtime reclamation."""

from __future__ import annotations

import asyncio

import httpx

from ..drivers.errors import CredentialNotFoundError, OAuthRequiredError


def connection_error_code(exc: Exception) -> str:
    """Expose only known categories, never URLs or exception messages."""
    # The MCP 1.0 plugin converts the final handshake 401 to RuntimeError.
    if isinstance(exc, RuntimeError) and (
        "requires OAuth authorization (HTTP 401)" in str(exc)
        or "requires OAuth authorization: HTTP 401" in str(exc)
    ):
        return "authentication"
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    else:
        status = getattr(exc, "status_code", None)
    if status in (401, 403) or isinstance(
        exc,
        (CredentialNotFoundError, OAuthRequiredError),
    ):
        return "authentication"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(exc, (httpx.TransportError, ConnectionError)):
        return "network"
    if isinstance(exc, FileNotFoundError):
        return "command"
    return "connection_failed"


class DriverConnection:
    """Only the latest attempt for a source may affect its visible state."""

    def __init__(self, workspace, name: str):
        self.name = name
        self.error: str | None = None
        self.finished = asyncio.Event()
        # Wake tool queries on completion or replacement.
        self.changed = asyncio.Event()
        self._attempts = workspace.driver_connections
        previous = self._attempts.get(name)
        self._attempts[name] = self
        if previous is not None:
            previous.changed.set()

    async def run(self, operation):
        try:
            return await operation
        except Exception as exc:
            self.error = connection_error_code(exc)
            raise
        finally:
            self.finished.set()
            self.changed.set()
            if not self.error and self._attempts.get(self.name) is self:
                self._attempts.pop(self.name)
