# -*- coding: utf-8 -*-
"""Offline retirement preserves live state and recoverable conversations."""

import json
import sqlite3
import sys
import runpy
from pathlib import Path
from contextlib import closing

import pytest

from qwenpaw.agents.context.scroll.history import HistoryStore
from qwenpaw.agents.context.types import LogEntry
from qwenpaw.app.chats import context_revisions
from qwenpaw.app.chats.context_revisions import _write_object
from qwenpaw.app.chats.legacy_cleanup import cleanup_database
from qwenpaw.app.chats import legacy_cleanup
from qwenpaw.app.chats import transcript as transcript_module
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.schemas import Message, TextContent

IDENTITY = dict(session_id="session", user_id="user", channel="console")


def _write_full_agent(connection, agent, **kwargs):
    return _write_object(connection, value=agent)


@pytest.fixture
def migrated(tmp_path, request, monkeypatch):
    path = tmp_path / "session.db"
    store = TranscriptStore(path)
    store.record_legacy_migration(**IDENTITY)
    store.import_legacy_messages(
        **IDENTITY,
        messages=[
            Message(
                id=f"message-{index}",
                role="user",
                content=[TextContent(text=f"turn {index}")],
            ).completed()
            for index in range(1, 4)
        ],
    )
    with monkeypatch.context() as patch:
        if getattr(request, "param", False):
            patch.setattr(
                context_revisions,
                "write_agent",
                _write_full_agent,
            )
        for index in range(1, 3):
            store.write_runtime_state(
                **IDENTITY,
                turn_id=f"legacy:{index}",
                migration_approximate=True,
                state={
                    "agent": {
                        "scroll": "x" * (index * 100000),
                        "state": {"context": ["shared", index]},
                    },
                    "shared": {"keep": True},
                },
            )
    store.write_runtime_state(
        **IDENTITY,
        state={
            "agent": {
                "final": True,
                "state": {"context": ["shared"]},
            },
            "shared": {"keep": True},
        },
        migration_anchor=True,
    )
    store.record_legacy_migration(**IDENTITY, complete=True)
    store.start_turn(**IDENTITY, turn_id="continued")
    store.write_runtime_state(
        **IDENTITY,
        turn_id="continued",
        state={"agent": {"continued": True}, "shared": {"keep": True}},
    )
    store.finish_turn(
        session_id="session",
        turn_id="continued",
        status="completed",
    )
    store.close()
    history = HistoryStore(path)
    history.append(
        session_id="session",
        entry=LogEntry(kind="model_turn", content="retained recall"),
    )
    history.close()
    return path


def _rows(path, table):
    with closing(sqlite3.connect(path)) as connection:
        if table == "sqlite_master":
            return connection.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "ORDER BY type, name",
            ).fetchall()
        return connection.execute('SELECT * FROM "' + table + '"').fetchall()


@pytest.mark.parametrize("migrated", [False, True], indirect=True)
def test_cleanup_preserves_data_and_forks_after_rebuild(migrated, tmp_path):
    tables = (
        "sqlite_master",
        "event_log",
        "transcript_messages",
        "transcript_blocks",
        "conversation_history",
        "session_runtime",
        "context_revisions",
    )
    before = {table: _rows(migrated, table) for table in tables}
    preview = cleanup_database(migrated)
    assert preview["retired_revisions"] == 2
    assert _rows(migrated, "event_log") == before["event_log"]
    files_before = set(tmp_path.iterdir())
    result = cleanup_database(migrated, apply=True)
    assert result["bytes_after"] < result["bytes_before"]
    assert set(tmp_path.iterdir()) == files_before
    assert len(_rows(migrated, "context_nodes")) == 1
    for table in tables:
        actual = _rows(migrated, table)
        if table == "event_log":
            actual = actual[: len(before[table])]
        assert actual == before[table]
    store = TranscriptStore(migrated)
    try:
        store.rebuild_projections()
        for turn in ("legacy:1", "legacy:2"):
            assert store.read_turn_context(**IDENTITY, turn_id=turn) is None
            assert not store.can_fork_turn(**IDENTITY, turn_id=turn)
        for turn in ("legacy:3", "continued"):
            assert store.can_fork_turn(**IDENTITY, turn_id=turn)
            child = TranscriptStore(
                tmp_path / (turn.replace(":", "-") + ".db"),
            )
            try:
                child.fork_completed_turn_from(
                    source_path=migrated,
                    source_session_id="session",
                    source_chat_id="source",
                    turn_id=turn,
                    target_session_id="child",
                    target_user_id="user",
                    target_channel="console",
                )
                assert (
                    child.read_runtime_state(
                        session_id="child",
                        user_id="user",
                        channel="console",
                    ).state
                    == store.read_turn_context(
                        **IDENTITY,
                        turn_id=turn,
                    ).state
                )
            finally:
                child.close()
    finally:
        store.close()
    assert cleanup_database(migrated)["retired_revisions"] == 0
    cleanup_database(migrated, apply=True)
    assert (
        _rows(migrated, "conversation_history")
        == before["conversation_history"]
    )


@pytest.mark.parametrize("invalid", ["incomplete", "running"])
def test_cleanup_refuses_unsafe_database(migrated, tmp_path, invalid):
    with closing(sqlite3.connect(migrated)) as connection:
        if invalid == "incomplete":
            connection.execute(
                "DELETE FROM event_log WHERE event_type = ?",
                ("migration.completed",),
            )
        else:
            connection.execute(
                "UPDATE transcript_turns SET status = 'running' "
                "WHERE turn_id = 'continued'",
            )
        connection.commit()
    before = _rows(migrated, "revision_components")
    with pytest.raises(ValueError):
        cleanup_database(migrated, apply=True)
    assert _rows(migrated, "revision_components") == before


def test_cleanup_rolls_back_before_commit(migrated, tmp_path, monkeypatch):
    original = TranscriptStore._append_fact

    def fail_retirement(self, **kwargs):
        result = original(self, **kwargs)
        if kwargs["event_type"] == "migration.state_retired":
            raise RuntimeError("injected failure")
        return result

    before = _rows(migrated, "revision_components")
    monkeypatch.setattr(TranscriptStore, "_append_fact", fail_retirement)
    with pytest.raises(RuntimeError, match="injected"):
        cleanup_database(migrated, apply=True)
    assert _rows(migrated, "revision_components") == before
    assert cleanup_database(migrated)["retired_revisions"] == 2


def test_cleanup_preserves_event_references_in_wal(migrated, tmp_path):
    store = TranscriptStore(migrated)
    try:
        content_hash = store._conn.execute(
            "SELECT c.content_hash FROM revision_components c "
            "JOIN context_revisions r USING (session_id, revision_id) "
            "WHERE r.kind = 'migration_approximate' "
            "AND c.component_key = 'agent' LIMIT 1",
        ).fetchone()[0]
        with store._transaction():
            store._append_fact(
                event_type="test.reference",
                payload={"ref": content_hash},
                idempotency_key="test:reference",
                recorded_at="2026-12-04",
            )
        before = _rows(migrated, "event_log")
        cleanup_database(migrated, apply=True)
        assert _rows(migrated, "event_log")[: len(before)] == before
        assert store._conn.execute(
            "SELECT 1 FROM content_objects WHERE content_hash = ?",
            (content_hash,),
        ).fetchone()
    finally:
        store.close()


def test_cleanup_can_retry_failed_vacuum(migrated, tmp_path, monkeypatch):
    connect = sqlite3.connect

    class FailVacuum(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql == "VACUUM":
                raise sqlite3.OperationalError("injected vacuum failure")
            return super().execute(sql, *args, **kwargs)

    def failing_connect(*args, **kwargs):
        return connect(*args, **kwargs, factory=FailVacuum)

    monkeypatch.setattr(legacy_cleanup.sqlite3, "connect", failing_connect)
    with pytest.raises(
        sqlite3.OperationalError,
        match="cleanup committed.*injected vacuum",
    ):
        cleanup_database(migrated, apply=True)
    assert cleanup_database(migrated)["retired_revisions"] == 0
    monkeypatch.setattr(legacy_cleanup.sqlite3, "connect", connect)
    result = cleanup_database(migrated, apply=True)
    assert result["applied"]
    assert result["retired_revisions"] == 0


def test_native_boundaries_exclude_old_legacy_turns(migrated):
    store = TranscriptStore(migrated)
    try:
        assert set(
            store.read_legacy_turn_blocks(
                session_id="session",
            ),
        ) == {"legacy:3"}
        for turn in ("legacy:1", "legacy:2", "legacy:3", "continued"):
            store.record_provider_fact(
                session_id="session",
                kind="turn_boundary",
                turn_id=turn,
                data={"provider": "codex", "provider_turn_id": turn},
            )
        assert set(
            store.read_provider_state(session_id="session")["boundaries"],
        ) == {"legacy:3", "continued"}
    finally:
        store.close()


def test_cleanup_refuses_concurrent_writer(migrated, tmp_path, monkeypatch):
    monkeypatch.setattr(transcript_module, "_BUSY_TIMEOUT_MS", 20)
    before = _rows(migrated, "revision_components")
    with closing(sqlite3.connect(migrated)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            cleanup_database(migrated, apply=True)
        writer.rollback()
    assert _rows(migrated, "revision_components") == before


@pytest.mark.parametrize("apply", [False, True])
def test_unified_cleanup_script_database_mode(
    migrated,
    monkeypatch,
    capsys,
    apply,
):
    args = ["cleanup_legacy_sessions.py", str(migrated)]
    if apply:
        args.extend(["--apply", "--offline"])
    monkeypatch.setattr(sys, "argv", args)
    script = Path(__file__).parents[4] / "scripts/cleanup_legacy_sessions.py"
    runpy.run_path(str(script), run_name="__main__")
    result = json.loads(capsys.readouterr().out)
    assert result["applied"] == apply
    assert result["retired_revisions"] == 2
    assert cleanup_database(migrated)["retired_revisions"] == (
        0 if apply else 2
    )


@pytest.mark.parametrize("migrated", [True], indirect=True)
def test_cleanup_keeps_mixed_chain_baseline(migrated):
    with closing(TranscriptStore(migrated)) as source:
        expected = source.read_runtime_state(**IDENTITY).state
        roots = source._conn.execute(
            "SELECT content_hash FROM revision_components "
            "JOIN turn_context_revision USING(session_id, revision_id) "
            "WHERE component_key = 'agent' AND turn_id = 'legacy:2'",
        ).fetchone()
        baseline = roots[0]
    cleanup_database(migrated, apply=True)
    with closing(TranscriptStore(migrated)) as target:
        assert (
            target._conn.execute(
                "SELECT codec FROM content_objects WHERE content_hash = ?",
                (baseline,),
            ).fetchone()[0]
            == "json-v1"
        )
        target.rebuild_projections()
        assert target.read_runtime_state(**IDENTITY).state == expected
