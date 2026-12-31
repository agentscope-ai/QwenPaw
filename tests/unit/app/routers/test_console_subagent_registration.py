# -*- coding: utf-8 -*-
"""Tests for Console subagent chat registration metadata."""

import json

import httpx

from qwenpaw.agents.memory.proactive import proactive_responder
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.routers.console import (
    _chat_registration_fields,
    _extract_session_and_payload,
)
from qwenpaw.runtime.backends.session import own_console_chat
from qwenpaw.schemas import AgentRequest


def test_subagent_registration_fields_are_first_class():
    payload = {
        "meta": {
            "request_context": {
                "_spawn_subagent": True,
                "parent_session_id": "parent",
                "root_session_id": "root",
            },
        },
    }

    assert _chat_registration_fields(payload) == {
        "source": "subagent",
        "parent_session_id": "parent",
        "root_session_id": "root",
    }


def test_regular_chat_does_not_accept_subagent_relationship_fields():
    payload = {
        "meta": {
            "request_context": {
                "parent_session_id": "parent",
                "root_session_id": "root",
            },
        },
    }

    assert not _chat_registration_fields(payload)


async def test_a_chat_another_agent_starts_is_not_a_users_own(tmp_path):
    """It stays in the same group. A chat that the user opened stays theirs
    when an agent writes to it later."""
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    payload = {"meta": {"request_context": {"root_agent_id": "bot-a"}}}
    fields = _chat_registration_fields(payload)
    theirs = await manager.get_or_create_chat("a", "bot-a", **fields)
    assert theirs.source == "chat" and not own_console_chat(theirs)
    await manager.get_or_create_chat("u", "user")
    opened = await manager.get_or_create_chat("u", "user", **fields)
    assert own_console_chat(opened)


async def test_the_proactive_helpers_chat_is_not_a_users_own(
    tmp_path,
    monkeypatch,
):
    """It names no calling agent, so its reply is still announced."""
    sent = {}

    def respond(request):
        sent.update(json.loads(request.content))
        return httpx.Response(200, text="data: {}\n\n")

    monkeypatch.setattr(
        proactive_responder,
        "resolve_agent_api_endpoint",
        lambda: "http://qwenpaw.test/api",
    )
    monkeypatch.setattr(
        proactive_responder,
        "async_api_client",
        lambda url, **_: httpx.AsyncClient(
            base_url=url,
            transport=httpx.MockTransport(respond),
        ),
    )
    await proactive_responder.send_proactive_message_via_http("bot-a", "hi")
    assert sent["request_context"] == {"_proactive": True}
    payload = _extract_session_and_payload(AgentRequest(**sent))
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    chat = await manager.get_or_create_chat(
        payload["meta"]["session_id"],
        payload["sender_id"],
        **_chat_registration_fields(payload),
    )
    assert chat.source == "chat" and not own_console_chat(chat)
