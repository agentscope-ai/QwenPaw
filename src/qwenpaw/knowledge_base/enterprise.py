# -*- coding: utf-8 -*-
"""企业级知识的显式成员资格、审阅与原件读取。"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO
from uuid import UUID, uuid4

from sqlalchemy import text
from .file_policy import document_visibility_sql, is_image_document

from ..access.stream_revocation import revoke_streams
from ..persistence.database import database_session, set_request_user
from ..personal_library.content_extractor import (
    DocumentExtractionError,
    extract_searchable_text,
)
from ..personal_library.search_index import MAX_INDEXED_CHARACTERS
from ..utils.io_utils import run_sync_io
from .legacy_storage import _check_components, verify_bytes
from .presentation import deferred_index_status
from .spaces import COMPAT_SPACE_ID, KnowledgeSpaceError, KnowledgeSpaceService


class EnterpriseKnowledgeError(ValueError):
    """可稳定翻译的企业知识业务异常。"""

    def __init__(self, code: str, *, space_names: list[str] | None = None):
        super().__init__(code)
        self.space_names = space_names or []


def _object_directory(working_dir: Path, *parts: str, create: bool) -> Path:
    return _check_components(
        working_dir,
        ("user_libraries", ".enterprise_knowledge", *parts),
        create=create,
    )


def _file_object(working_dir: Path, digest: str, size: int) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or size < 0:
        raise EnterpriseKnowledgeError("object_unavailable")
    return (
        _object_directory(working_dir, digest[:2], create=False)
        / f"{digest}-{size}"
    )


def _store_object(
    working_dir: Path, source: BinaryIO, limit: int | None
) -> tuple[str, int]:
    staging = _object_directory(working_dir, create=True)
    digest = hashlib.sha256()
    size = 0
    with NamedTemporaryFile(
        dir=staging, prefix=".incoming-", delete=False
    ) as temporary:
        temporary_path = Path(temporary.name)
        try:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if limit is not None and size > limit:
                    raise EnterpriseKnowledgeError("file_too_large")
                digest.update(chunk)
                temporary.write(chunk)
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary.close()
            hex_digest = digest.hexdigest()
            target = _file_object(working_dir, hex_digest, size)
            _object_directory(working_dir, hex_digest[:2], create=True)
            try:
                os.link(temporary_path, target)
            except FileExistsError:
                verify_bytes(target, sha256=hex_digest, size=size)
            return hex_digest, size
        finally:
            temporary.close()
            temporary_path.unlink(missing_ok=True)


class EnterpriseKnowledgeService:
    def __init__(
        self,
        *,
        schema: str,
        working_dir: Path,
        session_factory=database_session,
    ):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("invalid_database_schema")
        self.schema = f'"{schema}"'
        self.directory = working_dir.resolve()
        self.sessions = session_factory
        self.spaces = KnowledgeSpaceService(
            schema=schema, session_factory=session_factory
        )

    async def membership(self, actor_id: UUID) -> dict:
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            result = await session.execute(
                text(
                    f"SELECT {self.schema}.qwenpaw_enterprise_knowledge_role() AS role, "
                    f"{self.schema}.qwenpaw_enterprise_knowledge_can_bootstrap() AS can_bootstrap",
                )
            )
            membership = dict(result.mappings().one())
            membership["can_delete_members"] = membership[
                "role"
            ] == "manager" and await self._member_delete_available(session)
            membership["can_manage_group_membership"] = membership[
                "role"
            ] == "manager" and await self._group_membership_available(session)
            return membership

    async def _group_membership_available(self, session) -> bool:
        return bool(
            (
                await session.execute(
                    text(
                        "SELECT coalesce(has_function_privilege(current_user, "
                        "to_regprocedure(:signature), 'EXECUTE'),false)"
                    ),
                    {
                        "signature": f"{self.schema}.knowledge_enterprise_member_state(uuid)"
                    },
                )
            ).scalar_one()
        )

    async def _group_membership_supported(self, session) -> bool:
        return bool(
            (
                await session.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass(:table) "
                        "AND attname='direct_grant' AND NOT attisdropped)"
                    ),
                    {
                        "table": f"{self.schema}.enterprise_knowledge_memberships"
                    },
                )
            ).scalar_one()
        )

    @staticmethod
    def _state_version(state) -> str:
        return hashlib.sha256(
            json.dumps(
                state, default=str, sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()

    async def _member_state(self, session, user_id):
        if await self._group_membership_supported(session):
            if not await self._group_membership_available(session):
                raise EnterpriseKnowledgeError("group_membership_unavailable")
            return (
                await session.execute(
                    text(
                        f"SELECT {self.schema}.knowledge_enterprise_member_state(:user)"
                    ),
                    {"user": user_id},
                )
            ).scalar_one()
        deletion = (
            "deleted_at"
            if await self._member_deletion_supported(session)
            else "NULL AS deleted_at"
        )
        row = (
            (
                await session.execute(
                    text(
                        f"SELECT user_id,role,enabled,created_at,updated_at,{deletion},"
                        f"{self.schema}.knowledge_member_label(user_id) AS display_name,"
                        f"{self.schema}.knowledge_active_recipient(user_id) AS account_active "
                        f"FROM {self.schema}.enterprise_knowledge_memberships WHERE user_id=:user"
                    ),
                    {"user": user_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        state = dict(row)
        return {
            **state,
            "direct_grant": True,
            "source_groups": [],
            "effective_role": state["role"]
            if state["enabled"] and state["account_active"]
            else None,
        }

    def _public_member(self, state):
        effective = state["effective_role"]
        paused = not state["enabled"]
        has_source = state["direct_grant"] or bool(state["source_groups"])
        status = (
            "paused"
            if paused
            else "no_source"
            if not has_source
            else "inactive_account"
            if not state["account_active"]
            else "active"
        )
        return {
            key: value
            for key, value in {
                **state,
                "state_version": self._state_version(state),
                "enabled": effective is not None,
                "paused": paused,
                "status": status,
                "can_restore": paused
                and has_source
                and state["account_active"],
                "can_delete": paused or not has_source,
                "user_id": UUID(str(state["user_id"])),
            }.items()
            if key not in {"deleted_at", "assigned_by", "account_active"}
        }

    async def _lock_members(self, session):
        await self._assert_role(session, manager=True)
        try:
            await self.spaces.lock_authorization(session)
        except KnowledgeSpaceError as exc:
            raise EnterpriseKnowledgeError("forbidden") from exc
        await self._assert_role(session, manager=True)

    async def _member_delete_available(self, session) -> bool:
        return bool(
            (
                await session.execute(
                    text(
                        "SELECT coalesce(has_function_privilege(current_user, "
                        "to_regprocedure(:signature), 'EXECUTE'),false)"
                    ),
                    {
                        "signature": f"{self.schema}.knowledge_delete_enterprise_member(uuid)"
                    },
                )
            ).scalar_one()
        )

    async def _member_deletion_supported(self, session) -> bool:
        return bool(
            (
                await session.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM pg_attribute WHERE "
                        "attrelid=to_regclass(:table) AND attname='deleted_at' AND NOT attisdropped)"
                    ),
                    {
                        "table": f"{self.schema}.enterprise_knowledge_memberships"
                    },
                )
            ).scalar_one()
        )

    async def _assert_role(self, session, *, manager: bool = False) -> None:
        role = (
            await session.execute(
                text(
                    f"SELECT {self.schema}.qwenpaw_enterprise_knowledge_role()",
                )
            )
        ).scalar_one()
        if role is None or (manager and role != "manager"):
            raise EnterpriseKnowledgeError("forbidden")

    async def assign(
        self,
        actor_id: UUID,
        user_id: UUID,
        role: str | None,
        *,
        bootstrap: bool = False,
        mode: str | None = None,
        expected_version: str | None = None,
    ) -> None:
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            if not bootstrap:
                await self._lock_members(session)
            else:
                approved = (
                    await session.execute(
                        text(
                            f"SELECT {self.schema}.qwenpaw_enterprise_knowledge_can_bootstrap()"
                        )
                    )
                ).scalar_one()
                if not approved or actor_id != user_id or role != "manager":
                    raise EnterpriseKnowledgeError("forbidden")
            state = None
            if mode is not None:
                state = await self._member_state(session, user_id)
                live = state is not None and state["deleted_at"] is None
                if expected_version is not None and (
                    state is None
                    or self._state_version(state) != expected_version
                ):
                    raise EnterpriseKnowledgeError("member_state_changed")
                if mode == "add":
                    # 已有继承身份可以显式补充直接授权，必须提交所见快照。
                    if live and (
                        state["direct_grant"]
                        or not state["enabled"]
                        or expected_version is None
                    ):
                        raise EnterpriseKnowledgeError("member_state_changed")
                elif mode in {"edit", "restore"}:
                    if not live or expected_version is None:
                        raise EnterpriseKnowledgeError("member_state_changed")
                    if (mode == "edit") != bool(state["enabled"]):
                        raise EnterpriseKnowledgeError("member_state_changed")
                    if mode == "restore" and role != state["role"]:
                        raise EnterpriseKnowledgeError("member_state_changed")
                    if (
                        mode == "edit"
                        and not state["direct_grant"]
                        and role == "member"
                    ):
                        return
                else:
                    raise EnterpriseKnowledgeError("invalid_assignment_mode")
            if mode == "restore" and state and not state["direct_grant"]:
                outcome = (
                    await session.execute(
                        text(
                            f"SELECT {self.schema}.knowledge_restore_enterprise_member(:target)"
                        ),
                        {"target": user_id},
                    )
                ).scalar_one()
            else:
                outcome = (
                    await session.execute(
                        text(
                            f"SELECT {self.schema}.qwenpaw_enterprise_knowledge_assign(:target,:role)",
                        ),
                        {"target": user_id, "role": role},
                    )
                ).scalar_one()
            if outcome != "ok":
                raise EnterpriseKnowledgeError(outcome)
            if bootstrap:
                await session.execute(
                    text(
                        f"SELECT {self.schema}.knowledge_claim_empty_compat_library()"
                    )
                )
            elif mode is not None:
                await self.spaces._audit(
                    session,
                    actor_id,
                    None,
                    "enterprise_member_" + mode,
                    user_id,
                    {
                        "role": role,
                        "preserved_group_source": mode == "restore"
                        and bool(state)
                        and not state["direct_grant"],
                    },
                )
        if role is None:
            revoke_streams(user_id=user_id)

    async def members(self, actor_id: UUID) -> list[dict]:
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            await self._assert_role(session, manager=True)
            if await self._group_membership_supported(session):
                if not await self._group_membership_available(session):
                    raise EnterpriseKnowledgeError(
                        "group_membership_unavailable"
                    )
                states = (
                    (
                        await session.execute(
                            text(
                                f"SELECT {self.schema}.knowledge_enterprise_member_state(user_id) "
                                f"FROM {self.schema}.enterprise_knowledge_memberships "
                                "WHERE deleted_at IS NULL ORDER BY created_at,user_id"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                return [
                    self._public_member(state)
                    for state in states
                    if state is not None
                ]
            where = (
                " WHERE deleted_at IS NULL"
                if await self._member_deletion_supported(session)
                else ""
            )
            rows = (
                (
                    await session.execute(
                        text(
                            f"SELECT user_id, role, enabled, created_at, updated_at, "
                            f"{self.schema}.knowledge_member_label(user_id) AS display_name, "
                            f"{self.schema}.knowledge_active_recipient(user_id) AS account_active "
                            f"FROM {self.schema}.enterprise_knowledge_memberships{where} ORDER BY created_at,user_id",
                        )
                    )
                )
                .mappings()
                .all()
            )
            result = []
            for row in rows:
                state = {
                    **dict(row),
                    "direct_grant": True,
                    "source_groups": [],
                    "deleted_at": None,
                    "effective_role": row["role"]
                    if row["enabled"] and row["account_active"]
                    else None,
                }
                result.append(self._public_member(state))
            return result

    async def _group_grant_rows(self, session):
        rows = (
            (
                await session.execute(
                    text(
                        f"""
            SELECT a.group_id,g.name,a.created_at,'member' AS role,
              (SELECT count(*) FROM {self.schema}.knowledge_group_members m WHERE m.group_id=g.id) AS member_count,
              (SELECT coalesce(jsonb_agg(m.user_id ORDER BY m.user_id),'[]'::jsonb)
               FROM {self.schema}.knowledge_group_members m WHERE m.group_id=g.id) AS member_ids
            FROM {self.schema}.enterprise_knowledge_group_grants a
            JOIN {self.schema}.knowledge_groups g ON g.id=a.group_id ORDER BY g.name,g.id
        """
                    )
                )
            )
            .mappings()
            .all()
        )
        return [
            {
                **{
                    key: value
                    for key, value in row.items()
                    if key != "member_ids"
                },
                "state_version": self._state_version(dict(row)),
            }
            for row in rows
        ]

    async def group_grants(self, actor_id):
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            await self._assert_role(session, manager=True)
            available = await self._group_membership_available(session)
            return {
                "items": await self._group_grant_rows(session)
                if available
                else [],
                "can_manage": available,
            }

    async def set_group_grant(
        self, actor_id, group_id, *, expected_version=None
    ):
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            await self._lock_members(session)
            if not await self._group_membership_available(session):
                raise EnterpriseKnowledgeError("group_membership_unavailable")
            try:
                await self.spaces._require_group(session, group_id)
            except KnowledgeSpaceError as exc:
                raise EnterpriseKnowledgeError("group_not_found") from exc
            existing = next(
                (
                    row
                    for row in await self._group_grant_rows(session)
                    if row["group_id"] == group_id
                ),
                None,
            )
            if existing:
                if expected_version != existing["state_version"]:
                    raise EnterpriseKnowledgeError("member_state_changed")
                return existing
            if expected_version is not None:
                raise EnterpriseKnowledgeError("member_state_changed")
            await session.execute(
                text(
                    f"INSERT INTO {self.schema}.enterprise_knowledge_group_grants(group_id,granted_by) VALUES(:group,:actor)"
                ),
                {"group": group_id, "actor": actor_id},
            )
            await self.spaces._audit(
                session,
                actor_id,
                None,
                "enterprise_group_grant",
                group_id,
                {"role": "member"},
            )
            return next(
                row
                for row in await self._group_grant_rows(session)
                if row["group_id"] == group_id
            )

    async def revoke_group_grant(
        self, actor_id, group_id, *, expected_version
    ):
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            await self._lock_members(session)
            if not await self._group_membership_available(session):
                raise EnterpriseKnowledgeError("group_membership_unavailable")
            existing = next(
                (
                    row
                    for row in await self._group_grant_rows(session)
                    if row["group_id"] == group_id
                ),
                None,
            )
            if (
                existing is None
                or existing["state_version"] != expected_version
            ):
                raise EnterpriseKnowledgeError("member_state_changed")
            await session.execute(
                text(
                    f"DELETE FROM {self.schema}.enterprise_knowledge_group_grants WHERE group_id=:group"
                ),
                {"group": group_id},
            )
            # 仅中断确实失去企业资格的访问，其他直接/用户组来源仍然有效。
            members = (
                (
                    await session.execute(
                        text(
                            f"SELECT user_id FROM {self.schema}.knowledge_group_members WHERE group_id=:group "
                            f"AND NOT {self.schema}.knowledge_active_member(user_id)"
                        ),
                        {"group": group_id},
                    )
                )
                .scalars()
                .all()
            )
            await self.spaces._audit(
                session,
                actor_id,
                None,
                "enterprise_group_revoke",
                group_id,
                {},
            )
        for user_id in members:
            revoke_streams(user_id=user_id)

    async def delete_member_record(
        self, actor_id: UUID, user_id: UUID
    ) -> None:
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            await self._assert_role(session, manager=True)
            if not await self._member_delete_available(session):
                raise EnterpriseKnowledgeError("member_delete_unavailable")
            result = (
                await session.execute(
                    text(
                        f"SELECT {self.schema}.knowledge_delete_enterprise_member(:target)"
                    ),
                    {"target": user_id},
                )
            ).scalar_one()
            if result["code"] != "ok":
                raise EnterpriseKnowledgeError(
                    result["code"], space_names=result.get("space_names")
                )
        revoke_streams(user_id=user_id)

    @property
    def _documents_sql(self) -> str:
        return self._select_documents()

    def _scope_action(self, action: str, alias: str = "d") -> str:
        return self.spaces.scope_predicate(
            ":actor", f"{alias}.space_id", f"{alias}.folder_id", action
        )

    def _version_action(self, action: str) -> str:
        return f"{self.schema}.knowledge_can_access_version(v.id,'{action}')"

    @staticmethod
    def _version_status() -> str:
        return (
            "CASE WHEN p.revoked_at IS NOT NULL OR d.status='withdrawn' THEN 'withdrawn' "
            "WHEN p.published_at IS NOT NULL THEN 'published' "
            "WHEN v.id=d.pending_version_id OR (d.status='draft' AND v.id=d.current_version_id) THEN 'draft' "
            "ELSE 'unknown' END"
        )

    def _select_documents(self, *, fixed_version: bool = False) -> str:
        selected = (
            "coalesce(CAST(:version AS uuid),d.current_version_id)"
            if fixed_version
            else "d.current_version_id"
        )
        admin = self._scope_action("manage")
        publish = self._scope_action("publish")
        own_source = f"d.submitter_user_id=:actor AND {self.schema}.knowledge_owns_source_conversation(d.source_conversation_id)"
        safe_agent_source = f"d.submitter_user_id=:actor AND (d.source_conversation_id IS NULL OR ({own_source}))"
        return (
            "SELECT d.id,d.status,d.current_version_id,d.created_at,d.updated_at, "
            "d.space_id,d.folder_id,d.source_kind,d.source_type, "
            f"CASE WHEN {safe_agent_source} THEN d.source_agent_key END AS source_agent_key, "
            f"CASE WHEN {own_source} THEN d.source_conversation_id END AS source_conversation_id, "
            f"CASE WHEN {admin} OR {self._scope_action('edit')} THEN d.pending_version_id END AS pending_version_id, "
            "(d.submitter_user_id=:actor) IS TRUE AS submitted_by_me, "
            f"{self.schema}.knowledge_member_label(d.submitter_user_id) AS submitted_by_display_name, "
            f"{self.schema}.knowledge_member_label(d.updated_by) AS updated_by_display_name, "
            f"{self._version_action('reference')} AS can_reference, "
            f"{self._version_action('download')} AS can_download, "
            f"{self._version_action('export')} AS can_export, "
            f"{self._version_action('reshare')} AS can_reshare, "
            f"({self._scope_action('edit')} OR (d.status='draft' AND d.submitter_user_id=:actor "
            f"AND {self._scope_action('contribute')})) IS TRUE AS can_edit, "
            f"{publish} AS can_publish, "
            f"CASE WHEN {admin} THEN 'space_admin' WHEN d.status='draft' AND "
            "d.submitter_user_id=:actor THEN 'own_draft' WHEN d.folder_id IS NOT NULL "
            "THEN 'folder' ELSE 'space' END AS permission_source, "
            f"{self._version_status()} AS version_status, p.published_at, p.revoked_at, "
            "v.id AS version_id,v.name,v.media_type,v.size,v.sha256 "
            f"FROM {self.schema}.enterprise_knowledge_documents d "
            f"JOIN {self.schema}.enterprise_knowledge_versions v ON v.document_id=d.id AND v.id={selected} "
            f"LEFT JOIN {self.schema}.knowledge_enterprise_version_publications p ON p.version_id=v.id "
        )

    @property
    def _visibility(self) -> str:
        return self._version_action("view")

    @staticmethod
    def _public(row) -> dict:
        result = {key: value for key, value in row.items() if key != "sha256"}
        result["index_status"] = deferred_index_status(
            row["name"], row["size"]
        )
        return result

    async def list_documents(
        self,
        actor_id: UUID,
        *,
        query: str,
        offset: int,
        limit: int,
        space_id: UUID | None = None,
        folder_id: UUID | None = None,
    ) -> dict:
        statement = (
            f"{self._documents_sql}WHERE {self._visibility} "
            f"AND ({document_visibility_sql('v.name', 'v.media_type')}) "
            "AND strpos(lower(v.name),lower(:query))>0"
        )
        if space_id is not None or folder_id is not None:
            statement += " AND d.space_id=:space AND d.folder_id IS NOT DISTINCT FROM CAST(:folder AS uuid)"
        params = {
            "actor": actor_id,
            "query": query,
            "limit": limit,
            "offset": offset,
            "space": space_id,
            "folder": folder_id,
        }
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            await self._assert_role(session)
            if space_id is not None or folder_id is not None:
                await self._require_scope(
                    session, actor_id, space_id, folder_id
                )
            total = (
                await session.execute(
                    text(f"SELECT count(*) FROM ({statement}) AS visible"),
                    params,
                )
            ).scalar_one()
            rows = (
                (
                    await session.execute(
                        text(
                            f"{statement} ORDER BY d.updated_at DESC,d.id LIMIT :limit OFFSET :offset",
                        ),
                        params,
                    )
                )
                .mappings()
                .all()
            )
            return {
                "items": [self._public(row) for row in rows],
                "total": total,
            }

    async def reference_documents(self, actor_id: UUID) -> list[dict]:
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            rows = (
                (
                    await session.execute(
                        text(
                            f"{self._documents_sql}WHERE {self._version_action('reference')} "
                            f"AND ({document_visibility_sql('v.name', 'v.media_type')}) "
                            "ORDER BY v.name,d.id",
                        ),
                        {"actor": actor_id},
                    )
                )
                .mappings()
                .all()
            )
            return [
                {
                    key: value
                    for key, value in row.items()
                    if key != "pending_version_id"
                }
                for row in rows
            ]

    async def reference_version(
        self, actor_id: UUID, version_id: UUID
    ) -> dict:
        """读取固定发布版本，同时兼容历史消息中的文档 ID。"""
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            params = {"actor": actor_id, "version": version_id}
            row = (
                (
                    await session.execute(
                        text(
                            f"{self._select_documents(fixed_version=True)}WHERE v.id=:version "
                            f"AND {self._version_action('reference')}"
                        ),
                        params,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                row = (
                    (
                        await session.execute(
                            text(
                                f"{self._documents_sql}WHERE d.id=:version AND {self._version_action('reference')}"
                            ),
                            params,
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            if row is None:
                raise EnterpriseKnowledgeError("document_not_found")
            return dict(row)

    async def upload(
        self,
        actor_id: UUID,
        *,
        filename: str,
        source: BinaryIO,
        limit: int | None,
        document_id: UUID | None = None,
        space_id: UUID | None = None,
        folder_id: UUID | None = None,
        media_type: str | None = None,
    ) -> dict:
        name = filename.replace("\\", "/").rsplit("/", maxsplit=1)[-1].strip()
        if is_image_document(name, media_type):
            raise EnterpriseKnowledgeError("images_not_supported")
        if (
            name in ("", ".", "..")
            or len(name.encode("utf-8")) > 255
            or any(ord(char) < 32 for char in name)
        ):
            raise EnterpriseKnowledgeError("invalid_filename")
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            await self._assert_role(session)
            await self.spaces.lock_authorization(session)
            if document_id is None:
                space_id = space_id or COMPAT_SPACE_ID
                await self._require_scope(
                    session, actor_id, space_id, folder_id, action="contribute"
                )
            else:
                doc = await self._document_record(session, document_id)
                space_id, folder_id = doc["space_id"], doc["folder_id"]
                own_draft = (
                    doc["status"] == "draft"
                    and doc["submitter_user_id"] == actor_id
                )
                await self._require_scope(
                    session,
                    actor_id,
                    space_id,
                    folder_id,
                    action="contribute" if own_draft else "edit",
                )
                await self._document_record(session, document_id, lock=True)
            try:
                digest, size = await run_sync_io(
                    _store_object, self.directory, source, limit
                )
            except EnterpriseKnowledgeError:
                raise
            except (OSError, ValueError) as exc:
                raise EnterpriseKnowledgeError("object_unavailable") from exc
            params = {
                "actor": actor_id,
                "id": document_id or uuid4(),
                "version": uuid4(),
                "digest": digest,
                "size": size,
                "name": name,
                "mime": mimetypes.guess_type(name)[0]
                or "application/octet-stream",
                "space": space_id,
                "folder": folder_id,
            }
            await session.execute(
                text(
                    f"INSERT INTO {self.schema}.enterprise_knowledge_objects (sha256,size) "
                    "VALUES (:digest,:size) ON CONFLICT DO NOTHING",
                ),
                params,
            )
            if document_id is None:
                await session.execute(
                    text(
                        f"INSERT INTO {self.schema}.enterprise_knowledge_documents "
                        "(id,submitter_user_id,current_version_id,space_id,folder_id,source_kind,source_type,updated_by) "
                        "VALUES (:id,:actor,:version,:space,:folder,'uploaded','manual_upload',:actor)",
                    ),
                    params,
                )
            await session.execute(
                text(
                    f"INSERT INTO {self.schema}.enterprise_knowledge_versions "
                    "(id,document_id,sha256,size,name,media_type,created_by) "
                    "VALUES (:version,:id,:digest,:size,:name,:mime,:actor)",
                ),
                params,
            )
            if document_id is not None:
                await session.execute(
                    text(
                        f"UPDATE {self.schema}.enterprise_knowledge_documents "
                        "SET pending_version_id=:version,updated_by=:actor,updated_at=now() WHERE id=:id",
                    ),
                    params,
                )
            row = (
                (
                    await session.execute(
                        text(f"{self._documents_sql}WHERE d.id=:id"), params
                    )
                )
                .mappings()
                .one()
            )
            return self._public(row)

    async def _require_scope(
        self, session, actor_id, space_id, folder_id=None, *, action="view"
    ):
        try:
            await self.spaces.require_scope(
                session, actor_id, space_id, folder_id, action=action
            )
        except KnowledgeSpaceError as exc:
            raise EnterpriseKnowledgeError(str(exc)) from exc

    async def _document_record(
        self, session, document_id: UUID, *, lock: bool = False
    ):
        row_lock = " FOR UPDATE" if lock else ""
        row = (
            (
                await session.execute(
                    text(
                        f"SELECT id,status,current_version_id,pending_version_id,space_id,folder_id,submitter_user_id "
                        f"FROM {self.schema}.enterprise_knowledge_documents WHERE id=:id{row_lock}",
                    ),
                    {"id": document_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise EnterpriseKnowledgeError("document_not_found")
        return row

    async def versions(self, actor_id: UUID, document_id: UUID) -> list[dict]:
        await self._visible_document(actor_id, document_id)
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            rows = (
                (
                    await session.execute(
                        text(
                            f"SELECT v.id,v.created_at,v.name,v.media_type,v.size, "
                            "v.id=d.current_version_id AS current,(v.id=d.pending_version_id) IS TRUE AS pending, "
                            f"{self._version_status()} AS version_status,p.published_at,p.revoked_at, "
                            f"{self.schema}.knowledge_member_label(v.created_by) AS created_by_display_name, "
                            f"{self.schema}.knowledge_member_label(p.published_by) AS published_by_display_name "
                            f"FROM {self.schema}.enterprise_knowledge_versions v "
                            f"JOIN {self.schema}.enterprise_knowledge_documents d ON v.document_id=d.id "
                            f"LEFT JOIN {self.schema}.knowledge_enterprise_version_publications p ON p.version_id=v.id "
                            f"WHERE d.id=:id AND {self._version_action('view')} ORDER BY v.created_at DESC,v.id",
                        ),
                        {"id": document_id},
                    )
                )
                .mappings()
                .all()
            )
            return [dict(row) for row in rows]

    async def set_published(
        self,
        actor_id: UUID,
        document_id: UUID,
        *,
        published: bool,
        expected_version_id: UUID | None = None,
    ) -> dict:
        affected = []
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            await self._assert_role(session)
            await self.spaces.lock_authorization(session)
            locked = await self._document_record(session, document_id)
            await self._require_scope(
                session,
                actor_id,
                locked["space_id"],
                locked["folder_id"],
                action="publish",
            )
            await self._document_record(session, document_id, lock=True)
            if published:
                target_version = (
                    locked["pending_version_id"]
                    or locked["current_version_id"]
                )
                if (
                    expected_version_id is not None
                    and expected_version_id != target_version
                ):
                    raise EnterpriseKnowledgeError("version_changed")
                version = (
                    (
                        await session.execute(
                            text(
                                f"SELECT v.sha256,v.size,p.revoked_at FROM {self.schema}.enterprise_knowledge_versions v "
                                f"LEFT JOIN {self.schema}.knowledge_enterprise_version_publications p ON p.version_id=v.id "
                                "WHERE v.document_id=:id AND v.id=:version",
                            ),
                            {"id": document_id, "version": target_version},
                        )
                    )
                    .mappings()
                    .one()
                )
                if version["revoked_at"] is not None:
                    raise EnterpriseKnowledgeError("version_withdrawn")
                try:
                    path = _file_object(
                        self.directory, version["sha256"], version["size"]
                    )
                    await run_sync_io(
                        verify_bytes,
                        path,
                        sha256=version["sha256"],
                        size=version["size"],
                    )
                except (OSError, ValueError) as exc:
                    raise EnterpriseKnowledgeError(
                        "object_unavailable"
                    ) from exc
            promotion = (
                "current_version_id=coalesce(pending_version_id,current_version_id),"
                "pending_version_id=NULL,"
                if published
                else ""
            )
            result = await session.execute(
                text(
                    f"UPDATE {self.schema}.enterprise_knowledge_documents SET {promotion} "
                    "status=:status,updated_by=:actor,updated_at=now() WHERE id=:id RETURNING id",
                ),
                {
                    "id": document_id,
                    "status": "published" if published else "withdrawn",
                    "actor": actor_id,
                },
            )
            if result.scalar_one_or_none() is None:
                raise EnterpriseKnowledgeError("document_not_found")
            row = (
                (
                    await session.execute(
                        text(
                            f"{self._documents_sql}WHERE d.id=:id",
                        ),
                        {"id": document_id, "actor": actor_id},
                    )
                )
                .mappings()
                .one()
            )
            if not published:
                affected = await self._scope_readers(session, locked)
        for user_id in affected:
            revoke_streams(user_id=user_id)
        return self._public(row)

    async def _scope_readers(self, session, document):
        predicate = self.spaces.scope_predicate(
            "u.user_id", ":space", "CAST(:folder AS uuid)", "view"
        )
        rows = await session.execute(
            text(
                f"SELECT u.user_id FROM {self.schema}.knowledge_active_member_ids() u(user_id) WHERE {predicate}"
            ),
            {"space": document["space_id"], "folder": document["folder_id"]},
        )
        return rows.scalars().all()

    async def withdraw_version(self, actor_id, document_id, version_id):
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            await self._assert_role(session)
            await self.spaces.lock_authorization(session)
            document = await self._document_record(session, document_id)
            await self._require_scope(
                session,
                actor_id,
                document["space_id"],
                document["folder_id"],
                action="publish",
            )
            await self._document_record(session, document_id, lock=True)
            result = await session.execute(
                text(
                    f"""
                UPDATE {self.schema}.knowledge_enterprise_version_publications
                SET revoked_at=now(),revoked_by=:actor
                WHERE document_id=:id AND version_id=:version AND revoked_at IS NULL
                RETURNING version_id
            """
                ),
                {"actor": actor_id, "id": document_id, "version": version_id},
            )
            if result.scalar_one_or_none() is None:
                raise EnterpriseKnowledgeError("document_not_found")
            affected = await self._scope_readers(session, document)
            await self.spaces._audit(
                session,
                actor_id,
                document["space_id"],
                "version_withdraw",
                version_id,
                {"document_id": document_id},
            )
        for user_id in affected:
            revoke_streams(user_id=user_id)

    async def document(self, actor_id, document_id, *, version_id=None):
        return self._public(
            await self._visible_document(
                actor_id, document_id, version_id=version_id
            )
        )

    async def _visible_document(
        self,
        actor_id: UUID,
        document_id: UUID,
        *,
        version_id: UUID | None = None,
        published_only: bool = False,
        action: str | None = None,
    ):
        operation = (
            action
            if action is not None
            else "reference"
            if published_only
            else "view"
        )
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            selected = self._select_documents(fixed_version=True)
            result = await session.execute(
                text(
                    f"{selected}WHERE d.id=:id AND {self.schema}.knowledge_can_access_version(v.id,:operation)",
                ),
                {
                    "actor": actor_id,
                    "id": document_id,
                    "version": version_id,
                    "operation": operation,
                },
            )
            row = result.mappings().one_or_none()
        if row is None:
            raise EnterpriseKnowledgeError("document_not_found")
        return row

    async def resolve_document(
        self,
        actor_id: UUID,
        document_id: UUID,
        *,
        version_id: UUID | None = None,
        published_only: bool = False,
        action: str | None = None,
    ) -> tuple[dict, Path]:
        row = await self._visible_document(
            actor_id,
            document_id,
            version_id=version_id,
            published_only=published_only,
            action=action,
        )
        try:
            path = _file_object(self.directory, row["sha256"], row["size"])
            await run_sync_io(
                verify_bytes, path, sha256=row["sha256"], size=row["size"]
            )
        except (OSError, ValueError) as exc:
            raise EnterpriseKnowledgeError("object_unavailable") from exc
        await self._visible_document(
            actor_id,
            document_id,
            version_id=row["version_id"],
            published_only=published_only,
            action=action,
        )
        return self._public(row), path

    async def read(
        self,
        actor_id: UUID,
        document_id: UUID,
        *,
        version_id: UUID | None = None,
        offset: int = 0,
        limit: int = 65_536,
        published_only: bool = True,
    ) -> dict:
        if offset < 0 or not 1 <= limit <= 32_000_000:
            raise EnterpriseKnowledgeError("invalid_read_range")
        meta, path = await self.resolve_document(
            actor_id,
            document_id,
            version_id=version_id,
            published_only=published_only,
        )
        if meta["size"] > 128 * 1024 * 1024:
            raise EnterpriseKnowledgeError("text_too_large")
        try:
            parsed = await run_sync_io(
                extract_searchable_text,
                path,
                max_characters=MAX_INDEXED_CHARACTERS,
                filename=meta["name"],
            )
        except DocumentExtractionError as exc:
            raise EnterpriseKnowledgeError("text_unavailable") from exc
        await self._visible_document(
            actor_id,
            document_id,
            version_id=meta["version_id"],
            published_only=published_only,
        )
        data = parsed.encode("utf-8")
        offset = min(offset, len(data))
        while offset < len(data) and data[offset] & 0xC0 == 0x80:
            offset += 1
        end = min(offset + limit, len(data))
        while end > offset and end < len(data) and data[end] & 0xC0 == 0x80:
            end -= 1
        return {
            **meta,
            "content": data[offset:end].decode("utf-8"),
            "offset": offset,
            "next_offset": end if end < len(data) and end > offset else None,
            "truncated": end < len(data),
        }
