# -*- coding: utf-8 -*-
"""Ask QwenPaw to approve one window for this request."""

from qwenpaw.app import agent_context
from qwenpaw.app.approvals import ApprovalRequestSummary, get_approval_service
from qwenpaw.constant import TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS
from qwenpaw.security.tool_guard.approval import ApprovalDecision


async def approve_window(candidate: dict) -> bool:
    session = agent_context.get_current_session_id()
    if not session:
        return False
    agent = agent_context.get_current_agent_id() or "default"
    target = f'{candidate["app"]} / {candidate["title"] or "无标题窗口"}'
    scope = f"允许 PawLive 在本次请求中读写 {target}，并将该窗口的视频发送给当前模型。"
    if candidate.get("launch_only"):
        scope = f"允许 PawLive 后台打开 {candidate['app']}。读取和操作窗口需要单独授权。"
    elif operation := candidate.get("operation"):
        scope = f"{operation}。{scope}"
    service = get_approval_service()
    timeout = TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS
    pending = await service.create_pending_summary(
        session_id=session,
        root_session_id=agent_context.get_current_root_session_id() or session,
        owner_agent_id=agent,
        user_id=agent_context.get_current_user_id() or "",
        channel="console",
        agent_id=agent,
        summary=ApprovalRequestSummary(
            source_type="pawlive_window",
            name="PawLive",
            result_summary=scope,
        ),
        extra={
            "display": {
                "tool_name": "PawLive",
                "exact_target": target,
                "tool_source": "Window access",
                "approval_behavior": "once",
            },
            "channel_meta": (
                agent_context.get_current_approval_route() or {}
            ).get("channel_meta"),
        },
    )
    return (
        await service.wait_for_approval(pending, timeout)
        == ApprovalDecision.APPROVED
    )
