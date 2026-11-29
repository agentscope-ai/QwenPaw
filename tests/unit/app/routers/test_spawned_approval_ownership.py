# -*- coding: utf-8 -*-
"""主对话审批自己委派的子任务，同时保留用户和智能体权限边界。"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from qwenpaw.access.actor import ActorContext, ActorType
from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.app.approvals.models import ApprovalRequestSummary
from qwenpaw.app.approvals.service import ApprovalService
from qwenpaw.app.chats.repo import ConversationAccessRecord, ConversationRecord
from qwenpaw.app.console_delegation import ConsoleDelegation, current_delegation
from qwenpaw.app.routers import approval
from qwenpaw.identity.models import PlatformRole
from qwenpaw.security.tool_guard.approval import ApprovalDecision
from qwenpaw.security.tool_guard.models import ToolGuardResult


async def _case(monkeypatch, *, target="source", generic=False):
    user = uuid4()
    root_id, child_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    rows = {
        identifier: ConversationRecord(
            id=identifier,
            agent_id=agent_database_id(agent),
            owner_user_id=user,
            title="审批回归",
            status="active",
            created_at=now,
            updated_at=now,
        )
        for identifier, agent in ((root_id, "source"), (child_id, target))
    }
    permissions = {"source", target}
    reads, lookups = [], []
    role = {"root": "owner"}

    class Repository:
        def with_user(self, actor):
            async def get_conversation_for_user(*, conversation_id, user_id):
                assert actor == user_id
                reads.append(conversation_id)
                row = rows.get(conversation_id)
                if (
                    row is None
                    or row.owner_user_id != user_id
                    or row.status != "active"
                ):
                    return None
                return ConversationAccessRecord(
                    conversation=row,
                    access_role=role["root"] if conversation_id == root_id else "owner",
                )

            return SimpleNamespace(get_conversation_for_user=get_conversation_for_user)

    async def lookup(**kwargs):
        lookups.append(kwargs)
        assert kwargs["user_id"] == str(user)
        return str(root_id) if kwargs["session_id"] == "root-session" else None

    manager = SimpleNamespace(
        conversation_repository=Repository(), get_chat_id_by_session=lookup
    )
    workspaces = {
        key: SimpleNamespace(agent_id=key, chat_manager=manager) for key in permissions
    }

    async def workspace(request, agent_id=None, *, recheck_access=False):
        key = agent_id or request.headers.get("X-Agent-Id", "source")
        if key not in permissions:
            raise HTTPException(403, "agent access revoked")
        return workspaces[key]

    app = FastAPI()

    @app.middleware("http")
    async def identity(request, call_next):
        actor_id = UUID(request.headers.get("X-Test-User", str(user)))
        request.state.actor = ActorContext(
            actor_id, ActorType.USER, PlatformRole.MEMBER, False, "spawn-approval"
        )
        return await call_next(request)

    app.include_router(approval.router, prefix="/api")
    app.include_router(approval.router, prefix="/api/agents/{agentId}")
    service = ApprovalService()
    monkeypatch.setattr(approval, "is_multi_user_enabled", lambda: True)
    monkeypatch.setattr(approval, "get_approval_service", lambda: service)
    monkeypatch.setattr(approval, "get_agent_for_request", workspace)
    delegation = ConsoleDelegation(
        app,
        uuid4(),
        user,
        "source",
        str(root_id),
        is_subtask=True,
        target_agent_id=target if target != "source" else None,
        root_session_id="root-session",
    )
    token = current_delegation.set(delegation)
    try:
        kwargs = dict(
            session_id="sub-session",
            root_session_id="root-session",
            owner_agent_id="source",
            user_id=str(user),
            approval_user_id=str(user),
            channel="console",
            agent_id=target,
            extra={
                "conversation_id": str(child_id),
                "_spawn_subagent": True,
                "root_conversation_id": str(uuid4()),
            },
        )
        if generic:
            pending = await service.create_pending_summary(
                **kwargs,
                summary=ApprovalRequestSummary(source_type="driver", name="Bash"),
            )
        else:
            pending = await service.create_pending(
                **kwargs,
                tool_name="Bash",
                result=ToolGuardResult(tool_name="Bash", params={}, findings=[]),
            )
    finally:
        current_delegation.reset(token)
    return SimpleNamespace(
        app=app,
        service=service,
        pending=pending,
        user=user,
        root_id=root_id,
        child_id=child_id,
        rows=rows,
        reads=reads,
        lookups=lookups,
        permissions=permissions,
        role=role,
    )


async def _decide(case, action="approve", **overrides):
    headers = overrides.pop("headers", {})
    path = overrides.pop("path", f"/api/approval/{action}")
    body = {
        "request_id": case.pending.request_id,
        "session_id": "root-session",
        "conversation_id": str(case.root_id),
        **overrides,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=case.app), base_url="http://test"
    ) as client:
        return await client.post(path, json=body, headers=headers)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "deny"])
@pytest.mark.parametrize("target", ["source", "target"])
@pytest.mark.parametrize("generic", [False, True])
async def test_root_owner_decides_child_approval(monkeypatch, action, target, generic):
    case = await _case(monkeypatch, target=target, generic=generic)
    response = await _decide(case, action)
    assert response.status_code == 200, response.text
    assert response.json()["success"] is True
    expected = (
        ApprovalDecision.APPROVED if action == "approve" else ApprovalDecision.DENIED
    )
    assert case.pending.future.result() == expected
    assert {case.root_id, case.child_id} <= set(case.reads)
    assert not case.lookups  # 新审批固定根会话，不按名称重新猜测。


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    [
        "other_user",
        "other_chat",
        "other_session",
        "root_viewer",
        "revoked_source",
        "revoked_target",
        "foreign_child",
        "wrong_child_agent",
        "missing_child",
        "missing_root",
        "missing_child_binding",
        "wrong_agent_path",
    ],
)
async def test_child_approval_never_expands_authority(monkeypatch, fault):
    case = await _case(monkeypatch, target="target")
    options = {}
    if fault == "other_user":
        options["headers"] = {"X-Test-User": str(uuid4())}
    elif fault == "other_chat":
        options["conversation_id"] = str(uuid4())
    elif fault == "other_session":
        options["session_id"] = "unrelated-root"
    elif fault == "root_viewer":
        case.role["root"] = "viewer"
    elif fault.startswith("revoked_"):
        case.permissions.remove(fault.removeprefix("revoked_"))
    elif fault == "foreign_child":
        case.rows[case.child_id] = case.rows[case.child_id].model_copy(
            update={"owner_user_id": uuid4()}
        )
    elif fault == "wrong_child_agent":
        case.rows[case.child_id] = case.rows[case.child_id].model_copy(
            update={"agent_id": agent_database_id("unrelated")}
        )
    elif fault == "missing_child":
        del case.rows[case.child_id]
    elif fault == "missing_root":
        del case.rows[case.root_id]
    elif fault == "missing_child_binding":
        case.pending.extra.pop("conversation_id")
    elif fault == "wrong_agent_path":
        options["path"] = "/api/agents/unrelated/approval/approve"
    response = await _decide(case, **options)
    assert response.status_code in {403, 404}
    assert not case.pending.future.done()
    assert await case.service.get_request(case.pending.request_id) is case.pending


@pytest.mark.asyncio
async def test_stale_selected_agent_does_not_change_bound_root(monkeypatch):
    case = await _case(monkeypatch, target="target")
    response = await _decide(case, headers={"X-Agent-Id": "unrelated"})
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_legacy_same_agent_child_resolves_owned_root_session(monkeypatch):
    case = await _case(monkeypatch)
    case.pending.root_conversation_id = None
    response = await _decide(case)
    assert response.status_code == 200, response.text
    assert case.lookups == [
        {"session_id": "root-session", "channel": "console", "user_id": str(case.user)}
    ]


@pytest.mark.asyncio
async def test_expired_child_approval_cannot_be_resurrected(monkeypatch):
    case = await _case(monkeypatch)
    await case.service.resolve_request(
        case.pending.request_id, ApprovalDecision.TIMEOUT
    )
    response = await _decide(case)
    assert response.status_code == 404
    assert case.pending.future.result() == ApprovalDecision.TIMEOUT


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "deny"])
async def test_approval_expiring_during_authorization_returns_404(monkeypatch, action):
    case = await _case(monkeypatch)
    resolve = case.service.resolve_request

    async def expired_before_resolve(*args, **kwargs):
        await resolve(case.pending.request_id, ApprovalDecision.TIMEOUT)
        return await resolve(*args, **kwargs)

    monkeypatch.setattr(case.service, "resolve_request", expired_before_resolve)
    response = await _decide(case, action)
    assert response.status_code == 404
    assert case.pending.future.result() == ApprovalDecision.TIMEOUT


@pytest.mark.asyncio
@pytest.mark.parametrize("generic", [False, True])
@pytest.mark.parametrize(
    "field", ["approval_user_id", "owner_agent_id", "agent_id", "root_session_id"]
)
async def test_pending_creation_rejects_mismatched_delegation(field, generic):
    user = uuid4()
    service = ApprovalService()
    delegation = ConsoleDelegation(
        FastAPI(),
        uuid4(),
        user,
        "source",
        str(uuid4()),
        target_agent_id="target",
        root_session_id="root-session",
        is_subtask=True,
    )
    kwargs = dict(
        session_id="child-session",
        root_session_id="root-session",
        owner_agent_id="source",
        user_id=str(user),
        approval_user_id=str(user),
        channel="console",
        agent_id="target",
    )
    kwargs[field] = str(uuid4())
    token = current_delegation.set(delegation)
    try:
        with pytest.raises(ValueError, match="approval_delegation_scope_mismatch"):
            if generic:
                await service.create_pending_summary(
                    **kwargs, summary=ApprovalRequestSummary("driver", "Bash")
                )
            else:
                await service.create_pending(
                    **kwargs,
                    tool_name="Bash",
                    result=ToolGuardResult(tool_name="Bash", params={}, findings=[]),
                )
    finally:
        current_delegation.reset(token)
    assert await service.list_pending_for_user(str(user)) == []
