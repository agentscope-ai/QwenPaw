# -*- coding: utf-8 -*-
"""企业知识库、目录、成员与移动操作。"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, StrictBool

from ...identity.runtime import get_identity_schema
from ...knowledge_base.spaces import KnowledgeSpaceError, KnowledgeSpaceService
from .enterprise_knowledge import _actor_id

router = APIRouter(prefix="/knowledge-spaces", tags=["knowledge-spaces"])

Visibility = Literal["enterprise", "restricted"]
PrincipalType = Literal["user", "group"]
SpaceRole = Literal["manager", "editor", "contributor", "viewer"]


class SpacePolicy(BaseModel):
    allow_reference: bool | None = None
    allow_download: bool | None = None
    allow_export: bool | None = None
    allow_reshare: bool | None = None


class SpaceCreate(SpacePolicy):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1024)
    visibility: Visibility = "restricted"
    allow_access_request: bool = False


class SpacePatch(SpacePolicy):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1024)
    visibility: Visibility | None = None
    approve_expansion: bool = False
    allow_access_request: bool | None = None


class FolderCreate(SpacePolicy):
    name: str = Field(min_length=1, max_length=128)
    parent_id: UUID | None = None
    restricted: bool = False


class FolderPatch(SpacePolicy):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    restricted: bool | None = None
    approve_expansion: bool = False


class Membership(BaseModel):
    principal_type: PrincipalType
    principal_id: UUID
    role: SpaceRole


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class MovePreview(BaseModel):
    kind: Literal["document", "folder"]
    id: UUID
    space_id: UUID
    folder_id: UUID | None = None


class MoveRequest(MovePreview):
    revision: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]+$")
    approve_expansion: bool = False


class CreatorPermission(BaseModel):
    enabled: bool
    principal_type: PrincipalType = "user"


class CreationMode(BaseModel):
    creation_mode: Literal["all_members", "selected"]


class AccessRequest(BaseModel):
    reason: str = Field(default="", max_length=1024)


class AccessDecision(BaseModel):
    approved: bool
    role: Literal["viewer", "contributor"] = "viewer"


class ManagerRecovery(BaseModel):
    successor_user_id: UUID
    reason: str = Field(max_length=1024)
    confirmed: StrictBool


def _service() -> KnowledgeSpaceService:
    return KnowledgeSpaceService(schema=get_identity_schema())


async def _respond(operation):
    try:
        return await operation
    except KnowledgeSpaceError as exc:
        status, detail = {
            "forbidden": (403, "当前账号没有此知识库操作权限。"),
            "space_not_found": (404, "知识库不存在或当前不可访问。"),
            "folder_not_found": (404, "目录不存在或当前不可访问。"),
            "document_not_found": (404, "文档不存在或当前不可访问。"),
            "group_not_found": (404, "用户组不存在或当前不可访问。"),
            "group_delete_unavailable": (
                409,
                "当前版本暂未启用删除用户组，请联系管理员完成更新。",
            ),
            "principal_not_found": (404, "成员或用户组不可用。"),
            "invalid_name": (400, "名称为空或包含不可用字符。"),
            "invalid_role": (400, "该目录不支持此成员角色。"),
            "duplicate_name": (409, "此位置已有同名条目。"),
            "invalid_policy": (400, "此设置超出上级安全策略。"),
            "invalid_destination": (400, "无法移动到该目标目录。"),
            "last_admin": (409, "知识库必须保留至少一位有效管理员。"),
            "group_self_grant": (403, "不能给自己加入拥有知识权限的用户组。"),
            "approval_required": (
                409,
                "此次变更将扩大知识访问权限，需要重新确认。",
            ),
            "revision_changed": (
                409,
                "资料位置或访问规则已变化，请重新预演。",
            ),
            "already_has_access": (409, "当前账号已经有此知识库的访问权限。"),
            "request_not_found": (404, "访问申请不存在或当前不可访问。"),
            "request_already_decided": (409, "这条访问申请已经处理。"),
            "invalid_reason": (400, "请填写接管原因。"),
            "recovery_confirmation_required": (400, "请明确确认管理员接管。"),
            "space_recovery_unavailable": (
                409,
                "该知识库目前不可接管，请刷新列表。",
            ),
        }.get(str(exc), (400, "知识库操作失败。"))
        raise HTTPException(status, detail) from exc


@router.get("")
async def list_spaces(request: Request):
    return await _respond(_service().list_spaces(_actor_id(request)))


@router.post("", status_code=201)
async def create_space(payload: SpaceCreate, request: Request):
    return await _respond(
        _service().create_space(
            _actor_id(request), **payload.model_dump(exclude_none=True)
        )
    )


@router.get("/groups")
async def list_groups(request: Request):
    return await _respond(_service().list_groups(_actor_id(request)))


@router.post("/groups", status_code=201)
async def create_group(payload: GroupCreate, request: Request):
    return await _respond(
        _service().create_group(_actor_id(request), payload.name)
    )


@router.get("/groups/{group_id}/members")
async def group_members(group_id: UUID, request: Request):
    return await _respond(
        _service().group_members(_actor_id(request), group_id)
    )


@router.get("/groups/{group_id}/candidates")
async def group_candidates(
    group_id: UUID,
    request: Request,
    query: str = Query(min_length=2, max_length=128),
):
    return await _respond(
        _service().group_candidates(_actor_id(request), group_id, query)
    )


@router.get("/groups/{group_id}")
async def get_group(group_id: UUID, request: Request):
    return await _respond(_service().get_group(_actor_id(request), group_id))


@router.patch("/groups/{group_id}")
async def update_group(group_id: UUID, payload: GroupCreate, request: Request):
    return await _respond(
        _service().update_group(_actor_id(request), group_id, payload.name)
    )


@router.delete("/groups/{group_id}", status_code=204)
async def delete_group(group_id: UUID, request: Request):
    await _respond(_service().delete_group(_actor_id(request), group_id))
    return Response(status_code=204)


@router.put("/groups/{group_id}/members/{user_id}", status_code=204)
@router.delete("/groups/{group_id}/members/{user_id}", status_code=204)
async def set_group_member(group_id: UUID, user_id: UUID, request: Request):
    await _respond(
        _service().set_group_member(
            _actor_id(request),
            group_id,
            user_id,
            enabled=request.method == "PUT",
        )
    )
    return Response(status_code=204)


@router.put("/creators/{user_id}", status_code=204)
async def set_creator_permission(
    user_id: UUID, payload: CreatorPermission, request: Request
):
    await _respond(
        _service().set_creator_permission(
            _actor_id(request),
            user_id,
            payload.enabled,
            principal_type=payload.principal_type,
        )
    )
    return Response(status_code=204)


@router.get("/creators")
async def get_creation_policy(request: Request):
    return await _respond(_service().creator_policy(_actor_id(request)))


@router.put("/creators", status_code=204)
async def set_creation_mode(payload: CreationMode, request: Request):
    await _respond(
        _service().set_creation_mode(_actor_id(request), payload.creation_mode)
    )
    return Response(status_code=204)


@router.post("/move/preview")
async def preview_move(payload: MovePreview, request: Request):
    return await _respond(
        _service().preview_move(_actor_id(request), **payload.model_dump())
    )


@router.post("/move")
async def move(payload: MoveRequest, request: Request):
    return await _respond(
        _service().move(_actor_id(request), **payload.model_dump())
    )


@router.get("/orphaned")
async def list_orphaned_spaces(request: Request):
    return await _respond(_service().list_orphaned_spaces(_actor_id(request)))


@router.get("/{space_id}")
async def get_space(space_id: UUID, request: Request):
    return await _respond(_service().get_space(_actor_id(request), space_id))


@router.patch("/{space_id}")
async def update_space(space_id: UUID, payload: SpacePatch, request: Request):
    return await _respond(
        _service().update_space(
            _actor_id(request),
            space_id,
            payload.model_dump(exclude_none=True),
        )
    )


@router.post("/{space_id}/recover-manager", status_code=204)
async def recover_space_manager(
    space_id: UUID, payload: ManagerRecovery, request: Request
):
    await _respond(
        _service().recover_manager(
            _actor_id(request),
            space_id,
            **payload.model_dump(),
        )
    )
    return Response(status_code=204)


@router.post("/{space_id}/access-requests", status_code=201)
async def request_space_access(
    space_id: UUID, payload: AccessRequest, request: Request
):
    return await _respond(
        _service().request_access(_actor_id(request), space_id, payload.reason)
    )


@router.get("/{space_id}/access-requests")
async def list_access_requests(space_id: UUID, request: Request):
    return await _respond(
        _service().access_requests(_actor_id(request), space_id)
    )


@router.post("/{space_id}/access-requests/{request_id}/decision")
async def decide_access_request(
    space_id: UUID, request_id: UUID, payload: AccessDecision, request: Request
):
    return await _respond(
        _service().decide_access(
            _actor_id(request),
            space_id,
            request_id,
            **payload.model_dump(),
        )
    )


@router.get("/{space_id}/folders")
async def list_folders(space_id: UUID, request: Request):
    return await _respond(
        _service().list_folders(_actor_id(request), space_id)
    )


@router.post("/{space_id}/folders", status_code=201)
async def create_folder(
    space_id: UUID, payload: FolderCreate, request: Request
):
    return await _respond(
        _service().create_folder(
            _actor_id(request),
            space_id,
            **payload.model_dump(exclude_unset=True),
        )
    )


@router.patch("/{space_id}/folders/{folder_id}")
async def update_folder(
    space_id: UUID, folder_id: UUID, payload: FolderPatch, request: Request
):
    return await _respond(
        _service().update_folder(
            _actor_id(request),
            space_id,
            folder_id,
            payload.model_dump(exclude_unset=True),
        )
    )


@router.get("/{space_id}/members")
@router.get("/{space_id}/folders/{folder_id}/members")
async def members(
    space_id: UUID, request: Request, folder_id: UUID | None = None
):
    return await _respond(
        _service().members(_actor_id(request), space_id, folder_id)
    )


@router.get("/{space_id}/member-candidates")
async def member_candidates(
    space_id: UUID, request: Request, query: str = Query("", max_length=128)
):
    return await _respond(
        _service().member_candidates(_actor_id(request), space_id, query)
    )


@router.put("/{space_id}/members", status_code=204)
@router.put("/{space_id}/folders/{folder_id}/members", status_code=204)
async def grant_member(
    space_id: UUID,
    payload: Membership,
    request: Request,
    folder_id: UUID | None = None,
):
    await _respond(
        _service().set_member(
            _actor_id(request),
            space_id,
            folder_id,
            **payload.model_dump(),
        )
    )
    return Response(status_code=204)


@router.delete(
    "/{space_id}/members/{principal_type}/{principal_id}", status_code=204
)
@router.delete(
    "/{space_id}/folders/{folder_id}/members/{principal_type}/{principal_id}",
    status_code=204,
)
async def revoke_member(
    space_id: UUID,
    principal_type: PrincipalType,
    principal_id: UUID,
    request: Request,
    folder_id: UUID | None = None,
):
    await _respond(
        _service().set_member(
            _actor_id(request),
            space_id,
            folder_id,
            principal_type,
            principal_id,
            role=None,
        )
    )
    return Response(status_code=204)
