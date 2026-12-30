# -*- coding: utf-8 -*-
"""Progressive recovery defers never-scanned Projects to first open."""

from __future__ import annotations

import json
from pathlib import Path

from services.project_files.recovery import ProjectCommitRecoveryCoordinator
from services.project_files.store import ProjectStore


def _seed_unscanned_project(root: Path, project_id: str) -> Path:
    """A Project with transactions but no journal index: never scanned."""

    project_root = root / project_id
    project_root.mkdir(parents=True)
    (project_root / "project.json").write_text("{}\n", encoding="utf-8")
    tx = project_root / "runtime" / "transactions" / "tx-1"
    tx.mkdir(parents=True)
    (tx / "journal.json").write_text(
        json.dumps({"state": "PREPARED"}),
        encoding="utf-8",
    )
    return project_root


def test_recover_all_defers_unscanned_projects(tmp_path: Path) -> None:
    _seed_unscanned_project(tmp_path, "project-x")
    coordinator = ProjectCommitRecoveryCoordinator(ProjectStore(tmp_path))

    report = coordinator.recover_all()

    assert report.projects == ()
    assert coordinator.unrecovered_projects() == frozenset({"project-x"})


def test_mark_recovered_clears_deferral(tmp_path: Path) -> None:
    _seed_unscanned_project(tmp_path, "project-x")
    coordinator = ProjectCommitRecoveryCoordinator(ProjectStore(tmp_path))
    coordinator.recover_all()

    coordinator.mark_recovered("project-x")

    assert coordinator.unrecovered_projects() == frozenset()
