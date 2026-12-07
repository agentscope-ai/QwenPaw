# -*- coding: utf-8 -*-
"""Live context accounting uses message and summary estimates."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.agent import Agent
from agentscope.message import (
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    UserMsg,
)
from agentscope.state import AgentState

from qwenpaw.agents import react_agent
from qwenpaw.agents.utils.message_request_normalizer import (
    normalize_messages_for_model_request,
)
from qwenpaw.token_usage.model_wrapper import (
    TokenRecordingModelWrapper,
    set_conversation_context_tokens,
)


@pytest.mark.asyncio
async def test_native_request_quotes_public_harness_history_once(monkeypatch):
    agent = object.__new__(react_agent.QwenPawAgent)
    agent.state = AgentState()
    agent.model = SimpleNamespace(
        context_size=1000,
        formatter=SimpleNamespace(supported_input_media_types=[]),
    )
    agent._harness_public_history = [
        ("assistant", "prior assistant proposed inspecting files"),
        ("user", "prior user chose the plan"),
    ]
    foreign = Msg(
        name="external",
        role="assistant",
        content=[TextBlock(type="text", text="private external snapshot")],
        metadata={"third_party_backend": "codex"},
    )
    current = Msg(
        name="user",
        role="user",
        content=[TextBlock(type="text", text="current question")],
    )
    system = Msg(
        name="system",
        role="system",
        content=[TextBlock(type="text", text="instructions")],
    )
    old = UserMsg("user", "previous instruction")
    old_answer = Msg(
        name="agent",
        role="assistant",
        content=[TextBlock(type="text", text="noted")],
    )
    agent.state.context = [foreign, old, old_answer]
    agent._sanitize_loaded_context()
    await agent._handle_incoming_messages(current)

    summary = UserMsg("user", "older compacted history")
    # Later tool iterations add messages after the same active input.
    call = Msg(
        name="agent",
        role="assistant",
        content=[ToolCallBlock(id="file", name="read", input="{}")],
    )
    outcome = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="file", name="read", output="result", state="success"
            )
        ],
    )

    async def model_input(self):
        return {"messages": [system, summary, *self.state.context]}

    monkeypatch.setattr(Agent, "_prepare_model_input", model_input)
    monkeypatch.setattr(react_agent, "freeze_local_images_async", AsyncMock())
    monkeypatch.setattr(
        react_agent,
        "estimate_context_tokens",
        AsyncMock(return_value={"estimated_tokens": 0}),
    )
    for extra in ([], [call, outcome]):
        agent.state.context.extend(extra)
        messages = (await agent._prepare_model_input())["messages"]
        assert [m.id for m in messages[:4]] == [
            system.id,
            summary.id,
            old.id,
            old_answer.id,
        ]
        assert messages[4].role == "assistant"
        assert messages[4].get_text_content() == agent._harness_public_history[0][1]
        assert [m.id for m in messages[5:]] == [
            current.id,
            *(m.id for m in extra),
        ]
        normalized = normalize_messages_for_model_request(
            messages, supports_multimodal=False
        )
        projected = next(m for m in normalized if m.id == current.id)
        assert projected.name == "user"
        assert [b.text for b in projected.content] == [
            "prior user chose the plan",
            "current question",
        ]
        assert [m.id for m in agent.state.context] == [
            old.id,
            old_answer.id,
            current.id,
            *(m.id for m in extra),
        ]
        assert agent.state.context[2].get_text_content() == "current question"
    # Eviction can keep the beginning of the chat and the active tool pair.
    agent.state.context = [old, call, outcome]
    messages = (await agent._prepare_model_input())["messages"]
    assert [m.name for m in messages] == [
        "system",
        "user",
        "user",
        "history",
        "history",
        "agent",
        "tool",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(f"fails", [False, True])
async def test_prepare_captures_context_without_provider_prompt(
    monkeypatch,
    fails,
):
    agent = object.__new__(react_agent.QwenPawAgent)
    agent.state = SimpleNamespace(context=[], summary=f"summary")
    agent.model = SimpleNamespace(context_size=1000)
    prepared = {f"messages": [{f"content": f"system and tools"}]}
    monkeypatch.setattr(
        Agent,
        f"_prepare_model_input",
        AsyncMock(return_value=prepared),
    )
    monkeypatch.setattr(
        react_agent,
        f"freeze_local_images_async",
        AsyncMock(),
    )
    estimate = AsyncMock(
        return_value={f"estimated_tokens": 123},
        side_effect=ValueError(f"estimate failed") if fails else None,
    )
    monkeypatch.setattr(react_agent, f"estimate_context_tokens", estimate)
    captured = []
    monkeypatch.setattr(
        react_agent,
        f"set_conversation_context_tokens",
        captured.append,
    )

    assert await agent._prepare_model_input() is prepared
    assert estimate.await_args.args[0] is agent.state
    assert estimate.await_args.args[2] == 1000
    assert captured == ([None] if fails else [None, 123])


@pytest.mark.asyncio
async def test_context_snapshot_survives_prepare_task_boundary(monkeypatch):
    session_id = f"context-task-boundary"
    monkeypatch.setattr(
        f"qwenpaw.app.agent_context.get_current_session_id",
        lambda: session_id,
    )

    async def prepare():
        set_conversation_context_tokens(321)

    await asyncio.create_task(prepare())
    snapshot = TokenRecordingModelWrapper.peek_usage_for_session(session_id)
    assert snapshot == {f"context_tokens": 321}
    assert TokenRecordingModelWrapper.pop_usage_for_session(session_id) is None
    assert (
        TokenRecordingModelWrapper.peek_usage_for_session(session_id) is None
    )
