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
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from qwenpaw.app import task_artifacts, task_runtime, task_store
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.routers import console as console_mod
from qwenpaw.app.task_tracker import TaskTracker
from qwenpaw.constant import DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
from qwenpaw.schemas import AgentRequest


@pytest.fixture(autouse=True)
def _isolated_task_store(tmp_path, monkeypatch):
    monkeypatch.setattr(
        task_store,
        "_TASKS_PATH",
        tmp_path / "background_tasks.json",
    )
    monkeypatch.setattr(
        task_artifacts,
        "_ARTIFACTS_DIR",
        tmp_path / "task_artifacts",
    )
    yield


@pytest.fixture
def console_workspace(workspace_mock, monkeypatch):
    console_channel = MagicMock(name="ConsoleChannel")
    console_channel.resolve_session_id = MagicMock(
        return_value="console:default",
    )

    async def _stream_one(_payload):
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


def _chat_task_body(**extra: Any) -> dict[str, Any]:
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


def test_submit_persists_owner_target_and_metadata(
    client: TestClient,
    console_workspace,
):
    response = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(metadata={"batch": {"id": "b-1"}}),
    )
    assert response.status_code == 200, response.text
    task_id = response.json()["task_id"]

    record = asyncio.run(task_store.get_task(task_id))
    assert record is not None
    assert record["caller_session_id"] == "console:default"
    assert record["caller_user_id"] == "default"
    assert record["caller_channel"] == "console"
    assert record["caller_agent_id"] == "default"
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
        json=_chat_task_body(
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
        json=_chat_task_body(notify_policy=task_store.NOTIFY_POLICY_NONE),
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
        json=_chat_task_body(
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
        json=_chat_task_body(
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
        json=_chat_task_body(client_request_id="req-1"),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(client_request_id="req-1"),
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
        json=_chat_task_body(metadata=["nope"]),
    )
    assert not_object.status_code == 400

    too_many_keys = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(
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
        json=_chat_task_body(metadata=too_deep),
    )
    assert deep_response.status_code == 400

    newline_id = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(client_request_id="req\n1"),
    )
    assert newline_id.status_code == 400

    missing_parent = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(parent_task_id="task-missing"),
    )
    assert missing_parent.status_code == 404


def test_submit_derives_parent_lineage(
    client: TestClient,
    console_workspace,
):
    parent = _seed("task-parent")
    response = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(parent_task_id="task-parent"),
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
        json=_chat_task_body(parent_task_id="task-foreign"),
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
        json=_chat_task_body(parent_task_id="task-parent"),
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
            json=_chat_task_body(timeout=3600),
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

    assert await console_workspace.task_tracker.get_status("chat-1") == "idle"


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
        console_mod,
        "_CANCEL_RUNNER_WAIT_SECONDS",
        0.05,
    )
    try:
        cancel = asyncio.create_task(
            console_mod._cancel_task_record(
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
    monkeypatch.setattr(console_mod, "_WAIT_POLL_SECONDS", 0.02)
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
            json=_chat_task_body(),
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
        for _ in ():
            yield ""

    console_workspace.console_channel.stream_one = _capture
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(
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

    run_context = captured["payload"]["meta"]["request_context"]
    assert run_context["_background_task_id"] == task_id


@pytest.mark.asyncio
async def test_nested_submission_derives_lineage_from_caller_scope(
    app: FastAPI,
    console_workspace,
):
    parent = await _seed_async(
        "task-root",
        caller_session_id="root-session",
        state=task_store.STATE_RUNNING,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post(
            "/api/console/chat/task",
            json=_chat_task_body(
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
            json=_chat_task_body(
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
            json=_chat_task_body(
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
            json=_chat_task_body(
                caller_session_id="root-session",
                parent_task_id="task-foreign",
            ),
        )

    assert response.status_code == 403
