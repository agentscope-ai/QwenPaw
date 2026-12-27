# -*- coding: utf-8 -*-
# pylint: disable=protected-access,redefined-outer-name
"""Chat storage reporting is read-only and compaction keeps every row."""

import json
import shutil
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from filelock import FileLock

from qwenpaw.agents.context.scroll.history import HistoryStore
from qwenpaw.agents.context.types import LogEntry
from qwenpaw.app.chats import storage_maintenance as maintenance
from qwenpaw.app.chats.models import ChatSpec, ChatsFile
from qwenpaw.app.chats.storage_maintenance import (
    DatabaseBusyError,
    compact_database,
    compact_workspace,
    database_usage,
    storage_report,
)
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.schemas import Message, TextContent

IDENTITY = {"session_id": "s1", "user_id": "u1", "channel": "console"}


def _sparse_history(path, *, session_id="s1"):
    """Leave one live row in a file sized for the expired ones."""
    path.parent.mkdir(parents=True, exist_ok=True)
    history = HistoryStore(path)
    for index in range(100):
        history.append(
            session_id=session_id,
            entry=LogEntry(
                kind="tool_result",
                content=f"expired {index} " + "x" * 8000,
                created_at="2000-01-01",
            ),
        )
    history.append(
        session_id=session_id,
        entry=LogEntry(kind="model_turn", content="a retained needle"),
    )
    assert history.purge(before="2001-01-01") == 100
    history.close()
    return path


def _dump(path):
    """Every table's rows in storage order, plus the schema."""
    with closing(sqlite3.connect(path)) as connection:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "ORDER BY name",
            )
        ]
        schema = connection.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name",
        ).fetchall()
        return schema, {
            table: connection.execute(f'SELECT * FROM "{table}"').fetchall()
            for table in tables
        }


def _write_chats(workspace, *chats):
    (workspace / "chats.json").write_text(
        ChatsFile(chats=list(chats)).model_dump_json(),
        encoding="utf-8",
    )


def _write_file(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def _by_name(stores):
    return {store.name: store for store in stores}


def test_usage_separates_live_and_free_pages(tmp_path):
    path = _sparse_history(tmp_path / "history.db")
    usage = database_usage(path)
    assert usage.file_bytes == path.stat().st_size
    assert usage.live_bytes + usage.reclaimable_bytes == usage.file_bytes
    assert usage.reclaimable_bytes > usage.live_bytes


def test_reading_usage_leaves_no_sidecar_files(tmp_path):
    path = _sparse_history(tmp_path / "history.db")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    database_usage(path)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_usage_of_open_database_includes_uncheckpointed_log(tmp_path):
    path = tmp_path / "history.db"
    history = HistoryStore(path)
    try:
        history.append(
            session_id="s1",
            entry=LogEntry(kind="model_turn", content="x" * 50_000),
        )
        wal = path.with_name("history.db-wal").stat().st_size
        assert wal > 50_000
        usage = database_usage(path)
        assert usage.file_bytes == path.stat().st_size + wal
        assert usage.live_bytes > 50_000
    finally:
        history.close()


def test_compaction_shrinks_file_and_keeps_history(tmp_path):
    path = _sparse_history(tmp_path / "history.db")
    content = _dump(path)
    before = database_usage(path)

    after = compact_database(path)

    assert after.file_bytes == path.stat().st_size
    assert after.file_bytes <= before.live_bytes
    assert after.reclaimable_bytes == 0
    assert _dump(path) == content
    history = HistoryStore(path)
    try:
        history.check_integrity()
        matches = history._conn.execute(
            "SELECT rowid FROM conversation_history_fts "
            "WHERE conversation_history_fts MATCH 'needle'",
        ).fetchall()
        assert [row[0] for row in matches] == [101]
        # The log stays usable after the exclusive connection is gone.
        history.append(
            session_id="s1",
            entry=LogEntry(kind="model_turn", content="next"),
        )
        assert history.count("s1") == 2
    finally:
        history.close()


def test_compaction_keeps_conversation_state(tmp_path):
    path = tmp_path / "transcripts" / "chat.db"
    path.parent.mkdir()
    store = TranscriptStore(path)
    for index in range(3):
        turn = f"turn-{index}"
        store.start_turn(**IDENTITY, turn_id=turn)
        store.upsert_message(
            session_id="s1",
            turn_id=turn,
            ordinal=0,
            message=Message(
                id=f"message-{index}",
                role="user",
                content=[TextContent(text=f"question {index}")],
            ).completed(),
        )
        store.write_runtime_state(
            **IDENTITY,
            turn_id=turn,
            state={"agent": {"step": index}},
        )
        store.finish_turn(
            session_id="s1",
            turn_id=turn,
            status="completed",
        )
    store.close()
    _sparse_history(path)
    content = _dump(path)
    size = path.stat().st_size

    (result,) = compact_workspace(tmp_path, apply=True, min_bytes=1)

    assert result.status == "compacted"
    assert result.bytes_before == size
    assert result.bytes_after == path.stat().st_size < size
    assert _dump(path) == content
    store = TranscriptStore(path)
    try:
        for index in range(3):
            snapshot = store.read_turn_context(
                **IDENTITY,
                turn_id=f"turn-{index}",
            )
            assert snapshot.state["agent"]["step"] == index
    finally:
        store.close()


def test_idle_open_connection_blocks_compaction(tmp_path):
    path = _sparse_history(tmp_path / "history.db")
    size = path.stat().st_size
    history = HistoryStore(path)
    try:
        with pytest.raises(DatabaseBusyError, match="stop QwenPaw"):
            compact_database(path)
        (result,) = compact_workspace(tmp_path, apply=True, min_bytes=1)
        assert result.status == "busy"
        assert path.stat().st_size == size
        # The refused attempt must not leave a lock behind.
        history.append(
            session_id="s1",
            entry=LogEntry(kind="model_turn", content="still writable"),
        )
    finally:
        history.close()
    (result,) = compact_workspace(tmp_path, apply=True, min_bytes=1)
    assert result.status == "compacted"


def test_low_disk_space_leaves_database_untouched(tmp_path, monkeypatch):
    path = _sparse_history(tmp_path / "history.db")
    original = path.read_bytes()
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(free=10),
    )
    (result,) = compact_workspace(tmp_path, apply=True, min_bytes=1)
    assert result.status == "error"
    assert "not enough free disk space" in result.error
    assert path.read_bytes() == original


def test_damaged_database_is_not_rewritten(tmp_path, monkeypatch):
    path = _sparse_history(tmp_path / "history.db")
    original = path.read_bytes()

    def fail(_connection):
        raise sqlite3.DatabaseError("quick_check failed: broken page")

    monkeypatch.setattr(maintenance, "_quick_check", fail)
    (result,) = compact_workspace(tmp_path, apply=True, min_bytes=1)
    assert (result.status, result.error) == (
        "error",
        "quick_check failed: broken page",
    )
    assert path.read_bytes() == original


def test_one_failure_does_not_stop_other_databases(tmp_path):
    transcripts = tmp_path / "transcripts"
    _write_file(transcripts / "a-broken.db", 5000)
    _sparse_history(transcripts / "b-good.db")
    results = compact_workspace(tmp_path, apply=True, min_bytes=1)
    assert [(r.path.name, r.status) for r in results] == [
        ("a-broken.db", "error"),
        ("b-good.db", "compacted"),
    ]


def test_preview_changes_nothing(tmp_path):
    path = _sparse_history(tmp_path / "history.db")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    (result,) = compact_workspace(tmp_path, min_bytes=1)
    assert result.path == path
    assert result.status == "eligible"
    assert result.bytes_before == result.bytes_after
    assert result.reclaimable_bytes > 0
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_both_thresholds_must_be_met(tmp_path):
    path = _sparse_history(tmp_path / "history.db")
    usage = database_usage(path)
    free = usage.reclaimable_bytes
    ratio = free / usage.file_bytes

    def status(**limits):
        return compact_workspace(tmp_path, **limits)[0].status

    assert status(min_bytes=free, min_ratio=ratio - 0.01) == "eligible"
    assert status(min_bytes=free + 1, min_ratio=0) == "below-threshold"
    assert status(min_bytes=0, min_ratio=ratio + 0.01) == "below-threshold"
    # The 8 MiB default leaves small files alone.
    assert status() == "below-threshold"
    # A dense database never qualifies, even without any threshold.
    compact_database(path)
    assert status(min_bytes=0, min_ratio=0) == "below-threshold"


def test_staged_deletions_and_links_are_skipped(tmp_path):
    outside = _sparse_history(tmp_path / "outside" / "real.db")
    workspace = tmp_path / "workspace"
    _sparse_history(workspace / "transcripts" / ".deleting-gone.db")
    try:
        (workspace / "transcripts" / "link.db").symlink_to(outside)
    except OSError:
        pytest.skip("symbolic links are unavailable")
    assert compact_workspace(workspace, apply=True, min_bytes=1) == []


def test_configured_history_path_is_used(tmp_path):
    workspace = tmp_path / "workspace"
    path = _sparse_history(tmp_path / "shared" / "recall.db")
    workspace.mkdir()
    (workspace / "agent.json").write_text(
        json.dumps(
            {
                "running": {
                    "light_context_config": {
                        "scroll_config": {
                            "db_filename": "../shared/recall.db",
                        },
                    },
                },
            },
        ),
        encoding="utf-8",
    )
    history = _by_name(storage_report(workspace))["history"]
    assert (history.path, history.files) == (path, 1)
    (result,) = compact_workspace(workspace, apply=True, min_bytes=1)
    assert (result.path, result.status) == (path, "compacted")


def test_concurrent_maintenance_is_refused(tmp_path):
    _sparse_history(tmp_path / "history.db")
    with FileLock(tmp_path / ".legacy-maintenance.lock"):
        with pytest.raises(DatabaseBusyError, match="another maintenance"):
            compact_workspace(tmp_path, apply=True, min_bytes=1)
        # A preview takes no lock.
        assert compact_workspace(tmp_path, min_bytes=1)


def test_report_attributes_storage_to_session_origin(tmp_path):
    _write_chats(
        tmp_path,
        ChatSpec(id="chat", **IDENTITY),
        ChatSpec(
            id="job",
            session_id="cron:daily",
            user_id="u1",
            source="cron",
        ),
        ChatSpec(
            id="child",
            session_id="sub:1",
            user_id="u1",
            source="subagent",
        ),
    )
    for name in ("chat", "job", "orphan"):
        _sparse_history(tmp_path / "transcripts" / f"{name}.db")
    sessions = tmp_path / "sessions"
    _write_file(sessions / "console" / "u1_s1.json", 10)
    _write_file(sessions / "console" / "u1_cron--daily.json", 20)
    _write_file(sessions / "u1_sub--1.json", 30)
    _write_file(sessions / "u1_deleted.json", 40)
    _write_file(sessions / ".synced.json", 5)
    _write_file(tmp_path / "mem_session" / "dialog" / "a.jsonl", 50)
    _write_file(tmp_path / "tool_results" / "a.txt", 60)

    stores = _by_name(storage_report(tmp_path))

    conversations = stores["conversations"]
    assert conversations.files == 3
    assert {k: v["files"] for k, v in conversations.origins.items()} == {
        "chat": 1,
        "cron": 1,
        "unregistered": 1,
    }
    assert (
        conversations.live_bytes + conversations.reclaimable_bytes
        == conversations.bytes
    )
    assert (stores["sessions"].files, stores["sessions"].bytes) == (5, 105)
    assert {k: v["bytes"] for k, v in stores["sessions"].origins.items()} == {
        "chat": 10,
        "cron": 20,
        "subagent": 30,
        "unregistered": 40,
    }
    assert stores["sessions"].reclaimable_bytes is None
    assert stores["memory_dialog"].bytes == 50
    assert stores["tool_results"].bytes == 60
    assert not any(store.errors for store in stores.values())


def test_report_of_empty_workspace_creates_nothing(tmp_path):
    stores = storage_report(tmp_path)
    assert all(store.files == store.bytes == 0 for store in stores)
    assert not list(tmp_path.iterdir())


def test_unreadable_registry_does_not_mark_files_unregistered(tmp_path):
    (tmp_path / "chats.json").write_text("{broken", encoding="utf-8")
    _write_file(tmp_path / "sessions" / "u1_s1.json", 10)
    sessions = _by_name(storage_report(tmp_path))["sessions"]
    assert sessions.bytes == 10
    assert not sessions.origins
    assert "chats.json is unreadable" in sessions.errors[0]


def test_unreadable_database_still_counts_its_size(tmp_path):
    _write_file(tmp_path / "transcripts" / "broken.db", 5000)
    store = _by_name(storage_report(tmp_path))["conversations"]
    assert (store.files, store.bytes) == (1, 5000)
    assert store.live_bytes is None
    assert store.errors[0].startswith("broken.db: ")
