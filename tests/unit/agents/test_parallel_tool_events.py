# -*- coding: utf-8 -*-
"""Regression coverage for interleaved model tool deltas."""

from types import SimpleNamespace

import pytest
from agentscope.event import (
    ToolCallDeltaEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from agentscope.message import ToolCallBlock
from agentscope.model import ChatResponse

from qwenpaw.agents.react_agent import QwenPawAgent


@pytest.mark.asyncio
async def test_parallel_headers_stay_open_until_model_stream_ends():
    agent = object.__new__(QwenPawAgent)
    agent.state = SimpleNamespace(reply_id="reply")
    for _ in range(2):
        ids = {"text": None, "thinking": None, "data": [], "tools": []}
        events = []
        for parts in [
            [("a", ""), ("b", "")],
            [("a", "{")],
            [("b", "{}")],
            [("a", "}")],
        ]:
            chunk = ChatResponse(
                is_last=False,
                content=[
                    ToolCallBlock(id=key, name="shell", input=value)
                    for key, value in parts
                ],
            )
            async for event in agent._convert_chat_response_to_event(
                ids,
                chunk,
            ):
                events.append(event)
        assert not any(isinstance(e, ToolCallEndEvent) for e in events)
        assert [
            e.tool_call_id for e in events if isinstance(e, ToolCallStartEvent)
        ] == ["a", "b"]
        # AgentScope emits one final end per remaining open ID.
        assert ids["tools"] == ["a", "b"]
        for key in ids["tools"]:
            arguments = "".join(
                e.delta
                for e in events
                if isinstance(e, ToolCallDeltaEvent) and e.tool_call_id == key
            )
            assert arguments == "{}"
