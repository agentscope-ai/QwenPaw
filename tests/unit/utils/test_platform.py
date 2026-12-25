# -*- coding: utf-8 -*-
"""Tests for qwenpaw.utils.platform helpers."""

from __future__ import annotations

import logging
import platform
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from qwenpaw.utils.platform import (
    get_os_build,
    get_os_release,
    get_platform_summary,
    is_windows_admin,
    warn_unelevated_sandbox,
)


@pytest.fixture()
def _platform_caplog(caplog: pytest.LogCaptureFixture):
    """Capture logs from qwenpaw.utils.platform.

    The project logger sets propagate=False on the qwenpaw namespace,
    so caplog (which hooks the root logger) won't see records unless we
    temporarily re-enable propagation.
    """
    target = logging.getLogger("qwenpaw")
    old_propagate = target.propagate
    target.propagate = True
    with caplog.at_level("WARNING", logger="qwenpaw.utils.platform"):
        yield
    target.propagate = old_propagate


# ---------------------------------------------------------------------------
# is_windows_admin
# ---------------------------------------------------------------------------


class TestIsWindowsAdmin:
    """Tests for is_windows_admin()."""

    def test_non_windows_returns_true(self) -> None:
        """Non-Windows platforms return True (no-op)."""
        with patch.object(sys, "platform", "linux"):
            assert is_windows_admin() is True

    def test_non_windows_macos_returns_true(self) -> None:
        """On macOS, is_windows_admin() returns True (no-op)."""
        with patch.object(sys, "platform", "darwin"):
            assert is_windows_admin() is True

    def test_windows_admin_returns_true(self) -> None:
        """When Windows IsUserAnAdmin() returns 1 (admin), returns True."""
        mock_ctypes = MagicMock()
        mock_ctypes.windll.shell32.IsUserAnAdmin.return_value = 1
        with (
            patch.object(sys, "platform", "win32"),
            patch.dict(sys.modules, {"ctypes": mock_ctypes}),
        ):
            assert is_windows_admin() is True

    def test_windows_non_admin_returns_false(self) -> None:
        """IsUserAnAdmin() returns 0 (non-admin) -> False."""
        mock_ctypes = MagicMock()
        mock_ctypes.windll.shell32.IsUserAnAdmin.return_value = 0
        with (
            patch.object(sys, "platform", "win32"),
            patch.dict(sys.modules, {"ctypes": mock_ctypes}),
        ):
            assert is_windows_admin() is False

    def test_windows_ctypes_exception_returns_false(self) -> None:
        """When ctypes raises an exception, returns False (conservative)."""
        mock_ctypes = MagicMock()
        mock_ctypes.windll.shell32.IsUserAnAdmin.side_effect = OSError(
            "ctypes failed",
        )
        with (
            patch.object(sys, "platform", "win32"),
            patch.dict(sys.modules, {"ctypes": mock_ctypes}),
        ):
            assert is_windows_admin() is False


# ---------------------------------------------------------------------------
# warn_unelevated_sandbox
# ---------------------------------------------------------------------------


class TestWarnUnelevatedSandbox:
    """Tests for warn_unelevated_sandbox()."""

    def test_non_windows_is_noop(self) -> None:
        """On non-Windows platforms, function returns immediately."""
        with patch.object(sys, "platform", "linux"):
            warn_unelevated_sandbox()

    def test_windows_admin_is_noop(self) -> None:
        """Admin on Windows: no warning logged."""
        with (
            patch.object(sys, "platform", "win32"),
            patch(
                "qwenpaw.utils.platform.is_windows_admin",
                return_value=True,
            ),
        ):
            warn_unelevated_sandbox()

    def test_windows_non_admin_sandbox_disabled_logs_warning(
        self,
        _platform_caplog,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """When non-admin and sandbox_enabled=True, logs a warning."""
        mock_config = MagicMock()
        mock_config.security.sandbox_enabled = True

        with (
            patch.object(sys, "platform", "win32"),
            patch(
                "qwenpaw.utils.platform.is_windows_admin",
                return_value=False,
            ),
            patch(
                "qwenpaw.config.load_config",
                return_value=mock_config,
            ),
        ):
            warn_unelevated_sandbox()

        assert any(
            "sandbox downgraded" in record.message for record in caplog.records
        )

    def test_windows_non_admin_sandbox_already_off_no_warning(
        self,
        _platform_caplog,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """When non-admin and sandbox_enabled=False, no warning is logged."""
        mock_config = MagicMock()
        mock_config.security.sandbox_enabled = False

        with (
            patch.object(sys, "platform", "win32"),
            patch(
                "qwenpaw.utils.platform.is_windows_admin",
                return_value=False,
            ),
            patch(
                "qwenpaw.config.load_config",
                return_value=mock_config,
            ),
        ):
            warn_unelevated_sandbox()

        assert not any(
            "sandbox downgraded" in record.message for record in caplog.records
        )

    def test_windows_non_admin_config_load_failure_logs_warning(
        self,
        _platform_caplog,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """When load_config raises, logs a warning but does not crash."""
        with (
            patch.object(sys, "platform", "win32"),
            patch(
                "qwenpaw.utils.platform.is_windows_admin",
                return_value=False,
            ),
            patch(
                "qwenpaw.config.load_config",
                side_effect=RuntimeError("config broken"),
            ),
        ):
            warn_unelevated_sandbox()

        assert any(
            "unelevated sandbox check failed" in record.message
            for record in caplog.records
        )


# ---------------------------------------------------------------------------
# get_os_release / get_os_build / get_platform_summary
# ---------------------------------------------------------------------------


def _win_ver(
    *,
    major: int = 10,
    minor: int = 0,
    build: int = 26320,
    product_type: int | None = 1,
) -> SimpleNamespace:
    """Create a fake ``sys.getwindowsversion()`` result for tests."""
    attrs: dict[str, int] = {
        "major": major,
        "minor": minor,
        "build": build,
    }
    if product_type is not None:
        attrs["product_type"] = product_type
    return SimpleNamespace(**attrs)


class TestGetOsRelease:
    """Tests for get_os_release()."""

    @pytest.mark.parametrize(
        ("product_type", "raw_release", "expected_release"),
        [
            (1, "10", "11"),
            (1, "11", "11"),
            (2, "2025Server", "2025Server"),
            (3, "2025Server", "2025Server"),
        ],
    )
    def test_windows_compatibility_mode_uses_host_version(
        self,
        product_type: int,
        raw_release: str,
        expected_release: str,
    ) -> None:
        """Windows 7 emulation must not hide the host release or build."""
        ver = _win_ver(
            major=6,
            minor=1,
            build=7600,
            product_type=product_type,
        )
        ver.platform_version = (10, 0, 26100)
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=ver,
                create=True,
            ),
            patch.object(platform, "version", return_value="10.0.26100"),
            patch.object(platform, "release", return_value=raw_release),
            patch.object(
                platform,
                "platform",
                return_value=f"Windows-{raw_release}-10.0.26100",
            ),
        ):
            assert get_os_release() == expected_release
            assert get_os_build() == "26100"
            expected_summary = f"Windows-{expected_release}-10.0.26100"
            assert get_platform_summary() == expected_summary

    @pytest.mark.parametrize("build", [22000, 26320])
    def test_windows_11_python_311_style_release_10(
        self,
        build: int,
    ) -> None:
        """Corrects Python 3.11's '10' to '11' on Windows 11 builds."""
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=build, product_type=1),
                create=True,
            ),
            patch.object(platform, "release", return_value="10"),
        ):
            assert get_os_release() == "11"

    def test_windows_11_python_313_style_release_11(self) -> None:
        """Keeps '11' when Python 3.12+ already reports '11'."""
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=26100, product_type=1),
                create=True,
            ),
            patch.object(platform, "release", return_value="11"),
        ):
            assert get_os_release() == "11"

    @pytest.mark.parametrize("build", [19045, 21999])
    def test_windows_10_keeps_release_10(self, build: int) -> None:
        """Windows 10 builds (< 22000) stay '10'."""
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=build, product_type=1),
                create=True,
            ),
            patch.object(platform, "release", return_value="10"),
        ):
            assert get_os_release() == "10"

    @pytest.mark.parametrize(
        ("major", "minor", "raw_release"),
        [
            (12, 0, "12"),
            (10, 1, "10.1"),
        ],
    )
    def test_future_windows_version_preserves_raw_release(
        self,
        major: int,
        minor: int,
        raw_release: str,
    ) -> None:
        """Higher major/minor Windows versions keep platform.release()."""
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(
                    major=major,
                    minor=minor,
                    build=30000,
                    product_type=1,
                ),
                create=True,
            ),
            patch.object(platform, "release", return_value=raw_release),
        ):
            assert get_os_release() == raw_release

    @pytest.mark.parametrize("product_type", [2, 3])
    def test_windows_server_high_build_not_forced_to_11(
        self,
        product_type: int,
    ) -> None:
        """Server / DC editions with build >= 22000 keep original release."""
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(
                    build=26100,
                    product_type=product_type,
                ),
                create=True,
            ),
            patch.object(platform, "release", return_value="2025Server"),
        ):
            assert get_os_release() == "2025Server"

    def test_missing_product_type_falls_back_to_platform_release(
        self,
    ) -> None:
        """Missing product_type conservatively falls back to raw release."""
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=26320, product_type=None),
                create=True,
            ),
            patch.object(platform, "release", return_value="10"),
        ):
            assert get_os_release() == "10"

    def test_missing_getwindowsversion_falls_back(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Falls back to platform.release() if getwindowsversion is absent."""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.delattr(sys, "getwindowsversion", raising=False)
        monkeypatch.setattr(platform, "release", lambda: "10")
        assert get_os_release() == "10"

    @pytest.mark.parametrize(
        ("sys_plat", "raw_release"),
        [
            ("linux", "6.8.0-45-generic"),
            ("darwin", "24.1.0"),
        ],
    )
    def test_non_windows_passes_through(
        self,
        sys_plat: str,
        raw_release: str,
    ) -> None:
        """Linux and macOS return platform.release() directly."""
        with (
            patch.object(sys, "platform", sys_plat),
            patch.object(platform, "release", return_value=raw_release),
        ):
            assert get_os_release() == raw_release


class TestGetOsBuild:
    """Tests for get_os_build()."""

    @pytest.mark.parametrize("version", ["10.0.22631", "unknown", "10.0.0"])
    def test_windows_dll_build_does_not_override_os_build(
        self,
        version: str,
    ) -> None:
        """The kernel32.dll build can lag behind the installed OS build."""
        ver = _win_ver(build=22631)
        ver.platform_version = (10, 0, 22621)
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=ver,
                create=True,
            ),
            patch.object(platform, "version", return_value=version),
        ):
            assert get_os_build() == "22631"

    def test_windows_returns_build_string(self) -> None:
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=26320),
                create=True,
            ),
        ):
            assert get_os_build() == "26320"

    @pytest.mark.parametrize("sys_plat", ["linux", "darwin"])
    def test_non_windows_returns_none(self, sys_plat: str) -> None:
        with patch.object(sys, "platform", sys_plat):
            assert get_os_build() is None

    def test_windows_error_or_invalid_build_returns_none(self) -> None:
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                side_effect=OSError("unavailable"),
                create=True,
            ),
        ):
            assert get_os_build() is None

        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=0),
                create=True,
            ),
        ):
            assert get_os_build() is None

        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=True),
                create=True,
            ),
        ):
            assert get_os_build() is None


class TestGetPlatformSummary:
    """Tests for get_platform_summary()."""

    def test_corrects_python_311_windows_11_prefix(self) -> None:
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=26320, product_type=1),
                create=True,
            ),
            patch.object(
                platform,
                "platform",
                return_value="Windows-10-10.0.26320-SP0",
            ),
        ):
            assert get_platform_summary() == "Windows-11-10.0.26320-SP0"

    def test_corrects_terse_windows_10_on_windows_11(self) -> None:
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=26320, product_type=1),
                create=True,
            ),
            patch.object(platform, "platform", return_value="Windows-10"),
        ):
            assert get_platform_summary() == "Windows-11"

    def test_preserves_python_313_windows_11_string(self) -> None:
        raw = "Windows-11-10.0.26100-SP0"
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=26100, product_type=1),
                create=True,
            ),
            patch.object(platform, "platform", return_value=raw),
        ):
            assert get_platform_summary() == raw

    def test_preserves_windows_10_and_server_and_non_windows(self) -> None:
        win10_raw = "Windows-10-10.0.19045-SP0"
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=19045, product_type=1),
                create=True,
            ),
            patch.object(platform, "platform", return_value=win10_raw),
        ):
            assert get_platform_summary() == win10_raw

        srv_raw = "Windows-2025Server-10.0.26100-SP0"
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(
                sys,
                "getwindowsversion",
                return_value=_win_ver(build=26100, product_type=3),
                create=True,
            ),
            patch.object(platform, "platform", return_value=srv_raw),
        ):
            assert get_platform_summary() == srv_raw

        linux_raw = "Linux-6.8.0-x86_64-with-glibc2.39"
        with (
            patch.object(sys, "platform", "linux"),
            patch.object(platform, "platform", return_value=linux_raw),
        ):
            assert get_platform_summary() == linux_raw
