"""当前认证用户的个人知识目录 API。"""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ...identity.runtime import get_identity_schema
from ...personal_library.tree import (
    PersonalKnowledgeTree,
    PersonalKnowledgeTreeError,
)
from .personal_library import _owner_id

router = APIRouter(prefix="/personal-knowledge-folders", tags=["knowledge"])


class Folder(BaseModel):
    id: UUID
    parent_id: UUID | None
    name: str
    created_at: datetime
    updated_at: datetime


class FolderList(BaseModel):
    items: list[Folder]


class FolderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    parent_id: UUID | None = None


class FolderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    parent_id: UUID | None = None


class DocumentMove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder_id: UUID | None


class DocumentFolder(BaseModel):
    id: UUID
    folder_id: UUID | None


def _service() -> PersonalKnowledgeTree:
    return PersonalKnowledgeTree(get_identity_schema())


def _http_error(error: PersonalKnowledgeTreeError) -> HTTPException:
    code = str(error)
    status_code = {
        "folder_not_found": 404,
        "library_document_not_found": 404,
        "folder_name_conflict": 409,
        "folder_cycle": 409,
    }.get(code, 400)
    return HTTPException(status_code=status_code, detail=code)


@router.get("", response_model=FolderList)
async def list_folders(request: Request):
    return await _service().list(_owner_id(request))


@router.post("", response_model=Folder, status_code=201)
async def create_folder(request: Request, body: FolderCreate):
    try:
        return await _service().create(
            _owner_id(request), body.name, body.parent_id
        )
    except PersonalKnowledgeTreeError as error:
        raise _http_error(error) from error


@router.patch("/{folder_id}", response_model=Folder)
async def update_folder(request: Request, folder_id: UUID, body: FolderUpdate):
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is None:
        raise HTTPException(status_code=400, detail="invalid_folder_name")
    try:
        return await _service().update(_owner_id(request), folder_id, changes)
    except PersonalKnowledgeTreeError as error:
        raise _http_error(error) from error


@router.put("/documents/{document_id}", response_model=DocumentFolder)
async def move_document(
    request: Request, document_id: UUID, body: DocumentMove
):
    try:
        return await _service().move_document(
            _owner_id(request), document_id, body.folder_id
        )
    except PersonalKnowledgeTreeError as error:
        raise _http_error(error) from error
