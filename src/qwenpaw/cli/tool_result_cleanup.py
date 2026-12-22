# -*- coding: utf-8 -*-
"""Conservative, offline maintenance of one workspace's tool archives."""
from __future__ import annotations

import json
import re
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path
from typing import Iterator

from ..config.config import LightContextConfig
from ..config.history_path import resolve_history_db_path
from ..utils.sqlite_uri import sqlite_uri

# Offloader UUIDs, deduplicated archives and save_text_output name hints.
_ARCHIVE = re.compile(
    r"(?:[0-9a-f]{64}|(?:[A-Za-z0-9_.-]{1,64}-)?[0-9a-f]{32})[.]txt",
)
# Match the unique suffix even if a path in a JSON string is escaped.
_ID = re.compile(rb"[0-9a-f]{32}(?:[0-9a-f]{32})?[.]txt")


def _directory(root: Path, name: str) -> Path:
    path = root / name
    if path == root or root not in path.parents or path.resolve() != path:
        raise ValueError(f"Expected a dedicated workspace directory: {path}")
    return path


def _files(directory: Path, suffix: str) -> Iterator[Path]:
    """Do not silently skip unreadable directories or linked histories."""
    try:
        entries = list(directory.iterdir())
    except FileNotFoundError:
        return
    for path in entries:
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            yield from _files(path, suffix)
        elif not stat.S_ISREG(mode):
            raise ValueError(f"Cannot verify history entry: {path}")
        elif path.suffix == suffix:
            yield path


def _database_ids(path: Path, *, transcript: bool) -> Iterator[bytes]:
    with closing(sqlite3.connect(sqlite_uri(path, "ro"), uri=True)) as db:
        if transcript:
            running = db.execute(
                "SELECT 1 FROM transcript_turns WHERE status='running' LIMIT 1",
            ).fetchone()
            if running:
                raise ValueError("A conversation still has a running turn")
            # Check the append-only facts and recoverable context revisions
            # as well as the current projection. Objects store UTF-8 JSON.
            queries = (
                "SELECT payload FROM content_objects",
                "SELECT payload_json FROM event_log",
                "SELECT state_json, current_usage_json FROM session_runtime",
                "SELECT error_json FROM transcript_turns",
                "SELECT payload_json FROM transcript_blocks",
                "SELECT envelope_json FROM transcript_messages",
            )
        else:
            queries = ("SELECT * FROM conversation_history",)
        for query in queries:
            for row in db.execute(query):
                for value in row:
                    if isinstance(value, str):
                        value = value.encode()
                    if isinstance(value, bytes):
                        yield from _ID.findall(value)


def _protected_ids(root: Path, config: LightContextConfig) -> Iterator[bytes]:
    for folder, ext in (("sessions", ".json"), (config.dialog_path, ".jsonl")):
        for path in _files(_directory(root, folder), ext):
            with path.open("rb") as stream:
                for line in stream:
                    yield from _ID.findall(line)
    for path in _files(_directory(root, "transcripts"), ".db"):
        yield from _database_ids(path, transcript=True)
    configured = config.scroll_config.db_filename
    if (root / Path(configured).expanduser()).is_symlink():
        raise ValueError("Cannot verify a linked history database")
    history = resolve_history_db_path(root, configured)
    try:
        history.stat()
    except FileNotFoundError:
        return
    yield from _database_ids(history, transcript=False)


def prune_tool_results(root: Path, *, apply: bool) -> str:
    """Finish all reference checks before deleting the first file."""
    root = root.resolve(strict=True)
    agent = json.loads((root / "agent.json").read_text(encoding="utf-8"))
    if not isinstance(agent, dict) or not isinstance(
        agent.get("running", {}),
        dict,
    ):
        raise ValueError("Invalid workspace agent.json")
    config = LightContextConfig.model_validate(
        agent.get("running", {}).get("light_context_config", {}),
    )
    pruning = config.tool_result_pruning_config
    cache = _directory(root, pruning.tool_results_cache)
    cutoff = time.time() - pruning.offload_retention_days * 86400
    candidates = {}
    try:
        entries = list(cache.iterdir())
    except FileNotFoundError:
        entries = []
    for path in entries:
        if not _ARCHIVE.fullmatch(path.name):
            continue
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
            candidates[path] = info
    # Bound the reference set by the number of expired archives, even for
    # large history stores. Finish the scan even if every candidate matches.
    expired_ids = {
        path.name.rsplit("-", 1)[-1].encode() for path in candidates
    }
    protected = (
        {key for key in _protected_ids(root, config) if key in expired_ids}
        if candidates
        else set()
    )
    kept = deleted = 0
    for path, original in candidates.items():
        if path.name.rsplit("-", 1)[-1].encode() in protected:
            kept += 1
            continue
        if apply:
            current = path.lstat()
            if (
                current != original
                or current.st_mtime_ns != original.st_mtime_ns
            ):
                raise ValueError(f"Archive changed during scan: {path}")
            path.unlink()
            deleted += 1
    return (
        f"expired={len(candidates)} referenced={kept} "
        f"eligible={len(candidates) - kept} deleted={deleted}"
    )
