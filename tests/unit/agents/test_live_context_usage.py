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
async def test_harness_handoff_is_written_into_the_history_once():
    """Turns from other Harnesses are saved ahead of the input, not re-sent."""
    question = "<system-info>note</system-info>\n\n— seq=#2.0.0 role=user\nQ2"
    answer = "— seq=#2.1.0 role=assistant\nA2\n\nEND"

    def load(context, handoff):
        """An agent whose saved history is ``context``."""
        agent = object.__new__(react_agent.QwenPawAgent)
        saved = AgentState(context=context).model_dump(mode="json")
        agent.state = AgentState.model_validate(saved)
        formatter = SimpleNamespace(supported_input_media_types=[])
        agent.model = SimpleNamespace(context_size=1000, formatter=formatter)
        agent._harness_handoff = handoff
        return agent

    def reply(text, **metadata):
        content = [TextBlock(type="text", text=text)]
        return Msg(
            name="agent",
            role="assistant",
            content=content,
            metadata=metadata,
        )

    def history(agent):
        return [(m.role, m.get_text_content()) for m in agent.state.context]

    handoff = [("user", question), ("assistant", answer)]
    agent = load(
        [
            UserMsg("user", "turn 1"),
            reply("turn 1 answer"),
            reply("old bridge copy", third_party_backend="claude-agent"),
        ],
        handoff,
    )
    agent._sanitize_loaded_context()
    await agent._handle_incoming_messages(UserMsg("user", "turn 4"))
    before = [("user", "turn 1"), ("assistant", "turn 1 answer"), *handoff]
    assert history(agent) == [*before, ("user", "turn 4")]
    assert [m.name for m in agent.state.context[2:4]] == ["history"] * 2
    assert not any(
        m.has_content_blocks(["tool_call", "tool_result"])
        for m in agent.state.context
    )

    # Saved and loaded again, the same hand-off is not written a second time
    # (a regenerated or retried turn computes the same gap).
    again = load(agent.state.context[:4], handoff)
    await again._handle_incoming_messages(UserMsg("user", "turn 4 again"))
    assert history(again) == [*before, ("user", "turn 4 again")]

    # Later turns add nothing.
    later = load(again.state.context, [])
    await later._handle_incoming_messages(UserMsg("user", "turn 5"))
    assert history(later) == [*history(again), ("user", "turn 5")]
