"""委派交互沿主对话路由，取消和控制命令不影响其他主体或兄弟任务。"""

import asyncio
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from unittest.mock import AsyncMock

from qwenpaw.app.approvals.service import ApprovalService
from qwenpaw.app.console_delegation import ConsoleDelegation, current_delegation
from qwenpaw.hooks.error.error_hook import CancelCleanupHook
from qwenpaw.runtime.commands.control.approval_handler import ApprovalCommandHandler
from qwenpaw.runtime.commands.control.base import ControlContext
from qwenpaw.security.tool_guard.models import ToolGuardResult
from qwenpaw.user_input import broadcast
from qwenpaw.user_input.schemas import UserInputAnswer, UserInputQuestion
from qwenpaw.user_input.service import UserInputService


async def _pending(service, user, session, owner="source"):
    return await service.create_pending(
        session_id=session,
        root_session_id="shared-root",
        owner_agent_id=owner,
        user_id=user,
        approval_user_id=user,
        agent_id=owner,
        channel="console",
        tool_name="Bash",
        result=ToolGuardResult(tool_name="Bash", params={}, findings=[]),
    )


@pytest.mark.asyncio
async def test_child_cancel_does_not_deny_siblings_or_other_users(monkeypatch):
    monkeypatch.setenv("QWENPAW_MULTI_USER_ENABLED", "true")
    user, other = str(uuid4()), str(uuid4())
    service = ApprovalService()
    own = await _pending(service, user, "child-one")
    sibling = await _pending(service, user, "child-two")
    foreign = await _pending(service, other, "child-one")
    other_agent = await _pending(service, user, "child-one", owner="unrelated")
    monkeypatch.setattr("qwenpaw.app.approvals.get_approval_service", lambda: service)
    ctx = SimpleNamespace(
        error=asyncio.CancelledError(),
        session_id="child-one",
        root_session_id="shared-root",
        agent_id="source",
        root_agent_id="source",
        agent=None,
        request=SimpleNamespace(
            user_id=user, request_context={"actor_context": {"user_id": user}}
        ),
    )
    await CancelCleanupHook().run(ctx)
    assert own.future.done()
    assert not sibling.future.done()
    assert not foreign.future.done()
    assert not other_agent.future.done()


@pytest.mark.asyncio
async def test_root_receives_and_answers_cross_agent_question(monkeypatch):
    monkeypatch.setenv("QWENPAW_MULTI_USER_ENABLED", "true")
    user, other = str(uuid4()), str(uuid4())
    service = UserInputService()
    root_queue = broadcast.register_sse_client("source", user_id=user)
    foreign_queue = broadcast.register_sse_client("source", user_id=other)
    delegation = ConsoleDelegation(
        FastAPI(),
        uuid4(),
        UUID(user),
        "source",
        str(uuid4()),
        target_agent_id="target",
        root_session_id="shared-root",
        is_subtask=True,
    )
    token = current_delegation.set(delegation)
    try:
        pending = await service.create_pending(
            session_id="child-one",
            root_session_id="shared-root",
            agent_id="target",
            user_id=user,
            recipient_user_id=user,
            channel="console",
            title="确认样稿",
            questions=[UserInputQuestion(id="q", question="继续制作吗？")],
        )
    finally:
        current_delegation.reset(token)
    try:
        assert not root_queue.empty()
        assert foreign_queue.empty()
        assert (
            await service.get_pending(
                agent_id="source", session_id="shared-root", user_id=user
            )
        ).request_id == pending.request_id
        assert (
            await service.answer_request(
                pending.request_id,
                UserInputAnswer(answers={"q": "确认"}),
                agent_id="source",
                user_id=other,
            )
            is None
        )
        assert await service.answer_request(
            pending.request_id,
            UserInputAnswer(answers={"q": "确认"}),
            agent_id="source",
            user_id=user,
        )
    finally:
        broadcast.unregister_sse_client("source", root_queue, user_id=user)
        broadcast.unregister_sse_client("source", foreign_queue, user_id=other)


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["cancel", "approve", "deny"])
async def test_control_command_cannot_cancel_other_users_approval(monkeypatch, alias):
    from qwenpaw.runtime.commands.control.approval_handler import (
        ApproveCommandHandler,
        DenyCommandHandler,
    )

    monkeypatch.setenv("QWENPAW_MULTI_USER_ENABLED", "true")
    service = ApprovalService()
    user, other = str(uuid4()), str(uuid4())
    pending = await _pending(service, other, "shared-root")
    monkeypatch.setattr(
        "qwenpaw.runtime.commands.control.approval_handler.get_approval_service",
        lambda: service,
    )
    ctx = ControlContext(
        workspace=SimpleNamespace(),
        payload=None,
        channel=None,
        session_id="shared-root",
        user_id=user,
        agent_id="source",
        args={"action": "cancel", "request_id": pending.request_id},
    )
    handler = ApprovalCommandHandler()
    if alias != "cancel":
        handler = (
            ApproveCommandHandler() if alias == "approve" else DenyCommandHandler()
        )
        ctx.args = {"_raw_args": pending.request_id}
    await handler.handle(ctx)
    assert await service.get_request(pending.request_id) is pending
    assert not pending.future.done()


@pytest.mark.asyncio
async def test_cancellation_awaits_async_agent_interrupt(monkeypatch):
    service = ApprovalService()
    monkeypatch.setattr("qwenpaw.app.approvals.get_approval_service", lambda: service)
    interrupt = AsyncMock()
    ctx = SimpleNamespace(
        error=asyncio.CancelledError(),
        session_id="root",
        root_session_id="root",
        agent_id="source",
        root_agent_id="source",
        agent=SimpleNamespace(interrupt=interrupt),
        request=SimpleNamespace(request_context={}),
    )
    await CancelCleanupHook().run(ctx)
    interrupt.assert_awaited_once()


@pytest.mark.asyncio
async def test_replayed_tool_approval_preserves_other_users_request(monkeypatch):
    from qwenpaw.governance.tool_adapter import _ask_user_approval
    from qwenpaw.governance.policy import ToolCallSpec
    from qwenpaw.security.tool_guard.approval import ApprovalDecision
    from tests.unit.governance.test_tool_adapter_scope import _FakeGovernor

    monkeypatch.setenv("QWENPAW_MULTI_USER_ENABLED", "true")
    user, other = str(uuid4()), str(uuid4())
    service = ApprovalService()
    own = await _pending(service, user, "shared-session")
    foreign = await _pending(service, other, "shared-session")
    for pending in (own, foreign):
        pending.extra["tool_call"] = {"id": "same-call-id"}
    monkeypatch.setattr("qwenpaw.app.approvals.get_approval_service", lambda: service)
    monkeypatch.setattr(
        service, "wait_for_approval", AsyncMock(return_value=ApprovalDecision.TIMEOUT)
    )
    monkeypatch.setattr(
        "qwenpaw.governance.generalize.generalize_target_for_approval",
        AsyncMock(return_value="test"),
    )
    await _ask_user_approval(
        governor=_FakeGovernor(),
        tc_spec=ToolCallSpec(
            tool_name="Bash",
            target="test",
            agent_id="source",
            session_id="shared-session",
        ),
        request_context={
            "user_id": user,
            "approval_user_id": user,
            "root_agent_id": "source",
            "root_session_id": "shared-root",
            "tool_call_id": "same-call-id",
        },
        source="test",
    )
    assert own.future.done()
    assert not foreign.future.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "deny", "cancel"])
async def test_root_text_command_uses_the_same_api_authorization(monkeypatch, action):
    from tests.unit.app.routers.test_spawned_approval_ownership import _case

    monkeypatch.setenv("QWENPAW_MULTI_USER_ENABLED", "true")
    case = await _case(monkeypatch, target="target")
    monkeypatch.setattr(
        "qwenpaw.runtime.commands.control.approval_handler.get_approval_service",
        lambda: case.service,
    )
    delegation = ConsoleDelegation(
        case.app,
        uuid4(),
        case.user,
        "source",
        str(case.root_id),
        root_session_id="root-session",
    )
    ctx = ControlContext(
        workspace=SimpleNamespace(),
        payload=None,
        channel=None,
        session_id="root-session",
        user_id=str(case.user),
        agent_id="source",
        args={"action": action, "request_id": case.pending.request_id},
    )
    token = current_delegation.set(delegation)
    try:
        response = await ApprovalCommandHandler().handle(ctx)
    finally:
        current_delegation.reset(token)
    assert "✅" in response
    assert case.pending.future.done()
    assert {case.root_id, case.child_id} <= set(case.reads)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", [None, "other_user", "revoked_target", "foreign_child"]
)
async def test_question_api_checks_both_ends_of_the_delegation(monkeypatch, fault):
    import httpx
    from qwenpaw.app.routers import user_input as router
    from qwenpaw.app.routers import approval
    from qwenpaw.config.context import current_request_context
    from tests.unit.app.routers.test_spawned_approval_ownership import _case

    monkeypatch.setenv("QWENPAW_MULTI_USER_ENABLED", "true")
    case = await _case(monkeypatch, target="target")
    service = UserInputService()
    monkeypatch.setattr(router, "get_user_input_service", lambda: service)
    monkeypatch.setattr(
        "qwenpaw.app.agent_context.get_agent_for_request",
        approval.get_agent_for_request,
    )
    case.app.include_router(router.router, prefix="/api")
    delegation = ConsoleDelegation(
        case.app,
        uuid4(),
        case.user,
        "source",
        str(case.root_id),
        target_agent_id="target",
        root_session_id="root-session",
        is_subtask=True,
    )
    token = current_delegation.set(delegation)
    context = current_request_context.set({"conversation_id": str(case.child_id)})
    try:
        pending = await service.create_pending(
            session_id="child-session",
            root_session_id="root-session",
            agent_id="target",
            user_id=str(case.user),
            recipient_user_id=str(case.user),
            channel="console",
            title="确认",
            questions=[UserInputQuestion(id="q", question="继续吗？")],
        )
    finally:
        current_request_context.reset(context)
        current_delegation.reset(token)
    headers = {}
    if fault == "other_user":
        headers["X-Test-User"] = str(uuid4())
    elif fault == "revoked_target":
        case.permissions.remove("target")
    elif fault == "foreign_child":
        case.rows[case.child_id] = case.rows[case.child_id].model_copy(
            update={"owner_user_id": uuid4()}
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=case.app), base_url="http://test"
    ) as client:
        shown = await client.get(
            "/api/user-input/pending", params={"session_id": "root-session"}
        )
        assert (
            shown.status_code == 200
            and shown.json()["request_id"] == pending.request_id
        )
        response = await client.post(
            f"/api/user-input/{pending.request_id}/answer",
            json={"answers": {"q": "确认"}},
            headers=headers,
        )
    assert response.status_code == (
        200 if fault is None else 403 if fault == "revoked_target" else 404
    ), response.text
    assert (
        await service.get_pending(
            agent_id="source", session_id="root-session", user_id=str(case.user)
        )
        is None
    ) == (fault is None)
