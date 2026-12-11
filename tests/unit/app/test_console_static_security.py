# -*- coding: utf-8 -*-
"""Console static serving enforces resolved filesystem containment."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

_LOOKUP_SCRIPT = """
import json
import sys
from pathlib import Path

from qwenpaw.app import _app

endpoint = next(
    route.endpoint for route in _app.app.routes
    if getattr(route, "name", None) == "qwenpaw_console_spa_catchall"
)
print(json.dumps({name: str(Path(endpoint(name).path)) for name in json.loads(sys.argv[1])}))
"""


def _console_build(tmp_path):
    """A console build tree: an index, one public asset and one directory."""
    console = tmp_path / "console"
    console.mkdir(parents=True)
    (console / "index.html").write_text("console index")
    (console / "logo.svg").write_text("public logo")
    (console / "directory").mkdir()
    return console


def _console_lookup(tmp_path, console, names):
    """Resolve *names* through the console catch-all route.

    The route binds its build directory at import time, so each lookup runs
    in a fresh interpreter pointed at *console*.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            textwrap.dedent(_LOOKUP_SCRIPT),
            json.dumps(names),
        ],
        env={
            **os.environ,
            "QWENPAW_CONSOLE_STATIC_DIR": str(console),
            "QWENPAW_WORKING_DIR": str(tmp_path / "work"),
            "QWENPAW_SECRET_DIR": str(tmp_path / "secrets"),
            "QWENPAW_TELEMETRY_DISABLED": "1",
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return {
        name: Path(path) for name, path in json.loads(result.stdout).items()
    }


def test_console_static_paths_stay_within_build(tmp_path):
    console = _console_build(tmp_path)
    private = tmp_path / "auth.json"
    private.write_text("private credentials")
    paths = _console_lookup(
        tmp_path,
        console,
        ["logo.svg", "../auth.json", "missing.svg", "directory"],
    )
    assert paths["logo.svg"].resolve() == (console / "logo.svg").resolve()
    for name in ("../auth.json", "missing.svg", "directory"):
        assert paths[name] == console / "index.html"


def test_console_static_symlinks_stay_within_build(tmp_path):
    console = _console_build(tmp_path)
    private = tmp_path / "auth.json"
    private.write_text("private credentials")
    try:
        (console / "public-link.svg").symlink_to(console / "logo.svg")
        (console / "private-link.svg").symlink_to(private)
        (console / "loop.svg").symlink_to("loop.svg")
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise  # 1314: needs admin or Developer Mode on Windows
        pytest.skip("requires symlink creation privilege")
    paths = _console_lookup(
        tmp_path,
        console,
        ["public-link.svg", "private-link.svg", "loop.svg"],
    )
    assert (
        paths["public-link.svg"].resolve() == (console / "logo.svg").resolve()
    )
    for name in ("private-link.svg", "loop.svg"):
        assert paths[name] == console / "index.html"


def _deny_symlink(code):
    """Replace ``Path.symlink_to`` with a failure carrying that winerror."""

    def _raise(self, target, target_is_directory=False):
        error = OSError(22, "a required privilege is not held")
        error.winerror = code
        raise error

    return _raise


def _run_without_skipping(case, root):
    """Call *case*; an unexpected pytest skip is a failure, not an outcome."""

    try:
        case(root)
    except pytest.skip.Exception as exc:
        raise AssertionError(f"{case.__name__} must not skip") from exc


def test_symlink_case_skips_when_the_host_cannot_create_links(
    tmp_path,
    monkeypatch,
):
    """A host without symlink privilege skips only the symlink case."""

    monkeypatch.setattr(Path, "symlink_to", _deny_symlink(1314))
    with pytest.raises(
        pytest.skip.Exception,
        match="symlink creation privilege",
    ):
        test_console_static_symlinks_stay_within_build(tmp_path / "denied")
    _run_without_skipping(
        test_console_static_paths_stay_within_build,
        tmp_path / "plain",
    )

    monkeypatch.setattr(Path, "symlink_to", _deny_symlink(13))
    with pytest.raises(OSError):
        _run_without_skipping(
            test_console_static_symlinks_stay_within_build,
            tmp_path / "other-error",
        )
