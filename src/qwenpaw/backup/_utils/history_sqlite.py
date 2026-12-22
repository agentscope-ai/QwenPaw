# -*- coding: utf-8 -*-
"""Locate SQLite history and prepare portable backup configuration."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from ...config.history_path import (
    DEFAULT_HISTORY_DB_FILENAME,
    resolve_history_db_path,
)

logger = logging.getLogger(__name__)

SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def history_agent_config_bytes(
    content: bytes,
    archive_filename: str,
) -> bytes:
    """Normalize the archive config without rewriting the live workspace."""
    try:
        data = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return content
    config = data
    for key in (f"running", f"light_context_config", f"scroll_config"):
        if not isinstance(config, dict):
            return content
        config = config.get(key)
    if isinstance(config, dict):
        config[f"db_filename"] = archive_filename
        return json.dumps(data, ensure_ascii=False, indent=2).encode(f"utf-8")
    return content


def _light_context_config(agent_json: Path) -> dict:
    """Read path settings without migrating or rewriting live config."""
    if agent_json.is_file():
        try:
            data = json.loads(agent_json.read_text(encoding="utf-8"))
            config = data.get("running", {}).get("light_context_config", {})
            if isinstance(config, dict):
                return config
        except (AttributeError, UnicodeError, json.JSONDecodeError, OSError):
            logger.warning(
                "Could not read history settings from %s",
                agent_json,
            )
    return {}


def configured_history_db_path(
    workspace: Path,
    *,
    config_path: Path | None = None,
) -> Path:
    """Return the configured history path without side effects."""
    workspace = workspace.expanduser().resolve()
    config = _light_context_config(config_path or workspace / "agent.json")
    scroll = config.get("scroll_config")
    filename = scroll.get("db_filename") if isinstance(scroll, dict) else None
    if not isinstance(filename, str) or not filename.strip():
        filename = DEFAULT_HISTORY_DB_FILENAME
    return resolve_history_db_path(workspace, filename)


def configured_dialog_path(workspace: Path, config_path: Path) -> Path:
    """Return the directory used for offloaded conversation messages."""
    value = _light_context_config(config_path).get("dialog_path", "dialog")
    directory = value if isinstance(value, str) else "dialog"
    return (workspace / directory).resolve()


def archive_history_db_filename(workspace: Path, db_path: Path) -> str:
    """Choose a portable snapshot path without replacing workspace files."""
    if db_path.is_relative_to(workspace):
        return db_path.relative_to(workspace).as_posix()
    filename = DEFAULT_HISTORY_DB_FILENAME
    index = 0
    while any(
        (workspace / f"{filename}{suffix}").exists()
        or (workspace / f"{filename}{suffix}").is_symlink()
        for suffix in (f"", *SQLITE_SIDECAR_SUFFIXES)
    ):
        index += 1
        filename = f"history-{index}.db"
    return filename
