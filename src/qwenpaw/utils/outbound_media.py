# -*- coding: utf-8 -*-
"""Host-owned snapshots created only by already-authorized media tools.

URL consumers must never call ``stage_outbound_file`` to authorize a URL.
Pending delivery pins survive restarts; quota exhaustion fails closed rather
than evicting a file whose platform result is unknown.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextvars import ContextVar, Token
import json
import logging
import math
import os
from pathlib import Path
import re
import stat
import time
import unicodedata
from urllib.parse import unquote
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
_MAX_SEND_FILE_BINDINGS = 1024
logger = logging.getLogger(__name__)

# Parked cross-turn approval bindings keyed by (scope, tool_call_id) ->
# (raw_file_path, resolved_file_path). Entries are immutable once created.
_SEND_FILE_BINDINGS: OrderedDict[
    tuple[str, str],
    tuple[str, str],
] = OrderedDict()
_ACTIVE_SEND_FILE_CALL_ID: ContextVar[str | None] = ContextVar(
    f"active_send_file_call_id",
    default=None,
)
_ACTIVE_SEND_FILE_SCOPE: ContextVar[str | None] = ContextVar(
    f"active_send_file_scope",
    default=None,
)
_ACTIVE_SEND_FILE_RESUMED: ContextVar[bool] = ContextVar(
    f"active_send_file_resumed",
    default=False,
)
_ACTIVE_SEND_FILE_REQUIRE_BOUND: ContextVar[bool] = ContextVar(
    f"active_send_file_require_bound",
    default=False,
)
# Per-turn in-flight immutable binding:
# (scope, tool_call_id, stored_raw, stored_resolved).
_ACTIVE_SEND_FILE_INFLIGHT: ContextVar[
    tuple[str, str, str, str] | None
] = ContextVar(
    f"active_send_file_inflight",
    default=None,
)


def _resolve_send_file_candidate(
    raw_path: str,
    base_dir: Path | str | None,
) -> str:
    """Resolve one candidate file path against *base_dir* or project root."""
    expanded = os.path.expanduser(raw_path)
    candidate = Path(expanded).expanduser()
    if candidate.is_absolute():
        return str(candidate)
    if base_dir is not None:
        return str(Path(base_dir) / expanded)
    from ..config.context import get_all_project_dir_paths, get_tool_base_dir

    roots = get_all_project_dir_paths()
    root = roots[0] if roots else get_tool_base_dir()
    return str(root / expanded)


def _path_exists_for_selection(path_str: str) -> bool:
    """Return True if *path_str* exists on disk (including Windows long)."""
    try:
        if os.name == f"nt" and windows_path_has_verbatim_component(path_str):
            return os.path.exists(to_windows_extended_path(path_str))
        if os.path.exists(path_str):
            return True
        if os.name == f"nt":
            extended = to_windows_extended_path(path_str)
            if extended != path_str and os.path.exists(extended):
                return True
    except OSError:
        return False
    return False


def resolve_send_file_path(
    file_path: str,
    *,
    base_dir: Path | str | None = None,
) -> str:
    """Select target path once: exact literal first, then compat fallbacks.

    Preserves exact Unicode code points (NFC vs NFD) and literal percent
    sequences (such as ``report%20.txt``), falling back to NFC normalization
    and/or ``unquote()`` only when the exact literal path does not exist and
    a fallback candidate exists on disk.
    """
    literal = _resolve_send_file_candidate(file_path, base_dir)
    if _path_exists_for_selection(literal):
        return literal
    seen = {file_path}
    decoded = unquote(file_path)
    fallbacks = (
        unicodedata.normalize(f"NFC", file_path),
        decoded,
        unicodedata.normalize(f"NFC", decoded),
    )
    for raw_candidate in fallbacks:
        if raw_candidate in seen:
            continue
        seen.add(raw_candidate)
        candidate = _resolve_send_file_candidate(raw_candidate, base_dir)
        if _path_exists_for_selection(candidate):
            return candidate
    return literal


def _effective_binding_scope(scope: str | None) -> str:
    """Resolve the active binding isolation scope."""
    return scope or _ACTIVE_SEND_FILE_SCOPE.get() or f"default"


def _matches_active_context(scope: str, tool_call_id: str) -> bool:
    """Return True when *(scope, tool_call_id)* matches active context."""
    active_call_id = _ACTIVE_SEND_FILE_CALL_ID.get()
    if not active_call_id or active_call_id != tool_call_id:
        return False
    return _effective_binding_scope(None) == scope


def bind_send_file_target(
    tool_call_id: str,
    raw_file_path: str,
    *,
    base_dir: Path | str | None = None,
    scope: str | None = None,
    park: bool = True,
) -> str:
    """Bind one immutable resolved file path to *(scope, tool_call_id)*.

    Once created, a binding is never re-resolved or overwritten. Subsequent
    permission hooks receiving either the original raw path or the already
    normalized resolved path receive the bound target directly; mismatched
    inputs fail closed with ``ValueError``.
    """
    effective_scope = _effective_binding_scope(scope)
    key = (effective_scope, tool_call_id)
    matches_active = _matches_active_context(effective_scope, tool_call_id)

    inflight = _ACTIVE_SEND_FILE_INFLIGHT.get()
    if (
        inflight is not None
        and inflight[0] == effective_scope
        and inflight[1] == tool_call_id
    ):
        stored_raw, stored_resolved = inflight[2], inflight[3]
        if raw_file_path in (stored_raw, stored_resolved):
            return stored_resolved
        raise ValueError(
            f"Send file target mismatch for bound tool call {tool_call_id}",
        )

    existing = _SEND_FILE_BINDINGS.get(key)
    if existing is not None:
        stored_raw, stored_resolved = existing
        if raw_file_path in (stored_raw, stored_resolved):
            _SEND_FILE_BINDINGS.move_to_end(key)
            if matches_active:
                _ACTIVE_SEND_FILE_INFLIGHT.set(
                    (
                        effective_scope,
                        tool_call_id,
                        stored_raw,
                        stored_resolved,
                    ),
                )
            return stored_resolved
        raise ValueError(
            f"Send file target mismatch for bound tool call {tool_call_id}",
        )

    resolved = resolve_send_file_path(raw_file_path, base_dir=base_dir)
    if matches_active:
        _ACTIVE_SEND_FILE_INFLIGHT.set(
            (effective_scope, tool_call_id, raw_file_path, resolved),
        )
    if park:
        _SEND_FILE_BINDINGS[key] = (raw_file_path, resolved)
        _SEND_FILE_BINDINGS.move_to_end(key)
        while len(_SEND_FILE_BINDINGS) > _MAX_SEND_FILE_BINDINGS:
            _SEND_FILE_BINDINGS.popitem(last=False)
    return resolved


def consume_bound_send_file_target(
    tool_call_id: str,
    raw_file_path: str,
    *,
    scope: str | None = None,
    exact_resolved_only: bool = False,
) -> str | None:
    """Consume and verify the bound path for *(scope, tool_call_id)*."""
    effective_scope = _effective_binding_scope(scope)
    key = (effective_scope, tool_call_id)

    inflight = _ACTIVE_SEND_FILE_INFLIGHT.get()
    parked = _SEND_FILE_BINDINGS.pop(key, None)

    entry: tuple[str, str] | None = None
    if (
        inflight is not None
        and inflight[0] == effective_scope
        and inflight[1] == tool_call_id
    ):
        entry = (inflight[2], inflight[3])
        _ACTIVE_SEND_FILE_INFLIGHT.set(None)
    elif parked is not None:
        entry = parked

    if entry is None:
        return None
    stored_raw, stored_resolved = entry
    if exact_resolved_only:
        return stored_resolved if raw_file_path == stored_resolved else None
    if raw_file_path not in (stored_raw, stored_resolved):
        return None
    return stored_resolved


def clear_bound_send_file_target(
    tool_call_id: str,
    *,
    scope: str | None = None,
) -> None:
    """Remove any pending bound path for *(scope, tool_call_id)*."""
    effective_scope = _effective_binding_scope(scope)
    _SEND_FILE_BINDINGS.pop((effective_scope, tool_call_id), None)
    inflight = _ACTIVE_SEND_FILE_INFLIGHT.get()
    if (
        inflight is not None
        and inflight[0] == effective_scope
        and inflight[1] == tool_call_id
    ):
        _ACTIVE_SEND_FILE_INFLIGHT.set(None)


def set_active_send_file_context(
    call_id: str | None,
    *,
    scope: str | None = None,
    resumed: bool = False,
    require_bound: bool = False,
    inflight: tuple[str, str, str, str] | None = None,
) -> tuple[
    Token[str | None],
    Token[str | None],
    Token[bool],
    Token[bool],
    Token[tuple[str, str, str, str] | None],
]:
    """Bind current tool call identity, scope, and enforcement flags."""
    call_token = _ACTIVE_SEND_FILE_CALL_ID.set(call_id)
    scope_token = _ACTIVE_SEND_FILE_SCOPE.set(scope)
    resumed_token = _ACTIVE_SEND_FILE_RESUMED.set(resumed)
    require_token = _ACTIVE_SEND_FILE_REQUIRE_BOUND.set(
        require_bound or resumed,
    )
    inflight_token = _ACTIVE_SEND_FILE_INFLIGHT.set(inflight)
    return (
        call_token,
        scope_token,
        resumed_token,
        require_token,
        inflight_token,
    )


def reset_active_send_file_context(
    tokens: tuple[
        Token[str | None],
        Token[str | None],
        Token[bool],
        Token[bool],
        Token[tuple[str, str, str, str] | None],
    ],
) -> None:
    """Restore previous send-file context var values."""
    (
        call_token,
        scope_token,
        resumed_token,
        require_token,
        inflight_token,
    ) = tokens
    _ACTIVE_SEND_FILE_CALL_ID.reset(call_token)
    _ACTIVE_SEND_FILE_SCOPE.reset(scope_token)
    _ACTIVE_SEND_FILE_RESUMED.reset(resumed_token)
    _ACTIVE_SEND_FILE_REQUIRE_BOUND.reset(require_token)
    _ACTIVE_SEND_FILE_INFLIGHT.reset(inflight_token)


def get_active_send_file_call_id() -> str | None:
    """Return the active send-file tool_call_id from context, if any."""
    return _ACTIVE_SEND_FILE_CALL_ID.get()


def get_active_send_file_scope() -> str | None:
    """Return the active send-file isolation scope from context, if any."""
    return _ACTIVE_SEND_FILE_SCOPE.get()


def is_active_send_file_resumed() -> bool:
    """Return True when executing a previously approved resumed tool call."""
    return _ACTIVE_SEND_FILE_RESUMED.get()


def is_active_send_file_require_bound() -> bool:
    """Return True when execution entered permission checks and needs bind."""
    return _ACTIVE_SEND_FILE_REQUIRE_BOUND.get()


def get_active_send_file_inflight() -> tuple[str, str, str, str] | None:
    """Return the active in-flight send-file binding tuple, if any."""
    return _ACTIVE_SEND_FILE_INFLIGHT.get()


def mark_active_send_file_checked(*, scope: str | None = None) -> None:
    """Mark the current send-file call as having entered permission checks."""
    _ACTIVE_SEND_FILE_REQUIRE_BOUND.set(True)
    if scope and _ACTIVE_SEND_FILE_SCOPE.get() is None:
        _ACTIVE_SEND_FILE_SCOPE.set(scope)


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
            write_json_atomic(directory / f".state.json", state)


async def update_outbound_media(
    workspace_dir: Path | str | None,
    content_parts: list[dict],
    delivery_id: str,
    *,
    pending: bool,
) -> None:
    """Pin before IPC, or release after a definitive platform outcome."""
    if workspace_dir is not None:
        ws_path = Path(workspace_dir)
        roots_cmp = {
            comparison_path(ws_path.absolute()) / f"media" / f"outbound",
            comparison_path(_openable_path(ws_path).resolve())
            / f"media"
            / f"outbound",
        }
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
                and path_cmp.parent.parent.parent in roots_cmp
                and re.fullmatch(r"[0-9a-f]{32}", path_cmp.parent.parent.name)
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
