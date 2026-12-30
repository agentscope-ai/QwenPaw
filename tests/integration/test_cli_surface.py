# -*- coding: utf-8 -*-
"""Integration tests for the QwenPaw CLI surface (coverage sprint 4).

Covers src/qwenpaw/cli/* (CLI & Diagnostics module, 4,390 uncovered
lines, integration coverage 1.9%).

Two tiers:
1. ``--help`` for every registered subcommand (exercises the lazy
   command loader + click wiring, no server needed).
2. Read-only subcommands pointed at the test server via --base-url
   (exercises the HTTP client paths).
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from qwenpaw.portability.compatibility_safety import redact_sensitive_text

_SUBCOMMANDS = [
    "acp",
    "app",
    "hub",
    "channels",
    "channel",
    "daemon",
    "chats",
    "chat",
    "clean",
    "cron",
    "env",
    "init",
    "models",
    "skills",
    "tui",
    "uninstall",
    "desktop",
    "update",
    "shutdown",
    "auth",
    "agents",
    "agent",
    "plugin",
    "task",
    "doctor",
    "auto",
]


def _run_cli(*args, timeout=60):
    return subprocess.run(
        [sys.executable, "-m", "qwenpaw", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        encoding="utf-8",
        errors="replace",
    )


@pytest.mark.integration
@pytest.mark.p1
def test_cli_root_help() -> None:
    """qwenpaw --help lists the command group."""
    proc = _run_cli("--help")
    assert proc.returncode == 0, proc.stderr
    assert "Usage" in proc.stdout


@pytest.mark.integration
@pytest.mark.p1
def test_cli_version() -> None:
    """qwenpaw --version prints the version string."""
    proc = _run_cli("--version")
    assert proc.returncode == 0, proc.stderr
    assert "QwenPaw" in proc.stdout


@pytest.mark.parametrize("sub", _SUBCOMMANDS)
@pytest.mark.integration
@pytest.mark.p1
def test_cli_subcommand_help(sub) -> None:
    """qwenpaw <sub> --help loads the lazy command and shows usage."""
    proc = _run_cli(sub, "--help")
    assert proc.returncode == 0, proc.stderr
    assert "Usage" in proc.stdout


# ------------------------------------------------------------------ #
# read-only subcommands against the live test server
# ------------------------------------------------------------------ #


@pytest.mark.integration
@pytest.mark.p1
def test_cli_agents_list(app_server) -> None:
    """qwenpaw agents list reads the agent list over HTTP."""
    proc = _run_cli(
        "agents",
        "list",
        "--base-url",
        app_server.base_url,
    )
    assert proc.returncode == 0, proc.stderr
    assert "default" in proc.stdout


@pytest.mark.integration
@pytest.mark.p1
def test_cli_cron_list(app_server) -> None:
    """qwenpaw cron list reads cron jobs over HTTP."""
    proc = _run_cli("cron", "list", "--base-url", app_server.base_url)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.integration
@pytest.mark.p1
def test_cli_channels_list() -> None:
    """qwenpaw channels list reads channel config locally."""
    proc = _run_cli("channels", "list")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.integration
@pytest.mark.p1
def test_cli_skills_list() -> None:
    """qwenpaw skills list reads the local skill pool."""
    proc = _run_cli("skills", "list")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.integration
@pytest.mark.p1
def test_cli_models_list() -> None:
    """qwenpaw models list reads provider config locally."""
    proc = _run_cli("models", "list")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.integration
@pytest.mark.p1
def test_cli_chats_list(app_server) -> None:
    """qwenpaw chats list reads sessions over HTTP."""
    proc = _run_cli("chats", "list", "--base-url", app_server.base_url)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.integration
@pytest.mark.p1
def test_fresh_cli_uses_running_mount_after_env_save(app_server, monkeypatch):
    # A standalone CLI discovers the running endpoint from disk.
    for key in (
        "QWENPAW_RUNTIME_ID",
        "QWENPAW_INTERNAL_HOST_API_HOST",
        "QWENPAW_INTERNAL_HOST_API_PORT",
        "QWENPAW_INTERNAL_HOST_API_BASE_PATH",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(app_server.working_dir))
    monkeypatch.setenv(
        "QWENPAW_SECRET_DIR",
        str(app_server.working_dir.parent / "working.secret"),
    )
    response = app_server.api_request(
        "PATCH",
        "/api/envs",
        json={"QWENPAW_BASE_PATH": "/next"},
    )
    assert response.status_code == 200, app_server.logs_tail()
    try:
        saved = {"key": "QWENPAW_BASE_PATH", "value": "/next"}
        assert saved in response.json()
        inactive = app_server.api_request("GET", "/next/api/chats")
        # With a built Console, unknown paths return the SPA document instead
        # of 404. Neither response may expose the chats API at the saved mount.
        if inactive.status_code != 404:
            assert inactive.status_code == 200
            assert inactive.headers.get("content-type", "").startswith(
                "text/html",
            )
        proc = _run_cli("chats", "list")
        assert proc.returncode == 0, proc.stderr
        assert isinstance(json.loads(proc.stdout), list)
    finally:
        cleanup = app_server.api_request(
            "DELETE",
            "/api/envs/QWENPAW_BASE_PATH",
        )
        assert cleanup.status_code == 200, app_server.logs_tail()


@pytest.mark.integration
@pytest.mark.p1
def test_cli_env_list() -> None:
    """qwenpaw env list prints environment variables (no server)."""
    proc = _run_cli("env", "list")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.integration
@pytest.mark.p1
def test_cli_doctor_runs(
    app_server,
    tmp_path,
    monkeypatch,
) -> None:
    """qwenpaw doctor performs read-only diagnostics."""
    working_dir = tmp_path / "working"
    working_dir.mkdir()
    secret_dir = tmp_path / "secret"
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    # An existing empty provider store skips first-run free model selection.
    (secret_dir / "providers").mkdir(parents=True)
    monkeypatch.setenv("QWENPAW_WORKING_DIR", str(working_dir))
    monkeypatch.setenv("QWENPAW_SECRET_DIR", str(secret_dir))
    monkeypatch.setenv("QWENPAW_BACKUP_DIR", str(backup_dir))
    monkeypatch.setenv("QWENPAW_CONFIG_FILE", "config.json")
    monkeypatch.setenv("QWENPAW_RUNNING_IN_CONTAINER", "true")
    monkeypatch.setenv("NO_PROXY", "*")
    for key in (
        "DASHSCOPE_API_KEY",
        "QWENPAW_DASHSCOPE_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "QWENPAW_HUB_MODEL_TOKEN",
        "QWENPAW_HUB_MODEL_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    try:
        proc = _run_cli(
            "--host",
            app_server.host,
            "--port",
            str(app_server.port),
            "doctor",
            "--timeout",
            "2",
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        stdout_text = (
            stdout.decode("utf-8", errors="replace")
            if isinstance(stdout, bytes)
            else stdout
        )
        stderr_text = (
            stderr.decode("utf-8", errors="replace")
            if isinstance(stderr, bytes)
            else stderr
        )
        stdout_text = redact_sensitive_text(stdout_text[-3000:])
        stderr_text = redact_sensitive_text(stderr_text[-3000:])
        pytest.fail(
            f"doctor timed out\nstdout:\n{stdout_text}\n"
            f"stderr:\n{stderr_text}",
        )

    # Diagnostics may flag the intentionally unconfigured model.
    assert proc.returncode == 1, proc.stderr
    assert "no active LLM slot" in proc.stderr
    health_url = f"{app_server.base_url}/api/healthz"
    assert f"health ({health_url}, HTTP 200)" in proc.stdout
