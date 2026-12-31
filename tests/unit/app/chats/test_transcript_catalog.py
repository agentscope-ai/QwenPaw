# -*- coding: utf-8 -*-
"""Tests for catalog-routed per-session transcript databases."""

from __future__ import annotations

import concurrent.futures
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest
from jsonschema import ValidationError, validate

from qwenpaw.app.chats import transcript_schema
from qwenpaw.app.chats.provider_migration import _record_matches, _signature
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.agents.context.scroll.history import HistoryStore
from qwenpaw.agents.context.types import LogEntry
from qwenpaw.runtime.backends.history_reader import (
    HistoryReadArguments,
    chat_record_reader,
    chat_record_tool,
)
from qwenpaw.schemas import Message, TextContent
from tests.unit.app.harness_chat import HarnessChat


def _message(message_id: str, text: str) -> Message:
    return Message(
        id=message_id,
        role="user",
        content=[TextContent(text=text)],
    ).completed()


def _start(catalog: TranscriptCatalog, session_id: str) -> None:
    catalog.start_turn(
        session_id=session_id,
        user_id="user-1",
        channel="console",
        turn_id=f"turn-{session_id}",
    )


def _upsert(catalog: TranscriptCatalog, session_id: str) -> None:
    catalog.upsert_message(
        session_id=session_id,
        turn_id=f"turn-{session_id}",
        message=_message(f"message-{session_id}", session_id),
        ordinal=0,
    )


def _finish(catalog: TranscriptCatalog, session_id: str) -> None:
    catalog.finish_turn(
        session_id=session_id,
        turn_id=f"turn-{session_id}",
        status="completed",
    )


@pytest.mark.parametrize("interruption", ["none", "sidecar", "journal"])
def test_reset_migration_waits_for_readers_and_retries(
    tmp_path,
    monkeypatch,
    interruption,
):
    """Drain old readers, preserve identity, and resume partial removal."""
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="session", user_id="user", channel="console")
    catalog.record_legacy_migration(**identity)
    row = catalog._catalog_row(**identity)
    path = catalog._store_path(row["storage_id"])
    original = Path.unlink
    failed = False

    def interrupted_unlink(target, *args, **kwargs):
        nonlocal failed
        suffix = "-wal" if interruption == "sidecar" else "-journal"
        if (
            interruption != "none"
            and not failed
            and str(target).endswith(
                suffix,
            )
        ):
            failed = True
            raise OSError("injected removal interruption")
        return original(target, *args, **kwargs)

    entered = threading.Event()
    release = threading.Event()

    def reader():
        with catalog._lease(**identity, create=False):
            entered.set()
            assert release.wait(5)

    try:
        with concurrent.futures.ThreadPoolExecutor() as pool:
            read = pool.submit(reader)
            assert entered.wait(5)
            monkeypatch.setattr(Path, "unlink", interrupted_unlink)
            reset = pool.submit(catalog.reset_incomplete_migration, **identity)
            release.set()
            read.result(timeout=5)
            if interruption == "none":
                assert reset.result(timeout=5)
            else:
                with pytest.raises(OSError, match="injected"):
                    reset.result(timeout=5)
                assert not path.exists()
                assert catalog.reset_incomplete_migration(**identity)
        assert (
            catalog._catalog_row(**identity)["storage_id"] == row["storage_id"]
        )
        assert catalog.has_incomplete_legacy_migration(**identity)
    finally:
        release.set()
        catalog.close()


def test_missing_migration_database_is_detected_without_recreation(tmp_path):
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="session", user_id="user", channel="console")
    catalog.record_legacy_migration(**identity)
    path = catalog._store_path(catalog._catalog_row(**identity)["storage_id"])
    path.unlink()
    try:
        assert catalog.has_incomplete_legacy_migration(**identity)
        assert not path.exists()
    finally:
        catalog.close()


def test_reset_unregistered_import_uses_chat_storage_identity(tmp_path):
    chat = ChatSpec(
        id="chat",
        session_id="session",
        user_id="user",
        channel="console",
    )
    (tmp_path / "chats.json").write_text(
        json.dumps(
            {
                "chats": [chat.model_dump(mode="json")],
            },
        ),
    )
    identity = dict(session_id="session", user_id="user", channel="console")
    catalog = TranscriptCatalog(tmp_path)
    try:
        catalog.record_legacy_migration(**identity)
        with catalog._conn:
            catalog._conn.execute("DELETE FROM transcript_files")
        assert catalog.reset_incomplete_migration(**identity)
        assert catalog._catalog_row(**identity)["storage_id"] == "chat"
        assert catalog.has_incomplete_legacy_migration(**identity)
    finally:
        catalog.close()


@pytest.mark.parametrize("invalid_database", ["schema", "corrupt"])
def test_catalog_initialization_failure_closes_connection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    invalid_database: str,
) -> None:
    path = tmp_path / "transcript_catalog.db"
    if invalid_database == "schema":
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("CREATE TABLE transcript_files (value TEXT)")
    else:
        path.write_bytes(b"not a SQLite database")
    connect = sqlite3.connect
    connections: list[sqlite3.Connection] = []

    def track_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", track_connect)
    expected = (
        ValueError if invalid_database == "schema" else sqlite3.DatabaseError
    )
    try:
        with pytest.raises(expected):
            TranscriptCatalog(tmp_path)
        assert len(connections) == 1
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connections[0].execute("SELECT 1")
    finally:
        for connection in connections:
            connection.close()


def test_catalog_preserves_newer_database(tmp_path: Path) -> None:
    path = tmp_path / "transcript_catalog.db"
    TranscriptCatalog(tmp_path).close()
    with closing(sqlite3.connect(path)) as connection, connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (1,)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA user_version=2")

    with pytest.raises(ValueError, match="unsupported transcript catalog"):
        TranscriptCatalog(tmp_path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (2,)
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)


@pytest.mark.parametrize("legacy", [False, True])
def test_catalog_recovers_pristine_database_after_interrupted_registration(
    tmp_path: Path,
    legacy: bool,
) -> None:
    storage_id = "11111111-1111-4111-8111-111111111111"
    chat = ChatSpec(
        storage_id=storage_id,
        session_id="interrupted",
        user_id="user-1",
        channel="console",
    )
    (tmp_path / "chats.json").write_text(
        json.dumps(
            {"version": 1, "chats": [chat.model_dump(mode="json")]},
        ),
        encoding="utf-8",
    )
    database = tmp_path / "transcripts" / f"{storage_id}.db"
    TranscriptStore(database, storage_id=storage_id).close()
    if legacy:
        TranscriptCatalog(tmp_path).close()
        row = dict(id=storage_id, session_id="interrupted", user_id="user-1")
        (tmp_path / "chats.json").write_text(json.dumps({"chats": [row]}))

    catalog = TranscriptCatalog(tmp_path)
    catalog.recover_startup_state()
    try:
        assert (
            catalog.storage_id_for(
                session_id="interrupted",
                user_id="user-1",
                channel="console",
            )
            == storage_id
        )
        _start(catalog, "interrupted")
        _finish(catalog, "interrupted")
    finally:
        catalog.close()

    reopened = TranscriptCatalog(tmp_path)
    try:
        assert reopened.has_session(
            session_id="interrupted",
            user_id="user-1",
            channel="console",
        )
    finally:
        reopened.close()


def test_catalog_rejects_unregistered_database_with_another_identity(
    tmp_path: Path,
) -> None:
    storage_id = "22222222-2222-4222-8222-222222222222"
    chat = ChatSpec(
        storage_id=storage_id,
        session_id="requested",
        user_id="user-1",
        channel="console",
    )
    (tmp_path / "chats.json").write_text(
        json.dumps(
            {"version": 1, "chats": [chat.model_dump(mode="json")]},
        ),
        encoding="utf-8",
    )
    database = tmp_path / "transcripts" / f"{storage_id}.db"
    other = TranscriptStore(database, storage_id=storage_id)
    other.start_turn(
        session_id="other",
        user_id="user-2",
        channel="console",
        turn_id="other-turn",
    )
    other.close()

    with pytest.raises(ValueError, match="chat database identity mismatch"):
        TranscriptCatalog(tmp_path)

    preserved = TranscriptStore(database, storage_id=storage_id, create=False)
    try:
        assert preserved.has_session(
            session_id="other",
            user_id="user-2",
            channel="console",
        )
    finally:
        preserved.close()


@pytest.mark.parametrize("chat_id", ["same", "different", None])
def test_restart_with_missing_legacy_database(tmp_path, chat_id):
    missing = dict(session_id="missing", user_id="user-1", channel="console")
    healthy = dict(missing, session_id="healthy")
    with closing(TranscriptCatalog(tmp_path)) as store:
        _start(store, "missing")
        _finish(store, "missing")
        _start(store, "healthy")
        _upsert(store, "healthy")
        _finish(store, "healthy")
        storage = store.storage_id_for(**missing)
        path = store._store_path(storage)
    path.rename(tmp_path / "saved.db")
    chat = missing.copy()
    if chat_id:
        chat["id"] = storage if chat_id == "same" else chat_id
    index = tmp_path / "chats.json"
    index.write_text(json.dumps({"chats": [chat, healthy]}), encoding="utf-8")

    expected_id = chat.get("id")
    for _ in range(2):
        with closing(TranscriptCatalog(tmp_path)) as store:
            assert store.storage_id_for(**missing) == storage
            assert not path.exists()
            page = store.get_page(**healthy)
            assert [m.id for m in page.messages] == ["message-healthy"]
        saved = json.loads(index.read_bytes())["chats"][0]
        assert saved["storage_id"] == storage
        expected_id = expected_id or saved["id"]
        assert saved["id"] == expected_id


def test_routes_sessions_to_storage_id_databases(tmp_path: Path) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "session/one")
    _start(catalog, "session-two")
    _upsert(catalog, "session/one")
    _upsert(catalog, "session-two")

    files = sorted((tmp_path / "transcripts").glob("*.db"))
    assert len(files) == 2
    assert all("session" not in path.name for path in files)
    assert all(len(path.stem) == 36 for path in files)

    first = catalog.get_page(
        session_id="session/one",
        user_id="user-1",
        channel="console",
    )
    second = catalog.get_page(
        session_id="session-two",
        user_id="user-1",
        channel="console",
    )
    assert first is not None
    assert second is not None
    assert [message.id for message in first.messages] == [
        "message-session/one",
    ]
    assert [message.id for message in second.messages] == [
        "message-session-two",
    ]
    catalog.close()


def test_catalog_rebuilds_direct_path_and_allows_shared_session_id(
    tmp_path: Path,
) -> None:
    storage_id = "11111111-1111-4111-8111-111111111111"
    chat = ChatSpec(
        storage_id=storage_id,
        session_id="shared-group",
        user_id="user-a",
        channel="feishu",
    )
    chat_b = ChatSpec(
        storage_id="22222222-2222-4222-8222-222222222222",
        session_id="shared-group",
        user_id="user-b",
        channel="feishu",
    )
    (tmp_path / "chats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "chats": [
                    chat.model_dump(mode="json"),
                    chat_b.model_dump(mode="json"),
                ],
            },
        ),
        encoding="utf-8",
    )
    catalog = TranscriptCatalog(tmp_path)
    catalog.start_turn(
        session_id="shared-group",
        user_id="user-a",
        channel="feishu",
        turn_id="turn-a",
    )
    catalog.start_turn(
        session_id="shared-group",
        user_id="user-b",
        channel="feishu",
        turn_id="turn-b",
    )
    with pytest.raises(ValueError, match="ambiguous"):
        catalog.finish_turn(
            session_id="shared-group",
            turn_id="turn-a",
            status="completed",
        )
    catalog.finish_turn(
        session_id="shared-group",
        user_id="user-a",
        channel="feishu",
        turn_id="turn-a",
        status="completed",
    )
    catalog.finish_turn(
        session_id="shared-group",
        user_id="user-b",
        channel="feishu",
        turn_id="turn-b",
        status="completed",
    )
    assert (tmp_path / "transcripts" / f"{storage_id}.db").is_file()
    catalog.close()

    chats_path = tmp_path / "chats.json"
    original = chats_path.read_bytes()
    raw = json.loads(original)
    raw["chats"][0].pop("storage_id")
    raw["chats"][1]["storage_id"] = "33333333-3333-4333-8333-333333333333"
    chats_path.write_text(json.dumps(raw), encoding="utf-8")
    damaged = chats_path.read_bytes()
    reopened = TranscriptCatalog(tmp_path)
    reopened.close()
    restored = json.loads(chats_path.read_text())
    assert restored["chats"] == json.loads(original)["chats"]
    backups = list(tmp_path.glob("chats.json.*.recovery.bak"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == damaged
    reopened = TranscriptCatalog(tmp_path)
    reopened.close()
    assert list(tmp_path.glob("chats.json.*.recovery.bak")) == backups

    conflicting = (
        tmp_path / "transcripts" / ("33333333-3333-4333-8333-333333333333.db")
    )
    conflicting.write_bytes(b"preserve conflicting database")
    chats_path.write_bytes(damaged)
    with pytest.raises(ValueError, match="conflicting chat databases"):
        TranscriptCatalog(tmp_path)
    assert chats_path.read_bytes() == damaged
    assert conflicting.read_bytes() == b"preserve conflicting database"
    conflicting.unlink()
    chats_path.write_bytes(original)

    (tmp_path / "transcript_catalog.db").unlink()
    reopened = TranscriptCatalog(tmp_path)
    try:
        assert reopened.has_session(
            session_id="shared-group",
            user_id="user-a",
            channel="feishu",
        )
        assert reopened.has_session(
            session_id="shared-group",
            user_id="user-b",
            channel="feishu",
        )
    finally:
        reopened.close()


def test_different_sessions_do_not_share_a_writer_lock(tmp_path: Path) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "session-a")
    _start(catalog, "session-b")
    entered = threading.Event()
    release = threading.Event()

    def hold_first_writer() -> None:
        with catalog._lease(  # pylint: disable=protected-access
            session_id="session-a",
            user_id="user-1",
            channel="console",
            create=False,
        ) as handle:
            assert handle is not None
            # pylint: disable-next=protected-access
            with handle.store._transaction():
                entered.set()
                assert release.wait(timeout=5)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(hold_first_writer)
        assert entered.wait(timeout=5)
        second = executor.submit(_upsert, catalog, "session-b")
        second.result(timeout=2)
        release.set()
        first.result(timeout=5)
    catalog.close()


def test_idle_handles_close_without_losing_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "session-a")
    row = catalog._resolve_catalog_row(  # pylint: disable=protected-access
        session_id="session-a",
    )
    storage_id = str(row["storage_id"])
    handle = catalog._handles[storage_id]  # pylint: disable=protected-access
    _upsert(catalog, "session-a")
    assert (
        catalog._handles[storage_id] is handle
    )  # pylint: disable=protected-access
    _finish(catalog, "session-a")
    assert not catalog._handles  # pylint: disable=protected-access
    monkeypatch.setattr(
        transcript_schema,
        "SCHEMA",
        "INVALID SQL: existing store must not recreate its schema",
    )
    page = catalog.get_page(
        session_id="session-a",
        user_id="user-1",
        channel="console",
    )
    assert page is not None
    assert [message.id for message in page.messages] == ["message-session-a"]
    assert not catalog._handles  # pylint: disable=protected-access
    catalog.close()


def test_reopen_cancels_orphaned_running_turn(tmp_path: Path) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "session-a")
    _upsert(catalog, "session-a")
    catalog.upsert_message(
        session_id="session-a",
        turn_id="turn-session-a",
        message=Message(
            id="assistant-session-a",
            role="assistant",
            content=[TextContent(text="partial reply")],
        ).completed(),
        ordinal=1,
    )
    catalog.close()

    reopened = TranscriptCatalog(tmp_path)
    page = reopened.get_page(
        session_id="session-a",
        user_id="user-1",
        channel="console",
    )

    assert page is not None
    assert [message.id for message in page.messages] == [
        "message-session-a",
        "assistant-session-a",
    ]
    assert page.messages[0].metadata is not None
    assert page.messages[0].metadata["qwenpaw_turn_state"]["status"] == (
        "canceled"
    )
    reopened.close()


def test_reopen_closes_store_when_orphan_recovery_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = dict(
        session_id="session-a",
        user_id="user-1",
        channel="console",
    )
    with closing(TranscriptCatalog(tmp_path)) as catalog:
        _start(catalog, "session-a")
        _upsert(catalog, "session-a")
        storage_id = catalog.storage_id_for(**identity)
    database = tmp_path / "transcripts" / f"{storage_id}.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "CREATE TRIGGER block_orphan_recovery "
            "BEFORE UPDATE OF status ON transcript_turns "
            "BEGIN SELECT RAISE(ABORT, 'recovery write failed'); END",
        )

    opened: list[TranscriptStore] = []
    original_init = TranscriptStore.__init__

    def capture_init(store, *args, **kwargs):
        original_init(store, *args, **kwargs)
        opened.append(store)

    monkeypatch.setattr(TranscriptStore, "__init__", capture_init)
    try:
        with closing(TranscriptCatalog(tmp_path)) as reopened:
            with pytest.raises(
                sqlite3.IntegrityError,
                match="recovery write failed",
            ):
                reopened.get_page(**identity)
            assert len(opened) == 1
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                opened[0].recover_running_turns()

            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute("DROP TRIGGER block_orphan_recovery")
            page = reopened.get_page(**identity)
            assert page is not None
            assert [message.id for message in page.messages] == [
                "message-session-a",
            ]
            metadata = page.messages[0].metadata
            assert metadata is not None
            assert metadata["qwenpaw_turn_state"]["status"] == "canceled"
    finally:
        for store in opened:
            store.close()


def test_read_only_catalog_does_not_recover_running_turn(
    tmp_path: Path,
) -> None:
    writer = TranscriptCatalog(tmp_path)
    _start(writer, "session-a")
    _upsert(writer, "session-a")
    writer.upsert_message(
        session_id="session-a",
        turn_id="turn-session-a",
        message=Message(
            id="assistant-session-a",
            role="assistant",
            content=[TextContent(text="partial reply")],
        ).completed(),
        ordinal=1,
    )

    reader = TranscriptCatalog(
        tmp_path,
        recover_orphaned_turns=False,
        recover_on_open=False,
    )
    page = reader.get_page(
        session_id="session-a",
        user_id="user-1",
        channel="console",
    )

    assert page is not None
    assert [message.id for message in page.messages] == [
        "message-session-a",
    ]
    reader.close()
    writer.finish_turn(
        session_id="session-a",
        turn_id="turn-session-a",
        status="cancelled",
    )
    writer.close()


def test_delete_waits_for_active_lease(tmp_path: Path) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "session-a")
    entered = threading.Event()
    delete_started = threading.Event()
    release = threading.Event()

    def hold_lease() -> None:
        with catalog._lease(  # pylint: disable=protected-access
            session_id="session-a",
            user_id="user-1",
            channel="console",
            create=False,
        ):
            entered.set()
            assert release.wait(timeout=5)

    def delete_session() -> bool:
        delete_started.set()
        return catalog.delete_session("session-a")

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        lease = executor.submit(hold_lease)
        assert entered.wait(timeout=5)
        deletion = executor.submit(delete_session)
        assert delete_started.wait(timeout=5)
        with pytest.raises(concurrent.futures.TimeoutError):
            deletion.result(timeout=0.1)
        release.set()
        lease.result(timeout=5)
        assert deletion.result(timeout=5) is True

    assert (
        catalog.get_page(
            session_id="session-a",
            user_id="user-1",
            channel="console",
        )
        is None
    )
    assert catalog.delete_session("session-a") is False
    catalog.close()


def test_delete_restores_session_when_staged_unlink_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "session-a")
    _finish(catalog, "session-a")
    database = next((tmp_path / "transcripts").glob("*.db"))
    unlink = Path.unlink
    failed = False

    def fail_once(path: Path, *args, **kwargs) -> None:
        nonlocal failed
        if path.name == f".deleting-{database.name}" and not failed:
            failed = True
            raise OSError("database is busy")
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_once)
    with pytest.raises(OSError, match="database is busy"):
        catalog.delete_session("session-a", "user-1", "console")
    assert catalog.has_session(
        session_id="session-a",
        user_id="user-1",
        channel="console",
    )
    assert database.exists()
    assert not list((tmp_path / "transcripts").glob(".deleting-*.db"))
    assert catalog.delete_session("session-a", "user-1", "console")
    catalog.close()


def test_delete_restores_database_when_catalog_commit_fails(
    tmp_path: Path,
) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "session-a")
    _upsert(catalog, "session-a")
    _finish(catalog, "session-a")
    database = next((tmp_path / "transcripts").glob("*.db"))

    def deny_catalog_delete(
        action: int,
        table: str | None,
        _column: str | None,
        _database: str | None,
        _source: str | None,
    ) -> int:
        if action == sqlite3.SQLITE_DELETE and table == "transcript_files":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    catalog._conn.set_authorizer(  # pylint: disable=protected-access
        deny_catalog_delete,
    )
    try:
        with pytest.raises(sqlite3.DatabaseError):
            catalog.delete_session("session-a", "user-1", "console")
        assert database.exists()
        assert catalog.has_session(
            session_id="session-a",
            user_id="user-1",
            channel="console",
        )
    finally:
        catalog._conn.set_authorizer(None)  # pylint: disable=protected-access
        catalog.close()


def test_query_catalog_does_not_recover_active_staged_delete(
    tmp_path: Path,
) -> None:
    owner = TranscriptCatalog(tmp_path)
    _start(owner, "session-a")
    _upsert(owner, "session-a")
    _finish(owner, "session-a")
    storage_id = owner.storage_id_for(
        session_id="session-a",
        user_id="user-1",
        channel="console",
    )
    chat = ChatSpec(
        id="chat-a",
        storage_id=storage_id,
        session_id="session-a",
        user_id="user-1",
        channel="console",
    )
    (tmp_path / "chats.json").write_text(
        json.dumps(
            {"version": 1, "chats": [chat.model_dump(mode="json")]},
        ),
        encoding="utf-8",
    )
    deletion = owner.stage_session_deletion(
        "session-a",
        "user-1",
        "console",
    )
    assert deletion is not None

    reader = TranscriptCatalog(
        tmp_path,
        recover_orphaned_turns=False,
        recover_on_open=False,
    )
    try:
        assert all(staged.exists() for _original, staged in deletion.files)
        assert all(
            not original.exists() for original, _staged in deletion.files
        )
    finally:
        reader.close()
        owner.close()


@pytest.mark.parametrize("wrong_db", [False, True])
def test_refuse_unverified_legacy_channel(tmp_path, wrong_db):
    row = dict(session_id="shared", user_id="acp_user")
    with closing(TranscriptCatalog(tmp_path)) as store:
        store.write_runtime_state(**row, channel="", state={"acp": True})
        store.write_runtime_state(**row, channel="console", state={"ui": True})
        acp = store.storage_id_for(**row, channel="")
        console = store.storage_id_for(**row, channel="console")
        path = store._store_path(acp)
        source = store._store_path(console)
    if wrong_db:
        path.write_bytes(source.read_bytes())
    before = path.read_bytes()
    row["id"] = acp if wrong_db else "unknown"
    index = tmp_path / "chats.json"
    original = json.dumps({"chats": [row]})
    index.write_text(original)
    error = "database identity mismatch" if wrong_db else "ambiguous"
    with pytest.raises(ValueError, match=error):
        TranscriptCatalog(tmp_path)
    assert index.read_text() == original
    assert path.read_bytes() == before


def test_stale_catalog_preserves_staged_legacy_chat(tmp_path):
    identity = dict(session_id="a", user_id="user-1", channel="console")
    catalog = tmp_path / "transcript_catalog.db"
    with closing(TranscriptCatalog(tmp_path)) as store:
        _start(store, "a")
        _finish(store, "a")
    old = catalog.read_bytes()
    with closing(TranscriptCatalog(tmp_path)) as store:
        assert store.delete_session(**identity)
        _start(store, "a")
        _upsert(store, "a")
        _finish(store, "a")
        storage = store.storage_id_for(**identity)
        staged = store._staged_path(store._store_path(storage))
        assert store.stage_session_deletion(**identity)
    live = catalog.read_bytes()
    catalog.write_bytes(old)
    index = tmp_path / "chats.json"
    row = dict(id=storage, session_id="a", user_id="user-1")
    original = json.dumps({"chats": [row]})
    index.write_text(original)
    with pytest.raises(ValueError, match="conflicting chat databases"):
        TranscriptCatalog(tmp_path)
    assert staged.exists()
    assert index.read_text() == original
    catalog.write_bytes(live)
    with closing(TranscriptCatalog(tmp_path)) as store:
        assert [m.id for m in store.get_page(**identity).messages] == [
            "message-a",
        ]


@pytest.mark.parametrize(
    ("catalog_state", "expect_restored"),
    (
        ("deleted", False),
        ("retained", True),
        ("legacy", True),
        ("missing", True),
        ("invalid", True),
    ),
)
def test_restart_recovers_interrupted_staged_delete(
    tmp_path: Path,
    catalog_state: str,
    expect_restored: bool,
) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "session-a")
    _upsert(catalog, "session-a")
    _finish(catalog, "session-a")
    storage_id = catalog.storage_id_for(
        session_id="session-a",
        user_id="user-1",
        channel="console",
    )
    chats_path = tmp_path / "chats.json"
    if catalog_state == "retained":
        chat = ChatSpec(
            id="chat-a",
            storage_id=storage_id,
            session_id="session-a",
            user_id="user-1",
            channel="console",
        )
        chats_path.write_text(
            json.dumps(
                {"version": 1, "chats": [chat.model_dump(mode="json")]},
            ),
            encoding="utf-8",
        )
    elif catalog_state == "legacy":
        row = dict(id=storage_id, session_id="session-a", user_id="user-1")
        chats_path.write_text(json.dumps({"chats": [row]}))
    elif catalog_state == "deleted":
        chats_path.write_text(
            json.dumps({"version": 1, "chats": []}),
            encoding="utf-8",
        )
    deletion = catalog.stage_session_deletion(
        "session-a",
        "user-1",
        "console",
    )
    assert deletion is not None
    catalog.close()
    if catalog_state == "invalid":
        chats_path.write_text("{invalid", encoding="utf-8")

    recovered = TranscriptCatalog(tmp_path)
    recovered.recover_startup_state()
    try:
        page = recovered.get_page(
            session_id="session-a",
            user_id="user-1",
            channel="console",
        )
        if expect_restored:
            assert page is not None
            assert [message.id for message in page.messages] == [
                "message-session-a",
            ]
        else:
            assert page is None
            assert not list(
                (tmp_path / "transcripts").glob(".deleting-*.db"),
            )
    finally:
        recovered.close()


def test_failed_turn_write_releases_handle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "session-a")
    row = catalog._resolve_catalog_row(  # pylint: disable=protected-access
        session_id="session-a",
    )
    storage_id = str(row["storage_id"])
    handle = catalog._handles[storage_id]  # pylint: disable=protected-access

    def fail_write(**_kwargs) -> None:
        raise RuntimeError("write failed")

    monkeypatch.setattr(handle.store, "upsert_message", fail_write)
    with pytest.raises(RuntimeError, match="write failed"):
        _upsert(catalog, "session-a")

    assert not catalog._handles  # pylint: disable=protected-access
    catalog.close()


def test_clone_session_copies_completed_history_and_agent_runtime(
    tmp_path: Path,
) -> None:
    catalog = TranscriptCatalog(tmp_path)
    _start(catalog, "parent")
    _upsert(catalog, "parent")
    catalog.write_runtime_state(
        session_id="parent",
        user_id="user-1",
        channel="console",
        state={
            "agent": {"state": {"summary": "turn boundary"}},
            "mode_state": {"mission": {"active": True}},
        },
        turn_id="turn-parent",
    )
    source_id = catalog.storage_id_for(
        session_id="parent",
        user_id="user-1",
        channel="console",
    )
    history = HistoryStore(tmp_path / "transcripts" / (source_id + ".db"))
    history.append(
        session_id="parent",
        entry=LogEntry(kind="model_turn", content="recall before clone"),
        dedup_key="clone-recall",
    )
    history.close()
    _finish(catalog, "parent")
    # A clear made after the last turn, outside any turn.
    catalog.write_runtime_state(
        session_id="parent",
        user_id="user-1",
        channel="console",
        state={"agent": {"state": {"summary": "cleared"}}},
        reset_context=True,
    )
    catalog.replace_runtime_state(
        session_id="parent",
        user_id="user-1",
        channel="console",
        state={
            "agent": {"state": {"summary": "copied"}},
            "mode_state": {"mission": {"active": True}},
        },
        context_generation=3,
        current_usage={"usage": {"total_tokens": 12}},
    )
    catalog.start_turn(
        session_id="parent",
        user_id="user-1",
        channel="console",
        turn_id="running-turn",
    )
    catalog.upsert_message(
        session_id="parent",
        turn_id="running-turn",
        message=_message("running-message", "partial"),
        ordinal=0,
    )

    assert catalog.clone_session(
        source_session_id="parent",
        source_user_id="user-1",
        source_channel="console",
        target_session_id="child",
        target_user_id="user-1",
        target_channel="console",
    )

    page = catalog.get_page(
        session_id="child",
        user_id="user-1",
        channel="console",
    )
    assert page is not None
    assert [message.id for message in page.messages] == ["message-parent"]
    runtime = catalog.read_runtime_state(
        session_id="child",
        user_id="user-1",
        channel="console",
    )
    assert runtime is not None
    assert runtime.context_generation == 3
    assert runtime.state == {"agent": {"state": {"summary": "copied"}}}
    assert runtime.current_usage == {"usage": {"total_tokens": 12}}
    child_id = catalog.storage_id_for(
        session_id="child",
        user_id="user-1",
        channel="console",
    )
    child = TranscriptStore(tmp_path / "transcripts" / (child_id + ".db"))
    try:
        child.rebuild_projections()
        assert (
            child.get_page(
                session_id="child",
                user_id="user-1",
                channel="console",
            )
            == page
        )
        assert (
            child.read_runtime_state(
                session_id="child",
                user_id="user-1",
                channel="console",
            )
            == runtime
        )
    finally:
        child.close()
    child_path = tmp_path / "transcripts" / (child_id + ".db")
    with closing(sqlite3.connect(child_path)) as connection, connection:
        assert connection.execute(
            "SELECT session_id, content FROM conversation_history",
        ).fetchall() == [("child", "recall before clone")]
        # The clear is copied too, before the state that the chat ended with.
        assert connection.execute(
            "SELECT json_extract(payload_json, '$.reason') FROM event_log "
            "WHERE event_type = 'runtime.committed' ORDER BY seq",
        ).fetchall() == [("turn_commit",), ("clear",), ("snapshot",)]
    for turn_id, target in [
        ("turn-parent", "grandchild"),
        ("continued", "continued-fork"),
    ]:
        if turn_id == "continued":
            catalog.start_turn(
                session_id="child",
                user_id="user-1",
                channel="console",
                turn_id=turn_id,
            )
            catalog.upsert_message(
                session_id="child",
                turn_id=turn_id,
                message=_message("continued-message", "continue"),
                ordinal=0,
            )
            catalog.write_runtime_state(
                session_id="child",
                user_id="user-1",
                channel="console",
                state={"agent": {"state": {"summary": target}}},
                turn_id=turn_id,
            )
            catalog.finish_turn(
                session_id="child",
                turn_id=turn_id,
                status="completed",
            )
        catalog.fork_at_turn(
            source_session_id="child",
            source_user_id="user-1",
            source_channel="console",
            source_chat_id="child-chat",
            turn_id=turn_id,
            target_session_id=target,
            target_user_id="user-1",
            target_channel="console",
            target_storage_id=(
                "22222222-2222-4222-8222-222222222222"
                if turn_id == "turn-parent"
                else "33333333-3333-4333-8333-333333333333"
            ),
        )
        fork_runtime = catalog.read_runtime_state(
            session_id=target,
            user_id="user-1",
            channel="console",
        )
        assert fork_runtime is not None
        assert "mode_state" not in fork_runtime.state
        assert fork_runtime.state["agent"]["state"]["summary"] == (
            "turn boundary" if turn_id == "turn-parent" else target
        )
    catalog.finish_turn(
        session_id="parent",
        turn_id="running-turn",
        status="cancelled",
    )
    catalog.close()


@pytest.mark.parametrize("anonymous", [False, True])
@pytest.mark.parametrize("final_usage", [False, True])
def test_fork_at_completed_turn_rebuilds_boundary_state(
    tmp_path: Path,
    final_usage: bool,
    anonymous: bool,
) -> None:
    user_id = "" if anonymous else "user-1"
    stored_user = "parent" if anonymous else user_id
    catalog = TranscriptCatalog(tmp_path)
    source_storage_id = ""
    source_path = Path()

    for turn_seq in range(1, 4):
        turn_id = f"turn-{turn_seq}"
        catalog.start_turn(
            session_id="parent",
            user_id=stored_user,
            channel="console",
            turn_id=turn_id,
        )
        if not source_storage_id:
            source_storage_id = catalog.storage_id_for(
                session_id="parent",
                user_id=user_id,
                channel="console",
            )
            source_path = tmp_path / "transcripts" / f"{source_storage_id}.db"
        catalog.upsert_message(
            session_id="parent",
            turn_id=turn_id,
            message=Message(
                id=f"message-{turn_seq}",
                role="assistant",
                content=[TextContent(text=f"text-{turn_seq}")],
            ).completed(),
            ordinal=0,
        )
        history = HistoryStore(source_path)
        history.append(
            session_id="parent",
            entry=LogEntry(
                kind="model_turn",
                role="user",
                content=f"recall-{turn_seq}",
            ),
            dedup_key=f"recall-{turn_seq}",
        )
        history.close()
        catalog.write_runtime_state(
            session_id="parent",
            user_id=user_id,
            channel="console",
            state={
                "agent": {
                    "scroll": {
                        "index": {
                            "session_id": "parent\x1fcontext:2",
                        },
                    },
                },
                "turn": turn_seq,
            },
            current_usage={"usage": {"total_tokens": turn_seq}},
            reset_context=turn_seq == 2,
            turn_id=turn_id,
        )
        catalog.finish_turn(
            session_id="parent",
            turn_id=turn_id,
            status="completed",
        )
        if final_usage:
            # Final usage arrives after the runtime revision was saved.
            assert catalog.attach_turn_usage(
                session_id="parent",
                turn_id=turn_id,
                usage={"total_tokens": turn_seq * 100},
                context_usage={"estimated_tokens": turn_seq * 10},
            )

    boundary_runtime = catalog.read_turn_context(
        session_id="parent",
        user_id=user_id,
        channel="console",
        turn_id="turn-2",
    )
    assert boundary_runtime is not None
    if final_usage:
        assert boundary_runtime.current_usage == {
            "usage": {"total_tokens": 200},
            "context_usage": {"estimated_tokens": 20},
        }
    child_storage_id = "22222222-2222-4222-8222-222222222222"
    fork_seq = catalog.fork_at_turn(
        source_session_id="parent",
        source_user_id=user_id,
        source_channel="console",
        source_chat_id="parent-chat",
        turn_id="turn-2",
        target_session_id="child",
        target_user_id=user_id,
        target_channel="console",
        target_storage_id=child_storage_id,
    )

    assert fork_seq == 2
    page = catalog.get_page(
        session_id="child",
        user_id=user_id,
        channel="console",
    )
    assert page is not None
    assert [message.id for message in page.messages] == [
        "message-1",
        "message-2",
    ]
    runtime = catalog.read_runtime_state(
        session_id="child",
        user_id=user_id,
        channel="console",
    )
    assert runtime is not None
    assert runtime.context_generation == boundary_runtime.context_generation
    assert runtime.state == {
        "agent": {
            "scroll": {
                "index": {
                    "session_id": "child\x1fcontext:2",
                },
            },
        },
        "turn": 2,
    }
    assert runtime.current_usage == boundary_runtime.current_usage

    child_path = tmp_path / "transcripts" / f"{child_storage_id}.db"
    connection = sqlite3.connect(child_path)
    try:
        recalls = connection.execute(
            "SELECT session_id, content FROM conversation_history "
            "ORDER BY seq",
        ).fetchall()
        lineage = connection.execute(
            "SELECT payload_json FROM event_log "
            "WHERE event_type = 'session.forked'",
        ).fetchone()
        cleared = connection.execute(
            "SELECT turn_id FROM event_log "
            "WHERE event_type = 'runtime.committed' "
            "AND json_extract(payload_json, '$.reason') = 'clear'",
        ).fetchall()
    finally:
        connection.close()
    # The turn that cleared the context still does so in the copy.
    assert cleared == [("turn-2",)]
    assert recalls == [("child", "recall-1"), ("child", "recall-2")]
    assert lineage is not None
    assert json.loads(lineage[0]) == {
        "source_chat_id": "parent-chat",
        "source_session_id": "parent",
        "source_storage_id": source_storage_id,
        "turn_id": "turn-2",
        "turn_seq": 2,
    }

    catalog.start_turn(
        session_id="child",
        user_id=user_id,
        channel="console",
        turn_id="child-turn",
    )
    catalog.finish_turn(
        session_id="child",
        turn_id="child-turn",
        status="completed",
    )
    parent = catalog.get_page(
        session_id="parent",
        user_id=user_id,
        channel="console",
    )
    assert parent is not None
    assert [message.id for message in parent.messages] == [
        "message-1",
        "message-2",
        "message-3",
    ]
    catalog.close()

    child_bytes = child_path.read_bytes()
    damaged_chat = ChatSpec(
        id="child-chat",
        session_id="child",
        user_id=user_id,
        channel="console",
    ).model_dump(mode="json")
    chats_path = tmp_path / "chats.json"
    damaged_chats = [damaged_chat]
    if anonymous:
        alias = dict(damaged_chat, id="child-alias", user_id="child")
        alias.pop("storage_id")
        damaged_chats.append(alias)
    chats_path.write_text(
        json.dumps({"version": 1, "chats": damaged_chats}),
        encoding="utf-8",
    )
    reopened = TranscriptCatalog(tmp_path)
    reopened.close()
    restored = json.loads(chats_path.read_text())["chats"][0]
    assert restored["storage_id"] == child_storage_id
    assert restored["parent_chat_id"] == "parent-chat"
    assert restored["fork_turn_id"] == "turn-2"
    assert restored["fork_turn_seq"] == 2
    assert child_path.read_bytes() == child_bytes


def test_native_migration_partial_matches_remain_rebuildable(tmp_path):
    """Commands and ambiguous turns cannot erase exact native boundaries."""
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="native", user_id="user", channel="console")
    catalog.start_turn(**identity, turn_id="one")
    catalog.finish_turn(**identity, turn_id="one", status="completed")
    catalog.start_turn(**identity, turn_id="two")
    catalog.finish_turn(**identity, turn_id="two", status="completed")
    binding = {"provider": "codex", "external_session_id": "thread"}
    catalog.record_provider_fact(
        **identity,
        kind="session_bound",
        data=binding,
    )

    def blocks(text):
        return [
            (role, {"type": "text", "text": text})
            for role in ("user", "assistant")
        ]

    turns = {
        "one": blocks("first"),
        "compact": blocks("/compact"),
        "ambiguous": blocks("repeat"),
        "missing": blocks("missing"),
        "two": blocks("last"),
        "out-of-order": blocks("first"),
    }
    candidates = [
        (_signature(blocks(text)), str(n))
        for n, text in enumerate(
            [
                "first",
                "repeat",
                "repeat",
                "last",
            ],
        )
    ]
    try:
        for _ in range(2):
            state = catalog.read_provider_state(**identity)
            _record_matches(
                catalog,
                identity,
                state,
                turns,
                candidates,
                "turn",
            )
        state = catalog.read_provider_state(**identity)
        assert set(state["boundaries"]) == {"one", "two"}
        storage = catalog.storage_id_for(**identity)
        path = tmp_path / "transcripts" / (storage + ".db")
        with closing(sqlite3.connect(path)) as connection, connection:
            assert (
                connection.execute(
                    "SELECT count(*) FROM event_log "
                    "WHERE event_type = 'provider.turn_boundary'",
                ).fetchone()[0]
                == 2
            )
        store = TranscriptStore(path, storage_id=storage, create=False)
        store.rebuild_projections()
        store.close()
        assert catalog.read_provider_state(**identity) == state
    finally:
        catalog.close()


def test_reset_skips_active_native_session(tmp_path):
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="session", user_id="user-1", channel="console")
    _start(catalog, "session")
    try:
        assert not catalog.reset_incomplete_migration(**identity)
        _upsert(catalog, "session")
        _finish(catalog, "session")
        assert len(catalog.get_page(**identity).messages) == 1
    finally:
        catalog.close()


def test_failed_migration_marker_does_not_publish_session_identity(
    tmp_path,
    monkeypatch,
):
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="session", user_id="user", channel="")
    original = TranscriptStore._append_fact

    def fail_marker(self, **kwargs):
        if kwargs["event_type"] == "migration.started":
            raise RuntimeError("marker failure")
        return original(self, **kwargs)

    monkeypatch.setattr(TranscriptStore, "_append_fact", fail_marker)
    try:
        with pytest.raises(RuntimeError, match="marker failure"):
            catalog.record_legacy_migration(**identity)
        assert not catalog.has_session(**identity)
    finally:
        catalog.close()


@pytest.mark.parametrize("rollback", [False, True])
@pytest.mark.parametrize("deletion_first", [False, True])
def test_reset_and_deletion_share_ownership(
    tmp_path,
    monkeypatch,
    rollback,
    deletion_first,
):
    """Deleting after a reader drains cannot overtake a pending reset."""
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="session", user_id="", channel="")
    catalog.record_legacy_migration(**identity)
    storage = catalog.storage_id_for(**identity)
    path = catalog._store_path(storage)
    lease = catalog._lease(create=False, **identity)
    lease.__enter__()
    waiting = threading.Event()
    deleting = threading.Event()
    original_wait = catalog._condition.wait

    def wait(*args, **kwargs):
        if catalog._migration_resets:
            waiting.set()
        else:
            deleting.set()
        return original_wait(*args, **kwargs)

    monkeypatch.setattr(catalog._condition, "wait", wait)
    try:
        with concurrent.futures.ThreadPoolExecutor() as pool:
            pending_delete = None
            if deletion_first:
                pending_delete = pool.submit(
                    catalog.stage_session_deletion,
                    **identity,
                )
                assert deleting.wait(5)
            reset = pool.submit(catalog.reset_incomplete_migration, **identity)
            try:
                assert waiting.wait(5)
            finally:
                # Deletion gets the lock before reset resumes from its wait.
                with catalog._condition:
                    lease.__exit__(None, None, None)
                    if not deletion_first:
                        deletion = catalog.stage_session_deletion(**identity)
            assert reset.result(timeout=5)
            if pending_delete is not None:
                deletion = pending_delete.result(timeout=5)
        assert deletion is not None
        if rollback:
            catalog.restore_staged_session_deletion(deletion)
            assert catalog.has_incomplete_legacy_migration(**identity)
        else:
            catalog.commit_staged_session_deletion(deletion)
            assert not path.exists()
        assert not list(path.parent.glob(".deleting-*"))
    finally:
        catalog.close()
    reopened = TranscriptCatalog(tmp_path)
    try:
        if rollback:
            assert reopened.storage_id_for(**identity) == storage
        else:
            with pytest.raises(KeyError):
                reopened.storage_id_for(**identity)
    finally:
        reopened.close()


@pytest.mark.parametrize("channel", ["console", ""])
@pytest.mark.parametrize(
    ("row_present", "alias"),
    [(False, False), (False, True), (True, False), (True, True)],
)
def test_reset_preserves_raw_anonymous_identity(
    tmp_path,
    channel,
    row_present,
    alias,
):
    identity = dict(session_id="anonymous", user_id="", channel=channel)
    catalog = TranscriptCatalog(tmp_path)
    catalog.record_legacy_migration(**identity)
    storage = catalog.storage_id_for(**identity)
    chat = ChatSpec(id="chat", storage_id=storage, **identity)
    (tmp_path / "chats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "chats": [chat.model_dump(mode="json")],
            },
        ),
    )
    try:
        if not row_present:
            with catalog._conn:
                catalog._conn.execute(
                    "DELETE FROM transcript_files WHERE storage_id = ?",
                    (storage,),
                )
        # An existing raw row wins over an equivalent normalized caller.
        caller = dict(identity)
        if alias:
            caller["user_id"] = identity["session_id"]
        assert catalog.reset_incomplete_migration(**caller)
        row = catalog._conn.execute(
            "SELECT session_id, user_id, channel FROM transcript_files "
            "WHERE storage_id = ?",
            (storage,),
        ).fetchone()
        assert tuple(row) == ("anonymous", "", channel)
        path = tmp_path / "transcripts" / (storage + ".db")
        with closing(sqlite3.connect(path)) as connection:
            row = connection.execute(
                "SELECT session_id, user_id, channel "
                "FROM transcript_sessions",
            ).fetchone()
        assert row == ("anonymous", "", channel)
    finally:
        catalog.close()


def test_regeneration_promotes_the_new_native_thread_only_after_success(
    tmp_path,
):
    chat = HarnessChat(tmp_path)
    with closing(chat.catalog):
        for turn, replaces, terminal in (
            ("original", None, "completed"),
            ("interrupted", "original", "cancelled"),
            ("replacement", "original", "completed"),
        ):
            chat.begin(turn, "codex", replaces_turn_id=replaces)
            chat.bind(turn, "codex", turn + "-receipt", thread=turn)
            if replaces:
                binding = chat.resume().binding
                assert binding["external_session_id"] == "original"
            chat.end(turn, terminal)
            current = chat.resume()
            active = "original" if terminal == "cancelled" else turn
            assert current.binding["external_session_id"] == active
            assert current.receipt == active + "-receipt"
            assert not current.diverged


@pytest.mark.asyncio
async def test_history_tool_rejects_unknown_search_options_with_recovery(
    tmp_path,
):
    schema = HistoryReadArguments.model_json_schema()
    valid = {"ref": "#12.1.0", "offset": 35527}
    validate(valid, schema)
    for invalid in (
        {"ref": 12},
        {"ref": ["turn", "message", "block", "version"]},
        {"query": "heading", "context_lines": 3},
        {"offset": -1},
    ):
        with pytest.raises(ValidationError):
            validate(invalid, schema)
    with closing(TranscriptCatalog(tmp_path)) as catalog:
        reader = chat_record_tool(
            chat_record_reader(catalog, "empty", "owner", "console"),
        )
        assert reader._tool_descriptor.name == "recall_history"
        for arguments, message in (
            (
                {"ref": "#12.1.0", "query": "heading", "context_lines": 3},
                "same ref with its returned character offset",
            ),
            (valid, "unavailable in this chat"),
        ):
            response = await reader(**arguments)
            assert response.state == "error"
            assert message in response.content[0].text


def test_can_fork_turns_matches_single_turn_checks_and_runs_bounded_queries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = TranscriptCatalog(tmp_path)
    identity = {
        "session_id": "batch-session",
        "user_id": "owner",
        "channel": "console",
    }
    try:
        for index in range(1, 16):
            turn_id = f"turn-{index}"
            catalog.start_turn(**identity, turn_id=turn_id)
            catalog.upsert_message(
                session_id=identity["session_id"],
                turn_id=turn_id,
                ordinal=0,
                message=_message(f"u-{index}", f"prompt {index}"),
            )
            catalog.write_runtime_state(
                **identity,
                turn_id=turn_id,
                state={"agent": {"state": {"context": []}}, "context": []},
            )
            catalog.finish_turn(
                session_id=identity["session_id"],
                turn_id=turn_id,
                status="completed",
            )

        # Cancelled turn with valid canceled marker and no pending tools.
        catalog.start_turn(**identity, turn_id="client:c1")
        catalog.write_runtime_state(
            **identity,
            turn_id="client:c1",
            state={
                "agent": {
                    "state": {
                        "context": [
                            {
                                "role": "user",
                                "metadata": {
                                    "qwenpaw_client_message_id": "c1",
                                    "qwenpaw_turn_state": {
                                        "status": "canceled",
                                    },
                                },
                                "content": [{"type": "text", "text": "stop"}],
                            },
                        ],
                    },
                },
            },
        )
        catalog.finish_turn(
            session_id=identity["session_id"],
            turn_id="client:c1",
            status="cancelled",
        )

        # Steered turn whose hint is absent from runtime context -> False.
        catalog.start_turn(**identity, turn_id="turn-steer-missing")
        catalog.upsert_message(
            session_id=identity["session_id"],
            turn_id="turn-steer-missing",
            ordinal=0,
            message=Message(
                id="steer-1",
                role="user",
                content=[TextContent(text="steer")],
                metadata={"input_kind": "steer"},
            ).completed(),
        )
        catalog.write_runtime_state(
            **identity,
            turn_id="turn-steer-missing",
            state={"agent": {"state": {"context": []}}, "context": []},
        )
        catalog.finish_turn(
            session_id=identity["session_id"],
            turn_id="turn-steer-missing",
            status="completed",
        )

        # Running turn followed by completed turn -> both blocked.
        catalog.start_turn(**identity, turn_id="turn-running")
        catalog.start_turn(**identity, turn_id="turn-after-running")
        catalog.write_runtime_state(
            **identity,
            turn_id="turn-after-running",
            state={"agent": {"state": {"context": []}}, "context": []},
        )
        catalog.finish_turn(
            session_id=identity["session_id"],
            turn_id="turn-after-running",
            status="completed",
        )

        turn_ids = [
            *[f"turn-{index}" for index in range(1, 16)],
            "client:c1",
            "turn-steer-missing",
            "turn-running",
            "turn-after-running",
            "missing-turn",
            "turn-1",
        ]
        expected = {
            turn_id: catalog.can_fork_turn(**identity, turn_id=turn_id)
            for turn_id in turn_ids
        }
        assert expected["turn-1"] is True
        assert expected["client:c1"] is True
        assert expected["turn-steer-missing"] is False
        assert expected["turn-running"] is False
        assert expected["turn-after-running"] is False
        assert expected["missing-turn"] is False

        batched = catalog.can_fork_turns(**identity, turn_ids=turn_ids)
        assert batched == expected

        completed_only = [f"turn-{index}" for index in range(1, 16)]
        statements: list[str] = []
        original_read = TranscriptStore._read_connection

        def traced_read(self):
            from contextlib import contextmanager

            @contextmanager
            def _cm():
                with original_read(self) as connection:
                    connection.set_trace_callback(statements.append)
                    try:
                        yield connection
                    finally:
                        connection.set_trace_callback(None)

            return _cm()

        monkeypatch.setattr(TranscriptStore, "_read_connection", traced_read)
        assert catalog.can_fork_turns(
            **identity,
            turn_ids=completed_only,
        ) == {turn_id: True for turn_id in completed_only}
        assert len(statements) <= 10
    finally:
        catalog.close()
