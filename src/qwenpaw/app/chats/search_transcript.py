# -*- coding: utf-8 -*-
"""Bounded read-only projection of authoritative transcript databases."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from ...utils.sqlite_uri import sqlite_uri
from .models import session_storage_identity


def _connect(path, budget):
    connection = sqlite3.connect(
        sqlite_uri(path.resolve(), "ro"),
        uri=True,
        timeout=0.2,
    )
    connection.row_factory = sqlite3.Row
    connection.set_progress_handler(lambda: int(budget.exhausted()), 1000)
    connection.execute("PRAGMA query_only=ON")
    return connection


def _session_path(connection, workspace, chat):
    _, user_id, channel = session_storage_identity(
        chat.session_id,
        chat.user_id,
        chat.channel,
    )
    rows = connection.execute(
        "SELECT storage_id FROM transcript_files WHERE session_id = ? "
        "AND channel = ? AND (user_id = ? OR "
        "(user_id = '' AND session_id = ?)) LIMIT 2",
        (chat.session_id, channel, user_id, user_id),
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("conflicting transcript identities")
    root = (workspace / "transcripts").resolve()
    path = (root / f"{rows[0]['storage_id']}.db").resolve()
    if not path.is_relative_to(root):
        raise ValueError("invalid transcript storage path")
    return path


def _read_messages(connection, chat, budget, max_message_bytes):
    """Keep the same visibility and identity rules as transcript paging."""
    _, user_id, channel = session_storage_identity(
        chat.session_id,
        chat.user_id,
        chat.channel,
    )
    identity = connection.execute(
        "SELECT user_id, channel FROM transcript_sessions WHERE session_id = ?",
        (chat.session_id,),
    ).fetchone()
    if identity is None:
        return None, False
    stored_identity = session_storage_identity(
        chat.session_id,
        identity["user_id"],
        identity["channel"],
    )
    if stored_identity != (chat.session_id, user_id, channel):
        raise ValueError("transcript identity mismatch")
    messages = []
    partial = False
    sizes = (
        "length(CAST(m.envelope_json AS BLOB)) + coalesce((SELECT "
        "sum(length(CAST(b.payload_json AS BLOB))) FROM transcript_blocks b "
        "WHERE b.session_id = m.session_id AND b.message_id = m.message_id), 0)"
    )
    rows = connection.execute(
        f"SELECT m.message_id, CASE WHEN ({sizes}) <= ? "
        f"THEN m.envelope_json END AS envelope_json, ({sizes}) AS size "
        "FROM transcript_turns t JOIN transcript_messages m ON "
        "m.session_id = t.session_id AND m.turn_id = t.turn_id "
        "WHERE t.session_id = ? AND m.role IN ('user', 'assistant') "
        "AND m.superseded_at IS NULL "
        "AND (t.status != 'running' OR m.role = 'user') "
        "AND NOT EXISTS (SELECT 1 FROM transcript_turns replacement "
        "JOIN event_log terminal ON terminal.turn_id = replacement.turn_id "
        "WHERE replacement.session_id = t.session_id "
        "AND replacement.replaces_turn_id = t.turn_id "
        "AND terminal.event_type = 'turn.completed') "
        "ORDER BY t.turn_seq DESC, m.ordinal DESC",
        (max_message_bytes, chat.session_id),
    )
    for row in rows:
        if budget.exhausted():
            partial = True
            break
        if row["size"] > max_message_bytes:
            partial = True
            continue
        budget.remaining -= row["size"]
        if budget.remaining < 0:
            partial = True
            break
        content = [
            json.loads(block[0])
            for block in connection.execute(
                "SELECT payload_json FROM transcript_blocks "
                "WHERE session_id = ? AND message_id = ? ORDER BY ordinal",
                (chat.session_id, row["message_id"]),
            )
        ]
        messages.append(
            json.loads(row["envelope_json"]) | {"content": content},
        )
    return list(reversed(messages)), partial


def read_transcript_messages(workspace, chats, budget, max_message_bytes):
    """Return authoritative sessions, without opening or creating writers."""
    workspace = Path(workspace)
    catalog = workspace / "transcript_catalog.db"
    if not catalog.is_file():
        return {}, False
    result = {}
    partial = False
    try:
        with closing(_connect(catalog, budget)) as catalog_connection:
            for chat in chats:
                if budget.exhausted():
                    partial = True
                    break
                try:
                    path = _session_path(catalog_connection, workspace, chat)
                    if path is None:
                        continue
                    # A catalog-owned session must not fall back to stale
                    # snapshots after an edited or deleted transcript.
                    result[chat.id] = []
                    with closing(_connect(path, budget)) as connection:
                        connection.execute("BEGIN")
                        messages, incomplete = _read_messages(
                            connection,
                            chat,
                            budget,
                            max_message_bytes,
                        )
                    partial |= incomplete
                    if messages is not None:
                        result[chat.id] = messages
                except (OSError, sqlite3.Error, ValueError, TypeError):
                    result.setdefault(chat.id, [])
                    partial = True
    except (OSError, sqlite3.Error):
        partial = True
    return result, partial
