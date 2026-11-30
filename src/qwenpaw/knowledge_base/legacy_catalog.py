# -*- coding: utf-8 -*-
"""个人旧资料的只读盘点与可重复回填。"""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid5

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..persistence.database import database_session, set_request_user
from ..personal_library.models import (
    PERSONAL_LIBRARY_SCOPE,
    PersonalLibraryDocument,
)
from ..utils.io_utils import run_sync_io
from .index_jobs import enqueue_index_job
from .legacy_storage import (
    LibraryFingerprintMismatch,
    UnsafeLibrarySource,
    publish_object,
    remove_object,
    resolve_legacy_source,
    resolve_object,
    verify_bytes,
)

_SCHEMA = re.compile(r"[a-z][a-z0-9_]{0,62}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class KnowledgeVersionUnavailable(ValueError):
    """授权的文档或版本无法解析到经核验的原件。"""


@dataclass(frozen=True, slots=True)
class KnowledgeVersionSnapshot:
    id: UUID
    document_id: UUID
    owner_user_id: UUID
    name: str
    relative_path: str
    media_type: str
    sha256: str
    size: int
    created_at: datetime
    path: Path


@dataclass(frozen=True, slots=True)
class LegacyLibraryResult:
    legacy_id: UUID
    status: str
    size: int
    object_created: bool = False


@dataclass(frozen=True, slots=True)
class LegacyLibraryBatch:
    results: tuple[LegacyLibraryResult, ...]
    next_after_id: UUID | None
    deleted: int


@dataclass(frozen=True, slots=True)
class KnowledgeObjectPurge:
    deleted_objects: int = 0
    deleted_bytes: int = 0
    retained_objects: int = 0
    missing_objects: int = 0


class LegacyLibraryCatalog:
    """在所有者事务里逐页核对旧登记，不作为在线 ACL 或读取入口。"""

    def __init__(
        self,
        *,
        schema: str,
        working_dir: Path,
        session_factory: SessionFactory = database_session,
    ) -> None:
        if not _SCHEMA.fullmatch(schema):
            raise ValueError("invalid_database_schema")
        self._schema = f'"{schema}"'
        self._schema_name = schema
        self._working_dir = working_dir.resolve()
        self._sessions = session_factory

    @staticmethod
    async def lock_owner(session: AsyncSession, owner_user_id: UUID) -> None:
        """发布、登记和回收共用所有者锁；调用方必须先于文档行锁获取。"""
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"knowledge-object-owner:{owner_user_id}"},
        )

    async def register_document(
        self,
        session: AsyncSession,
        document: PersonalLibraryDocument,
    ) -> UUID:
        """将原件快照和版本登记在调用方的元数据事务中。"""
        await self.lock_owner(session, document.owner_user_id)
        result = await run_sync_io(self._check_file, document, True)
        if result.status != "mapped":
            raise KnowledgeVersionUnavailable(
                f"knowledge_source_{result.status}"
            )
        version_id = await self._save_record(session, document, result)
        if version_id is None:
            raise KnowledgeVersionUnavailable("knowledge_document_deleted")
        return version_id

    async def retire_document(
        self,
        session: AsyncSession,
        document: PersonalLibraryDocument,
    ) -> None:
        await self.lock_owner(session, document.owner_user_id)
        # 未回填的旧资料也保留可核对的最后版本指纹；不再发布或复制原件。
        await self._save_record(
            session,
            document,
            LegacyLibraryResult(document.id, "mapped", document.size),
        )
        await self._save_record(
            session,
            document,
            LegacyLibraryResult(document.id, "deleted", document.size),
        )

    async def purge_document_objects(
        self, *, owner_user_id: UUID, document_id: UUID
    ) -> KnowledgeObjectPurge:
        """回收已删除文档的独占内容，保留版本和撤权墓碑以阻止旧入口复活。"""
        schema = self._schema
        deleted_objects = deleted_bytes = retained_objects = (
            missing_objects
        ) = 0
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            await self.lock_owner(session, owner_user_id)
            retired = (
                await session.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM "
                        f"{schema}.knowledge_legacy_library_mappings m "
                        "WHERE m.owner_user_id=:owner "
                        "AND m.legacy_id=:document AND m.status='deleted' "
                        "AND NOT EXISTS(SELECT 1 FROM "
                        f"{schema}.user_library_documents d "
                        "WHERE d.owner_user_id=m.owner_user_id "
                        "AND d.id=m.legacy_id))"
                    ),
                    {"owner": owner_user_id, "document": document_id},
                )
            ).scalar_one()
            if not retired:
                raise KnowledgeVersionUnavailable(
                    "knowledge_document_not_deleted"
                )
            objects = (
                (
                    await session.execute(
                        text(
                            "SELECT DISTINCT v.sha256,v.size,EXISTS(SELECT 1 "
                            f"FROM {schema}.knowledge_versions other "
                            f"JOIN {schema}.user_library_documents d "
                            "ON d.owner_user_id=other.owner_user_id "
                            "AND d.id=other.document_id "
                            "WHERE other.owner_user_id=v.owner_user_id "
                            "AND other.sha256=v.sha256 "
                            "AND other.size=v.size) AS retained "
                            f"FROM {schema}.knowledge_versions v "
                            "WHERE v.owner_user_id=:owner "
                            "AND v.document_id=:document "
                            "ORDER BY v.sha256,v.size"
                        ),
                        {"owner": owner_user_id, "document": document_id},
                    )
                )
                .mappings()
                .all()
            )
            for record in objects:
                if record["retained"]:
                    retained_objects += 1
                elif await run_sync_io(
                    remove_object,
                    self._working_dir,
                    owner_user_id,
                    sha256=record["sha256"],
                    size=record["size"],
                ):
                    deleted_objects += 1
                    deleted_bytes += record["size"]
                else:
                    missing_objects += 1
        return KnowledgeObjectPurge(
            deleted_objects, deleted_bytes, retained_objects, missing_objects
        )

    async def get_snapshot(
        self,
        *,
        owner_user_id: UUID,
        document_id: UUID,
        version_id: UUID | None = None,
    ) -> KnowledgeVersionSnapshot | None:
        """返回权限有效的不可变版本，只有未迁移的旧记录允许旧入口读取。"""
        schema = self._schema
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            result = await session.execute(
                text(
                    "SELECT d.agent_id, m.status, v.id, v.name, v.relative_path, v.media_type, "
                    "v.sha256, v.size, v.created_at "
                    f"FROM {schema}.user_library_documents d "
                    f"LEFT JOIN {schema}.knowledge_legacy_library_mappings m "
                    "ON m.owner_user_id = d.owner_user_id AND m.legacy_id = d.id "
                    f"LEFT JOIN {schema}.knowledge_versions v "
                    "ON v.owner_user_id = d.owner_user_id AND v.document_id = d.id "
                    "AND v.id = coalesce(CAST(:version AS uuid), m.version_id) "
                    "WHERE d.owner_user_id = :owner AND d.id = :document",
                ),
                {
                    "owner": owner_user_id,
                    "document": document_id,
                    "version": version_id,
                },
            )
            row = result.mappings().one_or_none()
        if row is None:
            raise KnowledgeVersionUnavailable("knowledge_document_not_found")
        if (
            row["status"] is None
            and version_id is None
            and row["agent_id"] != PERSONAL_LIBRARY_SCOPE
        ):
            return None
        if row["status"] != "mapped" or row["id"] is None:
            raise KnowledgeVersionUnavailable("knowledge_version_not_found")
        try:
            path = await run_sync_io(
                resolve_object,
                self._working_dir,
                owner_user_id,
                sha256=row["sha256"],
                size=row["size"],
            )
        except (OSError, ValueError) as exc:
            raise KnowledgeVersionUnavailable(
                "knowledge_object_unavailable"
            ) from exc
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            active = (
                await session.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 "
                        f"FROM {schema}.user_library_documents d "
                        f"JOIN {schema}.knowledge_legacy_library_mappings m "
                        "ON m.owner_user_id=d.owner_user_id AND m.legacy_id=d.id "
                        "WHERE d.owner_user_id=:owner AND d.id=:document AND m.status='mapped' "
                        "AND (:explicit_version OR m.version_id=:version))",
                    ),
                    {
                        "owner": owner_user_id,
                        "document": document_id,
                        "version": row["id"],
                        "explicit_version": version_id is not None,
                    },
                )
            ).scalar_one()
        if not active:
            raise KnowledgeVersionUnavailable("knowledge_version_not_found")
        return KnowledgeVersionSnapshot(
            id=row["id"],
            document_id=document_id,
            owner_user_id=owner_user_id,
            name=row["name"],
            relative_path=row["relative_path"],
            media_type=row["media_type"],
            sha256=row["sha256"],
            size=row["size"],
            created_at=row["created_at"],
            path=path,
        )

    async def process(
        self,
        *,
        owner_user_id: UUID,
        apply: bool = False,
        after_id: UUID | None = None,
        limit: int = 100,
    ) -> LegacyLibraryBatch:
        if not 1 <= limit <= 500:
            raise ValueError("invalid_library_migration_batch_size")
        schema = self._schema
        documents = f"{schema}.user_library_documents"
        mappings = f"{schema}.knowledge_legacy_library_mappings"
        async with self._sessions() as session:
            if not apply:
                await session.execute(
                    text(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                    )
                )
            await set_request_user(session, owner_user_id)
            if apply:
                await self.lock_owner(session, owner_user_id)
            deleted = 0
            if apply and after_id is None:
                retirement = await session.execute(
                    text(
                        f"UPDATE {mappings} m SET status = 'deleted', "
                        "version_id = NULL, checked_at = now() "
                        "WHERE m.owner_user_id = :owner AND m.status <> 'deleted' "
                        f"AND NOT EXISTS (SELECT 1 FROM {documents} d "
                        "WHERE d.owner_user_id = m.owner_user_id AND d.id = m.legacy_id)",
                    ),
                    {"owner": owner_user_id},
                )
                deleted = retirement.rowcount
            has_mappings = (
                apply
                or (
                    await session.execute(
                        text(
                            "SELECT to_regclass(:mappings) IS NOT NULL",
                        ),
                        {"mappings": mappings},
                    )
                ).scalar_one()
            )
            has_index_queue = (
                apply
                and (
                    await session.execute(
                        text(
                            "SELECT to_regclass(:queue) IS NOT NULL",
                        ),
                        {"queue": f"{schema}.knowledge_index_jobs"},
                    )
                ).scalar_one()
            )
            mapping_projection = (
                "m.status AS mapping_status, "
                "m.legacy_updated_at=d.updated_at AND m.legacy_relative_path=d.relative_path "
                "AND m.legacy_agent_id=d.agent_id AS mapping_matches_metadata"
                if has_mappings
                else "NULL AS mapping_status, false AS mapping_matches_metadata"
            )
            mapping_join = (
                f"LEFT JOIN {mappings} m ON m.owner_user_id=d.owner_user_id AND m.legacy_id=d.id "
                if has_mappings
                else ""
            )
            lock_clause = " FOR UPDATE OF d" if apply else ""
            records = (
                (
                    await session.execute(
                        text(
                            f"SELECT d.*, {mapping_projection} FROM {documents} d {mapping_join}"
                            "WHERE d.owner_user_id = :owner "
                            "AND (CAST(:after_id AS uuid) IS NULL OR d.id > :after_id) "
                            f"ORDER BY d.id LIMIT :page_size{lock_clause}",
                        ),
                        {
                            "owner": owner_user_id,
                            "after_id": after_id,
                            "page_size": limit + 1,
                        },
                    )
                )
                .mappings()
                .all()
            )
            results = []
            for record in records[:limit]:
                values = dict(record)
                mapping_status = values.pop("mapping_status")
                mapping_matches_metadata = values.pop(
                    "mapping_matches_metadata"
                )
                document = PersonalLibraryDocument(**values)
                if mapping_status == "deleted":
                    results.append(
                        LegacyLibraryResult(
                            document.id, "deleted", document.size
                        )
                    )
                    continue
                if mapping_status == "mapped" and mapping_matches_metadata:
                    try:
                        await run_sync_io(
                            resolve_object,
                            self._working_dir,
                            owner_user_id,
                            sha256=document.sha256,
                            size=document.size,
                        )
                    except (OSError, ValueError):
                        pass
                    else:
                        if has_index_queue:
                            await enqueue_index_job(
                                session,
                                self._schema_name,
                                document,
                                force=False,
                            )
                        results.append(
                            LegacyLibraryResult(
                                document.id,
                                "mapped" if apply else "ready",
                                document.size,
                            )
                        )
                        continue
                result = await run_sync_io(self._check_file, document, apply)
                if apply:
                    await self._save_record(session, document, result)
                    if has_index_queue and result.status == "mapped":
                        await enqueue_index_job(
                            session, self._schema_name, document, force=False
                        )
                results.append(result)
        next_after_id = results[-1].legacy_id if len(records) > limit else None
        return LegacyLibraryBatch(tuple(results), next_after_id, deleted)

    def _check_file(
        self, document: PersonalLibraryDocument, apply: bool
    ) -> LegacyLibraryResult:
        created = False
        try:
            if not _SHA256.fullmatch(document.sha256) or document.size < 0:
                raise LibraryFingerprintMismatch("invalid_library_digest")
            source = resolve_legacy_source(
                self._working_dir,
                document.owner_user_id,
                document.agent_id,
                document.relative_path,
            )
            if apply:
                created = publish_object(
                    self._working_dir,
                    document.owner_user_id,
                    source,
                    sha256=document.sha256,
                    size=document.size,
                )
            else:
                verify_bytes(
                    source, sha256=document.sha256, size=document.size
                )
            state = "mapped" if apply else "ready"
        except FileNotFoundError:
            state = "missing"
        except UnsafeLibrarySource:
            state = "unsafe"
        except LibraryFingerprintMismatch:
            state = "mismatch"
        except OSError:
            state = "unreadable"
        return LegacyLibraryResult(document.id, state, document.size, created)

    async def _save_record(
        self,
        session: AsyncSession,
        document: PersonalLibraryDocument,
        result: LegacyLibraryResult,
    ) -> UUID | None:
        schema = self._schema
        version_id = None
        values = {
            "owner": document.owner_user_id,
            "document": document.id,
            "agent": document.agent_id,
            "name": document.name,
            "relative_path": document.relative_path,
            "mime": document.media_type,
            "sha256": document.sha256,
            "size": document.size,
            "created_at": document.created_at,
            "updated_at": document.updated_at,
            "status": result.status,
        }
        if result.status == "mapped":
            version_id = uuid5(
                document.id,
                repr(
                    (
                        document.sha256,
                        document.size,
                        document.name,
                        document.relative_path,
                        document.media_type,
                    )
                ),
            )
            await session.execute(
                text(
                    f"INSERT INTO {schema}.knowledge_objects (owner_user_id, sha256, size) "
                    "VALUES (:owner, :sha256, :size) ON CONFLICT DO NOTHING",
                ),
                values,
            )
            await session.execute(
                text(
                    f"INSERT INTO {schema}.knowledge_documents "
                    "(owner_user_id, id, name, relative_path, created_at, updated_at) "
                    "VALUES (:owner, :document, :name, :relative_path, :created_at, :updated_at) "
                    "ON CONFLICT (owner_user_id, id) DO UPDATE SET name = EXCLUDED.name, "
                    "relative_path = EXCLUDED.relative_path, updated_at = EXCLUDED.updated_at",
                ),
                values,
            )
            await session.execute(
                text(
                    f"INSERT INTO {schema}.knowledge_versions "
                    "(owner_user_id, id, document_id, sha256, size, name, relative_path, media_type, created_at) "
                    "VALUES (:owner, :version, :document, :sha256, :size, :name, :relative_path, :mime, :updated_at) "
                    "ON CONFLICT DO NOTHING",
                ),
                {**values, "version": version_id},
            )
        result = await session.execute(
            text(
                f"INSERT INTO {schema}.knowledge_legacy_library_mappings AS m "
                "(owner_user_id, legacy_id, legacy_agent_id, version_id, legacy_relative_path, legacy_updated_at, status) "
                "VALUES (:owner, :document, :agent, :version, :relative_path, :updated_at, :status) "
                "ON CONFLICT (owner_user_id, legacy_id) DO UPDATE SET "
                "legacy_agent_id = EXCLUDED.legacy_agent_id, version_id = EXCLUDED.version_id, "
                "legacy_relative_path = EXCLUDED.legacy_relative_path, legacy_updated_at = EXCLUDED.legacy_updated_at, "
                "status = EXCLUDED.status, checked_at = now() WHERE m.status <> 'deleted' "
                "RETURNING version_id",
            ),
            {**values, "version": version_id},
        )
        return result.scalar_one_or_none()
