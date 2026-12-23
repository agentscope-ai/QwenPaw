# -*- coding: utf-8 -*-
"""Check in a fresh interpreter what application startup loads and matches."""

import os
import subprocess
import sys
import textwrap


def _run_app_script(tmp_path, script):
    env = {
        **os.environ,
        "QWENPAW_CONSOLE_STATIC_DIR": str(tmp_path / "console"),
        "QWENPAW_WORKING_DIR": str(tmp_path / "work"),
        "QWENPAW_SECRET_DIR": str(tmp_path / "secrets"),
        "QWENPAW_DEPENDENCY_STATE_DIR": str(tmp_path / "dependencies"),
        "QWENPAW_RUNNING_IN_CONTAINER": "true",
        "QWENPAW_AUTH_ENABLED": "false",
        "QWENPAW_TELEMETRY_DISABLED": "true",
    }
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_app_import_does_not_load_inactive_sdks(tmp_path):
    _run_app_script(
        tmp_path,
        """
        import sys
        from qwenpaw.app._app import app
        from qwenpaw.browser.runtime.links import link_for
        from qwenpaw.providers.model_error_policy import classify_model_error

        assert app is not None
        assert link_for("playwright") is not None
        assert classify_model_error(RuntimeError()).kind == "unknown"
        sdks = {"anthropic", "google.genai", "playwright.async_api"}
        loaded = sdks.intersection(sys.modules)
        assert not loaded, f"Unexpected SDK imports: {sorted(loaded)}"
        """,
    )


def test_startup_routes_skip_general_api_matching(tmp_path):
    console = tmp_path / "console"
    assets = console / "assets"
    assets.mkdir(parents=True)
    (assets / "entry.js").write_text("console.log('entry');")
    (console / "qwenpaw.png").write_bytes(b"logo")
    (console / "online.svg").write_text("<svg/>")

    _run_app_script(
        tmp_path,
        """
        from unittest.mock import patch

        from fastapi.testclient import TestClient
        from starlette.routing import NoMatchFound

        from qwenpaw.app._app import app

        for route in app.routes:
            try:
                route.url_path_for("auth_status")
            except NoMatchFound:
                continue
            break
        else:
            raise AssertionError("Expected the auth status route")

        client = TestClient(app)
        with patch.object(
            route,
            "matches",
            side_effect=AssertionError("Startup routes should match first"),
        ):
            response = client.get("/assets/entry.js")
            assert response.status_code == 200
            assert response.text == "console.log('entry');"

            response = client.get("/qwenpaw.png")
            assert response.status_code == 200
            assert response.content == b"logo"

            response = client.get("/online.svg")
            assert response.status_code == 200
            assert response.text == "<svg/>"

            response = client.get("/api/healthz")
            assert response.status_code == 503
            assert response.json()["status"] == "starting"
        """,
    )
