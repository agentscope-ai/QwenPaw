# -*- coding: utf-8 -*-
"""Dispatch-target listing: conversation names for the cron target picker.

Regression coverage for issue #9085: the Console dropdown only received
bare session_ids, while the chat list copies the chat entry ``id`` — two
different identifiers with no way to tell conversations apart.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from qwenpaw.app.chats.models import ChatSpec, SessionSource
from qwenpaw.app.crons.api import list_dispatch_targets

_NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def _chat(**overrides) -> ChatSpec:
    values = {
        "name": "持仓股票分析",
        "session_id": "1796277304197-e9hy1bk",
        "user_id": "default",
        "channel": "console",
        "updated_at": _NOW,
    }
    values.update(overrides)
    return ChatSpec(**values)


async def _list(chats, **kwargs):
    workspace = SimpleNamespace(
        chat_manager=SimpleNamespace(
            list_chats=AsyncMock(return_value=chats),
        ),
    )
    with patch(
        "qwenpaw.app.agent_context.get_agent_for_request",
        new=AsyncMock(return_value=workspace),
    ):
        return await list_dispatch_targets(
            request=SimpleNamespace(),
            channel=kwargs.get("channel"),
            keyword=kwargs.get("keyword"),
            limit=kwargs.get("limit", 500),
        )


@pytest.mark.asyncio
async def test_dispatch_targets_include_name_and_chat_id() -> None:
    chat = _chat()
    response = await _list([chat])

    assert len(response.items) == 1
    item = response.items[0]
    assert item.session_id == "1796277304197-e9hy1bk"
    assert item.name == "持仓股票分析"
    # chat_id is the entry id copied from the chat list; it must be
    # exposed for cross-checking but never replace session_id.
    assert item.chat_id == chat.id
    assert item.chat_id != item.session_id
    assert item.updated_at == _NOW


@pytest.mark.asyncio
async def test_dispatch_targets_exclude_cron_sessions_and_sort_recent() -> (
    None
):
    older = _chat(
        name="older",
        session_id="older-session",
        updated_at=_NOW - timedelta(days=2),
    )
    newer = _chat(
        name="newer",
        session_id="newer-session",
        updated_at=_NOW - timedelta(hours=1),
    )
    cron_chat = _chat(
        name="定时任务对话",
        session_id="cron-session",
        source=SessionSource.cron,
        updated_at=_NOW,
    )

    response = await _list([older, cron_chat, newer])

    assert [item.session_id for item in response.items] == [
        "newer-session",
        "older-session",
    ]


@pytest.mark.asyncio
async def test_dispatch_targets_keyword_matches_conversation_name() -> None:
    response = await _list(
        [_chat(), _chat(name="旅行计划", session_id="travel-session")],
        keyword="股票",
    )

    assert [item.session_id for item in response.items] == [
        "1796277304197-e9hy1bk",
    ]


@pytest.mark.asyncio
async def test_dispatch_targets_mixed_naive_and_aware_timestamps() -> None:
    # Legacy chats.json entries have naive updated_at values while new
    # chats are timezone-aware; sorting the mix must not raise TypeError.
    naive_newer = _chat(
        name="  ",
        session_id="naive-session",
        updated_at=datetime(2026, 12, 21, 12, 0, 0),
    )
    aware_older = _chat(
        name="aware",
        session_id="aware-session",
        updated_at=datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone.utc),
    )

    response = await _list([aware_older, naive_newer])

    assert [item.session_id for item in response.items] == [
        "naive-session",
        "aware-session",
    ]
    # Whitespace-only names are reported as no name.
    assert response.items[0].name is None
    # Naive values are normalized to aware UTC on output so the
    # Console does not parse them as browser-local time.
    assert response.items[0].updated_at == datetime(
        2026,
        12,
        21,
        12,
        0,
        0,
        tzinfo=timezone.utc,
    )
    assert response.items[0].updated_at.tzinfo is not None


@pytest.mark.asyncio
async def test_dispatch_targets_dedupe_keeps_newest_under_limit() -> None:
    # Same (channel, user_id, session_id) triple twice, out of order,
    # plus a newer distinct target. With limit=1 the single returned
    # item must be the global newest, and dedupe must keep the newest
    # entry's name/chat_id rather than whichever came last in the list.
    stale = _chat(
        name="旧名称",
        session_id="dup-session",
        updated_at=_NOW - timedelta(days=3),
    )
    fresh = _chat(
        name="新名称",
        session_id="dup-session",
        updated_at=_NOW - timedelta(hours=2),
    )
    newest = _chat(
        name="最新对话",
        session_id="newest-session",
        updated_at=_NOW - timedelta(hours=1),
    )

    response = await _list([stale, newest, fresh], limit=1)
    assert [item.session_id for item in response.items] == [
        "newest-session",
    ]

    response = await _list([stale, fresh], limit=1)
    assert len(response.items) == 1
    assert response.items[0].name == "新名称"
    assert response.items[0].chat_id == fresh.id


@pytest.mark.asyncio
async def test_dispatch_targets_keyword_matches_chat_id() -> None:
    chat = _chat()
    response = await _list(
        [chat, _chat(name="旅行计划", session_id="travel-session")],
        keyword=chat.id[:8],
    )
    assert [item.session_id for item in response.items] == [
        "1796277304197-e9hy1bk",
    ]


@pytest.mark.asyncio
async def test_dispatch_targets_missing_updated_at_sorts_last() -> None:
    # A malformed legacy row without updated_at must not 500 the list.
    broken = ChatSpec.model_construct(
        id="broken-chat",
        name="broken",
        session_id="broken-session",
        user_id="default",
        channel="console",
        source=None,
        updated_at=None,
    )
    response = await _list([broken, _chat()])
    assert [item.session_id for item in response.items] == [
        "1796277304197-e9hy1bk",
        "broken-session",
    ]
