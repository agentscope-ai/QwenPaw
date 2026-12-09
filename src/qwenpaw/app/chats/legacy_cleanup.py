# -*- coding: utf-8 -*-
"""Offline, backed-up retirement of migrated approximate runtime states."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from ...utils.sqlite_uri import sqlite_uri
from .agent_revisions import agent_dependencies
from .context_revisions import read_revision_state, revision_retired
from .transcript import TranscriptStore
from .transcript_schema import validate_database


def _check_database(connection):
    validate_database(connection)
    if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("database integrity check failed")
    if connection.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("database foreign key check failed")


def _plan(connection):
    _check_database(connection)
    sessions = connection.execute(
        "SELECT session_id FROM transcript_sessions",
    ).fetchall()
    if len(sessions) != 1:
        raise ValueError("expected exactly one conversation")
    session_id = sessions[0][0]
    if not connection.execute(
        "SELECT 1 FROM event_log WHERE idempotency_key = ? "
        "AND event_type = 'migration.completed'",
        (f"migration:completed:{session_id}",),
    ).fetchone():
        raise ValueError("legacy migration is not completed")
    if connection.execute(
        "SELECT 1 FROM transcript_turns WHERE status = 'running'",
    ).fetchone():
        raise ValueError("conversation has a running turn")
    anchor = connection.execute(
        "SELECT rowid, revision_id FROM context_revisions "
        "WHERE session_id = ? AND kind = 'migration_anchor' "
        "ORDER BY rowid DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    if anchor is None:
        raise ValueError("final migration anchor is missing")
    read_revision_state(
        connection,
        session_id=session_id,
        revision_id=anchor[1],
    )
    revisions = [
        row[0]
        for row in connection.execute(
            "SELECT r.revision_id FROM context_revisions r "
            "WHERE r.session_id = ? AND r.kind = 'migration_approximate' "
            "AND r.rowid < ? AND NOT EXISTS ("
            "SELECT 1 FROM current_context_revision c "
            "WHERE c.revision_id = r.revision_id) "
            "ORDER BY r.rowid",
            (session_id, anchor[0]),
        )
        if not revision_retired(connection, row[0])
    ]
    return session_id, revisions


def _retained_states(connection, session_id, retired):
    """Validate retained graphs and compare bounded state fingerprints."""
    result = {}
    for row in connection.execute(
        "SELECT revision_id FROM context_revisions WHERE session_id = ?",
        (session_id,),
    ):
        revision_id = row[0]
        if revision_id in retired or revision_retired(connection, revision_id):
            continue
        state = read_revision_state(
            connection,
            session_id=session_id,
            revision_id=revision_id,
        )
        result[revision_id] = hashlib.sha256(
            json.dumps(state, sort_keys=True).encode("utf-8"),
        ).hexdigest()
    current = connection.execute(
        "SELECT revision_id FROM current_context_revision "
        "WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    if current is None or current[0] not in result:
        raise ValueError("current runtime revision is not retained")
    runtime = connection.execute(
        "SELECT state_json FROM session_runtime WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    if (
        runtime is None
        or hashlib.sha256(
            json.dumps(json.loads(runtime[0]), sort_keys=True).encode("utf-8"),
        ).hexdigest()
        != result[current[0]]
    ):
        raise ValueError("current runtime does not match its revision")
    return result


def _collect_objects(connection):
    """Delete candidate objects only after protecting all live references."""
    connection.execute(
        "DELETE FROM cleanup_objects WHERE content_hash IN ("
        "SELECT content_hash FROM revision_components UNION "
        "SELECT item_hash FROM context_nodes UNION "
        "SELECT j.atom FROM event_log e, json_tree(e.payload_json) j "
        "WHERE j.type = 'text')",
    )
    roots = connection.execute(
        "SELECT content_hash FROM content_objects "
        "WHERE codec = 'agent-delta-v1' AND content_hash NOT IN ("
        "SELECT content_hash FROM cleanup_objects)",
    ).fetchall()
    connection.executemany(
        "DELETE FROM cleanup_objects WHERE content_hash = ?",
        (
            (key,)
            for key in agent_dependencies(
                connection,
                (row[0] for row in roots),
            )
        ),
    )
    return connection.execute(
        "DELETE FROM content_objects WHERE content_hash IN ("
        "SELECT content_hash FROM cleanup_objects) "
        "AND codec IN ('json-v1', 'empty-state-v1', 'context-ref-v1', "
        "'context-item-v1', 'agent-delta-v1', 'agent-shared-v1', "
        "'agent-patch-v1')",
    ).rowcount


def _retire(store, session_id, revisions):
    connection = store._conn
    connection.execute(
        "CREATE TEMP TABLE cleanup_objects (content_hash TEXT PRIMARY KEY)",
    )
    for revision_id in revisions:
        connection.execute(
            "INSERT OR IGNORE INTO cleanup_objects "
            "SELECT content_hash FROM revision_components "
            "WHERE session_id = ? AND revision_id = ?",
            (session_id, revision_id),
        )
        connection.execute(
            "DELETE FROM turn_context_revision "
            "WHERE session_id = ? AND revision_id = ?",
            (session_id, revision_id),
        )
        connection.execute(
            "DELETE FROM revision_components "
            "WHERE session_id = ? AND revision_id = ?",
            (session_id, revision_id),
        )
        store._append_fact(
            event_type="migration.state_retired",
            payload={"revision_id": revision_id, "session_id": session_id},
            idempotency_key=f"migration:retired:{revision_id}",
            recorded_at=datetime.now(timezone.utc).isoformat(),
        )
    roots = connection.execute(
        "SELECT o.content_hash FROM content_objects o "
        "JOIN cleanup_objects c USING(content_hash) "
        "WHERE o.codec = 'agent-delta-v1'",
    ).fetchall()
    connection.executemany(
        "INSERT OR IGNORE INTO cleanup_objects VALUES (?)",
        (
            (key,)
            for key in agent_dependencies(
                connection,
                (row[0] for row in roots),
            )
        ),
    )
    # Limit collection to chains owned by the retired descriptors.
    connection.execute(
        "CREATE TEMP TABLE cleanup_nodes AS "
        "WITH RECURSIVE chain(hash) AS ("
        "SELECT json_extract(payload, '$.head') FROM content_objects "
        "WHERE codec = 'context-ref-v1' AND content_hash IN ("
        "SELECT content_hash FROM cleanup_objects) UNION "
        "SELECT n.parent_node_hash FROM context_nodes n "
        "JOIN chain c ON n.node_hash = c.hash) "
        "SELECT n.* FROM context_nodes n JOIN chain c ON n.node_hash = c.hash",
    )
    deleted = _collect_objects(connection)
    # Every surviving descriptor protects its complete ancestor chain.
    connection.execute(
        "WITH RECURSIVE live(hash) AS ("
        "SELECT json_extract(payload, '$.head') FROM content_objects "
        "WHERE codec = 'context-ref-v1' UNION "
        "SELECT j.atom FROM event_log e, json_tree(e.payload_json) j "
        "WHERE j.type = 'text' UNION "
        "SELECT node_hash FROM context_nodes WHERE node_hash NOT IN ("
        "SELECT node_hash FROM cleanup_nodes) UNION "
        "SELECT n.parent_node_hash FROM context_nodes n "
        "JOIN live l ON n.node_hash = l.hash) "
        "DELETE FROM cleanup_nodes WHERE node_hash IN (SELECT hash FROM live)",
    )
    connection.execute(
        "INSERT OR IGNORE INTO cleanup_objects "
        "SELECT item_hash FROM cleanup_nodes",
    )
    connection.executemany(
        "DELETE FROM context_nodes WHERE node_hash = ?",
        connection.execute(
            "SELECT node_hash FROM cleanup_nodes ORDER BY length DESC",
        ).fetchall(),
    )
    return deleted + _collect_objects(connection)


def cleanup_database(path: Path, *, backup_path: Path | None = None) -> dict:
    """Preview, or clean one offline database after making a fresh backup.

    A backup path opts into mutation. All application writers must be stopped.
    Existing backups are never overwritten. A failure after commit can leave
    free pages; rerunning with a new backup safely retries compaction.
    """
    path = Path(path).resolve(strict=True)
    uri = sqlite_uri(path, "ro")
    with closing(sqlite3.connect(uri, uri=True)) as source:
        _, revisions = _plan(source)
    result = {
        "database": str(path),
        "retired_revisions": len(revisions),
        "bytes_before": path.stat().st_size,
        "applied": False,
    }
    if backup_path is None:
        return result
    backup_path = Path(backup_path).absolute()
    if backup_path.resolve() in {
        path,
        *(
            path.with_name(path.name + suffix)
            for suffix in ("-wal", "-shm", "-journal")
        ),
    }:
        raise ValueError("backup must not overlap the database or sidecars")
    # Reserve the destination exclusively, including protection from symlinks.
    with backup_path.open("xb"):
        pass
    store = TranscriptStore(path)
    try:
        with store._transaction():
            session_id, revisions = _plan(store._conn)
            before = _retained_states(store._conn, session_id, set(revisions))
            # The writer lock stabilizes the separate read snapshot used by
            # SQLite backup, including committed WAL pages.
            with closing(sqlite3.connect(uri, uri=True)) as source:
                with closing(sqlite3.connect(backup_path)) as backup:
                    source.backup(backup)
                    _check_database(backup)
            deleted = _retire(store, session_id, revisions)
            if before != _retained_states(store._conn, session_id, set()):
                raise ValueError("retained runtime states changed")
            _check_database(store._conn)
        store._conn.execute("VACUUM")
        _check_database(store._conn)
        checkpoint = store._conn.execute(
            "PRAGMA wal_checkpoint(TRUNCATE)",
        ).fetchone()
        if checkpoint[0]:
            raise RuntimeError("checkpoint blocked; stop all database users")
        result.update(
            applied=True,
            retired_revisions=len(revisions),
            deleted_objects=deleted,
            backup=str(backup_path),
            bytes_after=path.stat().st_size,
        )
    finally:
        store.close()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if args.apply != bool(args.backup) or (args.apply and not args.offline):
        parser.error("--apply requires --backup and --offline")
    result = cleanup_database(args.database, backup_path=args.backup)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
