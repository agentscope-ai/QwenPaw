# -*- coding: utf-8 -*-
"""Exercise the installer's index checks without contacting PyPI or running uv."""

from __future__ import annotations

import os
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

INSTALL_SH = Path(__file__).resolve().parents[3] / "scripts" / "install.sh"
OFFICIAL_PYPI = "https://pypi.org/simple/"
ALIYUN_PYPI = "https://mirrors.aliyun.com/pypi/simple/"
OFFICIAL_GET = ("GET", "/official/simple/pip/")
MIRROR_GET = ("GET", "/mirror/simple/pip/")
STOP_AT_VENV = 42

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="requires a POSIX-compatible Bash runtime",
)


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _calls(tmp_path: Path, name: str) -> list[str]:
    log = tmp_path / f"{name}.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _run_installer(
    tmp_path: Path,
    *,
    official: int = 200,
    mirror: int = 503,
    timeout_official: bool = False,
    trace: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[tuple[str, str]]]:
    real_curl = shutil.which("curl") or ""
    if not real_curl:
        pytest.skip("requires curl to exercise HTTP and .curlrc behavior")
    requests: list[tuple[str, str]] = []

    class Index(BaseHTTPRequestHandler):
        def reply(self, status: int) -> None:
            requests.append((self.command, self.path))
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self) -> None:
            self.reply(405)  # A proxy that only permits GET.

        def do_GET(self) -> None:
            statuses = {OFFICIAL_GET[1]: official, MIRROR_GET[1]: mirror}
            self.reply(statuses.get(self.path, 404))

        def log_message(self, format: str, *args: object) -> None:
            pass

    # Keep curl's method, options and config handling; redirect only its URL.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(
        bin_dir / "curl",
        r"""#!/usr/bin/env bash
set -eu
printf '%s\n' "$*" >> "$HOME/curl.log"
args=()
mapped=0
for arg in "$@"; do
    case "$arg" in
        https://pypi.org/*)
            [[ "$TIMEOUT_OFFICIAL" != 1 ]] || exit 28
            arg="$LOCAL_URL/official/${arg#https://pypi.org/}"; mapped=1 ;;
        https://mirrors.aliyun.com/pypi/*)
            arg="$LOCAL_URL/mirror/${arg#https://mirrors.aliyun.com/pypi/}"; mapped=1 ;;
        *://*) exit 99 ;;
    esac
    args+=("$arg")
done
[[ "$mapped" == 1 ]] || exit 99
exec "$REAL_CURL" "${args[@]}"
""",
    )
    _write_executable(
        bin_dir / "uv",
        r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$HOME/uv.log"
case "$1" in
    --version) echo 'uv 0.13.4' ;;
    venv) exit 42 ;;  # Stop at the boundary; never run a real installer.
    *) exit 99 ;;
esac
""",
    )
    with HTTPServer(("127.0.0.1", 0), Index) as server:
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                ["bash", *(["-x"] if trace else []), str(INSTALL_SH)],
                env={
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "HOME": str(tmp_path),
                    "QWENPAW_HOME": str(tmp_path / ".qwenpaw"),
                    "REAL_CURL": real_curl,
                    "LOCAL_URL": f"http://127.0.0.1:{server.server_port}",
                    "TIMEOUT_OFFICIAL": "1" if timeout_official else "0",
                },
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=6,
                check=False,
            )
        finally:
            server.shutdown()
            thread.join()
    return result, requests


def _assert_seed_index(tmp_path: Path, source: str) -> None:
    calls = [
        s.split() for s in _calls(tmp_path, "uv") if s.startswith("venv ")
    ]
    assert len(calls) == 1
    assert "--seed" in calls[0]
    assert calls[0][calls[0].index("--index-url") + 1] == source


def test_official_get_works_when_head_is_rejected(tmp_path: Path) -> None:
    result, requests = _run_installer(tmp_path)
    assert requests == [OFFICIAL_GET]
    assert result.returncode == STOP_AT_VENV, result.stdout
    _assert_seed_index(tmp_path, OFFICIAL_PYPI)


@pytest.mark.parametrize(
    "timeout_official",
    [False, True],
    ids=["503", "timeout"],
)
def test_unavailable_official_requires_working_mirror(
    tmp_path: Path,
    timeout_official: bool,
) -> None:
    result, requests = _run_installer(
        tmp_path,
        official=503,
        mirror=200,
        timeout_official=timeout_official,
    )
    assert requests == (
        [MIRROR_GET] if timeout_official else [OFFICIAL_GET, MIRROR_GET]
    )
    assert result.returncode == STOP_AT_VENV, result.stdout
    _assert_seed_index(tmp_path, ALIYUN_PYPI)


def test_both_unavailable_preserves_existing_environment(
    tmp_path: Path,
) -> None:
    sentinel = tmp_path / ".qwenpaw" / "venv" / "keep"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("previous environment", encoding="utf-8")
    result, requests = _run_installer(tmp_path, official=503, mirror=503)
    assert result.returncode == 1, result.stdout
    assert "No environment was changed" in result.stdout
    assert requests == [OFFICIAL_GET, MIRROR_GET]
    assert not _calls(tmp_path, "uv")
    assert sentinel.read_text(encoding="utf-8") == "previous environment"


def test_curlrc_cannot_extend_the_per_index_timeout(tmp_path: Path) -> None:
    (tmp_path / ".curlrc").write_text("retry = 1\n", encoding="utf-8")
    _, requests = _run_installer(tmp_path, official=503, mirror=503)
    assert requests == [
        OFFICIAL_GET,
        MIRROR_GET,
    ]  # No second try on either 503.
    calls = _calls(tmp_path, "curl")
    assert len(calls) == 2
    for call in calls:
        args = call.split()
        for option, value in (
            ("--max-time", "8"),
            ("--connect-timeout", "3"),
            ("--retry", "0"),
        ):
            assert args[args.index(option) + 1] == value


def test_startup_and_connectivity_message_precede_first_probe(
    tmp_path: Path,
) -> None:
    result, _ = _run_installer(tmp_path, trace=True)
    assert result.returncode == STOP_AT_VENV, result.stdout
    output = result.stdout
    assert output.index("Installing QwenPaw into") < output.index(
        "Checking official PyPI",
    )
    assert output.index("Checking official PyPI") < output.index("+ curl ")


def test_help_does_not_probe_or_run_uv(tmp_path: Path) -> None:
    for name in ("curl", "uv"):
        _write_executable(
            tmp_path / name,
            f'#!/bin/sh\necho called >> "$HOME/{name}.log"\nexit 99\n',
        )
    result = subprocess.run(
        ["bash", str(INSTALL_SH), "--help"],
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path),
        },
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Usage:" in result.stdout
    assert not _calls(tmp_path, "curl")
    assert not _calls(tmp_path, "uv")
