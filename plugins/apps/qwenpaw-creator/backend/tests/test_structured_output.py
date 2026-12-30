# -*- coding: utf-8 -*-
"""Unit tests for ``utils.structured_output``."""

from __future__ import annotations

import json
import time

import pytest

from utils.structured_output import extract_json_payload

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            'Note: [see docs]\n{"a": 1, "status": "ok"}',
            {"a": 1, "status": "ok"},
        ),
        ('See [ref] for context\n{"real": 42}', {"real": 42}),
        ('Hint: [check note]\n[{"x": 1}, {"x": 2}]', [{"x": 1}, {"x": 2}]),
        ('Invalid {bad json} before {"good": 2}', {"good": 2}),
        ('Based on [1], the payload is {"a": 1}', {"a": 1}),
        (
            'Ranking: [1] [2] [3]\n{"status": "ok", "score": 0.8}',
            {"status": "ok", "score": 0.8},
        ),
        ('see ["note"] then {"a": 1}', {"a": 1}),
        ('```json\nInvalid [note] then {"ok": true}\n```', {"ok": True}),
        (
            '{"nested": {"items": [1, 2], "msg": "a]b{c"}}',
            {"nested": {"items": [1, 2], "msg": "a]b{c"}},
        ),
    ],
)
def test_extract_json_payload_skips_non_json_prose_brackets(
    raw: str,
    expected: object,
) -> None:
    assert extract_json_payload(raw) == expected


def test_extract_json_payload_raises_when_no_valid_json_present() -> None:
    with pytest.raises(json.JSONDecodeError):
        extract_json_payload("See [note] and {prose} only.")


def test_extract_json_payload_rejects_truncated_outer_json() -> None:
    # A truncated outer object must not silently yield a complete inner
    # fragment; callers rely on the error to retry or degrade.
    truncated = '{"selected": [{"id": 1, "name": "a"}], "score": 0.8'
    with pytest.raises(json.JSONDecodeError):
        extract_json_payload(truncated)


def test_extract_json_payload_survives_mismatched_bracket_prose() -> None:
    # Degenerate prose where every "[" closes with "}": the scan must stop
    # at the mismatch instead of rescanning to end-of-text per start, and
    # still find the payload that follows it.
    raw = "[1} " * 2000 + '{"ok": true}'
    assert extract_json_payload(raw) == {"ok": True}


def test_extract_json_payload_scan_stays_linear_on_degenerate_prose() -> None:
    # Regression guard: the per-start scan used to ignore mismatched closers
    # and run to end-of-text, so 40 KB of "[1} " cost ~7 s of sync CPU
    # inside async grounding handlers. The budget is deliberately loose; the
    # fixed scan needs single-digit milliseconds.
    raw = "[1} " * 10000
    started = time.monotonic()
    with pytest.raises(json.JSONDecodeError):
        extract_json_payload(raw)
    elapsed = time.monotonic() - started
    assert elapsed < 2.0, f"balanced scan took {elapsed:.2f}s on 40 KB prose"
