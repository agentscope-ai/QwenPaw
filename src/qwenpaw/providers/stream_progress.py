# -*- coding: utf-8 -*-
"""Shared stream-progress semantics for model wrappers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Any

from agentscope.message import (
    Base64Source,
    DataBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    URLSource,
)
from agentscope.model._model_response import ChatResponse, FinishedReason

_REPLAY_FIELDS = {TextBlock: "text", ThinkingBlock: "thinking"}


def _mapping_has_meaningful_content(block: Mapping[str, Any]) -> bool:
    """Return whether a serialized content block carries real payload."""
    block_type = block.get("type")
    if block_type == "text":
        return bool(block.get("text"))
    if block_type == "thinking":
        return bool(block.get("thinking"))
    if block_type in {"tool_call", "tool_use"}:
        return bool(block.get("name") or block.get("input"))
    if block_type == "data":
        source = block.get("source")
        if isinstance(source, Mapping):
            return bool(source.get("data") or source.get("url"))
        return bool(block.get("data") or block.get("url"))
    return bool(block)


def _block_has_meaningful_content(block: Any) -> bool:
    """Return whether one native or serialized block carries payload."""
    if isinstance(block, TextBlock):
        meaningful = bool(block.text)
    elif isinstance(block, ThinkingBlock):
        meaningful = bool(block.thinking)
    elif isinstance(block, ToolCallBlock):
        meaningful = bool(block.name or block.input)
    elif isinstance(block, DataBlock):
        if isinstance(block.source, Base64Source):
            meaningful = bool(block.source.data)
        elif isinstance(block.source, URLSource):
            meaningful = bool(block.source.url)
        else:
            meaningful = False
    elif isinstance(block, Mapping):
        meaningful = _mapping_has_meaningful_content(block)
    else:
        meaningful = bool(block)
    return meaningful


def has_meaningful_stream_content(content: Any) -> bool:
    """Return whether stream content represents visible model progress."""
    if isinstance(content, Sequence) and not isinstance(
        content,
        (str, bytes, bytearray),
    ):
        return any(_block_has_meaningful_content(block) for block in content)
    return _block_has_meaningful_content(content)


class StreamReplayMismatchError(RuntimeError):
    """A retried response cannot extend the content already delivered."""

    def __init__(self, interruption: Exception) -> None:
        super().__init__("Retried stream could not extend published output")
        self.interruption = interruption


class StreamReplay:
    """Keep published deltas so a same-model retry can extend them safely."""

    def __init__(self, enabled: bool) -> None:
        self.emitted = False
        self._published = (
            ChatResponse(content=[], is_last=False) if enabled else None
        )

    @property
    def can_resume(self) -> bool:
        """Whether all published content can be reconciled with a retry."""
        return bool(self._published and self._published.content)

    def _record(self, chunk: ChatResponse) -> None:
        if not has_meaningful_stream_content(chunk.content):
            return
        self.emitted = True
        if self._published is None:
            return
        if not isinstance(chunk, ChatResponse) or any(
            type(block) not in _REPLAY_FIELDS for block in chunk.content
        ):
            # Tool IDs bind execution and approval to provider state. Media
            # chunks may already be playing or displayed by the consumer.
            self._published = None
        elif not chunk.is_last:
            self._published.append_chat_response(chunk)

    async def consume(
        self,
        stream: AsyncIterator[ChatResponse],
        *,
        interruption: Exception | None,
    ) -> AsyncIterator[ChatResponse]:
        """Forward the first attempt and validate a replay before publishing."""
        if interruption is None:
            async for chunk in stream:
                self._record(chunk)
                yield chunk
            return

        async for chunk in stream:
            if chunk.is_last:
                for resumed in self.resume(chunk, interruption):
                    yield resumed
                return
        raise StreamReplayMismatchError(interruption)

    def resume(
        self,
        response: ChatResponse,
        interruption: Exception,
    ) -> Iterator[ChatResponse]:
        """Check a completed retry and yield only unseen deltas and its final."""
        assert self._published is not None
        earlier = self._published.content
        completed = list(response.content)
        prefix_length = len(earlier)
        if (
            response.finished_reason == FinishedReason.INTERRUPTED
            or len(completed) < prefix_length
        ):
            raise StreamReplayMismatchError(interruption)

        suffix = []
        for index, previous in enumerate(earlier):
            block = completed[index]
            field = _REPLAY_FIELDS[type(previous)]
            if type(block) is not type(previous):
                raise StreamReplayMismatchError(interruption)
            old_value: str = getattr(previous, field)
            new_value: str = getattr(block, field)
            if not new_value.startswith(old_value) or (
                index < prefix_length - 1 and new_value != old_value
            ):
                raise StreamReplayMismatchError(interruption)

            # IDs from the failed request may already be in use downstream.
            block = block.model_copy(update={"id": previous.id})
            completed[index] = block
            if new_value != old_value:
                suffix.append(
                    block.model_copy(
                        update={field: new_value[len(old_value) :]},
                    ),
                )

        if len({block.id for block in completed}) != len(completed):
            raise StreamReplayMismatchError(interruption)

        suffix.extend(completed[prefix_length:])
        for block in suffix:
            yield replace(response, content=[block], is_last=False, usage=None)
        yield replace(response, content=completed, is_last=True)
