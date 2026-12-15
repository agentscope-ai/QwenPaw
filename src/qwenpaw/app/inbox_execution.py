# -*- coding: utf-8 -*-
"""Project one host execution into the Inbox's existing message format."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import aclosing
from typing import Any

from ..runtime import Runtime
from ..runtime.turn_context import turn_usage_for
from ..schemas import AgentResponse, Message, MessageType, RunStatus
from .sessions import response_outcome

_TOOL_CALLS = {
    MessageType.FUNCTION_CALL,
    MessageType.PLUGIN_CALL,
    MessageType.MCP_TOOL_CALL,
}
_TOOL_RESULTS = {
    MessageType.FUNCTION_CALL_OUTPUT,
    MessageType.PLUGIN_CALL_OUTPUT,
    MessageType.MCP_TOOL_CALL_OUTPUT,
}


def _trace_block(kind, block):
    if kind == MessageType.REASONING and block.get("type") == "text":
        return {"type": "thinking", "thinking": block["text"]}
    data = block.get("data")
    if block.get("type") != "data" or not isinstance(data, dict):
        return block
    identity = {"id": data.get("call_id"), "name": data.get("name")}
    if kind in _TOOL_CALLS:
        return {
            "type": "tool_call",
            **identity,
            "input": data.get("arguments"),
        }
    if kind in _TOOL_RESULTS:
        output = data.get("output")
        if isinstance(output, str):
            try:
                parsed = json.loads(output)
            except (ValueError, RecursionError):
                parsed = None
            output = (
                parsed
                # Envelope encodes a list only when the tool emitted media.
                if isinstance(parsed, list)
                and any(
                    isinstance(part, dict)
                    and part.get("type") in {"image", "video", "audio", "data"}
                    and isinstance(part.get("source"), dict)
                    for part in parsed
                )
                else [{"type": "text", "text": output}]
            )
        return {"type": "tool_result", **identity, "output": output}
    return block


class InboxExecutionTrace:
    """Keep message snapshots from the exact request stream being consumed."""

    def __init__(self) -> None:
        self.run_id: str | None = None
        self.tool_activity = False
        self._events: dict[str, dict[str, Any]] = {}

    def record(self, message: Message, streaming: bool = False) -> None:
        if message.type in _TOOL_CALLS or message.type in _TOOL_RESULTS:
            self.tool_activity = True
        # Request inputs and response snapshots can carry the default status.
        if streaming and message.status == RunStatus.InProgress:
            return
        if not message.content:
            return
        value = message.model_dump(mode="json", exclude_none=True)
        event = {
            "id": message.id,
            "role": value.get("role"),
            "name": value.get("name") or value.get("role"),
            "content": [
                _trace_block(message.type, block)
                for block in value["content"]
                if isinstance(block, dict) and block.get("type") != "hint"
            ],
        }
        if event["content"]:
            entry = self._events.setdefault(message.id, {"at": time.time()})
            entry["event"] = event

    @property
    def messages(self) -> list[dict[str, Any]]:
        return [item["event"] for item in self._events.values()]

    @property
    def events(self) -> list[dict[str, Any]]:
        return list(self._events.values())


async def stream_inbox_query(workspace, request, trace=None, scheduled=False):
    """Deliver native events and surface failures reported by the execution."""
    request = Runtime.normalize_request(request)
    outcome = None
    error = None
    inputs = list(request.input)
    with turn_usage_for(request, scheduled=scheduled):
        async with aclosing(workspace.stream_query(request)) as stream:
            async for event in stream:
                if trace is not None:
                    if trace.run_id is None:
                        # The writer binds this request to its actual execution.
                        trace.run_id = (
                            request._run_id
                        )  # pylint: disable=protected-access
                    for message in inputs:
                        trace.record(message)
                    inputs.clear()
                    if isinstance(event, Message):
                        trace.record(event, streaming=True)
                    elif isinstance(event, AgentResponse):
                        for message in event.output:
                            trace.record(message)
                event_error = getattr(event, "error", None)
                terminal = response_outcome(
                    getattr(event, "object", None),
                    getattr(event, "status", None),
                    event_error,
                )
                if terminal is not None:
                    outcome, error = terminal, event_error
                yield event
    if outcome == "cancelled":
        raise asyncio.CancelledError
    if outcome == "failed":
        message = error.get("message") if isinstance(error, dict) else error
        raise RuntimeError(message or "Agent execution failed")
