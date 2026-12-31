# -*- coding: utf-8 -*-
"""Tests for Runtime cancel-save state helpers.

Covers _normalize (dict coercion and session/user id defaults),
_build_context (agent-id priority chain), _close_dangling_tool_calls
(all guard branches and the close-mutation), and
_inject_partial_response (dedup guard and save), using lightweight
fakes for the agent and envelope.
"""
# pylint: disable=protected-access,redefined-outer-name,unused-argument,use-implicit-booleaness-not-comparison  # noqa: E501
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from agentscope.message import (
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolCallState,
    ToolResultBlock,
    ToolResultState,
)
from agentscope.state import AgentState

from qwenpaw.app.chats.utils import agentscope_msg_to_message
from qwenpaw.constant import PARTIAL_TEXT_BLOCK_IDS_KEY
from qwenpaw.runtime.hooks import HookRegistry
from qwenpaw.runtime.runtime import Runtime
from qwenpaw.schemas import AgentRequest, AgentResponse, RunStatus


def _runtime(workspace_agent_id="ws-agent"):
    workspace = SimpleNamespace(
        workspace_dir="/tmp/ws",
        agent_id=workspace_agent_id,
    )
    return Runtime(workspace=workspace, app_services=None)


def _assistant_msg(name: str, content: list) -> Msg:
    return Msg(name=name, role="assistant", content=content)


def _envelope(
    partial: list[tuple[str, str]] | None = None,
    tool_output: dict[str, str] | None = None,
):
    return SimpleNamespace(
        collect_partial_blocks=lambda: list(partial or []),
        collect_tool_output=lambda: dict(tool_output or {}),
    )


def _agent(name="TestAgent", context=None):
    agent = SimpleNamespace(
        name=name,
        state=SimpleNamespace(context=context if context is not None else []),
    )
    agent._save_to_context = lambda blocks: None
    return agent


@pytest.mark.asyncio
async def test_cancel_save_failure_propagates() -> None:
    class BrokenSession:
        async def save_session_state(self, **_kwargs) -> None:
            raise RuntimeError("cancel save failed")

    request = SimpleNamespace(
        request_context={},
        user_id="user",
        channel="console",
    )
    agent = _agent(context=[])
    agent.state_dict = lambda: {"state": {"context": []}}
    ctx = SimpleNamespace(
        request=request,
        error=asyncio.CancelledError(),
        agent=agent,
        workspace=SimpleNamespace(session=BrokenSession()),
        session_id="session",
        extras={},
    )
    runtime = Runtime(workspace=ctx.workspace, app_services=None)

    with pytest.raises(RuntimeError, match="cancel save failed"):
        await runtime._try_save_on_cancel(ctx)


@pytest.mark.asyncio
async def test_completed_close_does_not_run_cancel_save(monkeypatch) -> None:
    class Session:
        def __init__(self) -> None:
            self.save_count = 0

        async def save_session_state(self, **_kwargs) -> None:
            self.save_count += 1

    session = Session()
    hooks = HookRegistry()

    async def dispatch(_text, _ctx):
        return None

    workspace = SimpleNamespace(
        agent_id="agent",
        workspace_dir="/tmp/workspace",
        session=session,
        plugins=SimpleNamespace(
            hook_registry=hooks,
            modes=[],
            slash_command_registry=SimpleNamespace(dispatch=dispatch),
        ),
    )

    class Agent:
        name = "agent"
        model = None

        def __init__(self) -> None:
            self.state = AgentState(context=[])

        def state_dict(self):
            return {"state": self.state.model_dump(mode="json")}

    class Builder:
        def __init__(self, **_kwargs) -> None:
            pass

        async def build(self, _ctx):
            return Agent()

    class Executor:
        def __init__(self, _agent, _envelope) -> None:
            pass

        async def run(self, _inputs):
            if False:  # pylint: disable=using-constant-test
                yield

    monkeypatch.setattr("qwenpaw.runtime.runtime.AgentBuilder", Builder)
    monkeypatch.setattr("qwenpaw.runtime.runtime.AgentExecutor", Executor)
    runtime = Runtime(workspace=workspace, app_services=None)
    stream = runtime.run(AgentRequest(session_id="session"))

    while True:
        item = await anext(stream)
        if (
            isinstance(item, AgentResponse)
            and item.status == RunStatus.Completed
        ):
            break
    await stream.aclose()

    assert session.save_count == 0


# ---------------------------------------------------------------------------
# _normalize
# ---------------------------------------------------------------------------


class TestNormalize:
    def test_dict_coerced_to_agent_request(self):
        request = Runtime.normalize_request(
            {"session_id": "s1", "user_id": "u1"},
        )
        from qwenpaw.schemas import AgentRequest

        assert isinstance(request, AgentRequest)
        assert request.session_id == "s1"
        assert request.user_id == "u1"

    def test_missing_session_id_generated(self):
        request = Runtime.normalize_request({"input": []})
        assert request.session_id
        # user_id falls back to session_id
        assert request.user_id == request.session_id

    def test_existing_request_passthrough(self):
        from qwenpaw.schemas import AgentRequest

        original = AgentRequest(session_id="fixed", user_id="bob")
        result = Runtime.normalize_request(original)
        assert result is original
        assert result.session_id == "fixed"


# ---------------------------------------------------------------------------
# _build_context agent-id priority
# ---------------------------------------------------------------------------


class TestBuildContext:
    def test_request_agent_id_wins(self):
        runtime = _runtime(workspace_agent_id="ws-agent")

        request = Runtime.normalize_request(
            {"session_id": "s1", "agent_id": "body-agent"},
        )
        ctx = runtime._build_context(request)
        assert ctx.agent_id == "body-agent"

    def test_workspace_agent_id_fallback(self):
        runtime = _runtime(workspace_agent_id="ws-agent")
        request = Runtime.normalize_request({"session_id": "s1"})
        ctx = runtime._build_context(request)
        assert ctx.agent_id == "ws-agent"

    def test_default_when_no_agent_id(self):
        runtime = _runtime(workspace_agent_id=None)
        request = Runtime.normalize_request({"session_id": "s1"})
        ctx = runtime._build_context(request)
        assert ctx.agent_id == "default"

    def test_root_ids_fall_back_to_session_and_agent(self):
        runtime = _runtime(workspace_agent_id="ws-agent")
        request = Runtime.normalize_request({"session_id": "s1"})
        ctx = runtime._build_context(request)
        assert ctx.root_session_id == "s1"
        assert ctx.root_agent_id == "ws-agent"


# ---------------------------------------------------------------------------
# _close_dangling_tool_calls
# ---------------------------------------------------------------------------


class TestCloseDanglingToolCalls:
    def test_no_state_returns_zero(self):
        agent = SimpleNamespace(name="a", state=None)
        assert Runtime._close_dangling_tool_calls(agent, _envelope()) == 0

    def test_empty_context_returns_zero(self):
        agent = _agent(context=[])
        assert Runtime._close_dangling_tool_calls(agent, _envelope()) == 0

    def test_last_message_not_assistant_returns_zero(self):
        context = [
            Msg(name="user", role="user", content=[TextBlock(text="x")]),
        ]
        agent = _agent(context=context)
        assert Runtime._close_dangling_tool_calls(agent, _envelope()) == 0

    def test_name_mismatch_returns_zero(self):
        call = ToolCallBlock(id="c1", name="tool", input="{}")
        context = [_assistant_msg("OtherAgent", [call])]
        agent = _agent(name="TestAgent", context=context)
        assert Runtime._close_dangling_tool_calls(agent, _envelope()) == 0

    def test_content_not_list_returns_zero(self):
        # Msg enforces list content, so simulate a raw assistant message
        # whose content is a plain string via a lightweight namespace.
        context = [
            SimpleNamespace(role="assistant", name="TestAgent", content="str"),
        ]
        agent = _agent(context=context)
        assert Runtime._close_dangling_tool_calls(agent, _envelope()) == 0

    def test_matched_call_not_closed(self):
        call = ToolCallBlock(id="c1", name="tool", input="{}")
        result = ToolResultBlock(
            id="c1",
            name="tool",
            state=ToolResultState.SUCCESS,
            output="done",
        )
        context = [_assistant_msg("TestAgent", [call, result])]
        agent = _agent(context=context)
        assert Runtime._close_dangling_tool_calls(agent, _envelope()) == 0
        assert len(context[0].content) == 2

    def test_dangling_call_closed_with_interruption(self):
        call = ToolCallBlock(id="c1", name="tool", input="{}")
        context = [_assistant_msg("TestAgent", [call])]
        agent = _agent(context=context)
        closed = Runtime._close_dangling_tool_calls(agent, _envelope())
        assert closed == 1
        # call marked finished
        assert context[0].content[0].state == ToolCallState.FINISHED
        # result appended
        appended = context[0].content[-1]
        assert isinstance(appended, ToolResultBlock)
        assert appended.id == "c1"
        assert "interrupted" in appended.output
        assert "by the user" not in appended.output

    def test_dangling_call_records_timeout_reason(self):
        call = ToolCallBlock(id="c1", name="tool", input="{}")
        context = [_assistant_msg("TestAgent", [call])]
        agent = _agent(context=context)

        closed = Runtime._close_dangling_tool_calls(
            agent,
            _envelope(),
            cancel_reason="timeout",
        )

        assert closed == 1
        appended = context[0].content[-1]
        assert "cancelled due to timeout" in appended.output
        assert "by the user" not in appended.output

    def test_dangling_call_records_task_timeout_reason(self):
        call = ToolCallBlock(id="c1", name="tool", input="{}")
        context = [_assistant_msg("TestAgent", [call])]
        agent = _agent(context=context)

        closed = Runtime._close_dangling_tool_calls(
            agent,
            _envelope(),
            cancel_reason="task_timeout",
        )

        assert closed == 1
        appended = context[0].content[-1]
        assert "task timed out" in appended.output
        assert "by the user" not in appended.output

    def test_dangling_call_records_user_reason(self):
        call = ToolCallBlock(id="c1", name="tool", input="{}")
        context = [_assistant_msg("TestAgent", [call])]
        agent = _agent(context=context)

        Runtime._close_dangling_tool_calls(
            agent,
            _envelope(),
            cancel_reason="user",
        )

        appended = context[0].content[-1]
        assert "cancelled by the user" in appended.output

    def test_envelope_output_included_before_interruption(self):
        call = ToolCallBlock(id="c1", name="tool", input="{}")
        context = [_assistant_msg("TestAgent", [call])]
        agent = _agent(context=context)
        closed = Runtime._close_dangling_tool_calls(
            agent,
            _envelope(tool_output={"c1": "partial output"}),
        )
        assert closed == 1
        appended = context[0].content[-1]
        assert appended.output.startswith("partial output")
        assert "interrupted" in appended.output

    def test_multiple_dangling_calls_all_closed(self):
        call1 = ToolCallBlock(id="c1", name="tool", input="{}")
        call2 = ToolCallBlock(id="c2", name="tool", input="{}")
        context = [_assistant_msg("TestAgent", [call1, call2])]
        agent = _agent(context=context)
        closed = Runtime._close_dangling_tool_calls(agent, _envelope())
        assert closed == 2


# ---------------------------------------------------------------------------
# _inject_partial_response
# ---------------------------------------------------------------------------


class TestInjectPartialResponse:
    def test_partial_text_injected(self):
        saved = []
        agent = _agent(context=[])
        agent._save_to_context = saved.extend
        Runtime._inject_partial_response(
            agent,
            _envelope(partial=[("text", "half written")]),
        )
        assert len(saved) == 1
        assert saved[0].type == "text"
        assert saved[0].text == "half written"

    def test_thinking_block_injected(self):
        saved = []
        agent = _agent(context=[])
        agent._save_to_context = saved.extend
        Runtime._inject_partial_response(
            agent,
            _envelope(partial=[("thinking", "reasoning so far")]),
        )
        assert len(saved) == 1
        assert getattr(saved[0], "thinking", "") == "reasoning so far"

    def test_duplicate_text_not_reinjected(self):
        existing_text = "already saved"
        context = [
            _assistant_msg(
                "TestAgent",
                [TextBlock(text=existing_text)],
            ),
        ]
        saved = []
        agent = _agent(context=context)
        agent._save_to_context = saved.extend
        Runtime._inject_partial_response(
            agent,
            _envelope(partial=[("text", existing_text)]),
        )
        assert saved == []

    @pytest.mark.parametrize("fails", [False, True])
    def test_only_added_text_is_marked_as_unfinished(self, fails):
        done = TextBlock(text="done")
        reply = _assistant_msg("TestAgent", [done])
        reply.metadata = {"other": 1, PARTIAL_TEXT_BLOCK_IDS_KEY: ["before"]}
        agent = _agent(context=[reply])
        agent.state.reply_id = reply.id

        def save(blocks):
            reply.content.extend(blocks)
            if fails:  # the write to the archive comes after the context
                raise OSError("archive")

        agent._save_to_context = save
        partial = [("text", "done"), ("thinking", "why"), ("text", "half")]
        Runtime._inject_partial_response(agent, _envelope(partial=partial))
        *_, draft = reply.content
        assert draft.text == "half"
        assert reply.metadata == {
            "other": 1,
            PARTIAL_TEXT_BLOCK_IDS_KEY: ["before", draft.id],
        }
        # The chat still shows the draft, but not how it was marked.
        shown = agentscope_msg_to_message(reply)
        assert "half" in str([message.content for message in shown])
        assert PARTIAL_TEXT_BLOCK_IDS_KEY not in str(shown)

    def test_an_earlier_reply_is_never_marked(self):
        reply = _assistant_msg("TestAgent", [])
        agent = _agent(context=[reply])
        agent.state.reply_id = "another"
        agent._save_to_context = reply.content.extend
        Runtime._inject_partial_response(
            agent,
            _envelope(partial=[("text", "half")]),
        )
        assert not reply.metadata

    def test_no_partial_no_save(self):
        saved = []
        agent = _agent(context=[])
        agent._save_to_context = saved.extend
        Runtime._inject_partial_response(agent, _envelope())
        assert saved == []

    def test_envelope_failure_swallowed(self):
        def boom():
            raise RuntimeError("envelope broken")

        envelope = SimpleNamespace(
            collect_partial_blocks=boom,
            collect_tool_output=boom,
        )
        agent = _agent(context=[])
        # must not raise
        Runtime._inject_partial_response(agent, envelope)
