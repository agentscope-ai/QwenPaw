"""解析本人内容的导航作用域；不授予智能体运行或配置权限。"""

from fastapi import HTTPException, Request

from ..access.dependencies import get_actor
from ..config import load_config
from ..constant import WORKING_DIR
from ..workspaces.resolver import WorkspaceKind, WorkspaceResolver


def owner_agent_key(request: Request) -> str:
    """验证导航中的 Agent key；所有内容仍须由仓储核验当前用户归属。"""
    actor = get_actor(request)
    if actor.user_id is None:
        raise HTTPException(401, "not_authenticated")
    scoped = request.path_params.get("agentId")
    selected = request.headers.get("X-Agent-Id")
    if scoped and selected and scoped != selected:
        raise HTTPException(400, "agent_scope_mismatch")
    agent_key = scoped or getattr(request.state, "agent_id", None) or selected
    if not agent_key:
        agent_key = load_config().agents.active_agent or "default"
    try:
        WorkspaceResolver().resolve(
            kind=WorkspaceKind.USER_RUNTIME,
            resource_id=agent_key,
            actor_user_id=actor.user_id,
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, "invalid_agent_id") from exc
    return agent_key


async def require_runtime_file_export(
    request: Request, target, *, working_dir=None
):
    """旧工作文件出口仍校验能识别的产物来源。"""
    from ..artifacts.repository import PostgresArtifactRepository
    from ..artifacts.service import (
        KNOWLEDGE_EXPORT_DENIED_MESSAGE,
        ArtifactExportDenied,
        ArtifactNotFound,
        ArtifactService,
    )
    from ..identity.runtime import get_identity_schema, is_multi_user_enabled

    if not is_multi_user_enabled():
        return
    working_dir = working_dir or WORKING_DIR
    actor = get_actor(request)
    if actor.user_id is None:
        raise HTTPException(401, "not_authenticated")
    user_root = working_dir.resolve() / "user_workspaces" / str(actor.user_id)
    try:
        relative = target.relative_to(user_root)
    except ValueError:
        return
    if len(relative.parts) < 2:
        return
    agent_key = relative.parts[0]
    service = ArtifactService(
        repository=PostgresArtifactRepository(schema=get_identity_schema()),
        working_dir=working_dir,
    )
    try:
        origins = await service.runtime_source_origins(
            actor.user_id, agent_key, user_root / agent_key, target
        )
        if origins:
            await service.require_origin_access(
                actor.user_id, origins, action="export"
            )
        else:
            await service.require_workspace_export(actor.user_id, agent_key)
    except ArtifactExportDenied as exc:
        raise HTTPException(403, KNOWLEDGE_EXPORT_DENIED_MESSAGE) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "artifact_not_found") from exc

    async def recheck():
        try:
            if origins:
                await service.require_origin_access(
                    actor.user_id, origins, action="export"
                )
            else:
                await service.require_workspace_export(
                    actor.user_id, agent_key
                )
            return True
        except ArtifactNotFound:
            return False

    request.state.knowledge_access_recheck = recheck


async def require_runtime_archive_export(
    request: Request, workspace_dir, agent_key: str
):
    """有受限来源时拒绝完整工作区打包。"""
    from ..artifacts.repository import PostgresArtifactRepository
    from ..artifacts.service import ArtifactNotFound, ArtifactService
    from ..identity.runtime import get_identity_schema, is_multi_user_enabled

    if not is_multi_user_enabled():
        return
    actor = get_actor(request)
    if actor.user_id is None:
        raise HTTPException(401, "not_authenticated")
    user_root = WORKING_DIR.resolve() / "user_workspaces" / str(actor.user_id)
    if not workspace_dir.resolve().is_relative_to(user_root):
        return
    service = ArtifactService(
        repository=PostgresArtifactRepository(schema=get_identity_schema())
    )

    async def recheck():
        try:
            await service.require_workspace_export(actor.user_id, agent_key)
            return True
        except ArtifactNotFound:
            return False

    if not await recheck():
        raise HTTPException(
            403, "工作区包含受限来源内容，请单独导出已授权资料。"
        )
    request.state.knowledge_access_recheck = recheck
