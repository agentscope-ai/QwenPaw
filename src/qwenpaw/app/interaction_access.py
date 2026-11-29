"""审批和结构化确认共用的主、子会话写权限边界。"""

from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException, Request

from ..access.agent_repository import agent_database_id
from ..access.dependencies import get_actor
from .chats.access import ChatAccessDeniedError, require_conversation_access


@dataclass(frozen=True)
class InteractionAccess:
    user_id: str
    owner_agent_id: str
    agent_id: str
    session_id: str
    root_session_id: str
    conversation_id: str | None
    root_conversation_id: str | None
    channel: str = "console"
    spawned: bool = False


def capture_interaction_access(*, user_id, agent_id, session_id, root_session_id):
    """只从进程内委派关系和服务端执行上下文生成交互授权快照。"""
    from .console_delegation import current_delegation, trusted_root_conversation
    from ..config.context import get_current_request_context

    delegation = current_delegation.get()
    if delegation is None:
        return None
    root = trusted_root_conversation(
        approval_user_id=user_id,
        owner_agent_id=delegation.agent_id,
        agent_id=agent_id,
        root_session_id=root_session_id,
    )
    context = get_current_request_context() or {}
    return InteractionAccess(
        user_id=user_id,
        owner_agent_id=delegation.agent_id,
        agent_id=agent_id,
        root_conversation_id=root,
        conversation_id=context.get("conversation_id"),
        session_id=session_id,
        root_session_id=root_session_id,
        spawned=delegation.is_subtask,
    )


async def require_interaction_write(
    request: Request,
    access: InteractionAccess,
    requested_conversation_id=None,
    *,
    resolve_workspace,
) -> None:
    """只认服务端交互记录，重新检查主会话和执行目标的实时权限。"""
    actor = get_actor(request)
    if actor.user_id is None or str(actor.user_id) != access.user_id:
        raise HTTPException(404, detail="Chat not found")
    conversation_id = access.root_conversation_id or ""
    bound = access.conversation_id or ""

    async def trusted_workspace(agent_id):
        scoped = Request(
            {**request.scope, "state": dict(request.scope.get("state", {}))}
        )
        return await resolve_workspace(scoped, agent_id=agent_id, recheck_access=True)

    if conversation_id:
        if request.path_params.get("agentId") not in {None, access.owner_agent_id}:
            raise HTTPException(404, detail="Chat not found")
        workspace = await trusted_workspace(access.owner_agent_id)
    else:
        workspace = await resolve_workspace(request)
        if access.spawned and access.session_id != access.root_session_id:
            if (
                access.agent_id != workspace.agent_id
                or access.owner_agent_id != workspace.agent_id
            ):
                raise HTTPException(404, detail="Chat not found")
        else:
            conversation_id = bound
    if not conversation_id:
        conversation_id = await workspace.chat_manager.get_chat_id_by_session(
            session_id=access.root_session_id,
            channel=access.channel,
            user_id=access.user_id,
        )
    if not conversation_id or (
        requested_conversation_id and requested_conversation_id != conversation_id
    ):
        raise HTTPException(404, detail="Chat not found")
    try:
        await require_conversation_access(
            repository=workspace.chat_manager.conversation_repository,
            conversation_id=UUID(conversation_id),
            user_id=actor.user_id,
            expected_agent_id=agent_database_id(workspace.agent_id),
            write=True,
        )
        if access.session_id != access.root_session_id and not bound:
            raise ChatAccessDeniedError()
        if bound and bound != conversation_id:
            target = (
                workspace
                if access.agent_id == workspace.agent_id
                else await trusted_workspace(access.agent_id)
            )
            await require_conversation_access(
                repository=target.chat_manager.conversation_repository,
                conversation_id=UUID(bound),
                user_id=actor.user_id,
                expected_agent_id=agent_database_id(access.agent_id),
                write=True,
            )
    except (ValueError, ChatAccessDeniedError) as exc:
        raise HTTPException(404, detail="Chat not found") from exc
