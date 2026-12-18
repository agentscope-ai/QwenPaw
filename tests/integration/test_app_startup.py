# -*- coding: utf-8 -*-
"""Integration smoke tests for app startup and console."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap

import pytest

from tests.integration.helpers import app_startup_wait_timeout


@pytest.mark.integration
@pytest.mark.p1
def test_standalone_port_zero_uses_listener_for_local_clients(
    isolated_home,
) -> None:
    """Check live startup state in a fresh CLI process, not just config.json."""
    script = textwrap.dedent(
        """
        import httpx
        import uvicorn
        from qwenpaw.cli.main import cli

        async def check_listener(server):
            from qwenpaw.app._app import app
            from qwenpaw.app.server_context import server_port
            from qwenpaw.config.utils import load_config

            port = server.servers[0].sockets[0].getsockname()[1]
            url = f"http://127.0.0.1:{port}"
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (await client.get(url + "/api/version")).status_code == 200
            await app.state.market_ready.wait()
            assert load_config().last_api.port == port
            assert server_port(app) == port
            assert app.state.channel_ingress.host_port == port
            assert app.state.platform_connection._local_api._endpoint()[0] == url
            print("listener verified", port)

        uvicorn.Server.main_loop = check_listener
        cli(["app", "--host", "127.0.0.1", "--port", "0"])
        """,
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        env={
            **{
                key: os.environ[key]
                for key in ("PATH", "PYTHONPATH", "SYSTEMROOT", "TEMP", "TMP")
                if key in os.environ
            },
            "HOME": str(isolated_home),
            "USERPROFILE": str(isolated_home),
            "QWENPAW_DEPENDENCY_STATE_DIR": str(isolated_home / "locks"),
            "QWENPAW_WORKING_DIR": str(isolated_home / "working"),
            "QWENPAW_SECRET_DIR": str(isolated_home / "secret"),
            "QWENPAW_BACKUP_DIR": str(isolated_home / "backups"),
            "QWENPAW_RUNNING_IN_CONTAINER": "true",
            "QWENPAW_AUTH_ENABLED": "false",
            "QWENPAW_TELEMETRY_DISABLED": "1",
            "PYTHONIOENCODING": "utf-8",
        },
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=app_startup_wait_timeout(),
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "listener verified" in result.stdout


@pytest.mark.integration
@pytest.mark.p0
def test_api_version_ok(app_server) -> None:
    """Test purpose:
    - Verify the basic version endpoint is available after startup, as the
      minimum readiness signal for integration tests.

    Test flow:
    1. Request the version endpoint.
    2. Assert status code is 200.
    3. Assert the response contains a non-empty string version.

    API endpoints:
    - GET /api/version
    """
    response = app_server.api_request("GET", "/api/version")
    assert response.status_code == 200, app_server.logs_tail()
    payload = response.json()
    assert "version" in payload
    assert isinstance(payload["version"], str)
    assert payload["version"].strip()


@pytest.mark.integration
@pytest.mark.p1
def test_console_entry_or_fallback_ok(app_server) -> None:
    """Test purpose:
    - Verify the console entry returns predictable behavior across build
      variants (either a working HTML page or an explicit fallback).

    Test flow:
    1. Request /console/.
    2. If status is 200, assert HTML content-type and HTML body markers.
    3. If status is 404, request / and assert a clear JSON fallback message.

    API endpoints:
    - GET /console/
    - GET /
    """
    response = app_server.api_request("GET", "/console/")
    if response.status_code == 200:
        content_type = response.headers.get("content-type", "").lower()
        assert "text/html" in content_type
        body = response.text
        assert body.strip()
        assert "<!doctype html>" in body.lower() or "<html" in body.lower()
        return

    # Source installs without prebuilt frontend currently return 404 at
    # /console/. In this case, "/" should still expose a clear fallback
    # message instead of crashing.
    assert response.status_code == 404, app_server.logs_tail()
    root_response = app_server.api_request("GET", "/")
    assert root_response.status_code == 200, app_server.logs_tail()
    fallback = root_response.json()
    assert "message" in fallback
    assert "web console is not available" in fallback["message"]
