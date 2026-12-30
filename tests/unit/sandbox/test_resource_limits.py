# -*- coding: utf-8 -*-
# pylint: disable=protected-access,redefined-outer-name
"""Tests for the cgroup-backed process and memory caps.

The ``real_*`` tests start sandboxed commands and are skipped on hosts that
cannot enforce the caps. The other tests fake the host probe and run
everywhere.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from qwenpaw.sandbox import SandboxConfig, SandboxMode, create_sandbox
from qwenpaw.sandbox import resource_limits
from qwenpaw.sandbox.bubblewrap_sandbox import BubblewrapSandbox
from qwenpaw.sandbox.config import (
    MountSpec,
    _probe_linux_bubblewrap,
    _probe_linux_landlock,
)
from qwenpaw.sandbox.linux_sandbox import LinuxSandbox
from qwenpaw.sandbox.process import SandboxProcess

_BOTH_CAPS = frozenset({"max_processes", "max_memory_mb"})
_ALLOCATE_200_MIB = (
    f"{sys.executable} -c 'data = bytearray(200 << 20); print(len(data))'"
)
# Starts ten children that stay alive together, then reports success.
_START_TEN_CHILDREN = (
    "for i in 1 2 3 4 5 6 7 8 9 10; do sleep 0.3 & done; wait; echo all-ran"
)


def _config(mode=SandboxMode.BUBBLEWRAP, workspace="/tmp", **overrides):
    return SandboxConfig(
        mode=mode,
        workspace_dir=str(workspace),
        mounts=[MountSpec(path=str(workspace), writable=True)],
        network_allow=["*"],
        **overrides,
    )


@pytest.fixture
def capable_host(monkeypatch):
    """Pretend the host can enforce both caps."""
    monkeypatch.setattr(
        resource_limits,
        "_probe_scope",
        lambda: (("systemd-run", "--scope"), _BOTH_CAPS),
    )
    for name in resource_limits._BUS_VARS:
        monkeypatch.setenv(name, f"host-{name}")


@pytest.fixture
def incapable_host(monkeypatch):
    """Pretend the host has no usable systemd manager."""
    monkeypatch.setattr(
        resource_limits,
        "_probe_scope",
        lambda: ((), frozenset()),
    )


# ============================================================================
# Real enforcement
# ============================================================================


@pytest.fixture(params=[SandboxMode.BUBBLEWRAP, SandboxMode.LANDLOCK])
def real_mode(request):
    """Each Linux backend this host can run with both caps enforced."""
    if sys.platform != "linux":
        pytest.skip("Linux only")
    probe = {
        SandboxMode.BUBBLEWRAP: _probe_linux_bubblewrap,
        SandboxMode.LANDLOCK: _probe_linux_landlock,
    }[request.param]
    capability = probe()
    if not capability.supported:
        pytest.skip(capability.reason)
    if resource_limits._probe_scope()[1] != _BOTH_CAPS:
        pytest.skip("Host cannot enforce cgroup caps through systemd")
    return request.param


async def _run(config, command):
    async with create_sandbox(config) as sandbox:
        return await sandbox.execute(command)


async def test_real_memory_cap_kills_the_command(real_mode, tmp_path):
    config = _config(real_mode, tmp_path, max_memory_mb=64)
    result = await _run(config, _ALLOCATE_200_MIB)
    assert result.exit_code != 0
    assert "209715200" not in result.stdout
    assert "max_memory_mb=64" in result.stderr


async def test_real_memory_cap_allows_a_small_command(real_mode, tmp_path):
    config = _config(real_mode, tmp_path, max_memory_mb=512)
    result = await _run(config, _ALLOCATE_200_MIB)
    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "209715200"


async def test_real_process_cap_stops_extra_children(real_mode, tmp_path):
    config = _config(real_mode, tmp_path, max_processes=5)
    result = await _run(config, _START_TEN_CHILDREN)
    assert "all-ran" not in result.stdout
    assert "fork" in result.stderr.lower()


async def test_real_process_cap_counts_only_the_command(real_mode, tmp_path):
    # The shell plus ten children is eleven processes. The backend's own
    # helper processes must not use up the allowance.
    config = _config(real_mode, tmp_path, max_processes=11)
    result = await _run(config, _START_TEN_CHILDREN)
    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "all-ran"


async def test_real_shell_variables_and_exit_code_survive(
    real_mode,
    tmp_path,
):
    config = _config(real_mode, tmp_path, max_processes=20)
    result = await _run(config, "x='a b'; echo \"$x\" ${x}; exit 7")
    assert result.stdout == "a b a b\n"
    assert result.exit_code == 7


async def test_real_timeout_still_stops_the_command(real_mode, tmp_path):
    config = _config(
        real_mode,
        tmp_path,
        max_processes=20,
        timeout_seconds=1,
    )
    result = await _run(config, "sleep 2; touch survived")
    assert result.timed_out
    await asyncio.sleep(1.5)
    assert not (tmp_path / "survived").exists()


async def test_real_process_session_is_capped(real_mode, tmp_path):
    """Code Mode's long-lived process gets the caps and its own env."""
    script = (
        "import os, pathlib; "
        "rel = open('/proc/self/cgroup').read().split('::')[1].strip(); "
        "d = pathlib.Path('/sys/fs/cgroup' + rel); "
        "print((d / 'pids.max').read_text().strip(), "
        "(d / 'memory.max').read_text().strip(), "
        "os.environ.get('XDG_RUNTIME_DIR'), "
        "os.environ.get('DBUS_SESSION_BUS_ADDRESS'))"
    )
    async with SandboxProcess(
        _config(real_mode, tmp_path, max_processes=20, max_memory_mb=128),
        [sys.executable, "-c", script],
        cwd=str(tmp_path),
        env={"LANG": "C"},
        limit=4096,
    ) as session:
        line = (await session.readline()).decode().split()
    helpers = 2 if real_mode is SandboxMode.BUBBLEWRAP else 0
    assert line == [str(20 + helpers), str(128 << 20), "None", "None"]


# ============================================================================
# Command construction
# ============================================================================


def test_no_cap_leaves_the_command_alone_and_skips_the_probe(monkeypatch):
    def unexpected_probe():
        raise AssertionError("probe must not run when no cap is requested")

    monkeypatch.setattr(resource_limits, "_probe_scope", unexpected_probe)
    command, env = resource_limits.apply_resource_limits(
        _config(),
        ["bwrap"],
        {"A": "1"},
    )
    assert command == ["bwrap"]
    assert env == {"A": "1"}


@pytest.mark.usefixtures("capable_host")
def test_caps_become_scope_properties():
    command, _ = resource_limits.apply_resource_limits(
        _config(max_processes=8, max_memory_mb=100),
        ["bwrap", "--", "true"],
        os.environ,
        helper_processes=2,
    )
    assert command == [
        "systemd-run",
        "--scope",
        "-p",
        "TasksMax=10",
        "-p",
        "MemoryMax=100M",
        "-p",
        "MemorySwapMax=0",
        "--",
        "bwrap",
        "--",
        "true",
    ]


@pytest.mark.usefixtures("capable_host")
def test_bus_variables_are_restored_for_the_command():
    # Code Mode drops them and env_vars can mask them. systemd-run still
    # needs the real values.
    command, env = resource_limits.apply_resource_limits(
        _config(max_processes=8),
        ["bwrap"],
        {"DBUS_SESSION_BUS_ADDRESS": ""},
    )
    assert env == {
        "XDG_RUNTIME_DIR": "host-XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS": "host-DBUS_SESSION_BUS_ADDRESS",
    }
    assert command[command.index("--") + 1 :] == [
        "/usr/bin/env",
        "-u",
        "XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS=",
        "bwrap",
    ]


@pytest.mark.parametrize("field", ["max_processes", "max_memory_mb"])
@pytest.mark.parametrize("value", [0, -1])
def test_caps_below_one_are_rejected(field, value):
    with pytest.raises(ValueError, match=field):
        _config(**{field: value})


# ============================================================================
# Reporting
# ============================================================================


@pytest.mark.parametrize("backend", [BubblewrapSandbox, LinuxSandbox])
@pytest.mark.usefixtures("capable_host")
def test_enforced_caps_are_not_reported(backend, caplog):
    with caplog.at_level(logging.WARNING, logger="qwenpaw.sandbox.config"):
        backend(_config(max_processes=8, max_memory_mb=100))
    assert "IGNORED" not in caplog.text


@pytest.mark.parametrize("backend", [BubblewrapSandbox, LinuxSandbox])
@pytest.mark.usefixtures("incapable_host")
def test_unenforceable_caps_are_reported_with_the_reason(backend, caplog):
    config = _config(max_processes=8, max_memory_mb=100)
    with caplog.at_level(logging.WARNING, logger="qwenpaw.sandbox.config"):
        backend(config)
    assert "max_processes=8; the constraint is IGNORED" in caplog.text
    assert "max_memory_mb=100; the constraint is IGNORED" in caplog.text
    assert "cgroup v2" in caplog.text
    command, _ = resource_limits.apply_resource_limits(config, ["x"], {})
    assert command == ["x"]


@pytest.mark.usefixtures("capable_host")
def test_memory_kill_note_only_follows_a_kill():
    capped = _config(max_memory_mb=64)
    explain = resource_limits.explain_memory_kill
    assert "max_memory_mb=64" in explain(capped, 137, "Killed\n")
    assert "max_memory_mb=64" in explain(capped, -9, "")
    assert explain(capped, 1, "boom") == "boom"
    assert explain(_config(max_processes=8), 137, "Killed") == "Killed"


# ============================================================================
# Host probe
# ============================================================================


@pytest.fixture
def fake_probe(monkeypatch):
    """Run the real probe against a scripted ``systemd-run``."""
    calls = []

    def run_probe(version, outcome):
        def fake_run(command, **_kwargs):
            calls.append(command)
            if "--version" in command:
                return SimpleNamespace(stdout=f"systemd {version} (x)\n")
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        monkeypatch.setattr(resource_limits.sys, "platform", "linux")
        monkeypatch.setattr(resource_limits.os.path, "exists", lambda _: True)
        monkeypatch.setattr(
            resource_limits.os,
            "geteuid",
            lambda: 1000,
            raising=False,
        )
        monkeypatch.setattr(
            resource_limits.shutil,
            "which",
            lambda _: "/usr/bin/systemd-run",
        )
        monkeypatch.setattr(resource_limits.subprocess, "run", fake_run)
        return resource_limits._probe_scope()

    resource_limits._probe_scope.cache_clear()
    yield run_probe
    resource_limits._probe_scope.cache_clear()


def _outcome(stdout, returncode=0):
    return SimpleNamespace(stdout=stdout, stderr="", returncode=returncode)


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (_outcome("64\n67108864\n"), _BOTH_CAPS),
        # The memory controller is not delegated to this manager.
        (_outcome("64\nmissing\n"), frozenset({"max_processes"})),
        (_outcome("max\nmax\n"), frozenset()),
        (_outcome("", returncode=1), frozenset()),
        (subprocess.TimeoutExpired("systemd-run", 5), frozenset()),
    ],
)
def test_probe_trusts_only_limits_the_kernel_reports(
    fake_probe,
    outcome,
    expected,
):
    assert fake_probe(257, outcome)[1] == expected


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        (245, set()),
        (252, {"--slice-inherit"}),
        (253, {"--slice-inherit", "OOMPolicy=continue"}),
        (
            254,
            {
                "--slice-inherit",
                "OOMPolicy=continue",
                "--expand-environment=no",
            },
        ),
    ],
)
def test_newer_options_are_only_passed_when_supported(
    fake_probe,
    version,
    expected,
):
    command, _ = fake_probe(version, _outcome("64\n67108864\n"))
    newer = {"--slice-inherit", "OOMPolicy=continue"}
    newer.add("--expand-environment=no")
    assert set(command) & newer == expected
