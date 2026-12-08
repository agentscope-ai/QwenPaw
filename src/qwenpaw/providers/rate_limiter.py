# -*- coding: utf-8 -*-
"""Per-model LLM request rate limiter.

Each unique ``"provider_id:model_name"`` pair gets its own
``LLMRateLimiter`` instance via ``get_rate_limiter(limiter_key=...)``.
A 429 on one model therefore cannot stall calls to other models or
providers — background tasks (dream, heartbeat) that exhaust their
quota do not affect interactive user chats on a different model.

How it works:
1. QPM sliding window: tracks request timestamps in a 60-second window.
   Before each call, if the window is full, the caller waits until the
   oldest timestamp slides out — proactively preventing 429s.
2. asyncio.Semaphore caps the number of concurrent in-flight LLM calls.
3. Per-model pause timestamp: when a 429 is received, every subsequent
   acquire() on the *same model* waits until the pause expires.
   The pause is capped at MAX_PAUSE_SECONDS (default 60 s); a
   Retry-After that exceeds the cap causes an immediate raise instead
   of a doomed retry.  on_success() clears stale pauses as soon as any
   call completes successfully.
4. Per-waiter jitter: each caller adds a small random offset on top of
   the remaining pause time, so waiters spread out when waking up.

acquire() execution order:
    wait for semaphore slot → wait for 429 cooldown & QPM slot at dispatch
"""

from __future__ import annotations

import asyncio
import collections
import logging
import random
import time

logger = logging.getLogger(__name__)


class LLMRateLimiter:
    """Per-model LLM request rate limiter.

    One instance is created per ``"provider_id:model_name"`` key by
    ``get_rate_limiter()``.  All state is local to a single model so that a
    429 from one provider cannot pause calls to any other.

    Coroutine-safe: all mutable state is protected by asyncio primitives and
    is intended for use within a single event loop.

    Args:
        max_concurrent: Maximum concurrent in-flight LLM calls (semaphore).
        max_qpm: Maximum queries per minute (sliding window). 0 = disabled.
        default_pause_seconds: Pause duration (s) applied on a 429 response
            when the API returns no ``Retry-After`` header.
        jitter_range: Random jitter (seconds) added on top of the pause so
            concurrent waiters spread out on wake-up.
    """

    # Maximum accepted Retry-After value (seconds).  API responses that ask
    # for a longer wait are capped here; callers that receive a Retry-After
    # above this threshold are raised to immediately (no retry).
    # Can be adjusted via env var LLM_MAX_PAUSE_SECONDS (see constant.py).
    MAX_PAUSE_SECONDS: float = 60.0

    def __init__(
        self,
        max_concurrent: int = 3,
        max_qpm: int = 0,
        default_pause_seconds: float = 5.0,
        jitter_range: float = 1.0,
    ) -> None:
        self._max_concurrent = max_concurrent
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._pause_until: float = 0.0
        self._lock = asyncio.Lock()
        self._default_pause = default_pause_seconds
        self._jitter_range = jitter_range

        # QPM sliding window — stores monotonic timestamps of dispatched calls.
        self._max_qpm = max_qpm
        self._request_times: collections.deque[float] = collections.deque()
        self._qpm_lock = asyncio.Lock()

        # Own counter instead of reading semaphore._value (private API).
        self._in_flight: int = 0

        self._total_acquired: int = 0
        self._total_paused: int = 0
        self._total_qpm_waited: int = 0
        self._total_rate_limited: int = 0

    async def _wait_for_cooldown(self) -> None:
        """Wait until any active per-model 429 cooldown expires."""
        while True:
            now = time.monotonic()
            remaining = self._pause_until - now
            if remaining <= 0:
                return
            jitter = random.uniform(0, self._jitter_range)
            wait_time = remaining + jitter
            self._total_paused += 1
            logger.debug(
                "LLM rate limiter: 429 cooldown %.1fs "
                "(remaining=%.1fs + jitter=%.1fs)",
                wait_time,
                remaining,
                jitter,
            )
            await asyncio.sleep(wait_time)

    async def acquire(self) -> float:
        """Acquire an execution permit.

        Execution order:
        1. Acquire the concurrency semaphore slot first so calls cancelled or
           timed out while queued for a concurrency slot never consume QPM
           budget, and wake up observing any 429 cooldown installed while they
           were waiting.
        2. Loop until both 429 cooldown and the 60-second QPM sliding window
           allow immediate dispatch, recording the QPM timestamp only at the
           moment of dispatch admission.

        The hard upper-bound timeout is enforced by asyncio.wait_for() at
        every call site in RetryChatModel.

        Returns:
            The ``time.monotonic()`` value captured immediately when the call
            is admitted for dispatch (after cooldown and QPM checks).  Pass
            this to ``on_success()`` so it can distinguish stale pauses (set
            at or before dispatch) from fresh ones (installed by a concurrent
            429 after this call was dispatched).
        """
        # Step 1 — concurrency semaphore.
        await self._semaphore.acquire()
        try:
            # Step 2 — 429 cooldown and QPM sliding window at dispatch time.
            while True:
                await self._wait_for_cooldown()
                if self._max_qpm <= 0:
                    break
                wait_time = await self._try_claim_qpm_slot()
                if wait_time is None:
                    break
                self._total_qpm_waited += 1
                logger.debug(
                    "LLM QPM limit (%d/min) reached, waiting %.1fs for slot",
                    self._max_qpm,
                    wait_time,
                )
                await asyncio.sleep(wait_time)

            acquired_at = time.monotonic()
            self._in_flight += 1
            self._total_acquired += 1
            return acquired_at
        except BaseException:
            self._semaphore.release()
            raise

    async def _try_claim_qpm_slot(self) -> float | None:
        """Try to claim a slot in the 60-second sliding window.

        Under ``_qpm_lock``, atomically prunes expired entries, re-checks that
        no new 429 cooldown became active, and appends the dispatch timestamp
        if capacity is available.  Returns ``None`` on success, or the seconds
        to wait before retrying when the window is full (or ``0.0`` if a new
        cooldown was set and ``_wait_for_cooldown`` should handle it).
        """
        async with self._qpm_lock:
            now = time.monotonic()
            if now < self._pause_until:
                return 0.0
            cutoff = now - 60.0
            while self._request_times and self._request_times[0] < cutoff:
                self._request_times.popleft()

            if len(self._request_times) < self._max_qpm:
                self._request_times.append(now)
                return None

            oldest = self._request_times[0]
            return oldest + 60.0 - now + 0.05  # 50 ms margin

    def release(self) -> None:
        """Release the semaphore slot.
        Must be paired with a prior acquire()."""
        self._in_flight -= 1
        self._semaphore.release()

    async def on_success(self, acquired_at: float) -> None:
        """Clear a stale pause after a successful LLM call.

        Args:
            acquired_at: The ``time.monotonic()`` timestamp recorded just
                before ``acquire()`` was called.  Only pauses that were
                set *at or before* that timestamp are cleared: a pause
                installed by a concurrent 429 *after* this call acquired
                its slot is presumed to be fresh and is left intact.
        """
        async with self._lock:
            if 0 < self._pause_until <= acquired_at:
                self._pause_until = 0.0
                logger.debug(
                    "LLM rate limiter: stale pause cleared after "
                    "successful call (acquired_at=%.3f)",
                    acquired_at,
                )

    async def report_rate_limit(
        self,
        retry_after: float | None = None,
    ) -> None:
        """Record a 429 response and set this model's pause timestamp.

        Args:
            retry_after: Seconds from the API's Retry-After header.
                         Falls back to the configured default when None.
                         Always capped at ``MAX_PAUSE_SECONDS`` so that a
                         large Retry-After cannot stall this model's callers
                         for minutes.  Callers that receive a Retry-After
                         above the cap are raised immediately (no retry).
        """
        raw_pause = (
            retry_after if retry_after is not None else self._default_pause
        )
        pause = min(raw_pause, self.MAX_PAUSE_SECONDS)
        if pause < raw_pause:
            logger.debug(
                "LLM rate limiter: capping retry_after %.1fs → %.1fs",
                raw_pause,
                pause,
            )
        async with self._lock:
            new_until = time.monotonic() + pause
            if new_until > self._pause_until:
                self._pause_until = new_until
                self._total_rate_limited += 1
                logger.warning(
                    "LLM rate limiter: global pause set for %.1fs "
                    "(raw_retry_after=%.1fs, total_rate_limited=%d)",
                    pause,
                    raw_pause,
                    self._total_rate_limited,
                )

    def stats(self) -> dict:
        """Return a snapshot of runtime statistics for logging or
        monitoring."""
        now = time.monotonic()
        cutoff = now - 60.0
        requests_last_60s = sum(1 for t in self._request_times if t >= cutoff)
        return {
            "max_concurrent": self._max_concurrent,
            "current_in_flight": self._in_flight,
            "current_available": max(
                0,
                self._max_concurrent - self._in_flight,
            ),
            "max_qpm": self._max_qpm,
            "requests_last_60s": requests_last_60s,
            "is_paused": now < self._pause_until,
            "pause_remaining_s": max(0.0, self._pause_until - now),
            "total_acquired": self._total_acquired,
            "total_paused": self._total_paused,
            "total_qpm_waited": self._total_qpm_waited,
            "total_rate_limited": self._total_rate_limited,
        }


# Per-model rate limiters keyed by "provider_id:model_name".
# Each model gets its own limiter so that a 429 from one provider/model
# (e.g. a dream cron using DashScope) does not stall user chats on a
# completely different provider (e.g. OpenRouter, Anthropic).
_limiters: dict[str, LLMRateLimiter] = {}
_limiters_lock: asyncio.Lock | None = None


def _get_limiters_lock() -> asyncio.Lock:
    global _limiters_lock
    if _limiters_lock is None:
        _limiters_lock = asyncio.Lock()
    return _limiters_lock


async def get_rate_limiter(
    limiter_key: str = "",
    max_concurrent: int | None = None,
    max_qpm: int | None = None,
    default_pause_seconds: float | None = None,
    jitter_range: float | None = None,
) -> LLMRateLimiter:
    """Return a per-model ``LLMRateLimiter``, lazily initialised
    (coroutine-safe).

    Each unique *limiter_key* (typically ``"provider_id:model_name"``) gets
    its own independent limiter instance.  A 429 on one model therefore does
    not pause calls to other models — background tasks (dream, heartbeat) that
    hit their quota limit can no longer stall interactive user chats on a
    different provider.

    On the *first* call for a given key the provided config values (or
    env-var constants as fallback) are used to construct the limiter.  All
    subsequent calls for the same key return the same instance regardless of
    the arguments passed.

    Args:
        limiter_key: Stable identifier for the limiter scope, e.g.
            ``"dashscope:qwen-plus"`` or
            ``"openrouter:nemotron-3-super-free"``.
            An empty string uses a shared fallback limiter.
        max_concurrent: Cap on concurrent in-flight LLM calls.
        max_qpm: Maximum queries per minute (sliding window). 0 = disabled.
        default_pause_seconds: Pause duration (s) applied on a 429 response.
        jitter_range: Random jitter (s) added on top of the pause.
    """
    if limiter_key in _limiters:
        return _limiters[limiter_key]
    async with _get_limiters_lock():
        if limiter_key in _limiters:
            return _limiters[limiter_key]
        from ..constant import (
            LLM_MAX_CONCURRENT,
            LLM_MAX_QPM,
            LLM_RATE_LIMIT_JITTER,
            LLM_RATE_LIMIT_PAUSE,
        )

        resolved_max = (
            max_concurrent
            if max_concurrent is not None
            else LLM_MAX_CONCURRENT
        )
        resolved_qpm = max_qpm if max_qpm is not None else LLM_MAX_QPM
        resolved_pause = (
            default_pause_seconds
            if default_pause_seconds is not None
            else LLM_RATE_LIMIT_PAUSE
        )
        resolved_jitter = (
            jitter_range if jitter_range is not None else LLM_RATE_LIMIT_JITTER
        )

        limiter = LLMRateLimiter(
            max_concurrent=resolved_max,
            max_qpm=resolved_qpm,
            default_pause_seconds=resolved_pause,
            jitter_range=resolved_jitter,
        )
        _limiters[limiter_key] = limiter
        logger.debug(
            "LLM rate limiter initialized: key=%r max_concurrent=%d "
            "max_qpm=%d default_pause=%.1fs jitter=%.1fs",
            limiter_key,
            resolved_max,
            resolved_qpm,
            resolved_pause,
            resolved_jitter,
        )
    return limiter
