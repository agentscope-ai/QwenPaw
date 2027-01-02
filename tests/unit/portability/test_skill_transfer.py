# -*- coding: utf-8 -*-
"""File-identity checks behind read_regular_file()."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qwenpaw.portability import skill_transfer
from qwenpaw.portability.skill_transfer import read_regular_file


def _stat(**overrides: Any) -> SimpleNamespace:
    fields: dict[str, Any] = {
        "st_dev": 1,
        "st_ino": 42,
        "st_size": 128,
        "st_mtime_ns": 1_000_000,
        "st_ctime_ns": 2_000_000,
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def test_identity_ignores_ctime_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(skill_transfer, "_IS_WINDOWS", True)
    before = _stat()
    opened = _stat(st_ctime_ns=2_000_001)
    assert skill_transfer._identity(before) == skill_transfer._identity(
        opened,
    )


def test_identity_keeps_ctime_on_posix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(skill_transfer, "_IS_WINDOWS", False)
    before = _stat()
    opened = _stat(st_ctime_ns=2_000_001)
    assert skill_transfer._identity(before) != skill_transfer._identity(
        opened,
    )


@pytest.mark.parametrize(
    "field",
    ["st_dev", "st_ino", "st_size", "st_mtime_ns"],
)
def test_identity_still_detects_changes_on_windows(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    monkeypatch.setattr(skill_transfer, "_IS_WINDOWS", True)
    before = _stat()
    changed = _stat(**{field: getattr(before, field) + 1})
    assert skill_transfer._identity(before) != skill_transfer._identity(
        changed,
    )


def test_read_regular_file_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "store.json"
    target.write_bytes(b'{"version": 2}')
    assert read_regular_file(target) == b'{"version": 2}'
