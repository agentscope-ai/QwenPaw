# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=redefined-outer-name,unused-argument,protected-access
"""Source video observation and frame-reading task lifecycles."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from api.file_asset_routes import _AssetInput, _ingest_many_sync
from domain.enums import TaskKind, TaskStatus
from domain.errors import ValidationError
from services.media import source_observation, source_video_reader
from services.media.source_observation import (
    OBSERVE_MIN_WINDOW_MS,
    SourceObservationService,
)
from services.media.source_video_reader import (
    MIN_FRAMES,
    SourceVideoReaderService,
    _uniform_downsample,
    resolve_video_frame_ref,
    video_frame_ref,
)
from services.project_files.facade import CreatorFileServices
from services.project_files.models import Project
from services.runtime_files.execution_models import TaskAttemptStatus


def _service(tmp_path: Path):
    media = tmp_path / "projects" / "project-1" / "assets" / "clip.mp4"
    media.parent.mkdir(parents=True, exist_ok=True)
    media.write_bytes(b"\x00" * 32)
    source = SimpleNamespace(
        logical_asset_id="asset-1",
        selected_asset_version_id="version-1",
    )
    version = SimpleNamespace(version_id="version-1", file_id="file-1")
    indexed = SimpleNamespace(relative_uri="assets/clip.mp4")
    project = SimpleNamespace(
        sources=SimpleNamespace(
            sources=SimpleNamespace(items={"source-1": source}),
        ),
        assets=SimpleNamespace(
            source_versions_by_id={"version-1": version},
            files_by_id={"file-1": indexed},
        ),
    )
    snapshot = SimpleNamespace(project=project)
    root = tmp_path / "runtime"
    root.mkdir(parents=True, exist_ok=True)
    projects = SimpleNamespace(
        read=lambda project_id: snapshot,
        project_root=lambda project_id: str(
            tmp_path / "projects" / project_id,
        ),
    )
    services = SimpleNamespace(root=root, projects=projects)
    return SourceObservationService(services)


class _Executions:
    def __init__(self) -> None:
        self.tasks: dict[str, SimpleNamespace] = {}
        self.created: list = []
        self.completed: list = []
        self.failures: list = []

    def seed(self, task_id: str, status: TaskStatus) -> SimpleNamespace:
        record = SimpleNamespace(
            task_id=task_id,
            status=status,
            kind=TaskKind.OBSERVE_SOURCE_CLIP,
            metadata={
                "targetRef": "asset:asset-1",
                "assetVersionId": "version-1",
                "startMs": 0,
                "endMs": 5000,
                "question": "出现了什么？",
                "localPath": "clip.mp4",
            },
            last_attempt_seq=1 if status is TaskStatus.RUNNING else 0,
        )
        self.tasks[task_id] = record
        return record

    def get_task(self, project_id, task_id):
        from services.runtime_files.errors import RecordNotFoundError

        if task_id not in self.tasks:
            raise RecordNotFoundError(task_id)
        return self.tasks[task_id]

    def create_task(self, candidate):
        record = SimpleNamespace(
            task_id=candidate.task_id,
            status=TaskStatus.QUEUED,
            kind=candidate.kind,
            metadata=dict(candidate.metadata),
            last_attempt_seq=0,
        )
        self.tasks[record.task_id] = record
        self.created.append(record)
        return record

    def append_attempt(self, project_id, task_id, **kwargs):
        record = self.tasks[task_id]
        if kwargs["status"].name == "RUNNING":
            record.status = TaskStatus.RUNNING
            record.last_attempt_seq += 1
        else:
            record.status = TaskStatus(kwargs["status"].value)
            self.completed.append(kwargs)
            if kwargs.get("error"):
                self.failures.append(kwargs["error"])
        return SimpleNamespace(**kwargs)

    def transition_task(self, project_id, task_id, **kwargs):
        record = self.tasks[task_id]
        record.status = kwargs["status"]
        updates = kwargs.get("updates") or {}
        if updates.get("error"):
            self.failures.append(updates["error"])
        return record

    def list_tasks(self, project_id):
        return list(self.tasks.values())

    def list_active_tasks(self, project_id):
        # Mirror the production active index: only non-terminal heads are
        # offered to recovery, so a SUCCEEDED task is never re-visited.
        return [
            task
            for task in self.tasks.values()
            if task.status in (TaskStatus.QUEUED, TaskStatus.RUNNING)
        ]


def _schedule(service, *, end_ms: int = 5000, idempotency_key: str = "call-1"):
    return service.schedule_observe_clip(
        project_id="project-1",
        logical_asset_id="asset-1",
        start_ms=0,
        end_ms=end_ms,
        question="出现了什么？",
        idempotency_key=idempotency_key,
    )


async def _schedule_and_await(service, **kwargs) -> SimpleNamespace:
    task = await _schedule(service, **kwargs)
    worker = service._jobs.get(task.task_id)
    if worker is not None:
        await worker
    return task


def test_window_below_minimum_is_rejected(tmp_path) -> None:
    service = _service(tmp_path)
    with pytest.raises(ValidationError, match="too small"):
        asyncio.run(_schedule(service, end_ms=OBSERVE_MIN_WINDOW_MS - 1))


def test_schedule_creates_task_and_worker_succeeds(
    tmp_path,
    monkeypatch,
) -> None:
    service = _service(tmp_path)
    executions = _Executions()
    service.executions = executions
    monkeypatch.setattr(
        source_observation,
        "clip_segment_for_transport_sync",
        lambda local, out, start, end: out.write_bytes(b"clip") or out,
    )
    monkeypatch.setattr(
        source_observation.vlm_model,
        "multimodal_media_part",
        lambda uri, kind, fps: {
            "type": "video_url",
            "video_url": {"url": uri},
        },
    )

    async def fake_chat(content, **kwargs):
        return "00:01.000 出现了目标画面。"

    monkeypatch.setattr(
        source_observation.vlm_model,
        "chat_completion",
        fake_chat,
    )

    task = asyncio.run(_schedule_and_await(service))
    assert executions.created
    assert executions.created[0].kind is TaskKind.OBSERVE_SOURCE_CLIP
    assert executions.completed
    assert executions.completed[0]["status"].name == "SUCCEEDED"
    output = executions.completed[0]["output"]
    assert output["windowMs"] == [0, 5000]
    assert "目标画面" in output["answer"]
    replay = asyncio.run(_schedule(service))
    assert replay.task_id == task.task_id
    assert len(executions.created) == 1


def test_worker_failure_marks_task_failed(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path)
    executions = _Executions()
    service.executions = executions

    def failing_clip(*_args):
        raise RuntimeError("encode exploded")

    monkeypatch.setattr(
        source_observation,
        "clip_segment_for_transport_sync",
        failing_clip,
    )

    asyncio.run(_schedule_and_await(service))
    assert executions.failures
    assert executions.failures[0]["code"] == "OBSERVE_CLIP_FAILED"


def test_replay_fails_closed_on_an_orphaned_running_task(tmp_path) -> None:
    # Replay must not return a RUNNING record that no live worker owns.
    service = _service(tmp_path)
    executions = _Executions()
    service.executions = executions
    task_id = source_observation._stable_id("observe", "project-1", "call-1")
    executions.seed(task_id, TaskStatus.RUNNING)

    replay = asyncio.run(_schedule(service))

    assert replay.status is TaskStatus.FAILED
    assert executions.failures
    assert "process restarted" in executions.failures[0]["message"]


def test_startup_recovery_terminalizes_orphaned_tasks(tmp_path) -> None:
    service = _service(tmp_path)
    executions = _Executions()
    service.executions = executions
    executions.seed("task-running", TaskStatus.RUNNING)
    executions.seed("task-queued", TaskStatus.QUEUED)
    executions.seed("task-done", TaskStatus.SUCCEEDED)
    service.services.projects.discover_project_ids = lambda: ["project-1"]
    source_observation._SERVICES[str(service.services.root)] = service
    try:
        recovered = source_observation.recover_interrupted_source_observations(
            service.services,
        )
    finally:
        source_observation.clear_source_observation_service_registry()

    assert recovered == 2
    assert executions.tasks["task-running"].status is TaskStatus.FAILED
    assert executions.tasks["task-queued"].status is TaskStatus.FAILED
    assert executions.tasks["task-done"].status is TaskStatus.SUCCEEDED
    assert all(
        "process restart" in failure["message"]
        for failure in executions.failures
    )


def _uploaded_source_service(tmp_path: Path):
    """One real Project with one uploaded source and the real Task store."""

    services = CreatorFileServices.create(tmp_path.resolve())
    services.projects.create(Project.new(project_id="project-1", name="One"))
    result, _replayed = _ingest_many_sync(
        services,
        project_id="project-1",
        key="asset-1",
        inputs=[
            _AssetInput(
                name="source.mp4",
                content=b"verified-source-bytes",
                media_type="video/mp4",
            ),
        ],
        attach_source=True,
        scope="source-observation-test",
    )
    item = result["items"][0]
    return (
        SourceObservationService(services),
        str(item["assetId"]),
        str(item["assetVersionId"]),
    )


def test_cancel_for_asset_stops_worker_and_cancelles_task(
    tmp_path,
    monkeypatch,
) -> None:
    """Deleting the source must stop the VLM call, not only the record.

    Only the clip encode and the provider round trip are faked: admission,
    the durable Task and its CANCELLED transition run against the real file
    store. A worker left alive would keep billing the VLM and publish a
    SUCCEEDED observation of media that no longer exists.
    """

    service, logical_asset_id, version_id = _uploaded_source_service(tmp_path)
    provider_entered = asyncio.Event()
    provider_release = asyncio.Event()

    def fake_clip(_local, out_path, _start, _end):
        out_path.write_bytes(b"clip")
        return out_path

    async def hanging_chat(_content, **_kwargs):
        provider_entered.set()
        await provider_release.wait()
        return "00:01.000 出现了目标画面。"

    monkeypatch.setattr(
        source_observation,
        "clip_segment_for_transport_sync",
        fake_clip,
    )
    monkeypatch.setattr(
        source_observation.vlm_model,
        "chat_completion",
        hanging_chat,
    )

    async def scenario():
        task = await service.schedule_observe_clip(
            project_id="project-1",
            logical_asset_id=logical_asset_id,
            start_ms=0,
            end_ms=5000,
            question="出现了什么？",
            idempotency_key="observe-cancel-1",
        )
        worker = service._jobs[task.task_id]
        await asyncio.wait_for(provider_entered.wait(), timeout=30.0)
        running = service.executions.get_task("project-1", task.task_id)
        assert running.status is TaskStatus.RUNNING
        # Another asset's deletion must not revoke this observation.
        assert (
            await service.cancel_for_asset(
                "project-1",
                logical_asset_id="asset-other",
                version_id="version-other",
            )
            == 0
        )
        assert not worker.done()
        revoked = await service.cancel_for_asset(
            "project-1",
            logical_asset_id=logical_asset_id,
            version_id=version_id,
        )
        provider_release.set()
        await asyncio.sleep(0.05)
        return task.task_id, worker, revoked

    task_id, worker, revoked = asyncio.run(scenario())

    assert revoked == 1
    assert worker.cancelled()
    assert not service._jobs
    assert not service._job_specs
    settled = service.executions.get_task("project-1", task_id)
    assert settled.status is TaskStatus.CANCELLED
    assert settled.error == {
        "code": "SOURCE_ASSET_DELETED",
        "message": "Source asset was deleted",
    }
    attempts = service.executions.list_task_attempts("project-1", task_id)
    assert [event.status for event in attempts] == [
        TaskAttemptStatus.RUNNING,
    ], "a revoked observation must never publish its answer"


def test_cancel_for_asset_matches_by_version_id(tmp_path, monkeypatch) -> None:
    # The Task carries the version it reads, so a version-level deletion
    # reaches the observation even when the logical asset id differs (an
    # older version of the same logical asset keeps its own worker alive).
    service, logical_asset_id, version_id = _uploaded_source_service(tmp_path)
    entered = asyncio.Event()

    async def hanging_chat(_content, **_kwargs):
        entered.set()
        await asyncio.Event().wait()
        return "不应到达"

    monkeypatch.setattr(
        source_observation,
        "clip_segment_for_transport_sync",
        lambda _local, out, _start, _end: out.write_bytes(b"clip") or out,
    )
    monkeypatch.setattr(
        source_observation.vlm_model,
        "chat_completion",
        hanging_chat,
    )

    async def scenario():
        task = await service.schedule_observe_clip(
            project_id="project-1",
            logical_asset_id=logical_asset_id,
            start_ms=0,
            end_ms=5000,
            question="出现了什么？",
            idempotency_key="observe-cancel-version",
        )
        await asyncio.wait_for(entered.wait(), timeout=30.0)
        revoked = await service.cancel_for_asset(
            "project-1",
            logical_asset_id="asset-other",
            version_id=version_id,
        )
        return task.task_id, revoked

    task_id, revoked = asyncio.run(scenario())

    assert revoked == 1
    assert (
        service.executions.get_task("project-1", task_id).status
        is TaskStatus.CANCELLED
    )


def test_uniform_downsample_converges_to_budget() -> None:
    frames = [(float(i), b"x" * 1000) for i in range(20)]
    kept = _uniform_downsample(frames, 5000)
    assert MIN_FRAMES <= len(kept) <= 5
    # First/last coverage is preserved by uniform index mapping.
    assert kept[0][0] == 0.0
    assert kept[-1][0] == 19.0


def _video_reader_service(tmp_path: Path):
    media = tmp_path / "projects" / "project-1" / "assets" / "clip.mp4"
    media.parent.mkdir(parents=True, exist_ok=True)
    media.write_bytes(b"\x00" * 32)
    source = SimpleNamespace(
        logical_asset_id="asset-1",
        selected_asset_version_id="version-1",
    )
    project = SimpleNamespace(
        sources=SimpleNamespace(
            sources=SimpleNamespace(items={"source-1": source}),
        ),
        assets=SimpleNamespace(
            source_versions_by_id={
                "version-1": SimpleNamespace(
                    version_id="version-1",
                    file_id="file-1",
                ),
            },
            files_by_id={
                "file-1": SimpleNamespace(relative_uri="assets/clip.mp4"),
            },
        ),
    )
    snapshot = SimpleNamespace(project=project)
    root = tmp_path / "runtime"
    root.mkdir(parents=True, exist_ok=True)
    projects = SimpleNamespace(
        read=lambda project_id: snapshot,
        project_root=lambda project_id: str(
            tmp_path / "projects" / project_id,
        ),
    )
    services = SimpleNamespace(root=root, projects=projects)
    return SourceVideoReaderService(services)


class _VideoReadExecutions:
    def __init__(self) -> None:
        self.tasks: dict[str, SimpleNamespace] = {}
        self.succeeded: list = []
        self.failures: list = []

    def seed(self, task_id: str, status: TaskStatus) -> SimpleNamespace:
        record = SimpleNamespace(
            task_id=task_id,
            status=status,
            kind=TaskKind.READ_SOURCE_VIDEO,
            metadata={
                "targetRef": "asset:asset-1",
                "assetVersionId": "version-1",
                "budget": "normal",
                "fps": 0,
                "startMs": None,
                "endMs": None,
                "maxFrames": 16,
                "localPath": "clip.mp4",
            },
            last_attempt_seq=1 if status is TaskStatus.RUNNING else 0,
        )
        self.tasks[task_id] = record
        return record

    def get_task(self, project_id, task_id):
        from services.runtime_files.errors import RecordNotFoundError

        if task_id not in self.tasks:
            raise RecordNotFoundError(task_id)
        return self.tasks[task_id]

    def create_task(self, candidate):
        record = SimpleNamespace(
            task_id=candidate.task_id,
            status=TaskStatus.QUEUED,
            kind=candidate.kind,
            metadata=dict(candidate.metadata),
            last_attempt_seq=0,
        )
        self.tasks[record.task_id] = record
        return record

    def append_attempt(self, project_id, task_id, **kwargs):
        record = self.tasks[task_id]
        if kwargs["status"].name == "RUNNING":
            record.status = TaskStatus.RUNNING
        else:
            record.status = TaskStatus(kwargs["status"].value)
            if kwargs.get("output"):
                self.succeeded.append(kwargs["output"])
            if kwargs.get("error"):
                self.failures.append(kwargs["error"])
        record.last_attempt_seq += 1
        return SimpleNamespace(**kwargs)

    def transition_task(self, project_id, task_id, **kwargs):
        record = self.tasks[task_id]
        record.status = kwargs["status"]
        updates = kwargs.get("updates") or {}
        if updates.get("error"):
            self.failures.append(updates["error"])
        return record


def _schedule_video_read(service):
    return service.schedule_read_source_video(
        project_id="project-1",
        logical_asset_id="asset-1",
        idempotency_key="call-1",
    )


def test_schedule_persists_frames_and_refs(tmp_path, monkeypatch) -> None:
    service = _video_reader_service(tmp_path)
    service.executions = _VideoReadExecutions()
    monkeypatch.setattr(
        source_video_reader,
        "read_video_frames_sync",
        lambda path, **kwargs: {
            "frames": [(0.0, b"frame0"), (5.0, b"frame1")],
            "duration": 10.0,
            "fps_used": 0.2,
            "target_h": 288,
            "target_w": 512,
        },
    )

    async def run():
        task = await _schedule_video_read(service)
        worker = service._jobs.get(task.task_id)
        if worker is not None:
            await worker
        return task

    task = asyncio.run(run())
    assert (
        service.executions.tasks[task.task_id].kind
        is TaskKind.READ_SOURCE_VIDEO
    )
    output = service.executions.succeeded[0]
    assert output["frameCount"] == 2
    refs = output["frameImageRefs"]
    assert refs[0]["ref"] == video_frame_ref("version-1", 0)
    assert refs[1]["ref"] == video_frame_ref("version-1", 5000)
    project_root = tmp_path / "projects" / "project-1"
    resolved = resolve_video_frame_ref(project_root, refs[1]["ref"])
    assert resolved is not None and resolved[2].read_bytes() == b"frame1"
    replay = asyncio.run(_schedule_video_read(service))
    assert replay.task_id == task.task_id


def test_video_read_replay_rejects_an_orphaned_task(tmp_path) -> None:
    # Replay must not return a RUNNING record that no live worker owns.
    service = _video_reader_service(tmp_path)
    executions = _VideoReadExecutions()
    service.executions = executions
    task_id = source_video_reader._stable_id(
        "readvideo",
        "project-1",
        "call-1",
    )
    executions.seed(task_id, TaskStatus.RUNNING)

    replay = asyncio.run(_schedule_video_read(service))

    assert replay.status is TaskStatus.FAILED
    assert executions.failures
    assert "process restarted" in executions.failures[0]["message"]


def test_cancel_for_asset_stops_the_worker_before_frames_persist(
    tmp_path,
    monkeypatch,
) -> None:
    # Deleting the asset must revoke the coroutine, not only its Task: an
    # unrevoked read would finish extracting and then write frames of media
    # that no longer exists.
    service = _video_reader_service(tmp_path)
    executions = _VideoReadExecutions()
    service.executions = executions
    entered = threading.Event()
    hold = threading.Event()

    def blocked_extraction(path, **kwargs):
        entered.set()
        hold.wait(30)
        return {
            "frames": [(0.0, b"frame0")],
            "duration": 10.0,
            "fps_used": 0.1,
            "target_h": 288,
            "target_w": 512,
        }

    monkeypatch.setattr(
        source_video_reader,
        "read_video_frames_sync",
        blocked_extraction,
    )
    persisted: list = []
    monkeypatch.setattr(
        service,
        "_persist_frames",
        lambda job, extraction: persisted.append(job.task_id) or {},
    )

    async def run():
        task = await _schedule_video_read(service)
        worker = service._jobs[task.task_id]
        await asyncio.to_thread(entered.wait, 30)
        revoked = await service.cancel_for_asset(
            "project-1",
            logical_asset_id="asset-1",
            version_id="version-1",
        )
        unrelated = await service.cancel_for_asset(
            "project-1",
            logical_asset_id="asset-other",
            version_id="version-other",
        )
        return task, worker, revoked, unrelated

    try:
        task, worker, revoked, unrelated = asyncio.run(run())
    finally:
        hold.set()

    assert revoked == 1
    assert worker.cancelled()
    assert unrelated == 0, "a read of another asset must survive this"
    assert (
        executions.tasks[task.task_id].status is TaskStatus.CANCELLED
    ), "the record a cancellation left behind must still terminalize"
    assert {
        "code": "SOURCE_ASSET_DELETED",
        "message": "Source asset was deleted",
    } in executions.failures
    assert not persisted, "a revoked read must not write any frame"
    assert not service._jobs and not service._job_specs
