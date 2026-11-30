"""个人资料的授权管理和接收者受控预览。"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ...identity.runtime import get_identity_schema
from ...knowledge_base.legacy_catalog import KnowledgeVersionUnavailable
from ...knowledge_base.sharing import KnowledgeSharing
from .personal_library import _owner_id

router = APIRouter(prefix="/knowledge-sharing", tags=["knowledge"])


class GrantRequest(BaseModel):
    recipient_user_id: UUID
    allow_download: bool = False


def _service():
    return KnowledgeSharing(get_identity_schema())


@router.get("/candidates")
async def candidates(request: Request, query: str = Query(min_length=2, max_length=128)):
    return await _service().candidates(_owner_id(request), query)


@router.get("/received")
async def received(request: Request):
    return await _service().received(_owner_id(request))


@router.get("/documents/{document_id}/recipients")
async def recipients(request: Request, document_id: UUID):
    return await _service().recipients(_owner_id(request), document_id)


@router.put("/documents/{document_id}/grants")
async def grant(request: Request, document_id: UUID, payload: GrantRequest):
    try:
        return await _service().grant(
            _owner_id(request), document_id, payload.recipient_user_id,
            allow_download=payload.allow_download,
        )
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, "无法分享该资料，请确认文档和接收用户有效。") from exc


@router.delete("/documents/{document_id}/grants/{recipient_id}", status_code=204)
async def revoke(request: Request, document_id: UUID, recipient_id: UUID):
    await _service().revoke(_owner_id(request), document_id, recipient_id)


@router.get("/versions/{version_id}/text")
async def read(request: Request, version_id: UUID, offset: int = Query(0, ge=0), limit: int = Query(65_536, ge=1, le=65_536)):
    try:
        return await _service().read(_owner_id(request), version_id, offset=offset, limit=limit)
    except (ValueError, OSError) as exc:
        raise HTTPException(404, "该知识不可用或授权已收回。") from exc


@router.api_route("/versions/{version_id}/download", methods=["GET", "HEAD"])
async def download(request: Request, version_id: UUID):
    service = _service()
    actor = _owner_id(request)
    try:
        row, path = await service.version(actor, version_id, download=True)
    except (KnowledgeVersionUnavailable, OSError, ValueError) as exc:
        raise HTTPException(404, "该文件不可下载或授权已收回。") from exc
    async def recheck():
        return await service.authorized(actor, version_id, download=True)
    request.state.knowledge_access_recheck = recheck
    return FileResponse(path, filename=row["name"], media_type=row["media_type"], headers={"Cache-Control": "private, no-store"})
