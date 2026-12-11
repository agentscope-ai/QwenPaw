# -*- coding: utf-8 -*-
"""Host-owned snapshots created only by already-authorized media tools.

URL consumers must never call ``stage_outbound_file`` to authorize a URL.
Pending delivery pins survive restarts; quota exhaustion fails closed rather
than evicting a file whose platform result is unknown.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from pathlib import Path
import re
import stat
import time
import uuid

from .io_utils import get_sync_path_lock, run_sync_io, write_json_atomic
from .media_paths import (
    comparison_path,
    local_media_path,
    strip_windows_verbatim_prefix,
    to_windows_extended_path,
    windows_path_has_verbatim_component,
    windows_path_requires_verbatim,
    windows_path_utf16_len,
)

OUTBOUND_MEDIA_TTL_SECONDS = 7 * 86400
OUTBOUND_MEDIA_MAX_BYTES = 512 * 1024 * 1024
OUTBOUND_MEDIA_MAX_FILES = 256
logger = logging.getLogger(__name__)


def _normalize_fs_path(path: Path) -> Path:
    """Strip short Windows verbatim prefixes while keeping required ones."""
    if os.name != f"nt":
        return path
    raw = str(path)
    normalized = strip_windows_verbatim_prefix(raw, preserve_long_paths=True)
    return Path(normalized) if normalized != raw else path


def _openable_path(path: Path) -> Path:
    """Return a path usable for Windows I/O (long or verbatim names)."""
    if os.name == f"nt":
        raw = str(path)
        if windows_path_has_verbatim_component(raw):
            return Path(to_windows_extended_path(raw))
        if not path.exists():
            extended = Path(to_windows_extended_path(raw))
            if extended != path and extended.exists():
                return extended
    return path


def _win_io_dir_for_target(directory: Path, target: Path) -> Path:
    """Return *directory* with Windows extended prefix if *target* needs it."""
    if os.name == f"nt" and windows_path_requires_verbatim(str(target)):
        return Path(to_windows_extended_path(str(directory)))
    return directory


def _abs_preserving_verbatim(local: str) -> Path:
    """Build an absolute ``Path`` without stripping Windows trailing dots."""
    candidate = Path(local)
    if candidate.is_absolute():
        return candidate
    return candidate.absolute()


def _root(workspace: Path, *, create: bool = False) -> Path:
    workspace = _normalize_fs_path(_openable_path(workspace).resolve())
    if create:
        workspace.mkdir(parents=True, exist_ok=True)
    root = workspace / f"media" / f"outbound"
    if os.name == f"nt" and windows_path_utf16_len(str(root)) >= 200:
        # Leave room for <32-hex>/data/<filename> under Windows MAX_PATH.
        root = Path(to_windows_extended_path(str(root)))
    for directory in (root.parent, root):
        if directory.is_symlink():
            raise ValueError(f"Outbound media directory must not be a symlink")
        if create:
            directory.mkdir(exist_ok=True)
    return root


def _read_state(directory: Path) -> dict:
    directory = _win_io_dir_for_target(directory, directory / f".state.json")
    state_path = directory / f".state.json"
    if (
        not re.fullmatch(r"[0-9a-f]{32}", directory.name)
        or directory.is_symlink()
        or state_path.is_symlink()
    ):
        raise ValueError("Invalid outbound media state")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if (
        not isinstance(state, dict)
        or state.get("schema") != "qwenpaw.outbound-media.v1"
    ):
        raise ValueError("Invalid outbound media schema")
    name = state["name"]
    if (
        not isinstance(name, str)
        or name in {"", ".", ".."}
        or Path(name).name != name
    ):
        raise ValueError("Invalid outbound media filename")
    if not isinstance(state["pending"], list) or not all(
        isinstance(pin, str) for pin in state["pending"]
    ):
        raise ValueError("Invalid outbound media pins")
    if not isinstance(state["expires_at"], (int, float)) or not math.isfinite(
        state["expires_at"],
    ):
        raise ValueError("Invalid outbound media expiry")
    return state


def resolve_outbound_staging_dir(dir_path: Path | str) -> Path | None:
    """Recover staged payload file for a legacy outbound directory path."""
    candidate = _openable_path(Path(dir_path))
    if candidate.is_symlink() or not candidate.is_dir():
        return None
    entry_dir = candidate.parent if candidate.name == f"data" else candidate
    if (
        entry_dir.is_symlink()
        or not re.fullmatch(r"[0-9a-f]{32}", entry_dir.name)
        or entry_dir.parent.name != f"outbound"
        or entry_dir.parent.parent.name != f"media"
    ):
        return None
    try:
        state = _read_state(entry_dir)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    data_dir = entry_dir / f"data"
    if os.name == f"nt" and windows_path_requires_verbatim(str(data_dir)):
        data_dir = Path(to_windows_extended_path(str(data_dir)))
    if data_dir.is_symlink():
        return None
    payload = data_dir / state[f"name"]
    if os.name == f"nt" and windows_path_requires_verbatim(str(payload)):
        payload = Path(to_windows_extended_path(str(payload)))
    if payload.is_symlink() or not payload.is_file():
        return None
    return payload


def _remove(directory: Path, name: str) -> None:
    # Remove only our known files, never recursively sweep workspace media.
    directory = _win_io_dir_for_target(directory, directory / f"data" / name)
    if directory.is_symlink() or (directory / f"data").is_symlink():
        raise ValueError(f"Invalid outbound media directory")
    for path in (
        directory / f"data" / name,
        directory / f".part",
        directory / f".state.json",
    ):
        path.unlink(missing_ok=True)
    if (directory / f"data").exists():
        (directory / f"data").rmdir()
    directory.rmdir()


def _cleanup(root: Path) -> tuple[int, int]:
    total = count = 0
    if not root.exists():
        return total, count
    for directory in root.iterdir():
        if (
            directory.is_symlink()
            or not directory.is_dir()
            or not re.fullmatch(r"[0-9a-f]{32}", directory.name)
        ):
            continue
        try:
            state = _read_state(directory)
            entry_dir = _win_io_dir_for_target(
                directory,
                directory / f"data" / state[f"name"],
            )
            if (entry_dir / f"data").is_symlink():
                raise ValueError(f"Invalid outbound media directory")
            path = entry_dir / f"data" / state[f"name"]
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            if not state[f"pending"] and state[f"expires_at"] <= time.time():
                _remove(entry_dir, state[f"name"])
                continue
            total += info.st_size
            count += 1
        except (OSError, ValueError, KeyError, TypeError):
            # Corrupt state cannot establish that a pending send is settled.
            # Charge its files against admission without deleting anything.
            walk_dir = (
                Path(to_windows_extended_path(str(directory)))
                if os.name == f"nt"
                else directory
            )
            for base, dirs, files in os.walk(walk_dir, followlinks=False):
                dirs[:] = [
                    name
                    for name in dirs
                    if not (Path(base) / name).is_symlink()
                ]
                for name in files:
                    path = Path(base) / name
                    if not path.is_symlink():
                        total += path.stat().st_size
            count += 1
    return total, count


def _stage(path: Path, workspace: Path, created: list[Path]) -> Path:
    name = path.name
    path = _openable_path(path).resolve(strict=True)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Outbound media source must be a regular file")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(os.open(path, flags), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (
            before.st_dev,
            before.st_ino,
        ):
            raise ValueError("Outbound media source must be a regular file")
        resolved = path.resolve()
        workspace_resolved = _openable_path(workspace).resolve()
        needs_verbatim_isolation = (
            os.name == f"nt"
            and windows_path_has_verbatim_component(str(resolved))
        )
        if not needs_verbatim_isolation and comparison_path(
            resolved,
        ).is_relative_to(
            comparison_path(workspace_resolved),
        ):
            return _normalize_fs_path(resolved)
        root = _root(workspace, create=True)
        with get_sync_path_lock(root):
            total, count = _cleanup(root)
            if (
                count >= OUTBOUND_MEDIA_MAX_FILES
                or total + info.st_size > OUTBOUND_MEDIA_MAX_BYTES
            ):
                raise ValueError("Outbound media storage quota exceeded")
            directory = root / uuid.uuid4().hex
            directory = _win_io_dir_for_target(
                directory,
                directory / f"data" / name,
            )
            directory.mkdir(mode=0o700)
            created.append(directory)
            destination = directory / f"data" / name
            try:
                (directory / "data").mkdir(mode=0o700)
                size = 0
                with (directory / ".part").open("xb") as target:
                    while chunk := source.read(1024 * 1024):
                        size += len(chunk)
                        if total + size > OUTBOUND_MEDIA_MAX_BYTES:
                            raise ValueError(
                                "Outbound media storage quota exceeded",
                            )
                        target.write(chunk)
                (directory / ".part").replace(destination)
                write_json_atomic(
                    directory / ".state.json",
                    {
                        "schema": "qwenpaw.outbound-media.v1",
                        "name": name,
                        "expires_at": time.time() + OUTBOUND_MEDIA_TTL_SECONDS,
                        "pending": [],
                    },
                    retry_windows_replace=True,
                )
                return _normalize_fs_path(destination)
            except BaseException:
                _remove(directory, name)
                raise


async def stage_outbound_file(path: Path | str) -> Path:
    """Snapshot an authorized local file before returning an attachment."""
    from ..config.context import get_current_workspace_dir
    from ..constant import WORKING_DIR

    workspace = Path(get_current_workspace_dir() or WORKING_DIR)
    created: list[Path] = []
    try:
        return await run_sync_io(_stage, Path(path), workspace, created)
    except asyncio.CancelledError:
        # run_sync_io waits until handles are closed before cancellation.
        if created and created[0].exists():

            def discard() -> None:
                with get_sync_path_lock(created[0].parent):
                    if created[0].exists():
                        _remove(created[0], Path(path).name)

            await run_sync_io(discard)
        raise


def _update(
    workspace: Path,
    parts: list[dict],
    delivery_id: str,
    pending: bool,
) -> None:
    root = _root(workspace)
    root_cmp = comparison_path(root)
    with get_sync_path_lock(root):
        for part in parts:
            kind = part.get(f"type")
            locator = part.get(f"data" if kind == f"audio" else f"{kind}_url")
            if not isinstance(locator, str) or not (
                local := local_media_path(locator)
            ):
                continue
            path_cmp = comparison_path(_abs_preserving_verbatim(local))
            # Merely seeing a local URL grants nothing. Only exact snapshot
            # locations with our metadata can acquire a lifecycle pin.
            directory_cmp = path_cmp.parent.parent
            if (
                directory_cmp.parent != root_cmp
                or path_cmp.parent.name != f"data"
            ):
                continue
            directory = root / directory_cmp.name
            directory = _win_io_dir_for_target(
                directory,
                directory / f"data" / path_cmp.name,
            )
            path = directory / f"data" / path_cmp.name
            if path.is_symlink():
                continue
            if path.parent.is_symlink():
                raise ValueError(f"Invalid outbound media directory")
            try:
                state = _read_state(directory)
            except FileNotFoundError:
                continue
            if path.name != state[f"name"]:
                continue
            pins = set(state[f"pending"])
            if pending:
                pins.add(delivery_id)
            else:
                pins.discard(delivery_id)
                state[f"expires_at"] = time.time() + OUTBOUND_MEDIA_TTL_SECONDS
            state[f"pending"] = sorted(pins)
            write_json_atomic(
                directory / f".state.json",
                state,
                retry_windows_replace=True,
            )


async def update_outbound_media(
    workspace_dir: Path | str | None,
    content_parts: list[dict],
    delivery_id: str,
    *,
    pending: bool,
) -> None:
    """Pin before IPC, or release after a definitive platform outcome."""
    if workspace_dir is None:
        return
    candidates = []
    pending_parts = list(content_parts)
    while pending_parts:
        part = pending_parts.pop()
        if part.get(f"type") == f"tool_result" and isinstance(
            part.get(f"output"),
            list,
        ):
            pending_parts.extend(part[f"output"])
        kind = part.get(f"type")
        locator = part.get(f"data" if kind == f"audio" else f"{kind}_url")
        if not isinstance(locator, str) or not (
            local := local_media_path(locator)
        ):
            continue
        path_cmp = comparison_path(_abs_preserving_verbatim(local))
        if (
            path_cmp.parent.name == f"data"
            and re.fullmatch(r"[0-9a-f]{32}", path_cmp.parent.parent.name)
            and path_cmp.parent.parent.parent.name == f"outbound"
            and path_cmp.parent.parent.parent.parent.name == f"media"
        ):
            candidates.append(part)
    if not candidates:
        return
    try:
        await run_sync_io(
            _update,
            Path(workspace_dir),
            candidates,
            delivery_id,
            pending,
        )
    except (OSError, ValueError, KeyError, TypeError):
        if pending:
            raise
        # Settlement bookkeeping cannot turn an acknowledged upload into
        # a failure (and an unsafe duplicate retry). Keep its durable pin.
        logger.warning(
            "Could not release outbound media delivery pin",
            exc_info=True,
        )


async def cleanup_outbound_media(workspace_dir: Path | str) -> None:
    """Expire only unpinned snapshots in this workspace's controlled store."""

    def clean() -> None:
        root = _root(Path(workspace_dir))
        with get_sync_path_lock(root):
            _cleanup(root)

    await run_sync_io(clean)
