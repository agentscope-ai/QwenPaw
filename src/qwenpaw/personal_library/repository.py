# -*- coding: utf-8 -*-
"""PostgreSQL metadata repository for isolated personal libraries."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..constant import WORKING_DIR
from ..knowledge_base.index_jobs import KnowledgeIndexJobs, enqueue_index_job
from ..knowledge_base.file_policy import document_type_sql, document_visibility_sql
from ..knowledge_base.legacy_catalog import (
    KnowledgeVersionSnapshot, KnowledgeVersionUnavailable, LegacyLibraryCatalog,
)
from ..persistence.database import database_session, set_request_user
from ..utils.io_utils import run_sync_io
from .models import PersonalLibraryDocument

_SAFE_SCHEMA = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class PostgresPersonalLibraryRepository:
    """Persist document metadata while applying the request owner to RLS."""

    def __init__(
        self,
        *,
        schema: str = "qwenpaw",
        session_factory: SessionFactory = database_session,
        working_dir: Path = WORKING_DIR,
    ) -> None:
        normalized = schema.strip().lower()
        if not _SAFE_SCHEMA.fullmatch(normalized):
            raise ValueError("invalid_database_schema")
        self._documents_table = f'"{normalized}".user_library_documents'
        self._mappings_table = f'"{normalized}".knowledge_legacy_library_mappings'
        self._versions_table = f'"{normalized}".knowledge_versions'
        self._schema = normalized
        self._session_factory = session_factory
        self.working_dir = working_dir.resolve()
        self.durable_indexing = True
        self.index_jobs = KnowledgeIndexJobs(normalized, session_factory)
        self._catalog = LegacyLibraryCatalog(
            schema=normalized, working_dir=self.working_dir, session_factory=session_factory,
        )

    def _current_metadata_join(self) -> str:
        """列表批量关联可信当前版本，不读取原件或猜测旧版本。"""
        return (
            f"FROM {self._documents_table} d "
            f"LEFT JOIN {self._mappings_table} m ON m.owner_user_id=d.owner_user_id "
            "AND m.legacy_id=d.id AND m.status='mapped' "
            "AND m.legacy_updated_at=d.updated_at AND m.legacy_relative_path=d.relative_path "
            f"LEFT JOIN {self._versions_table} v ON v.owner_user_id=d.owner_user_id "
            "AND v.id=m.version_id AND v.document_id=d.id "
            "AND v.sha256=d.sha256 AND v.size=d.size "
        )

    async def get_owned_document(
        self, *, owner_user_id: UUID, document_id: UUID,
    ) -> PersonalLibraryDocument | None:
        """稳定资料 ID 按所有者读取，不依赖原智能体仍可运行。"""
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            row = (await session.execute(text(
                "SELECT d.*, v.id AS version_id " + self._current_metadata_join() +
                "WHERE d.owner_user_id = :owner_user_id AND d.id = :document_id "
                f"AND NOT EXISTS (SELECT 1 FROM {self._mappings_table} m "
                "WHERE m.owner_user_id = d.owner_user_id AND m.legacy_id = d.id AND m.status = 'deleted')"
            ), {"owner_user_id": owner_user_id, "document_id": document_id})).mappings().one_or_none()
        return None if row is None else self._document_from_row(row)

    async def get_version_snapshot(
        self, *, owner_user_id: UUID, document_id: UUID, version_id: UUID | None = None,
    ) -> KnowledgeVersionSnapshot | None:
        """读取本人已映射的不可变原件，历史状态由当前映射约束。"""
        return await self._catalog.get_snapshot(
            owner_user_id=owner_user_id, document_id=document_id, version_id=version_id,
        )

    async def document_for_version(self, owner_user_id: UUID, version_id: UUID):
        async with self._session_factory() as db:
            await set_request_user(db, owner_user_id)
            row = (await db.execute(text(
                f'SELECT d.* FROM {self._documents_table} d JOIN "{self._schema}".knowledge_versions v '
                "ON v.document_id=d.id AND v.owner_user_id=d.owner_user_id "
                "WHERE v.id=:version AND d.owner_user_id=:owner"
            ), {"version": version_id, "owner": owner_user_id})).mappings().one_or_none()
        return self._document_from_row(row) if row is not None else None

    async def ensure_current_version(
        self, *, owner_user_id: UUID, document_id: UUID,
    ) -> None:
        """在修改旧原件前补齐其首次版本，避免用当前字节猜测历史。"""
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            await self._catalog.lock_owner(session, owner_user_id)
            rows = await session.execute(text(
                f"SELECT d.*, m.status AS mapping_status FROM {self._documents_table} d "
                f"LEFT JOIN {self._mappings_table} m ON "
                "m.owner_user_id=d.owner_user_id AND m.legacy_id=d.id "
                "WHERE d.id=:id AND d.owner_user_id=:owner FOR UPDATE OF d",
            ), {"id": document_id, "owner": owner_user_id})
            row = rows.mappings().one_or_none()
            if row is None or row["mapping_status"] == "deleted":
                raise KnowledgeVersionUnavailable("knowledge_document_not_found")
            if row["mapping_status"] != "mapped":
                await self._catalog.register_document(session, self._document_from_row(row))

    async def get_document(
        self,
        *,
        owner_user_id: UUID,
        agent_id: UUID,
        document_id: UUID,
    ) -> PersonalLibraryDocument | None:
        statement = text(
            f"SELECT * FROM {self._documents_table} "
            "WHERE owner_user_id = :owner_user_id AND agent_id = :agent_id AND id = :document_id"
        )
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            row = (
                await session.execute(
                    statement,
                    {"owner_user_id": owner_user_id, "agent_id": agent_id, "document_id": document_id},
                )
            ).mappings().one_or_none()
        return None if row is None else self._document_from_row(row)

    async def get_by_path(
        self,
        *,
        owner_user_id: UUID,
        agent_id: UUID,
        relative_path: str,
    ) -> PersonalLibraryDocument | None:
        statement = text(
            f"SELECT * FROM {self._documents_table} "
            "WHERE owner_user_id = :owner_user_id AND agent_id = :agent_id AND relative_path = :relative_path"
        )
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            row = (
                await session.execute(
                    statement,
                    {"owner_user_id": owner_user_id, "agent_id": agent_id, "relative_path": relative_path},
                )
            ).mappings().one_or_none()
        return None if row is None else self._document_from_row(row)

    async def list_documents(
        self,
        *,
        owner_user_id: UUID,
        agent_id: UUID | None,
    ) -> list[PersonalLibraryDocument]:
        agent_filter = "" if agent_id is None else "AND d.agent_id = :agent_id "
        statement = text(
            "SELECT d.*, v.id AS version_id " + self._current_metadata_join() +
            f"WHERE d.owner_user_id = :owner_user_id {agent_filter}"
            f"AND ({document_visibility_sql('d.name', 'd.media_type')}) "
            f"AND NOT EXISTS (SELECT 1 FROM {self._mappings_table} retired "
            "WHERE retired.owner_user_id=d.owner_user_id AND retired.legacy_id=d.id AND retired.status='deleted') "
            "ORDER BY d.relative_path ASC, d.id"
        )
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            rows = (
                await session.execute(statement, {"owner_user_id": owner_user_id, "agent_id": agent_id})
            ).mappings().all()
        return [self._document_from_row(row) for row in rows]

    async def list_documents_page(
        self, *, owner_user_id: UUID, agent_id: UUID | None, query: str,
        offset: int, limit: int, source_kind: str | None = None,
        folder_id: UUID | None = None, root_only: bool = False,
        file_type: str | None = None,
    ) -> tuple[list[PersonalLibraryDocument], int]:
        """按文件路径搜索并分页；通配字符按普通文本处理。"""
        agent_filter = "" if agent_id is None else "AND d.agent_id = :agent_id "
        where = f"WHERE d.owner_user_id = :owner_user_id {agent_filter}"
        where += (
            f"AND NOT EXISTS (SELECT 1 FROM {self._mappings_table} retired "
            "WHERE retired.owner_user_id=d.owner_user_id AND retired.legacy_id=d.id AND retired.status='deleted') "
        )
        if query:
            where += "AND strpos(lower(d.relative_path), lower(:query)) > 0 "
        where += f"AND ({document_visibility_sql('d.name', 'd.media_type')}) "
        if file_type is not None:
            where += f"AND ({document_type_sql(file_type)}) "
        if source_kind is not None:
            where += "AND d.source_kind = :source_kind "
        if folder_id is not None:
            where += "AND d.folder_id = :folder_id "
        elif root_only:
            where += "AND d.folder_id IS NULL "
        params = dict(owner_user_id=owner_user_id, agent_id=agent_id,
                      query=query, offset=offset, limit=limit, source_kind=source_kind,
                      folder_id=folder_id)
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            total = (await session.execute(
                text(f"SELECT count(*) FROM {self._documents_table} d {where}"), params,
            )).scalar_one()
            rows = (await session.execute(text(
                "SELECT d.*, v.id AS version_id " + self._current_metadata_join() + where +
                "ORDER BY lower(d.relative_path), d.relative_path, d.id "
                "LIMIT :limit OFFSET :offset"
            ), params)).mappings().all()
        return [self._document_from_row(row) for row in rows], total

    async def folder_exists(self, *, owner_user_id: UUID, folder_id: UUID) -> bool:
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            return bool((await session.execute(text(
                f'SELECT EXISTS(SELECT 1 FROM "{self._schema}".personal_knowledge_folders '
                "WHERE owner_user_id=:owner AND id=:id)"
            ), {"owner": owner_user_id, "id": folder_id})).scalar_one())

    async def list_versions(self, *, owner_user_id: UUID, document_id: UUID) -> list[dict]:
        """历史版本只向仍持有文档的本人提供，不返回存储路径。"""
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            rows = (await session.execute(text(
                f"SELECT v.id,v.document_id,v.name,v.media_type,v.size,v.created_at,"
                "(v.id=m.version_id) AS current "
                f"FROM {self._documents_table} d JOIN {self._mappings_table} m "
                "ON m.owner_user_id=d.owner_user_id AND m.legacy_id=d.id AND m.status='mapped' "
                f"JOIN {self._versions_table} v ON v.owner_user_id=d.owner_user_id AND v.document_id=d.id "
                "WHERE d.owner_user_id=:owner AND d.id=:document "
                "ORDER BY v.created_at DESC,v.id DESC"
            ), {"owner": owner_user_id, "document": document_id})).mappings().all()
        return [dict(row) for row in rows]

    async def save_document(
        self,
        document: PersonalLibraryDocument,
    ) -> PersonalLibraryDocument:
        statement = text(
            f"INSERT INTO {self._documents_table} AS d ("
            "id, owner_user_id, agent_id, relative_path, name, media_type, size, sha256, "
            "created_at, updated_at, source_kind, source_agent_key, source_conversation_id, folder_id"
            ") VALUES ("
            ":id, :owner_user_id, :agent_id, :relative_path, :name, :media_type, :size, "
            ":sha256, :created_at, :updated_at, :source_kind, :source_agent_key, :source_conversation_id, :folder_id"
            ") ON CONFLICT (id) DO UPDATE SET "
            "relative_path = EXCLUDED.relative_path, name = EXCLUDED.name, "
            "media_type = EXCLUDED.media_type, "
            "size = EXCLUDED.size, sha256 = EXCLUDED.sha256, "
            "updated_at = EXCLUDED.updated_at, source_kind = EXCLUDED.source_kind, "
            "source_agent_key = EXCLUDED.source_agent_key, source_conversation_id = EXCLUDED.source_conversation_id, "
            "folder_id = COALESCE(EXCLUDED.folder_id,d.folder_id) "
            "WHERE d.owner_user_id = EXCLUDED.owner_user_id AND d.agent_id = EXCLUDED.agent_id "
            "RETURNING *"
        )
        params = {
            "id": document.id,
            "owner_user_id": document.owner_user_id,
            "agent_id": document.agent_id,
            "relative_path": document.relative_path,
            "name": document.name,
            "media_type": document.media_type,
            "size": document.size,
            "sha256": document.sha256,
            "created_at": document.created_at,
            "updated_at": document.updated_at,
            "source_kind": document.source_kind,
            "source_agent_key": document.source_agent_key,
            "source_conversation_id": document.source_conversation_id,
            "folder_id": document.folder_id,
        }
        async with self._session_factory() as session:
            await set_request_user(session, document.owner_user_id)
            await self._catalog.lock_owner(session, document.owner_user_id)
            row = (await session.execute(statement, params)).mappings().one()
            saved = self._document_from_row(row)
            version_id = await self._catalog.register_document(session, saved)
            saved = replace(saved, version_id=version_id)
            await enqueue_index_job(session, self._schema, saved)
        return saved

    async def enqueue_index_rebuild(
        self, owner_user_id: UUID, documents: Sequence[PersonalLibraryDocument],
    ) -> None:
        """重新安排当前用户未变更的文档，拒绝使用过期摘要调度任务。"""
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            for document in documents:
                if document.owner_user_id != owner_user_id:
                    continue
                params = {"id": document.id, "owner": owner_user_id, "sha": document.sha256}
                present = await session.execute(text(
                    f"SELECT id FROM {self._documents_table} "
                    "WHERE id=:id AND owner_user_id=:owner AND sha256=:sha FOR SHARE",
                ), params)
                if present.scalar_one_or_none() is None:
                    continue
                await enqueue_index_job(session, self._schema, document)
                await session.execute(text(
                    f"UPDATE {self.index_jobs.table} SET state='pending', claim=NULL, "
                    "lease_until=NULL, attempts=0, updated_at=now() "
                    "WHERE document_id=:id AND owner_user_id=:owner AND sha256=:sha",
                ), params)

    async def delete_document(
        self,
        *,
        owner_user_id: UUID,
        agent_id: UUID,
        document_id: UUID,
        expected_updated_at: datetime | None = None,
        prepare_cleanup=None,
    ) -> bool:
        statement = text(
            f"DELETE FROM {self._documents_table} "
            "WHERE owner_user_id = :owner_user_id AND agent_id = :agent_id AND id = :document_id "
            "AND (CAST(:expected AS timestamptz) IS NULL OR updated_at=:expected) "
            "RETURNING *"
        )
        async with self._session_factory() as session:
            await set_request_user(session, owner_user_id)
            await self._catalog.lock_owner(session, owner_user_id)
            row = (await session.execute(
                statement,
                {"owner_user_id": owner_user_id, "agent_id": agent_id, "document_id": document_id,
                 "expected": expected_updated_at},
            )).mappings().one_or_none()
            if row is None:
                return False
            document = self._document_from_row(row)
            if prepare_cleanup is not None:
                await run_sync_io(prepare_cleanup, document)
            await self._catalog.retire_document(session, document)
        return True

    async def cleanup_deleted_files(self, document: PersonalLibraryDocument, cleanup) -> bool:
        """核对持久清理意图，持锁防止回收与资料登记互相覆盖。"""
        async with self._session_factory() as session:
            await set_request_user(session, document.owner_user_id)
            await self._catalog.lock_owner(session, document.owner_user_id)
            authorized = (await session.execute(text(
                f"SELECT EXISTS (SELECT 1 FROM {self._mappings_table} m "
                "WHERE m.owner_user_id=:owner AND m.legacy_id=:id AND m.status='deleted' "
                "AND m.legacy_agent_id=:agent AND m.legacy_relative_path=:path "
                "AND m.legacy_updated_at=:updated "
                f"AND NOT EXISTS (SELECT 1 FROM {self._documents_table} d "
                "WHERE d.owner_user_id=:owner AND d.id=:id) "
                f"AND EXISTS (SELECT 1 FROM {self._versions_table} v "
                "WHERE v.owner_user_id=:owner AND v.document_id=:id "
                "AND v.sha256=:sha AND v.size=:size AND v.relative_path=:path))"
            ), {"owner": document.owner_user_id, "id": document.id,
                "agent": document.agent_id, "path": document.relative_path,
                "updated": document.updated_at, "sha": document.sha256, "size": document.size})).scalar_one()
            if not authorized:
                return False
            # 平铺旧原件可能由不同旧 Agent 登记共用，按实际存储范围保护。
            references = (await session.execute(text(
                f"SELECT agent_id,relative_path FROM {self._documents_table} "
                "WHERE owner_user_id=:owner"
            ), {"owner": document.owner_user_id})).all()
            await run_sync_io(cleanup, document, references)
        return True

    async def purge_deleted_objects(self, *, owner_user_id: UUID, document_id: UUID):
        return await self._catalog.purge_document_objects(
            owner_user_id=owner_user_id, document_id=document_id,
        )

    @staticmethod
    def _document_from_row(row) -> PersonalLibraryDocument:
        return PersonalLibraryDocument(
            id=row["id"],
            owner_user_id=row["owner_user_id"],
            agent_id=row["agent_id"],
            relative_path=row["relative_path"],
            name=row["name"],
            media_type=row["media_type"],
            size=row["size"],
            sha256=row["sha256"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            source_kind=row.get("source_kind", "unknown"),
            source_agent_key=row.get("source_agent_key"),
            source_conversation_id=row.get("source_conversation_id"),
            version_id=row.get("version_id"),
            folder_id=row.get("folder_id"),
        )
