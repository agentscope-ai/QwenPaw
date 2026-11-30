# -*- coding: utf-8 -*-
"""Chat management API."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from typing import Annotated, Literal, Optional
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.responses import Response
from pydantic import BaseModel, Field

from agentscope.message import Msg
from agentscope.state import AgentState

from ...access.dependencies import get_actor
from ...access.agent_repository import agent_database_id
from ...identity.models import PlatformRole
from ...identity.runtime import is_multi_user_enabled
from ...persistence.repository_provider import CutoverDomain, load_cutover_policy
from ...schemas import Message
from .session import SafeJSONSession
from .manager import ChatManager, MAX_BATCH_SIZE
from .access import (
    ChatAccessDeniedError,
    conversation_knowledge_is_available,
    require_chat_access,
    require_chat_owner,
    resolve_chat_user_id,
)
from .models import (
    BatchArchiveResult,
    ChatSpec,
    ChatUpdate,
    ChatHistory,
    ChatListItem,
    ChatListPage,
)
from .repo import (
    AttachmentRecord,
    ConversationMemberRecord,
    ConversationPrivateLibraryError,
    ConversationShareEligibilityError,
    ShareCandidate,
)
from .utils import agentscope_msg_to_message, parse_legacy_memory_state
from ...services.project_directory import (
    resolve_effective_project_dir,
    session_project_dir,
)
from ...checkpoints.runtime import RUNTIME as CHECKPOINT_RUNTIME

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/chats", tags=["chats"])


async def _require_knowledge_history_access(request: Request, manager: ChatManager, chat_id: str) -> None:
    actor = get_actor(request)
    if actor.user_id is None:
        raise HTTPException(404, "Chat not found")
    if not await conversation_knowledge_is_available(
        repository=manager.conversation_repository,
        user_id=actor.user_id,
        conversation_ids=(chat_id,),
    ):
        raise HTTPException(409, "knowledge_access_revoked")


async def _load_postgres_history_messages(
    *,
    manager: ChatManager,
    conversation_id: UUID,
    user_id: UUID,
) -> list[Message]:
    """从 PostgreSQL 消息事实重建前端历史，不回退到 Legacy 会话文件。"""
    repository = manager.conversation_repository
    if repository is None:
        raise RuntimeError("conversation_repository_unavailable")
    records = await repository.with_user(user_id).list_messages(conversation_id)
    from .history import project_history_messages

    persistence = getattr(manager, "run_persistence", None)
    return await project_history_messages(
        records,
        conversation_id=conversation_id,
        load_payload=getattr(persistence, "load_event_payload", None),
    )


def _protect_history_attachment_urls(
    messages: list,
    attachments: list[AttachmentRecord],
    *,
    hide_unowned_local_urls: bool,
    owned_artifact_urls: frozenset[str] = frozenset(),
) -> None:
    """将历史消息中的附件磁盘路径替换为所有者鉴权 URL。"""
    from .attachment_history import normalize_attachment_history

    normalize_attachment_history(messages, attachments)
    protected_by_storage_key = {
        record.storage_key: f"/api/console/attachments/{record.id}"
        for record in attachments
        if record.lifecycle != "deleted"
    }
    protected_urls = set(protected_by_storage_key.values()) | owned_artifact_urls
    for message in messages:
        for content in getattr(message, "content", []) or []:
            content_type = getattr(content, "type", None)
            content_type = str(getattr(content_type, "value", content_type))
            url_field = {
                "file": "file_url",
                "image": "image_url",
                "video": "video_url",
                "audio": "data",
            }.get(content_type)
            if url_field is None:
                continue
            url = getattr(content, url_field, None)
            if not isinstance(url, str) or not url:
                continue
            if content_type == "audio":
                # Called only at the multi-user history boundary. Inline context
                # bytes are not a substitute for an accessible live attachment.
                protected_url = protected_by_storage_key.get(url)
                setattr(
                    content,
                    url_field,
                    protected_url or (url if url in protected_urls else ""),
                )
                continue
            protected_url = protected_by_storage_key.get(url)
            if protected_url is not None:
                setattr(content, url_field, protected_url)
                continue
            if hide_unowned_local_urls and not url.startswith(
                ("/api/console/attachments/", "http://", "https://", "data:")
            ):
                setattr(content, url_field, "")


async def _protect_owned_history_artifact_urls(messages, *, user_id, agent_key, conversation_id, attachments=()):
    """历史展示在 owner 权限边界内，把旧机器/过期令牌链接重绑到产物登记。"""
    from .artifact_history import has_artifact_history_references, normalize_owned_artifact_history

    if not has_artifact_history_references(messages):
        return frozenset()
    from ...artifacts.repository import PostgresArtifactRepository
    from ...identity.runtime import get_identity_schema

    try:
        records = await PostgresArtifactRepository(schema=get_identity_schema()).list_active(
            owner_user_id=user_id, agent_id=agent_database_id(agent_key),
        )
    except Exception:
        # 可选链接修复失败不能让本人的整段对话文本无法读取；下载仍须独立鉴权。
        logger.warning("chat_artifact_reference_lookup_failed conversation=%s", conversation_id, exc_info=True)
        for message in messages:
            if has_artifact_history_references([message]):
                message.metadata = {**(message.metadata or {}), "qwenpaw_file_reference_status": [{
                    "code": "artifact_reference_lookup_unavailable",
                    "message": "产物归属索引暂不可用，对话仍可查看；请稍后重试文件或联系维护人员核对登记。",
                }]}
        return frozenset()
    return normalize_owned_artifact_history(messages, records, owner_user_id=user_id,
        agent_key=agent_key, conversation_id=conversation_id, attachments=attachments)


def _owns_history(access, user_id) -> bool:
    conversation = getattr(access, "conversation", None)
    return bool(conversation is not None and conversation.owner_user_id == user_id)


async def _protect_history_files(messages, *, user_id, access, workspace, manager, conversation_id):
    """正文和按需展开的工具结果使用同一归属与链接规则。"""
    owns_history = _owns_history(access, user_id)
    attachments = await manager.conversation_repository.with_user(user_id).list_attachments(
        conversation_id,
    ) if owns_history else []
    owned_artifact_urls = await _protect_owned_history_artifact_urls(
        messages, user_id=user_id, agent_key=workspace.agent_id,
        conversation_id=conversation_id, attachments=attachments,
    ) if owns_history else frozenset()
    _protect_history_attachment_urls(
        messages, attachments,
        hide_unowned_local_urls=bool(access and access.read_only and not owns_history),
        owned_artifact_urls=owned_artifact_urls,
    )


async def get_workspace(request: Request):
    """Get the workspace for the active agent."""
    from ..agent_context import get_agent_for_request

    return await get_agent_for_request(request)


async def get_chat_manager(
    request: Request,
) -> ChatManager:
    """Get the chat manager for the active agent.

    Args:
        request: FastAPI request object

    Returns:
        ChatManager instance for the specified agent

    Raises:
        HTTPException: If manager is not initialized
    """
    workspace = await get_workspace(request)
    return workspace.chat_manager


async def get_session(
    request: Request,
) -> SafeJSONSession:
    """Get the session for the active agent.

    Args:
        request: FastAPI request object

    Returns:
        SafeJSONSession instance for the specified agent

    Raises:
        HTTPException: If session is not initialized
    """
    workspace = await get_workspace(request)
    return workspace.session


class ProjectDirectoryUpdate(BaseModel):
    """Controlled Session project directory update."""

    project_dir: str


class ChatStatusResponse(BaseModel):
    """Lightweight TaskTracker status for one Agent-scoped chat."""

    status: Literal["idle", "running"]


class AddConversationMemberRequest(BaseModel):
    """将一个已具备当前 Agent 访问资格的用户加入只读会话。"""

    user_id: UUID


async def _project_directory_response(chat: ChatSpec, workspace) -> dict:
    """Build the effective Session project directory response."""
    from ...config.config import load_agent_config

    def _build() -> dict:
        agent_config = load_agent_config(workspace.agent_id)
        project_dir, source = resolve_effective_project_dir(
            workspace.workspace_dir,
            agent_project_dir=agent_config.project_dir,
            session_override=session_project_dir(chat.meta),
        )
        return {
            "project_dir": str(project_dir),
            "source": source,
            "agent_project_dir": agent_config.project_dir,
            "exists": project_dir.is_dir(),
        }

    return await asyncio.to_thread(_build)


def _trusted_chat_user_id(request: Request, requested_user_id: str) -> str:
    """解析当前请求允许使用的会话用户标识。"""
    try:
        return resolve_chat_user_id(
            actor=get_actor(request),
            requested_user_id=requested_user_id,
            multi_user=is_multi_user_enabled(),
        )
    except ChatAccessDeniedError as exc:
        raise HTTPException(status_code=404, detail="Chat not found") from exc


def _legacy_chat_user_ids(request: Request) -> frozenset[str]:
    """仅为管理员自己的 Agent 保留原项目 default 会话读取。"""
    access = getattr(request.state, "agent_access", None)
    actor = get_actor(request)
    if (
        getattr(access, "role", None) == "owner"
        and actor.platform_role is PlatformRole.ADMIN
    ):
        return frozenset({"default"})
    return frozenset()


async def _require_owned_chat(
    request: Request,
    mgr: ChatManager,
    chat_id: str,
) -> ChatSpec:
    """读取会话并隐藏其他用户会话的存在。"""
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail=f"Chat not found: {chat_id}")
    try:
        return require_chat_owner(
            actor=get_actor(request),
            chat=chat,
            multi_user=is_multi_user_enabled(),
            legacy_user_ids=_legacy_chat_user_ids(request),
        )
    except ChatAccessDeniedError as exc:
        raise HTTPException(
            status_code=404, detail=f"Chat not found: {chat_id}"
        ) from exc


async def _require_owned_chat_ids(
    request: Request,
    mgr: ChatManager,
    workspace,
    chat_ids: list[str],
) -> list[ChatSpec]:
    """批量操作必须在写入前确认所有会话均属于当前用户。"""
    return [
        await _require_writable_chat(request, mgr, workspace, chat_id)
        for chat_id in chat_ids
    ]


async def _require_readable_chat_access(
    request: Request,
    mgr: ChatManager,
    workspace,
    chat_id: str,
):
    """按 PostgreSQL 权限事实源解析可读会话；未授权统一隐藏为 404。"""
    actor = get_actor(request)
    if actor.user_id is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    try:
        conversation_id = UUID(chat_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Chat not found") from exc
    repository = mgr.conversation_repository
    if repository is None:
        raise HTTPException(
            status_code=503,
            detail="conversation_authority_unavailable",
        )
    bound = repository.with_user(actor.user_id)
    access = await bound.get_conversation_for_user(
        conversation_id=conversation_id,
        user_id=actor.user_id,
    )
    if access is None or access.conversation.agent_id != agent_database_id(
        workspace.agent_id
    ):
        raise HTTPException(status_code=404, detail="Chat not found")
    try:
        access = await require_chat_access(
            repository=bound,
            conversation=access.conversation,
            user_id=actor.user_id,
            access=access,
        )
    except ChatAccessDeniedError as exc:
        raise HTTPException(status_code=404, detail="Chat not found") from exc
    return access


async def _require_readable_chat(request: Request, mgr: ChatManager, workspace, chat_id: str):
    access = await _require_readable_chat_access(request, mgr, workspace, chat_id)
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat, access


async def _require_writable_chat(
    request: Request,
    mgr: ChatManager,
    workspace,
    chat_id: str,
) -> ChatSpec:
    """多用户写操作只接受 PostgreSQL owner，Legacy 保持原行为。"""
    if not is_multi_user_enabled():
        return await _require_owned_chat(request, mgr, chat_id)
    chat, access = await _require_readable_chat(request, mgr, workspace, chat_id)
    actor = get_actor(request)
    try:
        await require_chat_access(
            repository=mgr.conversation_repository.with_user(actor.user_id),
            conversation=access.conversation,
            user_id=actor.user_id,
            write=True,
            access=access,
        )
    except ChatAccessDeniedError as exc:
        raise HTTPException(status_code=404, detail="Chat not found") from exc
    return chat


async def _require_owned_conversation(
    request: Request,
    mgr: ChatManager,
    workspace,
    chat_id: str,
):
    """以 PostgreSQL 权限事实源验证当前 Agent 下的会话所有者。"""
    actor = get_actor(request)
    if actor.user_id is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    try:
        conversation_id = UUID(chat_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Chat not found") from exc
    repository = mgr.conversation_repository
    if repository is None:
        raise HTTPException(
            status_code=503,
            detail="conversation_authority_unavailable",
        )
    bound = repository.with_user(actor.user_id)
    conversation = await bound.get_conversation(conversation_id)
    if (
        conversation is None
        or conversation.owner_user_id != actor.user_id
        or conversation.agent_id != agent_database_id(workspace.agent_id)
    ):
        raise HTTPException(status_code=404, detail="Chat not found")
    return bound, conversation, actor


@router.get(
    "/{chat_id}/members",
    response_model=list[ConversationMemberRecord],
)
async def list_conversation_members(
    chat_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    repository, conversation, actor = await _require_owned_conversation(
        request, mgr, workspace, chat_id
    )
    return await repository.list_members(
        conversation_id=conversation.id,
        owner_user_id=actor.user_id,
    )


@router.get(
    "/{chat_id}/share-candidates",
    response_model=list[ShareCandidate],
)
async def list_conversation_share_candidates(
    chat_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    repository, conversation, actor = await _require_owned_conversation(
        request, mgr, workspace, chat_id
    )
    if conversation.private_library_used:
        raise HTTPException(
            status_code=409, detail="conversation_contains_private_knowledge",
        )
    return await repository.list_share_candidates(
        conversation_id=conversation.id,
        owner_user_id=actor.user_id,
    )


@router.post(
    "/{chat_id}/members",
    response_model=ConversationMemberRecord,
)
async def add_conversation_member(
    chat_id: str,
    payload: AddConversationMemberRequest,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    repository, conversation, actor = await _require_owned_conversation(
        request, mgr, workspace, chat_id
    )
    try:
        return await repository.add_viewer(
            conversation_id=conversation.id,
            user_id=payload.user_id,
            granted_by=actor.user_id,
        )
    except ConversationPrivateLibraryError as exc:
        raise HTTPException(
            status_code=409,
            detail="conversation_contains_private_knowledge",
        ) from exc
    except ConversationShareEligibilityError as exc:
        raise HTTPException(
            status_code=409,
            detail="conversation_share_candidate_unavailable",
        ) from exc


@router.delete("/{chat_id}/members/{user_id}", response_model=dict)
async def remove_conversation_member(
    chat_id: str,
    user_id: UUID,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    repository, conversation, actor = await _require_owned_conversation(
        request, mgr, workspace, chat_id
    )
    removed = await repository.remove_viewer(
        conversation_id=conversation.id,
        user_id=user_id,
        owner_user_id=actor.user_id,
    )
    return {"success": True, "removed": removed}


async def _chat_list_item(chat, access, tracker, *, agent_id: str):
    fields = {"status": await tracker.get_status(chat.id), "agent_id": agent_id}
    if access is not None:
        fields.update(access_role=access.access_role, read_only=access.read_only,
                      shared_by=access.shared_by_username)
    return ChatListItem.model_validate(chat.model_dump() | fields)


@router.get("/page", response_model=ChatListPage)
async def list_chat_page(
    request: Request,
    page_size: int = Query(20, ge=1, le=100),
    cursor: str | None = Query(None, max_length=1024),
    search: str = Query("", max_length=200),
    owner_query: str = Query("", max_length=200),
    session_id: str | None = Query(None, max_length=256),
    channel: str | None = Query(None, max_length=100),
    archived: bool | None = Query(False),
    scope: Literal["all", "owned", "shared"] = Query("all"),
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    user_id = None
    if is_multi_user_enabled():
        user_id = get_actor(request).user_id
        if user_id is None:
            raise HTTPException(404, "Chat not found")
    try:
        page = await mgr.list_chat_page(
            user_id=user_id, agent_id=agent_database_id(workspace.agent_id),
            page_size=page_size, cursor=cursor, search=search, owner_query=owner_query,
            channel=channel, archived=archived, scope=scope,
            session_id=session_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, "conversation_authority_unavailable") from exc
    items = [await _chat_list_item(item.chat, item.access, workspace.task_tracker,
                                  agent_id=workspace.agent_id)
             for item in page.items]
    return ChatListPage(items=items, has_more=page.has_more, next_cursor=page.next_cursor)


@router.get("/{chat_id}/spec", response_model=ChatListItem)
async def get_chat_spec(
    chat_id: str, request: Request, mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    if is_multi_user_enabled():
        chat, access = await _require_readable_chat(request, mgr, workspace, chat_id)
    else:
        chat, access = await _require_owned_chat(request, mgr, chat_id), None
    return await _chat_list_item(chat, access, workspace.task_tracker,
                                 agent_id=workspace.agent_id)


@router.get("", response_model=list[ChatListItem])
async def list_chats(
    request: Request,
    user_id: Optional[str] = Query(None, description="Filter by user ID"),
    channel: Optional[str] = Query(None, description="Filter by channel"),
    archived: Optional[bool] = Query(
        None,
        description=(
            "Filter by archived status. "
            "false=active only, true=archived only, "
            "null/omit=all (default)"
        ),
    ),
    scope: Literal["all", "owned", "shared"] = Query(
        "all",
        description="Conversation access scope: all, owned, or shared",
    ),
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """List all chats with optional filters.

    When ``archived`` is omitted, returns all chats (both active and archived).
    Pass ``archived=false`` for active only,
    ``archived=true`` for archived only.
    """
    if is_multi_user_enabled():
        actor = get_actor(request)
        if actor.user_id is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        if user_id is not None:
            _trusted_chat_user_id(request, user_id)
        try:
            accessible = await mgr.list_accessible_chats(
                user_id=UUID(str(actor.user_id)),
                scope=scope,
                channel=channel,
                archived=archived,
                agent_id=agent_database_id(workspace.agent_id),
            )
        except RuntimeError as exc:
            logger.error("Conversation authority unavailable", exc_info=True)
            raise HTTPException(
                status_code=503,
                detail="conversation_authority_unavailable",
            ) from exc
        chats_with_access = accessible
    else:
        if scope == "shared":
            return []
        chats = await mgr.list_chats(
            user_id=user_id,
            channel=channel,
            archived=archived,
        )
        chats_with_access = None
    tracker = workspace.task_tracker
    result = []
    rows = chats_with_access
    source_chats = [row.chat for row in rows] if rows is not None else chats
    for index, spec in enumerate(source_chats):
        access = rows[index].access if rows is not None else None
        result.append(await _chat_list_item(
            spec, access, tracker, agent_id=workspace.agent_id,
        ))
    # Revalidate only after rebuilding the caller's authorized view. A revoked
    # share, renamed chat or changed running status must invalidate the list.
    body = json.dumps(
        [item.model_dump(mode="json") for item in result],
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    etag = 'W/"' + hashlib.sha256(body).hexdigest() + '"'
    headers = {
        "ETag": etag,
        "Cache-Control": "private, no-cache",
        "Vary": "Authorization, Cookie, X-Agent-Id",
    }
    validators = [
        value.strip().removeprefix("W/")
        for value in request.headers.get("if-none-match", "").split(",")
    ]
    if etag.removeprefix("W/") in validators or "*" in validators:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@router.post("", response_model=ChatSpec)
async def create_chat(
    payload: ChatSpec,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
):
    """Create a new chat.

    Server generates chat_id (UUID) automatically.

    Args:
        request: Chat creation request
        mgr: Chat manager dependency

    Returns:
        Created chat spec with UUID
    """
    chat_id = str(uuid4())
    spec = ChatSpec(
        id=chat_id,
        name=payload.name,
        # 新会话不得借用旧会话别名加载其上下文并丢掉知识来源限制。
        session_id=chat_id if is_multi_user_enabled() else payload.session_id,
        user_id=_trusted_chat_user_id(request, payload.user_id),
        channel=payload.channel,
        meta=payload.meta,
    )
    return await mgr.create_chat(spec)


@router.post("/batch-delete", response_model=dict)
async def batch_delete_chats(
    chat_ids: list[str],
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Delete chats by chat IDs.

    Args:
        chat_ids: List of chat IDs
        mgr: Chat manager dependency
    Returns:
        True if deleted, False if failed

    """
    owned_chats = await _require_owned_chat_ids(request, mgr, workspace, chat_ids)
    chats = {chat.id: chat for chat in owned_chats}
    deleted = await mgr.delete_chats(chat_ids=chat_ids)
    if deleted:
        await CHECKPOINT_RUNTIME.delete_session_checkpoints(
            workspace,
            [
                (chat.session_id, chat.user_id, chat.channel)
                for chat_id in chat_ids
                if (chat := chats.get(chat_id)) is not None
            ],
        )
    return {"deleted": deleted}


# ----- Archive endpoints -----


class BatchChatIds(BaseModel):
    """Request body for batch archive/unarchive."""

    chat_ids: list[str] = Field(
        ...,
        max_length=MAX_BATCH_SIZE,
        description="List of chat IDs to process",
    )


@router.post("/actions/batch-archive", response_model=BatchArchiveResult)
async def batch_archive_chats(
    payload: BatchChatIds,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Batch archive chats. Running chats are skipped."""
    await _require_owned_chat_ids(request, mgr, workspace, payload.chat_ids)
    tracker = workspace.task_tracker
    return await mgr.batch_archive(
        chat_ids=payload.chat_ids,
        get_status=tracker.get_status,
    )


@router.post("/actions/batch-unarchive", response_model=BatchArchiveResult)
async def batch_unarchive_chats(
    payload: BatchChatIds,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Batch unarchive chats."""
    await _require_owned_chat_ids(request, mgr, workspace, payload.chat_ids)
    return await mgr.batch_unarchive(chat_ids=payload.chat_ids)


@router.post("/{chat_id}/archive", response_model=ChatSpec)
async def archive_chat(
    chat_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Archive a single chat. Idempotent.

    Returns 409 if the chat is currently running.
    """
    await _require_writable_chat(request, mgr, workspace, chat_id)
    status = await workspace.task_tracker.get_status(chat_id)
    try:
        result = await mgr.archive_chat(chat_id, check_status=status)
    except ValueError as e:
        raise HTTPException(
            status_code=409,
            detail="Chat is currently in progress, cannot archive",
        ) from e
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    return result


@router.post("/{chat_id}/unarchive", response_model=ChatSpec)
async def unarchive_chat(
    chat_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Unarchive a single chat. Idempotent."""
    await _require_writable_chat(request, mgr, workspace, chat_id)
    result = await mgr.unarchive_chat(chat_id)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    return result


@router.get("/{chat_id}/project-dir")
async def get_chat_project_dir(
    chat_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Return the Session override and effective project directory."""
    chat = await _require_owned_chat(request, mgr, chat_id)
    return await _project_directory_response(chat, workspace)


@router.put("/{chat_id}/project-dir")
async def set_chat_project_dir(
    chat_id: str,
    body: ProjectDirectoryUpdate,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Persist a validated Session project directory override."""
    await _require_writable_chat(request, mgr, workspace, chat_id)

    def _resolve_target() -> Path:
        target = Path(body.project_dir).expanduser().resolve()
        if not target.is_dir():
            raise NotADirectoryError(str(target))
        return target

    try:
        target = await asyncio.to_thread(_resolve_target)
    except NotADirectoryError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Project directory is unavailable: {exc}",
        ) from exc
    chat = await mgr.set_project_dir(chat_id, str(target))
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return await _project_directory_response(chat, workspace)


@router.delete("/{chat_id}/project-dir")
async def clear_chat_project_dir(
    chat_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
) -> dict:
    """Clear the override and inherit the Agent default project directory."""
    await _require_writable_chat(request, mgr, workspace, chat_id)
    chat = await mgr.set_project_dir(chat_id, None)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return await _project_directory_response(chat, workspace)


# ----- Existing CRUD endpoints -----


@router.get("/{chat_id}/status", response_model=ChatStatusResponse)
async def get_chat_status(
    chat_id: str,
    request: Request,
    workspace=Depends(get_workspace),
) -> ChatStatusResponse:
    """Return run status without loading and projecting full chat history."""
    if is_multi_user_enabled():
        await _require_readable_chat_access(request, workspace.chat_manager, workspace, chat_id)
    status = await workspace.task_tracker.get_status(chat_id)
    return ChatStatusResponse(status=status)


@router.get("/{chat_id}", response_model=ChatHistory)
async def get_chat(
    chat_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    session: SafeJSONSession = Depends(get_session),
    workspace=Depends(get_workspace),
    page_size: Annotated[int | None, Query(ge=1, le=50)] = None,
    before_sequence: Annotated[int | None, Query(ge=1)] = None,
):
    """Get detailed information about a specific chat by UUID.

    Args:
        request: FastAPI request (for agent context)
        chat_id: Chat UUID
        mgr: Chat manager dependency
        session: SafeJSONSession dependency

    Returns:
        ChatHistory with messages and status (idle/running)

    Raises:
        HTTPException: If chat not found (404)
    """
    access = None
    if is_multi_user_enabled():
        chat_spec, access = await _require_readable_chat(
            request, mgr, workspace, chat_id
        )
        await _require_knowledge_history_access(request, mgr, chat_id)
    else:
        chat_spec = await _require_owned_chat(request, mgr, chat_id)

    status = await workspace.task_tracker.get_status(chat_id)
    use_postgres_history = (
        is_multi_user_enabled()
        and load_cutover_policy().read_uses_postgres(CutoverDomain.MESSAGES)
    )
    if use_postgres_history:
        actor = get_actor(request)
        if actor.user_id is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        has_more, next_before = False, None
        try:
            if page_size is not None:
                (
                    records,
                    has_more,
                    next_before,
                ) = await mgr.conversation_repository.with_user(
                    actor.user_id
                ).list_history_page(
                    UUID(chat_id), page_size=page_size, before_sequence=before_sequence
                )
                from .history import project_history_messages

                messages = await project_history_messages(
                    records,
                    conversation_id=UUID(chat_id),
                    load_payload=getattr(
                        getattr(mgr, "run_persistence", None),
                        "load_event_payload",
                        None,
                    ),
                    tool_output_path=lambda message_id: f"/chats/{chat_id}/messages/{message_id}/tool-output",
                )
            else:
                messages = await _load_postgres_history_messages(
                    manager=mgr,
                    conversation_id=UUID(chat_id),
                    user_id=actor.user_id,
                )
        except RuntimeError as exc:
            raise HTTPException(
                status_code=503,
                detail=str(exc),
            ) from exc
        await _protect_history_files(
            messages, user_id=actor.user_id, access=access, workspace=workspace,
            manager=mgr, conversation_id=UUID(chat_id),
        )
        await _require_knowledge_history_access(request, mgr, chat_id)
        return ChatHistory(
            messages=messages,
            status=status,
            access_role=access.access_role if access else "owner",
            read_only=access.read_only if access else False,
            shared_by=access.shared_by_username if access else None,
            has_more=has_more,
            next_before=next_before,
        )

    state = await session.get_session_state_dict(
        chat_spec.session_id,
        chat_spec.user_id,
        chat_spec.channel,
    )
    backend = workspace.config.backend
    context = ((state.get("agent") or {}).get("state") or {}).get("context")
    if not context and backend != "qwenpaw":
        try:
            await workspace.harness_runtime.hydrate_session(
                backend=backend,
                session_id=chat_spec.session_id,
                user_id=chat_spec.user_id,
                channel=chat_spec.channel,
                settings=dict(workspace.config.backend_settings),
            )
            state = await session.get_session_state_dict(
                chat_spec.session_id,
                chat_spec.user_id,
                chat_spec.channel,
            )
        except Exception:
            logger.debug(
                "Third-party session recovery failed for %s",
                chat_spec.session_id,
                exc_info=True,
            )
    if not state:
        return ChatHistory(
            messages=[],
            status=status,
            access_role=access.access_role if access else "owner",
            read_only=access.read_only if access else False,
            shared_by=access.shared_by_username if access else None,
        )

    agent_raw = state.get("agent", {})
    memories: list[Msg] = []

    state_raw = agent_raw.get("state")
    if isinstance(state_raw, dict):
        try:
            agent_state = AgentState.model_validate(state_raw)
            memories = list(agent_state.context)
        except Exception:
            logger.debug(
                "Failed to parse agent.state, falling back to legacy",
                exc_info=True,
            )

    # Legacy fallback: 1.x ``agent.memory`` format.
    if not memories:
        memory_raw = agent_raw.get("memory", {})
        if memory_raw:
            memories, _summary = parse_legacy_memory_state(memory_raw)

    messages = agentscope_msg_to_message(memories)
    for index, message in enumerate(messages):
        original_id = (message.metadata or {}).get("original_id", "")
        message.id = str(uuid5(NAMESPACE_URL, f"chat:{chat_id}:{original_id}:{index}"))
    if is_multi_user_enabled():
        actor = get_actor(request)
        await _protect_history_files(
            messages, user_id=actor.user_id, access=access, workspace=workspace,
            manager=mgr, conversation_id=UUID(chat_id),
        )
        await _require_knowledge_history_access(request, mgr, chat_id)
    has_more, next_before = False, None
    if page_size is not None:
        from .history import compact_tool_output, page_legacy_messages

        messages, has_more, next_before = page_legacy_messages(
            messages,
            page_size=page_size,
            before_sequence=before_sequence,
        )
        messages = [
            compact_tool_output(
                message,
                path=f"/chats/{chat_id}/messages/{message.id}/tool-output",
            )
            for message in messages
        ]
    return ChatHistory(
        messages=messages,
        status=status,
        access_role=access.access_role if access else "owner",
        read_only=access.read_only if access else False,
        shared_by=access.shared_by_username if access else None,
        has_more=has_more,
        next_before=next_before,
    )


@router.get("/{chat_id}/summary")
async def get_chat_summary(
    chat_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    session: SafeJSONSession = Depends(get_session),
    workspace=Depends(get_workspace),
):
    """用原有会话权限读取轻量消息存在性，避免首次跳转投影整个历史。"""
    if is_multi_user_enabled():
        await _require_readable_chat(request, mgr, workspace, chat_id)
        await _require_knowledge_history_access(request, mgr, chat_id)
        if load_cutover_policy().read_uses_postgres(CutoverDomain.MESSAGES):
            actor = get_actor(request)
            return {
                "has_messages": await mgr.conversation_repository.with_user(
                    actor.user_id
                ).has_messages(UUID(chat_id))
            }
    history = await get_chat(
        chat_id, request, mgr=mgr, session=session, workspace=workspace
    )
    return {"has_messages": bool(history.messages)}


@router.get("/{chat_id}/messages/{message_id}/tool-output", response_model=Message)
async def get_chat_tool_output(
    chat_id: str,
    message_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    session: SafeJSONSession = Depends(get_session),
    workspace=Depends(get_workspace),
    part: Annotated[int, Query(ge=0)] = 0,
):
    """只允许从已授权会话读取有效工具输出，保持原始内容完整。"""
    from .history import TOOL_OUTPUT_TYPES, project_history_messages

    if is_multi_user_enabled() and load_cutover_policy().read_uses_postgres(
        CutoverDomain.MESSAGES
    ):
        _chat, access = await _require_readable_chat(request, mgr, workspace, chat_id)
        await _require_knowledge_history_access(request, mgr, chat_id)
        actor = get_actor(request)
        try:
            conversation_id, record_id = UUID(chat_id), UUID(message_id)
        except ValueError as exc:
            raise HTTPException(404, "Message not found") from exc
        record = await mgr.conversation_repository.with_user(actor.user_id).get_message(
            conversation_id,
            record_id,
        )
        if record is None or record.conversation_id != conversation_id:
            raise HTTPException(404, "Message not found")
        try:
            messages = await project_history_messages(
                [record],
                conversation_id=conversation_id,
                load_payload=getattr(
                    getattr(mgr, "run_persistence", None), "load_event_payload", None
                ),
            )
        except RuntimeError as exc:
            raise HTTPException(503, "conversation_history_unavailable") from exc
        await _protect_history_files(
            messages, user_id=actor.user_id, access=access, workspace=workspace,
            manager=mgr, conversation_id=conversation_id,
        )
        await _require_knowledge_history_access(request, mgr, chat_id)
    else:
        history = await get_chat(
            chat_id, request, mgr=mgr, session=session, workspace=workspace
        )
        messages = [message for message in history.messages if message.id == message_id]
    if 0 <= part < len(messages) and messages[part].type.value in TOOL_OUTPUT_TYPES:
        return messages[part]
    raise HTTPException(404, "Message not found")


@router.put("/{chat_id}", response_model=ChatSpec)
async def update_chat(
    chat_id: str,
    spec: ChatUpdate,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Update an existing chat.

    Args:
        chat_id: Chat UUID
        spec: Partial chat update payload
        mgr: Chat manager dependency

    Returns:
        Updated chat spec

    Raises:
        HTTPException: If chat not found (404)
    """
    await _require_writable_chat(request, mgr, workspace, chat_id)
    updated = await mgr.patch_chat(chat_id, spec)
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    return updated


@router.delete("/{chat_id}", response_model=dict)
async def delete_chat(
    chat_id: str,
    request: Request,
    mgr: ChatManager = Depends(get_chat_manager),
    workspace=Depends(get_workspace),
):
    """Delete a chat by UUID.

    Note: This only deletes the chat spec (UUID mapping).
    JSONSession state is NOT deleted.

    Args:
        chat_id: Chat UUID
        mgr: Chat manager dependency

    Returns:
        True if deleted, False if failed

    Raises:
        HTTPException: If chat not found (404)
    """
    chat = await _require_writable_chat(request, mgr, workspace, chat_id)
    deleted = await mgr.delete_chats(chat_ids=[chat_id])
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail=f"Chat not found: {chat_id}",
        )
    if chat is not None:
        await CHECKPOINT_RUNTIME.delete_session_checkpoints(
            workspace,
            [(chat.session_id, chat.user_id, chat.channel)],
        )
    return {"deleted": True}
