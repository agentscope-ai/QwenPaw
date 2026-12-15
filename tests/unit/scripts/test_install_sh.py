# -*- coding: utf-8 -*-
"""PyPI mirror selection in scripts/install.sh must not hang silently."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALL_SH = REPO_ROOT / "scripts" / "install.sh"
OFFICIAL_PYPI = "https://pypi.org/simple/"
ALIYUN_PYPI = "https://mirrors.aliyun.com/pypi/simple/"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="requires a POSIX-compatible Bash runtime",
)


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _extract_bash_function(source: str, name: str) -> str:
    """Return one bash function, skipping ${...} while matching braces."""
    marker = f"{name}()"
    start = source.index(marker)
    opening = source.index("{", start)
    depth = 0
    index = opening
    while index < len(source):
        if source.startswith("${", index):
            index = source.index("}", index + 2) + 1
            continue
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start : index + 1]
        index += 1
    raise AssertionError(f"unclosed bash function: {name}")


def _curl_stub() -> str:
    return """#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CURL_LOG"
exit "$CURL_EXIT"
"""


def _run_chooser(
    tmp_path: Path,
    *,
    curl_exit: int,
    trace: bool = False,
) -> subprocess.CompletedProcess[str]:
    source = INSTALL_SH.read_text(encoding="utf-8")
    lines = [
        "BOLD='' GREEN='' YELLOW='' RED='' RESET=''",
        "set -euo pipefail",
        _extract_bash_function(source, "info"),
        _extract_bash_function(source, "warn"),
        _extract_bash_function(source, "choose_pypi_mirror"),
    ]
    if trace:
        lines.append("set -x")
    lines.append("choose_pypi_mirror")
    driver = "\n".join(lines)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(bin_dir / "curl", _curl_stub())
    env = os.environ.copy()
    env.pop("PYPI_MIRROR", None)
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "CURL_LOG": str(tmp_path / "curl.log"),
            "CURL_EXIT": str(curl_exit),
        },
    )
    return subprocess.run(
        ["bash", "-c", driver],
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )


def _curl_command(tmp_path: Path) -> str:
    return (tmp_path / "curl.log").read_text(encoding="utf-8").strip()


def _uses_head(command: str) -> bool:
    tokens = command.split()
    if "--head" in tokens or "-I" in tokens:
        return True
    return any(
        token.startswith("-") and not token.startswith("--") and "I" in token
        for token in tokens
    )


def test_curl_probe_uses_head_and_max_time(tmp_path: Path) -> None:
    result = _run_chooser(tmp_path, curl_exit=0)
    assert result.returncode == 0, result.stderr
    tokens = _curl_command(tmp_path).split()
    assert "--connect-timeout" in tokens
    assert "--max-time" in tokens
    assert tokens[tokens.index("--connect-timeout") + 1] == "3"
    assert tokens[tokens.index("--max-time") + 1] == "8"
    assert _uses_head(" ".join(tokens))
    assert OFFICIAL_PYPI in tokens


def test_connectivity_message_prints_before_probe(tmp_path: Path) -> None:
    result = _run_chooser(tmp_path, curl_exit=0, trace=True)
    assert result.returncode == 0, result.stderr
    curl_at = result.stderr.index("+ curl ")
    assert "Checking" in result.stderr[:curl_at]


def test_reachable_official_pypi_is_selected(tmp_path: Path) -> None:
    result = _run_chooser(tmp_path, curl_exit=0)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == OFFICIAL_PYPI
    assert "Using official PyPI" in result.stderr
    assert OFFICIAL_PYPI in result.stderr


def test_probe_timeout_falls_back_to_aliyun(tmp_path: Path) -> None:
    result = _run_chooser(tmp_path, curl_exit=28)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ALIYUN_PYPI
    lowered = result.stderr.lower()
    assert ALIYUN_PYPI in result.stderr
    assert "timed out" in lowered or "timeout" in lowered
    assert "falling back" in lowered or "fallback" in lowered


def test_help_does_not_contact_pypi(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(bin_dir / "curl", _curl_stub())
    log_path = tmp_path / "curl.log"
    env = os.environ.copy()
    env.pop("PYPI_MIRROR", None)
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "CURL_LOG": str(log_path),
            "CURL_EXIT": "28",
            "HOME": str(tmp_path / "home"),
        },
    )
    result = subprocess.run(
        ["bash", str(INSTALL_SH), "--help"],
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Usage:" in result.stdout
    assert not log_path.exists()


def test_probe_is_after_help_and_startup_message() -> None:
    source = INSTALL_SH.read_text(encoding="utf-8")
    call = source.index("$(choose_pypi_mirror)")
    assert source.count("$(choose_pypi_mirror)") == 1
    assert source.index("-h|--help)") < call
    assert source.index("Installing QwenPaw into") < call
