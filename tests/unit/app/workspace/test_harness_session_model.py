# -*- coding: utf-8 -*-
"""Session-scoped model override for harness-backed turns (#9267)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.schemas import AgentRequest


def _workspace_with_chat(meta: dict | None, *, broken: bool = False):
    workspace = object.__new__(Workspace)
    workspace.agent_id = "agent-1"
    if broken:
        manager = SimpleNamespace(
            get_chat_id_by_session=AsyncMock(
                side_effect=RuntimeError("repository broken"),
            ),
        )
    else:
        chat = ChatSpec(
            session_id="session-1",
            user_id="u1",
            channel="feishu",
            meta=meta or {},
        )
        manager = SimpleNamespace(
            get_chat_id_by_session=AsyncMock(return_value="chat-1"),
            get_chat=AsyncMock(return_value=chat),
        )
    workspace._service_manager = (  # pylint: disable=protected-access
        SimpleNamespace(services={"chat_manager": manager})
    )
    return workspace


def _config():
    return SimpleNamespace(
        backend="codex",
        backend_settings={"model": "agent-default"},
    )


def _request(**request_context):
    return AgentRequest(
        session_id="session-1",
        user_id="u1",
        channel="feishu",
        request_context=dict(request_context),
    )


def _override_meta(model: str):
    return {
        "runtime_context": {
            "model": {"provider_id": "codex", "model": model},
        },
    }


@pytest.mark.asyncio
async def test_session_override_outranks_agent_default():
    workspace = _workspace_with_chat(_override_meta("deepseek-v4.1-flash"))
    settings = await workspace._harness_turn_settings(  # pylint: disable=protected-access
        _config(),
        _request(),
        {},
    )
    assert settings["model"] == "deepseek-v4.1-flash"


@pytest.mark.asyncio
async def test_per_turn_control_wins_over_session_override():
    workspace = _workspace_with_chat(_override_meta("deepseek-v4.1-flash"))
    settings = await workspace._harness_turn_settings(  # pylint: disable=protected-access
        _config(),
        _request(),
        {"backend_controls": {"model": "gpt-6.2-sol"}},
    )
    assert settings["model"] == "gpt-6.2-sol"


@pytest.mark.asyncio
async def test_without_override_agent_default_stays():
    workspace = _workspace_with_chat({})
    settings = await workspace._harness_turn_settings(  # pylint: disable=protected-access
        _config(),
        _request(),
        {},
    )
    assert settings["model"] == "agent-default"


@pytest.mark.asyncio
async def test_broken_chat_record_cannot_break_the_turn():
    workspace = _workspace_with_chat(None, broken=True)
    settings = await workspace._harness_turn_settings(  # pylint: disable=protected-access
        _config(),
        _request(),
        {},
    )
    assert settings["model"] == "agent-default"


@pytest.mark.asyncio
async def test_other_backend_controls_are_kept():
    workspace = _workspace_with_chat(_override_meta("deepseek-v4.1-flash"))
    settings = await workspace._harness_turn_settings(  # pylint: disable=protected-access
        _config(),
        _request(),
        {"backend_controls": {"approval_policy": "never"}},
    )
    assert settings["model"] == "deepseek-v4.1-flash"
    assert settings["approval_policy"] == "never"
