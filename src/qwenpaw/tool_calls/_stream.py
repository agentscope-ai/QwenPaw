# -*- coding: utf-8 -*-
"""Fan-out notifier for live tool output subscribers."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from ..security.secret_redaction import SecretTextStream, redact_tool_data

_SENTINEL = object()


@dataclass
class ToolStream:
    """Send tool chunks to the agent and mask text for output subscribers.

    Copy-on-write subscriber tuples stay stable during notification.
    """

    tool_call_id: str
    session_id: str
    _subscribers: tuple[asyncio.Queue[Any], ...] = ()
    _public_subscribers: tuple[asyncio.Queue[Any], ...] = ()
    _public_text: SecretTextStream = field(
        default_factory=SecretTextStream,
        init=False,
        repr=False,
    )
    _is_closed: bool = False

    @property
    def is_closed(self) -> bool:
        return self._is_closed

    def add_subscriber(self, queue: asyncio.Queue[Any]) -> None:
        self._subscribers = (*self._subscribers, queue)

    def remove_subscriber(self, queue: asyncio.Queue[Any]) -> None:
        self._subscribers = tuple(
            q for q in self._subscribers if q is not queue
        )

    async def append(self, chunk: ToolChunk) -> None:
        if self._is_closed:
            return
        # Track partial words even before the Console subscribes. A late
        # subscriber may otherwise get the suffix of an unfinished key.
        blocks = [
            block.model_copy(
                update={"text": self._public_text.push(block.text)},
            )
            if isinstance(block, TextBlock)
            else block
            for block in chunk.content
        ]
        if chunk.is_last and (tail := self._public_text.finish()):
            if blocks and isinstance(blocks[-1], TextBlock):
                blocks[-1].text += tail
            else:
                blocks.append(TextBlock(text=tail))
        deliveries = [queue.put(chunk) for queue in self._subscribers]
        if self._public_subscribers:
            public_chunk = chunk.model_copy(
                update={
                    "content": blocks,
                    "metadata": redact_tool_data(chunk.metadata),
                },
            )
            deliveries.extend(
                queue.put(public_chunk) for queue in self._public_subscribers
            )
        if deliveries:
            await asyncio.gather(*deliveries, return_exceptions=True)

    async def close(self) -> None:
        if self._is_closed:
            return
        self._is_closed = True
        public = self._public_subscribers
        tail = self._public_text.finish()
        if public and tail:
            final_chunk = ToolChunk(content=[TextBlock(text=tail)])
            for queue in public:
                queue.put_nowait(final_chunk)
        subs = self._subscribers + public
        if subs:
            await asyncio.gather(
                *(q.put(_SENTINEL) for q in subs),
                return_exceptions=True,
            )

    async def subscribe(self) -> AsyncIterator[Any]:
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self._public_subscribers = (*self._public_subscribers, queue)
        if self._is_closed:
            await queue.put(_SENTINEL)
        try:
            while True:
                item = await queue.get()
                if item is _SENTINEL:
                    return
                yield item
        finally:
            self._public_subscribers = tuple(
                q for q in self._public_subscribers if q is not queue
            )
