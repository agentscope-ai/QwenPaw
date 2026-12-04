# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Regression tests for the Docker application Python runtime."""

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]


def test_docker_uses_standalone_python_for_app_venv() -> None:
    """Keep system Python separate from the application environment."""
    dockerfile = (REPO_ROOT / "deploy/Dockerfile").read_text(
        encoding="utf-8",
    )
    stage = "python3 /tmp/stage_python_runtime.py"
    venv = "/opt/qwenpaw-python/python/bin/python3 -m venv /app/venv"
    install = "uv pip install --python /app/venv/bin/python"

    assert (
        "COPY scripts/pack-tauri/stage_python_runtime.py "
        "/tmp/stage_python_runtime.py"
    ) in dockerfile
    assert "--dest /opt/qwenpaw-python --python-version 3.11" in dockerfile
    assert dockerfile.index(stage) < dockerfile.index(venv)
    assert dockerfile.index(venv) < dockerfile.index(install)
    assert 'ENV PATH="/app/venv/bin:$PATH"' in dockerfile
    assert "RUN python3 -m venv" not in dockerfile
    assert "    python3  \\" in dockerfile
    assert "    supervisor  \\" in dockerfile


@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_staging_supports_linux_image_architectures(
    monkeypatch: pytest.MonkeyPatch,
    machine: str,
) -> None:
    """The shared desktop stager must select matching Linux install assets."""
    spec = importlib.util.spec_from_file_location(
        "stage_python_runtime",
        REPO_ROOT / "scripts/pack-tauri/stage_python_runtime.py",
    )
    assert spec is not None and spec.loader is not None
    stager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stager)
    monkeypatch.setattr(stager.platform, "system", lambda: "Linux")
    monkeypatch.setattr(stager.platform, "machine", lambda: machine)

    triple = stager._host_triple()
    assert triple == f"{machine}-unknown-linux-gnu"
    name = (
        f"cpython-3.11.15+{stager.DEFAULT_RELEASE}-{triple}"
        "-install_only.tar.gz"
    )
    asset = {
        "name": name,
        "browser_download_url": "https://example.com/python",
    }
    assert (
        stager._asset_url_from_release(
            {"assets": [asset]},
            "3.11",
            triple,
        )
        == asset["browser_download_url"]
    )


@pytest.mark.skipif(os.name == "nt", reason="Docker entrypoint needs POSIX sh")
@pytest.mark.parametrize(
    ("configured", "expected"),
    [(None, "4"), ("", "4"), ("8", "8")],
)
def test_entrypoint_exports_arena_limit_before_initialization(
    tmp_path: Path,
    configured: str | None,
    expected: str,
) -> None:
    """Initialization and its descendants inherit the default or override."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    result_file = tmp_path / "arena-limit"
    qwenpaw = bin_dir / "qwenpaw"
    qwenpaw.write_text(
        "#!/bin/sh\n"
        'printf "%s" "${MALLOC_ARENA_MAX-unset}" > "$ARENA_RESULT"\n'
        "exit 37\n",
        encoding="utf-8",
    )
    qwenpaw.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.defpath}",
        "QWENPAW_WORKING_DIR": str(tmp_path),
        "ARENA_RESULT": str(result_file),
    }
    if configured is not None:
        env["MALLOC_ARENA_MAX"] = configured

    # Stop at init so the real entrypoint cannot start host services.
    result = subprocess.run(
        ["sh", str(REPO_ROOT / "deploy/entrypoint.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 37, result.stdout + result.stderr
    assert result_file.read_text(encoding="utf-8") == expected
