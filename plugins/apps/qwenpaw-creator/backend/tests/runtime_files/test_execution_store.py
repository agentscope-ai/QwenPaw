# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=protected-access
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from domain.enums import (
    SpecialistRole,
    SpecialistRunStatus,
    TaskKind,
    TaskStatus,
)
from services.runtime_files.errors import RuntimeFileValidationError
from services.runtime_files.execution_models import (
    ContinuationState,
    ExecutionAuthorizationRecord,
    ExecutionAuthorizationStatus,
    SpecialistRunRecord,
    TaskAttemptStatus,
    TaskRecord,
)
from services.runtime_files.execution_store import (
    AuthorizationTokenConflict,
    ExecutionStateConflict,
    ExecutionStoreIntegrityError,
    ProjectExecutionStore,
)
from services.runtime_files.locking import CrossProcessFileLock
from services.runtime_files.models import ReviewPolicy
from services.runtime_files.reconciliation import (
    ORPHANED_QUEUED_RUN_GRACE,
    reconcile_orphaned_queued_runs,
    reconcile_terminal_task_runs,
)
from services.runtime_files.session_store import ProjectRuntimeSessionStore

pytestmark = pytest.mark.unit


PROJECT_ID = "project-1"
ROUND_ID = "round-1"
RUN_ID = "run-1"
REQUEST_ID = "request-1"
MESSAGE_ID = "message-1"


def _store(tmp_path: Path) -> ProjectExecutionStore:
    project_root = tmp_path / PROJECT_ID
    project_root.mkdir()
    (project_root / "project.json").write_text("{}\n", encoding="utf-8")
    return ProjectExecutionStore(tmp_path)


def _run(*, run_id: str = RUN_ID) -> SpecialistRunRecord:
    return SpecialistRunRecord(
        run_id=run_id,
        project_id=PROJECT_ID,
        round_id=ROUND_ID,
        role=SpecialistRole.VISUAL_DEVELOPMENT,
        target_refs=["project://script"],
        input_generation=3,
        input_etag="sha256:input",
        caused_by_request_id=REQUEST_ID,
        caused_by_message_id=MESSAGE_ID,
        caused_by_message_seq=7,
        review_policy=ReviewPolicy.REQUIRE_REVIEW,
    )


def _task(*, task_id: str = "task-1", run_id: str = RUN_ID) -> TaskRecord:
    return TaskRecord(
        task_id=task_id,
        project_id=PROJECT_ID,
        round_id=ROUND_ID,
        run_id=run_id,
        kind=TaskKind.COMPOSE,
        request_fingerprint="sha256:request",
        input_generation=3,
        input_etag="sha256:input",
        input_refs=["project://script"],
        caused_by_request_id=REQUEST_ID,
        caused_by_message_id=MESSAGE_ID,
        caused_by_message_seq=7,
        review_policy=ReviewPolicy.REQUIRE_REVIEW,
    )


def _authorization(**overrides) -> ExecutionAuthorizationRecord:
    record = ExecutionAuthorizationRecord(
        authorization_id="authorization-1",
        project_id=PROJECT_ID,
        round_id=ROUND_ID,
        run_id=RUN_ID,
        execution_request_id="execution-request-1",
        operation="generate_video",
        target_scope=["element:r2v-1"],
        authorization_token="secret-token",
        summary="Generate one candidate",
    )
    return record.model_copy(update=overrides) if overrides else record


def test_run_task_and_attempt_heads_use_atomic_json_and_jsonl(tmp_path):
    store = _store(tmp_path)
    store.create_specialist_run(_run())
    running = store.transition_specialist_run(
        PROJECT_ID,
        RUN_ID,
        expected_status=SpecialistRunStatus.QUEUED,
        status=SpecialistRunStatus.RUNNING_MODEL,
    )
    assert running.status is SpecialistRunStatus.RUNNING_MODEL

    store.create_task(_task())
    started = store.append_task_attempt(
        PROJECT_ID,
        "task-1",
        event_id="attempt-event-1",
        attempt_id="attempt-1",
        status="RUNNING",
        input={"prompt": "hello"},
    )
    assert started.attempt_seq == 1
    assert store.get_task(PROJECT_ID, "task-1").status is TaskStatus.RUNNING

    completed = store.append_task_attempt(
        PROJECT_ID,
        "task-1",
        event_id="attempt-event-2",
        attempt_id="attempt-1",
        status="SUCCEEDED",
        output={"assetId": "asset-1"},
    )
    assert completed.attempt_seq == 2
    final_task = store.get_task(PROJECT_ID, "task-1")
    assert final_task.status is TaskStatus.SUCCEEDED
    assert final_task.last_attempt_seq == 2
    assert final_task.result == {"assetId": "asset-1"}
    assert final_task.review_policy is ReviewPolicy.REQUIRE_REVIEW
    attempts = tmp_path / PROJECT_ID / "runtime" / "tasks" / "task-1"
    text = (attempts / "attempts.jsonl").read_text(encoding="utf-8")
    assert text.count("\n") == 2


def test_execution_write_does_not_wait_for_session_runtime_domain(tmp_path):
    store = _store(tmp_path)
    store.create_specialist_run(_run())
    sessions = ProjectRuntimeSessionStore(
        tmp_path.resolve(),
        lock_timeout_seconds=0.05,
    )

    with sessions._runtime_lock(PROJECT_ID):
        created = store.create_task(_task())

    assert created.task_id == "task-1"


def test_message_and_continuation_streams_are_ordered_and_inherit_provenance(
    tmp_path,
):
    store = _store(tmp_path)
    store.create_specialist_run(_run())
    store.transition_run(
        PROJECT_ID,
        RUN_ID,
        expected_status="QUEUED",
        status="RUNNING_MODEL",
    )
    store.create_task(_task())

    message = store.append_message(
        PROJECT_ID,
        RUN_ID,
        message_id="run-message-1",
        role="assistant",
        content_parts=[{"type": "text", "text": "working"}],
    )
    assert message.message_seq == 1
    assert message.caused_by_message_seq == 7

    waiting = store.append_continuation(
        PROJECT_ID,
        RUN_ID,
        event_id="continuation-event-1",
        continuation_id="continuation-1",
        continuation_token="opaque/token+is-not-a-path",
        state=ContinuationState.WAITING,
        task_id="task-1",
    )
    assert waiting.continuation_seq == 1
    waiting_status = store.get_run(PROJECT_ID, RUN_ID).status
    assert waiting_status is SpecialistRunStatus.WAITING_RUNTIME

    resumed = store.append_continuation(
        PROJECT_ID,
        RUN_ID,
        event_id="continuation-event-2",
        continuation_id="continuation-1",
        continuation_token="opaque/token+is-not-a-path",
        state=ContinuationState.RESUMED,
    )
    assert resumed.continuation_seq == 2
    resumed_status = store.get_run(PROJECT_ID, RUN_ID).status
    assert resumed_status is SpecialistRunStatus.RUNNING_MODEL
    assert store.get_run(PROJECT_ID, RUN_ID).last_continuation_seq == 2


def test_illegal_and_stale_state_transitions_are_rejected(tmp_path):
    store = _store(tmp_path)
    store.create_run(_run())
    with pytest.raises(ExecutionStateConflict, match="illegal"):
        store.transition_run(
            PROJECT_ID,
            RUN_ID,
            expected_status="QUEUED",
            status="SUCCEEDED",
        )

    store.transition_run(
        PROJECT_ID,
        RUN_ID,
        expected_status="QUEUED",
        status="RUNNING_MODEL",
    )
    with pytest.raises(ExecutionStateConflict, match="CAS conflict"):
        store.transition_run(
            PROJECT_ID,
            RUN_ID,
            expected_status="QUEUED",
            status="CANCELLED",
        )


def test_rejected_attempt_or_continuation_does_not_append_a_history_line(
    tmp_path,
):
    store = _store(tmp_path)
    store.create_run(_run())
    store.create_task(_task())
    runtime_root = tmp_path / PROJECT_ID / "runtime"
    store.transition_task(
        PROJECT_ID,
        "task-1",
        expected_status="QUEUED",
        status="CANCELLED",
    )
    with pytest.raises(ExecutionStateConflict, match="Task state"):
        store.append_attempt(
            PROJECT_ID,
            "task-1",
            event_id="invalid-attempt-event",
            attempt_id="invalid-attempt",
            status="RUNNING",
        )
    assert not (runtime_root / "tasks" / "task-1" / "attempts.jsonl").exists()


def test_attempt_replay_repairs_append_then_head_crash_gap(
    tmp_path,
    monkeypatch,
):
    store = _store(tmp_path)
    store.create_run(_run())
    store.create_task(_task())
    apply_head = store._apply_attempt_head_unlocked

    def crash_after_append(*_args, **_kwargs):
        raise RuntimeError("simulated crash after JSONL fsync")

    monkeypatch.setattr(
        store,
        "_apply_attempt_head_unlocked",
        crash_after_append,
    )
    with pytest.raises(RuntimeError, match="after JSONL fsync"):
        store.append_attempt(
            PROJECT_ID,
            "task-1",
            event_id="attempt-event-1",
            attempt_id="attempt-1",
            status="RUNNING",
        )
    assert store.get_task(PROJECT_ID, "task-1").last_attempt_seq == 0

    monkeypatch.setattr(store, "_apply_attempt_head_unlocked", apply_head)
    replay = store.append_attempt(
        PROJECT_ID,
        "task-1",
        event_id="attempt-event-1",
        attempt_id="attempt-1",
        status="RUNNING",
    )
    assert replay.attempt_seq == 1
    recovered = store.get_task(PROJECT_ID, "task-1")
    assert recovered.last_attempt_seq == 1
    assert len(store.list_attempts(PROJECT_ID, "task-1")) == 1


def test_authorization_decision_is_token_and_status_cas(tmp_path):
    store = _store(tmp_path)
    authorization = store.create_authorization(_authorization())
    assert authorization.status is ExecutionAuthorizationStatus.PENDING

    with pytest.raises(AuthorizationTokenConflict):
        store.decide_authorization(
            PROJECT_ID,
            authorization.authorization_id,
            authorization_token="wrong-token",
            status="REJECTED",
        )

    def decide(target: ExecutionAuthorizationStatus) -> str:
        try:
            store.decide_authorization(
                PROJECT_ID,
                authorization.authorization_id,
                authorization_token="secret-token",
                status=target,
            )
            return "won"
        except ExecutionStateConflict:
            return "conflict"

    targets = (
        ExecutionAuthorizationStatus.APPROVED,
        ExecutionAuthorizationStatus.REJECTED,
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(decide, targets))
    assert sorted(outcomes) == ["conflict", "won"]


def test_quarantine_is_create_once_and_never_reclassifies_it(tmp_path):
    store = _store(tmp_path)
    store.create_run(_run())
    store.create_task(_task())

    first = store.quarantine_task_result(
        PROJECT_ID,
        "task-1",
        quarantine_id="quarantine-1",
        reason="INPUT_ETAG_CHANGED",
        result={"late": True},
    )
    assert first.replayed is False
    assert first.task.status is TaskStatus.QUARANTINED

    replay = store.quarantine_task_result(
        PROJECT_ID,
        "task-1",
        quarantine_id="different-retry-id",
        reason="INPUT_ETAG_CHANGED",
        result={"late": True},
    )
    assert replay.replayed is True
    assert replay.record.quarantine_id == "quarantine-1"
    with pytest.raises(
        ExecutionStoreIntegrityError,
        match="cannot change inherited review_policy",
    ):
        store.quarantine_task_result(
            PROJECT_ID,
            "task-1",
            reason="INPUT_ETAG_CHANGED",
            result={"late": True},
            review_policy=ReviewPolicy.AUTO_FIX,
        )


@pytest.mark.parametrize(
    ("project_id", "run_id"),
    [
        ("../escape", "run-1"),
        (PROJECT_ID, "../escape"),
    ],
)
def test_all_path_identifiers_reject_directory_traversal(
    tmp_path,
    project_id,
    run_id,
):
    store = _store(tmp_path)
    candidate = _run(run_id=run_id).model_copy(
        update={"project_id": project_id},
    )
    with pytest.raises(RuntimeFileValidationError):
        store.create_run(candidate)


@pytest.mark.parametrize("domain", ["project", "execution"])
def test_task_polling_reads_committed_head_while_a_writer_holds_lock(
    tmp_path,
    domain,
) -> None:
    store = _store(tmp_path)
    store.create_run(_run())
    store.create_task(_task())
    store.lock_timeout_seconds = 0.05
    path = (
        tmp_path / ".locks" / f"project-{PROJECT_ID}.lock"
        if domain == "project"
        else tmp_path / PROJECT_ID / "runtime/locks/execution-runtime.lock"
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with CrossProcessFileLock(path):
            head = pool.submit(store.get_task, PROJECT_ID, "task-1").result(
                timeout=1,
            )
        assert head.status is TaskStatus.QUEUED
        store.transition_task(
            PROJECT_ID,
            "task-1",
            expected_status=TaskStatus.QUEUED,
            status=TaskStatus.RUNNING,
        )
        assert (
            store.get_task(PROJECT_ID, "task-1").status is TaskStatus.RUNNING
        )


def test_list_never_observes_a_headless_run_directory(tmp_path) -> None:
    """Concurrent lock-free lists must never hit a run directory whose
    head record is not yet published (atomic directory publish)."""

    store = _store(tmp_path)
    errors: list[Exception] = []
    stop = False

    def lister() -> None:
        while not stop:
            try:
                store.list_specialist_runs(PROJECT_ID)
            except Exception as exc:  # noqa: BLE001 - the assertion target
                errors.append(exc)
                return

    with ThreadPoolExecutor(max_workers=2) as pool:
        watcher = pool.submit(lister)
        for index in range(40):
            store.create_specialist_run(_run(run_id=f"run-atomic-{index}"))
        stop = True
        watcher.result(timeout=10)

    assert not errors
    assert len(store.list_specialist_runs(PROJECT_ID)) == 40


def test_create_replaces_a_headless_crash_leftover(tmp_path) -> None:
    """A directory without run.json predates the atomic publish and can
    never become a valid run; creating the same id replaces it."""

    store = _store(tmp_path)
    leftover = tmp_path / PROJECT_ID / "runtime" / "runs" / RUN_ID
    leftover.mkdir(parents=True)
    (leftover / "messages.jsonl").write_text("", encoding="utf-8")

    created = store.create_specialist_run(_run())

    assert created.run_id == RUN_ID
    assert len(store.list_specialist_runs(PROJECT_ID)) == 1


def _set_run_status(
    store: ProjectExecutionStore,
    run_id: str,
    target: SpecialistRunStatus,
) -> None:
    if target is SpecialistRunStatus.QUEUED:
        return
    current = store.transition_run(
        PROJECT_ID,
        run_id,
        expected_status=SpecialistRunStatus.QUEUED,
        status=SpecialistRunStatus.RUNNING_MODEL,
    )
    if target is not SpecialistRunStatus.RUNNING_MODEL:
        store.transition_run(
            PROJECT_ID,
            run_id,
            expected_status=current.status,
            status=target,
        )


def _terminal_pair(
    store: ProjectExecutionStore,
    *,
    suffix: str,
    kind: TaskKind,
    task_status: TaskAttemptStatus,
    run_status: SpecialistRunStatus,
    detail: str,
) -> tuple[str, str]:
    run_id, task_id = f"run-{suffix}", f"task-{suffix}"
    common = {
        "project_id": PROJECT_ID,
        "round_id": f"round-{suffix}",
        "input_generation": 1,
        "input_etag": "sha256:input",
        "caused_by_request_id": f"request-{suffix}",
        "review_policy": ReviewPolicy.AUTO_FIX,
    }
    store.create_run(
        SpecialistRunRecord(
            run_id=run_id,
            role=SpecialistRole.R2V_GENERATION_DIRECTOR,
            target_refs=[f"element:{suffix}"],
            **common,
        ),
    )
    _set_run_status(store, run_id, run_status)
    store.create_task(
        TaskRecord(
            task_id=task_id,
            run_id=run_id,
            kind=kind,
            request_fingerprint=f"sha256:{suffix}",
            **common,
        ),
    )
    store.append_attempt(
        PROJECT_ID,
        task_id,
        event_id=f"event-{suffix}-running",
        attempt_id=f"attempt-{suffix}",
        status=TaskAttemptStatus.RUNNING,
    )
    kwargs = (
        {"output": {"summary": detail}}
        if task_status is TaskAttemptStatus.SUCCEEDED
        else {"error": {"message": detail}}
    )
    store.append_attempt(
        PROJECT_ID,
        task_id,
        event_id=f"event-{suffix}-terminal",
        attempt_id=f"attempt-{suffix}",
        status=task_status,
        **kwargs,
    )
    return run_id, task_id


def test_terminal_tasks_reconcile_active_runs_to_task_outcome(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    success_run, _ = _terminal_pair(
        store,
        suffix="image",
        kind=TaskKind.IMAGE_GENERATION,
        task_status=TaskAttemptStatus.SUCCEEDED,
        run_status=SpecialistRunStatus.QUEUED,
        detail="image generated",
    )
    stale_run, _ = _terminal_pair(
        store,
        suffix="r2v",
        kind=TaskKind.R2V_GENERATION,
        task_status=TaskAttemptStatus.QUARANTINED,
        run_status=SpecialistRunStatus.WAITING_RUNTIME,
        detail="project input stale",
    )

    report = reconcile_terminal_task_runs(tmp_path, [PROJECT_ID])
    assert report.scanned_projects == (PROJECT_ID,)
    assert report.scanned_terminal_tasks == 2
    assert report.repaired_count == 2
    assert set(report.repaired_run_ids) == {success_run, stale_run}
    success = store.get_run(PROJECT_ID, success_run)
    assert success.status is SpecialistRunStatus.SUCCEEDED
    assert success.final_marker == "SUCCESS"
    assert success.final_summary_text == "image generated"
    stale = store.get_run(PROJECT_ID, stale_run)
    assert stale.status is SpecialistRunStatus.STALE
    assert stale.final_marker == "STALE"
    assert stale.final_summary_text == "project input stale"


def test_terminal_task_run_reconciliation_is_idempotent(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    run_id, _task_id = _terminal_pair(
        store,
        suffix="r2v",
        kind=TaskKind.R2V_GENERATION,
        task_status=TaskAttemptStatus.QUARANTINED,
        run_status=SpecialistRunStatus.WAITING_RUNTIME,
        detail="stale provider result",
    )
    first = reconcile_terminal_task_runs(tmp_path, [PROJECT_ID, PROJECT_ID])
    reconciled = store.get_run(PROJECT_ID, run_id)
    second = reconcile_terminal_task_runs(tmp_path, [PROJECT_ID])

    assert first.repaired_run_ids == (run_id,)
    assert second.scanned_terminal_tasks == 1
    assert second.repaired_count == 0
    assert store.get_run(PROJECT_ID, run_id) == reconciled
    assert (
        store.get_task(PROJECT_ID, "task-r2v").status is TaskStatus.QUARANTINED
    )


def test_orphaned_queued_runs_are_cancelled_only_after_the_grace_window(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    # Admitted, then the process died before the Task write landed: nothing
    # alive can ever dispatch this Run again.
    store.create_run(_run(run_id="run-orphan"))
    # A Task claims this one, so the admission-gap recovery still owns it.
    store.create_run(_run(run_id="run-claimed"))
    store.create_task(_task(task_id="task-claimed", run_id="run-claimed"))
    # A person may still approve this Run in a later session.
    store.create_run(_run(run_id="run-authorization"))
    _set_run_status(
        store,
        "run-authorization",
        SpecialistRunStatus.WAITING_AUTHORIZATION,
    )

    too_soon = reconcile_orphaned_queued_runs(
        tmp_path,
        [PROJECT_ID],
        now=datetime.now(UTC) + ORPHANED_QUEUED_RUN_GRACE / 2,
    )
    assert too_soon.cancelled_count == 0

    later = datetime.now(UTC) + ORPHANED_QUEUED_RUN_GRACE * 2
    report = reconcile_orphaned_queued_runs(tmp_path, [PROJECT_ID], now=later)
    assert report.scanned_projects == (PROJECT_ID,)
    assert report.cancelled_run_ids == ("run-orphan",)
    orphan = store.get_run(PROJECT_ID, "run-orphan")
    assert orphan.status is SpecialistRunStatus.CANCELLED
    assert orphan.final_marker == "CANCELLED"
    assert "ORPHANED_QUEUED_RUN" in orphan.final_summary_text
    claimed = store.get_run(PROJECT_ID, "run-claimed")
    assert claimed.status is SpecialistRunStatus.QUEUED
    awaiting = store.get_run(PROJECT_ID, "run-authorization")
    assert awaiting.status is SpecialistRunStatus.WAITING_AUTHORIZATION

    # CANCELLED is terminal, so a second boot finds no candidates.
    again = reconcile_orphaned_queued_runs(tmp_path, [PROJECT_ID], now=later)
    assert again.cancelled_count == 0


def test_orphaned_queued_run_recovery_skips_an_unreadable_project(
    tmp_path: Path,
) -> None:
    """One damaged Project must not veto the healthy ones.

    ``discover_project_ids()`` documents that startup recovery has to be able
    to name a Project whose ``project.json`` is corrupt, so the reconciler is
    guaranteed to meet those.  The broken Project sorts first: were its read
    failure allowed to escape, the healthy orphan below would never be
    reached and the whole startup recovery would abort with it.
    """

    store = _store(tmp_path)
    store.create_run(_run(run_id="run-orphan"))
    broken = "project-0-broken"
    (tmp_path / broken).mkdir()

    report = reconcile_orphaned_queued_runs(
        tmp_path,
        [PROJECT_ID, broken],
        now=datetime.now(UTC) + ORPHANED_QUEUED_RUN_GRACE * 2,
    )
    assert report.scanned_projects == (broken, PROJECT_ID)
    assert report.cancelled_run_ids == ("run-orphan",)
    orphan = store.get_run(PROJECT_ID, "run-orphan")
    assert orphan.status is SpecialistRunStatus.CANCELLED
