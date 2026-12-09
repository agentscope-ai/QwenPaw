# -*- coding: utf-8 -*-
"""Offline maintenance uses the online migration contract."""

import json
import runpy
import sys
from pathlib import Path

import pytest

from qwenpaw.app.chats import transcript
from qwenpaw.app.chats.models import ChatSpec, ChatsFile
from qwenpaw.app.chats.legacy_maintenance import maintain_workspace
from qwenpaw.app.chats.session import DatabaseSession, session_filename
from qwenpaw.exceptions import LegacyMigrationError
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog


@pytest.mark.asyncio
async def test_maintenance_preview_migrate_and_repeat(tmp_path):
    chat = ChatSpec(id="chat", session_id="session", user_id="", channel="")
    (tmp_path / "chats.json").write_text(
        ChatsFile(chats=[chat]).model_dump_json(),
    )
    legacy = tmp_path / "sessions"
    legacy.mkdir()
    state = {"agent": {"state": {"context": []}, "final": True}}
    (legacy / "session.json").write_text(json.dumps(state))
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    preview = await maintain_workspace(tmp_path, chat_id="chat")
    assert preview[0]["action"] == "migrate"
    assert before == {
        p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
    }
    results = await maintain_workspace(tmp_path, chat_id="chat", apply=True)
    assert results[0]["result"] == "ok"
    catalog = TranscriptCatalog(tmp_path)
    try:
        assert (
            catalog.read_runtime_state(
                session_id="session",
                user_id="",
                channel="",
            ).state
            == state
        )
        assert (
            catalog._catalog_row(
                session_id="session",
                user_id="",
                channel="",
            )["storage_id"]
            == "chat"
        )
    finally:
        catalog.close()
    repeated = await maintain_workspace(tmp_path, all_chats=True, apply=True)
    assert repeated[0]["result"] == "ok"
    assert not list(tmp_path.rglob("*.bak"))
    assert not list(tmp_path.rglob("*backup*"))
    assert (tmp_path / "chats.json").read_bytes() == before[
        tmp_path / "chats.json"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_db", [False, True])
async def test_batch_maintenance_continues_after_missing_source(
    tmp_path,
    missing_db,
):
    chats = [
        ChatSpec(id=name, session_id=name, user_id="", channel="")
        for name in ("missing", "recover", "native")
    ]
    (tmp_path / "chats.json").write_text(
        ChatsFile(chats=chats).model_dump_json(),
    )
    legacy = tmp_path / "sessions"
    legacy.mkdir()
    (legacy / "recover.json").write_text('{"agent": {"recovered": true}}')
    catalog = TranscriptCatalog(tmp_path)
    try:
        for name in ("missing", "recover"):
            catalog.record_legacy_migration(
                session_id=name,
                user_id="",
                channel="",
            )
        catalog.write_runtime_state(
            session_id="native",
            user_id="",
            channel="",
            state={"native": True},
        )
    finally:
        catalog.close()
    if missing_db:
        (tmp_path / "transcripts" / "missing.db").unlink()
    results = await maintain_workspace(tmp_path, all_chats=True, apply=True)
    assert [r["result"] for r in results] == ["error", "ok", "ok"]
    assert results[1]["action"] == "reset-and-migrate"
    assert results[2]["action"] == "skip"
    catalog = TranscriptCatalog(tmp_path)
    try:
        assert catalog.has_incomplete_legacy_migration(
            session_id="missing",
            user_id="",
            channel="",
        )
        assert catalog.read_runtime_state(
            session_id="recover",
            user_id="",
            channel="",
        ).state == {"agent": {"recovered": True}}
        assert catalog.read_runtime_state(
            session_id="native",
            user_id="",
            channel="",
        ).state == {"native": True}
    finally:
        catalog.close()


@pytest.mark.asyncio
async def test_native_backend_preflight_does_not_delete_import(tmp_path):
    chat = ChatSpec(id="chat", session_id="session", user_id="", channel="")
    (tmp_path / "chats.json").write_text(
        ChatsFile(chats=[chat]).model_dump_json(),
    )
    legacy = tmp_path / "sessions"
    legacy.mkdir()
    (legacy / "session.json").write_text('{"agent": {}}')
    bindings = tmp_path / "harnesses"
    bindings.mkdir()
    (bindings / "codex_sessions.json").write_text('{"session": "thread"}')
    catalog = TranscriptCatalog(tmp_path)
    try:
        catalog.record_legacy_migration(
            session_id="session",
            user_id="",
            channel="",
        )
    finally:
        catalog.close()
    path = tmp_path / "transcripts" / "chat.db"
    before = path.read_bytes()
    results = await maintain_workspace(tmp_path, chat_id="chat", apply=True)
    assert results[0]["result"] == "error"
    assert "online backend" in results[0]["error"]
    assert path.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("registered", [False, True])
async def test_acp_keeps_empty_channel_and_console_partition(
    tmp_path,
    registered,
):
    sid = "acp-session"
    uid = "acp_acp-sess"
    legacy = tmp_path / "sessions"
    legacy.mkdir()
    source = legacy / session_filename(sid, uid)
    source.write_text('{"agent": {"acp": true}}')
    catalog = TranscriptCatalog(tmp_path)
    try:
        catalog.record_legacy_migration(
            session_id=sid,
            user_id=uid,
            channel="",
        )
        catalog.write_runtime_state(
            session_id=sid,
            user_id=uid,
            channel="console",
            state={"console": True},
        )
        acp_id = catalog._catalog_row(
            session_id=sid,
            user_id=uid,
            channel="",
        )["storage_id"]
        console_id = catalog._catalog_row(
            session_id=sid,
            user_id=uid,
            channel="console",
        )["storage_id"]
    finally:
        catalog.close()
    if registered:
        chat = ChatSpec(
            id=acp_id,
            storage_id=acp_id,
            session_id=sid,
            user_id=uid,
            channel="",
        )
        (tmp_path / "chats.json").write_text(
            ChatsFile(chats=[chat]).model_dump_json(),
        )
    console_path = tmp_path / "transcripts" / (console_id + ".db")
    before = console_path.read_bytes()
    results = await maintain_workspace(tmp_path, all_chats=True, apply=True)
    assert len(results) == 2
    assert all(result["result"] == "ok" for result in results)
    assert console_path.read_bytes() == before
    catalog = TranscriptCatalog(tmp_path)
    try:
        assert (
            catalog._catalog_row(
                session_id=sid,
                user_id=uid,
                channel="",
            )["storage_id"]
            == acp_id
        )
        assert catalog.read_runtime_state(
            session_id=sid,
            user_id=uid,
            channel="",
        ).state == {"agent": {"acp": True}}
        assert (tmp_path / "chats.json").exists() == registered
    finally:
        catalog.close()


@pytest.mark.asyncio
async def test_conflicting_chat_channel_never_recreates_catalog_database(
    tmp_path,
):
    sid = "session"
    uid = "acp_user"
    legacy = tmp_path / "sessions"
    legacy.mkdir()
    (legacy / session_filename(sid, uid)).write_text('{"agent": {}}')
    catalog = TranscriptCatalog(tmp_path)
    try:
        catalog.record_legacy_migration(
            session_id=sid,
            user_id=uid,
            channel="",
        )
        storage = catalog._catalog_row(
            session_id=sid,
            user_id=uid,
            channel="",
        )["storage_id"]
    finally:
        catalog.close()
    path = tmp_path / "transcripts" / (storage + ".db")
    path.unlink()
    wrong = ChatSpec(
        id=storage,
        storage_id=storage,
        session_id=sid,
        user_id=uid,
        channel="console",
    )
    (tmp_path / "chats.json").write_text(
        ChatsFile(chats=[wrong]).model_dump_json(),
    )
    catalog = TranscriptCatalog(tmp_path, recover_on_open=False)
    try:
        with pytest.raises(ValueError, match="identity mismatch"):
            catalog.reset_incomplete_migration(
                session_id=sid,
                user_id=uid,
                channel="console",
            )
    finally:
        catalog.close()
    results = await maintain_workspace(tmp_path, all_chats=True, apply=True)
    assert results[0]["result"] == "error"
    assert "identity mismatch" in results[0]["error"]
    assert not path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("offline", [False, True])
@pytest.mark.parametrize(
    "interruption",
    ["schema", "marker", "publish", "published"],
)
async def test_recovery_publication_interruption_can_retry(
    tmp_path,
    monkeypatch,
    offline,
    interruption,
):
    """Restart after replacement failure without losing ACP identity."""
    identity = dict(session_id="session", user_id="", channel="")
    console = dict(identity, channel="console")
    legacy = tmp_path / "sessions"
    legacy.mkdir()
    state = {"agent": {"recovered": True}}
    source = legacy / "session.json"
    source.write_text(json.dumps(state))
    catalog = TranscriptCatalog(tmp_path)
    catalog.record_legacy_migration(**identity)
    catalog.write_runtime_state(**console, state={"console": True})
    storage = catalog.storage_id_for(**identity)
    target = tmp_path / "transcripts" / (storage + ".db")
    other = (
        tmp_path / "transcripts" / (catalog.storage_id_for(**console) + ".db")
    )
    original_console = other.read_bytes()
    session = DatabaseSession(catalog=catalog, legacy_save_dir=str(legacy))
    original_replace = Path.replace

    def fail(*args, **kwargs):
        raise OSError("injected replacement interruption")

    def interrupted_replace(path, destination):
        if destination == target:
            if interruption == "published":
                original_replace(path, destination)
            fail()
        return original_replace(path, destination)

    try:
        with monkeypatch.context() as patch:
            if interruption == "schema":
                patch.setattr(transcript, "initialize_database", fail)
            elif interruption == "marker":
                patch.setattr(
                    transcript.TranscriptStore,
                    "record_legacy_migration",
                    fail,
                )
            else:
                patch.setattr(Path, "replace", interrupted_replace)
            with pytest.raises(LegacyMigrationError):
                await session.ensure_legacy_migrated(**identity)
        assert target.exists() == (interruption == "published")
    finally:
        catalog.close()
    if offline:
        result = await maintain_workspace(
            tmp_path,
            storage_id=storage,
            apply=True,
        )
        assert result[0]["result"] == "ok"
    catalog = TranscriptCatalog(tmp_path)
    try:
        session = DatabaseSession(
            catalog=catalog,
            legacy_save_dir=str(legacy),
        )
        if not offline:
            await session.ensure_legacy_migrated(**identity)
        assert session._migration_complete(**identity)
        row = catalog._conn.execute(
            "SELECT session_id, user_id, channel FROM transcript_files "
            "WHERE storage_id = ?",
            (storage,),
        ).fetchone()
        assert tuple(row) == ("session", "", "")
        assert catalog.storage_id_for(**identity) == storage
        assert catalog.read_runtime_state(**identity).state == state
        assert other.read_bytes() == original_console
        assert json.loads(source.read_text()) == state
        assert not list(target.parent.glob("*.migrating*"))
    finally:
        catalog.close()


def test_unified_cleanup_script_workspace_mode(tmp_path, monkeypatch, capsys):
    chat = ChatSpec(id="chat", session_id="session", user_id="", channel="")
    (tmp_path / "chats.json").write_text(
        ChatsFile(chats=[chat]).model_dump_json(),
    )
    legacy = tmp_path / "sessions"
    legacy.mkdir()
    (legacy / "session.json").write_text('{"agent": {"final": true}}')
    script = Path(__file__).parents[4] / "scripts/cleanup_legacy_sessions.py"
    args = [str(script), "--workspace", str(tmp_path), "--chat-id", "chat"]
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    for apply in (False, True):
        monkeypatch.setattr(
            sys,
            "argv",
            args + (["--apply", "--offline"] if apply else []),
        )
        runpy.run_path(str(script), run_name="__main__")
        result = json.loads(capsys.readouterr().out)[0]
        assert result["result"] == ("ok" if apply else "preview")
        assert result["action"] == "migrate"
        assert result["channel"] == ""
        if not apply:
            assert before == {
                p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
            }
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(script),
            "--workspace",
            str(tmp_path),
            "--all",
            "--apply",
            "--offline",
        ],
    )
    runpy.run_path(str(script), run_name="__main__")
    assert json.loads(capsys.readouterr().out)[0]["action"] == "cleanup"


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["db", "--workspace", "workspace", "--all"],
        ["db", "--chat-id", "chat"],
        ["--workspace", "workspace"],
        ["db", "--apply"],
        ["--workspace", "workspace", "--all", "--apply"],
    ],
)
def test_unified_cleanup_script_rejects_invalid_selection(
    monkeypatch,
    arguments,
):
    script = Path(__file__).parents[4] / "scripts/cleanup_legacy_sessions.py"
    monkeypatch.setattr(sys, "argv", [str(script), *arguments])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script), run_name="__main__")
    assert exc.value.code == 2
