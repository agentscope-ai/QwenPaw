# -*- coding: utf-8 -*-
"""Unit tests verifying per-group isolation when draining a session queue."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, List

import pytest

from qwenpaw.app.channels.manager import (
    ChannelManager,
    OwnedQueuePayload,
    _complete_queue_batch,
)
from qwenpaw.app.channels.unified_queue_manager import UnifiedQueueManager


class _FakeChannel:
    channel = "test_channel"

    def __init__(self, *, merge_result: Any = None, native: bool = False) -> None:
        self._merge_result = merge_result
        self._native = native
        self.handled: List[Any] = []
        self.fail_mode: str | None = None

    def _identity(self):
        return SimpleNamespace(instance_id="inst-1", generation=1)

    def _is_native_payload(self, _payload: Any) -> bool:
        return self._native

    def merge_native_items(self, items: List[Any]) -> Any:
        return items

    def merge_requests(self, _requests: List[Any]) -> Any:
        return self._merge_result

    async def _consume_one_request(self, payload: Any) -> None:
        await self.consume_one(payload)

    async def consume_one(self, payload: Any) -> None:
        self.handled.append(payload)
        if len(self.handled) == 1 and self.fail_mode is not None:
            if self.fail_mode == "failed":
                raise RuntimeError("boom on first request")
            if self.fail_mode == "cancelled":
                cancelled_subtask = asyncio.create_task(asyncio.sleep(10))
                await asyncio.sleep(0)
                cancelled_subtask.cancel()
                await cancelled_subtask


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
@pytest.mark.asyncio
async def test_later_request_survives_an_independent_outcome(
    outcome: str,
) -> None:
    """Two ACL-distinct groups drained in one iteration must be isolated."""
    ch = _FakeChannel(native=True)
    ch.fail_mode = outcome

    first = OwnedQueuePayload(
        channel=ch,
        instance_id="inst-1",
        generation=1,
        payload={"acl_sender_id": "alice", "text": "msg-1"},
    )
    second = OwnedQueuePayload(
        channel=ch,
        instance_id="inst-1",
        generation=1,
        payload={"acl_sender_id": "bob", "text": "msg-2"},
    )

    processed = await _complete_queue_batch(ch, [first, second])
    assert processed == 1
    assert len(ch.handled) == 2
    assert ch.handled[1] == {"acl_sender_id": "bob", "text": "msg-2"}


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
@pytest.mark.asyncio
async def test_unmergeable_same_sender_requests_all_get_attempted(
    outcome: str,
) -> None:
    """When merge_requests returns None, every queued request is delivered."""
    ch = _FakeChannel(merge_result=None, native=False)
    ch.fail_mode = outcome

    r1 = SimpleNamespace(acl_sender_id="alice", id="req-1")
    r2 = SimpleNamespace(acl_sender_id="alice", id="req-2")

    manager = object.__new__(ChannelManager)

    async def get_channel(_cid: str):
        return ch

    manager.get_channel = get_channel
    manager._queue_manager = UnifiedQueueManager(
        consumer_fn=manager._consume_queue,
    )

    try:
        queue: asyncio.Queue[Any] = asyncio.Queue()
        queue.put_nowait(r1)
        queue.put_nowait(r2)

        consumer = asyncio.create_task(
            manager._consume_queue(queue, "test_channel", "sess-1", 0),
        )
        await asyncio.wait_for(queue.join(), timeout=1.0)
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consumer

        assert [item.id for item in ch.handled] == ["req-1", "req-2"]
    finally:
        await manager._queue_manager.stop_all()


@pytest.mark.asyncio
async def test_consumer_cancellation_stops_without_attempting_later_groups() -> None:
    """Cancelling the consumer task itself must propagate immediately."""
    started = asyncio.Event()

    class _BlockingChannel(_FakeChannel):
        async def consume_one(self, payload: Any) -> None:
            self.handled.append(payload)
            started.set()
            await asyncio.Event().wait()

    ch = _BlockingChannel(native=True)
    p1 = {"acl_sender_id": "alice", "text": "msg-1"}
    p2 = {"acl_sender_id": "bob", "text": "msg-2"}

    task = asyncio.create_task(_complete_queue_batch(ch, [p1, p2]))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(ch.handled) == 1
