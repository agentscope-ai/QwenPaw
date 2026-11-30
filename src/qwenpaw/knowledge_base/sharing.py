"""固定版本个人知识分享，共享接收者每次读取都重新鉴权。"""

from __future__ import annotations

import re
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from ..constant import WORKING_DIR
from ..personal_library.content_extractor import extract_searchable_text
from ..personal_library.repository import PostgresPersonalLibraryRepository
from ..persistence.database import database_session, set_request_user
from ..utils.io_utils import run_sync_io
from .legacy_catalog import KnowledgeVersionUnavailable
from .legacy_storage import resolve_object
from .presentation import deferred_index_status
from .file_policy import document_visibility_sql


class KnowledgeSharing:
    def __init__(self, schema: str, *, working_dir: Path = WORKING_DIR, session_factory=database_session):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("invalid_database_schema")
        self.schema = schema
        self.prefix = f'"{schema}"'
        self.root = Path(working_dir)
        self.sessions = session_factory

    async def candidates(self, actor: UUID, query: str):
        async with self.sessions() as db:
            await set_request_user(db, actor)
            rows = (await db.execute(text(
                f"SELECT * FROM {self.prefix}.knowledge_share_candidates(:query)"
            ), {"query": query})).mappings().all()
        return [dict(row) for row in rows]

    async def grant(self, owner: UUID, document_id: UUID, recipient: UUID, *, allow_download=False):
        repository = PostgresPersonalLibraryRepository(
            schema=self.schema, working_dir=self.root, session_factory=self.sessions,
        )
        if owner == recipient:
            raise ValueError("knowledge_share_self")
        await repository.ensure_current_version(owner_user_id=owner, document_id=document_id)
        snapshot = await repository.get_version_snapshot(owner_user_id=owner, document_id=document_id)
        async with self.sessions() as db:
            await set_request_user(db, owner)
            current = (await db.execute(text(
                f"SELECT source_kind,source_conversation_id FROM {self.prefix}.user_library_documents "
                "WHERE owner_user_id=:owner AND id=:doc FOR SHARE"
            ), {"owner": owner, "doc": document_id})).mappings().one_or_none()
            if current is None:
                raise ValueError("knowledge_document_unavailable")
            if current["source_kind"] != "uploaded" and current["source_conversation_id"] is not None:
                restricted = (await db.execute(text(
                    f"SELECT EXISTS(SELECT 1 FROM {self.prefix}.knowledge_conversation_dependencies "
                    "WHERE conversation_id=:chat)"
                ), {"chat": current["source_conversation_id"]})).scalar_one()
                if restricted:
                    raise ValueError("derived_knowledge_cannot_be_reshared")
            eligible = (await db.execute(text(
                f"SELECT {self.prefix}.knowledge_active_recipient(:id)"
            ), {"id": recipient})).scalar_one()
            if not eligible or snapshot is None:
                raise ValueError("knowledge_recipient_unavailable")
            row = (await db.execute(text(
                f"INSERT INTO {self.prefix}.knowledge_personal_shares "
                "(owner_user_id,document_id,recipient_user_id,version_id,allow_download) "
                "VALUES (:owner,:doc,:recipient,:version,:download) "
                "ON CONFLICT(owner_user_id,document_id,recipient_user_id) DO UPDATE SET "
                "version_id=EXCLUDED.version_id,allow_download=EXCLUDED.allow_download,"
                "revoked_at=NULL,updated_at=now() RETURNING *"
            ), {"owner": owner, "doc": document_id, "recipient": recipient,
                "version": snapshot.id, "download": allow_download})).mappings().one()
            return dict(row)

    async def recipients(self, owner: UUID, document_id: UUID):
        async with self.sessions() as db:
            await set_request_user(db, owner)
            rows = (await db.execute(text(
                f"SELECT s.*, {self.prefix}.knowledge_share_recipient_metadata(s.document_id,s.recipient_user_id) AS recipient "
                f"FROM {self.prefix}.knowledge_personal_shares s "
                "WHERE s.owner_user_id=:owner AND s.document_id=:doc ORDER BY s.updated_at"
            ), {"owner": owner, "doc": document_id})).mappings().all()
        return [
            {**{key: value for key, value in row.items() if key != "recipient"},
             **(row["recipient"] or {})}
            for row in rows
        ]

    async def revoke(self, owner: UUID, document_id: UUID, recipient: UUID):
        async with self.sessions() as db:
            await set_request_user(db, owner)
            await db.execute(text(
                f"UPDATE {self.prefix}.knowledge_personal_shares SET revoked_at=now(),updated_at=now() "
                "WHERE owner_user_id=:owner AND document_id=:doc AND recipient_user_id=:recipient"
            ), {"owner": owner, "doc": document_id, "recipient": recipient})
        from ..access.stream_revocation import revoke_streams

        revoke_streams(user_id=recipient)

    async def received(self, actor: UUID, *, include_images: bool = False):
        visibility = "" if include_images else f"AND ({document_visibility_sql('v.name', 'v.media_type')}) "
        async with self.sessions() as db:
            await set_request_user(db, actor)
            rows = (await db.execute(text(
                "SELECT v.id,v.owner_user_id,v.document_id,v.name,v.media_type,v.sha256,v.size,v.created_at,"
                "v.name AS relative_path,s.allow_download,s.updated_at AS shared_at,"
                f"{self.prefix}.knowledge_shared_source_metadata(s.owner_user_id,s.document_id,s.version_id) AS provenance "
                f"FROM {self.prefix}.knowledge_personal_shares s "
                f"JOIN {self.prefix}.knowledge_versions v ON v.owner_user_id=s.owner_user_id AND v.id=s.version_id "
                "WHERE s.recipient_user_id=:actor AND s.revoked_at IS NULL "
                f"AND {self.prefix}.knowledge_can_read_version(v.owner_user_id,v.id) "
                f"{visibility}"
                "ORDER BY s.updated_at DESC,v.id"
            ), {"actor": actor})).mappings().all()
        return [
            {**{key: value for key, value in row.items() if key != "provenance"},
             "source_kind": "unknown", **(row["provenance"] or {}),
             "index_status": deferred_index_status(row["name"], row["size"])}
            for row in rows
        ]

    async def version(self, actor: UUID, version_id: UUID, *, download=False):
        rows = await self.received(actor, include_images=True)
        row = next((item for item in rows if item["id"] == version_id), None)
        if row is None or download and not row["allow_download"]:
            raise KnowledgeVersionUnavailable("knowledge_access_denied")
        path = await run_sync_io(
            resolve_object, self.root, row["owner_user_id"],
            sha256=row["sha256"], size=row["size"],
        )
        return row, path

    async def authorized(self, actor: UUID, version_id: UUID, *, download=False) -> bool:
        return any(row["id"] == version_id and (not download or row["allow_download"])
                   for row in await self.received(actor, include_images=True))

    async def read(self, actor: UUID, version_id: UUID, *, offset=0, limit=65_536):
        row, path = await self.version(actor, version_id)
        content = await run_sync_io(
            extract_searchable_text, path, filename=row["name"], max_characters=8_000_000,
        )
        payload = content.encode("utf-8")
        start = min(offset, len(payload))
        while start < len(payload) and payload[start] & 0xC0 == 0x80:
            start += 1
        part = payload[start:start + limit].decode("utf-8", errors="ignore")
        next_offset = start + len(part.encode("utf-8"))
        # 解析期间也可能发生收回，返回前再次验证。
        await self.version(actor, version_id)
        return {"id": row["id"], "document_id": row["document_id"], "name": row["name"],
                "content": part, "offset": start,
                "next_offset": next_offset if next_offset < len(payload) else None,
                "truncated": next_offset < len(payload),
                "knowledge_dependency": {
                    "source": "shared", "owner_user_id": str(row["owner_user_id"]),
                    "version_id": str(version_id),
                }}
