"""会话派生状态沿用当前用户与知识来源权限，不以缓存或别名代替授权。"""

from uuid import UUID

from fastapi import HTTPException

from ..access.agent_repository import agent_database_id
from ..access.dependencies import get_actor
from ..identity.runtime import is_multi_user_enabled
from .chats.access import (
    ChatAccessDeniedError,
    conversation_knowledge_is_available,
    require_chat_owner,
    require_conversation_access,
)


async def require_owned_session_resource(request, workspace, *, session_id=None, chat_id=None):
    """返回已授权的本人会话；legacy 的无登记会话仍沿用旧行为。"""
    multi_user = is_multi_user_enabled()
    if not chat_id and session_id and multi_user:
        actor = get_actor(request)
        chat_id = await workspace.chat_manager.get_chat_id_by_session(
            session_id, "console", user_id=str(actor.user_id),
        )
    if not chat_id:
        if multi_user:
            raise HTTPException(404, "chat_not_found")
        return None
    chat = await workspace.chat_manager.get_chat(chat_id)
    if not multi_user:
        return chat
    actor = get_actor(request)
    try:
        if chat is None or actor.user_id is None:
            raise ChatAccessDeniedError()
        require_chat_owner(actor=actor, chat=chat, multi_user=True)
        repository = workspace.chat_manager.conversation_repository
        await require_conversation_access(
            repository=repository, conversation_id=UUID(str(chat.id)),
            user_id=actor.user_id, expected_agent_id=agent_database_id(workspace.agent_id),
        )
    except (ChatAccessDeniedError, TypeError, ValueError) as exc:
        raise HTTPException(404, "chat_not_found") from exc
    if not await conversation_knowledge_is_available(
        repository=repository, user_id=actor.user_id, conversation_ids=(str(chat.id),),
    ):
        raise HTTPException(409, "knowledge_access_revoked")
    return chat
