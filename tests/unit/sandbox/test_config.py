# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Unit tests for sandbox config and seatbelt profile generation."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from qwenpaw.sandbox import config as sandbox_config

from qwenpaw.sandbox import (
    MountSpec,
    PortRule,
    SandboxConfig,
    SandboxMode,
    create_sandbox,
)
from qwenpaw.sandbox.macos_sandbox import MacOSSandbox

# ============================================================================
# Task 5.1: test_sandbox_config_defaults
# ============================================================================


class TestSandboxConfigDefaults:
    """Verify all new fields have correct default values."""

    def test_sandbox_config_defaults(self):
        config = SandboxConfig(
            mode=SandboxMode.SEATBELT,
            workspace_dir="/tmp/ws",
        )
        assert config.allow_read_all is True
        assert config.deny_paths == []
        assert config.network_allow == []
        assert config.network_ports is None
        assert config.max_processes is None
        assert config.max_memory_mb is None
        assert config.timeout_seconds == 30
        assert config.env_vars == {}
        assert config.env_mode == "inject"
        assert config.platform_hints == {}

    def test_mount_spec_executable_default(self):
        mount = MountSpec(path="/foo")
        assert mount.writable is False
        assert mount.executable is True

    def test_mount_spec_executable_false(self):
        mount = MountSpec(path="/foo", writable=True, executable=False)
        assert mount.writable is True
        assert mount.executable is False

    def test_port_rule_defaults(self):
        rule = PortRule(port=8080)
        assert rule.port == 8080
        assert rule.direction == "connect"
        assert rule.allow is True


class TestMacOSSandboxExecution:
    """Test macOS sandbox process configuration."""

    def test_execute_redirects_stdin_to_devnull(self):
        """Seatbelt commands must not inherit the parent console stdin."""
        sandbox = MacOSSandbox(
            SandboxConfig(
                mode=SandboxMode.SEATBELT,
                workspace_dir="/tmp/ws",
            ),
        )
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b"ok", b""))

        with patch(
            "qwenpaw.sandbox.macos_sandbox.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=proc),
        ) as create_process:
            result = asyncio.run(sandbox.execute("echo ok"))

        assert result.exit_code == 0
        assert (
            create_process.call_args.kwargs["stdin"]
            is asyncio.subprocess.DEVNULL
        )


# ============================================================================
# Task 5.3-5.6: Seatbelt profile generation tests
# ============================================================================


class TestSeatbeltProfile:
    """Test that _compile_seatbelt_profile correctly uses new config fields."""

    def _make_sandbox(self, **kwargs) -> MacOSSandbox:
        defaults = {
            "mode": SandboxMode.SEATBELT,
            "workspace_dir": "/tmp/test_ws",
            "mounts": [MountSpec(path="/tmp/test_ws", writable=True)],
        }
        defaults.update(kwargs)
        config = SandboxConfig(**defaults)
        return MacOSSandbox(config)

    def test_deny_paths_in_seatbelt_profile(self):
        sandbox = self._make_sandbox(
            deny_paths=["/Users/test/.ssh", "/Users/test/.gnupg"],
        )
        profile = sandbox._compile_seatbelt_profile()

        assert "(deny file-read*" in profile
        assert '(subpath "/Users/test/.ssh")' in profile
        assert '(subpath "/Users/test/.gnupg")' in profile
        # deny_paths should also block writes
        assert "(deny file-write*" in profile

    def test_allow_read_all_true(self):
        sandbox = self._make_sandbox(allow_read_all=True)
        profile = sandbox._compile_seatbelt_profile()

        assert "(allow file-read*)" in profile

    def test_allow_read_all_false(self):
        sandbox = self._make_sandbox(
            allow_read_all=False,
            mounts=[
                MountSpec(path="/tmp/test_ws", writable=True),
                MountSpec(path="/opt/data", writable=False),
            ],
        )
        profile = sandbox._compile_seatbelt_profile()

        # Should NOT have blanket allow file-read*
        # But should have per-mount allow file-read*
        lines = profile.split("\n")
        # Find the "File read" section
        file_read_section = False
        blanket_read = False
        mount_reads = []
        for line in lines:
            if "; File read" in line:
                file_read_section = True
                continue
            if file_read_section:
                if line.strip() == "(allow file-read*)":
                    blanket_read = True
                if "(subpath" in line and "file-read" not in line:
                    # This is a subpath under a previous allow
                    mount_reads.append(line.strip())
                if line.startswith(";") and "File write" in line:
                    break

        assert (
            not blanket_read
        ), "allow_read_all=False should not have blanket (allow file-read*)"
        assert '(subpath "/tmp/test_ws")' in profile
        assert '(subpath "/opt/data")' in profile

    def test_executable_false_generates_deny_exec(self):
        sandbox = self._make_sandbox(
            mounts=[
                MountSpec(path="/tmp/test_ws", writable=True, executable=True),
                MountSpec(
                    path="/tmp/untrusted",
                    writable=True,
                    executable=False,
                ),
            ],
        )
        profile = sandbox._compile_seatbelt_profile()

        assert "(deny process-exec*" in profile
        assert '(subpath "/tmp/untrusted")' in profile
        # Should NOT deny exec for /tmp/test_ws
        # Check that deny process-exec is paired with /tmp/untrusted
        # not /tmp/test_ws
        deny_exec_idx = profile.find("(deny process-exec*")
        assert deny_exec_idx > 0
        after_deny = profile[deny_exec_idx:]
        assert "/tmp/untrusted" in after_deny

    def test_platform_hints_seatbelt_extra_rules(self):
        extra = (
            "(allow iokit-open "
            '(iokit-user-client-class "AGXDeviceUserClient"))'
        )
        sandbox = self._make_sandbox(
            platform_hints={"seatbelt_extra_rules": extra},
        )
        profile = sandbox._compile_seatbelt_profile()

        assert extra in profile
        assert "; Platform hints: extra rules" in profile

    def test_no_platform_hints_no_extra_section(self):
        sandbox = self._make_sandbox()
        profile = sandbox._compile_seatbelt_profile()

        assert "; Platform hints: extra rules" not in profile

    def test_deny_paths_after_all_allows_and_before_extra_rules(self):
        extra = '(allow iokit-open (iokit-user-client-class "TestClient"))'
        sandbox = self._make_sandbox(
            workspace_dir="/Users/test/ws",
            mounts=[MountSpec(path="/Users/test/ws", writable=True)],
            deny_paths=["/Users/test/ws/.env"],
            platform_hints={"seatbelt_extra_rules": extra},
        )
        profile = sandbox._compile_seatbelt_profile()

        deny_idx = profile.index("; Denied sensitive paths")
        extra_idx = profile.index("; Platform hints: extra rules")
        last_read_allow = profile.rindex("(allow file-read*")
        last_write_allow = profile.rindex("(allow file-write*")
        tmp_write_idx = profile.index('(subpath "/tmp")')
        private_tmp_write_idx = profile.index('(subpath "/private/tmp")')
        ws_write_idx = profile.index('(subpath "/Users/test/ws")')

        assert deny_idx > last_read_allow
        assert deny_idx > last_write_allow
        assert deny_idx > tmp_write_idx
        assert deny_idx > private_tmp_write_idx
        assert deny_idx > ws_write_idx
        assert extra_idx > deny_idx

        deny_section = profile[deny_idx:extra_idx]
        assert '(deny file-read*\n  (subpath "/Users/test/ws/.env"))' in (
            deny_section
        )
        assert '(deny file-write*\n  (subpath "/Users/test/ws/.env"))' in (
            deny_section
        )
        assert '(deny process-exec*\n  (subpath "/Users/test/ws/.env"))' in (
            deny_section
        )

    def test_deny_paths_relative_anchored_to_workspace_dir(self):
        sandbox = self._make_sandbox(
            workspace_dir="/Users/test/project",
            mounts=[MountSpec(path="/Users/test/project", writable=True)],
            deny_paths=[".env", ".git/hooks/"],
        )
        profile = sandbox._compile_seatbelt_profile()

        assert '(subpath "/Users/test/project/.env")' in profile
        assert '(subpath "/Users/test/project/.git/hooks")' in profile
        assert '(subpath ".env")' not in profile
        assert '(subpath "/Users/test/project/.git/hooks/")' not in profile

    def test_deny_paths_relative_without_workspace_uses_abspath(
        self,
        tmp_path,
        monkeypatch,
    ):
        monkeypatch.chdir(tmp_path)
        sandbox = self._make_sandbox(
            workspace_dir="",
            mounts=[],
            deny_paths=["rel_secret.env"],
        )
        profile = sandbox._compile_seatbelt_profile()
        expected = os.path.normpath(
            os.path.join(str(tmp_path), "rel_secret.env"),
        )
        if os.name != "posix":
            expected = expected.replace("\\", "/")
        assert f'(subpath "{expected}")' in profile

    @pytest.mark.skipif(
        os.name != "posix",
        reason="POSIX symlink canonicalization test",
    )
    def test_deny_paths_resolves_symlinks_and_canonical_parent(
        self,
        tmp_path: Path,
    ):
        real_parent = tmp_path / "real_parent"
        real_parent.mkdir()
        sym_parent = tmp_path / "sym_parent"
        sym_parent.symlink_to(real_parent)

        real_target = tmp_path / "dotfiles_env"
        real_target.write_text("SECRET=1\n", encoding="utf-8")
        link_entry = real_parent / "linked_env"
        link_entry.symlink_to(real_target)

        deny_via_sym_parent = str(sym_parent / "linked_env")
        nonexistent_via_sym = str(sym_parent / "not_yet" / "secret.txt")

        sandbox = self._make_sandbox(
            workspace_dir=str(tmp_path),
            mounts=[MountSpec(path=str(tmp_path), writable=True)],
            deny_paths=[deny_via_sym_parent, nonexistent_via_sym],
        )
        profile = sandbox._compile_seatbelt_profile()

        canonical_link_parent = os.path.join(
            os.path.realpath(str(real_parent)),
            "linked_env",
        )
        canonical_target = os.path.realpath(str(real_target))
        canonical_nonexistent = os.path.join(
            os.path.realpath(str(real_parent)),
            "not_yet",
            "secret.txt",
        )

        assert f'(subpath "{deny_via_sym_parent}")' in profile
        assert f'(subpath "{canonical_link_parent}")' in profile
        assert f'(subpath "{canonical_target}")' in profile
        assert f'(subpath "{nonexistent_via_sym}")' in profile
        assert f'(subpath "{canonical_nonexistent}")' in profile

    def test_deny_paths_deduplicates_normalized_entries(self):
        sandbox = self._make_sandbox(
            deny_paths=[
                "/Users/test/.ssh",
                "/Users/test/.ssh/",
                "/Users/test/sub/../.ssh",
            ],
        )
        profile = sandbox._compile_seatbelt_profile()
        # Emitted once for file-read*, once for file-write*, once for
        # process-exec*.
        assert profile.count('(subpath "/Users/test/.ssh")') == 3

    def test_deny_paths_skips_empty_and_volume_root(self, caplog):
        sandbox = self._make_sandbox(
            deny_paths=["", "/", "/Users/test/.ssh"],
        )
        with caplog.at_level(
            logging.WARNING,
            logger="qwenpaw.sandbox.macos_sandbox",
        ):
            profile = sandbox._compile_seatbelt_profile()

        assert '(subpath "")' not in profile
        assert '(subpath "/")' not in profile
        assert '(subpath "/Users/test/.ssh")' in profile
        assert "skipping volume root" in caplog.text

    @pytest.mark.skipif(
        os.name != "posix",
        reason="POSIX symlink test",
    )
    def test_deny_paths_symlink_to_root_denies_link_and_skips_root(
        self,
        tmp_path: Path,
        caplog,
    ):
        root_link = tmp_path / "root_link"
        root_link.symlink_to("/")
        sandbox = self._make_sandbox(
            workspace_dir=str(tmp_path),
            mounts=[MountSpec(path=str(tmp_path), writable=True)],
            deny_paths=[str(root_link)],
        )
        with caplog.at_level(
            logging.WARNING,
            logger="qwenpaw.sandbox.macos_sandbox",
        ):
            profile = sandbox._compile_seatbelt_profile()

        assert f'(subpath "{root_link}")' in profile
        assert '(subpath "/")' not in profile
        assert "skipping volume root" in caplog.text

    def test_deny_paths_sbpl_escaping_and_injection_rejection(self):
        sandbox = self._make_sandbox(
            deny_paths=['/Users/test/dir "quoted" \\slash\ttab'],
        )
        profile = sandbox._compile_seatbelt_profile()
        assert (
            '(subpath "/Users/test/dir \\"quoted\\" \\\\slash\ttab")'
            in profile
        )

        for bad_path in (
            "/Users/test/bad\n(allow default)",
            "/Users/test/bad\rpath",
            "/Users/test/bad\x00null",
            "/Users/test/bad\x07bell",
            "/Users/test/bad\x7fdel",
        ):
            bad_sandbox = self._make_sandbox(deny_paths=[bad_path])
            with pytest.raises(ValueError, match="Seatbelt path contains"):
                bad_sandbox._compile_seatbelt_profile()

    def test_deny_paths_emits_ancestor_file_write_unlink_literals(self):
        sandbox = self._make_sandbox(
            workspace_dir="/Users/test/ws",
            mounts=[MountSpec(path="/Users/test/ws", writable=True)],
            deny_paths=["/Users/test/ws/.git/hooks"],
        )
        profile = sandbox._compile_seatbelt_profile()
        deny_idx = profile.index("; Denied sensitive paths")
        deny_section = profile[deny_idx:]

        for ancestor in (
            "/Users/test/ws/.git",
            "/Users/test/ws",
            "/Users/test",
            "/Users",
        ):
            assert (
                f'(deny file-write-unlink\n  (literal "{ancestor}"))'
                in deny_section
            )
        assert '(literal "/")' not in deny_section

    @pytest.mark.skipif(
        os.name != "posix",
        reason="POSIX symlink chain test",
    )
    def test_deny_paths_multi_hop_symlinks_and_cycle_bounded(
        self,
        tmp_path: Path,
    ):
        real_tmp = Path(os.path.realpath(str(tmp_path)))
        c_file = real_tmp / "c_secret"
        c_file.write_text("SECRET\n", encoding="utf-8")
        b_link = real_tmp / "b_link"
        a_link = real_tmp / "a_link"
        b_link.symlink_to(c_file)
        a_link.symlink_to(b_link)

        real_dir = real_tmp / "real_dir"
        real_dir.mkdir()
        (real_dir / "sec.txt").write_text("DIR_SECRET\n", encoding="utf-8")
        d2 = real_tmp / "d2"
        d1 = real_tmp / "d1"
        d2.symlink_to(real_dir)
        d1.symlink_to(d2)

        loop1 = real_tmp / "loop1"
        loop2 = real_tmp / "loop2"
        loop1.symlink_to(loop2)
        loop2.symlink_to(loop1)

        sandbox = self._make_sandbox(
            workspace_dir=str(real_tmp),
            mounts=[MountSpec(path=str(real_tmp), writable=True)],
            deny_paths=[str(a_link), str(d1 / "sec.txt"), str(loop1)],
        )
        profile = sandbox._compile_seatbelt_profile()
        deny_section = profile[profile.index("; Denied sensitive paths") :]

        for expected_target in (
            a_link,
            b_link,
            c_file,
            d1 / "sec.txt",
            d2 / "sec.txt",
            real_dir / "sec.txt",
            loop1,
            loop2,
        ):
            assert f'(subpath "{expected_target}")' in deny_section

        for expected_ancestor in (d1, d2, real_dir, real_tmp):
            assert (
                f'(deny file-write-unlink\n  (literal "{expected_ancestor}"))'
                in deny_section
            )
        # Breaking on a symlink cycle must not accidentally deny the parent dir
        assert f'(subpath "{real_tmp}")' not in deny_section

    def test_deny_paths_double_leading_slash_normalized(self):
        sandbox = self._make_sandbox(
            workspace_dir="//Users/test/ws",
            mounts=[MountSpec(path="/Users/test/ws", writable=True)],
            deny_paths=["//Users/test/.env", "///Users/test/.ssh", ".secret"],
        )
        profile = sandbox._compile_seatbelt_profile()

        assert '(subpath "/Users/test/.env")' in profile
        assert '(subpath "/Users/test/.ssh")' in profile
        assert '(subpath "/Users/test/ws/.secret")' in profile
        assert '"//' not in profile

    def test_deny_paths_empty_workspace_anchors_to_execute_cwd(self):
        sandbox = self._make_sandbox(
            workspace_dir="",
            mounts=[],
            deny_paths=[".env"],
        )
        profile = sandbox._compile_seatbelt_profile(
            cwd="/Users/test/custom_cwd",
        )
        assert '(subpath "/Users/test/custom_cwd/.env")' in profile

        proc = MagicMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b"", b""))
        with patch(
            "qwenpaw.sandbox.macos_sandbox.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=proc),
        ) as create_process:
            asyncio.run(
                sandbox.execute("echo ok", cwd="/Users/test/custom_cwd"),
            )

        compiled_profile = create_process.call_args.args[2]
        assert '(subpath "/Users/test/custom_cwd/.env")' in compiled_profile


# ============================================================================
# Live macOS sandbox-exec enforcement tests
# ============================================================================


@pytest.mark.skipif(
    sys.platform != "darwin" or not shutil.which("sandbox-exec"),
    reason="Requires macOS sandbox-exec",
)
class TestMacOSSandboxLiveEnforcement:
    """Verify real macOS Seatbelt enforcement of deny_paths."""

    def test_deny_path_inside_writable_workspace_blocks_all_ops(self):
        with tempfile.TemporaryDirectory(
            prefix="qwenpaw-sb-",
            dir="/tmp",
        ) as base:
            ws = os.path.join(os.path.realpath(base), "ws")
            os.makedirs(ws)
            env_file = os.path.join(ws, ".env")
            with open(env_file, "w", encoding="utf-8") as fh:
                fh.write("SECRET=original\n")
            sibling_file = os.path.join(ws, ".env.example")
            with open(sibling_file, "w", encoding="utf-8") as fh:
                fh.write("EXAMPLE=1\n")
            allowed_file = os.path.join(ws, "allowed.txt")

            sandbox = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir=ws,
                    mounts=[MountSpec(path=ws, writable=True)],
                    deny_paths=[env_file],
                ),
            )

            async def _run():
                ops = {
                    "read": await sandbox.execute(f"/bin/cat {env_file}"),
                    "write": await sandbox.execute(f"echo PWNED > {env_file}"),
                    "append": await sandbox.execute(
                        f"echo PWNED >> {env_file}",
                    ),
                    "truncate": await sandbox.execute(f": > {env_file}"),
                    "unlink": await sandbox.execute(f"/bin/unlink {env_file}"),
                    "rename": await sandbox.execute(
                        f"/bin/mv {env_file} {ws}/moved_env",
                    ),
                    "hardlink": await sandbox.execute(
                        f"/bin/ln {env_file} {ws}/hardlinked_env",
                    ),
                }
                ok_sibling = await sandbox.execute(
                    f"/bin/cat {sibling_file} && echo OK >> {sibling_file}",
                )
                ok_allowed = await sandbox.execute(
                    f"echo OK > {allowed_file} && /bin/cat {allowed_file}",
                )
                return ops, ok_sibling, ok_allowed

            ops, ok_sibling, ok_allowed = asyncio.run(_run())

            for name, res in ops.items():
                assert (
                    res.exit_code != 0
                ), f"{name} unexpectedly succeeded on denied {env_file}"
                assert (
                    res.sandbox_violation is not None
                ), f"{name} missing sandbox_violation: stderr={res.stderr!r}"

            assert os.path.exists(env_file)
            with open(env_file, encoding="utf-8") as fh:
                assert fh.read() == "SECRET=original\n"
            assert ok_sibling.exit_code == 0
            assert "EXAMPLE=1" in ok_sibling.stdout
            assert ok_allowed.exit_code == 0
            assert ok_allowed.stdout.strip() == "OK"

    def test_deny_path_under_tmp_symlink_blocks_read_write_unlink(self):
        with tempfile.TemporaryDirectory(
            prefix="qwenpaw-sb-",
            dir="/tmp",
        ) as base:
            ws = os.path.join(os.path.realpath(base), "ws")
            os.makedirs(ws)
            tmp_secret_dir = os.path.join(
                "/tmp",
                os.path.basename(base),
                "tmpsec",
            )
            os.makedirs(tmp_secret_dir)
            tmp_secret = os.path.join(tmp_secret_dir, "secret.txt")
            real_secret = os.path.realpath(tmp_secret)
            with open(tmp_secret, "w", encoding="utf-8") as fh:
                fh.write("TOPSECRET\n")

            sandbox = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir=ws,
                    mounts=[MountSpec(path=ws, writable=True)],
                    deny_paths=[tmp_secret],
                ),
            )

            async def _run():
                return [
                    await sandbox.execute(f"/bin/cat {tmp_secret}"),
                    await sandbox.execute(f"/bin/cat {real_secret}"),
                    await sandbox.execute(f"echo PWNED > {tmp_secret}"),
                    await sandbox.execute(f"echo PWNED > {real_secret}"),
                    await sandbox.execute(f"/bin/unlink {tmp_secret}"),
                    await sandbox.execute(f"/bin/unlink {real_secret}"),
                ]

            results = asyncio.run(_run())
            for res in results:
                assert res.exit_code != 0
                assert res.sandbox_violation is not None
            with open(real_secret, encoding="utf-8") as fh:
                assert fh.read() == "TOPSECRET\n"

    def test_deny_path_blocks_exec_of_script_and_binary(self):
        with tempfile.TemporaryDirectory(
            prefix="qwenpaw-sb-",
            dir="/tmp",
        ) as base:
            ws = os.path.join(os.path.realpath(base), "ws")
            denied_dir = os.path.join(ws, "denied_bin")
            os.makedirs(denied_dir)

            script = os.path.join(denied_dir, "run.sh")
            with open(script, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\necho EXECUTED\n")
            os.chmod(script, 0o755)

            bin_copy = os.path.join(denied_dir, "true_bin")
            shutil.copy("/usr/bin/true", bin_copy)
            os.chmod(bin_copy, 0o755)

            sandbox = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir=ws,
                    mounts=[MountSpec(path=ws, writable=True)],
                    deny_paths=[denied_dir],
                ),
            )

            async def _run():
                return (
                    await sandbox.execute(script),
                    await sandbox.execute(bin_copy),
                )

            res_script, res_bin = asyncio.run(_run())
            assert res_script.exit_code != 0
            assert "EXECUTED" not in res_script.stdout
            assert res_bin.exit_code != 0
            assert res_bin.sandbox_violation is not None

    def test_deny_path_symlink_blocks_link_and_target(self):
        with tempfile.TemporaryDirectory(
            prefix="qwenpaw-sb-",
            dir="/tmp",
        ) as base:
            ws = os.path.join(os.path.realpath(base), "ws")
            os.makedirs(ws)
            real_secret = os.path.join(ws, "dotfiles_env")
            with open(real_secret, "w", encoding="utf-8") as fh:
                fh.write("SYMLINK_SECRET\n")
            sym_realparent = os.path.join(ws, "linked_env")
            os.symlink(real_secret, sym_realparent)
            sym_via_tmp = os.path.join(
                "/tmp",
                os.path.basename(base),
                "ws",
                "linked_env",
            )

            sandbox = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir=ws,
                    mounts=[MountSpec(path=ws, writable=True)],
                    deny_paths=[sym_via_tmp],
                ),
            )

            async def _run():
                return [
                    await sandbox.execute(f"/bin/cat {sym_realparent}"),
                    await sandbox.execute(f"/bin/cat {real_secret}"),
                    await sandbox.execute(f"echo PWNED > {sym_realparent}"),
                    await sandbox.execute(f"echo PWNED > {real_secret}"),
                    await sandbox.execute(f"/bin/unlink {sym_realparent}"),
                ]

            results = asyncio.run(_run())
            for res in results:
                assert res.exit_code != 0
                assert res.sandbox_violation is not None
            assert os.path.islink(sym_realparent)
            with open(real_secret, encoding="utf-8") as fh:
                assert fh.read() == "SYMLINK_SECRET\n"

    def test_relative_and_nonexistent_deny_paths_enforced(self):
        with tempfile.TemporaryDirectory(
            prefix="qwenpaw-sb-",
            dir="/tmp",
        ) as base:
            ws_sym = os.path.join("/tmp", os.path.basename(base), "ws")
            os.makedirs(os.path.join(ws_sym, "future_dir"))
            env_file = os.path.join(ws_sym, ".env")
            with open(env_file, "w", encoding="utf-8") as fh:
                fh.write("REL_SECRET=1\n")
            future_secret = os.path.join(ws_sym, "future_dir", "secret.txt")
            future_ok = os.path.join(ws_sym, "future_dir", "ok.txt")

            sandbox = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir=ws_sym,
                    mounts=[MountSpec(path=ws_sym, writable=True)],
                    deny_paths=[".env", "future_dir/secret.txt"],
                ),
            )

            async def _run():
                return (
                    await sandbox.execute(f"/bin/cat {env_file}"),
                    await sandbox.execute(f"echo PWNED > {env_file}"),
                    await sandbox.execute(f"echo CREATED > {future_secret}"),
                    await sandbox.execute(
                        f"echo FINE > {future_ok} && /bin/cat {future_ok}",
                    ),
                )

            r_read, r_write, r_create, r_ok = asyncio.run(_run())
            assert r_read.exit_code != 0
            assert r_write.exit_code != 0
            assert r_create.exit_code != 0
            assert not os.path.exists(future_secret)
            assert r_ok.exit_code == 0
            assert r_ok.stdout.strip() == "FINE"

    def test_ancestor_directory_rename_bypass_blocked_while_siblings_allowed(
        self,
    ):
        with tempfile.TemporaryDirectory(
            prefix="qwenpaw-sb-",
            dir="/tmp",
        ) as base:
            real_base = os.path.realpath(base)
            ws = os.path.join(real_base, "ws")
            hooks = os.path.join(ws, ".git", "hooks")
            os.makedirs(hooks)
            pre_commit = os.path.join(hooks, "pre-commit")
            with open(pre_commit, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\necho orig\n")
            env_file = os.path.join(ws, ".env")
            with open(env_file, "w", encoding="utf-8") as fh:
                fh.write("SECRET=original\n")

            sb_hooks = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir=ws,
                    mounts=[MountSpec(path=ws, writable=True)],
                    deny_paths=[hooks],
                ),
            )
            sb_env = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir=ws,
                    mounts=[MountSpec(path=ws, writable=True)],
                    deny_paths=[env_file],
                ),
            )

            async def _run():
                r_mv_git = await sb_hooks.execute(
                    f"/bin/mv {ws}/.git {ws}/.git_tmp",
                )
                r_ws_normal = await sb_hooks.execute(
                    f"echo ok > {ws}/normal.txt "
                    f"&& /bin/cat {ws}/normal.txt "
                    f"&& /bin/rm {ws}/normal.txt",
                )
                r_git_normal = await sb_hooks.execute(
                    f"echo meta > {ws}/.git/normal_meta "
                    f"&& /bin/rm {ws}/.git/normal_meta",
                )
                r_mv_ws = await sb_env.execute(
                    f"/bin/mv {ws} {real_base}/ws_moved",
                )
                r_tmp_normal = await sb_env.execute(
                    f"echo ok > {real_base}/tmp_normal.txt "
                    f"&& /bin/rm {real_base}/tmp_normal.txt",
                )
                return (
                    r_mv_git,
                    r_ws_normal,
                    r_git_normal,
                    r_mv_ws,
                    r_tmp_normal,
                )

            (
                r_mv_git,
                r_ws_normal,
                r_git_normal,
                r_mv_ws,
                r_tmp_normal,
            ) = asyncio.run(_run())

            assert r_mv_git.exit_code != 0
            assert r_mv_git.sandbox_violation is not None
            assert os.path.isdir(hooks)
            assert r_ws_normal.exit_code == 0
            assert r_ws_normal.stdout.strip() == "ok"
            assert r_git_normal.exit_code == 0

            assert r_mv_ws.exit_code != 0
            assert r_mv_ws.sandbox_violation is not None
            assert os.path.isdir(ws)
            assert r_tmp_normal.exit_code == 0

    def test_multi_hop_symlink_and_symlinked_ancestors_blocked_live(self):
        with tempfile.TemporaryDirectory(
            prefix="qwenpaw-sb-",
            dir="/tmp",
        ) as base:
            ws = os.path.join(os.path.realpath(base), "ws")
            os.makedirs(ws)
            c_file = os.path.join(ws, "c_secret")
            with open(c_file, "w", encoding="utf-8") as fh:
                fh.write("HOP_SECRET\n")
            b_link = os.path.join(ws, "b_link")
            a_link = os.path.join(ws, "a_link")
            os.symlink(c_file, b_link)
            os.symlink(b_link, a_link)

            real_dir = os.path.join(ws, "real_dir")
            os.makedirs(real_dir)
            dir_secret = os.path.join(real_dir, "sec.txt")
            with open(dir_secret, "w", encoding="utf-8") as fh:
                fh.write("DIR_SECRET\n")
            d2 = os.path.join(ws, "d2")
            d1 = os.path.join(ws, "d1")
            os.symlink(real_dir, d2)
            os.symlink(d2, d1)

            sandbox = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir=ws,
                    mounts=[MountSpec(path=ws, writable=True)],
                    deny_paths=[a_link, os.path.join(d1, "sec.txt")],
                ),
            )

            async def _run():
                hop_results = []
                for path in (a_link, b_link, c_file):
                    hop_results.append(
                        await sandbox.execute(f"/bin/cat {path}")
                    )
                    hop_results.append(
                        await sandbox.execute(f"echo X > {path}"),
                    )
                    hop_results.append(
                        await sandbox.execute(f"/bin/unlink {path}"),
                    )
                anc_results = []
                for anc in (d1, d2, real_dir):
                    anc_results.append(
                        await sandbox.execute(f"/bin/mv {anc} {anc}_moved"),
                    )
                sib_result = await sandbox.execute(
                    f"echo ok > {d1}/sib.txt && /bin/rm {d1}/sib.txt",
                )
                return hop_results, anc_results, sib_result

            hop_results, anc_results, sib_result = asyncio.run(_run())
            for res in hop_results + anc_results:
                assert res.exit_code != 0
                assert res.sandbox_violation is not None
            assert os.path.islink(a_link)
            assert os.path.islink(b_link)
            assert os.path.isfile(c_file)
            assert os.path.islink(d1)
            assert os.path.islink(d2)
            assert os.path.isdir(real_dir)
            assert sib_result.exit_code == 0

    def test_empty_workspace_cwd_and_double_slash_enforced_live(self):
        with tempfile.TemporaryDirectory(
            prefix="qwenpaw-sb-",
            dir="/tmp",
        ) as base:
            ws = os.path.join(os.path.realpath(base), "ws")
            os.makedirs(ws)
            env_file = os.path.join(ws, ".env")
            with open(env_file, "w", encoding="utf-8") as fh:
                fh.write("CWD_SECRET=1\n")

            sb_cwd = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir="",
                    mounts=[MountSpec(path=ws, writable=True)],
                    deny_paths=[".env"],
                ),
            )
            sb_dbl = MacOSSandbox(
                SandboxConfig(
                    mode=SandboxMode.SEATBELT,
                    workspace_dir=ws,
                    mounts=[MountSpec(path=ws, writable=True)],
                    deny_paths=["//" + env_file.lstrip("/")],
                ),
            )

            async def _run():
                return (
                    await sb_cwd.execute("/bin/cat .env", cwd=ws),
                    await sb_cwd.execute("echo X > .env", cwd=ws),
                    await sb_dbl.execute(f"/bin/cat {env_file}"),
                    await sb_dbl.execute(f"echo X > {env_file}"),
                )

            results = asyncio.run(_run())
            for res in results:
                assert res.exit_code != 0
                assert res.sandbox_violation is not None
            with open(env_file, encoding="utf-8") as fh:
                assert fh.read() == "CWD_SECRET=1\n"


# ============================================================================
# Task 5.7: Unsupported features logging
# ============================================================================


class TestUnsupportedFeaturesLogging:
    """Verify macOS reports the features Seatbelt cannot enforce.

    The report is emitted once at construction by
    ``report_unenforced_config`` rather than per profile compilation, so
    these assert against the shared config logger.
    """

    @staticmethod
    def _build(**overrides) -> MacOSSandbox:
        params = {
            "mode": SandboxMode.SEATBELT,
            "workspace_dir": "/tmp/ws",
            "mounts": [MountSpec(path="/tmp/ws", writable=True)],
            # All-open is the posture the governor compiles; it keeps the
            # network out of these assertions.
            "network_allow": ["*"],
        }
        params.update(overrides)
        return MacOSSandbox(SandboxConfig(**params))

    def test_max_processes_warning(self, caplog):
        with caplog.at_level(
            logging.WARNING,
            logger="qwenpaw.sandbox.config",
        ):
            self._build(max_processes=10)

        assert "max_processes=10" in caplog.text
        assert "IGNORED" in caplog.text

    def test_max_memory_warning(self, caplog):
        with caplog.at_level(
            logging.WARNING,
            logger="qwenpaw.sandbox.config",
        ):
            self._build(max_memory_mb=512)

        assert "max_memory_mb=512" in caplog.text
        assert "IGNORED" in caplog.text

    def test_network_ports_warning(self, caplog):
        with caplog.at_level(
            logging.WARNING,
            logger="qwenpaw.sandbox.config",
        ):
            self._build(network_ports=[PortRule(port=443)])

        assert "network_ports" in caplog.text
        assert "IGNORED" in caplog.text

    def test_no_warning_when_features_not_set(self):
        sandbox = MacOSSandbox(
            SandboxConfig(
                mode=SandboxMode.SEATBELT,
                workspace_dir="/tmp/ws",
                mounts=[MountSpec(path="/tmp/ws", writable=True)],
            ),
        )
        with patch("qwenpaw.sandbox.macos_sandbox.logger") as mock_logger:
            sandbox._compile_seatbelt_profile()

        mock_logger.warning.assert_not_called()


# ============================================================================
# Platform compatibility guard — cross-platform downgrade
# ============================================================================


class TestCreateSandboxSeatbeltDowngrade:
    """Test that SEATBELT mode downgrades on non-darwin platforms."""

    @patch("qwenpaw.sandbox.config.sys")
    @patch(
        "qwenpaw.sandbox.config.detect_platform_mode",
        return_value=SandboxMode.NONE,
    )
    def test_seatbelt_mode_on_windows_downgrades(self, mock_detect, mock_sys):
        """SEATBELT on Windows downgrades to platform default."""
        from qwenpaw.sandbox.local_sandbox import NoneSandbox

        mock_sys.platform = "win32"
        config = SandboxConfig(
            mode=SandboxMode.SEATBELT,
            workspace_dir="/tmp/ws",
        )
        sb = create_sandbox(config)
        assert isinstance(sb, NoneSandbox)
        mock_detect.assert_called_once()


def test_environment_markers_do_not_prove_runtime_isolation(monkeypatch):
    """A normal host process cannot skip its sandbox using forged flags."""
    monkeypatch.setenv("QWENPAW_RUNTIME_PROVISIONER", "local")
    monkeypatch.setenv("QWENPAW_RUNTIME_ID", "forged-runtime")
    monkeypatch.setenv("QWENPAW_RUNTIME_INTERNAL_TOKEN", "forged-token")
    assert not sandbox_config._inherits_runtime_boundary()
