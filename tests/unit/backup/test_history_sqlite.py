# -*- coding: utf-8 -*-
"""SQLite consistency guarantees for instance backup and restore."""

# pylint: disable=protected-access
from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwenpaw.agents.context.scroll.history import HistoryStore
from qwenpaw.agents.context.types import LogEntry
from qwenpaw.backup._ops import restore
from qwenpaw.backup._ops.create_helpers import (
    add_agent_workspaces,
    add_files_to_zip,
)
from qwenpaw.backup.models import (
    BackupMeta,
    BackupScope,
    BackupValidationError,
)
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog


def _agent_json(db_filename: str = "history.db") -> str:
    return json.dumps(
        {
            "running": {
                "light_context_config": {
                    "scroll_config": {"db_filename": db_filename},
                },
            },
        },
    )


def test_workspace_backup_uses_verified_history_snapshot(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    db_path = tmp_path / f"external.db"
    workspace.mkdir()
    live_config = _agent_json(str(db_path))
    (workspace / f"agent.json").write_text(live_config, encoding=f"utf-8")
    (workspace / f"history.db").write_bytes(b"unrelated file")
    store = HistoryStore(db_path)
    store.append(
        session_id="session",
        agent_id="agent",
        dedup_key="one",
        entry=LogEntry(kind="model_turn", content="durable row"),
    )
    assert Path(str(db_path) + "-wal").exists()

    archive_path = tmp_path / "backup.zip"
    try:
        with zipfile.ZipFile(
            archive_path,
            "w",
            zipfile.ZIP_DEFLATED,
        ) as zf:
            assert add_agent_workspaces(
                zf,
                [
                    (
                        "agent",
                        SimpleNamespace(workspace_dir=str(workspace)),
                    ),
                ],
            )
    finally:
        store.close()

    with zipfile.ZipFile(archive_path, "r") as zf:
        names = set(zf.namelist())
        db_entry = f"data/workspaces/agent/history-1.db"
        archived_config = json.loads(
            zf.read(f"data/workspaces/agent/agent.json"),
        )
        assert (
            archived_config[f"running"][f"light_context_config"][
                f"scroll_config"
            ][f"db_filename"]
            == f"history-1.db"
        )
        assert (workspace / f"agent.json").read_text(
            encoding=f"utf-8",
        ) == live_config
        assert (
            zf.read(f"data/workspaces/agent/history.db") == b"unrelated file"
        )
        destination = tmp_path / f"restored-workspace"
        restore._stage_agents(
            zf,
            [f"agent"],
            {f"agent"},
            {f"agent": (destination, True)},
            [],
            {},
            [],
        )
        assert db_entry in names
        assert db_entry + "-wal" not in names
        assert db_entry + "-shm" not in names
        restored = (
            destination.with_name(f"{destination.name}.restore_tmp")
            / f"history-1.db"
        )

    conn = sqlite3.connect(restored)
    try:
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert (
            conn.execute(
                "SELECT content FROM conversation_history",
            ).fetchone()[0]
            == "durable row"
        )
    finally:
        conn.close()


def test_workspace_backup_fails_when_history_is_invalid(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "agent.json").write_text(
        _agent_json(),
        encoding="utf-8",
    )
    (workspace / "history.db").write_bytes(b"not sqlite")

    with zipfile.ZipFile(io.BytesIO(), "w") as zf:
        with pytest.raises(sqlite3.DatabaseError):
            add_agent_workspaces(
                zf,
                [
                    (
                        "agent",
                        SimpleNamespace(workspace_dir=str(workspace)),
                    ),
                ],
            )


def test_workspace_backup_after_migration_marker(tmp_path):
    workspace = tmp_path / "workspace"
    catalog = TranscriptCatalog(workspace)
    identity = dict(session_id="session", user_id="user", channel="console")
    catalog.record_legacy_migration(**identity)
    catalog.close()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        assert add_agent_workspaces(
            archive,
            [("agent", SimpleNamespace(workspace_dir=workspace))],
        )
    buffer.seek(0)
    destination = tmp_path / "restored"
    with zipfile.ZipFile(buffer) as archive:
        restore._stage_agents(
            archive,
            ["agent"],
            {"agent"},
            {"agent": (destination, True)},
            [],
            {},
            [],
        )
    restored = TranscriptCatalog(
        destination.with_name(f"{destination.name}.restore_tmp"),
    )
    try:
        assert restored.has_incomplete_legacy_migration(**identity)
        assert restored.get_page(**identity) is None
        restored.record_legacy_migration(**identity, complete=True)
        assert not restored.has_incomplete_legacy_migration(**identity)
        assert restored.get_page(**identity) is not None
    finally:
        restored.close()


@pytest.mark.parametrize("user_id", ["user", ""])
@pytest.mark.parametrize("channel", ["console", ""])
def test_workspace_backup_after_migration_registration_interruption(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    user_id: str,
    channel: str,
) -> None:
    workspace = tmp_path / "workspace"
    catalog = TranscriptCatalog(workspace)
    identity = dict(session_id="session", user_id=user_id, channel=channel)
    original = TranscriptStore.record_legacy_migration

    def interrupt_migration(self, **_kwargs) -> bool:
        raise RuntimeError("migration interrupted before marker")

    monkeypatch.setattr(
        TranscriptStore,
        "record_legacy_migration",
        interrupt_migration,
    )
    with pytest.raises(RuntimeError, match="before marker"):
        catalog.record_legacy_migration(**identity)
    assert not list((workspace / "transcripts").glob("*.db"))
    catalog.close()

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        assert add_agent_workspaces(
            archive,
            [("agent", SimpleNamespace(workspace_dir=workspace))],
        )

    monkeypatch.setattr(TranscriptStore, "record_legacy_migration", original)
    reopened = TranscriptCatalog(workspace)
    try:
        reopened.record_legacy_migration(**identity)
        assert reopened.has_incomplete_legacy_migration(**identity)
    finally:
        reopened.close()


def test_workspace_backup_rejects_unowned_transcript_database(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    catalog = TranscriptCatalog(workspace, recover_on_open=False)
    catalog.close()
    database = workspace / "transcripts" / "orphan.db"
    store = TranscriptStore(database, storage_id="orphan")
    store.write_runtime_state(
        session_id="session",
        user_id="user",
        channel="console",
        state={"agent": {"saved": True}},
    )
    store.close()

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        with pytest.raises(RuntimeError, match="unowned transcript"):
            add_agent_workspaces(
                archive,
                [("agent", SimpleNamespace(workspace_dir=workspace))],
            )


def test_workspace_backup_rejects_pending_deletion(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    catalog = TranscriptCatalog(workspace)
    catalog.begin_deletion_operation(["chat"], [])
    catalog.close()

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        with pytest.raises(RuntimeError, match="cleanup is pending"):
            add_agent_workspaces(
                archive,
                [("agent", SimpleNamespace(workspace_dir=workspace))],
            )


def test_workspace_backup_rejects_staged_deletion(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    catalog = TranscriptCatalog(workspace)
    identity = dict(session_id="session", user_id="user", channel="console")
    catalog.start_turn(**identity, turn_id="turn")
    catalog.finish_turn(
        session_id="session",
        turn_id="turn",
        status="completed",
    )
    deletion = catalog.stage_session_deletion(**identity)
    assert deletion is not None
    catalog.close()

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        with pytest.raises(RuntimeError, match="cleanup is pending"):
            add_agent_workspaces(
                archive,
                [("agent", SimpleNamespace(workspace_dir=workspace))],
            )


def test_workspace_backup_snapshots_live_conversation_databases(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    path = workspace / "transcripts" / "storage.db"
    store = TranscriptStore(path, storage_id="storage")
    store.write_runtime_state(
        session_id="session",
        user_id="user",
        channel="console",
        state={"agent": {"saved": True}},
    )
    buffer = io.BytesIO()
    try:
        with zipfile.ZipFile(buffer, "w") as archive:
            assert add_agent_workspaces(
                archive,
                [("agent", SimpleNamespace(workspace_dir=str(workspace)))],
            )
    finally:
        store.close()

    buffer.seek(0)
    with zipfile.ZipFile(buffer) as archive:
        payload = archive.read(
            "data/workspaces/agent/transcripts/storage.db",
        )
        assert not any(
            name.endswith(("-wal", "-shm")) for name in archive.namelist()
        )
    restored = tmp_path / "conversation.db"
    restored.write_bytes(payload)
    reopened = TranscriptStore(restored, storage_id="storage")
    try:
        snapshot = reopened.read_runtime_state(
            session_id="session",
            user_id="user",
            channel="console",
        )
        assert snapshot is not None
        assert snapshot.state == {"agent": {"saved": True}}
    finally:
        reopened.close()


def test_restore_rejects_invalid_history_before_commit(
    tmp_path: Path,
) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(
            "data/workspaces/agent/agent.json",
            _agent_json(),
        )
        zf.writestr(
            "data/workspaces/agent/history.db",
            b"not sqlite",
        )
    buffer.seek(0)

    destination = tmp_path / "workspace"
    staged_dirs: list[Path] = []
    with zipfile.ZipFile(buffer, "r") as zf:
        with pytest.raises(BackupValidationError) as exc_info:
            restore._stage_agents(
                zf,
                ["agent"],
                {"agent"},
                {"agent": (destination, True)},
                staged_dirs,
                {},
                [],
            )

    assert exc_info.value.code == "history_database_invalid"
    assert not staged_dirs
    assert not destination.with_name(
        destination.name + ".restore_tmp",
    ).exists()


def test_restore_rejects_history_path_escape_before_commit(
    tmp_path: Path,
) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(
            "data/workspaces/agent/agent.json",
            _agent_json("../history.db"),
        )
    buffer.seek(0)

    destination = tmp_path / "workspace"
    staged_dirs: list[Path] = []
    with zipfile.ZipFile(buffer, "r") as zf:
        with pytest.raises(BackupValidationError) as exc_info:
            restore._stage_agents(
                zf,
                ["agent"],
                {"agent"},
                {"agent": (destination, True)},
                staged_dirs,
                {},
                [],
            )

    assert exc_info.value.code == "history_database_path_invalid"
    assert not staged_dirs
    assert not destination.with_name(
        destination.name + ".restore_tmp",
    ).exists()


@pytest.mark.parametrize(
    "change",
    ["delete", "create", "chats", "catalog", "identity"],
)
def test_workspace_backup_rejects_concurrent_conversation_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Never publish a backup with a missing or unsnapshotted session DB."""
    from qwenpaw.backup._ops import create_helpers

    workspace = tmp_path / "workspace"
    catalog = TranscriptCatalog(workspace)
    identity = dict(session_id="session", user_id="user", channel="console")
    catalog.write_runtime_state(**identity, state={})
    storage_id = catalog.storage_id_for(**identity)
    path = workspace / "transcripts" / (storage_id + ".db")
    catalog.close()
    (workspace / "chats.json").write_text(
        json.dumps({"chats": [{**identity, "storage_id": storage_id}]}),
        encoding="utf-8",
    )
    original = create_helpers.stage_workspace_files

    def change_during_snapshot(entries, staging, stop_event):
        if change == "delete":
            path.unlink()
        if change == "identity":
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute(
                    "UPDATE transcript_sessions SET user_id = 'wrong'",
                )
        result = original(entries, staging, stop_event)
        if change == "create":
            created = TranscriptStore(path.with_name("new.db"))
            created.close()
        elif change == "catalog":
            catalog_path = workspace / "transcript_catalog.db"
            with closing(sqlite3.connect(catalog_path)) as db, db:
                db.execute("DELETE FROM transcript_files")
        elif change == "chats":
            (workspace / "chats.json").write_text(
                '{"chats": []}',
                encoding="utf-8",
            )
        return result

    monkeypatch.setattr(
        create_helpers,
        "stage_workspace_files",
        change_during_snapshot,
    )
    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        with pytest.raises((sqlite3.OperationalError, RuntimeError)):
            add_agent_workspaces(
                archive,
                [("agent", SimpleNamespace(workspace_dir=str(workspace)))],
            )
    if change == "delete":
        assert not path.exists()


@pytest.mark.parametrize("external_history", [False, True])
def test_backup_without_history_skips_invalid_databases_and_keeps_workspace(
    tmp_path: Path,
    external_history: bool,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    history_db = (
        tmp_path / "external.db"
        if external_history
        else workspace / "scroll" / "custom.db"
    )
    filename = (
        str(history_db)
        if external_history
        else history_db.relative_to(workspace).as_posix()
    )
    config = json.loads(_agent_json(filename))
    config["running"]["light_context_config"]["dialog_path"] = "project/dialog"
    live_config = json.dumps(config)
    (workspace / "agent.json").write_text(live_config, encoding="utf-8")
    files = {
        "SOUL.md": b"persona",
        "memory/daily.md": b"memory",
        "project/sessions/reference.txt": b"workspace files",
        "project/dialog/notes.jsonl": b"user file",
        "project/dialog/2026-12-13.jsonl": b"offloaded messages",
        "sessions/legacy.json": b"legacy session",
        "transcripts/.deleting-one.db": b"pending transcript deletion",
        "transcript_catalog.db": b"invalid SQLite database",
        "transcript_catalog.db-wal": b"WAL",
        "transcript_catalog.db-shm": b"SHM",
        "transcript_catalog.db-journal": b"journal",
        "chats.json": b"invalid chat index",
        "chats.json.one.recovery.bak": b"chat index copy",
        "checkpoints/shadow.git/objects/one": b"checkpointed session",
    }
    for relative, content in files.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    history_db.parent.mkdir(parents=True, exist_ok=True)
    history_db.write_bytes(b"invalid Scroll history database")
    for suffix in ("-wal", "-shm", "-journal"):
        history_db.with_name(history_db.name + suffix).write_bytes(b"sidecar")

    scope = BackupScope(
        include_session_history=False,
        include_global_config=False,
        include_skill_pool=False,
    )
    archive_path = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive_path, "w") as zf:
        assert add_files_to_zip(
            zf,
            BackupMeta(name="Without conversation history", scope=scope),
            valid_agents=[
                ("agent", SimpleNamespace(workspace_dir=workspace)),
            ],
        ) == ["agent"]

    prefix = "data/workspaces/agent/"
    destination = tmp_path / "restored"
    with zipfile.ZipFile(archive_path) as zf:
        kept = [
            "SOUL.md",
            "memory/daily.md",
            "project/sessions/reference.txt",
            "project/dialog/notes.jsonl",
        ]
        assert set(zf.namelist()) == {
            f"{prefix}{name}" for name in ["agent.json", *kept]
        }
        for name in kept:
            assert zf.read(f"{prefix}{name}") == files[name]
        restore._stage_agents(
            zf,
            ["agent"],
            {"agent"},
            {"agent": (destination, True)},
            [],
            {},
            [],
        )

    restored = destination.with_name(f"{destination.name}.restore_tmp")
    assert (restored / "SOUL.md").read_bytes() == b"persona"
    assert (workspace / "agent.json").read_text(
        encoding="utf-8",
    ) == live_config
    assert history_db.read_bytes() == b"invalid Scroll history database"
