# -*- coding: utf-8 -*-
"""Unit tests for console background chat-task timeout handling."""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from qwenpaw.app.routers import console as console_mod
from qwenpaw.app.routers.console import (
    _background_task_cancel_error,
    _resolve_effective_stream_task_timeout,
)
from qwenpaw.app.task_tracker import REPLAY_END_SSE, TaskTracker
from qwenpaw.app import task_runtime, task_store
from qwenpaw.constant import DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
from qwenpaw.tool_calls import CancelReason
from qwenpaw.utils.timeout import parse_positive_timeout_seconds


def test_resolve_timeout_omitted_uses_default() -> None:
    assert (
        _resolve_effective_stream_task_timeout(None)
        == DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
    )


def test_resolve_timeout_accepts_positive_number_and_string() -> None:
    assert _resolve_effective_stream_task_timeout(30) == 30
    assert _resolve_effective_stream_task_timeout(30.9) == 30
    assert _resolve_effective_stream_task_timeout("1800") == 1800
    assert _resolve_effective_stream_task_timeout(10**15) == 10**15
    assert _resolve_effective_stream_task_timeout(2**53 + 1) == 2**53 + 1
    assert _resolve_effective_stream_task_timeout("1e20") == int(1e20)


@pytest.mark.parametrize(
    "bad",
    [
        "abc",
        "",
        "null",
        True,
        False,
        0,
        -1,
        0.5,
        "0",
        "-3",
        float("nan"),
        float("inf"),
        "1e400",
        10**1000,
    ],
)
def test_resolve_timeout_rejects_invalid(bad) -> None:
    with pytest.raises(ValueError) as exc_info:
        _resolve_effective_stream_task_timeout(bad)
    message = str(exc_info.value)
    assert "timeout" in message
    assert "got" in message


def test_shared_parse_used_by_tool_and_console() -> None:
    """Tool and console wrappers must share the same parse rules."""
    assert parse_positive_timeout_seconds("30") == 30
    assert _resolve_effective_stream_task_timeout("30") == 30
    assert parse_positive_timeout_seconds(10**15) == 10**15
    assert parse_positive_timeout_seconds(2**53 + 1) == 2**53 + 1


def test_background_cancel_error_distinguishes_timeout() -> None:
    timed_out = _background_task_cancel_error(
        timed_out=True,
        timeout_seconds=30,
    )
    assert timed_out["code"] == "timeout"
    assert timed_out["message"] == "Task timed out after 30s"

    cancelled = _background_task_cancel_error(
        timed_out=False,
        timeout_seconds=30,
    )
    assert cancelled == {"message": "Task cancelled"}


@pytest.fixture(autouse=True)
def _isolated_task_store(tmp_path, monkeypatch):
    monkeypatch.setattr(
        task_store,
        "_TASKS_PATH",
        tmp_path / "background_tasks.json",
    )
    task_runtime.clear()
    yield
    task_runtime.clear()


@pytest.fixture
def console_workspace(workspace_mock, monkeypatch):
    """Workspace with console channel + chat manager for /chat/task."""
    console_channel = MagicMock(name="ConsoleChannel")
    console_channel.resolve_session_id = MagicMock(
        return_value="console:default",
    )

    async def _stream_one(_payload):
        # Complete immediately so TestClient does not leave hung tasks.
        for _ in ():
            yield ""

    console_channel.stream_one = _stream_one
    workspace_mock.channel_manager.get_channel = AsyncMock(
        return_value=console_channel,
    )
    workspace_mock.console_channel = console_channel

    chat = MagicMock(name="ChatSpec")
    chat.id = "chat-1"
    chat.name = "New Chat"
    chat.meta = {}
    workspace_mock.chat_manager = MagicMock(name="ChatManager")
    workspace_mock.chat_manager.can_start_run = AsyncMock(return_value=True)
    workspace_mock.chat_manager.get_or_create_chat = AsyncMock(
        return_value=chat,
    )
    workspace_mock.chat_manager.mark_chat_finished = AsyncMock()
    workspace_mock.task_tracker = TaskTracker()
    workspace_mock.agent_id = "default"
    workspace_mock.workspace_dir = "/tmp/qwenpaw-test-workspace"

    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _agent_id: MagicMock(project_dir=None),
    )
    monkeypatch.setattr(
        "qwenpaw.services.project_directory.resolve_effective_project_dir",
        lambda *args, **kwargs: ("/tmp/project", "test"),
    )
    monkeypatch.setattr(
        "qwenpaw.services.project_directory.session_project_dir",
        lambda _meta: None,
    )
    monkeypatch.setattr(
        console_mod,
        "_persist_pending_project_dirs",
        AsyncMock(side_effect=lambda _ws, chat_obj, _payload: chat_obj),
    )
    return workspace_mock


@pytest.fixture
def app(manager_mock, console_workspace) -> FastAPI:
    application = FastAPI()
    application.state.multi_agent_manager = manager_mock
    application.include_router(console_mod.router, prefix="/api")
    return application


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _chat_task_body(**extra):
    body = {
        "channel": "console",
        "user_id": "default",
        "session_id": "console:default",
        "input": [
            {
                "role": "user",
                "type": "message",
                "content": [{"type": "text", "text": "hello"}],
            },
        ],
    }
    body.update(extra)
    return body


def test_chat_task_omitted_timeout_returns_default(
    client,
    console_workspace,
):
    response = client.post("/api/console/chat/task", json=_chat_task_body())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["timeout"] == DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
    assert body["task_id"].startswith("task-")


def test_chat_task_explicit_timeout_echoed(
    client,
    console_workspace,
):
    response = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(timeout=30),
    )
    assert response.status_code == 200, response.text
    assert response.json()["timeout"] == 30


def test_chat_task_large_int_timeout_echoed_exactly(
    client,
    console_workspace,
):
    """Ints must not be coerced through float (2**53+1 stays exact)."""
    huge = 2**53 + 1
    response = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(timeout=huge),
    )
    assert response.status_code == 200, response.text
    assert response.json()["timeout"] == huge


@pytest.mark.parametrize(
    "bad_timeout",
    [
        "abc",
        0,
        -1,
        True,
        False,
        {},
        [],
        {"seconds": 30},
        "1e400",
        10**1000,
    ],
)
def test_chat_task_invalid_timeout_returns_400(
    client,
    console_workspace,
    bad_timeout,
):
    """All illegal timeout values must be HTTP 400 (not FastAPI 422)."""
    response = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(timeout=bad_timeout),
    )
    assert response.status_code == 400, response.text
    assert "timeout" in response.json()["detail"]


def test_agent_request_does_not_declare_task_timeout() -> None:
    """Shared AgentRequest must not own the background-task timeout field."""
    from qwenpaw.schemas import AgentRequest

    assert "timeout" not in AgentRequest.model_fields
    dumped = AgentRequest().model_dump()
    assert "timeout" not in dumped


async def test_chat_task_timeout_on_production_path(
    app,
    console_workspace,
    monkeypatch,
):
    """Exercise real post_console_chat_task guard + CancelledError wiring."""
    hang = asyncio.Event()

    async def _hanging_stream(_payload):
        await hang.wait()
        for _ in ():
            yield ""

    console_workspace.console_channel.stream_one = _hanging_stream

    real_sleep = asyncio.sleep

    async def _fast_sleep(delay, result=None):
        # Collapse the production timeout sleep; keep other sleeps real.
        if delay == 1:
            await real_sleep(0.01)
            return result
        return await real_sleep(delay, result=result)

    monkeypatch.setattr(console_mod.asyncio, "sleep", _fast_sleep)

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=1),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]
        assert response.json()["timeout"] == 1

        deadline = time.time() + 3.0
        last = None
        while time.time() < deadline:
            status = await ac.get(f"/api/console/chat/task/{task_id}")
            assert status.status_code == 200, status.text
            last = status.json()
            if last.get("status") == "finished":
                break
            await asyncio.sleep(0.02)

    assert last is not None
    assert last["status"] == "finished", last
    assert last["state"] == task_store.STATE_TIMED_OUT
    result = last.get("result") or {}
    assert result.get("status") == "failed", result
    error = result.get("error") or {}
    assert error.get("code") == "timeout"
    assert error.get("message") == "Task timed out after 1s"


async def test_chat_task_manual_cancel_is_not_timeout(
    app,
    console_workspace,
):
    """Non-timeout cancel must stay Task cancelled without code=timeout."""
    entered = asyncio.Event()
    hang = asyncio.Event()

    async def _hanging_stream(_payload):
        entered.set()
        await hang.wait()
        for _ in ():
            yield ""

    console_workspace.console_channel.stream_one = _hanging_stream

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=3600),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]

        await asyncio.wait_for(entered.wait(), timeout=2.0)
        # ``entered`` is set by the producer; let the consumer task take
        # its first step before cancelling it.
        await asyncio.sleep(0)
        running = task_runtime.get(task_id)
        assert running is not None and running.asyncio_task is not None

        # Cancel the production `_run` task (not the timeout guard).
        running.asyncio_task.cancel()
        try:
            await running.asyncio_task
        except asyncio.CancelledError:
            pass

        record = await task_store.get_task(task_id)
        assert record["state"] == task_store.STATE_CANCELLED, record
        error = (record.get("result") or {}).get("error") or {}
        assert error.get("message") == "Task cancelled"
        assert "code" not in error

        status = await ac.get(f"/api/console/chat/task/{task_id}")
        assert status.status_code == 200, status.text
        last = status.json()

    assert last["status"] == "finished", last
    error = (last.get("result") or {}).get("error") or {}
    assert error.get("message") == "Task cancelled"
    assert "code" not in error


async def test_chat_task_is_tracked_and_reconnectable(
    app,
    console_workspace,
):
    """Background submit must use the same tracked stream as console chat."""
    buffered = asyncio.Event()
    release = asyncio.Event()
    message_sse = 'data: {"type":"message","output":[]}\n\n'

    async def _controlled_stream(_payload):
        yield message_sse
        buffered.set()
        await release.wait()
        terminal = {f"object": f"response", f"status": f"completed"}
        yield f"data: {json.dumps(terminal)}\n\n"

    console_workspace.console_channel.stream_one = _controlled_stream

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=3600),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]

        await asyncio.wait_for(buffered.wait(), timeout=2.0)
        tracker = console_workspace.task_tracker
        assert await tracker.get_status("chat-1") == "running"

        reconnect_queue = await tracker.attach("chat-1")
        assert reconnect_queue is not None
        assert await reconnect_queue.get() == message_sse
        assert await reconnect_queue.get() == REPLAY_END_SSE

        release.set()
        running = task_runtime.get(task_id)
        assert running is not None and running.asyncio_task is not None
        await asyncio.wait_for(running.asyncio_task, timeout=2.0)

    record = await task_store.get_task(task_id)
    assert record["state"] == task_store.STATE_COMPLETED
    assert (record.get("result") or {}).get("status") == "completed"
    assert await console_workspace.task_tracker.get_status("chat-1") == "idle"
    console_workspace.chat_manager.mark_chat_finished.assert_awaited_once()


async def test_chat_task_rejects_duplicate_active_run(
    app,
    console_workspace,
):
    """A new payload must not silently attach to an active chat run."""
    entered = asyncio.Event()
    release = asyncio.Event()
    invocation_count = 0

    async def _controlled_stream(_payload):
        nonlocal invocation_count
        invocation_count += 1
        entered.set()
        await release.wait()
        yield 'data: {"type":"message","output":[]}\n\n'

    console_workspace.console_channel.stream_one = _controlled_stream

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        first = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=3600),
        )
        assert first.status_code == 200, first.text
        first_task_id = first.json()["task_id"]
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        duplicate = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=3600),
        )
        assert duplicate.status_code == 409, duplicate.text
        assert duplicate.json()["detail"] == (
            "A task is already running for this chat. Wait for it to finish "
            "or use a different session_id."
        )
        assert invocation_count == 1

        run = console_workspace.task_tracker._runs["chat-1"]
        assert len(run.queues) == 1

        release.set()
        running = task_runtime.get(first_task_id)
        assert running is not None and running.asyncio_task is not None
        await asyncio.wait_for(running.asyncio_task, timeout=2.0)

    record = await task_store.get_task(first_task_id)
    assert (record.get("result") or {}).get("status") == "completed"


async def test_chat_task_stop_through_tracker_reports_cancelled(
    app,
    console_workspace,
):
    """Console stop must cancel the background producer and polling result."""
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    hang = asyncio.Event()

    async def _hanging_stream(_payload):
        try:
            entered.set()
            await hang.wait()
            for _ in ():
                yield ""
        finally:
            cancelled.set()

    console_workspace.console_channel.stream_one = _hanging_stream

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=3600),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]

        await asyncio.wait_for(entered.wait(), timeout=2.0)
        assert await console_workspace.task_tracker.request_stop("chat-1")
        await asyncio.wait_for(cancelled.wait(), timeout=2.0)

        running = task_runtime.get(task_id)
        assert running is not None and running.asyncio_task is not None
        await asyncio.wait_for(running.asyncio_task, timeout=2.0)

    record = await task_store.get_task(task_id)
    assert record["state"] == task_store.STATE_CANCELLED
    assert (record.get("result") or {}).get("status") == "failed"
    error = (record.get("result") or {}).get("error") or {}
    assert error == {"message": "Task cancelled"}


async def test_chat_task_manual_cancel_coordinates_tools_before_producer(
    app,
    console_workspace,
    monkeypatch,
):
    """Manual cancel must stop tools before stopping the tracked producer."""
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    hang = asyncio.Event()

    async def _hanging_stream(_payload):
        try:
            entered.set()
            await hang.wait()
            for _ in ():
                yield ""
        finally:
            cancelled.set()

    console_workspace.console_channel.stream_one = _hanging_stream

    order: list[tuple] = []
    coordinator = MagicMock(name="ToolCoordinator")

    async def _cancel_tools(session_id, *, agent_id, chat_id, reason):
        assert chat_id == "chat-1"
        order.append(("tools", session_id, agent_id, reason))
        return 1, False

    coordinator.cancel_running_for_chat = AsyncMock(
        side_effect=_cancel_tools,
    )
    app.state.app_services = SimpleNamespace(tool_coordinator=coordinator)
    original_stop = console_workspace.task_tracker.request_stop

    async def _stop_run(run_key, *, reason="user"):
        order.append(("run", run_key, reason))
        return await original_stop(run_key, reason=reason)

    monkeypatch.setattr(
        console_workspace.task_tracker,
        "request_stop",
        _stop_run,
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=3600),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        cancel = await ac.post(
            f"/api/console/chat/task/{task_id}/cancel",
            params={
                "caller_session_id": "console:default",
                "cascade": "terminate",
            },
        )
        assert cancel.status_code == 200, cancel.text
        assert cancel.json()["cancelled"] is True
        await asyncio.wait_for(cancelled.wait(), timeout=2.0)

    assert order == [
        ("tools", "console:default", "default", CancelReason.USER),
        ("run", "chat-1", "user"),
    ]
    record = await task_store.get_task(task_id)
    assert record["state"] == task_store.STATE_CANCELLED


async def test_chat_task_timeout_coordinates_tools_before_producer(
    app,
    console_workspace,
    monkeypatch,
):
    """Timeout guard must use the coordinated stop path with task-timeout reason."""
    hang = asyncio.Event()

    async def _hanging_stream(_payload):
        await hang.wait()
        for _ in ():
            yield ""

    console_workspace.console_channel.stream_one = _hanging_stream

    order: list[tuple] = []
    coordinator = MagicMock(name="ToolCoordinator")

    async def _cancel_tools(session_id, *, agent_id, chat_id, reason):
        assert chat_id == "chat-1"
        order.append(("tools", session_id, agent_id, reason))
        return 1, False

    coordinator.cancel_running_for_chat = AsyncMock(
        side_effect=_cancel_tools,
    )
    app.state.app_services = SimpleNamespace(tool_coordinator=coordinator)
    original_stop = console_workspace.task_tracker.request_stop

    async def _stop_run(run_key, *, reason="user"):
        order.append(("run", run_key, reason))
        return await original_stop(run_key, reason=reason)

    monkeypatch.setattr(
        console_workspace.task_tracker,
        "request_stop",
        _stop_run,
    )

    real_sleep = asyncio.sleep

    async def _fast_sleep(delay, result=None):
        if delay == 1:
            await real_sleep(0.01)
            return result
        return await real_sleep(delay, result=result)

    monkeypatch.setattr(console_mod.asyncio, "sleep", _fast_sleep)

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=1),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]

        deadline = time.time() + 3.0
        last = None
        while time.time() < deadline:
            status = await ac.get(f"/api/console/chat/task/{task_id}")
            assert status.status_code == 200, status.text
            last = status.json()
            if last.get("status") == "finished":
                break
            await asyncio.sleep(0.02)

    assert last is not None
    assert last["status"] == "finished", last
    assert last["state"] == task_store.STATE_TIMED_OUT
    assert order == [
        ("tools", "console:default", "default", CancelReason.TASK_TIMEOUT),
        ("run", "chat-1", "task_timeout"),
    ]


async def test_cancel_descendant_tasks_forwards_timeout_reason(monkeypatch):
    """Timeout cascade must propagate its reason to every child stop."""
    for task_id, parent_id, root_id, depth in (
        ("parent", None, "parent", 0),
        ("child", "parent", "parent", 1),
    ):
        record = task_store.new_task_record(
            task_id=task_id,
            caller_session_id="console:default",
            target_session_id="console:default",
            parent_task_id=parent_id,
            root_task_id=root_id,
            depth=depth,
            title=task_id,
        )
        await task_store.create_task(record)

    calls: list[tuple] = []

    async def _fake_cancel(
        task_id,
        *,
        reason,
        wait,
        cancel_reason=CancelReason.USER,
    ):
        calls.append((task_id, reason, wait, cancel_reason))
        return (
            {"task_id": task_id, "state": task_store.STATE_CANCELLED},
            True,
        )

    monkeypatch.setattr(console_mod, "_cancel_task_record", _fake_cancel)
    cancelled = await console_mod._cancel_descendant_tasks(
        "parent",
        reason="Parent task timed out",
        wait=False,
        cancel_reason=CancelReason.TASK_TIMEOUT,
    )
    assert calls == [
        (
            "child",
            "Parent task timed out",
            False,
            CancelReason.TASK_TIMEOUT,
        ),
    ]
    assert len(cancelled) == 1


async def test_chat_task_completion_persist_failure_degrades_to_failed(
    app,
    console_workspace,
    monkeypatch,
):
    """A failed terminal write must not leave the task stuck in running."""
    message_sse = 'data: {"type":"message","output":[]}\n\n'

    async def _controlled_stream(_payload):
        yield message_sse

    console_workspace.console_channel.stream_one = _controlled_stream

    async def _boom(_task_id, _result):
        raise RuntimeError("disk full")

    monkeypatch.setattr(console_mod.task_artifacts, "prepare_result", _boom)

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=3600),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]
        running = task_runtime.get(task_id)
        assert running is not None and running.asyncio_task is not None
        await asyncio.wait_for(running.asyncio_task, timeout=2.0)

    record = await task_store.get_task(task_id)
    assert record["state"] == task_store.STATE_FAILED, record
    result = record.get("result") or {}
    assert result.get("status") == "failed"
    error = result.get("error") or {}
    assert "disk full" in error.get("message", "")


async def test_chat_task_store_create_failure_stops_attached_run(
    app,
    console_workspace,
    monkeypatch,
):
    """The producer must be stopped if the task record cannot be created."""
    cancel_tools = AsyncMock(return_value=(1, False))
    app.state.app_services = SimpleNamespace(
        tool_coordinator=SimpleNamespace(cancel_running_for_chat=cancel_tools),
    )
    hang = asyncio.Event()

    async def _hanging_stream(_payload):
        await hang.wait()
        for _ in ():
            yield ""

    console_workspace.console_channel.stream_one = _hanging_stream

    async def _boom(*_args, **_kwargs):
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(task_store, "create_task", _boom)

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        with pytest.raises(RuntimeError, match="store unavailable"):
            await ac.post(
                "/api/console/chat/task",
                json=_chat_task_body(timeout=3600),
            )

    tracker = console_workspace.task_tracker
    deadline = time.time() + 2.0
    while time.time() < deadline:
        if await tracker.get_status("chat-1") == "idle":
            break
        await asyncio.sleep(0.02)
    assert await tracker.get_status("chat-1") == "idle"
    cancel_tools.assert_awaited_once_with(
        "console:default",
        agent_id="default",
        chat_id="chat-1",
        reason=CancelReason.USER,
    )


async def test_chat_task_preserves_tracked_producer_failure(
    app,
    console_workspace,
):
    """Tracker's generic SSE error must not hide the polling failure."""

    async def _failing_stream(_payload):
        yield 'data: {"type":"heartbeat"}\n\n'
        raise RuntimeError("subagent failed")

    console_workspace.console_channel.stream_one = _failing_stream

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(timeout=3600),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]
        running = task_runtime.get(task_id)
        assert running is not None and running.asyncio_task is not None
        await asyncio.wait_for(running.asyncio_task, timeout=2.0)

    record = await task_store.get_task(task_id)
    assert record["state"] == task_store.STATE_FAILED
    assert (record.get("result") or {}).get("status") == "failed"
    error = (record.get("result") or {}).get("error") or {}
    assert error == {"message": "subagent failed"}
