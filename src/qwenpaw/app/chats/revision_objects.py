# -*- coding: utf-8 -*-
"""Shared content-addressed JSON object primitives."""

import hashlib
import json
import sqlite3
from typing import Any


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _digest(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _write_object(
    connection: sqlite3.Connection,
    *,
    value: Any,
    codec: str = "json-v1",
) -> str:
    payload = _canonical(value)
    content_hash = _digest(f"{codec}\0{payload}")
    encoded = payload.encode("utf-8")
    connection.execute(
        "INSERT OR IGNORE INTO content_objects("
        "content_hash, codec, payload, byte_length) VALUES (?, ?, ?, ?)",
        (
            content_hash,
            codec,
            encoded,
            len(encoded),
        ),
    )
    return content_hash


def _read_object(
    connection: sqlite3.Connection,
    content_hash: str,
    *,
    verify_hash: bool = False,
) -> tuple[str, Any]:
    row = connection.execute(
        "SELECT codec, payload FROM content_objects WHERE content_hash = ?",
        (content_hash,),
    ).fetchone()
    if row is None:
        raise ValueError("revision object is missing")
    codec, payload = str(row[0]), bytes(row[1])
    if verify_hash:
        actual_hash = hashlib.sha256(
            codec.encode("utf-8") + b"\0" + payload,
        ).hexdigest()
        if actual_hash != content_hash:
            raise ValueError("revision object hash mismatch")
    return codec, json.loads(payload.decode("utf-8"))
