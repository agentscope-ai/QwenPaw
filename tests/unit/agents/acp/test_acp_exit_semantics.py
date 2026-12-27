# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Tests for ACP liveness and task-level error termination."""

from __future__ import annotations

import asyncio
import signal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import openai
import pytest
from acp import text_block
from google.genai import errors as genai_errors

from qwenpaw.agents.acp import server as acp_server
from qwenpaw.agents.acp.server import (
    _CONTENT_SAFETY_REFUSAL_MESSAGE,
    _GENERIC_PROMPT_ERROR,
    ACPClientDisconnected,
    QwenPawACPAgent,
    _EnvelopeTracker,
    _prompt_failure_stop_reason,
)
from qwenpaw.schemas import MessageType, RunStatus


def _provider_error(message: str) -> openai.BadRequestError:
    request = httpx.Request(
        "POST",
        "https://example.test/v1/chat/completions",
    )
    response = httpx.Response(400, request=request)
    return openai.BadRequestError(
        message,
        response=response,
        body={"error": {"message": message}},
    )


def _tool_start(call_id: str = "call-1"):
    return SimpleNamespace(
        object="message",
        type=MessageType.PLUGIN_CALL.value,
        status=RunStatus.Completed,
        content=[
            SimpleNamespace(
                data={
                    "call_id": call_id,
                    "name": "Bash",
                    "arguments": "{}",
                },
            ),
        ],
    )


def _tool_output(call_id: str = "call-1"):
    return SimpleNamespace(
        object="message",
        type=MessageType.PLUGIN_CALL_OUTPUT.value,
        status=RunStatus.Completed,
        content=[SimpleNamespace(data={"call_id": call_id, "output": "ok"})],
    )


@pytest.mark.parametrize(f"call_id", [f"call-1", None])
def test_completed_tool_stops_heartbeats(call_id):
    tracker = _EnvelopeTracker()
    tracker.process(_tool_start(call_id))
    tracker.process(_tool_output(call_id))

    assert (
        tracker.process(
            SimpleNamespace(object="message", type="heartbeat"),
        )
        == []
    )


@pytest.mark.parametrize(
    f"error",
    [
        _provider_error(f"400 data_inspection_failed: inappropriate content"),
        genai_errors.ClientError(
            400,
            {f"error": {f"message": f"inappropriate content"}},
        ),
    ],
)
def test_content_moderation_returns_refusal(error):
    assert _prompt_failure_stop_reason(error) == f"refusal"


def test_internal_error_text_is_not_content_safety():
    assert _prompt_failure_stop_reason(KeyError("moderation")) is None
    assert (
        _prompt_failure_stop_reason(
            NameError("name 'content_policy' is not defined"),
        )
        is None
    )


@pytest.mark.parametrize(
    (f"error", f"expected"),
    [
        (ConnectionError(f"connection closed"), ACPClientDisconnected),
        (BrokenPipeError(), ACPClientDisconnected),
        (ConnectionResetError(), ACPClientDisconnected),
        (OSError(22, f"Invalid argument"), OSError),
    ],
)
def test_send_update_wraps_transport_failure(error, expected):
    agent = QwenPawACPAgent(agent_id=f"default")
    agent.on_connect(
        SimpleNamespace(
            session_update=AsyncMock(side_effect=error),
        ),
    )

    with pytest.raises(expected) as caught:
        asyncio.run(agent._send_update(f"session", object()))
    if expected is OSError:
        assert caught.value is error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"metadata", f"expected_stop_reason"),
    [
        (
            {f"qwenpaw_reply_finished_reason": f"exceed_max_iters"},
            f"max_turn_requests",
        ),
        (
            {
                f"qwenpaw_model_completion": {
                    f"finish_reason": f"length",
                    f"truncated": True,
                },
            },
            f"max_tokens",
        ),
        (
            {
                f"qwenpaw_reply_finished_reason": f"exceed_max_iters",
                f"qwenpaw_model_completion": {
                    f"finish_reason": f"length",
                    f"truncated": True,
                },
            },
            f"max_turn_requests",
        ),
        ({}, f"end_turn"),
    ],
)
async def test_prompt_maps_response_metadata_to_stop_reason(
    monkeypatch,
    metadata,
    expected_stop_reason,
):
    class _DoneWorkspace:
        async def stream_query(self, request):
            del request
            yield SimpleNamespace(
                object=f"response",
                status=RunStatus.Completed,
                metadata=metadata,
            )

    agent = QwenPawACPAgent(agent_id=f"default")
    monkeypatch.setattr(agent, f"_require_mcp", AsyncMock())
    monkeypatch.setattr(agent, f"_advertise_commands", AsyncMock())
    monkeypatch.setattr(
        agent,
        f"_ensure_workspace",
        AsyncMock(return_value=_DoneWorkspace()),
    )
    agent.on_connect(SimpleNamespace(session_update=AsyncMock()))
    session = await agent.new_session(cwd=f"/task")

    result = await agent.prompt(
        prompt=[text_block(f"hello")],
        session_id=session.session_id,
    )

    assert result.stop_reason == expected_stop_reason


@pytest.mark.asyncio
async def test_prompt_refusal_reports_safety_message_not_generic_error(
    monkeypatch,
):
    class _RefusalWorkspace:
        async def stream_query(self, request):
            del request
            if False:
                yield None
            raise _provider_error(f"400 content_filter: sensitive content")

    updates = []

    async def fake_update(session_id, update):
        updates.append((session_id, update))

    agent = QwenPawACPAgent(agent_id=f"default")
    monkeypatch.setattr(agent, f"_require_mcp", AsyncMock())
    monkeypatch.setattr(agent, f"_advertise_commands", AsyncMock())
    monkeypatch.setattr(
        agent,
        f"_ensure_workspace",
        AsyncMock(return_value=_RefusalWorkspace()),
    )
    agent.on_connect(SimpleNamespace(session_update=fake_update))
    session = await agent.new_session(cwd=f"/task")

    result = await agent.prompt(
        prompt=[text_block(f"hello")],
        session_id=session.session_id,
    )

    assert result.stop_reason == f"refusal"
    rendered = f" ".join(str(item) for _, item in updates)
    assert _CONTENT_SAFETY_REFUSAL_MESSAGE in rendered
    assert _GENERIC_PROMPT_ERROR not in rendered


@pytest.mark.asyncio
async def test_run_qwenpaw_agent_sigterm_cancels_and_cleans_up(monkeypatch):
    handlers = {}
    started = asyncio.Event()
    cancelled = asyncio.Event()
    cancel_all = AsyncMock()
    shutdown_ws = AsyncMock()

    async def fake_run_agent(agent, use_unstable_protocol=True):
        del agent, use_unstable_protocol
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(acp_server.sys, f"platform", f"linux")
    monkeypatch.setattr(acp_server, f"run_agent", fake_run_agent)
    monkeypatch.setattr(
        QwenPawACPAgent,
        f"_install_runtime_provider",
        AsyncMock(),
    )
    monkeypatch.setattr(QwenPawACPAgent, f"_cancel_all_prompts", cancel_all)
    monkeypatch.setattr(QwenPawACPAgent, f"_shutdown_workspace", shutdown_ws)
    monkeypatch.setattr(
        loop,
        f"add_signal_handler",
        lambda sig, cb: handlers.__setitem__(sig, cb),
        raising=False,
    )
    monkeypatch.setattr(
        loop,
        f"remove_signal_handler",
        lambda sig: handlers.pop(sig, None),
        raising=False,
    )

    runner = asyncio.create_task(acp_server.run_qwenpaw_agent())
    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert signal.SIGTERM in handlers

    handlers[signal.SIGTERM]()
    await asyncio.wait_for(runner, timeout=2.0)

    assert cancelled.is_set()
    assert signal.SIGTERM not in handlers
    cancel_all.assert_awaited_once()
    shutdown_ws.assert_awaited_once()
