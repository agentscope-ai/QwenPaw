# -*- coding: utf-8 -*-
"""Console static serving and startup route priority."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap


def _run_with_console(tmp_path, script):
    env = {
        **os.environ,
        "QWENPAW_CONSOLE_STATIC_DIR": str(tmp_path / "console"),
        "QWENPAW_WORKING_DIR": str(tmp_path / "work"),
        "QWENPAW_SECRET_DIR": str(tmp_path / "secrets"),
        "QWENPAW_AUTH_ENABLED": "false",
        "QWENPAW_TELEMETRY_DISABLED": "1",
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


def test_console_static_symlinks_stay_within_build(tmp_path):
    console = tmp_path / "console"
    console.mkdir()
    (console / "index.html").write_text("console index")
    public = console / "logo.svg"
    public.write_text("public logo")
    private = tmp_path / "auth.json"
    private.write_text("private credentials")
    (console / "public-link.svg").symlink_to(public)
    (console / "private-link.svg").symlink_to(private)
    (console / "directory").mkdir()
    (console / "loop.svg").symlink_to("loop.svg")

    _run_with_console(
        tmp_path,
        """
        from pathlib import Path
        from qwenpaw.app import _app

        endpoint = next(
            route.endpoint for route in _app.app.routes
            if getattr(route, "name", None) == "qwenpaw_console_spa_catchall"
        )
        root = Path(_app._CONSOLE_STATIC_DIR)
        for name in ("logo.svg", "public-link.svg"):
            assert Path(endpoint(name).path).resolve() == root / "logo.svg"
        assert Path(endpoint("private-link.svg").path) == root / "index.html"
        for name in ("../auth.json", "missing.svg", "directory", "loop.svg"):
            assert Path(endpoint(name).path) == root / "index.html"

        from fastapi.testclient import TestClient

        # Build-root files are routed ahead of the API; links stay contained.
        client = TestClient(_app.app)
        assert client.get("/public-link.svg").text == "public logo"
        assert client.get("/private-link.svg").text == "console index"
        assert client.get("/loop.svg").text == "console index"
        """,
    )


def test_startup_routes_skip_general_api_matching(tmp_path):
    console = tmp_path / "console"
    assets = console / "assets"
    assets.mkdir(parents=True)
    (assets / "entry.js").write_text("console.log('entry');")
    (console / "logo.svg").write_text("<svg/>")

    _run_with_console(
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

            response = client.get("/logo.svg")
            assert response.status_code == 200
            assert response.text == "<svg/>"

            response = client.get("/api/healthz")
            assert response.status_code == 503
            assert response.json()["status"] == "starting"
        """,
    )


def test_console_asset_files_answer_like_static_files(tmp_path, monkeypatch):
    from email.utils import formatdate

    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.routing import Mount
    from starlette.staticfiles import StaticFiles
    from starlette.testclient import TestClient

    from qwenpaw.app.console_assets import ConsoleAssetFiles
    from qwenpaw.app.response_compression import ResponseCompressionMiddleware

    assets = tmp_path / "assets"
    (assets / "nested").mkdir(parents=True)
    (assets / "index-abc.js").write_bytes(b"console.log(1);\n" * 8192)
    (assets / "style-abc.css").write_text("body{}")
    # Compression applies to JSON sent as one chunk, not to longer files.
    (assets / "data-abc.json").write_text('{"k": "' + "v" * 2000 + '"}')
    (assets / "large-abc.json").write_text('{"k": "' + "v" * 100000 + '"}')
    (assets / "nested/chunk.js").write_text("nested")
    (tmp_path / "secret.txt").write_text("secret")
    paths = [
        "index-abc.js",
        "style-abc.css",
        "data-abc.json",
        "large-abc.json",
        "nested/chunk.js",
        "nested",
        "missing.js",
        "..%2Fsecret.txt",
    ]
    if sys.platform != "win32":
        (assets / "link.js").symlink_to(assets / "index-abc.js")
        (assets / "outside.js").symlink_to(tmp_path / "secret.txt")
        paths += ["link.js", "outside.js"]

    def client(files_class):
        # The application compresses complete JSON and text bodies.
        return TestClient(
            Starlette(
                routes=[Mount("/assets", files_class(directory=str(assets)))],
                middleware=[Middleware(ResponseCompressionMiddleware)],
            ),
        )

    fast, plain = client(ConsoleAssetFiles), client(StaticFiles)
    entry = plain.get("/assets/index-abc.js")
    later = formatdate((assets / "index-abc.js").stat().st_mtime + 60, True)
    requests = [("GET", f"/assets/{path}", {}) for path in paths] + [
        ("HEAD", "/assets/index-abc.js", {}),
        ("POST", "/assets/index-abc.js", {}),
        (
            "GET",
            "/assets/index-abc.js",
            {"if-none-match": entry.headers["etag"]},
        ),
        ("GET", "/assets/index-abc.js", {"if-modified-since": later}),
        ("GET", "/assets/index-abc.js", {"range": "bytes=0-9"}),
    ]
    for method, url, headers in requests:
        expected = plain.request(method, url, headers=headers)
        actual = fast.request(method, url, headers=headers)
        assert actual.status_code == expected.status_code, (method, url)
        assert sorted(actual.headers.multi_items()) == sorted(
            expected.headers.multi_items(),
        ), (method, url)
        assert actual.content == expected.content, (method, url)

    lookups = []
    lookup = ConsoleAssetFiles.lookup_path

    def counted(self, path):
        lookups.append(path)
        return lookup(self, path)

    monkeypatch.setattr(ConsoleAssetFiles, "lookup_path", counted)
    assert fast.get("/assets/index-abc.js").content == entry.content
    assert fast.get("/assets/nested/chunk.js").text == "nested"
    assert lookups == [os.path.join("nested", "chunk.js")]


def test_console_asset_files_leave_windows_drive_names_to_lookup(
    tmp_path,
    monkeypatch,
):
    import asyncio
    import ntpath
    from types import SimpleNamespace

    from qwenpaw.app import console_assets

    files = console_assets.ConsoleAssetFiles(directory=str(tmp_path))
    touched = []
    monkeypatch.setattr(
        console_assets,
        "os",
        SimpleNamespace(
            path=ntpath,
            sep="\\",
            altsep="/",
            lstat=touched.append,
        ),
    )
    scope = {"type": "http", "method": "GET", "headers": []}

    # On Windows, joining "D:secret.txt" to the directory drops the directory,
    # so such names must go to StaticFiles' contained lookup instead.
    response = files._whole_file_response("D:secret.txt", scope)
    assert asyncio.run(response) is None
    assert not touched
