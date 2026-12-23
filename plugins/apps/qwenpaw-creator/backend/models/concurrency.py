# -*- coding: utf-8 -*-
"""Shared async concurrency limits for model calls."""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from typing import AsyncIterator

from models import config


class _AdjustableLimiter:
    """Concurrency limiter whose cap can change without losing count.

    A plain ``asyncio.Semaphore`` cannot be resized, and swapping in a
    fresh semaphore when the configured limit changes forgets the calls
    already in flight: each swap grants a full new set of slots, so
    flipping the limit back and forth lets concurrency grow without
    bound. This limiter keeps one ``active`` counter per kind and only
    updates the cap:

    - Raising the cap wakes waiters so the new headroom is usable.
    - Lowering the cap lets in-flight calls finish; new callers wait
      until ``active`` drops below the new cap.

    Waiters queue FIFO on futures (like ``asyncio.Semaphore``) instead
    of a ``Condition`` so that ``release`` and ``set_limit`` are
    synchronous: an async release that must first take a lock can be
    cancelled while waiting for that lock, permanently leaking the
    slot. A slot is reserved (``active`` incremented) at grant time,
    so a waiter cancelled after being granted returns it via
    ``release`` instead of consuming or losing it.
    """

    def __init__(self, limit: int) -> None:
        self._limit = max(1, limit)
        self._active = 0
        self._waiters: deque[asyncio.Future[None]] = deque()

    def set_limit(self, limit: int) -> None:
        self._limit = max(1, limit)
        self._wake_waiters()

    def _wake_waiters(self) -> None:
        while self._waiters and self._active < self._limit:
            waiter = self._waiters.popleft()
            if waiter.done():
                # Cancelled while queued; does not consume a slot.
                continue
            self._active += 1
            waiter.set_result(None)

    async def acquire(self) -> None:
        if not self._waiters and self._active < self._limit:
            self._active += 1
            return
        waiter: asyncio.Future[None] = (
            asyncio.get_running_loop().create_future()
        )
        self._waiters.append(waiter)
        try:
            await waiter
        except asyncio.CancelledError:
            if waiter.done() and not waiter.cancelled():
                # Granted (slot already reserved) but cancelled before
                # resuming: hand the slot back / to the next waiter.
                self.release()
            else:
                try:
                    self._waiters.remove(waiter)
                except ValueError:
                    pass
            raise

    def release(self) -> None:
        self._active -= 1
        self._wake_waiters()

    async def __aenter__(self) -> None:
        await self.acquire()

    async def __aexit__(self, *exc_info: object) -> None:
        # Synchronous on purpose: cancellation cannot interrupt it,
        # so the slot is never leaked.
        self.release()


_limiters: dict[str, _AdjustableLimiter] = {}


def _get_limiter(name: str, limit: int) -> _AdjustableLimiter:
    limiter = _limiters.get(name)
    if limiter is None:
        limiter = _AdjustableLimiter(limit)
        _limiters[name] = limiter
    return limiter


@asynccontextmanager
async def model_slot(kind: str) -> AsyncIterator[None]:
    """Acquire the configured concurrency slot for a model kind."""
    if kind == "text":
        limit = config.TEXT_CONCURRENCY
    elif kind == "image":
        limit = config.get_image_concurrency()
    elif kind == "video":
        limit = config.get_video_concurrency()
    elif kind == "vlm":
        limit = config.get_vlm_concurrency()
    else:
        raise ValueError(f"Unknown model concurrency kind: {kind}")

    limiter = _get_limiter(kind, limit)
    limiter.set_limit(limit)
    async with limiter:
        yield
