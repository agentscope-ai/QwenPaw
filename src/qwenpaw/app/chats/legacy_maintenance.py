# -*- coding: utf-8 -*-
"""Explicit offline migration and reclamation of selected conversations."""

# Session and cleanup internals are shared by these package entry points.
# pylint: disable=protected-access

import argparse
import asyncio
import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock

from ...utils.io_utils import run_sync_io
from ...utils.sqlite_uri import sqlite_uri
from .legacy_cleanup import cleanup_database
from .legacy_status import migration_status, validate_source_binding
from .models import ChatSpec, ChatsFile, session_storage_identity
from .session import DatabaseSession
from .transcript_catalog import TranscriptCatalog, _find_session_row


@dataclass(frozen=True)
class _Conversation:
    """A recorded identity, with or without a Console chat registration."""

    id: str | None
    storage_id: str
    session_id: str
    user_id: str
    channel: str


def _conversations(workspace):
    """Include catalog-only entries such as channel-less ACP sessions."""
    path = workspace / "chats.json"
    chats = (
        ChatsFile.model_validate_json(path.read_text(encoding="utf-8")).chats
        if path.exists()
        else []
    )
    targets = [
        _Conversation(
            chat.id,
            chat.storage_id,
            chat.session_id,
            chat.user_id,
            chat.channel,
        )
        for chat in chats
    ]
    known_storage = {target.storage_id for target in targets}
    known_identity = {
        session_storage_identity(t.session_id, t.user_id, t.channel)
        for t in targets
    }
    path = workspace / "transcript_catalog.db"
    if path.exists():
        with closing(
            sqlite3.connect(sqlite_uri(path, "ro"), uri=True),
        ) as conn:
            for storage, sid, uid, channel in conn.execute(
                "SELECT storage_id, session_id, user_id, channel "
                "FROM transcript_files ORDER BY storage_id",
            ):
                if (
                    storage in known_storage
                    or session_storage_identity(
                        sid,
                        uid,
                        channel,
                    )
                    in known_identity
                ):
                    # Registered identities are checked against the catalog
                    # during processing; conflicting rows are not guessed.
                    continue
                spec = ChatSpec(
                    id=storage,
                    storage_id=storage,
                    session_id=sid,
                    user_id=uid,
                    channel=channel,
                )
                targets.append(
                    _Conversation(
                        None,
                        spec.storage_id,
                        sid,
                        uid,
                        channel,
                    ),
                )
    return targets


def _database_path(workspace, chat):
    """Resolve catalog identity without creating or recovering any files."""
    catalog = workspace / "transcript_catalog.db"
    if catalog.exists():
        with closing(
            sqlite3.connect(
                sqlite_uri(catalog, "ro"),
                uri=True,
            ),
        ) as connection:
            connection.row_factory = sqlite3.Row
            owner = connection.execute(
                "SELECT session_id, user_id, channel FROM transcript_files "
                "WHERE storage_id = ?",
                (chat.storage_id,),
            ).fetchone()
            if owner is not None and session_storage_identity(
                *owner,
            ) != session_storage_identity(
                chat.session_id,
                chat.user_id,
                chat.channel,
            ):
                raise ValueError("chat catalog identity mismatch")
            row = _find_session_row(
                connection,
                chat.session_id,
                chat.user_id,
                chat.channel,
            )
            if row:
                if row["storage_id"] != chat.storage_id:
                    raise ValueError("chat catalog identity mismatch")
                return (
                    workspace
                    / "transcripts"
                    / (str(row["storage_id"]) + ".db"),
                    True,
                )
    return workspace / "transcripts" / (chat.storage_id + ".db"), False


def _size(path):
    return sum(
        candidate.stat().st_size
        for candidate in (path, path.with_name(path.name + "-wal"))
        if candidate.exists()
    )


async def maintain_workspace(
    workspace: Path,
    *,
    chat_id: str | None = None,
    storage_id: str | None = None,
    all_chats: bool = False,
    apply: bool = False,
) -> list[dict]:
    """Process selected chats serially; callers must stop all service writers."""
    workspace = Path(workspace).expanduser().resolve(strict=True)
    if sum((chat_id is not None, storage_id is not None, all_chats)) != 1:
        raise ValueError("select chat_id, storage_id or all_chats")
    selected = [
        chat
        for chat in _conversations(workspace)
        if all_chats
        or (chat_id is not None and chat.id == chat_id)
        or (storage_id is not None and chat.storage_id == storage_id)
    ]
    if not selected:
        raise ValueError("no matching conversations")
    config_path = workspace / "agent.json"
    config = (
        json.loads(config_path.read_text(encoding="utf-8"))
        if config_path.exists()
        else {}
    )
    history_filename = (
        config.get("running", {})
        .get("light_context_config", {})
        .get("scroll_config", {})
        .get("db_filename", "history.db")
    )
    lock = FileLock(workspace / ".legacy-maintenance.lock", timeout=0)
    catalog = None
    results = []
    if apply:
        lock.acquire()
    try:
        if apply:
            catalog = TranscriptCatalog(
                workspace,
                recover_on_open=False,
                recover_orphaned_turns=False,
            )
        # Snapshot reading does not use the catalog, including in preview.
        session = DatabaseSession(
            catalog=catalog,
            legacy_save_dir=str(workspace / "sessions"),
            history_db_filename=history_filename,
        )
        for chat in selected:
            results.append(
                await _maintain_chat(
                    workspace,
                    chat,
                    session,
                    apply=apply,
                ),
            )

    finally:
        if catalog is not None:
            catalog.close()
        if apply:
            lock.release()
    return results


async def _maintain_chat(workspace, chat, session, *, apply):
    """Isolate one conversation's failure from the rest of the batch."""
    started = time.monotonic()
    result = {
        "chat_id": chat.id,
        "storage_id": chat.storage_id,
        "channel": chat.channel,
        "result": "preview",
    }
    path = None
    before = 0
    try:
        identity = {
            "session_id": chat.session_id,
            "user_id": chat.user_id,
            "channel": chat.channel,
        }
        path, registered = _database_path(workspace, chat)
        before = _size(path)
        status = migration_status(path, **identity)
        if status == "missing" and registered:
            status = "incomplete"
        result["before_state"] = status
        if status == "completed":
            result["action"] = "cleanup"
            result.update(
                await run_sync_io(
                    cleanup_database,
                    path,
                    apply=apply,
                ),
            )
        else:
            result["action"] = await _migrate_chat(
                session,
                status,
                identity,
                path=path,
                apply=apply,
            )
        if apply:
            result["result"] = "ok"
    except Exception as exc:
        result["result"] = "error"
        result["error"] = f"{type(exc).__name__}: {exc}"
    if path is not None:
        result["bytes_before"] = before
        result["bytes_after"] = _size(path)
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return result


async def _migrate_chat(session, status, identity, *, path, apply):
    """Preflight sources without starting external backend processes."""
    if status == "native":
        return "skip"
    snapshot = (
        await session.get_legacy_snapshot(**identity)
        if apply
        else await session._load_legacy_snapshot(**identity)
    )
    if snapshot is None:
        if status == "incomplete":
            raise ValueError("legacy migration source missing")
        return "skip"
    binding = await run_sync_io(session._legacy_provider_binding, **identity)
    if status == "incomplete" and path.is_file():
        await run_sync_io(validate_source_binding, path, binding)
    if binding and binding.get("provider") == "codex":
        raise ValueError(
            "Codex migration needs the online backend "
            "runtime; access this chat in the app",
        )
    if apply:
        await session.ensure_legacy_migrated(**identity)
        if not await run_sync_io(session._migration_complete, **identity):
            raise ValueError("migration did not complete")
    return "reset-and-migrate" if status == "incomplete" else "migrate"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, nargs="?")
    parser.add_argument("--workspace", type=Path)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--chat-id")
    selection.add_argument("--storage-id")
    selection.add_argument("--all", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if (args.database is None) == (args.workspace is None):
        parser.error("select a database path or --workspace")
    selected = (
        args.chat_id is not None or args.storage_id is not None or args.all
    )
    if selected != (args.workspace is not None):
        parser.error("--workspace requires --chat-id, --storage-id or --all")
    if args.apply and not args.offline:
        parser.error("--apply requires --offline; stop workspace writers")
    result: dict | list[dict]
    try:
        if args.database is not None:
            result = cleanup_database(args.database, apply=args.apply)
        else:
            result = asyncio.run(
                maintain_workspace(
                    args.workspace,
                    chat_id=args.chat_id,
                    storage_id=args.storage_id,
                    all_chats=args.all,
                    apply=args.apply,
                ),
            )
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"Maintenance failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if isinstance(result, list) and any(
        chat["result"] == "error" for chat in result
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
