# -*- coding: utf-8 -*-
"""Unit tests for app-process signal setup."""

import os
import signal
import subprocess
import sys
import textwrap
import time
from unittest.mock import patch

import pytest

from qwenpaw.utils import windows_shutdown
from qwenpaw.utils.windows_shutdown import (
    _sigbreak_to_sigint,
    install_shutdown_handlers,
)


@pytest.mark.parametrize(
    ("runtime_id", "expected_mode"),
    [(None, "standalone"), ("managed-runtime", "hub")],
)
def test_server_setup_keeps_runtime_mode_and_channel_host_port(
    monkeypatch,
    runtime_id,
    expected_mode,
) -> None:
    from qwenpaw.app import base_path
    from qwenpaw.app.server_context import HOST_PORT_ENV
    from qwenpaw.cli import app_cmd

    monkeypatch.setenv("QWENPAW_RUNTIME_MODE", "shared")
    monkeypatch.setenv(HOST_PORT_ENV, "1111")
    monkeypatch.delenv("QWENPAW_INTERNAL_HOST_API_HOST", raising=False)
    if runtime_id is None:
        monkeypatch.delenv("QWENPAW_RUNTIME_ID", raising=False)
    else:
        monkeypatch.setenv("QWENPAW_RUNTIME_ID", runtime_id)
    addresses = []
    monkeypatch.setattr(
        app_cmd,
        "cache_last_api",
        lambda *address: addresses.append(address),
    )
    monkeypatch.setattr(app_cmd, "setup_logger", lambda *_: None)
    monkeypatch.setattr(app_cmd, "warn_unelevated_sandbox", lambda: None)
    monkeypatch.setattr(base_path, "_server_base_path", None)
    monkeypatch.setenv("QWENPAW_BASE_PATH", "/review-mount")
    base_path.initialize_server_base_path()

    app_cmd.configure_server_process("0.0.0.0", 8765, "info", ())

    assert os.environ["QWENPAW_RUNTIME_MODE"] == expected_mode
    assert os.environ[HOST_PORT_ENV] == "8765"
    assert os.environ["QWENPAW_INTERNAL_HOST_API_HOST"] == "127.0.0.1"
    assert addresses == [("127.0.0.1", 8765, "/review-mount")]


def test_install_windows_sigbreak_handler(monkeypatch) -> None:
    sigbreak = object()
    registrations: list[tuple[object, object]] = []
    monkeypatch.setattr(windows_shutdown.sys, "platform", "win32")
    monkeypatch.setattr(windows_shutdown.os, "getpid", lambda: 1234)
    monkeypatch.setattr(
        windows_shutdown,
        "_handlers_installed_pid",
        None,
    )
    monkeypatch.setattr(
        windows_shutdown.signal,
        "SIGBREAK",
        sigbreak,
        raising=False,
    )
    monkeypatch.setattr(
        windows_shutdown.signal,
        "signal",
        lambda sig, handler: registrations.append((sig, handler)),
    )
    monkeypatch.setattr(
        windows_shutdown,
        "create_shutdown_event",
        lambda: None,
    )

    install_shutdown_handlers()
    install_shutdown_handlers()

    assert registrations == [
        (sigbreak, _sigbreak_to_sigint),
    ]


def test_sigbreak_handler_routes_to_sigint(monkeypatch) -> None:
    raised: list[signal.Signals] = []
    monkeypatch.setattr(windows_shutdown.signal, "raise_signal", raised.append)

    _sigbreak_to_sigint(0, None)

    assert raised == [signal.SIGINT]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows signal behavior")
def test_named_event_runs_uvicorn_lifespan_shutdown(tmp_path) -> None:
    started = tmp_path / "started"
    stopped = tmp_path / "stopped"
    script = textwrap.dedent(
        """
        import sys
        from contextlib import asynccontextmanager
        from pathlib import Path

        import uvicorn
        from fastapi import FastAPI

        from qwenpaw.utils.windows_shutdown import install_shutdown_handlers

        started = Path(sys.argv[1])
        stopped = Path(sys.argv[2])

        @asynccontextmanager
        async def lifespan(_app):
            started.write_text("started", encoding="utf-8")
            try:
                yield
            finally:
                stopped.write_text("stopped", encoding="utf-8")

        install_shutdown_handlers()
        uvicorn.run(FastAPI(lifespan=lifespan), host="127.0.0.1", port=0)
        """,
    )
    proc = subprocess.Popen(  # pylint: disable=consider-using-with
        [sys.executable, "-c", script, str(started), str(stopped)],
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and not started.exists():
            if proc.poll() is not None:
                pytest.fail(
                    f"Uvicorn exited early with code {proc.returncode}",
                )
            time.sleep(0.1)
        assert started.exists()

        from qwenpaw.utils.windows_shutdown import signal_shutdown_event

        assert signal_shutdown_event(proc.pid)
        proc.wait(timeout=15.0)

        assert proc.returncode == 0
        assert stopped.read_text(encoding="utf-8") == "stopped"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows reload behavior")
def test_reload_child_exposes_graceful_shutdown_event(tmp_path) -> None:
    reload_dir = tmp_path / "reload"
    reload_dir.mkdir()
    started = tmp_path / "started"
    stopped = tmp_path / "stopped"
    runner = tmp_path / "runner.py"
    app_module = reload_dir / "reload_app.py"
    runner.write_text(
        textwrap.dedent(
            """
            import sys

            import uvicorn

            from qwenpaw.utils.windows_shutdown import (
                install_shutdown_handlers,
            )

            if __name__ == "__main__":
                install_shutdown_handlers()
                uvicorn.run(
                    "reload_app:app",
                    host="127.0.0.1",
                    port=0,
                    reload=True,
                    app_dir=sys.argv[1],
                    reload_dirs=[sys.argv[1]],
                )
            """,
        ),
        encoding="utf-8",
    )
    app_module.write_text(
        textwrap.dedent(
            """
            import os
            import sys
            from contextlib import asynccontextmanager
            from pathlib import Path

            from fastapi import FastAPI

            from qwenpaw.utils.windows_shutdown import install_shutdown_handlers

            started = Path(sys.argv[2])
            stopped = Path(sys.argv[3])

            install_shutdown_handlers()

            @asynccontextmanager
            async def lifespan(_app):
                started.write_text(str(os.getpid()), encoding="utf-8")
                try:
                    yield
                finally:
                    stopped.write_text("stopped", encoding="utf-8")

            app = FastAPI(lifespan=lifespan)
            """,
        ),
        encoding="utf-8",
    )
    proc = subprocess.Popen(  # pylint: disable=consider-using-with
        [
            sys.executable,
            str(runner),
            str(reload_dir),
            str(started),
            str(stopped),
        ],
        cwd=reload_dir,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and not started.exists():
            if proc.poll() is not None:
                pytest.fail(
                    "Uvicorn reloader exited early with code "
                    f"{proc.returncode}",
                )
            time.sleep(0.1)
        assert started.exists()

        from qwenpaw.utils.windows_shutdown import signal_shutdown_event

        server_pid = int(started.read_text(encoding="utf-8"))
        assert server_pid != proc.pid
        assert signal_shutdown_event(server_pid)

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and not stopped.exists():
            time.sleep(0.1)
        assert stopped.read_text(encoding="utf-8") == "stopped"

        assert signal_shutdown_event(proc.pid)
        proc.wait(timeout=15.0)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)


@pytest.mark.parametrize("mode", ["standalone", "reload", "supervisor"])
def test_app_launch_publishes_only_owned_restart_plan(monkeypatch, mode):
    from click.testing import CliRunner
    from qwenpaw.cli import app_cmd
    from qwenpaw.app import server_context
    from qwenpaw.app.api_server import ApiServer

    monkeypatch.delenv("QWENPAW_RUNTIME_PROVISIONER", raising=False)
    for key in (
        "SUPERVISOR_ENABLED",
        "SUPERVISOR_PROCESS_NAME",
        "SUPERVISOR_GROUP_NAME",
    ):
        monkeypatch.delenv(key, raising=False)
    if mode == "supervisor":
        monkeypatch.setenv("SUPERVISOR_ENABLED", "1")
    monkeypatch.setattr(server_context, "_dependency_restart", None)
    monkeypatch.setattr(
        app_cmd,
        "configure_server_process",
        lambda *a, **kw: None,
    )
    monkeypatch.setattr(app_cmd, "install_shutdown_handlers", lambda: None)
    plans = []

    def start(server=None):
        plans.append(server_context.dependency_restart())
        if server is not None:
            server.started = True

    monkeypatch.setattr(ApiServer, "run", start)
    with patch.object(app_cmd.uvicorn.Config, "bind_socket") as bind, patch(
        "uvicorn.supervisors.ChangeReload",
    ) as supervisor:
        supervisor.return_value.run.side_effect = start
        result = CliRunner().invoke(
            app_cmd.app_cmd,
            ["--reload"] if mode == "reload" else [],
        )
    assert result.exit_code == 0, result.output
    if mode == "reload":
        bind.assert_called_once_with()
        supervisor.return_value.run.assert_called_once_with()
    else:
        bind.assert_not_called()
        supervisor.assert_not_called()
    if mode == "standalone":
        assert plans[0]["command"] == [sys.executable, *sys.orig_argv[1:]]
        assert plans[0]["cwd"] == os.getcwd()
    else:
        assert plans == [None]
