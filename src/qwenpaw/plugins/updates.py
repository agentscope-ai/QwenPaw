# -*- coding: utf-8 -*-
"""On-disk 'updating' markers for plugin directory swaps."""

from __future__ import annotations

import json
import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from ..utils.io_utils import write_json_atomic
from .safe_fs import parse_optional_absolute, safe_remove, same_location

logger = logging.getLogger(__name__)

STATUS_PREPARED = "prepared"
STATUS_UPDATING = "updating"
STATUS_COMMITTED = "committed"
_STAGING_SUFFIX = "staging"


class RecoveryResult(list[str]):
    """Recovered ids and errors; committed cleanup errors allow load."""

    def __init__(self) -> None:
        super().__init__()
        self.failures: dict[str, str] = {}
        self.blocked: dict[str, str] = {}

    def fail(
        self,
        plugin_id: str,
        error: BaseException,
        *,
        committed: bool,
    ) -> None:
        message = str(error) or type(error).__name__
        previous = self.failures.get(plugin_id)
        self.failures[plugin_id] = (
            f"{previous}; {message}" if previous else message
        )
        if not committed:
            self.blocked[plugin_id] = message


def updates_dir(create: bool = True) -> Path:
    """Return the update-marker directory, optionally creating it."""
    from ..constant import WORKING_DIR

    path = Path(WORKING_DIR) / "plugin_updates"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def marker_path(plugin_id: str, create: bool = True) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in plugin_id)
    return updates_dir(create=create) / f"{safe}.json"


def write_updating_marker(
    plugin_id: str,
    *,
    backup_path: Path,
    target_path: Path,
    staging_path: Path | None = None,
    status: str = STATUS_PREPARED,
    phase: str | None = None,
    old_version: str | None = None,
    preserve_backup: bool = False,
    old_identity: tuple[int, int] | None = None,
) -> None:
    """Record an in-flight directory swap so boot can restore it."""
    payload: dict[str, Any] = {
        "plugin_id": plugin_id,
        "status": status,
        "backup_path": str(backup_path),
        "target_path": str(target_path),
    }
    if staging_path is not None:
        payload["staging_path"] = str(staging_path)
    if phase is not None:
        payload["phase"] = phase
    if old_version is not None:
        payload["old_version"] = old_version
    if preserve_backup:
        payload["preserve_backup"] = True
        payload["old_identity"] = old_identity
    write_json_atomic(marker_path(plugin_id), payload)


def mark_update_restored(plugin_id: str) -> None:
    """Record that the old directory is back before restoring its service."""
    path = marker_path(plugin_id)
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        data["phase"] = "restored"
        write_json_atomic(path, data)


def mark_update_committed(plugin_id: str) -> None:
    """A directory swap can commit only with a readable update marker."""
    path = marker_path(plugin_id)
    data = json.loads(path.read_text(encoding=f"utf-8"))
    if (
        not isinstance(data, dict)
        or data.get(f"plugin_id") != plugin_id
        or data.get(f"status") not in (STATUS_PREPARED, STATUS_UPDATING)
        or not data.get(f"backup_path")
        or not data.get(f"target_path")
    ):
        raise ValueError(f"Invalid update marker for '{plugin_id}'")
    data["status"] = STATUS_COMMITTED
    data["activate_committed"] = True
    write_json_atomic(path, data)


def update_is_committed(plugin_id: str) -> bool:
    """Whether the on-disk update marker already committed this swap."""
    path = marker_path(plugin_id)
    if not path.is_file():
        return False
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and _is_committed(
        str(data.get(f"status") or f"").strip(),
        data,
    )


def _is_committed(status, data) -> bool:
    return status == STATUS_COMMITTED or bool(data.get("activate_committed"))


def update_marker_status(plugin_id: str) -> str | None:
    """Return the on-disk update-marker status, if any."""
    path = marker_path(plugin_id)
    if not path.is_file():
        return None
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    status = str(data.get("status") or "").strip()
    return status or None


def clear_updating_marker(plugin_id: str) -> None:
    path = marker_path(plugin_id)
    if path.is_file():
        path.unlink()


def preserved_update_backup(plugin_id: str) -> Path | None:
    """Return unknown-owner files that a committed repair must retain."""
    path = marker_path(plugin_id)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return (
        parse_optional_absolute(data.get("backup_path"))
        if data.get("preserve_backup")
        else None
    )


def update_staging_path(target: Path, plugin_id: str) -> Path:
    """Return the sibling directory used to stage a source replacement."""
    return target.with_name(f"{target.name}.{plugin_id}.{_STAGING_SUFFIX}")


def allocate_update_backup_path(target: Path, plugin_id: str) -> Path:
    """Return a sibling backup path that does not already exist."""
    for _ in range(16):
        candidate = target.with_name(
            f"{target.name}.{plugin_id}.{uuid.uuid4().hex[:8]}.bak",
        )
        if not candidate.exists():
            return candidate
    raise RuntimeError(
        f"could not allocate a unique update backup for '{plugin_id}'",
    )


def is_update_source_available(plugin_id: str, source: Path) -> bool:
    """Check source publication without recovering or modifying the update."""
    prefix, _, suffix = source.name.rpartition(f".{plugin_id}.")
    if prefix and (
        suffix == _STAGING_SUFFIX or re.fullmatch(r"[0-9a-f]{8}\.bak", suffix)
    ):
        return False

    path = marker_path(plugin_id, create=False)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True
    if (
        not isinstance(data, dict)
        or data.get("plugin_id", plugin_id) != plugin_id
    ):
        raise ValueError(f"Invalid update marker for '{plugin_id}'")
    target = parse_optional_absolute(data.get("target_path"))
    if target is None or not same_location(source, target):
        return False
    status = str(data.get("status") or "")
    if _is_committed(status, data):
        return True
    backup = parse_optional_absolute(data.get("backup_path"))
    if (
        status not in {STATUS_PREPARED, STATUS_UPDATING}
        or data.get("phase") not in {"staging", "restored"}
        or backup is None
        or backup.exists()
        or data.get("preserve_backup")
    ):
        return False
    _validate_previous_target(plugin_id, target, data)
    return True


def live_prepared_backup(plugin_id: str) -> Path | None:
    """Backup still referenced by a non-committed update marker."""
    if update_is_committed(plugin_id):
        return None
    path = marker_path(plugin_id)
    if not path.is_file():
        return None
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    backup = parse_optional_absolute(data.get("backup_path"))
    if backup is not None and backup.exists():
        return backup
    return None


def recover_one_update(plugin_id: str) -> str | None:
    """Restore one plugin's update marker. May raise OSError."""
    path = marker_path(plugin_id)
    if not path.is_file():
        return None
    return _restore_one_marker(path)


def interrupted_update_ids() -> list[str]:
    """Return marker ids without restoring current-process transactions."""
    from ..constant import WORKING_DIR

    root = Path(WORKING_DIR) / "plugin_updates"
    return [
        _peek_marker_plugin_id(path) or path.stem
        for path in sorted(root.glob("*.json"))
    ]


def recover_interrupted_updates(
    owns_commit=None,
    *,
    plugin_id: str | None = None,
) -> RecoveryResult:
    """Restore plugin dirs still marked updating. Returns restored ids.

    Each marker is isolated: an occupied target must not stop the rest.
    """
    from ..constant import WORKING_DIR

    root = Path(WORKING_DIR) / "plugin_updates"
    restored = RecoveryResult()
    if not root.is_dir():
        return restored
    paths = (
        [marker_path(plugin_id)]
        if plugin_id is not None
        else sorted(root.glob("*.json"))
    )
    for path in paths:
        if not path.is_file():
            continue
        plugin_id = _peek_marker_plugin_id(path) or path.stem
        if (
            plugin_id
            and owns_commit is not None
            and not owns_commit(plugin_id)
        ):
            continue
        try:
            restored_id = _restore_one_marker(path)
        except (OSError, shutil.Error) as exc:
            failed_id = plugin_id or path.stem
            restored.fail(
                failed_id,
                exc,
                committed=update_is_committed(failed_id),
            )
            logger.exception(
                "Could not restore update marker for '%s'; "
                "leaving it for needs_restart",
                plugin_id or path.name,
            )
            continue
        if restored_id:
            restored.append(restored_id)
    return restored


def _peek_marker_plugin_id(path: Path) -> str | None:
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return str(data.get("plugin_id") or path.stem) or None


def _restore_one_marker(path: Path) -> str | None:
    try:
        data: dict[str, Any] = json.loads(
            path.read_text(encoding="utf-8"),
        )
    except json.JSONDecodeError as exc:
        raise OSError(f"Corrupt update marker at {path}") from exc
    status = str(data.get("status") or "")
    plugin_id = str(data.get("plugin_id") or path.stem)
    backup = parse_optional_absolute(data.get("backup_path"))
    target = parse_optional_absolute(data.get("target_path"))
    staging = parse_optional_absolute(data.get("staging_path"))
    if _is_committed(status, data):
        if plugin_id:
            from .provision import commit_prepared_migrations

            commit_prepared_migrations(plugin_id)
        if backup is not None and not data.get("preserve_backup"):
            safe_remove(backup, purpose="drop committed update backup")
        if staging is not None:
            safe_remove(staging, purpose="drop committed update staging")
        path.unlink(missing_ok=True)
        return None
    if status not in {STATUS_PREPARED, STATUS_UPDATING}:
        return None
    if backup is None or target is None:
        raise OSError(
            f"Update marker for '{plugin_id}' has missing recovery paths",
        )
    if not backup.exists():
        if data.get("phase") not in {"staging", "restored"}:
            raise OSError(
                f"Update marker for '{plugin_id}' has no usable backup",
            )
        _validate_previous_target(plugin_id, target, data)
        if staging is not None:
            safe_remove(staging, purpose="drop interrupted update staging")
        path.unlink(missing_ok=True)
        return plugin_id
    if staging is not None:
        safe_remove(staging, purpose="drop prepared update staging")
    if target.exists():
        safe_remove(target, purpose="remove partial update target")
    shutil.move(str(backup), str(target))
    path.unlink(missing_ok=True)
    logger.warning(
        "Restored plugin '%s' from interrupted update backup",
        plugin_id,
    )
    return plugin_id


def _validate_previous_target(
    plugin_id: str,
    target: Path,
    data: dict[str, Any],
) -> None:
    """Validate residual identity without pretending it has a manifest."""
    if not data.get("preserve_backup"):
        _validate_old_target(plugin_id, target, data.get("old_version"))
        return
    identity = target.lstat()
    if (
        target.is_symlink()
        or not target.is_dir()
        or [identity.st_dev, identity.st_ino] != data.get("old_identity")
    ):
        raise OSError(f"Original residual directory changed: {target}")


def _validate_old_target(
    plugin_id: str,
    target: Path,
    old_version: object,
) -> None:
    """Require the unchanged old plugin before recovery without a backup."""
    from .architecture import PluginManifest

    if target.is_symlink() or not target.is_dir():
        raise OSError(f"Old plugin directory is unavailable: {target}")
    try:
        manifest_path = target / "plugin.json"
        if manifest_path.is_symlink():
            raise ValueError("old plugin manifest is a symlink")
        manifest = PluginManifest.from_dict(
            json.loads(manifest_path.read_text(encoding="utf-8")),
        )
        if manifest.id != plugin_id or manifest.version != old_version:
            raise ValueError("old plugin identity does not match marker")
    except (OSError, ValueError, KeyError) as exc:
        raise OSError(
            f"Cannot validate old plugin '{plugin_id}': {exc}",
        ) from exc
