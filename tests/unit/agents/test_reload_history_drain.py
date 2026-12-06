# -*- coding: utf-8 -*-
"""Reload drains history stores that cannot answer for a path (#8969)."""

from pathlib import Path

from qwenpaw.app.multi_agent_manager import _history_store_matches_path


class _PathBackedStore:
    def __init__(self, same: bool) -> None:
        self._same = same

    def matches_path(self, path: Path) -> bool:
        return self._same


class _PathlessStore:
    """Stands in for TranscriptHistoryStore, which is not path-backed."""


def test_pathless_store_does_not_match(tmp_path: Path) -> None:
    assert (
        _history_store_matches_path(_PathlessStore(), tmp_path / "history.db")
        is False
    )


def test_path_backed_store_delegates(tmp_path: Path) -> None:
    target = tmp_path / "history.db"
    assert _history_store_matches_path(_PathBackedStore(True), target) is True
    assert (
        _history_store_matches_path(_PathBackedStore(False), target) is False
    )
