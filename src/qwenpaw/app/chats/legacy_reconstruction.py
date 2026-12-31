# -*- coding: utf-8 -*-
"""Recover display messages from former Scroll history."""

from __future__ import annotations

import json
import sqlite3
from copy import deepcopy
from pathlib import Path
from typing import Any

from agentscope.message import Msg

from ...schemas import Message
from ...utils.sqlite_uri import sqlite_uri
from .utils import agentscope_msg_to_message


def _rows(path: Path, session_id: str) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    uri = sqlite_uri(path.resolve(), "ro")
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'conversation_history'",
        ).fetchone()
        if exists is None:
            return []
        return [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM conversation_history "
                "WHERE session_id = ? ORDER BY seq",
                (session_id,),
            )
        ]
    finally:
        connection.close()


def _message_rows(
    rows: list[dict[str, Any]],
    state: dict[str, Any],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    agent = state.get("agent") or {}
    context = (agent.get("state") or {}).get("context") or []
    exact = {
        item.get("id"): item for item in context if isinstance(item, dict)
    }
    assistant_name = next(
        (
            item.get("name")
            for item in context
            if isinstance(item, dict) and item.get("role") == "assistant"
        ),
        "assistant",
    )
    messages: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for row in rows:
        if row["kind"] not in {"context_msg", "model_turn"}:
            continue
        message_id = row["dedup_key"]
        if not message_id or not row["blocks"]:
            continue
        raw = exact.get(message_id)
        if raw is None:
            role = row["role"] or "assistant"
            raw = {
                "id": message_id,
                "name": "user" if role == "user" else assistant_name,
                "role": role,
                "content": json.loads(row["blocks"]),
                "metadata": json.loads(row["metadata"] or "{}"),
                "created_at": row["created_at"],
            }
        messages.append((deepcopy(raw), row))

    for row in rows:
        if row["kind"] != "tool_result" or not row["blocks"]:
            continue
        call_id = row["tool_call_id"]
        for raw, primary in reversed(messages):
            if primary["role"] != "assistant":
                continue
            blocks = raw.get("content") or []
            if not any(
                block.get("type") == "tool_call" and block.get("id") == call_id
                for block in blocks
            ):
                continue
            if not any(
                block.get("type") == "tool_result"
                and block.get("id") == call_id
                for block in blocks
            ):
                blocks.extend(json.loads(row["blocks"]))
                blocks.sort(key=lambda block: block.get("created_at") or "")
            break
    return messages


def read_legacy_timeline(
    *,
    path: Path,
    session_id: str,
    state: dict[str, Any],
    fallback: list[Message],
) -> list[Message]:
    """Return complete display history without synthetic runtime states."""
    rows = _rows(path, session_id)
    messages = _message_rows(rows, state)
    if not messages:
        return fallback
    converted = agentscope_msg_to_message(
        [Msg.model_validate(raw) for raw, _row in messages],
    )
    exact_groups: dict[str, list[Message]] = {}
    for message in fallback:
        original_id = (message.metadata or {}).get("original_id")
        if original_id:
            exact_groups.setdefault(str(original_id), []).append(message)
    # Both sources have a meaningful order but some old JSON messages may
    # precede the retained recall window.  Shared message IDs give us safe
    # insertion points without comparing potentially missing or shifted clocks.
    recall_ids = list(
        dict.fromkeys(
            str((message.metadata or {}).get("original_id") or "")
            for message in converted
        ),
    )
    shared = set(recall_ids) & exact_groups.keys()
    recall_shared = [key for key in recall_ids if key in shared]
    fallback_shared = [key for key in exact_groups if key in shared]
    before: dict[str, list[str]] = {}
    if recall_shared and recall_shared == fallback_shared:
        pending: list[str] = []
        for key in exact_groups:
            if key in shared:
                before[key] = pending
                pending = []
            else:
                pending.append(key)
    display: list[Message] = []
    handled: set[str] = set()
    for message in converted:
        original_id = str((message.metadata or {}).get("original_id") or "")
        if original_id in handled:
            continue
        for key in before.get(original_id, []):
            display.extend(exact_groups[key])
            handled.add(key)
        group = exact_groups.get(original_id)
        if group:
            display.extend(group)
            handled.add(original_id)
        else:
            display.append(message)
    for original_id, group in exact_groups.items():
        if original_id not in handled:
            display.extend(group)
    return display
