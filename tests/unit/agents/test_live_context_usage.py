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
async def test_resume_finishes_without_appending_an_internal_user_request(monkeypatch):
    import json
    from qwenpaw.loop.gates import StopHandler, StopHandlerRegistration

    agent = object.__new__(react_agent.QwenPawAgent)
    current = UserMsg("user", "继续")
    agent.state = AgentState(context=[current])
    agent._resume_user_id = current.id
    agent._selected_read_plan = ["turn", "choice", "block", "version"]
    registrations = [
        StopHandlerRegistration("default", StopHandler(), scope="default")
    ]
    monkeypatch.setattr(agent, "_get_stop_handlers", lambda: registrations)
    attachment = Msg(
        name="agent",
        role="assistant",
        content=[
            ToolCallBlock(
                id="part",
                name="read_chat_history",
                input=json.dumps(
                    {"ref": ["turn", "upload", "file", "version"]}
                ),
            ),
            ToolResultBlock(
                id="part",
                name="read_chat_history",
                state="success",
                output=json.dumps(
                    {
                        "name": "instructions.md",
                        "source_sha256": "upload-digest",
                        "excerpt": "Review limits.ini and notes.txt.",
                    }
                ),
            ),
            TextBlock(text="请提供 limits.ini 或上传 notes.txt 和 another.txt。"),
        ],
    )
    agent.state.context.append(attachment)
    explicit_stop = react_agent.StopHandlerResult(reason="Budget reached")
    registrations.append(
        StopHandlerRegistration("limit", AsyncMock(return_value=explicit_stop))
    )
    assert await agent._run_stop_handlers(attachment) is explicit_stop
    registrations.pop()
    for reason in ("length", "content_filter", "refusal"):
        attachment.metadata = {
            react_agent.COMPLETION_METADATA_KEY: {"finish_reason": reason},
        }
        assert (
            await agent._run_stop_handlers(attachment)
        ).action == react_agent.StopAction.TERMINATE
    attachment.metadata = {
        react_agent.COMPLETION_METADATA_KEY: {"finish_reason": "stop"},
    }
    assert (await agent._run_stop_handlers(attachment)).action == react_agent.StopAction.TERMINATE
    assert agent.state.context == [current, attachment]


@pytest.mark.asyncio
async def test_selected_plan_read_status_reaches_formatter(monkeypatch):
    from agentscope.formatter import DashScopeChatFormatter
    from qwenpaw.agents.model_factory import _create_file_block_support_formatter

    agent = object.__new__(react_agent.QwenPawAgent)
    current = UserMsg("user", "继续")
    agent._resume_user_id = current.id
    notice = "The file says the inspection has not run."
    reads = Msg(
        name="agent",
        role="assistant",
        content=[
            ToolCallBlock(
                id="one", name="read_file", input='{"file_path":"notes"}'
            ),
            ToolResultBlock(
                id="one", name="read_file", state="success", output=notice
            ),
            ToolCallBlock(
                id="two", name="read_file", input='{"file_path":"missing"}'
            ),
            ToolResultBlock(
                id="two",
                name="read_file",
                state="error",
                output=[TextBlock(text=notice)],
            ),
        ],
    )
    steer = UserMsg("user", "Let's switch tasks.")
    later = Msg(
        name="agent",
        role="assistant",
        content=[
            block.model_copy(update={"id": f"later-{block.id}"})
            for block in reads.content
        ],
    )
    messages = [current, reads, steer, later]
    monkeypatch.setattr(
        Agent,
        "_prepare_model_input",
        AsyncMock(return_value={"messages": list(messages)}),
    )
    monkeypatch.setattr(react_agent, "freeze_local_images_async", AsyncMock())
    agent.state = AgentState(context=messages)
    prepared = await agent._prepare_model_input()
    formatter = _create_file_block_support_formatter(
        DashScopeChatFormatter, "dashscope", "qwen-plus"
    )()
    wire = await formatter.format(prepared["messages"])
    results = [m for m in wire if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in results] == [
        "one", "two", "later-one", "later-two"
    ]
    assert results[0]["content"] == "QwenPaw read_file status: success\nOutput:\n" + notice
    assert results[1]["content"] == "QwenPaw read_file status: error\nOutput:\n" + notice
    assert [m["content"] for m in results[2:]] == [notice, notice]
    assert reads.content[1].output == notice
    assert reads.content[3].output[0].text == notice


@pytest.mark.parametrize(
    ("user_text", "reply", "correct"),
    [
        ("查一下 notes.txt，核实准备状态。其他工作等我回来。", "正在查找 notes.txt…", True),
        ("只找 notes.txt 的位置。", "已找到 ./notes.txt。", False),
        ("现在查其他事项。", "正在查找 notes.txt…", False),
    ],
)
def test_named_read_step_cannot_end_with_an_obsolete_search_status(
    user_text, reply, correct
):
    from qwenpaw.agents.continuation_reads import scoped_search_reminder

    current = UserMsg("user", user_text)
    answer = Msg(
        name="agent",
        role="assistant",
        content=[
            ToolCallBlock(
                id="find", name="glob_search", input='{"pattern":"notes.txt"}'
            ),
            ToolResultBlock(
                id="find",
                name="glob_search",
                state="success",
                output="./notes.txt",
            ),
            TextBlock(text=reply),
        ],
    )
    evidence = scoped_search_reminder([current, answer], current.id, answer)
    assert bool(evidence) is correct
    if evidence:
        assert '["notes.txt", "find"]' in evidence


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
