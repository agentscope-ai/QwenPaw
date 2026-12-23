# -*- coding: utf-8 -*-
"""Regression tests for models.concurrency limit changes.

Swapping in a fresh semaphore on every configured-limit change used to
forget in-flight calls, so flipping the limit back and forth granted a
full new set of slots each time and concurrency grew without bound.
"""

from __future__ import annotations

import asyncio

import pytest

from models import concurrency
from models.concurrency import _AdjustableLimiter, model_slot


@pytest.fixture(autouse=True)
def _clear_limiters():
    concurrency._limiters.clear()
    yield
    concurrency._limiters.clear()


class _Tracker:
    def __init__(self) -> None:
        self.active = 0
        self.peak = 0
        self.release = asyncio.Event()

    async def worker(self, limiter: _AdjustableLimiter) -> None:
        async with limiter:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await self.release.wait()
            self.active -= 1


def test_flipping_limit_does_not_exceed_highest_cap():
    async def scenario() -> None:
        tracker = _Tracker()
        limiter = _AdjustableLimiter(2)
        tasks = [
            asyncio.create_task(tracker.worker(limiter)) for _ in range(2)
        ]
        await asyncio.sleep(0.05)
        assert tracker.active == 2

        # Raising to 3 admits exactly one more.
        limiter.set_limit(3)
        tasks.append(asyncio.create_task(tracker.worker(limiter)))
        await asyncio.sleep(0.05)
        assert tracker.active == 3

        # Flipping back and forth must not grant fresh slots while
        # three calls are already in flight.
        for limit in (2, 3, 2, 3):
            limiter.set_limit(limit)
            tasks.append(asyncio.create_task(tracker.worker(limiter)))
            await asyncio.sleep(0.05)
            assert tracker.active == 3
            assert tracker.peak == 3

        tracker.release.set()
        await asyncio.gather(*tasks)
        assert tracker.peak == 3

    asyncio.run(scenario())


def test_lowering_limit_waits_for_in_flight_to_drain():
    async def scenario() -> None:
        tracker = _Tracker()
        limiter = _AdjustableLimiter(3)
        tasks = [
            asyncio.create_task(tracker.worker(limiter)) for _ in range(3)
        ]
        await asyncio.sleep(0.05)
        assert tracker.active == 3

        limiter.set_limit(1)
        extra = asyncio.create_task(tracker.worker(limiter))
        await asyncio.sleep(0.05)
        # In-flight calls finish on their own; the new caller waits
        # until active drops below the lowered cap.
        assert not extra.done()
        assert tracker.active == 3

        tracker.release.set()
        await asyncio.gather(*tasks, extra)
        assert tracker.peak == 3

    asyncio.run(scenario())


def test_raising_limit_wakes_waiters_without_release():
    async def scenario() -> None:
        tracker = _Tracker()
        limiter = _AdjustableLimiter(1)
        first = asyncio.create_task(tracker.worker(limiter))
        second = asyncio.create_task(tracker.worker(limiter))
        await asyncio.sleep(0.05)
        assert tracker.active == 1
        assert not second.done()

        limiter.set_limit(2)
        await asyncio.sleep(0.05)
        assert tracker.active == 2

        tracker.release.set()
        await asyncio.gather(first, second)

    asyncio.run(scenario())


def test_cancelled_waiter_does_not_consume_slot():
    async def scenario() -> None:
        tracker = _Tracker()
        limiter = _AdjustableLimiter(1)
        first = asyncio.create_task(tracker.worker(limiter))
        waiter = asyncio.create_task(tracker.worker(limiter))
        await asyncio.sleep(0.05)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

        tracker.release.set()
        await first
        # The slot is free again for the next caller.
        async with limiter:
            pass

    asyncio.run(scenario())


def test_model_slot_uses_updated_config_limit(monkeypatch):
    limit = {"value": 1}
    monkeypatch.setattr(
        concurrency.config,
        "get_image_concurrency",
        lambda: limit["value"],
    )

    async def scenario() -> None:
        entered = []
        release = asyncio.Event()

        async def call(name: str) -> None:
            async with model_slot("image"):
                entered.append(name)
                await release.wait()

        first = asyncio.create_task(call("first"))
        second = asyncio.create_task(call("second"))
        await asyncio.sleep(0.05)
        assert entered == ["first"]

        # Config raise is picked up by the next caller and also admits
        # the already-waiting one; total stays within the new cap.
        limit["value"] = 2
        third = asyncio.create_task(call("third"))
        await asyncio.sleep(0.05)
        # Exactly one of the waiter/new caller takes the new slot.
        assert len(entered) == 2
        assert "first" in entered

        release.set()
        await asyncio.gather(first, second, third)

    asyncio.run(scenario())


def test_model_slot_flipping_config_limit_peak_capped(monkeypatch):
    """Original bug at the model_slot layer: flipping the configured
    limit 2<->3 while calls are in flight must keep peak <= 3. The old
    semaphore-swap implementation granted a fresh set of slots on every
    flip and reached peak 6 in this scenario."""
    limit = {"value": 2}
    monkeypatch.setattr(
        concurrency.config,
        "get_image_concurrency",
        lambda: limit["value"],
    )

    async def scenario() -> None:
        active = 0
        peak = 0
        release = asyncio.Event()

        async def call() -> None:
            nonlocal active, peak
            async with model_slot("image"):
                active += 1
                peak = max(peak, active)
                await release.wait()
                active -= 1

        tasks = [asyncio.create_task(call()) for _ in range(2)]
        await asyncio.sleep(0.05)
        assert active == 2

        for value in (3, 2, 3, 2, 3):
            limit["value"] = value
            tasks.append(asyncio.create_task(call()))
            await asyncio.sleep(0.05)
            assert active <= 3
            assert peak <= 3

        release.set()
        await asyncio.gather(*tasks)
        assert peak == 3

    asyncio.run(scenario())


def test_cancelled_holder_releases_slot():
    """Cancelling a task inside the limiter must not leak its slot:
    release is synchronous, so cancellation cannot interrupt it."""

    async def scenario() -> None:
        limiter = _AdjustableLimiter(1)
        started = asyncio.Event()

        async def holder() -> None:
            async with limiter:
                started.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(holder())
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert limiter._active == 0
        async with limiter:
            pass
        assert limiter._active == 0

    asyncio.run(scenario())


def test_cancelled_granted_waiter_returns_slot():
    """A waiter granted a slot but cancelled before resuming returns
    the reserved slot instead of leaking or consuming it."""

    async def scenario() -> None:
        limiter = _AdjustableLimiter(1)
        await limiter.acquire()
        waiter = asyncio.create_task(limiter.acquire())
        await asyncio.sleep(0.05)
        # Grants the waiter synchronously (slot reserved), then cancel
        # it before it gets a chance to resume.
        limiter.release()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert limiter._active == 0
        async with limiter:
            pass
        assert limiter._active == 0

    asyncio.run(scenario())
