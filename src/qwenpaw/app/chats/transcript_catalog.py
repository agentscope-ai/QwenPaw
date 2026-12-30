# -*- coding: utf-8 -*-
"""Workspace catalog and per-session durable transcript stores."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from functools import partialmethod
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Iterator
from uuid import uuid4

from ...utils.sqlite_uri import sqlite_uri
from .repo.json_repo import (
    DELETING_PREFIX,
    JsonChatRepository,
    staged_storage_ids,
)
from .models import ChatSpec, session_storage_identity
from .legacy_status import migration_status, validate_source_binding
from .harness_session import HarnessResumeState
from .transcript import (
    RuntimeSnapshot,
    TranscriptCursor,
    TranscriptPage,
    TranscriptStore,
    TranscriptUserMessagePage,
)

if TYPE_CHECKING:
    from .harness_history import HandoffForm

logger = logging.getLogger(__name__)

_BUSY_TIMEOUT_MS = 5_000
_CATALOG_SCHEMA_VERSION = 1
_DELETING_PREFIX = ".deleting-"


@dataclass(frozen=True)
class _StagedSessionDeletion:
    """Reversible transcript files held until chat deletion commits."""

    storage_id: str
    files: tuple[tuple[Path, Path], ...]


def _find_session_row(connection, session_id, user_id, channel):
    """Resolve empty and self user IDs to the same stored conversation."""
    _, user_id, _ = session_storage_identity(session_id, user_id, channel)
    rows = connection.execute(
        "SELECT * FROM transcript_files WHERE session_id = ? "
        "AND channel = ? AND (user_id = ? OR "
        "(user_id = '' AND session_id = ?))",
        (session_id, channel, user_id, user_id),
    ).fetchall()
    if len(rows) > 1:
        raise ValueError("conflicting transcript storage identities")
    return rows[0] if rows else None


def resolve_session_database_path(
    workspace_dir: str | Path,
    *,
    session_id: str,
    user_id: str,
    channel: str,
) -> Path | None:
    """Resolve one exact conversation identity without creating storage."""
    workspace = Path(workspace_dir).expanduser()
    catalog_path = workspace / "transcript_catalog.db"
    if not catalog_path.is_file():
        return None
    uri = sqlite_uri(catalog_path.resolve(), "ro")
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        row = _find_session_row(
            connection,
            session_id,
            user_id,
            channel,
        )
    finally:
        connection.close()
    if row is None:
        return None
    path = workspace / "transcripts" / f"{row['storage_id']}.db"
    return path if path.is_file() else None


class _SessionHandle:
    """One session store with lease accounting."""

    def __init__(self, store: TranscriptStore) -> None:
        self.store = store
        self.active = 0
        self.running_turns: set[str] = set()

    def close(self) -> None:
        """Close the session database."""
        self.store.close()


# pylint: disable=too-many-public-methods
class TranscriptCatalog:
    """Route transcript operations to independent per-session databases."""

    def __init__(
        self,
        workspace_dir: str | Path,
        *,
        recover_orphaned_turns: bool = True,
        recover_on_open: bool = True,
    ) -> None:
        self._workspace_dir = Path(workspace_dir).expanduser()
        self._workspace_dir.mkdir(parents=True, exist_ok=True)
        self._path = self._workspace_dir / "transcript_catalog.db"
        self._transcript_dir = self._workspace_dir / "transcripts"
        self._transcript_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._closed = False
        self._recover_orphaned_turns = recover_orphaned_turns
        self._handles: dict[str, _SessionHandle] = {}
        self._staged_deletions: set[str] = set()
        self._migration_resets: set[tuple[str, str, str]] = set()
        # On exFAT SQLite's first write to an empty file can change its
        # inode. Reopen after the probe byte so DELETE mode sees a stable
        # inode instead of raising SQLITE_READONLY_DBMOVED during setup.
        if not self._path.exists() or self._path.stat().st_size == 0:
            sqlite3.connect(str(self._path)).close()
        self._conn = sqlite3.connect(
            str(self._path),
            check_same_thread=False,
        )
        try:
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
            self._create_schema()
            self._conn.execute("PRAGMA journal_mode=DELETE")
            if recover_on_open:
                self.recover_startup_state()
        except BaseException:
            self._conn.close()
            raise

    def recover_startup_state(self) -> None:
        """Recover workspace-owned transcript state during startup."""
        with self._condition:
            if self._closed:
                raise RuntimeError("transcript catalog is closed")
            self._recover_staged_deletions()
            self._rebuild_from_chats()

    def _create_schema(self) -> None:
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, _CATALOG_SCHEMA_VERSION):
                raise ValueError(
                    f"unsupported transcript catalog schema version {version}",
                )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transcript_files (
                    storage_id       TEXT PRIMARY KEY,
                    session_id       TEXT NOT NULL,
                    user_id          TEXT NOT NULL,
                    channel          TEXT NOT NULL,
                    UNIQUE(channel, user_id, session_id)
                )
                """,
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS deletion_operations (
                    operation_id   TEXT PRIMARY KEY,
                    chat_ids_json  TEXT NOT NULL,
                    targets_json   TEXT NOT NULL,
                    phase          TEXT NOT NULL,
                    last_error     TEXT,
                    attempt_count  INTEGER NOT NULL DEFAULT 0
                )
                """,
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_forks (
                    child_chat_id  TEXT PRIMARY KEY,
                    chat_json      TEXT NOT NULL,
                    provider       TEXT NOT NULL,
                    phase          TEXT NOT NULL,
                    external_id    TEXT
                )
                """,
            )
            columns = {
                row[1]
                for row in self._conn.execute(
                    "PRAGMA table_info(transcript_files)",
                )
            }
            if columns != {"storage_id", "session_id", "user_id", "channel"}:
                raise ValueError("unsupported transcript catalog schema")
            if version == 0:
                self._conn.execute(
                    f"PRAGMA user_version={_CATALOG_SCHEMA_VERSION}",
                )

    def _store_path(self, storage_id: str) -> Path:
        return self._transcript_dir / f"{storage_id}.db"

    @staticmethod
    def _staged_path(path: Path) -> Path:
        return path.with_name(f"{DELETING_PREFIX}{path.name}")

    def _recover_staged_deletions(self) -> None:
        """Restore or finish transcript deletions interrupted by shutdown."""
        staged_databases = staged_storage_ids(self._transcript_dir)
        if not staged_databases:
            return
        path = self._workspace_dir / "chats.json"
        retained = None
        if path.exists():
            # Binding conflicts must stop recovery before any files move.
            try:
                chats = JsonChatRepository(path)._load_sync().chats
                retained = {chat.storage_id for chat in chats}
            except (FileNotFoundError, json.JSONDecodeError):
                logger.error(
                    "Cannot verify interrupted transcript deletions",
                    exc_info=True,
                )
        for storage_id in staged_databases:
            files = tuple(
                (candidate, self._staged_path(candidate))
                for candidate in (
                    self._store_path(storage_id),
                    self._store_path(storage_id).with_name(
                        f"{storage_id}.db-wal",
                    ),
                    self._store_path(storage_id).with_name(
                        f"{storage_id}.db-shm",
                    ),
                )
            )
            if retained is None or storage_id in retained:
                for original, staged_path in files:
                    if not staged_path.exists():
                        continue
                    if original.exists():
                        raise ValueError(
                            "conflicting staged transcript deletion",
                        )
                    staged_path.replace(original)
                continue
            for _original, staged_path in files:
                staged_path.unlink(missing_ok=True)
            with self._conn:
                self._conn.execute(
                    "DELETE FROM transcript_files WHERE storage_id = ?",
                    (storage_id,),
                )

    def _rebuild_from_chats(self) -> None:
        """Rebuild missing catalog rows from chats.json and DB identity."""
        path = self._workspace_dir / "chats.json"
        try:
            chats = (
                JsonChatRepository(path)
                ._load_sync(
                    verify_bindings=True,
                )
                .chats
            )
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return
        for spec in chats:
            chat = spec.model_dump(mode="json")
            storage_id = chat.get("storage_id")
            session_id = chat.get("session_id")
            user_id = chat.get("user_id")
            channel = chat.get("channel")
            if not (
                isinstance(storage_id, str)
                and storage_id
                and isinstance(session_id, str)
                and session_id
                and isinstance(user_id, str)
                and isinstance(channel, str)
            ):
                continue
            db_path = self._store_path(storage_id)
            registered = self._catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            if registered is not None:
                if registered["storage_id"] != storage_id:
                    raise ValueError("chat catalog identity mismatch")
                continue
            if not db_path.is_file():
                continue
            store = TranscriptStore(
                db_path,
                storage_id=storage_id,
                create=False,
            )
            try:
                if not (
                    store.has_session(
                        session_id=session_id,
                        user_id=user_id,
                        channel=channel,
                    )
                    or store.is_pristine()
                ):
                    raise ValueError("chat database identity mismatch")
            finally:
                store.close()
            with self._conn:
                self._conn.execute(
                    "INSERT INTO transcript_files("
                    "storage_id, session_id, user_id, channel) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(storage_id) DO UPDATE SET "
                    "session_id = excluded.session_id, "
                    "user_id = excluded.user_id, channel = excluded.channel",
                    (storage_id, session_id, user_id, channel),
                )

    def _catalog_row(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> sqlite3.Row | None:
        return _find_session_row(
            self._conn,
            session_id,
            user_id,
            channel,
        )

    def _chat_spec(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> ChatSpec | None:
        path = self._workspace_dir / "chats.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return None
        for chat in raw.get("chats", []):
            if not isinstance(chat, dict):
                continue
            if session_storage_identity(
                chat.get("session_id", ""),
                chat.get("user_id", ""),
                chat.get("channel", ""),
            ) == session_storage_identity(session_id, user_id, channel):
                return ChatSpec.model_validate(chat)
        return None

    def _chat_storage_id(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> str | None:
        chat = self._chat_spec(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        )
        return chat.storage_id if chat is not None else None

    def _ensure_catalog_session(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        create: bool,
        storage_id: str | None = None,
        initialize_identity: bool = False,
        initialize_migration: bool = False,
    ) -> sqlite3.Row | None:
        row = self._catalog_row(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        )
        if row is not None:
            return row

        if not create:
            return None
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            if row is not None:
                return row
            storage_id = (
                storage_id
                or self._chat_storage_id(
                    session_id=session_id,
                    user_id=user_id,
                    channel=channel,
                )
                or str(uuid4())
            )
            target = self._store_path(storage_id)
            # Publish new recording databases only after identity commits.
            # Otherwise restart can register a pristine file from chats.json.
            staging = (
                TemporaryDirectory(
                    prefix=".recording-",
                    dir=self._transcript_dir,
                )
                if (initialize_identity or initialize_migration)
                and not target.exists()
                else nullcontext(None)
            )
            with staging as directory:
                path = Path(directory) / target.name if directory else target
                store = TranscriptStore(path, storage_id=storage_id)
                try:
                    if not (
                        store.has_session(
                            session_id=session_id,
                            user_id=user_id,
                            channel=channel,
                        )
                        or store.is_pristine()
                    ):
                        raise ValueError("orphan transcript identity mismatch")
                    if initialize_migration:
                        store.record_legacy_migration(
                            session_id=session_id,
                            user_id=user_id,
                            channel=channel,
                        )
                    elif initialize_identity:
                        store.ensure_session_identity(
                            session_id=session_id,
                            user_id=user_id,
                            channel=channel,
                        )
                finally:
                    store.close()
                if directory:
                    path.replace(target)
            self._conn.execute(
                "INSERT INTO transcript_files("
                "session_id, user_id, channel, storage_id) "
                "VALUES (?, ?, ?, ?)",
                (
                    session_id,
                    user_id,
                    channel,
                    storage_id,
                ),
            )
            return self._catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )

    @contextmanager
    def recording_lease(self, *, turn_id: str, **identity: Any):
        """Keep live recording owned through failed-write finalization."""
        with self._lease(
            create=True,
            initialize_identity=True,
            **identity,
        ):
            try:
                yield
            finally:
                self._release_turn(
                    identity["session_id"],
                    turn_id,
                    user_id=identity["user_id"],
                    channel=identity["channel"],
                )

    def _wait_for_migration_reset(self, key) -> None:
        """Wait under the condition without allowing a new database lease."""
        while key in self._migration_resets and not self._closed:
            self._condition.wait()
        if self._closed:
            raise RuntimeError("transcript catalog is closed")

    @contextmanager
    def _lease(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        create: bool,
        storage_id: str | None = None,
        initialize_identity: bool = False,
        initialize_migration: bool = False,
    ) -> Iterator[_SessionHandle | None]:
        handle: _SessionHandle | None = None
        with self._condition:
            key = session_storage_identity(session_id, user_id, channel)
            self._wait_for_migration_reset(key)
            row = self._ensure_catalog_session(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                create=create,
                storage_id=storage_id,
                initialize_identity=initialize_identity,
                initialize_migration=initialize_migration,
            )
            resolved_storage_id = None
            if row is not None:
                candidate = str(row["storage_id"])
                if candidate not in self._staged_deletions:
                    resolved_storage_id = candidate
            if resolved_storage_id is not None:
                storage_id = resolved_storage_id
                handle = self._handles.get(resolved_storage_id)
                if handle is None:
                    path = self._store_path(resolved_storage_id)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    handle = _SessionHandle(
                        TranscriptStore(
                            path,
                            storage_id=storage_id,
                            create=False,
                        ),
                    )
                    try:
                        if initialize_identity:
                            handle.store.ensure_session_identity(
                                session_id=session_id,
                                user_id=user_id,
                                channel=channel,
                            )
                        if self._recover_orphaned_turns:
                            handle.store.recover_running_turns()
                    except BaseException:
                        handle.close()
                        raise
                    self._handles[resolved_storage_id] = handle
                handle.active += 1
        if handle is None:
            yield None
            return
        try:
            yield handle
        finally:
            with self._condition:
                handle.active -= 1
                if handle.active == 0 and not handle.running_turns:
                    if storage_id is not None:
                        self._handles.pop(storage_id, None)
                    handle.close()
                self._condition.notify_all()

    def _resolve_catalog_row(
        self,
        *,
        session_id: str,
        user_id: str | None = None,
        channel: str | None = None,
    ) -> sqlite3.Row | None:
        if user_id is not None and channel is not None:
            return self._catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
        rows = self._conn.execute(
            "SELECT * FROM transcript_files WHERE session_id = ?",
            (session_id,),
        ).fetchall()
        if len(rows) > 1:
            raise ValueError("ambiguous transcript session identity")
        return rows[0] if rows else None

    def _release_turn(
        self,
        session_id: str,
        turn_id: str,
        *,
        user_id: str | None = None,
        channel: str | None = None,
    ) -> None:
        with self._condition:
            row = self._resolve_catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            if row is None:
                return
            storage_id = str(row["storage_id"])
            handle = self._handles.get(storage_id)
            if handle is None:
                return
            handle.running_turns.discard(turn_id)
            if handle.active == 0 and not handle.running_turns:
                self._handles.pop(storage_id, None)
                handle.close()
            self._condition.notify_all()

    def _identity_for_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        channel: str | None = None,
    ) -> tuple[str, str] | None:
        with self._lock:
            row = self._resolve_catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            if row is not None:
                return str(row["user_id"]), str(row["channel"])
            return None

    def start_turn(self, **kwargs: Any) -> None:
        """Create a turn in its session-owned database."""
        with self._lease(
            session_id=kwargs["session_id"],
            user_id=kwargs["user_id"],
            channel=kwargs["channel"],
            create=True,
        ) as handle:
            if handle is None:
                raise RuntimeError("failed to create transcript session")
            handle.store.start_turn(**kwargs)
            with self._condition:
                handle.running_turns.add(str(kwargs["turn_id"]))

    def _on_store(
        self,
        method: str,
        missing: str | None = None,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        **arguments: Any,
    ) -> Any:
        """Call one store method for a conversation that already exists."""
        with self._lease(
            create=False,
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        ) as handle:
            if handle is not None:
                return getattr(handle.store, method)(
                    session_id=session_id,
                    **arguments,
                )
        if missing:
            raise ValueError(missing)
        return None

    delivery_status = partialmethod(_on_store, "delivery_status")
    latest_delivery_notice = partialmethod(_on_store, "latest_delivery_notice")
    legacy_harness = partialmethod(_on_store, "legacy_harness")
    harness_thread_account = partialmethod(_on_store, "harness_thread_account")
    record_delivery = partialmethod(
        _on_store,
        "record_delivery",
        "submission transcript missing",
    )
    authorize_harness_replacement = partialmethod(
        _on_store,
        "authorize_harness_replacement",
        "Conversation history is unavailable.",
    )

    def read_provider_state(self, **identity: Any) -> dict[str, Any]:
        """Read native session and Turn bindings for one conversation."""
        with self._lease(create=False, **identity) as handle:
            if handle is None:
                return {
                    "binding": None,
                    "boundaries": {},
                    "has_history": False,
                    "has_failed_delivery": False,
                }
            return handle.store.read_provider_state(
                session_id=identity["session_id"],
            )

    def harness_resume_state(self, **call: Any) -> HarnessResumeState:
        """Look up a Harness thread only inside the caller's conversation."""
        state = self._on_store("harness_resume_state", **call)
        return state or HarnessResumeState()

    def public_handoff(self, *, form: HandoffForm, **call: Any) -> Any:
        quoted = self._on_store(
            "public_handoff",
            None
            if form == "built_in"
            else "Conversation history is unavailable.",
            form=form,
            **call,
        )
        return quoted or ("" if form == "inline" else [])

    def read_public_history(self, **call: Any) -> dict[str, Any]:
        from .harness_history import HISTORY_REFERENCE_UNAVAILABLE

        return self._on_store(
            "read_public_history",
            HISTORY_REFERENCE_UNAVAILABLE,
            **call,
        )

    def recent_text_by_prefix(
        self,
        *,
        prefix: str,
        limit: int,
        **identity: Any,
    ) -> list[tuple[str, str, str]]:
        """Read only within the requested conversation's identity lease."""
        with self._lease(create=False, **identity) as handle:
            if handle is None:
                return []
            return handle.store.recent_text_by_prefix(
                **identity,
                prefix=prefix,
                limit=limit,
            )

    def read_legacy_turn_blocks(self, **identity: Any) -> dict:
        """Read imported turns under the conversation identity lease."""
        with self._lease(create=False, **identity) as handle:
            if handle is None:
                return {}
            return handle.store.read_legacy_turn_blocks(
                session_id=identity["session_id"],
            )

    def record_provider_fact(
        self,
        *,
        kind: str,
        data: dict[str, Any],
        turn_id: str | None = None,
        **identity: Any,
    ) -> None:
        """Persist provider facts in the session-owned event database."""
        with self._lease(create=False, **identity) as handle:
            if handle is None:
                raise ValueError("provider conversation database is missing")
            handle.store.record_provider_fact(
                session_id=identity["session_id"],
                kind=kind,
                data=data,
                turn_id=turn_id,
            )

    def has_session(self, **kwargs: Any) -> bool:
        """Return whether a durable transcript session already exists."""
        with self._lease(create=False, **kwargs) as handle:
            if handle is None:
                return False
            return handle.store.has_session(**kwargs)

    def storage_id_for(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> str:
        """Return the immutable physical identity for a logical session."""
        with self._lock:
            row = self._catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            if row is None:
                raise KeyError(session_id)
            return str(row["storage_id"])

    def import_legacy_messages(self, **kwargs: Any) -> bool:
        """Seed a new session database from legacy display history."""
        with self._lease(
            session_id=kwargs["session_id"],
            user_id=kwargs["user_id"],
            channel=kwargs["channel"],
            create=True,
        ) as handle:
            if handle is None:
                raise RuntimeError("failed to create transcript session")
            return handle.store.import_legacy_messages(**kwargs)

    def ensure_session_database(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> None:
        """Create the empty destination before legacy Recall import."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=True,
        ):
            pass

    def ensure_empty_session_database(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> None:
        """Materialize an empty registered chat for a checkpoint."""
        identity = session_storage_identity(session_id, user_id, channel)
        with self._condition:
            operations = self._conn.execute(
                "SELECT targets_json FROM deletion_operations",
            ).fetchall()
            for operation in operations:
                targets = json.loads(operation["targets_json"])
                if any(
                    session_storage_identity(
                        target.get("session_id", ""),
                        target.get("user_id", ""),
                        target.get("channel", ""),
                    )
                    == identity
                    for target in targets
                ):
                    raise RuntimeError("conversation deletion is pending")
            row = self._catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            chat_storage_id = self._chat_storage_id(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            if chat_storage_id is None:
                raise KeyError(session_id)
            if row is not None and str(row["storage_id"]) != chat_storage_id:
                raise ValueError("chat catalog identity mismatch")
            storage_id = chat_storage_id
            with self._lease(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                create=True,
                storage_id=storage_id,
                initialize_identity=True,
            ) as handle:
                if handle is None:
                    raise RuntimeError("failed to create empty session")

    def is_empty_session(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Return whether a durable session has no conversation state."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                return False
            return handle.store.is_empty_session(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )

    def read_runtime_state(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> RuntimeSnapshot | None:
        """Read one session's authoritative runtime snapshot."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                return None
            return handle.store.read_runtime_state(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )

    def read_current_usage(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> tuple[int, dict[str, Any] | None] | None:
        """Read context usage without decoding the runtime state."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                return None
            return handle.store.read_current_usage(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )

    def record_legacy_migration(self, **kwargs: Any) -> bool:
        """Record migration progress under the conversation lease."""
        with self._lease(
            session_id=kwargs["session_id"],
            user_id=kwargs["user_id"],
            channel=kwargs["channel"],
            create=True,
            initialize_migration=True,
        ) as handle:
            if handle is None:
                raise RuntimeError("failed to create migration session")
            return handle.store.record_legacy_migration(**kwargs)

    def reset_incomplete_migration(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        provider_binding: dict | None = None,
    ) -> bool:
        """Discard failed import storage after its source has been validated."""
        identity = {
            "session_id": session_id,
            "user_id": user_id,
            "channel": channel,
        }
        key = session_storage_identity(session_id, user_id, channel)
        with self._condition:
            self._wait_for_migration_reset(key)
            row = self._catalog_row(**identity)
            chat = self._chat_spec(**identity) if row is None else None
            storage_id = (
                str(row["storage_id"])
                if row is not None
                else chat.storage_id
                if chat is not None
                else None
            )
            if storage_id is None:
                return False
            if (
                row is None
                and self._conn.execute(
                    "SELECT 1 FROM transcript_files WHERE storage_id = ?",
                    (storage_id,),
                ).fetchone()
            ):
                raise ValueError("chat catalog identity mismatch")
            if storage_id in self._staged_deletions:
                raise RuntimeError("conversation is being deleted")
            path = self._store_path(storage_id)
            if migration_status(path, **identity) not in {
                "incomplete",
                "missing",
            }:
                return False
            self._migration_resets.add(key)
            try:
                handle = self._handles.get(storage_id)
                while handle is not None:
                    if handle.running_turns:
                        raise RuntimeError("conversation has an active turn")
                    if not handle.active:
                        self._handles.pop(storage_id, None)
                        handle.close()
                        break
                    self._condition.wait()
                    handle = self._handles.get(storage_id)
                if self._closed:
                    raise RuntimeError("transcript catalog is closed")
                current = self._catalog_row(**identity)
                if (current is None) != (row is None) or (
                    current is not None and current["storage_id"] != storage_id
                ):
                    raise RuntimeError("conversation storage changed")
                if storage_id in self._staged_deletions:
                    raise RuntimeError("conversation is being deleted")
                status = migration_status(path, **identity)
                if status not in {"incomplete", "missing"}:
                    return False
                if status == "incomplete":
                    validate_source_binding(path, provider_binding)
                # Remove the main file first. A remaining sidecar can never
                # be mistaken for an intact database on a later retry.
                staging = path.with_name(path.name + ".migrating")
                for candidate in (path, staging):
                    for suffix in ("", "-wal", "-shm", "-journal"):
                        candidate.with_name(candidate.name + suffix).unlink(
                            missing_ok=True,
                        )
                # Canonical keys coordinate aliases; persist raw ownership.
                raw_identity = (
                    {name: current[name] for name in identity}
                    if current is not None
                    else {
                        "session_id": chat.session_id,
                        "user_id": chat.user_id,
                        "channel": chat.channel,
                    }
                )
                store = TranscriptStore(staging, storage_id=storage_id)
                try:
                    # Publish identity and started together. A restart must
                    # never mistake this replacement for a native session.
                    store.record_legacy_migration(**raw_identity)
                finally:
                    store.close()
                # Closing the sole connection checkpoints its WAL. Publish
                # only a complete database; retry discards abandoned staging.
                staging.replace(path)
                with self._conn:
                    self._conn.execute(
                        "DELETE FROM transcript_files WHERE storage_id = ?",
                        (storage_id,),
                    )
                    # Retain the original mapping until its replacement
                    # commits, including for catalog-only ACP sessions.
                    self._conn.execute(
                        "INSERT INTO transcript_files "
                        "(storage_id, session_id, user_id, channel) "
                        "VALUES (?, ?, ?, ?)",
                        (
                            storage_id,
                            raw_identity["session_id"],
                            raw_identity["user_id"],
                            raw_identity["channel"],
                        ),
                    )
                return True
            finally:
                self._migration_resets.discard(key)
                self._condition.notify_all()

    def has_incomplete_legacy_migration(self, **identity: Any) -> bool:
        """Read migration readiness without creating a conversation."""
        key = session_storage_identity(
            identity["session_id"],
            identity["user_id"],
            identity["channel"],
        )
        with self._condition:
            self._wait_for_migration_reset(key)
            row = self._catalog_row(**identity)
            if row is None:
                return False
            return migration_status(
                self._store_path(str(row["storage_id"])),
                session_id=identity["session_id"],
                user_id=identity["user_id"],
                channel=identity["channel"],
            ) in {"incomplete", "missing"}

    def append_context(self, *, message, generation, **identity):
        """Append under the same lease as the matching runtime snapshot."""
        with self._lease(create=True, **identity) as handle:
            if handle is None:
                raise RuntimeError("failed to create runtime session")
            return handle.store.append_context(
                **identity,
                message=message,
                generation=generation,
            )

    def write_runtime_state(self, **kwargs: Any) -> tuple[int, bool]:
        """Persist one session's runtime snapshot."""
        with self._lease(
            session_id=kwargs["session_id"],
            user_id=kwargs["user_id"],
            channel=kwargs["channel"],
            create=True,
        ) as handle:
            if handle is None:
                raise RuntimeError("failed to create runtime session")
            return handle.store.write_runtime_state(**kwargs)

    def read_turn_context(self, **kwargs: Any) -> RuntimeSnapshot | None:
        """Read a committed turn context under the session identity lease."""
        with self._lease(
            session_id=kwargs["session_id"],
            user_id=kwargs["user_id"],
            channel=kwargs["channel"],
            create=False,
        ) as handle:
            if handle is None:
                return None
            return handle.store.read_turn_context(**kwargs)

    def turn_context_exists(self, **kwargs: Any) -> bool:
        """Report turn-context presence without rebuilding the revision."""
        with self._lease(
            session_id=kwargs["session_id"],
            user_id=kwargs["user_id"],
            channel=kwargs["channel"],
            create=False,
        ) as handle:
            if handle is None:
                return False
            return handle.store.turn_context_exists(**kwargs)

    def replaced_append(self, *, turn_id, **identity):
        """Read what the turn replaced by ``turn_id`` added to the context."""
        with self._lease(create=False, **identity) as handle:
            if handle is None:
                return None
            return handle.store.replaced_append(turn_id=turn_id, **identity)

    def replaces_unsaved_harness_turn(self, *, turn_id, **identity):
        """Whether ``turn_id`` replaces a Harness turn that saved nothing."""
        with self._lease(create=False, **identity) as handle:
            if handle is None:
                return False
            return handle.store.replaces_unsaved_harness_turn(
                turn_id=turn_id,
                **identity,
            )

    def update_runtime_state(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        path: list[str],
        value: Any,
        create_if_missing: bool,
        delete: bool = False,
    ) -> None:
        """Update one nested runtime value under the session lock."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=create_if_missing,
        ) as handle:
            if handle is None:
                raise KeyError(session_id)
            try:
                handle.store.update_runtime_state(
                    session_id=session_id,
                    path=path,
                    value=value,
                    delete=delete,
                )
            except KeyError:
                if not create_if_missing:
                    raise
                handle.store.write_runtime_state(
                    session_id=session_id,
                    user_id=user_id,
                    channel=channel,
                    state={},
                    only_if_missing=True,
                )
                handle.store.update_runtime_state(
                    session_id=session_id,
                    path=path,
                    value=value,
                    delete=delete,
                )

    def replace_runtime_state(self, **kwargs: Any) -> None:
        """Replace one session's runtime snapshot exactly."""
        with self._lease(
            session_id=kwargs["session_id"],
            user_id=kwargs["user_id"],
            channel=kwargs["channel"],
            create=True,
        ) as handle:
            if handle is None:
                raise RuntimeError("failed to create runtime session")
            handle.store.replace_runtime_state(**kwargs)

    def set_current_usage(self, **kwargs: Any) -> None:
        """Update the current context projection for one session."""
        self._write_existing("set_current_usage", **kwargs)

    def export_session_database(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bytes:
        """Export one session database for a checkpoint."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                raise KeyError(session_id)
            return handle.store.export_database(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )

    def restore_session_database(
        self,
        blob: bytes,
        *,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> None:
        """Restore one session database from a checkpoint."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                raise KeyError(session_id)
            handle.store.restore_database(
                blob,
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )

    def _write_existing(self, method_name: str, **kwargs: Any) -> Any:
        session_id = str(kwargs["session_id"])
        route_user = kwargs.pop("user_id", None)
        route_channel = kwargs.pop("channel", None)
        identity = self._identity_for_session(
            session_id,
            user_id=route_user,
            channel=route_channel,
        )
        if identity is None:
            raise ValueError("transcript session does not exist")
        user_id, channel = identity
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                raise ValueError("transcript session does not exist")
            method = getattr(handle.store, method_name)
            try:
                return method(**kwargs)
            except BaseException:
                turn_id = kwargs.get("turn_id")
                if turn_id is not None:
                    self._release_turn(
                        session_id,
                        str(turn_id),
                        user_id=user_id,
                        channel=channel,
                    )
                raise

    def can_fork_turn(self, **kwargs: Any) -> bool:
        return self._write_existing("can_fork_turn", **kwargs)

    def has_applied_input(self, input_id: str, **identity: Any) -> bool:
        with self._lease(create=False, **identity) as handle:
            return handle is not None and handle.store.has_applied_input(
                input_id,
            )

    def apply_steers(self, **kwargs: Any) -> None:
        self._write_existing("apply_steers", **kwargs)

    def upsert_message(self, **kwargs: Any) -> None:
        self._write_existing("upsert_message", **kwargs)

    def finish_turn(self, **kwargs: Any) -> None:
        self._write_existing("finish_turn", **kwargs)
        self._release_turn(
            str(kwargs["session_id"]),
            str(kwargs["turn_id"]),
            user_id=kwargs.get("user_id"),
            channel=kwargs.get("channel"),
        )

    def commit_turn(self, **kwargs: Any) -> None:
        """Commit a terminal turn while holding its session lease."""
        self._write_existing("commit_turn", **kwargs)
        self._release_turn(
            str(kwargs["session_id"]),
            str(kwargs["turn_id"]),
            user_id=kwargs.get("user_id"),
            channel=kwargs.get("channel"),
        )

    def fail_turn(self, **kwargs: Any) -> bool:
        """Settle a failed invocation without reopening its live store."""
        result = self._write_existing("fail_turn", **kwargs)
        self._release_turn(
            str(kwargs["session_id"]),
            str(kwargs["turn_id"]),
            user_id=kwargs.get("user_id"),
            channel=kwargs.get("channel"),
        )
        return result

    def read_replay_page(self, **kwargs: Any) -> list[tuple[int, str]]:
        """Read a bounded committed replay page under a session lease."""
        session_id = str(kwargs["session_id"])
        route_user = kwargs.pop("user_id", None)
        route_channel = kwargs.pop("channel", None)
        identity = self._identity_for_session(
            session_id,
            user_id=route_user,
            channel=route_channel,
        )
        if identity is None:
            raise ValueError("transcript session does not exist")
        user_id, channel = identity
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                raise ValueError("transcript session does not exist")
            return handle.store.read_replay_page(**kwargs)

    def attach_turn_usage(self, **kwargs: Any) -> bool:
        return bool(self._write_existing("attach_turn_usage", **kwargs))

    def get_page(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        before: TranscriptCursor | None = None,
        after_message_id: str | None = None,
        before_message_id: str | None = None,
        limit: int = 20,
        max_bytes: int = 2 * 1024 * 1024,
        max_content_blocks: int = 40,
    ) -> TranscriptPage | None:
        """Read one page without holding a workspace-wide message lock."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                return None
            return handle.store.get_page(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                before=before,
                after_message_id=after_message_id,
                before_message_id=before_message_id,
                limit=limit,
                max_bytes=max_bytes,
                max_content_blocks=max_content_blocks,
            )

    def get_user_message_text(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        message_id: str,
    ) -> str | None:
        """Read one user input through the session lease."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                return None
            return handle.store.get_user_message_text(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                message_id=message_id,
            )

    def get_user_message_page(
        self,
        *,
        session_id: str,
        user_id: str,
        channel: str,
        before: TranscriptCursor | None = None,
        limit: int = 200,
    ) -> TranscriptUserMessagePage | None:
        """Read one lightweight user-message navigation page."""
        with self._lease(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            create=False,
        ) as handle:
            if handle is None:
                return None
            return handle.store.get_user_message_page(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                before=before,
                limit=limit,
            )

    def clone_session(
        self,
        *,
        source_session_id: str,
        source_user_id: str,
        source_channel: str,
        target_session_id: str,
        target_user_id: str,
        target_channel: str,
        target_storage_id: str | None = None,
    ) -> bool:
        """Clone completed history and agent runtime into a new session."""
        with self._lock:
            target_existed = (
                self._catalog_row(
                    session_id=target_session_id,
                    user_id=target_user_id,
                    channel=target_channel,
                )
                is not None
            )
        try:
            with self._lease(
                session_id=source_session_id,
                user_id=source_user_id,
                channel=source_channel,
                create=False,
            ) as source:
                if source is None:
                    return False
                with self._lease(
                    session_id=target_session_id,
                    user_id=target_user_id,
                    channel=target_channel,
                    create=True,
                    storage_id=target_storage_id,
                ) as target:
                    if target is None:
                        raise RuntimeError("failed to create fork session")
                    return target.store.clone_completed_session_from(
                        source_path=source.store.path,
                        source_session_id=source_session_id,
                        target_session_id=target_session_id,
                        target_user_id=target_user_id,
                        target_channel=target_channel,
                    )
        except BaseException:
            if not target_existed:
                self.delete_session(
                    target_session_id,
                    target_user_id,
                    target_channel,
                )
            raise

    def fork_at_turn(
        self,
        *,
        source_session_id: str,
        source_user_id: str,
        source_channel: str,
        source_chat_id: str,
        turn_id: str,
        target_session_id: str,
        target_user_id: str,
        target_channel: str,
        target_storage_id: str,
        native_context: bool = False,
        keeps_runtime: bool = False,
    ) -> int:
        """Create one independently rebuildable conversation at a turn."""
        with self._lock:
            target_existed = (
                self._catalog_row(
                    session_id=target_session_id,
                    user_id=target_user_id,
                    channel=target_channel,
                )
                is not None
            )
        try:
            with self._lease(
                session_id=source_session_id,
                user_id=source_user_id,
                channel=source_channel,
                create=False,
            ) as source:
                if source is None:
                    raise KeyError("source transcript session not found")
                with self._lease(
                    session_id=target_session_id,
                    user_id=target_user_id,
                    channel=target_channel,
                    create=True,
                    storage_id=target_storage_id,
                ) as target:
                    if target is None:
                        raise RuntimeError("failed to create fork session")
                    return target.store.fork_completed_turn_from(
                        source_path=source.store.path,
                        source_session_id=source_session_id,
                        source_chat_id=source_chat_id,
                        turn_id=turn_id,
                        target_session_id=target_session_id,
                        target_user_id=target_user_id,
                        target_channel=target_channel,
                        native_context=native_context,
                        keeps_runtime=keeps_runtime,
                    )
        except BaseException:
            if not target_existed:
                self.delete_session(
                    target_session_id,
                    target_user_id,
                    target_channel,
                )
            raise

    def session_message_payloads(
        self,
        *,
        start_date: str,
        end_date: str,
    ) -> list[tuple[str, str, list[dict[str, Any]]]]:
        """Return persisted messages grouped by session and channel."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id, user_id, channel "
                "FROM transcript_files ORDER BY session_id",
            ).fetchall()
        result: list[tuple[str, str, list[dict[str, Any]]]] = []
        for row in rows:
            session_id = str(row["session_id"])
            with self._lease(
                session_id=session_id,
                user_id=str(row["user_id"]),
                channel=str(row["channel"]),
                create=False,
            ) as handle:
                if handle is None:
                    continue
                messages = handle.store.message_payloads(
                    session_id=session_id,
                    start_date=start_date,
                    end_date=end_date,
                )
            if messages:
                result.append((session_id, str(row["channel"]), messages))
        return result

    def session_runtime_payloads(
        self,
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """Return runtime states grouped by session and channel."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id, user_id, channel "
                "FROM transcript_files ORDER BY session_id",
            ).fetchall()
        result: list[tuple[str, str, dict[str, Any]]] = []
        for row in rows:
            session_id = str(row["session_id"])
            user_id = str(row["user_id"])
            channel = str(row["channel"])
            with self._lease(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                create=False,
            ) as handle:
                if handle is None:
                    continue
                snapshot = handle.store.read_runtime_state(
                    session_id=session_id,
                    user_id=user_id,
                    channel=channel,
                )
            if snapshot is not None:
                result.append((session_id, channel, snapshot.state))
        return result

    def regeneration_input(self, *, turn_id, questions_only=False, **identity):
        with self._lease(create=False, **identity) as handle:
            if handle is None:
                return None
            return handle.store.regeneration_input(
                turn_id=turn_id,
                questions_only=questions_only,
                **identity,
            )

    def find_message_position(
        self,
        **kwargs: Any,
    ) -> tuple[str, int] | None:
        session_id = str(kwargs["session_id"])
        route_user = kwargs.pop("user_id", None)
        route_channel = kwargs.pop("channel", None)
        identity = self._identity_for_session(
            session_id,
            user_id=route_user,
            channel=route_channel,
        )
        if identity is None:
            return None
        with self._lease(
            session_id=session_id,
            user_id=identity[0],
            channel=identity[1],
            create=False,
        ) as handle:
            if handle is None:
                return None
            return handle.store.find_message_position(**kwargs)

    def delete_session(
        self,
        session_id: str,
        user_id: str | None = None,
        channel: str | None = None,
    ) -> bool:
        """Delete one session after staging its database for rollback."""
        with self._condition:
            identity = self._resolve_catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
        if identity is None:
            return False
        deletion = self.stage_session_deletion(
            str(identity["session_id"]),
            str(identity["user_id"]),
            str(identity["channel"]),
        )
        if deletion is None:
            return False
        try:
            with self._condition, self._conn:
                self._conn.execute(
                    "DELETE FROM transcript_files WHERE storage_id = ?",
                    (deletion.storage_id,),
                )
            for _original, staged in reversed(deletion.files):
                staged.unlink(missing_ok=True)
        except BaseException:
            self.restore_staged_session_deletion(deletion)
            with self._condition, self._conn:
                self._conn.execute(
                    "INSERT OR IGNORE INTO transcript_files("
                    "storage_id, session_id, user_id, channel) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        deletion.storage_id,
                        str(identity["session_id"]),
                        str(identity["user_id"]),
                        str(identity["channel"]),
                    ),
                )
            raise
        with self._condition:
            self._staged_deletions.discard(deletion.storage_id)
            self._condition.notify_all()
        return True

    def stage_session_deletion(
        self,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> _StagedSessionDeletion | None:
        """Move one transcript aside without committing its deletion."""
        with self._condition:
            key = session_storage_identity(session_id, user_id, channel)
            self._wait_for_migration_reset(key)
            row = self._resolve_catalog_row(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            if row is None:
                return None
            storage_id = str(row["storage_id"])
            handle = self._handles.get(storage_id)
            while handle is not None and handle.active > 0:
                self._condition.wait()
                self._wait_for_migration_reset(key)
                handle = self._handles.get(storage_id)
            if handle is not None:
                self._handles.pop(storage_id, None)
                handle.close()
            originals = (
                self._store_path(storage_id),
                self._store_path(storage_id).with_name(
                    f"{storage_id}.db-wal",
                ),
                self._store_path(storage_id).with_name(
                    f"{storage_id}.db-shm",
                ),
            )
            files = tuple(
                (path, self._staged_path(path))
                for path in originals
                if path.exists()
            )
            moved: list[tuple[Path, Path]] = []
            try:
                for original, staged in files:
                    if staged.exists():
                        raise FileExistsError(staged)
                    original.replace(staged)
                    moved.append((original, staged))
            except BaseException:
                for original, staged in reversed(moved):
                    staged.replace(original)
                raise
            self._staged_deletions.add(storage_id)
            self._condition.notify_all()
            return _StagedSessionDeletion(storage_id, files)

    def restore_staged_session_deletion(
        self,
        deletion: _StagedSessionDeletion,
    ) -> None:
        """Restore a transcript because chat index deletion did not commit."""
        with self._condition:
            for original, staged in deletion.files:
                if not staged.exists():
                    continue
                if original.exists():
                    raise ValueError("conflicting transcript rollback")
                staged.replace(original)
            self._staged_deletions.discard(deletion.storage_id)
            self._condition.notify_all()

    def commit_staged_session_deletion(
        self,
        deletion: _StagedSessionDeletion,
    ) -> bool:
        """Commit a staged transcript deletion after chats.json changes."""
        with self._condition:
            with self._conn:
                self._conn.execute(
                    "DELETE FROM transcript_files WHERE storage_id = ?",
                    (deletion.storage_id,),
                )
            self._staged_deletions.discard(deletion.storage_id)
            self._condition.notify_all()
        cleanup_complete = True
        for _original, staged in deletion.files:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                cleanup_complete = False
                logger.warning(
                    "Staged transcript cleanup will retry after restart: %s",
                    staged,
                    exc_info=True,
                )
        return cleanup_complete

    def begin_deletion_operation(
        self,
        chat_ids: list[str],
        targets: list[dict[str, str]],
    ) -> str:
        """Persist one deletion owner before any visible side effect."""
        operation_id = str(uuid4())
        with self._condition, self._conn:
            targets = [dict(target) for target in targets]
            for target in targets:
                row = self._resolve_catalog_row(
                    session_id=target["session_id"],
                    user_id=target["user_id"],
                    channel=target["channel"],
                )
                target["storage_id"] = (
                    str(row["storage_id"]) if row is not None else None
                )
            self._conn.execute(
                "INSERT INTO deletion_operations("
                "operation_id, chat_ids_json, targets_json, phase) "
                "VALUES (?, ?, ?, 'prepared')",
                (
                    operation_id,
                    json.dumps(chat_ids),
                    json.dumps(targets),
                ),
            )
        return operation_id

    def has_pending_session_deletion(
        self,
        session_id: str,
        user_id: str,
        channel: str,
    ) -> bool:
        """Keep new writers out while identity-based cleanup is pending."""
        identity = session_storage_identity(session_id, user_id, channel)
        return any(
            session_storage_identity(
                target["session_id"],
                target["user_id"],
                target["channel"],
            )
            == identity
            for operation in self.pending_deletion_operations()
            for target in operation["targets"]
        )

    def cleanup_deletion_target(self, target: dict[str, Any]) -> None:
        """Retry only the database owned by the original deletion."""
        with self._condition:
            row = self._resolve_catalog_row(
                session_id=target["session_id"],
                user_id=target["user_id"],
                channel=target["channel"],
            )
            storage_id = target["storage_id"]
            if row is not None and str(row["storage_id"]) != storage_id:
                raise ValueError("deletion target has a new storage owner")
            if row is not None:
                self.delete_session(
                    target["session_id"],
                    target["user_id"],
                    target["channel"],
                )
            if storage_id is not None:
                path = self._store_path(storage_id)
                for suffix in ("", "-wal", "-shm"):
                    staged = self._staged_path(
                        path.with_name(path.name + suffix),
                    )
                    staged.unlink(missing_ok=True)

    def mark_deletion_mapping_deleted(self, operation_id: str) -> None:
        """Record the logical commit after the chat mapping is removed."""
        with self._condition, self._conn:
            self._conn.execute(
                "UPDATE deletion_operations SET phase = 'cleanup_pending' "
                "WHERE operation_id = ?",
                (operation_id,),
            )

    def record_deletion_cleanup_failure(
        self,
        operation_id: str,
        error: str,
    ) -> None:
        """Retain a bounded diagnostic for a retryable cleanup failure."""
        with self._condition, self._conn:
            self._conn.execute(
                "UPDATE deletion_operations SET phase = 'cleanup_pending', "
                "last_error = ?, attempt_count = attempt_count + 1 "
                "WHERE operation_id = ?",
                (error[:500], operation_id),
            )

    def finish_deletion_operation(self, operation_id: str) -> None:
        """Remove a deletion owner after every cleanup step completes."""
        with self._condition, self._conn:
            self._conn.execute(
                "DELETE FROM deletion_operations WHERE operation_id = ?",
                (operation_id,),
            )

    def pending_deletion_operations(self) -> list[dict[str, Any]]:
        """Return durable deletion work without mutating workspace state."""
        with self._condition:
            rows = self._conn.execute(
                "SELECT operation_id, chat_ids_json, targets_json, phase, "
                "last_error, attempt_count FROM deletion_operations "
                "ORDER BY rowid",
            ).fetchall()
        return [
            {
                "operation_id": str(row["operation_id"]),
                "chat_ids": json.loads(row["chat_ids_json"]),
                "targets": json.loads(row["targets_json"]),
                "phase": str(row["phase"]),
                "last_error": row["last_error"],
                "attempt_count": int(row["attempt_count"]),
            }
            for row in rows
        ]

    def has_pending_deletion(self, chat_id: str) -> bool:
        """Return whether a logically deleted chat still has an owner."""
        return any(
            chat_id in operation["chat_ids"]
            for operation in self.pending_deletion_operations()
        )

    def begin_pending_fork(self, chat: ChatSpec, provider: str) -> None:
        """Persist a native fork owner before calling the provider."""
        with self._condition, self._conn:
            self._conn.execute(
                "INSERT INTO pending_forks("
                "child_chat_id, chat_json, provider, phase) "
                "VALUES (?, ?, ?, 'local_ready')",
                (
                    chat.id,
                    chat.model_dump_json(),
                    provider,
                ),
            )

    def mark_pending_fork_calling(self, child_chat_id: str) -> None:
        """Record the provider ambiguity boundary before invocation."""
        with self._condition, self._conn:
            self._conn.execute(
                "UPDATE pending_forks SET phase = 'provider_calling' "
                "WHERE child_chat_id = ?",
                (child_chat_id,),
            )

    def mark_pending_fork_bound(
        self,
        child_chat_id: str,
        external_id: str,
        binding: dict[str, Any] | None = None,
    ) -> None:
        """Persist the external identity before chat registration.

        A fork whose account and project were confirmed keeps its whole
        ``binding``, as JSON in place of the identity alone.
        """
        saved = json.dumps(binding) if binding else external_id
        with self._condition, self._conn:
            self._conn.execute(
                "UPDATE pending_forks SET phase = 'provider_bound', "
                "external_id = ? WHERE child_chat_id = ?",
                (saved, child_chat_id),
            )

    def finish_pending_fork(self, child_chat_id: str) -> None:
        """Remove a native fork owner after registration or safe rollback."""
        with self._condition, self._conn:
            self._conn.execute(
                "DELETE FROM pending_forks WHERE child_chat_id = ?",
                (child_chat_id,),
            )

    def pending_forks(self) -> list[dict[str, Any]]:
        """Return pending native forks without changing their phase."""
        with self._condition:
            rows = self._conn.execute(
                "SELECT child_chat_id, chat_json, provider, phase, "
                "external_id FROM pending_forks ORDER BY rowid",
            ).fetchall()
        forks = []
        for row in rows:
            # A whole binding is a JSON object that names its thread. Any
            # other value is the thread identity, as stored.
            external_id, binding = row["external_id"], None
            if external_id and external_id.startswith("{"):
                try:
                    saved = json.loads(external_id)
                except ValueError:
                    saved = {}
                thread = saved.get("external_session_id")
                if thread and isinstance(thread, str):
                    external_id, binding = thread, saved
            forks.append(
                {
                    "child_chat_id": str(row["child_chat_id"]),
                    "chat": json.loads(row["chat_json"]),
                    "provider": str(row["provider"]),
                    "phase": str(row["phase"]),
                    "external_id": external_id,
                    "binding": binding,
                },
            )
        return forks

    def pending_fork_for(
        self,
        parent_chat_id: str,
        turn_id: str,
    ) -> dict[str, Any] | None:
        """Find an unfinished fork for one parent turn."""
        return next(
            (
                pending
                for pending in self.pending_forks()
                if pending["chat"].get("parent_chat_id") == parent_chat_id
                and pending["chat"].get("fork_turn_id") == turn_id
            ),
            None,
        )

    def close(self) -> None:
        """Close all per-session stores and the catalog."""
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._condition.notify_all()
            while any(handle.active > 0 for handle in self._handles.values()):
                self._condition.wait()
            handles = list(self._handles.values())
            self._handles.clear()
        for handle in handles:
            handle.close()
        with self._lock:
            self._conn.close()


__all__ = ["TranscriptCatalog", "resolve_session_database_path"]
