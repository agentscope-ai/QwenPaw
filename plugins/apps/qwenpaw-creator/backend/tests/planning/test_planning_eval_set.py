# -*- coding: utf-8 -*-
"""Planning eval-set regression: story-driven split patterns.

The duration contract ("cut points decide segment count, the ceiling is a
boundary, never a quota") needs a repeatable signal beyond hand-reading
individual projects. Each case here is a recorded real plan, one per
planning shape:

    fixtures/planning_eval/cases/<case>/
        snapshot.json   model_cap_seconds, target_duration_seconds,
                        strategy (as declared by the planner), units
                        (start_seconds / duration_seconds / label)
        expected.json   unit_count, durations_seconds, note

The grader is mechanical: coverage, contiguity, the lower bound
``ceil(target / cap)``, cap legality, and the audit grammar a plan owes
whenever it splits beyond that lower bound. Missing hard-cut evidence is a
failure; a missing minimum-count statement is only a note so partially
compliant real plans stay visible without failing the corpus. To extend,
drop in a new recorded plan plus expected.json — the grader itself is
mutation-tested so a green corpus keeps meaning something.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

CASES_DIR = (
    Path(__file__).resolve().parents[1] / "fixtures/planning_eval/cases"
)

# Unit spans come from tick-rounded timelines; a sub-second slack absorbs
# that rounding without hiding a real gap.
SPAN_TOLERANCE_SECONDS = 0.6
CAP_TOLERANCE_SECONDS = 0.1
COVERAGE_TOLERANCE_SECONDS = 1.0
# Negation, refusal, and uncertainty all fail to justify a split: a
# sentence that says there is no cut (or that the cut is undecided) is
# not evidence for one.
_NEGATED_HARD_CUT = (
    "无硬切",
    "无任何硬切",
    "没有硬切",
    "不算硬切",
    "非硬切",
    "无需硬切",
    "不必硬切",
    "不需要硬切",
    "硬切点待定",
    "待定",
)
AUDIT_MINIMUM_MARKERS = ("最少段数", "向上取整")
# Plans often state the bound as a formula ("ceil(120/45)=3" or
# "向上取整 3"); the computed result must win over the operands, which a
# plain digit scan after "最少段数" would otherwise capture.
_MINIMUM_RESULT_PATTERNS = (
    re.compile(r"ceil\([^)]*\)\s*=\s*(\d+)"),
    re.compile(r"向上取整(?:后|之后)?\s*(?:为|得|是)\s*(\d+)"),
)
_MINIMUM_UNITS_PATTERNS = (
    re.compile(r"最少\s*段数[^\d]{0,8}(\d+)"),
    re.compile(r"最少\s*(\d+)\s*(?:个)?(?:生成)?单元"),
)


def _ordered_units(snapshot: dict) -> list[dict]:
    units = [dict(unit) for unit in snapshot.get("units") or []]
    units.sort(key=lambda unit: float(unit["start_seconds"]))
    return units


def _strategy_text(snapshot: dict) -> str:
    strategy = snapshot.get("strategy") or {}
    return "\n".join(
        str(strategy.get(key) or "")
        for key in ("creative_brief", "creative_direction", "constraints")
    )


def _lower_bound(target_seconds: float, cap_seconds: float) -> int:
    return math.ceil(target_seconds / cap_seconds)


def _declared_minimum_units(text: str) -> int | None:
    """The minimum unit count the plan states, if it states one.

    A computed result (``ceil(120/45)=3`` or "向上取整 3") is read before
    the plain "最少段数 N" forms; otherwise the first operand of the
    formula would be mistaken for the declared minimum. The declared
    number must equal ``ceil(target / cap)``: understating it (e.g.
    "最少2" under a 15s ceiling for 60s) would let later extra splits
    slip past the count audit without their own reasons.
    """

    for pattern in _MINIMUM_RESULT_PATTERNS:
        match = pattern.search(text)
        if match:
            return int(match.group(1))
    for pattern in _MINIMUM_UNITS_PATTERNS:
        match = pattern.search(text)
        if match:
            return int(match.group(1))
    return None


def _has_hard_cut_claim(text: str) -> bool:
    """A positive hard-cut statement; negated mentions do not count.

    Bare substring matching would let a plan split beyond the lower bound
    and still pass by saying "全片无任何硬切点"; the claim must survive
    sentence-level negation filtering.
    """

    for sentence in re.split(r"[。；;\n]", text):
        if "硬切" not in sentence:
            continue
        if any(marker in sentence for marker in _NEGATED_HARD_CUT):
            continue
        return True
    return False


def grade_planning_case(snapshot: dict, expected: dict) -> dict:
    """Grade one recorded plan; failures block, notes merely surface."""

    problems: list[str] = []
    notes: list[str] = []
    units = _ordered_units(snapshot)
    target = float(snapshot["target_duration_seconds"])
    cap = float(snapshot["model_cap_seconds"])
    durations = [float(unit["duration_seconds"]) for unit in units]

    covered = sum(durations)
    if abs(covered - target) > COVERAGE_TOLERANCE_SECONDS:
        problems.append(
            f"coverage: units sum {covered:.2f}s != target {target:.2f}s",
        )

    cursor = 0.0
    for index, unit in enumerate(units):
        start = float(unit["start_seconds"])
        if abs(start - cursor) > SPAN_TOLERANCE_SECONDS:
            problems.append(
                f"span: unit {index + 1} starts at {start:.2f}s, "
                f"expected {cursor:.2f}s (gap or overlap)",
            )
        cursor = start + float(unit["duration_seconds"])

    lower = _lower_bound(target, cap)
    if len(units) < lower:
        problems.append(
            f"count: {len(units)} units < lower bound {lower}",
        )
    audit = _strategy_text(snapshot)
    declared = _declared_minimum_units(audit)
    if declared is not None and declared != lower:
        problems.append(
            f"audit: declared minimum {declared} != "
            f"ceil({target:.0f}s / {cap:.0f}s) = {lower}",
        )
    for index, duration in enumerate(durations):
        if duration > cap + CAP_TOLERANCE_SECONDS:
            problems.append(
                f"cap: unit {index + 1} runs {duration:.2f}s "
                f"beyond ceiling {cap:.2f}s",
            )

    if len(units) > lower:
        if not _has_hard_cut_claim(audit):
            problems.append(
                "audit: split beyond lower bound without hard-cut evidence",
            )
        elif not any(marker in audit for marker in AUDIT_MINIMUM_MARKERS):
            notes.append(
                "audit: hard-cut reasons present but minimum count unstated",
            )

    expected_count = expected.get("unit_count")
    if expected_count is not None and len(units) != int(expected_count):
        problems.append(
            f"pattern: {len(units)} units != expected {expected_count}",
        )
    expected_durations = expected.get("durations_seconds")
    if expected_durations is not None:
        if len(expected_durations) != len(durations):
            problems.append(
                "pattern: duration list length mismatch "
                f"({len(durations)} vs {len(expected_durations)})",
            )
        else:
            for index, (got, want) in enumerate(
                zip(durations, expected_durations),
            ):
                if abs(got - float(want)) > SPAN_TOLERANCE_SECONDS:
                    problems.append(
                        f"pattern: unit {index + 1} runs {got:.1f}s "
                        f"!= expected {want}s",
                    )
    return {"case": snapshot.get("case"), "problems": problems, "notes": notes}


def _load_cases() -> list[tuple[str, dict, dict]]:
    cases = []
    for case_dir in sorted(CASES_DIR.iterdir()):
        snapshot_path = case_dir / "snapshot.json"
        expected_path = case_dir / "expected.json"
        if not snapshot_path.is_file() or not expected_path.is_file():
            continue
        cases.append(
            (
                case_dir.name,
                json.loads(snapshot_path.read_text(encoding="utf-8")),
                json.loads(expected_path.read_text(encoding="utf-8")),
            ),
        )
    return cases


def test_planning_corpus_records_every_shape_without_problems() -> None:
    cases = _load_cases()
    assert len(cases) >= 4, "planning eval corpus is incomplete"
    for case_name, snapshot, expected in cases:
        assert snapshot["case"] == case_name
        assert expected["case"] == case_name
    graded = [
        grade_planning_case(snapshot, expected)
        for _case_name, snapshot, expected in cases
    ]
    problems = [
        (item["case"], item["problems"]) for item in graded if item["problems"]
    ]
    assert not problems, f"recorded plans break the contract: {problems}"
    shapes = {item["case"] for item in graded}
    assert {
        "one-take-60s",
        "four-acts-60s",
        "nine-locations-120s",
        "narrative-four-act-52s",
    } <= shapes


def test_grader_flags_mechanical_uniform_split_without_evidence() -> None:
    snapshot = {
        "case": "mutation-uniform-split",
        "model_cap_seconds": 45,
        "target_duration_seconds": 60,
        "strategy": {"creative_direction": "全片60秒，均分为五个12秒单元。"},
        "units": [
            {"start_seconds": index * 12, "duration_seconds": 12}
            for index in range(5)
        ],
    }
    expected = {"unit_count": 5, "durations_seconds": [12] * 5}
    graded = grade_planning_case(snapshot, expected)
    assert any(
        "audit: split beyond lower bound" in problem
        for problem in graded["problems"]
    )


def test_grader_flags_negated_hard_cut_claims() -> None:
    snapshot = {
        "case": "mutation-negated-claim",
        "model_cap_seconds": 45,
        "target_duration_seconds": 60,
        "strategy": {
            "creative_direction": "全片无任何硬切点，拆成三段只是为了凑满上限。",
        },
        "units": [
            {"start_seconds": 0, "duration_seconds": 20},
            {"start_seconds": 20, "duration_seconds": 20},
            {"start_seconds": 40, "duration_seconds": 20},
        ],
    }
    graded = grade_planning_case(snapshot, {})
    assert any(
        "audit: split beyond lower bound" in problem
        for problem in graded["problems"]
    )


def test_grader_flags_over_cap_units_and_span_gaps() -> None:
    snapshot = {
        "case": "mutation-over-cap",
        "model_cap_seconds": 45,
        "target_duration_seconds": 60,
        "strategy": {"creative_direction": "两段，理由为换地点硬切点。"},
        "units": [
            {"start_seconds": 0, "duration_seconds": 50},
            {"start_seconds": 52, "duration_seconds": 8},
        ],
    }
    graded = grade_planning_case(snapshot, {})
    joined = "\n".join(graded["problems"])
    assert "cap: unit 1" in joined
    assert "gap or overlap" in joined


def test_grader_flags_uncertain_hard_cut_claims() -> None:
    for claim in (
        "本片无需硬切，拆成三段只是为了对齐节拍。",
        "硬切点待定，先按二十秒均分。",
    ):
        snapshot = {
            "case": "mutation-uncertain-claim",
            "model_cap_seconds": 45,
            "target_duration_seconds": 60,
            "strategy": {"creative_direction": claim},
            "units": [
                {"start_seconds": index * 20, "duration_seconds": 20}
                for index in range(3)
            ],
        }
        graded = grade_planning_case(snapshot, {})
        assert any(
            "audit: split beyond lower bound" in problem
            for problem in graded["problems"]
        ), claim


def test_grader_flags_declared_minimum_count_mismatch() -> None:
    snapshot = {
        "case": "mutation-min-count",
        "model_cap_seconds": 15,
        "target_duration_seconds": 60,
        "strategy": {
            "creative_direction": "全片最少段数2，超出部分由场景硬切产生。",
        },
        "units": [
            {"start_seconds": index * 15, "duration_seconds": 15}
            for index in range(4)
        ],
    }
    graded = grade_planning_case(snapshot, {})
    assert any(
        "audit: declared minimum 2" in problem and "= 4" in problem
        for problem in graded["problems"]
    )


def test_grader_reads_the_computed_minimum_from_a_formula() -> None:
    # "最少段数为 ceil(120/45)=3" must read the result (3), not the first
    # operand (120); the operand would fail a correct nine-location plan.
    for claim in (
        "最少段数为 ceil(120/45)=3，每个地点硬切。",
        "最少段数为向上取整为 3（120÷45），每个地点硬切。",
    ):
        snapshot = {
            "case": "mutation-formula-minimum",
            "model_cap_seconds": 45,
            "target_duration_seconds": 120,
            "strategy": {"creative_direction": claim},
            "units": [
                {"start_seconds": index * 15, "duration_seconds": 15}
                for index in range(8)
            ],
        }
        graded = grade_planning_case(snapshot, {})
        assert not any(
            "declared minimum" in problem for problem in graded["problems"]
        ), claim
