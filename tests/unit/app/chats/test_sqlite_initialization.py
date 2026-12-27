# -*- coding: utf-8 -*-
"""Regression tests for new chat databases on exFAT (#9336)."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from qwenpaw.app.chats import event_store, transcript
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.utils.sqlite_uri import sqlite_uri


@pytest.mark.parametrize("precreated", [False, True])
def test_new_catalog_survives_inode_change(tmp_path, monkeypatch, precreated):
    path = tmp_path / "transcript_catalog.db"
    if precreated:
        path.touch()
    connect = sqlite3.connect

    def open_catalog(*args, **kwargs):
        monkeypatch.setattr(sqlite3, "connect", connect)
        connection = connect(*args, **kwargs)
        # Simulate a changed inode on ordinary POSIX filesystems. On affected
        # exFAT volumes SQLite has already written a probe byte, so let the
        # real inode change happen. Windows disallows replacing open files.
        if os.name == "posix" and path.stat().st_size == 0:
            copy = path.with_suffix(".copy")
            copy.write_bytes(path.read_bytes())
            copy.replace(path)
        return connection

    monkeypatch.setattr(sqlite3, "connect", open_catalog)
    with closing(TranscriptCatalog(tmp_path, recover_on_open=False)):
        uri = sqlite_uri(path.resolve(), "ro")
        with closing(sqlite3.connect(uri, uri=True)) as reader:
            mode = reader.execute("PRAGMA journal_mode").fetchone()[0]
            assert mode == "delete"
            rows = reader.execute("SELECT * FROM transcript_files")
            assert rows.fetchall() == []


@pytest.mark.parametrize(
    ("module", "store"),
    [
        (transcript, transcript.TranscriptStore),
        (event_store, event_store.ConversationEventStore),
    ],
)
def test_wal_before_schema(tmp_path: Path, monkeypatch, module, store):
    initialize = module.initialize_database
    modes = []

    def record_mode(connection):
        modes.append(connection.execute("PRAGMA journal_mode").fetchone()[0])
        initialize(connection)

    monkeypatch.setattr(module, "initialize_database", record_mode)
    with closing(store(tmp_path / "session.db")):
        assert modes == ["wal"]
