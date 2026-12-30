# -*- coding: utf-8 -*-
"""Scroll store maintenance lifecycle coverage."""

import asyncio

import pytest

from qwenpaw.agents.context.scroll.history import HistoryStore
from qwenpaw.agents.context.scroll.sync import MIGRATION_KEY
from qwenpaw.agents.context.types import LogEntry


@pytest.mark.asyncio
async def test_retention_runs_after_startup_and_stops_with_history(tmp_path):
    history = HistoryStore(tmp_path / "history.db")
    history.append(
        session_id="old",
        entry=LogEntry(kind="model_turn", created_at="2000-01-01"),
    )
    history.complete_migration("test", MIGRATION_KEY)
    await history.start_retention(30)
    assert history.count("old") == 1
    try:
        async with asyncio.timeout(5):
            while history.count("old"):
                await asyncio.sleep(0.05)
        assert history.migration_complete("test", MIGRATION_KEY)
    finally:
        await history.shutdown()
    assert history.closed
