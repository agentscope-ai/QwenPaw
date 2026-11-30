# -*- coding: utf-8 -*-
"""当前认证用户的个人知识库，以及旧版智能体范围接口。"""

from __future__ import annotations

from datetime import datetime
import sqlite3
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ...access.dependencies import get_actor
from ...artifacts.service import KNOWLEDGE_EXPORT_DENIED_MESSAGE
from ...identity.runtime import get_identity_schema
from ...personal_library.repository import PostgresPersonalLibraryRepository
from ...personal_library.service import (
    PersonalLibraryConflict,
    PersonalLibraryNotFound,
    PersonalLibrarySourceDenied,
    PersonalLibraryService,
    PersonalLibraryUploadTooLarge,
)
from ..agent_context import get_agent_for_request
from ..owned_content import owner_agent_key

router = APIRouter(prefix="/console/personal-library", tags=["personal-library"])


class PersonalLibraryDocumentResponse(BaseModel):
    id: UUID
    relative_path: str
    name: str
    media_type: str
    size: int
    sha256: str
    created_at: datetime
    updated_at: datetime
    source_kind: Literal["uploaded", "generated", "unknown"] = "unknown"
    source_agent_key: str | None = None
    source_conversation_id: UUID | None = None
    version_id: UUID | None = None
    folder_id: UUID | None = None


class PersonalLibraryDocumentContentResponse(PersonalLibraryDocumentResponse):
    content: str
    offset: int
    next_offset: int | None
    truncated: bool


class CreateTextDocument(BaseModel):
    path: str = Field(min_length=1)
    content: str
    overwrite: bool = False


class PersonalLibraryPage(BaseModel):
    items: list[PersonalLibraryDocumentResponse]
    total: int


class MoveDocument(BaseModel):
    destination_path: str = Field(min_length=1, max_length=1024)
    expected_updated_at: datetime


class LibraryIndexStatusResponse(BaseModel):
    document_id: UUID
    status: Literal["pending", "ready", "partial", "empty", "unsupported", "too_large", "failed", "missing", "unavailable"]
    indexed_characters: int
    updated_at: datetime | None


class RebuildLibraryIndex(BaseModel):
    document_ids: list[UUID] = Field(min_length=1, max_length=10)


class AttachmentImport(BaseModel):
    attachment_id: UUID
    destination_path: str = Field(min_length=1)
    overwrite: bool = False


class RuntimeFileImport(BaseModel):
    source_path: str = Field(min_length=1)
    destination_path: str = Field(min_length=1)
    overwrite: bool = False


def _get_service() -> PersonalLibraryService:
    return PersonalLibraryService(
        repository=PostgresPersonalLibraryRepository(schema=get_identity_schema()),
    )


def _owner_id(request: Request) -> UUID:
    if request.headers.get("X-Agent-Governance") is not None:
        raise HTTPException(status_code=403, detail="forbidden")
    user_id = get_actor(request).user_id
    if user_id is None:
        raise HTTPException(status_code=401, detail="not_authenticated")
    return user_id


def _legacy_scope(request: Request) -> str | None:
    # 只有显式的旧 Agent 路由保留原来的作用域，当前导航不决定资料归属。
    if request.path_params.get("agentId") is None:
        return None
    return owner_agent_key(request)


def _document_response(document) -> PersonalLibraryDocumentResponse:
    return PersonalLibraryDocumentResponse(
        id=document.id,
        relative_path=document.relative_path,
        name=document.name,
        media_type=document.media_type,
        size=document.size,
        sha256=document.sha256,
        created_at=document.created_at,
        updated_at=document.updated_at,
        source_kind=document.source_kind,
        source_agent_key=document.source_agent_key,
        source_conversation_id=document.source_conversation_id,
        version_id=document.version_id,
        folder_id=document.folder_id,
    )


@router.get("/index", response_model=list[LibraryIndexStatusResponse])
async def index_status(request: Request):
    return await _get_service().index_status(
        owner_user_id=_owner_id(request), agent_key=_legacy_scope(request),
    )


@router.post("/index/rebuild", response_model=list[LibraryIndexStatusResponse])
async def rebuild_index(request: Request, payload: RebuildLibraryIndex):
    try:
        return await _get_service().rebuild_index(
            owner_user_id=_owner_id(request), agent_key=_legacy_scope(request),
            document_ids=payload.document_ids,
        )
    except PersonalLibraryNotFound as exc:
        raise HTTPException(status_code=404, detail="library_document_not_found") from exc
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise HTTPException(status_code=503, detail="library_index_rebuild_failed") from exc


@router.post(
    "/documents/text",
    response_model=PersonalLibraryDocumentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_text_document(
    request: Request,
    payload: CreateTextDocument,
) -> PersonalLibraryDocumentResponse:
    try:
        document = await _get_service().create_text(
            owner_user_id=_owner_id(request),
            relative_path=payload.path,
            content=payload.content,
            overwrite=payload.overwrite,
            agent_key=_legacy_scope(request),
        )
    except PersonalLibraryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _document_response(document)


@router.post(
    "/documents/upload",
    response_model=PersonalLibraryDocumentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document(
    request: Request,
    file: UploadFile = File(..., description="File to store in the personal library"),
    folder_id: Annotated[UUID | None, Form()] = None,
) -> PersonalLibraryDocumentResponse:
    """上传一个文件到当前认证用户的个人资料库。"""
    from ...constant import UPLOAD_MAX_SIZE_MB

    max_bytes = (
        UPLOAD_MAX_SIZE_MB * 1024 * 1024 if UPLOAD_MAX_SIZE_MB is not None else None
    )
    owner_user_id = _owner_id(request)
    try:
        if max_bytes is not None and file.size is not None and file.size > max_bytes:
            raise PersonalLibraryUploadTooLarge(file.size)
        document = await _get_service().save_upload(
            owner_user_id=owner_user_id,
            filename=file.filename or "file",
            content=file.file,
            media_type=file.content_type or "application/octet-stream",
            agent_key=_legacy_scope(request),
            max_bytes=max_bytes,
            **({"folder_id": folder_id} if folder_id is not None else {}),
        )
    except PersonalLibraryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PersonalLibraryUploadTooLarge as exc:
        raise HTTPException(
            status_code=400,
            detail=(
                f"File too large ({exc.size // (1024 * 1024)} MB). "
                f"Maximum is {UPLOAD_MAX_SIZE_MB} MB."
            ),
        ) from exc
    except PersonalLibraryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _document_response(document)


@router.get("/documents", response_model=list[PersonalLibraryDocumentResponse])
async def list_documents(
    request: Request,
    path: str = Query(""),
) -> list[PersonalLibraryDocumentResponse]:
    try:
        documents = await _get_service().list_directory(
            owner_user_id=_owner_id(request),
            path=path,
            agent_key=_legacy_scope(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return [_document_response(document) for document in documents]


@router.get("/documents/page", response_model=PersonalLibraryPage)
async def list_documents_page(
    request: Request,
    query: str = Query("", max_length=256),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    source_kind: Literal["uploaded", "generated", "unknown"] | None = None,
    folder_id: UUID | None = None,
    root_only: bool = False,
    file_type: Literal["pdf", "word", "presentation", "spreadsheet", "text", "other"] | None = None,
) -> PersonalLibraryPage:
    if folder_id is not None and root_only:
        raise HTTPException(status_code=400, detail="conflicting_folder_filter")
    folder_filter = {}
    if folder_id is not None:
        folder_filter["folder_id"] = folder_id
    elif root_only:
        folder_filter["root_only"] = True
    if file_type is not None:
        folder_filter["file_type"] = file_type
    documents, total = await _get_service().list_page(
        owner_user_id=_owner_id(request), agent_key=_legacy_scope(request),
        query=query, offset=offset, limit=limit,
        source_kind=source_kind,
        **folder_filter,
    )
    return PersonalLibraryPage(items=[_document_response(doc) for doc in documents], total=total)


@router.get("/documents/{document_id}", response_model=PersonalLibraryDocumentResponse)
async def document_metadata(request: Request, document_id: UUID):
    try:
        document = await _get_service().metadata(
            _owner_id(request), document_id, _legacy_scope(request),
        )
    except PersonalLibraryNotFound as exc:
        raise HTTPException(404, "library_document_not_found") from exc
    return _document_response(document)


@router.patch("/documents/{document_id}", response_model=PersonalLibraryDocumentResponse)
async def move_document(request: Request, document_id: UUID, payload: MoveDocument):
    try:
        document = await _get_service().move(
            owner_user_id=_owner_id(request), agent_key=_legacy_scope(request),
            document_id=document_id, destination_path=payload.destination_path,
            expected_updated_at=payload.expected_updated_at,
        )
    except (PersonalLibraryNotFound, PersonalLibraryConflict, ValueError) as exc:
        raise _source_error(exc) from exc
    return _document_response(document)


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    request: Request, document_id: UUID,
    expected_updated_at: datetime = Query(...),
):
    try:
        await _get_service().delete(
            owner_user_id=_owner_id(request), agent_key=_legacy_scope(request),
            document_id=document_id, expected_updated_at=expected_updated_at,
        )
    except (PersonalLibraryNotFound, PersonalLibraryConflict, ValueError) as exc:
        raise _source_error(exc) from exc


@router.get(
    "/documents/{document_id}/text",
    response_model=PersonalLibraryDocumentContentResponse,
)
async def read_text_document(
    request: Request,
    document_id: UUID,
    offset: int = Query(0, ge=0),
    limit: int = Query(65_536, ge=1, le=65_536),
    version_id: UUID | None = None,
) -> PersonalLibraryDocumentContentResponse:
    try:
        if version_id is not None:
            return await _read_version(request, document_id, version_id, offset, limit)
        result = await _get_service().read_owned_text(
            owner_user_id=_owner_id(request),
            document_id=document_id,
            offset=offset,
            limit=limit,
            expected_agent_key=_legacy_scope(request),
        )
    except PersonalLibraryNotFound as exc:
        raise HTTPException(status_code=404, detail="library_document_not_found") from exc


    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response = _document_response(result.document)
    return PersonalLibraryDocumentContentResponse(
        **response.model_dump(),
        content=result.content,
        offset=result.offset,
        next_offset=result.next_offset,
        truncated=result.truncated,
    )


@router.get("/documents/{document_id}/versions")
async def document_versions(request: Request, document_id: UUID):
    owner = _owner_id(request)
    service = _get_service()
    try:
        document = await service.metadata(owner, document_id, _legacy_scope(request))
    except PersonalLibraryNotFound as exc:
        raise HTTPException(status_code=404, detail="library_document_not_found") from exc
    repository = service._repository
    if not hasattr(repository, "list_versions"):
        return []
    return await repository.list_versions(owner_user_id=owner, document_id=document.id)


@router.api_route("/documents/{document_id}/download", methods=["GET", "HEAD"], response_class=FileResponse)
async def download_document(
    request: Request,
    document_id: UUID,
    version_id: UUID | None = None,
) -> FileResponse:
    """按稳定 ID 下载本人原始资料，导航或 Agent 状态不改变所有权。"""
    owner = _owner_id(request)
    service = _get_service()
    async def recheck():
        document = await service._repository.get_owned_document(
            owner_user_id=owner, document_id=document_id,
        )
        if document is None:
            resolver = getattr(service._repository, "document_for_version", None)
            document = await resolver(owner, document_id) if resolver else None
        if document is None:
            return False
        try:
            await service._require_source_access(document, action="export")
            return True
        except PersonalLibraryNotFound:
            return False
    try:
        if version_id is not None:
            snapshot = await _version(request, document_id, version_id, action="export")
            path, name, media_type = snapshot.path, snapshot.name, snapshot.media_type
        else:
            document, path, media_type = await service.resolve_owned_download(
                owner_user_id=owner,
                document_id=document_id,
                expected_agent_key=_legacy_scope(request),
            )
            name = document.name
    except PersonalLibraryNotFound as exc:
        if str(exc) == "knowledge_source_export_denied":
            raise HTTPException(403, KNOWLEDGE_EXPORT_DENIED_MESSAGE) from exc
        raise HTTPException(
            status_code=404,
            detail="library_document_not_found",
        ) from exc
    request.state.knowledge_access_recheck = recheck
    return FileResponse(
        path=path,
        filename=name,
        media_type=media_type,
        headers={"Cache-Control": "private, no-store"},
    )


async def _version(request: Request, document_id: UUID, version_id: UUID, *, action="reference"):
    service = _get_service()
    owner = _owner_id(request)
    document = await service._owned_document(owner, document_id, _legacy_scope(request))
    await service._require_source_access(document, action=action)
    try:
        snapshot = await service._repository.get_version_snapshot(
            owner_user_id=owner, document_id=document_id, version_id=version_id,
        )
        if snapshot is None:
            raise ValueError("version_unavailable")
        return snapshot
    except ValueError as exc:
        raise HTTPException(404, "资料版本不可用。") from exc


async def _read_version(request, document_id, version_id, offset, limit):
    from ...personal_library.content_extractor import extract_searchable_text
    from ...utils.io_utils import run_sync_io

    snapshot = await _version(request, document_id, version_id)
    content = await run_sync_io(
        extract_searchable_text, snapshot.path, filename=snapshot.name, max_characters=8_000_000,
    )
    service = _get_service()
    document = await service._owned_document(_owner_id(request), document_id, _legacy_scope(request))
    await service._require_source_access(document)
    encoded = content.encode("utf-8")
    start = min(offset, len(encoded))
    while start < len(encoded) and encoded[start] & 0xC0 == 0x80:
        start += 1
    excerpt = encoded[start:start+limit].decode("utf-8", errors="ignore")
    end = start + len(excerpt.encode("utf-8"))
    return PersonalLibraryDocumentContentResponse(
        id=snapshot.document_id, relative_path=snapshot.relative_path,
        name=snapshot.name, media_type=snapshot.media_type, size=snapshot.size,
        sha256=snapshot.sha256, created_at=snapshot.created_at, updated_at=snapshot.created_at,
        folder_id=document.folder_id, version_id=snapshot.id,
        content=excerpt, offset=start, next_offset=end if end < len(encoded) else None,
        truncated=end < len(encoded),
    )


def _source_error(exc: Exception) -> HTTPException:
    if str(exc) == "knowledge_source_export_denied":
        return HTTPException(403, KNOWLEDGE_EXPORT_DENIED_MESSAGE)
    if str(exc) in {"ambiguous_knowledge_source", "library_source_conflict"}:
        return HTTPException(409, "来源授权无法合并，请用单独的文档保留来源。")
    if isinstance(exc, PersonalLibraryNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, PersonalLibraryConflict):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@router.post("/imports/attachment", response_model=PersonalLibraryDocumentResponse)
async def import_attachment(
    request: Request,
    payload: AttachmentImport,
) -> PersonalLibraryDocumentResponse:
    """从已验证的源智能体复制当前用户的附件到个人知识库。"""
    owner_user_id = _owner_id(request)
    workspace = await get_agent_for_request(request)
    repository = workspace.chat_manager.conversation_repository
    if repository is None:
        raise HTTPException(status_code=503, detail="attachment_storage_unavailable")
    try:
        document = await _get_service().copy_from_attachment(
            owner_user_id=owner_user_id,
            attachment_id=payload.attachment_id,
            destination_path=payload.destination_path,
            overwrite=payload.overwrite,
            attachment_repository=repository.with_user(owner_user_id),
            agent_key=workspace.agent_id,
            owner_wide=request.path_params.get("agentId") is None,
        )
    except (PersonalLibraryConflict, PersonalLibraryNotFound, PersonalLibrarySourceDenied) as exc:
        raise _source_error(exc) from exc
    return _document_response(document)


async def _import_runtime_source(
    request: Request,
    payload: RuntimeFileImport,
    *,
    artifact_only: bool,
) -> PersonalLibraryDocumentResponse:
    owner_user_id = _owner_id(request)
    workspace = await get_agent_for_request(request)
    try:
        service = _get_service()
        method = service.copy_from_artifact if artifact_only else service.copy_from_runtime_file
        document = await method(
            owner_user_id=owner_user_id,
            agent_id=workspace.agent_id,
            source_path=payload.source_path,
            destination_path=payload.destination_path,
            overwrite=payload.overwrite,
            owner_wide=request.path_params.get("agentId") is None,
        )
    except (PersonalLibraryConflict, PersonalLibraryNotFound, PersonalLibrarySourceDenied) as exc:
        raise _source_error(exc) from exc
    return _document_response(document)


@router.post("/imports/runtime-file", response_model=PersonalLibraryDocumentResponse)
async def import_runtime_file(
    request: Request,
    payload: RuntimeFileImport,
) -> PersonalLibraryDocumentResponse:
    return await _import_runtime_source(request, payload, artifact_only=False)


@router.post("/imports/artifact", response_model=PersonalLibraryDocumentResponse)
async def import_artifact(
    request: Request,
    payload: RuntimeFileImport,
) -> PersonalLibraryDocumentResponse:
    return await _import_runtime_source(request, payload, artifact_only=True)
