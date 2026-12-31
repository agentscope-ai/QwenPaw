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
        notify=True,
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

    records, _ = await task_store.list_tasks()
    assert [r["task_id"] for r in records] == ["task-b", "task-a"]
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
    artifact = task_artifacts.artifact_dir("finished-1")
    artifact.mkdir(parents=True)
    await task_store.create_task(running)
    await task_store.create_task(finished_2)
    assert not artifact.exists()

    remaining, _ = await task_store.list_tasks()
    assert {item["task_id"] for item in remaining} == {
        "running-1",
        "finished-2",
    }


@pytest.mark.asyncio
async def test_overflow_retires_tasks_as_they_finish(store_path, monkeypatch):
    monkeypatch.setattr(task_store, "_MAX_TASKS", 1)
    await task_store.create_task(_record("a"))
    await task_store.create_task(_record("b", metadata={"value": True}))
    await task_store.update_task("b", metadata={"value": 1})
    assert type((await task_store.get_task("b"))["metadata"]["value"]) is int
    await task_store.transition_task("a", to_state=task_store.STATE_COMPLETED)
    assert await task_store.get_task("a") is None
    assert await task_store.get_task("b")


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
    stored, _ = await task_store.list_tasks()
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
@pytest.mark.parametrize("damaged", [False, True])
async def test_legacy_import_is_atomic_and_never_replays(
    store_path,
    monkeypatch,
    damaged,
):
    old = _record("legacy", state=task_store.STATE_COMPLETED)
    old.pop("notify")
    old["finished_at"] = 1
    rows = [old, {"missing": "id"}] if damaged else [old]
    store_path.write_text(json.dumps(rows), encoding="utf-8")
    with monkeypatch.context() as patch:

        def fail(*_args):
            raise OSError("full disk")

        patch.setattr(task_store, "_write", fail)
        with pytest.raises(OSError, match="full disk"):
            await task_store.get_task("legacy")
    assert json.loads(store_path.read_text(encoding="utf-8")) == rows
    assert (await task_store.get_task("legacy"))["notify"] is False
    assert not store_path.exists()
    if sys.platform != "win32":
        assert task_store._database_path().stat().st_mode & 0o077 == 0
    if damaged:
        [saved] = store_path.parent.glob("*.corrupt-*")
        assert json.loads(saved.read_text(encoding="utf-8")) == rows
    # Even a restored backup must never import over an existing database.
    store_path.write_text(json.dumps([old]), encoding="utf-8")
    assert await task_store.purge_expired() == 1
    assert await task_store.get_task("legacy") is None
    assert json.loads(store_path.read_text(encoding="utf-8")) == [old]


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


@pytest.mark.asyncio
async def test_restart_retries_only_claims_that_never_started(store_path):
    for key in ("claimed", "started"):
        await task_store.create_task(
            _record(key, state=task_store.STATE_COMPLETED),
        )
    assert await task_store.mark_notified("claimed")
    assert not await task_store.mark_wake_started(["claimed", "started"])
    assert await task_store.mark_notified("started")
    assert await task_store.mark_wake_started(["started"])
    assert not await task_store.mark_wake_started(["started"])
    await task_store.reconcile_running()
    assert [r["task_id"] for r in await task_store.list_notifiable()] == [
        "claimed",
    ]


@pytest.mark.asyncio
async def test_v2_import_preserves_only_unclaimed_console_reports(store_path):
    # Only a user-owned v2 task with an explicit unclaimed report may wake.
    v2 = {
        "task_id": "pending-v2",
        "notify_policy": "user",
        "state": "completed",
        "finished_at": time.time(),
        "caller_agent_id": "agent",
        "caller_session_id": "session",
        "caller_user_id": "user",
        "caller_channel": "console",
        "notified_at": None,
    }

    store_path.write_text(
        json.dumps(
            [
                v2,
                {**v2, "task_id": "internal-v2", "notify_policy": "none"},
                {
                    **{k: v for k, v in v2.items() if k != "notify_policy"},
                    "task_id": "unclassified",
                },
                {**v2, "task_id": "sent-v2", "notified_at": 1.0},
                {**v2, "task_id": "anonymous", "caller_user_id": None},
                {**v2, "task_id": "external", "caller_channel": "web"},
            ],
        ),
        encoding="utf-8",
    )
    await task_store.reconcile_running()
    assert (await task_store.get_task("sent-v2"))["notified_at"] == 1.0
    (pending,) = await task_store.list_notifiable()
    assert pending["task_id"] == "pending-v2"
    assert pending["follow_up"] and pending["auto_report"]


@pytest.mark.asyncio
async def test_notification_and_continuation_have_separate_claims(store_path):
    item = _record(
        "both",
        source="agent",
        caller_chat_id="chat",
        caller_user_id="user",
        caller_channel="console",
        target_agent_id="worker",
        inject=True,
    )
    await task_store.create_task(item)
    assert await task_store.set_task_follow_up("both", item, True)
    await task_store.transition_task("both", to_state="completed")
    stored = await task_store.get_task("both")
    view = task_store.task_view(stored)
    assert view["notify"] and view["follow_up"] and view["inject"]
    # The follow-up itself carries this result, so a second copy must not
    # enter the next model step through the passive inbox.
    assert not await task_store.can_apply_result(stored)
    assert await task_store.mark_notified("both")
    assert await task_store.mark_wake_started(["both"])
    assert await task_store.mark_notified("both", follow_up=True)
    await task_store.reconcile_running()
    (pending,) = await task_store.list_notifiable()
    assert pending["follow_up"]
    assert not pending["notify"] and not pending["inject"]
    assert await task_store.mark_notified("both", follow_up=True)
    assert await task_store.mark_wake_started(["both"], follow_up=True)
    await task_store.reconcile_running()
    assert not await task_store.list_notifiable()


@pytest.mark.asyncio
async def test_inject_is_scoped_to_the_original_caller_and_parent(store_path):
    await task_store.create_task(_record("parent", notify=False))
    child = _record(
        "child",
        inject=True,
        notify=False,
        source="agent",
        state=task_store.STATE_COMPLETED,
        caller_chat_id="original",
        caller_user_id="u",
        caller_channel="console",
        parent_task_id="parent",
        target_agent_id="B",
        client_request_id="send-1",
    )
    await task_store.create_task(child)
    assert await task_store.can_apply_result(child)
    assert await task_store.can_delegate("child", "parent")
    assert not await task_store.can_delegate(
        "child",
        "parent",
        require_running=True,
    )
    for field in (
        "caller_agent_id",
        "caller_chat_id",
        "caller_user_id",
        "caller_channel",
    ):
        other = {**child, field: "other", "task_id": field}
        assert (await task_store.create_task(other))[1]
        page, _ = await task_store.list_tasks(caller=other)
        assert page == [other]
    assert await task_store.pending_agent_results(child) == [child]
    await task_store.transition_task(
        "parent",
        to_state=task_store.STATE_CANCELLED,
    )
    assert not await task_store.can_apply_result(child)
    assert not await task_store.pending_agent_results(child)
    assert not await task_store.list_notifiable()
    with pytest.raises(task_store.InactiveParentError):
        await task_store.create_task(
            {**child, "task_id": "late", "client_request_id": "send-2"},
        )
    assert await task_store.get_task("late") is None


@pytest.mark.asyncio
async def test_agent_wait_observes_pending_input_or_idle_report(store_path):
    from qwenpaw.app import task_runtime
    from qwenpaw.app.sessions.runtime import RunRequest, SessionRuntime
    from qwenpaw.runtime.session_input import (
        ExternalNotice,
        InputReceipt,
        InputSource,
        SessionInput,
        UserInput,
    )
    from qwenpaw.runtime.steer import RunInbox

    owner = dict(
        caller_session_id="session-1",
        caller_agent_id="agent-1",
        caller_chat_id="chat",
        caller_user_id="u",
        caller_channel="console",
    )
    session = SessionRuntime("chat", None, None)
    inbox = RunInbox()
    inbox.agent_input = session.pending_agent_input

    async def poll():
        return await task_runtime.wait_for_tasks(
            None,
            "session-1",
            "all",
            0,
            owner,
            inbox,
        )

    for channel in ("subscription", "agent"):
        envelope = SessionInput(
            session_id="chat",
            source=InputSource(
                channel=channel,
                actor="A",
                sender="A",
                conversation="s",
            ),
            payload=ExternalNotice(topic="update", data="ready"),
        )
        request = RunRequest(None, None, None, envelope=envelope)
        request.receipt = InputReceipt(
            session_id="chat",
            input_id=envelope.input_id,
            disposition="accepted_pending",
        )
        session.pending.append(request)
        if channel == "subscription":
            assert (await poll())["timed_out"]

    assert (await poll())["activity"] == "message"
    assert request.receipt.status == "pending"
    request.receipt.status = "applied"
    assert (await poll())["timed_out"]
    follow_up = RunRequest(
        None,
        None,
        None,
        envelope=envelope.model_copy(
            update={"payload": UserInput(messages=())},
        ),
    )
    follow_up.receipt = InputReceipt(
        session_id="chat",
        input_id="next",
        disposition="followup_queued",
    )
    session.pending.append(follow_up)
    assert (await poll())["activity"] == "follow_up"
    follow_up.envelope.source = InputSource(
        channel="subscription",
        actor="system:jobs",
        sender="job.completed",
        conversation="s",
    )
    assert (await poll())["activity"] == "follow_up"
    assert session.take_next_run() is follow_up
    for name, private in (("slides", False), ("review", True)):
        await task_store.create_task(
            _record(
                name,
                **owner,
                source="agent",
                inject=True,
                notify=False,
                target_agent_id="A",
                auto_report=True,
                private_review=private,
            ),
        )
        await task_store.transition_task(
            name,
            to_state="completed",
            result_summary="ready",
        )
    assert [item["task_id"] for item in (await poll())["tasks"]] == ["slides"]
    await task_store.update_task("slides", follow_up=True)
    assert (await poll())["tasks"][0]["result_summary"] == "ready"
    await task_store.mark_applied(["slides"], collected=True)
    assert (await poll())["timed_out"]
    await task_store.create_task(
        _record(
            "manual",
            **owner,
            source="agent",
            inject=True,
            target_agent_id="A",
            notify=False,
        ),
    )
    assert await task_store.set_task_follow_up("manual", owner, True)
    await task_store.transition_task("manual", to_state="completed")
    assert (await poll())["activity"] == "follow_up"
    assert not (await task_store.get_task("manual")).get("collected_at")


@pytest.mark.asyncio
async def test_directed_wait_ignores_old_and_unrelated_messages(store_path):
    from qwenpaw.app import task_runtime
    from qwenpaw.app.sessions.runtime import RunRequest, SessionRuntime
    from qwenpaw.runtime.session_input import (
        ExternalNotice,
        InputReceipt,
        InputSource,
        SessionInput,
    )
    from qwenpaw.runtime.steer import RunInbox

    session = SessionRuntime("chat", None, None)
    inbox = RunInbox()
    inbox.agent_input = session.pending_agent_input
    await task_store.create_task(_record("ppt"))

    def offer(task_id, sequence):
        envelope = SessionInput(
            session_id="chat",
            source=InputSource(
                channel="agent",
                account=task_id,
                actor="A",
                sender="A",
                conversation="s",
            ),
            payload=ExternalNotice(topic="progress", data="draft"),
        )
        work = RunRequest(None, None, None, envelope=envelope)
        work.receipt = InputReceipt(
            session_id="chat",
            input_id=envelope.input_id,
            disposition="accepted_pending",
            sequence=sequence,
        )
        session.pending.append(work)

    offer("ppt", 1)
    after = inbox.agent_input("ppt").sequence

    async def poll():
        return await task_runtime.wait_for_tasks(
            ["ppt"],
            "session-1",
            "all",
            0,
            inbox=inbox,
            after=after,
        )

    offer("quote", 2)
    assert (await poll())["timed_out"]
    # A fast reply may already be in the queue before the first poll.
    offer("ppt", 3)
    assert (await poll())["activity"] == "message"
    assert all(item.receipt.status == "pending" for item in session.pending)
    await task_store.transition_task("ppt", to_state="cancelled")
    assert (await poll())["tasks"][0]["state"] == "cancelled"
