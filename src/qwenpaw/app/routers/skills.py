# -*- coding: utf-8 -*-
"""Workspace and skill-pool APIs."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from qwenpaw.exceptions import (
    AppBaseException,
)

from ...installation_origin import InstallationOrigin, validated_origin
from ...agents.skill_system.hub import (
    SkillImportCancelled,
    search_hub_skills,
    import_pool_skill_from_hub,
    install_skill_from_hub,
)
from ...agents.skill_system import (
    SkillConflictError,
    SkillPoolService,
    SkillService,
    refresh_pool_automation,
    run_pool_auto_sync,
)

# The rollback root naming rule lives with the store that creates those
# directories, so the copy path and the installer cannot drift apart.
from ...agents.skill_system.store import ROLLBACK_ROOT_PREFIX
from ...agents.skill_system.registry import (
    BUILTIN_SKILL_LANGUAGES,
    get_pool_builtin_sync_status,
    get_pool_builtin_update_notice,
    import_builtin_skills,
    list_builtin_import_candidates,
    list_workspaces,
    reconcile_workspace_manifest,
    update_single_builtin,
)
from ...agents.skill_system.models import SkillRequirements
from ...agents.skill_system.store import (
    build_skill_metadata,
    default_workspace_manifest,
    get_workspace_skill_manifest_path,
    get_workspace_skills_dir,
    mutate_json,
    mutate_pool_manifest,
    normalize_skill_manifest_entry,
    read_pool_skill_automation,
    read_skill_content_and_metadata_from_dir,
    read_skill_manifest,
    read_skill_pool_manifest,
    resolve_pool_skill_dir,
    safe_skill_dir,
    suggest_conflict_name,
    with_cancel_checker,
)
from ...security.skill_scanner import SkillScanError
from ...utils.io_utils import rename_or_copy_directory
from ..inbox_store import append_event as append_inbox_event
from ..utils import check_upload_size, schedule_agent_reload

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/skills", tags=["skills"])

MAX_TAGS = 8
MAX_TAG_LENGTH = 16
# Existing Inbox filters use this released source value.
SKILL_AUTOMATION_INBOX_SOURCE = "skill_autoupdate"


async def _append_automation_event(
    *,
    event_type: str,
    status: str,
    severity: str,
    title: str,
    body: str,
    payload: dict[str, Any],
) -> bool:
    try:
        await append_inbox_event(
            agent_id="default",
            source_type=SKILL_AUTOMATION_INBOX_SOURCE,
            source_id="",
            event_type=event_type,
            status=status,
            severity=severity,
            title=title,
            body=body,
            payload=payload,
        )
        return True
    except Exception:  # pylint: disable=broad-except
        logger.exception("Failed to append Skill Pool automation event")
        return False


async def post_auto_sync_inbox(result: dict[str, Any] | None) -> bool:
    if not result:
        return False
    synced = [
        item for item in (result.get("synced") or []) if item.get("agents")
    ]
    failed = result.get("failed") or []
    if not synced and not failed:
        return False

    lines = [
        f"{item['skill']} → {', '.join(item.get('agents') or [])}"
        for item in synced
    ]
    lines.extend(
        f"{item['skill']} (failed) → "
        f"{', '.join(item.get('agents') or []) or 'unknown'}"
        for item in failed
    )
    failure_count = len(failed)
    title = (
        f"Auto Sync: {len(synced)} synced, {failure_count} failed"
        if failure_count
        else f"Auto Sync: {len(synced)} skill(s) synced"
    )
    return await _append_automation_event(
        event_type="auto_sync",
        status="error" if failure_count else "success",
        severity="error" if failure_count else "info",
        title=title,
        body="; ".join(lines),
        payload={"synced": synced, "failed": failed},
    )


async def post_pool_automation_inbox(
    result: dict[str, Any] | None,
) -> bool:
    if not result:
        return False
    pool_updated = result.get("pool_updated") or []
    pool_failed = result.get("pool_failed") or []
    synced = result.get("synced") or []
    sync_failed = result.get("sync_failed") or []
    if not pool_updated and not pool_failed:
        return await post_auto_sync_inbox(
            {"synced": synced, "failed": sync_failed},
        )

    lines = [
        f"{item['skill']}: {item.get('from_version') or '-'} → "
        f"{item.get('to_version') or '-'}"
        for item in pool_updated
    ]
    lines.extend(
        f"{item.get('skill', 'unknown')} (pool update failed)"
        for item in pool_failed
    )
    lines.extend(
        f"{item['skill']} → {', '.join(item.get('agents') or [])}"
        for item in synced
        if item.get("agents")
    )
    lines.extend(
        f"{item['skill']} (sync failed) → "
        f"{', '.join(item.get('agents') or []) or 'unknown'}"
        for item in sync_failed
    )
    failure_count = len(pool_failed) + len(sync_failed)
    return await _append_automation_event(
        event_type="auto_update",
        status="error" if failure_count else "success",
        severity="error" if failure_count else "info",
        title=(
            f"Auto Update: {len(pool_updated)} updated, "
            f"{failure_count} failed"
        ),
        body="; ".join(lines),
        payload={
            "pool_updated": pool_updated,
            "pool_failed": pool_failed,
            "synced": synced,
            "sync_failed": sync_failed,
        },
    )


async def _follow_auto_sync(skill_name: str | None = None) -> None:
    try:
        result = await asyncio.to_thread(
            run_pool_auto_sync,
            skill_name=skill_name,
        )
        await post_auto_sync_inbox(result)
    except Exception:
        logger.warning("Auto Sync follow-up failed", exc_info=True)


def _scan_error_payload(exc: SkillScanError) -> dict[str, Any]:
    """Normalize scanner exceptions into a stable API payload.

    Example response body:
        {
            "type": "security_scan_failed",
            "skill_name": "blocked_skill",
            "max_severity": "high",
            "findings": [...]
        }
    """
    result = exc.result
    return {
        "type": "security_scan_failed",
        "detail": str(exc),
        "skill_name": result.skill_name,
        "max_severity": result.max_severity.value,
        "findings": [
            {
                "severity": f.severity.value,
                "title": f.title,
                "description": f.description,
                "file_path": f.file_path,
                "line_number": f.line_number,
                "rule_id": f.rule_id,
            }
            for f in result.findings
        ],
    }


def _scan_error_response(exc: SkillScanError) -> JSONResponse:
    """Build a 422 JSON response for skill scan failures.

    Returns a JSONResponse so callers receive structured scan
    details rather than a bare HTTP error.
    """
    return JSONResponse(
        status_code=422,
        content=_scan_error_payload(exc),
    )


class SkillSpec(BaseModel):
    """Workspace skill metadata returned by list endpoints."""

    name: str
    description: str = ""
    version_text: str = ""
    source: str
    installation_origin: InstallationOrigin | None = None
    emoji: str = ""
    enabled: bool = False
    channels: list[str] = Field(default_factory=lambda: ["all"])
    preload: bool = False
    tags: list[str] = Field(default_factory=list)
    last_updated: str = ""


class SkillDetail(SkillSpec):
    """Workspace skill fields loaded only when its editor is opened."""

    content: str
    config: dict[str, Any] = Field(default_factory=dict)
    installed_from: str = ""
    requirements: SkillRequirements = Field(default_factory=SkillRequirements)


class PoolSkillSpec(BaseModel):
    """Skill-pool metadata returned by list endpoints."""

    name: str
    description: str = ""
    version_text: str = ""
    source: str
    installation_origin: InstallationOrigin | None = None
    emoji: str = ""
    external: bool = False
    external_path: str = ""
    sync_status: str = ""
    latest_version_text: str = ""
    tags: list[str] = Field(default_factory=list)
    last_updated: str = ""
    auto_sync: bool = False
    auto_update: bool = False


class PoolSkillDetail(PoolSkillSpec):
    """Skill-pool fields loaded only when its editor is opened."""

    content: str
    config: dict[str, Any] = Field(default_factory=dict)
    installed_from: str = ""
    requirements: SkillRequirements = Field(default_factory=SkillRequirements)
    builtin_language: str = ""
    available_builtin_languages: list[str] = Field(default_factory=list)
    auto_sync_targets: list[str] | None = None


class WorkspaceSkillSummary(BaseModel):
    agent_id: str
    agent_name: str = ""
    skill_names: list[str] = Field(default_factory=list)


class HubSkillSpec(BaseModel):
    slug: str
    name: str
    description: str = ""
    version: str = ""
    source_url: str = ""
    author: str = ""
    icon_url: str = ""


class BuiltinImportSpec(BaseModel):
    name: str
    description: str = ""
    version_text: str = ""
    current_version_text: str = ""
    current_source: str = ""
    current_language: str = ""
    available_languages: list[str] = Field(default_factory=list)
    languages: dict[str, dict[str, Any]] = Field(default_factory=dict)
    status: str = ""


class BuiltinRemovedSpec(BaseModel):
    name: str
    description: str = ""
    current_version_text: str = ""
    current_source: str = ""


class BuiltinUpdateNotice(BaseModel):
    fingerprint: str = ""
    has_updates: bool = False
    total_changes: int = 0
    actionable_skill_names: list[str] = Field(default_factory=list)
    added: list[BuiltinImportSpec] = Field(default_factory=list)
    missing: list[BuiltinImportSpec] = Field(default_factory=list)
    updated: list[BuiltinImportSpec] = Field(default_factory=list)
    removed: list[BuiltinRemovedSpec] = Field(default_factory=list)


class BuiltinImportSelection(BaseModel):
    skill_name: str
    language: str = ""


class ImportBuiltinRequest(BaseModel):
    skill_names: list[str] = Field(
        default_factory=list,
    )  # Deprecated: use imports
    imports: list[BuiltinImportSelection] = Field(default_factory=list)
    overwrite_conflicts: bool = False


class UpdateBuiltinRequest(BaseModel):
    language: str = ""
    only_if_newer: bool = False


class CreateSkillRequest(BaseModel):
    name: str
    content: str
    references: dict[str, Any] | None = None
    scripts: dict[str, Any] | None = None
    config: dict[str, Any] | None = None
    enable: bool = True


class UploadToPoolRequest(BaseModel):
    workspace_id: str
    skill_name: str
    overwrite: bool = False
    preview_only: bool = False


class PoolDownloadTarget(BaseModel):
    workspace_id: str


class DownloadFromPoolRequest(BaseModel):
    skill_name: str
    targets: list[PoolDownloadTarget] = Field(default_factory=list)
    all_workspaces: bool = False
    overwrite: bool = False
    preview_only: bool = False


class SkillConfigRequest(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)


class AutoSyncRequest(BaseModel):
    enabled: bool
    targets: list[str] | None = None


class SkillAutomationRequest(BaseModel):
    auto_update: bool | None = None
    auto_sync: AutoSyncRequest | None = None


class SavePoolSkillRequest(BaseModel):
    name: str
    content: str
    source_name: str | None = None
    config: dict[str, Any] | None = None
    overwrite: bool = False


class SaveSkillRequest(BaseModel):
    name: str
    content: str
    source_name: str | None = None
    config: dict[str, Any] | None = None
    overwrite: bool = False


class HubInstallRequest(BaseModel):
    provider_key: str | None = Field(
        default=None,
        description="Market source key",
    )
    bundle_url: str = Field(..., description="Skill URL")
    version: str = Field(default="", description="Optional version tag")
    enable: bool = Field(default=True, description="Enable after import")
    target_name: str = Field(default="", description="Optional renamed skill")


class HubInstallTaskStatus(str, Enum):
    PENDING = "pending"
    IMPORTING = "importing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class HubInstallTask(BaseModel):
    task_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    bundle_url: str
    version: str = ""
    enable: bool = True
    status: HubInstallTaskStatus = HubInstallTaskStatus.PENDING
    error: str | None = None
    result: dict[str, Any] | None = None
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)


_hub_install_tasks: dict[str, HubInstallTask] = {}
_hub_install_runtime_tasks: dict[str, asyncio.Task] = {}
_hub_install_cancel_events: dict[str, threading.Event] = {}
_hub_install_lock = asyncio.Lock()

_HUB_INSTALL_TASK_TTL_SECONDS = 10 * 60
_HUB_INSTALL_TASK_MAX_HISTORY = 100
_HUB_INSTALL_TERMINAL_STATUSES = frozenset(
    {
        HubInstallTaskStatus.COMPLETED,
        HubInstallTaskStatus.FAILED,
        HubInstallTaskStatus.CANCELLED,
    },
)

_ALLOWED_ZIP_TYPES = {
    "application/zip",
    "application/x-zip-compressed",
    "application/octet-stream",
}


class PoolDownloadState(str, Enum):
    """What a pool download job reports; nothing in between.

    There is deliberately no progress state. A client shows "downloading"
    from its own request and ``CANCELLING`` once it has asked to cancel.
    ``RUNNING`` and ``CANCELLING`` are both non-terminal, so a client keeps
    polling through either one until the worker writes the real outcome.
    """

    RUNNING = "running"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PoolDownloadJob(BaseModel):
    """The handle a client polls instead of holding one request open.

    ``job_id`` is opaque and carries no progress information: there is no
    percentage, no file count and no total to render as a progress bar.
    ``error`` is set only when the job failed, so a client can report why
    without a second endpoint for it. ``result`` keeps the structured payload
    that came with that outcome (scan findings for a rejected install, or the
    downloaded workspaces for a completed one), so the console can show the
    same detail the blocking endpoint returns in its response body.
    Failed and cancelled jobs also report incomplete rollback steps in
    ``result.restore_failures``. Verify those workspaces before retrying.
    """

    job_id: str
    state: PoolDownloadState = PoolDownloadState.RUNNING
    error: str | None = None
    result: dict[str, Any] | None = None


class _PoolDownloadJob(BaseModel):
    """Server-side record of one job, richer than the handle it hands out."""

    job_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    skill_name: str
    workspace_ids: list[str] = Field(default_factory=list)
    state: PoolDownloadState = PoolDownloadState.RUNNING
    error: str | None = None
    result: dict[str, Any] | None = None
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)


_pool_download_jobs: dict[str, _PoolDownloadJob] = {}
_pool_download_runtime_jobs: dict[str, asyncio.Task] = {}
_pool_download_cancel_events: dict[str, threading.Event] = {}
_pool_download_jobs_lock = asyncio.Lock()

_POOL_DOWNLOAD_JOB_TTL_SECONDS = 10 * 60
_POOL_DOWNLOAD_JOB_MAX_HISTORY = 100
_POOL_DOWNLOAD_TERMINAL_STATES = frozenset(
    {
        PoolDownloadState.COMPLETED,
        PoolDownloadState.FAILED,
        PoolDownloadState.CANCELLED,
    },
)

# ``POST /pool/download`` runs its blocking body in a worker thread. Before
# that change a copy held the event loop for its whole run, so two downloads
# could never overlap; offloading the copy opens that door. Preflight +
# install is a check-then-write over a workspace, so two overlapping requests
# could both pass preflight and then one request's rollback would restore a
# snapshot taken before the other had installed. Serialize the whole
# check-and-install per workspace, so the second request re-preflights against
# whatever the first one left behind.
_pool_download_locks_guard = threading.Lock()
_pool_download_locks: dict[str, threading.Lock] = {}


def _pool_download_lock(workspace_id: str) -> threading.Lock:
    with _pool_download_locks_guard:
        lock = _pool_download_locks.get(workspace_id)
        if lock is None:
            lock = threading.Lock()
            _pool_download_locks[workspace_id] = lock
        return lock


@dataclass(frozen=True)
class _ResolvedDownloadTarget:
    """One workspace a download will write to, with its directory pinned.

    Resolved once per request and then reused for locking, preflight and
    execution. Resolving ``all_workspaces`` a second time would let a
    workspace appear in between and enter the execution plan without its
    lock held.
    """

    workspace_id: str
    workspace_dir: Path


def _resolve_download_targets(
    body: DownloadFromPoolRequest,
) -> list[_ResolvedDownloadTarget]:
    """Resolve every workspace a download request writes to — exactly once.

    An explicit target set is taken as-is; ``all_workspaces`` is expanded
    here so the expansion and the locks below cannot disagree.
    """
    if body.all_workspaces:
        return [
            _ResolvedDownloadTarget(
                str(workspace["agent_id"]),
                Path(workspace["workspace_dir"]),
            )
            for workspace in list_workspaces()
        ]
    return [
        _ResolvedDownloadTarget(
            target.workspace_id,
            _workspace_dir_for_agent(target.workspace_id),
        )
        for target in body.targets
    ]


def _pool_download_lock_keys(
    targets: list[_ResolvedDownloadTarget],
) -> list[str]:
    """Workspace ids to lock, in a stable order.

    Sorted so two requests that touch the same set of workspaces always take
    their locks in the same order and cannot deadlock. Derived from the
    resolved targets rather than from the request: preflight has to run
    inside the locks, so it cannot be what picks the keys, and resolving the
    list again here would lock a different set than the one executed.
    """
    return sorted({target.workspace_id for target in targets})


def _workspace_dir_for_agent(agent_id: str) -> Path:
    for workspace in list_workspaces():
        if workspace["agent_id"] == agent_id:
            return Path(workspace["workspace_dir"])
    raise HTTPException(
        status_code=404,
        detail=f"Workspace '{agent_id}' not found",
    )


_ROLLBACK_ROOT_PREFIX = ROLLBACK_ROOT_PREFIX
_RESTORE_FAILED_MARKER = ".restore_failed"


def _snapshot_workspace_skill(
    workspace_dir: Path,
    skill_name: str,
) -> dict[str, Any]:
    manifest = read_skill_manifest(workspace_dir)
    entry = manifest.get("skills", {}).get(skill_name)
    skill_dir = workspace_dir / "skills" / skill_name
    backup_dir: Path | None = None
    if skill_dir.exists():
        # Backups live beside the skill under ``skills/`` so a restore is a
        # sibling rename rather than a second copy; the dotted name keeps them
        # out of skill scans. Directory creation and the copy are one attempt:
        # the workspace can accept the directory and still refuse the copy,
        # and only then does the system temp directory get a turn.
        prefix = f"{_ROLLBACK_ROOT_PREFIX}{skill_name}_"
        backup_dir = None
        last_error: OSError | None = None
        for parent in (skill_dir.parent, None):
            backup_root: Path | None = None
            try:
                backup_root = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
                candidate = backup_root / skill_name
                shutil.copytree(skill_dir, candidate)
                backup_dir = candidate
                break
            except OSError as exc:  # try the system temp directory next
                last_error = exc
                if backup_root is not None:
                    shutil.rmtree(backup_root, ignore_errors=True)
        else:
            if last_error is not None:
                raise last_error
    return {
        "workspace_dir": workspace_dir,
        "skill_name": skill_name,
        "entry": copy.deepcopy(entry) if entry is not None else None,
        "backup_dir": backup_dir,
    }


def _restore_workspace_skill(snapshot: dict[str, Any]) -> None:
    workspace_dir = Path(snapshot["workspace_dir"])
    skill_name = str(snapshot["skill_name"])
    skill_dir = workspace_dir / "skills" / skill_name
    backup_dir = snapshot.get("backup_dir")
    entry = snapshot.get("entry")

    # A replay must not start by deleting the target: the first pass consumed
    # the backup by renaming it back, so there would be nothing to restore.
    # The manifest write and cleanup still run, since those are what a retry
    # can still fail on.
    if not snapshot.get("files_restored"):
        if backup_dir is None:
            # Nothing to put back: the skill did not exist before the install,
            # so undoing it means removing what was copied in.
            if skill_dir.exists():
                shutil.rmtree(skill_dir)
            snapshot["files_restored"] = True
        elif Path(backup_dir).exists():
            if skill_dir.exists():
                shutil.rmtree(skill_dir)
            skill_dir.parent.mkdir(parents=True, exist_ok=True)
            # Rollback must finish even after the request was cancelled, so
            # the copy fallback here is the plain one, not the cancellable
            # install copy.
            rename_or_copy_directory(
                Path(backup_dir),
                skill_dir,
                copy_directory=shutil.copytree,
            )
            snapshot["files_restored"] = True
        else:
            # The backup is gone and nothing else proves the files are back.
            # A pass of this same snapshot sets ``files_restored`` before it
            # returns, so a replay never reaches here; what does reach here is
            # a process killed between consuming the backup and recording it.
            # The workspace may still hold the new version, so keep it as it
            # is and report the files step instead of a successful rollback.
            raise RuntimeError(
                f"Rollback backup {backup_dir} is missing; cannot confirm "
                f"{skill_name} was restored",
            )

    def _restore(payload: dict[str, Any]) -> None:
        payload.setdefault("skills", {})
        if entry is None:
            payload["skills"].pop(skill_name, None)
            return
        payload["skills"][skill_name] = copy.deepcopy(entry)

    mutate_json(
        get_workspace_skill_manifest_path(workspace_dir),
        default_workspace_manifest(),
        _restore,
    )
    reconcile_workspace_manifest(workspace_dir)


def _mark_retained_backup(snapshot: dict[str, Any]) -> None:
    """Mark a backup the batch kept, for whoever inspects the workspace.

    The backup of a target whose restore failed is the only copy of the
    previous version left on disk. The batch keeps the root because the
    snapshot says the restore failed; the marker is not read by any cleanup
    path any more. It is written so someone looking at the directory can tell
    why it was left behind instead of having to guess from its name.
    """
    backup_dir = snapshot.get("backup_dir")
    if backup_dir is None:
        return
    marker = Path(backup_dir).parent / _RESTORE_FAILED_MARKER
    try:
        marker.write_text("restore_failed\n", encoding="utf-8")
    except OSError:
        logger.warning("Could not mark the retained backup %s", marker.parent)


_RESTORE_STEP_FILES = "files"
_RESTORE_STEP_MANIFEST = "manifest"


def _restore_failure(
    rollback: dict[str, Any],
    step: str,
    exc: Exception,
) -> dict[str, str]:
    """One workspace whose rollback could not finish, and where it stopped."""
    return {
        "workspace_id": str(rollback.get("workspace_id", "")),
        "workspace_dir": str(rollback.get("workspace_dir", "")),
        "step": step,
        "error": f"{type(exc).__name__}: {exc}",
    }


def _restore_workspace_skills(
    entered_targets: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Undo every entered target in reverse order, continuing past errors.

    *entered_targets* holds only the targets whose install had started. A
    target that was never reached still owns a snapshot, but undoing it would
    replace content nobody changed; the batch cleanup, which sees the whole
    plan, is what releases those.

    A single failure used to leave the loop and strand the remaining
    workspaces on the new content while the caller removed their backups.

    A target whose files are already back but whose manifest write failed is
    retried once: the retry skips the files, which the earlier pass restored,
    and repeats only the manifest step. Anything still failing is returned
    with the workspace and the step that failed, so the caller can report
    which workspace still needs attention instead of only the original
    install error.

    A snapshot that could not be put back is marked ``restore_failed`` so the
    caller's cleanup keeps its backup: after a failed restore that backup is
    the only copy of the previous version left on disk.
    """
    failures: list[dict[str, str]] = []
    for rollback in reversed(entered_targets):
        snapshot = rollback["snapshot"]
        try:
            _restore_workspace_skill(snapshot)
            continue
        except Exception as exc:
            # Before the files are back nothing else can be retried: the
            # manifest write is only meaningful once they are.
            if not snapshot.get("files_restored"):
                snapshot["restore_failed"] = True
                failures.append(
                    _restore_failure(rollback, _RESTORE_STEP_FILES, exc),
                )
                continue
        try:
            _restore_workspace_skill(snapshot)
        except Exception as exc:
            snapshot["restore_failed"] = True
            failures.append(
                _restore_failure(rollback, _RESTORE_STEP_MANIFEST, exc),
            )
    return failures


def _report_restore_failures(
    cause: BaseException,
    failures: list[dict[str, str]],
) -> None:
    """Surface every workspace that still needs attention.

    Reporting only the install error hides a rollback that could not put a
    workspace back. The same list is attached to the raised detail so the
    caller of the endpoint sees it too, not just the log.
    """
    if not failures:
        return
    for failure in failures:
        logger.error(
            "Rollback left %s needing attention (%s): %s",
            failure["workspace_id"],
            failure["step"],
            failure["error"],
        )
    if isinstance(cause, HTTPException):
        detail = cause.detail
        if isinstance(detail, dict):
            cause.detail = {**detail, "restore_failures": failures}
        else:
            cause.detail = {
                "detail": detail,
                "restore_failures": failures,
            }


async def _request_workspace_dir(request: Request) -> Path:
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    return Path(workspace.workspace_dir)


async def _hub_task_set_status(
    task_id: str,
    status: HubInstallTaskStatus,
    *,
    error: str | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    async with _hub_install_lock:
        task = _hub_install_tasks.get(task_id)
        if task is None:
            return
        task.status = status
        task.updated_at = time.time()
        if error is not None:
            task.error = error
        if result is not None:
            task.result = result


async def _hub_task_get(task_id: str) -> HubInstallTask | None:
    async with _hub_install_lock:
        _hub_task_cleanup_locked()
        return _hub_install_tasks.get(task_id)


def _hub_task_cleanup_locked(*, now: float | None = None) -> None:
    """Remove expired/excess finished tasks while the registry lock is held."""
    current_time = time.time() if now is None else now
    finished = [
        task
        for task_id, task in _hub_install_tasks.items()
        if task.status in _HUB_INSTALL_TERMINAL_STATUSES
        and task_id not in _hub_install_runtime_tasks
    ]

    expired_ids = {
        task.task_id
        for task in finished
        if current_time - task.updated_at > _HUB_INSTALL_TASK_TTL_SECONDS
    }
    retained = [task for task in finished if task.task_id not in expired_ids]
    excess = max(0, len(retained) - _HUB_INSTALL_TASK_MAX_HISTORY)
    if excess:
        retained.sort(key=lambda task: (task.updated_at, task.created_at))
        expired_ids.update(task.task_id for task in retained[:excess])

    for expired_id in expired_ids:
        _hub_install_tasks.pop(expired_id, None)
        _hub_install_cancel_events.pop(expired_id, None)


async def _hub_task_finish_runtime(task_id: str) -> None:
    async with _hub_install_lock:
        _hub_install_runtime_tasks.pop(task_id, None)
        _hub_install_cancel_events.pop(task_id, None)
        task = _hub_install_tasks.get(task_id)
        if task is not None and task.status in _HUB_INSTALL_TERMINAL_STATUSES:
            # Retention starts when the worker actually stops, which can be
            # later than the cancel endpoint's terminal response.
            task.updated_at = time.time()
        _hub_task_cleanup_locked()


async def _pool_download_job_set_state(
    job_id: str,
    state: PoolDownloadState,
    *,
    error: str | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    async with _pool_download_jobs_lock:
        job = _pool_download_jobs.get(job_id)
        if job is None:
            return
        job.state = state
        job.updated_at = time.time()
        if error is not None:
            job.error = error
        if result is not None:
            job.result = result


async def _pool_download_job_get(job_id: str) -> _PoolDownloadJob | None:
    async with _pool_download_jobs_lock:
        _pool_download_jobs_cleanup_locked()
        return _pool_download_jobs.get(job_id)


def _pool_download_jobs_cleanup_locked(*, now: float | None = None) -> None:
    """Remove expired/excess finished jobs while the registry lock is held."""
    current_time = time.time() if now is None else now
    finished = [
        job
        for job_id, job in _pool_download_jobs.items()
        if job.state in _POOL_DOWNLOAD_TERMINAL_STATES
        and job_id not in _pool_download_runtime_jobs
    ]

    expired_ids = {
        job.job_id
        for job in finished
        if current_time - job.updated_at > _POOL_DOWNLOAD_JOB_TTL_SECONDS
    }
    retained = [job for job in finished if job.job_id not in expired_ids]
    excess = max(0, len(retained) - _POOL_DOWNLOAD_JOB_MAX_HISTORY)
    if excess:
        retained.sort(key=lambda job: (job.updated_at, job.created_at))
        expired_ids.update(job.job_id for job in retained[:excess])

    for expired_id in expired_ids:
        _pool_download_jobs.pop(expired_id, None)
        _pool_download_cancel_events.pop(expired_id, None)


async def _pool_download_job_finish_runtime(job_id: str) -> None:
    async with _pool_download_jobs_lock:
        _pool_download_runtime_jobs.pop(job_id, None)
        _pool_download_cancel_events.pop(job_id, None)
        job = _pool_download_jobs.get(job_id)
        if job is not None and job.state in _POOL_DOWNLOAD_TERMINAL_STATES:
            # Retention starts when the worker actually stops, which can be
            # later than the cancel response that asked it to.
            job.updated_at = time.time()
        _pool_download_jobs_cleanup_locked()


async def _read_validated_zip_upload(file: UploadFile) -> bytes:
    if file.content_type and file.content_type not in _ALLOWED_ZIP_TYPES:
        raise HTTPException(
            status_code=400,
            detail=(
                "Expected a zip file, "
                f"got content-type: {file.content_type}"
            ),
        )

    data = await file.read()
    check_upload_size(data)
    return data


def _cleanup_imported_skill(workspace_dir: Path, skill_name: str) -> None:
    if not skill_name:
        return
    try:
        skill_service = SkillService(workspace_dir)
        skill_service.disable_skill(skill_name)
        skill_service.delete_skill(skill_name)
    except Exception as exc:  # pragma: no cover
        logger.warning(
            "Cleanup after cancelled import failed for '%s': %s",
            skill_name,
            exc,
        )


async def _run_hub_install_task(
    *,
    task_id: str,
    workspace_dir: Path,
    body: HubInstallRequest,
    cancel_event: threading.Event,
) -> None:
    await _hub_task_set_status(task_id, HubInstallTaskStatus.IMPORTING)
    imported_skill_name: str | None = None
    try:
        result = await install_skill_from_hub(
            workspace_dir=workspace_dir,
            bundle_url=body.bundle_url,
            provider_key=body.provider_key,
            version=body.version,
            enable=body.enable,
            target_name=body.target_name,
            cancel_checker=cancel_event.is_set,
        )
        imported_skill_name = result.name
        if cancel_event.is_set():
            _cleanup_imported_skill(workspace_dir, result.name)
            await _hub_task_set_status(
                task_id,
                HubInstallTaskStatus.CANCELLED,
                result={
                    "installed": False,
                    "name": result.name,
                    "enabled": False,
                    "source_url": result.source_url,
                    "installed_from": result.installed_from,
                    "installation_origin": result.installation_origin,
                },
            )
            return
        await _hub_task_set_status(
            task_id,
            HubInstallTaskStatus.COMPLETED,
            result={
                "installed": True,
                "name": result.name,
                "enabled": result.enabled,
                "source_url": result.source_url,
                "installed_from": result.installed_from,
                "installation_origin": result.installation_origin,
            },
        )
    except SkillImportCancelled:
        if imported_skill_name:
            _cleanup_imported_skill(workspace_dir, imported_skill_name)
        await _hub_task_set_status(task_id, HubInstallTaskStatus.CANCELLED)
    except asyncio.CancelledError:
        await _hub_task_set_status(task_id, HubInstallTaskStatus.CANCELLED)
        raise
    except SkillScanError as exc:
        await _hub_task_set_status(
            task_id,
            HubInstallTaskStatus.FAILED,
            error=str(exc),
            result=_scan_error_payload(exc),
        )
    except SkillConflictError as exc:
        await _hub_task_set_status(
            task_id,
            HubInstallTaskStatus.FAILED,
            error=str(exc),
            result=exc.detail,
        )
    except (ValueError, AppBaseException) as exc:
        await _hub_task_set_status(
            task_id,
            HubInstallTaskStatus.FAILED,
            error=str(exc),
        )
    except RuntimeError as exc:
        await _hub_task_set_status(
            task_id,
            HubInstallTaskStatus.FAILED,
            error=str(exc),
        )
    except Exception as exc:  # pragma: no cover
        await _hub_task_set_status(
            task_id,
            HubInstallTaskStatus.FAILED,
            error=f"Skill hub import failed: {exc}",
        )
    finally:
        await _hub_task_finish_runtime(task_id)


def _build_workspace_skill_specs(workspace_dir: Path) -> list[SkillSpec]:
    manifest = read_skill_manifest(workspace_dir)
    entries = manifest.get("skills", {})
    skill_root = get_workspace_skills_dir(workspace_dir)
    specs: list[SkillSpec] = []
    for skill_name, raw_entry in sorted(entries.items()):
        entry = normalize_skill_manifest_entry(raw_entry)
        if raw_entry not in (None, entry):
            logger.warning(
                "Skipping malformed workspace skill entry '%s' in manifest",
                skill_name,
            )
        try:
            source = entry.get("source", "customized")
            skill_dir = safe_skill_dir(skill_root, skill_name)
            if not (skill_dir / "SKILL.md").is_file():
                continue
            metadata = build_skill_metadata(
                skill_name,
                skill_dir,
                source=source,
            )
            specs.append(
                SkillSpec(
                    name=skill_name,
                    description=str(metadata.get("description", "") or ""),
                    version_text=metadata["version_text"],
                    source=source,
                    installation_origin=validated_origin(
                        entry.get("installation_origin"),
                    ),
                    emoji=str(metadata.get("emoji", "") or ""),
                    enabled=entry.get("enabled", False),
                    channels=entry.get("channels") or ["all"],
                    preload=entry.get("preload") is True,
                    tags=entry.get("tags") or [],
                    last_updated=str(metadata.get("updated_at", "") or ""),
                ),
            )
        except Exception:
            logger.warning(
                "Skipping workspace skill '%s': failed to build spec",
                skill_name,
                exc_info=True,
            )
    return specs


def _build_pool_skill_specs() -> list[PoolSkillSpec]:
    manifest = read_skill_pool_manifest()
    entries = manifest.get("skills", {})
    sync_info = get_pool_builtin_sync_status(pool_skills=entries)
    specs: list[PoolSkillSpec] = []
    for skill_name, raw_entry in sorted(entries.items()):
        entry = normalize_skill_manifest_entry(raw_entry)
        if raw_entry not in (None, entry):
            logger.warning(
                "Skipping malformed pool skill entry '%s' in manifest",
                skill_name,
            )
        try:
            source = entry.get("source", "customized")
            skill_dir = resolve_pool_skill_dir(skill_name)
            if skill_dir is None:
                continue
            metadata = build_skill_metadata(
                skill_name,
                skill_dir,
                source=source,
            )
            info = sync_info.get(skill_name, {})
            is_external = bool(entry.get("external", False))
            automation = read_pool_skill_automation(entry)
            specs.append(
                PoolSkillSpec(
                    name=skill_name,
                    description=str(metadata.get("description", "") or ""),
                    version_text=metadata["version_text"],
                    source=source,
                    installation_origin=validated_origin(
                        entry.get("installation_origin"),
                    ),
                    emoji=str(metadata.get("emoji", "") or ""),
                    external=is_external,
                    external_path=str(skill_dir) if is_external else "",
                    sync_status=str(info.get("sync_status", "") or ""),
                    latest_version_text=str(
                        info.get("latest_version_text", "") or "",
                    ),
                    tags=entry.get("tags") or [],
                    last_updated=str(metadata.get("updated_at", "") or ""),
                    auto_sync=automation.auto_sync,
                    auto_update=(
                        source == "builtin" and automation.auto_update
                    ),
                ),
            )
        except Exception:
            logger.warning(
                "Skipping pool skill '%s': failed to build spec",
                skill_name,
                exc_info=True,
            )
    return specs


def _build_workspace_skill_detail(
    workspace_dir: Path,
    skill_name: str,
) -> SkillDetail | None:
    manifest = read_skill_manifest(workspace_dir)
    raw_entry = manifest.get("skills", {}).get(skill_name)
    if raw_entry is None:
        return None
    entry = normalize_skill_manifest_entry(raw_entry)
    try:
        skill_dir = safe_skill_dir(
            get_workspace_skills_dir(workspace_dir),
            skill_name,
        )
    except AppBaseException:
        return None
    source = str(entry.get("source", "customized") or "customized")
    skill_data = read_skill_content_and_metadata_from_dir(
        skill_name,
        skill_dir,
        source=source,
    )
    if skill_data is None:
        return None
    content, metadata = skill_data
    return SkillDetail(
        name=skill_name,
        description=str(metadata.get("description", "") or ""),
        version_text=metadata["version_text"],
        requirements=SkillRequirements(**metadata["requirements"]),
        source=source,
        installation_origin=validated_origin(entry.get("installation_origin")),
        emoji=str(metadata.get("emoji", "") or ""),
        enabled=bool(entry.get("enabled", False)),
        channels=entry.get("channels") or ["all"],
        preload=entry.get("preload") is True,
        tags=entry.get("tags") or [],
        last_updated=str(metadata.get("updated_at", "") or ""),
        content=content,
        config=entry.get("config") or {},
        installed_from=str(entry.get("installed_from", "") or ""),
    )


def _build_pool_skill_detail(skill_name: str) -> PoolSkillDetail | None:
    manifest = read_skill_pool_manifest()
    entries = manifest.get("skills", {})
    raw_entry = entries.get(skill_name)
    if raw_entry is None:
        return None
    entry = normalize_skill_manifest_entry(raw_entry)
    skill_dir = resolve_pool_skill_dir(skill_name)
    if skill_dir is None:
        return None
    source = str(entry.get("source", "customized") or "customized")
    skill_data = read_skill_content_and_metadata_from_dir(
        skill_name,
        skill_dir,
        source=source,
    )
    if skill_data is None:
        return None
    content, metadata = skill_data
    info = get_pool_builtin_sync_status(pool_skills=entries).get(
        skill_name,
        {},
    )
    is_external = bool(entry.get("external", False))
    automation = read_pool_skill_automation(entry)
    return PoolSkillDetail(
        name=skill_name,
        description=str(metadata.get("description", "") or ""),
        version_text=metadata["version_text"],
        requirements=SkillRequirements(**metadata["requirements"]),
        source=source,
        installation_origin=validated_origin(entry.get("installation_origin")),
        emoji=str(metadata.get("emoji", "") or ""),
        external=is_external,
        external_path=str(skill_dir) if is_external else "",
        sync_status=str(info.get("sync_status", "") or ""),
        tags=entry.get("tags") or [],
        last_updated=str(metadata.get("updated_at", "") or ""),
        auto_sync=automation.auto_sync,
        auto_update=(source == "builtin" and automation.auto_update),
        content=content,
        config=entry.get("config") or {},
        installed_from=str(entry.get("installed_from", "") or ""),
        builtin_language=str(entry.get("builtin_language", "") or ""),
        available_builtin_languages=[
            str(language)
            for language in (
                info.get("available_languages")
                or entry.get("available_builtin_languages")
                or []
            )
            if str(language)
        ],
        auto_sync_targets=(
            list(automation.auto_sync_targets)
            if automation.auto_sync_targets
            else None
        ),
    )


def _list_workspace_skill_names(workspace_dir: Path) -> list[str]:
    """List names that the former full workspace index would have returned."""
    manifest = read_skill_manifest(workspace_dir)
    skill_root = get_workspace_skills_dir(workspace_dir)
    names: list[str] = []
    for skill_name in sorted(manifest.get("skills", {})):
        try:
            skill_dir = safe_skill_dir(skill_root, skill_name)
        except AppBaseException:
            continue
        if (skill_dir / "SKILL.md").is_file():
            names.append(skill_name)
    return names


@router.get("")
async def list_skills(request: Request) -> list[SkillSpec]:
    workspace_dir = await _request_workspace_dir(request)
    return _build_workspace_skill_specs(workspace_dir)


@router.post("/refresh")
async def refresh_skills(request: Request) -> list[SkillSpec]:
    """Force reconcile and return updated workspace skill list."""
    workspace_dir = await _request_workspace_dir(request)
    reconcile_workspace_manifest(workspace_dir)
    return _build_workspace_skill_specs(workspace_dir)


@router.get("/hub/search")
async def search_hub(
    q: str = "",
    limit: int = 20,
) -> list[HubSkillSpec]:
    results = await search_hub_skills(q, limit=limit)
    return [
        HubSkillSpec(
            slug=item.slug,
            name=item.name,
            description=item.description,
            version=item.version,
            source_url=item.source_url,
            author=item.author,
            icon_url=item.icon_url,
        )
        for item in results
    ]


@router.get("/workspaces")
async def list_workspace_skill_sources() -> list[WorkspaceSkillSummary]:
    summaries: list[WorkspaceSkillSummary] = []
    workspaces = list_workspaces()
    for workspace in workspaces:
        workspace_dir = Path(workspace["workspace_dir"])
        summaries.append(
            WorkspaceSkillSummary(
                agent_id=workspace["agent_id"],
                agent_name=workspace.get("agent_name", ""),
                skill_names=_list_workspace_skill_names(workspace_dir),
            ),
        )
    return summaries


@router.post("/hub/install/start", response_model=HubInstallTask)
async def start_install_from_hub(
    request_body: HubInstallRequest,
    request: Request,
) -> HubInstallTask:
    workspace_dir = await _request_workspace_dir(request)
    task = HubInstallTask(
        bundle_url=request_body.bundle_url,
        version=request_body.version,
        enable=request_body.enable,
    )
    cancel_event = threading.Event()
    async with _hub_install_lock:
        _hub_task_cleanup_locked()
        _hub_install_tasks[task.task_id] = task
        _hub_install_cancel_events[task.task_id] = cancel_event
        runtime_task = asyncio.create_task(
            _run_hub_install_task(
                task_id=task.task_id,
                workspace_dir=workspace_dir,
                body=request_body,
                cancel_event=cancel_event,
            ),
            name=f"skill-hub-install-{task.task_id}",
        )
        _hub_install_runtime_tasks[task.task_id] = runtime_task
    return task


@router.get("/hub/install/status/{task_id}", response_model=HubInstallTask)
async def get_hub_install_status(task_id: str) -> HubInstallTask:
    task = await _hub_task_get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="install task not found")
    return task


@router.post("/hub/install/cancel/{task_id}")
async def cancel_hub_install(task_id: str) -> dict[str, Any]:
    async with _hub_install_lock:
        task = _hub_install_tasks.get(task_id)
        if task is None:
            raise HTTPException(
                status_code=404,
                detail="install task not found",
            )
        if task.status in _HUB_INSTALL_TERMINAL_STATUSES:
            return {"task_id": task_id, "status": task.status.value}
        cancel_event = _hub_install_cancel_events.get(task_id)
        if cancel_event is not None:
            cancel_event.set()
        task.status = HubInstallTaskStatus.CANCELLED
        task.updated_at = time.time()
    return {"task_id": task_id, "status": "cancelled"}


@router.get("/pool")
async def list_pool_skills() -> list[PoolSkillSpec]:
    return _build_pool_skill_specs()


@router.post("/pool/refresh")
async def refresh_pool_skills() -> list[PoolSkillSpec]:
    """Force reconcile and return updated pool skill list."""
    result = await asyncio.to_thread(refresh_pool_automation)
    await post_pool_automation_inbox(result)
    return _build_pool_skill_specs()


@router.get("/pool/builtin-sources")
async def list_pool_builtin_sources() -> list[BuiltinImportSpec]:
    return [
        BuiltinImportSpec(**item) for item in list_builtin_import_candidates()
    ]


@router.get("/pool/builtin-notice")
async def get_pool_builtin_notice() -> BuiltinUpdateNotice:
    notice = get_pool_builtin_update_notice()
    return BuiltinUpdateNotice(
        fingerprint=str(notice.get("fingerprint", "") or ""),
        has_updates=bool(notice.get("has_updates", False)),
        total_changes=int(notice.get("total_changes", 0) or 0),
        actionable_skill_names=[
            str(name)
            for name in notice.get("actionable_skill_names", [])
            if str(name)
        ],
        added=[BuiltinImportSpec(**item) for item in notice.get("added", [])],
        missing=[
            BuiltinImportSpec(**item) for item in notice.get("missing", [])
        ],
        updated=[
            BuiltinImportSpec(**item) for item in notice.get("updated", [])
        ],
        removed=[
            BuiltinRemovedSpec(**item) for item in notice.get("removed", [])
        ],
    )


@router.post("")
async def create_skill(
    request: Request,
    body: CreateSkillRequest,
) -> dict[str, Any]:
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    try:
        created = SkillService(workspace_dir).create_skill(
            name=body.name,
            content=body.content,
            references=body.references,
            scripts=body.scripts,
            config=body.config,
            enable=body.enable,
        )
    except SkillScanError as exc:
        return _scan_error_response(exc)
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not created:
        raise HTTPException(
            status_code=409,
            detail={
                "reason": "conflict",
                "suggested_name": suggest_conflict_name(body.name),
            },
        )
    if body.enable:
        schedule_agent_reload(request, workspace.agent_id)
    return {"created": True, "name": created}


@router.post("/upload")
async def upload_skill_zip(
    request: Request,
    file: UploadFile = File(...),
    enable: bool = True,
    target_name: str = "",
    rename_map: str = "",
) -> dict[str, Any]:
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    data = await _read_validated_zip_upload(file)
    parsed_rename: dict[str, str] | None = None
    if rename_map.strip():
        try:
            parsed_rename = json.loads(rename_map)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="rename_map must be valid JSON",
            ) from exc
        if not isinstance(parsed_rename, dict):
            raise HTTPException(
                status_code=400,
                detail="rename_map must be a JSON object",
            )
    try:
        result = await asyncio.to_thread(
            SkillService(workspace_dir).import_from_zip,
            data=data,
            enable=enable,
            target_name=target_name,
            rename_map=parsed_rename,
        )
    except SkillScanError as exc:
        return _scan_error_response(exc)
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result.get("conflicts"):
        raise HTTPException(status_code=409, detail=result)
    if enable and result.get("count", 0) > 0:
        schedule_agent_reload(request, workspace.agent_id)
    return result


@router.post("/pool/create")
async def create_pool_skill(body: CreateSkillRequest) -> dict[str, Any]:
    try:
        created = SkillPoolService().create_skill(
            name=body.name,
            content=body.content,
            references=body.references,
            scripts=body.scripts,
            config=body.config,
        )
    except SkillScanError as exc:
        return _scan_error_response(exc)
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not created:
        raise HTTPException(
            status_code=409,
            detail={
                "reason": "conflict",
                "suggested_name": suggest_conflict_name(body.name),
            },
        )
    return {"created": True, "name": created}


@router.put("/pool/save")
async def save_pool_skill(body: SavePoolSkillRequest) -> dict[str, Any]:
    """Save one pool skill.

    ``overwrite`` only matters when the save would replace an existing target
    skill during rename/save-as.
    """
    service = SkillPoolService()
    try:
        result = service.save_pool_skill(
            skill_name=body.source_name or body.name,
            target_name=body.name,
            content=body.content,
            config=body.config,
            overwrite=body.overwrite,
        )
    except SkillScanError as exc:
        return _scan_error_response(exc)
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not result.get("success"):
        reason = result.get("reason")
        status = 404 if reason == "not_found" else 409
        raise HTTPException(status_code=status, detail=result)
    await _follow_auto_sync(result.get("name"))
    return result


@router.post("/pool/upload-zip")
async def upload_skill_pool_zip(
    file: UploadFile = File(...),
    target_name: str = "",
    rename_map: str = "",
) -> dict[str, Any]:
    data = await _read_validated_zip_upload(file)
    parsed_rename: dict[str, str] | None = None
    if rename_map.strip():
        try:
            parsed_rename = json.loads(rename_map)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="rename_map must be valid JSON",
            ) from exc
        if not isinstance(parsed_rename, dict):
            raise HTTPException(
                status_code=400,
                detail="rename_map must be a JSON object",
            )
    try:
        result = await asyncio.to_thread(
            SkillPoolService().import_from_zip,
            data=data,
            target_name=target_name,
            rename_map=parsed_rename,
        )
    except SkillScanError as exc:
        return _scan_error_response(exc)
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result.get("conflicts"):
        raise HTTPException(status_code=409, detail=result)
    await _follow_auto_sync()
    return result


@router.post("/pool/import")
async def import_skill_pool_from_hub(
    body: HubInstallRequest,
) -> dict[str, Any]:
    try:
        result = await import_pool_skill_from_hub(
            bundle_url=body.bundle_url,
            provider_key=body.provider_key,
            version=body.version,
            target_name=body.target_name,
        )
    except SkillScanError as exc:
        return _scan_error_response(exc)
    except SkillConflictError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await _follow_auto_sync(result.name)
    return {
        "installed": True,
        "name": result.name,
        "enabled": False,
        "source_url": result.source_url,
        "installed_from": result.installed_from,
        "installation_origin": result.installation_origin,
    }


@router.post("/pool/upload")
async def upload_workspace_skill_to_pool(
    body: UploadToPoolRequest,
) -> dict[str, Any]:
    workspace_dir = _workspace_dir_for_agent(body.workspace_id)
    try:
        result = SkillPoolService().upload_from_workspace(
            workspace_dir=workspace_dir,
            skill_name=body.skill_name,
            overwrite=body.overwrite,
            preview_only=body.preview_only,
        )
    except SkillScanError as exc:
        return _scan_error_response(exc)
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not result.get("success"):
        status = 404 if result.get("reason") == "not_found" else 409
        raise HTTPException(status_code=status, detail=result)
    if not body.preview_only:
        await _follow_auto_sync(result.get("name"))
    return result


def _preflight_download_conflicts(
    hub_service: SkillPoolService,
    targets: list[_ResolvedDownloadTarget],
    skill_name: str,
    overwrite: bool,
) -> list[dict[str, Any]]:
    """Check all targets for conflicts before downloading."""
    conflicts: list[dict[str, Any]] = []
    for target in targets:
        result = hub_service.preflight_download_to_workspace(
            skill_name=skill_name,
            workspace_dir=target.workspace_dir,
            overwrite=overwrite,
        )
        if not result.get("success"):
            if result.get("reason") == "not_found":
                raise HTTPException(status_code=404, detail=result)
            conflicts.append(result)
    return conflicts


def _preflight_download(
    body: DownloadFromPoolRequest,
    targets: list[_ResolvedDownloadTarget],
) -> SkillPoolService:
    """Reject the request if any already-resolved target conflicts."""
    hub_service = SkillPoolService()
    try:
        conflicts = _preflight_download_conflicts(
            hub_service,
            targets,
            body.skill_name,
            body.overwrite,
        )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    if conflicts:
        raise HTTPException(
            status_code=409,
            detail={
                "downloaded": [],
                "conflicts": conflicts,
            },
        )
    return hub_service


def _build_download_plan(
    targets: list[_ResolvedDownloadTarget],
    skill_name: str,
) -> list[dict[str, Any]]:
    """Build the execution plan, taking ownership of each rollback snapshot.

    The stack holds every backup until the plan is complete: the download
    loop's ``finally`` has not started yet and would leave them behind.
    """
    plan: list[dict[str, Any]] = []
    with ExitStack() as stack:
        for target in targets:
            snapshot = _snapshot_workspace_skill(
                target.workspace_dir,
                str(skill_name),
            )
            backup_dir = snapshot.get("backup_dir")
            if backup_dir is not None:
                stack.callback(
                    shutil.rmtree,
                    Path(backup_dir).parent,
                    ignore_errors=True,
                )
            plan.append(
                {
                    "workspace_id": target.workspace_id,
                    "workspace_dir": target.workspace_dir,
                    "snapshot": snapshot,
                },
            )
        stack.pop_all()
    return plan


def _download_one_or_raise(
    hub_service: SkillPoolService,
    plan: dict[str, Any],
    *,
    skill_name: str,
    overwrite: bool,
) -> dict[str, str]:
    """Download into one workspace, or raise for the batch to roll back.

    A missing pool skill is a target-independent 404; any other failure is
    a per-target 409 conflict. The rollback belongs to the batch, so this
    function only reports which download failed.
    """
    result = hub_service.download_to_workspace(
        skill_name=skill_name,
        workspace_dir=plan["workspace_dir"],
        overwrite=overwrite,
    )
    if not result.get("success"):
        if result.get("reason") == "not_found":
            raise HTTPException(status_code=404, detail=result)
        raise HTTPException(
            status_code=409,
            detail={"downloaded": [], "conflicts": [result]},
        )
    return {
        "workspace_id": str(plan["workspace_id"]),
        "workspace_name": str(result.get("workspace_name", "") or ""),
        "name": str(result.get("name", "")),
    }


@router.post("/pool/download")
async def download_pool_skill_to_workspaces(
    body: DownloadFromPoolRequest,
) -> dict[str, Any]:
    """Download one pool skill into one or more workspaces.

    All-or-nothing: if any target conflicts, reject everything.

    A large skill means thousands of file operations, so the blocking work runs
    in a worker thread: doing it inline would freeze the event loop and every
    other API for the whole copy.

    Concurrent downloads into the same workspace are serialized end to end
    (preflight included), so a second request cannot slip in behind a first
    request's successful install and then undo it on rollback.

    A rejected scan stays a 422 here. The job worker needs the exception
    itself — treating a scan rejection as a value is what let a blocked
    install be reported as ``completed`` — so the blocking body raises, and
    only this endpoint turns that into the established response.
    """
    try:
        return await asyncio.to_thread(_download_pool_skill, body)
    except SkillScanError as exc:
        return _scan_error_response(exc)


def _download_pool_skill(
    body: DownloadFromPoolRequest,
    *,
    targets: list[_ResolvedDownloadTarget] | None = None,
    cancel_checker: Callable[[], bool] | None = None,
    restore_failures: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Blocking body of ``POST /pool/download``; see the route docstring.

    The target list is resolved once and then drives everything: the lock
    keys, preflight and the execution plan. The whole check-then-install runs
    under those locks — preflight has to be inside them, or two overlapping
    requests would both pass against the same untouched workspace and then
    fight over it.

    *targets* lets a caller that already resolved the list (the job endpoint,
    which reports the workspace ids back to the client) hand it over instead
    of letting it be resolved a second time here.

    *cancel_checker* is armed for the whole body, so the copies inside pick it
    up through the shared checker rather than every call in between having to
    forward it. ``SkillImportCancelled`` leaves through the rollback below.
    Unarmed — the plain endpoint — nothing behaves differently.
    """
    if targets is None:
        targets = _resolve_download_targets(body)
    if not targets:
        raise HTTPException(
            status_code=400,
            detail="No workspace targets provided",
        )
    with with_cancel_checker(cancel_checker), ExitStack() as stack:
        for key in _pool_download_lock_keys(targets):
            stack.enter_context(_pool_download_lock(key))
        result = _download_pool_skill_locked(
            body,
            targets,
            restore_failures=restore_failures,
        )
    return result


def _download_pool_skill_locked(
    body: DownloadFromPoolRequest,
    targets: list[_ResolvedDownloadTarget],
    *,
    restore_failures: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Install a pool skill; caller holds the per-workspace lock(s)."""
    hub_service = _preflight_download(body, targets)
    if body.preview_only:
        return {"downloaded": []}

    execution_plan = _build_download_plan(targets, body.skill_name)

    downloaded: list[dict[str, str]] = []
    entered: list[dict[str, Any]] = []
    try:
        for plan in execution_plan:
            # An install can fail after it has replaced the files, so a
            # target counts as entered before the call, not after it.
            entered.append(plan)
            downloaded.append(
                _download_one_or_raise(
                    hub_service,
                    plan,
                    skill_name=body.skill_name,
                    overwrite=body.overwrite,
                ),
            )
    except Exception as cause:
        # The batch owns rollback and cleanup: every entered target is undone
        # in reverse, and a workspace that could not be put back is reported
        # next to the original error instead of replacing it.
        failures = _restore_workspace_skills(entered)
        if restore_failures is not None:
            # Keep the original exception and report only actionable fields
            # to the job, without copying paths or filesystem errors.
            restore_failures.extend(
                {"workspace_id": item["workspace_id"], "step": item["step"]}
                for item in failures
            )
        _report_restore_failures(cause, failures)
        raise
    finally:
        # The batch owns cleanup for the whole plan. A target that was never
        # entered still holds a snapshot, and the target whose restore failed
        # keeps its backup, since that backup is then the only copy of the
        # previous version left on disk.
        for plan in execution_plan:
            snapshot = plan["snapshot"]
            backup_dir = snapshot.get("backup_dir")
            if backup_dir is None:
                continue
            if snapshot.get("restore_failed"):
                _mark_retained_backup(snapshot)
                continue
            shutil.rmtree(Path(backup_dir).parent, ignore_errors=True)

    return {"downloaded": downloaded}


async def _run_pool_download_job(
    *,
    job_id: str,
    body: DownloadFromPoolRequest,
    targets: list[_ResolvedDownloadTarget],
    cancel_event: threading.Event,
) -> None:
    """Worker thread wrapper for one pool download job.

    Nothing here knows how to install a skill: the job runs the very same
    blocking body as ``POST /pool/download``, which is also what takes the
    per-workspace locks. The locks therefore live exactly as long as the job
    does, and a job and a direct download stay mutually exclusive.
    """
    # A cancellation or I/O error can leave the same partial write as an
    # HTTP failure. Collect the rollback outcome separately from its cause.
    failures: list[dict[str, str]] = []
    try:
        result = await asyncio.to_thread(
            _download_pool_skill,
            body,
            targets=targets,
            cancel_checker=cancel_event.is_set,
            restore_failures=failures,
        )
    except SkillImportCancelled:
        # Only a cancellation that reached a file boundary lands here. One
        # that arrives later never reaches a check, the copy finishes, and
        # completion wins — as the cancel endpoint documents.
        await _pool_download_job_set_state(
            job_id,
            PoolDownloadState.CANCELLED,
            result={"restore_failures": failures} if failures else None,
        )
    except asyncio.CancelledError:
        await _pool_download_job_set_state(
            job_id,
            PoolDownloadState.CANCELLED,
        )
        raise
    except HTTPException as exc:
        await _pool_download_job_set_state(
            job_id,
            PoolDownloadState.FAILED,
            error=str(exc.detail),
            result=exc.detail if isinstance(exc.detail, dict) else None,
        )
    except SkillScanError as exc:
        result = _scan_error_payload(exc)
        if failures:
            result["restore_failures"] = failures
        await _pool_download_job_set_state(
            job_id,
            PoolDownloadState.FAILED,
            error=str(exc),
            result=result,
        )
    except Exception as exc:
        await _pool_download_job_set_state(
            job_id,
            PoolDownloadState.FAILED,
            error=str(exc),
            result={"restore_failures": failures} if failures else None,
        )
    else:
        # Written after any cancel request that got this far, so a cancel
        # that landed too late cannot downgrade a finished download.
        await _pool_download_job_set_state(
            job_id,
            PoolDownloadState.COMPLETED,
            result=result,
        )
    finally:
        await _pool_download_job_finish_runtime(job_id)


@router.post(
    "/pool/downloads",
    response_model=PoolDownloadJob,
    status_code=202,
)
async def start_pool_download(
    body: DownloadFromPoolRequest,
) -> PoolDownloadJob:
    """Start a pool download and hand back its job id.

    The copy keeps running after this response, so a client polls the job
    instead of holding one request open for the whole download. The download
    itself is unchanged: the job runs the same blocking body as
    ``POST /pool/download``, which is also what takes the per-workspace
    locks, so a job and a direct download can never interleave.

    Targets are resolved here rather than in the worker so that a bad target
    is still a synchronous error, and so the job holds the locks for the
    workspaces this response is about.
    """
    targets = _resolve_download_targets(body)
    if not targets:
        raise HTTPException(
            status_code=400,
            detail="No workspace targets provided",
        )
    job = _PoolDownloadJob(
        skill_name=body.skill_name,
        workspace_ids=[target.workspace_id for target in targets],
    )
    cancel_event = threading.Event()
    async with _pool_download_jobs_lock:
        _pool_download_jobs_cleanup_locked()
        _pool_download_jobs[job.job_id] = job
        _pool_download_cancel_events[job.job_id] = cancel_event
        runtime_job = asyncio.create_task(
            _run_pool_download_job(
                job_id=job.job_id,
                body=body,
                targets=targets,
                cancel_event=cancel_event,
            ),
            name=f"skill-pool-download-{job.job_id}",
        )
        _pool_download_runtime_jobs[job.job_id] = runtime_job
    return PoolDownloadJob(job_id=job.job_id, state=job.state)


@router.get("/pool/{skill_name}/config")
async def get_pool_skill_config(skill_name: str) -> dict[str, Any]:
    manifest = read_skill_pool_manifest()
    entry = manifest.get("skills", {}).get(skill_name)
    if entry is None:
        raise HTTPException(status_code=404, detail="Pool skill not found")
    return {"config": entry.get("config", {})}


@router.put("/pool/{skill_name}/config")
async def update_pool_skill_config(
    skill_name: str,
    body: SkillConfigRequest,
) -> dict[str, Any]:
    def _update(payload: dict[str, Any]) -> bool:
        entry = payload.get("skills", {}).get(skill_name)
        if entry is None:
            return False
        entry["config"] = dict(body.config)
        return True

    updated = mutate_pool_manifest(_update)
    if not updated:
        raise HTTPException(status_code=404, detail="Pool skill not found")
    return {"updated": True}


@router.delete("/pool/{skill_name}/config")
async def delete_pool_skill_config(skill_name: str) -> dict[str, Any]:
    def _update(payload: dict[str, Any]) -> bool:
        entry = payload.get("skills", {}).get(skill_name)
        if entry is None:
            return False
        entry.pop("config", None)
        return True

    updated = mutate_pool_manifest(_update)
    if not updated:
        raise HTTPException(status_code=404, detail="Pool skill not found")
    return {"cleared": True}


@router.get("/pool/downloads/{job_id}", response_model=PoolDownloadJob)
async def get_pool_download_job(job_id: str) -> PoolDownloadJob:
    """Report one job's state.

    ``running`` and ``cancelling`` are both non-terminal: keep polling until
    this answers something else, then stop.
    """
    job = await _pool_download_job_get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="download job not found")
    return PoolDownloadJob(
        job_id=job.job_id,
        state=job.state,
        error=job.error,
        result=job.result,
    )


@router.delete("/pool/downloads/{job_id}", response_model=PoolDownloadJob)
async def cancel_pool_download(job_id: str) -> PoolDownloadJob:
    """Ask a running download to stop at its next file boundary.

    The state that comes back is ``cancelling``, not ``cancelled``: the
    worker is still holding the workspace locks and may still be rolling
    back, so the terminal state is the worker's to write. A client keeps
    polling through ``cancelling`` until the state call reports something
    else.

    Cancellation is best-effort. It is observed at file boundaries, and the
    worker finishes its rollback attempt before reporting ``cancelled``.
    Check ``result.restore_failures`` for any workspace it could not restore.
    A cancellation that lands too late loses and the download completes.
    """
    async with _pool_download_jobs_lock:
        job = _pool_download_jobs.get(job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail="download job not found",
            )
        if job.state in _POOL_DOWNLOAD_TERMINAL_STATES:
            return PoolDownloadJob(
                job_id=job_id,
                state=job.state,
                error=job.error,
                result=job.result,
            )
        cancel_event = _pool_download_cancel_events.get(job_id)
        if cancel_event is not None:
            cancel_event.set()
        job.state = PoolDownloadState.CANCELLING
        job.updated_at = time.time()
        return PoolDownloadJob(job_id=job_id, state=job.state)


@router.post("/pool/import-builtin")
async def import_pool_builtins(
    body: ImportBuiltinRequest,
) -> dict[str, Any]:
    imports: list[dict[str, Any]] = (
        [item.model_dump() for item in body.imports]
        if body.imports
        else [{"skill_name": skill_name} for skill_name in body.skill_names]
    )
    result = await asyncio.to_thread(
        import_builtin_skills,
        imports,
        overwrite_conflicts=body.overwrite_conflicts,
    )
    if result.get("conflicts") and not body.overwrite_conflicts:
        raise HTTPException(status_code=409, detail=result)
    await _follow_auto_sync()
    return result


@router.post("/pool/{skill_name}/update-builtin")
async def update_pool_builtin(
    skill_name: str,
    body: UpdateBuiltinRequest | None = Body(default=None),
) -> dict[str, Any]:
    language = body.language if body is not None else ""
    if language and language not in BUILTIN_SKILL_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid language '{language}', "
            f"must be one of {BUILTIN_SKILL_LANGUAGES}",
        )
    only_if_newer = body is not None and body.only_if_newer
    try:
        if only_if_newer:
            result = await asyncio.to_thread(
                update_single_builtin,
                skill_name,
                language=None,
                only_if_newer=True,
            )
        else:
            result = await asyncio.to_thread(
                update_single_builtin,
                skill_name,
                language=language or None,
            )
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not only_if_newer:
        await _follow_auto_sync()
    elif result:
        await _follow_auto_sync(skill_name)
    return result


@router.get("/pool/{skill_name}")
async def get_pool_skill(skill_name: str) -> PoolSkillDetail:
    detail = _build_pool_skill_detail(skill_name)
    if detail is None:
        raise HTTPException(status_code=404, detail="Pool skill not found")
    return detail


@router.delete("/pool/{skill_name}")
async def delete_pool_skill(skill_name: str) -> dict[str, Any]:
    deleted = SkillPoolService().delete_skill(skill_name)
    if not deleted:
        raise HTTPException(
            status_code=409,
            detail="Skill pool entry cannot be deleted",
        )
    return {"deleted": True}


def _validate_tags(tags: list[str]) -> list[str]:
    if len(tags) > MAX_TAGS:
        raise HTTPException(
            status_code=422,
            detail=f"At most {MAX_TAGS} tags allowed",
        )
    cleaned: list[str] = []
    for t in tags:
        t = str(t).strip()[:MAX_TAG_LENGTH]
        if t:
            cleaned.append(t)
    return cleaned


@router.put("/pool/{skill_name}/tags")
async def update_pool_skill_tags(
    skill_name: str,
    tags: list[str],
) -> dict[str, Any]:
    tags = _validate_tags(tags)
    updated = SkillPoolService().set_pool_skill_tags(skill_name, tags)
    if not updated:
        raise HTTPException(
            status_code=404,
            detail="Pool skill not found",
        )
    return {"updated": True, "tags": tags}


@router.put("/pool/{skill_name}/auto-update", deprecated=True)
@router.put("/pool/{skill_name}/auto-sync")
async def update_pool_skill_auto_sync(
    skill_name: str,
    body: AutoSyncRequest,
) -> dict[str, Any]:
    """Toggle Auto Sync and persist its target agents.

    The deprecated auto-update path retains its historical Auto Sync meaning.
    """
    result = await asyncio.to_thread(
        SkillPoolService().set_skill_auto_sync,
        skill_name,
        enabled=body.enabled,
        targets=body.targets,
    )
    if result is None:
        raise HTTPException(
            status_code=404,
            detail="Pool skill not found",
        )
    await post_auto_sync_inbox(result)
    return {
        "updated": True,
        "enabled": body.enabled,
        "targets": body.targets,
    }


@router.put("/pool/{skill_name}/automation")
async def update_pool_skill_automation(
    skill_name: str,
    body: SkillAutomationRequest,
) -> dict[str, Any]:
    """Atomically configure builtin Auto Update and workspace Auto Sync."""
    builtin_field_set = "auto_update" in body.model_fields_set
    if builtin_field_set and body.auto_update is None:
        raise HTTPException(
            status_code=422,
            detail="auto_update must be true or false",
        )
    if not builtin_field_set and body.auto_sync is None:
        raise HTTPException(
            status_code=422,
            detail="At least one automation setting is required",
        )

    auto_sync_targets_provided = bool(
        body.auto_sync is not None
        and "targets" in body.auto_sync.model_fields_set,
    )
    service = SkillPoolService()
    result = await asyncio.to_thread(
        service.set_skill_automation,
        skill_name,
        auto_update=(body.auto_update if builtin_field_set else None),
        auto_sync_enabled=(
            body.auto_sync.enabled if body.auto_sync is not None else None
        ),
        **(
            {"auto_sync_targets": body.auto_sync.targets}
            if auto_sync_targets_provided and body.auto_sync is not None
            else {}
        ),
    )
    if not result.get("success"):
        reason = result.get("reason")
        if reason == "not_found":
            raise HTTPException(
                status_code=404,
                detail="Pool skill not found",
            )
        if reason == "not_builtin":
            raise HTTPException(
                status_code=400,
                detail="Auto Update is only supported for builtin skills",
            )
        raise HTTPException(status_code=400, detail="Invalid automation")

    await post_pool_automation_inbox(result.get("automation"))
    return {
        "updated": True,
        "auto_update": bool(result.get("auto_update")),
        "auto_sync": result.get("auto_sync") or {},
        "automation": result.get("automation") or {},
    }


@router.post("/batch-delete")
async def batch_delete_skills(
    request: Request,
    skills: list[str],
) -> dict[str, Any]:
    """Auto-disable then delete each skill. Per-skill results."""
    workspace_dir = await _request_workspace_dir(request)
    service = SkillService(workspace_dir)
    results: dict[str, Any] = {}
    for skill_name in skills:
        try:
            service.disable_skill(skill_name)
            deleted = service.delete_skill(skill_name)
            results[skill_name] = {
                "success": deleted,
                "reason": None if deleted else "delete_failed",
            }
        except Exception as exc:
            results[skill_name] = {
                "success": False,
                "reason": str(exc),
            }
    return {"results": results}


@router.post("/pool/batch-delete")
async def batch_delete_pool_skills(
    skills: list[str],
) -> dict[str, Any]:
    """Delete multiple pool skills. Per-skill results."""
    service = SkillPoolService()
    results: dict[str, Any] = {}
    for skill_name in skills:
        try:
            deleted = service.delete_skill(skill_name)
            results[skill_name] = {
                "success": deleted,
                "reason": None if deleted else "delete_failed",
            }
        except Exception as exc:
            results[skill_name] = {
                "success": False,
                "reason": str(exc),
            }
    return {"results": results}


@router.post("/batch-disable")
async def batch_disable_skills(
    request: Request,
    skills: list[str],
) -> dict[str, Any]:
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    service = SkillService(workspace_dir)
    results = {skill: service.disable_skill(skill) for skill in skills}
    if any(result.get("success") for result in results.values()):
        schedule_agent_reload(request, workspace.agent_id)
    return {"results": results}


@router.post("/batch-enable")
async def batch_enable_skills(
    request: Request,
    skills: list[str],
) -> dict[str, Any]:
    """Enable each requested skill independently and collect per-skill results.

    Example:
        enabling ``["ok_skill", "blocked_skill"]`` returns success for the
        first item and ``reason="security_scan_failed"`` for the second,
        rather than aborting the entire batch.
    """
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    service = SkillService(workspace_dir)
    results: dict[str, Any] = {}
    for skill in skills:
        try:
            results[skill] = service.enable_skill(skill)
        except SkillScanError as exc:
            results[skill] = {
                "success": False,
                "reason": "security_scan_failed",
                "detail": _scan_error_payload(exc),
            }
    if any(
        isinstance(result, dict) and result.get("success")
        for result in results.values()
    ):
        schedule_agent_reload(request, workspace.agent_id)
    return {"results": results}


@router.post("/{skill_name}/disable")
async def disable_skill(
    request: Request,
    skill_name: str,
) -> dict[str, Any]:
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    result = SkillService(workspace_dir).disable_skill(skill_name)
    if not result.get("success"):
        raise HTTPException(status_code=404, detail="Skill not found")
    schedule_agent_reload(request, workspace.agent_id)
    return {"disabled": True, **result}


@router.post("/{skill_name}/enable")
async def enable_skill(
    request: Request,
    skill_name: str,
) -> dict[str, Any]:
    """Enable one workspace skill after a fresh scan."""
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    try:
        result = SkillService(workspace_dir).enable_skill(skill_name)
    except SkillScanError as exc:
        return _scan_error_response(exc)
    if not result.get("success"):
        raise HTTPException(
            status_code=404,
            detail=result.get("reason", "Skill not found"),
        )
    schedule_agent_reload(request, workspace.agent_id)
    return {"enabled": True, **result}


@router.get("/{skill_name}")
async def get_skill(request: Request, skill_name: str) -> SkillDetail:
    workspace_dir = await _request_workspace_dir(request)
    detail = _build_workspace_skill_detail(workspace_dir, skill_name)
    if detail is None:
        raise HTTPException(status_code=404, detail="Skill not found")
    return detail


@router.delete("/{skill_name}")
async def delete_skill(
    request: Request,
    skill_name: str,
) -> dict[str, Any]:
    workspace_dir = await _request_workspace_dir(request)
    service = SkillService(workspace_dir)
    service.disable_skill(skill_name)
    deleted = service.delete_skill(skill_name)
    if not deleted:
        raise HTTPException(
            status_code=409,
            detail="Only disabled workspace skills can be deleted",
        )
    return {"deleted": True}


@router.get("/{skill_name}/files/{file_path:path}")
async def load_skill_file(
    request: Request,
    skill_name: str,
    file_path: str,
) -> dict[str, Any]:
    workspace_dir = await _request_workspace_dir(request)
    content = SkillService(workspace_dir).load_skill_file(
        skill_name=skill_name,
        file_path=file_path,
    )
    if content is None:
        raise HTTPException(status_code=404, detail="File not found")
    return {"content": content}


@router.put("/save")
async def save_workspace_skill(
    request: Request,
    body: SaveSkillRequest,
) -> dict[str, Any]:
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    try:
        result = SkillService(workspace_dir).save_skill(
            skill_name=body.source_name or body.name,
            content=body.content,
            target_name=body.name if body.source_name else None,
            config=body.config,
            overwrite=body.overwrite,
        )
    except SkillScanError as exc:
        return _scan_error_response(exc)
    except (ValueError, AppBaseException) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not result.get("success"):
        if result.get("reason") == "conflict":
            raise HTTPException(status_code=409, detail=result)
        raise HTTPException(status_code=404, detail="Skill not found")
    if result.get("mode") != "noop":
        schedule_agent_reload(request, workspace.agent_id)
    return result


@router.put("/{skill_name}/channels")
async def update_skill_channels_endpoint(
    request: Request,
    skill_name: str,
    channels: list[str],
) -> dict[str, Any]:
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    updated = SkillService(workspace_dir).set_skill_channels(
        skill_name,
        channels,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Skill not found")
    schedule_agent_reload(request, workspace.agent_id)
    return {"updated": True, "channels": channels}


@router.put("/{skill_name}/preload")
async def update_skill_preload_endpoint(
    request: Request,
    skill_name: str,
    preload: bool = Body(..., embed=True),
) -> dict[str, Any]:
    from ..agent_context import get_agent_for_request

    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    updated = SkillService(workspace_dir).set_skill_preload(
        skill_name,
        preload,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Skill not found")
    schedule_agent_reload(request, workspace.agent_id)
    return {"updated": True, "preload": preload}


@router.put("/{skill_name}/tags")
async def update_skill_tags(
    request: Request,
    skill_name: str,
    tags: list[str],
) -> dict[str, Any]:
    from ..agent_context import get_agent_for_request

    tags = _validate_tags(tags)
    workspace = await get_agent_for_request(request)
    workspace_dir = Path(workspace.workspace_dir)
    updated = SkillService(workspace_dir).set_skill_tags(
        skill_name,
        tags,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Skill not found")
    return {"updated": True, "tags": tags}


@router.get("/{skill_name}/config")
async def get_skill_config_endpoint(
    request: Request,
    skill_name: str,
) -> dict[str, Any]:
    workspace_dir = await _request_workspace_dir(request)
    manifest = read_skill_manifest(workspace_dir)
    entry = manifest.get("skills", {}).get(skill_name)
    if entry is None:
        raise HTTPException(status_code=404, detail="Skill not found")
    return {"config": entry.get("config", {})}


@router.put("/{skill_name}/config")
async def update_skill_config_endpoint(
    request: Request,
    skill_name: str,
    body: SkillConfigRequest,
) -> dict[str, Any]:
    workspace_dir = await _request_workspace_dir(request)
    manifest_path = get_workspace_skill_manifest_path(workspace_dir)

    def _update(payload: dict[str, Any]) -> bool:
        entry = payload.get("skills", {}).get(skill_name)
        if entry is None:
            return False
        entry["config"] = dict(body.config)
        return True

    updated = mutate_json(
        manifest_path,
        default_workspace_manifest(),
        _update,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Skill not found")
    return {"updated": True}


@router.delete("/{skill_name}/config")
async def delete_skill_config_endpoint(
    request: Request,
    skill_name: str,
) -> dict[str, Any]:
    workspace_dir = await _request_workspace_dir(request)
    manifest_path = get_workspace_skill_manifest_path(workspace_dir)

    def _update(payload: dict[str, Any]) -> bool:
        entry = payload.get("skills", {}).get(skill_name)
        if entry is None:
            return False
        entry.pop("config", None)
        return True

    updated = mutate_json(
        manifest_path,
        default_workspace_manifest(),
        _update,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Skill not found")
    return {"cleared": True}
