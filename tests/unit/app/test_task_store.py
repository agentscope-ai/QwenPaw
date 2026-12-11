# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name,protected-access
"""Unit tests for qwenpaw.app.task_store.

Real file IO through a monkeypatched ``_TASKS_PATH``. Covers persistence,
caller scoping, the exactly-once notification claim, restart
reconciliation, retention, and the record cap.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from qwenpaw.app import task_store

pytestmark = [
    pytest.mark.unit,
    pytest.mark.p0,
]


@pytest.fixture
def store_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "background_tasks.json"
    monkeypatch.setattr(task_store, "_TASKS_PATH", target)
    return target


def _record(task_id: str, **overrides: object) -> dict[str, Any]:
    now = time.time()
    record: dict[str, Any] = {
        "task_id": task_id,
        "status": "running",
        "result_status": None,
        "caller_session_id": "session-1",
        "caller_agent_id": "agent-1",
        "caller_user_id": "user-1",
        "caller_channel": "console",
        "target_session_id": "target-1",
        "title": task_id,
        "created_at": now,
        "started_at": now,
        "finished_at": None,
        "timeout_s": 600,
        "client_request_id": None,
        "notified_at": None,
        "result": None,
    }
    record.update(overrides)
    return record


@pytest.mark.asyncio
async def test_create_task_persists_newest_first(store_path: Path):
    await task_store.create_task(_record("task-a"))
    await task_store.create_task(_record("task-b"))

    assert json.loads(store_path.read_text(encoding="utf-8"))[0][
        "task_id"
    ] == ("task-b")
    assert (await task_store.get_task("task-a"))["task_id"] == "task-a"
    assert await task_store.get_task("missing") is None


@pytest.mark.asyncio
async def test_list_tasks_filters_by_caller_status_and_limit(store_path):
    await task_store.create_task(_record("task-a", caller_session_id="s1"))
    await task_store.create_task(_record("task-b", caller_session_id="s2"))
    await task_store.create_task(
        _record("task-c", caller_session_id="s1", status="finished"),
    )

    by_caller = await task_store.list_tasks(caller_session_id="s1")
    assert [item["task_id"] for item in by_caller] == ["task-c", "task-a"]

    finished = await task_store.list_tasks(status="finished")
    assert [item["task_id"] for item in finished] == ["task-c"]

    assert len(await task_store.list_tasks(limit=1)) == 1


@pytest.mark.asyncio
async def test_update_task_merges_and_reports_missing(store_path):
    await task_store.create_task(_record("task-a"))

    updated = await task_store.update_task(
        "task-a",
        status="finished",
        result_status="completed",
    )
    assert updated["status"] == "finished"
    assert updated["result_status"] == "completed"
    assert await task_store.update_task("missing", status="finished") is None


@pytest.mark.asyncio
async def test_mark_notified_is_exactly_once(store_path):
    await task_store.create_task(_record("task-a", status="finished"))

    assert await task_store.mark_notified("task-a") is True
    assert await task_store.mark_notified("task-a") is False
    assert (await task_store.get_task("task-a"))["notified_at"] is not None

    # A claimed record can be released for a later retry.
    await task_store.update_task("task-a", notified_at=None)
    assert await task_store.mark_notified("task-a") is True


@pytest.mark.asyncio
async def test_find_by_client_request_is_scoped_to_caller(store_path):
    await task_store.create_task(
        _record(
            "task-a",
            caller_session_id="s1",
            client_request_id="req-1",
        ),
    )

    found = await task_store.find_by_client_request(
        caller_session_id="s1",
        client_request_id="req-1",
    )
    assert found["task_id"] == "task-a"
    assert (
        await task_store.find_by_client_request(
            caller_session_id="s2",
            client_request_id="req-1",
        )
        is None
    )
    assert (
        await task_store.find_by_client_request(
            caller_session_id="s1",
            client_request_id="",
        )
        is None
    )


@pytest.mark.asyncio
async def test_reconcile_running_marks_orphans_failed(store_path):
    await task_store.create_task(_record("task-a", status="running"))
    await task_store.create_task(
        _record("task-b", status="finished", result_status="completed"),
    )

    assert await task_store.reconcile_running("restarted") == 1

    failed = await task_store.get_task("task-a")
    assert failed["status"] == "finished"
    assert failed["result_status"] == "failed"
    assert failed["result"]["error"]["message"] == "restarted"
    assert (await task_store.get_task("task-b"))[
        "result_status"
    ] == "completed"


@pytest.mark.asyncio
async def test_purge_expired_keeps_running_and_recent(store_path):
    old = time.time() - 10 * 24 * 3600
    await task_store.create_task(
        _record("old", status="finished", finished_at=old),
    )
    await task_store.create_task(
        _record("recent", status="finished", finished_at=time.time()),
    )
    await task_store.create_task(_record("running", status="running"))

    assert await task_store.purge_expired() == 1
    remaining = {item["task_id"] for item in await task_store.list_tasks()}
    assert remaining == {"recent", "running"}


@pytest.mark.asyncio
async def test_trim_keeps_running_tasks_and_drops_oldest_finished(
    store_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(task_store, "_MAX_TASKS", 2)
    await task_store.create_task(_record("finished-1", status="finished"))
    await task_store.create_task(_record("running-1", status="running"))
    await task_store.create_task(_record("finished-2", status="finished"))

    remaining = {item["task_id"] for item in await task_store.list_tasks()}
    assert "running-1" in remaining
    assert len(remaining) == 2
