# -*- coding: utf-8 -*-
"""Helpers for creating backups: agents, global config, secrets, skill pool."""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .._utils.constants import (
    PREFIX_CONFIG,
    PREFIX_SECRETS,
    PREFIX_SKILL_POOL,
    PREFIX_WORKSPACES,
)
from .._utils.history_sqlite import (
    archive_history_db_filename,
    configured_history_db_path,
    history_agent_config_bytes,
)
from ...constant import CONFIG_FILE, SECRET_DIR, WORKING_DIR
from ...utils.sqlite_uri import sqlite_uri
from ...agents.context.scroll.history import (
    backup_history_database,
    validate_history_database,
)
from .sqlite_snapshot import stage_workspace_files

logger = logging.getLogger(__name__)


class BackupCancelled(Exception):
    """Raised when cooperative cancellation stops archive creation."""


_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
_ZIP_MAX_TIME = (2107, 12, 31, 23, 59, 58)


def _zip_add_file(zf: zipfile.ZipFile, path, arcname: str) -> None:
    """Add *path* under *arcname* with a ZIP-safe member timestamp.

    ``ZipFile.write`` copies the file's mtime into the member header, and
    the ZIP format cannot represent dates before 1980 or after
    2107-12-31 23:59:58 — one old (for example a skill checked out with a
    historical mtime) or far-future-dated file would abort the whole
    backup. Record the clamped time instead, stream the bytes through
    ``shutil.copyfileobj`` so peak memory stays bounded, and keep the
    permission bits on POSIX.
    """
    path = Path(path)
    try:
        st = path.stat()
        stamp = time.localtime(st.st_mtime)[:6]
    except (OSError, OverflowError, ValueError):
        st = None
        stamp = None
    if not stamp or stamp < _ZIP_EPOCH:
        stamp = _ZIP_EPOCH
    elif stamp > _ZIP_MAX_TIME:
        stamp = _ZIP_MAX_TIME
    info = zipfile.ZipInfo(arcname, date_time=stamp)
    info.compress_type = zf.compression
    if st is not None:
        info.external_attr = (st.st_mode & 0xFFFF) << 16
        # Parity with ZipFile.write: file_size drives automatic ZIP64.
        info.file_size = st.st_size
    with path.open("rb") as source, zf.open(info, "w") as target:
        shutil.copyfileobj(source, target)


def _add_plugin_workspace(zf, aid, workspace, store, stop_event) -> bool:
    """Feed a provider's portable export through the existing archive path."""
    chats = workspace / "chats.json"
    before = chats.read_bytes() if chats.exists() else None
    with tempfile.TemporaryDirectory(prefix="qwenpaw-storage-backup-") as tmp:
        root = Path(tmp)
        portable = root / "workspace"
        portable.mkdir()
        # Never include stale SQLite state left by a previous selection.
        entries = [
            path
            for path in workspace.rglob("*")
            if path.is_file()
            and path.relative_to(workspace).parts[0] != "transcripts"
            and not path.relative_to(workspace)
            .parts[0]
            .startswith(
                "transcript_catalog.db",
            )
            and path != workspace / "chats.json"
        ]
        (root / "files").mkdir()
        staged = stage_workspace_files(entries, root / "files", stop_event)
        if staged is None:
            return False
        snapshots, sidecars = staged
        for entry in entries:
            if str(entry) in sidecars:
                continue
            source = snapshots.get(str(entry))
            if source is None:
                raise RuntimeError("Workspace changed; retry backup")
            target = portable / entry.relative_to(workspace)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        export = root / "sessions"
        export.mkdir()
        store.export_workspace_snapshot(export)
        if not (export / "transcript_catalog.db").is_file():
            raise RuntimeError("Session storage export has no catalog")
        manifest = _session_manifest(export)
        after = chats.read_bytes() if chats.exists() else None
        if before != after or (
            before is not None
            and (
                manifest[3] is None
                or json.loads(before) != json.loads(manifest[3])
            )
        ):
            raise RuntimeError("Chat directory changed; retry backup")
        _validate_session_snapshots(
            export,
            {str(path): str(path) for path in export.rglob("*.db")},
            manifest,
        )
        for path in export.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(export)
            if not (
                relative.as_posix() in {"chats.json", "transcript_catalog.db"}
                or (
                    len(relative.parts) == 2
                    and relative.parts[0] == "transcripts"
                    and path.suffix == ".db"
                )
            ):
                raise RuntimeError("Unexpected file in session storage export")
            target = portable / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        config_path = portable / "agent.json"
        config = json.loads(config_path.read_bytes())
        # Restores are self-contained and never overwrite an external database.
        config["session_storage"] = {"backend": "sqlite", "options": {}}
        config_path.write_text(json.dumps(config), encoding="utf-8")
        return add_agent_workspaces(
            zf,
            [(aid, SimpleNamespace(workspace_dir=portable))],
            stop_event=stop_event,
        )


def _session_manifest(workspace: Path) -> tuple:
    """Capture directory metadata so concurrent changes fail the backup."""
    staged = tuple((workspace / "transcripts").glob(".deleting-*.db"))
    if staged:
        raise RuntimeError("conversation deletion cleanup is pending")
    paths = frozenset((workspace / "transcripts").glob("*.db"))
    catalog = workspace / "transcript_catalog.db"
    rows: tuple[tuple[str, str, str, str], ...] = ()
    if catalog.exists():
        connection = sqlite3.connect(
            sqlite_uri(catalog.resolve(), "ro"),
            uri=True,
        )
        try:
            has_deletion_operations = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                "AND name = 'deletion_operations'",
            ).fetchone()
            if has_deletion_operations is not None:
                pending = connection.execute(
                    "SELECT operation_id FROM deletion_operations LIMIT 1",
                ).fetchone()
                if pending is not None:
                    raise RuntimeError(
                        "conversation deletion cleanup is pending",
                    )
            rows = tuple(
                connection.execute(
                    "SELECT storage_id, session_id, user_id, channel "
                    "FROM transcript_files ORDER BY storage_id",
                ),
            )
        finally:
            connection.close()
        if any(
            workspace / "transcripts" / (row[0] + ".db") not in paths
            for row in rows
        ):
            raise RuntimeError("conversation catalog references missing DB")
        owned_storage_ids = {row[0] for row in rows}
        if any(path.stem not in owned_storage_ids for path in paths):
            raise RuntimeError("unowned transcript database")
    chats = workspace / "chats.json"
    chat_bytes = chats.read_bytes() if chats.exists() else None
    chat_identities = set()
    if chat_bytes is not None:
        by_identity = {tuple(row[1:]): row[0] for row in rows}
        for chat in json.loads(chat_bytes).get("chats", []):
            identity = (
                chat.get("session_id", ""),
                chat.get("user_id", ""),
                chat.get("channel", "console"),
            )
            storage_id = by_identity.get(identity)
            if storage_id is not None and chat.get("storage_id") != storage_id:
                raise RuntimeError("chat directory and catalog disagree")
            chat_identities.add((*identity, chat.get("storage_id")))
    return (
        paths,
        catalog.exists(),
        rows,
        chat_bytes,
        frozenset(chat_identities),
    )


def _validate_session_snapshots(
    workspace: Path,
    snapshots: dict[str, str],
    manifest: tuple,
) -> None:
    """Verify staged conversation identities against the captured manifest."""
    databases = sorted(manifest[0])
    catalog = workspace / "transcript_catalog.db"
    if manifest[1]:
        databases.append(catalog)
    for database in databases:
        snapshot = snapshots.get(str(database))
        if snapshot is None:
            raise RuntimeError("conversation database snapshot missing")
        connection = sqlite3.connect(snapshot)
        try:
            if database == catalog:
                rows = tuple(
                    connection.execute(
                        "SELECT storage_id, session_id, user_id, channel "
                        "FROM transcript_files ORDER BY storage_id",
                    ),
                )
                if rows != manifest[2]:
                    raise RuntimeError("conversation catalog changed")
            else:
                expected = next(
                    (row for row in manifest[2] if row[0] == database.stem),
                    None,
                )
                if expected is not None:
                    actual = connection.execute(
                        "SELECT storage_id, session_id, user_id, channel "
                        "FROM transcript_sessions",
                    ).fetchall()
                    if actual != [expected]:
                        raise RuntimeError("conversation DB identity mismatch")
        finally:
            connection.close()


def add_agent_workspaces(  # pylint: disable=too-many-branches
    zf: zipfile.ZipFile,
    valid_agents: list[tuple[str, Any]],
    progress_callback=None,
    stop_event=None,
    sqlite_session_exports: list[str] | None = None,
) -> bool:
    """Add each agent's workspace directory to the zip.

    Returns:
        False if stop_event was set (cancelled), True otherwise.

    Raises:
        BackupCancelled: If cancellation interrupts a history snapshot.
    """

    def check_cancelled() -> None:
        if stop_event and stop_event.is_set():
            raise BackupCancelled()

    total = len(valid_agents)
    from ...app.chats.storage_factory import (
        live_session_storage,
        storage_config,
    )
    from ...exceptions import ConfigurationException

    # Validate all selected providers before writing any workspace. A complete
    # backup must not silently omit an explicitly selected stopped workspace.
    plugin_stores = {}
    for aid, ref in valid_agents:
        if stop_event and stop_event.is_set():
            return False
        ws = Path(ref.workspace_dir).expanduser().resolve()
        store = live_session_storage(ws)
        try:
            backend = (
                store.selection if store is not None else storage_config(ws)
            ).backend
        except ConfigurationException:
            logger.warning(
                "Could not read session storage configuration for workspace %s; "
                "backing up local SQLite files only",
                ws,
            )
            backend = "sqlite"
        if backend != "sqlite":
            if store is None:
                raise ConfigurationException(
                    f"Start workspace '{aid}' before backing up plugin storage; "
                    "no backup was published",
                )
            plugin_stores[aid] = store
    logger.info(
        "Backing up %d agent(s): %s",
        total,
        [aid for aid, _ in valid_agents],
    )

    for i, (aid, ref) in enumerate(valid_agents):
        if stop_event and stop_event.is_set():
            return False

        if progress_callback:
            progress_callback(i, total, aid)

        ws = Path(ref.workspace_dir).expanduser().resolve()
        if ws.is_dir():
            store = plugin_stores.get(aid)
            if store is not None:
                if not _add_plugin_workspace(zf, aid, ws, store, stop_event):
                    return False
                if sqlite_session_exports is not None:
                    sqlite_session_exports.append(aid)
                continue
            manifest = _session_manifest(ws)
            file_count = 0
            skipped = 0
            with tempfile.TemporaryDirectory(
                prefix=f"qwenpaw-history-{aid}-",
            ) as snapshot_dir:
                staging = Path(snapshot_dir)
                entries = [
                    entry for entry in sorted(ws.rglob("*")) if entry.is_file()
                ]
                staged = stage_workspace_files(entries, staging, stop_event)
                if staged is None:
                    return False
                snapshots, sidecars = staged
                config_path = Path(
                    snapshots.get(str(ws / "agent.json"), staging / "absent"),
                )
                history_db = configured_history_db_path(
                    ws,
                    config_path=config_path,
                )
                history_filename = archive_history_db_filename(ws, history_db)
                if history_db.is_relative_to(ws):
                    history_snapshot = snapshots.get(str(history_db))
                    if history_snapshot is not None:
                        validate_history_database(
                            history_snapshot,
                            check_integrity=False,
                        )
                elif history_db.is_file():
                    external_snapshot = staging / "history.db"
                    backup_history_database(
                        history_db,
                        external_snapshot,
                        check_cancelled=check_cancelled,
                    )
                    _zip_add_file(
                        zf,
                        external_snapshot,
                        f"{PREFIX_WORKSPACES}{aid}/{history_filename}",
                    )
                    file_count += 1
                _validate_session_snapshots(ws, snapshots, manifest)
                if manifest[3] is not None:
                    zf.writestr(
                        f"{PREFIX_WORKSPACES}{aid}/chats.json",
                        manifest[3],
                    )
                    file_count += 1
                for entry in entries:
                    if stop_event and stop_event.is_set():
                        return False
                    if str(entry) in sidecars or entry == ws / "chats.json":
                        continue
                    source = snapshots.get(str(entry))
                    if source is None:
                        skipped += 1
                        logger.warning(
                            "Skipping inaccessible backup file: %s",
                            entry,
                        )
                        continue
                    rel = entry.relative_to(ws).as_posix()
                    arcname = f"{PREFIX_WORKSPACES}{aid}/{rel}"
                    if rel == "agent.json":
                        zf.writestr(
                            arcname,
                            history_agent_config_bytes(
                                Path(source).read_bytes(),
                                history_filename,
                            ),
                        )
                    else:
                        _zip_add_file(zf, source, arcname)
                    file_count += 1
                current_manifest = _session_manifest(ws)
                if (
                    current_manifest[:3] != manifest[:3]
                    or current_manifest[4] != manifest[4]
                ):
                    raise RuntimeError(
                        "conversation metadata changed; retry backup",
                    )
            if skipped:
                logger.warning(
                    "Agent '%s': skipped %d file(s) that could not be "
                    "added to the backup",
                    aid,
                    skipped,
                )
            logger.debug(
                "Agent '%s': %d file(s) added from %s",
                aid,
                file_count,
                ws,
            )
        else:
            logger.warning(
                "Agent '%s' workspace directory not found: %s",
                aid,
                ws,
            )

    return not (stop_event and stop_event.is_set())


def add_global_config(zf: zipfile.ZipFile) -> None:
    """Add the global config file to the zip."""
    cfg_src = WORKING_DIR / CONFIG_FILE
    if cfg_src.is_file():
        _zip_add_file(zf, cfg_src, PREFIX_CONFIG)
        logger.info("Global config added to backup: %s", cfg_src)
    else:
        logger.warning(
            "include_global_config=True but config file not found: %s",
            cfg_src,
        )


def add_secrets(zf: zipfile.ZipFile, stop_event=None) -> bool:
    """Add all files from the secrets directory to the zip.

    Returns ``False`` if *stop_event* was set before or during the operation
    (cancelled), ``True`` otherwise.
    """
    if not SECRET_DIR.is_dir():
        logger.warning("Secrets directory not found")
        return True
    file_count = 0
    for entry in sorted(SECRET_DIR.rglob("*")):
        if stop_event and stop_event.is_set():
            return False
        if entry.is_file():
            arcname = (
                f"{PREFIX_SECRETS}{entry.relative_to(SECRET_DIR).as_posix()}"
            )
            _zip_add_file(zf, entry, arcname)
            file_count += 1
    logger.info("Secrets backed up: %d file(s)", file_count)
    return True


def add_skill_pool(zf: zipfile.ZipFile, stop_event=None) -> bool:
    """Add all files from the skill pool directory to the zip.

    Returns ``False`` if *stop_event* was set before or during the operation
    (cancelled), ``True`` otherwise.
    """
    from ...agents.skill_system.store import get_skill_pool_dir

    skill_pool_dir = get_skill_pool_dir()
    if not skill_pool_dir.is_dir():
        logger.warning("Skill pool directory not found: %s", skill_pool_dir)
        return True
    logger.info("Backing up skill pool from %s", skill_pool_dir)
    file_count = 0
    for entry in sorted(skill_pool_dir.rglob("*")):
        if stop_event and stop_event.is_set():
            return False
        if entry.is_file():
            rel = entry.relative_to(skill_pool_dir).as_posix()
            arcname = f"{PREFIX_SKILL_POOL}{rel}"
            logger.debug("  Adding %s", arcname)
            _zip_add_file(zf, entry, arcname)
            file_count += 1
    logger.info("Skill pool backed up: %d file(s)", file_count)
    return True


def add_files_to_zip(
    zf: zipfile.ZipFile,
    meta,
    progress_callback=None,
    stop_event=None,
    valid_agents=None,
) -> list[str]:
    """Add files to zip based on backup scope.

    Args:
        zf: ZipFile object to write to
        meta: Backup metadata with scope information
        progress_callback: Optional callback(current_index, total, agent_id)
        stop_event: Optional threading.Event to support cancellation
        valid_agents: Pre-computed ``(aid, ref)`` pairs to back up.
                      Empty list when meta.scope.include_agents is False.

    Returns:
        List of agent IDs that were backed up, or empty list if cancelled
    """
    if valid_agents is None:
        valid_agents = []

    if valid_agents and not add_agent_workspaces(
        zf,
        valid_agents,
        progress_callback,
        stop_event,
        sqlite_session_exports=meta.sqlite_session_exports,
    ):
        return []

    if meta.scope.include_global_config:
        add_global_config(zf)
    if meta.scope.include_secrets:
        if not add_secrets(zf, stop_event):
            return []
    if meta.scope.include_skill_pool:
        if not add_skill_pool(zf, stop_event):
            return []

    return [aid for aid, _ in valid_agents]
