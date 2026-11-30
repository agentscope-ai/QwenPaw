"""本人已登记产物的持久访问与当前 Agent 的产物收集 API。"""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ...access.dependencies import get_actor
from ...artifacts.repository import PostgresArtifactRepository
from ...artifacts.service import (
    KNOWLEDGE_EXPORT_DENIED_MESSAGE, ArtifactExportDenied, ArtifactNotFound, ArtifactService,
)
from ...identity.runtime import get_identity_schema
from ...config import load_config
from ...workspaces.resolver import WorkspaceKind, WorkspaceResolver
from ..agent_context import get_agent_for_request

router = APIRouter(prefix="/console/artifacts", tags=["artifacts"])


class CollectArtifactsRequest(BaseModel):
    conversation_id: UUID | None = None


def _conversation_repository(user_id: UUID):
    from ..chats.repo.postgres_repo import PostgresConversationRepository

    return PostgresConversationRepository(
        schema=get_identity_schema(), request_user_id=user_id,
    )


@router.post("/collect")
async def collect_artifacts(request: Request, payload: CollectArtifactsRequest | None = None):
    """Retry only database-owned sessions in the selected agent's private tree."""
    from ...access.agent_repository import agent_database_id

    service, user_id, agent_key = await _scope(request)
    conversations = await _conversation_repository(user_id).list_conversations(owner_user_id=user_id)
    requested = payload.conversation_id if payload else None
    eligible = [
        item for item in conversations
        if item.owner_user_id == user_id and item.agent_id == agent_database_id(agent_key)
        and (requested is None or item.id == requested)
    ]
    if requested and not eligible:
        raise HTTPException(status_code=404, detail="chat_not_found")
    existing = {
        item.id for item in await service.list_active(owner_user_id=user_id, agent_key=agent_key)
    }
    collected = 0
    failures = []
    for conversation in eligible:
        result = await service.collect_session(
            owner_user_id=user_id, agent_key=agent_key, conversation_id=conversation.id,
        )
        fresh = {item.id for item in result.artifacts} - existing
        collected += len(fresh)
        existing.update(fresh)
        failures.extend({"path": item.path.name if item.path else "", "error": item.error} for item in result.failures)
    return {"collected": collected, "failures": failures}


class ArtifactResponse(BaseModel):
    id: UUID
    relative_path: str
    original_name: str
    media_type: str
    size: int
    sha256: str
    source_tool: str
    conversation_id: UUID | None
    status: str
    created_at: datetime
    deleted_at: datetime | None

    @classmethod
    def from_record(cls, artifact) -> "ArtifactResponse":
        return cls(**{field: getattr(artifact, field) for field in cls.model_fields})


async def _scope(request: Request):
    actor = get_actor(request)
    if actor.user_id is None:
        raise HTTPException(status_code=401, detail="not_authenticated")
    workspace = await get_agent_for_request(request)
    service = ArtifactService(repository=PostgresArtifactRepository(schema=get_identity_schema()))
    return service, actor.user_id, workspace.agent_id


def _owner_scope(request: Request):
    """历史文件归属只由当前身份和持久登记决定，不赋予 Agent 运行权限。"""
    actor = get_actor(request)
    if actor.user_id is None:
        raise HTTPException(status_code=401, detail="not_authenticated")
    service = ArtifactService(repository=PostgresArtifactRepository(schema=get_identity_schema()))
    return service, actor.user_id


def _owner_list_agent_key(request: Request, owner_user_id: UUID) -> str:
    agent_key = getattr(request.state, "agent_id", None) or request.headers.get("X-Agent-Id")
    if not agent_key:
        agent_key = load_config().agents.active_agent or "default"
    try:
        WorkspaceResolver().resolve(
            kind=WorkspaceKind.USER_RUNTIME, resource_id=agent_key,
            actor_user_id=owner_user_id,
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="invalid_agent_id") from exc
    return agent_key


@router.get("", response_model=list[ArtifactResponse])
async def list_artifacts(request: Request) -> list[ArtifactResponse]:
    service, user_id = _owner_scope(request)
    agent_key = _owner_list_agent_key(request, user_id)
    return [ArtifactResponse.from_record(item) for item in await service.list_active(owner_user_id=user_id, agent_key=agent_key)]


@router.api_route("/{artifact_id}/download", methods=["GET", "HEAD"])
async def download_artifact(request: Request, artifact_id: UUID):
    # 稳定 ID 指向用户已拥有的产物，不应再次要求使用生成它的 Agent。
    # 当前 Agent 切换、停用或成员撤权不撤销用户对自己历史文件的所有权。
    service, user_id = _owner_scope(request)
    try:
        artifact, path = await service.download_owned_path(owner_user_id=user_id, artifact_id=artifact_id)
    except ArtifactExportDenied as exc:
        raise HTTPException(403, KNOWLEDGE_EXPORT_DENIED_MESSAGE) from exc
    except ArtifactNotFound as exc:
        raise HTTPException(status_code=404, detail="artifact_not_found") from exc
    async def recheck():
        current = await service._repository.get(owner_user_id=user_id, artifact_id=artifact_id)
        if current is None or current.status != "active":
            return False
        try:
            await service._require_knowledge_access(current, action="export")
            return True
        except ArtifactNotFound:
            return False
    request.state.knowledge_access_recheck = recheck
    return FileResponse(path, filename=artifact.original_name, media_type=artifact.media_type)


@router.delete("/{artifact_id}", response_model=ArtifactResponse)
async def delete_artifact(request: Request, artifact_id: UUID) -> ArtifactResponse:
    service, user_id = _owner_scope(request)
    try:
        artifact = await service.delete_owned(owner_user_id=user_id, artifact_id=artifact_id)
    except ArtifactNotFound as exc:
        raise HTTPException(status_code=404, detail="artifact_not_found") from exc
    return ArtifactResponse.from_record(artifact)
