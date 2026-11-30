# -*- coding: utf-8 -*-
"""个人资料库的文件一致性服务。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import os
import re
import secrets
import sqlite3
import tempfile
import unicodedata
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import UUID, uuid4, uuid5

from ..app.chats.repo.conversation import AttachmentRecord
from ..knowledge_base.file_policy import IMAGE_UPLOAD_MESSAGE, is_image_document
from ..knowledge_base.legacy_storage import (
    LibraryFingerprintMismatch,
    UnsafeLibrarySource,
    library_copies,
    resolve_legacy_source,
    verify_bytes,
)
from ..access.agent_repository import agent_database_id
from ..constant import WORKING_DIR
from ..services.workspace_files import (
    InvalidWorkspacePath,
    resolve_workspace_path,
)
from ..utils.io_utils import get_path_lock, run_sync_io
from ..workspaces.layout import ARTIFACTS_DIRECTORY, LEGACY_ARTIFACTS_DIRECTORY
from ..workspaces.resolver import WorkspaceKind, WorkspaceResolver
from .models import (
    PERSONAL_LIBRARY_SCOPE,
    PersonalLibraryDocument,
    PersonalLibraryDocumentContent,
)
from .paths import PersonalLibraryPathDenied, PersonalLibraryPathResolver
from .content_extractor import (
    SEARCHABLE_EXTENSIONS,
    DocumentExtractionError,
    extract_searchable_text,
)
from .search_index import INDEX_VERSION, MAX_INDEXED_CHARACTERS, PersonalLibrarySearchIndex, build_search_index
from .derived_index import LibraryIndexStore
from .deletion_queue import LibraryDeletionQueue

MAX_INDEX_FILE_BYTES = 128 * 1024 * 1024
logger = logging.getLogger(__name__)

_MAX_SEARCH_QUERY_LENGTH = 256


class PersonalLibraryNotFound(FileNotFoundError):
    """当前用户无权访问资料，或资料不存在。"""


class PersonalLibraryConflict(RuntimeError):
    """资料目标路径已存在且用户未确认覆盖。"""


class PersonalLibraryUploadTooLarge(ValueError):
    """读取到的上传字节数超过配置上限。"""

    def __init__(self, size: int) -> None:
        self.size = size
        super().__init__("library_upload_too_large")


class PersonalLibraryIndexUnavailable(ValueError):
    """可重建索引故障，不表示原始资料丢失。"""


class PersonalLibrarySourceDenied(ValueError):
    """资料库导入来源不属于当前用户，或不在允许根目录内。"""


class PersonalLibraryRepository(Protocol):
    """文件服务所需的最小元数据仓储契约。"""

    async def get_owned_document(
        self, *, owner_user_id: UUID, document_id: UUID,
    ) -> PersonalLibraryDocument | None: ...

    async def get_document(
        self,
        *,
        owner_user_id: UUID,
        agent_id: UUID,
        document_id: UUID,
    ) -> PersonalLibraryDocument | None: ...

    async def get_by_path(
        self,
        *,
        owner_user_id: UUID,
        agent_id: UUID,
        relative_path: str,
    ) -> PersonalLibraryDocument | None: ...

    async def save_document(
        self,
        document: PersonalLibraryDocument,
    ) -> PersonalLibraryDocument: ...

    async def list_documents(
        self,
        *,
        owner_user_id: UUID,
        agent_id: UUID | None,
    ) -> list[PersonalLibraryDocument]: ...

    async def delete_document(
        self,
        *,
        owner_user_id: UUID,
        agent_id: UUID,
        document_id: UUID,
    ) -> bool: ...

    async def list_documents_page(
        self, *, owner_user_id: UUID, agent_id: UUID | None, query: str,
        offset: int, limit: int, source_kind: str | None = None,
        folder_id: UUID | None = None, root_only: bool = False,
        file_type: str | None = None,
    ) -> tuple[list[PersonalLibraryDocument], int]: ...

    async def folder_exists(self, *, owner_user_id: UUID, folder_id: UUID) -> bool: ...


class AttachmentRepository(Protocol):
    """导入附件时所需的最小对话仓储契约。"""

    async def get_attachment(
        self,
        *,
        attachment_id: UUID,
        owner_user_id: UUID,
    ) -> AttachmentRecord | None: ...


@dataclass(frozen=True, slots=True)
class PersonalLibrarySearchHit:
    document: PersonalLibraryDocument
    excerpt: str
    score: int
    match_source: str = "content"
    matched_terms: tuple[str, ...] = ()
    offset: int = 0
    knowledge_dependency: dict[str, str] | None = None


class PersonalLibraryService:
    """协调资料文件系统与用户归属元数据。"""

    def __init__(
        self,
        *,
        repository: PersonalLibraryRepository,
        attachment_repository: AttachmentRepository | None = None,
        working_dir: Path = WORKING_DIR,
        enterprise_only: bool = False,
    ) -> None:
        self._repository = repository
        self.enterprise_only = enterprise_only
        self._working_dir = Path(working_dir)
        self._paths = PersonalLibraryPathResolver(working_dir=self._working_dir)
        self._attachment_repository = attachment_repository
        self._snapshots: dict[UUID, Path] = {}
        self._document_versions: dict[UUID, UUID] = {}
        self._snapshot_unavailable: set[UUID] = set()
        self._durable_indexing = getattr(repository, "durable_indexing", False)
        self._deletions = LibraryDeletionQueue(self._working_dir)

    async def _document_path(self, document: PersonalLibraryDocument, *, action: str = "reference") -> Path:
        self._snapshots.pop(document.id, None)
        self._snapshot_unavailable.discard(document.id)
        try:
            await self._require_source_access(document, action=action)
        except PersonalLibraryNotFound:
            self._snapshot_unavailable.add(document.id)
            raise
        resolver = getattr(self._repository, "get_version_snapshot", None)
        if resolver is not None:
            try:
                snapshot = await resolver(
                    owner_user_id=document.owner_user_id, document_id=document.id,
                )
            except ValueError as exc:
                self._snapshot_unavailable.add(document.id)
                raise PersonalLibraryNotFound("library_version_unavailable") from exc
            if snapshot is not None:
                self._snapshots[document.id] = snapshot.path
                self._document_versions[document.id] = snapshot.id
                return snapshot.path
        return await run_sync_io(self._resolve_existing, document)

    async def _require_source_access(self, document, *, action: str = "reference") -> None:
        if (self._durable_indexing and document.source_kind != "uploaded"
                and document.source_conversation_id is not None):
            await self._require_conversation_access(document.owner_user_id, document.source_conversation_id, action=action)

    async def _require_conversation_access(self, owner_user_id, conversation_id, *, action):
        from ..app.chats.repo.postgres_repo import PostgresConversationRepository

        conversations = PostgresConversationRepository(
            schema=self._repository._schema,
            session_factory=self._repository._session_factory,
        ).with_user(owner_user_id)
        if not await conversations.knowledge_dependencies_are_authorized(conversation_id, action=action):
            raise PersonalLibraryNotFound(
                "knowledge_source_export_denied" if action == "export" else "source_knowledge_access_revoked"
            )

    async def _preserve_current_version(self, document) -> None:
        preserve = getattr(self._repository, "ensure_current_version", None)
        if document is not None and preserve is not None:
            await preserve(owner_user_id=document.owner_user_id, document_id=document.id)

    async def _update_index(self, document, path) -> None:
        if not self._durable_indexing:
            await run_sync_io(self._refresh_search_index, document, path)


    async def list_directory(
        self,
        *,
        owner_user_id: UUID,
        path: str = "",
        agent_key: str | None = "default",
    ) -> list[PersonalLibraryDocument]:
        """列出当前用户资料库某个目录的直接文件。"""
        scope = self._library_scope(agent_key)
        directory = self._paths.resolve(
            user_id=owner_user_id,
            agent_id=scope,
            relative_path=path,
            allow_root=True,
        )
        root = self._paths.ensure_root(owner_user_id, scope)
        relative_directory = "" if directory == root else directory.relative_to(root).as_posix()
        prefix = f"{relative_directory}/" if relative_directory else ""
        documents = await self._repository.list_documents(
            owner_user_id=owner_user_id,
            agent_id=scope if agent_key is not None else None,
        )
        if not relative_directory:
            return sorted(
                documents,
                key=lambda document: (document.relative_path.casefold(), document.relative_path),
            )
        return sorted(
            (
                document
                for document in documents
                if document.relative_path.startswith(prefix)
                and "/" not in document.relative_path[len(prefix) :]
            ),
            key=lambda document: (document.name.casefold(), document.name),
        )

    async def list_page(
        self, *, owner_user_id: UUID, agent_key: str | None, query: str = "",
        offset: int = 0, limit: int = 20, source_kind: str | None = None,
        folder_id: UUID | None = None, root_only: bool = False,
        file_type: str | None = None,
    ) -> tuple[list[PersonalLibraryDocument], int]:
        """查询本人资料元数据，旧入口可指定 Agent 分区。"""
        folder_filter = {}
        if folder_id is not None:
            folder_filter["folder_id"] = folder_id
        elif root_only:
            folder_filter["root_only"] = True
        if file_type is not None:
            folder_filter["file_type"] = file_type
        return await self._repository.list_documents_page(
            owner_user_id=owner_user_id,
            agent_id=self._library_scope(agent_key) if agent_key is not None else None,
            query=query.strip(), offset=max(0, offset), limit=max(1, min(limit, 100)),
            source_kind=source_kind,
            **folder_filter,
        )

    async def create_text(
        self,
        *,
        owner_user_id: UUID,
        relative_path: str,
        content: str,
        overwrite: bool = False,
        agent_key: str | None = "default",
    ) -> PersonalLibraryDocument:
        """原子创建当前用户私有的 UTF-8 文本资料。"""
        return await self._copy_from_source(
            owner_user_id=owner_user_id, agent_key=agent_key,
            source=BytesIO(content.encode("utf-8")), destination_path=relative_path,
            media_type="text/markdown" if Path(relative_path).suffix.casefold() == ".md" else "text/plain",
            overwrite=overwrite, source_kind="uploaded", source_agent_key=agent_key,
        )

    async def save_upload(
        self,
        *,
        owner_user_id: UUID,
        filename: str,
        content: bytes | BinaryIO,
        media_type: str,
        agent_key: str | None = "default",
        max_bytes: int | None = None,
        folder_id: UUID | None = None,
    ) -> PersonalLibraryDocument:
        """保存当前用户从本机上传的一个资料文件。"""
        if is_image_document(filename, media_type):
            raise ValueError(IMAGE_UPLOAD_MESSAGE)
        normalized_name = filename.replace("\\", "/").rsplit("/", 1)[-1]
        if not normalized_name or normalized_name in {".", ".."}:
            raise ValueError("invalid_library_filename")
        agent_id = self._library_scope(agent_key)
        document_id = uuid4()
        relative_path = normalized_name
        if folder_id is not None:
            if not await self._repository.folder_exists(
                owner_user_id=owner_user_id, folder_id=folder_id,
            ):
                raise PersonalLibraryNotFound("folder_not_found")
            # 逻辑目录不参与原件路径，移动后引用保持有效。
            relative_path = f"{document_id}/{normalized_name}"
        destination = self._resolve(owner_user_id, agent_id, relative_path)
        source = BytesIO(content) if isinstance(content, bytes) else content
        async with get_path_lock(destination):
            existing = await self._repository.get_by_path(
                owner_user_id=owner_user_id,
                agent_id=agent_id,
                relative_path=relative_path,
            )
            if existing is not None or destination.exists():
                raise PersonalLibraryConflict("library_document_exists")
            async with self._stage_upload(source, destination, max_bytes) as (
                staged, size, digest,
            ):
                self._publish_new_file(staged, destination)
            timestamp = datetime.now(UTC)
            document = PersonalLibraryDocument(
                id=document_id,
                owner_user_id=owner_user_id,
                agent_id=agent_id,
                relative_path=relative_path,
                name=destination.name,
                media_type=media_type or self._media_type_for(destination),
                size=size,
                sha256=digest,
                created_at=timestamp,
                updated_at=timestamp,
                source_kind="uploaded",
                source_agent_key=agent_key,
                folder_id=folder_id,
            )
            saved = await self._save_published_document(document, destination)
            await self._update_index(saved, destination)
        return saved

    async def _save_published_document(
        self, document: PersonalLibraryDocument, destination: Path,
        previous: Path | None = None,
    ) -> PersonalLibraryDocument:
        async def persist() -> PersonalLibraryDocument:
            try:
                return await self._repository.save_document(document)
            except (Exception, asyncio.CancelledError):
                if previous is None:
                    destination.unlink(missing_ok=True)
                else:
                    os.replace(previous, destination)
                raise

        save = asyncio.create_task(persist())
        try:
            return await asyncio.shield(save)
        except asyncio.CancelledError:
            # 等待登记结果，避免取消与数据库提交竞争导致原件和记录不一致。
            try:
                await save
            except Exception:
                logger.debug(
                    "library_document_save_failed_after_cancel", exc_info=True,
                )
            raise

    @asynccontextmanager
    async def _stage_upload(
        self, source: BinaryIO | Path, destination: Path,
        max_bytes: int | None = None,
    ) -> AsyncIterator[tuple[Path, int, str]]:
        # 暂存和目的文件同目录。读取完成后再发布，回滚时只清理本次暂存。
        destination.parent.mkdir(parents=True, exist_ok=True)
        staged = tempfile.NamedTemporaryFile(
            prefix=".upload-", suffix=".tmp", dir=destination.parent,
            delete=False,
        )
        temporary = Path(staged.name)
        try:
            with staged:
                size, digest = await run_sync_io(
                    self._copy_upload, source, staged, max_bytes,
                )
            yield temporary, size, digest
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _publish_new_file(staged: Path, destination: Path) -> None:
        try:
            os.link(staged, destination)
        except FileExistsError as exc:
            raise PersonalLibraryConflict("library_document_exists") from exc

    @staticmethod
    def _copy_upload(
        source: BinaryIO | Path, target: BinaryIO, max_bytes: int | None,
    ) -> tuple[int, str]:
        digest = hashlib.sha256()
        size = 0
        source_context = source.open("rb") if isinstance(source, Path) else nullcontext(source)
        with source_context as file:
            while chunk := file.read(1024 * 1024):
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    raise PersonalLibraryUploadTooLarge(size)
                target.write(chunk)
                digest.update(chunk)
        return size, digest.hexdigest()

    async def read_text(
        self,
        *,
        owner_user_id: UUID,
        document_id: UUID,
        offset: int = 0,
        limit: int = 65_536,
        agent_key: str = "default",
    ) -> PersonalLibraryDocumentContent:
        """读取当前用户的一段 UTF-8 文本资料。"""
        if offset < 0 or not 1 <= limit <= 65_536:
            raise ValueError("invalid_library_read_range")
        agent_id = agent_database_id(agent_key)
        document = await self._repository.get_document(
            owner_user_id=owner_user_id,
            agent_id=agent_id,
            document_id=document_id,
        )
        if document is None:
            raise PersonalLibraryNotFound("library_document_not_found")
        await self._document_path(document)
        return await run_sync_io(
            self._read_document_text, document,
            offset=offset, limit=limit,
        )

    async def read_owned_text(
        self, *, owner_user_id: UUID, document_id: UUID, offset: int = 0,
        limit: int = 65_536, expected_agent_key: str | None = None,
    ) -> PersonalLibraryDocumentContent:
        """本人资料的稳定读取入口；显式 scoped URL 仍须匹配原 Agent。"""
        if offset < 0 or not 1 <= limit <= 65_536:
            raise ValueError("invalid_library_read_range")
        document = await self.metadata(owner_user_id, document_id, expected_agent_key)
        try:
            if document.version_id != document.id:
                await self._document_path(document)
            result = await run_sync_io(
                self._read_document_text, document,
                offset=offset, limit=limit,
            )
            await self._require_source_access(document)
            return result
        except PersonalLibraryNotFound:
            raise
        except (PersonalLibraryPathDenied, OSError) as exc:
            raise PersonalLibraryNotFound("library_document_not_found") from exc

    async def _owned_document(
        self, owner_user_id: UUID, document_id: UUID, expected_agent_key: str | None,
    ) -> PersonalLibraryDocument:
        document = await self._repository.get_owned_document(
            owner_user_id=owner_user_id, document_id=document_id,
        )
        if (document is None or document.owner_user_id != owner_user_id
                or document.id != document_id
                or (expected_agent_key is not None
                    and document.agent_id != agent_database_id(expected_agent_key))):
            raise PersonalLibraryNotFound("library_document_not_found")
        return document

    async def metadata(self, owner_user_id: UUID, document_id: UUID, expected_agent_key=None):
        try:
            return await self._owned_document(owner_user_id, document_id, expected_agent_key)
        except PersonalLibraryNotFound:
            resolver = getattr(self._repository, "document_for_version", None)
            source = await resolver(owner_user_id, document_id) if resolver else None
            if source is None or (
                expected_agent_key is not None and source.agent_id != agent_database_id(expected_agent_key)
            ):
                raise PersonalLibraryNotFound("library_document_not_found") from None
            await self._document_path(source)
            snapshot = await self._repository.get_version_snapshot(
                owner_user_id=owner_user_id, document_id=source.id, version_id=document_id,
            )
            self._snapshots[document_id] = snapshot.path
            return replace(
                source, id=document_id, version_id=document_id, name=snapshot.name,
                relative_path=snapshot.relative_path, media_type=snapshot.media_type,
                sha256=snapshot.sha256, size=snapshot.size,
            )

    def _read_document_text(
        self, document: PersonalLibraryDocument, *, offset: int, limit: int,
    ) -> PersonalLibraryDocumentContent:
        target = self._resolve_existing(document)
        if not target.is_file() or target.is_symlink():
            raise PersonalLibraryNotFound("library_document_not_found")
        try:
            store = self._index_store(document.owner_user_id, document.agent_id)
            indexed = store.load(str(document.id))
        except (sqlite3.Error, OSError, PersonalLibraryPathDenied):
            indexed = None
        if indexed is not None and indexed.sha256 == document.sha256:
            data = indexed.content.encode("utf-8")
        else:
            data = self._searchable_payload(target, document.name)
        actual_offset = offset
        while actual_offset < len(data) and data[actual_offset] & 0xC0 == 0x80:
            actual_offset += 1
        chunk = data[actual_offset : actual_offset + limit]
        while chunk:
            try:
                content = chunk.decode("utf-8")
                break
            except UnicodeDecodeError as exc:
                if exc.reason != "unexpected end of data":
                    content = chunk.decode("utf-8", errors="replace")
                    break
                chunk = chunk[: exc.start]
        else:
            content = ""
        next_offset = actual_offset + len(chunk)
        truncated = next_offset < len(data)
        return PersonalLibraryDocumentContent(
            document=replace(document, version_id=self._document_versions.get(document.id, document.version_id)),
            content=content,
            offset=actual_offset,
            next_offset=next_offset if truncated else None,
            truncated=truncated,
        )

    async def resolve_download(
        self,
        *,
        owner_user_id: UUID,
        document_id: UUID,
        agent_key: str = "default",
    ) -> tuple[PersonalLibraryDocument, Path, str]:
        """解析当前用户可下载的资料文件，且不暴露物理存储路径。"""
        agent_id = agent_database_id(agent_key)
        document = await self._repository.get_document(
            owner_user_id=owner_user_id,
            agent_id=agent_id,
            document_id=document_id,
        )
        if document is None:
            raise PersonalLibraryNotFound("library_document_not_found")
        await self._document_path(document, action="export")
        return await run_sync_io(self._document_download, document)

    async def resolve_owned_download(
        self, *, owner_user_id: UUID, document_id: UUID,
        expected_agent_key: str | None = None,
    ) -> tuple[PersonalLibraryDocument, Path, str]:
        """已保存资料按持久归属下载，与当前 Agent 导航选择无关。"""
        document = await self.metadata(owner_user_id, document_id, expected_agent_key)
        try:
            if document.version_id != document.id:
                await self._document_path(document, action="export")
            else:
                await self._require_source_access(document, action="export")
            return await run_sync_io(self._document_download, document)
        except PersonalLibraryNotFound:
            raise
        except (PersonalLibraryPathDenied, OSError) as exc:
            raise PersonalLibraryNotFound("library_document_not_found") from exc

    def _document_download(
        self, document: PersonalLibraryDocument,
    ) -> tuple[PersonalLibraryDocument, Path, str]:
        target = self._resolve_existing(document)
        if not target.is_file() or target.is_symlink():
            raise PersonalLibraryNotFound("library_document_not_found")
        guessed_type = mimetypes.guess_type(document.name)[0]
        media_type = (
            document.media_type
            if document.media_type and document.media_type != "application/octet-stream"
            else guessed_type or "application/octet-stream"
        )
        return document, target, media_type

    async def move(
        self,
        *,
        owner_user_id: UUID,
        document_id: UUID,
        destination_path: str,
        overwrite: bool = False,
        agent_key: str | None = "default",
        expected_updated_at: datetime | None = None,
    ) -> PersonalLibraryDocument:
        """移动当前用户的资料；写入目标并更新元数据后才移除来源。"""
        document = await self._owned_document(owner_user_id, document_id, agent_key)
        agent_id = document.agent_id
        self._check_revision(document, expected_updated_at)
        await self._preserve_current_version(document)
        source = await run_sync_io(self._resolve_existing, document, materialize=True)
        destination = self._resolve(owner_user_id, agent_id, destination_path)
        if not source.is_file() or source.is_symlink():
            raise PersonalLibraryNotFound("library_document_not_found")
        if source == destination:
            return document
        existing = await self._repository.get_by_path(
            owner_user_id=owner_user_id,
            agent_id=agent_id,
            relative_path=destination_path,
        )
        if existing is not None and existing.id != document.id and not overwrite:
            raise PersonalLibraryConflict("library_document_exists")
        if destination.exists() and not overwrite and destination != source:
            raise PersonalLibraryConflict("library_document_exists")
        previous_payload = destination.read_bytes() if destination.is_file() else None
        payload = source.read_bytes()
        self._atomic_write(destination, payload, create_only=previous_payload is None)
        timestamp = datetime.now(UTC)
        moved = PersonalLibraryDocument(
            id=document.id,
            owner_user_id=owner_user_id,
            agent_id=agent_id,
            relative_path=destination_path,
            name=destination.name,
            media_type=document.media_type,
            size=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            created_at=document.created_at,
            updated_at=timestamp,
            source_kind=document.source_kind,
            source_agent_key=document.source_agent_key,
            source_conversation_id=document.source_conversation_id,
        )
        try:
            saved = await self._repository.save_document(moved)
        except Exception:
            if previous_payload is None:
                destination.unlink(missing_ok=True)
            else:
                self._atomic_write(destination, previous_payload)
            raise
        if source != destination:
            source.unlink(missing_ok=True)
        await self._update_index(saved, destination)
        return saved

    async def delete(
        self,
        *,
        owner_user_id: UUID,
        document_id: UUID,
        agent_key: str | None = "default",
        expected_updated_at: datetime | None = None,
    ) -> dict[str, bool]:
        """先持久退休访问，再回收内容；失败保留可重试意图，不复活授权。"""
        try:
            document = await self._owned_document(owner_user_id, document_id, agent_key)
        except PersonalLibraryNotFound:
            document = await run_sync_io(self._deletions.read, owner_user_id, document_id)
            if document is None:
                raise
            if agent_key is not None and document.agent_id != self._library_scope(agent_key):
                raise PersonalLibraryNotFound("library_document_not_found") from None
            self._check_revision(document, expected_updated_at)
            return {"deleted": True, "cleanup_pending": not await self._finish_deletion(document)}
        self._check_revision(document, expected_updated_at)
        target = self._resolve(owner_user_id, document.agent_id, document.relative_path)
        async with get_path_lock(target):
            # 提交前落盘，进程在提交后退出仍能恢复清理；清单本身不授予删除权。
            if not self._durable_indexing:
                await run_sync_io(self._deletions.save, document)
            revision = {
                "expected_updated_at": document.updated_at,
                "prepare_cleanup": self._deletions.save,
            } if self._durable_indexing else {}
            if not await self._repository.delete_document(
                owner_user_id=owner_user_id, agent_id=document.agent_id,
                document_id=document_id, **revision,
            ):
                raise PersonalLibraryConflict("library_document_changed")
            completed = await self._finish_deletion(document)
        return {"deleted": True, "cleanup_pending": not completed}

    def _remove_deleted_files(self, document: PersonalLibraryDocument, live_references) -> None:
        """只回收这份知识的受控副本，绝不沿来源路径删除会话或企业文件。"""
        self._delete_index(document, strict=True)
        owner, scope = document.owner_user_id, document.agent_id
        protected = {
            os.path.normcase(str(path))
            for agent, relative in live_references
            for path in library_copies(self._working_dir.resolve(), owner, agent, relative).values()
        }
        signatures = self._deletions.signatures(document)
        for kind, target in library_copies(
            self._working_dir.resolve(), owner, scope, document.relative_path,
        ).items():
            if os.path.normcase(str(target)) in protected:
                continue
            expected = signatures.get(kind)
            if expected is None:
                continue
            try:
                info = target.stat()
                if [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns] != expected:
                    # 同一路径已被重新上传替换，不能删除新文件，即使其字节相同。
                    continue
                verify_bytes(target, sha256=document.sha256, size=document.size)
            except FileNotFoundError:
                pass
            else:
                target.unlink()

    async def _finish_deletion(self, document: PersonalLibraryDocument) -> bool:
        try:
            cleanup = getattr(self._repository, "cleanup_deleted_files", None)
            if cleanup is not None:
                if not await cleanup(document, self._remove_deleted_files):
                    return False
                await self._repository.purge_deleted_objects(
                    owner_user_id=document.owner_user_id, document_id=document.id,
                )
            else:
                if await self._repository.get_owned_document(
                    owner_user_id=document.owner_user_id, document_id=document.id,
                ) is not None:
                    return False
                remaining = await self._repository.list_documents(
                    owner_user_id=document.owner_user_id, agent_id=None,
                )
                references = [(item.agent_id, item.relative_path) for item in remaining]
                await run_sync_io(self._remove_deleted_files, document, references)
            await run_sync_io(self._deletions.remove, document)
            self._snapshots.pop(document.id, None)
            self._document_versions.pop(document.id, None)
            return True
        except Exception:
            logger.exception("personal_library_physical_cleanup_pending document_id=%s", document.id)
            return False

    async def retry_deletions(self, *, limit: int = 10) -> None:
        """仅重试明确删除过的清单；身份和退休指纹每次由数据库重新验证。"""
        for owner, identifier in await run_sync_io(self._deletions.pending, limit):
            try:
                document = await run_sync_io(self._deletions.read, owner, identifier)
                if document is not None:
                    target = self._resolve(owner, document.agent_id, document.relative_path)
                    async with get_path_lock(target):
                        await self._finish_deletion(document)
            except Exception:
                logger.exception("personal_library_cleanup_retry_failed document_id=%s", identifier)

    @staticmethod
    def _library_scope(agent_key: str | None) -> UUID:
        return PERSONAL_LIBRARY_SCOPE if agent_key is None else agent_database_id(agent_key)

    @staticmethod
    def _check_revision(document: PersonalLibraryDocument, expected: datetime | None) -> None:
        if expected is not None and document.updated_at != expected:
            raise PersonalLibraryConflict("library_document_changed")

    async def search_text(
        self, *, owner_user_id: UUID, agent_key: str | None, query: str, max_results: int = 5
    ) -> list[PersonalLibrarySearchHit]:
        if not 1 <= len(query.strip()) <= _MAX_SEARCH_QUERY_LENGTH or not 1 <= max_results <= 20:
            raise ValueError("invalid_library_search")
        needle = query.strip().casefold()
        terms = self._search_terms(needle)
        documents = [] if self.enterprise_only else await self._documents_in_scope(owner_user_id, agent_key)
        try:
            own_hits = await asyncio.to_thread(
                self._search_scope, documents, owner_user_id, needle, terms, max_results,
            )
            external_hits = []
            for document in await self._external_documents(owner_user_id):
                if Path(document.name).suffix.casefold().lstrip(".") not in self._searchable_extensions():
                    continue
                content = await self._external_read(owner_user_id, document.id, 0, 32_000_000)
                folded = self._normalized_search_text(content.content)
                name = self._normalized_search_text(document.name)
                if all(term in name or self._matches_normalized_term(term, folded) for term in terms):
                    positions = [content.content.casefold().find(term) for term in terms]
                    start = max(0, min((pos for pos in positions if pos >= 0), default=0) - 180)
                    external_hits.append(PersonalLibrarySearchHit(
                        document=document, excerpt=content.content[start:start+512], score=40,
                        offset=len(content.content[:start].encode("utf-8")),
                        matched_terms=tuple(terms), knowledge_dependency=content.knowledge_dependency,
                    ))
            return sorted(own_hits + external_hits, key=lambda item: -item.score)[:max_results]
        except (OSError, sqlite3.Error) as exc:
            raise PersonalLibraryIndexUnavailable("个人资料库索引暂不可用，请在文件中心的个人资料库重建索引。原文件仍可预览和下载。") from exc

    async def _documents_in_scope(
        self, owner_user_id: UUID, agent_key: str | None,
    ) -> list[PersonalLibraryDocument]:
        documents = await self._repository.list_documents(
            owner_user_id=owner_user_id,
            agent_id=self._library_scope(agent_key) if agent_key is not None else None,
        )
        for document in documents:
            try:
                await self._document_path(document)
            except (OSError, ValueError):
                continue
        return documents

    @staticmethod
    def _by_storage_scope(documents: list[PersonalLibraryDocument]):
        groups: dict[UUID, list[PersonalLibraryDocument]] = defaultdict(list)
        for document in documents:
            groups[document.agent_id].append(document)
        return groups

    def _search_scope(self, documents, owner_user_id, needle, terms, max_results):
        hits = [
            hit
            for scope, scoped in self._by_storage_scope(documents).items()
            for hit in self._search_documents(scoped, owner_user_id, scope, needle, terms, max_results)
        ]
        hits.sort(key=lambda hit: (-hit.score, hit.document.relative_path, str(hit.document.id)))
        unique = {}
        for hit in hits:
            document = hit.document
            key = (document.relative_path, document.sha256, document.size)
            unique.setdefault(key, hit)
        return list(unique.values())[:max_results]

    def _search_documents(self, documents, owner_user_id, agent_id, needle, terms, max_results):
        """先验证作用域内元数据，再从倒排候选读取正文，避免逐份读取全库正文。"""
        store = self._index_store(owner_user_id, agent_id)
        hits: list[PersonalLibrarySearchHit] = []
        paths: dict[UUID, Path] = {}
        with store.lock:
            metadata = store.metadata()
            for document in documents:
                try:
                    path = self._resolve_existing(document)
                    if not self._durable_indexing and not self._index_is_current(document, path, metadata.get(str(document.id))):
                        self._refresh_search_index(document, path)
                    paths[document.id] = path
                except (OSError, PersonalLibraryPathDenied):
                    continue
            candidates = store.candidates(terms)
        for document in documents:
            if Path(document.name).suffix.casefold().lstrip(".") not in self._searchable_extensions():
                continue
            path = paths.get(document.id)
            if path is None or not path.is_file() or path.is_symlink():
                continue
            folded_path = document.relative_path.casefold()
            filename_score = self._filename_relevance(needle, document.name)
            path_matches = [
                self._matches_search_term(term, folded_path) for term in terms
            ]
            # 文件名是第一阶段召回：全部查询词都命中文件名时无需先解析正文，
            # 后续 personal_library_read 仍会读取并返回真实文档内容。
            if all(path_matches):
                normalized_query = self._normalized_search_text(needle)
                normalized_path = self._normalized_search_text(folded_path)
                score = 100 + round(filename_score * 100) + 10 * len(terms)
                if normalized_query and normalized_query in normalized_path:
                    score += 50
                hits.append(
                    PersonalLibrarySearchHit(
                        document=document,
                        excerpt="[按文件名匹配]",
                        score=score,
                        match_source="filename",
                        matched_terms=tuple(
                            term for term, matched in zip(terms, path_matches, strict=True)
                            if matched
                        ),
                    )
                )
                continue
            if str(document.id) not in candidates:
                continue
            search_index = store.load(str(document.id))
            if search_index is None:
                continue
            text = search_index.content
            folded_text = text.casefold()
            normalized_body = unicodedata.normalize("NFKC", text).casefold()
            indexed_keywords = unicodedata.normalize(
                "NFKC", "\n".join(search_index.keywords),
            ).casefold()
            keyword_matches = [
                self._matches_normalized_term(term, indexed_keywords) for term in terms
            ]
            content_matches = [
                self._matches_normalized_term(term, normalized_body) for term in terms
            ]
            indexed_matches = [
                keyword_match or content_match
                for keyword_match, content_match in zip(
                    keyword_matches, content_matches, strict=True
                )
            ]
            if not all(
                path_match or indexed_match
                for path_match, indexed_match in zip(
                    path_matches, indexed_matches, strict=True
                )
            ):
                continue
            exact_content_indexes = [folded_text.find(term) for term in terms]
            content_indexes = [index for index in exact_content_indexes if index >= 0]
            offset = 0
            if not content_indexes:
                excerpt = text[:512] if any(content_matches) else "[按文件名匹配]"
            else:
                index = min(content_indexes)
                matching_term = next(
                    term for term in terms if folded_text.find(term) == index
                )
                start = max(0, index - 180)
                end = min(len(text), index + len(matching_term) + 300)
                excerpt = text[start:end][:512]
                if start and len(folded_text) == len(text):
                    # 分页读取使用抽取后正文的 UTF-8 字节位置。
                    offset = len(text[:start].encode("utf-8"))
            score = round(filename_score * 60) + sum(
                10 for matched in path_matches if matched
            ) + sum(
                5 for matched in keyword_matches if matched
            ) + sum(
                max(1, folded_text.count(term))
                for term, matched in zip(terms, content_matches, strict=True)
                if matched
            )
            hits.append(
                PersonalLibrarySearchHit(
                    document=document,
                    excerpt=excerpt,
                    score=score,
                    match_source=(
                        "filename_and_content" if any(path_matches) else "content"
                    ),
                    matched_terms=tuple(
                        term
                        for term, matched in zip(terms, indexed_matches, strict=True)
                        if matched
                    ),
                    offset=offset,
                )
            )
        return sorted(hits, key=lambda hit: (-hit.score, hit.document.relative_path))[:max_results]

    def _sharing(self):
        from ..knowledge_base.sharing import KnowledgeSharing

        return KnowledgeSharing(
            self._repository._schema, working_dir=self._working_dir,
            session_factory=self._repository._session_factory,
        )

    def _enterprise(self):
        from ..knowledge_base.enterprise import EnterpriseKnowledgeService

        return EnterpriseKnowledgeService(
            schema=self._repository._schema, working_dir=self._working_dir,
            session_factory=self._repository._session_factory,
        )

    async def _external_documents(self, owner_user_id: UUID):
        if not self._durable_indexing:
            return []
        shared = [] if self.enterprise_only else await self._sharing().received(owner_user_id)
        enterprise = await self._enterprise().reference_documents(owner_user_id)
        rows = shared + [
            {**row, "id": row["version_id"], "relative_path": row["name"], "owner_user_id": owner_user_id}
            for row in enterprise
        ]
        return [self._external_document(row) for row in rows]

    @staticmethod
    def _external_document(row) -> PersonalLibraryDocument:
        return PersonalLibraryDocument(
            id=row["id"], owner_user_id=row["owner_user_id"],
            agent_id=PERSONAL_LIBRARY_SCOPE, relative_path=row["relative_path"],
            name=row["name"], media_type=row["media_type"], size=row["size"],
            sha256=row["sha256"], created_at=row["created_at"],
            updated_at=row["created_at"], source_kind=row.get("source_kind", "unknown"),
            version_id=row.get("version_id", row["id"]),
        )

    async def _external_read(self, owner_user_id: UUID, document_id: UUID, offset, limit):
        if not self._durable_indexing:
            raise PersonalLibraryNotFound("library_document_not_found")
        shared = [] if self.enterprise_only else await self._sharing().received(owner_user_id)
        shared_row = next((row for row in shared if row["id"] == document_id), None)
        if shared_row is not None:
            document = self._external_document(shared_row)
            response = await self._sharing().read(owner_user_id, document_id, offset=offset, limit=limit)
        else:
            from ..knowledge_base.enterprise import EnterpriseKnowledgeError

            enterprise = self._enterprise()
            try:
                row = await enterprise.reference_version(owner_user_id, document_id)
                document = self._external_document({
                    **row, "id": row["version_id"], "owner_user_id": owner_user_id,
                    "relative_path": row["name"],
                })
                response = await enterprise.read(
                    owner_user_id, row["id"], version_id=row["version_id"], offset=offset, limit=limit,
                )
            except EnterpriseKnowledgeError as exc:
                raise PersonalLibraryNotFound("library_document_not_found") from exc
            response["knowledge_dependency"] = {
                "source": "enterprise", "version_id": str(response["version_id"]),
            }
        return PersonalLibraryDocumentContent(
            document=document, content=response["content"], offset=response["offset"],
            next_offset=response["next_offset"], truncated=response["truncated"],
            knowledge_dependency=response["knowledge_dependency"],
        )

    async def reference_documents(self, *, owner_user_id: UUID, agent_key: str):
        """给已通过运行授权的 Agent 提供当前用户的可读资料目录。"""
        documents = [] if self.enterprise_only else await self._documents_in_scope(owner_user_id, None)
        own = await asyncio.to_thread(self._referenceable_documents, documents)
        own = [
            replace(doc, id=version, version_id=version)
            if (version := self._document_versions.get(doc.id)) else doc
            for doc in own
        ]
        external = await self._external_documents(owner_user_id)
        return own + [doc for doc in external if Path(doc.name).suffix.casefold().lstrip(".") in self._searchable_extensions()]

    def _referenceable_documents(self, documents):
        result = {}
        for document in documents:
            if is_image_document(document.name, document.media_type):
                continue
            extension = Path(document.name).suffix.casefold().lstrip(".")
            if extension not in self._searchable_extensions():
                continue
            try:
                path = self._resolve_existing(document)
                if path.is_file() and not path.is_symlink():
                    key = (document.relative_path, document.sha256, document.size)
                    result.setdefault(key, document)
            except (OSError, ValueError):
                continue
        return list(result.values())

    async def match_prompt_documents(self, *, owner_user_id: UUID, agent_key: str, text: str):
        return [document for document, _ in await self.match_prompt_references(
            owner_user_id=owner_user_id, agent_key=agent_key, text=text,
        )]

    async def match_prompt_references(
        self, *, owner_user_id: UUID, agent_key: str, text: str,
    ) -> list[tuple[PersonalLibraryDocument, int]]:
        """匹配明确文件名，或由隔离索引唯一确定的相关资料。"""
        prompt = self._normalized_search_text(text)
        exact_groups = {}
        fuzzy_candidates = []
        for document in await self.reference_documents(owner_user_id=owner_user_id, agent_key=agent_key):
            raw_name = Path(document.name).stem
            name = self._normalized_search_text(raw_name)
            if len(name) < 4:
                continue
            if name in prompt:
                exact_groups.setdefault(name, []).append(document)
                continue

            ascii_tokens = re.findall(r"[a-z]+\d*|\d+[a-z]*", raw_name.casefold())
            if ascii_tokens and not all(token in prompt for token in ascii_tokens):
                continue
            name_pairs = {
                run[index : index + 2]
                for run in re.findall(r"[\u4e00-\u9fff]+", raw_name)
                for index in range(len(run) - 1)
            }
            prompt_pairs = {
                run[index : index + 2]
                for run in re.findall(r"[\u4e00-\u9fff]+", text)
                for index in range(len(run) - 1)
            }
            common_pairs = len(name_pairs & prompt_pairs)
            longest = SequenceMatcher(None, name, prompt, autojunk=False).find_longest_match().size
            coverage = common_pairs / len(name_pairs) if name_pairs else 0.0
            distinctive_ascii_match = bool(ascii_tokens) and longest >= 4 and common_pairs >= 4
            distinctive_chinese_match = longest >= 6 and common_pairs >= 5 and coverage >= 0.35
            if distinctive_ascii_match or distinctive_chinese_match:
                fuzzy_candidates.append(
                    (len(ascii_tokens), longest, common_pairs, coverage, name, document)
                )

        exact = [items[0] for items in exact_groups.values() if len(items) == 1]
        if exact:
            return [(document, 0) for document in exact[:5]]
        if not fuzzy_candidates:
            return await self._match_unique_index_document(
                owner_user_id=owner_user_id,
                agent_key=agent_key,
                text=text,
            )

        fuzzy_candidates.sort(key=lambda item: item[:4], reverse=True)
        best_score = fuzzy_candidates[0][:4]
        best = [item for item in fuzzy_candidates if item[:4] == best_score]
        if len(best) != 1:
            return []
        best_name = best[0][4]
        if sum(item[4] == best_name for item in fuzzy_candidates) != 1:
            return []
        return [(best[0][5], 0)]

    async def _match_unique_index_document(
        self,
        *,
        owner_user_id: UUID,
        agent_key: str,
        text: str,
    ) -> list[tuple[PersonalLibraryDocument, int]]:
        """以隔离索引的相关性唯一命中资料，不对资料主题做白名单判断。"""
        terms = self._search_terms(text)
        query_terms = {term for term in terms if len(term) >= 2}
        if not query_terms:
            return []
        query = text.strip()
        if len(query) > _MAX_SEARCH_QUERY_LENGTH:
            # 长指令可用去重后的完整关键词检索，不能靠截断路径或句子决定引用。
            query = " ".join(terms)
            if len(query) > _MAX_SEARCH_QUERY_LENGTH:
                return []
        try:
            hits = await self.search_text(
                owner_user_id=owner_user_id,
                agent_key=None,
                query=query,
                max_results=3,
            )
        except PersonalLibraryIndexUnavailable:
            # 自动推荐不能让索引故障阻断整条聊天；显式搜索工具仍返回修复提示。
            logger.warning("personal_library_automatic_index_unavailable")
            return []
        if not hits:
            return []
        top = hits[0]
        matched_terms = set(top.matched_terms)
        if top.match_source != "filename" and not query_terms.issubset(matched_terms):
            return []
        if not any(len(term) >= 4 for term in query_terms) and len(query_terms) < 2:
            return []
        if len(hits) > 1 and top.score < hits[1].score + 12:
            return []
        return [(top.document, top.offset)]

    async def read_text_for_agent(
        self, *, owner_user_id: UUID, agent_key: str, document_id: UUID, offset: int = 0, limit: int = 65_536
    ) -> PersonalLibraryDocumentContent:
        if offset < 0 or not 1 <= limit <= 65_536:
            raise ValueError("invalid_library_read_range")
        if self.enterprise_only:
            return await self._external_read(owner_user_id, document_id, offset, limit)
        try:
            document = await self._owned_document(owner_user_id, document_id, None)
        except PersonalLibraryNotFound:
            resolver = getattr(self._repository, "document_for_version", None)
            source = await resolver(owner_user_id, document_id) if resolver else None
            if source is not None:
                await self._document_path(source)
                snapshot = await self._repository.get_version_snapshot(
                    owner_user_id=owner_user_id, document_id=source.id, version_id=document_id,
                )
                version = replace(source, id=document_id, version_id=document_id,
                                  name=snapshot.name, sha256=snapshot.sha256, size=snapshot.size)
                self._snapshots[document_id] = snapshot.path
                return await run_sync_io(self._read_document_text, version, offset=offset, limit=limit)
            return await self._external_read(owner_user_id, document_id, offset, limit)
        if Path(document.name).suffix.casefold().lstrip(".") not in self._searchable_extensions():
            raise ValueError("unsupported_library_document_type")
        return await self.read_owned_text(
            owner_user_id=owner_user_id, document_id=document_id, offset=offset, limit=limit,
        )

    @staticmethod
    def _searchable_extensions() -> frozenset[str]:
        return SEARCHABLE_EXTENSIONS

    @staticmethod
    def _normalized_search_text(value: str) -> str:
        return "".join(
            char
            for char in unicodedata.normalize("NFKC", value).casefold()
            if char.isalnum()
        )

    @classmethod
    def _search_terms(cls, query: str) -> list[str]:
        """从自然问法中提取主题词和型号词，避免把整句问题当成关键词。"""
        chunks = [chunk for chunk in re.split(r"\s+", query) if chunk]
        model_terms = re.findall(r"[a-z]+[-_ ]?\d+[a-z0-9]*", query)
        terms: list[str] = []
        normalized_models = [
            cls._normalized_search_text(term) for term in model_terms
        ]
        normalized_models = [term for term in normalized_models if term]
        fillers = re.compile(
            r"(?:我准备去|请帮我|帮我|帮忙|请问|告诉我|看一下|总结一下|"
            r"介绍一下|分析一下|都有哪些|有哪些|有什么|怎么样|如何|怎么|"
            r"是否|能否|可以|几天|多少|比较|合适|安排|认为|介绍|分析|总结|"
            r"关于|相关|资料|内容|文档|说明|然后|先|请|我的|的|都|哪些)"
        )
        for chunk in chunks:
            normalized_chunk = cls._normalized_search_text(chunk)
            if not normalized_chunk:
                continue
            residue = normalized_chunk
            for model in normalized_models:
                residue = residue.replace(model, " ")
            parts = [
                cls._normalized_search_text(part) for part in fillers.split(residue)
            ]
            meaningful_parts = [part for part in parts if len(part) >= 2]
            if meaningful_parts:
                for part in meaningful_parts:
                    if part not in terms:
                        terms.append(part)
            elif not normalized_models and normalized_chunk not in terms:
                terms.append(normalized_chunk)
        for model in normalized_models:
            if model not in terms:
                terms.append(model)
        return terms or [cls._normalized_search_text(query)]

    @classmethod
    def _filename_relevance(cls, query: str, filename: str) -> float:
        """计算文件名与自然语言查询的相似度，型号命中会提高置信度。"""
        query_text = cls._normalized_search_text(query)
        name_text = cls._normalized_search_text(Path(filename).stem)
        if not query_text or not name_text:
            return 0.0
        if name_text in query_text or query_text in name_text:
            return 1.0
        name_pairs = {
            name_text[index : index + 2]
            for index in range(max(0, len(name_text) - 1))
        }
        query_pairs = {
            query_text[index : index + 2]
            for index in range(max(0, len(query_text) - 1))
        }
        pair_coverage = (
            len(name_pairs & query_pairs) / len(name_pairs) if name_pairs else 0.0
        )
        sequence = SequenceMatcher(
            None,
            name_text,
            query_text,
            autojunk=False,
        ).ratio()
        name_models = set(re.findall(r"[a-z]+\d+[a-z0-9]*", name_text))
        query_models = set(re.findall(r"[a-z]+\d+[a-z0-9]*", query_text))
        model_bonus = 0.2 if name_models & query_models else 0.0
        return min(1.0, max(pair_coverage, sequence) + model_bonus)

    @staticmethod
    def _matches_search_term(term: str, haystack: str) -> bool:
        term = unicodedata.normalize("NFKC", term).casefold()
        haystack = unicodedata.normalize("NFKC", haystack).casefold()
        return PersonalLibraryService._matches_normalized_term(term, haystack)

    @staticmethod
    def _matches_normalized_term(term: str, haystack: str) -> bool:
        if term in haystack:
            return True
        # 中文产品名常会省略一个修饰词，例如查询“外墙装饰一体化系统”
        # 而资料写作“外墙防水装饰一体化系统”。以相邻双字覆盖率容忍这种
        # 小差异，同时保留所有拉丁字母/数字查询的精确匹配语义。
        if len(term) < 4 or not any("\u4e00" <= char <= "\u9fff" for char in term):
            return False
        pairs = [term[index : index + 2] for index in range(len(term) - 1)]
        matched = sum(pair in haystack for pair in pairs)
        return matched / len(pairs) >= 0.7

    @staticmethod
    def _searchable_payload(path: Path, filename: str | None = None) -> bytes:
        """返回可检索的 UTF-8 内容；原始资料文件保持不变。"""
        return extract_searchable_text(
            path, max_characters=MAX_INDEXED_CHARACTERS, filename=filename,
        ).encode("utf-8")

    def _search_index_path(
        self,
        owner_user_id: UUID,
        agent_id: UUID,
        document_id: UUID,
    ) -> Path:
        root = self._paths.ensure_root(owner_user_id, agent_id)
        target = root / ".qwenpaw-index" / f"{document_id}.json"
        if target.parent.is_symlink() or target.is_symlink():
            raise PersonalLibraryPathDenied("library_index_symlink_denied")
        return target

    def _index_store(self, owner_id, agent_id):
        return LibraryIndexStore(self._working_dir, owner_id, agent_id)

    @staticmethod
    def _index_is_current(document, path, metadata):
        if not metadata or metadata["version"] != INDEX_VERSION:
            return False
        if metadata["sha256"] != document.sha256 or metadata["relative_path"] != document.relative_path:
            return False
        if not path.is_file() or path.is_symlink():
            return metadata["status"] == "missing"
        stat = path.stat()
        return (metadata["size"], metadata["mtime_ns"]) == (stat.st_size, stat.st_mtime_ns)

    def _delete_index(self, document, *, strict: bool = False):
        try:
            self._index_store(document.owner_user_id, document.agent_id).retire(str(document.id))
            self._search_index_path(
                document.owner_user_id, document.agent_id, document.id,
            ).unlink(missing_ok=True)
        except (OSError, sqlite3.Error, ValueError):
            # 权威元数据已删除，即使派生缓存不可写也不会再授权或返回此文件。
            logger.warning("personal_library_index_delete_failed document_id=%s", document.id)
            if strict:
                raise
            return False
        return True

    async def index_status(self, *, owner_user_id: UUID, agent_key: str | None, include_jobs: bool = True):
        documents = await self._documents_in_scope(owner_user_id, agent_key)
        result = await asyncio.to_thread(self._scope_index_status, documents, owner_user_id)
        if self._durable_indexing and include_jobs:
            states = await self._repository.index_jobs.statuses(owner_user_id)
            for item in result:
                job_state = states.get(UUID(item["document_id"]))
                if job_state in {"pending", "running", "failed"}:
                    item["status"] = "pending" if job_state != "failed" else "failed"
        return result

    def _scope_index_status(self, documents, owner_user_id):
        return [
            item
            for scope, scoped in self._by_storage_scope(documents).items()
            for item in self._index_status(scoped, owner_user_id, scope)
        ]

    def _index_status(self, documents, owner_user_id, agent_id):
        unavailable = False
        try:
            metadata = self._index_store(owner_user_id, agent_id).metadata()
        except (OSError, sqlite3.Error, ValueError):
            metadata, unavailable = {}, True
        result = []
        for document in documents:
            item = metadata.get(str(document.id))
            state = "unavailable" if unavailable else "pending"
            try:
                path = self._resolve_existing(document)
                if not path.is_file() or path.is_symlink():
                    state = "missing"
                elif self._index_is_current(document, path, item):
                    state = item["status"]
            except (OSError, ValueError):
                state = "missing"
            result.append({
                "document_id": str(document.id), "status": state,
                "indexed_characters": item["indexed_characters"] if item and state == item["status"] else 0,
                "updated_at": item["updated_at"] if item else None,
            })
        return result

    async def rebuild_index(self, *, owner_user_id: UUID, agent_key: str | None, document_ids: list[UUID] | None = None):
        """只重建当前身份可列出的资料。"""
        documents = await self._documents_in_scope(owner_user_id, agent_key)
        if document_ids is not None:
            allowed = {document.id for document in documents}
            if not set(document_ids) <= allowed:
                raise PersonalLibraryNotFound("library_document_not_found")
            documents = [document for document in documents if document.id in document_ids]
        if self._durable_indexing:
            await self._repository.enqueue_index_rebuild(owner_user_id=owner_user_id, documents=documents)
            return await self.index_status(owner_user_id=owner_user_id, agent_key=agent_key)
        for scope, scoped in self._by_storage_scope(documents).items():
            await asyncio.to_thread(self._index_store(owner_user_id, scope).repair)
            for document in scoped:
                # 每份文件单独执行并让出事件循环。
                path = self._resolve_existing(document)
                await asyncio.to_thread(self._refresh_search_index, document, path)
        return await self.index_status(owner_user_id=owner_user_id, agent_key=agent_key)

    def _refresh_search_index(
        self,
        document: PersonalLibraryDocument,
        path: Path,
    ) -> PersonalLibrarySearchIndex | None:
        """尽力更新索引；解析失败不能阻止用户保存原始资料。"""
        try:
            store = self._index_store(document.owner_user_id, document.agent_id)
            with store.lock:
                if store.is_retired(str(document.id)):
                    return None
                size, mtime_ns, search_index = -1, -1, None
                if not path.is_file() or path.is_symlink():
                    state = "missing"
                else:
                    stat = path.stat()
                    size, mtime_ns = stat.st_size, stat.st_mtime_ns
                    if Path(document.name).suffix.casefold().lstrip(".") not in self._searchable_extensions():
                        state = "unsupported"
                    elif size > MAX_INDEX_FILE_BYTES:
                        state = "too_large"
                    else:
                        try:
                            content = extract_searchable_text(
                                path, max_characters=MAX_INDEXED_CHARACTERS + 1, filename=document.name,
                            )
                            state = "partial" if len(content) > MAX_INDEXED_CHARACTERS else "ready" if content.strip() else "empty"
                            if state != "empty":
                                search_index = build_search_index(document_id=str(document.id), sha256=document.sha256, filename=document.name, content=content)
                        except DocumentExtractionError as exc:
                            state = "too_large" if str(exc) == "document_content_too_large" else "failed"
                        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
                            state = "failed"
                        # 解析期间被替换的文件留待下一次重建，不能发布混合版本索引。
                        if not path.is_file() or (path.stat().st_size, path.stat().st_mtime_ns) != (size, mtime_ns):
                            return None
                saved = store.save(document, version=INDEX_VERSION, size=size, mtime_ns=mtime_ns, status=state, index=search_index)
                return search_index if saved else None
        except (OSError, sqlite3.Error, ValueError):
            logger.warning("personal_library_index_update_failed document_id=%s", document.id)
            return None

    async def copy_from_attachment(
        self,
        *,
        owner_user_id: UUID,
        attachment_id: UUID,
        destination_path: str,
        overwrite: bool = False,
        attachment_repository: AttachmentRepository | None = None,
        agent_key: str = "default",
        owner_wide: bool = False,
    ) -> PersonalLibraryDocument:
        """复制当前用户自己的未删除附件，不改变附件生命周期或源文件。"""
        repository = attachment_repository or self._attachment_repository
        if repository is None:
            raise PersonalLibrarySourceDenied("attachment_import_unavailable")
        attachment = await repository.get_attachment(
            attachment_id=attachment_id,
            owner_user_id=owner_user_id,
        )
        if (attachment is None or attachment.id != attachment_id
                or attachment.owner_user_id != owner_user_id or attachment.lifecycle == "deleted"):
            raise PersonalLibraryNotFound("attachment_not_found")
        source = self._trusted_attachment_path(attachment)
        return await self._copy_from_source(
            owner_user_id=owner_user_id,
            agent_key=None if owner_wide else agent_key,
            source=source,
            destination_path=destination_path,
            media_type=attachment.media_type,
            overwrite=overwrite,
            source_kind="uploaded",
            source_agent_key=agent_key,
            source_conversation_id=attachment.conversation_id,
        )

    async def copy_from_runtime_file(
        self,
        *,
        owner_user_id: UUID,
        agent_id: str,
        source_path: str,
        destination_path: str,
        overwrite: bool = False,
        owner_wide: bool = False,
    ) -> PersonalLibraryDocument:
        """复制当前用户在指定 Agent 私人运行空间内的文件。"""
        runtime_root = self._runtime_root(owner_user_id=owner_user_id, agent_id=agent_id)
        source = self._resolve_runtime_source(runtime_root, source_path)
        provenance = await self._runtime_import_provenance(owner_user_id, agent_id, runtime_root, source)
        return await self._copy_from_source(
            owner_user_id=owner_user_id,
            agent_key=None if owner_wide else agent_id,
            source=source,
            destination_path=destination_path,
            media_type=self._media_type_for(source),
            overwrite=overwrite,
            **provenance,
        )

    async def copy_from_artifact(
        self,
        *,
        owner_user_id: UUID,
        agent_id: str,
        source_path: str,
        destination_path: str,
        overwrite: bool = False,
        owner_wide: bool = False,
    ) -> PersonalLibraryDocument:
        """仅复制当前用户私人运行空间 artifacts/ 下的产物文件。"""
        runtime_root = self._runtime_root(owner_user_id=owner_user_id, agent_id=agent_id)
        source = self._resolve_runtime_source(runtime_root, source_path)
        relative = source.relative_to(runtime_root).as_posix()
        if not relative.startswith(f"{ARTIFACTS_DIRECTORY}/") and not relative.startswith(
            f"{LEGACY_ARTIFACTS_DIRECTORY}/"
        ):
            raise PersonalLibrarySourceDenied("artifact_source_required")
        provenance = await self._runtime_import_provenance(owner_user_id, agent_id, runtime_root, source)
        return await self._copy_from_source(
            owner_user_id=owner_user_id,
            agent_key=None if owner_wide else agent_id,
            source=source,
            destination_path=destination_path,
            media_type=self._media_type_for(source),
            overwrite=overwrite,
            **provenance,
        )

    async def _runtime_import_provenance(self, owner_user_id, agent_id, runtime_root, source):
        if not self._durable_indexing:
            return {}
        from ..artifacts.repository import PostgresArtifactRepository
        from ..artifacts.service import ArtifactNotFound, ArtifactService

        service = ArtifactService(repository=PostgresArtifactRepository(
            schema=self._repository._schema, session_factory=self._repository._session_factory,
        ), working_dir=self._working_dir)
        try:
            origins = await service.runtime_source_origins(owner_user_id, agent_id, runtime_root, source)
            if origins:
                await service.require_origin_access(owner_user_id, origins, action="export")
            else:
                origins = await service.require_workspace_export(owner_user_id, agent_id)
        except ArtifactNotFound as exc:
            raise PersonalLibrarySourceDenied("knowledge_source_export_denied") from exc
        if len(origins) > 1:
            raise PersonalLibrarySourceDenied("ambiguous_knowledge_source")
        if not origins:
            return {}
        return {
            "source_kind": "generated", "source_agent_key": agent_id,
            "source_conversation_id": origins[0],
        }

    async def _copy_from_source(
        self,
        *,
        owner_user_id: UUID,
        agent_key: str | None,
        source: Path | BinaryIO,
        destination_path: str,
        media_type: str,
        overwrite: bool,
        source_kind: str = "unknown",
        source_agent_key: str | None = None,
        source_conversation_id: UUID | None = None,
        document_id: UUID | None = None,
        expected_sha256: str | None = None,
        expected_size: int | None = None,
    ) -> PersonalLibraryDocument:
        if is_image_document(destination_path, media_type):
            raise ValueError(IMAGE_UPLOAD_MESSAGE)
        if isinstance(source, Path) and (not source.is_file() or source.is_symlink()):
            raise PersonalLibraryNotFound("library_source_not_found")
        agent_id = self._library_scope(agent_key)
        destination = self._resolve(owner_user_id, agent_id, destination_path)
        async with get_path_lock(destination):
            existing = await self._repository.get_by_path(
                owner_user_id=owner_user_id,
                agent_id=agent_id,
                relative_path=destination_path,
            )
            if document_id is not None and existing is not None and existing.id == document_id:
                return existing
            if (existing is not None or destination.exists()) and not overwrite:
                raise PersonalLibraryConflict("library_document_exists")
            if (existing is not None and source_kind == "generated" and source_conversation_id is not None
                    and (existing.source_kind != "generated" or existing.source_conversation_id != source_conversation_id)):
                raise PersonalLibraryConflict("library_source_conflict")
            if self._durable_indexing and source_kind == "generated" and source_conversation_id is not None:
                await self._require_conversation_access(owner_user_id, source_conversation_id, action="export")
            await self._preserve_current_version(existing)
            async with self._stage_upload(source, destination) as (
                staged, size, digest,
            ):
                if ((expected_sha256 is not None and digest != expected_sha256)
                        or (expected_size is not None and size != expected_size)):
                    raise PersonalLibrarySourceDenied("knowledge_source_changed")
                timestamp = datetime.now(UTC)
                document = PersonalLibraryDocument(
                    id=existing.id if existing is not None else document_id or uuid4(),
                    owner_user_id=owner_user_id,
                    agent_id=agent_id,
                    relative_path=destination_path,
                    name=destination.name,
                    media_type=media_type,
                    size=size,
                    sha256=digest,
                    created_at=existing.created_at if existing is not None else timestamp,
                    updated_at=timestamp,
                    source_kind=existing.source_kind if existing else source_kind,
                    source_agent_key=existing.source_agent_key if existing else source_agent_key,
                    source_conversation_id=existing.source_conversation_id if existing else source_conversation_id,
                )
                previous = None
                try:
                    if existing is None:
                        self._publish_new_file(staged, destination)
                    else:
                        if destination.is_file():
                            previous = staged.with_suffix(".previous")
                            os.link(destination, previous)
                        os.replace(staged, destination)
                    saved = await self._save_published_document(
                        document, destination, previous,
                    )
                finally:
                    if previous is not None:
                        previous.unlink(missing_ok=True)
            await self._update_index(saved, destination)
        return saved

    async def capture_delivery(
        self, *, owner_user_id: UUID, source_id: UUID, source: Path,
        filename: str, media_type: str, source_kind: str,
        agent_key: str, conversation_id: UUID | None,
        expected_sha256: str | None = None, expected_size: int | None = None,
    ) -> PersonalLibraryDocument | None:
        """登记已核验的文档交付；图片只保留原对话文件，不进入知识库。"""
        if is_image_document(filename, media_type):
            return None
        if source_kind not in {"uploaded", "generated"}:
            raise ValueError("invalid_knowledge_source")
        if self._durable_indexing and source_kind == "generated" and conversation_id is not None:
            await self._require_conversation_access(owner_user_id, conversation_id, action="export")
        identifier = uuid5(owner_user_id, f"{source_kind}:{source_id}")
        existing = await self._repository.get_owned_document(
            owner_user_id=owner_user_id, document_id=identifier,
        )
        if existing is not None:
            return existing
        name = Path(filename).name
        if not name or name != filename.replace("\\", "/").rsplit("/", 1)[-1]:
            raise ValueError("invalid_library_filename")
        destination = f"{identifier}/{name}"
        return await self._copy_from_source(
            owner_user_id=owner_user_id, agent_key=None, source=source,
            destination_path=destination, media_type=media_type, overwrite=False,
            source_kind=source_kind, source_agent_key=agent_key,
            source_conversation_id=conversation_id, document_id=identifier,
            expected_sha256=expected_sha256, expected_size=expected_size,
        )

    def _trusted_attachment_path(self, attachment: AttachmentRecord) -> Path:
        """导入与下载使用相同的归属和受控路径校验。"""
        from ..app.attachments.service import resolve_owned_attachment_path
        try:
            return resolve_owned_attachment_path(
                attachment, owner_user_id=attachment.owner_user_id,
                working_dir=self._working_dir,
            )
        except (OSError, ValueError) as exc:
            raise PersonalLibraryNotFound("attachment_not_found") from exc

    def _runtime_root(self, *, owner_user_id: UUID, agent_id: str) -> Path:
        try:
            resolved = WorkspaceResolver(working_dir=self._working_dir).resolve(
                kind=WorkspaceKind.USER_RUNTIME,
                resource_id=agent_id,
                actor_user_id=owner_user_id,
            )
            return WorkspaceResolver(working_dir=self._working_dir).ensure_standard_directories(resolved)
        except ValueError as exc:
            raise PersonalLibrarySourceDenied("invalid_runtime_source") from exc

    @staticmethod
    def _resolve_runtime_source(runtime_root: Path, source_path: str) -> Path:
        try:
            source = resolve_workspace_path(runtime_root, source_path, portable=True)
        except InvalidWorkspacePath as exc:
            raise PersonalLibrarySourceDenied("invalid_runtime_source") from exc
        if not source.is_file() or source.is_symlink():
            raise PersonalLibrarySourceDenied("runtime_source_not_found")
        return source

    @staticmethod
    def _media_type_for(path: Path) -> str:
        suffix = path.suffix.casefold()
        if suffix == ".md":
            return "text/markdown"
        if suffix in {".txt", ".log"}:
            return "text/plain"
        if suffix == ".json":
            return "application/json"
        return "application/octet-stream"

    @staticmethod
    def _atomic_write(target: Path, payload: bytes, *, create_only: bool = False) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        # 临时文件与目标处于同一目录即可保证 os.replace 的原子性；不要重复
        # 目标文件名，否则深层用户资料目录在 Windows 上容易超过路径长度限制。
        temporary = target.with_name(f".{secrets.token_hex(8)}.tmp")
        try:
            temporary.write_bytes(payload)
            if create_only:
                try:
                    os.link(temporary, target)
                except FileExistsError as exc:
                    raise PersonalLibraryConflict("library_document_exists") from exc
            else:
                os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    def _resolve(self, owner_user_id: UUID, agent_id: UUID, relative_path: str) -> Path:
        try:
            return self._paths.resolve(
                user_id=owner_user_id,
                agent_id=agent_id,
                relative_path=relative_path,
            )
        except PersonalLibraryPathDenied:
            raise

    def _resolve_existing(
        self, document: PersonalLibraryDocument, *, materialize: bool = False,
    ) -> Path:
        """旧平铺目录仅在字节身份可验证时用于兼容读取。"""
        if not materialize and document.id in self._snapshot_unavailable:
            raise PersonalLibraryNotFound("library_version_unavailable")
        if not materialize and document.id in self._snapshots:
            return self._snapshots[document.id]
        owner, scope, relative = document.owner_user_id, document.agent_id, document.relative_path
        target = self._resolve(owner, scope, relative)
        if target.exists() or scope == PERSONAL_LIBRARY_SCOPE:
            return target
        try:
            legacy = resolve_legacy_source(self._working_dir.resolve(), owner, scope, relative)
            if not materialize:
                verify_bytes(legacy, sha256=document.sha256, size=document.size)
                return legacy
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as staged:
                temporary = Path(staged.name)
                try:
                    verify_bytes(legacy, sha256=document.sha256, size=document.size, output=staged)
                    staged.close()
                    try:
                        self._publish_new_file(temporary, target)
                    except PersonalLibraryConflict:
                        pass
                finally:
                    staged.close()
                    temporary.unlink(missing_ok=True)
        except (FileNotFoundError, UnsafeLibrarySource, LibraryFingerprintMismatch):
            return target
        return target
