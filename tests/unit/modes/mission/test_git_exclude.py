# -*- coding: utf-8 -*-
"""Real-git-repo regression tests for the Mission state exclusion (#9025).

``ensure_mission_git_exclude`` writes into ``.git/info/exclude``, which
shares gitignore syntax. Project names with pattern characters used to be
written raw: ``[lang]`` read as a character class, ``#docs`` as a comment
and ``!notes`` as a negation, so the generated task state stayed visible
to git even though the setup reported the exclusion as ready.
"""
# pylint: disable=protected-access
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from qwenpaw.modes.mission.state import ensure_mission_git_exclude


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(
        ["git", "init", str(repo)],
        check=True,
        capture_output=True,
    )
    return repo


def _check_ignore(repo: Path, target: str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "-v", target],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


@pytest.mark.parametrize("project_name", ["[lang]", "#docs", "!notes"])
def test_pattern_characters_match_the_project_itself(
    tmp_path,
    project_name,
):
    repo = _init_repo(tmp_path)
    project = repo / project_name
    (project / ".qwenpaw").mkdir(parents=True)
    state = project / ".qwenpaw" / "state.json"
    state.write_text("{}", encoding="utf-8")

    assert (
        ensure_mission_git_exclude(
            project,
            {"is_git_repo": True, "repo_root": str(repo)},
        )
        is True
    )

    assert _check_ignore(repo, f"{project_name}/.qwenpaw/state.json")


def test_pattern_characters_leave_unrelated_paths_visible(tmp_path):
    """The escaped literal must not swallow sibling paths the old line hit.

    With the raw pattern ``[lang]/.qwenpaw/``, git read ``[lang]`` as a
    character class over ``l``, ``a``, ``n`` and ``g`` — a single-character
    sibling directory named ``l`` silently disappeared from git status.
    """
    repo = _init_repo(tmp_path)
    project = repo / "[lang]"
    (project / ".qwenpaw").mkdir(parents=True)
    (project / ".qwenpaw" / "state.json").write_text("{}", encoding="utf-8")
    sibling = repo / "l"
    (sibling / ".qwenpaw").mkdir(parents=True)
    (sibling / ".qwenpaw" / "state.json").write_text("{}", encoding="utf-8")

    assert (
        ensure_mission_git_exclude(
            project,
            {"is_git_repo": True, "repo_root": str(repo)},
        )
        is True
    )

    assert _check_ignore(repo, "[lang]/.qwenpaw/state.json")
    assert not _check_ignore(repo, "l/.qwenpaw/state.json")


def test_plain_project_name_stays_ignored(tmp_path):
    repo = _init_repo(tmp_path)
    project = repo / "plain"
    (project / ".qwenpaw").mkdir(parents=True)
    (project / ".qwenpaw" / "state.json").write_text("{}", encoding="utf-8")

    assert (
        ensure_mission_git_exclude(
            project,
            {"is_git_repo": True, "repo_root": str(repo)},
        )
        is True
    )

    assert _check_ignore(repo, "plain/.qwenpaw/state.json")


def test_repeated_setup_writes_the_line_once(tmp_path):
    repo = _init_repo(tmp_path)
    project = repo / "[lang]"
    (project / ".qwenpaw").mkdir(parents=True)

    git_context = {"is_git_repo": True, "repo_root": str(repo)}
    assert ensure_mission_git_exclude(project, git_context) is True
    assert ensure_mission_git_exclude(project, git_context) is True

    exclude = (repo / ".git" / "info" / "exclude").read_text(
        encoding="utf-8",
    )
    assert exclude.count("\\[lang\\]") == 1
