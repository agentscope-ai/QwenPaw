# -*- coding: utf-8 -*-
"""Regression tests for Windows verbatim paths in chat and SQLite storage."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from qwenpaw.app.chats.event_store import ConversationEventStore
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo.json_repo import JsonChatRepository
from qwenpaw.app.chats.transcript import TranscriptStore
from qwenpaw.app.chats.transcript_catalog import (
    TranscriptCatalog,
    resolve_session_database_path,
)
from qwenpaw.backup._ops.create_helpers import _session_manifest
from qwenpaw.constant import _normalize_resolved_path


@pytest.mark.skipif(
    os.name != "nt",
    reason="Windows verbatim prefixes are Windows-specific",
)
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            r"\\?\C:\Users\runneradmin\.qwenpaw",
            r"C:\Users\runneradmin\.qwenpaw",
        ),
        (
            r"\\?\UNC\server\share\.qwenpaw",
            r"\\server\share\.qwenpaw",
        ),
        (
            r"\\?\Volume{1234}\.qwenpaw",
            r"\\?\Volume{1234}\.qwenpaw",
        ),
        (
            r"C:\Users\runneradmin\.qwenpaw",
            r"C:\Users\runneradmin\.qwenpaw",
        ),
    ],
)
def test_normalize_resolved_path_strips_windows_verbatim_prefix(
    raw: str,
    expected: str,
) -> None:
    assert str(_normalize_resolved_path(Path(raw))) == expected


@pytest.mark.skipif(
    os.name != "nt",
    reason="Verbatim filesystem paths require Windows",
)
@pytest.mark.asyncio
async def test_chat_creation_and_sqlite_stores_support_windows_verbatim_paths(
    tmp_path: Path,
) -> None:
    root_str = str(tmp_path.resolve())
    verbatim_root = (
        Path(root_str)
        if root_str.startswith("\\\\?\\")
        else Path(f"\\\\?\\{root_str}")
    )

    catalog = TranscriptCatalog(verbatim_root)
    try:
        assert (
            resolve_session_database_path(
                verbatim_root,
                session_id="session-1",
                user_id="default",
                channel="console",
            )
            is None
        )

        repo = JsonChatRepository(verbatim_root / "chats.json")
        manager = ChatManager(repo=repo)
        created = await manager.create_chat(
            ChatSpec(
                id="chat-1",
                name="Hello",
                session_id="session-1",
                user_id="default",
                channel="console",
            ),
        )
        assert created.id == "chat-1"

        manifest = _session_manifest(verbatim_root)
        assert manifest[0] == frozenset()
        assert manifest[1] is True

        transcript_db = verbatim_root / "standalone_transcript.db"
        store = TranscriptStore(transcript_db, storage_id="s1")
        try:
            with store._read_connection() as conn:  # pylint: disable=W0212
                assert conn.execute("SELECT 1").fetchone()[0] == 1
        finally:
            store.close()

        event_db = verbatim_root / "events.db"
        event_store = ConversationEventStore(event_db)
        try:
            assert list(event_store.iter_events()) == []
            assert event_store.read_object("missing") is None
        finally:
            event_store.close()
    finally:
        catalog.close()
