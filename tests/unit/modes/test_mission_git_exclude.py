# -*- coding: utf-8 -*-
"""Mission git exclude handles project names with pattern characters."""

import subprocess
from pathlib import Path

import pytest

from qwenpaw.modes.mission.state import (
    _escape_gitignore_path,
    ensure_mission_git_exclude,
)


@pytest.mark.parametrize(
    "raw, expected",
    [
        (Path("plain"), "plain"),
        (Path("[lang]"), r"\[lang\]"),
        (Path("#docs"), r"\#docs"),
        (Path("!notes"), r"\!notes"),
        (Path("star*name"), r"star\*name"),
        (Path("what?ever"), r"what\?ever"),
        (Path("nested/[lang]/.qwenpaw"), r"nested/\[lang\]/.qwenpaw"),
        (Path("[lang]/.qwenpaw"), r"\[lang\]/.qwenpaw"),
    ],
)
def test_escape_gitignore_path(raw, expected):
    assert _escape_gitignore_path(raw) == expected


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "project_name",
    ["[lang]", "#docs", "!notes", "plain"],
)
def test_ensure_mission_git_exclude_with_pattern_chars(tmp_path, project_name):
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, "init").returncode == 0

    project_dir = repo / project_name
    project_dir.mkdir()
    # Create the .qwenpaw directory so the exclude target exists.
    (project_dir / ".qwenpaw").mkdir()

    git_context = {
        "is_git_repo": True,
        "repo_root": str(repo.resolve()),
    }

    result = ensure_mission_git_exclude(project_dir, git_context)
    assert result is True

    # The exclude file should contain the escaped pattern.
    exclude = (repo / ".git" / "info" / "exclude").read_text()
    assert ".qwenpaw/" in exclude

    # git check-ignore must succeed for the generated task file.
    target = project_dir / ".qwenpaw" / "missions" / "task.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("task", encoding="utf-8")
    rel = str(target.relative_to(repo).as_posix())
    rc = _git(repo, "check-ignore", rel).returncode
    assert rc == 0, f"git check-ignore failed for {rel!r} in {exclude!r}"


def test_ensure_mission_git_exclude_idempotent(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")

    project_dir = repo / "plain"
    project_dir.mkdir()
    (project_dir / ".qwenpaw").mkdir()

    git_context = {
        "is_git_repo": True,
        "repo_root": str(repo.resolve()),
    }

    assert ensure_mission_git_exclude(project_dir, git_context) is True
    exclude_before = (repo / ".git" / "info" / "exclude").read_text()
    assert ensure_mission_git_exclude(project_dir, git_context) is True
    exclude_after = (repo / ".git" / "info" / "exclude").read_text()
    assert exclude_before == exclude_after
