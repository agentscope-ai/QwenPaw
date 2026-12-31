# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Tests for agent discovery and inter-agent chat helpers."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from agentscope.tool import FunctionTool
from agentscope.tool import Toolkit

from qwenpaw.agents.tools import agent_management
from qwenpaw.config.utils import LastApiEndpoint


class _FakeResponse:
    def __init__(self, json_data=None, lines=None, status_code=200):
        self._json_data = json_data or {}
        self._lines = lines or []
        self.status_code = status_code
        self.request = httpx.Request("GET", "http://test/api")

    def json(self):
        return self._json_data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "request failed",
                request=self.request,
                response=httpx.Response(
                    self.status_code,
                    request=self.request,
                ),
            )

    def iter_lines(self):
        yield from self._lines


class _FakeStreamContext:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self._response

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeClient:
    def __init__(
        self,
        get_response=None,
        post_response=None,
        stream_response=None,
    ):
        self.get_response = get_response or _FakeResponse()
        self.post_response = post_response or _FakeResponse()
        self.stream_response = stream_response or _FakeResponse(lines=[])

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, *_args, **_kwargs):
        return self.get_response

    def post(self, *_args, **_kwargs):
        return self.post_response

    def stream(self, *_args, **_kwargs):
        return _FakeStreamContext(self.stream_response)


def test_build_agent_chat_request_adds_identity_prefix():
    (
        session_id,
        payload,
        prefix_added,
    ) = agent_management.build_agent_chat_request(
        "bot_b",
        "Need a summary",
        from_agent="bot_a",
    )

    assert session_id.startswith("bot_a:to:bot_b:")
    assert prefix_added is True
    assert payload["session_id"] == session_id
    assert payload["input"][0]["content"][0]["text"].startswith(
        "[Agent bot_a requesting] ",
    )


def test_build_agent_chat_request_discovers_calling_agent(monkeypatch):
    monkeypatch.setattr(
        agent_management,
        "resolve_calling_agent_id",
        lambda _from_agent=None: "auto_bot",
    )

    (
        session_id,
        payload,
        prefix_added,
    ) = agent_management.build_agent_chat_request(
        "bot_b",
        "Need a summary",
        from_agent=None,
    )

    assert session_id.startswith("auto_bot:to:bot_b:")
    assert payload["input"][0]["content"][0]["text"].startswith(
        "[Agent auto_bot requesting] ",
    )
    assert prefix_added is True


def test_build_agent_chat_request_reuses_session_id_when_provided():
    (
        session_id,
        payload,
        prefix_added,
    ) = agent_management.build_agent_chat_request(
        "bot_b",
        "Need a summary",
        session_id="existing-session",
        from_agent="bot_a",
    )

    assert session_id == "existing-session"
    assert payload["session_id"] == "existing-session"
    assert prefix_added is True


def test_list_agents_data_uses_shared_client(monkeypatch):
    fake_client = _FakeClient(
        get_response=_FakeResponse(
            json_data={
                "agents": [
                    {"id": "default", "name": "Default", "enabled": True},
                ],
            },
        ),
    )
    monkeypatch.setattr(
        agent_management,
        "create_agent_api_client",
        lambda _base_url: fake_client,
    )

    result = agent_management.list_agents_data("http://127.0.0.1:8088")

    assert result["agents"][0]["id"] == "default"


def test_extract_agent_ids_normalizes_values():
    result = agent_management.extract_agent_ids(
        {
            "agents": [
                {"id": "bot_a"},
                {"id": "bot_b"},
                {"id": None},
                "invalid",
            ],
        },
    )

    assert result == {"bot_a", "bot_b"}


def test_resolve_agent_api_base_url_uses_last_api(monkeypatch):
    monkeypatch.setattr(
        agent_management,
        "read_last_api_record",
        lambda: LastApiEndpoint("192.168.1.8", 18088),
    )

    result = agent_management.resolve_agent_api_base_url()

    assert result == "http://192.168.1.8:18088"


def test_standalone_agent_api_base_url_uses_configured_base_path(monkeypatch):
    monkeypatch.setattr("qwenpaw.app.base_path._server_base_path", None)
    monkeypatch.setenv("QWENPAW_BASE_PATH", "/app")
    monkeypatch.setattr(agent_management, "read_runtime_api", lambda: None)
    monkeypatch.setattr(
        agent_management,
        "read_last_api_record",
        lambda: LastApiEndpoint("127.0.0.1", 18088),
    )

    assert agent_management.resolve_agent_api_base_url() == (
        "http://127.0.0.1:18088/app"
    )


def test_resolve_agent_api_base_url_falls_back_to_default(monkeypatch):
    monkeypatch.setattr(agent_management, "read_last_api_record", lambda: None)

    result = agent_management.resolve_agent_api_base_url()

    assert result == agent_management.DEFAULT_AGENT_API_BASE_URL


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("127.0.0.1", 18765, "http://127.0.0.1:18765"),
        ("localhost", 18765, "http://localhost:18765"),
        ("::1", 18765, "http://[::1]:18765"),
        ("[::1]", 18765, "http://[::1]:18765"),
        ("2001:db8::5", 18765, "http://[2001:db8::5]:18765"),
    ],
)
def test_resolve_agent_api_base_url_brackets_ipv6_host(
    monkeypatch,
    host,
    port,
    expected,
):
    monkeypatch.setattr(agent_management, "read_runtime_api", lambda: None)
    monkeypatch.setattr(
        agent_management,
        "read_last_api_record",
        lambda: LastApiEndpoint(host, port, ""),
    )

    result = agent_management.resolve_agent_api_base_url()

    assert result == expected


@pytest.mark.parametrize("base_path", ["", "/app"])
def test_create_agent_api_client_accepts_recorded_ipv6_host(
    monkeypatch,
    base_path,
):
    monkeypatch.setattr("qwenpaw.app.base_path._server_base_path", None)
    monkeypatch.setattr(agent_management, "read_runtime_api", lambda: None)
    monkeypatch.setattr(
        agent_management,
        "read_last_api_record",
        lambda: LastApiEndpoint("::1", 18765, base_path),
    )

    with agent_management.create_agent_api_client(None) as client:
        assert str(client.base_url) == f"http://[::1]:18765{base_path}/api/"


def test_collect_final_agent_chat_response_keeps_last_sse_payload(monkeypatch):
    fake_lines = [
        'data: {"output": [{"content": [{"type": "text", "text": "first"}]}]}',
        (
            'data: {"output": [{"content": '
            '[{"type": "text", "text": "second"}]}]}'
        ),
    ]
    fake_client = _FakeClient(stream_response=_FakeResponse(lines=fake_lines))
    monkeypatch.setattr(
        agent_management,
        "create_agent_api_client",
        lambda _base_url: fake_client,
    )

    result = agent_management.collect_final_agent_chat_response(
        "http://127.0.0.1:8088",
        {"session_id": "sid", "input": []},
        "bot_b",
        30,
    )

    assert result is not None
    assert agent_management.extract_agent_text_content(result) == "second"


async def test_stop_agent_chat_async_calls_target_stop_endpoint(monkeypatch):
    calls = []

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, path, **kwargs):
            calls.append((path, kwargs))
            return _FakeResponse(json_data={"stopped": True})

    monkeypatch.setattr(
        agent_management.httpx,
        "AsyncClient",
        FakeAsyncClient,
    )

    stopped = await agent_management.stop_agent_chat_async(
        "http://127.0.0.1:8088",
        "session-1",
        "bot_b",
    )

    assert stopped is True
    assert calls[1] == (
        "/console/chat/stop",
        {
            "params": {"chat_id": "session-1"},
            "headers": {"X-Agent-Id": "bot_b"},
        },
    )


async def test_stop_agent_chat_async_forwards_reason_and_initiator(
    monkeypatch,
):
    """GH-8252: the cascade stop must carry reason AND initiator so the
    target's logs can attribute the cancellation."""
    calls = []

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, path, **kwargs):
            calls.append((path, kwargs))
            return _FakeResponse(json_data={"stopped": True})

    monkeypatch.setattr(
        agent_management.httpx,
        "AsyncClient",
        FakeAsyncClient,
    )

    stopped = await agent_management.stop_agent_chat_async(
        "http://127.0.0.1:8088",
        "session-1",
        "bot_b",
        cancel_reason="timeout",
        initiator="caller-session-9",
        expected_run_id="child-run",
    )

    assert stopped is True
    assert calls[1] == (
        "/console/chat/stop",
        {
            "params": {
                "chat_id": "session-1",
                "cancel_reason": "timeout",
                "initiator": "caller-session-9",
                "expected_run_id": "child-run",
            },
            "headers": {"X-Agent-Id": "bot_b"},
        },
    )


async def test_agent_management_tools_can_be_registered_in_toolkit():
    toolkit = Toolkit(
        tools=[
            FunctionTool(agent_management.list_agents),
            FunctionTool(agent_management.chat_with_agent),
            FunctionTool(agent_management.send_message),
        ],
    )

    schemas = await toolkit.get_tool_schemas()
    schema_names = {schema["function"]["name"] for schema in schemas}

    assert "list_agents" in schema_names
    assert "chat_with_agent" in schema_names
    schema = FunctionTool(agent_management.send_message).input_schema
    assert set(schema["properties"]) == {"target", "message", "mode", "wait"}
    assert schema["properties"]["mode"]["default"] == "inject"
    assert schema["properties"]["wait"]["default"] is False


async def test_send_message_resolves_parent_without_a_task_id(monkeypatch):
    client = _FakeClient()
    calls = []

    def post(url, json, timeout):
        calls.append((url, json))
        return _FakeResponse({"disposition": "accepted_pending"})

    monkeypatch.setattr(client, "post", post)
    monkeypatch.setattr(agent_management, "_task_client", lambda _: client)
    result = await agent_management.send_message("parent", "news")
    assert result.content[0].text == "accepted_pending"
    for target, mode in [
        ("parent", "inject"),
        ("task-012345abcdef", "follow_up"),
    ]:
        rejected = await agent_management.send_message(
            target,
            "news",
            mode,
            wait=True,
        )
        assert rejected.content[0].text.startswith("ERROR:")
    [(url, data)] = calls
    assert url == "/console/chat/task/parent/input"
    assert data["action"] == "inject" and data["text"] == "news"
    assert data["event_id"]


async def test_list_agents_returns_only_discovery_fields(monkeypatch):
    agents = [
        {
            "id": "qa",
            "name": "qa",
            "description": "Tests",
            "workspace_dir": "/tmp/qa",
        },
        {"id": "writer", "enabled": False},
        {"id": "dev", "name": "Coder", "description": "Builds\napps"},
        {"id": "bot", "available_in_chat": False},
    ]
    monkeypatch.setattr(
        agent_management,
        "list_agents_data",
        lambda: {"agents": agents},
    )
    response = await agent_management.list_agents()
    assert response.content[0].text.splitlines() == [
        "qa — Tests",
        "writer [unavailable]",
        "dev — Coder — Builds apps",
        "bot [unavailable]",
    ]
    agents.clear()
    assert (await agent_management.list_agents()).content[
        0
    ].text == "(no agents)"


async def test_get_agent_tasks_formats_finished_background_result(
    monkeypatch,
):
    _patch_caller(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "get_agent_chat_task_status",
        lambda *_args, **_kwargs: {
            "status": "finished",
            "metadata": {"batch_id": "batch-1"},
            "result": {
                "status": "completed",
                "session_id": "sid-1",
                "output": [
                    {
                        "content": [
                            {"type": "text", "text": "Background reply"},
                        ],
                    },
                ],
            },
        },
    )

    response = await agent_management.get_agent_tasks(["task-1"])

    text = response.content[0].text
    assert "[TASK_ID: task-1]" in text
    assert "batch_id=batch-1" in text
    assert "Background reply" in text


async def test_chat_with_agent_uses_async_collect_for_final_mode(monkeypatch):
    calls = []

    async def fake_collect_async(*args, **kwargs):
        calls.append((args, kwargs))
        return {
            "output": [
                {
                    "content": [
                        {"type": "text", "text": "reply from peer"},
                    ],
                },
            ],
        }

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect_async,
    )
    monkeypatch.setattr(
        agent_management,
        "resolve_calling_agent_id",
        lambda _from_agent=None: "auto_bot",
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: True,
    )

    response = await agent_management.chat_with_agent(
        to_agent="bot_b",
        text="Need help",
    )

    assert calls
    assert "reply from peer" in response.content[0].text


@pytest.mark.parametrize("stopped", [True, False])
async def test_chat_with_agent_stops_target_when_cancelled(
    monkeypatch,
    stopped,
):
    stop_calls = []

    async def fake_collect_async(*_args, **_kwargs):
        raise asyncio.CancelledError

    async def fake_stop_async(*args, **kwargs):
        stop_calls.append((args, kwargs))
        return stopped

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect_async,
    )
    monkeypatch.setattr(
        agent_management,
        "stop_agent_chat_async",
        fake_stop_async,
    )
    monkeypatch.setattr(
        agent_management,
        "resolve_calling_agent_id",
        lambda _from_agent=None: "bot_a",
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: True,
    )

    with pytest.raises(asyncio.CancelledError):
        await agent_management.chat_with_agent(
            to_agent="bot_b",
            text="Need help",
            session_id="session-1",
        )

    assert stop_calls
    assert stop_calls[0][0] == (None, "session-1", "bot_b")


@pytest.mark.parametrize(
    ("reason_value", "expected_text"),
    [
        ("user", "cancelled by the user"),
        ("timeout", "cancelled due to timeout"),
    ],
)
async def test_chat_with_agent_returns_error_for_single_tool_cancel(
    monkeypatch,
    reason_value,
    expected_text,
):
    from qwenpaw.tool_calls import reset_call_context, set_call_context
    from qwenpaw.tool_calls._context import CancelReason, ToolCallContext

    stop_calls = []

    async def fake_collect_async(*_args, **_kwargs):
        raise asyncio.CancelledError

    async def fake_stop_async(*args, **kwargs):
        stop_calls.append((args, kwargs))
        return True

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect_async,
    )
    monkeypatch.setattr(
        agent_management,
        "stop_agent_chat_async",
        fake_stop_async,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: True,
    )

    ctx = ToolCallContext(
        tool_call_id="call-1",
        tool_name="chat_with_agent",
        session_id="parent-session",
        agent_id="parent-agent",
        root_session_id="parent-session",
        started_at=0.0,
        offload_deadline=None,
        cancel_event=asyncio.Event(),
        cancel_reason=CancelReason(reason_value),
    )
    ctx.cancel_event.set()
    token = set_call_context(ctx)
    try:
        response = await agent_management.chat_with_agent(
            to_agent="bot_b",
            text="Need help",
            session_id="session-1",
        )
    finally:
        reset_call_context(token)

    assert response.state == agent_management.ToolResultState.ERROR
    assert expected_text in response.content[0].text
    assert response.metadata["cancel_reason"] == reason_value
    assert stop_calls


async def test_chat_with_agent_propagates_task_timeout_cancel(monkeypatch):
    from qwenpaw.tool_calls import reset_call_context, set_call_context
    from qwenpaw.tool_calls._context import CancelReason, ToolCallContext

    stop_calls = []

    async def fake_collect_async(*_args, **_kwargs):
        raise asyncio.CancelledError

    async def fake_stop_async(*args, **kwargs):
        stop_calls.append((args, kwargs))
        return True

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect_async,
    )
    monkeypatch.setattr(
        agent_management,
        "stop_agent_chat_async",
        fake_stop_async,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: True,
    )

    ctx = ToolCallContext(
        tool_call_id="call-1",
        tool_name="chat_with_agent",
        session_id="parent-session",
        agent_id="parent-agent",
        root_session_id="parent-session",
        started_at=0.0,
        offload_deadline=None,
        cancel_event=asyncio.Event(),
        cancel_reason=CancelReason.TASK_TIMEOUT,
    )
    ctx.cancel_event.set()
    token = set_call_context(ctx)
    try:
        with pytest.raises(asyncio.CancelledError):
            await agent_management.chat_with_agent(
                to_agent="bot_b",
                text="Need help",
                session_id="session-1",
            )
    finally:
        reset_call_context(token)

    assert stop_calls
    assert stop_calls[0][1]["cancel_reason"] == "task_timeout"
    assert stop_calls[0][1]["initiator"] == "parent-session"


@pytest.mark.parametrize("child_run", [None, "accepted-child"])
async def test_chat_with_agent_propagates_parent_task_cancel(
    monkeypatch,
    child_run,
):
    from qwenpaw.tool_calls import reset_call_context, set_call_context
    from qwenpaw.tool_calls._context import CancelReason, ToolCallContext

    collect_started = asyncio.Event()
    stop_calls = []

    client_id = None

    async def fake_collect_async(_url, payload, *args, delegation):
        nonlocal client_id
        client_id = payload["input"][0]["metadata"][
            agent_management.QWENPAW_CLIENT_MESSAGE_ID_KEY
        ]
        delegation.run_id = child_run
        collect_started.set()
        await asyncio.Event().wait()

    async def fake_stop_async(*args, **kwargs):
        stop_calls.append((args, kwargs))
        return True

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect_async,
    )
    monkeypatch.setattr(
        agent_management,
        "stop_agent_chat_async",
        fake_stop_async,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: True,
    )

    ctx = ToolCallContext(
        tool_call_id="call-1",
        tool_name="chat_with_agent",
        session_id="parent-session",
        agent_id="parent-agent",
        root_session_id="parent-session",
        started_at=0.0,
        offload_deadline=None,
        cancel_event=asyncio.Event(),
        cancel_reason=CancelReason.USER,
        run_id="parent-run",
    )
    token = set_call_context(ctx)
    try:
        task = asyncio.create_task(
            agent_management.chat_with_agent(
                to_agent="bot_b",
                text="Need help",
                session_id="session-1",
            ),
        )
        await collect_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        reset_call_context(token)

    assert client_id
    [(_, target)] = stop_calls
    assert target["expected_run_id"] == child_run
    assert target["expected_client_message_id"] == (
        client_id if child_run is None else None
    )


@pytest.mark.parametrize(
    ("reason_value", "expected_reason"),
    [
        ("timeout", "timeout"),
        ("task_timeout", "task_timeout"),
    ],
)
async def test_chat_with_agent_propagates_timeout_to_target_stop(
    monkeypatch,
    reason_value,
    expected_reason,
):
    from qwenpaw.tool_calls import reset_call_context, set_call_context
    from qwenpaw.tool_calls._context import CancelReason, ToolCallContext

    stop_calls = []

    async def fake_stop_async(*args, **kwargs):
        stop_calls.append((args, kwargs))
        return True

    ctx = ToolCallContext(
        tool_call_id="call-1",
        tool_name="chat_with_agent",
        session_id="parent-session",
        agent_id="parent-agent",
        root_session_id="parent-session",
        started_at=0.0,
        offload_deadline=None,
        cancel_event=asyncio.Event(),
        cancel_reason=CancelReason(reason_value),
    )
    monkeypatch.setattr(
        agent_management,
        "stop_agent_chat_async",
        fake_stop_async,
    )
    token = set_call_context(ctx)
    try:
        await agent_management._stop_cancelled_agent_chat(
            "child-session",
            "child-agent",
        )
    finally:
        reset_call_context(token)

    assert stop_calls == [
        (
            (None, "child-session", "child-agent"),
            {
                "cancel_reason": expected_reason,
                "initiator": "parent-session",
                "expected_run_id": None,
                "expected_client_message_id": None,
            },
        ),
    ]


async def test_chat_with_agent_reports_target_stop_failure(monkeypatch):
    async def fake_collect_async(*_args, **_kwargs):
        raise asyncio.CancelledError

    async def fake_stop_async(*_args, **_kwargs):
        raise httpx.ConnectError("target unavailable")

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect_async,
    )
    monkeypatch.setattr(
        agent_management,
        "stop_agent_chat_async",
        fake_stop_async,
    )
    monkeypatch.setattr(
        agent_management,
        "resolve_calling_agent_id",
        lambda _from_agent=None: "bot_a",
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: True,
    )

    with pytest.raises(asyncio.CancelledError):
        await agent_management.chat_with_agent(
            to_agent="bot_b",
            text="Need help",
        )


async def test_chat_with_agent_arms_kill_deadline_from_timeout(monkeypatch):
    """Caller timeout must register kill_deadline (may exceed hook offload)."""
    from qwenpaw.tool_calls import reset_call_context, set_call_context
    from qwenpaw.tool_calls._context import ToolCallContext

    async def fake_collect_async(*_args, **_kwargs):
        return {
            "output": [
                {
                    "content": [
                        {"type": "text", "text": "ok"},
                    ],
                },
            ],
        }

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect_async,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: True,
    )

    loop = asyncio.get_running_loop()
    now = loop.time()
    ctx = ToolCallContext(
        tool_call_id="tc-chat",
        tool_name="chat_with_agent",
        session_id="s",
        agent_id="a",
        root_session_id="r",
        started_at=now,
        offload_deadline=now + 300.0,
        cancel_event=asyncio.Event(),
    )
    token = set_call_context(ctx)
    try:
        await agent_management.chat_with_agent(
            to_agent="bot_b",
            text="hi",
            timeout=600,
        )
        assert ctx.kill_deadline is not None
        remaining = ctx.kill_deadline - loop.time()
        assert remaining == pytest.approx(600.0, abs=1.0)
    finally:
        reset_call_context(token)


async def test_chat_with_agent_normalizes_agent_ids(monkeypatch):
    captured = {}

    async def fake_collect_async(
        _base_url,
        request_payload,
        to_agent,
        _timeout,
        **_kwargs,
    ):
        captured["to_agent"] = to_agent
        captured["session_id"] = request_payload["session_id"]
        captured["text"] = request_payload["input"][0]["content"][0]["text"]
        return {
            "output": [
                {
                    "content": [
                        {"type": "text", "text": "reply from peer"},
                    ],
                },
            ],
        }

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect_async,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: True,
    )
    monkeypatch.setattr(
        agent_management,
        "resolve_calling_agent_id",
        lambda _from_agent=None: "bot_a",
    )

    response = await agent_management.chat_with_agent(
        to_agent='  "bot_b"  ',
        text="Need help",
    )

    assert captured["to_agent"] == "bot_b"
    assert captured["session_id"].startswith("bot_a:to:bot_b:")
    assert captured["text"].startswith("[Agent bot_a requesting] ")
    assert "reply from peer" in response.content[0].text


async def test_chat_with_agent_returns_clear_error_when_agent_missing(
    monkeypatch,
):
    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: False,
    )

    response = await agent_management.chat_with_agent(
        to_agent='  "missing_bot"  ',
        text="Need help",
    )

    assert response.content[0].text == "Agent [missing_bot] not exists"


async def test_spawn_subagent_inherits_root_channel_context(monkeypatch):
    captured = {}

    async def fake_collect(
        _base_url,
        request_payload,
        to_agent,
        _timeout,
        **_kwargs,
    ):
        captured["payload"] = request_payload
        captured["agent_id"] = to_agent
        return {
            "output": [
                {"content": [{"type": "text", "text": "done"}]},
            ],
        }

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    from qwenpaw.app import agent_context

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(agent_context, "get_current_agent_id", lambda: "bot-a")
    monkeypatch.setattr(
        agent_context,
        "get_current_approval_route",
        lambda: {
            "root_session_id": "root-session",
            "root_agent_id": "bot-a",
            "user_id": "u1",
            "channel": "qq",
            "channel_meta": {"group_openid": "g1", "opaque": object()},
        },
    )

    response = await agent_management.spawn_subagent("do work")

    context = captured["payload"]["request_context"]
    assert captured["agent_id"] == "bot-a"
    assert "user_id" not in captured["payload"]
    assert "channel" not in captured["payload"]
    assert context["root_session_id"] == "root-session"
    assert context["root_agent_id"] == "bot-a"
    assert context["channel"] == "qq"
    assert context["user_id"] == "u1"
    assert context["channel_meta"] == {"group_openid": "g1"}
    assert context["_spawn_subagent"] is True
    assert "done" in response.content[0].text


async def test_spawn_subagent_inherits_approval_level(monkeypatch):
    captured = {}

    async def fake_collect(
        _base_url,
        request_payload,
        _to_agent,
        _timeout,
        **_kwargs,
    ):
        captured["payload"] = request_payload
        return {
            "output": [
                {"content": [{"type": "text", "text": "done"}]},
            ],
        }

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    from qwenpaw.app import agent_context

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(agent_context, "get_current_agent_id", lambda: "bot-a")
    monkeypatch.setattr(
        agent_context,
        "get_current_approval_route",
        lambda: {"approval_level": "off"},
    )

    await agent_management.spawn_subagent("do work")

    context = captured["payload"]["request_context"]
    assert context["approval_level"] == "off"


async def test_subagent_model_config_load_runs_off_event_loop(monkeypatch):
    calls = []

    class Config:
        subagent_model = None

    def fake_load_agent_config(agent_id):
        calls.append(("load", agent_id))
        return Config()

    async def fake_to_thread(func, *args, **kwargs):
        calls.append(("thread", func))
        return func(*args, **kwargs)

    monkeypatch.setattr(
        agent_management,
        "load_agent_config",
        fake_load_agent_config,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)

    await agent_management._build_subagent_request_context("bot-a")

    assert calls[0] == ("thread", fake_load_agent_config)
    assert calls[1] == ("load", "bot-a")


async def test_subagent_model_becomes_request_override(monkeypatch):
    class Config:
        subagent_model = SimpleNamespace(
            model_dump=lambda: {
                "provider_id": "subagent-provider",
                "model": "subagent-model",
            },
        )

    monkeypatch.setattr(
        agent_management,
        "load_agent_config",
        lambda _agent_id: Config(),
    )

    context = await agent_management._build_subagent_request_context(
        "bot-a",
    )

    assert context["model_slot_override"] == {
        "provider_id": "subagent-provider",
        "model": "subagent-model",
    }


def test_normalize_str_list_accepts_json_array_string():
    assert agent_management._normalize_str_list(
        '["read_file", "write_file"]',
        "allowed_tools",
    ) == ["read_file", "write_file"]
    assert agent_management._normalize_str_list(None, "skills") is None
    assert agent_management._normalize_str_list([], "skills") == []


def test_normalize_str_list_rejects_plain_string():
    try:
        agent_management._normalize_str_list("read_file", "allowed_tools")
    except ValueError as exc:
        assert "allowed_tools" in str(exc)
    else:
        raise AssertionError("expected ValueError for non-JSON string")


def test_normalize_batch_accepts_json_array_string():
    raw = json.dumps(
        [
            {"task": "do A", "fork": False},
            {"task": "do B", "fork": True},
        ],
    )
    out = agent_management._normalize_batch(raw)
    assert isinstance(out, list)
    assert len(out) == 2
    assert out[0]["task"] == "do A"
    assert out[1]["fork"] is True


def test_coerce_bool_string_false_is_false():
    assert agent_management._coerce_bool("false") is False
    assert agent_management._coerce_bool("true") is True
    assert agent_management._coerce_bool(False) is False
    assert agent_management._coerce_bool(None, default=True) is True
    assert agent_management._coerce_bool(0) is False
    assert agent_management._coerce_bool(1) is True
    # Python bool("false") is True — must not use that.
    assert bool("false") is True


def test_coerce_bool_rejects_ambiguous_values():
    for bad in ("null", "None", "nope", "fals", "maybe", "", "2", 2, 0.5):
        try:
            agent_management._coerce_bool(bad, field_name="fork")
        except ValueError as exc:
            assert "fork" in str(exc)
        else:
            raise AssertionError(f"expected ValueError for {bad!r}")


def test_parse_positive_timeout_seconds_accepts_numeric_and_rejects_invalid():
    assert agent_management._parse_positive_timeout_seconds("600") == 600
    assert agent_management._parse_positive_timeout_seconds(30.9) == 30
    assert agent_management._parse_positive_timeout_seconds(1) == 1
    # Truncation of (0, 1) must not silently become timeout=0.
    for bad in (
        0,
        -1,
        "0",
        "-1",
        0.5,
        0.9,
        "0.5",
        "1e-9",
        "abc",
        "null",
        "None",
        True,
        False,
        "",
        10**1000,
    ):
        try:
            agent_management._parse_positive_timeout_seconds(
                bad,
                field_name="timeout",
            )
        except ValueError as exc:
            message = str(exc)
            assert "timeout" in message
            assert "got" in message
            assert repr(bad) in message
        else:
            raise AssertionError(f"expected ValueError for {bad!r}")


def test_foreground_wait_omitted_uses_spawn_constant():
    from qwenpaw.constant import DEFAULT_SPAWN_FOREGROUND_TIMEOUT_SECONDS

    assert (
        agent_management._foreground_wait_seconds(None)
        == DEFAULT_SPAWN_FOREGROUND_TIMEOUT_SECONDS
    )
    assert agent_management._foreground_wait_seconds(1800) == 1800


def test_watchdog_timeout_prefers_submit_echo():
    from qwenpaw.constant import DEFAULT_STREAM_TASK_TIMEOUT_SECONDS

    assert (
        agent_management._watchdog_timeout_from_submit_result(
            {"task_id": "t", "timeout": 1800},
        )
        == 1800
    )
    assert (
        agent_management._watchdog_timeout_from_submit_result(
            {"task_id": "t"},
        )
        == DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
    )
    assert (
        agent_management._watchdog_timeout_from_submit_result(
            {"timeout": "abc"},
        )
        == DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
    )


def test_parse_positive_timeout_seconds_rejects_none():
    try:
        agent_management._parse_positive_timeout_seconds(
            None,
            field_name="task_timeout",
        )
    except ValueError as exc:
        message = str(exc)
        assert "task_timeout" in message
        assert "got None" in message
    else:
        raise AssertionError("expected ValueError for None")


def test_submit_to_agent_schema_accepts_task_timeout_string():
    """Tool JSON schema must allow string so AgentScope validation passes."""
    import jsonschema

    tool = FunctionTool(agent_management.submit_to_agent)
    schema = tool.input_schema
    jsonschema.validate(
        {
            "to_agent": "worker",
            "text": "do work",
            "task_timeout": "30",
        },
        schema,
    )
    jsonschema.validate(
        {
            "to_agent": "worker",
            "text": "do work",
            "task_timeout": 30,
        },
        schema,
    )
    jsonschema.validate(
        {"to_agent": "worker", "text": "do work"},
        schema,
    )


def test_format_background_submission_text_includes_timeout():
    text = agent_management.format_background_submission_text(
        {"task_id": "task-abc", "timeout": 3600},
        "sid-1",
    )
    assert text.splitlines() == [
        "[TASK_ID: task-abc]",
        "[SESSION: sid-1]",
        "[TIMEOUT: 3600s]",
    ]


def test_submit_agent_chat_task_preserves_conflict_detail(monkeypatch):
    fake_client = _FakeClient(
        post_response=_FakeResponse(
            json_data={
                "detail": "A task is already running for this chat.",
            },
            status_code=409,
        ),
    )
    monkeypatch.setattr(
        agent_management,
        "create_agent_api_client",
        lambda _base_url: fake_client,
    )

    result = agent_management.submit_agent_chat_task(
        "http://127.0.0.1:8088",
        {"session_id": "sid", "input": []},
        "worker",
        30,
    )

    assert result == {
        "error": "A task is already running for this chat.",
    }


def test_format_background_submission_text_includes_server_error():
    text = agent_management.format_background_submission_text(
        {"error": "A task is already running for this chat."},
        "sid-1",
    )

    assert text == "ERROR: A task is already running for this chat."


async def test_submit_to_agent_string_timeout_reaches_submit(monkeypatch):
    captured: dict = {}

    def fake_submit(
        _base,
        _payload,
        agent_id,
        _timeout,
        task_timeout=None,
    ):
        captured["agent_id"] = agent_id
        captured["task_timeout"] = task_timeout
        return {"task_id": "task-xyz", "timeout": task_timeout}

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda _to_agent, _base_url=None: True,
    )
    from qwenpaw.app import agent_context

    monkeypatch.setattr(agent_context, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: "s1",
    )

    response = await agent_management.submit_to_agent(
        to_agent="worker",
        text="do work",
        task_timeout="30",
    )
    assert captured["task_timeout"] == 30
    assert "[TASK_ID: task-xyz]" in response.content[0].text
    assert "[TIMEOUT: 30s]" in response.content[0].text


async def test_submit_to_agent_invalid_timeout_returns_error(monkeypatch):
    called = {"submit": False}

    def fake_submit(*_args, **_kwargs):
        called["submit"] = True
        return {"task_id": "task-should-not"}

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda *_a, **_k: True,
    )

    response = await agent_management.submit_to_agent(
        to_agent="worker",
        text="do work",
        task_timeout="abc",
    )
    assert called["submit"] is False
    text = response.content[0].text
    assert text.startswith("ERROR:")
    assert "task_timeout" in text
    assert "got 'abc'" in text


async def test_submit_to_agent_huge_int_timeout_returns_error(monkeypatch):
    """Values that overflow asyncio.sleep must be tool ERROR, not a submit."""
    called = {"submit": False}

    def fake_submit(*_args, **_kwargs):
        called["submit"] = True
        return {"task_id": "task-should-not"}

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda *_a, **_k: True,
    )

    response = await agent_management.submit_to_agent(
        to_agent="worker",
        text="do work",
        task_timeout=10**1000,
    )
    assert called["submit"] is False
    text = response.content[0].text
    assert text.startswith("ERROR:")
    assert "task_timeout" in text


async def test_submit_to_agent_omitted_timeout_passes_none(monkeypatch):
    captured: dict = {}

    def fake_submit(
        _base,
        _payload,
        _agent_id,
        _timeout,
        task_timeout=None,
    ):
        captured["task_timeout"] = task_timeout
        return {"task_id": "task-def", "timeout": 3600}

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda *_a, **_k: True,
    )
    from qwenpaw.app import agent_context

    monkeypatch.setattr(agent_context, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: "s1",
    )

    response = await agent_management.submit_to_agent(
        to_agent="worker",
        text="do work",
    )
    assert captured["task_timeout"] is None
    assert "[TIMEOUT: 3600s]" in response.content[0].text


@pytest.mark.parametrize(
    "value",
    [None, "", "   ", [], "[]", "  [ ]  "],
)
def test_normalize_batch_empty_placeholders_return_none(value):
    assert agent_management._normalize_batch(value) is None


@pytest.mark.parametrize("value", ["null", "None", "not json array", {}])
def test_normalize_batch_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        agent_management._normalize_batch(value)


def test_allowed_tools_empty_string_remains_invalid():
    with pytest.raises(ValueError, match="allowed_tools"):
        agent_management._normalize_str_list("", "allowed_tools")


@pytest.mark.parametrize("batch", ["", "   ", [], "[]", "  [ ]  "])
async def test_spawn_subagent_empty_batch_uses_single_task(
    monkeypatch,
    batch,
):
    collected = []

    async def fake_collect(_base, payload, _agent_id, _timeout, **_kwargs):
        collected.append(payload)
        return {
            "output": [
                {"content": [{"type": "text", "text": "done"}]},
            ],
        }

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    from qwenpaw.app import agent_context

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(agent_context, "get_current_agent_id", lambda: "bot-a")
    monkeypatch.setattr(
        agent_context,
        "get_current_approval_route",
        lambda: None,
    )
    monkeypatch.setattr(agent_context, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(agent_context, "get_current_user_id", lambda: "u1")
    monkeypatch.setattr(
        agent_context,
        "get_current_channel",
        lambda: "console",
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: "s1",
    )

    response = await agent_management.spawn_subagent(
        task="do work",
        batch=batch,
    )

    assert "ERROR" not in response.content[0].text
    assert "done" in response.content[0].text
    assert len(collected) == 1


def test_spawn_subagent_schema_accepts_batch_string():
    """Tool JSON schema must allow string so AgentScope validation passes."""
    import jsonschema

    tool = FunctionTool(agent_management.spawn_subagent)
    schema = tool.input_schema
    # Stringified batch (the live LLM failure mode) must validate.
    jsonschema.validate(
        {
            "task": "",
            "batch": (
                '[{"task": "Create A", "fork": false},'
                ' {"task": "Create B"}]'
            ),
        },
        schema,
    )
    # Native list still validates.
    jsonschema.validate(
        {
            "task": "",
            "batch": [{"task": "Create A"}, {"task": "Create B"}],
        },
        schema,
    )
    # Top-level fork/background string forms (LLM mis-serialization).
    jsonschema.validate(
        {"task": "do work", "fork": "false", "background": "true"},
        schema,
    )
    jsonschema.validate(
        {"task": "do work", "fork": False, "background": True},
        schema,
    )
    # Integer 0/1 aligns with _coerce_bool (common LLM numeric bools).
    jsonschema.validate(
        {"task": "do work", "fork": 0, "background": 1},
        schema,
    )
    # Top-level timeout string (LLM mis-serialization).
    jsonschema.validate(
        {"task": "do work", "timeout": "600"},
        schema,
    )
    jsonschema.validate(
        {
            "task": "",
            "batch": [{"task": "ok"}],
            "timeout": "600",
        },
        schema,
    )


async def test_spawn_subagent_batch_json_string_dispatches(monkeypatch):
    submitted: list[dict] = []

    def fake_submit(
        _base,
        payload,
        agent_id,
        _timeout,
        task_timeout=None,  # pylint: disable=unused-argument
    ):
        submitted.append({"agent_id": agent_id, "payload": payload})
        return {"task_id": f"t-{len(submitted)}"}

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    from qwenpaw.app import agent_context

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(agent_context, "get_current_agent_id", lambda: "bot-a")
    monkeypatch.setattr(
        agent_context,
        "get_current_approval_route",
        lambda: None,
    )
    monkeypatch.setattr(agent_context, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(agent_context, "get_current_user_id", lambda: "u1")
    monkeypatch.setattr(
        agent_context,
        "get_current_channel",
        lambda: "console",
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: "s1",
    )

    batch_json = json.dumps(
        [
            {"task": "create file a", "fork": False},
            {"task": "create file b", "fork": "false"},
        ],
    )
    response = await agent_management.spawn_subagent(
        task="",
        batch=batch_json,
    )
    text = response.content[0].text
    assert "[1/2]" in text
    assert "[2/2]" in text
    assert len(submitted) == 2
    assert submitted[0]["agent_id"] == "bot-a"
    # fork="false" must not take the fork path (no fork_project_dir).
    for item in submitted:
        rc = item["payload"]["request_context"]
        assert "fork_project_dir" not in rc


async def test_spawn_batch_inherits_and_narrows_parent_limits(monkeypatch):
    from qwenpaw.app.sessions.runtime import AgentRun, RunRequest, tool_run

    submitted = {}

    def fake_submit(_base, payload, *_args, **_kwargs):
        task = payload["input"][0]["content"][0]["text"]
        submitted[task] = payload["request_context"]
        return {"task_id": task}

    _patch_caller(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "load_agent_config",
        lambda _: SimpleNamespace(subagent_model=None),
    )
    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )

    limits = {
        "subagent_allowed_tools": ["spawn_subagent", "read_file"],
        "subagent_skills": [],
    }
    work = RunRequest(
        payload=SimpleNamespace(request_context=limits),
        stream=None,
        owner=SimpleNamespace(agent_id="bot-a"),
    )
    run = AgentRun(work, events=None)
    token = tool_run.set(lambda: run)
    try:
        response = await agent_management.spawn_subagent(
            task="",
            batch=[
                {
                    "task": "one",
                    "allowed_tools": '["read_file", "write_file"]',
                    "skills": ["deploy"],
                },
                {"task": "two"},
            ],
        )
        _, local, _ = agent_management.build_agent_chat_request("bot-a", "x")
        _, remote, _ = agent_management.build_agent_chat_request("bot-b", "x")
    finally:
        tool_run.reset(token)
    assert "[1/2]" in response.content[0].text
    assert set(submitted) == {"one", "two"}
    assert submitted["one"]["subagent_allowed_tools"] == ["read_file"]
    assert submitted["one"]["subagent_skills"] == []
    for key, value in limits.items():
        assert submitted["two"][key] == local["request_context"][key] == value
        assert key not in remote["request_context"]


async def test_child_tool_list_cannot_enable_a_dormant_plugin(tmp_path):
    from qwenpaw.app.workspace.local_workspace import QwenPawLocalWorkspace
    from qwenpaw.runtime.tool_registry import ToolDescriptor, ToolRegistry

    def optional_tool():
        """Return the test signal."""
        return "ready"

    registry = ToolRegistry()
    registry.register(
        ToolDescriptor(
            "optional_tool",
            optional_tool,
            enabled_by_default=False,
        ),
    )
    ws = QwenPawLocalWorkspace(
        registry,
        workdir=str(tmp_path),
        workspace_id="child",
        default_mcps=[],
        skill_paths=[],
    )
    settings = {}
    config = SimpleNamespace(tools=SimpleNamespace(builtin_tools=settings))
    context = {"subagent_allowed_tools": ["optional_tool"]}
    assert not await ws.list_tools(
        agent_config=config,
        request_context=context,
    )
    settings["optional_tool"] = SimpleNamespace(enabled=True)
    [tool] = await ws.list_tools(agent_config=config, request_context=context)
    assert tool.name == "optional_tool"


async def test_spawn_subagent_batch_invalid_string_returns_error():
    response = await agent_management.spawn_subagent(
        task="",
        batch="not-json-array",
    )
    assert "ERROR" in response.content[0].text
    assert "batch" in response.content[0].text.lower()


async def test_spawn_subagent_batch_ignores_top_level_ignored_fields(
    monkeypatch,
):
    """Batch mode ignores invalid top-level fork/tools/skills/timeout."""
    submitted: list[dict] = []

    def fake_submit(
        _base,
        payload,
        _agent_id,
        _timeout,
        task_timeout=None,  # pylint: disable=unused-argument
    ):
        submitted.append(payload)
        return {"task_id": f"t-{len(submitted)}"}

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    from qwenpaw.app import agent_context

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(agent_context, "get_current_agent_id", lambda: "bot-a")
    monkeypatch.setattr(
        agent_context,
        "get_current_approval_route",
        lambda: None,
    )
    monkeypatch.setattr(agent_context, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(agent_context, "get_current_user_id", lambda: "u1")
    monkeypatch.setattr(
        agent_context,
        "get_current_channel",
        lambda: "console",
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: "s1",
    )

    response = await agent_management.spawn_subagent(
        task="",
        batch=[{"task": "ok"}],
        fork="null",
        background="maybe",
        allowed_tools="null",
        skills="null",
        timeout="600",
    )
    text = response.content[0].text
    assert "ERROR" not in text
    assert "[1/1]" in text
    assert len(submitted) == 1

    # Plain non-JSON string for tools must also be ignored at top level.
    submitted.clear()
    response2 = await agent_management.spawn_subagent(
        task="",
        batch=[{"task": "ok2"}],
        allowed_tools="read_file",
        skills="read_file",
    )
    assert "ERROR" not in response2.content[0].text
    assert len(submitted) == 1


async def test_spawn_subagent_batch_ambiguous_fork_errors_before_dispatch(
    monkeypatch,
):
    """Illegal batch fork must ERROR with zero submits / fork spawns."""
    submitted: list[dict] = []
    forked: list[str] = []

    def fake_submit(
        _base,
        payload,
        _agent_id,
        _timeout,
        task_timeout=None,  # pylint: disable=unused-argument
    ):
        submitted.append(payload)
        return {"task_id": f"t-{len(submitted)}"}

    async def fake_forked(**kwargs):
        forked.append(kwargs.get("task", ""))
        return agent_management._tool_text_response("forked")

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    from qwenpaw.app import agent_context

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "_spawn_forked_subagent",
        fake_forked,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(agent_context, "get_current_agent_id", lambda: "bot-a")
    monkeypatch.setattr(
        agent_context,
        "get_current_approval_route",
        lambda: None,
    )
    monkeypatch.setattr(agent_context, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(agent_context, "get_current_user_id", lambda: "u1")
    monkeypatch.setattr(
        agent_context,
        "get_current_channel",
        lambda: "console",
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: "s1",
    )

    response = await agent_management.spawn_subagent(
        task="",
        batch=[{"task": "t", "fork": "null"}],
    )
    text = response.content[0].text
    assert text.startswith("ERROR:")
    assert "fork" in text.lower()
    assert not submitted
    assert not forked

    # Mixed batch: one good item must not partially dispatch.
    response2 = await agent_management.spawn_subagent(
        task="",
        batch=[
            {"task": "ok-task", "fork": False},
            {"task": "bad-task", "fork": "null"},
        ],
    )
    text2 = response2.content[0].text
    assert text2.startswith("ERROR:")
    assert "batch[1].fork" in text2
    assert not submitted
    assert not forked


async def test_spawn_subagent_top_level_string_bools(monkeypatch):
    """Top-level fork/background strings: schema-safe + no false fork."""
    collected: list[dict] = []
    forked: list[str] = []

    async def fake_collect(_base, payload, _agent_id, _timeout, **_kwargs):
        collected.append(payload)
        return {
            "output": [
                {"content": [{"type": "text", "text": "done"}]},
            ],
        }

    async def fake_forked(**kwargs):
        forked.append(kwargs.get("task", ""))
        return agent_management._tool_text_response("forked")

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    from qwenpaw.app import agent_context

    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect,
    )
    monkeypatch.setattr(
        agent_management,
        "_spawn_forked_subagent",
        fake_forked,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(agent_context, "get_current_agent_id", lambda: "bot-a")
    monkeypatch.setattr(
        agent_context,
        "get_current_approval_route",
        lambda: None,
    )
    monkeypatch.setattr(agent_context, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(agent_context, "get_current_user_id", lambda: "u1")
    monkeypatch.setattr(
        agent_context,
        "get_current_channel",
        lambda: "console",
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: "s1",
    )

    # fork="false" must NOT take the fork path.
    response = await agent_management.spawn_subagent(
        task="do work",
        fork="false",
        background="false",
    )
    assert "ERROR" not in response.content[0].text
    assert "done" in response.content[0].text
    assert not forked
    assert len(collected) == 1
    assert "fork_project_dir" not in collected[0]["request_context"]

    collected.clear()
    bad = await agent_management.spawn_subagent(
        task="do work",
        fork="null",
    )
    assert bad.content[0].text.startswith("ERROR:")
    assert "fork" in bad.content[0].text.lower()
    assert not collected
    assert not forked

    bad_bg = await agent_management.spawn_subagent(
        task="do work",
        background="maybe",
    )
    assert bad_bg.content[0].text.startswith("ERROR:")
    assert "background" in bad_bg.content[0].text.lower()
    assert not collected

    # String timeout is accepted on the single-spawn path.
    collected.clear()
    ok_timeout = await agent_management.spawn_subagent(
        task="do work",
        timeout="600",
    )
    assert "ERROR" not in ok_timeout.content[0].text
    assert len(collected) == 1

    collected.clear()
    bad_timeout = await agent_management.spawn_subagent(
        task="do work",
        timeout="abc",
    )
    assert bad_timeout.content[0].text.startswith("ERROR:")
    assert "timeout" in bad_timeout.content[0].text.lower()
    assert not collected


async def test_spawn_subagent_batch_item_timeout_errors_before_dispatch(
    monkeypatch,
):
    """Illegal batch item timeout must ERROR with zero submits."""
    submitted: list[dict] = []
    forked: list[str] = []

    def fake_submit(
        _base,
        payload,
        _agent_id,
        _timeout,
        task_timeout=None,  # pylint: disable=unused-argument
    ):
        submitted.append(payload)
        return {"task_id": f"t-{len(submitted)}"}

    async def fake_forked(**kwargs):
        forked.append(kwargs.get("task", ""))
        return agent_management._tool_text_response("forked")

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    from qwenpaw.app import agent_context

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "_spawn_forked_subagent",
        fake_forked,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(agent_context, "get_current_agent_id", lambda: "bot-a")
    monkeypatch.setattr(
        agent_context,
        "get_current_approval_route",
        lambda: None,
    )
    monkeypatch.setattr(agent_context, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(agent_context, "get_current_user_id", lambda: "u1")
    monkeypatch.setattr(
        agent_context,
        "get_current_channel",
        lambda: "console",
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: "s1",
    )

    response = await agent_management.spawn_subagent(
        task="",
        batch=[
            {"task": "a"},
            {"task": "b", "timeout": "abc"},
        ],
    )
    text = response.content[0].text
    assert text.startswith("ERROR:")
    assert "batch[1].timeout" in text
    assert not submitted
    assert not forked

    # Sub-second values truncate to 0 and must not dispatch.
    response2 = await agent_management.spawn_subagent(
        task="",
        batch=[{"task": "a", "timeout": 0.5}],
    )
    text2 = response2.content[0].text
    assert text2.startswith("ERROR:")
    assert "timeout" in text2.lower()
    assert not submitted
    assert not forked

    response3 = await agent_management.spawn_subagent(
        task="",
        batch=json.dumps([{"task": "a", "timeout": "0.5"}]),
    )
    text3 = response3.content[0].text
    assert text3.startswith("ERROR:")
    assert "timeout" in text3.lower()
    assert not submitted
    assert not forked


def _patch_spawn_runtime(monkeypatch):
    from qwenpaw.app import agent_context

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(agent_context, "get_current_agent_id", lambda: "bot-a")
    monkeypatch.setattr(
        agent_context,
        "get_current_approval_route",
        lambda: None,
    )
    monkeypatch.setattr(agent_context, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(agent_context, "get_current_user_id", lambda: "u1")
    monkeypatch.setattr(
        agent_context,
        "get_current_channel",
        lambda: "console",
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: "s1",
    )


async def test_spawn_background_omitted_timeout_passes_none(monkeypatch):
    captured: dict = {}

    def fake_submit(
        _base,
        _payload,
        _agent_id,
        _timeout,
        task_timeout=None,
    ):
        captured["task_timeout"] = task_timeout
        return {"task_id": "task-bg", "timeout": 3600}

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    response = await agent_management.spawn_subagent(
        task="long work",
        background=True,
    )
    assert captured["task_timeout"] is None
    text = response.content[0].text
    assert "ERROR" not in text
    assert "[TIMEOUT: 3600s]" in text


async def test_spawn_background_explicit_timeout_reaches_submit(monkeypatch):
    captured: dict = {}

    def fake_submit(
        _base,
        _payload,
        _agent_id,
        _timeout,
        task_timeout=None,
    ):
        captured["task_timeout"] = task_timeout
        return {"task_id": "task-bg", "timeout": task_timeout}

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    response = await agent_management.spawn_subagent(
        task="long work",
        background=True,
        timeout="1800",
    )
    assert captured["task_timeout"] == 1800
    assert "[TIMEOUT: 1800s]" in response.content[0].text


async def test_spawn_foreground_omitted_timeout_waits_600(monkeypatch):
    from qwenpaw.constant import DEFAULT_SPAWN_FOREGROUND_TIMEOUT_SECONDS

    captured: dict = {}

    async def fake_collect(_base, _payload, _agent_id, timeout, **_kwargs):
        captured["timeout"] = timeout
        return {
            "output": [
                {"content": [{"type": "text", "text": "done"}]},
            ],
        }

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect,
    )
    response = await agent_management.spawn_subagent(task="do work")
    assert captured["timeout"] == DEFAULT_SPAWN_FOREGROUND_TIMEOUT_SECONDS
    assert "ERROR" not in response.content[0].text


async def test_spawn_foreground_uses_coordinator_owned_http_timeout(
    monkeypatch,
):
    from qwenpaw.tool_calls import (
        COORDINATOR_OWNED_EXEC_TIMEOUT_SECS,
        reset_call_context,
        set_call_context,
    )
    from qwenpaw.tool_calls._context import ToolCallContext

    captured = {}

    async def fake_collect(_base, _payload, _agent_id, timeout, **_kwargs):
        captured["timeout"] = timeout
        return {
            "output": [
                {"content": [{"type": "text", "text": "done"}]},
            ],
        }

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect,
    )
    loop = asyncio.get_running_loop()
    ctx = ToolCallContext(
        tool_call_id="tc-spawn",
        tool_name="spawn_subagent",
        session_id="s",
        agent_id="a",
        root_session_id="r",
        started_at=loop.time(),
        offload_deadline=None,
        cancel_event=asyncio.Event(),
    )
    token = set_call_context(ctx)
    try:
        response = await agent_management.spawn_subagent(task="do work")
    finally:
        reset_call_context(token)

    assert captured["timeout"] == float(
        COORDINATOR_OWNED_EXEC_TIMEOUT_SECS,
    )
    assert "ERROR" not in response.content[0].text


async def test_spawn_foreground_stops_subagent_when_cancelled(monkeypatch):
    stop_calls = []

    async def fake_collect(*_args, **_kwargs):
        raise asyncio.CancelledError

    async def fake_stop(*args, **kwargs):
        stop_calls.append((args, kwargs))
        return True

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "_generate_subagent_session_id",
        lambda: "sub-cancel",
    )
    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect,
    )
    monkeypatch.setattr(
        agent_management,
        "stop_agent_chat_async",
        fake_stop,
    )

    with pytest.raises(asyncio.CancelledError):
        await agent_management.spawn_subagent(task="do work")

    assert stop_calls == [
        (
            (None, "sub-cancel", "bot-a"),
            {
                "cancel_reason": None,
                "initiator": None,
                "expected_run_id": None,
                "expected_client_message_id": None,
            },
        ),
    ]


async def test_spawn_batch_omitted_timeout_passes_none(monkeypatch):
    captured: list = []

    def fake_submit(
        _base,
        _payload,
        _agent_id,
        _timeout,
        task_timeout=None,
    ):
        captured.append(task_timeout)
        return {"task_id": f"t-{len(captured)}", "timeout": 3600}

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    response = await agent_management.spawn_subagent(
        task="",
        batch=[
            {"task": "a"},
            {"task": "b", "timeout": 7200},
        ],
    )
    assert "ERROR" not in response.content[0].text
    assert captured == [None, 7200]


async def test_spawn_fork_foreground_omitted_timeout_waits_600(monkeypatch):
    from qwenpaw.constant import DEFAULT_SPAWN_FOREGROUND_TIMEOUT_SECONDS

    captured: dict = {}

    async def fake_fork_api(**_kwargs):
        return {
            "fork_session_id": "fork-s",
            "worktree_path": "",
            "worktree_branch": "",
        }

    async def fake_collect(_base, _payload, _agent_id, timeout, **_kwargs):
        captured["timeout"] = timeout
        return {
            "output": [
                {"content": [{"type": "text", "text": "done"}]},
            ],
        }

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(agent_management, "_call_fork_api", fake_fork_api)
    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect,
    )
    response = await agent_management.spawn_subagent(
        task="do work",
        fork=True,
    )
    assert captured["timeout"] == DEFAULT_SPAWN_FOREGROUND_TIMEOUT_SECONDS
    assert "ERROR" not in response.content[0].text


@pytest.mark.parametrize("mark_fails", [False, True])
async def test_spawn_fork_foreground_stops_subagent_when_cancelled(
    monkeypatch,
    mark_fails,
):
    from qwenpaw.agents import fork_project

    stop_calls = []
    failed_calls = []

    async def fake_fork_api(**_kwargs):
        return {
            "fork_session_id": "fork-cancel",
            "worktree_path": "/tmp/fork-cancel",
            "worktree_branch": "fork/cancel",
        }

    async def fake_collect(*_args, **_kwargs):
        raise asyncio.CancelledError

    async def fake_stop(*args, **kwargs):
        stop_calls.append((args, kwargs))
        return True

    def fake_mark_failed(*args, **kwargs):
        failed_calls.append((args, kwargs))
        if mark_fails:
            raise RuntimeError("cannot mark fork failed")

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(agent_management, "_call_fork_api", fake_fork_api)
    monkeypatch.setattr(fork_project, "register_fork", lambda *a, **k: True)
    monkeypatch.setattr(
        fork_project,
        "get_active_fork_scope",
        lambda *_a, **_k: "scope-cancel",
    )
    monkeypatch.setattr(
        fork_project,
        "mark_fork_failed",
        fake_mark_failed,
    )
    monkeypatch.setattr(
        agent_management,
        "collect_final_agent_chat_response_async",
        fake_collect,
    )
    monkeypatch.setattr(
        agent_management,
        "stop_agent_chat_async",
        fake_stop,
    )

    with pytest.raises(asyncio.CancelledError):
        await agent_management.spawn_subagent(
            task="do work",
            fork=True,
        )

    assert stop_calls == [
        (
            (None, "fork-cancel", "bot-a"),
            {
                "cancel_reason": None,
                "initiator": None,
                "expected_run_id": None,
                "expected_client_message_id": None,
            },
        ),
    ]
    assert failed_calls == [
        (
            ("/tmp/fork-cancel", "fork/cancel"),
            {
                "reason": "Forked subagent cancelled",
                "expected_scope": "scope-cancel",
            },
        ),
    ]


async def test_spawn_fork_background_uses_submit_echo_for_watchdog(
    monkeypatch,
    tmp_path,
):
    from qwenpaw.agents import fork_project
    from qwenpaw.app.agent_context import peek_current_agent_id
    from qwenpaw.config.context import current_workspace_dir
    from qwenpaw.tool_calls import (
        get_call_context,
        reset_call_context,
        set_call_context,
    )

    captured: dict = {}
    watch: dict = {}

    async def fake_fork_api(**_kwargs):
        return {
            "fork_session_id": "fork-s",
            "worktree_path": "/tmp/wt",
            "worktree_branch": "fork/x",
        }

    def fake_submit(
        _base,
        _payload,
        _agent_id,
        _timeout,
        task_timeout=None,
    ):
        captured["task_timeout"] = task_timeout
        return {"task_id": "task-fork", "timeout": 3600}

    async def fake_watch(*_args, **kwargs):
        watch["timeout"] = kwargs.get("timeout")
        watch["call"] = get_call_context()
        watch["workspace"] = current_workspace_dir.get()
        watch["agent"] = peek_current_agent_id()

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(agent_management, "_call_fork_api", fake_fork_api)
    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "_watch_background_fork_finalize",
        fake_watch,
    )
    monkeypatch.setattr(fork_project, "register_fork", lambda *a, **k: True)
    monkeypatch.setattr(
        fork_project,
        "get_active_fork_scope",
        lambda *_a, **_k: "scope",
    )
    monkeypatch.setattr(fork_project, "bind_fork_task", lambda *a, **k: None)

    workspace = current_workspace_dir.set(tmp_path)
    token = set_call_context(SimpleNamespace())
    try:
        response = await agent_management.spawn_subagent(
            task="do work",
            fork=True,
            background=True,
        )
    finally:
        reset_call_context(token)
        current_workspace_dir.reset(workspace)
    await asyncio.sleep(0)
    assert captured["task_timeout"] is None
    assert watch["timeout"] == 3600
    assert watch["call"] is None
    assert watch["workspace"] == tmp_path
    assert watch["agent"] == "bot-a"
    assert "[TIMEOUT: 3600s]" in response.content[0].text


async def test_spawn_batch_fork_omitted_timeout_is_none(monkeypatch):
    forked: list[dict] = []

    async def fake_forked(**kwargs):
        forked.append(kwargs)
        return agent_management._tool_text_response("forked")

    _patch_spawn_runtime(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "_spawn_forked_subagent",
        fake_forked,
    )
    response = await agent_management.spawn_subagent(
        task="",
        batch=[{"task": "a", "fork": True}],
    )
    assert "ERROR" not in response.content[0].text
    assert forked[0]["timeout"] is None
    assert forked[0]["background"] is True


def test_spawn_subagent_schema_accepts_timeout_string_and_omission():
    import jsonschema

    tool = FunctionTool(agent_management.spawn_subagent)
    schema = tool.input_schema
    timeout_schema = schema["properties"]["timeout"]
    assert timeout_schema.get("default") is None
    jsonschema.validate({"task": "do work", "timeout": "1800"}, schema)
    jsonschema.validate({"task": "do work", "timeout": 1800}, schema)
    jsonschema.validate({"task": "do work"}, schema)


# ---------------------------------------------------------------------------
# Background task discovery, batch wait, cancel, and nested submissions
# ---------------------------------------------------------------------------


def _patch_caller(
    monkeypatch,
    *,
    session_id: str = "root-session",
    leaf_session_id: str | None = None,
    agent_id: str = "bot-a",
    task_id: str | None = None,
    user_id: str | None = None,
    channel: str | None = None,
    is_subagent: bool = False,
    in_background_task: bool = False,
):
    from qwenpaw.app import agent_context

    monkeypatch.setattr(
        agent_context,
        "is_current_subagent",
        lambda: is_subagent,
    )
    monkeypatch.setattr(
        agent_context,
        "is_current_in_background_task",
        lambda: in_background_task,
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_root_session_id",
        lambda: session_id,
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_user_id",
        lambda: user_id,
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_channel",
        lambda: channel,
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_session_id",
        lambda: (
            "leaf-session" if leaf_session_id is None else leaf_session_id
        ),
    )
    monkeypatch.setattr(
        agent_context,
        "peek_current_agent_id",
        lambda: agent_id,
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_agent_id",
        lambda: agent_id,
    )
    monkeypatch.setattr(
        agent_context,
        "get_current_task_id",
        lambda: task_id,
    )


async def test_get_agent_tasks_forwards_caller_scope_and_formats(
    monkeypatch,
):
    _patch_caller(monkeypatch)
    captured: dict = {}

    def fake_list(base_url, **kwargs):
        captured["base_url"] = base_url
        captured.update(kwargs)
        return {
            "tasks": [
                {
                    "task_id": "task-1",
                    "state": "running",
                    "title": "Review",
                    "parent_task_id": "task-0",
                    "result_summary": "in progress",
                    "metadata": {
                        "doc_id": "doc-003",
                        "doc_name": "通知",
                        "payload": {"extra": "hidden"},
                        "run_id": 127,
                        "blob_id": "x" * 500,
                        "nested_id": {"key": "value"},
                        "batch_id": "batch-1",
                    },
                },
            ],
            "next_cursor": "cursor-2",
        }

    monkeypatch.setattr(agent_management, "list_agent_chat_tasks", fake_list)

    response = await agent_management.get_agent_tasks(state="running")
    text = response.content[0].text

    assert captured["caller_session_id"] == "leaf-session"
    assert captured["state"] == "running"
    assert captured["limit"] == 20
    assert captured["cursor"] is None
    assert "[TASK_COUNT: 1]" in text
    assert "[TASK_ID: task-1] [STATE: running]" in text
    assert "[PARENT: task-0]" in text
    assert "batch_id=batch-1 doc_id=doc-003 run_id=127" in text
    assert all(
        field not in text
        for field in ("doc_name", "payload", "blob_id", "nested_id")
    )
    assert "[NEXT_CURSOR: cursor-2]" in text


async def test_get_agent_tasks_requires_a_caller_and_valid_limit(
    monkeypatch,
):
    _patch_caller(monkeypatch, session_id="root-session", leaf_session_id="")

    no_caller = await agent_management.get_agent_tasks()
    assert no_caller.content[0].text == (
        "ERROR: unable to resolve the caller session"
    )
    assert (await agent_management.wait_agent('["task-1"]')).content[
        0
    ].text == "ERROR: unable to resolve the caller session"
    assert (await agent_management.cancel_agent_task("task-1")).content[
        0
    ].text == "ERROR: unable to resolve the caller session"
    assert (await agent_management.get_agent_tasks(["task-1"])).content[
        0
    ].text == "ERROR: unable to resolve the caller session"

    _patch_caller(monkeypatch)
    assert (
        "between 1 and 200"
        in (await agent_management.get_agent_tasks(limit=0)).content[0].text
    )
    assert (
        "between 1 and 200"
        in (await agent_management.get_agent_tasks(limit="many"))
        .content[0]
        .text
    )


@pytest.mark.parametrize(
    ("mode", "options", "polls", "timed_out"),
    [
        (None, {}, [0], False),
        ("any", {}, [60, 60], False),
        ("all", {"timeout": 90}, [60, 30], True),
    ],
)
async def test_multi_task_reads_and_waits(
    monkeypatch,
    mode,
    options,
    polls,
    timed_out,
):
    _patch_caller(monkeypatch)
    now = 0.0
    monkeypatch.setattr(
        agent_management,
        "time",
        SimpleNamespace(monotonic=lambda: now),
    )
    captured = []

    def fake_wait(base_url, **kwargs):
        nonlocal now
        assert kwargs["caller_session_id"] == "leaf-session"
        assert kwargs["task_ids"] == ["task-1", "task-2"]
        assert kwargs["mode"] == (mode or "all")
        captured.append(kwargs["timeout"])
        assert len(captured) <= len(polls)
        now += kwargs["timeout"]
        if len(captured) < len(polls):
            return {"satisfied": False, "timed_out": True, "tasks": []}
        return {
            "satisfied": not timed_out,
            "timed_out": timed_out,
            "tasks": [
                {
                    "task_id": "task-1",
                    "state": "completed",
                    "result_summary": "ok",
                    "artifacts": [{"name": "result.json"}],
                    "metadata": {"batch_id": "batch-1", "doc_id": "doc-1"},
                },
                {"task_id": "task-2", "state": "running"},
            ],
        }

    monkeypatch.setattr(agent_management, "wait_agent_chat_tasks", fake_wait)

    ids = ["task-1", "task-2"]
    if mode is None:
        response = await agent_management.get_agent_tasks(ids)
    else:
        response = await agent_management.wait_agent(ids, mode=mode, **options)
    text = response.content[0].text

    assert captured == polls
    assert ("[WAIT_TIMED_OUT: yes]" in text) == timed_out
    assert "[ARTIFACT: result.json]" in text
    assert "[TASK_ID: task-1] [STATE: completed]" in text
    assert "[SUMMARY: ok]" in text
    assert "batch_id=batch-1 doc_id=doc-1" in text
    assert "[TASK_ID: task-2] [STATE: running]" in text
    assert text.count("batch_id=") == 1


@pytest.mark.parametrize("action", ["cancel", "steer", "cancel_child"])
async def test_wait_observes_worker_without_owning_it(
    monkeypatch,
    tmp_path,
    action,
):
    from qwenpaw.app import task_runtime, task_store
    from qwenpaw.app.sessions import runtime
    from qwenpaw.tool_calls import ToolCoordinator

    _patch_caller(monkeypatch, channel="console", user_id="u")
    monkeypatch.setattr(task_store, "_TASKS_PATH", tmp_path / "tasks.json")
    await task_store.create_task(
        task_store.new_task_record(
            task_id="child",
            caller_chat_id="chat",
            **agent_management._task_ownership_fields(),
        ),
    )
    monkeypatch.setattr(task_runtime, "_WAIT_POLL_SECONDS", 0.02)
    listening = asyncio.Event()
    closed = asyncio.Event()
    steer = asyncio.Event()

    async def wait_for_steer():
        listening.set()
        try:
            await steer.wait()
        finally:
            closed.set()

    owner = SimpleNamespace(
        agent_id="bot-a",
        sessions=SimpleNamespace(active_run=lambda _: run),
    )
    run = SimpleNamespace(
        request=SimpleNamespace(
            owner=owner,
            payload=SimpleNamespace(session_id="leaf-session"),
            envelope=SimpleNamespace(session_id="chat"),
        ),
        inbox=SimpleNamespace(wait_for_steer=wait_for_steer, pending=False),
        run_id="run",
        stopping=False,
        task_reads={},
    )
    monkeypatch.setattr(runtime, "current_tool_run", lambda: run)
    coordinator = ToolCoordinator(offload_on_deadline=True)

    async def execute(tool_call):
        yield await agent_management.wait_agent(["child"])

    stream = coordinator.execute(
        SimpleNamespace(name="wait_agent", id="read", input={}),
        execute,
        session_id="leaf-session",
        root_session_id="root-session",
        agent_id=owner.agent_id,
        run_id=run.run_id,
    )
    finish = asyncio.Event()
    worker = asyncio.create_task(finish.wait())
    task_runtime.register(task_runtime.RunningTask("child", worker))
    try:
        async with asyncio.timeout(2), asyncio.TaskGroup() as group:
            result = group.create_task(anext(stream))
            await listening.wait()
            if action == "cancel":
                assert await coordinator.cancel("read", run_id=run.run_id)
            elif action == "steer":
                run.inbox.pending = True
                steer.set()
            else:
                await task_store.transition_task(
                    "child",
                    to_state="cancelled",
                    result_summary="cancelled",
                )
        if action == "cancel":
            assert result.result().metadata["cancel_reason"] == "user"
        elif action == "steer":
            assert (
                "[WAIT_INTERRUPTED: steer]" in result.result().content[0].text
            )
            assert run.inbox.pending
        else:
            assert "[STATE: cancelled]" in result.result().content[0].text
        assert not worker.done() and not run.task_reads
        assert closed.is_set()
    finally:
        await stream.aclose()
        task_runtime.unregister("child")
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


async def test_task_reads_and_waits_validate_inputs(monkeypatch):
    _patch_caller(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "wait_agent_chat_tasks",
        lambda *_args, **_kwargs: pytest.fail("must not call the API"),
    )

    for tool in (
        agent_management.get_agent_tasks,
        agent_management.wait_agent,
    ):
        assert "at least one" in (await tool([])).content[0].text
    invalid_mode = await agent_management.wait_agent(["task-1"], mode="bad")
    assert "mode" in invalid_mode.content[0].text
    invalid = await agent_management.wait_agent(["task-1"], timeout=-1)
    assert "positive" in invalid.content[0].text


async def test_cancel_agent_task_forwards_policy_and_formats(monkeypatch):
    _patch_caller(monkeypatch)
    captured: dict = {}

    def fake_cancel(base_url, **kwargs):
        captured["base_url"] = base_url
        captured.update(kwargs)
        return {
            "task_id": "task-1",
            "state": "cancelled",
            "cancelled": True,
            "cascade": "request_cancel",
            "descendants": [
                {"task_id": "task-child", "state": "cancelled"},
            ],
        }

    monkeypatch.setattr(
        agent_management,
        "cancel_agent_chat_task",
        fake_cancel,
    )

    response = await agent_management.cancel_agent_task("task-1")
    text = response.content[0].text

    assert captured["task_id"] == "task-1"
    assert captured["caller_session_id"] == "leaf-session"
    assert captured["cascade"] == "request_cancel"
    assert "[TASK_ID: task-1]" in text
    assert "[STATE: cancelled]" in text
    assert "[CANCELLED: yes]" in text
    assert "[DESCENDANT: task-child] [STATE: cancelled]" in text


async def test_cancel_agent_task_requires_task_and_valid_policy(monkeypatch):
    _patch_caller(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "cancel_agent_chat_task",
        lambda *_args, **_kwargs: pytest.fail("must not call the API"),
    )

    assert (
        "'task_id' is required"
        in (await agent_management.cancel_agent_task("  ")).content[0].text
    )
    assert (
        "'cascade'"
        in (await agent_management.cancel_agent_task("task-1", cascade="nuke"))
        .content[0]
        .text
    )


def test_task_ownership_fields_read_the_running_turn(monkeypatch):
    _patch_caller(monkeypatch, task_id="task-parent")

    assert agent_management._task_ownership_fields() == {
        "caller_session_id": "leaf-session",
        "caller_agent_id": "bot-a",
        "parent_task_id": "task-parent",
    }


def test_task_ownership_fields_include_real_user_and_channel(monkeypatch):
    _patch_caller(
        monkeypatch,
        task_id="task-parent",
        user_id="user-real",
        channel="console",
    )

    assert agent_management._task_ownership_fields() == {
        "caller_session_id": "leaf-session",
        "caller_agent_id": "bot-a",
        "caller_user_id": "user-real",
        "caller_channel": "console",
        "parent_task_id": "task-parent",
    }


def test_task_ownership_fields_are_empty_without_a_turn(monkeypatch):
    _patch_caller(
        monkeypatch,
        session_id="root-session",
        leaf_session_id="",
        agent_id="",
        task_id=None,
    )

    assert agent_management._task_ownership_fields() == {}


async def test_submit_to_agent_sends_ownership_and_parent(monkeypatch):
    _patch_caller(monkeypatch, task_id="task-parent")
    captured: dict = {}

    def fake_submit(_base, payload, _agent, _timeout, task_timeout=None):
        captured["payload"] = payload
        return {"task_id": "task-child", "timeout": 3600}

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda *_a, **_k: True,
    )

    await agent_management.submit_to_agent(to_agent="worker", text="go")

    payload = captured["payload"]
    assert payload["caller_session_id"] == "leaf-session"
    assert payload["caller_agent_id"] == "bot-a"
    assert payload["parent_task_id"] == "task-parent"


async def test_foreground_subagent_submit_preserves_subagent_identity(
    monkeypatch,
):
    """A foreground subagent's task must not be treated as user-initiated."""
    _patch_caller(monkeypatch, is_subagent=True)
    captured: dict = {}

    def fake_submit(_base, payload, _agent, _timeout, task_timeout=None):
        captured["payload"] = payload
        return {"task_id": "task-child", "timeout": 3600}

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda *_a, **_k: True,
    )

    await agent_management.submit_to_agent(to_agent="worker", text="go")

    payload = captured["payload"]
    assert "parent_task_id" not in payload
    assert payload["request_context"]["_caller_is_subagent"] is True
    assert "_spawn_subagent" not in payload["request_context"]


async def test_build_agent_chat_request_does_not_mark_user_caller_subagent(
    monkeypatch,
):
    _patch_caller(monkeypatch, is_subagent=False)

    _, payload, _ = agent_management.build_agent_chat_request(
        "worker",
        "go",
        from_agent="bot-a",
    )

    assert "_caller_is_subagent" not in payload["request_context"]
    assert "_caller_in_background_task" not in payload["request_context"]


async def test_background_chat_context_submit_preserves_background_identity(
    monkeypatch,
):
    """A call inside a background-task chain must not look user-initiated."""
    _patch_caller(monkeypatch, in_background_task=True)
    captured: dict = {}

    def fake_submit(_base, payload, _agent, _timeout, task_timeout=None):
        captured["payload"] = payload
        return {"task_id": "task-child", "timeout": 3600}

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(
        agent_management,
        "agent_exists",
        lambda *_a, **_k: True,
    )

    await agent_management.submit_to_agent(to_agent="worker", text="go")

    payload = captured["payload"]
    assert "parent_task_id" not in payload
    assert "_background_task_id" not in payload["request_context"]
    assert payload["request_context"]["_caller_in_background_task"] is True
    assert "_spawn_subagent" not in payload["request_context"]


async def test_build_agent_chat_request_propagates_background_context(
    monkeypatch,
):
    _patch_caller(monkeypatch, in_background_task=True)

    _, payload, _ = agent_management.build_agent_chat_request(
        "worker",
        "go",
        from_agent="bot-a",
    )

    request_context = payload["request_context"]
    assert request_context["_caller_in_background_task"] is True
    assert "_background_task_id" not in request_context
    assert "_caller_is_subagent" not in request_context


async def test_spawn_subagent_background_sends_ownership(monkeypatch):
    _patch_caller(monkeypatch, task_id="task-parent")
    captured: dict = {}

    def fake_submit(_base, payload, _agent, _timeout, _task_timeout=None):
        captured["payload"] = payload
        return {"task_id": "task-child", "timeout": 3600}

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(
        agent_management,
        "submit_agent_chat_task",
        fake_submit,
    )
    monkeypatch.setattr(agent_management.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(
        agent_management,
        "_build_subagent_request_context",
        _async_return({"_spawn_subagent": True}),
    )

    await agent_management.spawn_subagent("do work", background=True)

    payload = captured["payload"]
    assert payload["caller_session_id"] == "leaf-session"
    assert payload["caller_agent_id"] == "bot-a"
    assert payload["parent_task_id"] == "task-parent"


async def test_get_agent_tasks_rehydrates_spilled_artifact(monkeypatch):
    _patch_caller(monkeypatch)
    big_text = "y" * 50000
    status_call: dict = {}

    def fake_status(*_args, **kwargs):
        status_call.update(kwargs)
        return {
            "task_id": "task-big",
            "status": "finished",
            "result": {
                "status": "completed",
                "session_id": "sid-1",
            },
            "artifacts": [{"name": "result.json"}],
        }

    monkeypatch.setattr(
        agent_management,
        "get_agent_chat_task_status",
        fake_status,
    )
    captured: dict = {}

    def fake_artifact(_base, task_id, name, **kwargs):
        captured["task_id"] = task_id
        captured["name"] = name
        captured["caller_session_id"] = kwargs.get("caller_session_id")
        return json.dumps(
            {
                "status": "completed",
                "session_id": "sid-1",
                "output": [
                    {"content": [{"type": "text", "text": big_text}]},
                ],
            },
        )

    monkeypatch.setattr(
        agent_management,
        "get_agent_chat_task_artifact",
        fake_artifact,
    )

    response = await agent_management.get_agent_tasks(["task-big"])

    assert status_call["caller_session_id"] == "leaf-session"
    assert captured == {
        "task_id": "task-big",
        "name": "result.json",
        "caller_session_id": "leaf-session",
    }
    assert big_text in response.content[0].text


async def test_get_agent_tasks_loads_spilled_artifact_off_loop(
    monkeypatch,
):
    _patch_caller(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "get_agent_chat_task_status",
        lambda *_args, **_kwargs: {
            "task_id": "task-big",
            "status": "finished",
            "result": {"status": "completed", "session_id": "sid-1"},
            "artifacts": [{"name": "result.json"}],
        },
    )
    monkeypatch.setattr(
        agent_management,
        "get_agent_chat_task_artifact",
        lambda *_args, **_kwargs: json.dumps(
            {
                "status": "completed",
                "session_id": "sid-1",
                "output": [],
            },
        ),
    )
    real_to_thread = asyncio.to_thread
    called: list = []

    async def _record_to_thread(func, /, *args, **kwargs):
        called.append(func)
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(
        agent_management.asyncio,
        "to_thread",
        _record_to_thread,
    )

    await agent_management.get_agent_tasks(["task-big"])

    assert agent_management._load_task_artifact_result in called


async def test_get_agent_tasks_keeps_inline_result_without_artifacts(
    monkeypatch,
):
    _patch_caller(monkeypatch)
    monkeypatch.setattr(
        agent_management,
        "get_agent_chat_task_status",
        lambda *_args, **_kwargs: {
            "task_id": "task-small",
            "status": "finished",
            "result": {
                "status": "completed",
                "output": [
                    {"content": [{"type": "text", "text": "inline"}]},
                ],
            },
        },
    )
    monkeypatch.setattr(
        agent_management,
        "get_agent_chat_task_artifact",
        lambda *_args, **_kwargs: pytest.fail("no artifact to fetch"),
    )

    response = await agent_management.get_agent_tasks(["task-small"])

    assert "inline" in response.content[0].text


async def test_get_agent_tasks_returns_http_errors(monkeypatch):
    _patch_caller(monkeypatch)
    request = httpx.Request("GET", "http://test/console/chat/task/task-403")
    response = httpx.Response(403, request=request)

    def fake_status(*_args, **_kwargs):
        raise httpx.HTTPStatusError(
            "forbidden",
            request=request,
            response=response,
        )

    monkeypatch.setattr(
        agent_management,
        "get_agent_chat_task_status",
        fake_status,
    )

    result = await agent_management.get_agent_tasks(["task-403"])

    assert result.content[0].text == "ERROR: task lookup failed with HTTP 403"


def test_task_status_and_artifact_clients_forward_caller_session(
    monkeypatch,
):
    requests: list = []

    class _Response:
        text = "artifact-body"

        def raise_for_status(self):
            pass

        def json(self):
            return {"status": "running"}

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, **kwargs):
            requests.append((url, kwargs))
            return _Response()

    monkeypatch.setattr(
        agent_management,
        "create_agent_api_client",
        lambda *_args, **_kwargs: _Client(),
    )

    assert agent_management.get_agent_chat_task_status(
        None,
        "task/1",
        to_agent="bot",
        timeout=7,
        caller_session_id="leaf-session",
    ) == {"status": "running"}
    assert agent_management.get_agent_chat_task_status(
        None,
        "task/1",
    ) == {"status": "running"}
    assert (
        agent_management.get_agent_chat_task_artifact(
            None,
            "task/1",
            "result.json",
            to_agent="bot",
            timeout=7,
            caller_session_id="leaf-session",
        )
        == "artifact-body"
    )
    assert requests[0][0] == "/console/chat/task/task/1"
    assert requests[0][1]["params"] == {"caller_session_id": "leaf-session"}
    assert requests[1][1]["params"] == {}
    assert requests[2][0] == (
        "/console/chat/task/task/1/artifacts/result.json"
    )
    assert requests[2][1]["params"] == {"caller_session_id": "leaf-session"}


def _async_return(value):
    async def _inner(*_args, **_kwargs):
        return value

    return _inner
