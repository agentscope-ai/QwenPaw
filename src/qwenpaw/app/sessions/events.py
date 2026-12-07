# -*- coding: utf-8 -*-
"""One run's SSE publication, replay and independently detachable readers."""

import asyncio
import json

from ..replay_persistence import replay_receipt
from ..replay_snapshot import materialize_replay
from ..replay_store import (
    RECONNECT_REQUIRED_SSE,
    REPLAY_UNAVAILABLE_SSE,
    ReplayStore,
)

REPLAY_END_SSE = 'data: {"type": "replay_end"}\n\n'
DEFAULT_SUBSCRIBER_QUEUE_MAX = 256


def response_outcome(object_type, status, error):
    """Classify terminal responses and stream errors."""
    if error:
        return "failed"
    if object_type == "response" and status in (
        "completed",
        "failed",
        "cancelled",
    ):
        return status
    return None


class Subscription(asyncio.Queue):
    """Bound live events independently of the captured replay prefix."""

    def __init__(self, stream):
        super().__init__(maxsize=stream.max_events)
        self.stream = stream
        self._text_size = 0

    def put_nowait(self, event):
        size = 4 * len(event or "")
        if self._text_size + size > 8 * 1024 * 1024:
            raise asyncio.QueueFull
        super().put_nowait(event)
        self._text_size += size

    def get_nowait(self):
        event = super().get_nowait()
        self._text_size -= 4 * len(event or "")
        return event

    def resync(self, unavailable=False):
        while not self.empty():
            self.get_nowait()
        self.put_nowait(
            REPLAY_UNAVAILABLE_SSE if unavailable else RECONNECT_REQUIRED_SSE,
        )
        self.put_nowait(None)


class RunEventStream:
    """Deliver native output and retain SSE replay for addressable chats."""

    def __init__(
        self,
        max_events=DEFAULT_SUBSCRIBER_QUEUE_MAX,
        replayable=True,
    ):
        self.max_events = max_events
        self.replay = ReplayStore() if replayable else None
        self.queues = set()
        self.reader = None
        self.reader_ready = asyncio.Event()
        self.outcome = None
        self.closed = False

    def _attach(self, queue):
        if self.closed:
            queue.put_nowait(None)
        else:
            self.queues.add(queue)

    def subscribe(self, replay_end=False):
        queue = Subscription(self)
        if self.replay.requires_resync:
            queue.resync(self.replay.recovery_unavailable)
            return queue
        try:
            for event in self.replay.replay():
                queue.put_nowait(event)
            if replay_end:
                queue.put_nowait(REPLAY_END_SSE)
            self._attach(queue)
        except asyncio.QueueFull:
            queue.resync()
        return queue

    async def attach_materialized(self):
        """Capture the prefix and subscribe before yielding to a producer."""
        queue = Subscription(self)
        if self.replay.requires_resync:
            queue.resync(self.replay.recovery_unavailable)
            return [], queue
        durable = self.replay.capture()
        prefix = [] if durable is not None else list(self.replay.replay())
        materialized = self.replay.is_materialized
        self._attach(queue)
        try:
            if durable is not None:
                return durable, queue
            if not materialized:
                prefix = await asyncio.to_thread(materialize_replay, prefix)
            return prefix, queue
        except BaseException:
            self.queues.discard(queue)
            raise

    def _broadcast(self, event):
        for queue in tuple(self.queues):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                queue.resync()
                self.queues.discard(queue)

    def publish(self, event):
        if self.replay is not None:
            self.replay.append(event, replay_receipt.get())
        for line in event.splitlines():
            if line.startswith("data:"):
                try:
                    obj = json.loads(line[5:])
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    outcome = response_outcome(
                        obj.get("object"),
                        obj.get("status"),
                        obj.get("error"),
                    )
                    if outcome:
                        self.outcome = outcome
        self._broadcast(event)

    async def publish_native(self, event):
        """A direct caller consumes the original typed events with backpressure."""
        if self.replay is None:
            outcome = response_outcome(
                getattr(event, "object", None),
                getattr(event, "status", None),
                getattr(event, "error", None),
            )
            if outcome:
                self.outcome = outcome
        elif hasattr(event, "model_dump_json"):
            self.publish(f"data: {event.model_dump_json()}\n\n")
        if self.reader is not None:
            await self.reader.put(event)
            self.reader_ready.set()
            # Advance the native stream when its caller asks for the next item.
            await self.reader.join()

    def close(self):
        self.reader_ready.set()
        self.closed = True
        self._broadcast(None)
        self.queues.clear()
