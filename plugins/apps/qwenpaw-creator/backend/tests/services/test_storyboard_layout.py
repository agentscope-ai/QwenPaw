# -*- coding: utf-8 -*-
"""Storyboard panel-count parsing, incl. malformed Chinese numerals."""

from __future__ import annotations

import itertools

import pytest

from services.storyboard_layout import declared_storyboard_panel_count

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("六个分镜格", 6),
        ("十个分镜格", 10),
        ("十一个分镜格", 11),
        ("二十三个分镜格", 23),
        ("九十九个分镜格", 99),
        ("十宫格", 10),
        ("3x3宫格", 9),
    ],
)
def test_valid_counts_unchanged(prompt, expected):
    assert declared_storyboard_panel_count(prompt) == expected


@pytest.mark.parametrize(
    "prompt",
    [
        "十十个分镜格",
        "一十十个分镜格",
        "九十十宫格",
        "十十十个分镜格",
        "一二三个分镜格",
        "二二个分镜格",
    ],
)
def test_malformed_chinese_numerals_are_undeclared_not_crash(prompt):
    # Callers treat None as "count unclear/conflicting" and ask the user
    # to clarify; a malformed numeral must not raise ValueError.
    assert declared_storyboard_panel_count(prompt) is None


def test_no_regex_admitted_numeral_crashes():
    # The count regex admits any 1-3 chars from 一二三四五六七八九十;
    # none of those combinations may raise.
    chars = "一二三四五六七八九十"
    for length in (1, 2, 3):
        for combo in itertools.product(chars, repeat=length):
            numeral = "".join(combo)
            result = declared_storyboard_panel_count(f"{numeral}个分镜格")
            assert result is None or result > 0
