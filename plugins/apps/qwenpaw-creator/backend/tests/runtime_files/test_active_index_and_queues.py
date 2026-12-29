# -*- coding: utf-8 -*-
"""Active-index and terminal-align-queue contracts for startup recovery."""

from __future__ import annotations

import json
from pathlib import Path

from domain.enums import (
    SpecialistRole,
    SpecialistRunStatus,
    TaskKind,
    TaskStatus,
)
from services.runtime_files.execution_models import (
    SpecialistRunRecord,
    TaskRecord,
)
from services.runtime_files.execution_store import ProjectExecutionStore
from services.runtime_files.models import ReviewPolicy

PROJECT_ID = "project-1"
ROUND_ID = "round-1"
RUN_ID = "run-1"


def _store(tmp_path: Path) -> ProjectExecutionStore:
    project_root = tmp_path / PROJECT_ID
    project_root.mkdir()
    (project_root / "project.json").write_text("{}\n", encoding="utf-8")
    return ProjectExecutionStore(tmp_path)


def _task(task_id: str = "task-1") -> TaskRecord:
    return TaskRecord(
        task_id=task_id,
        project_id=PROJECT_ID,
        round_id=ROUND_ID,
        run_id=RUN_ID,
        kind=TaskKind.COMPOSE,
        request_fingerprint="sha256:request",
        input_generation=3,
        input_etag="sha256:input",
        input_refs=["project://script"],
        caused_by_request_id="request-1",
        caused_by_message_id="message-1",
        caused_by_message_seq=7,
        review_policy=ReviewPolicy.REQUIRE_REVIEW,
    )


def _run() -> SpecialistRunRecord:
    return SpecialistRunRecord(
        run_id=RUN_ID,
        project_id=PROJECT_ID,
        round_id=ROUND_ID,
        role=SpecialistRole.VISUAL_DEVELOPMENT,
        target_refs=["project://script"],
        input_generation=3,
        input_etag="sha256:input",
        caused_by_request_id="request-1",
        caused_by_message_id="message-1",
        caused_by_message_seq=7,
        review_policy=ReviewPolicy.REQUIRE_REVIEW,
    )


def _index(tmp_path: Path, name: str) -> dict:
    path = tmp_path / PROJECT_ID / "runtime" / name
    return json.loads(path.read_text(encoding="utf-8"))


def test_list_active_tasks_tracks_lifecycle(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.create_specialist_run(_run())
    store.create_task(_task())
    assert [t.task_id for t in store.list_active_tasks(PROJECT_ID)] == [
        "task-1",
    ]
    assert _index(tmp_path, "tasks/.task-index.json")["directory_count"] == 1

    store.transition_task(
        PROJECT_ID,
        "task-1",
        expected_status=TaskStatus.QUEUED,
        status=TaskStatus.RUNNING,
    )
    store.transition_task(
        PROJECT_ID,
        "task-1",
        expected_status=TaskStatus.RUNNING,
        status=TaskStatus.FAILED,
    )
    assert store.list_active_tasks(PROJECT_ID) == []
    assert _index(tmp_path, "tasks/.task-index.json")["active"] == []


def test_reopened_failed_task_rejoins_active(tmp_path: Path) -> None:
    """A FAILED -> QUEUED reopen must re-enter the active index (B1)."""

    store = _store(tmp_path)
    store.create_specialist_run(_run())
    store.create_task(_task())
    store.transition_task(
        PROJECT_ID,
        "task-1",
        expected_status=TaskStatus.QUEUED,
        status=TaskStatus.RUNNING,
    )
    store.transition_task(
        PROJECT_ID,
        "task-1",
        expected_status=TaskStatus.RUNNING,
        status=TaskStatus.FAILED,
    )
    store.transition_task(
        PROJECT_ID,
        "task-1",
        expected_status=TaskStatus.FAILED,
        status=TaskStatus.QUEUED,
    )
    assert [t.task_id for t in store.list_active_tasks(PROJECT_ID)] == [
        "task-1",
    ]


def test_terminal_align_queue_lifecycle(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.create_specialist_run(_run())
    store.create_task(_task())
    store.transition_task(
        PROJECT_ID,
        "task-1",
        expected_status=TaskStatus.QUEUED,
        status=TaskStatus.FAILED,
    )
    queue = tmp_path / PROJECT_ID / "runtime" / ".terminal-align-queue.json"
    r2v_queue = (
        tmp_path / PROJECT_ID / "runtime" / ".r2v-terminal-align-queue.json"
    )
    assert "task-1" in json.loads(queue.read_text())["task_ids"]
    assert "task-1" in json.loads(r2v_queue.read_text())["task_ids"]

    # drain reads without deleting; remove drops only handled ids.
    assert store.drain_terminal_align_queue(PROJECT_ID) == ["task-1"]
    assert queue.exists()
    store.remove_from_terminal_align_queue(PROJECT_ID, ["task-1"])
    assert not queue.exists()
    store.reset_terminal_align_queue(PROJECT_ID)
    assert json.loads(queue.read_text())["task_ids"] == []


def test_list_active_specialist_runs_tracks_terminal(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.create_specialist_run(_run())
    runs = store.list_active_specialist_runs(PROJECT_ID)
    assert [r.run_id for r in runs] == [RUN_ID]
    store.transition_specialist_run(
        PROJECT_ID,
        RUN_ID,
        expected_status=SpecialistRunStatus.QUEUED,
        status=SpecialistRunStatus.CANCELLED,
    )
    assert store.list_active_specialist_runs(PROJECT_ID) == []
