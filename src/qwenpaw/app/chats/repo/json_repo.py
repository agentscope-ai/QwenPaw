# -*- coding: utf-8 -*-
"""JSON-based chat repository."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from .base import BaseChatRepository
from ..models import ChatsFile, session_storage_identity
from ..transcript_schema import is_pristine_database, validate_database
from ...channels.schema import DEFAULT_CHANNEL
from ....utils.io_utils import (
    get_sync_path_lock,
    read_json,
    run_sync_io,
    write_json_atomic,
)
from ....utils.sqlite_uri import sqlite_uri

logger = logging.getLogger(__name__)

DELETING_PREFIX = ".deleting-"


def staged_storage_ids(directory: Path) -> set[str]:
    """Identify pending transcript deletions without opening their files."""
    # A failed directory scan must not look like an empty deletion set.
    try:
        return {
            path.stem.removeprefix(DELETING_PREFIX)
            for path in directory.iterdir()
            if path.name.startswith(DELETING_PREFIX) and path.suffix == ".db"
        }
    except FileNotFoundError:
        return set()


class JsonChatRepository(BaseChatRepository):
    """chats.json repository (single-file storage).

    Stores chat_id (UUID) -> session_id mappings in a JSON file.
    Similar to JsonJobRepository pattern from crons.

    Notes:
    - Single-machine, no cross-process lock.
    - Atomic write: write tmp then replace.
    """

    def __init__(self, path: Path | str):
        """Initialize JSON chat repository.

        Args:
            path: Path to chats.json file
        """
        if isinstance(path, str):
            path = Path(path)
        self._path = path.expanduser()

    @property
    def path(self) -> Path:
        """Get the repository file path."""
        return self._path

    def _load_sync(self, *, verify_bindings: bool = False) -> ChatsFile:
        """Load and validate chat specs as one worker-thread operation."""
        # Independent readers can also repair and publish the index.
        with get_sync_path_lock(self._path):
            return self._load_locked(verify_bindings)

    def _load_locked(self, verify_bindings: bool) -> ChatsFile:
        if not self._path.exists():
            return ChatsFile(version=1, chats=[])
        raw = read_json(self._path)
        changed = False
        chats = raw.get("chats") if isinstance(raw, dict) else None
        recovered = False
        if isinstance(chats, list):
            candidates = [
                chat
                for chat in chats
                if isinstance(chat, dict)
                and (
                    verify_bindings
                    or not chat.get("storage_id")
                    or "channel" not in chat
                )
            ]
            if candidates:
                recovered = self._recover_catalog_bindings(candidates)
            changed = recovered
            for chat in chats:
                if isinstance(chat, dict) and not chat.get("storage_id"):
                    chat.pop("storage_id", None)
                    changed = True
        result = ChatsFile.model_validate(raw)
        identities = {}
        for chat in result.chats:
            identity = session_storage_identity(
                chat.session_id,
                chat.user_id,
                chat.channel,
            )
            previous = identities.setdefault(chat.storage_id, identity)
            if previous != identity:
                raise ValueError("duplicate chat storage_id")
        if changed:
            if recovered:
                backup = self._path.with_name(
                    self._path.name + "." + uuid.uuid4().hex + ".recovery.bak",
                )
                shutil.copy2(self._path, backup)
                logger.warning("Recovered chat identities; backup: %s", backup)
            self._save_sync(result)
        return result

    def _recover_catalog_bindings(self, chats: list) -> bool:
        """Restore lost bindings using verified, read-only database facts."""
        catalog = self._path.parent / "transcript_catalog.db"
        if not catalog.is_file():
            return False
        with closing(
            sqlite3.connect(
                sqlite_uri(catalog.resolve(), "ro"),
                uri=True,
            ),
        ) as connection:
            bindings = {
                session_storage_identity(row[0], row[1], row[2]): row[3]
                for row in connection.execute(
                    "SELECT session_id, user_id, channel, storage_id "
                    "FROM transcript_files",
                )
            }
        directory = self._path.parent / "transcripts"
        staged = None
        changed = False
        for chat in chats:
            if not isinstance(chat, dict):
                continue
            identity = session_storage_identity(
                chat.get("session_id", ""),
                chat.get("user_id", ""),
                chat.get("channel", ""),
            )
            explicit = chat.get("storage_id")
            owner = explicit or chat.get("id")
            inferred = "channel" not in chat
            if inferred:
                default = (*identity[:2], DEFAULT_CHANNEL)
                acp = bindings.get(identity)
                console = bindings.get(default)
                if acp and console and owner not in (acp, console):
                    raise ValueError("ambiguous chat storage identity")
                if not acp or (owner != acp and (console or explicit)):
                    identity = default
            storage_id = bindings.get(identity)
            if not storage_id or (not inferred and explicit == storage_id):
                continue
            if inferred:
                chat["channel"] = identity[2]
                changed = True
            if staged is None:
                staged = staged_storage_ids(directory)
            if owner != storage_id and (
                owner in staged
                or (explicit and (directory / (explicit + ".db")).exists())
            ):
                raise ValueError(
                    "conflicting chat databases; recovery refused",
                )
            path = directory / (storage_id + ".db")
            try:
                path.stat()
            except FileNotFoundError:
                if inferred and owner == storage_id:
                    continue
                # Only fill absent bindings for genuinely missing files.
                # A staged deletion still owns its original database.
                if not explicit and storage_id not in staged:
                    chat["storage_id"] = storage_id
                    changed = True
                    continue
            with closing(
                sqlite3.connect(
                    sqlite_uri(path.resolve(), "ro"),
                    uri=True,
                ),
            ) as connection:
                rows = connection.execute(
                    "SELECT session_id, user_id, channel, storage_id "
                    "FROM transcript_sessions",
                ).fetchall()
                if not rows and inferred and owner == storage_id:
                    validate_database(connection)
                    if is_pristine_database(connection):
                        continue
                if (
                    len(rows) != 1
                    or session_storage_identity(*rows[0][:3]) != identity
                    or rows[0][3] != storage_id
                ):
                    raise ValueError("chat database identity mismatch")
                fork = connection.execute(
                    "SELECT payload_json FROM event_log "
                    "WHERE event_type = 'session.forked' ORDER BY seq LIMIT 1",
                ).fetchone()
            if fork is not None:
                fact = json.loads(fork[0])
                fields = {
                    "parent_chat_id": fact["source_chat_id"],
                    "fork_turn_id": fact["turn_id"],
                    "fork_turn_seq": fact["turn_seq"],
                }
                for key, value in fields.items():
                    if chat.get(key) not in (None, value):
                        raise ValueError("conflicting chat fork metadata")
                    chat[key] = value
            chat["storage_id"] = storage_id
            changed = True
        return changed

    async def load(self) -> ChatsFile:
        """Load and validate chat specs without blocking the event loop.

        Returns:
            ChatsFile with all chat specs
        """
        return await run_sync_io(self._load_sync)

    def _save_sync(self, chats_file: ChatsFile) -> None:
        """Serialize and atomically save chat specs in one worker thread."""
        with get_sync_path_lock(self._path):
            write_json_atomic(
                self._path,
                chats_file.model_dump(mode="json"),
                sort_keys=True,
            )

    async def save(self, chats_file: ChatsFile) -> None:
        """Atomically save chat specs without blocking the event loop.

        Args:
            chats_file: ChatsFile to persist
        """
        await run_sync_io(self._save_sync, chats_file)


def migrate_legacy_weixin_chats_file(chats_path: Path | str) -> None:
    """Rewrite legacy ``weixin:`` session_id prefixes to ``wechat:``.

    Idempotent; backs up the original file before rewrite.
    """
    path = (
        Path(chats_path).expanduser()
        if isinstance(
            chats_path,
            str,
        )
        else chats_path
    )
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return

    chats = data.get("chats")
    if not isinstance(chats, list):
        return

    mutated = False
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        sid = chat.get("session_id")
        if isinstance(sid, str) and sid.startswith("weixin:"):
            chat["session_id"] = "wechat:" + sid[len("weixin:") :]
            mutated = True

    if not mutated:
        return

    try:
        backup_path = path.with_suffix(
            path.suffix + f".{uuid.uuid4().hex[:8]}.weixin-migrate.bak",
        )
        shutil.copy2(path, backup_path)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        # newline="\n" prevents Windows from translating LF -> CRLF and
        # polluting the file's line endings on rewrite.
        tmp_path.write_text(
            json.dumps(
                data,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
            newline="\n",
        )
        # os.replace is the documented atomic-overwrite primitive on all
        # supported platforms (POSIX rename + Windows ReplaceFile).
        os.replace(tmp_path, path)
        logger.warning(
            "Migrated legacy 'weixin' chat entries -> 'wechat' in %s "
            "(backup: %s)",
            path,
            backup_path,
        )
    except OSError as exc:
        logger.error(
            "Failed to migrate legacy 'weixin' chat entries in %s: %s",
            path,
            exc,
        )
