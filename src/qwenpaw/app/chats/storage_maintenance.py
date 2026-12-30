# -*- coding: utf-8 -*-
"""Measure chat storage per workspace and compact sparse databases.

Retention deletes rows but never shrinks a SQLite file, so a database can
stay large long after its content has expired. The report is read-only and
safe while the service runs. Compaction needs exclusive access to a database
and refuses any file that another connection still has open.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from filelock import FileLock, Timeout

from ...config.history_path import (
    DEFAULT_HISTORY_DB_FILENAME,
    resolve_history_db_path,
)
from ...utils.sqlite_uri import sqlite_uri
from .models import ChatsFile
from .repo.json_repo import DELETING_PREFIX
from .session import session_relative_paths

DEFAULT_MIN_RECLAIMABLE_BYTES = 8 * 1024 * 1024
DEFAULT_MIN_RECLAIMABLE_RATIO = 0.25

# Label for files that no entry in chats.json refers to.
UNREGISTERED = "unregistered"

_LOCK_TIMEOUT_S = 1.0
# Conversations must not be migrated and compacted at the same time.
_MAINTENANCE_LOCK = ".legacy-maintenance.lock"

CompactionStatus = Literal[
    "eligible",
    "below-threshold",
    "compacted",
    "busy",
    "error",
]


@dataclass(frozen=True)
class DatabaseUsage:
    """Disk use of one SQLite database, including its write-ahead log."""

    path: Path
    file_bytes: int
    live_bytes: int

    @property
    def reclaimable_bytes(self) -> int:
        """Bytes that a compaction is expected to return to the disk."""
        return max(0, self.file_bytes - self.live_bytes)

    def exceeds(self, min_bytes: int, min_ratio: float) -> bool:
        """Whether both the absolute and the relative threshold are met."""
        reclaimable = self.reclaimable_bytes
        return (
            reclaimable > 0
            and reclaimable >= min_bytes
            and reclaimable >= min_ratio * self.file_bytes
        )


@dataclass
class StoreUsage:
    """Aggregate disk use of one kind of chat data."""

    name: str
    path: Path
    files: int = 0
    bytes: int = 0
    # Only set for SQLite stores; other files have no notion of free pages.
    live_bytes: int | None = None
    reclaimable_bytes: int | None = None
    # Files and bytes by what started the session (chat, cron, subagent).
    origins: dict[str, dict[str, int]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def add_file(self, size: int, origin: str | None = None) -> None:
        """Count one file, optionally attributed to a session origin."""
        self.files += 1
        self.bytes += size
        if origin is not None:
            entry = self.origins.setdefault(origin, {"files": 0, "bytes": 0})
            entry["files"] += 1
            entry["bytes"] += size

    def add_database(self, path: Path, origin: str | None = None) -> None:
        """Count one database; an unreadable one still counts its size."""
        try:
            usage = database_usage(path)
        except FileNotFoundError:
            return  # Deleted since it was listed.
        except (OSError, sqlite3.Error) as exc:
            self.errors.append(f"{path.name}: {exc}")
            self.add_file(_file_bytes(path), origin)
            return
        self.add_file(usage.file_bytes, origin)
        self.live_bytes = (self.live_bytes or 0) + usage.live_bytes
        self.reclaimable_bytes = (
            self.reclaimable_bytes or 0
        ) + usage.reclaimable_bytes

    def to_dict(self) -> dict[str, Any]:
        """Return the stable machine-readable form."""
        return {
            "name": self.name,
            "path": str(self.path),
            "files": self.files,
            "bytes": self.bytes,
            "live_bytes": self.live_bytes,
            "reclaimable_bytes": self.reclaimable_bytes,
            "origins": self.origins,
            "errors": self.errors,
        }


@dataclass(frozen=True)
class CompactionResult:
    """Outcome for one database; sizes are unchanged unless compacted."""

    path: Path
    status: CompactionStatus
    bytes_before: int = 0
    bytes_after: int = 0
    reclaimable_bytes: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the stable machine-readable form."""
        return {
            "path": str(self.path),
            "status": self.status,
            "bytes_before": self.bytes_before,
            "bytes_after": self.bytes_after,
            "reclaimable_bytes": self.reclaimable_bytes,
            "error": self.error,
        }


class DatabaseBusyError(RuntimeError):
    """Another connection has the database open."""


def _sidecar(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _file_bytes(path: Path) -> int:
    """Size of a database plus its write-ahead log, tolerating deletion."""
    total = 0
    for candidate in (path, _sidecar(path, "-wal")):
        try:
            total += candidate.stat().st_size
        except FileNotFoundError:
            continue
    return total


def _is_contention(exc: sqlite3.Error) -> bool:
    # Extended codes such as SQLITE_BUSY_SNAPSHOT keep the primary code in
    # their low byte.
    code = (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF
    return code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def database_usage(path: Path) -> DatabaseUsage:
    """Read page counters without changing the database or its directory."""
    path = path.resolve(strict=True)
    uri = sqlite_uri(path, "ro")
    if not any(_sidecar(path, s).exists() for s in ("-wal", "-journal")):
        # A read-only connection to an idle WAL database would otherwise
        # leave empty -wal and -shm files behind.
        uri += "&immutable=1"
    with closing(
        sqlite3.connect(uri, uri=True, timeout=_LOCK_TIMEOUT_S),
    ) as connection:
        page_size, pages, free = (
            int(connection.execute(f"PRAGMA {name}").fetchone()[0])
            for name in ("page_size", "page_count", "freelist_count")
        )
    return DatabaseUsage(
        path=path,
        file_bytes=_file_bytes(path),
        live_bytes=(pages - free) * page_size,
    )


def _quick_check(connection: sqlite3.Connection) -> None:
    result = connection.execute("PRAGMA quick_check(1)").fetchone()[0]
    if result != "ok":
        raise sqlite3.DatabaseError(f"quick_check failed: {result}")


def compact_database(path: Path) -> DatabaseUsage:
    """Rewrite one database without its free pages and return its new usage.

    Raises :class:`DatabaseBusyError` when any other connection is open. If
    the rewrite fails, SQLite rolls back and the original content is kept.
    """
    path = path.resolve(strict=True)
    # VACUUM builds a temporary copy and then writes it back through the log.
    needed = 2 * database_usage(path).live_bytes
    available = shutil.disk_usage(path.parent).free
    if available < needed:
        raise OSError(
            f"not enough free disk space: need {needed} bytes, "
            f"have {available}",
        )
    with closing(
        sqlite3.connect(
            sqlite_uri(path, "rw"),
            uri=True,
            timeout=_LOCK_TIMEOUT_S,
            isolation_level=None,
        ),
    ) as connection:
        try:
            # In WAL mode this fails while any other connection exists, even
            # an idle one, and then keeps new ones out until we close.
            connection.execute("PRAGMA locking_mode=EXCLUSIVE")
            connection.execute("BEGIN EXCLUSIVE")
            connection.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            if _is_contention(exc):
                raise DatabaseBusyError(
                    "database is in use; stop QwenPaw and try again",
                ) from exc
            raise
        # Never rewrite a damaged file: it may still be recoverable as is.
        _quick_check(connection)
        connection.execute("VACUUM")
        _quick_check(connection)
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return database_usage(path)


def _running_config(workspace: Path) -> dict[str, Any]:
    """Read agent settings as stored, without migrating or rewriting them."""
    try:
        config = json.loads(
            (workspace / "agent.json").read_text(encoding="utf-8"),
        )
    except FileNotFoundError:
        return {}
    running = config.get("running") if isinstance(config, dict) else None
    return running if isinstance(running, dict) else {}


def _setting(config: dict[str, Any], *keys: str, default: str) -> str:
    value: Any = config
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, str) and value.strip() else default


def _history_path(workspace: Path, running: dict[str, Any]) -> Path:
    return resolve_history_db_path(
        workspace,
        _setting(
            running,
            "light_context_config",
            "scroll_config",
            "db_filename",
            default=DEFAULT_HISTORY_DB_FILENAME,
        ),
    )


def _conversation_databases(workspace: Path) -> list[Path]:
    """List conversation databases, skipping links and staged deletions."""
    return sorted(
        path
        for path in (workspace / "transcripts").glob("*.db")
        if not path.name.startswith(DELETING_PREFIX)
        and path.is_file()
        and not path.is_symlink()
    )


def _walk_files(root: Path) -> Iterator[tuple[Path, int]]:
    """Yield regular files with sizes; never follow links out of the store."""
    for directory, _, names in os.walk(root):
        for name in names:
            path = Path(directory, name)
            try:
                if path.is_file() and not path.is_symlink():
                    yield path, path.stat().st_size
            except FileNotFoundError:
                continue


def _session_origins(
    workspace: Path,
) -> tuple[dict[str, str], dict[str, str]]:
    """Map storage IDs and session file paths to what started the session."""
    by_storage: dict[str, str] = {}
    by_file: dict[str, str] = {}
    try:
        raw = (workspace / "chats.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return by_storage, by_file
    for chat in ChatsFile.model_validate_json(raw).chats:
        by_storage[chat.storage_id] = chat.source.value
        try:
            paths = session_relative_paths(
                chat.session_id,
                chat.user_id,
                chat.channel,
            )
        except ValueError:
            continue  # Such an identity can never have had a session file.
        for path in paths:
            by_file[path] = chat.source.value
    return by_storage, by_file


def storage_report(workspace: Path) -> list[StoreUsage]:
    """Measure every chat data store of one workspace without writing."""
    workspace = Path(workspace).expanduser().resolve(strict=True)
    running = _running_config(workspace)

    conversations = StoreUsage("conversations", workspace / "transcripts")
    sessions = StoreUsage("sessions", workspace / "sessions")
    by_storage: dict[str, str] | None = None
    by_file: dict[str, str] | None = None
    try:
        by_storage, by_file = _session_origins(workspace)
    except (OSError, ValueError) as exc:
        # Without the registry every file would wrongly look unregistered.
        message = f"chats.json is unreadable: {type(exc).__name__}"
        conversations.errors.append(message)
        sessions.errors.append(message)

    for path in _conversation_databases(workspace):
        conversations.add_database(
            path,
            None
            if by_storage is None
            else by_storage.get(path.stem, UNREGISTERED),
        )

    history = StoreUsage("history", _history_path(workspace, running))
    if history.path.is_file():
        history.add_database(history.path)

    for path, size in _walk_files(sessions.path):
        relative = PurePosixPath(path.relative_to(sessions.path).as_posix())
        if relative.suffix != ".json" or relative.name.startswith("."):
            sessions.add_file(size)  # Import manifests and lock files.
            continue
        sessions.add_file(
            size,
            None
            if by_file is None
            else by_file.get(str(relative), UNREGISTERED),
        )

    stores = [conversations, history, sessions]
    for name, relative_path in (
        (
            "memory_dialog",
            Path(
                _setting(
                    running,
                    "reme_light_memory_config",
                    "session_dir",
                    default="mem_session",
                ),
                "dialog",
            ),
        ),
        (
            "tool_results",
            Path(
                _setting(
                    running,
                    "light_context_config",
                    "tool_result_pruning_config",
                    "tool_results_cache",
                    default="tool_results",
                ),
            ),
        ),
    ):
        store = StoreUsage(name, workspace / relative_path)
        for _, size in _walk_files(store.path):
            store.add_file(size)
        stores.append(store)
    return stores


def _compact_one(
    path: Path,
    *,
    apply: bool,
    min_bytes: int,
    min_ratio: float,
) -> CompactionResult:
    """Handle one database so that a failure cannot stop the others."""
    before = _file_bytes(path)
    reclaimable = 0
    status: CompactionStatus
    try:
        usage = database_usage(path)
        before = usage.file_bytes
        reclaimable = usage.reclaimable_bytes
        if not usage.exceeds(min_bytes, min_ratio):
            status = "below-threshold"
        elif not apply:
            status = "eligible"
        else:
            return CompactionResult(
                path=path,
                status="compacted",
                bytes_before=before,
                bytes_after=compact_database(path).file_bytes,
                reclaimable_bytes=reclaimable,
            )
        error = None
    except DatabaseBusyError as exc:
        status, error = "busy", str(exc)
    except sqlite3.Error as exc:
        status = "busy" if _is_contention(exc) else "error"
        error = str(exc)
    except OSError as exc:
        status, error = "error", str(exc)
    return CompactionResult(
        path=path,
        status=status,
        bytes_before=before,
        bytes_after=_file_bytes(path),
        reclaimable_bytes=reclaimable,
        error=error,
    )


def compact_workspace(
    workspace: Path,
    *,
    apply: bool = False,
    min_bytes: int = DEFAULT_MIN_RECLAIMABLE_BYTES,
    min_ratio: float = DEFAULT_MIN_RECLAIMABLE_RATIO,
) -> list[CompactionResult]:
    """Preview or compact the databases that cross both thresholds.

    No conversation, row or session file is removed; only free pages are.
    """
    workspace = Path(workspace).expanduser().resolve(strict=True)
    paths = _conversation_databases(workspace)
    history = _history_path(workspace, _running_config(workspace))
    if history.is_file():
        paths.append(history)

    def run() -> list[CompactionResult]:
        return [
            _compact_one(
                path,
                apply=apply,
                min_bytes=min_bytes,
                min_ratio=min_ratio,
            )
            for path in paths
        ]

    if not apply:
        return run()
    try:
        with FileLock(workspace / _MAINTENANCE_LOCK, timeout=0):
            return run()
    except Timeout as exc:
        raise DatabaseBusyError(
            f"another maintenance task is running in {workspace}",
        ) from exc
