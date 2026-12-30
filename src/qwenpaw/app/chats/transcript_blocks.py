# -*- coding: utf-8 -*-
"""Shared message projection writes and envelope serialization."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from uuid import NAMESPACE_URL, uuid5

from ...schemas import Message


def replacement_ordinal(connection: sqlite3.Connection, turn_id: str) -> int:
    """Old replacements supersede a whole turn, starting at ordinal zero."""
    row = connection.execute(
        "SELECT json_extract(payload_json, '$.replaces_from_ordinal') "
        "FROM event_log WHERE idempotency_key = ?",
        (f"turn:{turn_id}:started",),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def supersede_messages(
    connection: sqlite3.Connection,
    session_id: str,
    replaced: str,
    replacement: str,
    finished_at: str,
) -> None:
    """Retire the same suffix on live commit and projection rebuild."""
    connection.execute(
        "UPDATE transcript_messages SET superseded_at = ? "
        "WHERE session_id = ? AND turn_id = ? AND ordinal >= ? "
        "AND superseded_at IS NULL",
        (
            finished_at,
            session_id,
            replaced,
            replacement_ordinal(connection, replacement),
        ),
    )


def message_envelope(message: Message) -> str:
    """Serialize message metadata without duplicating block bodies."""
    return json.dumps(
        message.model_dump(mode="json", exclude={"content"}),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def write_message_envelope(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    turn_id: str,
    message_id: str,
    ordinal: int,
    role: str,
    envelope_json: str,
    client_message_id: str | None,
    created_at: str,
    finished_at: str | None,
) -> None:
    """Materialize resolved message fields without appending any facts."""
    connection.execute(
        "INSERT INTO transcript_messages("
        "session_id, turn_id, message_id, ordinal, role, envelope_json, "
        "client_message_id, created_at, finished_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(session_id, message_id) DO UPDATE SET "
        "turn_id=excluded.turn_id, ordinal=excluded.ordinal, "
        "role=excluded.role, envelope_json=excluded.envelope_json, "
        "client_message_id=excluded.client_message_id, "
        "created_at=excluded.created_at, finished_at=excluded.finished_at "
        "WHERE transcript_messages.envelope_json "
        "IS NOT excluded.envelope_json "
        "OR transcript_messages.ordinal != excluded.ordinal "
        "OR transcript_messages.created_at IS NOT excluded.created_at "
        "OR transcript_messages.finished_at IS NOT excluded.finished_at "
        "OR transcript_messages.client_message_id "
        "IS NOT excluded.client_message_id",
        (
            session_id,
            turn_id,
            message_id,
            ordinal,
            role,
            envelope_json,
            client_message_id,
            created_at,
            finished_at,
        ),
    )


def block_identity(session_id: str, message_id: str, ordinal: int) -> str:
    """Use session-scoped identity, independent of database row numbers."""
    key = json.dumps([session_id, message_id, ordinal], ensure_ascii=False)
    return uuid5(NAMESPACE_URL, f"qwenpaw:content:{key}").hex


def write_message_blocks(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    message_id: str,
    content: list[dict],
) -> None:
    """Replace materialized content within the message write transaction."""
    for ordinal, block in enumerate(content):
        payload = json.dumps(
            block,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        encoded = payload.encode("utf-8")
        connection.execute(
            "INSERT INTO transcript_blocks VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, 1) "
            "ON CONFLICT(session_id, message_id, ordinal) DO UPDATE SET "
            "kind = excluded.kind, content_hash = excluded.content_hash, "
            "payload_json = excluded.payload_json, "
            "byte_length = excluded.byte_length, version = "
            "transcript_blocks.version + 1 "
            "WHERE transcript_blocks.content_hash != excluded.content_hash",
            (
                session_id,
                message_id,
                block_identity(session_id, message_id, ordinal),
                ordinal,
                str(block.get("type") or "unknown"),
                hashlib.sha256(encoded).hexdigest(),
                payload,
                len(encoded),
            ),
        )
    connection.execute(
        "DELETE FROM transcript_blocks WHERE session_id = ? "
        "AND message_id = ? AND ordinal >= ?",
        (session_id, message_id, len(content)),
    )
