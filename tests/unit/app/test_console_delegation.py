from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request

from qwenpaw.app import auth
from qwenpaw.app.console_delegation import (
    ConsoleDelegation,
    bound_personal_library_delegation,
    current_delegation,
)
from qwenpaw.identity.models import PlatformRole, UserRecord


def test_personal_knowledge_runtime_requires_the_actual_console_binding():
    owner = uuid4()
    parent, child = str(uuid4()), str(uuid4())
    scope = {"owner": str(owner), "conversation_id": child, "agent_id": "child", "channel": "console"}
    assert bound_personal_library_delegation(**scope) is None
    execution = ConsoleDelegation(
        FastAPI(), uuid4(), owner, "parent", parent,
        target_agent_id="child", execution_conversation_id=child,
    )
    token = current_delegation.set(execution)
    try:
        assert bound_personal_library_delegation(**scope) is execution
        for change in (
            {"owner": str(uuid4())}, {"conversation_id": parent},
            {"agent_id": "parent"}, {"channel": "webhook"},
        ):
            assert bound_personal_library_delegation(**(scope | change)) is None
    finally:
        current_delegation.reset(token)


@pytest.mark.asyncio
async def test_child_uses_live_member_session_and_stops_on_revocation(monkeypatch):
    user = UserRecord(id=uuid4(), username="member", platform_role=PlatformRole.MEMBER, status="active")
    session_id = uuid4()
    session = SimpleNamespace(user=user, session=SimpleNamespace(id=session_id))
    sessions = SimpleNamespace(active_parent_session=AsyncMock(return_value=session))
    monkeypatch.setattr(auth, "is_multi_user_enabled", lambda: True)
    monkeypatch.setattr(auth, "get_identity_runtime", lambda: SimpleNamespace(sessions=sessions))
    app = FastAPI()
    app.add_middleware(auth.AuthMiddleware)

    @app.post("/api/console/chat/task")
    async def submit(request: Request):
        assert request.state.actor.user_id == user.id
        return (await request.json())["request_context"]

    parent = ConsoleDelegation(
        app, session_id, user.id, "default", str(uuid4()), tools=("read_file",), skills=(),
    )
    payload = {"request_context": {"subagent_allowed_tools": ["read_file", "write_file"], "subagent_skills": ["extra"]}}
    path = "/api/console/chat/task"
    response = await parent.call("POST", path, payload=payload)
    assert response.json() == {"subagent_allowed_tools": ["read_file"], "subagent_skills": []}
    sessions.active_parent_session.assert_awaited_once_with(session_id, user.id)
    sessions.active_parent_session.return_value = None
    with pytest.raises(httpx.HTTPStatusError) as error:
        await parent.call("POST", path, payload=payload)
    assert error.value.response.status_code == 401
    with pytest.raises(PermissionError):
        await parent.call("POST", path, payload=payload)
    assert sessions.active_parent_session.await_count == 2
