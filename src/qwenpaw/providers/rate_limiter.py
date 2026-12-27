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
   Providers whose quota is account-wide add a second window, shared by all
   of their models (see ``ProviderQpmWindow``); a call needs room in both.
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
    wait for 429 cooldown → wait for QPM slot → wait for semaphore slot
"""

from __future__ import annotations

import asyncio
import collections
import logging
import random
import time

logger = logging.getLogger(__name__)


_QPM_WINDOW_SECONDS = 60.0


class ProviderQpmWindow:
    """Request window shared by every model drawing on one provider quota.

    Limiters are per model, but providers usually meter requests per account.
    Calls to different models of the same provider therefore also claim a slot
    here, so that together they stay within the account's limit.
    """

    def __init__(self, max_qpm: int) -> None:
        self.max_qpm = max_qpm
        self.request_times: collections.deque[float] = collections.deque()


def _qpm_wait(
    request_times: collections.deque[float],
    max_qpm: int,
    now: float,
) -> float:
    """Prune expired requests and return seconds until a slot is free."""
    cutoff = now - _QPM_WINDOW_SECONDS
    while request_times and request_times[0] < cutoff:
        request_times.popleft()
    if max_qpm <= 0 or len(request_times) < max_qpm:
        return 0.0
    # A lowered limit can leave more entries than slots: wait until enough of
    # them expire, not just the oldest.  The margin is 50 ms.
    blocking = request_times[len(request_times) - max_qpm]
    return max(0.0, blocking - cutoff) + 0.05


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

    async def acquire(
        self,
        provider_window: ProviderQpmWindow | None = None,
    ) -> float:
        """Acquire an execution permit.

        Execution order:
        1. If a global 429 pause is active, wait until it expires (plus
           per-waiter jitter to avoid a new burst on wake-up).  The while-loop
           re-checks after each sleep because a new 429 may have extended the
           pause while we were waiting.
        2. If RPM limiting is enabled, wait until a slot opens in the 60-second
           sliding window, then record this call's timestamp.
        3. Acquire the semaphore slot (concurrency cap).

        The hard upper-bound timeout is enforced by asyncio.wait_for() at
        every call site in RetryChatModel.

        Args:
            provider_window: Quota shared with the provider's other models,
                if it has one.

        Returns:
            The ``time.monotonic()`` value captured immediately before the
            429-cooldown phase.  Pass this to ``on_success()`` so it can
            distinguish stale pauses (set before this call) from fresh ones
            (installed by a concurrent 429 after this call already acquired).
        """
        # Capture acquire start time *before* the cooldown wait so that
        # on_success() can compare it against _pause_until to determine whether
        # the currently-set pause predates this call (stale) or was installed
        # by a concurrent 429 after we passed through the cooldown (fresh).
        acquired_at = time.monotonic()

        # Step 1 — 429 cooldown.
        while True:
            now = time.monotonic()
            remaining = self._pause_until - now
            if remaining <= 0:
                break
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

        # Step 2 — QPM sliding window.
        if self._max_qpm > 0 or provider_window is not None:
            await self._acquire_qpm_slot(provider_window)

        # Step 3 — concurrency semaphore.
        await self._semaphore.acquire()
        self._in_flight += 1
        self._total_acquired += 1
        return acquired_at

    async def _acquire_qpm_slot(
        self,
        provider_window: ProviderQpmWindow | None,
    ) -> None:
        """Wait until every applicable 60-second window has room, then
        record the current timestamp to claim a slot in each.

        Under the qpm_lock we atomically prune expired entries, check capacity,
        and append the new timestamp.  If a window is full we compute the
        minimum wait time, release the lock, sleep, then retry.  Slots are
        claimed together, so a call held back by the provider window does not
        use up its model's quota while it waits.

        The lock belongs to this model, but the provider window is shared.
        That is safe because the check and the claim run without an await
        between them.
        """
        while True:
            async with self._qpm_lock:
                now = time.monotonic()
                wait_time = _qpm_wait(self._request_times, self._max_qpm, now)
                provider_wait = 0.0
                if provider_window is not None:
                    provider_wait = _qpm_wait(
                        provider_window.request_times,
                        provider_window.max_qpm,
                        now,
                    )
                if wait_time <= 0 and provider_wait <= 0:
                    # Slots available — record and return.
                    if self._max_qpm > 0:
                        self._request_times.append(now)
                    if provider_window is not None:
                        provider_window.request_times.append(now)
                    return

            self._total_qpm_waited += 1
            logger.debug(
                "LLM %s QPM limit (%d/min) reached, waiting %.1fs for slot",
                "provider" if provider_wait > wait_time else "model",
                (
                    provider_window.max_qpm
                    if provider_window is not None
                    and provider_wait > wait_time
                    else self._max_qpm
                ),
                max(wait_time, provider_wait),
            )
            await asyncio.sleep(max(wait_time, provider_wait))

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

# Provider-wide request windows keyed by quota scope.
_provider_windows: dict[str, ProviderQpmWindow] = {}


def get_provider_qpm_window(
    scope: str,
    max_qpm: int,
) -> ProviderQpmWindow | None:
    """Return the shared window for *scope*, or None when it has no limit.

    Unlike the per-model limiters, the limit is refreshed on every call, so
    changing a provider's setting takes effect without a restart and keeps
    the requests already counted.
    """
    if not scope or max_qpm <= 0:
        return None
    window = _provider_windows.get(scope)
    if window is None:
        window = _provider_windows[scope] = ProviderQpmWindow(max_qpm)
    window.max_qpm = max_qpm
    return window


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
