# -*- coding: utf-8 -*-
"""Shared fixtures for ``tests/unit/app/routers/``.

Shared workspace mocks and isolated background task resources live here. Each
``test_xxx_router.py`` builds its own ``app`` fixture mounting just the
router under test — keeping that local avoids the "messages-only app"
trap a contributor would otherwise hit when adding a new router test.
"""
# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from qwenpaw.app import task_artifacts, task_runtime, task_store
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.sessions import SessionRegistry

from .console_task_support import COMPLETED_SSE


@pytest.fixture
def workspace_mock() -> Any:
    """A workspace mock with a ``channel_manager`` exposing ``send_text``."""
    workspace = MagicMock(name="Workspace")
    workspace.app_services = None
    workspace.channel_manager = MagicMock(name="ChannelManager")
    workspace.channel_manager.send_text = AsyncMock(return_value=None)
    return workspace


@pytest.fixture
def manager_mock(workspace_mock) -> Any:
    """Default MultiAgentManager mock: ``get_agent`` returns the workspace."""
    manager = MagicMock(name="MultiAgentManager")
    manager.get_agent = AsyncMock(return_value=workspace_mock)
    return manager


@pytest.fixture
def isolated_task_store(tmp_path, monkeypatch):
    """Keep task records, artifacts and cancellation handles local to a test."""
    monkeypatch.setattr(
        task_store,
        "_TASKS_PATH",
        tmp_path / "background_tasks.json",
    )
    monkeypatch.setattr(
        task_artifacts,
        "_ARTIFACTS_DIR",
        tmp_path / "task_artifacts",
    )
    monkeypatch.setattr(task_runtime, "_REGISTRY", {})


@pytest.fixture
def console_workspace(workspace_mock, tmp_path, monkeypatch):
    """Workspace with console channel + chat manager for /chat/task."""
    console_channel = ConsoleChannel(
        process=MagicMock(),
        enabled=True,
        bot_prefix="",
    )
    console_channel.resolve_session_id = MagicMock(
        return_value="console:default",
    )

    async def _stream_one(_payload):
        # Complete immediately so TestClient does not leave hung tasks.
        yield COMPLETED_SSE

    console_channel.stream_one = _stream_one
    workspace_mock.channel_manager.get_channel = AsyncMock(
        return_value=console_channel,
    )
    workspace_mock.console_channel = console_channel

    chat = MagicMock(name="ChatSpec")
    chat.id = "chat-1"
    chat.name = "New Chat"
    chat.meta = {}
    workspace_mock.chat_manager = MagicMock(name="ChatManager")
    workspace_mock.chat_manager.get_or_create_chat = AsyncMock(
        return_value=chat,
    )
    workspace_mock.chat_manager.mark_chat_finished = AsyncMock()
    workspace_mock.chat_manager.get_chat = AsyncMock(return_value=chat)
    workspace_mock.wait_execution_ready = AsyncMock()
    workspace_mock.sessions = SessionRegistry()
    workspace_mock.agent_id = "default"
    workspace_mock.workspace_dir = tmp_path

    monkeypatch.setattr(
        "qwenpaw.app.routers.console._persist_pending_project_dirs",
        AsyncMock(side_effect=lambda _ws, chat_obj, _payload, **_: chat_obj),
    )
    return workspace_mock
