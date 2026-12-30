# -*- coding: utf-8 -*-
"""One run's SSE publication, replay and independently detachable readers."""

import asyncio
import logging

from ..replay_persistence import replay_receipt
from ..replay_snapshot import ReplayPrefix, materialize_replay
from ..replay_store import (
    RECONNECT_REQUIRED_SSE,
    REPLAY_UNAVAILABLE_SSE,
    ReplayStore,
)

logger = logging.getLogger(__name__)

REPLAY_END_SSE = 'data: {"type": "replay_end"}\n\n'
DEFAULT_SUBSCRIBER_QUEUE_MAX = 256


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

    def detach(self) -> None:
        self.stream.queues.discard(self)

    async def events(
        self,
        prefix: list[str] | ReplayPrefix | None = None,
        recover_overflow=False,
    ):
        """Read one run's snapshot and live tail, even after handover."""
        queue = self
        try:
            while True:
                if prefix is not None:
                    if isinstance(prefix, ReplayPrefix):
                        async for item in prefix:
                            yield item
                    else:
                        for item in prefix:
                            yield item
                    yield REPLAY_END_SSE
                while (event := await queue.get()) is not None:
                    if recover_overflow and event == RECONNECT_REQUIRED_SSE:
                        (
                            prefix,
                            replacement,
                        ) = await self.stream.attach_materialized()
                        if prefix:
                            queue.detach()
                            queue = replacement
                            break
                        replacement.detach()
                    yield event
                else:
                    return
        except asyncio.CancelledError:
            return
        finally:
            queue.detach()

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
        self.observers = set()
        self.reader = None
        self.reader_ready = asyncio.Event()
        self.closed = False

    def subscribe(self):
        """Subscribe to live output. Reconnecting readers also need a prefix."""
        queue = Subscription(self)
        if self.closed:
            queue.put_nowait(None)
        else:
            self.queues.add(queue)
        return queue

    def observe(self, callback):
        """Call back with each live event as it is published, then with None.

        Nothing is queued, so a burst can neither drop an event nor end the
        observation. ``callback`` must not block. Returns how to stop.
        """
        if self.closed:
            callback(None)
        else:
            self.observers.add(callback)
        return lambda: self.observers.discard(callback)

    async def attach_materialized(self):
        """Capture the prefix and subscribe before yielding to a producer."""
        if self.replay.requires_resync:
            queue = Subscription(self)
            queue.resync(self.replay.recovery_unavailable)
            return [], queue
        durable = self.replay.capture()
        prefix = [] if durable is not None else list(self.replay.replay())
        materialized = self.replay.is_materialized
        queue = self.subscribe()
        try:
            if durable is not None:
                return durable, queue
            if not materialized:
                prefix = await asyncio.to_thread(materialize_replay, prefix)
            return prefix, queue
        except BaseException:
            queue.detach()
            raise

    def _broadcast(self, event):
        for queue in tuple(self.queues):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                queue.resync()
                queue.detach()
        for callback in tuple(self.observers):
            try:
                callback(event)
            except Exception:
                logger.exception("Run event observer failed")

    def publish(self, event):
        if self.replay is not None:
            self.replay.append(event, replay_receipt.get())
        self._broadcast(event)

    async def publish_native(self, event):
        """A direct caller consumes the original typed events with backpressure."""
        if self.replay is not None and hasattr(event, "model_dump_json"):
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
        self.observers.clear()
