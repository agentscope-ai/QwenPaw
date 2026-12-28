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
from dataclasses import replace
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
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.remote_access.operation_dispatcher import RelayLocalApi
from qwenpaw.remote_access.run_state import RelayRuns
from qwenpaw.schemas import AgentRequest, Message, Role, TextContent


@pytest.fixture
def console_workspace(workspace_mock):
    """Workspace with a console channel, chat manager, and empty tracker."""
    console_channel = ConsoleChannel(
        process=MagicMock(),
        enabled=True,
        bot_prefix="",
    )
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
    workspace_mock.chat_manager.get_or_create_chat = AsyncMock(
        return_value=chat,
    )

    workspace_mock.chat_manager.get_chat = AsyncMock(return_value=chat)
    workspace_mock.chat_manager.get_chat_id_by_session = AsyncMock(
        return_value=chat.id,
    )

    # Real tracker with no active run: attach() returns None.
    workspace_mock.transcript_store = None
    workspace_mock.sessions = SessionRegistry()
    workspace_mock.wait_execution_ready = AsyncMock()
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


@pytest.mark.parametrize(
    "path",
    ["/api/console/chat", "/api/console/chat/task"],
)
def test_start_failure_reports_server_error(
    client,
    console_workspace,
    monkeypatch,
    path,
):
    from qwenpaw.app.routers import console
    from qwenpaw.app.sessions import registry

    def fail_to_start(_coroutine):
        raise RuntimeError("Could not create task")

    monkeypatch.setattr(registry, "_create_task", fail_to_start)
    monkeypatch.setattr(
        console,
        "_persist_pending_project_dirs",
        AsyncMock(side_effect=lambda _ws, chat, _payload: chat),
    )
    response = client.post(
        path,
        json={
            "session_id": "console:default",
            "user_id": "default",
            "channel": "console",
            "input": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "hello"}],
                },
            ],
        },
    )
    assert response.status_code == 500
    assert response.json()["detail"] == "Could not start chat execution"
    assert console_workspace.sessions.active_run("chat-1") is None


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
    tracker = console_workspace.sessions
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
    buffered = asyncio.Event()
    release = asyncio.Event()

    async def slow_stream(_payload):
        yield "data: first\n\n"
        buffered.set()
        await release.wait()

    assert tracker.start_if_idle(
        "chat-1",
        RunRequest(None, slow_stream, owner=object()),
    )
    await asyncio.wait_for(buffered.wait(), 2)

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
    # The old snapshot may finish loading after the next question starts.
    attach = tracker.attach_materialized
    release.clear()

    async def attach_during_handover(*args):
        snapshot = await attach(*args)
        assert tracker.start_if_idle(
            "chat-1",
            RunRequest(None, slow_stream, owner=object()),
        )
        return snapshot

    monkeypatch.setattr(tracker, "attach_materialized", attach_during_handover)
    try:
        replay = await post_console_chat(
            {"reconnect": True, "session_id": "console:default"},
            request,
        )
        async with asyncio.timeout(2):
            assert [chunk async for chunk in replay.body_iterator] == received
        assert (await hub.sync_runs(node_id, [])) == completed
    finally:
        release.set()
        assert await tracker.wait_all_done(timeout=2)
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [b"", b"materialized_replay=1"])
async def test_reconnect_returns_one_materialized_replay_snapshot(
    app,
    console_workspace,
    query,
):
    """Chat can replace a replay prefix with one equivalent response."""
    tracker = console_workspace.sessions
    buffered = asyncio.Event()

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
        buffered.set()
        await release.wait()

    run = tracker.start_if_idle(
        "chat-1",
        RunRequest(None, slow_stream, owner=object()),
    )
    assert run is not None
    await asyncio.wait_for(buffered.wait(), 2)

    request = Request(
        scope={
            "type": "http",
            "method": "POST",
            "path": "/api/console/chat",
            "query_string": query,
            "headers": [],
            "app": app,
        },
    )
    payload = {
        "reconnect": True,
        "session_id": "console:default",
        "user_id": "default",
        "channel": "console",
    }
    streamed = await post_console_chat(payload, request)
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

    # The previous question may still be on screen when this replay is ready.
    await tracker.wait_all_done(timeout=5)
    for target, expected in (("previous", []), (run.run_id, received)):
        pinned = Request(
            {
                **request.scope,
                "query_string": f"expected_run_id={target}".encode(),
            },
        )
        replay = await post_console_chat(payload, pinned)
        assert [part async for part in replay.body_iterator] == expected


@pytest.mark.asyncio
async def test_new_message_rejects_active_run(
    app,
    console_workspace,
    monkeypatch,
):
    """A non-reconnect payload must not silently attach to an active run."""
    from starlette.requests import Request
    from qwenpaw.app.routers import console

    tracker = console_workspace.sessions
    release = asyncio.Event()

    async def slow_stream(_payload):
        await release.wait()
        yield "data: existing\n\n"

    assert tracker.start_if_idle(
        "chat-1",
        RunRequest(None, slow_stream, owner=object()),
    )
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


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", [False, True])
async def test_parent_stop_during_foreground_child_admission(
    remote,
    app,
    console_workspace,
    monkeypatch,
):
    from types import SimpleNamespace

    from qwenpaw.agents.tools import agent_management
    from qwenpaw.app.routers import console
    from qwenpaw.tool_calls import ToolCoordinator

    workspace = console_workspace
    workspace.agent_id = "default"
    coordinator = ToolCoordinator()
    app.state.app_services = SimpleNamespace(tool_coordinator=coordinator)
    workspace.app_services = app.state.app_services
    receiving, release = asyncio.Event(), asyncio.Event()
    server_tasks, children = [], []
    receive = console.receive_channel

    if remote:
        # The other process cannot claim a delegation from our coordinator.
        monkeypatch.setattr(
            console.ForegroundChat,
            "is_local",
            lambda _: False,
        )
        chat = workspace.chat_manager.get_chat.return_value
        chat.session_id = "console:default"
        workspace.chat_manager.get_chat.side_effect = (
            lambda key: chat if key == chat.id else None
        )
        workspace.chat_manager.get_chat_id_by_session = AsyncMock(
            return_value=chat.id,
        )

        async def stream(_request):
            receiving.set()
            await release.wait()
            yield "data: completed\n\n"

        workspace.console_channel.stream_one = stream

    async def held_admission(*args, **kwargs):
        if not remote:
            receiving.set()
            await release.wait()
        result = await receive(*args, **kwargs)
        children.append(workspace.sessions.active_run("chat-1"))
        if remote:
            await release.wait()  # accepted, no response headers yet
        return result

    stops = []

    async def server(request):
        if request.url.path.endswith("/stop"):
            stops.append(request)
        # The ASGI server can finish admission after its HTTP client leaves.
        task = asyncio.create_task(
            httpx.ASGITransport(app=app).handle_async_request(request),
        )
        server_tasks.append(task)
        return await asyncio.shield(task)

    monkeypatch.setattr(console, "receive_channel", held_admission)
    monkeypatch.setattr(
        console,
        "_persist_pending_project_dirs",
        AsyncMock(side_effect=lambda _ws, chat, _payload: chat),
    )
    monkeypatch.setattr(
        agent_management,
        "async_api_client",
        lambda **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(server),
            **kwargs,
        ),
    )

    async def delegate(tool_call):
        await agent_management._collect_foreground_agent_chat(
            {
                "session_id": "console:default",
                "input": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": "hello"}],
                    },
                ],
            },
            "default",
            "console:default",
            30,
            tool_name="spawn_subagent",
        )
        yield

    async def run():
        async for _ in coordinator.execute(
            SimpleNamespace(id="spawn", name="spawn_subagent"),
            delegate,
            session_id="parent-session",
            agent_id="parent",
            root_session_id="parent-session",
            run_id="parent-run",
        ):
            pass

    async with asyncio.timeout(3):
        parent = asyncio.create_task(run())
        try:
            await receiving.wait()
            assert (
                await coordinator.cancel_running_for_session(
                    "parent-session",
                    agent_id="parent",
                    run_id="parent-run",
                )
                == 1
            )
            await parent
        finally:
            release.set()
            await asyncio.gather(*server_tasks)
        assert len(children) == 1 and children[0].outcome == "cancelled"
        if remote:
            assert len(stops) == 1
            release.clear()
            original = children[0].request
            envelope = original.envelope.model_copy(
                update={"correlation_id": "next", "input_id": "next"},
            )
            successor = workspace.sessions.start_if_idle(
                "chat-1",
                replace(original, envelope=envelope, receipt=None),
            )
            try:
                response = await httpx.ASGITransport(
                    app=app,
                ).handle_async_request(
                    stops[0],
                )
                await response.aread()
                assert response.json() == {"stopped": False}
                assert not successor.stopping
            finally:
                release.set()
                await successor.wait()
