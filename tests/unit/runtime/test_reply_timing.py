# -*- coding: utf-8 -*-
"""Tests for the server-side latency of a reply (issue #8518)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from agentscope.agent import Agent
from agentscope.event import (
    ModelCallEndEvent,
    ModelCallStartEvent,
    ToolCallStartEvent,
    ToolResultEndEvent,
    ToolResultStartEvent,
)
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse, ChatUsage
from agentscope.permission import PermissionContext, PermissionMode
from agentscope.state import AgentState
from agentscope.tool import FunctionTool, Toolkit

from qwenpaw._session_signals import REPLY_TIMING_CONTEXT_KEY
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.app.workspace import workspace as workspace_module
from qwenpaw.runtime.envelope import Envelope
from qwenpaw.runtime.executor import AgentExecutor
from qwenpaw.runtime.message_convert import _request_input_to_msgs
from qwenpaw.runtime.reply_timing import MAX_TIMED_STEPS, ReplyTimer
from qwenpaw.schemas import AgentRequest, AgentResponse, RunStatus
from qwenpaw.token_usage.turn_usage import TURN_USAGE_META_KEY


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _model_start(name: str = "m") -> ModelCallStartEvent:
    return ModelCallStartEvent(reply_id="r", model_name=name)


def _model_end() -> ModelCallEndEvent:
    return ModelCallEndEvent(reply_id="r", input_tokens=1, output_tokens=1)


def _tool_start(call_id: str, name: str = "t") -> ToolResultStartEvent:
    return ToolResultStartEvent(
        reply_id="r",
        tool_call_id=call_id,
        tool_call_name=name,
    )


def _tool_end(call_id: str) -> ToolResultEndEvent:
    return ToolResultEndEvent(
        reply_id="r",
        tool_call_id=call_id,
        state="success",
    )


def _run(*timeline: tuple[float, Any]) -> dict[str, Any]:
    """Replay ``(seconds since start, event)`` pairs; ``None`` finishes."""
    clock = _Clock()
    timer = ReplyTimer(clock)
    for offset, event in timeline:
        clock.now = 100.0 + offset
        if event is not None:
            timer.observe(event)
    return timer.finish()


def test_argument_streaming_counts_as_model_time_not_tool_time() -> None:
    timing = _run(
        (0.5, _model_start("qwen")),
        (
            2.0,
            ToolCallStartEvent(
                reply_id="r",
                tool_call_id="c1",
                tool_call_name="read_file",
            ),
        ),
        (8.5, _model_end()),
        # The gap up to the start of the tool is, for example, an approval.
        (20.0, _tool_start("c1", "read_file")),
        (20.041, _tool_end("c1")),
        (21.0, None),
    )
    assert timing == {
        "total_ms": 21000,
        "model_calls": 1,
        "tool_calls": 1,
        "steps": [
            {"kind": "model", "name": "qwen", "duration_ms": 8000},
            {"kind": "tool", "name": "read_file", "duration_ms": 41},
        ],
    }


def test_parallel_tools_are_timed_independently() -> None:
    timing = _run(
        (0, _tool_start("a", "slow")),
        (1, _tool_start("b", "fast")),
        (2, _tool_end("b")),
        (5, _tool_end("a")),
    )
    assert [(s["name"], s["duration_ms"]) for s in timing["steps"]] == [
        ("slow", 5000),
        ("fast", 1000),
    ]
    assert timing["total_ms"] == 5000


def test_failed_attempt_ends_when_the_retry_starts() -> None:
    timing = _run(
        (0, _model_start("first")),
        (3, _model_start("second")),
        (7, _model_end()),
    )
    assert timing["model_calls"] == 2
    assert [s["duration_ms"] for s in timing["steps"]] == [3000, 4000]


def test_open_steps_end_with_the_reply() -> None:
    timing = _run(
        (0, _model_start()),
        (1, _model_end()),
        (1, _tool_start("a")),
        (4, None),
    )
    assert [s["duration_ms"] for s in timing["steps"]] == [1000, 3000]


def test_finish_is_stable_and_stray_ends_are_ignored() -> None:
    clock = _Clock()
    timer = ReplyTimer(clock)
    timer.observe(_model_end())
    timer.observe(_tool_end("unknown"))
    clock.now += 2
    first = timer.finish()
    clock.now += 10
    assert timer.finish() == first
    assert first == {
        "total_ms": 2000,
        "model_calls": 0,
        "tool_calls": 0,
        "steps": [],
    }


def test_step_list_is_bounded_but_counters_are_not() -> None:
    timeline: list[tuple[float, Any]] = []
    for index in range(MAX_TIMED_STEPS + 5):
        timeline += [(index, _model_start()), (index + 0.5, _model_end())]
    timing = _run(*timeline)
    assert len(timing["steps"]) == MAX_TIMED_STEPS
    assert timing["model_calls"] == MAX_TIMED_STEPS + 5


@pytest.mark.asyncio
async def test_executor_publishes_timing_when_the_reply_is_closed() -> None:
    async def reply_stream(**_: Any):
        yield _tool_start("a", "sleep")
        await asyncio.sleep(60)

    context: dict[str, Any] = {}
    executor = AgentExecutor(
        SimpleNamespace(reply_stream=reply_stream),
        Envelope("s"),
        context,
    )
    events = executor.run([])
    await anext(events)
    await events.aclose()
    timing = context[REPLY_TIMING_CONTEXT_KEY]
    assert timing["tool_calls"] == 1
    assert timing["total_ms"] < 60_000


class _SlowModel(ChatModelBase):
    """Stream one tool call, then the answer, with a delay per chunk."""

    delay = 0.1

    def __init__(self) -> None:
        super().__init__(None, "slow-model", self.Parameters(), stream=True)
        self.formatter = SimpleNamespace(supported_input_media_types=set())
        self.calls = 0

    async def count_tokens(self, *_args: Any, **_kwargs: Any) -> int:
        return 1

    async def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        self.calls += 1
        block = (
            ToolCallBlock(id="call-1", name="nap", input="{}")
            if self.calls == 1
            else TextBlock(text="done")
        )

        async def stream():
            for is_last in (False, False, True):
                await asyncio.sleep(self.delay)
                yield ChatResponse(
                    content=[block],
                    is_last=is_last,
                    usage=ChatUsage(
                        input_tokens=10,
                        output_tokens=5,
                        time=0,
                    ),
                )

        return stream()


@pytest.mark.asyncio
async def test_turn_persists_full_stream_time_in_history(
    tmp_path,
    monkeypatch,
) -> None:
    """Drive the real agent, executor, runtime and transcript store."""
    from qwenpaw.runtime import runtime as runtime_module
    from qwenpaw.runtime.hooks import HookResult

    async def nap() -> str:
        """Sleep."""
        await asyncio.sleep(0.2)
        return "rested"

    agent = Agent(
        "test",
        "help",
        _SlowModel(),
        toolkit=Toolkit([FunctionTool(nap)]),
        state=AgentState(
            permission_context=PermissionContext(
                mode=PermissionMode.BYPASS,
            ),
        ),
    )
    catalog = TranscriptCatalog(tmp_path)
    workspace = SimpleNamespace(
        agent_id="test",
        workspace_dir=tmp_path,
        transcript_store=catalog,
        session=None,
        _app_services=None,
        steer_runs={},
        plugins=SimpleNamespace(
            hook_registry=SimpleNamespace(
                run=AsyncMock(return_value=HookResult()),
            ),
            slash_command_registry=SimpleNamespace(
                dispatch=AsyncMock(return_value=None),
            ),
            modes=[],
        ),
    )
    workspace.finalize_turn_usage = (
        workspace_module.Workspace.finalize_turn_usage.__get__(workspace)
    )
    monkeypatch.setattr(
        workspace_module,
        "load_agent_config_async",
        AsyncMock(return_value=SimpleNamespace(backend="qwenpaw")),
    )
    monkeypatch.setattr(
        workspace_module,
        "resolve_turn_usage",
        AsyncMock(return_value=({"total_tokens": 30}, None, None)),
    )
    monkeypatch.setattr(
        runtime_module,
        "AgentBuilder",
        lambda **_: SimpleNamespace(build=AsyncMock(return_value=agent)),
    )
    monkeypatch.setattr(runtime_module, "record_agent_activity", AsyncMock())
    monkeypatch.setattr(
        runtime_module.Runtime,
        "_build_context",
        lambda _self, request: SimpleNamespace(
            agent=None,
            request=request,
            workspace=workspace,
            session_id=request.session_id,
            input_msgs=_request_input_to_msgs(request.input),
            extras={},
            error=None,
        ),
    )
    monkeypatch.setattr(
        runtime_module.Runtime,
        "_apply_context_injections",
        lambda *_: None,
    )
    monkeypatch.setattr(
        "qwenpaw.plugins._identity.from_runtime",
        lambda _ctx: None,
    )

    identity = {"session_id": "s", "user_id": "u", "channel": "console"}
    request = AgentRequest(
        **identity,
        input=[
            {"role": "user", "content": [{"type": "text", "text": "go"}]},
        ],
    )
    stream = workspace_module.Workspace._stream_query(workspace, request)
    try:
        items = [item async for item in stream]
        page = catalog.get_page(**identity)
    finally:
        catalog.close()

    assert isinstance(items[-1], AgentResponse)
    assert items[-1].status == RunStatus.Completed
    saved = page.messages[-1].metadata[TURN_USAGE_META_KEY]["usage"]
    assert saved["total_tokens"] == 30
    timing = saved["timing"]
    assert (timing["model_calls"], timing["tool_calls"]) == (2, 1)
    assert [(s["kind"], s["name"]) for s in timing["steps"]] == [
        ("model", "slow-model"),
        ("tool", "nap"),
        ("model", "slow-model"),
    ]
    # Three chunks at 100 ms each. Timing only the call that returns the
    # async generator would report almost nothing. Lower bounds only, with
    # room for timer granularity, so a slow machine cannot fail this.
    first, tool, second = (s["duration_ms"] for s in timing["steps"])
    assert first >= 280 and second >= 280
    assert tool >= 180
    assert timing["total_ms"] >= first + tool + second - 3


@pytest.mark.asyncio
async def test_cron_and_heartbeat_turns_keep_their_timing(monkeypatch) -> None:
    """Isolated turns attach usage to agent state before it is saved."""
    from qwenpaw.token_usage import turn_usage

    monkeypatch.setattr(
        turn_usage,
        "_resolve_usage_from_state",
        AsyncMock(return_value=({"total_tokens": 30}, None)),
    )
    reply = SimpleNamespace(role="assistant", metadata=None)
    timing = {"total_ms": 5, "model_calls": 1, "tool_calls": 0, "steps": []}
    await turn_usage.attach_turn_usage(
        session_id="cron",
        agent_id="test",
        agent_state=SimpleNamespace(context=[reply]),
        archived_messages=[],
        timing=timing,
    )
    assert reply.metadata[TURN_USAGE_META_KEY]["usage"]["timing"] == timing
