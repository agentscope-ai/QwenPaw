# -*- coding: utf-8 -*-
"""Boundary-aware frame sampling: split-audit evidence coverage.

The render review can only certify a declared split when it sees a frame
on each side of the internal unit boundary inside its ~1.5s tolerance.
These tests pin that promise on the four recorded planning snapshots
(15 internal boundaries total) plus the budget-starvation fallback.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from services.render_review.frames import (
    _frame_timestamps,
    _uncovered_boundaries,
)

pytestmark = pytest.mark.unit

CASES_DIR = (
    Path(__file__).resolve().parents[1] / "fixtures/planning_eval/cases"
)
_SNAPSHOT_CASES = (
    "one-take-60s",
    "four-acts-60s",
    "narrative-four-act-52s",
    "nine-locations-120s",
)


def _snapshot(case: str) -> dict:
    return json.loads(
        (CASES_DIR / case / "snapshot.json").read_text(encoding="utf-8"),
    )


def _internal_boundaries(snapshot: dict) -> list[float]:
    return [
        float(unit["start_seconds"])
        for unit in snapshot["units"][1:]
        if float(unit.get("start_seconds") or 0.0) > 0.0
    ]


@pytest.mark.parametrize("case", _SNAPSHOT_CASES)
def test_every_internal_boundary_has_two_sided_frames(case: str) -> None:
    snapshot = _snapshot(case)
    boundaries = _internal_boundaries(snapshot)
    stamps = _frame_timestamps(
        float(snapshot["target_duration_seconds"]),
        24,
        boundaries,
    )
    assert stamps[0] == 0.0
    assert len(stamps) <= 24
    assert len(stamps) == len(set(stamps))
    assert _uncovered_boundaries(boundaries, stamps) == []


def test_snapshot_corpus_covers_all_fifteen_boundaries() -> None:
    covered = 0
    for case in _SNAPSHOT_CASES:
        snapshot = _snapshot(case)
        boundaries = _internal_boundaries(snapshot)
        stamps = _frame_timestamps(
            float(snapshot["target_duration_seconds"]),
            24,
            boundaries,
        )
        covered += len(boundaries) - len(
            _uncovered_boundaries(boundaries, stamps),
        )
    assert covered == 15


def test_budget_starvation_reports_uncovered_boundaries() -> None:
    boundaries = [float(5 * index) for index in range(1, 10)]
    stamps = _frame_timestamps(50.0, 8, boundaries)
    assert len(stamps) <= 8
    missing = _uncovered_boundaries(boundaries, stamps)
    # The three covered boundaries are picked across the film (5/25/45s),
    # not front-to-back, and the widest frame gap stays bounded.
    assert missing == [10.0, 15.0, 20.0, 30.0, 35.0, 40.0]
    gaps = [right - left for left, right in zip(stamps, stamps[1:])]
    assert max(gaps) <= 20.0


def test_dense_boundaries_keep_frames_spread_across_the_film() -> None:
    # 23 cuts in 120s used to spend the budget on the first cuts and leave
    # the middle/back half (>60s) with no evidence frame at all.
    boundaries = [float(value) for value in range(5, 120, 5)]
    stamps = _frame_timestamps(120.0, 24, boundaries)
    assert len(stamps) <= 24
    gaps = [right - left for left, right in zip(stamps, stamps[1:])]
    assert max(gaps) <= 15.0
    assert sum(1 for stamp in stamps if stamp > 60.0) >= 4


def test_uniform_fallback_without_boundaries_keeps_budget_and_ends() -> None:
    stamps = _frame_timestamps(120.0, 24)
    assert stamps[0] == 0.0
    assert len(stamps) <= 24
    assert stamps[-1] > 119.0
