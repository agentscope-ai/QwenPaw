# -*- coding: utf-8 -*-
"""Ownership-boundary tests for the global chat API."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import BackgroundTasks, HTTPException

from qwenpaw.app.chats import api as chats_api
from qwenpaw.app.chats.api import get_chat, get_chat_status, list_chats
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.runtime.session_input import SessionInput
from qwenpaw.schemas import AgentRequest, Message


def _chat(chat_id: str, *, app_id: str | None = None) -> ChatSpec:
    meta = (
        {
            "pawapp": {
                "app_id": app_id,
                "agent_id": "datapaw",
            },
        }
        if app_id
        else {}
    )
    return ChatSpec(
        id=chat_id,
        session_id=f"console:{chat_id}",
        user_id="default",
        channel="console",
        meta=meta,
    )


@pytest.mark.asyncio
async def test_list_chats_can_exclude_app_owned_dialogues():
    normal = _chat("normal")
    app_owned = _chat("app-owned", app_id="datapaw")
    manager = SimpleNamespace(
        list_chats=AsyncMock(return_value=[normal, app_owned]),
    )
    tracker = SimpleNamespace(get_status=AsyncMock(return_value="idle"))

    result = await list_chats(
        user_id=None,
        channel=None,
        archived=False,
        include_app_owned=False,
        mgr=manager,
        workspace=SimpleNamespace(sessions=tracker),
    )

    assert [chat.id for chat in result] == ["normal"]
    tracker.get_status.assert_awaited_once_with("normal")


@pytest.mark.asyncio
async def test_get_chat_hides_app_owned_dialogue_when_caller_opts_out():
    manager = SimpleNamespace(
        get_chat=AsyncMock(return_value=_chat("app-owned", app_id="datapaw")),
    )

    with pytest.raises(HTTPException) as raised:
        await get_chat(
            chat_id="app-owned",
            background_tasks=BackgroundTasks(),
            include_app_owned=False,
            mgr=manager,
            session=SimpleNamespace(),
            workspace=SimpleNamespace(),
        )

    assert raised.value.status_code == 404


def test_running_console_input_without_client_id_uses_original_id():
    old = Message(
        role="user",
        metadata={"original_id": "old", "metadata": None},
    )
    new = Message(id="new", role="user")
    run = SimpleNamespace(
        used_route=True,
        request=SimpleNamespace(
            send_now_ready=asyncio.Event(),
            envelope=SessionInput.from_request(
                "chat",
                AgentRequest(channel="console", input=[new]),
            ),
        ),
    )
    messages = [old]
    chats_api._append_running_console_input(messages, run)
    chats_api._append_running_console_input(messages, run)
    assert [row.metadata["original_id"] for row in messages] == ["old", "new"]


@pytest.mark.asyncio
async def test_chat_status_returns_the_run_for_the_requested_chat():
    runs = {"chat-1": SimpleNamespace(run_id="run-1")}
    workspace = SimpleNamespace(sessions=SimpleNamespace(active_run=runs.get))

    running = await get_chat_status("chat-1", workspace)
    idle = await get_chat_status("missing", workspace)

    assert (running.status, running.run_id) == ("running", "run-1")
    assert (idle.status, idle.run_id) == ("idle", None)


@pytest.mark.asyncio
async def test_delete_chat_stops_a_live_run():
    """Deleting a running chat must not leave its run in the tracker.

    A live run whose chat is deleted would otherwise stay in ``_runs``
    for good, so ``get_global_status()['running_task_count']`` stays
    inflated while the chat list can no longer show that chat (#7991).
    """
    from qwenpaw.app.sessions import SessionRegistry

    tracker = SessionRegistry()
    release = asyncio.Event()

    async def stream(_payload):
        await release.wait()
        yield "data: done\n\n"

    assert tracker.start_if_idle(
        "chat-live",
        RunRequest(None, stream),
    )
    assert (await tracker.get_global_status())["running_task_count"] == 1

    manager = SimpleNamespace(
        get_chat=AsyncMock(return_value=_chat("chat-live")),
        list_chats=AsyncMock(return_value=[_chat("chat-live")]),
        delete_chats=AsyncMock(return_value=True),
        mark_deleting=AsyncMock(),
    )
    workspace = SimpleNamespace(
        sessions=tracker,
        transcript_store=None,
        session=None,
    )

    with patch.object(
        chats_api.CHECKPOINT_RUNTIME,
        "delete_session_checkpoints",
        new=AsyncMock(),
    ):
        result = await chats_api.delete_chat(
            chat_id="chat-live",
            mgr=manager,
            workspace=workspace,
        )

    assert result == {"deleted": True}
    assert await tracker.list_active_tasks() == []
    assert (await tracker.get_global_status())["running_task_count"] == 0
