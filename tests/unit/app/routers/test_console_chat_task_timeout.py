# -*- coding: utf-8 -*-
"""Unit tests for console background chat-task timeout handling."""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from qwenpaw.app import task_execution
from qwenpaw.app.routers import console as console_mod
from qwenpaw.app.routers.console import (
    _resolve_effective_stream_task_timeout,
)
from qwenpaw.app.sessions import REPLAY_END_SSE
from qwenpaw.app import task_runtime, task_store
from qwenpaw.constant import DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
from qwenpaw.tool_calls import CancelReason
from qwenpaw.utils.timeout import parse_positive_timeout_seconds

from .console_task_support import (
    COMPLETED_SSE,
    chat_task_body,
    create_task_app,
)

pytestmark = pytest.mark.usefixtures("isolated_task_store")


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
    timed_out = task_execution._background_task_cancel_error(
        timed_out=True,
        timeout_seconds=30,
    )
    assert timed_out["code"] == "timeout"
    assert timed_out["message"] == "Task timed out after 30s"

    cancelled = task_execution._background_task_cancel_error(
        timed_out=False,
        timeout_seconds=30,
    )
    assert cancelled == {"message": "Task cancelled"}


@pytest.fixture
def app(manager_mock, console_workspace) -> FastAPI:
    return create_task_app(manager_mock)


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def test_chat_task_omitted_timeout_returns_default(
    client,
    console_workspace,
):
    response = client.post("/api/console/chat/task", json=chat_task_body())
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
        json=chat_task_body(timeout=30),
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
        json=chat_task_body(timeout=huge),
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
        json=chat_task_body(timeout=bad_timeout),
    )
    assert response.status_code == 400, response.text
    assert "timeout" in response.json()["detail"]


def test_agent_request_does_not_declare_task_timeout() -> None:
    """Shared AgentRequest must not own the background-task timeout field."""
    from qwenpaw.schemas import AgentRequest

    assert "timeout" not in AgentRequest.model_fields
    dumped = AgentRequest().model_dump()
    assert "timeout" not in dumped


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
            json=chat_task_body(timeout=3600),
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
        yield COMPLETED_SSE
        yield 'data: {"type":"private_reply","status":"failed"}\n\n'

    console_workspace.console_channel.stream_one = _controlled_stream

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(timeout=3600),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]

        await asyncio.wait_for(buffered.wait(), timeout=2.0)
        tracker = console_workspace.sessions
        assert await tracker.get_status("chat-1") == "running"

        prefix, queue = await tracker.attach_materialized("chat-1")
        reader = queue.events(prefix)
        assert await anext(reader) == message_sse
        assert await anext(reader) == REPLAY_END_SSE
        await reader.aclose()

        release.set()
        running = task_runtime.get(task_id)
        assert running is not None and running.asyncio_task is not None
        await asyncio.wait_for(running.asyncio_task, timeout=2.0)

    record = await task_store.get_task(task_id)
    assert record["state"] == task_store.STATE_COMPLETED
    assert record["result"]["status"] == "completed"
    assert record["result"]["object"] == "response"
    assert await console_workspace.sessions.get_status("chat-1") == "idle"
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
        yield COMPLETED_SSE

    console_workspace.console_channel.stream_one = _controlled_stream

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        first = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(timeout=3600),
        )
        assert first.status_code == 200, first.text
        first_task_id = first.json()["task_id"]
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        duplicate = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(timeout=3600),
        )
        assert duplicate.status_code == 409, duplicate.text
        assert duplicate.json()["detail"] == (
            "A task is already running for this chat. Wait for it to finish "
            "or use a different session_id."
        )
        assert invocation_count == 1

        run = console_workspace.sessions.active_run("chat-1")
        assert not run.events.queues

        release.set()
        running = task_runtime.get(first_task_id)
        assert running is not None and running.asyncio_task is not None
        await asyncio.wait_for(running.asyncio_task, timeout=2.0)

    record = await task_store.get_task(first_task_id)
    assert (record.get("result") or {}).get("status") == "completed"


async def test_chat_task_stop_through_registry_reports_cancelled(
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
            json=chat_task_body(timeout=3600),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]

        await asyncio.wait_for(entered.wait(), timeout=2.0)
        assert await console_workspace.sessions.request_stop("chat-1")
        await asyncio.wait_for(cancelled.wait(), timeout=2.0)

        running = task_runtime.get(task_id)
        assert running is not None and running.asyncio_task is not None
        await asyncio.wait_for(running.asyncio_task, timeout=2.0)

    record = await task_store.get_task(task_id)
    assert record["state"] == task_store.STATE_CANCELLED
    assert (record.get("result") or {}).get("status") == "failed"
    error = (record.get("result") or {}).get("error") or {}
    assert error == {"message": "Task cancelled"}


@pytest.mark.parametrize("timeout", [False, True])
async def test_chat_task_cancels_owned_tools_before_producer(
    app,
    console_workspace,
    timeout,
):
    entered = asyncio.Event()
    order = []
    reason = CancelReason.TASK_TIMEOUT if timeout else CancelReason.USER

    async def stream(payload):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            order.append(("run", exc.args[0]))
            raise
        yield ""

    async def cancel_tools(session_id, *, agent_id, reason, run_id):
        order.append(("tools", session_id, agent_id, reason, run_id))
        return 1

    console_workspace.console_channel.stream_one = stream
    services = SimpleNamespace(
        tool_coordinator=SimpleNamespace(
            cancel_running_for_session=cancel_tools,
        ),
    )
    app.state.app_services = console_workspace.app_services = services
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as ac, asyncio.timeout(4):
        response = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(timeout=1 if timeout else 3600),
        )
        response.raise_for_status()
        task_id = response.json()["task_id"]
        await entered.wait()
        run = console_workspace.sessions.active_run("chat-1")
        assert response.json()["timeout"] == (1 if timeout else 3600)
        task = task_runtime.get(task_id).asyncio_task
        if not timeout:
            cancel = await ac.post(
                f"/api/console/chat/task/{task_id}/cancel",
                params={
                    "caller_session_id": "console:default",
                    "cascade": "terminate",
                },
            )
            assert cancel.json()["cancelled"] is True
        await task
        status = await ac.get(f"/api/console/chat/task/{task_id}")
        status.raise_for_status()
        assert status.json()["status"] == "finished"
        if timeout:
            result = status.json()["result"]
            assert result["status"] == "failed"
            assert result["error"]["code"] == "timeout"
            assert result["error"]["message"] == "Task timed out after 1s"
        assert status.json()["state"] == (
            task_store.STATE_TIMED_OUT
            if timeout
            else task_store.STATE_CANCELLED
        )
    assert order == [
        ("tools", "console:default", "default", reason, run.run_id),
        ("run", reason.value),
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

    monkeypatch.setattr(task_execution, "_cancel_task_record", _fake_cancel)
    cancelled = await task_execution._cancel_descendant_tasks(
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

    async def _controlled_stream(_payload):
        yield COMPLETED_SSE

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
            json=chat_task_body(timeout=3600),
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


async def test_store_failure_releases_run_without_executing_task(
    app,
    console_workspace,
    monkeypatch,
):
    """No tool or model work can start without a durable task record."""
    started = asyncio.Event()

    async def stream(_payload):
        started.set()
        yield ""

    console_workspace.console_channel.stream_one = stream

    async def _boom(*_args, **_kwargs):
        # Allow the admitted producer to run while the store write is pending.
        await asyncio.sleep(0)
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
                json=chat_task_body(timeout=3600),
            )

    assert not started.is_set()
    assert console_workspace.sessions.active_run("chat-1") is None


@pytest.mark.parametrize(
    "failure",
    ["exception", "wire", "empty", "incomplete"],
)
async def test_chat_task_preserves_tracked_producer_failure(
    failure,
    app,
    console_workspace,
):
    """Polling must distinguish a missing response from a producer error."""

    async def _failing_stream(_payload):
        if failure == "empty":
            return
        yield 'data: {"type":"heartbeat"}\n\n'
        if failure == "incomplete":
            yield 'data: {"object":"message","status":"completed"}\n\n'
        elif failure == "wire":
            yield 'data: {"object":"response","status":"failed","error":{"message":"subagent failed"}}\n\n'
        else:
            raise RuntimeError("subagent failed")

    console_workspace.console_channel.stream_one = _failing_stream

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(timeout=3600),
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
    if failure in {"empty", "incomplete"}:
        assert "without a response terminal" in error["message"]
    else:
        assert error == {"message": "subagent failed"}
