# -*- coding: utf-8 -*-
"""Node-side orchestration for authenticated Relay WSS connections."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

import httpx
from websockets.exceptions import (
    ConnectionClosed,
    InvalidProxy,
    InvalidStatus,
    ProxyError,
)

from .node_transport import RelayNodeTransport
from .platform_client import PlatformRelayClient, RelayPlatformError
from .store import RelayNodeStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TransportError:
    """Safe to return to the Console without credentials or server messages."""

    reason: str
    occurred_at: float


class RelayNodeConnectionService:
    """Obtain short tickets and maintain the registered Node connection."""

    def __init__(
        self,
        store: RelayNodeStore,
        transport: RelayNodeTransport,
    ) -> None:
        self._store = store
        self._transport = transport
        self._lock = store.mutation_lock

    @property
    def connected(self) -> bool:
        """Report a completed WSS handshake rather than enrollment status."""
        return self._transport.connected

    @property
    def connected_at(self) -> float:
        """Return the last successful handshake's monotonic timestamp."""
        return self._transport.connected_at

    async def connect_once(self) -> None:
        """Connect until the WSS closes, persisting each rotated nonce."""
        async with self._lock:
            state = await asyncio.to_thread(self._store.load)
            if state is None or state.registered_node is None:
                raise ValueError(
                    "QwenPaw is not registered with Platform Relay",
                )
            client = PlatformRelayClient(state.platform_url)
            ticket = await client.create_node_connect_ticket(
                state.registered_node,
                state.key_pair,
            )
            registered = replace(
                state.registered_node,
                dpop_nonce=ticket.next_credential_dpop_nonce,
            )
            state = replace(state, registered_node=registered)
            await self._store.save_async(state)
        await self._transport.run(
            websocket_url=ticket.websocket_url,
            ticket=ticket.token,
            dpop_nonce=ticket.dpop_nonce,
            key_pair=state.key_pair,
            node_id=registered.node_id,
        )


class RelayNodeSupervisor:
    """Reconnect an enrolled Node without overlapping connection loops."""

    def __init__(
        self,
        connection: RelayNodeConnectionService,
        *,
        jitter: Callable[[float], float] | None = None,
    ) -> None:
        self._connection = connection
        self._retry = asyncio.Event()
        self._jitter = jitter or _reconnect_jitter
        self._task: asyncio.Task[None] | None = None
        self._status = "stopped"
        self._last_error: str | None = None
        self._failure: TransportError | None = None

    @property
    def status(self) -> str:
        """Return the current redacted transport state."""
        if self._connection.connected:
            return "online"
        return self._status

    @property
    def last_error(self) -> str | None:
        """Return the diagnostic error code for the current attempt."""
        return self._last_error

    @property
    def transport_error(self) -> TransportError | None:
        """Expose a failure while the connection still needs recovery."""
        return None if self._connection.connected else self._failure

    def retry_now(self) -> None:
        """Wake the backoff without interrupting an active ticket or socket."""
        if self.status == "reconnecting":
            self._retry.set()

    async def _wait_for_retry(self, delay: float) -> None:
        try:
            await asyncio.wait_for(self._retry.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        finally:
            self._retry.clear()

    def _record_error(self, exc: Exception) -> None:
        if isinstance(exc, RelayPlatformError):
            if exc.status_code in {401, 403, 404}:
                reason = "authorization"
            elif isinstance(exc.__cause__, httpx.RequestError):
                reason = "network"
            else:
                reason = "service"
        elif isinstance(exc, ConnectionClosed):
            reason = "closed"
        elif isinstance(
            exc,
            (OSError, InvalidProxy, ProxyError, httpx.InvalidURL),
        ):
            reason = "network"
        elif isinstance(exc, InvalidStatus):
            reason = "service"
        else:
            reason = "unknown"
        self._failure = TransportError(reason, time.time())

    def start(self) -> None:
        """Start one background reconnect loop if it is not running."""
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        """Stop the reconnect loop."""
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._status = "stopped"
        self._failure = None
        self._retry.clear()

    async def _run(self) -> None:
        delay = 1.0
        while True:
            attempt_started = asyncio.get_running_loop().time()
            try:
                self._status = "connecting"
                self._last_error = None
                await self._connection.connect_once()
                self._failure = None
                self._status = "reconnecting"
                delay = 1.0
            except RelayPlatformError as exc:
                self._record_error(exc)
                self._last_error = exc.code
                if exc.status_code in {401, 403, 404}:
                    # 凭证失效时不永久停止：用户重新绑定后应能自动恢复，
                    # 以约 30 秒的低频继续重试，避免必须重启进程才能连回。
                    self._status = "authorization_required"
                    delay = max(delay, 30.0)
                else:
                    self._status = "reconnecting"
            except Exception as exc:  # noqa: BLE001 - background boundary
                if self._connection.connected_at >= attempt_started:
                    delay = 1.0
                self._status = "reconnecting"
                self._record_error(exc)
                self._last_error = type(exc).__name__
                close_code = (
                    exc.rcvd.code
                    if isinstance(exc, ConnectionClosed) and exc.rcvd
                    else None
                )
                status_code = _http_status(exc)
                logger.warning(
                    "Relay connection failed: %s, status=%s, close_code=%s",
                    self._last_error,
                    status_code,
                    close_code,
                )
            await self._wait_for_retry(self._jitter(delay))
            delay = min(delay * 2, 30.0)


def _reconnect_jitter(delay: float) -> float:
    return random.uniform(delay * 0.8, delay * 1.2)


def _http_status(exc: BaseException) -> int | None:
    """Extract handshake HTTP status without logging bodies or credentials."""
    response = getattr(exc, "response", None)
    if response is not None:
        status = getattr(response, "status_code", None)
        if isinstance(status, int):
            return status
        status = getattr(response, "status", None)
        if isinstance(status, int):
            return status
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None
