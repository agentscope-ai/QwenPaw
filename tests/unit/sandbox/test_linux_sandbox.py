# -*- coding: utf-8 -*-
# pylint: disable=unused-argument
"""Unit tests for Linux Landlock sandbox and probe_sandbox_support."""

from __future__ import annotations

import asyncio
import errno
import os
import signal
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, mock_open, patch

import pytest

from qwenpaw.sandbox import (
    MountSpec,
    SandboxCapability,
    SandboxConfig,
    SandboxMode,
    create_sandbox,
    probe_sandbox_support,
)
from qwenpaw.sandbox.config import (
    _probe_linux_landlock,
    _probe_macos_seatbelt,
    detect_platform_mode,
)

# os.uname is Linux/macOS only; skip entirely on Windows.
pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason=(
        "Linux sandbox tests require os.uname which is unavailable on Windows"
    ),
)

# ============================================================================
# probe_sandbox_support() — platform routing
# ============================================================================


class TestProbeSandboxSupport:
    """Test probe_sandbox_support() for each platform."""

    @pytest.fixture(autouse=True)
    def _clear_probe_cache(self):
        """Clear lru_cache so each test starts fresh."""
        probe_sandbox_support.cache_clear()
        yield
        probe_sandbox_support.cache_clear()

    @patch("sys.platform", "darwin")
    @patch("shutil.which", return_value="/usr/bin/sandbox-exec")
    def test_darwin_delegates_to_seatbelt(self, mock_which):
        result = probe_sandbox_support()
        assert result.supported is True
        assert result.mode == SandboxMode.SEATBELT

    @patch("sys.platform", "linux")
    @patch("shutil.which", return_value=None)  # bwrap not found
    @patch("os.uname")
    def test_linux_delegates_to_landlock(self, mock_uname, mock_which):
        # bwrap not found → falls through to Landlock → kernel too old
        mock_uname.return_value = MagicMock(release="4.0.0")
        result = probe_sandbox_support()
        # Should go through _probe_linux_landlock and fail on kernel version
        assert result.mode == SandboxMode.NONE
        assert "4.0" in result.reason

    @patch("sys.platform", "win32")
    @patch("qwenpaw.sandbox.config._probe_windows")
    def test_windows_calls_windows_probe(self, mock_probe):
        mock_probe.return_value = SandboxCapability(
            supported=False,
            mode=SandboxMode.NONE,
            reason="Not running on Windows",
        )
        result = probe_sandbox_support()
        mock_probe.assert_called_once()
        assert result.supported is False

    @patch("sys.platform", "freebsd13")
    def test_unknown_platform_returns_unsupported(self):
        result = probe_sandbox_support()
        assert result.supported is False
        assert result.mode == SandboxMode.NONE


# ============================================================================
# _probe_linux_landlock() — detailed Linux detection
# ============================================================================


class TestProbeLinuxLandlock:
    """Test Linux Landlock probe logic with various kernel/LSM scenarios."""

    @patch("os.uname")
    def test_kernel_too_old(self, mock_uname):
        mock_uname.return_value = MagicMock(release="5.10.112-generic")
        result = _probe_linux_landlock()
        assert result.supported is False
        assert "5.10" in result.reason
        assert "< 5.13" in result.reason
        assert result.mode == SandboxMode.NONE

    @patch("os.uname")
    def test_kernel_version_parse_error(self, mock_uname):
        mock_uname.return_value = MagicMock(release="invalid-kernel")
        result = _probe_linux_landlock()
        assert result.supported is False
        assert "Cannot parse" in result.reason

    @patch("builtins.open", mock_open(read_data="capability,yama,apparmor"))
    @patch("os.uname")
    def test_landlock_not_in_lsm(self, mock_uname):
        mock_uname.return_value = MagicMock(release="5.15.0-125-generic")
        result = _probe_linux_landlock()
        assert result.supported is False
        assert "not in LSM list" in result.reason

    @patch("builtins.open", side_effect=OSError("Permission denied"))
    @patch("os.uname")
    def test_lsm_file_unreadable(self, mock_uname, mock_file):
        mock_uname.return_value = MagicMock(release="5.15.0-125-generic")
        result = _probe_linux_landlock()
        assert result.supported is False
        assert "Cannot read" in result.reason

    @patch("platform.machine", return_value="x86_64")
    @patch(
        "builtins.open",
        mock_open(read_data="lockdown,capability,landlock,yama,apparmor"),
    )
    @patch("os.uname")
    def test_landlock_supported_abi_v4(self, mock_uname, mock_machine):
        mock_uname.return_value = MagicMock(release="6.7.0-generic")

        # Mock ctypes.CDLL to return a fake libc with syscall returning 4
        mock_libc = MagicMock()
        mock_libc.syscall.return_value = 4  # ABI v4

        with (
            patch("ctypes.CDLL", return_value=mock_libc),
            patch(
                "ctypes.util.find_library",
                return_value="libc.so.6",
            ),
        ):
            result = _probe_linux_landlock()

        assert result.supported is True
        assert result.mode == SandboxMode.LANDLOCK
        assert result.landlock_abi_version == 4
        assert "ABI v4" in result.reason

    @patch("platform.machine", return_value="x86_64")
    @patch("builtins.open", mock_open(read_data="landlock,capability"))
    @patch("os.uname")
    def test_landlock_syscall_fails(self, mock_uname, mock_machine):
        mock_uname.return_value = MagicMock(release="5.15.0-generic")

        mock_libc = MagicMock()
        mock_libc.syscall.return_value = -1  # failure

        with (
            patch("ctypes.CDLL", return_value=mock_libc),
            patch(
                "ctypes.util.find_library",
                return_value="libc.so.6",
            ),
            patch("ctypes.get_errno", return_value=38),
        ):
            result = _probe_linux_landlock()

        assert result.supported is False
        assert "syscall failed" in result.reason


# ============================================================================
# _probe_macos_seatbelt()
# ============================================================================


class TestProbeMacosSeatbelt:
    """Test macOS Seatbelt probe."""

    @patch("shutil.which", return_value="/usr/bin/sandbox-exec")
    def test_sandbox_exec_available(self, mock_which):
        result = _probe_macos_seatbelt()
        assert result.supported is True
        assert result.mode == SandboxMode.SEATBELT

    @patch("shutil.which", return_value=None)
    def test_sandbox_exec_not_found(self, mock_which):
        result = _probe_macos_seatbelt()
        assert result.supported is False
        assert result.mode == SandboxMode.NONE


# ============================================================================
# detect_platform_mode() — integration with probe
# ============================================================================


class TestDetectPlatformMode:
    """Test that detect_platform_mode uses probe results."""

    @patch("qwenpaw.sandbox.config.probe_sandbox_support")
    def test_returns_probe_mode(self, mock_probe):
        mock_probe.return_value = SandboxCapability(
            supported=True,
            mode=SandboxMode.LANDLOCK,
            reason="ok",
            landlock_abi_version=3,
        )
        assert detect_platform_mode() == SandboxMode.LANDLOCK

    @patch("qwenpaw.sandbox.config.probe_sandbox_support")
    def test_returns_none_when_unsupported(self, mock_probe):
        mock_probe.return_value = SandboxCapability(
            supported=False,
            mode=SandboxMode.NONE,
            reason="too old",
        )
        assert detect_platform_mode() == SandboxMode.NONE


# ============================================================================
# LinuxSandbox._generate_sandbox_script — rule compilation
# ============================================================================


class TestLinuxSandboxExecution:
    """Test Landlock sandbox process configuration."""

    async def test_anonymous_launcher_and_group_cleanup(self, tmp_path):
        """No shared launcher file, including after a normal leader exit."""
        from qwenpaw.sandbox.linux_sandbox import LinuxSandbox

        sandbox = LinuxSandbox(
            SandboxConfig(
                mode=SandboxMode.LANDLOCK,
                workspace_dir=str(tmp_path),
            ),
        )
        with (
            patch(
                "qwenpaw.sandbox.linux_sandbox._generate_sandbox_script",
                return_value=(
                    "import sys\n"
                    "print('sandbox', sys.flags.isolated, sys.flags.no_site)"
                ),
            ),
            patch(
                "asyncio.create_subprocess_exec",
                wraps=asyncio.create_subprocess_exec,
            ) as create_process,
            patch("os.killpg") as kill_group,
            patch("tempfile.mkstemp", side_effect=AssertionError),
        ):
            async with sandbox:
                result = await sandbox.execute("echo ok")

        assert result.exit_code == 0, result.stderr
        assert result.stdout.strip() == "sandbox 1 1"
        args, options = create_process.call_args
        assert options["stdin"] is asyncio.subprocess.DEVNULL
        assert options["start_new_session"]
        assert len(options["pass_fds"]) == 1
        assert all("print(" not in arg for arg in args)
        kill_group.assert_called_once()
        assert kill_group.call_args.args[1] == signal.SIGKILL

    async def test_incomplete_launcher_is_rejected(self):
        from qwenpaw.sandbox.linux_sandbox import _spawn_landlock

        loop = asyncio.get_running_loop()
        send = loop.sock_sendall

        async def truncate(sock, data):
            await send(sock, data[:-1])

        with patch.object(loop, "sock_sendall", truncate):
            proc = await _spawn_landlock(
                sys.executable,
                "print('must not run')\n",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        out, err = await proc.communicate()
        assert proc.returncode != 0
        assert not out
        assert b"incomplete launcher" in err

    async def test_private_tmp_per_command(self, tmp_path):
        from qwenpaw.sandbox import linux_sandbox as linux

        config = SandboxConfig(
            mode=SandboxMode.LANDLOCK,
            workspace_dir=str(tmp_path),
            allow_read_all=False,
            env_vars={"TMPDIR": "/tmp"},
        )
        sandbox = linux.LinuxSandbox(config)
        directories = []
        generate = linux._generate_sandbox_script

        def inspect_policy(effective, *args):
            directory = Path(effective.env_vars["TMPDIR"])
            directories.append(directory)
            assert directory.parent == Path("/tmp")
            assert directory.is_dir()
            assert effective.env_vars["TMP"] == str(directory)
            assert effective.env_vars["TEMP"] == str(directory)
            script = generate(effective, *args)
            assert "add_path('/tmp'," not in script
            assert f"add_path({str(directory)!r}," in script
            assert effective.mounts[-1].writable
            return "print('ok')"

        with patch.object(linux, "_generate_sandbox_script", inspect_policy):
            for _ in range(2):
                result = await sandbox.execute("true")
                assert result.exit_code == 0, result.stderr
                assert not directories[-1].exists()
        assert directories[0] != directories[1]
        assert config.env_vars == {"TMPDIR": "/tmp"}
        assert not config.mounts

    async def test_worker_keeps_stdin_for_ipc(self, tmp_path):
        from qwenpaw.sandbox import process
        from qwenpaw.sandbox.linux_sandbox import LinuxSandbox

        config = SandboxConfig(
            mode=SandboxMode.LANDLOCK,
            workspace_dir=str(tmp_path),
        )
        session = process.SandboxProcess(
            config,
            [sys.executable, "-u"],
            cwd=str(tmp_path),
            env={},
            limit=4096,
        )
        # Larger than typical socket buffers and Linux's single-argument limit.
        script = "#" + "x" * 524288 + "\nprint(input(), flush=True)"
        with (
            patch.object(
                process,
                "create_sandbox",
                return_value=LinuxSandbox(config),
            ),
            patch.object(
                process,
                "_generate_sandbox_script",
                return_value=script,
            ),
            patch.object(Path, "write_text", side_effect=AssertionError),
        ):
            async with asyncio.timeout(10), session:
                await session.write(b"ping\n")
                assert await session.readline() == b"ping\n"

    @pytest.mark.parametrize("cancel", [False, True])
    async def test_cleanup_on_interruption(self, tmp_path, cancel):
        from qwenpaw.sandbox import linux_sandbox as linux

        sandbox = linux.LinuxSandbox(
            SandboxConfig(
                mode=SandboxMode.LANDLOCK,
                workspace_dir=str(tmp_path),
                timeout_seconds=10 if cancel else 0.1,
            ),
        )
        started = asyncio.Event()

        async def wait_for_exit():
            started.set()
            await asyncio.Future()

        proc = MagicMock(pid=123, returncode=None)
        proc.communicate = wait_for_exit
        with (
            patch.object(linux, "_spawn_landlock", return_value=proc),
            patch.object(
                linux,
                "_generate_sandbox_script",
                return_value="pass",
            ) as generate,
            patch("os.killpg") as kill_group,
        ):
            task = asyncio.create_task(sandbox.execute("true"))
            await asyncio.wait_for(started.wait(), timeout=5)
            if cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                assert (await task).timed_out
        kill_group.assert_called_once_with(proc.pid, signal.SIGKILL)
        assert not Path(generate.call_args.args[0].env_vars["TMPDIR"]).exists()

    @pytest.mark.skipif(sys.platform != "linux", reason="requires Landlock")
    async def test_kernel_isolates_scratch_directory(self, tmp_path):
        from qwenpaw.sandbox import linux_sandbox as linux

        # Containers may support Landlock without exposing securityfs.
        try:
            fd = linux._landlock_create_ruleset(
                linux._get_libc(),
                linux._FS_READ_ACCESS,
            )
        except OSError as exc:
            if exc.errno in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM):
                pytest.skip(str(exc))
            raise
        os.close(fd)
        sandbox = linux.LinuxSandbox(
            SandboxConfig(
                mode=SandboxMode.LANDLOCK,
                workspace_dir=str(tmp_path),
                mounts=[MountSpec(str(tmp_path), writable=True)],
                allow_read_all=False,
            ),
        )
        result = await sandbox.execute(
            'test -w "$TMPDIR" && touch "$TMPDIR/file" && '
            'test "$TMPDIR" != /tmp && printf "%s" "$TMPDIR"',
        )
        assert result.exit_code == 0, result.stderr
        assert not Path(result.stdout).exists()
        # A sibling outside every grant must remain inaccessible.
        with tempfile.TemporaryDirectory(dir="/tmp") as sibling:
            result = await sandbox.execute(f"touch {sibling}/file")
            assert result.exit_code != 0
            assert not (Path(sibling) / "file").exists()


class TestLinuxSandboxRuleCompilation:
    """Test that Landlock rules are correctly generated from SandboxConfig."""

    def test_basic_workspace_mount(self):
        from qwenpaw.sandbox.linux_sandbox import _generate_sandbox_script

        config = SandboxConfig(
            mode=SandboxMode.LANDLOCK,
            workspace_dir="/home/user/project",
            mounts=[MountSpec(path="/home/user/project", writable=True)],
        )
        script = _generate_sandbox_script(
            config,
            "echo hello",
            "/home/user/project",
            1,
        )

        # Should contain the workspace path with write access
        assert "/home/user/project" in script
        assert "add_path" in script
        assert "exec" in script.lower()

    def test_readonly_mount(self):
        from qwenpaw.sandbox.linux_sandbox import (
            _FS_READ_ACCESS,
            _FS_WRITE_ACCESS,
            _generate_sandbox_script,
        )

        config = SandboxConfig(
            mode=SandboxMode.LANDLOCK,
            workspace_dir="/home/user/project",
            mounts=[
                MountSpec(path="/home/user/project", writable=True),
                MountSpec(path="/opt/data", writable=False),
            ],
        )
        with patch("os.path.exists", return_value=True):
            script = _generate_sandbox_script(
                config,
                "ls",
                "/home/user/project",
                1,
            )

        # /opt/data should be in the script with read-only access
        assert "/opt/data" in script

    def test_deny_paths_excluded(self):
        from qwenpaw.sandbox.linux_sandbox import _generate_sandbox_script

        config = SandboxConfig(
            mode=SandboxMode.LANDLOCK,
            workspace_dir="/home/user/project",
            mounts=[MountSpec(path="/home/user/project", writable=True)],
            allow_read_all=False,
            deny_paths=["/home/user/.ssh"],
        )
        script = _generate_sandbox_script(
            config,
            "ls",
            "/home/user/project",
            1,
        )

        # deny_paths should NOT appear as an add_path call
        # (the path should not be granted access)
        lines_with_ssh = [
            line
            for line in script.split("\n")
            if ".ssh" in line and "add_path" in line
        ]
        assert len(lines_with_ssh) == 0

    def test_executable_false(self):
        from qwenpaw.sandbox.linux_sandbox import (
            _FS_EXEC_ACCESS,
            _generate_sandbox_script,
        )

        config = SandboxConfig(
            mode=SandboxMode.LANDLOCK,
            workspace_dir="/home/user/project",
            mounts=[
                MountSpec(
                    path="/home/user/project",
                    writable=True,
                    executable=True,
                ),
                MountSpec(
                    path="/tmp/untrusted",
                    writable=True,
                    executable=False,
                ),
            ],
        )
        script = _generate_sandbox_script(
            config,
            "ls",
            "/home/user/project",
            1,
        )

        # /tmp/untrusted should NOT have EXEC access bit
        # Find the line with /tmp/untrusted
        for line in script.split("\n"):
            if "/tmp/untrusted" in line and "add_path" in line:
                # The hex access mask should NOT include EXEC (0x1)
                assert (
                    f"0x{_FS_EXEC_ACCESS:x}" not in line
                    or "0x1" not in line.split(",")[1]
                )
                break


# ============================================================================
# Governance: sandbox_available=False when the platform cannot sandbox
# ============================================================================


class TestGovernanceSandboxUnavailable:
    """Probe degradation: sandbox_available is False when unsupported.

    (A shell SANDBOX_FALLBACK then runs unsandboxed via ALLOW in
    ``assert_policy``; that behavior is covered in test_policy.py.)
    """

    def test_sandbox_fallback_becomes_ask(self):
        """When the platform cannot sandbox, ``sandbox_available`` is False."""
        cap = SandboxCapability(
            supported=False,
            mode=SandboxMode.NONE,
            reason="Kernel 5.10 < 5.13, Landlock unavailable",
        )

        from qwenpaw.governance.resource_governor import ResourceGovernor

        governor = ResourceGovernor(workspace_dir="/tmp/test_ws")

        # Mock policy loading to avoid filesystem operations
        with (
            patch(
                "qwenpaw.governance.resource_governor.load_governance_policy",
            ) as mock_load,
            patch("pathlib.Path.mkdir"),
            patch(
                "qwenpaw.governance.resource_governor.probe_sandbox_support",
                return_value=cap,
            ),
        ):
            mock_policy = MagicMock()
            mock_load.return_value = mock_policy
            governor.start()

        assert governor.sandbox_available is False
        assert (
            governor.sandbox_capability.reason
            == "Kernel 5.10 < 5.13, Landlock unavailable"
        )


# ============================================================================
# Platform compatibility guard — cross-platform downgrade
# ============================================================================


class TestCreateSandboxLandlockDowngrade:
    """Test that LANDLOCK mode downgrades on non-linux platforms."""

    @patch("qwenpaw.sandbox.config.sys")
    @patch(
        "qwenpaw.sandbox.config.detect_platform_mode",
        return_value=SandboxMode.NONE,
    )
    def test_landlock_mode_on_darwin_downgrades(self, mock_detect, mock_sys):
        """LANDLOCK on macOS downgrades to platform default."""
        from qwenpaw.sandbox.local_sandbox import NoneSandbox

        mock_sys.platform = "darwin"
        config = SandboxConfig(
            mode=SandboxMode.LANDLOCK,
            workspace_dir="/tmp/ws",
        )
        sb = create_sandbox(config)
        assert isinstance(sb, NoneSandbox)
        mock_detect.assert_called_once()
