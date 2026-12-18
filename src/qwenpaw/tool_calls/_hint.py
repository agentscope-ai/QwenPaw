# -*- coding: utf-8 -*-
"""Deliver offloaded tool results to the chat that started them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agentscope.message import Msg, TextBlock
from agentscope.tool import ToolChunk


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
        },
        content=[notification] + result_blocks,
    )


@dataclass
class BackgroundResult:
    """The notice retained by a chat for one offloaded call."""

    name: str
    hint: Msg | None = None
    notify_followup: bool = False


class BackgroundToolResults:
    """Unread background work owned by one chat across its runs."""

    def __init__(self):
        self._calls: dict[tuple[str, str], BackgroundResult] = {}

    def __bool__(self):
        return bool(self._calls)

    def start(
        self,
        run_id: str,
        tool_call_id: str,
        name: str,
    ) -> BackgroundResult:
        result = BackgroundResult(name)
        self._calls[run_id, tool_call_id] = result
        return result

    def finish_run(self, run_id: str, outcome: str) -> None:
        if outcome == "completed":
            for (origin, _), result in self._calls.items():
                if origin == run_id:
                    result.notify_followup = True

    def pop_hints(self, run_id: str) -> list[Msg]:
        hints = []
        for key, result in list(self._calls.items()):
            if result.hint is not None and (
                key[0] == run_id or result.notify_followup
            ):
                hints.append(result.hint)
                del self._calls[key]
        return hints

    async def read_background_result(
        self,
        run_id: str = "",
        tool_call_id: str = "",
    ) -> ToolChunk:
        """List this chat's background calls, or read one by run and tool call ID."""
        if not run_id and not tool_call_id:
            lines = [
                f"{origin} {call_id} {result.name}: "
                f"{'ready' if result.hint is not None else 'running'}"
                for (origin, call_id), result in self._calls.items()
            ]
            text = "\n".join(lines) or "No unread background calls."
        else:
            key = (run_id, tool_call_id)
            result = self._calls.get(key)
            if result is None:
                text = "No unread background call with these IDs in this chat."
            elif result.hint is None:
                text = "The background call is still running."
            else:
                del self._calls[key]
                return ToolChunk(is_last=True, content=result.hint.content)
        return ToolChunk(is_last=True, content=[TextBlock(text=text)])
