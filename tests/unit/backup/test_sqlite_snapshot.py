# -*- coding: utf-8 -*-
"""SQLite backup consistency and cancellation regressions."""

# pylint: disable=protected-access

import errno
import json
import sqlite3
import subprocess
import sys
import threading
import zipfile
from types import SimpleNamespace

import pytest

from qwenpaw.backup._ops.create_helpers import add_agent_workspaces
from qwenpaw.backup._ops import sqlite_snapshot
from qwenpaw.backup._utils.constants import PREFIX_WORKSPACES


def test_plain_file_staging_write_failure_aborts_worker(tmp_path):
    source = tmp_path / "notes.txt"
    source.write_bytes(b"readable workspace data")
    staging = tmp_path / "staging"
    staging.mkdir()
    # A directory at the output path fails on Windows and POSIX alike.
    (staging / "0").mkdir()

    with pytest.raises(RuntimeError, match="SQLite snapshot failed"):
        sqlite_snapshot.stage_workspace_files([source], staging)


def test_missing_plain_source_is_skipped_while_readable_file_is_staged(
    tmp_path,
):
    missing = tmp_path / "missing.txt"
    source = tmp_path / "notes.txt"
    content = b"workspace data longer than the SQLite header"
    source.write_bytes(content)
    staging = tmp_path / "staging"
    staging.mkdir()

    snapshots, sidecars = sqlite_snapshot.stage_workspace_files(
        [missing, source],
        staging,
    )

    assert snapshots == {str(source): str(staging / "1")}
    assert (staging / "1").read_bytes() == content
    assert sidecars == set()


def test_plain_file_partial_copy_failure_aborts_staging(tmp_path, monkeypatch):
    source = tmp_path / "notes.txt"
    source.write_bytes(b"workspace data longer than the SQLite header")
    staging = tmp_path / "staging"
    staging.mkdir()
    manifest = staging / "manifest.json"
    manifest.write_text(json.dumps([str(source)]), encoding="utf-8")

    def fail_during_copy(handle, copy):
        copy.write(handle.read(1))
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(
        sqlite_snapshot.shutil,
        "copyfileobj",
        fail_during_copy,
    )

    with pytest.raises(OSError) as exc_info:
        sqlite_snapshot._stage(manifest)

    assert exc_info.value.errno == errno.ENOSPC
    assert (staging / "0").read_bytes() == source.read_bytes()[:17]
    # The worker must not replace its input with a successful result manifest.
    assert json.loads(manifest.read_text(encoding="utf-8")) == [str(source)]


def test_live_wal_snapshot_restores_committed_data(tmp_path):
    # One filename covers nesting, custom extensions and URI escaping on
    # Windows too (unlike '?', '#' is a valid Windows filename character).
    filename = "nested/custom memory#name"
    ws = tmp_path / "workspace"
    source = ws / filename
    source.parent.mkdir(parents=True)
    conn = sqlite3.connect(source)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE events(value)")
        conn.execute("INSERT INTO events VALUES ('committed')")
        conn.commit()
        conn.execute("INSERT INTO events VALUES ('uncommitted')")
        with zipfile.ZipFile(tmp_path / "backup.zip", "w") as archive:
            assert add_agent_workspaces(
                archive,
                [("agent", SimpleNamespace(workspace_dir=ws))],
            )
        with zipfile.ZipFile(tmp_path / "backup.zip", "r") as archive:
            assert archive.namelist() == [
                f"{PREFIX_WORKSPACES}agent/{filename}",
            ]
            restored = tmp_path / "restored.db"
            restored.write_bytes(archive.read(archive.namelist()[0]))
        with sqlite3.connect(restored) as snapshot:
            assert snapshot.execute("PRAGMA integrity_check").fetchone() == (
                "ok",
            )
            assert snapshot.execute("SELECT * FROM events").fetchall() == [
                ("committed",),
            ]
            assert snapshot.execute("PRAGMA journal_mode").fetchone() == (
                "delete",
            )
        assert conn.execute("SELECT count(*) FROM events").fetchone() == (2,)
    finally:
        conn.close()


@pytest.mark.parametrize("header", [b"SQLite format 3\0", b"broken header!!!"])
def test_corrupt_sqlite_aborts_instead_of_archiving_raw_file(tmp_path, header):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "auxiliary.db").write_bytes(header + b"x" * 4096)
    (ws / "auxiliary.db-shm").write_bytes(b"x" * 32768)
    with zipfile.ZipFile(tmp_path / "backup.zip", "w") as archive:
        with pytest.raises(RuntimeError, match="SQLite snapshot failed"):
            add_agent_workspaces(
                archive,
                [("agent", SimpleNamespace(workspace_dir=ws))],
            )
        assert archive.namelist() == []


def test_cancel_during_locked_database_snapshot(tmp_path):
    source = tmp_path / "auxiliary.db"
    conn = sqlite3.connect(source)
    conn.execute("CREATE TABLE events(value)")
    conn.commit()
    conn.execute("BEGIN EXCLUSIVE")
    staging = tmp_path / "staging"
    staging.mkdir()
    event = threading.Event()
    timer = threading.Timer(0.3, event.set)
    timer.start()
    try:
        assert (
            sqlite_snapshot.stage_workspace_files([source], staging, event)
            is None
        )
    finally:
        timer.cancel()
        conn.close()


def test_snapshot_deadline_interrupts_busy_retry(tmp_path, monkeypatch):
    source = tmp_path / "auxiliary.db"
    conn = sqlite3.connect(source)
    conn.execute("CREATE TABLE events(value)")
    conn.commit()
    conn.execute("BEGIN EXCLUSIVE")
    monkeypatch.setattr(sqlite_snapshot, "_SNAPSHOT_TIMEOUT_SECONDS", 0)
    try:
        with pytest.raises(TimeoutError, match="SQLite snapshot timed out"):
            sqlite_snapshot._snapshot(source, tmp_path / "snapshot.db")
    finally:
        conn.close()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux POSIX DMS lock")
def test_backup_preserves_live_sqlite_dms_lock(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    source = ws / "auxiliary.db"
    conn = sqlite3.connect(source)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE events(value)")
        conn.commit()
        probe = """
import fcntl, sys
with open(sys.argv[1], 'rb+') as handle:
    try:
        fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 128)
    except BlockingIOError:
        sys.exit(0)
sys.exit(1)
"""

        def assert_locked():
            result = subprocess.run(
                [sys.executable, "-c", probe, str(source) + "-shm"],
                capture_output=True,
                timeout=10,
                check=False,
            )
            assert result.returncode == 0, result.stderr

        assert_locked()
        with zipfile.ZipFile(tmp_path / "backup.zip", "w") as archive:
            assert add_agent_workspaces(
                archive,
                [("agent", SimpleNamespace(workspace_dir=ws))],
            )
        assert_locked()
        conn.execute("INSERT INTO events VALUES (1)")
        conn.commit()
    finally:
        conn.close()
