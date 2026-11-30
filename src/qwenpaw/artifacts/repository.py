from __future__ import annotations

import re
import hashlib
import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..persistence.database import database_session, set_request_user
from .models import AgentArtifact

_SAFE_SCHEMA = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class PostgresArtifactRepository:
    def __init__(self, *, schema: str = "qwenpaw", session_factory: SessionFactory = database_session) -> None:
        if not _SAFE_SCHEMA.fullmatch(schema):
            raise ValueError("invalid_database_schema")
        self._table = f'"{schema}".user_agent_artifacts'
        self._sessions = session_factory
        self.schema = schema

    async def knowledge_authorized(self, artifact: AgentArtifact, *, action: str = "reference") -> bool:
        source = artifact.knowledge_source_conversation_id or artifact.conversation_id
        sources = {source} if source else set()
        if action == "export":
            async with self._sessions() as session:
                await set_request_user(session, artifact.owner_user_id)
                aliases = await session.execute(text(
                    "SELECT DISTINCT COALESCE(knowledge_source_conversation_id,conversation_id) "
                    f"FROM {self._table} WHERE owner_user_id=:owner AND agent_id=:agent AND sha256=:hash AND size=:size"
                ), {"owner": artifact.owner_user_id, "agent": artifact.agent_id, "hash": artifact.sha256, "size": artifact.size})
                sources.update(origin for origin in aliases.scalars() if origin is not None)
        return await self.knowledge_origins_authorized(artifact.owner_user_id, tuple(sources), action=action)

    async def knowledge_origins_authorized(self, owner_user_id, sources, *, action="reference"):
        from ..app.chats.repo import PostgresConversationRepository

        if not sources:
            return True
        return await PostgresConversationRepository(
            schema=self.schema, session_factory=self._sessions,
        ).with_user(owner_user_id).knowledge_dependencies_are_authorized(*sources, action=action)

    async def runtime_provenance_candidates(self, *, owner_user_id, agent_id, relative_path, size):
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            rows = (await session.execute(text(
                f"SELECT * FROM {self._table} WHERE owner_user_id=:owner AND agent_id=:agent "
                "AND (relative_path=:path OR (size=:size AND "
                "COALESCE(knowledge_source_conversation_id,conversation_id) IS NOT NULL))"
            ), {"owner": owner_user_id, "agent": agent_id, "path": relative_path, "size": size})).mappings().all()
            return [self._from_row(row) for row in rows]

    async def runtime_scope_knowledge_origins(self, *, owner_user_id, agent_id):
        prefix = f'"{self.schema}".'
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            rows = await session.execute(text(
                f"SELECT k.conversation_id FROM {prefix}knowledge_conversation_dependencies k "
                f"JOIN {prefix}conversations c ON c.id=k.conversation_id AND c.owner_user_id=k.owner_user_id "
                "WHERE k.owner_user_id=:owner AND c.agent_id=:agent "
                "UNION "
                f"SELECT k.conversation_id FROM {prefix}knowledge_conversation_dependencies k JOIN {self._table} a "
                "ON k.conversation_id=COALESCE(a.knowledge_source_conversation_id,a.conversation_id) "
                "AND k.owner_user_id=a.owner_user_id WHERE a.owner_user_id=:owner AND a.agent_id=:agent"
            ), {"owner": owner_user_id, "agent": agent_id})
            return tuple(rows.scalars())

    async def inherit_delivery_origins(self, owner_user_id, agent_id, conversation_id, origins):
        """重复交付不能丢掉其他会话中已登记的知识来源。"""
        previous = [source for source in origins if source != conversation_id]
        if not previous:
            return True
        from ..app.chats.repo import PostgresConversationRepository

        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            rows = (await session.execute(text(
                "SELECT DISTINCT source,knowledge_owner_user_id,version_id "
                f'FROM "{self.schema}".knowledge_conversation_dependencies '
                "WHERE owner_user_id=:owner AND conversation_id=ANY(CAST(:sources AS uuid[]))"
            ), {"owner": owner_user_id, "sources": previous})).mappings().all()
        if not rows:
            return True
        if conversation_id is None:
            return False
        dependencies = tuple({
            "source": row["source"], "version_id": str(row["version_id"]),
            "owner_user_id": str(row["knowledge_owner_user_id"]) if row["knowledge_owner_user_id"] else None,
        } for row in rows)
        return await PostgresConversationRepository(
            schema=self.schema, session_factory=self._sessions,
        ).with_user(owner_user_id).claim_personal_library_access(
            conversation_id=conversation_id, owner_user_id=owner_user_id, expected_agent_id=agent_id,
            knowledge_dependencies=dependencies, keep_private=any(row["source"] == "shared" for row in rows),
        )

    async def register(self, artifact: AgentArtifact) -> AgentArtifact:
        statement = text(f"INSERT INTO {self._table} (id,owner_user_id,agent_id,conversation_id,relative_path,original_name,media_type,size,sha256,source_tool,status,created_at,deleted_at) VALUES (:id,:owner_user_id,:agent_id,:conversation_id,:relative_path,:original_name,:media_type,:size,:sha256,:source_tool,:status,:created_at,:deleted_at) RETURNING *")
        async with self._sessions() as session:
            await set_request_user(session, artifact.owner_user_id)
            # 同一内容键的跨进程登记串行化，事务内重查，防止重复工具/结束钩子竞争。
            lock_key = int.from_bytes(hashlib.sha256(f"{artifact.owner_user_id}:{artifact.agent_id}:{artifact.conversation_id}:{artifact.sha256}".encode()).digest()[:8], "big", signed=True)
            await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
            existing = (await session.execute(text(
                f"SELECT * FROM {self._table} WHERE owner_user_id=:owner_user_id AND agent_id=:agent_id "
                "AND conversation_id IS NOT DISTINCT FROM :conversation_id AND sha256=:sha256 "
                "AND (status='active' OR (:automatic AND status='deleted')) "
                "ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END, created_at ASC LIMIT 1"
            ), {"owner_user_id": artifact.owner_user_id, "agent_id": artifact.agent_id,
                "conversation_id": artifact.conversation_id, "sha256": artifact.sha256,
                "automatic": artifact.source_tool == "session_artifact_collector"})).mappings().one_or_none()
            if existing is not None:
                return self._from_row(existing)
            row = (await session.execute(statement, artifact.__dict__ if hasattr(artifact, "__dict__") else {field: getattr(artifact, field) for field in artifact.__dataclass_fields__})).mappings().one()
        return self._from_row(row)

    async def find_active_by_content(self, *, owner_user_id: UUID, agent_id: UUID, conversation_id: UUID | None, sha256: str) -> AgentArtifact | None:
        statement = text(
            f"SELECT * FROM {self._table} "
            "WHERE owner_user_id=:owner_user_id AND agent_id=:agent_id "
            "AND conversation_id IS NOT DISTINCT FROM :conversation_id "
            "AND sha256=:sha256 AND status='active' ORDER BY created_at ASC LIMIT 1"
        )
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            row = (await session.execute(statement, {
                "owner_user_id": owner_user_id,
                "agent_id": agent_id,
                "conversation_id": conversation_id,
                "sha256": sha256,
            })).mappings().one_or_none()
        return None if row is None else self._from_row(row)

    async def find_deleted_by_content(self, *, owner_user_id: UUID, agent_id: UUID, conversation_id: UUID | None, sha256: str) -> AgentArtifact | None:
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            row = (await session.execute(text(
                f"SELECT * FROM {self._table} WHERE owner_user_id=:owner_user_id AND agent_id=:agent_id "
                "AND conversation_id IS NOT DISTINCT FROM :conversation_id AND sha256=:sha256 "
                "AND status='deleted' ORDER BY deleted_at DESC LIMIT 1"
            ), {"owner_user_id": owner_user_id, "agent_id": agent_id, "conversation_id": conversation_id, "sha256": sha256})).mappings().one_or_none()
        return None if row is None else self._from_row(row)

    async def list_active(self, *, owner_user_id: UUID, agent_id: UUID) -> list[AgentArtifact]:
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            rows = (await session.execute(text(f"SELECT * FROM {self._table} WHERE owner_user_id=:owner_user_id AND agent_id=:agent_id AND status='active' ORDER BY created_at DESC"), {"owner_user_id": owner_user_id, "agent_id": agent_id})).mappings().all()
        return [self._from_row(row) for row in rows]

    async def get(self, *, owner_user_id: UUID, artifact_id: UUID) -> AgentArtifact | None:
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            row = (await session.execute(text(f"SELECT * FROM {self._table} WHERE owner_user_id=:owner_user_id AND id=:id"), {"owner_user_id": owner_user_id, "id": artifact_id})).mappings().one_or_none()
        return None if row is None else self._from_row(row)

    async def mark_delivered(self, artifact: AgentArtifact) -> AgentArtifact:
        async with self._sessions() as session:
            await set_request_user(session, artifact.owner_user_id)
            row = (await session.execute(text(
                f"UPDATE {self._table} SET source_tool='send_file_to_user' "
                "WHERE id=:id AND owner_user_id=:owner AND status='active' RETURNING *"
            ), {"id": artifact.id, "owner": artifact.owner_user_id})).mappings().one()
        return self._from_row(row)

    async def sample_answer(self, *, owner: UUID, agent: UUID, chat: UUID, artifact: UUID, answer=None):
        scope = ("id=:id AND owner_user_id=:owner AND agent_id=:agent AND conversation_id=:chat "
                 "AND status='active' AND media_type LIKE 'image/%' AND source_tool='send_file_to_user'")
        params = {"id": artifact, "owner": owner, "agent": agent, "chat": chat}
        async with self._sessions() as session:
            await set_request_user(session, owner)
            if answer is None:
                query = f"SELECT sample_answer FROM {self._table} WHERE {scope}"
            else:
                query = (f"UPDATE {self._table} SET sample_answer=CAST(:answer AS jsonb) "
                         f"WHERE {scope} RETURNING sample_answer")
                params["answer"] = json.dumps(answer)
            row = (await session.execute(text(query), params)).first()
        if row is None:
            raise ValueError("sample_not_delivered_in_conversation")
        return row[0]

    async def mark_deleted(self, *, owner_user_id: UUID, artifact_id: UUID, deleted_at) -> AgentArtifact | None:
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            row = (await session.execute(text(f"UPDATE {self._table} SET status='deleted', deleted_at=:deleted_at WHERE owner_user_id=:owner_user_id AND id=:id AND status='active' RETURNING *"), {"owner_user_id": owner_user_id, "id": artifact_id, "deleted_at": deleted_at})).mappings().one_or_none()
        return None if row is None else self._from_row(row)

    async def restore_failed_delete(self, *, owner_user_id: UUID, artifact_id: UUID, deleted_at) -> AgentArtifact | None:
        """仅补偿本次未完成的删除，不恢复其他删除操作或其他用户的记录。"""
        async with self._sessions() as session:
            await set_request_user(session, owner_user_id)
            row = (await session.execute(text(
                f"UPDATE {self._table} SET status='active', deleted_at=NULL "
                "WHERE owner_user_id=:owner AND id=:id AND status='deleted' "
                "AND deleted_at=:deleted_at RETURNING *"
            ), {"owner": owner_user_id, "id": artifact_id, "deleted_at": deleted_at})).mappings().one_or_none()
        return None if row is None else self._from_row(row)

    @staticmethod
    def _from_row(row) -> AgentArtifact:
        return AgentArtifact(**{field: row[field] for field in AgentArtifact.__dataclass_fields__})
