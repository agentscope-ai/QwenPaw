# -*- coding: utf-8 -*-
"""Exercise offline tool cache maintenance on a disposable workspace."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing

import pytest
from click.testing import CliRunner

from qwenpaw.app.chats.transcript_schema import initialize_database
from qwenpaw.cli.history_cmd import history_group


def _workspace(root, cache="tool_results"):
    config = {
        "tool_result_pruning_config": {
            "tool_results_cache": cache,
            "offload_retention_days": 2,
        },
        "scroll_config": {"db_filename": "scroll.db"},
        "dialog_path": "dialogs",
    }
    (root / "agent.json").write_text(
        json.dumps({"running": {"light_context_config": config}}),
        encoding="utf-8",
    )


def _old(root, name):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("complete output", encoding="utf-8")
    then = time.time() - 3 * 86400
    os.utime(path, (then, then))
    return path


def _run(root, *options):
    return CliRunner().invoke(
        history_group,
        ["prune-tool-results", str(root), *options],
    )


def _apply(root):
    return _run(root, "--apply", "--confirm-stopped")


def test_preview_and_apply_keep_recoverable_results(tmp_path):
    _workspace(tmp_path, "cache")
    cache = tmp_path / "cache"
    orphan = _old(cache, "a" * 32 + ".txt")
    names = [char * 64 + ".txt" for char in "bcdef"]
    retained = [_old(cache, name) for name in names]
    other = _old(cache, "notes.txt")
    recent = cache / ("1" * 32 + ".txt")
    recent.touch()
    for folder, name in [
        ("sessions/web", "session.json"),
        ("dialogs", "day.jsonl"),
    ]:
        directory = tmp_path / folder
        directory.mkdir(parents=True)
        (directory / name).write_text(
            json.dumps(
                {"path": str(retained[0 if name.endswith(".json") else 1])},
            ),
            encoding="utf-8",
        )
    with closing(sqlite3.connect(tmp_path / "scroll.db")) as db:
        db.execute("CREATE TABLE conversation_history (blocks TEXT)")
        db.execute("INSERT INTO conversation_history VALUES (?)", (names[2],))
        db.commit()
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    with closing(sqlite3.connect(transcripts / "chat.db")) as db:
        initialize_database(db)
        db.execute(
            "INSERT INTO content_objects VALUES (?, ?, ?, ?)",
            (
                "key",
                "json-v1",
                json.dumps(names[3]).encode(),
                len(names[3]) + 2,
            ),
        )
        db.execute(
            "INSERT INTO transcript_sessions VALUES ('session','chat','user','web',1)",
        )
        db.execute(
            "INSERT INTO session_runtime VALUES ('session',1,?,NULL,'now')",
            (json.dumps({"result": names[4]}),),
        )
        db.commit()
    preview = _run(tmp_path)
    assert preview.exit_code == 0, preview.output
    assert "eligible=1" in preview.output
    assert orphan.exists()
    assert _run(tmp_path, "--apply").exit_code != 0
    assert orphan.exists()
    result = _apply(tmp_path)
    assert result.exit_code == 0, result.output
    assert "deleted=1" in result.output
    assert not orphan.exists()
    assert all(path.exists() for path in [*retained, recent, other])
    assert "deleted=0" in _apply(tmp_path).output


@pytest.mark.parametrize("cause", ["corrupt", "running", "symlink"])
def test_refuse_incomplete_or_active_history(tmp_path, cause):
    _workspace(tmp_path)
    result = _old(tmp_path / "tool_results", "f" * 32 + ".txt")
    db_path = tmp_path / "transcripts" / "chat.db"
    db_path.parent.mkdir()
    if cause == "corrupt":
        db_path.write_bytes(b"not a database")
    elif cause == "symlink":
        (tmp_path / "sessions").symlink_to(tmp_path, target_is_directory=True)
    else:
        with closing(sqlite3.connect(db_path)) as db:
            initialize_database(db)
            db.execute(
                "INSERT INTO transcript_turns "
                "(session_id,turn_seq,turn_id,status,created_at) "
                "VALUES ('s',1,'turn','running','now')",
            )
            db.commit()
    response = _apply(tmp_path)
    assert response.exit_code == 1, response.output
    assert result.exists()


def test_refuse_unsafe_cache_and_ignore_linked_files(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = _old(tmp_path / "shared", "a" * 32 + ".txt")
    _workspace(root, "../shared")
    assert _apply(root).exit_code == 1
    _workspace(root)
    cache = root / "tool_results"
    cache.symlink_to(outside.parent, target_is_directory=True)
    assert _apply(root).exit_code == 1
    cache.unlink()
    cache.mkdir()
    link = cache / outside.name
    link.symlink_to(outside)
    assert _apply(root).exit_code == 0
    assert link.is_symlink() and outside.exists()
