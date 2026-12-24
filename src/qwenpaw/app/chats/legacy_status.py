# -*- coding: utf-8 -*-
"""Read migration facts without opening a writable transcript store."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from ...utils.sqlite_uri import sqlite_uri
from .models import session_storage_identity


def migration_status(
    path: Path,
    *,
    session_id: str,
    user_id: str,
    channel: str,
) -> str:
    """Classify a database and reject disposable imports with real state."""
    if not path.exists():
        return "missing"
    with closing(sqlite3.connect(sqlite_uri(path, "ro"), uri=True)) as conn:
        rows = conn.execute(
            "SELECT session_id, user_id, channel, storage_id "
            "FROM transcript_sessions",
        ).fetchall()
        identity = session_storage_identity(session_id, user_id, channel)
        if any(
            session_storage_identity(*row[:3]) != identity
            or row[3] != path.stem
            for row in rows
        ):
            raise ValueError("legacy migration database identity mismatch")
        keys = {
            row[0]
            for row in conn.execute(
                "SELECT idempotency_key FROM event_log "
                "WHERE idempotency_key IN (?, ?)",
                (
                    f"migration:started:{session_id}",
                    f"migration:completed:{session_id}",
                ),
            )
        }
        if f"migration:completed:{session_id}" in keys:
            return "completed"
        if f"migration:started:{session_id}" not in keys:
            populated = conn.execute(
                "SELECT 1 FROM session_runtime UNION ALL "
                "SELECT 1 FROM transcript_turns LIMIT 1",
            ).fetchone()
            return "native" if populated else "unmigrated"
        if (
            conn.execute(
                "SELECT 1 FROM context_revisions WHERE kind NOT IN "
                "('migration_approximate', 'migration_anchor') LIMIT 1",
            ).fetchone()
            or conn.execute(
                "SELECT 1 FROM transcript_turns "
                "WHERE turn_id NOT LIKE 'legacy:%' LIMIT 1",
            ).fetchone()
        ):
            raise ValueError("incomplete migration contains real turn data")
        return "incomplete"


def validate_source_binding(path: Path, binding: dict | None) -> None:
    """Require a surviving source for any imported external identity."""
    with closing(sqlite3.connect(sqlite_uri(path, "ro"), uri=True)) as conn:
        row = conn.execute(
            "SELECT payload_json FROM event_log "
            "WHERE event_type = 'provider.session_bound' "
            "ORDER BY seq DESC LIMIT 1",
        ).fetchone()
        if row and json.loads(row[0]) != binding:
            raise ValueError(
                "legacy provider binding source is missing or changed",
            )
