# -*- coding: utf-8 -*-
"""Unit tests for qwenpaw.app.task_artifacts.

Result spilling, the download allowlist, traversal rejection, and
artifact cleanup on retention.
"""

# pylint: disable=protected-access,redefined-outer-name
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from qwenpaw.app import task_artifacts, task_store

pytestmark = [
    pytest.mark.unit,
    pytest.mark.p0,
]


@pytest.fixture
def artifacts_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "task_artifacts"
    monkeypatch.setattr(task_artifacts, "_ARTIFACTS_DIR", target)
    monkeypatch.setattr(
        task_store,
        "_TASKS_PATH",
        tmp_path / "background_tasks.json",
    )
    return target


def _large_result() -> dict:
    return {
        "status": "completed",
        "session_id": "console:default",
        "output": [
            {
                "content": [
                    {
                        "type": "text",
                        "text": "x"
                        * (task_artifacts.MAX_INLINE_RESULT_BYTES + 100),
                    },
                ],
            },
        ],
    }


@pytest.mark.asyncio
async def test_small_result_stays_inline(artifacts_dir: Path):
    result = {"status": "completed", "output": [{"text": "hello"}]}
    inline, artifacts = await task_artifacts.prepare_result(
        "task-1",
        result,
    )
    assert inline == result
    assert artifacts == []
    assert not artifacts_dir.exists()


@pytest.mark.asyncio
async def test_large_result_spills_and_keeps_status(artifacts_dir: Path):
    result = _large_result()
    inline, artifacts = await task_artifacts.prepare_result(
        "task-1",
        result,
    )

    assert inline == {
        "status": "completed",
        "session_id": "console:default",
    }
    assert [item["name"] for item in artifacts] == ["result.json"]
    assert artifacts[0]["size"] > task_artifacts.MAX_INLINE_RESULT_BYTES

    stored_path = artifacts_dir / "task-1" / "result.json"
    assert json.loads(stored_path.read_text(encoding="utf-8")) == result
    assert (
        await task_artifacts.read_artifact("task-1", "result.json")
        == stored_path.read_bytes()
    )


@pytest.mark.asyncio
async def test_download_resolves_directory_off_loop(
    artifacts_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    await task_artifacts.prepare_result("task-1", _large_result())
    loop_thread = threading.get_ident()
    lookup = task_artifacts._existing_artifact_dir

    def checked_lookup(task_id: str) -> Path:
        assert threading.get_ident() != loop_thread
        return lookup(task_id)

    monkeypatch.setattr(
        task_artifacts,
        "_existing_artifact_dir",
        checked_lookup,
    )
    data = await task_artifacts.read_artifact("task-1", "result.json")
    assert json.loads(data) == _large_result()


@pytest.mark.asyncio
async def test_read_artifact_rejects_unknown_and_unsafe_names(
    artifacts_dir: Path,
):
    await task_artifacts.prepare_result("task-1", _large_result())

    with pytest.raises(KeyError):
        await task_artifacts.read_artifact("task-1", "other.json")
    with pytest.raises(KeyError):
        await task_artifacts.read_artifact(
            "task-1",
            "../background_tasks.json",
        )
    with pytest.raises(ValueError):
        await task_artifacts.read_artifact("../task-1", "result.json")
    with pytest.raises(OSError):
        await task_artifacts.read_artifact("task-missing", "result.json")


@pytest.mark.asyncio
async def test_purge_deletes_artifacts_and_sweeps_orphans(
    artifacts_dir: Path,
):
    await task_artifacts.prepare_result("task-old", _large_result())
    (artifacts_dir / "task-ghost").mkdir(parents=True)

    old = task_store.new_task_record(
        task_id="task-old",
        caller_session_id="s1",
        state=task_store.STATE_COMPLETED,
    )
    old["finished_at"] = time.time() - 10 * 24 * 3600
    await task_store.create_task(old)

    assert await task_store.purge_expired() == 1
    assert not (artifacts_dir / "task-old").exists()
    assert not (artifacts_dir / "task-ghost").exists()
