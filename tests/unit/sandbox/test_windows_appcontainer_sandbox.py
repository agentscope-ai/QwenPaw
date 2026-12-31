# -*- coding: utf-8 -*-
# pylint: disable=unused-argument,protected-access,unused-variable
"""Unit tests for Windows AppContainer sandbox.

Test structure aligns with test_linux_sandbox.py:
    1. Platform routing (probe_sandbox_support dispatches correctly)
    2. Detailed probe logic (Windows version, icacls, WinDLL)
    3. ACL rule compilation (correct icacls commands generated)
    4. Violation detection regex
    5. Network capabilities (Windows-specific)
    6. Container reuse (Windows-specific)
    7. Factory (create_sandbox routing)
    8. AppContainer profile creation / deletion lifecycle
    9. WindowsAppContainerSandbox.execute() — success / violation / timeout
    10. WindowsAppContainerSandbox rejects allow_read_all=True
"""

import asyncio
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from qwenpaw.sandbox import MountSpec, SandboxConfig, SandboxMode
from qwenpaw.sandbox.windows_appcontainer_sandbox import (
    WindowsAppContainerSandbox,
    _acl_manifest,
    _compute_acl_fingerprint,
    _compute_network_capabilities,
    _find_reusable_container,
    _plan_acls,
    _save_container_metadata,
)
from qwenpaw.sandbox.windows_unelevated_sandbox import _WC

# ============================================================================
# probe_sandbox_support() — platform routing
# ============================================================================


class TestProbeSandboxSupport:
    """Test probe_sandbox_support delegates to Windows probe."""

    @pytest.fixture(autouse=True)
    def _clear_probe_cache(self):
        """Clear lru_cache so each test starts fresh."""
        from qwenpaw.sandbox.config import probe_sandbox_support

        probe_sandbox_support.cache_clear()
        yield
        probe_sandbox_support.cache_clear()

    @patch("sys.platform", "win32")
    @patch("qwenpaw.sandbox.config._probe_windows")
    def test_windows_calls_probe(self, mock_probe):
        from qwenpaw.sandbox.config import (
            SandboxCapability,
            probe_sandbox_support,
        )

        mock_probe.return_value = SandboxCapability(
            supported=True,
            mode=SandboxMode.WINDOWS,
            reason="AppContainer available",
        )
        result = probe_sandbox_support()
        mock_probe.assert_called_once()
        assert result.supported is True
        assert result.mode == SandboxMode.WINDOWS


# ============================================================================
# _probe_windows() — detailed probe logic
# ============================================================================


class TestProbeWindows:
    """Test Windows probe under various version and API scenarios."""

    @patch("sys.platform", "linux")
    def test_non_windows_returns_unsupported(self):
        from qwenpaw.sandbox.config import _probe_windows

        result = _probe_windows()
        assert result.supported is False
        assert "Not running on Windows" in result.reason

    @patch("sys.platform", "win32")
    def test_old_windows_returns_unsupported(self):
        import sys

        mock_ver = MagicMock(major=6, minor=3, build=9600)
        with patch.object(
            sys,
            "getwindowsversion",
            create=True,
            return_value=mock_ver,
        ):
            from qwenpaw.sandbox.config import _probe_windows

            result = _probe_windows()
            assert result.supported is False
            assert "Windows 10+" in result.reason

    @patch("sys.platform", "win32")
    @patch("shutil.which", return_value=None)
    def test_no_icacls_omits_appcontainer(self, mock_which):
        import ctypes
        import sys

        mock_ver = MagicMock(major=10, minor=0, build=19045)
        mock_dll = MagicMock()

        with (
            patch.object(
                sys,
                "getwindowsversion",
                create=True,
                return_value=mock_ver,
            ),
            patch.object(ctypes, "WinDLL", create=True, return_value=mock_dll),
        ):
            from qwenpaw.sandbox.config import _probe_windows

            result = _probe_windows()
            assert result.supported is True
            assert "WRITE_RESTRICTED" in result.reason
            assert "AppContainer" not in result.reason

    @patch("sys.platform", "win32")
    @patch("shutil.which", return_value=r"C:\Windows\System32\icacls.exe")
    def test_appcontainer_available(self, mock_which):
        import ctypes
        import sys

        mock_ver = MagicMock(major=10, minor=0, build=19045)
        mock_dll = MagicMock()
        mock_dll.CreateAppContainerProfile = MagicMock()

        with (
            patch.object(
                sys,
                "getwindowsversion",
                create=True,
                return_value=mock_ver,
            ),
            patch.object(ctypes, "WinDLL", create=True, return_value=mock_dll),
        ):
            from qwenpaw.sandbox.config import _probe_windows

            result = _probe_windows()
            assert result.supported is True
            assert result.mode == SandboxMode.WINDOWS
            assert "AppContainer" in result.reason


# ============================================================================
# ACL rule compilation — _apply_all_acls via Win32 API (_set_path_ace)
# ============================================================================


class TestACLCommandGeneration:
    """Test that _apply_all_acls calls _set_path_ace with correct parameters.

    Analogous to TestLinuxSandboxRuleCompilation in test_linux_sandbox.py.
    """

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._set_path_ace")
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._string_to_sid",
        return_value=MagicMock(),
    )
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_kernel32")
    @patch("os.path.isdir", return_value=True)
    @patch("os.path.exists", return_value=True)
    @patch.dict(
        os.environ,
        {"SystemDrive": "C:", "USERPROFILE": r"C:\Users\testuser"},
    )
    def test_workspace_gets_full_access(
        self,
        mock_exists,
        mock_isdir,
        mock_kernel32,
        mock_str2sid,
        mock_ace,
    ):
        """Workspace directory receives full-access ACE."""
        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _ACL_FULL_ACCESS,
            _apply_all_acls,
        )

        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            allow_read_all=False,
        )
        _apply_all_acls(
            _plan_acls(config, Path("fixture/.qwenpaw")),
            "S-1-15-2-12345",
            MagicMock(),
        )

        ws_calls = [
            c
            for c in mock_ace.call_args_list
            if c[0][0] == str(Path(r"C:\project").resolve())
            and c[0][2] == _ACL_FULL_ACCESS
        ]
        assert len(ws_calls) == 1
        assert ws_calls[0][0][3] == _WC.SET_ACCESS

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._set_path_ace")
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._string_to_sid",
        return_value=MagicMock(),
    )
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_kernel32")
    @patch("os.path.isdir", return_value=True)
    @patch("os.path.exists", return_value=True)
    @patch.dict(
        os.environ,
        {"SystemDrive": "C:", "USERPROFILE": r"C:\Users\testuser"},
    )
    def test_readonly_mount_gets_rx(
        self,
        mock_exists,
        mock_isdir,
        mock_kernel32,
        mock_str2sid,
        mock_ace,
    ):
        """Read-only mount gets READ_EXECUTE ACE."""
        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _ACL_READ_EXECUTE,
            _apply_all_acls,
        )

        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            mounts=[
                MountSpec(
                    path=r"C:\readonly_dir",
                    writable=False,
                    executable=True,
                ),
            ],
            allow_read_all=False,
        )
        _apply_all_acls(
            _plan_acls(config, Path("fixture/.qwenpaw")),
            "S-1-15-2-12345",
            MagicMock(),
        )

        mount_calls = [
            c
            for c in mock_ace.call_args_list
            if c[0][0] == str(Path(r"C:\readonly_dir").resolve())
        ]
        assert len(mount_calls) == 1
        assert mount_calls[0][0][2] == _ACL_READ_EXECUTE
        assert mount_calls[0][0][3] == _WC.SET_ACCESS

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._set_path_ace")
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._string_to_sid",
        return_value=MagicMock(),
    )
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_kernel32")
    @patch("os.path.isdir", return_value=True)
    @patch("os.path.exists", return_value=True)
    @patch.dict(
        os.environ,
        {"SystemDrive": "C:", "USERPROFILE": r"C:\Users\testuser"},
    )
    def test_deny_path_uses_deny_access(
        self,
        mock_exists,
        mock_isdir,
        mock_kernel32,
        mock_str2sid,
        mock_ace,
    ):
        """Deny paths get DENY_ACCESS ACE."""
        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _ACL_DENY_ALL,
            _apply_all_acls,
        )

        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            deny_paths=[r"C:\Users\testuser\.ssh"],
            allow_read_all=False,
        )
        _apply_all_acls(
            _plan_acls(config, Path("fixture/.qwenpaw")),
            "S-1-15-2-12345",
            MagicMock(),
        )

        deny_calls = [
            c for c in mock_ace.call_args_list if c[0][3] == _WC.DENY_ACCESS
        ]
        assert len(deny_calls) == 1
        assert deny_calls[0][0][0] == str(
            Path(r"C:\Users\testuser\.ssh").resolve(),
        )
        assert deny_calls[0][0][2] == _ACL_DENY_ALL

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._set_path_ace")
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._string_to_sid",
        return_value=MagicMock(),
    )
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_kernel32")
    @patch("os.path.isdir", return_value=True)
    @patch("os.path.exists", return_value=False)
    @patch.dict(
        os.environ,
        {"SystemDrive": "C:", "USERPROFILE": r"C:\Users\testuser"},
    )
    def test_no_system_drive_grant_when_allow_read_all_false(
        self,
        mock_exists,
        mock_isdir,
        mock_kernel32,
        mock_str2sid,
        mock_ace,
    ):
        """allow_read_all=False does not grant C:\\ root."""
        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _apply_all_acls,
        )

        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\Users\testuser\project",
            allow_read_all=False,
        )
        _apply_all_acls(
            _plan_acls(config, Path("fixture/.qwenpaw")),
            "S-1-15-2-12345",
            MagicMock(),
        )

        all_paths = [c[0][0] for c in mock_ace.call_args_list]
        assert "C:\\" not in all_paths

    @patch("os.path.exists", return_value=True)
    def test_acl_manifest(self, mock_exists):
        """The cleanup manifest covers grant and deny targets."""
        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            mounts=[MountSpec(path=r"C:\data", writable=False)],
            deny_paths=[r"C:\Users\testuser\.ssh"],
            allow_read_all=False,
        )
        manifest = _acl_manifest(_plan_acls(config, Path("fixture/.qwenpaw")))

        assert "grant_paths" in manifest
        assert "deny_paths" in manifest
        assert str(Path(r"C:\project").resolve()) in manifest["grant_paths"]
        assert (
            str(Path(r"C:\Users\testuser\.ssh").resolve())
            in manifest["deny_paths"]
        )


# ============================================================================
# Violation detection regex
# ============================================================================


class TestViolationDetection:
    """Test that access-denied patterns are correctly flagged."""

    def test_access_is_denied(self):
        assert _WC.VIOLATION_RE.search("Access is denied")

    def test_error_5(self):
        assert _WC.VIOLATION_RE.search("System error 5 has occurred")

    def test_hresult(self):
        assert _WC.VIOLATION_RE.search("Failed with 0x80070005")

    def test_permission_denied(self):
        assert _WC.VIOLATION_RE.search("Permission denied")

    def test_no_violation(self):
        assert (
            _WC.VIOLATION_RE.search("Command completed successfully") is None
        )

    def test_case_insensitive(self):
        assert _WC.VIOLATION_RE.search("ACCESS IS DENIED")


# ============================================================================
# Network capabilities (Windows-specific)
# ============================================================================


class TestNetworkCapabilities:
    """Test network capability computation from config."""

    def test_no_network_returns_empty(self):
        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            network_allow=[],
        )
        assert not _compute_network_capabilities(config)

    def test_full_network(self):
        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            network_allow=["*"],
        )
        caps = _compute_network_capabilities(config)
        assert "internetClient" in caps
        assert "internetClientServer" in caps
        assert "privateNetworkClientServer" in caps

    def test_domain_list_falls_back_to_all(self):
        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            network_allow=["example.com", "api.example.com"],
        )
        caps = _compute_network_capabilities(config)
        assert len(caps) == 3
        assert "internetClient" in caps


# ============================================================================
# Container reuse (Windows-specific)
# ============================================================================


class TestSandboxReuse:
    """Test container metadata persistence and reuse logic."""

    def test_save_metadata(self):
        """_save_container_metadata creates a JSON file with correct data."""
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)

            _save_container_metadata(
                state_dir,
                "qwenpaw_test123",
                "S-1-15-2-12345",
                r"C:\project",
            )

            containers_dir = state_dir / "containers"
            meta_file = containers_dir / "qwenpaw_test123.json"
            assert meta_file.exists()

            loaded = json.loads(meta_file.read_text(encoding="utf-8"))
            assert loaded["container_name"] == "qwenpaw_test123"
            assert loaded["sid"] == "S-1-15-2-12345"
            assert loaded["workspace_dir"] == r"C:\project"

    def test_save_metadata_with_acl_manifest(self):
        """_save_container_metadata stores acl_manifest when provided."""
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)

            acl_manifest = {
                "grant_paths": [
                    "C:\\",
                    r"C:\Users",
                    r"C:\project",
                ],
                "inheritance_broken_paths": [
                    r"C:\Users\testuser\.ssh",
                    r"D:\shared_mount",
                ],
            }

            _save_container_metadata(
                state_dir,
                "qwenpaw_test456",
                "S-1-15-2-67890",
                r"C:\project",
                acl_manifest,
            )

            containers_dir = state_dir / "containers"
            meta_file = containers_dir / "qwenpaw_test456.json"
            loaded = json.loads(meta_file.read_text(encoding="utf-8"))

            assert "acl_manifest" in loaded
            manifest = loaded["acl_manifest"]
            assert manifest["grant_paths"] == acl_manifest["grant_paths"]
            assert (
                manifest["inheritance_broken_paths"]
                == acl_manifest["inheritance_broken_paths"]
            )

    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._get_appcontainer_sid",
    )
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_userenv")
    def test_find_reusable_container_exists(
        self,
        mock_userenv_fn,
        mock_get_sid,
    ):
        """_find_reusable_container returns SID when profile exists."""
        mock_userenv = MagicMock()
        # GetAppContainerFolderPath returns 0 (success)
        mock_userenv.GetAppContainerFolderPath.return_value = 0
        mock_userenv_fn.return_value = mock_userenv

        mock_get_sid.return_value = "S-1-15-2-12345"

        # Need to patch ctypes.windll.ole32.CoTaskMemFree
        with patch("ctypes.windll", create=True) as mock_windll:
            mock_windll.ole32.CoTaskMemFree = MagicMock()
            result = _find_reusable_container("qwenpaw_test123")

        assert result == "S-1-15-2-12345"

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_userenv")
    def test_find_reusable_container_not_exists(self, mock_userenv_fn):
        """_find_reusable_container returns None when profile doesn't exist."""
        mock_userenv = MagicMock()
        # GetAppContainerFolderPath returns non-zero (failure)
        mock_userenv.GetAppContainerFolderPath.return_value = -1
        mock_userenv_fn.return_value = mock_userenv

        with patch(
            "qwenpaw.sandbox.windows_appcontainer_sandbox._get_appcontainer_sid",
            return_value="fixture-sid",
        ):
            result = _find_reusable_container("qwenpaw_nonexistent")
        assert result is None

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_userenv")
    def test_find_reusable_container_oserror(self, mock_userenv_fn):
        """_find_reusable_container returns None on OSError."""
        mock_userenv = MagicMock()
        mock_userenv.GetAppContainerFolderPath.side_effect = OSError("fail")
        mock_userenv_fn.return_value = mock_userenv

        with patch(
            "qwenpaw.sandbox.windows_appcontainer_sandbox._get_appcontainer_sid",
            return_value="fixture-sid",
        ):
            result = _find_reusable_container("qwenpaw_broken")
        assert result is None

    def test_fingerprint_deterministic(self):
        """Same config produces same fingerprint; different config differs."""
        config1 = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            deny_paths=["~/.ssh"],
        )
        config2 = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            deny_paths=["~/.ssh"],
        )
        config3 = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\other",
            deny_paths=["~/.ssh"],
        )
        assert _compute_acl_fingerprint(config1) == _compute_acl_fingerprint(
            config2,
        )
        assert _compute_acl_fingerprint(config1) != _compute_acl_fingerprint(
            config3,
        )
        assert len(_compute_acl_fingerprint(config1)) == 16


# ============================================================================
# Factory (create_sandbox routing)
# ============================================================================


class TestFactoryAppContainer:
    """Test that create_sandbox routes to the right sandbox backend."""

    @patch("qwenpaw.sandbox.config.sys")
    def test_create_sandbox_appcontainer_allow_read_all_false(self, mock_sys):
        """allow_read_all=False routes to WindowsAppContainerSandbox."""
        mock_sys.platform = "win32"
        from qwenpaw.sandbox import create_sandbox

        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\Users\foo\project",
            allow_read_all=False,
        )
        sandbox = create_sandbox(config)
        assert isinstance(sandbox, WindowsAppContainerSandbox)

    @patch("qwenpaw.sandbox.config.sys")
    @patch(
        "qwenpaw.sandbox.windows_unelevated_sandbox._is_admin",
        return_value=True,
    )
    def test_create_sandbox_appcontainer_allow_read_all_true(
        self,
        mock_admin,
        mock_sys,
    ):
        """allow_read_all=True + admin routes to WindowsElevatedSandbox."""
        mock_sys.platform = "win32"
        from qwenpaw.sandbox import create_sandbox
        from qwenpaw.sandbox.windows_elevated_sandbox import (
            WindowsElevatedSandbox,
        )

        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\Users\foo\project",
            allow_read_all=True,
        )
        sandbox = create_sandbox(config)
        assert isinstance(sandbox, WindowsElevatedSandbox)


# ============================================================================
# AppContainer profile creation / deletion lifecycle
# ============================================================================


class TestAppContainerProfileLifecycle:
    """Test profile creation and deletion via mocked Win32 APIs."""

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._sid_to_string")
    @patch("ctypes.windll", create=True)
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_advapi32")
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_userenv")
    def test_create_profile_success(
        self,
        mock_userenv_fn,
        mock_advapi32_fn,
        mock_windll,
        mock_sid_to_str,
    ):
        """CreateAppContainerProfile returns 0 → SID is extracted."""
        mock_userenv = MagicMock()
        mock_userenv.CreateAppContainerProfile.return_value = 0
        mock_userenv_fn.return_value = mock_userenv

        mock_advapi32 = MagicMock()
        mock_advapi32_fn.return_value = mock_advapi32

        mock_windll.ole32.CoTaskMemFree = MagicMock()
        mock_sid_to_str.return_value = "S-1-15-2-111-222-333"

        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _create_appcontainer_profile,
        )

        sid = _create_appcontainer_profile(
            "qwenpaw_test",
            "Test",
            "Test container",
        )
        assert sid == "S-1-15-2-111-222-333"
        mock_userenv.CreateAppContainerProfile.assert_called_once()
        mock_sid_to_str.assert_called_once()

    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._get_appcontainer_sid",
    )
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_advapi32")
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_userenv")
    def test_create_profile_already_exists(
        self,
        mock_userenv_fn,
        mock_advapi32_fn,
        mock_get_sid,
    ):
        """An existing SID must not be treated as a new profile."""
        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _create_appcontainer_profile,
        )

        mock_userenv_fn.return_value.CreateAppContainerProfile.return_value = (
            -2147024713
        )
        with pytest.raises(FileExistsError):
            _create_appcontainer_profile("qwenpaw_existing", "Test", "Test")
        mock_get_sid.assert_not_called()

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_advapi32")
    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_userenv")
    def test_create_profile_unexpected_hresult(
        self,
        mock_userenv_fn,
        mock_advapi32_fn,
    ):
        """Unknown HRESULT → raises OSError."""
        mock_userenv = MagicMock()
        mock_userenv.CreateAppContainerProfile.return_value = -2147024891
        mock_userenv_fn.return_value = mock_userenv

        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _create_appcontainer_profile,
        )

        with pytest.raises(OSError, match="CreateAppContainerProfile failed"):
            _create_appcontainer_profile(
                "qwenpaw_fail",
                "Test",
                "Failing container",
            )

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_userenv")
    def test_delete_profile_success(self, mock_userenv_fn):
        """DeleteAppContainerProfile returns 0 → True."""
        mock_userenv = MagicMock()
        mock_userenv.DeleteAppContainerProfile.return_value = 0
        mock_userenv_fn.return_value = mock_userenv

        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _delete_appcontainer_profile,
        )

        assert _delete_appcontainer_profile("qwenpaw_test") is True

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_userenv")
    def test_delete_profile_failure(self, mock_userenv_fn):
        """DeleteAppContainerProfile returns non-zero → False."""
        mock_userenv = MagicMock()
        mock_userenv.DeleteAppContainerProfile.return_value = -1
        mock_userenv_fn.return_value = mock_userenv

        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _delete_appcontainer_profile,
        )

        assert _delete_appcontainer_profile("qwenpaw_missing") is False

    @patch("qwenpaw.sandbox.windows_appcontainer_sandbox._get_userenv")
    def test_delete_profile_oserror(self, mock_userenv_fn):
        """OSError during delete → returns False."""
        mock_userenv = MagicMock()
        mock_userenv.DeleteAppContainerProfile.side_effect = OSError("fail")
        mock_userenv_fn.return_value = mock_userenv

        from qwenpaw.sandbox.windows_appcontainer_sandbox import (
            _delete_appcontainer_profile,
        )

        assert _delete_appcontainer_profile("qwenpaw_err") is False


# ============================================================================
# WindowsAppContainerSandbox.execute() — success / violation / timeout
# ============================================================================


class TestWindowsSandboxExecute:
    """Test execute() method with mocked process creation."""

    def _make_sandbox(self, **kwargs):
        defaults = {
            "mode": SandboxMode.WINDOWS,
            "workspace_dir": r"C:\project",
            "allow_read_all": False,
        }
        defaults.update(kwargs)
        config = SandboxConfig(**defaults)
        sandbox = WindowsAppContainerSandbox(config)
        sandbox._container_sid = "S-1-15-2-12345"
        sandbox._container_name = "qwenpaw_test"
        return sandbox

    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._wait_and_read_process",
    )
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox"
        "._create_process_in_appcontainer",
    )
    def test_execute_success(self, mock_create, mock_wait):
        """Successful command returns exit_code=0, no violation."""
        mock_create.return_value = (
            1234,
            MagicMock(),
            MagicMock(),
            MagicMock(),
        )

        async def fake_wait(*args):
            return (0, "hello world\n", "", False)

        mock_wait.side_effect = fake_wait

        sandbox = self._make_sandbox()
        result = asyncio.run(sandbox.execute("echo hello world"))

        assert result.exit_code == 0
        assert "hello world" in result.stdout
        assert result.sandbox_violation is None
        assert result.timed_out is False

    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._wait_and_read_process",
    )
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox"
        "._create_process_in_appcontainer",
    )
    def test_execute_violation_detected(self, mock_create, mock_wait):
        """Access denied in stderr → sandbox_violation is populated."""
        mock_create.return_value = (
            1234,
            MagicMock(),
            MagicMock(),
            MagicMock(),
        )

        async def fake_wait(*args):
            return (1, "", "Access is denied\n", False)

        mock_wait.side_effect = fake_wait

        sandbox = self._make_sandbox()
        result = asyncio.run(sandbox.execute("type C:\\secret.txt"))

        assert result.exit_code == 1
        assert result.sandbox_violation is not None
        assert "Access is denied" in result.sandbox_violation

    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._wait_and_read_process",
    )
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox"
        "._create_process_in_appcontainer",
    )
    def test_execute_timeout(self, mock_create, mock_wait):
        """Process exceeds timeout → timed_out=True."""
        mock_create.return_value = (
            1234,
            MagicMock(),
            MagicMock(),
            MagicMock(),
        )

        async def fake_wait(*args):
            return (1, "", "", True)

        mock_wait.side_effect = fake_wait

        sandbox = self._make_sandbox(timeout_seconds=5)
        result = asyncio.run(sandbox.execute("ping -n 100 127.0.0.1"))

        assert result.timed_out is True

    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._wait_and_read_process",
    )
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox"
        "._create_process_in_appcontainer",
    )
    def test_execute_oserror(self, mock_create, mock_wait):
        """CreateProcessW failure → exit_code=-1, error in stderr."""
        mock_create.side_effect = OSError("CreateProcessW failed: error=5")

        sandbox = self._make_sandbox()
        result = asyncio.run(sandbox.execute("whoami"))

        assert result.exit_code == -1
        assert "CreateProcessW failed" in result.stderr

    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._wait_and_read_process",
    )
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox"
        "._create_process_in_appcontainer",
    )
    def test_execute_violation_in_stdout_on_failure(
        self,
        mock_create,
        mock_wait,
    ):
        """Violation pattern in stdout (with non-zero exit) is detected."""
        mock_create.return_value = (
            1234,
            MagicMock(),
            MagicMock(),
            MagicMock(),
        )

        async def fake_wait(*args):
            return (1, "error 5 occurred\n", "", False)

        mock_wait.side_effect = fake_wait

        sandbox = self._make_sandbox()
        result = asyncio.run(sandbox.execute("del C:\\protected\\file.txt"))

        assert result.sandbox_violation is not None
        assert "error 5" in result.sandbox_violation

    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox._wait_and_read_process",
    )
    @patch(
        "qwenpaw.sandbox.windows_appcontainer_sandbox"
        "._create_process_in_appcontainer",
    )
    def test_execute_chinese_violation(self, mock_create, mock_wait):
        """Chinese locale violation patterns are detected."""
        mock_create.return_value = (
            1234,
            MagicMock(),
            MagicMock(),
            MagicMock(),
        )

        async def fake_wait(*args):
            return (1, "", "\u62d2\u7edd\u8bbf\u95ee\u3002\n", False)

        mock_wait.side_effect = fake_wait

        sandbox = self._make_sandbox()
        result = asyncio.run(sandbox.execute("dir C:\\secret"))

        assert result.sandbox_violation is not None


# ============================================================================
# WindowsAppContainerSandbox rejects allow_read_all=True
# ============================================================================


class TestWindowsSandboxRejectsAllowReadAll:
    """Test that AppContainerSandbox refuses allow_read_all=True."""

    def test_raises_value_error(self):
        """__init__ raises ValueError if allow_read_all=True."""
        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            allow_read_all=True,
        )
        with pytest.raises(ValueError, match="allow_read_all=True"):
            WindowsAppContainerSandbox(config)

    def test_accepts_allow_read_all_false(self):
        """__init__ succeeds with allow_read_all=False."""
        config = SandboxConfig(
            mode=SandboxMode.WINDOWS,
            workspace_dir=r"C:\project",
            allow_read_all=False,
        )
        sandbox = WindowsAppContainerSandbox(config)
        assert sandbox.config is config


@pytest.mark.parametrize("log_progress", [True, False])
def test_shutdown_cleanup_preserves_cleanup_without_progress_logging(
    tmp_path,
    monkeypatch,
    log_progress,
):
    from qwenpaw.sandbox import windows_appcontainer_sandbox as mod

    containers = tmp_path / "containers"
    containers.mkdir()
    metadata = {
        "container_name": "qwenpaw_test",
        "owner_pid": os.getpid(),
    }
    meta_file = containers / "qwenpaw_test.json"
    meta_file.write_text(json.dumps(metadata), encoding="utf-8")
    monkeypatch.setattr(mod, "_state_dir", tmp_path)
    cleanup = MagicMock()
    monkeypatch.setattr(mod, "_cleanup_single_container", cleanup)
    logger = MagicMock()
    if not log_progress:
        logger.info.side_effect = ValueError("I/O operation on closed file")
    monkeypatch.setattr(mod, "logger", logger)

    mod.shutdown_cleanup(log_progress=log_progress)

    cleanup.assert_called_once_with(metadata, meta_file)
    assert logger.info.call_count == int(log_progress)


@pytest.mark.parametrize("unexpected_error", [False, True])
def test_quiet_cleanup_preserves_failed_metadata_and_continues(
    tmp_path,
    monkeypatch,
    unexpected_error,
):
    import logging
    from qwenpaw.sandbox import windows_appcontainer_sandbox as mod
    from qwenpaw.sandbox import windows_unelevated_sandbox as acl

    class ClosedHandler(logging.Handler):
        def emit(self, record):
            raise AssertionError("cleanup must not write to closed handlers")

    for log in (mod.logger, acl.logger):
        monkeypatch.setattr(log, "handlers", [ClosedHandler()])
        monkeypatch.setattr(log, "propagate", False)
        monkeypatch.setattr(log, "level", logging.DEBUG)
        monkeypatch.setattr(log, "_cache", {})

    containers = tmp_path / "containers"
    containers.mkdir()
    bad_path = tmp_path / "bad"
    good_path = tmp_path / "good"
    bad_path.mkdir()
    good_path.mkdir()
    for name, workspace in (("a_bad", bad_path), ("b_good", good_path)):
        (containers / f"{name}.json").write_text(
            json.dumps(
                {
                    "container_name": name,
                    "owner_pid": os.getpid(),
                    "sid": "S-1-15-2-12345",
                    "workspace_dir": str(workspace),
                },
            ),
            encoding="utf-8",
        )
    original_glob = Path.glob
    monkeypatch.setattr(
        Path,
        "glob",
        lambda path, pattern: iter(sorted(original_glob(path, pattern))),
    )
    monkeypatch.setattr(mod, "_state_dir", tmp_path)
    monkeypatch.setattr(acl.time, "sleep", lambda _: None)
    userenv = MagicMock()
    monkeypatch.setattr(mod, "_get_userenv", lambda: userenv)
    visited = []

    def remove_ace(meta, _file):
        path = meta["workspace_dir"]
        visited.append(path)
        if path == str(bad_path):
            if unexpected_error:
                raise RuntimeError("Win32 cleanup failed")
            # Exercise logging inside the low-level ACL API too.
            acl.logger.warning("ACL deletion failed")
            raise OSError("ACL deletion failed")
        return True

    monkeypatch.setattr(mod.acl, "cleanup", remove_ace)
    userenv.DeleteAppContainerProfile.return_value = 0
    mod.shutdown_cleanup(log_progress=False)

    assert visited[0] == str(bad_path)
    assert str(good_path) in visited
    assert not (containers / "b_good.json").exists()
    assert (containers / "a_bad.json").exists()


@pytest.fixture
def acl_setup(tmp_path, monkeypatch):
    """Isolate setup and rollback from every native ACL operation."""
    from qwenpaw.sandbox import windows_appcontainer_sandbox as app

    home = tmp_path / "Users" / "fixture"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(app, "_state_dir", home / ".qwenpaw")
    for name, result in {
        "_is_admin": True,
        "_find_reusable_container": None,
        "_create_appcontainer_profile": "fixture-sid",
        "_get_python_install_dir": None,
        "_get_kernel32": MagicMock(),
        "_get_userenv": MagicMock(),
        "_string_to_sid": 42,
        "_set_path_ace": True,
        "_delete_appcontainer_profile": True,
    }.items():
        monkeypatch.setattr(app, name, MagicMock(return_value=result))
    from contextlib import nullcontext

    monkeypatch.setattr(app.acl, "_verified_acl_handle", nullcontext)
    monkeypatch.setattr(app.acl, "_file_id", lambda handle: "a" * 48)
    monkeypatch.setattr(app.acl, "matches_profile", lambda name, sid: True)
    monkeypatch.setattr(app.acl, "_remove_explicit", MagicMock())
    config = SandboxConfig(
        mode=SandboxMode.WINDOWS,
        workspace_dir=str(home / "project"),
        mounts=[MountSpec(path=str(home / "data"), writable=False)],
        allow_read_all=False,
    )
    from qwenpaw.sandbox import create_sandbox

    with patch("sys.platform", "win32"):
        sandbox = create_sandbox(config)
    assert isinstance(sandbox, WindowsAppContainerSandbox)
    return app, sandbox, home


@pytest.mark.parametrize(
    "target",
    [
        ".",
        "..",
        "AppData",
        "AppData/Local",
        "AppData/Local/Programs",
        "AppData/Roaming",
        "data/..",
    ],
)
async def test_sensitive_mount_rejected_before_reuse(acl_setup, target):
    """A broad mount must never reach ACL setup or profile reuse."""
    app, sandbox, home = acl_setup
    sandbox._config.mounts = [MountSpec(path=str(home / target))]
    with pytest.raises(ValueError, match="sensitive"):
        await sandbox.__aenter__()
    app._find_reusable_container.assert_not_called()
    app._set_path_ace.assert_not_called()


async def test_partial_acl_failure_preserves_manifest(acl_setup):
    """The first write is recoverable even when rollback fails."""
    app, sandbox, home = acl_setup
    state = sandbox._state_dir
    paths = [str(home / "project"), str(home / "data")]

    def write(path, *_args, **_kwargs):
        assert (state / "containers").is_dir()
        (metadata,) = (state / "containers").glob("*.json")
        meta = json.loads(metadata.read_text(encoding="utf-8"))
        assert meta["acl_manifest"]["grant_paths"] == paths
        assert meta["acl_manifest"]["file_ids"][path] == "a" * 48
        assert _kwargs["handle"] == path
        return path == paths[0]

    app._set_path_ace.side_effect = write
    app.acl._remove_explicit.side_effect = OSError("failed")
    with pytest.raises(OSError, match="ACL"):
        await sandbox.__aenter__()
    assert sandbox._container_sid is None
    app.acl._remove_explicit.assert_any_call(paths[0], "fixture-sid")
    saved = next((state / "containers").glob("*.json"))
    meta = json.loads(saved.read_text(encoding="utf-8"))
    assert meta["sid"] == "fixture-sid"
    assert meta["acl_manifest"]["grant_paths"] == paths


async def test_exception_rolls_back_before_propagating(acl_setup):
    """Rollback removes the manifest only after successful cleanup."""
    app, sandbox, home = acl_setup
    app._set_path_ace.side_effect = [True, OSError("write failed")]
    with pytest.raises(OSError, match="write failed"):
        await sandbox.__aenter__()
    app.acl._remove_explicit.assert_any_call(
        str(home / "project"),
        "fixture-sid",
    )
    assert not list((sandbox._state_dir / "containers").glob("*.json"))
    assert sandbox._container_sid is None


@pytest.mark.parametrize("source", ["workspace", "deny", "python"])
async def test_sensitive_non_mount_target(acl_setup, source, monkeypatch):
    """Validate all sources before granting the first workspace ACE."""
    app, sandbox, home = acl_setup
    root = home.parent / "redirected"
    root.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(root))
    if source == "workspace":
        sandbox._config.workspace_dir = str(root)
    elif source == "deny":
        sandbox._config.deny_paths = [str(root)]
    else:
        app._get_python_install_dir.return_value = str(root)
    with pytest.raises(ValueError, match="sensitive"):
        await sandbox.__aenter__()
    app._set_path_ace.assert_not_called()


async def test_metadata_write_required_before_acl(acl_setup):
    """A persistence failure must not leave untracked grants."""
    app, sandbox, _ = acl_setup
    with patch.object(app, "_save_container_metadata", side_effect=OSError):
        with pytest.raises(OSError):
            await sandbox.__aenter__()
    app._set_path_ace.assert_not_called()
    assert sandbox._container_sid is None


async def test_only_completed_setup_is_reused(acl_setup):
    """Scoped grants can be reused, but an interrupted plan cannot."""
    app, sandbox, _ = acl_setup
    await sandbox.__aenter__()
    app._find_reusable_container.return_value = "fixture-sid"
    await app.WindowsAppContainerSandbox(sandbox._config).__aenter__()
    assert app._set_path_ace.call_count == 2
    metadata = next((sandbox._state_dir / "containers").glob("*.json"))
    meta = json.loads(metadata.read_text(encoding="utf-8"))
    meta["acl_pending"] = True
    metadata.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(OSError, match="Incomplete"):
        await app.WindowsAppContainerSandbox(sandbox._config).__aenter__()


@pytest.mark.parametrize("prefix", ["\\\\?\\", "\\\\.\\", "//?/"])
async def test_device_namespace_mount_rejected(acl_setup, prefix):
    app, sandbox, home = acl_setup
    sandbox._config.mounts = [MountSpec(path=prefix + str(home))]
    with pytest.raises(ValueError, match="sensitive"):
        await sandbox.__aenter__()
    app._set_path_ace.assert_not_called()


async def test_junction_retarget_cannot_redirect_grant(acl_setup):
    app, sandbox, home = acl_setup
    original = home / "data"
    alias = home / "link"
    sandbox._config.mounts = [MountSpec(path=str(alias))]
    target = original
    resolve = Path.resolve

    def resolve_alias(path, *args, **kwargs):
        return resolve(target if path == alias else path, *args, **kwargs)

    def create(*_args):
        nonlocal target
        target = home
        return "fixture-sid"

    app._create_appcontainer_profile.side_effect = create
    with patch.object(Path, "resolve", resolve_alias):
        await sandbox.__aenter__()
        assert app._set_path_ace.call_args.args[0] == str(original.resolve())
    await sandbox.destroy()
    app.acl._remove_explicit.assert_any_call(
        str(original.resolve()),
        "fixture-sid",
    )


async def test_lookup_miss_preserves_pending_manifest(acl_setup):
    app, sandbox, _ = acl_setup
    name = "qwenpaw_" + _compute_acl_fingerprint(sandbox._config)[:12]
    metadata = sandbox._state_dir / "containers" / f"{name}.json"
    metadata.parent.mkdir(parents=True)
    pending = '{"sid": "fixture-sid", "acl_pending": true}'
    metadata.write_text(pending, encoding="utf-8")
    with pytest.raises(OSError):
        await sandbox.__aenter__()
    assert metadata.read_text(encoding="utf-8") == pending
    app._set_path_ace.assert_not_called()


@pytest.mark.parametrize("retargeted", [True, False])
def test_verified_handle_controls_write(monkeypatch, tmp_path, retargeted):
    from qwenpaw.sandbox import _appcontainer_acl as shared

    kernel = MagicMock()
    kernel.CreateFileW.return_value = 0x100000001
    path = tmp_path / "safe"
    actual = tmp_path if retargeted else path

    def final_path(_handle, buf, *_args):
        buf.value = "\\\\?\\" + str(actual)
        return len(buf.value)

    kernel.GetFinalPathNameByHandleW.side_effect = final_path
    monkeypatch.setattr(shared, "_get_kernel32", lambda: kernel)
    if retargeted:
        with pytest.raises(OSError, match="target changed"):
            with shared._verified_acl_handle(str(path)):
                pytest.fail("substituted target accepted")
    else:
        with shared._verified_acl_handle(str(path)) as handle:
            assert handle.value == 0x100000001
        kernel.CloseHandle.assert_called_once_with(handle)
    kernel.CloseHandle.assert_called_once()


def test_pending_manifest_creation_never_replaces_record(tmp_path):
    args = (tmp_path, "qwenpaw_fixture", "sid", "project")
    _save_container_metadata(*args, pending=True)
    metadata = tmp_path / "containers" / "qwenpaw_fixture.json"
    original = metadata.read_bytes()
    with pytest.raises(FileExistsError):
        _save_container_metadata(*args, pending=True)
    assert metadata.read_bytes() == original


async def test_replacement_keeps_manifest(acl_setup, monkeypatch):
    app, sandbox, _ = acl_setup
    await sandbox.__aenter__()
    metadata = next((sandbox._state_dir / "containers").glob("*.json"))
    before = metadata.read_bytes()
    monkeypatch.setattr(app.acl, "_file_id", lambda handle: "b" * 48)
    await sandbox.destroy()
    assert metadata.read_bytes() == before
    app._delete_appcontainer_profile.assert_not_called()
    app.acl._remove_explicit.assert_not_called()


async def test_interrupted_cleanup_blocks_reuse(acl_setup):
    app, sandbox, _ = acl_setup
    await sandbox.__aenter__()
    app.acl._remove_explicit.side_effect = [None, OSError("denied")]
    await sandbox.destroy()
    metadata = next((sandbox._state_dir / "containers").glob("*.json"))
    assert json.loads(metadata.read_text(encoding="utf-8"))["acl_pending"]
    app._find_reusable_container.return_value = "fixture-sid"
    with pytest.raises(OSError, match="Incomplete"):
        await app.WindowsAppContainerSandbox(sandbox._config).__aenter__()


@pytest.mark.parametrize(
    "change",
    ["invalid_owner", "pending_during_validation"],
)
async def test_reuse_rejects_invalid_or_changed_record(
    acl_setup,
    monkeypatch,
    change,
):
    app, sandbox, _ = acl_setup
    await sandbox.__aenter__()
    await sandbox.stop()
    metadata = next((sandbox._state_dir / "containers").glob("*.json"))
    app._find_reusable_container.return_value = "fixture-sid"
    meta = json.loads(metadata.read_text(encoding="utf-8"))
    if change == "invalid_owner":
        meta["owner_pid"] = False
        metadata.write_text(json.dumps(meta), encoding="utf-8")
    else:

        def change_record(_handle):
            meta["acl_pending"] = True
            metadata.write_text(json.dumps(meta), encoding="utf-8")
            return "a" * 48

        monkeypatch.setattr(app.acl, "_file_id", change_record)
    other = app.WindowsAppContainerSandbox(sandbox._config)
    with pytest.raises(OSError):
        await other.__aenter__()
    assert other._container_sid is None


async def test_reuse_prevents_concurrent_cleanup(acl_setup, monkeypatch):
    app, sandbox, _ = acl_setup
    await sandbox.__aenter__()
    await sandbox.stop()
    metadata = next((sandbox._state_dir / "containers").glob("*.json"))
    app._find_reusable_container.return_value = "fixture-sid"
    meta = json.loads(metadata.read_text(encoding="utf-8"))
    identify = app.acl._file_id

    def try_cleanup(handle):
        monkeypatch.setattr(app.acl, "_file_id", identify)
        app._cleanup_single_container(meta, metadata)
        return identify(handle)

    monkeypatch.setattr(app.acl, "_file_id", try_cleanup)
    other = app.WindowsAppContainerSandbox(sandbox._config)
    async with other:
        app.acl._remove_explicit.assert_not_called()
        await sandbox.destroy()
        assert metadata.is_file()
        app._delete_appcontainer_profile.assert_not_called()
    assert other._container_sid is None
    await sandbox.destroy()
    assert not metadata.exists()


@pytest.mark.parametrize("outcome", ["success", "error", "stop"])
async def test_cancel_pending_launch(acl_setup, monkeypatch, outcome):
    """Cleanup must not overtake a worker returning a child after cancellation."""
    import threading

    app, sandbox, _ = acl_setup
    await sandbox.__aenter__()
    metadata = next((sandbox._state_dir / "containers").glob("*.json"))
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    kernel = app._get_kernel32.return_value

    def launch(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(10)
        if outcome == "error":
            raise OSError("launch failed after cancellation")
        return 123, 100, 101, 102

    def close(handle):
        with pytest.raises(OSError):
            with app.acl.profile_lock(metadata):
                pytest.fail("lease released before handle cleanup")

    kernel.CloseHandle.side_effect = close
    monkeypatch.setattr(app, "_create_process_in_appcontainer", launch)
    task = asyncio.create_task(sandbox.execute("fixture"))
    stop = None
    try:
        await asyncio.wait_for(started.wait(), 5)
        if outcome == "stop":
            stop = asyncio.create_task(sandbox.stop())
        else:
            task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        still_running = not task.done()
        try:
            with app.acl.profile_lock(metadata):
                locked = False
        except OSError:
            locked = True
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        if stop is not None:
            await stop
    assert locked and still_running
    if outcome == "error":
        kernel.TerminateProcess.assert_not_called()
        kernel.CloseHandle.assert_not_called()
    else:
        kernel.TerminateProcess.assert_called_once_with(100, 1)
        assert sorted(
            c.args[0] for c in kernel.CloseHandle.call_args_list
        ) == [100, 101, 102]
    assert sandbox._process_handle is None
    with app.acl.profile_lock(metadata):
        pass


def test_launch_setup_failure_closes_all_pipes(monkeypatch):
    from qwenpaw.sandbox import windows_appcontainer_sandbox as app

    kernel = MagicMock()
    monkeypatch.setattr(app, "_get_kernel32", lambda: kernel)
    monkeypatch.setattr(app, "_create_stdio_pipes", lambda _: (10, 11, 12, 13))
    monkeypatch.setattr(
        app,
        "_setup_security_capabilities",
        MagicMock(side_effect=OSError("setup failed")),
    )
    with pytest.raises(OSError, match="setup failed"):
        app._create_process_in_appcontainer("fixture", "sid", [], "cwd")
    assert sorted(c.args[0] for c in kernel.CloseHandle.call_args_list) == [
        10,
        11,
        12,
        13,
    ]


async def test_cancel_during_process_registration(acl_setup, monkeypatch):
    app, sandbox, _ = acl_setup
    kernel = app._get_kernel32.return_value
    registering = asyncio.Event()

    async def watch(pid):
        registering.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(app, "watch_shell_process_async", watch)
    monkeypatch.setattr(
        app,
        "_create_process_in_appcontainer",
        MagicMock(return_value=(123, 100, 101, 102)),
    )
    task = asyncio.create_task(sandbox.execute("fixture"))
    await asyncio.wait_for(registering.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    kernel.TerminateProcess.assert_called_once_with(100, 1)
    kernel.WaitForSingleObject.assert_called_once_with(100, app._INFINITE)
    assert sorted(c.args[0] for c in kernel.CloseHandle.call_args_list) == [
        100,
        101,
        102,
    ]
    assert sandbox._container_sid is None


async def test_cancel_during_pipe_drain(acl_setup, monkeypatch):
    import threading

    app, sandbox, _ = acl_setup
    kernel = app._get_kernel32.return_value
    loop = asyncio.get_running_loop()
    reading = asyncio.Event()
    terminated = asyncio.Event()
    release = threading.Event()

    def read(handle, _kernel):
        loop.call_soon_threadsafe(reading.set)
        assert release.wait(10)
        return b""

    kernel.WaitForSingleObject.return_value = 0
    kernel.TerminateProcess.side_effect = lambda *_: loop.call_soon_threadsafe(
        terminated.set,
    )
    monkeypatch.setattr(app, "_read_pipe", read)
    monkeypatch.setattr(
        app,
        "_create_process_in_appcontainer",
        MagicMock(return_value=(123, 100, 101, 102)),
    )
    task = asyncio.create_task(sandbox.execute("fixture"))
    try:
        await asyncio.wait_for(reading.wait(), 5)
        task.cancel()
        await asyncio.wait_for(terminated.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        kernel.CloseHandle.assert_not_called()
        assert sandbox._container_sid is not None
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert sorted(c.args[0] for c in kernel.CloseHandle.call_args_list) == [
        100,
        101,
        102,
    ]
    assert sandbox._container_sid is None
