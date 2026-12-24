# -*- coding: utf-8 -*-
"""Tests for shell PATH normalization without duplicate Python injection."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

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
