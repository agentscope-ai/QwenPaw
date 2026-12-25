# -*- coding: utf-8 -*-
"""Platform-specific utility helpers."""

from __future__ import annotations

import logging
import platform
import sys

logger = logging.getLogger(__name__)

_WINDOWS_11_MIN_BUILD = 22000
_VER_NT_WORKSTATION = 1


def _windows_version() -> tuple[int, int, int, int | None]:
    """Return the host NT major, minor, build and Windows product type."""
    ver = sys.getwindowsversion()
    version = (ver.major, ver.minor, ver.build)
    native = getattr(ver, "platform_version", None)
    # Compatibility mode can mask the OS version. The kernel32.dll version
    # can also lag behind Windows, so use a mismatch only as a signal.
    if native and native != version:
        try:
            major, minor, build = map(int, platform.version().split("."))
            if major > 0 and minor >= 0 and build > 0:
                version = (major, minor, build)
        except (OSError, ValueError):
            pass
    return (*version, getattr(ver, "product_type", None))


def _is_windows_11_workstation() -> bool:
    """Return True when running on a Windows 11 workstation build.

    Windows 11 keeps the NT 10.0 kernel version and is distinguished from
    Windows 10 by build >= 22000 on client workstation editions
    (``product_type == 1``). Python 3.11's ``platform.release()`` maps
    ``(10, 0)`` to ``"10"`` regardless of build number.
    """
    if sys.platform != "win32":
        return False
    try:
        major, minor, build, product_type = _windows_version()
        return (
            major == 10
            and minor == 0
            and build >= _WINDOWS_11_MIN_BUILD
            and product_type == _VER_NT_WORKSTATION
        )
    except Exception:  # noqa: BLE001
        return False


def get_os_release() -> str:
    """Return the OS release string, reporting ``"11"`` on Windows 11."""
    if _is_windows_11_workstation():
        return "11"
    return platform.release()


def get_os_build() -> str | None:
    """Return the Windows OS build number as a string, or None elsewhere."""
    if sys.platform != "win32":
        return None
    try:
        _, _, build, _ = _windows_version()
        if (
            isinstance(build, int)
            and not isinstance(build, bool)
            and build > 0
        ):
            return f"{build}"
    except Exception:  # noqa: BLE001
        return None
    return None


def get_platform_summary() -> str:
    """Return ``platform.platform()`` with Windows 11 corrected on Py 3.11."""
    raw = platform.platform()
    if not _is_windows_11_workstation():
        return raw
    prefix = "Windows-10-"
    if raw.startswith(prefix):
        return f"Windows-11-{raw[len(prefix):]}"
    if raw == "Windows-10":
        return "Windows-11"
    return raw


def is_windows_admin() -> bool:
    """Return True if the current Windows process has admin privileges.

    On non-Windows platforms, returns True (not relevant, guard is a no-op).
    When admin detection fails, returns False (conservative: assume not admin).
    """
    if sys.platform != "win32":
        return True  # non-Windows: not relevant
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def warn_unelevated_sandbox() -> None:
    """Log a warning when sandbox runs in unelevated mode.

    The unelevated sandbox can still run without admin privileges, but
    offers weaker isolation than the elevated sandbox.  Log a warning so
    the user knows about the reduced protection.

    The config file is NOT modified — this is a runtime-only notice so the
    user's intent is preserved.

    Called once during startup (both ``qwenpaw app`` and the Tauri backend).
    On non-Windows platforms or when already elevated, this is a no-op.
    """
    if sys.platform != "win32":
        return

    if is_windows_admin():
        return  # admin: sandbox can work normally

    # Not admin: check if sandbox is configured on.
    try:
        from ..config import load_config

        config = load_config()
        if config.security.sandbox_enabled:
            logger.warning(
                "Windows sandbox downgraded to unelevated mode:"
                "Administrator mode provides more aggressive and complete "
                "sandbox isolation, but may trigger antivirus software "
                "interception or cause compatibility issues. It is "
                "recommended for advanced users only. For full sandbox "
                "protection, close QwenPaw and relaunch "
                "it with 'Run as administrator'.",
            )
    except Exception:  # noqa: BLE001
        logger.warning(
            "Windows unelevated sandbox check failed; continuing as-is.",
            exc_info=True,
        )
