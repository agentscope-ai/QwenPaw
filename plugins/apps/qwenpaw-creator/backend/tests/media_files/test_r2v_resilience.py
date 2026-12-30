# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=protected-access
"""Transient R2V failures reopen a retry slot; deterministic ones stay walls."""

from __future__ import annotations

import asyncio
import functools
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest

from domain.enums import SpecialistRole, SpecialistRunStatus
from domain.errors import ConflictError, ValidationError
from services.media_files import r2v_execution
from services.media_files.secure_video_stream import PeerAddressMismatchError
from services.media_files.image_execution import FileImageExecutionService
from services.media_files.r2v_execution import FileR2VExecutionService
from services.project_files.facade import CreatorFileServices
from services.runtime_files.execution_models import SpecialistRunRecord
from services.runtime_files.execution_store import (
    ExecutionStoreError,
    ProjectExecutionStore,
)
from services.runtime_files.errors import LockTimeoutError
from services.runtime_files.models import ChangeOrigin, ReviewPolicy
from services.runtime_files.reconciliation import (
    reconcile_orphaned_queued_runs,
)
from utils.paths import unique_task_work_path
from scripts.recover_completed_r2v_materialization import (
    _reopen_materialization_state,
)

from .conftest import (
    accept_pending_reviews,
    make_r2v_element,
    r2v_project_services,
)

pytestmark = pytest.mark.unit

_PNG_RETRY = b"\x89PNG\r\n\x1a\n" + b"retry-storyboard" * 16
_VIDEO_PROMPT = "动画，猫从左向右追逐老鼠，动作连续"

PROJECT_ID = "r2v-resilience-project"
ELEMENT_ID = "r2v-1"


class _ImageProvider:
    async def generate(self, **_kwargs):
        return {"content": _PNG_RETRY, "media_type": "image/png"}


class _RecoveryState(SimpleNamespace):
    def model_dump(self, *, mode: str) -> dict:
        assert mode == "python"
        return dict(vars(self))


@pytest.mark.parametrize("phase", ["FAILED", "PROVIDER_SUCCEEDED"])
def test_recovery_reopens_first_attempt_and_interrupted_rerun(phase) -> None:
    result = {"status": "SUCCEEDED", "url": "https://cdn.example/video.mp4"}
    state = _RecoveryState(
        phase=phase,
        provider_task_id="provider-1",
        provider_result=result,
        last_error="download failed",
        materialize_owner="stale-owner",
        materialize_claim_token="stale-claim",
        materialize_claimed_at_epoch=1.0,
        materialize_heartbeat_at_epoch=2.0,
        materialize_claim_expires_at_epoch=3.0,
    )

    reopened = _reopen_materialization_state(
        state,
        provider_task_id="provider-1",
        provider_result=result,
    )

    assert reopened["phase"] == "PROVIDER_SUCCEEDED"
    assert reopened["last_error"] is None
    claim_fields = (
        "materialize_owner",
        "materialize_claim_token",
        "materialize_claimed_at_epoch",
        "materialize_heartbeat_at_epoch",
        "materialize_claim_expires_at_epoch",
    )
    assert all(reopened[field] is None for field in claim_fields)


def test_recovery_fails_closed_when_provider_identity_changes() -> None:
    result = {"status": "SUCCEEDED", "url": "https://cdn.example/video.mp4"}
    state = _RecoveryState(
        phase="PROVIDER_SUCCEEDED",
        provider_task_id="provider-other",
        provider_result=result,
    )

    with pytest.raises(RuntimeError, match="state changed"):
        _reopen_materialization_state(
            state,
            provider_task_id="provider-1",
            provider_result=result,
        )


def _services(tmp_path, monkeypatch) -> CreatorFileServices:
    """Project with one r2v element and a committed storyboard image."""

    services = r2v_project_services(
        tmp_path,
        monkeypatch,
        project_id=PROJECT_ID,
        name="R2V Resilience",
        elements=(make_r2v_element(ELEMENT_ID, video_prompt=_VIDEO_PROMPT),),
    )
    asyncio.run(
        FileImageExecutionService(services, provider=_ImageProvider()).execute(
            project_id=PROJECT_ID,
            command="GENERATE_STORYBOARD_IMAGE",
            target_ref=f"element:{ELEMENT_ID}",
            arguments={},
            idempotency_key="storyboard-1",
        ),
    )
    accept_pending_reviews(services, PROJECT_ID)
    return services


def _dispatch(services, key="video-retry-key"):
    async def scenario():
        worker = FileR2VExecutionService(services)
        try:
            return await worker.dispatch(
                project_id=PROJECT_ID,
                target_ref=f"element:{ELEMENT_ID}",
                arguments={},
                idempotency_key=key,
                start=False,
            )
        finally:
            await worker.shutdown()

    return asyncio.run(scenario())


def test_paused_unsubmitted_video_discards_frozen_old_storyboard(
    tmp_path,
    monkeypatch,
):
    from services.file_agent_runtime.manual_regeneration_hold import (
        ManualRegenerationHoldStore,
        automatic_node,
    )
    from services.file_agent_runtime.work_graph import derive_work_graph

    services = _services(tmp_path, monkeypatch)
    worker = FileR2VExecutionService(services, provider=object())
    holds = ManualRegenerationHoldStore(services.root)

    async def scenario():
        with automatic_node(services.root, PROJECT_ID, f"video:{ELEMENT_ID}"):
            dispatched = await worker.dispatch(
                project_id=PROJECT_ID,
                target_ref=f"element:{ELEMENT_ID}",
                arguments={},
                idempotency_key="old-video",
                start=False,
            )
        task = worker.executions.get_task(PROJECT_ID, dispatched.task_id)
        state = worker._read_state_sync(PROJECT_ID, task.task_id)
        old_references = state.request["referenceVersionIds"]
        graph = derive_work_graph(
            services.projects.read(PROJECT_ID).project,
            tasks=worker.executions.list_tasks(PROJECT_ID),
        )
        operation = holds.begin(
            PROJECT_ID,
            graph.by_id[f"storyboard:{ELEMENT_ID}"],
            graph.nodes,
        )
        holds.admitted(operation)
        assert await worker._submit(task, state) is False
        assert (
            worker.executions.get_task(PROJECT_ID, task.task_id).status.value
            == "FAILED"
        )
        assert (
            derive_work_graph(
                services.projects.read(PROJECT_ID).project,
                tasks=worker.executions.list_tasks(PROJECT_ID),
            )
            .by_id[f"video:{ELEMENT_ID}"]
            .status.value
            != "running"
        )
        await FileImageExecutionService(
            services,
            provider=_ImageProvider(),
        ).execute(
            project_id=PROJECT_ID,
            target_ref=f"element:{ELEMENT_ID}",
            command="GENERATE_STORYBOARD_IMAGE",
            arguments={},
            idempotency_key="replacement-storyboard",
        )
        accept_pending_reviews(services, PROJECT_ID)
        holds.resume(PROJECT_ID, holds.read(PROJECT_ID).revision)
        assert await worker._submit(task, state) is False
        fresh = await worker.dispatch(
            project_id=PROJECT_ID,
            target_ref=f"element:{ELEMENT_ID}",
            arguments={},
            idempotency_key="new-video",
            start=False,
        )
        assert (
            worker._read_state_sync(
                PROJECT_ID,
                fresh.task_id,
            ).request["referenceVersionIds"]
            != old_references
        )

    asyncio.run(scenario())


def test_unsubmitted_video_rechecks_inputs_even_after_hold_is_cleared(
    tmp_path,
    monkeypatch,
):
    services = _services(tmp_path, monkeypatch)
    worker = FileR2VExecutionService(services, provider=object())

    async def scenario():
        dispatched = await worker.dispatch(
            project_id=PROJECT_ID,
            target_ref=f"element:{ELEMENT_ID}",
            arguments={},
            idempotency_key="unsubmitted",
            start=False,
        )
        task = worker.executions.get_task(PROJECT_ID, dispatched.task_id)
        state = worker._read_state_sync(PROJECT_ID, task.task_id)
        base = services.projects.read(PROJECT_ID)
        candidate = base.project.model_dump(mode="json")
        candidate["timelines"]["items"]["timeline:main"]["elements_by_id"][
            ELEMENT_ID
        ]["creation"]["video_prompt"] += "镜头向右移动。"
        services.commits.commit(
            base=base,
            candidate=candidate,
            origin="frontend_edit",
        )
        assert await worker._submit(task, state) is False
        latest = worker.executions.get_task(PROJECT_ID, task.task_id)
        assert latest.status.value == "FAILED"
        assert latest.error["code"] == "R2V_INPUTS_CHANGED"

    asyncio.run(scenario())


def _fail_task(services, task_id: str, message: str) -> None:
    ProjectExecutionStore(services.root).transition_task(
        PROJECT_ID,
        task_id,
        expected_status="QUEUED",
        status="FAILED",
        updates={
            "error": {
                "code": "R2V_SUPERVISOR_FAILED",
                "message": message,
                "retryable": False,
            },
        },
    )


def test_transient_failures_reopen_bounded_retry_slots(tmp_path, monkeypatch):
    services = _services(tmp_path, monkeypatch)

    seen: set[str] = set()
    for _ in range(4):  # original slot + 3 retry slots
        result = _dispatch(services)
        # Each identical retry opens a fresh slot instead of replaying
        # the FAILED task.
        assert result.replayed is False
        assert result.task_id not in seen
        seen.add(result.task_id)
        _fail_task(services, result.task_id, "connection timeout")

    with pytest.raises(ConflictError, match="瞬态重试槽位已用尽"):
        _dispatch(services)


def test_deterministic_failure_keeps_the_terminal_wall(tmp_path, monkeypatch):
    services = _services(tmp_path, monkeypatch)

    first = _dispatch(services)
    _fail_task(
        services,
        first.task_id,
        "provider status=FAILED: input storyboard contains a real human face",
    )

    with pytest.raises(ConflictError) as caught:
        _dispatch(services)
    message = str(caught.value)
    assert "原失败原因" in message
    assert "real human face" in message
    assert "调整 arguments" in message


def _r2v_task_count(services) -> int:
    return len(
        [
            task
            for task in ProjectExecutionStore(services.root).list_tasks(
                PROJECT_ID,
            )
            if task.kind.value == "r2v_generation"
        ],
    )


def test_different_command_conflicts_while_target_is_in_flight(
    tmp_path,
    monkeypatch,
) -> None:
    """Different content for one in-flight Element fails closed; the old
    contract double-billed exactly this way on field run 2026-08-11."""

    services = _services(tmp_path, monkeypatch)

    async def scenario():
        worker = FileR2VExecutionService(services)
        first = await worker.dispatch(
            project_id=PROJECT_ID,
            target_ref=f"element:{ELEMENT_ID}",
            arguments={},
            idempotency_key="video-plain",
            start=False,
        )
        try:
            with pytest.raises(ConflictError, match="不同内容的视频任务"):
                await worker.dispatch(
                    project_id=PROJECT_ID,
                    target_ref=f"element:{ELEMENT_ID}",
                    arguments={"prompt": "另一版：慢动作追逐"},
                    idempotency_key="video-slowmo",
                    start=False,
                )
        finally:
            await worker.shutdown()
        return first

    first = asyncio.run(scenario())

    assert first.replayed is False
    assert _r2v_task_count(services) == 1


def _mat_worker(tmp_path, monkeypatch) -> FileR2VExecutionService:
    services = r2v_project_services(
        tmp_path,
        monkeypatch,
        project_id=PROJECT_ID,
        name="Materialize Retry",
    )
    return FileR2VExecutionService(
        services,
        materialize_retry_delays=(0.0, 0.0, 0.0),
    )


def _run_materialize(worker, monkeypatch, stub, provider_result=None):
    monkeypatch.setattr(r2v_execution, "materialize_r2v_video", stub)

    async def live_claim(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        FileR2VExecutionService,
        "_require_live_materialize_claim",
        live_claim,
    )
    task = SimpleNamespace(project_id=PROJECT_ID, task_id="task-materialize")
    claim = SimpleNamespace(
        provider_result=provider_result or {"result_url": "https://x/v.mp4"},
        request={},
    )

    async def scenario():
        try:
            return await worker._materialize_video_with_retry(task, claim)
        finally:
            await worker.shutdown()

    return asyncio.run(scenario())


@pytest.mark.parametrize("dns_failure", [False, True])
def test_transient_download_failures_are_retried(
    tmp_path,
    monkeypatch,
    dns_failure,
):
    sentinel = object()
    calls = []

    async def stub(*_args, **_kwargs):
        calls.append(1)
        if len(calls) < 3:
            if dns_failure:
                import socket

                raise ValidationError("远程视频主机无法解析") from socket.gaierror(
                    socket.EAI_AGAIN,
                    "temporary DNS failure",
                )
            raise httpx.ConnectError("All connection attempts failed")
        return sentinel

    result = _run_materialize(
        _mat_worker(tmp_path, monkeypatch),
        monkeypatch,
        stub,
    )
    assert result is sentinel
    assert len(calls) == 3


def test_provider_download_auth_is_resolved_only_for_materialization(
    tmp_path,
    monkeypatch,
    patch_attributes,
) -> None:
    """Veo x-goog-api-key and SGLang bearer resolve at request time only."""

    from models import config as model_config

    sentinel = object()
    captured: dict = {}
    durable = r2v_execution._durable_provider_result(
        {
            "status": "SUCCEEDED",
            "result_url": "https://video.example/v.mp4?key=old-secret&alt=media",
            "download_auth": "x-goog-api-key",
        },
    )
    patch_attributes(
        model_config,
        get_video_api_key=lambda: "new-secret",
        get_video_backend=lambda: "veo",
    )

    async def stub(output, **kwargs):
        captured.update(output=output, kwargs=kwargs)
        return sentinel

    result = _run_materialize(
        _mat_worker(tmp_path, monkeypatch),
        monkeypatch,
        stub,
        provider_result=durable,
    )

    assert result is sentinel
    assert durable["result_url"] == "https://video.example/v.mp4?alt=media"
    assert "old-secret" not in repr(durable)
    assert "new-secret" not in repr(captured["output"])
    assert captured["kwargs"]["request_headers"] == {
        "x-goog-api-key": "new-secret",
    }
    # Cloud providers get no private-network exemption.
    assert captured["kwargs"]["trusted_private_origins"] == frozenset()

    # Bearer flavor: a protected SGLang /content download resolves
    # Authorization from the current video key, kept out of durable state,
    # and only the configured self-hosted origin may resolve privately.
    bearer_durable = r2v_execution._durable_provider_result(
        {
            "status": "SUCCEEDED",
            "result_url": "http://localhost:30010/v1/videos/vid-1/content",
            "download_auth": "authorization-bearer",
        },
    )
    patch_attributes(
        model_config,
        get_video_api_key=lambda: "sk-local",
        get_video_backend=lambda: "minimax_sglang",
        get_video_base_url=lambda: "http://localhost:30010",
    )
    captured.clear()
    result = _run_materialize(
        _mat_worker(tmp_path / "bearer", monkeypatch),
        monkeypatch,
        stub,
        provider_result=bearer_durable,
    )

    assert result is sentinel
    assert "sk-local" not in repr(captured["output"])
    assert captured["kwargs"]["request_headers"] == {
        "Authorization": "Bearer sk-local",
    }
    assert captured["kwargs"]["trusted_private_origins"] == frozenset(
        {("http", "localhost", 30010)},
    )


def test_public_cdn_dns_peer_rotation_is_retried(tmp_path, monkeypatch):
    sentinel = object()
    calls = []

    async def stub(*_args, **_kwargs):
        calls.append(1)
        if len(calls) < 3:
            raise PeerAddressMismatchError(
                "远程视频连接 peer 不属于当前跳 DNS 预解析集合",
            )
        return sentinel

    result = _run_materialize(
        _mat_worker(tmp_path, monkeypatch),
        monkeypatch,
        stub,
    )
    assert result is sentinel
    assert len(calls) == 3


_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"stale-video" * 64


class _MutatingR2VProvider:
    """Commits a Project change before polling: the mid-render race."""

    def __init__(self, services: CreatorFileServices, mutate) -> None:
        self._services = services
        self._mutate = mutate
        self.mutated = False

    async def submit(self, **_kwargs) -> str:
        return "provider-task-stale"

    async def poll(self, provider_task_id: str):
        if not self.mutated:
            self.mutated = True
            base = self._services.projects.read(PROJECT_ID)
            candidate = base.project.model_dump(mode="json")
            self._mutate(candidate)
            self._services.commits.commit(
                base=base,
                candidate=candidate,
                origin=ChangeOrigin.RUNTIME_TASK,
                review_policy=ReviewPolicy.AUTO_FIX,
            )
        path = unique_task_work_path("video", ".mp4", prefix="stale-test-")
        path.write_bytes(_MP4)
        return {
            "task_id": provider_task_id,
            "status": "SUCCEEDED",
            "result_url": path.resolve().as_uri(),
            "media_type": "video/mp4",
            "durationSeconds": 4,
        }


def _run_video(services: CreatorFileServices, provider):
    async def scenario():
        worker = FileR2VExecutionService(
            services,
            provider=provider,
            poll_interval_seconds=0.01,
            poll_lease_seconds=0.1,
        )
        dispatched = await worker.dispatch(
            project_id=PROJECT_ID,
            target_ref=f"element:{ELEMENT_ID}",
            arguments={},
            idempotency_key="video-1",
        )
        task = await worker.wait_for_task(
            PROJECT_ID,
            dispatched.task_id,
            timeout_seconds=5,
        )
        await worker.shutdown()
        return task

    return asyncio.run(scenario())


@pytest.mark.parametrize(
    "phase",
    [
        "start",
        "prepare",
        "bind",
        "heartbeat",
        "submitted",
        "polled",
        "shutdown",
        "bind_shutdown",
    ],
)
def test_local_contention_preserves_the_same_provider_task(
    tmp_path,
    monkeypatch,
    phase,
) -> None:
    services = _services(tmp_path, monkeypatch)
    provider = _MutatingR2VProvider(services, lambda _candidate: None)
    submitted = []
    original_submit = provider.submit

    async def submit(**kwargs):
        submitted.append(1)
        if phase == "heartbeat":
            await asyncio.sleep(0.8)
        return await original_submit(**kwargs)

    monkeypatch.setattr(provider, "submit", submit)

    async def scenario():
        worker = FileR2VExecutionService(
            services,
            provider=provider,
            poll_interval_seconds=0.01,
            poll_lease_seconds=0.1,
            submit_timeout_seconds=1,
            submit_claim_seconds=2,
        )
        dispatched = await worker.dispatch(
            project_id=PROJECT_ID,
            target_ref=f"element:{ELEMENT_ID}",
            arguments={},
            idempotency_key="lock-recovery",
            start=False,
        )
        get_task = worker.executions.get_task
        update_state = worker._update_state_sync
        blocked = False

        def read(*args, **kwargs):
            nonlocal blocked
            should_block = (
                phase in {"start", "shutdown"}
                or (phase == "submitted" and submitted)
                or (
                    phase == "prepare"
                    and worker._read_state_sync(
                        PROJECT_ID,
                        dispatched.task_id,
                    ).phase
                    == "SUBMIT_CLAIMED"
                )
            )
            if should_block and (not blocked or phase == "shutdown"):
                blocked = True
                raise LockTimeoutError(tmp_path / "project.lock", 10.0)
            return get_task(*args, **kwargs)

        def update(project_id, task_id, change, **kwargs):
            nonlocal blocked
            target = {"polled": "success", "heartbeat": "heartbeat"}.get(
                phase,
                "bind",
            )
            if phase in {"polled", "bind", "bind_shutdown", "heartbeat"} and (
                change.__name__ == target
                and (not blocked or phase == "bind_shutdown")
            ):
                blocked = True
                raise LockTimeoutError(tmp_path / "project.lock", 10.0)
            return update_state(project_id, task_id, change, **kwargs)

        monkeypatch.setattr(worker.executions, "get_task", read)
        monkeypatch.setattr(worker, "_update_state_sync", update)
        job = worker.start_task(PROJECT_ID, dispatched.task_id)
        try:
            if phase in {"shutdown", "bind_shutdown"}:
                async with asyncio.timeout(2):
                    while not blocked:
                        await asyncio.sleep(0.01)
                await worker.shutdown()
                assert job.cancelled()
            else:
                await asyncio.wait_for(job, timeout=8)
            return get_task(PROJECT_ID, dispatched.task_id), blocked
        finally:
            await worker.shutdown()

    task, blocked = asyncio.run(scenario())
    assert blocked
    assert _r2v_task_count(services) == 1
    if phase in {"shutdown", "bind_shutdown"}:
        assert task.status.value == (
            "RUNNING" if phase == "bind_shutdown" else "QUEUED"
        )
        assert len(submitted) == (1 if phase == "bind_shutdown" else 0)
        assert task.error is None
    else:
        assert task.status.value == "SUCCEEDED"
        assert len(submitted) == 1
        assert task.result["providerTaskId"] == "provider-task-stale"


def test_submit_timeout_keeps_a_nonempty_diagnostic(tmp_path, monkeypatch):
    services = _services(tmp_path, monkeypatch)

    class TimedOutProvider:
        calls = 0

        async def submit(self, **_kwargs):
            self.calls += 1
            raise TimeoutError()

    provider = TimedOutProvider()
    task = _run_video(services, provider)
    assert task.status.value == "FAILED"
    assert task.error["code"] == "R2V_PROVIDER_SUBMISSION_FAILED"
    assert "exceeded 180 seconds" in task.error["message"]
    assert task.error["errorId"]
    assert provider.calls == 1


def test_unrelated_commit_during_render_does_not_quarantine(
    tmp_path,
    monkeypatch,
) -> None:
    """Incident regression: approving a review mid-render must publish,
    not quarantine, a finished video whose render inputs are intact."""

    services = _services(tmp_path, monkeypatch)

    def bump_description(candidate: dict) -> None:
        candidate["description"] = "updated while the video was rendering"

    task = _run_video(
        services,
        _MutatingR2VProvider(services, bump_description),
    )

    assert task.status.value == "SUCCEEDED"
    finished = services.projects.read(PROJECT_ID).project
    element = finished.timelines.items["timeline:main"].elements_by_id[
        ELEMENT_ID
    ]
    assert element.outputs["main"].slot_id == f"element:{ELEMENT_ID}:main"


@pytest.mark.parametrize("muted", [False, True])
def test_resume_admitted_video_from_before_project_audio_control(
    tmp_path,
    monkeypatch,
    muted,
):
    from unittest.mock import AsyncMock

    services = _services(tmp_path, monkeypatch)
    task_id = _dispatch(services).task_id
    provider = AsyncMock()
    provider.submit.return_value = "paid-once"
    worker = FileR2VExecutionService(services, provider=provider)
    # REAL digest captured from the target branch (pre-force_storyboard)
    # for this exact admitted fixture: default serialization (strips
    # generate_audio=True, no force_storyboard field). Do not replace
    # with a re-captured current-schema value — replaying the genuine
    # old bytes is the point.
    historical = "sha256:813f46236c95cc475293f2e12f19c079f53e98be2be57a86aa628b7aa5fbb955"

    def restore_historical_fingerprint(state):
        return state.model_copy(
            update={
                "request": {
                    **state.request,
                    "projectInputFingerprint": historical,
                },
            },
        )

    state = worker._update_state_sync(
        PROJECT_ID,
        task_id,
        restore_historical_fingerprint,
    )
    if muted:
        base = services.projects.read(PROJECT_ID)
        candidate = base.project.model_dump(mode="json")
        elements = candidate["timelines"]["items"]["timeline:main"][
            "elements_by_id"
        ]
        elements[ELEMENT_ID]["creation"]["generate_audio"] = False
        services.commits.commit(
            base=base,
            candidate=candidate,
            origin=ChangeOrigin.FRONTEND_EDIT,
            review_policy=ReviewPolicy.AUTO_FIX,
        )
    task = worker.executions.get_task(PROJECT_ID, task_id)
    assert asyncio.run(worker._submit(task, state)) is (not muted)
    assert provider.submit.await_count == (0 if muted else 1)


def test_native_audio_edit_quarantines_an_in_flight_video(
    tmp_path,
    monkeypatch,
):
    services = _services(tmp_path, monkeypatch)

    def mute(candidate):
        timeline = candidate["timelines"]["items"]["timeline:main"]
        timeline["elements_by_id"][ELEMENT_ID]["creation"][
            "generate_audio"
        ] = False

    task = _run_video(services, _MutatingR2VProvider(services, mute))
    assert task.status.value == "QUARANTINED"
    assert task.error["code"] == "PROJECT_INPUT_SNAPSHOT_STALE"
    project = services.projects.read(PROJECT_ID).project
    element = project.timelines.items["timeline:main"].elements_by_id[
        ELEMENT_ID
    ]
    assert element.creation.generate_audio is False
    assert "main" not in element.outputs


def test_changed_render_inputs_during_render_still_quarantine(
    tmp_path,
    monkeypatch,
) -> None:
    """Losing the storyboard selection mid-render keeps fail-closed."""

    services = _services(tmp_path, monkeypatch)

    def clear_storyboard_selection(candidate: dict) -> None:
        slot = candidate["assets"]["artifact_slots_by_id"][
            f"element:{ELEMENT_ID}:storyboard"
        ]
        slot["selected_version_id"] = None

    task = _run_video(
        services,
        _MutatingR2VProvider(services, clear_storyboard_selection),
    )

    assert task.status.value == "QUARANTINED"
    assert (task.error or {}).get("code") == "PROJECT_INPUT_SNAPSHOT_STALE"


@pytest.mark.parametrize(
    "mode,inputs,frozen",
    [
        (
            "t2v",
            {"video_prompt": "A beautiful sunset"},
            {"referenceVersionIds": []},
        ),
        (
            "i2v",
            {
                "video_prompt": "A beautiful sunset",
                "first_frame_version_id": "img:first-frame",
            },
            {
                "referenceVersionIds": ["img:first-frame"],
                "firstFrameVersionId": "img:first-frame",
            },
        ),
        (
            "s2v",
            {
                "portrait_version_id": "img:portrait",
                "audio_version_id": "aud:voice",
            },
            {
                "referenceVersionIds": ["img:portrait", "aud:voice"],
                "s2vImageVersionId": "img:portrait",
                "s2vAudioVersionId": "aud:voice",
            },
        ),
    ],
)
def test_frozen_inputs_still_current_by_video_mode(
    tmp_path,
    monkeypatch,
    mode,
    inputs,
    frozen,
):
    from services.project_files.models import TimelineElement

    services = r2v_project_services(
        tmp_path,
        monkeypatch,
        project_id="stale-project",
        name="Video input snapshot",
        elements=(
            TimelineElement.model_validate(
                {
                    "element_id": "video-1",
                    "label": "Video",
                    "span": {"start_tick": 0, "duration_tick": 4000},
                    "location": {},
                    "creation": {"type": mode, **inputs},
                },
            ),
        ),
    )
    project = services.projects.read("stale-project").project
    task = SimpleNamespace(
        task_id="task-1",
        project_id="stale-project",
        kind="r2v_generation",
        status="RUNNING",
        input_refs=["element:video-1"],
        metadata={"requestSnapshot": {"elementId": "video-1", **frozen}},
    )
    assert r2v_execution.FileR2VExecutionService._frozen_inputs_still_current(
        project,
        task,
    )


def test_plain_r2v_frozen_payload_keeps_the_legacy_key_set(
    tmp_path,
    monkeypatch,
):
    """Regression guardrail (continuity plan §5): an unchanged Project
    state must freeze the exact pre-continuity request shape. The
    mode/extension/bgm/voice keys join only when those paths actually
    ship, so a plain r2v dispatch stays byte-identical across builds —
    old digests keep validating and no new field can silently widen the
    claim surface."""

    services = _services(tmp_path, monkeypatch)
    dispatched = _dispatch(services, key="video-legacy-keys")
    tasks = ProjectExecutionStore(services.root).list_tasks(PROJECT_ID)
    task = next(t for t in tasks if t.task_id == dispatched.task_id)
    request = task.metadata["requestSnapshot"]
    for key in (
        "mode",
        "continuityShape",
        "continuityTrimOffset",
        "providerDurationSeconds",
        "bgmReferenceUrl",
        "referenceVoiceUrls",
        "firstFrameUrl",
        "firstFrameVersionId",
        "videoUrl",
        "videoVersionId",
    ):
        assert key not in request, f"plain r2v payload grew key {key}"


def test_resume_admitted_video_rejects_explicit_force_storyboard(
    tmp_path,
    monkeypatch,
) -> None:
    """CR round-2 negative: replaying the genuine historical digest is
    only safe while inputs are untouched. Flipping force_storyboard
    after admit is a real input change — the claim must fail (task
    re-queues), never silently reuse the old digest."""

    from unittest.mock import AsyncMock

    services = _services(tmp_path, monkeypatch)
    task_id = _dispatch(services).task_id
    provider = AsyncMock()
    provider.submit.return_value = "paid-once"
    worker = FileR2VExecutionService(services, provider=provider)
    historical = (
        "sha256:813f46236c95cc475293f2e12f19c079f53e98be2be57a86a"
        "a628b7aa5fbb955"
    )

    def restore_historical_fingerprint(state):
        return state.model_copy(
            update={
                "request": {
                    **state.request,
                    "projectInputFingerprint": historical,
                },
            },
        )

    state = worker._update_state_sync(
        PROJECT_ID,
        task_id,
        restore_historical_fingerprint,
    )
    base = services.projects.read(PROJECT_ID)
    candidate = base.project.model_dump(mode="json")
    elements = candidate["timelines"]["items"]["timeline:main"][
        "elements_by_id"
    ]
    elements[ELEMENT_ID]["creation"]["force_storyboard"] = True
    services.commits.commit(
        base=base,
        candidate=candidate,
        origin=ChangeOrigin.FRONTEND_EDIT,
        review_policy=ReviewPolicy.AUTO_FIX,
    )
    task = worker.executions.get_task(PROJECT_ID, task_id)
    assert asyncio.run(worker._submit(task, state)) is False
    assert provider.submit.await_count == 0


def test_startup_recovery_cancels_orphaned_queued_runs(tmp_path, monkeypatch):
    """Startup must fail Runs no executor can ever pick up again.

    Wiring guard: the reconciler once existed with no caller, so an orphaned
    QUEUED Run survived every restart and the progress projection kept showing
    it as waiting forever.
    """

    services = r2v_project_services(
        tmp_path,
        monkeypatch,
        project_id=PROJECT_ID,
        name="Orphan Recovery",
    )
    executions = ProjectExecutionStore(services.root)
    executions.create_run(
        SpecialistRunRecord(
            run_id="run-orphan",
            project_id=PROJECT_ID,
            round_id="round-orphan",
            role=SpecialistRole.VISUAL_DEVELOPMENT,
            target_refs=[f"element:{ELEMENT_ID}"],
            input_generation=1,
            input_etag="sha256:input",
            caused_by_request_id="request-orphan",
            caused_by_message_id="message-orphan",
            caused_by_message_seq=1,
            review_policy=ReviewPolicy.REQUIRE_REVIEW,
        ),
    )
    # The real window is five minutes.  Shorten it rather than backdate the run
    # head so the assertion stays about the call site, not about the clock.
    monkeypatch.setattr(
        r2v_execution,
        "reconcile_orphaned_queued_runs",
        functools.partial(reconcile_orphaned_queued_runs, grace=timedelta(0)),
    )

    asyncio.run(
        FileR2VExecutionService(services, provider=object()).recover_all(),
    )

    orphan = executions.get_run(PROJECT_ID, "run-orphan")
    assert orphan.status is SpecialistRunStatus.CANCELLED
    assert "ORPHANED_QUEUED_RUN" in orphan.final_summary_text


def test_startup_recovery_survives_a_failing_reconciler(tmp_path, monkeypatch):
    """A reconciler fault must not cost the caller its recovery report.

    Both reconciliations run after the recovery loop has already restarted
    work, and the media startup treats an exception escaping recover_all() as
    fatal for the whole runtime.  Without a guard one damaged Project would
    discard ``recovered`` and veto every healthy Project with it.  The two
    guards are separate on purpose, so the first failure must not take the
    second reconciliation down.
    """

    services = r2v_project_services(
        tmp_path,
        monkeypatch,
        project_id=PROJECT_ID,
        name="Reconciler Fault",
    )

    def _boom(*_args, **_kwargs):
        raise ExecutionStoreError("Project does not exist: project-broken")

    reached: list[tuple[str, ...]] = []

    def _spy(*args, **kwargs):
        reached.append(tuple(args[1]))
        return reconcile_orphaned_queued_runs(*args, **kwargs)

    monkeypatch.setattr(r2v_execution, "reconcile_terminal_task_runs", _boom)
    monkeypatch.setattr(r2v_execution, "reconcile_orphaned_queued_runs", _spy)

    recovered = asyncio.run(
        FileR2VExecutionService(services, provider=object()).recover_all(),
    )

    assert recovered == 0
    assert reached, "the orphan reconciliation must still run"
