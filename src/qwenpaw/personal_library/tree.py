"""独立于原件路径的个人知识目录。"""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ..persistence.database import database_session, set_request_user


class PersonalKnowledgeTreeError(ValueError):
    """目录操作未通过业务约束。"""


def _valid_name(value: str) -> str:
    name = value.strip()
    if (
        not 1 <= len(name) <= 128
        or name in {".", ".."}
        or any(
            char in "/\\" or ord(char) < 32 or ord(char) == 127
            for char in name
        )
    ):
        raise PersonalKnowledgeTreeError("invalid_folder_name")
    return name


class PersonalKnowledgeTree:
    def __init__(self, schema: str, *, session_factory=database_session):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("invalid_database_schema")
        self._schema = f'"{schema}"'
        self._folders = f"{self._schema}.personal_knowledge_folders"
        self._sessions = session_factory

    @asynccontextmanager
    async def _session(self, owner: UUID, *, write: bool = False):
        try:
            async with self._sessions() as session:
                await set_request_user(session, owner)
                if write:
                    await session.execute(
                        text(
                            "SELECT pg_advisory_xact_lock(hashtextextended(:lock,0))"
                        ),
                        {"lock": f"personal-folders:{owner}"},
                    )
                yield session
        except IntegrityError as error:
            state = getattr(error.orig, "sqlstate", None)
            code = {
                "23505": "folder_name_conflict",
                "23503": "folder_not_found",
                "23514": "folder_cycle",
            }.get(state)
            if code is None:
                raise
            raise PersonalKnowledgeTreeError(code) from error

    async def _get(self, session, owner: UUID, folder_id: UUID):
        row = (
            (
                await session.execute(
                    text(
                        f"SELECT id,parent_id,name,created_at,updated_at FROM {self._folders} "
                        "WHERE owner_user_id=:owner AND id=:id"
                    ),
                    {"owner": owner, "id": folder_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise PersonalKnowledgeTreeError("folder_not_found")
        return dict(row)

    async def list(self, owner: UUID):
        async with self._session(owner) as session:
            rows = (
                (
                    await session.execute(
                        text(
                            f"SELECT id,parent_id,name,created_at,updated_at FROM {self._folders} "
                            "WHERE owner_user_id=:owner ORDER BY lower(name),name,id"
                        ),
                        {"owner": owner},
                    )
                )
                .mappings()
                .all()
            )
        return {"items": [dict(row) for row in rows]}

    async def create(
        self, owner: UUID, name: str, parent_id: UUID | None = None
    ):
        folder_id = uuid4()
        async with self._session(owner, write=True) as session:
            if parent_id is not None:
                await self._get(session, owner, parent_id)
            row = (
                (
                    await session.execute(
                        text(
                            f"INSERT INTO {self._folders}(id,owner_user_id,parent_id,name) "
                            "VALUES(:id,:owner,:parent,:name) RETURNING id,parent_id,name,created_at,updated_at"
                        ),
                        {
                            "id": folder_id,
                            "owner": owner,
                            "parent": parent_id,
                            "name": _valid_name(name),
                        },
                    )
                )
                .mappings()
                .one()
            )
            return dict(row)

    async def update(self, owner: UUID, folder_id: UUID, changes: dict):
        async with self._session(owner, write=True) as session:
            current = await self._get(session, owner, folder_id)
            parent_id = changes.get("parent_id", current["parent_id"])
            name = (
                _valid_name(changes["name"])
                if "name" in changes
                else current["name"]
            )
            if (name, parent_id) == (current["name"], current["parent_id"]):
                return current
            if parent_id is not None:
                await self._get(session, owner, parent_id)
            row = (
                (
                    await session.execute(
                        text(
                            f"UPDATE {self._folders} SET parent_id=:parent,name=:name,updated_at=now() "
                            "WHERE owner_user_id=:owner AND id=:id RETURNING id,parent_id,name,created_at,updated_at"
                        ),
                        {
                            "id": folder_id,
                            "owner": owner,
                            "parent": parent_id,
                            "name": name,
                        },
                    )
                )
                .mappings()
                .one()
            )
            return dict(row)

    async def move_document(
        self,
        owner: UUID,
        document_id: UUID,
        folder_id: UUID | None,
    ):
        async with self._session(owner, write=True) as session:
            if folder_id is not None:
                await self._get(session, owner, folder_id)
            row = (
                (
                    await session.execute(
                        text(
                            f"UPDATE {self._schema}.user_library_documents d SET folder_id=:folder "
                            "WHERE d.owner_user_id=:owner AND d.id=:id AND NOT EXISTS ("
                            f"SELECT 1 FROM {self._schema}.knowledge_legacy_library_mappings m "
                            "WHERE m.owner_user_id=d.owner_user_id AND m.legacy_id=d.id AND m.status='deleted') "
                            "RETURNING d.id,d.folder_id"
                        ),
                        {
                            "id": document_id,
                            "owner": owner,
                            "folder": folder_id,
                        },
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise PersonalKnowledgeTreeError("library_document_not_found")
            return dict(row)
