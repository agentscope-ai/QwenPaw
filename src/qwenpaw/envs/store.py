# -*- coding: utf-8 -*-
"""Reading and writing environment variables.

Persistence strategy (two layers):

1. **envs.json** – canonical store, survives process restarts.
2. **os.environ** – injected into the current Python process so that
   ``os.getenv()`` and child subprocesses (``subprocess.run``, etc.)
   can read them immediately, except for settings applied only at startup.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..constant import SECRET_DIR, WORKING_DIR
from ..security.secret_store import decrypt, encrypt, is_encrypted
from ..utils.io_utils import get_sync_path_lock, write_json_atomic

from .registry import (
    env_key_identity,
    is_bootstrap_protected_env_key,
    is_internal_env_key,
    is_managed_control_key,
    validate_unique_env_keys,
)

logger = logging.getLogger(__name__)


_BOOTSTRAP_WORKING_DIR = WORKING_DIR
_BOOTSTRAP_SECRET_DIR = SECRET_DIR

_ENVS_JSON = _BOOTSTRAP_SECRET_DIR / "envs.json"
_LEGACY_ENVS_JSON_CANDIDATES = (
    Path(__file__).resolve().parent / "envs.json",
    _BOOTSTRAP_WORKING_DIR / "envs.json",
)
_HOST_ENV_VALUES: dict[str, str | None] = {}
_BASE_PATH_ENV = "QWENPAW_BASE_PATH"
_desktop_root_forced = False


def _same_path(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def _chmod_best_effort(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        # Some systems/filesystems may not support chmod semantics.
        pass


def _prepare_secret_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod_best_effort(path.parent, 0o700)


def _migrate_legacy_envs_json(path: Path) -> None:
    """Copy old envs.json into secret dir once (best effort)."""
    if os.environ.get("QWENPAW_RUNTIME_ID") or path.is_file():
        return
    if path.exists() and not path.is_file():
        logger.error(
            "envs.json path exists but is not a regular file: %s",
            path,
        )
        return

    for legacy in _LEGACY_ENVS_JSON_CANDIDATES:
        if not legacy.is_file() or _same_path(legacy, path):
            continue
        try:
            _prepare_secret_parent(path)
            shutil.copy2(legacy, path)
            _chmod_best_effort(path, 0o600)
            return
        except OSError as exc:
            logger.warning(
                "Failed to migrate legacy envs.json from %s: %s",
                legacy,
                exc,
            )
            continue


def get_envs_json_path() -> Path:
    """Return envs.json path under SECRET_DIR."""
    return _ENVS_JSON


# ------------------------------------------------------------------
# os.environ helpers
# ------------------------------------------------------------------


def force_desktop_base_path_root() -> None:
    """Keep this Desktop backend at `/` without changing saved settings.

    Call before importing the server: package bootstrap may already have
    loaded the persisted base path, and the server loads it again on import.
    """
    global _desktop_root_forced  # pylint: disable=global-statement
    _desktop_root_forced = True
    os.environ[_BASE_PATH_ENV] = "/"


def _apply_to_environ(
    envs: dict[str, str],
    *,
    overwrite: bool = True,
) -> None:
    """Set key/value pairs into ``os.environ``.

    Args:
        envs: Key-value mapping to inject.
        overwrite: When False, existing process env values take precedence.
    """
    seen: set[str] = set()
    for key, value in envs.items():
        if is_internal_env_key(key) or is_managed_control_key(key):
            continue
        identity = env_key_identity(key)
        if _desktop_root_forced and identity == _BASE_PATH_ENV:
            continue
        if identity in seen:
            logger.warning(
                f"Skipping case-conflicting environment variable: {key}",
            )
            continue
        seen.add(identity)
        host_key = identity if os.name == "nt" else key
        if host_key not in _HOST_ENV_VALUES:
            _HOST_ENV_VALUES[host_key] = os.environ.get(key)
        if not overwrite and key in os.environ:
            continue
        os.environ[key] = value
    _refresh_runtime_constants()


def _remove_from_environ(key: str) -> None:
    """Restore the inherited value for *key*, or remove it if absent."""
    if is_internal_env_key(key):
        return
    identity = env_key_identity(key)
    if _desktop_root_forced and identity == _BASE_PATH_ENV:
        return
    host_key = identity if os.name == "nt" else key
    inherited = _HOST_ENV_VALUES.get(host_key)
    if inherited is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = inherited
    _refresh_runtime_constants()


def _refresh_runtime_constants() -> None:
    """Keep env-backed runtime constants in sync after env store updates."""
    from .. import constant as _constant_module

    _constant_module.CORS_ORIGINS = os.environ.get(
        "QWENPAW_CORS_ORIGINS",
        "",
    ).strip()


def _sync_environ(
    old: dict[str, str],
    new: dict[str, str],
) -> None:
    """Sync live variables without changing the serving process's mount."""
    for key, old_value in old.items():
        if env_key_identity(key) == _BASE_PATH_ENV:
            continue
        if key not in new and os.environ.get(key) == old_value:
            _remove_from_environ(key)
    live = {
        key: value
        for key, value in new.items()
        if env_key_identity(key) != _BASE_PATH_ENV
    }
    _apply_to_environ(live, overwrite=True)


# ------------------------------------------------------------------
# JSON persistence
# ------------------------------------------------------------------


def _resolve_envs_path(path: Optional[Path]) -> tuple[Path, bool]:
    if path is None:
        return get_envs_json_path(), True
    return path, False


def _quarantine_corrupt_envs(path: Path, exc: Exception) -> None:
    source = path.resolve(strict=False) if path.is_symlink() else path
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    quarantined = source.with_name(
        f"{source.name}.corrupt-{timestamp}-{secrets.token_hex(4)}",
    )
    try:
        source.rename(quarantined)
        _chmod_best_effort(quarantined, 0o600)
    except OSError as quarantine_exc:
        logger.error(
            "Failed to quarantine corrupt envs.json at %s: %s",
            path,
            quarantine_exc,
        )
        raise

    logger.warning(
        "Failed to load envs.json from %s; quarantined it to %s: %s",
        path,
        quarantined,
        exc,
    )


def _load_envs_unlocked(
    path: Path,
    *,
    fail_on_os_error: bool = False,
) -> dict[str, str]:
    if path.exists() and not path.is_file():
        logger.error(
            "envs.json path exists but is not a regular file: %s",
            path,
        )
        return {}
    if not path.is_file():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("envs.json root must be a JSON object")
        raw = {k: str(v) for k, v in data.items()}
        has_plaintext = any(v and not is_encrypted(v) for v in raw.values())
        decrypted = {k: decrypt(v) for k, v in raw.items()}
        if has_plaintext:
            _rewrite_encrypted(path, decrypted)
        return decrypted
    except (json.JSONDecodeError, UnicodeError, ValueError) as exc:
        _quarantine_corrupt_envs(path, exc)
    except OSError as exc:
        logger.warning(
            "Failed to read envs.json from %s due to OS error: %s",
            path,
            exc,
        )
        if fail_on_os_error:
            raise
    return {}


def load_envs(
    path: Optional[Path] = None,
) -> dict[str, str]:
    """Load env vars from envs.json, decrypting values transparently.

    Legacy plaintext values are detected and re-encrypted on disk.
    """
    path, migrate_legacy = _resolve_envs_path(path)
    with get_sync_path_lock(path):
        if migrate_legacy:
            _migrate_legacy_envs_json(path)
        return _load_envs_unlocked(path)


def _rewrite_encrypted(path: Path, envs: dict[str, str]) -> None:
    """Re-write *envs* with all values encrypted (migration helper)."""
    try:
        encrypted = {
            k: encrypt(v) if v and not is_encrypted(v) else v
            for k, v in envs.items()
        }
        _prepare_secret_parent(path)
        _chmod_best_effort(path, 0o600)
        write_json_atomic(path, encrypted)
    except Exception as exc:
        logger.warning("Failed to re-encrypt envs.json: %s", exc)


def _save_envs_unlocked(
    envs: dict[str, str],
    path: Path,
    *,
    old: dict[str, str],
) -> None:
    validate_unique_env_keys(envs)
    for key, value in envs.items():
        if is_internal_env_key(key):
            # Preserve legacy data during unrelated edits without injecting it.
            if key not in old or old[key] != value:
                raise ValueError(f"Environment variable is managed: {key}")
        elif is_managed_control_key(key):
            raise ValueError(f"Environment variable is managed: {key}")
    if path.exists() and not path.is_file():
        raise IsADirectoryError(
            f"envs.json path exists but is not a regular file: {path}",
        )
    _prepare_secret_parent(path)
    encrypted = {
        k: encrypt(v) if v and not is_encrypted(v) else v
        for k, v in envs.items()
    }
    _chmod_best_effort(path, 0o600)
    write_json_atomic(path, encrypted)
    _sync_environ(old, envs)


def save_envs(
    envs: dict[str, str],
    path: Optional[Path] = None,
) -> None:
    """Write encrypted envs.json and sync live vars to ``os.environ``."""
    path, migrate_legacy = _resolve_envs_path(path)
    with get_sync_path_lock(path):
        if migrate_legacy:
            _migrate_legacy_envs_json(path)
        old = _load_envs_unlocked(path, fail_on_os_error=True)
        _save_envs_unlocked(envs, path, old=old)


def set_env_var(
    key: str,
    value: str,
) -> dict[str, str]:
    """Set a single env var. Returns updated dict."""
    path = get_envs_json_path()
    with get_sync_path_lock(path):
        _migrate_legacy_envs_json(path)
        old = _load_envs_unlocked(path, fail_on_os_error=True)
        envs = dict(old)
        envs[key] = value
        _save_envs_unlocked(envs, path, old=old)
        return envs


def update_env_vars(updates: dict[str, str]) -> dict[str, str]:
    """Merge multiple values atomically and return the persisted mapping."""
    path = get_envs_json_path()
    with get_sync_path_lock(path):
        _migrate_legacy_envs_json(path)
        old = _load_envs_unlocked(path, fail_on_os_error=True)
        envs = {**old, **updates}
        _save_envs_unlocked(envs, path, old=old)
        return envs


def delete_env_var(key: str) -> dict[str, str]:
    """Delete a single env var. Returns updated dict."""
    path = get_envs_json_path()
    with get_sync_path_lock(path):
        _migrate_legacy_envs_json(path)
        old = _load_envs_unlocked(path, fail_on_os_error=True)
        envs = dict(old)
        envs.pop(key, None)
        _save_envs_unlocked(envs, path, old=old)
        return envs


def load_envs_into_environ() -> dict[str, str]:
    """Load envs.json and apply bootstrap-safe entries to ``os.environ``.

    Persisted values override existing process/system values, except for
    protected keys and the Desktop backend's forced root base path.

    Returns:
        Full persisted mapping from envs.json, including protected keys
        that are intentionally not injected into ``os.environ``.
    """
    from qwenpaw.backup._utils.safe_swap import (
        cleanup_stale_restore_artifacts,
        restore_process_lock,
    )

    with restore_process_lock():
        cleanup_stale_restore_artifacts(_BOOTSTRAP_SECRET_DIR)
        envs = load_envs()
    blocked_internal = [key for key in envs if is_internal_env_key(key)]
    for key in blocked_internal:
        logger.warning(
            f"Ignoring internally managed environment variable from "
            f"{get_envs_json_path()}: {key}",
        )
    bootstrap_envs = {
        key: value
        for key, value in envs.items()
        if not is_bootstrap_protected_env_key(key)
    }
    # Console-managed values override the inherited process environment.
    _apply_to_environ(bootstrap_envs, overwrite=True)
    return envs
