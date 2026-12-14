# -*- coding: utf-8 -*-
"""API tests for the persisted background task views.

Covers owner/target persistence, parent lineage, idempotency, metadata
limits, detail ownership, legacy ``status`` projection, and cursor
pagination on the new list endpoint.
"""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qwenpaw.app import task_store
from qwenpaw.app.routers import console as console_mod
from qwenpaw.app.task_tracker import TaskTracker
from qwenpaw.constant import DEFAULT_STREAM_TASK_TIMEOUT_SECONDS


@pytest.fixture(autouse=True)
def _isolated_task_store(tmp_path, monkeypatch):
    monkeypatch.setattr(
        task_store,
        "_TASKS_PATH",
        tmp_path / "background_tasks.json",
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


def _seed(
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
    asyncio.run(task_store.create_task(record))
    return record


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
    assert record["timeout_s"] == DEFAULT_STREAM_TASK_TIMEOUT_SECONDS
    assert record["state"] in {
        task_store.STATE_RUNNING,
        task_store.STATE_COMPLETED,
    }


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
    parent = _seed(
        "task-parent",
        state=task_store.STATE_COMPLETED,
    )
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

    _seed("task-foreign", caller_session_id="other")
    forbidden = client.post(
        "/api/console/chat/task",
        json=_chat_task_body(parent_task_id="task-foreign"),
    )
    assert forbidden.status_code == 403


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
