# -*- coding: utf-8 -*-
"""Tests for shell PATH normalization without duplicate Python injection."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from qwenpaw.agents.tools import shell as shell_tool
from qwenpaw.utils import shell_normalization


def test_shell_execution_path_prepends_when_missing(monkeypatch):
    fake_py = Path(f"/opt/qwenpaw/bin/python")
    monkeypatch.setattr(shell_normalization.sys, f"executable", str(fake_py))
    inherited = f"/usr/local/bin{os.pathsep}/usr/bin"

    result = shell_normalization.shell_execution_path(inherited)

    assert result == f"{fake_py.parent}{os.pathsep}{inherited}"


def test_shell_execution_path_returns_python_bin_when_empty(monkeypatch):
    fake_py = Path(f"/opt/qwenpaw/bin/python")
    monkeypatch.setattr(shell_normalization.sys, f"executable", str(fake_py))

    assert shell_normalization.shell_execution_path(None) == str(
        fake_py.parent,
    )
    assert shell_normalization.shell_execution_path(f"") == str(fake_py.parent)


def test_shell_execution_path_preserves_verbatim_when_present(
    monkeypatch,
    tmp_path,
):
    py_dir = tmp_path / f"venv" / f"bin"
    py_dir.mkdir(parents=True)
    fake_py = py_dir / f"python"
    fake_py.write_text(f"", encoding=f"utf-8")
    monkeypatch.setattr(shell_normalization.sys, f"executable", str(fake_py))

    user_dup = f"/custom/bin"
    inherited = os.pathsep.join(
        [user_dup, f"/usr/local/bin", str(py_dir), user_dup],
    )

    result = shell_normalization.shell_execution_path(inherited)

    # Exact user PATH order and user duplicates must remain untouched.
    assert result == inherited


@pytest.mark.skipif(
    sys.platform != f"win32",
    reason=f"Windows PATH case and separator semantics require ntpath",
)
def test_shell_execution_path_matches_windows_case_and_separators(
    monkeypatch,
):
    monkeypatch.setattr(shell_normalization, f"_IS_WINDOWS", True)
    monkeypatch.setattr(
        shell_normalization.sys,
        f"executable",
        f"C:\\Miniconda3\\envs\\QwenPaw\\python.exe",
    )
    inherited = (
        f"C:\\Windows\\System32{os.pathsep}"
        f"c:/miniconda3/envs/qwenpaw/{os.pathsep}C:\\Tools"
    )

    result = shell_normalization.shell_execution_path(inherited)

    assert result == inherited


def test_shell_execution_path_matches_posix_symlink(monkeypatch, tmp_path):
    monkeypatch.setattr(shell_normalization, f"_IS_WINDOWS", False)
    real_dir = tmp_path / f"real_bin"
    real_dir.mkdir()
    alias_dir = tmp_path / f"alias_bin"
    try:
        alias_dir.symlink_to(real_dir, target_is_directory=True)
    except OSError:
        # Symlink creation may require elevated privileges on Windows; verify
        # realpath resolution via monkeypatch instead.
        monkeypatch.setattr(
            shell_normalization.os.path,
            f"exists",
            lambda p: True,
        )
        monkeypatch.setattr(
            shell_normalization.os.path,
            f"realpath",
            lambda p: (str(real_dir) if str(p) == str(alias_dir) else str(p)),
        )
    monkeypatch.setattr(
        shell_normalization.sys,
        f"executable",
        str(real_dir / f"python"),
    )
    inherited = os.pathsep.join([f"/usr/local/bin", str(alias_dir)])

    result = shell_normalization.shell_execution_path(inherited)

    assert result == inherited


def test_shell_execution_path_preserves_posix_trailing_space_distinctness(
    monkeypatch,
    tmp_path,
):
    """A directory with trailing whitespace must not shadow the real bin."""
    monkeypatch.setattr(shell_normalization, f"_IS_WINDOWS", False)
    real_dir = tmp_path / f"pybin"
    real_dir.mkdir()
    exe_name = f"python.exe" if sys.platform == f"win32" else f"python"
    fake_py = real_dir / exe_name
    fake_py.write_text(f"#!/bin/sh\n", encoding=f"utf-8")
    if sys.platform != f"win32":
        fake_py.chmod(0o755)
    monkeypatch.setattr(shell_normalization.sys, f"executable", str(fake_py))

    spaced_entry = f"{real_dir} "
    if sys.platform == f"win32":
        # Win32 kernel strips trailing spaces in exists/realpath; simulate
        # POSIX filesystem semantics where the spaced directory is distinct.
        real_exists = shell_normalization.os.path.exists
        monkeypatch.setattr(
            shell_normalization.os.path,
            f"exists",
            lambda p: False if str(p) == spaced_entry else real_exists(p),
        )
    result = shell_normalization.shell_execution_path(spaced_entry)

    assert result == f"{real_dir}{os.pathsep}{spaced_entry}"
    found = shutil.which(exe_name, path=result)
    assert found is not None
    assert Path(found).resolve() == fake_py.resolve()


@pytest.mark.asyncio
async def test_execute_shell_command_offloads_slow_path_probe_from_event_loop(
    monkeypatch,
    tmp_path,
):
    """Slow filesystem checks in shell_execution_path must not stall loop."""
    monkeypatch.setattr(shell_normalization, f"_IS_WINDOWS", False)

    real_exists = shell_normalization.os.path.exists
    slow_probe_hit = False

    def slow_exists(path):
        nonlocal slow_probe_hit
        if f"slow-nfs-mount" in str(path):
            slow_probe_hit = True
            time.sleep(0.2)
            return False
        return real_exists(path)

    monkeypatch.setattr(shell_normalization.os.path, f"exists", slow_exists)
    monkeypatch.setenv(
        f"PATH",
        os.pathsep.join([f"/slow-nfs-mount", f"/usr/bin"]),
    )
    fake_exec = AsyncMock(return_value=(0, f"ok", f""))
    monkeypatch.setattr(shell_tool, f"_execute_windows_host", fake_exec)
    monkeypatch.setattr(shell_tool, f"_execute_posix_host", fake_exec)

    timer_elapsed: list[float] = []

    async def tick_timer() -> None:
        start = time.monotonic()
        await asyncio.sleep(0.01)
        timer_elapsed.append(time.monotonic() - start)

    timer_task = asyncio.create_task(tick_timer())
    await shell_tool.execute_shell_command(
        f"echo ok",
        cwd=str(tmp_path),
    )
    await timer_task

    assert slow_probe_hit is True
    assert timer_elapsed
    assert timer_elapsed[0] < 0.15
