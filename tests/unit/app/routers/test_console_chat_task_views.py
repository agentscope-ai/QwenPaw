# -*- coding: utf-8 -*-
"""API tests for the persisted background task views.

Covers owner/target persistence, parent lineage, idempotency, metadata
limits, detail ownership, legacy ``status`` projection, cursor pagination
on the new list endpoint, batch wait, and the SSE state stream.
"""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import asyncio
import json
from functools import partial
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from qwenpaw.app.sessions.delivery import deliver
from qwenpaw.app import task_artifacts, task_runtime, task_store
from qwenpaw.app import task_execution
from qwenpaw.app.routers import console as console_mod
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.constant import DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
from qwenpaw.schemas import AgentRequest

from .console_task_support import (
    COMPLETED_SSE,
    chat_task_body,
    create_task_app,
)

pytestmark = pytest.mark.usefixtures("isolated_task_store")


@pytest.fixture
def app(manager_mock, console_workspace) -> FastAPI:
    return create_task_app(manager_mock)


@pytest.fixture
def client(app: FastAPI):
    # Keep the server loop alive between task submission and inspection.
    with TestClient(app) as http:
        yield http


async def _seed_async(
    task_id: str,
    *,
    caller_session_id: str = "console:default",
    state: str = task_store.STATE_RUNNING,
    created_at: float = 0.0,
    **overrides: Any,
) -> dict[str, Any]:
    record = task_store.new_task_record(
        task_id=task_id,
        caller_session_id=caller_session_id,
        target_session_id=caller_session_id,
        title=task_id,
        state=state,
    )
    record["created_at"] = created_at
    record.update(overrides)
    await task_store.create_task(record)
    return record


def _seed(
    task_id: str,
    *,
    caller_session_id: str = "console:default",
    state: str = task_store.STATE_RUNNING,
    created_at: float = 0.0,
    **overrides: Any,
) -> dict[str, Any]:
    return asyncio.run(
        _seed_async(
            task_id,
            caller_session_id=caller_session_id,
            state=state,
            created_at=created_at,
            **overrides,
        ),
    )


@pytest.mark.parametrize(
    "options",
    [
        {},
        {
            "caller_session_id": "console:default",
            "continue_on_completion": False,
        },
        {"caller_user_id": None, "continue_on_completion": None},
    ],
)
def test_submit_persists_owner_target_and_metadata(
    client: TestClient,
    console_workspace,
    options,
):
    response = client.post(
        "/api/console/chat/task",
        json=chat_task_body(metadata={"batch": {"id": "b-1"}}, **options),
    )
    assert response.status_code == 200, response.text
    task_id = response.json()["task_id"]

    record = asyncio.run(task_store.get_task(task_id))
    assert record is not None
    assert record["caller_session_id"] == "console:default"
    assert record["caller_user_id"] == "default"
    assert record["caller_channel"] == "console"
    assert record["caller_agent_id"] == "default"
    assert (
        record["notify"] and record["auto_report"] and not record["follow_up"]
    )
    assert record["target_session_id"] == "console:default"
    assert record["target_chat_id"] == "chat-1"
    assert record["target_agent_id"] == "default"
    assert record["title"] == "hello"
    assert record["metadata"] == {"batch": {"id": "b-1"}}
    assert record["notify_policy"] == task_store.NOTIFY_POLICY_USER
    assert record["timeout_s"] == DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
    assert record["state"] in {
        task_store.STATE_RUNNING,
        task_store.STATE_COMPLETED,
    }


def test_submit_persists_explicit_caller_identity(
    client: TestClient,
    console_workspace,
):
    """Nested tools can report the real caller user/channel separately."""
    response = client.post(
        "/api/console/chat/task",
        json=chat_task_body(
            caller_session_id="console:real",
            caller_agent_id="agent-real",
            caller_user_id="user-real",
            caller_channel="web",
        ),
    )
    assert response.status_code == 200, response.text
    task_id = response.json()["task_id"]

    record = asyncio.run(task_store.get_task(task_id))
    assert record is not None
    assert record["caller_session_id"] == "console:real"
    assert record["caller_agent_id"] == "agent-real"
    assert not any(record[key] for key in ("notify", "follow_up", "inject"))
    assert record["caller_user_id"] == "user-real"
    assert record["caller_channel"] == "web"
    assert record["notify_policy"] == task_store.NOTIFY_POLICY_USER


def test_derive_notify_policy_from_trusted_context():
    derive = console_mod._derive_notify_policy

    assert derive({"meta": {}}, parent_task_id=None) == (
        task_store.NOTIFY_POLICY_USER
    )
    assert (
        derive(
            {"meta": {"request_context": {"root_agent_id": "root"}}},
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_USER
    )
    assert (
        derive(
            {"meta": {"request_context": {"_spawn_subagent": True}}},
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_NONE
    )
    assert (
        derive(
            {"meta": {"request_context": {"_caller_is_subagent": True}}},
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_NONE
    )
    assert (
        derive(
            {"meta": {"request_context": {"_caller_is_subagent": "true"}}},
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_USER
    )
    assert (
        derive(
            {
                "meta": {
                    "request_context": {"_caller_in_background_task": True},
                },
            },
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_NONE
    )
    assert (
        derive(
            {
                "meta": {
                    "request_context": {
                        "_caller_in_background_task": "true",
                    },
                },
            },
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_USER
    )
    assert (
        derive(
            {
                "meta": {
                    "request_context": {"_caller_in_background_task": False},
                },
            },
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_USER
    )
    assert (
        derive(
            {"meta": {"request_context": {"_background_task_id": "task-bg"}}},
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_NONE
    )
    assert (
        derive(
            {"meta": {"request_context": {"_background_task_id": "   "}}},
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_USER
    )
    assert (
        derive(
            {"meta": {"request_context": {"_spawn_subagent": False}}},
            parent_task_id=None,
        )
        == task_store.NOTIFY_POLICY_USER
    )
    assert derive({"meta": {}}, parent_task_id="task-parent") == (
        task_store.NOTIFY_POLICY_NONE
    )


def test_submit_ignores_request_body_notify_policy(
    client: TestClient,
    console_workspace,
):
    response = client.post(
        "/api/console/chat/task",
        json=chat_task_body(notify_policy=task_store.NOTIFY_POLICY_NONE),
    )
    assert response.status_code == 200, response.text
    task_id = response.json()["task_id"]

    record = asyncio.run(task_store.get_task(task_id))
    assert record is not None
    assert record["notify_policy"] == task_store.NOTIFY_POLICY_USER


def test_submit_subagent_worker_ignores_request_body_notify_policy(
    client: TestClient,
    console_workspace,
):
    response = client.post(
        "/api/console/chat/task",
        json=chat_task_body(
            notify_policy=task_store.NOTIFY_POLICY_USER,
            request_context={
                "_spawn_subagent": True,
                "parent_session_id": "console:default",
                "root_session_id": "console:default",
            },
        ),
    )
    assert response.status_code == 200, response.text
    task_id = response.json()["task_id"]

    record = asyncio.run(task_store.get_task(task_id))
    assert record is not None
    assert record["notify_policy"] == task_store.NOTIFY_POLICY_NONE


def test_submit_subagent_caller_does_not_notify(
    client: TestClient,
    console_workspace,
):
    """A task submitted from a foreground subagent's turn cannot wake it."""
    response = client.post(
        "/api/console/chat/task",
        json=chat_task_body(
            notify_policy=task_store.NOTIFY_POLICY_USER,
            request_context={
                "_caller_is_subagent": True,
                "root_agent_id": "default",
            },
        ),
    )
    assert response.status_code == 200, response.text
    task_id = response.json()["task_id"]

    record = asyncio.run(task_store.get_task(task_id))
    assert record is not None
    assert record["notify_policy"] == task_store.NOTIFY_POLICY_NONE


def test_submit_is_idempotent_by_client_request_id(
    client: TestClient,
    console_workspace,
):
    first = client.post(
        "/api/console/chat/task",
        json=chat_task_body(client_request_id="req-1"),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        "/api/console/chat/task",
        json=chat_task_body(client_request_id="req-1"),
    )
    assert second.status_code == 200, second.text
    assert second.json()["task_id"] == first.json()["task_id"]
    assert second.json()["deduplicated"] is True

    tasks, _ = asyncio.run(
        task_store.list_tasks(caller_session_id="console:default"),
    )
    assert len(tasks) == 1


def test_submit_validates_metadata_and_ids(
    client: TestClient,
    console_workspace,
):
    not_object = client.post(
        "/api/console/chat/task",
        json=chat_task_body(metadata=["nope"]),
    )
    assert not_object.status_code == 400

    too_many_keys = client.post(
        "/api/console/chat/task",
        json=chat_task_body(
            metadata={f"k{index}": index for index in range(65)},
        ),
    )
    assert too_many_keys.status_code == 400

    too_deep: dict[str, Any] = {}
    cursor = too_deep
    for _ in range(4):
        cursor["nested"] = {}
        cursor = cursor["nested"]
    deep_response = client.post(
        "/api/console/chat/task",
        json=chat_task_body(metadata=too_deep),
    )
    assert deep_response.status_code == 400

    newline_id = client.post(
        "/api/console/chat/task",
        json=chat_task_body(client_request_id="req\n1"),
    )
    assert newline_id.status_code == 400

    missing_parent = client.post(
        "/api/console/chat/task",
        json=chat_task_body(parent_task_id="task-missing"),
    )
    assert missing_parent.status_code == 404


def test_submit_derives_parent_lineage(
    client: TestClient,
    console_workspace,
):
    parent = _seed("task-parent")
    response = client.post(
        "/api/console/chat/task",
        json=chat_task_body(parent_task_id="task-parent"),
    )
    assert response.status_code == 200, response.text
    child = asyncio.run(
        task_store.get_task(response.json()["task_id"]),
    )
    assert child is not None
    assert child["parent_task_id"] == "task-parent"
    assert child["root_task_id"] == "task-parent"
    assert child["depth"] == parent["depth"] + 1
    assert child["notify_policy"] == task_store.NOTIFY_POLICY_NONE

    _seed("task-foreign", caller_session_id="other")
    forbidden = client.post(
        "/api/console/chat/task",
        json=chat_task_body(parent_task_id="task-foreign"),
    )
    assert forbidden.status_code == 403


@pytest.mark.parametrize("state", sorted(task_store.TERMINAL_STATES))
def test_submit_rejects_terminal_parent(
    client: TestClient,
    console_workspace,
    state: str,
):
    _seed("task-parent", state=state)
    response = client.post(
        "/api/console/chat/task",
        json=chat_task_body(parent_task_id="task-parent"),
    )
    assert response.status_code == 409, response.text


def test_detail_projects_status_and_checks_owner(
    client: TestClient,
    console_workspace,
):
    _seed("task-running")
    _seed(
        "task-done",
        state=task_store.STATE_COMPLETED,
        result={"status": "completed", "output": []},
    )

    running = client.get(
        "/api/console/chat/task/task-running",
        params={"caller_session_id": "console:default"},
    )
    assert running.status_code == 200, running.text
    body = running.json()
    assert body["state"] == "running"
    assert body["status"] == "running"
    assert "result" not in body

    done = client.get(
        "/api/console/chat/task/task-done",
        params={"caller_session_id": "console:default"},
    )
    assert done.status_code == 200, done.text
    assert done.json()["state"] == "completed"
    assert done.json()["status"] == "finished"
    assert done.json()["result"] == {"status": "completed", "output": []}

    forbidden = client.get(
        "/api/console/chat/task/task-done",
        params={"caller_session_id": "other"},
    )
    assert forbidden.status_code == 403

    compatible = client.get("/api/console/chat/task/task-done")
    assert compatible.status_code == 200
    assert compatible.json()["status"] == "finished"

    missing = client.get("/api/console/chat/task/task-missing")
    assert missing.status_code == 404


def test_list_tasks_paginates_and_filters(
    client: TestClient,
    console_workspace,
):
    _seed("task-a", created_at=100.0)
    _seed("task-b", created_at=200.0)
    _seed(
        "task-c",
        state=task_store.STATE_COMPLETED,
        created_at=300.0,
    )
    _seed("task-other", caller_session_id="other", created_at=400.0)

    first = client.get(
        "/api/console/chat/tasks",
        params={"caller_session_id": "console:default", "limit": 2},
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert [item["task_id"] for item in body["tasks"]] == [
        "task-c",
        "task-b",
    ]
    assert all("status" not in item for item in body["tasks"])
    assert all(item["state"] for item in body["tasks"])
    assert body["next_cursor"]

    second = client.get(
        "/api/console/chat/tasks",
        params={
            "caller_session_id": "console:default",
            "limit": 2,
            "cursor": body["next_cursor"],
        },
    )
    assert second.status_code == 200, second.text
    assert [item["task_id"] for item in second.json()["tasks"]] == [
        "task-a",
    ]
    assert second.json()["next_cursor"] is None

    completed = client.get(
        "/api/console/chat/tasks",
        params={
            "caller_session_id": "console:default",
            "state": "completed",
        },
    )
    assert completed.status_code == 200
    assert [item["task_id"] for item in completed.json()["tasks"]] == [
        "task-c",
    ]

    bad_state = client.get(
        "/api/console/chat/tasks",
        params={
            "caller_session_id": "console:default",
            "state": "unknown",
        },
    )
    assert bad_state.status_code == 400

    bad_cursor = client.get(
        "/api/console/chat/tasks",
        params={
            "caller_session_id": "console:default",
            "cursor": "not-a-cursor",
        },
    )
    assert bad_cursor.status_code == 400

    bad_limit = client.get(
        "/api/console/chat/tasks",
        params={"caller_session_id": "console:default", "limit": 999},
    )
    assert bad_limit.status_code == 400

    missing_caller = client.get("/api/console/chat/tasks")
    assert missing_caller.status_code == 422


def test_cancel_is_owned_terminal_first_and_idempotent(
    client: TestClient,
):
    _seed("task-cancel")
    response = client.post(
        "/api/console/chat/task/task-cancel/cancel",
        params={"caller_session_id": "console:default"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["cancelled"] is True
    assert body["state"] == "cancelled"
    assert body["cascade"] == "request_cancel"
    assert body["descendants"] == []

    detail = client.get(
        "/api/console/chat/task/task-cancel",
        params={"caller_session_id": "console:default"},
    ).json()
    assert detail["state"] == "cancelled"
    assert detail["status"] == "finished"
    assert detail["result"]["status"] == "failed"
    assert detail["result"]["error"]["message"] == "Task cancelled"

    again = client.post(
        "/api/console/chat/task/task-cancel/cancel",
        params={"caller_session_id": "console:default"},
    )
    assert again.status_code == 200
    assert again.json()["cancelled"] is False
    assert again.json()["state"] == "cancelled"

    foreign = client.post(
        "/api/console/chat/task/task-cancel/cancel",
        params={"caller_session_id": "other"},
    )
    assert foreign.status_code == 403

    missing = client.post(
        "/api/console/chat/task/task-missing/cancel",
        params={"caller_session_id": "console:default"},
    )
    assert missing.status_code == 404

    bad_policy = client.post(
        "/api/console/chat/task/task-cancel/cancel",
        params={
            "caller_session_id": "console:default",
            "cascade": "bogus",
        },
    )
    assert bad_policy.status_code == 400


def test_cancel_cascade_policies(client: TestClient):
    _seed("parent-abandon")
    _seed(
        "child-abandon",
        parent_task_id="parent-abandon",
        root_task_id="parent-abandon",
        depth=1,
    )
    abandoned = client.post(
        "/api/console/chat/task/parent-abandon/cancel",
        params={
            "caller_session_id": "console:default",
            "cascade": "abandon",
        },
    )
    assert abandoned.status_code == 200, abandoned.text
    assert abandoned.json()["descendants"] == []
    assert (
        asyncio.run(task_store.get_task("child-abandon"))["state"] == "running"
    )

    _seed("parent-cascade")
    _seed(
        "child-1",
        parent_task_id="parent-cascade",
        root_task_id="parent-cascade",
        depth=1,
    )
    _seed(
        "child-2",
        parent_task_id="child-1",
        root_task_id="parent-cascade",
        depth=2,
    )
    _seed("unrelated")

    cascaded = client.post(
        "/api/console/chat/task/parent-cascade/cancel",
        params={
            "caller_session_id": "console:default",
            "cascade": "request_cancel",
        },
    )
    assert cascaded.status_code == 200, cascaded.text
    body = cascaded.json()
    assert body["cancelled"] is True
    assert {item["task_id"] for item in body["descendants"]} == {
        "child-1",
        "child-2",
    }
    assert asyncio.run(task_store.get_task("child-2"))["state"] == "cancelled"
    assert asyncio.run(task_store.get_task("unrelated"))["state"] == "running"

    terminated = client.post(
        "/api/console/chat/task/parent-cascade/cancel",
        params={
            "caller_session_id": "console:default",
            "cascade": "terminate",
        },
    )
    assert terminated.status_code == 200, terminated.text
    assert terminated.json()["cancelled"] is False
    assert terminated.json()["state"] == "cancelled"


@pytest.mark.asyncio
async def test_cancel_stops_live_runner(app: FastAPI, console_workspace):
    entered = asyncio.Event()
    stopped = asyncio.Event()

    async def _hanging_stream(_payload):
        try:
            entered.set()
            await asyncio.Event().wait()
            for _ in ():
                yield ""
        finally:
            stopped.set()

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

        cancelled = await ac.post(
            f"/api/console/chat/task/{task_id}/cancel",
            params={"caller_session_id": "console:default"},
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["cancelled"] is True
        assert cancelled.json()["state"] == "cancelled"

        await asyncio.wait_for(stopped.wait(), timeout=2.0)
        status = await ac.get(f"/api/console/chat/task/{task_id}")
        assert status.status_code == 200
        assert status.json()["state"] == "cancelled"

    assert await console_workspace.sessions.get_status("chat-1") == "idle"


@pytest.mark.asyncio
async def test_cancel_wait_is_bounded_when_runner_swallows_cancel(
    monkeypatch: pytest.MonkeyPatch,
):
    await _seed_async("task-stuck")
    started = asyncio.Event()
    release = asyncio.Event()

    async def _stubborn_runner():
        started.set()
        while not release.is_set():
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                continue

    atask = asyncio.create_task(_stubborn_runner())
    await started.wait()
    task_runtime.register(
        task_runtime.RunningTask(
            task_id="task-stuck",
            asyncio_task=atask,
        ),
    )
    monkeypatch.setattr(
        task_execution,
        "_CANCEL_RUNNER_WAIT_SECONDS",
        0.05,
    )
    try:
        cancel = asyncio.create_task(
            task_execution._cancel_task_record(
                "task-stuck",
                reason="Task cancelled",
                wait=True,
            ),
        )
        done, pending = await asyncio.wait({cancel}, timeout=1.0)
        if pending:
            release.set()
            cancel.cancel()
            await asyncio.gather(cancel, return_exceptions=True)
            pytest.fail(
                "cancel waited indefinitely for a runner that swallows "
                "cancellation",
            )
        record, changed = cancel.result()
        assert changed is True
        assert record is not None
        assert record["state"] == task_store.STATE_CANCELLED
        assert not atask.done()
    finally:
        release.set()
        atask.cancel()
        await asyncio.gather(atask, return_exceptions=True)
        task_runtime.unregister("task-stuck")


@pytest.mark.parametrize(
    "request_data",
    [
        {"session_id": "target", "root_session_id": "root"},
        AgentRequest(session_id="target", root_session_id="root"),
    ],
)
def test_extract_session_and_payload_keeps_root_session_id(request_data):
    native = console_mod._extract_session_and_payload(request_data)
    assert native["meta"]["session_id"] == "target"
    assert native["meta"]["root_session_id"] == "root"


def test_console_channel_sets_request_root_session_id():
    channel = ConsoleChannel(
        process=AsyncMock(),
        enabled=True,
        bot_prefix="",
    )
    rooted = channel.build_agent_request_from_native(
        {
            "channel_id": "console",
            "sender_id": "default",
            "content_parts": [],
            "meta": {
                "session_id": "target",
                "root_session_id": "root",
            },
        },
    )
    assert rooted.session_id == "target"
    assert rooted.root_session_id == "root"

    fallback = channel.build_agent_request_from_native(
        {
            "channel_id": "console",
            "sender_id": "default",
            "content_parts": [],
            "meta": {"session_id": "target"},
        },
    )
    assert fallback.root_session_id == "target"


def test_wait_tasks_returns_owned_views(client: TestClient):
    _seed("task-done", state=task_store.STATE_COMPLETED)
    _seed("task-running")
    response = client.post(
        "/api/console/chat/tasks/wait",
        json={
            "caller_session_id": "console:default",
            "task_ids": ["task-done", "task-running"],
            "mode": "any",
            "timeout": 0,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "any"
    assert body["satisfied"] is True
    assert body["timed_out"] is False
    assert [item["task_id"] for item in body["tasks"]] == [
        "task-done",
        "task-running",
    ]
    states = {item["state"] for item in body["tasks"]}
    assert states == {"completed", "running"}
    assert all("status" not in item for item in body["tasks"])


@pytest.mark.parametrize("tool_name", ["get_agent_tasks", "wait_agent"])
async def test_only_committed_task_results_replace_default_reports(
    monkeypatch,
    tool_name,
):
    from qwenpaw import tool_calls
    from qwenpaw.agents.tools import agent_management
    from qwenpaw.app import agent_context
    from qwenpaw.app.sessions import runtime

    owner = {"caller_chat_id": "chat", "caller_session_id": "console:default"}
    for task_id, summary in [("state-only", None), ("with-text", "report")]:
        await _seed_async(
            task_id,
            **owner,
            state=task_store.STATE_COMPLETED,
            inject=True,
            result_summary=summary,
            result={"status": "completed"},
        )
    ids = ["state-only", "with-text"]
    snapshot = await task_runtime.wait_for_tasks(
        ids,
        caller_session_id=owner["caller_session_id"],
        caller=owner,
        mode="all",
        timeout=0,
    )
    detail = await console_mod.get_console_chat_task(
        "state-only",
        caller=owner,
    )
    assert not (await task_store.get_task("with-text"))["collected_at"]
    assert not (await task_store.get_task("state-only"))["collected_at"]

    run = SimpleNamespace(
        run_id="r",
        stopping=False,
        task_reads={},
        inbox=None,
        request=SimpleNamespace(envelope=SimpleNamespace(session_id="chat")),
    )
    call = SimpleNamespace(
        run_id="r",
        tool_name="get_agent_tasks",
        tool_call_id="read",
        cancel_event=asyncio.Event(),
        is_cancelled=False,
        offload_reason=None,
    )
    monkeypatch.setattr(runtime, "current_tool_run", lambda: run)
    monkeypatch.setattr(tool_calls, "get_call_context", lambda: call)
    monkeypatch.setattr(
        agent_context,
        "get_current_session_id",
        lambda: owner["caller_session_id"],
    )
    monkeypatch.setattr(runtime, "require_tool_run", lambda: run)
    monkeypatch.setattr(
        agent_management,
        "_task_ownership_fields",
        lambda: dict(owner),
    )
    monkeypatch.setattr(
        agent_management,
        "_read_task_result",
        AsyncMock(return_value=detail),
    )
    monkeypatch.setattr(
        agent_management,
        "list_agent_chat_tasks",
        lambda *a, **kw: snapshot,
    )
    listing = await agent_management.get_agent_tasks()
    assert "[SUMMARY: report]" in listing.content[0].text
    await task_runtime.finish_task_read("read", success=True)
    assert not (await task_store.get_task("with-text"))["collected_at"]

    call.tool_name = tool_name
    read = getattr(agent_management, tool_name)
    run.request.envelope.session_id = "other-chat"
    denied = await read(ids)
    assert "another session" in denied.content[0].text
    assert not run.task_reads
    run.request.envelope.session_id = owner["caller_chat_id"]

    await read(ids)
    await task_runtime.finish_task_read("read", success=False)
    assert not (await task_store.get_task("with-text"))["collected_at"]

    await read(ids)
    assert not (await task_store.get_task("with-text"))["collected_at"]
    await task_runtime.finish_task_read("read", success=True)
    assert (await task_store.get_task("with-text"))["collected_at"]
    call.tool_name = "get_agent_tasks"
    await agent_management.get_agent_tasks(["state-only"])
    await task_runtime.finish_task_read("read", success=True)
    assert not (await task_store.get_task("state-only"))["collected_at"]


def test_wait_tasks_all_mode_reports_deadline(client: TestClient):
    _seed("task-running")
    response = client.post(
        "/api/console/chat/tasks/wait",
        json={
            "caller_session_id": "console:default",
            "task_ids": ["task-running"],
            "mode": "all",
            "timeout": 0,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["satisfied"] is False
    assert body["timed_out"] is True
    assert body["tasks"][0]["state"] == "running"


def test_wait_tasks_validates_and_checks_owner(client: TestClient):
    _seed("task-owned")
    _seed("task-foreign", caller_session_id="other")
    endpoint = "/api/console/chat/tasks/wait"

    def _post(**overrides: Any):
        body: dict[str, Any] = {
            "caller_session_id": "console:default",
            "task_ids": ["task-owned"],
            "mode": "all",
            "timeout": 0,
        }
        body.update(overrides)
        return client.post(endpoint, json=body)

    assert _post(mode="bogus").status_code == 400
    assert _post(task_ids=[]).status_code == 400
    assert (
        _post(
            task_ids=[f"task-{index}" for index in range(101)],
        ).status_code
        == 400
    )
    assert _post(task_ids=["task-owned", " "]).status_code == 400
    assert _post(timeout=-1).status_code == 400
    assert _post(timeout=61).status_code == 400
    assert _post(task_ids=["task-missing"]).status_code == 404
    assert (
        _post(
            task_ids=["task-foreign"],
            mode="all",
        ).status_code
        == 403
    )


@pytest.mark.asyncio
async def test_wait_tasks_blocks_until_terminal(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(task_runtime, "_WAIT_POLL_SECONDS", 0.02)
    await _seed_async("task-later")

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:

        async def _finish_later() -> None:
            await asyncio.sleep(0.1)
            await task_store.transition_task(
                "task-later",
                to_state=task_store.STATE_COMPLETED,
                result={"status": "completed"},
            )

        finisher = asyncio.create_task(_finish_later())
        response = await ac.post(
            "/api/console/chat/tasks/wait",
            json={
                "caller_session_id": "console:default",
                "task_ids": ["task-later"],
                "mode": "all",
                "timeout": 5,
            },
        )
        await finisher

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["satisfied"] is True
    assert body["timed_out"] is False
    assert body["tasks"][0]["state"] == "completed"


def test_task_events_checks_owner_and_required_caller(client: TestClient):
    _seed("task-live")
    _seed("task-foreign", caller_session_id="other")

    missing = client.get(
        "/api/console/chat/task/task-missing/events",
        params={"caller_session_id": "console:default"},
    )
    assert missing.status_code == 404

    foreign = client.get(
        "/api/console/chat/task/task-foreign/events",
        params={"caller_session_id": "console:default"},
    )
    assert foreign.status_code == 403

    anonymous = client.get("/api/console/chat/task/task-live/events")
    assert anonymous.status_code == 422


@pytest.mark.asyncio
async def test_task_events_streams_state_until_terminal(
    monkeypatch: pytest.MonkeyPatch,
):
    """The generator emits running, the transition, then ``end``.

    ``ASGITransport`` buffers a whole response, so an open-ended SSE
    stream is consumed directly instead of through the client.
    """
    monkeypatch.setattr(console_mod, "_TASK_EVENT_POLL_SECONDS", 0.02)
    await _seed_async("task-live")

    class LiveRequest:
        async def is_disconnected(self) -> bool:
            return False

    response = await console_mod.stream_console_chat_task_events(
        "task-live",
        LiveRequest(),
        caller_session_id="console:default",
    )
    assert response.media_type == "text/event-stream"

    async def _finish_later() -> None:
        await asyncio.sleep(0.1)
        await task_store.transition_task(
            "task-live",
            to_state=task_store.STATE_COMPLETED,
            result={"status": "completed"},
        )

    finisher = asyncio.create_task(_finish_later())
    chunks: list[str] = []
    try:
        async for chunk in response.body_iterator:
            chunks.append(chunk)
    finally:
        await finisher

    frames = [
        frame for frame in "".join(chunks).split("\n\n") if frame.strip()
    ]
    events = [
        frame.splitlines()[0].removeprefix("event: ") for frame in frames
    ]
    assert events == ["state", "state", "end"]

    first = json.loads(frames[0].splitlines()[1].removeprefix("data: "))
    assert first["task_id"] == "task-live"
    assert first["state"] == "running"
    assert "status" not in first

    second = json.loads(frames[1].splitlines()[1].removeprefix("data: "))
    assert second["state"] == "completed"

    end = json.loads(frames[2].splitlines()[1].removeprefix("data: "))
    assert end == {"task_id": "task-live", "state": "completed"}


@pytest.mark.asyncio
async def test_submit_spills_large_result_to_artifact(
    app: FastAPI,
    console_workspace,
):
    huge = "x" * (task_artifacts.MAX_INLINE_RESULT_BYTES + 1024)
    message = {
        "object": "response",
        "status": "completed",
        "output": [{"content": [{"type": "text", "text": huge}]}],
    }

    async def _big_stream(_payload):
        yield f"data: {json.dumps(message)}\n\n"

    console_workspace.console_channel.stream_one = _big_stream
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]

        running = task_runtime.get(task_id)
        assert running is not None and running.asyncio_task is not None
        await asyncio.wait_for(running.asyncio_task, timeout=2.0)

        detail = (
            await ac.get(
                f"/api/console/chat/task/{task_id}",
                params={"caller_session_id": "console:default"},
            )
        ).json()
        download = await ac.get(
            f"/api/console/chat/task/{task_id}/artifacts/result.json",
            params={"caller_session_id": "console:default"},
        )

    assert detail["state"] == task_store.STATE_COMPLETED
    assert detail["result"]["status"] == "completed"
    assert "output" not in detail["result"]
    assert [item["name"] for item in detail["artifacts"]] == ["result.json"]

    assert download.status_code == 200, download.text
    assert download.headers["content-disposition"] == (
        'attachment; filename="result.json"'
    )
    assert download.json()["output"][0]["content"][0]["text"] == huge


def test_artifact_download_checks_record_and_owner(client: TestClient):
    big = {
        "status": "completed",
        "session_id": "console:default",
        "output": [{"content": [{"type": "text", "text": "z" * 40000}]}],
    }
    inline, artifacts = asyncio.run(
        task_artifacts.prepare_result("task-big", big),
    )
    _seed(
        "task-big",
        state=task_store.STATE_COMPLETED,
        result=inline,
        artifacts=artifacts,
    )
    _seed("task-small", state=task_store.STATE_COMPLETED)
    endpoint = "/api/console/chat/task/task-big/artifacts"

    ok = client.get(
        f"{endpoint}/result.json",
        params={"caller_session_id": "console:default"},
    )
    assert ok.status_code == 200, ok.text
    assert json.loads(ok.text) == big

    compatible = client.get(f"{endpoint}/result.json")
    assert compatible.status_code == 200

    missing = client.get(
        f"{endpoint}/result.json",
        params={"caller_session_id": "other"},
    )
    assert missing.status_code == 403

    not_listed = client.get(
        f"{endpoint}/other.json",
        params={"caller_session_id": "console:default"},
    )
    assert not_listed.status_code == 404

    no_task = client.get(
        "/api/console/chat/task/task-missing/artifacts/result.json",
    )
    assert no_task.status_code == 404

    no_artifact = client.get(
        "/api/console/chat/task/task-small/artifacts/result.json",
        params={"caller_session_id": "console:default"},
    )
    assert no_artifact.status_code == 404


@pytest.mark.asyncio
async def test_submit_uses_caller_scope_and_exposes_task_to_the_turn(
    app: FastAPI,
    console_workspace,
):
    captured: dict[str, Any] = {}
    started = asyncio.Event()

    async def _capture(payload):
        captured["payload"] = payload
        started.set()
        yield COMPLETED_SSE

    console_workspace.console_channel.stream_one = _capture
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(
                caller_session_id="root-session",
                caller_agent_id="worker-agent",
            ),
        )
        assert response.status_code == 200, response.text
        task_id = response.json()["task_id"]
        await asyncio.wait_for(started.wait(), timeout=2.0)

    record = await task_store.get_task(task_id)
    assert record is not None
    assert record["caller_session_id"] == "root-session"
    assert record["caller_agent_id"] == "worker-agent"
    # Only ownership moved; the run still targets the resolved session.
    assert record["target_session_id"] == "console:default"
    assert record["target_agent_id"] == "default"
    assert record["notify_policy"] == task_store.NOTIFY_POLICY_USER

    run_context = captured["payload"].request_context
    assert run_context["_background_task_id"] == task_id


@pytest.mark.asyncio
async def test_nested_submission_derives_lineage_from_caller_scope(
    app: FastAPI,
    console_workspace,
):
    parent = await _seed_async(
        "task-root",
        caller_session_id="grandparent",
        target_session_id="root-session",
        state=task_store.STATE_RUNNING,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(
                caller_session_id="root-session",
                parent_task_id="task-root",
            ),
        )
        assert response.status_code == 200, response.text
        child = await task_store.get_task(response.json()["task_id"])

    assert child["caller_session_id"] == "root-session"
    assert child["parent_task_id"] == "task-root"
    assert child["root_task_id"] == "task-root"
    assert child["depth"] == parent["depth"] + 1
    assert child["notify_policy"] == task_store.NOTIFY_POLICY_NONE


@pytest.mark.asyncio
async def test_nested_submission_matches_parent_target_session(
    app: FastAPI,
    console_workspace,
):
    parent = await _seed_async(
        "task-review",
        caller_session_id="root-session",
        target_session_id="review-session",
        state=task_store.STATE_RUNNING,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(
                caller_session_id="review-session",
                caller_agent_id="maxvision_review",
                parent_task_id="task-review",
            ),
        )
        assert response.status_code == 200, response.text
        child = await task_store.get_task(response.json()["task_id"])

    assert child["caller_session_id"] == "review-session"
    assert child["caller_agent_id"] == "maxvision_review"
    assert child["parent_task_id"] == "task-review"
    assert child["root_task_id"] == "task-review"
    assert child["depth"] == parent["depth"] + 1


@pytest.mark.asyncio
async def test_nested_submission_rejects_parent_caller_session(
    app: FastAPI,
    console_workspace,
):
    await _seed_async(
        "task-review",
        caller_session_id="root-session",
        target_session_id="review-session",
        state=task_store.STATE_RUNNING,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(
                caller_session_id="root-session",
                parent_task_id="task-review",
            ),
        )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_nested_submission_rejects_foreign_parent_callers(
    app: FastAPI,
    console_workspace,
):
    await _seed_async(
        "task-foreign",
        caller_session_id="other-root",
        state=task_store.STATE_RUNNING,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=chat_task_body(
                caller_session_id="root-session",
                parent_task_id="task-foreign",
            ),
        )

    assert response.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", [False, True])
async def test_live_delegation_control(
    app,
    console_workspace,
    manager_mock,
    revoke,
):
    """A can steer B and continue its session. C cannot borrow A's session."""
    workspace = console_workspace
    workspace.config.backend = "qwenpaw"
    target = workspace.chat_manager.get_chat.return_value
    target.session_id = "console:default"
    target.user_id = "agent-a"
    target.archived = False
    target.channel = "console"
    workspace.deliver = partial(deliver, workspace)
    source = SimpleNamespace(
        id="origin",
        meta={},
        session_id="s",
        channel="console",
        user_id="u",
        archived=False,
    )
    origin = SimpleNamespace(
        agent_id="agent-a",
        deliver=AsyncMock(),
        chat_manager=SimpleNamespace(
            get_chat_by_identity=AsyncMock(return_value=source),
            get_chat=AsyncMock(return_value=source),
        ),
        sessions=SimpleNamespace(
            active_run=lambda _: SimpleNamespace(
                run_id="r",
                stopping=False,
                request=SimpleNamespace(
                    payload=AgentRequest(session_id="s"),
                    trigger_path=(),
                    is_conversation=True,
                ),
            ),
        ),
    )
    other_origin = SimpleNamespace(**{**vars(origin), "agent_id": "agent-c"})
    manager_mock.get_agent.side_effect = lambda agent: {
        "agent-a": origin,
        "agent-c": other_origin,
    }.get(agent, workspace)
    owner = dict(
        caller_agent_id="agent-a",
        caller_session_id="s",
        caller_user_id="u",
        caller_channel="console",
    )
    call = SimpleNamespace(
        is_cancelled=False,
        agent_id="agent-a",
        session_id="s",
        run_id="r",
    )
    release = asyncio.Event()
    requests = []

    async def stream(payload, on_completion=None):
        requests.append(payload)
        await release.wait()
        yield COMPLETED_SSE
        if on_completion:
            await on_completion(SimpleNamespace(text_content="done"))

    workspace.console_channel.stream_one = stream
    url = "/api/console/chat/task"
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        with task_runtime.bind_caller(owner, call) as token:
            headers = {task_runtime.CALLER_HEADER: token}
            submitted = await client.post(
                url,
                json=chat_task_body(
                    **owner,
                    user_id="agent-a",
                    request_context={"subagent_allowed_tools": []},
                ),
                headers=headers,
            )
            assert submitted.status_code == 200, submitted.text
            task_id = submitted.json()["task_id"]
            task = task_runtime.get(task_id)
            run = workspace.sessions.active_run(target.id)
            endpoint = f"{url}/{task_id}/input"
            data = dict(text="test only", event_id="one", action="steer")

            try:
                assert (
                    await client.post(endpoint, json=data)
                ).status_code == 403
                other = {**owner, "caller_agent_id": "agent-c"}
                with task_runtime.bind_caller(
                    other,
                    SimpleNamespace(**{**vars(call), "agent_id": "agent-c"}),
                ) as key:
                    wrong = {task_runtime.CALLER_HEADER: key}
                    assert (
                        await client.get(f"{url}/{task_id}", headers=wrong)
                    ).status_code == 403
                    assert (
                        await client.post(endpoint, json=data, headers=wrong)
                    ).status_code == 403
                control = await client.post(
                    endpoint,
                    json=data,
                    headers=headers,
                )
                assert control.status_code == 200, control.text
                assert control.json()["run_id"] == run.run_id
                retry = await client.post(endpoint, json=data, headers=headers)
                assert retry.json() == control.json()
                assert len(run.inbox.pending) == 1
                entry = next(iter(run.inbox.pending.values()))
                assert entry.messages[0].metadata["sender_id"] == "agent-a"
                injected = await client.post(
                    endpoint,
                    json={**data, "action": "inject"},
                    headers=headers,
                )
                assert (
                    injected.json()["disposition"] == "accepted_pending"
                ), injected.text
                follow_up = {**data, "action": "follow_up"}
                queued, repeated = await asyncio.gather(
                    client.post(endpoint, json=follow_up, headers=headers),
                    client.post(endpoint, json=follow_up, headers=headers),
                )
                assert queued.status_code == 200, queued.text
                assert "task_id" not in queued.json()
                assert queued.json()["disposition"] == "followup_queued"
                assert repeated.json()["input_id"] == queued.json()["input_id"]
                conflict = await client.post(
                    endpoint,
                    json={**follow_up, "text": "changed"},
                    headers=headers,
                )
                assert conflict.status_code == 409
                assert len(requests) == 1
                if revoke:
                    result = await client.post(
                        endpoint,
                        json={"action": "revoke", "event_id": "two"},
                        headers=headers,
                    )
                    assert result.json()["revoked"]
                assert await entry.authorize() is not revoke
            finally:
                release.set()
                await asyncio.wait_for(task.asyncio_task, timeout=2)
            assert await workspace.sessions.wait_all_done(timeout=2)
            assert (await task_store.get_task(task_id))["state"] == "completed"
            assert len(requests) == (1 if revoke else 2)
            if not revoke:
                assert (
                    requests[1].request_context["subagent_allowed_tools"] == []
                )
                assert "_background_task_id" not in requests[1].request_context
                assert requests[1].session_id == requests[0].session_id
                assert requests[1]._notice is not None
                assert origin.deliver.await_args.args[0].payload.data == "done"
            retry = await client.post(
                endpoint,
                json=follow_up,
                headers=headers,
            )
            if revoke:
                assert retry.status_code == 409
            else:
                assert retry.json()["input_id"] == queued.json()["input_id"]
                stale = await client.post(
                    endpoint,
                    json={
                        **data,
                        "action": "inject",
                        "require_running": True,
                        "event_id": "ask",
                    },
                    headers=headers,
                )
                assert stale.status_code == 409
                resumed = await client.post(
                    endpoint,
                    json={**follow_up, "event_id": "new"},
                    headers=headers,
                )
                assert resumed.json()["disposition"] == "started"
                assert await workspace.sessions.wait_all_done(timeout=2)
                assert len(requests) == 3
            assert len((await task_store.list_tasks())[0]) == 1
            assert (
                await client.post(
                    endpoint,
                    json={**data, "event_id": "stale"},
                    headers=headers,
                )
            ).status_code == 409
        assert (
            await client.get(f"{url}/{task_id}", headers=headers)
        ).status_code == 403
    workspace.sessions.discard_owned_notices(workspace)


@pytest.mark.asyncio
async def test_child_messages_to_idle_parent(
    app,
    console_workspace,
    manager_mock,
):
    """Passive progress waits. The child's explicit follow-up wakes the parent."""
    parent = console_workspace
    parent.config.backend = "qwenpaw"
    parent.deliver = partial(deliver, parent)
    chat = parent.chat_manager.get_chat.return_value
    chat.session_id, chat.user_id, chat.channel = "s", "u", "console"
    chat.archived = False
    task_id = "task-worker"
    child = SimpleNamespace(agent_id="worker")
    target = SimpleNamespace(
        id="child",
        session_id="child-session",
        user_id="default",
        archived=False,
    )
    child.chat_manager = SimpleNamespace(
        get_chat_by_identity=AsyncMock(return_value=target),
    )
    run = SimpleNamespace(
        run_id="child-run",
        stopping=False,
        request=SimpleNamespace(
            owner=child,
            caller=None,
            controller=SimpleNamespace(account=task_id),
            envelope=SimpleNamespace(session_id=target.id),
            payload=AgentRequest(
                session_id=target.session_id,
                user_id=target.user_id,
            ),
            trigger_path=(),
            is_conversation=False,
        ),
    )
    child.sessions = SimpleNamespace(active_run=lambda _: run)
    manager_mock.get_agent.side_effect = lambda agent: {
        "worker": child,
        "default": parent,
    }[agent]
    await _seed_async(
        task_id,
        source="agent",
        inject=True,
        caller_agent_id="default",
        caller_session_id=chat.session_id,
        caller_channel=chat.channel,
        caller_user_id=chat.user_id,
        caller_chat_id=chat.id,
        target_agent_id=child.agent_id,
        target_chat_id=target.id,
        target_session_id=target.session_id,
        target_user_id=target.user_id,
    )
    sender = dict(
        caller_agent_id=child.agent_id,
        caller_session_id=target.session_id,
        caller_channel="console",
        caller_user_id=target.user_id,
    )
    call = SimpleNamespace(
        agent_id=child.agent_id,
        session_id=target.session_id,
        run_id=run.run_id,
        is_cancelled=False,
    )
    turns = []

    async def stream(payload):
        turns.append(parent.sessions.active_run(chat.id).request)
        yield COMPLETED_SSE

    parent.console_channel.stream_one = stream
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:

        async def send(action):
            with task_runtime.bind_caller(sender, call) as token:
                return await client.post(
                    "/api/console/chat/task/parent/input",
                    json=dict(action=action, text="news", event_id=action),
                    headers={task_runtime.CALLER_HEADER: token},
                )

        assert (await send("steer")).status_code == 409
        assert (await send("inject")).json()[
            "disposition"
        ] == "accepted_pending"
        assert not turns and not parent.sessions.active_run(chat.id)
        assert (await send("follow_up")).json()["disposition"] == "started"
        assert await parent.sessions.wait_all_done(timeout=2)
        assert len(turns) == 1 and turns[0].is_conversation
        assert turns[0].payload.request_context == {"source": "agent_message"}
        assert not turns[0].payload.input
        assert turns[0].envelope.source.actor == child.agent_id
        assert len((await task_store.list_tasks())[0]) == 1
        await task_store.update_task(task_id, private_review=True)
        assert (await send("follow_up")).status_code == 409
        assert (await send("inject")).status_code == 409
        await task_store.transition_task(
            task_id,
            private_review=False,
            to_state="completed",
            finished_at=1,
        )
        assert (await send("follow_up")).status_code == 409
    parent.sessions.discard_owned_notices(parent)


@pytest.mark.asyncio
async def test_foreground_peer_uses_live_parent_without_a_task(
    console_workspace,
    manager_mock,
):
    from qwenpaw.app.task_messaging import TaskMessage, send_to_parent
    from qwenpaw.app.sessions.delivery import prepare_channel_run
    from qwenpaw.runtime.session_input import SessionInput

    parent = console_workspace
    chat = parent.chat_manager.get_chat.return_value
    parent.config.backend = "qwenpaw"
    parent.deliver = partial(deliver, parent)
    chat.session_id, chat.user_id, chat.channel = "s", "u", "console"
    chat.archived = False
    payload = AgentRequest(session_id="s", user_id="u", channel="console")
    gate = asyncio.Event()

    async def stream(_):
        await gate.wait()
        yield COMPLETED_SSE

    work = prepare_channel_run(
        parent,
        parent.console_channel,
        SessionInput.from_request(chat.id, payload),
        payload,
        stream,
    )
    parent.transcript_store = None
    receipt, _ = await parent.sessions.admit(work)
    assert receipt.disposition == "started"
    run = parent.sessions.active_run(chat.id)
    child = SimpleNamespace(
        run_id="foreground",
        request=SimpleNamespace(
            owner=SimpleNamespace(agent_id="peer"),
            caller=lambda: run,
        ),
    )
    message = TaskMessage(action="inject", text="news", event_id="1")
    try:
        injected = await send_to_parent(manager_mock, child, message)
        assert injected.disposition == "accepted_pending"
        assert not (await task_store.list_tasks())[0]
    finally:
        gate.set()
        assert await parent.sessions.wait_all_done(timeout=2)
        parent.sessions.discard_owned_notices(parent)
    with pytest.raises(ValueError, match="ended"):
        await send_to_parent(manager_mock, child, message)


@pytest.mark.asyncio
async def test_operator_can_switch_a_live_delegation_to_one_follow_up(
    app,
    console_workspace,
):
    chat = console_workspace.chat_manager.get_chat.return_value
    chat.channel = "console"
    chat.user_id = "default"
    chat.session_id = "console:default"
    chat.archived = False
    record = await _seed_async(
        "task-child",
        caller_agent_id="default",
        caller_user_id=chat.user_id,
        caller_channel=chat.channel,
        caller_chat_id=chat.id,
        target_agent_id="worker",
        inject=True,
        source="agent",
    )
    url = "/api/console/chat/task/task-child/follow-up"
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        params = {"chat_id": chat.id, "enabled": "true"}
        chat.archived = True
        assert (await client.post(url, params=params)).status_code == 409
        chat.archived = False
        for enabled in (True, False, True):
            params["enabled"] = str(enabled)
            result = await client.post(url, params=params)
            assert result.status_code == 200, result.text
            assert result.json()["continue_on_completion"] is enabled
        await task_store.transition_task(
            record["task_id"],
            to_state="completed",
        )
        assert (await client.post(url, params=params)).status_code == 409
    pending = await task_store.list_notifiable()
    assert [item["follow_up"] for item in pending] == [True]
    assert not await task_store.can_apply_result(pending[0])
