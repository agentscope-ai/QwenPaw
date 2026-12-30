# -*- coding: utf-8 -*-
"""Result artifacts for console background chat tasks.

Small results stay inline in the task record. A result larger than
``MAX_INLINE_RESULT_BYTES`` is written to
``WORKING_DIR/task_artifacts/<task_id>/result.json`` instead; the record
keeps a minimal inline result (``status`` / ``session_id`` / ``error``)
plus an ``artifacts`` entry, so existing readers still see
``result.status`` without carrying the whole payload.

Downloads are restricted to an allowlist and resolved under the task's
own directory, so a caller cannot read arbitrary files.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any

from ..constant import WORKING_DIR
from ..utils.io_utils import (
    run_sync_io,
    write_text_atomic_async,
)

logger = logging.getLogger(__name__)

_ARTIFACTS_DIR = WORKING_DIR / "task_artifacts"
MAX_INLINE_RESULT_BYTES = 32 * 1024
RESULT_ARTIFACT_NAME = "result.json"
_ALLOWED_ARTIFACTS = frozenset({RESULT_ARTIFACT_NAME})
_INLINE_RESULT_KEYS = ("status", "session_id", "error")
_SAFE_TASK_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def artifact_dir(task_id: str) -> Path:
    """Return the artifact directory for one task."""
    if not _SAFE_TASK_ID.fullmatch(str(task_id)):
        raise ValueError(f"invalid task id: {task_id!r}")
    return _ARTIFACTS_DIR / str(task_id)


def _allowed_artifact_name(name: str) -> str:
    """Return the canonical allowlisted artifact name."""
    for allowed in _ALLOWED_ARTIFACTS:
        if allowed == name:
            return allowed
    raise KeyError(name)


def _existing_artifact_dir(task_id: str) -> Path:
    """Return the existing artifact directory for one task.

    The directory is matched among existing entries instead of joining
    the caller-supplied id, so the path used for reads never contains
    unchecked input.
    """
    if not _SAFE_TASK_ID.fullmatch(str(task_id)):
        raise ValueError(f"invalid task id: {task_id!r}")
    wanted = str(task_id)
    for entry in _ARTIFACTS_DIR.iterdir():
        if entry.name == wanted and entry.is_dir():
            return entry
    raise FileNotFoundError(f"artifact directory not found: {task_id!r}")


async def prepare_result(
    task_id: str,
    result: Any,
) -> tuple[Any, list[dict[str, Any]]]:
    """Return ``(inline_result, artifacts)`` for one terminal result.

    A result at or below the threshold is returned unchanged. A larger
    result is written to ``result.json`` and reduced to the fields the
    existing ``result.status`` contract relies on.
    """
    if result is None:
        return None, []
    payload = json.dumps(result, ensure_ascii=False, indent=None)
    if len(payload.encode("utf-8")) <= MAX_INLINE_RESULT_BYTES:
        return result, []
    path = artifact_dir(task_id) / RESULT_ARTIFACT_NAME
    await write_text_atomic_async(
        path,
        payload,
        new_file_mode=0o644,
    )
    inline = {key: result[key] for key in _INLINE_RESULT_KEYS if key in result}
    artifact = {
        "name": RESULT_ARTIFACT_NAME,
        "size": len(payload.encode("utf-8")),
        "created_at": time.time(),
    }
    return inline, [artifact]


async def read_artifact(task_id: str, name: str) -> bytes:
    """Read one allowlisted artifact for an owned task.

    Raises :class:`KeyError` for names outside the allowlist (including
    traversal attempts) and :class:`OSError` when the file is missing.
    """
    return await run_sync_io(_read_artifact_sync, task_id, name)


def _read_artifact_sync(task_id: str, name: str) -> bytes:
    safe_name = _allowed_artifact_name(name)
    base = _existing_artifact_dir(task_id)
    path = (base / safe_name).resolve()
    if not path.is_relative_to(base.resolve()):
        raise KeyError(name)
    return path.read_bytes()


def delete_task_artifacts_sync(task_id: str) -> None:
    """Synchronous variant for callers that already hold a store lock."""
    try:
        base = artifact_dir(task_id)
    except ValueError:
        return
    shutil.rmtree(base, ignore_errors=True)


async def delete_task_artifacts(task_id: str) -> None:
    """Remove one task's artifact directory; missing is not an error."""
    await run_sync_io(delete_task_artifacts_sync, task_id)


def cleanup_orphans_sync(known_task_ids: set[str]) -> int:
    """Synchronous variant for callers that already hold a store lock."""
    if not _ARTIFACTS_DIR.is_dir():
        return 0
    removed = 0
    for entry in _ARTIFACTS_DIR.iterdir():
        if entry.is_dir() and entry.name not in known_task_ids:
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
    return removed


async def cleanup_orphans(known_task_ids: set[str]) -> int:
    """Drop artifact directories whose task record no longer exists."""
    return await run_sync_io(cleanup_orphans_sync, known_task_ids)
