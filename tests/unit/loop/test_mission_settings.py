# -*- coding: utf-8 -*-
"""Tests for user-editable Mission defaults."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from qwenpaw.config.config import MissionLoopModeConfig
from qwenpaw.modes.mission.handler import (
    parse_mission_args,
    start_mission,
)
from qwenpaw.modes.mission.prompts import build_master_prompt
from qwenpaw.modes.mission.state import read_loop_config


def test_mission_config_defaults_and_bounds() -> None:
    """Mission settings expose conservative defaults with validation."""
    config = MissionLoopModeConfig()

    assert config.max_iterations == 20
    assert config.max_retries_per_story == 3
    assert config.default_verification_instructions == ""
    assert config.default_verify_command == ""

    with pytest.raises(ValidationError):
        MissionLoopModeConfig(max_retries_per_story=11)


def test_mission_args_use_defaults_and_allow_command_override() -> None:
    """Per-mission arguments override only values explicitly provided."""
    defaults = parse_mission_args(
        "implement the feature",
        default_max_iterations=12,
        default_verify_command="npm test",
    )
    override = parse_mission_args(
        "implement the feature --max-iterations 7 --verify pytest",
        default_max_iterations=12,
        default_verify_command="npm test",
    )

    assert defaults["max_iterations"] == 12
    assert defaults["verify_commands"] == "npm test"
    assert override["max_iterations"] == 7
    assert override["verify_commands"] == "pytest"


def test_master_prompt_uses_configured_story_retry_limit() -> None:
    """Retry configuration replaces the previous hard-coded prompt value."""
    prompt = build_master_prompt(
        loop_dir="/tmp/mission",
        agent_id="agent",
        max_retries_per_story=6,
    )

    assert "Max 6 retries per story" in prompt
    assert "Max 3 retries per story" not in prompt


def test_master_prompt_includes_verification_instructions() -> None:
    """Verifier receives natural-language guidance separately from commands."""
    prompt = build_master_prompt(
        loop_dir="/tmp/mission",
        agent_id="agent",
        verification_instructions=(
            "Check Windows path handling and inspect the rendered UI."
        ),
        verify_commands="pytest -q",
    )

    assert "Check Windows path handling" in prompt
    assert "**Verify command**: pytest -q" in prompt


@pytest.mark.asyncio
async def test_start_mission_persists_editable_defaults(tmp_path) -> None:
    """New missions persist settings used by the existing workflow."""
    git_context = {
        "git_installed": False,
        "is_git_repo": False,
        "default_branch": "",
        "repo_root": "",
    }
    with patch(
        "qwenpaw.modes.mission.handler.detect_git_context",
        new=AsyncMock(return_value=git_context),
    ):
        _, loop_dir = await start_mission(
            task_text="Implement the approved feature",
            project_dir=tmp_path,
            agent_workspace_dir=tmp_path / "agent-workspace",
            agent_id="agent",
            session_id="session",
            verify_commands="pytest -q",
            verification_instructions="Check accessibility manually.",
            max_iterations=14,
            max_retries_per_story=5,
        )

    config = read_loop_config(loop_dir)
    assert config["max_iterations"] == 14
    assert config["max_retries_per_story"] == 5
    assert config["verify_commands"] == "pytest -q"
    assert config["verification_instructions"] == (
        "Check accessibility manually."
    )
    assert loop_dir.parent == tmp_path / ".qwenpaw" / "missions"
    assert config["source_project_dir"] == str(tmp_path)
    assert config["workspace_dir"] == str(tmp_path / "agent-workspace")
    assert config["mission_run_dir"] == str(tmp_path)


@pytest.mark.parametrize(
    "git_context",
    [
        {"git_installed": True, "is_git_repo": True},
        {"git_installed": True, "is_git_repo": False},
        {"git_installed": False},
    ],
)
def test_mission_worktree_instructions(git_context) -> None:
    prompt = build_master_prompt(
        loop_dir="/state",
        source_project_dir="/source",
        agent_id="agent",
        git_context=git_context,
    )
    worker = prompt.split("## Worker Instructions (include")[1].split(
        "## Verifier Instructions (include",
    )[0]
    assert "cd /source" not in prompt
    assert "fork/<id>" in worker
    assert "relative paths" in worker
    assert "check it out or create from main" not in worker
    assert "/state/prd.json" in worker
    assert "/state/progress.txt" in worker
    assert "git commit -am" not in prompt
    assert "git add -A -- <story paths>" in worker
    assert "git commit -m" in worker
    assert "one story at a time" in prompt
    assert "git init` in the loop directory" not in prompt


def test_mission_fork_checks_project_before_editing() -> None:
    prompt = build_master_prompt(
        loop_dir="/state",
        source_project_dir="/mission project",
        prd_path="/state/custom-prd.json",
        progress_path="/state/custom-progress.txt",
        agent_id="agent",
        git_context={"git_installed": True, "is_git_repo": True},
    )
    controller, worker = prompt.split("## Worker Instructions (include")
    before_edits = worker[: worker.index("Implement this")]
    probe = "git rev-parse --path-format=absolute --git-common-dir"
    dispatch = controller.index("spawn_subagent(task=worker_prompt, fork=True")
    setup = controller.index("non-forked setup worker")
    capture = controller.index("git rev-parse --verify HEAD", setup)
    assert setup < capture < dispatch
    assert "expected_base_sha" in controller[capture:dispatch]
    assert probe in before_edits
    assert "git rev-parse --verify HEAD" in before_edits
    assert "expected_base_sha" in before_edits
    assert "repository mismatch" in before_edits
    assert "/mission project" in before_edits
    assert "stop without editing" in before_edits
    assert "/state/custom-prd.json" in before_edits
    assert "/state/custom-progress.txt" in before_edits
    mismatch = controller.index("repository mismatch")
    fallback = controller[mismatch : controller.index("### 4. Monitor")]
    assert "exclude" in fallback
    assert "serially" in fallback
    assert "fork=False" in fallback
    assert "/mission project" in fallback


def test_mission_initializes_only_a_new_in_place_project_once() -> None:
    prompt = build_master_prompt(
        loop_dir="/state",
        source_project_dir="/source",
        agent_id="agent",
        git_context={"git_installed": True, "is_git_repo": False},
    )
    worker = prompt.split("## Worker Instructions (include")[1].split(
        "## Verifier Instructions (include",
    )[0]
    init_steps = [line for line in worker.splitlines() if "git init" in line]
    assert len(init_steps) == 1
    assert "in-place" in init_steps[0]


def test_mission_merges_completed_forks_before_verification() -> None:
    prompt = build_master_prompt(
        loop_dir="/state",
        source_project_dir="/source",
        agent_id="agent",
        git_context={"git_installed": True, "is_git_repo": True},
    )
    dispatch = prompt.index("spawn_subagent(task=worker_prompt, fork=True")
    monitor = prompt.index("### 4. Monitor")
    verify = prompt.index("spawn_subagent(task=verifier_prompt")
    assert "[FORK_BRANCH:" in prompt[dispatch:monitor]
    integration = prompt[prompt.index("### 5. Integrate", monitor) : verify]
    assert "fork=False" in integration
    assert "git merge --no-ff" in integration
    assert "git merge-base --is-ancestor" in integration
    assert "conflict" in integration
    assert "Do not verify" in integration
    assert "/source" in integration
