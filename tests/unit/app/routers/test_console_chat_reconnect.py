# -*- coding: utf-8 -*-
"""Unit tests for the ``POST /console/chat`` reconnect branch.

When a client reconnects to a chat whose run already finished (the
tracker cleaned it up between the status poll and the reconnect), the
endpoint must answer with an immediately-terminated SSE stream so the
client's stream reader completes normally and falls back to loading the
persisted history. Returning ``None`` produced a JSON ``null`` body,
which left the chat UI blank until a manual refresh.
"""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from qwenpaw.app.base_path import BasePathMiddleware
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.chats import api as chat_api
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.exception_handlers import register_exception_handlers
from qwenpaw.app.routers.console import (
    _extract_session_and_payload,
    post_console_chat,
)
from qwenpaw.app.routers.remote_access import runtime_router
from qwenpaw.remote_access.operation_dispatcher import RelayLocalApi
from qwenpaw.remote_access.run_state import RelayRuns
from qwenpaw.app.task_tracker import TaskTracker
from qwenpaw.schemas import AgentRequest, Message, Role, TextContent


@pytest.fixture
def console_workspace(workspace_mock):
    """Workspace with a console channel, chat manager, and empty tracker."""
    console_channel = MagicMock(name="ConsoleChannel")
    console_channel.resolve_session_id = MagicMock(
        return_value="console:default",
    )
    # stream_one must never run for a reconnect: sentinel async generator
    # that records invocation.
    stream_calls: list = []

    async def _stream_one(payload):
        stream_calls.append(payload)
        yield "data: should-not-happen\n\n"

    console_channel.stream_one = _stream_one
    console_channel.stream_calls = stream_calls
    workspace_mock.channel_manager.get_channel = AsyncMock(
        return_value=console_channel,
    )
    workspace_mock.console_channel = console_channel

    chat = MagicMock(name="ChatSpec")
    chat.id = "chat-1"
    chat.name = "New Chat"
    workspace_mock.chat_manager = MagicMock(name="ChatManager")
    workspace_mock.chat_manager.can_start_run = AsyncMock(return_value=True)
    workspace_mock.chat_manager.get_or_create_chat = AsyncMock(
        return_value=chat,
    )

    # Real tracker with no active run: attach() returns None.
    workspace_mock.task_tracker = TaskTracker()
    return workspace_mock


@pytest.fixture
def app(manager_mock, console_workspace) -> FastAPI:
    """A fresh FastAPI app mounting only the console router under /api."""
    from qwenpaw.app.routers.console import router as console_router

    application = FastAPI()
    application.state.multi_agent_manager = manager_mock
    application.include_router(console_router, prefix="/api")
    return application


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.mark.asyncio
async def test_duplicate_chat_identity_blocks_console_requests(
    app,
    console_workspace,
    tmp_path,
):
    repo = JsonChatRepository(tmp_path / "chats.json")
    manager = ChatManager(repo=repo)
    console_workspace.chat_manager = manager
    identity = {
        "session_id": "console:default",
        "user_id": "default",
        "channel": "console",
    }
    for key in ("first", "second"):
        await repo.upsert_chat(ChatSpec(id=key, **identity))
    before = await repo.load()
    register_exception_handlers(app)
    app.include_router(chat_api.router, prefix="/api")
    app.dependency_overrides[chat_api.get_workspace] = (
        lambda: console_workspace
    )
    app.dependency_overrides[chat_api.get_chat_manager] = lambda: manager
    message = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as http:
        responses = [
            await http.get("/api/chats/first/messages"),
            await http.get("/api/chats/second/messages"),
            await http.post("/api/console/chat/stop?chat_id=second"),
            await http.post(
                "/api/console/chat",
                json={**identity, "reconnect": True},
            ),
            await http.post(
                "/api/console/chat",
                json={**identity, "input": [message]},
            ),
        ]
    for response in responses:
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "CHAT_IDENTITY_CONFLICT"
    assert console_workspace.console_channel.stream_calls == []
    assert await repo.load() == before


def test_reconnect_without_active_run_returns_empty_sse(
    client,
    console_workspace,
):
    response = client.post(
        "/api/console/chat",
        json={
            "reconnect": True,
            "session_id": "console:default",
            "user_id": "default",
            "channel": "console",
        },
    )

    assert response.status_code == 200
    content_type = response.headers.get("content-type", "")
    assert content_type.startswith("text/event-stream")
    assert response.text == ""
    # A reconnect must attach only — never start a fresh run with the
    # (empty) reconnect payload.
    assert console_workspace.console_channel.stream_calls == []


def test_extract_payload_preserves_user_message_metadata():
    payload = _extract_session_and_payload(
        AgentRequest(
            input=[
                Message(
                    role=Role.USER,
                    content=[TextContent(text="continue")],
                    metadata={
                        "qwenpaw_client_message_id": "client-new",
                    },
                ),
            ],
        ),
    )

    assert payload["message_metadata"] == {
        "qwenpaw_client_message_id": "client-new",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("mount", ["", "/工作 台/api"])
async def test_reconnect_with_active_run_replays_buffer_and_marker(
    app,
    console_workspace,
    monkeypatch,
    mount,
):
    tracker = console_workspace.task_tracker
    app.state.relay_runs = RelayRuns()
    app.include_router(runtime_router)
    if mount:
        app.add_middleware(BasePathMiddleware, base_path=mount)
    monkeypatch.setenv("QWENPAW_RUNTIME_INTERNAL_TOKEN", "runtime-secret")
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app))
    hub = RelayLocalApi(
        lambda: (
            f"http://127.0.0.1:19088{mount}",
            {"X-QwenPaw-Runtime-Token": "runtime-secret"},
        ),
        client=client,
    )
    node_id = str(uuid4())
    run_id = f"{node_id}.{'a' * 64}.{'b' * 32}"
    release = asyncio.Event()

    async def slow_stream(_payload):
        yield "data: first\n\n"
        await release.wait()

    await tracker.attach_or_start("chat-1", None, slow_stream)
    # Let the producer buffer the first event before reconnecting.
    for _ in range(10):
        await asyncio.sleep(0)

    request = Request(
        scope={
            "type": "http",
            "method": "POST",
            "path": "/api/console/chat",
            "query_string": b"",
            "headers": [(b"x-qwenpaw-relay-run", run_id.encode())],
            "app": app,
        },
    )
    response = await post_console_chat(
        request_data={
            "reconnect": True,
            "session_id": "console:default",
            "user_id": "default",
            "channel": "console",
        },
        request=request,
    )

    iterator = response.body_iterator
    assert await anext(iterator) == "data: first\n\n"
    await iterator.aclose()
    assert (await hub.sync_runs(node_id, []))["runs"] == [run_id]
    assert await tracker.has_active_tasks()
    response = await post_console_chat(
        request_data={
            "reconnect": True,
            "session_id": "console:default",
            "user_id": "default",
            "channel": "console",
        },
        request=request,
    )
    received: list[str] = []

    async def _consume() -> None:
        async for chunk in response.body_iterator:
            received.append(chunk)
            # End the producer once the replay part is over.
            if "replay_end" in chunk:
                release.set()

    try:
        # Bounded wait: without the marker the stream never ends —
        # fail fast instead of hanging the test session.
        await asyncio.wait_for(_consume(), timeout=5)
    finally:
        release.set()

    assert received[0] == "data: first\n\n"
    payload = json.loads(received[1][len("data: ") :])
    assert payload == {"type": "replay_end"}
    # No fresh run was started by the reconnect.
    assert console_workspace.console_channel.stream_calls == []
    await asyncio.sleep(0)
    completed = await hub.sync_runs(node_id, [])
    assert completed == {"runs": [], "finished": [run_id]}
    acknowledged = await hub.sync_runs(node_id, [run_id])
    assert acknowledged == {"runs": [], "finished": []}
    await client.aclose()


@pytest.mark.asyncio
async def test_reconnect_can_request_one_materialized_replay_snapshot(
    app,
    console_workspace,
):
    """Chat can replace a replay prefix with one equivalent response."""
    from starlette.requests import Request
    from qwenpaw.app.routers.console import post_console_chat

    tracker = console_workspace.task_tracker
    release = asyncio.Event()
    response_sse = (
        'data: {"id":"response-1","object":"response",'
        '"status":"in_progress","output":[]}\n\n'
    )
    message_sse = (
        'data: {"id":"message-1","object":"message",'
        '"type":"message","role":"assistant",'
        '"status":"in_progress","content":[]}\n\n'
    )
    content_sse = (
        'data: {"type":"text","object":"content",'
        '"msg_id":"message-1","delta":true,"text":"partial"}\n\n'
    )

    async def slow_stream(_payload):
        yield response_sse
        yield message_sse
        yield content_sse
        await release.wait()

    await tracker.attach_or_start("chat-1", None, slow_stream)
    for _ in range(10):
        await asyncio.sleep(0)

    request = Request(
        scope={
            "type": "http",
            "method": "POST",
            "path": "/api/console/chat",
            "query_string": b"materialized_replay=1",
            "headers": [],
            "app": app,
        },
    )
    streamed = await post_console_chat(
        request_data={
            "reconnect": True,
            "session_id": "console:default",
            "user_id": "default",
            "channel": "console",
        },
        request=request,
    )
    received: list[str] = []

    async def _consume() -> None:
        async for chunk in streamed.body_iterator:
            received.append(chunk)
            if "replay_end" in chunk:
                release.set()

    try:
        await asyncio.wait_for(_consume(), timeout=5)
    finally:
        release.set()

    snapshot = json.loads(received[0][len("data: ") :])
    assert snapshot["object"] == "response"
    assert snapshot["output"][0]["content"][0]["text"] == "partial"
    assert json.loads(received[1][len("data: ") :]) == {
        "type": "replay_end",
    }


@pytest.mark.asyncio
async def test_new_message_rejects_active_run(
    app,
    console_workspace,
    monkeypatch,
):
    """A non-reconnect payload must not silently attach to an active run."""
    from starlette.requests import Request
    from qwenpaw.app.routers import console

    tracker = console_workspace.task_tracker
    release = asyncio.Event()

    async def slow_stream(_payload):
        await release.wait()
        yield "data: existing\n\n"

    await tracker.attach_or_start("chat-1", None, slow_stream)
    monkeypatch.setattr(
        console,
        "_persist_pending_project_dirs",
        AsyncMock(side_effect=lambda _ws, chat, _payload: chat),
    )

    request = Request(
        scope={
            "type": "http",
            "method": "POST",
            "path": "/api/console/chat",
            "query_string": b"",
            "headers": [],
            "app": app,
        },
    )

    try:
        with pytest.raises(HTTPException) as exc_info:
            await console.post_console_chat(
                request_data={
                    "session_id": "console:default",
                    "user_id": "default",
                    "channel": "console",
                    "input": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "new message"},
                            ],
                        },
                    ],
                },
                request=request,
            )
    finally:
        release.set()

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == (
        "A task is already running for this chat. Wait for it to finish or "
        "use a different session_id."
    )
    assert console_workspace.console_channel.stream_calls == []


@pytest.mark.parametrize("parent", [None, "active", "expired"])
def test_console_binds_tool_owner_before_streaming(
    client,
    app,
    console_workspace,
    parent,
):
    console_workspace.agent_id = "child-agent"
    coordinator = MagicMock()
    app.state.app_services = MagicMock(tool_coordinator=coordinator)
    root = ("root-agent", "root") if parent == "active" else None
    coordinator.resolve_parent_chat.return_value = root
    headers = {"X-QwenPaw-Parent-Tool": parent} if parent else {}
    response = client.post(
        "/api/console/chat",
        headers=headers,
        json={
            "session_id": "shared",
            "user_id": "user",
            "input": [
                {"role": "user", "content": [{"type": "text", "text": "q"}]},
            ],
            "request_context": {"tool_chat_id": "wrong"},
        },
    )
    assert response.status_code == 200
    payload = console_workspace.console_channel.stream_calls[0]
    channel = ConsoleChannel(AsyncMock(), True, "")
    request = channel.build_agent_request_from_native(payload)
    assert request.tool_chat_id == "chat-1"
    expected = root if parent else ("child-agent", "chat-1")
    assert request.tool_root_chat == expected
