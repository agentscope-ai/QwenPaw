# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name,protected-access
"""Unit tests for qwenpaw.app.task_store.

Real file IO through a monkeypatched ``_TASKS_PATH``. Covers persistence,
caller/state/parent scoping, cursor pagination, the idempotency key, the
terminal CAS, exactly-once notification claims, restart reconciliation,
retention, and the record cap.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from qwenpaw.app import task_artifacts, task_store

pytestmark = [
    pytest.mark.unit,
    pytest.mark.p0,
]


@pytest.fixture
def store_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "background_tasks.json"
    monkeypatch.setattr(task_store, "_TASKS_PATH", target)
    monkeypatch.setattr(
        task_artifacts,
        "_ARTIFACTS_DIR",
        tmp_path / "task_artifacts",
    )
    return target


def _record(task_id: str, **overrides: Any) -> dict[str, Any]:
    record = task_store.new_task_record(
        task_id=task_id,
        caller_session_id="session-1",
        caller_agent_id="agent-1",
        target_session_id="target-1",
        title=task_id,
        notify_policy=task_store.NOTIFY_POLICY_USER,
    )
    record.update(overrides)
    return record


@pytest.mark.asyncio
async def test_create_persists_newest_first(store_path: Path):
    first = _record("task-a")
    first["created_at"] = 100.0
    second = _record("task-b")
    second["created_at"] = 200.0

    assert (await task_store.create_task(first))[1] is True
    assert (await task_store.create_task(second))[1] is True

    assert json.loads(store_path.read_text(encoding="utf-8"))[0][
        "task_id"
    ] == ("task-b")
    stored = await task_store.get_task("task-a")
    assert stored is not None
    assert stored["state"] == task_store.STATE_RUNNING
    assert "status" not in stored
    assert "result_status" not in stored
    assert await task_store.get_task("missing") is None
    assert task_store._lock_path() == store_path.with_name(
        store_path.name + ".lock",
    )


@pytest.mark.asyncio
async def test_get_tasks_reads_existing_records_in_one_pass(
    store_path: Path,
):
    await task_store.create_task(_record("task-a"))
    await task_store.create_task(_record("task-b"))

    found = await task_store.get_tasks(
        ["task-b", "missing", "task-a", "task-b"],
    )
    assert set(found) == {"task-a", "task-b"}
    assert found["task-b"]["task_id"] == "task-b"
    assert await task_store.get_tasks([]) == {}


@pytest.mark.asyncio
async def test_create_task_enforces_idempotency_key(store_path: Path):
    first = _record(
        "task-a",
        caller_session_id="s1",
        client_request_id="req-1",
    )
    created, was_created = await task_store.create_task(first)
    assert was_created is True
    assert created["task_id"] == "task-a"

    duplicate = _record(
        "task-b",
        caller_session_id="s1",
        client_request_id="req-1",
    )
    existing, was_created = await task_store.create_task(duplicate)
    assert was_created is False
    assert existing["task_id"] == "task-a"

    other_caller = _record(
        "task-c",
        caller_session_id="s2",
        client_request_id="req-1",
    )
    _, was_created = await task_store.create_task(other_caller)
    assert was_created is True

    assert (
        await task_store.find_by_client_request(
            caller_session_id="s1",
            client_request_id="req-1",
        )
        == first
    )
    assert (
        await task_store.find_by_client_request(
            caller_session_id="s2",
            client_request_id="req-1",
        )
    )["task_id"] == "task-c"
    assert (
        await task_store.find_by_client_request(
            caller_session_id="s1",
            client_request_id="",
        )
        is None
    )


@pytest.mark.asyncio
async def test_list_tasks_filters_owner_state_parent_and_root(
    store_path: Path,
):
    await task_store.create_task(
        _record("task-a", caller_session_id="s1"),
    )
    await task_store.create_task(
        _record("task-b", caller_session_id="s2"),
    )
    await task_store.create_task(
        _record(
            "task-c",
            caller_session_id="s1",
            state=task_store.STATE_COMPLETED,
        ),
    )
    await task_store.create_task(
        _record(
            "task-d",
            caller_session_id="s1",
            parent_task_id="task-a",
            root_task_id="task-a",
            depth=1,
        ),
    )

    by_caller, _ = await task_store.list_tasks(caller_session_id="s1")
    assert {item["task_id"] for item in by_caller} == {
        "task-a",
        "task-c",
        "task-d",
    }

    by_state, _ = await task_store.list_tasks(
        state=task_store.STATE_COMPLETED,
    )
    assert [item["task_id"] for item in by_state] == ["task-c"]

    by_parent, _ = await task_store.list_tasks(parent_task_id="task-a")
    assert [item["task_id"] for item in by_parent] == ["task-d"]

    by_root, _ = await task_store.list_tasks(root_task_id="task-a")
    assert {item["task_id"] for item in by_root} == {"task-a", "task-d"}


@pytest.mark.asyncio
async def test_list_tasks_cursor_pagination_has_no_duplicates(
    store_path: Path,
):
    for index, task_id in enumerate(
        ["task-a", "task-b", "task-c", "task-d", "task-e"],
        start=1,
    ):
        record = _record(task_id)
        record["created_at"] = float(index * 100)
        await task_store.create_task(record)

    page, cursor = await task_store.list_tasks(limit=2)
    assert [item["task_id"] for item in page] == ["task-e", "task-d"]
    assert cursor is not None

    page, cursor = await task_store.list_tasks(limit=2, cursor=cursor)
    assert [item["task_id"] for item in page] == ["task-c", "task-b"]
    assert cursor is not None

    page, cursor = await task_store.list_tasks(limit=2, cursor=cursor)
    assert [item["task_id"] for item in page] == ["task-a"]
    assert cursor is None

    empty, cursor = await task_store.list_tasks(limit=0)
    assert empty == []
    assert cursor is None


@pytest.mark.asyncio
async def test_list_tasks_rejects_invalid_cursor(store_path: Path):
    with pytest.raises(ValueError):
        await task_store.list_tasks(cursor="not-a-cursor")


@pytest.mark.asyncio
async def test_transition_task_is_compare_and_set(store_path: Path):
    await task_store.create_task(_record("task-a"))

    completed, changed = await task_store.transition_task(
        "task-a",
        to_state=task_store.STATE_COMPLETED,
        result={"status": "completed"},
    )
    assert changed is True
    assert completed is not None
    assert completed["state"] == task_store.STATE_COMPLETED
    assert completed["finished_at"] is not None
    assert completed["result"] == {"status": "completed"}

    current, changed = await task_store.transition_task(
        "task-a",
        to_state=task_store.STATE_CANCELLED,
        result={"status": "failed"},
    )
    assert changed is False
    assert current is not None
    assert current["state"] == task_store.STATE_COMPLETED
    assert current["result"] == {"status": "completed"}

    missing, changed = await task_store.transition_task(
        "missing",
        to_state=task_store.STATE_FAILED,
    )
    assert missing is None
    assert changed is False

    with pytest.raises(ValueError):
        await task_store.transition_task(
            "task-a",
            to_state=task_store.STATE_RUNNING,
        )


@pytest.mark.asyncio
async def test_completion_and_cancellation_race_has_one_winner(
    store_path: Path,
):
    await task_store.create_task(_record("task-a"))

    completed, cancelled = await asyncio.gather(
        task_store.transition_task(
            "task-a",
            to_state=task_store.STATE_COMPLETED,
            result={"status": "completed", "output": []},
        ),
        task_store.transition_task(
            "task-a",
            to_state=task_store.STATE_CANCELLED,
            result={"status": "failed", "error": {"message": "cancelled"}},
        ),
    )

    # Exactly one terminal write wins; the loser sees the winner's record.
    assert [completed[1], cancelled[1]].count(True) == 1
    record = await task_store.get_task("task-a")
    assert record["state"] in {
        task_store.STATE_COMPLETED,
        task_store.STATE_CANCELLED,
    }
    loser = cancelled[0] if completed[1] else completed[0]
    assert loser is not None
    assert loser["state"] == record["state"]


@pytest.mark.asyncio
async def test_mutations_wait_for_another_process_lock(store_path: Path):
    lock_path = store_path.with_name(store_path.name + ".lock")
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import time\n"
                "from filelock import FileLock\n"
                f"lock = FileLock({str(lock_path)!r})\n"
                "lock.acquire()\n"
                "print('locked', flush=True)\n"
                "time.sleep(1.2)\n"
            ),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        started = time.monotonic()
        created, is_new = await task_store.create_task(_record("task-a"))
        assert created["task_id"] == "task-a"
        assert is_new is True
        # The writer had to wait for the other process to release.
        assert time.monotonic() - started >= 0.3
    finally:
        holder.kill()
        holder.wait()


def test_is_notifiable_record_only_accepts_user_policy():
    assert (
        task_store.is_notifiable_record(
            {"notify_policy": task_store.NOTIFY_POLICY_USER},
        )
        is True
    )
    assert (
        task_store.is_notifiable_record(
            {"notify_policy": task_store.NOTIFY_POLICY_NONE},
        )
        is False
    )
    assert task_store.is_notifiable_record({}) is False


def test_new_task_record_notify_policy_defaults_to_none():
    default_record = task_store.new_task_record(task_id="task-default")
    assert default_record["notify_policy"] == task_store.NOTIFY_POLICY_NONE

    user_record = task_store.new_task_record(
        task_id="task-user",
        notify_policy=task_store.NOTIFY_POLICY_USER,
    )
    assert user_record["notify_policy"] == task_store.NOTIFY_POLICY_USER

    with pytest.raises(ValueError, match="notify_policy"):
        task_store.new_task_record(
            task_id="task-bad",
            notify_policy="auto",
        )


@pytest.mark.asyncio
async def test_mark_notified_is_exactly_once(store_path: Path):
    await task_store.create_task(
        _record("task-a", state=task_store.STATE_COMPLETED),
    )
    await task_store.create_task(_record("task-b"))

    assert await task_store.mark_notified("task-a") is True
    assert await task_store.mark_notified("task-a") is False
    assert (await task_store.get_task("task-a"))["notified_at"] is not None
    assert await task_store.mark_notified("task-b") is False

    assert await task_store.release_notification("task-a") is True
    assert await task_store.mark_notified("task-a") is True


@pytest.mark.asyncio
async def test_list_notifiable_returns_unclaimed_terminal_records(
    store_path: Path,
):
    await task_store.create_task(
        _record("done", state=task_store.STATE_COMPLETED),
    )
    await task_store.create_task(
        _record("failed", state=task_store.STATE_FAILED),
    )
    await task_store.create_task(_record("running"))
    await task_store.create_task(
        _record(
            "claimed",
            state=task_store.STATE_COMPLETED,
            notified_at=1.0,
        ),
    )
    await task_store.create_task(
        _record(
            "callerless",
            state=task_store.STATE_COMPLETED,
            caller_session_id=None,
        ),
    )
    await task_store.create_task(
        _record(
            "other",
            state=task_store.STATE_CANCELLED,
            caller_session_id="session-2",
        ),
    )

    pending = await task_store.list_notifiable()
    assert [item["task_id"] for item in pending] == [
        "other",
        "failed",
        "done",
    ]

    scoped = await task_store.list_notifiable(caller_session_id="session-2")
    assert [item["task_id"] for item in scoped] == ["other"]

    limited = await task_store.list_notifiable(limit=1)
    assert [item["task_id"] for item in limited] == ["other"]

    unlimited = await task_store.list_notifiable(limit=None)
    assert [item["task_id"] for item in unlimited] == [
        "other",
        "failed",
        "done",
    ]


@pytest.mark.asyncio
async def test_list_notifiable_limit_none_returns_all_retained_records(
    store_path: Path,
):
    records = []
    for index in range(505):
        record = _record(f"done-{index}", state=task_store.STATE_COMPLETED)
        record["created_at"] = float(index)
        records.append(record)
    store_path.write_text(json.dumps(records), encoding="utf-8")

    # The default 500-record window hides the oldest pending records, and
    # limit=None is how the delivery sweep asks for every retained record.
    default_window = await task_store.list_notifiable()
    assert len(default_window) == 500
    assert "done-0" not in {item["task_id"] for item in default_window}

    unlimited = await task_store.list_notifiable(limit=None)
    assert len(unlimited) == 505
    assert unlimited[-1]["task_id"] == "done-0"


@pytest.mark.asyncio
async def test_list_notifiable_skips_none_and_legacy_records(
    store_path: Path,
):
    await task_store.create_task(
        _record("user-task", state=task_store.STATE_COMPLETED),
    )
    await task_store.create_task(
        _record(
            "internal-task",
            state=task_store.STATE_COMPLETED,
            notify_policy=task_store.NOTIFY_POLICY_NONE,
        ),
    )
    legacy = _record("legacy-task", state=task_store.STATE_COMPLETED)
    legacy.pop("notify_policy")
    await task_store.create_task(legacy)

    pending = await task_store.list_notifiable()
    assert [item["task_id"] for item in pending] == ["user-task"]

    assert await task_store.mark_notified("internal-task") is False
    assert await task_store.mark_notified("legacy-task") is False
    assert (await task_store.get_task("internal-task"))["notified_at"] is None
    assert (await task_store.get_task("legacy-task"))["notified_at"] is None
    assert await task_store.mark_notified("user-task") is True


@pytest.mark.asyncio
async def test_reconcile_running_marks_only_orphans(store_path: Path):
    await task_store.create_task(_record("task-a"))
    await task_store.create_task(
        _record("task-b", state=task_store.STATE_COMPLETED),
    )

    assert await task_store.reconcile_running("restarted") == 1

    failed = await task_store.get_task("task-a")
    assert failed is not None
    assert failed["state"] == task_store.STATE_FAILED
    assert failed["result"]["error"]["message"] == "restarted"
    assert failed["error"]["message"] == "restarted"
    assert "result_status" not in failed

    untouched = await task_store.get_task("task-b")
    assert untouched is not None
    assert untouched["state"] == task_store.STATE_COMPLETED


@pytest.mark.asyncio
async def test_purge_expired_keeps_running_and_recent(store_path: Path):
    old = time.time() - 10 * 24 * 3600
    await task_store.create_task(
        _record(
            "old",
            state=task_store.STATE_COMPLETED,
            finished_at=old,
        ),
    )
    await task_store.create_task(
        _record(
            "recent",
            state=task_store.STATE_COMPLETED,
            finished_at=time.time(),
        ),
    )
    await task_store.create_task(_record("running"))

    assert await task_store.purge_expired() == 1
    remaining, _ = await task_store.list_tasks()
    assert {item["task_id"] for item in remaining} == {
        "recent",
        "running",
    }


@pytest.mark.asyncio
async def test_trim_keeps_running_and_drops_oldest_terminal(
    store_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(task_store, "_MAX_TASKS", 2)
    finished_1 = _record("finished-1", state=task_store.STATE_COMPLETED)
    finished_1["created_at"] = 100.0
    running = _record("running-1")
    running["created_at"] = 200.0
    finished_2 = _record("finished-2", state=task_store.STATE_COMPLETED)
    finished_2["created_at"] = 300.0

    await task_store.create_task(finished_1)
    await task_store.create_task(running)
    await task_store.create_task(finished_2)

    remaining, _ = await task_store.list_tasks()
    assert {item["task_id"] for item in remaining} == {
        "running-1",
        "finished-2",
    }


def test_task_view_projects_legacy_status(store_path: Path):
    running = _record("task-running", metadata={"batch": "b-1"})
    view = task_store.task_view(running)
    assert view["state"] == "running"
    assert view["status"] == "running"
    assert view["metadata"] == {"batch": "b-1"}
    assert "notify_policy" not in view
    assert "result" not in view

    done = _record(
        "task-done",
        state=task_store.STATE_COMPLETED,
        result={"status": "completed", "output": []},
    )
    view = task_store.task_view(
        done,
        include_status=False,
        include_result=True,
    )
    assert "status" not in view
    assert view["state"] == "completed"
    assert view["result"] == {"status": "completed", "output": []}
    assert task_store.task_view(done)["status"] == "finished"


def test_summarize_result_extracts_text_and_error(store_path: Path):
    assert task_store.summarize_result(None) is None
    assert (
        task_store.summarize_result(
            {
                "status": "completed",
                "output": [
                    {
                        "content": [
                            {"type": "text", "text": "first"},
                            {"type": "text", "text": "second"},
                        ],
                    },
                ],
            },
        )
        == "first\nsecond"
    )
    assert (
        task_store.summarize_result(
            {"status": "failed", "error": {"message": "boom"}},
        )
        == "boom"
    )
    assert task_store.summarize_result({"status": "completed"}) == (
        "Task completed"
    )
    long_summary = task_store.summarize_result(
        {
            "status": "failed",
            "error": {"message": "x" * 100},
        },
        limit=10,
    )
    assert long_summary == "xxxxxxx..."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "corrupt_content",
    ["{not json", '{"tasks": []}'],
)
async def test_corrupt_store_is_quarantined_before_rewrite(
    store_path: Path,
    corrupt_content: str,
):
    store_path.write_text(corrupt_content, encoding="utf-8")

    created, is_new = await task_store.create_task(_record("task-a"))

    assert is_new is True
    assert created["task_id"] == "task-a"
    quarantined = sorted(
        store_path.parent.glob(f"{store_path.name}.corrupt-*"),
    )
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == corrupt_content
    stored = json.loads(store_path.read_text(encoding="utf-8"))
    assert [item["task_id"] for item in stored] == ["task-a"]


@pytest.mark.asyncio
async def test_read_quarantines_corrupt_store_without_losing_it(
    store_path: Path,
):
    store_path.write_text("{broken", encoding="utf-8")

    assert await task_store.get_task("task-a") is None
    assert not store_path.exists()
    quarantined = list(
        store_path.parent.glob(f"{store_path.name}.corrupt-*"),
    )
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == "{broken"


@pytest.mark.asyncio
async def test_save_requests_windows_replace_retry(
    store_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    calls: list[dict[str, Any]] = []
    real_write = task_store.write_json_atomic

    def spy(path, data, **kwargs):
        calls.append(kwargs)
        real_write(path, data, **kwargs)

    monkeypatch.setattr(task_store, "write_json_atomic", spy)

    await task_store.create_task(_record("task-a"))

    assert calls
    assert all(kwargs.get("retry_windows_replace") is True for kwargs in calls)


@pytest.mark.asyncio
async def test_purge_cleans_artifacts_while_holding_store_lock(
    store_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    old = _record("task-old", state=task_store.STATE_COMPLETED)
    old["finished_at"] = time.time() - 10 * 24 * 3600
    await task_store.create_task(old)
    artifacts_dir = task_artifacts._ARTIFACTS_DIR
    (artifacts_dir / "task-old").mkdir(parents=True)
    (artifacts_dir / "task-ghost").mkdir(parents=True)

    entered = threading.Event()
    release = threading.Event()
    real_delete = task_artifacts.delete_task_artifacts_sync

    def slow_delete(task_id: str) -> None:
        entered.set()
        release.wait(timeout=5.0)
        real_delete(task_id)

    monkeypatch.setattr(
        task_artifacts,
        "delete_task_artifacts_sync",
        slow_delete,
    )

    purge = asyncio.create_task(task_store.purge_expired())
    assert await asyncio.to_thread(entered.wait, 2.0)
    create = asyncio.create_task(
        task_store.create_task(_record("task-new")),
    )
    await asyncio.sleep(0.1)
    assert not create.done()
    release.set()

    assert await purge == 1
    created, is_new = await create
    assert is_new is True
    assert created["task_id"] == "task-new"
    assert not (artifacts_dir / "task-old").exists()
    assert not (artifacts_dir / "task-ghost").exists()
