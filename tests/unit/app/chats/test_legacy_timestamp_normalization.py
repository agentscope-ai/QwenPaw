# -*- coding: utf-8 -*-
"""Regression tests for legacy naive datetime normalization (issue #9024).

Older releases could persist ``updated_at`` without a timezone offset in
``chats.json``.  Comparing those records with offset-aware datetimes raises
``TypeError: can't compare offset-naive and offset-aware datetimes``.

These tests write raw JSON with naive timestamps, load it through the real
:class:`JsonChatRepository`, and verify that session lookup, completion, and
touch operations all succeed.
"""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.channels.schema import DEFAULT_CHANNEL


def _write_legacy_chats(path: Path, chats: list[dict]) -> None:
    """Write a chats.json file with raw dict records (may have naive timestamps)."""
    data = {"version": 1, "chats": chats, "groups": []}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def repo_path(tmp_path: Path) -> Path:
    return tmp_path / "chats.json"


@pytest.fixture
def manager(repo_path: Path) -> ChatManager:
    return ChatManager(repo=JsonChatRepository(repo_path))


@pytest.mark.asyncio
async def test_naive_timestamp_normalized_on_load(
    manager: ChatManager,
    repo_path: Path,
):
    """A naive updated_at is converted to UTC-aware when loaded from chats.json."""
    naive_dt = "2026-01-15T10:00:00"  # no offset -- legacy format
    _write_legacy_chats(
        repo_path,
        [
            {
                "id": "chat-naive",
                "storage_id": "chat-naive",
                "session_id": "console:u1",
                "user_id": "u1",
                "channel": DEFAULT_CHANNEL,
                "name": "Legacy Chat",
                "updated_at": naive_dt,
                "created_at": naive_dt,
            },
        ],
    )

    chats = await manager.list_chats()
    assert len(chats) == 1
    assert chats[0].updated_at.tzinfo is not None
    assert chats[0].created_at.tzinfo is not None
    # Naive UTC value is preserved, just made aware.
    assert chats[0].updated_at == datetime(
        2026,
        1,
        15,
        10,
        0,
        0,
        tzinfo=timezone.utc,
    )


@pytest.mark.asyncio
async def test_session_lookup_mixed_naive_aware(
    manager: ChatManager,
    repo_path: Path,
):
    """get_chat_id_by_session must not raise when chats have mixed tz awareness."""
    _write_legacy_chats(
        repo_path,
        [
            {
                "id": "chat-old",
                "storage_id": "chat-old",
                "session_id": "console:u1",
                "user_id": "u1",
                "channel": DEFAULT_CHANNEL,
                "name": "Old Chat",
                "updated_at": "2026-01-15T10:00:00",  # naive
                "created_at": "2026-01-15T10:00:00",
            },
            {
                "id": "chat-new",
                "storage_id": "chat-new",
                "session_id": "console:u1",
                "user_id": "u1",
                "channel": DEFAULT_CHANNEL,
                "name": "New Chat",
                "updated_at": "2026-06-15T10:00:00+00:00",  # aware
                "created_at": "2026-06-15T10:00:00+00:00",
            },
        ],
    )

    chat_id = await manager.get_chat_id_by_session(
        "console:u1",
        DEFAULT_CHANNEL,
        user_id="u1",
    )
    assert chat_id == "chat-new"


@pytest.mark.asyncio
async def test_mark_chat_finished_with_naive_updated_at(
    manager: ChatManager,
    repo_path: Path,
):
    """mark_chat_finished must not raise TypeError when existing.updated_at is naive."""
    _write_legacy_chats(
        repo_path,
        [
            {
                "id": "chat-fin",
                "storage_id": "chat-fin",
                "session_id": "console:u1",
                "user_id": "u1",
                "channel": DEFAULT_CHANNEL,
                "name": "Legacy Chat",
                "updated_at": "2026-01-15T10:00:00",  # naive
                "created_at": "2026-01-15T10:00:00",
            },
        ],
    )

    finished_at = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    marked = await manager.mark_chat_finished("chat-fin", finished_at)

    assert marked is not None
    assert marked.last_finished_at == finished_at
    assert marked.updated_at == finished_at


@pytest.mark.asyncio
async def test_touch_chat_by_session_mixed_naive_aware(
    manager: ChatManager,
    repo_path: Path,
):
    """touch_chat_by_session must not raise when chats have mixed tz awareness."""
    _write_legacy_chats(
        repo_path,
        [
            {
                "id": "chat-old",
                "storage_id": "chat-old",
                "session_id": "console:dup",
                "user_id": "u1",
                "channel": DEFAULT_CHANNEL,
                "name": "Old",
                "updated_at": "2026-01-15T10:00:00",  # naive
                "created_at": "2026-01-15T10:00:00",
            },
            {
                "id": "chat-new",
                "storage_id": "chat-new",
                "session_id": "console:dup",
                "user_id": "u1",
                "channel": DEFAULT_CHANNEL,
                "name": "New",
                "updated_at": "2026-06-15T10:00:00+00:00",  # aware
                "created_at": "2026-06-15T10:00:00+00:00",
            },
        ],
    )

    touched = await manager.touch_chat_by_session(
        "console:dup",
        DEFAULT_CHANNEL,
    )
    assert touched is not None
    assert touched.id == "chat-new"


@pytest.mark.asyncio
async def test_naive_last_finished_at_normalized(
    manager: ChatManager,
    repo_path: Path,
):
    """A legacy naive last_finished_at is normalized on load."""
    _write_legacy_chats(
        repo_path,
        [
            {
                "id": "chat-lf",
                "storage_id": "chat-lf",
                "session_id": "console:u1",
                "user_id": "u1",
                "channel": DEFAULT_CHANNEL,
                "name": "Legacy",
                "updated_at": "2026-06-15T10:00:00+00:00",
                "created_at": "2026-06-15T10:00:00+00:00",
                "last_finished_at": "2026-06-14T08:00:00",  # naive
            },
        ],
    )

    chats = await manager.list_chats()
    assert len(chats) == 1
    lf = chats[0].last_finished_at
    assert lf is not None
    assert lf.tzinfo is not None
    assert lf == datetime(2026, 6, 14, 8, 0, 0, tzinfo=timezone.utc)
