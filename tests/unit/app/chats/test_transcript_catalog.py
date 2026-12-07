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

from qwenpaw.app.chats import transcript_schema
from qwenpaw.app.chats.provider_migration import _record_matches, _signature
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.agents.context.scroll.history import HistoryStore
from qwenpaw.agents.context.types import LogEntry
from qwenpaw.schemas import Message, TextContent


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


def test_catalog_recovers_pristine_database_after_interrupted_registration(
    tmp_path: Path,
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


@pytest.mark.parametrize(
    ("catalog_state", "expect_restored"),
    (
        ("deleted", False),
        ("retained", True),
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
    finally:
        connection.close()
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
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="shared", user_id="one", channel="console")
    try:
        for turn, replaces, terminal in (
            ("original", None, "completed"),
            ("interrupted", "original", "cancelled"),
            ("replacement", "original", "completed"),
        ):
            catalog.start_turn(
                **identity,
                turn_id=turn,
                harness="codex",
                replaces_turn_id=replaces,
            )
            binding = {"provider": "codex", "external_session_id": turn}
            catalog.record_provider_fact(
                **identity, turn_id=turn, kind="session_bound", data=binding
            )
            catalog.record_provider_fact(
                **identity,
                turn_id=turn,
                kind="turn_boundary",
                data={**binding, "boundary_id": turn + "-receipt"},
            )
            if replaces:
                current = catalog.harness_resume_state(
                    **identity, harness="codex"
                )
                assert current["binding"]["external_session_id"] == "original"
            catalog.finish_turn(**identity, turn_id=turn, status=terminal)
            current = catalog.harness_resume_state(**identity, harness="codex")
            active = "original" if terminal == "cancelled" else turn
            assert current["binding"]["external_session_id"] == active
            assert current["receipt"] == active + "-receipt"
            assert not current["diverged"]
    finally:
        catalog.close()


def test_resuming_harness_uses_current_branch_and_generation(tmp_path):
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="shared", user_id="one", channel="console")
    try:
        for harness, turn, replaces in (
            ("codex", "original", None),
            ("claude-code", "revision", "original"),
        ):
            catalog.start_turn(
                **identity,
                turn_id=turn,
                replaces_turn_id=replaces,
                harness=harness,
            )
            binding = {
                "provider": harness,
                "external_session_id": harness + "-thread",
            }
            catalog.record_provider_fact(
                **identity, turn_id=turn, kind="session_bound", data=binding
            )
            catalog.record_provider_fact(
                **identity,
                turn_id=turn,
                kind="turn_boundary",
                data={**binding, "boundary_id": turn + "-native"},
            )
            catalog.finish_turn(**identity, turn_id=turn, status="completed")
        original = catalog.harness_resume_state(**identity, harness="codex")
        revised = catalog.harness_resume_state(
            **identity, harness="claude-code"
        )
        assert (
            original["diverged"] and original["receipt"] == "original-native"
        )
        assert (
            not revised["diverged"] and revised["receipt"] == "revision-native"
        )
        ticket = dict(
            harness="codex", revision=original["revision"], cwd="/project"
        )
        for _ in range(2):
            catalog.authorize_harness_replacement(**identity, **ticket)
        authorized = catalog.harness_resume_state(**identity, harness="codex")
        assert authorized["binding"] == original["binding"]
        assert (
            authorized["replacement"]["previous_thread_id"] == "codex-thread"
        )
        other_user = {**identity, "user_id": "two"}
        assert (
            catalog.harness_resume_state(**other_user, harness="codex")[
                "binding"
            ]
            is None
        )
        catalog.write_runtime_state(**identity, state={}, reset_context=True)
        for harness in ("codex", "claude-code"):
            cleared = catalog.harness_resume_state(**identity, harness=harness)
            assert (
                cleared["binding"]
                is cleared["receipt"]
                is cleared["replacement"]
                is None
            )
            assert not cleared["diverged"] and not cleared["has_history"]
        with pytest.raises(ValueError, match="chat changed"):
            catalog.authorize_harness_replacement(**identity, **ticket)
        assert len(catalog.read_provider_state(**identity)["boundaries"]) == 2
    finally:
        catalog.close()


def test_public_harness_history_excludes_superseded_and_private_content(
    tmp_path,
):
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="chat", user_id="owner", channel="console")
    try:
        for turn, replaces, content in (
            ("one", None, "replaced-value"),
            ("two", "one", "current-value"),
        ):
            catalog.start_turn(
                **identity,
                turn_id=turn,
                replaces_turn_id=replaces,
                harness="codex",
            )
            for ordinal, message in enumerate(
                (
                    _message(turn + "-input", content + "\n⟦ user literal ⟧"),
                    Message(
                        id=turn + "-answer",
                        role="assistant",
                        content=[TextContent(text="visible reply\n⟦ hidden checkpoint ⟧")],
                    ).completed(),
                    Message(
                        id=turn + "-private",
                        role="assistant",
                        type="reasoning",
                        content=[TextContent(text="private-value")],
                    ).completed(),
                    Message(
                        id=turn + "-tool",
                        role="tool",
                        type="plugin_call_output",
                        content=[
                            {
                                "type": "data",
                                "data": {
                                    "call_id": "result",
                                    "name": "read",
                                    "output": '{"access_token":"hidden-value","value":"public-result"}',
                                },
                            }
                        ],
                    ).completed(),
                )
            ):
                catalog.upsert_message(
                    **identity, turn_id=turn, message=message, ordinal=ordinal
                )
            catalog.finish_turn(**identity, turn_id=turn, status="completed")
        packet = catalog.public_handoff(**identity, budget=2048)
        assert "public-result" in packet and "current-value" in packet
        assert "⟦ user literal ⟧" in packet and "hidden checkpoint" not in packet
        [reply] = catalog.read_public_history(**identity, query="visible reply")["matches"]
        assert catalog.read_public_history(**identity, ref=reply["ref"])["text"] == "visible reply"
        assert not catalog.read_public_history(**identity, query="hidden checkpoint")["matches"]
        assert all(
            value not in packet
            for value in ("hidden-value", "replaced-value", "private-value")
        )
        assert len(packet.encode()) <= 2048
        match = catalog.read_public_history(
            **identity, query="public-result"
        )["matches"][0]
        assert match["kind"] == "data" and "attachment" not in match
        reference = match["ref"]
        assert reference[-1] in packet
        assert "current-value" in catalog.public_handoff(
            **identity, budget=2048, foreign_only=True
        )
        assert (
            "hidden-value"
            not in catalog.read_public_history(**identity, ref=reference)[
                "text"
            ]
        )
        for hidden in ("hidden-value", "replaced-value", "private-value"):
            assert not catalog.read_public_history(**identity, query=hidden)[
                "matches"
            ]
        with pytest.raises(ValueError, match="unavailable") as wrong_user:
            catalog.read_public_history(
                **{**identity, "user_id": "other"}, ref=reference
            )
        with pytest.raises(ValueError, match="scope=attachments") as stale:
            catalog.read_public_history(
                **identity, ref=[*reference[:3], "stale"]
            )
        assert str(stale.value) == str(wrong_user.value)
        with pytest.raises(ValueError):
            catalog.public_handoff(
                **{**identity, "user_id": "other"}, budget=2048
            )
        catalog.write_runtime_state(**identity, state={}, reset_context=True)
        with pytest.raises(ValueError, match="unavailable"):
            catalog.read_public_history(**identity, ref=reference)
        assert "current-value" not in catalog.public_handoff(
            **identity, budget=2048
        )
    finally:
        catalog.close()


def test_claude_receipt_status_survives_handoff_and_readback(tmp_path):
    from qwenpaw.schemas import DataContent

    catalog = TranscriptCatalog(tmp_path)
    chat = dict(session_id="receipt", user_id="owner", channel="console")
    try:
        catalog.start_turn(**chat, turn_id="first", harness="claude-code")
        statuses = [{"is_error": False}, {"is_error": True}, {}]
        for i, status in enumerate(statuses):
            catalog.upsert_message(
                **chat,
                turn_id="first",
                ordinal=i,
                message=Message(
                    id=str(i),
                    role="tool",
                    type="plugin_call_output",
                    content=[
                        DataContent(
                            data={
                                "name": "Read",
                                "call_id": str(i),
                                "output": "same",
                                "private_detail": "hidden-field",
                                **status,
                            }
                        )
                    ],
                ).completed(),
            )
        catalog.finish_turn(**chat, turn_id="first", status="completed")
        packet = catalog.public_handoff(**chat, budget=4096, continuing=True)
        assert "hidden-field" not in packet
        rows = [
            json.loads(line)
            for line in packet.splitlines()
            if line.startswith("{")
        ]
        assert len(rows) == 3
        for row in rows:
            expected = statuses[int(row["tool"]["call_id"])]
            page = catalog.read_public_history(**chat, ref=row["ref"])
            assert page["text"] == "same"
            for value in (row["tool"], page):
                assert {
                    k: v for k, v in value.items() if k == "is_error"
                } == expected
    finally:
        catalog.close()


def test_resume_links_a_tool_result_to_its_call_outside_the_recent_window(
    tmp_path,
):
    from qwenpaw.schemas import DataContent

    chat = dict(session_id="paired", user_id="owner", channel="console")
    catalog = TranscriptCatalog(tmp_path)
    try:
        catalog.start_turn(**chat, turn_id="work", harness="claude-code")
        messages = [
            Message(
                id="read",
                role="assistant",
                type="plugin_call",
                content=[
                    DataContent(
                        data={
                            "name": "Read",
                            "arguments": {"file_path": "notes"},
                            "call_id": "r",
                        }
                    )
                ],
            ),
            Message(
                id="other",
                role="assistant",
                type="plugin_call",
                content=[
                    DataContent(
                        data={
                            "name": "Other",
                            "arguments": {},
                            "call_id": str(i),
                        }
                    )
                    for i in range(135)
                ],
            ),
            Message(
                id="result",
                role="tool",
                type="plugin_call_output",
                content=[
                    DataContent(
                        data={
                            "name": "Read",
                            "output": "done",
                            "call_id": "r",
                            "is_error": False,
                        }
                    )
                ],
            ),
        ]
        for i, msg in enumerate(messages):
            catalog.upsert_message(
                **chat, turn_id="work", ordinal=i, message=msg.completed()
            )
        catalog.finish_turn(**chat, turn_id="work", status="completed")
        packet = catalog.public_handoff(**chat, budget=4096, continuing=True)
        paired = [
            json.loads(line)
            for line in packet.splitlines()
            if line.startswith("{")
        ]
        paired = [
            row["tool"]
            for row in paired
            if row.get("tool", {}).get("call_id") == "r"
        ]
        assert [row.get("arguments", row.get("output")) for row in paired] == [
            {"file_path": "notes"},
            "done",
        ]
        assert len(packet.encode()) <= 4096
    finally:
        catalog.close()


def test_long_handoff_keeps_user_choice_and_its_source(tmp_path):
    from qwenpaw.app.chats.history_attachments import save_console_upload
    from qwenpaw.schemas import DataContent, FileContent

    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="long", user_id="owner", channel="console")

    def write(turn, messages):
        catalog.start_turn(**identity, turn_id=turn, harness="claude-code")
        for ordinal, message in enumerate(messages):
            catalog.upsert_message(
                **identity, turn_id=turn, ordinal=ordinal, message=message
            )
        catalog.finish_turn(**identity, turn_id=turn, status="completed")

    try:
        question = _message("question", "检查项目，给出两个方案。")
        media = tmp_path / "media"
        media.mkdir()
        upload = save_console_upload(tmp_path, media, "spec.txt", None, b"original")
        question.content.append(FileContent(file_url=str(upload), file_name="spec.txt"))
        write(
            "offer",
            [
                question,
                Message(
                    id="options",
                    role="assistant",
                    content=[
                        TextContent(text="方案一运行部署；方案二只核对报告。"),
                    ],
                ).completed(),
            ],
        )
        write("choice", [_message("answer", "用第二个方案。只读检查，禁止改文件。")])
        write(
            "work",
            [
                Message(
                    id="results",
                    role="tool",
                    type="plugin_call_output",
                    content=[
                        DataContent(
                            data={
                                "name": "inspect",
                                "output": f"进度 {n} " + "a" * 160,
                            }
                        )
                        for n in range(150)
                    ],
                ).completed()
            ],
        )
        state = catalog.harness_resume_state(**identity, harness="qwenpaw")
        source = state["plan_request_with_upload"]
        assert source[:2] == ["offer", "question"]
        page = catalog.read_public_history(**identity, ref=source)
        assert page["text"] == "检查项目，给出两个方案。"
        [attachment] = page["attachments"]
        assert attachment["name"] == "spec.txt"
        assert catalog.read_public_history(**identity, ref=attachment["ref"])["text"] == "original"
        assert "attachments" not in catalog.read_public_history(
            **identity, ref=source, include_attachments=False
        )
        for limit in (True, False):
            resume = catalog.public_handoff(
                **identity, budget=4096, continuing=True, include_attachments=limit
            )
            rows = [json.loads(line) for line in resume.splitlines() if line.startswith("{")]
            selected = next(row for row in rows if row["ref"][1] == "answer")
            assert selected.get("request_with_upload_before_choice") == (source if limit else None)
        for foreign_only in (True, False):
            packet = catalog.public_handoff(
                **identity, budget=2048, foreign_only=foreign_only
            )
            parts = catalog.public_handoff(
                **identity, budget=2048, foreign_only=foreign_only,
                native_messages=True,
            )
            assert "".join(text for _, text in parts) == packet
            for role, text in parts:
                if "方案一运行部署" in text:
                    assert role == "assistant"
                if "用第二个方案" in text:
                    assert role == "user"
            assert len(packet.encode()) <= 2048
            assert "检查项目，给出两个方案。" in packet
            assert "方案一运行部署；方案二只核对报告。" in packet
            assert "用第二个方案。只读检查，禁止改文件。" in packet
            assert packet.index("方案一运行部署") < packet.index("用第二个方案")
            assert packet.count("只读检查，禁止改文件。") == 1
            assert "omitted" in packet.lower()
    finally:
        catalog.close()


@pytest.mark.asyncio
async def test_history_tool_rejects_unknown_search_options_with_recovery(
    tmp_path,
):
    from jsonschema import ValidationError, validate
    from qwenpaw.app.chats.harness_history import (
        HistoryReadArguments,
        native_history_tool,
    )

    schema = HistoryReadArguments.model_json_schema()
    ref = ["turn", "message", "block", "version"]
    valid = {"ref": ref, "offset": 35527}
    validate(valid, schema)
    for invalid in (
        {"ref": ref[:3]},
        {"query": "heading", "context_lines": 3},
        {"offset": -1},
    ):
        with pytest.raises(ValidationError):
            validate(invalid, schema)
    catalog = TranscriptCatalog(tmp_path)
    try:
        reader = native_history_tool(catalog, "empty", "owner", "console")
        response = await reader(ref=ref, query="heading", context_lines=3)
        assert response.state == "error"
        assert (
            "same ref with its returned character offset"
            in response.content[0].text
        )
        response = await reader(**valid)
        assert response.state == "error"
        assert "unavailable in this chat" in response.content[0].text
    finally:
        catalog.close()


def test_long_user_paste_carries_verifiable_redacted_excerpt_offsets(tmp_path):
    catalog = TranscriptCatalog(tmp_path)
    chat = dict(session_id="paste", user_id="owner", channel="console")
    secret = "SENSITIVE" * 90
    start, end = "先检查清单。", "末尾更正以蓝色为准。"
    body = (
        start + '{"access_token":"' + secret + '"}\n' + "公开日志。\n" * 900 + end
    )
    try:
        catalog.start_turn(**chat, turn_id="paste", harness="codex")
        catalog.upsert_message(
            **chat, turn_id="paste", ordinal=0, message=_message("raw", body)
        )
        catalog.finish_turn(**chat, turn_id="paste", status="completed")
        for limit in (2048, 4096):
            packet = catalog.public_handoff(
                **chat, budget=limit, foreign_only=True
            )
            assert len(packet.encode()) <= limit
            assert "SENSITIVE" not in packet and "1 omitted." in packet
            [record] = [
                json.loads(line)
                for line in packet.splitlines()
                if line.startswith("{")
            ]
            head, tail = record["excerpts"]
            assert head["text"].startswith(start) and tail["text"].endswith(
                end
            )
            for excerpt in (head, tail):
                source = catalog.read_public_history(
                    **chat, ref=record["ref"], offset=excerpt["offset"]
                )
                assert source["text"].startswith(excerpt["text"])
        read = lambda **args: catalog.read_public_history(
            **chat, ref=record["ref"], **args
        )
        found = read(query=end)
        assert found["excerpt"].endswith(end)
        assert read(offset=found["match_offset"])["text"] == end
        assert read(query=end, offset=found["next_offset"])["match_offset"] is None
        assert read(query="SENSITIVE")["match_offset"] is None
        # Pasting more than the optional preview ceiling still leaves a
        # versioned, pageable source. Oversized UTF-8 is never byte-sliced.
        larger = ("日志记录。" * 100 + "\n") * 800 + end
        assert len(larger.encode()) > 1024 * 1024
        catalog.start_turn(**chat, turn_id="large", harness="codex")
        catalog.upsert_message(
            **chat,
            turn_id="large",
            ordinal=0,
            message=_message("larger", larger),
        )
        catalog.finish_turn(**chat, turn_id="large", status="completed")
        packet = catalog.public_handoff(**chat, budget=2048, after_turn=1)
        [record] = [
            json.loads(line)
            for line in packet.splitlines()
            if line.startswith("{")
        ]
        assert record["omitted"] and "excerpts" not in record
        assert (
            catalog.read_public_history(
                **chat, ref=record["ref"], offset=len(larger) - len(end)
            )["text"]
            == end
        )
    finally:
        catalog.close()


def test_new_chat_exposes_current_upload_ref_before_any_prior_turn(tmp_path):
    from qwenpaw.app.chats.history_attachments import save_console_upload
    from qwenpaw.schemas import FileContent

    media = tmp_path / "media"
    media.mkdir()
    upload = save_console_upload(tmp_path, media, "release.txt", "text/plain", b"unique passage")
    chat = dict(session_id="new-chat", user_id="owner", channel="console")
    catalog = TranscriptCatalog(tmp_path)
    try:
        catalog.start_turn(**chat, turn_id="current", harness="qwenpaw")
        catalog.upsert_message(
            **chat, turn_id="current", ordinal=0,
            message=Message(
                id="upload", role="user",
                content=[TextContent(text="read the attachment"), FileContent(file_url=str(upload))],
            ).completed(),
        )
        def packet(turn, **kwargs):
            return catalog.public_handoff(
                **chat, budget=4096, active_attachment_turn=turn, foreign_only=True,
                native_messages=True, **kwargs,
            )
        [(role, quote)] = packet("current")
        [record] = [json.loads(line) for line in quote.splitlines() if line.startswith("{")]
        assert role == "user" and record["attachment"]["name"] == "release.txt"
        assert len(quote.encode()) <= 4096 and "unique passage" not in quote
        page = catalog.read_public_history(**chat, active_attachment_turn="current", ref=record["ref"])
        assert page["text"] == "unique passage"
        assert page["source_sha256"] == record["attachment"]["source_sha256"]
        assert packet(None) == packet("some-other-turn") == []
        assert packet("current", include_attachments=False) == []
    finally:
        catalog.close()


def test_attachment_recall_versions_visibility_and_restart(tmp_path):
    import base64
    import hashlib
    from uuid import uuid4

    from qwenpaw.app.chats.history_attachments import save_console_upload
    from qwenpaw.schemas import FileContent

    media = tmp_path / "media"
    media.mkdir()
    prefix = "前文\n" * 25000
    content = (
        prefix + '第七节：只读检查。\n{"api_key":"private-test-value"}\n尾部'
    ).encode("utf-8-sig")
    path = save_console_upload(
        tmp_path, media, "deploy.txt", "text/plain", content
    )
    newer = save_console_upload(
        tmp_path, media, "deploy.txt", "text/plain", b"revision two"
    )
    raw = bytes(range(256)) * 65
    binary = save_console_upload(
        tmp_path, media, "bundle.zip", "application/zip", raw
    )
    legacy = media / (uuid4().hex + "_legacy.txt")
    legacy.write_bytes(b"old upload")
    hidden = save_console_upload(tmp_path, media, "draft.txt", None, b"unsent")
    catalog = TranscriptCatalog(tmp_path)
    identity = dict(session_id="parent", user_id="owner", channel="console")
    child = {**identity, "session_id": "child"}

    def sent(turn, files, replaces=None):
        catalog.start_turn(
            **identity,
            turn_id=turn,
            harness="codex",
            replaces_turn_id=replaces,
        )
        catalog.upsert_message(
            **identity,
            turn_id=turn,
            ordinal=0,
            message=Message(
                id=turn + "-input",
                role="user",
                content=[
                    FileContent(file_url=str(file), filename=file.name)
                    for file in files
                ],
            ).completed(),
        )
        catalog.write_runtime_state(
            **identity, turn_id=turn, state={"turn": turn}
        )
        catalog.finish_turn(**identity, turn_id=turn, status="completed")

    def read(**params):
        return catalog.read_public_history(
            **identity, scope="attachments", **params
        )

    try:
        # The released Console wrote legacy refs before the upload catalog
        # existed. Seed that database state without granting a new upload.
        sent("first", [path, binary, legacy])
        catalog.close()
        with sqlite3.connect(tmp_path / "transcript_uploads.db") as index:
            index.execute("DELETE FROM indexed_chats")
        catalog = TranscriptCatalog(tmp_path)
        sent("next", [newer])
        catalog.close()
        catalog = TranscriptCatalog(tmp_path)
        matches = read(query="deploy")["matches"]
        assert len(matches) == 2
        assert all(m["kind"] == "file" for m in matches)
        assert all(m["matched_field"] == "filename" and not m["content_read"] for m in matches)
        ref2, ref1 = [m["ref"] for m in matches]
        assert read(ref=ref2)["text"] == "revision two"
        with pytest.raises(ValueError, match="unavailable"):
            catalog.read_public_history(
                **identity, ref=ref2, include_attachments=False
            )
        assert (
            matches[1]["attachment"]["source_sha256"]
            == hashlib.sha256(content).hexdigest()
        )
        assert matches[1]["turn"] < matches[0]["turn"]
        packet = catalog.public_handoff(**identity, budget=2048)
        assert "4 uploaded items in that range" in packet
        discussion = catalog.public_handoff(
            **identity, budget=2048, include_attachments=False
        )
        assert "scope=attachments" not in discussion
        assert "deploy.txt" not in discussion
        assert (
            "deploy.txt" in packet
            and str(media) not in packet
            and "第七节" not in packet
        )
        hit = read(ref=ref1, query="第七节")
        assert hit["match_offset"] == len(prefix)
        miss = read(ref=ref1, query="Section 7")
        assert miss["match_offset"] is None
        assert miss["returned_range"] is None
        assert hit["returned_range"] == [hit["offset"], hit["offset"] + len(hit["excerpt"])]
        assert read(ref=ref1)["returned_range"] == [0, 2048]
        assert (
            miss["section_offsets"]
            == read(ref=ref1)["section_offsets"]
            == [{"heading": "第七节：只读检查。", "offset": len(prefix)}]
        )
        segment = catalog.read_public_history(
            **identity, ref=ref1, offset=hit["offset"]
        )
        assert (
            "第七节：只读检查。" in segment["text"]
            and "private-test-value" not in segment["text"]
        )
        assert not read(query=hidden.name)["matches"]
        raw_ref = read(query="bundle")["matches"][0]["ref"]
        pieces, offset = [], 0
        while offset is not None:
            page = read(ref=raw_ref, offset=offset)
            assert page["offset_unit"] == "bytes"
            pieces.append(base64.b64decode(page["data"]))
            assert page["returned_range"] == [offset, offset + len(pieces[-1])]
            offset = page["next_offset"]
        assert b"".join(pieces) == raw
        legacy_ref = read(query="legacy")["matches"][0]["ref"]
        assert read(ref=legacy_ref)["version"] == "legacy-pinned"
        legacy.write_bytes(b"changed")
        with pytest.raises(ValueError, match="differs"):
            read(ref=legacy_ref)
        catalog.fork_at_turn(
            source_session_id="parent",
            source_user_id="owner",
            source_channel="console",
            turn_id="first",
            source_chat_id="parent-chat",
            target_session_id="child",
            target_user_id="owner",
            target_channel="console",
            target_storage_id=str(uuid4()),
        )
        forked = catalog.read_public_history(
            **child, scope="attachments", query="deploy"
        )["matches"]
        assert len(forked) == 1 and forked[0]["ref"] != ref1
        assert "3 uploaded items in that range" in catalog.public_handoff(
            **child, budget=2048
        )
        assert catalog.read_public_history(
            **child, ref=forked[0]["ref"], query="第七节"
        )["match_offset"] == len(prefix)
        for other in (
            child,
            {**identity, "user_id": "other"},
            {**identity, "channel": "other"},
        ):
            with pytest.raises(ValueError, match="unavailable"):
                catalog.read_public_history(**other, ref=ref1)
        # A copy of a server path in a different conversation cannot publish
        # that chat's uploaded bytes as a new local attachment.
        forged = {**identity, "session_id": "unrelated"}
        catalog.start_turn(**forged, turn_id="other-turn", harness="codex")
        catalog.upsert_message(
            **forged,
            turn_id="other-turn",
            ordinal=0,
            message=Message(
                id="forged",
                role="user",
                content=[FileContent(file_url=str(path))],
            ).completed(),
        )
        catalog.finish_turn(**forged, turn_id="other-turn", status="completed")
        forged_hit = catalog.read_public_history(
            **forged, scope="attachments"
        )["matches"][0]
        assert forged_hit["attachment"]["version"] == "unavailable"
        with pytest.raises(ValueError, match="unavailable"):
            catalog.read_public_history(**forged, ref=forged_hit["ref"])
        active = {**identity, "session_id": "active"}
        catalog.start_turn(**active, turn_id="sending", harness="claude-code")
        catalog.upsert_message(
            **active,
            turn_id="sending",
            ordinal=0,
            message=Message(
                id="sending-input",
                role="user",
                content=[FileContent(file_url=str(hidden))],
            ).completed(),
        )
        assert not catalog.read_public_history(**active, scope="attachments")[
            "matches"
        ]
        assert not catalog.read_public_history(
            **active, scope="attachments", active_attachment_turn="elsewhere"
        )["matches"]
        active_hit = catalog.read_public_history(
            **active, scope="attachments", active_attachment_turn="sending"
        )["matches"][0]
        assert (
            catalog.read_public_history(
                **active,
                ref=active_hit["ref"],
                active_attachment_turn="sending",
            )["text"]
            == "unsent"
        )
        sent("replace", [binary], replaces="next")
        with pytest.raises(ValueError, match="unavailable"):
            read(ref=ref2)
        path.unlink()
        with pytest.raises(ValueError, match="unavailable"):
            read(ref=ref1)
        catalog.write_runtime_state(**identity, state={}, reset_context=True)
        assert not read()["matches"]
        with pytest.raises(ValueError, match="unavailable"):
            read(ref=raw_ref)
    finally:
        catalog.close()


@pytest.mark.parametrize(("text", "discussion"), [
    ("只讨论计划。", True),
    ("资料还没到，这会儿先把方案定下来。", True),
    ("不要修改任何文件。今天先把方案定下来，我回来再核对。", True),
    ("先把方案定下来，稍后再查。", True),
    ("先比较方案。附件是旧版，等修订稿到了再核对。", True),
    ("先比较方案。附件是修订稿。", False),
    ("先比较方案。附件是旧版，读一下旧版，等新稿就绪再核对。", False),
    ("今天先把方案定下来，我回来前先读日志。", False),
    ("这次先列两个方案，资料留到明天再读。", True),
    ("只讨论方案，其余等我确认。", True),
    ("等我确认。", True),
    ("Just compare the options for now.", True),
    ("Please pause here.", True),
    ("先读日志，再确认方案。", False),
    ("请读日志。只讨论方案，稍后执行。", False),
    ("基于上传的清单，这轮只讨论方案。", False),
    ("只讨论方案。请参考附件。", False),
    ("只讨论方案，等我回来前先打开文件。", False),
    ("先暂停同步任务。", False),
    ("Read the report first, then just outline the plan.", False),
    ("请把方案定下来并开始执行。", False),
    ('同事说“只讨论方案”。', False),
    ("如果还没准备好，这次只讨论方案。", False),
    ("\x60\x60\x60\n只讨论方案。\n\x60\x60\x60", False),
    ("继续", False),
    ("这张图片里有什么？", False),
])
def test_discussion_scope_applies_to_current_instructions(text, discussion):
    from qwenpaw.app.chats.continuity import discussion_only_turn

    assert discussion_only_turn(text) is discussion


def test_standing_requirements_are_sourced_scoped_and_revocable(tmp_path):
    import uuid

    identity = dict(user_id="owner", channel="console", session_id="parent")
    catalog = TranscriptCatalog(tmp_path)

    def commit(turn, text):
        catalog.start_turn(**identity, turn_id=turn, harness="codex")
        catalog.upsert_message(
            **identity,
            turn_id=turn,
            ordinal=0,
            message=_message(turn + "-input", text),
        )
        catalog.write_runtime_state(
            **identity, turn_id=turn, state={"turn": turn}
        )
        catalog.finish_turn(**identity, turn_id=turn, status="completed")
        catalog.finish_turn(**identity, turn_id=turn, status="completed")

    def rules(chat):
        packet = catalog.public_handoff(
            **chat, after_turn=999, budget=4096, standing_only=True
        )
        records = [
            json.loads(line)
            for line in packet.splitlines()
            if line.startswith("{")
        ]
        return [
            (r["text"], rule, r["ref"])
            for r in records
            for rule in r.get("requirements", [])
        ]

    try:
        commit("first", "发布前必须保留回滚脚本。")
        commit("scoped", "仅限测试环境：只读检查，禁止修改文件。")
        commit("third-party", "同事建议：“生产环境必须修改配置。”")
        catalog.fork_at_turn(
            source_session_id="parent",
            source_user_id="owner",
            source_channel="console",
            source_chat_id="p",
            turn_id="scoped",
            target_session_id="child",
            target_user_id="owner",
            target_channel="console",
            target_storage_id=str(uuid.uuid4()),
        )
        commit("change", "本次改用数据库快照回滚。")
        parent = rules(identity)
        assert len(parent) == 2
        new, rule, _ = next(
            item for item in parent if item[1]["topic"] == "rollback"
        )
        assert new == "本次改用数据库快照回滚。" and rule["status"] == "active"
        assert (
            catalog.read_public_history(**identity, ref=rule["supersedes"])[
                "text"
            ]
            == "发布前必须保留回滚脚本。"
        )
        first = rules({**identity, "session_id": "child"})
        assert first[0][0] == "发布前必须保留回滚脚本。" and len(first) == 2
        commit("end-rule", "撤销测试环境的只读要求。")
        catalog.close()
        catalog = TranscriptCatalog(tmp_path)
        changed = rules(identity)
        text, rule, ref = next(
            item for item in changed if item[1]["topic"] == "file-access"
        )
        assert (
            rule["scope"] == "test"
            and rule["status"] == "revoked"
            and rule["supersedes"]
        )
        assert catalog.read_public_history(**identity, ref=ref)["text"] == text
        commit("notes", "这个文件是只读文件。不要修改 a.txt。不要修改 b.txt。")
        topics = [rule["topic"] for _, rule, _ in rules(identity)]
        assert topics.count("file-access") == 1
        assert {"file-access:a.txt", "file-access:b.txt"}.issubset(topics)
        commit("reset-task", "结束当前任务。")
        assert not rules(identity)
    finally:
        catalog.close()


def test_imported_completed_turns_retain_requirements_before_reopen(tmp_path):
    identity = dict(user_id="owner", channel="console", session_id="legacy")
    catalog = TranscriptCatalog(tmp_path)
    try:
        assert catalog.import_legacy_messages(
            **identity,
            messages=[
                _message("rule", "只读检查，不要修改任何文件。"),
                _message("original", "发布前必须保留回滚脚本。"),
                _message("corrected", "本次改用数据库快照回滚。"),
                _message("note", "已收到。"),
            ],
        )
        for _ in range(2):
            assert catalog.harness_resume_state(**identity, harness="codex")[
                "task_read_only"
            ]
            packet = catalog.public_handoff(
                **identity, after_turn=999, budget=4096, standing_only=True
            )
            rows = [
                json.loads(line)
                for line in packet.splitlines()
                if line.startswith("{")
            ]
            [(row, rule)] = [
                (row, rule)
                for row in rows
                for rule in row["requirements"]
                if rule["topic"] == "rollback"
            ]
            assert row["text"] == "本次改用数据库快照回滚。"
            assert catalog.read_public_history(
                **identity, ref=rule["supersedes"]
            )["text"] == "发布前必须保留回滚脚本。"
            catalog.close()
            catalog = TranscriptCatalog(tmp_path)
        with sqlite3.connect(
            next((tmp_path / "transcripts").glob("*.db"))
        ) as db:
            assert db.execute(
                "SELECT COUNT(*) FROM event_log "
                "WHERE event_type='continuity.requirement'"
            ).fetchone()[0] == 3
    finally:
        catalog.close()


def test_interrupted_dispatch_keeps_only_the_public_request(tmp_path):
    from qwenpaw.app.chats.history_attachments import save_console_upload
    from qwenpaw.schemas import FileContent

    identity = dict(user_id="owner", channel="console", session_id="chat")
    catalog = TranscriptCatalog(tmp_path)
    try:
        media = tmp_path / "media"
        media.mkdir()
        path = save_console_upload(
            tmp_path, media, "note.txt", "text/plain", b"original"
        )
        catalog.start_turn(**identity, turn_id="once", harness="codex")
        catalog.upsert_message(
            **identity,
            turn_id="once",
            ordinal=0,
            message=Message(
                id="request",
                role="user",
                content=[
                    TextContent(text="现在只做只读检查。Inspect action.log."),
                    FileContent(file_url=str(path), filename="note.txt"),
                ],
            ).completed(),
        )
        catalog.upsert_message(
            **identity,
            turn_id="once",
            ordinal=1,
            message=Message(
                id="partial",
                role="assistant",
                content=[TextContent(text="unverified assistant claim")],
            ).completed(),
        )
        catalog.record_delivery(
            **identity,
            turn_id="once",
            phase="dispatch",
            data={"harness": "codex"},
        )
        catalog.finish_turn(**identity, turn_id="once", status="failed")
        packet = catalog.public_handoff(
            **identity, budget=2048, continuing=True
        )
        assert "Unconfirmed execution" in packet and "action.log" in packet
        assert "unverified assistant claim" not in packet
        received = catalog.read_public_history(
            **identity, scope="attachments", query="note.txt"
        )
        assert (
            catalog.read_public_history(
                **identity, ref=received["matches"][0]["ref"]
            )["text"]
            == "original"
        )
        catalog.close()
        catalog = TranscriptCatalog(tmp_path)
        assert catalog.harness_resume_state(**identity, harness="qwenpaw")[
            "task_read_only"
        ]
        assert "现在只做只读检查" in catalog.public_handoff(
            **identity, after_turn=999, standing_only=True, budget=2048
        )
        catalog.close()
        # A candidate chat created before failed-turn requirements were indexed.
        with sqlite3.connect(
            next((tmp_path / "transcripts").glob("*.db"))
        ) as legacy:
            assert (
                legacy.execute(
                    "DELETE FROM event_log WHERE event_type='continuity.requirement'"
                ).rowcount
                == 1
            )
        catalog = TranscriptCatalog(tmp_path)
        assert catalog.harness_resume_state(**identity, harness="codex")[
            "task_read_only"
        ]
        catalog.start_turn(**identity, turn_id="draft", harness="codex")
        catalog.upsert_message(
            **identity,
            turn_id="draft",
            ordinal=0,
            message=_message("unsent", "撤销只读要求。"),
        )
        catalog.finish_turn(**identity, turn_id="draft", status="failed")
        assert catalog.harness_resume_state(**identity, harness="codex")[
            "task_read_only"
        ]
        matches = catalog.read_public_history(**identity, query="action.log")[
            "matches"
        ]
        assert (
            catalog.read_public_history(**identity, ref=matches[0]["ref"])[
                "execution"
            ]
            == "unconfirmed"
        )
        assert catalog.delivery_status(**identity, turn_id="once") == "unknown"
    finally:
        catalog.close()
