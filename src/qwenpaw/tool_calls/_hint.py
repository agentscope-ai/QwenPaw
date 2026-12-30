# -*- coding: utf-8 -*-
"""Deliver offloaded tool results to the chat that started them."""

from __future__ import annotations

import asyncio
import contextvars
import logging
from dataclasses import dataclass
from typing import Any, Callable

from agentscope.message import Msg, TextBlock
from agentscope.tool import ToolChunk

logger = logging.getLogger(__name__)

# Limit unread results after both the tool and its originating run finish.
_MAX_UNREAD = 50
_MAX_UNREAD_BYTES = 8 * 1024 * 1024
_UNREAD_SECONDS = 24 * 60 * 60


def make_offload_hint_msg(entry: Any) -> Any:
    """Construct a hint Msg for a completed offloaded tool call.

    The hint flattens the finalized response content blocks (TextBlock,
    ImageBlock, etc.) directly into the message so that provider formatters
    treat it as an ordinary assistant message — no ToolResultBlock means no
    orphan ``role=tool`` wire message and no tool-call pairing issues.
    """
    end = entry.end_state or "unknown"
    notification = TextBlock(
        type="text",
        text=(
            "<system-notification>\n"
            f"Background tool call `{entry.ctx.tool_name}` "
            f"(id={entry.ctx.tool_call_id}) "
            f"completed with state={end}. "
            "Result below.\n"
            "</system-notification>"
        ),
    )
    result_blocks = list(entry.final_response.content or [])
    return Msg(
        name="system",
        role="assistant",
        metadata={
            "run_id": entry.ctx.run_id,
            "tool_call_id": entry.ctx.tool_call_id,
            "instance_id": entry.instance_id,
        },
        content=[notification] + result_blocks,
    )


@dataclass
class BackgroundResult:
    """The notice retained by a chat for one offloaded call."""

    key: tuple[str, str, str]
    name: str
    hint: Msg | None = None
    notify_followup: bool | None = None
    expiry: asyncio.TimerHandle | None = None
    size: int = 0


class BackgroundToolResults:
    """Unread background work owned by one chat across its runs."""

    def __init__(self, on_empty: Callable[[], None] | None = None):
        self._calls: dict[tuple[str, str, str], BackgroundResult] = {}
        self._on_empty = on_empty

    def __bool__(self):
        return bool(self._calls)

    def start(
        self,
        run_id: str,
        tool_call_id: str,
        name: str,
        instance_id: str = "",
    ) -> BackgroundResult:
        key = (run_id, tool_call_id, instance_id)
        result = BackgroundResult(key, name)
        previous = self._calls.get(key)
        if previous and previous.expiry:
            previous.expiry.cancel()
        self._calls[key] = result
        return result

    def finish_run(self, run_id: str, outcome: str) -> None:
        for result in list(self._calls.values()):
            if result.key[0] == run_id and result.notify_followup is None:
                result.notify_followup = outcome == "completed"
                self._retain(result)

    def complete(self, result: BackgroundResult, hint: Msg) -> None:
        """Only the registration that started this call may publish its result."""
        if self._calls.get(result.key) is result and result.hint is None:
            result.hint = hint
            self._retain(result)

    def _retain(self, result: BackgroundResult) -> None:
        if result.hint is None or result.notify_followup is None:
            return
        key = result.key
        try:
            result.size = len(result.hint.model_dump_json().encode())
        except ValueError:
            # A non-serializable tool block must not break run settlement.
            result.size = _MAX_UNREAD_BYTES + 1
        if result.size > _MAX_UNREAD_BYTES:
            result.hint = Msg(
                name="system",
                role="assistant",
                metadata={
                    "run_id": key[0],
                    "tool_call_id": key[1],
                    "instance_id": key[2],
                },
                content=[
                    TextBlock(
                        text=(
                            f"Background tool {result.name} (id={key[1]}) finished. "
                            "The result could not be retained within the background result limit."
                        ),
                    ),
                ],
            )
            result.size = len(result.hint.model_dump_json().encode())
        # Keep the latest completions. A timer must not capture the run context.
        result.expiry = asyncio.get_running_loop().call_later(
            _UNREAD_SECONDS,
            self._remove,
            key,
            context=contextvars.Context(),
        )
        self._calls[key] = self._calls.pop(key)
        count = size = 0
        for old_key, entry in reversed(list(self._calls.items())):
            if entry.expiry is None:
                continue
            count += 1
            size += entry.size
            if count > _MAX_UNREAD or size > _MAX_UNREAD_BYTES:
                logger.info("Evicting unread background result %s", old_key)
                self._remove(old_key)

    def _remove(self, key):
        result = self._calls.pop(key)
        if result.expiry is not None:
            result.expiry.cancel()
        if not self._calls and self._on_empty is not None:
            self._on_empty()

    def clear(self) -> None:
        for result in self._calls.values():
            if result.expiry is not None:
                result.expiry.cancel()
        self._calls.clear()

    def pop_hints(self, run_id: str) -> list[Msg]:
        hints = []
        for key, result in list(self._calls.items()):
            if result.hint is not None and (
                key[0] == run_id or result.notify_followup
            ):
                hints.append(result.hint)
                self._remove(key)
        return hints

    async def read_background_result(
        self,
        run_id: str = "",
        tool_call_id: str = "",
        instance_id: str = "",
    ) -> ToolChunk:
        """List calls or read one by run, tool call and instance ID."""
        if not run_id and not tool_call_id:
            lines = [
                f"{origin} {call_id} {result.name}: "
                f"{'ready' if result.hint is not None else 'running'}"
                f" {instance}"
                for (origin, call_id, instance), result in self._calls.items()
            ]
            text = "\n".join(lines) or "No unread background calls."
        else:
            matches = [
                item
                for key, item in self._calls.items()
                if key[:2] == (run_id, tool_call_id)
                and (not instance_id or key[2] == instance_id)
            ]
            result = matches[0] if len(matches) == 1 else None
            if len(matches) > 1:
                text = "Multiple calls match. Specify instance_id."
            elif result is None:
                text = "No unread background call with these IDs in this chat."
            elif result.hint is None:
                text = "The background call is still running."
            else:
                self._remove(result.key)
                return ToolChunk(is_last=True, content=result.hint.content)
        return ToolChunk(is_last=True, content=[TextBlock(text=text)])
