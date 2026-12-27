# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name
"""Unit tests for the `storage` CLI commands."""

import json
import sqlite3
from contextlib import closing

import pytest
from click.testing import CliRunner

from qwenpaw import config as config_module
from qwenpaw.cli.main import cli
from qwenpaw.config.config import AgentProfileRef, Config


def _sparse_database(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x)")
        connection.executemany(
            "INSERT INTO t (x) VALUES (?)",
            [("x" * 4000,)] * 300,
        )
        connection.execute("DELETE FROM t WHERE id > 1")
        connection.commit()
    return path


def _run(*args):
    return CliRunner().invoke(cli, ["storage", *args])


@pytest.fixture
def agents(tmp_path, monkeypatch):
    """Configure two agents and one whose workspace is gone."""
    config = Config()
    config.agents.profiles.clear()
    for name in ("alpha", "beta", "missing"):
        workspace = tmp_path / name
        if name != "missing":
            workspace.mkdir()
            _sparse_database(workspace / "history.db")
        config.agents.profiles[name] = AgentProfileRef(
            id=name,
            workspace_dir=str(workspace),
        )
    monkeypatch.setattr(config_module, "load_config", lambda: config)
    return tmp_path


def test_report_covers_every_existing_agent(agents):
    result = _run("report", "--json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert [entry["agent_id"] for entry in data] == ["alpha", "beta"]
    history = {s["name"]: s for s in data[0]["stores"]}["history"]
    size = (agents / "alpha" / "history.db").stat().st_size
    assert history["bytes"] == size
    assert history["live_bytes"] + history["reclaimable_bytes"] == size


def test_report_table_shows_sizes(agents):
    result = _run("report", "--workspace", str(agents / "alpha"))
    assert result.exit_code == 0, result.output
    row = next(
        line.split()
        for line in result.output.splitlines()
        if line.split()[0] == "history"
    )
    assert row[1:4] == ["1", "1.2", "MiB"]


def test_compact_previews_by_default_then_applies(agents):
    path = agents / "alpha" / "history.db"
    size = path.stat().st_size
    options = ("--agent-id", "alpha", "--min-reclaimable-mb", "0.5")

    preview = _run("compact", *options)
    assert preview.exit_code == 0, preview.output
    assert "eligible" in preview.output
    assert "--apply" in preview.output
    assert path.stat().st_size == size

    applied = _run("compact", *options, "--apply")
    assert applied.exit_code == 0, applied.output
    assert "compacted" in applied.output
    assert path.stat().st_size < size / 10
    assert (agents / "beta" / "history.db").stat().st_size == size


def test_compact_default_threshold_skips_small_files(agents):
    path = agents / "alpha" / "history.db"
    size = path.stat().st_size
    result = _run("compact", "--agent-id", "alpha", "--apply")
    assert result.exit_code == 0, result.output
    assert "1 database(s) below the threshold" in result.output
    assert path.stat().st_size == size


def test_compact_reports_open_database_with_failure_exit(agents):
    with closing(
        sqlite3.connect(agents / "alpha" / "history.db"),
    ) as connection:
        connection.execute("SELECT * FROM t").fetchall()
        result = _run(
            "compact",
            "--apply",
            "--json",
            "--min-reclaimable-mb",
            "0",
        )
    assert result.exit_code == 1
    statuses = {
        entry["agent_id"]: entry["databases"][0]["status"]
        for entry in json.loads(result.output)
    }
    assert statuses == {"alpha": "busy", "beta": "compacted"}


def test_invalid_targets_are_rejected(agents):
    unknown = _run("report", "--agent-id", "nobody")
    assert unknown.exit_code == 1
    assert "Unknown agent: nobody" in unknown.output
    both = _run(
        "report",
        "--agent-id",
        "alpha",
        "--workspace",
        str(agents / "alpha"),
    )
    assert both.exit_code == 2
