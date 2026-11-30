"""计划缓存、SSE 与循环状态必须服从本人会话及知识来源权限。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.app import session_resources
from qwenpaw.app.routers import loops, plan


@pytest.fixture
def owned_scope(monkeypatch):
    owner, chat_id = uuid4(), uuid4()
    chat = SimpleNamespace(id=chat_id, user_id=str(owner), session_id="owned-session", channel="console")
    conversation = SimpleNamespace(id=chat_id, agent_id=agent_database_id("default"), owner_user_id=owner)
    repository = SimpleNamespace(
        get_conversation_for_user=AsyncMock(return_value=SimpleNamespace(conversation=conversation, read_only=False)),
        knowledge_dependencies_are_authorized=AsyncMock(return_value=True),
    )
    repository.with_user = lambda _user: repository
    workspace = SimpleNamespace(
        agent_id="default", chat_manager=SimpleNamespace(
            get_chat=AsyncMock(return_value=chat),
            get_chat_id_by_session=AsyncMock(return_value=chat_id),
            conversation_repository=repository,
        ),
        session=SimpleNamespace(get_session_state_dict=AsyncMock(return_value={})),
        task_tracker=SimpleNamespace(get_status=AsyncMock(return_value="idle")),
        config=SimpleNamespace(running=SimpleNamespace(loop=SimpleNamespace(custom_modes=[]))),
        plugins=SimpleNamespace(modes=[]),
    )
    monkeypatch.setattr(session_resources, "is_multi_user_enabled", lambda: True)
    monkeypatch.setattr(session_resources, "get_actor", lambda _request: SimpleNamespace(user_id=owner))
    monkeypatch.setattr(plan, "request_user_id", lambda _request: str(owner))
    monkeypatch.setattr(plan, "_get_workspace", AsyncMock(return_value=workspace))
    monkeypatch.setattr(loops, "get_agent_for_request", AsyncMock(return_value=workspace))
    monkeypatch.setattr(loops, "is_multi_user_enabled", lambda: True)
    app = FastAPI()
    app.include_router(plan.router, prefix="/api")
    app.include_router(loops.router, prefix="/api")
    return TestClient(app), workspace, repository, chat


def test_live_plan_cache_rechecks_source_knowledge(owned_scope, monkeypatch):
    client, _, repository, _ = owned_scope
    cached = {"id": "plan", "name": "sensitive", "description": "private", "expected_outcome": "private"}
    monkeypatch.setattr(plan, "get_live_plan", lambda *_args, **_kwargs: (True, cached))
    assert client.get("/api/plan/current?session_id=owned-session").status_code == 200
    repository.knowledge_dependencies_are_authorized.return_value = False
    response = client.get("/api/plan/current?session_id=owned-session")
    assert response.status_code == 409
    assert "sensitive" not in response.text
    assert client.get("/api/plan/current").json() is None


@pytest.mark.parametrize("include_fallback", [False, True])
def test_loop_status_cannot_read_another_owners_chat(owned_scope, include_fallback):
    client, workspace, _, chat = owned_scope
    chat.user_id = str(uuid4())
    params = {"chat_id": str(chat.id)}
    if include_fallback:
        params["session_id"] = "owned-session"
    assert client.get("/api/loops/status", params=params).status_code == 404
    workspace.session.get_session_state_dict.assert_not_awaited()


def test_loop_status_does_not_fall_back_after_missing_chat(owned_scope):
    client, workspace, _, _ = owned_scope
    workspace.chat_manager.get_chat.return_value = None
    response = client.get("/api/loops/status", params={"chat_id": str(uuid4()), "session_id": "forged-alias"})
    assert response.status_code == 404
    workspace.session.get_session_state_dict.assert_not_awaited()


def test_loop_status_rejects_revoked_knowledge_before_reading_saved_state(owned_scope):
    client, workspace, repository, chat = owned_scope
    repository.knowledge_dependencies_are_authorized.return_value = False
    assert client.get("/api/loops/status", params={"chat_id": str(chat.id)}).status_code == 409
    workspace.session.get_session_state_dict.assert_not_awaited()


def test_owned_ordinary_loop_remains_available(owned_scope):
    client, workspace, _, chat = owned_scope
    response = client.get("/api/loops/status", params={"chat_id": str(chat.id)})
    assert response.status_code == 200 and response.json() == {"state": "idle", "mode": None}
    workspace.session.get_session_state_dict.assert_awaited_once()


def test_plan_file_load_rechecks_revocation_before_return(owned_scope, monkeypatch):
    client, _, repository, _ = owned_scope
    monkeypatch.setattr(plan, "get_live_plan", lambda *_args, **_kwargs: (False, None))

    async def load(*_args):
        repository.knowledge_dependencies_are_authorized.return_value = False
        return {"id": "p", "name": "late-secret", "description": "source", "expected_outcome": "source"}

    monkeypatch.setattr(plan, "_plan_from_session_state", load)
    response = client.get("/api/plan/current?session_id=owned-session")
    assert response.status_code == 409 and "late-secret" not in response.text


def test_loop_state_load_rechecks_revocation_before_return(owned_scope):
    client, workspace, repository, chat = owned_scope

    async def load(*_args):
        repository.knowledge_dependencies_are_authorized.return_value = False
        return {}

    workspace.session.get_session_state_dict.side_effect = load
    assert client.get("/api/loops/status", params={"chat_id": str(chat.id)}).status_code == 409


@pytest.mark.asyncio
async def test_plan_stream_filters_queued_revoked_frames_and_rechecks_active_source(monkeypatch):
    queue = asyncio.Queue()
    request = Request({"type": "http", "method": "GET", "path": "/api/plan/stream", "headers": [], "state": {}})
    request.is_disconnected = AsyncMock(return_value=False)
    allowed = {"current": True, "other": True}

    async def authorize(_request, _workspace, *, session_id):
        if not allowed.get(session_id):
            raise HTTPException(409, "knowledge_access_revoked")

    monkeypatch.setattr(plan, "_get_workspace", AsyncMock(return_value=SimpleNamespace(agent_id="default")))
    monkeypatch.setattr(plan, "request_user_id", lambda _request: "owner")
    monkeypatch.setattr(plan, "require_owned_session_resource", authorize)
    monkeypatch.setattr(plan, "register_sse_client", lambda *_args, **_kwargs: queue)
    monkeypatch.setattr(plan, "unregister_sse_client", lambda *_args, **_kwargs: None)
    response = await plan.plan_stream(request)
    iterator = response.body_iterator
    await anext(iterator)
    queue.put_nowait({"type": "plan_update", "session_id": "current", "plan": {"name": "allowed"}})
    assert "allowed" in await anext(iterator)
    allowed["current"] = False
    assert not await request.state.knowledge_access_recheck()
    queue.put_nowait({"type": "plan_update", "session_id": "current", "plan": {"name": "revoked-secret"}})
    queue.put_nowait({"type": "plan_update", "session_id": "other", "plan": {"name": "safe-other"}})
    next_frame = await anext(iterator)
    assert "safe-other" in next_frame and "revoked-secret" not in next_frame
    await iterator.aclose()
