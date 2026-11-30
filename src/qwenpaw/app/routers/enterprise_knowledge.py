# -*- coding: utf-8 -*-
"""管理并查阅企业知识库。"""

from typing import Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ...access.dependencies import get_actor
from ...constant import UPLOAD_MAX_SIZE_MB, WORKING_DIR
from ...identity.runtime import get_identity_schema
from ...knowledge_base.enterprise import (
    EnterpriseKnowledgeError,
    EnterpriseKnowledgeService,
)

router = APIRouter(
    prefix="/enterprise-knowledge", tags=["enterprise-knowledge"]
)


class MembershipAssignment(BaseModel):
    role: Literal["member", "manager"]
    mode: Literal["add", "edit", "restore"] | None = None
    expected_version: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )


class GroupMembershipAssignment(BaseModel):
    expected_version: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )


def _service() -> EnterpriseKnowledgeService:
    return EnterpriseKnowledgeService(
        schema=get_identity_schema(), working_dir=WORKING_DIR
    )


def _actor_id(request: Request) -> UUID:
    actor = get_actor(request)
    if actor.user_id is None:
        raise HTTPException(status_code=401, detail="请先登录。")
    return actor.user_id


def _api_error(exc: EnterpriseKnowledgeError) -> HTTPException:
    if str(exc) == "member_handover_required":
        return HTTPException(
            status_code=409,
            detail="请先完成以下知识库的管理员交接，再删除成员：" + "、".join(exc.space_names),
        )
    responses = {
        "forbidden": (403, "当前账号没有企业知识库操作权限。"),
        "invalid_role": (400, "企业成员角色无效。"),
        "invalid_assignment_mode": (400, "企业成员操作无效。"),
        "member_state_changed": (409, "成员或用户组授权状态已变化，请刷新后重试。"),
        "member_source_unavailable": (409, "此成员已无有效用户组来源，请先恢复组授权或明确新增个人授权。"),
        "group_not_found": (404, "用户组不存在或当前不可访问。"),
        "group_membership_unavailable": (409, "当前数据库尚未启用按用户组授权，请联系管理员完成升级。"),
        "member_not_found": (404, "目标账号不存在或未启用。"),
        "member_record_not_found": (404, "企业成员记录不存在或已删除。"),
        "member_not_removed": (409, "请先移除该企业成员，再删除成员记录。"),
        "member_delete_unavailable": (
            409,
            "当前数据库尚未启用企业成员删除功能，请联系管理员完成升级。",
        ),
        "last_manager": (409, "企业知识库需要保留至少一名有效管理员。"),
        "document_not_found": (404, "企业文档不存在或当前不可访问。"),
        "object_unavailable": (404, "企业文档原件暂不可用。"),
        "invalid_filename": (400, "文件名无效。"),
        "images_not_supported": (
            400,
            "知识库仅保存文档，暂不接收图片。图片仍可在对话中上传和查看。",
        ),
        "file_too_large": (413, "文件超过当前上传大小限制。"),
        "invalid_read_range": (400, "正文读取范围无效。"),
        "version_changed": (409, "待发布版本已变更，请刷新后重新审核。"),
        "version_withdrawn": (409, "该版本已撤回，请提交新版本。"),
        "space_not_found": (404, "知识库不存在或当前不可访问。"),
        "folder_not_found": (404, "目录不存在或当前不可访问。"),
        "text_unavailable": (415, "此文档无法生成文本预览。"),
        "text_too_large": (413, "原件超过文本预览大小上限，可下载查看。"),
    }
    code, detail = responses.get(str(exc), (400, "企业知识库操作失败。"))
    return HTTPException(status_code=code, detail=detail)


@router.get("/membership")
async def get_membership(request: Request):
    return await _service().membership(_actor_id(request))


@router.post("/bootstrap")
async def bootstrap(request: Request):
    actor_id = _actor_id(request)
    service = _service()
    try:
        await service.assign(actor_id, actor_id, "manager", bootstrap=True)
        return await service.membership(actor_id)
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.get("/members")
async def list_members(request: Request):
    try:
        return await _service().members(_actor_id(request))
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.get("/group-grants")
async def list_group_grants(request: Request):
    try:
        return await _service().group_grants(_actor_id(request))
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.put("/group-grants/{group_id}")
async def set_group_grant(
    group_id: UUID, assignment: GroupMembershipAssignment, request: Request
):
    try:
        return await _service().set_group_grant(
            _actor_id(request),
            group_id,
            expected_version=assignment.expected_version,
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.delete("/group-grants/{group_id}", status_code=204)
async def revoke_group_grant(
    group_id: UUID,
    request: Request,
    expected_version: str = Query(pattern=r"^[0-9a-f]{64}$"),
):
    try:
        await _service().revoke_group_grant(
            _actor_id(request), group_id, expected_version=expected_version
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc
    return Response(status_code=204)


@router.put("/members/{user_id}")
async def assign_member(
    user_id: UUID, assignment: MembershipAssignment, request: Request
):
    try:
        await _service().assign(
            _actor_id(request),
            user_id,
            assignment.role,
            mode=assignment.mode,
            expected_version=assignment.expected_version,
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc
    return {"user_id": user_id, "role": assignment.role}


@router.delete("/members/{user_id}", status_code=204)
async def revoke_member(user_id: UUID, request: Request):
    try:
        await _service().assign(_actor_id(request), user_id, None)
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.delete("/members/{user_id}/record", status_code=204)
async def delete_member_record(user_id: UUID, request: Request):
    try:
        await _service().delete_member_record(_actor_id(request), user_id)
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.get("/documents")
async def list_documents(
    request: Request,
    query: str = Query(default="", max_length=256),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
    space_id: UUID | None = None,
    folder_id: UUID | None = None,
):
    try:
        return await _service().list_documents(
            _actor_id(request),
            query=query,
            offset=offset,
            limit=limit,
            space_id=space_id,
            folder_id=folder_id,
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.post("/documents", status_code=201)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    space_id: UUID | None = None,
    folder_id: UUID | None = None,
):
    return await _upload_document(
        request, file, space_id=space_id, folder_id=folder_id
    )


@router.post("/documents/{document_id}/versions", status_code=201)
async def upload_version(
    document_id: UUID, request: Request, file: UploadFile = File(...)
):
    return await _upload_document(request, file, document_id=document_id)


async def _upload_document(
    request: Request,
    file: UploadFile,
    *,
    document_id: UUID | None = None,
    space_id: UUID | None = None,
    folder_id: UUID | None = None,
):
    actor_id = _actor_id(request)
    limit = (
        UPLOAD_MAX_SIZE_MB * 1024 * 1024
        if UPLOAD_MAX_SIZE_MB is not None
        else None
    )
    try:
        return await _service().upload(
            actor_id,
            filename=file.filename or "",
            media_type=file.content_type,
            source=file.file,
            limit=limit,
            document_id=document_id,
            space_id=space_id,
            folder_id=folder_id,
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc
    finally:
        await file.close()


@router.get("/documents/{document_id}")
async def get_document(
    document_id: UUID, request: Request, version_id: UUID | None = None
):
    try:
        return await _service().document(
            _actor_id(request), document_id, version_id=version_id
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.get("/documents/{document_id}/versions")
async def list_versions(document_id: UUID, request: Request):
    try:
        return await _service().versions(_actor_id(request), document_id)
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.post("/documents/{document_id}/publish")
async def publish_document(
    document_id: UUID, request: Request, version_id: UUID | None = None
):
    try:
        return await _service().set_published(
            _actor_id(request),
            document_id,
            published=True,
            expected_version_id=version_id,
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.post("/documents/{document_id}/withdraw")
async def withdraw_document(document_id: UUID, request: Request):
    try:
        return await _service().set_published(
            _actor_id(request), document_id, published=False
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.post(
    "/documents/{document_id}/versions/{version_id}/withdraw", status_code=204
)
async def withdraw_version(
    document_id: UUID, version_id: UUID, request: Request
):
    try:
        await _service().withdraw_version(
            _actor_id(request), document_id, version_id
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc
    return Response(status_code=204)


@router.get("/documents/{document_id}/text")
async def read_document(
    document_id: UUID,
    request: Request,
    version_id: UUID | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=65_536, ge=1, le=65_536),
):
    try:
        return await _service().read(
            _actor_id(request),
            document_id,
            version_id=version_id,
            offset=offset,
            limit=limit,
            published_only=False,
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc


@router.head("/documents/{document_id}/download", include_in_schema=False)
@router.get("/documents/{document_id}/download")
async def download_document(
    document_id: UUID, request: Request, version_id: UUID | None = None
):
    service = _service()
    actor = _actor_id(request)
    try:
        meta, path = await service.resolve_document(
            actor,
            document_id,
            version_id=version_id,
            action="download",
        )
    except EnterpriseKnowledgeError as exc:
        raise _api_error(exc) from exc

    async def recheck():
        try:
            await service._visible_document(
                actor,
                document_id,
                version_id=meta["version_id"],
                action="download",
            )
            return True
        except EnterpriseKnowledgeError:
            return False

    request.state.knowledge_access_recheck = recheck
    return FileResponse(
        path,
        media_type=meta["media_type"],
        filename=meta["name"],
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
