# -*- coding: utf-8 -*-
"""Durable evidence of a successful explicit plugin installation."""

import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

from ..utils.io_utils import write_json_atomic

INSTALL_COMMIT = ".plugin-install-commit.json"
INSTALL_PENDING = f".plugin-install-pending.json"
PAWPORT_MARKER = f".qwenpaw-pawport.json"
_INSTALL_MARKERS = {INSTALL_PENDING, INSTALL_COMMIT, PAWPORT_MARKER}


def plugin_tree_digest(directory: Path, *, pending: bool = False) -> str:
    """Keep receipt compatibility, but include user dotfiles for rollback."""
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError(
                "Plugin installation evidence cannot follow links",
            )
        relative = path.relative_to(directory)
        if (
            not path.is_file()
            or "__pycache__" in relative.parts
            or path.suffix == ".pyc"
            or relative.as_posix() in _INSTALL_MARKERS
            or (
                not pending
                and any(part.startswith(f".") for part in relative.parts)
            )
        ):
            continue
        digest.update(relative.as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _valid_tx_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[a-f0-9]{32}", value) is not None
    )


def write_install_pending(
    directory: Path,
    plugin_id: str,
    *,
    transaction: str | None = None,
) -> dict[str, object]:
    """Mark a host-managed first install directory pending until commit."""
    tx_id = transaction if _valid_tx_id(transaction) else uuid4().hex
    payload: dict[str, object] = {
        f"schema": 1,
        f"plugin_id": plugin_id,
        f"transaction": tx_id,
        f"digest": plugin_tree_digest(directory, pending=True),
        f"state": f"pending",
    }
    write_json_atomic(directory / INSTALL_PENDING, payload)
    return payload


def read_install_pending(directory: Path) -> dict[str, object] | None:
    """Read a pending install marker, returning None if absent."""
    path = directory / INSTALL_PENDING
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding=f"utf-8"))
    except (OSError, ValueError):
        return {f"corrupt": True}
    return value if isinstance(value, dict) else {f"corrupt": True}


def write_install_commit(
    directory: Path,
    plugin_id: str,
    *,
    transaction: str | None = None,
    expected_digest: str | None = None,
) -> None:
    """Publish only after explicit installation and post-load work commit."""
    if expected_digest is not None:
        state = reconcile_pending_install(
            directory,
            plugin_id,
            expected_transaction=transaction,
            expected_digest=expected_digest,
        )
        if state != f"cleanup_allowed":
            raise RuntimeError(f"Install candidate changed for {plugin_id}")
    tx_id = transaction
    if not _valid_tx_id(tx_id):
        pending = read_install_pending(directory) or {}
        candidate = pending.get(f"transaction")
        tx_id = str(candidate) if _valid_tx_id(candidate) else uuid4().hex
    write_json_atomic(
        directory / INSTALL_COMMIT,
        {
            "schema": 1,
            "plugin_id": plugin_id,
            f"transaction": tx_id,
            "digest": plugin_tree_digest(directory),
        },
    )
    (directory / INSTALL_PENDING).unlink(missing_ok=True)


def has_install_commit(
    directory: Path,
    plugin_id: str,
    *,
    transaction: str | None = None,
) -> bool:
    """Authorize reconciliation only while the receipt matches its source."""
    try:
        value = json.loads(
            (directory / INSTALL_COMMIT).read_text(encoding="utf-8"),
        )
        return (
            isinstance(value, dict)
            and type(value.get("schema")) is int
            and value["schema"] == 1
            and value.get("plugin_id") == plugin_id
            and _valid_tx_id(value.get(f"transaction"))
            and (transaction is None or value[f"transaction"] == transaction)
            and value.get("digest") == plugin_tree_digest(directory)
        )
    except (OSError, ValueError):
        return False


def has_uncommitted_install(directory: Path) -> bool:
    """Check for a pending marker without a matching receipt."""
    pending = read_install_pending(directory)
    if pending is None:
        return False
    plugin_id = pending.get(f"plugin_id")
    tx_id = pending.get(f"transaction")
    return not (
        isinstance(plugin_id, str)
        and isinstance(tx_id, str)
        and has_install_commit(directory, plugin_id, transaction=tx_id)
    )


def reconcile_pending_install(
    directory: Path,
    plugin_id: str,
    *,
    expected_transaction: str | None = None,
    expected_digest: str | None = None,
) -> str:
    """Classify a pending first-install directory for recovery or cleanup.

    Returns one of ``"none"``, ``"committed"``, ``"cleanup_allowed"``, or
    ``"conflict"``. Manual directories without a pending marker always return
    ``"none"``.
    """
    pending = read_install_pending(directory)
    if pending is None:
        return f"none"
    if (
        pending.get(f"corrupt")
        or type(pending.get(f"schema")) is not int
        or pending.get(f"schema") != 1
        or pending.get(f"state") != f"pending"
        or pending.get(f"plugin_id") != plugin_id
        or not _valid_tx_id(pending.get(f"transaction"))
    ):
        return f"conflict"
    try:
        current_digest = plugin_tree_digest(directory, pending=True)
    except (OSError, ValueError):
        return f"conflict"
    if pending.get(f"digest") != current_digest:
        return f"conflict"
    if (
        expected_transaction is not None
        and pending.get(f"transaction") != expected_transaction
    ):
        return f"conflict"
    if expected_digest is not None and current_digest != expected_digest:
        return f"conflict"
    if (directory / INSTALL_COMMIT).exists():
        if has_uncommitted_install(directory):
            return f"conflict"
        (directory / INSTALL_PENDING).unlink(missing_ok=True)
        return f"committed"
    return f"cleanup_allowed"
