# -*- coding: utf-8 -*-
"""Content-addressed runtime revisions for one conversation database."""

from __future__ import annotations

import json
import sqlite3
from copy import deepcopy
from typing import Any, Literal
from uuid import uuid4

from .agent_revisions import read_agent, write_agent
from .revision_objects import (
    _canonical,
    _digest,
    _read_object,
    _write_object,
)

_CONTEXT_KEY = "agent.state.context"
# Keep bulk object fetches below SQLite's host-parameter limit.
_OBJECT_FETCH_CHUNK = 400
RevisionKind = Literal[
    "turn_commit",
    "snapshot",
    "usage_update",
    "state_update",
    "clear",
    "restore",
    "migration_anchor",
    "migration_approximate",
]


def _split_state(
    state: dict[str, Any],
) -> tuple[dict[str, Any], list[Any] | None]:
    components = deepcopy(state)
    agent = components.get("agent")
    if not isinstance(agent, dict):
        return components, None
    agent_state = agent.get("state")
    if not isinstance(agent_state, dict):
        return components, None
    context = agent_state.get("context")
    if not isinstance(context, list):
        return components, None
    agent_state.pop("context")
    return components, context


def _write_context(
    connection: sqlite3.Connection,
    context: list[Any],
) -> str:
    parent_hash: str | None = None
    for length, item in enumerate(context, start=1):
        item_hash = _write_object(
            connection,
            value=item,
            codec="context-item-v1",
        )
        node_payload = _canonical(
            {
                "item": item_hash,
                "length": length,
                "parent": parent_hash,
            },
        )
        node_hash = _digest(f"context-node-v1\0{node_payload}")
        connection.execute(
            "INSERT OR IGNORE INTO context_nodes("
            "node_hash, parent_node_hash, item_hash, length) "
            "VALUES (?, ?, ?, ?)",
            (node_hash, parent_hash, item_hash, length),
        )
        parent_hash = node_hash
    return _write_object(
        connection,
        value={"head": parent_hash, "length": len(context)},
        codec="context-ref-v1",
    )


def _write_components(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    revision_id: str,
    state: dict[str, Any],
    parent_revision: str | None,
    previous_state: dict[str, Any] | None,
) -> None:
    components, context = _split_state(state)
    if not state:
        content_hash = _write_object(
            connection,
            value={},
            codec="empty-state-v1",
        )
        connection.execute(
            "INSERT INTO revision_components VALUES (?, ?, ?, ?)",
            (session_id, revision_id, "", content_hash),
        )
    for key in sorted(components):
        if key == "agent":
            parent = connection.execute(
                "SELECT content_hash FROM revision_components "
                "WHERE session_id = ? AND revision_id = ? "
                "AND component_key = 'agent'",
                (session_id, parent_revision),
            ).fetchone()
            if previous_state is not None:
                previous = _split_state(previous_state)[0].get("agent")
            elif parent:
                previous = read_agent(connection, parent[0])
            else:
                previous = None
            content_hash = write_agent(
                connection,
                components[key],
                parent=parent[0] if parent else None,
                previous=previous,
            )
        else:
            content_hash = _write_object(connection, value=components[key])
        connection.execute(
            "INSERT INTO revision_components VALUES (?, ?, ?, ?)",
            (session_id, revision_id, key, content_hash),
        )
    if context is not None:
        content_hash = _write_context(connection, context)
        connection.execute(
            "INSERT INTO revision_components VALUES (?, ?, ?, ?)",
            (session_id, revision_id, _CONTEXT_KEY, content_hash),
        )


def record_revision(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    turn_id: str | None,
    state: dict[str, Any],
    generation: int,
    usage_json: str | None,
    created_at: str,
    kind: RevisionKind,
    previous_state: dict[str, Any] | None = None,
) -> str:
    """Append one immutable runtime revision in the transaction."""
    migration_anchor = kind in {"migration_anchor", "migration_approximate"}
    if turn_id is not None:
        turn = connection.execute(
            "SELECT status FROM transcript_turns "
            "WHERE session_id = ? AND turn_id = ?",
            (session_id, turn_id),
        ).fetchone()
        terminal = {"completed", "failed", "cancelled"}
        if turn is None or (
            turn[0] != "running"
            and not (migration_anchor and turn[0] in terminal)
        ):
            message = (
                "migration anchor requires a terminal turn"
                if migration_anchor
                else "context revision requires a running turn"
            )
            raise ValueError(message)

    parent = connection.execute(
        "SELECT revision_id FROM current_context_revision "
        "WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    revision_id = uuid4().hex
    connection.execute(
        "INSERT INTO context_revisions("
        "session_id, revision_id, parent_revision_id, anchor_turn_id, "
        "kind, context_generation, current_usage_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            session_id,
            revision_id,
            parent[0] if parent else None,
            turn_id,
            kind,
            generation,
            usage_json,
            created_at,
        ),
    )

    if kind == "usage_update" and parent is not None:
        # Usage writes leave state_json unchanged. All state writers update
        # the current revision in the same transaction as session_runtime.
        connection.execute(
            "INSERT INTO revision_components "
            "SELECT session_id, ?, component_key, content_hash "
            "FROM revision_components "
            "WHERE session_id = ? AND revision_id = ?",
            (revision_id, session_id, parent[0]),
        )
    else:
        _write_components(
            connection,
            session_id=session_id,
            revision_id=revision_id,
            state=state,
            parent_revision=parent[0] if parent else None,
            previous_state=previous_state,
        )
    connection.execute(
        "INSERT INTO current_context_revision VALUES (?, ?) "
        "ON CONFLICT(session_id) DO UPDATE SET "
        "revision_id = excluded.revision_id",
        (session_id, revision_id),
    )
    if migration_anchor and turn_id is not None:
        connection.execute(
            "INSERT OR REPLACE INTO turn_context_revision VALUES (?, ?, ?)",
            (session_id, turn_id, revision_id),
        )
    return revision_id


def commit_turn_revision(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    turn_id: str,
) -> None:
    """Bind the latest revision saved explicitly for this turn."""
    connection.execute(
        "INSERT OR IGNORE INTO turn_context_revision "
        "SELECT r.session_id, r.anchor_turn_id, r.revision_id "
        "FROM context_revisions r "
        "WHERE r.session_id = ? AND r.anchor_turn_id = ? "
        "ORDER BY r.rowid DESC LIMIT 1",
        (session_id, turn_id),
    )


def _read_chain(
    connection: sqlite3.Connection,
    head: str,
    expected: int,
) -> list[str]:
    """Resolve a context chain into item hashes, head first.

    One recursive query replaces one round trip per node: on high-latency
    storage (network mounts) the sequential walk dominated session loading,
    because every migrated legacy turn rebuilds its whole chain.
    """
    rows = connection.execute(
        "WITH RECURSIVE chain(step, parent_node_hash, item_hash) AS ("
        "  SELECT 0, parent_node_hash, item_hash FROM context_nodes"
        "  WHERE node_hash = ?"
        "  UNION ALL"
        "  SELECT chain.step + 1, node.parent_node_hash, node.item_hash"
        "  FROM context_nodes AS node"
        "  JOIN chain ON node.node_hash = chain.parent_node_hash"
        "  WHERE chain.parent_node_hash IS NOT NULL AND chain.step < ?"
        ") SELECT parent_node_hash, item_hash FROM chain ORDER BY step",
        (head, expected + 1),
    ).fetchall()
    if not rows:
        raise ValueError("context node is missing")
    if len(rows) > expected:
        raise ValueError("context chain length mismatch")
    if rows[-1][0] is not None:
        raise ValueError(
            "context node is missing"
            if len(rows) < expected
            else "context chain length mismatch",
        )
    return [str(row[1]) for row in rows]


def _read_objects(
    connection: sqlite3.Connection,
    content_hashes: list[str],
) -> dict[str, Any]:
    """Fetch many objects in as few statements as SQLite allows."""
    found: dict[str, Any] = {}
    for start in range(0, len(content_hashes), _OBJECT_FETCH_CHUNK):
        chunk = content_hashes[start : start + _OBJECT_FETCH_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        for row in connection.execute(
            "SELECT content_hash, codec, payload FROM content_objects "
            f"WHERE content_hash IN ({placeholders})",
            chunk,
        ):
            found[str(row[0])] = json.loads(bytes(row[2]).decode("utf-8"))
    return found


def _read_context(
    connection: sqlite3.Connection,
    descriptor: dict[str, Any],
) -> list[Any]:
    expected = int(descriptor.get("length", 0))
    node_hash = descriptor.get("head")
    item_hashes = (
        _read_chain(connection, str(node_hash), expected)
        if node_hash is not None
        else []
    )
    payloads = _read_objects(connection, item_hashes)
    items: list[Any] = []
    for content_hash in item_hashes:
        if content_hash not in payloads:
            raise ValueError("revision object is missing")
        items.append(payloads[content_hash])
    items.reverse()
    if len(items) != expected:
        raise ValueError("context chain length mismatch")
    return items


def read_revision_state(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    revision_id: str,
) -> dict[str, Any]:
    """Rebuild one state dictionary from content-addressed components."""
    if revision_retired(connection, revision_id):
        raise ValueError("legacy revision state was retired")
    rows = connection.execute(
        "SELECT component_key, content_hash FROM revision_components "
        "WHERE session_id = ? AND revision_id = ? ORDER BY component_key",
        (session_id, revision_id),
    ).fetchall()
    if not rows:
        raise ValueError("revision components are missing")
    state: dict[str, Any] = {}
    context: list[Any] | None = None
    for row in rows:
        key = str(row[0])
        codec, value = _read_object(connection, str(row[1]))
        if codec == "empty-state-v1":
            if key != "" or value != {} or len(rows) != 1:
                raise ValueError("empty state descriptor is invalid")
            continue
        if key == _CONTEXT_KEY:
            if codec != "context-ref-v1" or not isinstance(value, dict):
                raise ValueError("context descriptor is invalid")
            context = _read_context(connection, value)
        elif key == "agent":
            state[key] = read_agent(connection, str(row[1]))
        else:
            state[key] = value
    if context is not None:
        agent = state.setdefault("agent", {})
        if not isinstance(agent, dict):
            raise ValueError("agent component is invalid")
        agent_state = agent.setdefault("state", {})
        if not isinstance(agent_state, dict):
            raise ValueError("agent state component is invalid")
        agent_state["context"] = context
    return state


def revision_retired(
    connection: sqlite3.Connection,
    revision_id: str,
) -> bool:
    """Distinguish intentional retirement from missing or corrupt state."""
    return (
        connection.execute(
            "SELECT 1 FROM event_log WHERE idempotency_key = ? "
            "AND event_type = 'migration.state_retired'",
            (f"migration:retired:{revision_id}",),
        ).fetchone()
        is not None
    )


def has_turn_revision(
    connection: sqlite3.Connection,
    *,
    session_id: str,
    turn_id: str,
) -> bool:
    """Report whether one turn already owns a revision.

    Legacy migration loops only need existence. Calling ``read_revision_state``
    instead rebuilds the whole context chain once per turn, which turns loading
    one session into quadratic work.
    """
    row = connection.execute(
        "SELECT 1 FROM turn_context_revision AS t "
        "JOIN context_revisions AS r ON r.session_id = t.session_id "
        "AND r.revision_id = t.revision_id "
        "WHERE t.session_id = ? AND t.turn_id = ? LIMIT 1",
        (session_id, turn_id),
    ).fetchone()
    return row is not None
