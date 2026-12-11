# -*- coding: utf-8 -*-
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import plistlib
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

from json_repair import repair_json

from pydantic import ValidationError

from ..constant import (
    HEARTBEAT_FILE,
    JOBS_FILE,
    CHATS_FILE,
    PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH_ENV,
    RUNNING_IN_CONTAINER,
    WORKING_DIR,
    EnvVarLoader,
)
from ..exceptions import ConfigurationException
from ..utils.io_utils import read_json, write_json_atomic, write_text_atomic
from ..utils.logging import sanitize_log_value
from .config import (
    Config,
    HeartbeatConfig,
    LastApiConfig,
    LastDispatchConfig,
    load_agent_config,
    migrate_channel_display_fields,
)

logger = logging.getLogger(__name__)

# Config cache with mtime tracking for reducing disk IO
_config_cache: Optional[Config] = None
_config_mtime: Optional[float] = None
_config_lock = threading.RLock()

# Agent config cache entries are defined in config.py to avoid importing the
# large AgentProfileConfig model here during module initialization.
_agent_config_cache: dict[str, Any] = {}
_agent_config_lock = threading.RLock()
_last_dispatch_lock = threading.Lock()


# Unknown root fields are normally discarded on save. These non-secret keys
# remain only long enough for an optional plugin to adopt pre-plugin state.
# Remove an entry after its documented compatibility window closes.
LEGACY_ROOT_KEYS_PRESERVED_FOR_PLUGIN_MIGRATION = frozenset(
    {"powercontext_installation_id"},
)


def _normalize_working_dir_bound_paths(data: object) -> object:
    """Normalize legacy ~/.copaw-bound paths to current WORKING_DIR.

    This keeps QWENPAW_WORKING_DIR effective even if user config files contain
    older hard-coded paths like "~/.copaw/media" or
    "/Users/x/.copaw/workspaces/...".
    Only rewrites known working-dir-bound keys.
    """
    legacy_root_tilde = "~/.copaw"
    legacy_root_abs = str(Path(legacy_root_tilde).expanduser().resolve())
    new_root_abs = str(WORKING_DIR)

    def _rewrite_path_value(v: object) -> object:
        if not isinstance(v, str) or not v:
            return v
        if v.startswith(legacy_root_tilde):
            return new_root_abs + v[len(legacy_root_tilde) :]
        if v.startswith(legacy_root_abs):
            return new_root_abs + v[len(legacy_root_abs) :]
        return v

    def _walk(obj: object, key: str | None = None) -> object:
        if isinstance(obj, dict):
            out: dict = {}
            for k, v in obj.items():
                out[k] = _walk(v, str(k))
            return out
        if isinstance(obj, list):
            return [_walk(x, key) for x in obj]
        if key in {"workspace_dir", "media_dir"}:
            return _rewrite_path_value(obj)
        return obj

    return _walk(data, None)


def _discover_system_chromium_path() -> Optional[str]:
    """Scan common locations for Chrome/Chromium/Edge so we can use existing
    browser instead of downloading via Playwright. Returns first found path.
    """
    candidates: list[Path] = []
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", "C:\\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")
        candidates = [
            Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(pf) / "Chromium" / "Application" / "chrome.exe",
        ]
    elif sys.platform == "darwin":
        candidates = [
            Path(
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            ),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            Path(
                "/Applications/Microsoft Edge.app/Contents/MacOS/"
                "Microsoft Edge",
            ),
        ]
    else:
        # Linux and other
        candidates = [
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/google-chrome-stable"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
            Path("/usr/lib/chromium/chromium"),
        ]
    for p in candidates:
        if p.is_file():
            return str(p.resolve())
    return None


def get_playwright_chromium_executable_path() -> Optional[str]:
    """Chromium path from env when set and existing file (e.g. container).
    In container, if env unset or path missing, try common system paths.
    When not in container and env unset, scan for installed
    Chrome/Chromium/Edge so we prefer user's browser instead of
    triggering a download.
    """
    path = os.environ.get(PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH_ENV)
    if path and os.path.isfile(path):
        return path
    if is_running_in_container():
        for candidate in (
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/lib/chromium/chromium",
        ):
            if os.path.isfile(candidate):
                return candidate
        return None
    return _discover_system_chromium_path()


# Bundle ID / ProgId -> (playwright kind, typical path or None for webkit).
_BundleItem = Tuple[str, str, Optional[str]]
_DARWIN_DEFAULT_BROWSER_BUNDLES: Tuple[_BundleItem, ...] = (
    ("com.apple.safari", "webkit", None),
    (
        "com.google.chrome",
        "chromium",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ),
    (
        "com.microsoft.edgemac",
        "chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ),
    (
        "org.mozilla.firefox",
        "firefox",
        "/Applications/Firefox.app/Contents/MacOS/firefox",
    ),
    (
        "org.mozilla.firefoxdeveloperedition",
        "firefox",
        "/Applications/Firefox Developer Edition.app/Contents/MacOS/firefox",
    ),
    (
        "com.google.chrome.beta",
        "chromium",
        "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome",
    ),
    (
        "com.google.chrome.canary",
        "chromium",
        "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome",
    ),
)


# pylint: disable=too-many-branches
def _get_darwin_default_browser() -> Tuple[Optional[str], Optional[str]]:
    """Return (browser_kind, executable_path) for macOS default HTTP
    handler.
    """
    result: Tuple[Optional[str], Optional[str]] = (None, None)
    pref = "~/Library/Preferences"
    plist_name = (
        "com.apple.LaunchServices.com.apple.launchservices.secure.plist"
    )
    plist_path = Path(os.path.expanduser(pref)) / plist_name
    if not plist_path.is_file():
        return result
    try:
        with open(plist_path, "rb") as f:
            data = plistlib.load(f)
    except (OSError, plistlib.InvalidFileException):
        return result
    handlers = data.get("LSHandlers") or data.get("LSHandler")
    if not isinstance(handlers, list):
        return result
    bundle_id: Optional[str] = None
    for item in handlers:
        if not isinstance(item, dict):
            continue
        if item.get("LSHandlerURLScheme") in ("http", "https"):
            bundle_id = item.get("LSHandlerRoleAll") or item.get(
                "LSHandlerRoleViewer",
            )
            if bundle_id:
                break
    if not bundle_id:
        return result
    for bid, kind, path in _DARWIN_DEFAULT_BROWSER_BUNDLES:
        if bid != bundle_id:
            continue
        if path and Path(path).is_file():
            result = (kind, path)
            break
        if kind == "webkit":
            result = ("webkit", None)
            break
    else:
        if bundle_id == "com.apple.safari":
            result = ("webkit", None)
    return result


def _get_win32_default_browser() -> Tuple[Optional[str], Optional[str]]:
    """Return (browser_kind, executable_path) for Windows default HTTP
    handler.
    """
    try:
        import winreg
    except ImportError:
        return (None, None)
    subkey = (
        r"Software\Microsoft\Windows\Shell\Associations"
        r"\UrlAssociations\http\UserChoice"
    )
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            subkey,
            0,
            winreg.KEY_READ,
        )
        prog_id, _ = winreg.QueryValueEx(key, "ProgId")
        winreg.CloseKey(key)
    except OSError:
        return (None, None)
    # ProgId -> (kind, path template). %1 is URL.
    prog_to_cmd: dict[str, Tuple[str, str]] = {
        "ChromeHTML": ("chromium", r"Google\Chrome\Application\chrome.exe"),
        "MSEdgeHTM": ("chromium", r"Microsoft\Edge\Application\msedge.exe"),
        "FirefoxURL": ("firefox", r"Mozilla Firefox\firefox.exe"),
    }
    for pid, (kind, suffix) in prog_to_cmd.items():
        if not (prog_id == pid or prog_id.startswith(pid)):
            continue
        for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
            default = (
                "C:\\Program Files"
                if env_key == "ProgramFiles"
                else "C:\\Program Files (x86)"
            )
            base = os.environ.get(env_key, default)
            path = Path(base) / suffix
            if path.is_file():
                return (kind, str(path.resolve()))
    return (None, None)


def _exec_executable_token(exec_value: str) -> Optional[str]:
    """Extract the real executable from a .desktop ``Exec=`` value.

    Handles the common ``env VAR=val /path/to/browser %U`` form (seen with
    IME setups, e.g. ``Exec=env GTK_IM_MODULE=ibus /usr/bin/google-chrome``)
    by skipping a leading ``env`` wrapper and any ``VAR=VALUE`` assignments,
    so the browser binary is returned instead of ``env``.
    """
    try:
        tokens = shlex.split(exec_value)
    except ValueError:
        tokens = exec_value.split()
    idx = 0
    if idx < len(tokens) and Path(tokens[idx]).name == "env":
        idx += 1
        # Skip VAR=VALUE assignments that follow the `env` wrapper.
        while (
            idx < len(tokens)
            and "=" in tokens[idx]
            and not tokens[idx].startswith("/")
        ):
            idx += 1
    return tokens[idx] if idx < len(tokens) else None


def _get_linux_default_browser() -> Tuple[Optional[str], Optional[str]]:
    """Return (browser_kind, executable_path) for Linux default HTTP
    handler.
    """
    try:
        out = subprocess.run(
            ["xdg-mime", "query", "default", "x-scheme-handler/http"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        desktop = (out.stdout or "").strip() if out.returncode == 0 else ""
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return (None, None)
    if not desktop:
        return (None, None)
    xdg_home = os.environ.get(
        "XDG_DATA_HOME",
        os.path.expanduser("~/.local/share"),
    )
    for base in [Path(xdg_home), Path("/usr/share")]:
        path = base / "applications" / desktop
        if not path.is_file():
            continue
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith("Exec="):
                        exe = _exec_executable_token(
                            line.split("=", 1)[1].strip(),
                        )
                        if not exe:
                            break
                        if exe.startswith("/") and Path(exe).is_file():
                            return _linux_desktop_to_kind_and_path(exe)
                        for p in ["/usr/bin", "/usr/local/bin"]:
                            candidate = Path(p) / exe
                            if candidate.is_file():
                                return _linux_desktop_to_kind_and_path(
                                    str(candidate),
                                )
                        break
        except OSError:
            continue
    return (None, None)


def _linux_desktop_to_kind_and_path(
    exe_path: str,
) -> Tuple[Optional[str], Optional[str]]:
    """Identify known browsers; a default HTTP handler may just open URLs."""
    name = Path(exe_path).name.lower()
    if name in {
        "chrome",
        "google-chrome",
        "google-chrome-stable",
        "google-chrome-beta",
        "google-chrome-unstable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "microsoft-edge-stable",
        "microsoft-edge-beta",
        "microsoft-edge-dev",
        "brave",
        "brave-browser",
        "brave-browser-beta",
        "brave-browser-nightly",
        "vivaldi",
        "vivaldi-stable",
        "vivaldi-snapshot",
    }:
        return ("chromium", exe_path)
    if name in {
        "firefox",
        "firefox-esr",
        "firefox-devedition",
        "firefox-nightly",
    }:
        return ("firefox", exe_path)
    return (None, None)


def get_system_default_browser() -> Tuple[Optional[str], Optional[str]]:
    """Return (browser_kind, executable_path) for the OS default HTTP browser.

    browser_kind is 'chromium', 'firefox', or 'webkit'. path is None for
    webkit. Returns (None, None) if detection fails or unsupported.
    """
    if is_running_in_container():
        return (None, None)
    if sys.platform == "darwin":
        return _get_darwin_default_browser()
    if sys.platform == "win32":
        return _get_win32_default_browser()
    if sys.platform.startswith("linux"):
        return _get_linux_default_browser()
    return (None, None)


def get_available_channels() -> Tuple[str, ...]:
    """Return channel keys enabled for this run (built-in + entry point
    qwenpaw.channels), filtered by QWENPAW_ENABLED_CHANNELS or
    QWENPAW_DISABLED_CHANNELS when set.

    * QWENPAW_ENABLED_CHANNELS — whitelist (only these channels are active).
    * QWENPAW_DISABLED_CHANNELS — blacklist (all channels *except* these).
    * If both are set, QWENPAW_ENABLED_CHANNELS takes precedence.
    * If neither is set, all discovered channels are returned.
    """
    from ..app.channels.registry import get_channel_registry

    registry = get_channel_registry()
    from ..plugins.registry import PluginRegistry

    static_keys = [
        key
        for key, row in PluginRegistry().get_channel_catalog().items()
        if row.runtime_settings is not None
    ]
    all_keys = tuple(dict.fromkeys([*registry, *static_keys]))

    raw_enabled = EnvVarLoader.get_str("QWENPAW_ENABLED_CHANNELS", "").strip()
    if raw_enabled:
        enabled = {ch.strip() for ch in raw_enabled.split(",") if ch.strip()}
        return tuple(k for k in all_keys if k in enabled)

    raw_disabled = EnvVarLoader.get_str(
        "QWENPAW_DISABLED_CHANNELS",
        "",
    ).strip()
    if raw_disabled:
        disabled = {ch.strip() for ch in raw_disabled.split(",") if ch.strip()}
        return tuple(k for k in all_keys if k not in disabled)

    return all_keys


def is_running_in_container() -> bool:
    """Return True if running inside a container (Docker/Kubernetes).
    Prefer env QWENPAW_RUNNING_IN_CONTAINER (1/true/yes) at call time so
    supervisord child gets correct value; else check /.dockerenv and cgroup.
    """
    if RUNNING_IN_CONTAINER:
        return True
    if os.path.exists("/.dockerenv"):
        return True
    try:
        with open("/proc/1/cgroup", encoding="utf-8") as f:
            content = f.read()
            return "docker" in content or "kubepods" in content
    except (OSError, FileNotFoundError):
        return False


def get_config_path() -> Path:
    """Get the path to the config file."""
    return WORKING_DIR.joinpath("config.json")


def get_heartbeat_query_path() -> Path:
    """Get path to heartbeat query file (HEARTBEAT.md in working dir)."""
    return get_config_path().parent.joinpath(HEARTBEAT_FILE)


def _remove_nested_key(data: dict, path: list) -> bool:
    """Remove a nested dict key or list element from *data* given *path*.

    Returns True if the target was found and removed.
    """
    if not path:
        return False
    obj: Any = data
    for segment in path[:-1]:
        if isinstance(segment, str) and isinstance(obj, dict):
            obj = obj.get(segment)
        elif (
            isinstance(segment, int)
            and not isinstance(segment, bool)
            and isinstance(obj, list)
            and 0 <= segment < len(obj)
        ):
            obj = obj[segment]
        else:
            return False
        if obj is None:
            return False
    last = path[-1]
    if isinstance(last, str) and isinstance(obj, dict) and last in obj:
        del obj[last]
        return True
    if (
        isinstance(last, int)
        and not isinstance(last, bool)
        and isinstance(obj, list)
        and 0 <= last < len(obj)
    ):
        del obj[last]
        return True
    return False


def _remove_bad_field(data: dict, loc: list) -> bool:
    """Try to remove the field at *loc*; fall back to ancestor keys."""
    if _remove_nested_key(data, loc):
        return True
    for end in range(len(loc) - 1, 0, -1):
        if _remove_nested_key(data, loc[:end]):
            return True
    return False


def _format_validation_loc(loc: list) -> str:
    """Format a Pydantic error location path for warning logs."""
    return ".".join(str(part) for part in loc)


def _validation_loc_sort_key(loc: list) -> tuple[tuple[int, Any], ...]:
    """Order higher list indices before lower ones to avoid index shifting."""
    return tuple(
        (1, -part)
        if isinstance(part, int) and not isinstance(part, bool)
        else (0, str(part))
        for part in loc
    )


def _resolve_list_lengths(
    data: dict,
    loc: list,
) -> list[tuple[tuple, int, int]]:
    """Capture ``(list_path, elem_index, current_len)`` entries along *loc*."""
    snapshots: list[tuple[tuple, int, int]] = []
    obj: Any = data
    for idx, segment in enumerate(loc):
        if isinstance(segment, str) and isinstance(obj, dict):
            obj = obj.get(segment)
        elif (
            isinstance(segment, int)
            and not isinstance(segment, bool)
            and isinstance(obj, list)
        ):
            snapshots.append((tuple(loc[:idx]), segment, len(obj)))
            if 0 <= segment < len(obj):
                obj = obj[segment]
            else:
                break
        else:
            break
        if obj is None:
            break
    return snapshots


def _get_nested_value(data: dict, path: tuple) -> Any:
    """Look up a nested value at *path*, returning None if unavailable."""
    obj: Any = data
    for segment in path:
        if isinstance(segment, str) and isinstance(obj, dict):
            obj = obj.get(segment)
        elif (
            isinstance(segment, int)
            and not isinstance(segment, bool)
            and isinstance(obj, list)
            and 0 <= segment < len(obj)
        ):
            obj = obj[segment]
        else:
            return None
        if obj is None:
            return None
    return obj


def _backup_config_file(config_path: Path, reason: str) -> Optional[Path]:
    """Backup *config_path* before falling back to defaults."""
    try:
        short_id = uuid.uuid4().hex[:8]
        backup_path = config_path.with_suffix(f".{short_id}.bak")
        shutil.copy2(config_path, backup_path)
        logger.error(
            "Config file %s is unusable (%s). "
            "Original backed up to: %s. "
            "Falling back to default configuration.",
            config_path,
            reason,
            backup_path,
        )
        return backup_path
    except OSError as exc:
        logger.error("Failed to backup config file %s: %s", config_path, exc)
        return None


def parse_config_data(raw: bytes) -> tuple[Optional[dict], Optional[str]]:
    """Parse a root config document using the host's repair rules."""
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return None, "encoding error"
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = repair_json(text, return_objects=True)
        if not isinstance(data, dict):
            return None, "JSON syntax error, repair failed"
        return data, "repaired"
    if not isinstance(data, dict):
        return None, "root value is not a JSON object"
    return data, None


def _read_config_data(
    config_path: Path,
    *,
    preserve_repair: bool = False,
) -> Optional[dict]:
    """Read root configuration, backing up documents that cannot be used."""
    with open(config_path, "rb") as file:
        original = file.read()
    data, issue = parse_config_data(original)
    if data is None:
        _backup_config_file(config_path, issue or "invalid root configuration")
    elif issue == "repaired":
        if preserve_repair:
            archive_config_input(config_path, original, "json-repair")
        logger.warning(
            "Config %s had JSON syntax issues that were auto-repaired.",
            config_path,
        )
    return data


def _repair_config_validation_error(
    config_path: Path,
    data: dict,
    exc: ValidationError,
    validate: Callable[[], Config],
) -> Optional[Config]:
    """Drop invalid fields/list elements iteratively and re-validate.

    Returns the validated :class:`Config` on success, or ``None`` after
    backing up *config_path* if validation cannot be recovered.
    """
    max_repair_passes = 4
    current_exc: ValidationError = exc
    for repair_pass in range(max_repair_passes):
        before = copy.deepcopy(data)
        unique_errors: list[tuple[list, str]] = []
        seen_locs: set[tuple] = set()
        for err in current_exc.errors():
            loc = list(err.get("loc", []))
            loc_key = tuple(loc)
            if not loc or loc_key in seen_locs:
                continue
            seen_locs.add(loc_key)
            unique_errors.append((loc, str(err.get("msg", ""))))
        unique_errors.sort(
            key=lambda item: _validation_loc_sort_key(item[0]),
        )

        fixed_any = False
        removed_list_items: set[tuple[tuple, int]] = set()
        for loc, err_msg in unique_errors:
            if any(
                (tuple(loc[:i]), seg) in removed_list_items
                for i, seg in enumerate(loc)
                if isinstance(seg, int) and not isinstance(seg, bool)
            ):
                continue
            list_snapshots = _resolve_list_lengths(data, loc)
            if _remove_bad_field(data, loc):
                fixed_any = True
                for list_path, elem_idx, old_len in list_snapshots:
                    container = _get_nested_value(data, list_path)
                    if (
                        isinstance(container, list)
                        and len(container) < old_len
                    ):
                        removed_list_items.add((list_path, elem_idx))
                logger.warning(
                    "Config %s has invalid field '%s' (%s); "
                    "dropped invalid entry and kept remaining settings.",
                    config_path,
                    _format_validation_loc(loc),
                    err_msg or "validation error",
                )

        if not fixed_any:
            _backup_config_file(
                config_path,
                (
                    "validation error"
                    if repair_pass == 0
                    else "validation error after field removal"
                ),
            )
            return None
        try:
            return validate()
        except ValidationError as next_exc:
            current_exc = next_exc
            if data == before:
                _backup_config_file(
                    config_path,
                    "validation error after field removal",
                )
                return None
    _backup_config_file(
        config_path,
        "validation error after field removal",
    )
    return None


def _load_and_validate_config(
    config_path: Path,
    data: dict,
) -> Config:
    """Load and validate config data, handling validation errors."""
    channels = data.get("channels")
    migrated_weixin = False
    if isinstance(channels, dict) and "weixin" in channels:
        legacy = channels.pop("weixin")
        channels.setdefault("wechat", legacy)
        migrated_weixin = True
    migrated_display = migrate_channel_display_fields(channels)
    migrated_data = data
    data = _normalize_working_dir_bound_paths(data)
    # Backward compat: top-level last_api_host / last_api_port -> last_api
    if "last_api_host" in data or "last_api_port" in data:
        la = data.setdefault("last_api", {})
        if "host" not in la and "last_api_host" in data:
            la["host"] = data.get("last_api_host")
        if "port" not in la and "last_api_port" in data:
            la["port"] = data.get("last_api_port")

    deferred_mcp = False

    def validate():
        nonlocal deferred_mcp
        try:
            return Config.model_validate(data)
        except ConfigurationException as exc:
            agents = data.get("agents", {})
            if (
                exc.config_key not in {"mcp.command", "mcp.url"}
                or not isinstance(agents, dict)
                or agents.get("profiles") is not None
            ):
                raise
            # Some imports load config before the startup preflight. Leave
            # the stored input for preflight to archive and quarantine.
            deferred_mcp = True
            return Config.model_validate({**data, "mcp": {"clients": {}}})

    try:
        config = validate()
    except ValidationError as exc:
        repaired = _repair_config_validation_error(
            config_path,
            data,
            exc,
            validate,
        )
        if repaired is None:
            return Config()
        config = repaired

    if not deferred_mcp and (migrated_weixin or migrated_display):
        try:
            migration_name = (
                "channel-display" if migrated_display else "weixin"
            )
            backup_path = config_path.with_suffix(
                f".{uuid.uuid4().hex[:8]}.{migration_name}-migrate.bak",
            )
            shutil.copy2(config_path, backup_path)
            write_json_atomic(config_path, migrated_data)
            logger.warning(
                "Migrated legacy channel configuration in %s (backup: %s)",
                config_path,
                backup_path,
            )
        except OSError:
            logger.warning(
                "Failed to persist channel configuration migration: %s",
                config_path,
            )
    return config


def load_config(config_path: Optional[Path] = None) -> Config:
    """Load config from file with mtime-based caching.

    Uses file modification time to avoid unnecessary disk reads.
    Returns default Config if file is missing.
    """
    global _config_cache, _config_mtime

    if config_path is None:
        config_path = get_config_path()

    with _config_lock:
        if not config_path.is_file():
            return Config()

        try:
            current_mtime = config_path.stat().st_mtime
        except OSError:
            return Config()

        # Return cached config if mtime hasn't changed
        if (
            _config_cache is not None
            and _config_mtime is not None
            and _config_mtime == current_mtime
        ):
            return _config_cache.model_copy(deep=True)

        # Need to reload config from disk
        data = _read_config_data(config_path)
        if data is None:
            config = Config()
        else:
            config = _load_and_validate_config(config_path, data)

        _config_cache = config.model_copy(deep=True)
        try:
            _config_mtime = config_path.stat().st_mtime
        except OSError:
            _config_mtime = current_mtime
        return config.model_copy(deep=True)


def strict_validate_config_file(
    config_path: Optional[Path] = None,
) -> tuple[bool, str]:
    """Validate *config_path* strictly for diagnostics (no auto-repair).

    Returns:
        ``(True, summary)`` if the file is missing (defaults OK),
        readable, and valid.
        ``(False, error)`` if the file is unreadable or
        fails :class:`Config` validation.
    """
    if config_path is None:
        config_path = get_config_path()
    if not config_path.is_file():
        return True, f"(no file) defaults — {config_path}"

    data = _read_config_data(config_path)
    if data is None:
        return False, f"unreadable or invalid JSON — {config_path}"

    data = _normalize_working_dir_bound_paths(data)
    if "last_api_host" in data or "last_api_port" in data:
        la = data.setdefault("last_api", {})
        if "host" not in la and "last_api_host" in data:
            la["host"] = data.get("last_api_host")
        if "port" not in la and "last_api_port" in data:
            la["port"] = data.get("last_api_port")

    try:
        Config.model_validate(data)
    except ValidationError as exc:
        lines = [f"{config_path}:"]
        for err in exc.errors():
            loc = ".".join(str(x) for x in err.get("loc", ()))
            msg = err.get("msg", "")
            lines.append(f"  {loc}: {msg}")
        return False, "\n".join(lines)
    return True, str(config_path)


def save_config(config: Config, config_path: Optional[Path] = None) -> None:
    """Atomically save a detached config and publish it to the cache."""
    global _config_cache, _config_mtime

    if config_path is None:
        config_path = get_config_path()
    candidate = config.model_copy(deep=True)
    with _config_lock:
        payload = candidate.model_dump(mode="json", by_alias=True)
        if candidate.theme is None:
            payload.pop("theme", None)
        else:
            payload["theme"] = candidate.theme.model_dump(
                mode="json",
                exclude_none=True,
            )
        if config_path.is_file():
            existing = (
                _read_config_data(config_path, preserve_repair=True) or {}
            )
            for legacy_key in LEGACY_ROOT_KEYS_PRESERVED_FOR_PLUGIN_MIGRATION:
                if legacy_key in existing:
                    payload[legacy_key] = existing[legacy_key]
        write_json_atomic(
            config_path,
            payload,
        )
        _config_cache = candidate.model_copy(deep=True)
        try:
            _config_mtime = config_path.stat().st_mtime
        except OSError:
            _config_mtime = None


def archive_config_input(
    config_path: Path,
    original: bytes,
    reason: str,
) -> None:
    """Keep the exact migration input once per file content."""
    digest = hashlib.sha256(original).hexdigest()
    backup_path = config_path.with_name(
        f"{config_path.name}.{reason}-{digest}.bak",
    )
    if (
        backup_path.is_symlink()
        or backup_path.resolve() == config_path.resolve()
    ):
        raise ValueError("Config backup must be a regular file")
    try:
        archived = backup_path.read_bytes()
    except FileNotFoundError:
        # Latin-1 round-trips each byte through the atomic writer.
        write_text_atomic(
            backup_path,
            original.decode("latin-1"),
            encoding="latin-1",
        )
    else:
        if archived != original:
            raise ValueError("Config backup contents do not match")


def isolate_legacy_root_mcp(
    config_path: Path,
    expected: dict,
    retained_mcp: dict,
) -> None:
    """Archive the exact input before removing unconvertible legacy sources."""
    global _config_cache

    with _config_lock:
        original = config_path.read_bytes()
        if parse_config_data(original)[0] != expected:
            raise RuntimeError("Root configuration changed during MCP review")
        archive_config_input(config_path, original, "legacy-mcp")
        write_json_atomic(config_path, {**expected, "mcp": retained_mcp})
        _config_cache = None


def mutate_config(
    mutator: Callable[[Config], None],
    config_path: Optional[Path] = None,
) -> Config:
    """Apply one root-config mutation as an atomic transaction."""
    if config_path is None:
        config_path = get_config_path()
    with _config_lock:
        candidate = load_config(config_path)
        mutator(candidate)
        save_config(candidate, config_path)
        return candidate.model_copy(deep=True)


def get_heartbeat_config(agent_id: Optional[str] = None) -> HeartbeatConfig:
    """Return effective heartbeat config (from agent config or default).

    Args:
        agent_id: Agent ID to load config from. If None, tries to load from
                  root config.agents.defaults (legacy behavior).

    Returns:
        HeartbeatConfig: Heartbeat configuration or default.
    """
    if agent_id is not None:
        try:
            agent_config = load_agent_config(agent_id)
            hb = agent_config.heartbeat
            return hb if hb is not None else HeartbeatConfig()
        except Exception:
            return HeartbeatConfig()

    # Legacy: try to load from root config
    config = load_config()
    if config.agents.defaults is None:
        return HeartbeatConfig()
    hb = config.agents.defaults.heartbeat
    return hb if hb is not None else HeartbeatConfig()


def update_last_dispatch(
    channel: str,
    user_id: str,
    session_id: str,
    agent_id: Optional[str] = None,
) -> None:
    """Persist last user-reply dispatch target (user send+reply only).

    Args:
        channel: Channel name
        user_id: User ID
        session_id: Session ID
        agent_id: Agent ID to update. If None, updates root config (legacy).
    """
    if agent_id is not None:
        try:
            config = load_config()
            agent_ref = config.agents.profiles[agent_id]
            workspace_dir = Path(agent_ref.workspace_dir).expanduser()
            dispatch = LastDispatchConfig(
                channel=channel,
                user_id=user_id,
                session_id=session_id,
            )
            _write_last_dispatch_state(workspace_dir, dispatch)
            return
        except Exception:
            logger.exception(
                f"Failed to update last dispatch state for agent "
                f"{agent_id}",
            )
            return

    # Legacy: update root config
    config = load_config()
    config.last_dispatch = LastDispatchConfig(
        channel=channel,
        user_id=user_id,
        session_id=session_id,
    )
    save_config(config)


def _last_dispatch_state_path(workspace_dir: Path) -> Path:
    """Return the runtime dispatch state path for one agent workspace."""
    return workspace_dir / "state" / "last_dispatch.json"


def _write_last_dispatch_state(
    workspace_dir: Path,
    dispatch: LastDispatchConfig,
) -> None:
    """Atomically persist one agent's latest dispatch target."""
    state_path = _last_dispatch_state_path(workspace_dir)
    with _last_dispatch_lock:
        write_json_atomic(
            state_path,
            dispatch.model_dump(exclude_none=True),
        )


def _migrate_last_dispatch_state(
    workspace_dir: Path,
    legacy_dispatch: object,
) -> None:
    """Publish legacy dispatch state without replacing valid new state."""
    if legacy_dispatch is None:
        return

    dispatch = LastDispatchConfig.model_validate(legacy_dispatch)
    state_path = _last_dispatch_state_path(workspace_dir)
    with _last_dispatch_lock:
        if state_path.exists():
            try:
                LastDispatchConfig.model_validate(read_json(state_path))
                return
            except Exception:
                logger.warning(
                    f"Replacing invalid last dispatch state at {state_path}",
                )
        write_json_atomic(
            state_path,
            dispatch.model_dump(exclude_none=True),
        )


def read_last_dispatch(agent_id: str) -> Optional[LastDispatchConfig]:
    """Read one agent's dedicated last-dispatch runtime state."""
    try:
        config = load_config()
        agent_ref = config.agents.profiles[agent_id]
        workspace_dir = Path(agent_ref.workspace_dir).expanduser()
        state_path = _last_dispatch_state_path(workspace_dir)
        with _last_dispatch_lock:
            if not state_path.exists():
                return None
            return LastDispatchConfig.model_validate(read_json(state_path))
    except Exception:
        logger.exception(
            f"Failed to read last dispatch state for agent {agent_id}",
        )
        return None


# In-process cache for the current server's API address.
# Desktop mode uses a random port, and config.json on disk may be
# overwritten by migrations or file-lock races.  The in-process cache
# guarantees that tools running in the same process always resolve the
# correct address without depending on disk I/O.
#
# Thread safety: the cache is an immutable tuple assigned atomically under
# CPython's GIL.  Only the server startup thread calls write_last_api(),
# so no lock is required for the current single-writer / multi-reader
# pattern.  If concurrent writers are ever introduced, wrap both
# read/write in a threading.Lock.
_runtime_last_api: Optional[Tuple[str, int]] = None


def read_last_api() -> Optional[Tuple[str, int]]:
    """Read last API host/port, preferring the in-process cache.

    Priority:
    1. In-process runtime cache (set by ``write_last_api`` in this process)
    2. Server address inherited by a reload child
    3. Persisted value from config.json on disk
    """
    if _runtime_last_api is not None:
        logger.debug(
            "read_last_api: using in-process cache %s:%s",
            _runtime_last_api[0],
            _runtime_last_api[1],
        )
        return _runtime_last_api

    # Reload serving processes do not inherit the parent's Python cache.
    # A second server may have overwritten the shared last_api on disk.
    host = os.environ.get("QWENPAW_INTERNAL_HOST_API_HOST")
    try:
        port = int(os.environ.get("QWENPAW_INTERNAL_HOST_API_PORT", ""))
    except ValueError:
        port = 0
    if host and 1 <= port <= 65535:
        return host, port

    config = load_config()
    host = config.last_api.host
    port = config.last_api.port
    if not host or port is None:
        logger.debug("read_last_api: no value in cache or config")
        return None
    logger.debug("read_last_api: disk fallback %s:%s", host, port)
    return host, port


def write_last_api(host: str, port: int) -> None:
    """Write last API host/port to both in-process cache and config file."""
    global _runtime_last_api
    _runtime_last_api = (host, port)

    config = load_config()
    config.last_api = LastApiConfig(host=host, port=port)
    save_config(config)


def get_jobs_path() -> Path:
    """Return cron jobs.json path."""

    return (WORKING_DIR / JOBS_FILE).expanduser()


def get_chats_path() -> Path:
    """Return chats.json path."""
    return (WORKING_DIR / CHATS_FILE).expanduser()


def get_plugins_dir() -> Path:
    """Return plugins directory path."""
    from ..constant import PLUGINS_DIR

    return PLUGINS_DIR


def get_agent_dirs() -> list[Path]:
    """Return list of all agent directories from config.

    Returns canonical workspace dirs from config.agents.profiles,
    not by scanning filesystem (which can miss custom paths or
    include stale directories).

    Returns:
        List of Path objects for each agent's workspace directory
    """
    config = load_config()

    agent_dirs = []
    if config.agents and config.agents.profiles:
        for profile in config.agents.profiles.values():
            workspace_dir = Path(profile.workspace_dir).expanduser()
            if (
                workspace_dir.exists()
                and (workspace_dir / "agent.json").exists()
            ):
                agent_dirs.append(workspace_dir)

    return agent_dirs


def is_qwenpaw_running() -> bool:
    """Check if QwenPaw is currently running by checking API availability.

    Returns:
        True if QwenPaw is running, False otherwise
    """
    try:
        # Read last API host/port
        api_info = read_last_api()
        if not api_info:
            return False

        host, port = api_info
        host = host.strip("[]")
        family = socket.AF_INET6 if ":" in host else socket.AF_INET

        # Try to connect to the API
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(1)  # 1 second timeout

        try:
            result = sock.connect_ex((host, port))
            return result == 0  # 0 means connection successful
        finally:
            sock.close()

    except Exception:
        return False


def sanitize_mcp_clients(
    data: dict,
    agent_id: str,
) -> None:
    """Drop invalid MCP client entries in-place.

    Iterates over ``data["mcp"]["clients"]`` and removes
    entries that fail ``MCPClientConfig`` validation so that
    one broken MCP client does not prevent the whole agent
    from loading.
    """
    from .config import MCPClientConfig

    mcp = data.get("mcp")
    if not isinstance(mcp, dict):
        return
    clients = mcp.get("clients")
    if not isinstance(clients, dict):
        return
    bad_keys: list[str] = []
    for key, val in clients.items():
        if not isinstance(val, dict):
            bad_keys.append(key)
            continue
        try:
            MCPClientConfig.model_validate(
                {**val, "name": key},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                f"Agent '{sanitize_log_value(agent_id)}': skipping invalid "
                f"MCP client '{sanitize_log_value(key)}': "
                f"{sanitize_log_value(exc)}",
            )
            bad_keys.append(key)
    for key in bad_keys:
        del clients[key]
