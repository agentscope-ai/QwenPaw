# -*- coding: utf-8 -*-
"""Live context accounting uses message and summary estimates."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.agent import Agent
from agentscope.message import Msg, TextBlock, UserMsg
from agentscope.state import AgentState

from qwenpaw.agents import react_agent
from qwenpaw.token_usage.model_wrapper import (
    TokenRecordingModelWrapper,
    set_conversation_context_tokens,
)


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


@pytest.mark.asyncio
async def test_harness_handoff_is_written_into_the_history_once(monkeypatch):
    """Turns from other Harnesses are saved ahead of the input, not re-sent."""

    def fresh_agent(state):
        agent = object.__new__(react_agent.QwenPawAgent)
        agent.state = state
        agent.model = SimpleNamespace(
            context_size=1000,
            formatter=SimpleNamespace(supported_input_media_types=[]),
        )
        agent._harness_handoff = [
            ("user", "<system-info>note</system-info>\n\n— seq=#2.0.0 role=user\nQ2"),
            ("assistant", "— seq=#2.1.0 role=assistant\nA2\n\nEND"),
        ]
        return agent

    agent = fresh_agent(AgentState())
    bridged = Msg(
        name="external",
        role="assistant",
        content=[TextBlock(type="text", text="old bridge copy")],
        metadata={"third_party_backend": "claude-agent"},
    )
    own = Msg(
        name="agent",
        role="assistant",
        content=[TextBlock(type="text", text="turn 1 answer")],
    )
    agent.state.context = [UserMsg("user", "turn 1"), own, bridged]
    agent._sanitize_loaded_context()
    first = UserMsg("user", "turn 4")
    await agent._handle_incoming_messages(first)
    texts = [m.get_text_content() for m in agent.state.context]
    assert texts[:2] == ["turn 1", "turn 1 answer"]
    assert [m.role for m in agent.state.context[2:4]] == ["user", "assistant"]
    assert texts[2].endswith("Q2") and texts[3].startswith("— seq=#2.1.0")
    assert texts[4] == "turn 4" and "old bridge copy" not in texts
    written = [m for m in agent.state.context if m.name == "history"]
    assert len(written) == 2
    assert not any(m.has_content_blocks(["tool_call", "tool_result"]) for m in written)

    # Saved and loaded again, the same hand-off is not written a second time
    # (a regenerated or retried turn computes the same gap).
    restored = AgentState.model_validate(agent.state.model_dump(mode="json"))
    again = fresh_agent(restored)
    again.state.context = again.state.context[:4]
    await again._handle_incoming_messages(UserMsg("user", "turn 4 again"))
    assert [m.name for m in again.state.context].count("history") == 2

    # The model request carries the written turns once, in place, and adds
    # nothing per request on later turns.
    async def model_input(self):
        return {"messages": list(self.state.context)}

    monkeypatch.setattr(Agent, "_prepare_model_input", model_input)
    monkeypatch.setattr(react_agent, "freeze_local_images_async", AsyncMock())
    monkeypatch.setattr(
        react_agent,
        "estimate_context_tokens",
        AsyncMock(return_value={"estimated_tokens": 0}),
    )
    messages = (await again._prepare_model_input())["messages"]
    assert [m.get_text_content() for m in messages].count(
        "— seq=#2.1.0 role=assistant\nA2\n\nEND"
    ) == 1
    later = fresh_agent(again.state)
    later._harness_handoff = []
    await later._handle_incoming_messages(UserMsg("user", "turn 5"))
    assert [m.name for m in later.state.context].count("history") == 2
