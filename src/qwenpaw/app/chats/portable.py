# -*- coding: utf-8 -*-
"""Portable SQLite session layout shared by export and restore."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ...utils.sqlite_uri import sqlite_uri
from ...utils.portable_paths import validate_portable_paths
from ..._session_request import session_storage_identity


def session_manifest(
    workspace: Path,
    *,
    require_bindings: bool = False,
) -> tuple:
    """Capture directory metadata so concurrent changes fail the backup."""
    staged = tuple((workspace / "transcripts").glob(".deleting-*.db"))
    if staged:
        raise RuntimeError("conversation deletion cleanup is pending")
    paths = frozenset((workspace / "transcripts").glob("*.db"))
    catalog = workspace / "transcript_catalog.db"
    rows: tuple[tuple[str, str, str, str], ...] = ()
    if catalog.exists():
        connection = sqlite3.connect(
            sqlite_uri(catalog.resolve(), "ro"),
            uri=True,
        )
        try:
            has_deletion_operations = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                "AND name = 'deletion_operations'",
            ).fetchone()
            if has_deletion_operations is not None:
                pending = connection.execute(
                    "SELECT operation_id FROM deletion_operations LIMIT 1",
                ).fetchone()
                if pending is not None:
                    raise RuntimeError(
                        "conversation deletion cleanup is pending",
                    )
            rows = tuple(
                connection.execute(
                    "SELECT storage_id, session_id, user_id, channel "
                    "FROM transcript_files ORDER BY storage_id",
                ),
            )
            validate_portable_paths(f"transcripts/{row[0]}.db" for row in rows)
        finally:
            connection.close()
        if any(
            workspace / "transcripts" / (row[0] + ".db") not in paths
            for row in rows
        ):
            raise RuntimeError("conversation catalog references missing DB")
        owned_storage_ids = {row[0] for row in rows}
        if any(path.stem not in owned_storage_ids for path in paths):
            raise RuntimeError("unowned transcript database")
    chats = workspace / "chats.json"
    chat_bytes = chats.read_bytes() if chats.exists() else None
    chat_identities = set()
    if chat_bytes is not None:
        by_identity = {
            session_storage_identity(*row[1:]): row[0] for row in rows
        }
        if len(by_identity) != len(rows):
            raise RuntimeError("duplicate normalized session identity")
        for chat in json.loads(chat_bytes).get("chats", []):
            identity = session_storage_identity(
                chat.get("session_id", ""),
                chat.get("user_id", ""),
                chat.get("channel", "console"),
            )
            storage_id = by_identity.get(identity)
            if require_bindings and storage_id is None:
                raise RuntimeError("export is missing a durable chat binding")
            if storage_id is not None and chat.get("storage_id") != storage_id:
                raise RuntimeError("chat directory and catalog disagree")
            chat_identities.add((*identity, chat.get("storage_id")))
        validate_portable_paths(
            f"transcripts/{storage_id}.db"
            for storage_id in (
                {row[3] for row in chat_identities if row[3]}
                | {row[0] for row in rows}
            )
        )
    return (
        paths,
        catalog.exists(),
        rows,
        chat_bytes,
        frozenset(chat_identities),
    )


def validate_session_snapshots(
    workspace: Path,
    snapshots: dict[str, str],
    manifest: tuple,
) -> None:
    """Verify staged conversation identities against the captured manifest."""
    databases = sorted(manifest[0])
    catalog = workspace / "transcript_catalog.db"
    if manifest[1]:
        databases.append(catalog)
    for database in databases:
        snapshot = snapshots.get(str(database))
        if snapshot is None:
            raise RuntimeError("conversation database snapshot missing")
        connection = sqlite3.connect(snapshot)
        try:
            if database == catalog:
                rows = tuple(
                    connection.execute(
                        "SELECT storage_id, session_id, user_id, channel "
                        "FROM transcript_files ORDER BY storage_id",
                    ),
                )
                if rows != manifest[2]:
                    raise RuntimeError("conversation catalog changed")
            else:
                expected = next(
                    (row for row in manifest[2] if row[0] == database.stem),
                    None,
                )
                if expected is not None:
                    actual = connection.execute(
                        "SELECT storage_id, session_id, user_id, channel "
                        "FROM transcript_sessions",
                    ).fetchall()
                    if actual != [expected]:
                        raise RuntimeError("conversation DB identity mismatch")
        finally:
            connection.close()
