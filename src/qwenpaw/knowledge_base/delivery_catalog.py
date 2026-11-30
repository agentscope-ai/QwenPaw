# -*- coding: utf-8 -*-
"""盘点与回填可信的历史附件和明确发送过的交付。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid5

from sqlalchemy import text

from ..access.agent_repository import agent_database_id
from ..app.attachments.service import resolve_owned_attachment_path
from ..app.chats.repo.conversation import AttachmentRecord, MessageRecord
from ..app.chats.repo.postgres_repo import PostgresConversationRepository
from ..artifacts.models import AgentArtifact
from ..artifacts.repository import PostgresArtifactRepository
from ..artifacts.service import ArtifactService
from ..persistence.database import database_session, set_request_user
from ..personal_library.repository import PostgresPersonalLibraryRepository
from ..personal_library.service import (
    PersonalLibraryConflict,
    PersonalLibraryNotFound,
    PersonalLibraryService,
    PersonalLibrarySourceDenied,
)
from ..utils.io_utils import run_sync_io
from .legacy_catalog import KnowledgeVersionUnavailable
from .file_policy import is_image_document
from .legacy_storage import (
    LibraryFingerprintMismatch,
    UnsafeLibrarySource,
    verify_bytes,
)

DeliveryKind = Literal["attachments", "artifacts"]


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    source_id: UUID
    status: str
    size: int
    document_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class DeliveryBatch:
    results: tuple[DeliveryResult, ...]
    next_after_id: UUID | None


def _references_attachment(
    message: MessageRecord, attachment_id: UUID
) -> bool:
    content = message.content.get("content")
    if not isinstance(content, list):
        return False
    canonical = f"/api/console/attachments/{attachment_id}"
    return any(
        isinstance(part, dict)
        and part.get("type") in {"file", "image"}
        and (
            str(part.get("attachment_id") or "") == str(attachment_id)
            or part.get("file_url") == canonical
            or part.get("image_url") == canonical
        )
        for part in content
    )


class DeliveryCatalog:
    def __init__(
        self,
        *,
        schema: str,
        working_dir: Path,
        session_factory=database_session,
    ):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("invalid_database_schema")
        self._schema = f'"{schema}"'
        self._root = working_dir.resolve()
        self._sessions = session_factory
        self._conversations = PostgresConversationRepository(
            schema=schema, session_factory=session_factory
        )
        self._artifacts = ArtifactService(
            repository=PostgresArtifactRepository(
                schema=schema, session_factory=session_factory
            ),
            working_dir=self._root,
        )
        self._library = PersonalLibraryService(
            repository=PostgresPersonalLibraryRepository(
                schema=schema,
                session_factory=session_factory,
                working_dir=self._root,
            ),
            working_dir=self._root,
        )

    async def process(
        self,
        *,
        kind: DeliveryKind,
        owner_user_id: UUID,
        apply: bool = False,
        after_id: UUID | None = None,
        limit: int = 100,
    ) -> DeliveryBatch:
        if kind not in ("attachments", "artifacts") or not 1 <= limit <= 500:
            raise ValueError("invalid_delivery_migration_request")
        table = (
            "attachments" if kind == "attachments" else "user_agent_artifacts"
        )
        async with self._sessions() as session:
            if not apply:
                await session.execute(
                    text(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                    )
                )
            await set_request_user(session, owner_user_id)
            lock = " FOR SHARE" if apply else ""
            records = (
                (
                    await session.execute(
                        text(
                            f"SELECT * FROM {self._schema}.{table} WHERE owner_user_id=:owner "
                            "AND (CAST(:after_id AS uuid) IS NULL OR id>:after_id) "
                            f"ORDER BY id LIMIT :page{lock}",
                        ),
                        {
                            "owner": owner_user_id,
                            "after_id": after_id,
                            "page": limit + 1,
                        },
                    )
                )
                .mappings()
                .all()
            )
            results = []
            for row in records[:limit]:
                if kind == "attachments":
                    record = AttachmentRecord.model_validate(dict(row))
                    result = await self._attachment(record, apply)
                else:
                    artifact = AgentArtifact(
                        **{
                            field: row[field]
                            for field in AgentArtifact.__dataclass_fields__
                        }
                    )
                    result = await self._artifact(artifact, apply)
                results.append(result)
        cursor = results[-1].source_id if len(records) > limit else None
        return DeliveryBatch(tuple(results), cursor)

    async def _attachment(
        self, record: AttachmentRecord, apply: bool
    ) -> DeliveryResult:
        unavailable = lambda status: DeliveryResult(
            record.id, status, record.size
        )
        if record.lifecycle == "deleted":
            return unavailable("deleted")
        if record.lifecycle != "saved":
            if record.conversation_id is None or record.message_id is None:
                return unavailable("needs_review")
            repository = self._conversations.with_user(record.owner_user_id)
            conversation = await repository.get_conversation(
                record.conversation_id
            )
            if (
                conversation is None
                or conversation.owner_user_id != record.owner_user_id
                or conversation.agent_id != record.agent_id
                or conversation.status == "deleted"
            ):
                return unavailable("needs_review")
            message = await repository.get_message(
                record.conversation_id, record.message_id
            )
            if (
                message is None
                or message.role != "user"
                or message.status != "completed"
                or message.created_by != record.owner_user_id
                or not _references_attachment(message, record.id)
            ):
                return unavailable("needs_review")
        digest = record.content_hash.removeprefix("sha256:").lower()
        if (
            record.size == 0
            and digest
            == hashlib.sha256(record.storage_key.encode("utf-8")).hexdigest()
        ):
            return unavailable("legacy_fingerprint")
        try:
            source = await run_sync_io(
                resolve_owned_attachment_path,
                record,
                owner_user_id=record.owner_user_id,
                working_dir=self._root,
            )
        except FileNotFoundError:
            return unavailable("missing")
        except (OSError, ValueError):
            return unavailable("unsafe")
        return await self._capture(
            record, source, digest=digest, source_kind="uploaded", apply=apply
        )

    async def _artifact(
        self, artifact: AgentArtifact, apply: bool
    ) -> DeliveryResult:
        if artifact.status != "active":
            return DeliveryResult(artifact.id, "deleted", artifact.size)
        if artifact.source_tool != "send_file_to_user":
            return DeliveryResult(artifact.id, "needs_review", artifact.size)
        try:
            _, source = await self._artifacts.download_owned_path(
                owner_user_id=artifact.owner_user_id, artifact_id=artifact.id
            )
        except FileNotFoundError:
            return DeliveryResult(
                artifact.id, "missing_or_revoked", artifact.size
            )
        return await self._capture(
            artifact,
            source,
            digest=artifact.sha256,
            source_kind="generated",
            apply=apply,
        )

    async def _capture(
        self,
        record: AttachmentRecord | AgentArtifact,
        source: Path,
        *,
        digest: str,
        source_kind: str,
        apply: bool,
    ) -> DeliveryResult:
        if is_image_document(record.original_name, record.media_type):
            return DeliveryResult(record.id, "excluded_image", record.size)
        identifier = uuid5(record.owner_user_id, f"{source_kind}:{record.id}")
        async with self._sessions() as session:
            await set_request_user(session, record.owner_user_id)
            status = (
                await session.execute(
                    text(
                        f"SELECT status FROM {self._schema}.knowledge_legacy_library_mappings "
                        "WHERE owner_user_id=:owner AND legacy_id=:id",
                    ),
                    {"owner": record.owner_user_id, "id": identifier},
                )
            ).scalar_one_or_none()
        if status == "deleted":
            return DeliveryResult(record.id, "deleted", record.size)
        if not re.fullmatch(r"[a-f0-9]{64}", digest) or record.size < 0:
            return DeliveryResult(record.id, "mismatch", record.size)
        try:
            await run_sync_io(
                verify_bytes, source, sha256=digest, size=record.size
            )
        except LibraryFingerprintMismatch:
            return DeliveryResult(record.id, "mismatch", record.size)
        except UnsafeLibrarySource:
            return DeliveryResult(record.id, "unsafe", record.size)
        except FileNotFoundError:
            return DeliveryResult(record.id, "missing", record.size)
        except OSError:
            return DeliveryResult(record.id, "unreadable", record.size)
        agent_key = self._source_agent_key(
            record.owner_user_id, record.agent_id, source
        )
        if agent_key is None:
            return DeliveryResult(record.id, "needs_review", record.size)
        if not apply:
            return DeliveryResult(record.id, "ready", record.size)
        try:
            document = await self._library.capture_delivery(
                owner_user_id=record.owner_user_id,
                source_id=record.id,
                source=source,
                filename=record.original_name,
                media_type=record.media_type,
                source_kind=source_kind,
                agent_key=agent_key,
                conversation_id=record.conversation_id,
                expected_sha256=digest,
                expected_size=record.size,
            )
        except KnowledgeVersionUnavailable as exc:
            status = (
                "deleted"
                if str(exc) == "knowledge_document_deleted"
                else "unreadable"
            )
            return DeliveryResult(record.id, status, record.size)
        except PersonalLibrarySourceDenied:
            return DeliveryResult(record.id, "mismatch", record.size)
        except PersonalLibraryConflict:
            return DeliveryResult(record.id, "conflict", record.size)
        except (OSError, PersonalLibraryNotFound):
            return DeliveryResult(record.id, "missing", record.size)
        except ValueError:
            return DeliveryResult(record.id, "unsafe", record.size)
        return DeliveryResult(record.id, "mapped", record.size, document.id if document else None)

    def _source_agent_key(
        self, owner_user_id: UUID, agent_id: UUID, path: Path
    ) -> str | None:
        for root in (
            self._root / "user_workspaces" / str(owner_user_id),
            self._root / "workspaces",
        ):
            try:
                key = path.relative_to(root).parts[0]
            except (ValueError, IndexError):
                continue
            if agent_database_id(key) == agent_id:
                return key
        # 仅由已经验证原路径的旧自定义工作区兼容入口到达。
        from ..config import load_config

        configured = [
            key
            for key in load_config().agents.profiles
            if agent_database_id(key) == agent_id
        ]
        return configured[0] if len(configured) == 1 else None
