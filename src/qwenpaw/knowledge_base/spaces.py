# -*- coding: utf-8 -*-
"""企业知识库的目录、授权与移动事务。"""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ..access.stream_revocation import revoke_streams
from ..persistence.database import database_session, set_request_user

ORGANIZATION_ID = UUID("00000000-0000-0000-0000-000000000001")
COMPAT_SPACE_ID = UUID("00000000-0000-0000-0000-000000000002")
POLICY_FIELDS = (
    "allow_reference",
    "allow_download",
    "allow_export",
    "allow_reshare",
)
MOVE_ACTIONS = (
    "view",
    "reference",
    "download",
    "export",
    "reshare",
    "contribute",
    "edit",
    "publish",
)
VISIBILITY = {"enterprise": "organization", "restricted": "restricted"}


class KnowledgeSpaceError(ValueError):
    """可稳定翻译的知识库业务错误。"""


def _name(value: str) -> str:
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > 128
        or normalized in {".", ".."}
        or any(char in "/\\" or ord(char) < 32 for char in normalized)
    ):
        raise KnowledgeSpaceError("invalid_name")
    return normalized


class KnowledgeSpaceService:
    def __init__(self, *, schema: str, session_factory=database_session):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("invalid_database_schema")
        self.schema = f'"{schema}"'
        self.sessions = session_factory

    async def _query(self, session, statement, params=None):
        try:
            return await session.execute(text(statement), params or {})
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == "23505":
                raise KnowledgeSpaceError("duplicate_name") from exc
            raise

    async def _items(self, session, statement, params=None):
        return [
            dict(row)
            for row in (await self._query(session, statement, params))
            .mappings()
            .all()
        ]

    async def _one(self, session, statement, params=None):
        row = (
            (await self._query(session, statement, params))
            .mappings()
            .one_or_none()
        )
        return dict(row) if row else None

    async def _flag(self, session, function: str):
        return bool(
            (
                await self._query(
                    session, f"SELECT {self.schema}.{function}()"
                )
            ).scalar_one()
        )

    @asynccontextmanager
    async def _session(self, actor_id):
        async with self.sessions() as session:
            await set_request_user(session, actor_id)
            yield session

    async def lock_authorization(self, session) -> int:
        locked = (
            await self._query(
                session, f"SELECT {self.schema}.knowledge_acl_lock()"
            )
        ).scalar_one()
        if locked is None:
            raise KnowledgeSpaceError("forbidden")
        return locked

    def scope_predicate(self, actor, space, folder, action) -> str:
        return f"{self.schema}.knowledge_actor_can_access_space({actor},{space},{folder},'{action}')"

    async def require_scope(
        self, session, actor_id, space_id, folder_id=None, *, action="view"
    ) -> None:
        predicate = self.scope_predicate(
            ":actor", ":space", "CAST(:folder AS uuid)", action
        )
        params = {"actor": actor_id, "space": space_id, "folder": folder_id}
        allowed = (
            await self._query(session, f"SELECT {predicate}", params)
        ).scalar_one()
        if allowed:
            return
        if action != "view":
            await self.require_scope(session, actor_id, space_id, folder_id)
            raise KnowledgeSpaceError("forbidden")
        raise KnowledgeSpaceError(
            "folder_not_found" if folder_id else "space_not_found"
        )

    @staticmethod
    def _space_public(row):
        return {
            **row,
            "visibility": (
                "enterprise"
                if row["visibility"] == "organization"
                else "restricted"
            ),
        }

    async def _read_spaces(self, session, actor_id, space_id=None):
        db = self.schema
        manage = self.scope_predicate(":actor", "s.id", "NULL::uuid", "manage")
        upload = self.scope_predicate(
            ":actor", "s.id", "NULL::uuid", "contribute"
        )
        rows = await self._items(
            session,
            f"""
            SELECT s.id,s.name,s.description,s.owner_user_id,s.visibility,s.updated_at,s.created_at,
                   s.allow_reference,s.allow_download,s.allow_export,s.allow_reshare,
                   s.allow_access_request,false AS can_request,
                   {db}.knowledge_member_label(s.owner_user_id) AS owner_display_name,
                   {db}.knowledge_space_role(s.id,NULL) AS role,
                   {manage} AS can_manage, {upload} AS can_upload,
                   (SELECT count(*) FROM {db}.enterprise_knowledge_documents d
                    WHERE d.space_id=s.id AND {db}.knowledge_can_access_version(d.current_version_id,'view'))
                    AS document_count
            FROM {db}.knowledge_spaces s
            WHERE s.archived_at IS NULL AND {db}.knowledge_space_role(s.id,NULL) IS NOT NULL
              AND (CAST(:space AS uuid) IS NULL OR s.id=:space)
            ORDER BY s.updated_at DESC,s.id
        """,
            {"actor": actor_id, "space": space_id},
        )
        accessible = [self._space_public(row) for row in rows]
        discoverable = await self._items(
            session,
            f"""
            SELECT id,name FROM {db}.knowledge_discover_spaces()
            WHERE (CAST(:space AS uuid) IS NULL OR id=:space)
            ORDER BY lower(name),id
        """,
            {"space": space_id},
        )
        accessible_ids = {row["id"] for row in accessible}
        accessible.extend(
            {
                **row,
                "visibility": "restricted",
                "role": None,
                "can_request": True,
                "can_manage": False,
                "can_upload": False,
            }
            for row in discoverable
            if row["id"] not in accessible_ids
        )
        return accessible

    async def list_spaces(self, actor_id):
        async with self._session(actor_id) as session:
            govern = await self._flag(
                session, "knowledge_can_open_organization"
            )
            return {
                "items": await self._read_spaces(session, actor_id),
                "can_create": await self._flag(
                    session, "knowledge_can_create_space"
                ),
                "can_open_enterprise": govern,
                "can_manage_groups": govern,
            }

    async def get_space(self, actor_id, space_id):
        async with self._session(actor_id) as session:
            return await self._get_space(session, actor_id, space_id)

    async def _get_space(self, session, actor_id, space_id):
        rows = await self._read_spaces(session, actor_id, space_id)
        if not rows:
            raise KnowledgeSpaceError("space_not_found")
        return rows[0]

    async def _audit(
        self, session, actor_id, space_id, action, target_id, details=None
    ):
        await self._query(
            session,
            f"""
            INSERT INTO {self.schema}.knowledge_space_audit_events
                (actor_id,space_id,action,target_id,details)
            VALUES (:actor,:space,:action,:target,CAST(:details AS jsonb))
        """,
            {
                "actor": actor_id,
                "space": space_id,
                "action": action,
                "target": target_id,
                "details": json.dumps(
                    details or {}, ensure_ascii=False, default=str
                ),
            },
        )

    async def create_space(
        self,
        actor_id,
        *,
        name,
        description="",
        visibility="restricted",
        allow_reference=True,
        allow_download=False,
        allow_export=False,
        allow_reshare=False,
        allow_access_request=False,
    ):
        space_id = uuid4()
        name = _name(name)
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            if not await self._flag(session, "knowledge_can_create_space"):
                raise KnowledgeSpaceError("forbidden")
            if visibility == "enterprise" and not await self._flag(
                session, "knowledge_can_open_organization"
            ):
                raise KnowledgeSpaceError("forbidden")
            await self._query(
                session,
                f"""
                INSERT INTO {self.schema}.knowledge_spaces
                  (id,organization_id,name,description,owner_user_id,visibility,
                   allow_reference,allow_download,allow_export,allow_reshare,allow_access_request)
                VALUES (:id,:organization,:name,:description,:actor,:visibility,
                        :reference,:download,:export,:reshare,:allow_request)
            """,
                {
                    "id": space_id,
                    "organization": ORGANIZATION_ID,
                    "name": name,
                    "description": description.strip(),
                    "actor": actor_id,
                    "visibility": VISIBILITY[visibility],
                    "reference": allow_reference,
                    "download": allow_download,
                    "export": allow_export,
                    "reshare": allow_reshare,
                    "allow_request": allow_access_request,
                },
            )
            await self._query(
                session,
                f"""
                INSERT INTO {self.schema}.knowledge_space_members(space_id,user_id,role)
                VALUES (:space,:actor,'manager')
                ON CONFLICT (space_id,user_id) DO NOTHING
            """,
                {"space": space_id, "actor": actor_id},
            )
            await self._audit(
                session,
                actor_id,
                space_id,
                "space_create",
                space_id,
                {"visibility": visibility},
            )
            return await self._get_space(session, actor_id, space_id)

    async def update_space(self, actor_id, space_id, changes):
        changes = dict(changes)
        approved = changes.pop("approve_expansion", False)
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self.require_scope(
                session, actor_id, space_id, action="manage"
            )
            old = await self._get_space(session, actor_id, space_id)
            if (
                changes.get("visibility") == "enterprise"
                and old["visibility"] != "enterprise"
            ):
                if not await self._flag(
                    session, "knowledge_can_open_organization"
                ):
                    raise KnowledgeSpaceError("forbidden")
                if not approved:
                    raise KnowledgeSpaceError("approval_required")
            if (
                any(
                    changes.get(field) and not old[field]
                    for field in POLICY_FIELDS
                )
                and not approved
            ):
                raise KnowledgeSpaceError("approval_required")
            allowed = (
                "name",
                "description",
                "visibility",
                "allow_access_request",
                *POLICY_FIELDS,
            )
            values = {
                key: value for key, value in changes.items() if key in allowed
            }
            if "name" in values:
                values["name"] = _name(values["name"])
            if "visibility" in values:
                values["visibility"] = VISIBILITY[values["visibility"]]
            if values:
                updates = ",".join(f"{key}=:{key}" for key in values)
                await self._query(
                    session,
                    f"UPDATE {self.schema}.knowledge_spaces SET {updates},updated_at=now() WHERE id=:space",
                    {**values, "space": space_id},
                )
                await self._audit(
                    session,
                    actor_id,
                    space_id,
                    "space_update",
                    space_id,
                    values,
                )
            return await self._get_space(session, actor_id, space_id)

    async def request_access(self, actor_id, space_id, reason):
        db = self.schema
        params = {
            "id": uuid4(),
            "space": space_id,
            "actor": actor_id,
            "reason": reason.strip(),
        }
        async with self._session(actor_id) as session:
            eligible = (
                await self._query(
                    session,
                    f"SELECT {db}.knowledge_can_request_space(:space)",
                    params,
                )
            ).scalar_one()
            if not eligible:
                raise KnowledgeSpaceError("space_not_found")
            await self.lock_authorization(session)
            eligible = (
                await self._query(
                    session,
                    f"SELECT {db}.knowledge_can_request_space(:space)",
                    params,
                )
            ).scalar_one()
            if not eligible:
                raise KnowledgeSpaceError("space_not_found")
            if (
                await self._query(
                    session,
                    f"SELECT {db}.knowledge_space_role(:space,NULL)",
                    params,
                )
            ).scalar_one():
                raise KnowledgeSpaceError("already_has_access")
            row = await self._one(
                session,
                f"""
                INSERT INTO {db}.knowledge_space_access_requests(id,space_id,requester_user_id,reason)
                VALUES (:id,:space,:actor,:reason)
                ON CONFLICT (space_id,requester_user_id) WHERE status='pending' DO NOTHING
                RETURNING id,status
            """,
                params,
            )
            if row is not None:
                return row
            return await self._one(
                session,
                f"""
                SELECT id,status FROM {db}.knowledge_space_access_requests
                WHERE space_id=:space AND requester_user_id=:actor AND status='pending'
            """,
                params,
            )

    async def access_requests(self, actor_id, space_id):
        db = self.schema
        async with self._session(actor_id) as session:
            await self.require_scope(
                session, actor_id, space_id, action="manage"
            )
            return {
                "items": await self._items(
                    session,
                    f"""
                SELECT id,requester_user_id,{db}.knowledge_member_label(requester_user_id) AS display_name,
                       reason,status,created_at,decided_at
                FROM {db}.knowledge_space_access_requests WHERE space_id=:space
                ORDER BY status='pending' DESC,created_at DESC,id
            """,
                    {"space": space_id},
                )
            }

    async def decide_access(
        self, actor_id, space_id, request_id, *, approved, role="viewer"
    ):
        db = self.schema
        params = {
            "id": request_id,
            "space": space_id,
            "actor": actor_id,
            "result": "approved" if approved else "rejected",
            "role": role,
        }
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self.require_scope(
                session, actor_id, space_id, action="manage"
            )
            row = await self._one(
                session,
                f"""
                SELECT requester_user_id,status FROM {db}.knowledge_space_access_requests
                WHERE id=:id AND space_id=:space
            """,
                params,
            )
            if row is None:
                raise KnowledgeSpaceError("request_not_found")
            if row["status"] != "pending":
                raise KnowledgeSpaceError("request_already_decided")
            user_id = row["requester_user_id"]
            if user_id == actor_id:
                raise KnowledgeSpaceError("forbidden")
            if approved:
                params["requester"] = user_id
                if not (
                    await self._query(
                        session,
                        f"SELECT {db}.knowledge_active_member(:requester)",
                        params,
                    )
                ).scalar_one():
                    raise KnowledgeSpaceError("principal_not_found")
                await self._query(
                    session,
                    f"""
                    INSERT INTO {db}.knowledge_space_members (space_id,user_id,role)
                    VALUES (:space,:requester,:role) ON CONFLICT DO NOTHING
                """,
                    params,
                )
            await self._query(
                session,
                f"""
                UPDATE {db}.knowledge_space_access_requests
                SET status=:result,decided_by=:actor,decided_at=now() WHERE id=:id AND space_id=:space
            """,
                params,
            )
            await self._audit(
                session,
                actor_id,
                space_id,
                "access_request_decision",
                request_id,
                {
                    "requester_user_id": user_id,
                    "approved": approved,
                    "role": role if approved else None,
                },
            )
            return {"id": request_id, "status": params["result"]}

    async def _read_folders(self, session, actor_id, space_id, folder_id=None):
        db = self.schema
        manage = self.scope_predicate(":actor", "f.space_id", "f.id", "manage")
        upload = self.scope_predicate(
            ":actor", "f.space_id", "f.id", "contribute"
        )
        return await self._items(
            session,
            f"""
            SELECT f.id,f.space_id,f.parent_id,f.name,f.restricted,f.allow_reference,
                   f.allow_download,f.allow_export,f.allow_reshare,f.created_at,f.updated_at,
                   {manage} AS can_manage,{upload} AS can_upload
            FROM {db}.knowledge_folders f
            WHERE f.space_id=:space AND {db}.knowledge_space_role(f.space_id,f.id) IS NOT NULL
              AND (CAST(:folder AS uuid) IS NULL OR f.id=:folder)
            ORDER BY lower(f.name),f.id
        """,
            {"actor": actor_id, "space": space_id, "folder": folder_id},
        )

    async def list_folders(self, actor_id, space_id):
        async with self._session(actor_id) as session:
            await self.require_scope(session, actor_id, space_id)
            return {
                "items": await self._read_folders(session, actor_id, space_id)
            }

    async def create_folder(
        self,
        actor_id,
        space_id,
        *,
        name,
        parent_id=None,
        restricted=False,
        allow_reference=None,
        allow_download=None,
        allow_export=None,
        allow_reshare=None,
    ):
        folder_id = uuid4()
        name = _name(name)
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self.require_scope(
                session, actor_id, space_id, parent_id, action="manage"
            )
            await self._query(
                session,
                f"""
                INSERT INTO {self.schema}.knowledge_folders
                   (id,space_id,parent_id,name,restricted,allow_reference,allow_download,allow_export,allow_reshare)
                VALUES (:id,:space,:parent,:name,:restricted,:reference,:download,:export,:reshare)
            """,
                {
                    "id": folder_id,
                    "space": space_id,
                    "parent": parent_id,
                    "name": name,
                    "restricted": restricted,
                    "reference": allow_reference is not False,
                    "download": allow_download is not False,
                    "export": allow_export is not False,
                    "reshare": allow_reshare is not False,
                },
            )
            await self._audit(
                session,
                actor_id,
                space_id,
                "folder_create",
                folder_id,
                {"parent_id": parent_id},
            )
            return (
                await self._read_folders(
                    session, actor_id, space_id, folder_id
                )
            )[0]

    async def update_folder(self, actor_id, space_id, folder_id, changes):
        changes = dict(changes)
        approved = changes.pop("approve_expansion", False)
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self.require_scope(
                session, actor_id, space_id, folder_id, action="manage"
            )
            old = (
                await self._read_folders(
                    session, actor_id, space_id, folder_id
                )
            )[0]
            values = {
                key: changes[key] is not False
                for key in POLICY_FIELDS
                if key in changes
            }
            if changes.get("name") is not None:
                values["name"] = _name(changes["name"])
            if changes.get("restricted") is not None:
                values["restricted"] = changes["restricted"]
            expands = (
                values.get("restricted") is False and old["restricted"]
            ) or any(
                values.get(field) and not old[field] for field in POLICY_FIELDS
            )
            if expands and not approved:
                raise KnowledgeSpaceError("approval_required")
            if values:
                updates = ",".join(f"{key}=:{key}" for key in values)
                await self._query(
                    session,
                    f"UPDATE {self.schema}.knowledge_folders SET {updates},updated_at=now() "
                    "WHERE id=:folder AND space_id=:space",
                    {**values, "folder": folder_id, "space": space_id},
                )
                await self._audit(
                    session,
                    actor_id,
                    space_id,
                    "folder_update",
                    folder_id,
                    values,
                )
            return (
                await self._read_folders(
                    session, actor_id, space_id, folder_id
                )
            )[0]

    async def members(self, actor_id, space_id, folder_id=None):
        db = self.schema
        scope = "folder" if folder_id else "space"
        folder_filter = "AND p.folder_id=:folder" if folder_id else ""
        async with self._session(actor_id) as session:
            await self.require_scope(
                session, actor_id, space_id, folder_id, action="manage"
            )
            rows = await self._items(
                session,
                f"""
                SELECT 'user' AS principal_type,p.user_id AS principal_id,p.role,
                       {db}.knowledge_member_label(p.user_id) AS display_name,p.created_at
                FROM {db}.knowledge_{scope}_members p WHERE p.space_id=:space {folder_filter}
                UNION ALL
                SELECT 'group' AS principal_type,p.group_id AS principal_id,p.role,
                       g.name AS display_name,p.created_at
                FROM {db}.knowledge_{scope}_group_grants p JOIN {db}.knowledge_groups g ON g.id=p.group_id
                WHERE p.space_id=:space {folder_filter}
                ORDER BY principal_type,display_name,principal_id
            """,
                {"space": space_id, "folder": folder_id},
            )
            return {"items": rows}

    async def member_candidates(self, actor_id, space_id, query):
        db = self.schema
        async with self._session(actor_id) as session:
            await self.require_scope(
                session, actor_id, space_id, action="manage"
            )
            return {
                "items": await self._items(
                    session,
                    f"""
                SELECT id,display_name FROM (
                    SELECT u.id,{db}.knowledge_member_label(u.id) AS display_name
                    FROM {db}.knowledge_active_member_ids() u(id)
                ) AS candidates
                WHERE strpos(lower(display_name),lower(:query))>0
                ORDER BY lower(display_name),id LIMIT 50
            """,
                    {"query": query.strip()},
                )
            }

    async def set_member(
        self,
        actor_id,
        space_id,
        folder_id,
        principal_type,
        principal_id,
        *,
        role,
    ):
        db = self.schema
        if role == "manager" and (folder_id or principal_type != "user"):
            raise KnowledgeSpaceError("invalid_role")
        scope = "folder" if folder_id else "space"
        principal_column = (
            "user_id" if principal_type == "user" else "group_id"
        )
        table = f"{db}.knowledge_{scope}_{'members' if principal_type == 'user' else 'group_grants'}"
        folder_filter = "AND folder_id=:folder" if folder_id else ""
        params = {
            "space": space_id,
            "folder": folder_id,
            "principal": principal_id,
            "role": role,
        }
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self.require_scope(
                session, actor_id, space_id, folder_id, action="manage"
            )
            current = await self._one(
                session,
                f"SELECT role FROM {table} "
                f"WHERE space_id=:space {folder_filter} AND {principal_column}=:principal",
                params,
            )
            if current and current["role"] == "manager" and role != "manager":
                other_admin = (
                    await self._query(
                        session,
                        f"""
                    SELECT EXISTS (SELECT 1 FROM {table} WHERE space_id=:space AND user_id<>:principal
                        AND role='manager' AND {db}.knowledge_active_member(user_id))
                """,
                        params,
                    )
                ).scalar_one()
                if not other_admin:
                    raise KnowledgeSpaceError("last_admin")
            await self._audit(
                session,
                actor_id,
                space_id,
                "scope_member_update",
                principal_id,
                {
                    "principal_type": principal_type,
                    "role": role,
                    "folder_id": folder_id,
                },
            )
            if role:
                active = (
                    f"{db}.knowledge_active_member(:principal)"
                    if principal_type == "user"
                    else (
                        f"EXISTS (SELECT 1 FROM {db}.knowledge_groups WHERE id=:principal)"
                    )
                )
                if not (
                    await self._query(session, f"SELECT {active}", params)
                ).scalar_one():
                    raise KnowledgeSpaceError("principal_not_found")
                columns, bindings = (
                    (",folder_id", ",:folder") if folder_id else ("", "")
                )
                conflict = "space_id,folder_id" if folder_id else "space_id"
                await self._query(
                    session,
                    f"""
                    INSERT INTO {table}(space_id,{principal_column},role{columns})
                    VALUES (:space,:principal,:role{bindings})
                    ON CONFLICT ({conflict},{principal_column}) DO UPDATE SET role=EXCLUDED.role
                """,
                    params,
                )
            else:
                await self._query(
                    session,
                    f"DELETE FROM {table} WHERE space_id=:space {folder_filter} "
                    f"AND {principal_column}=:principal",
                    params,
                )
        if principal_type == "user" and current and current["role"] != role:
            revoke_streams(user_id=principal_id)

    async def _require_governance(self, session):
        if not await self._flag(session, "knowledge_can_open_organization"):
            raise KnowledgeSpaceError("forbidden")

    async def list_orphaned_spaces(self, actor_id):
        async with self._session(actor_id) as session:
            await self._require_governance(session)
            return {
                "items": await self._items(
                    session,
                    f"SELECT id,name FROM {self.schema}.knowledge_orphaned_spaces() "
                    "ORDER BY lower(name),id",
                ),
            }

    async def recover_manager(
        self,
        actor_id,
        space_id,
        successor_user_id,
        *,
        reason,
        confirmed,
    ):
        reason = reason.strip()
        if confirmed is not True:
            raise KnowledgeSpaceError("recovery_confirmation_required")
        if not reason or len(reason) > 1024:
            raise KnowledgeSpaceError("invalid_reason")
        async with self._session(actor_id) as session:
            await self._require_governance(session)
            outcome = (
                await self._query(
                    session,
                    f"SELECT {self.schema}.knowledge_recover_space_manager(:space,:successor,:reason)",
                    {
                        "space": space_id,
                        "successor": successor_user_id,
                        "reason": reason,
                    },
                )
            ).scalar_one()
            if outcome != "ok":
                # 正常库和不存在的库返回同一个恢复结果，不额外披露私有库。
                if outcome in {"space_not_found", "space_not_orphaned"}:
                    outcome = "space_recovery_unavailable"
                raise KnowledgeSpaceError(outcome)

    async def list_groups(self, actor_id):
        async with self._session(actor_id) as session:
            can_manage = await self._flag(
                session, "knowledge_can_open_organization"
            )
            return {
                "items": await self._read_groups(session),
                "can_manage": can_manage,
                "can_delete": can_manage
                and await self._group_delete_available(session),
            }

    async def _read_groups(self, session, group_id=None):
        db = self.schema
        return await self._items(
            session,
            f"""
                SELECT g.id,g.name,g.created_by,g.created_at,g.updated_at,
                       {db}.knowledge_member_label(g.created_by) AS created_by_display_name,
                       (SELECT count(*) FROM {db}.knowledge_group_members m
                        WHERE m.group_id=g.id) AS member_count
                FROM {db}.knowledge_groups g
                WHERE (CAST(:group AS uuid) IS NULL OR g.id=:group)
                ORDER BY lower(g.name),g.id
            """,
            {"group": group_id},
        )

    async def _get_group(self, session, group_id):
        rows = await self._read_groups(session, group_id)
        if not rows:
            raise KnowledgeSpaceError("group_not_found")
        return rows[0]

    async def get_group(self, actor_id, group_id):
        async with self._session(actor_id) as session:
            await self._require_governance(session)
            return await self._get_group(session, group_id)

    async def _group_delete_available(self, session):
        # 已部署旧库仍可管理组和成员；删除仅在最小权限迁移后开放。
        return bool(
            (
                await self._query(
                    session,
                    """
                SELECT EXISTS (
                    SELECT 1 FROM pg_catalog.pg_policy p
                    JOIN pg_catalog.pg_class c ON c.oid=p.polrelid
                    JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname=:schema AND c.relname='knowledge_groups'
                      AND p.polname='knowledge_space_delete' AND p.polcmd='d'
                      AND pg_catalog.has_table_privilege(c.oid,'DELETE')
                )
            """,
                    {"schema": self.schema.strip('"')},
                )
            ).scalar_one()
        )

    async def create_group(self, actor_id, name):
        db = self.schema
        group_id = uuid4()
        params = {
            "id": group_id,
            "name": _name(name),
            "org": ORGANIZATION_ID,
            "actor": actor_id,
        }
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self._require_governance(session)
            await self._query(
                session,
                f"INSERT INTO {db}.knowledge_groups (id,organization_id,name,created_by) "
                "VALUES (:id,:org,:name,:actor)",
                params,
            )
            await self._audit(
                session,
                actor_id,
                None,
                "group_create",
                group_id,
                {"name": params["name"]},
            )
            return await self._get_group(session, group_id)

    async def update_group(self, actor_id, group_id, name):
        normalized = _name(name)
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self._require_governance(session)
            await self._require_group(session, group_id)
            await self._query(
                session,
                f"UPDATE {self.schema}.knowledge_groups SET name=:name,updated_at=now() "
                "WHERE id=:group",
                {"name": normalized, "group": group_id},
            )
            await self._audit(
                session,
                actor_id,
                None,
                "group_update",
                group_id,
                {"name": normalized},
            )
            return await self._get_group(session, group_id)

    async def delete_group(self, actor_id, group_id):
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self._require_governance(session)
            await self._require_group(session, group_id)
            if not await self._group_delete_available(session):
                raise KnowledgeSpaceError("group_delete_unavailable")
            members = await self._items(
                session,
                f"SELECT user_id FROM {self.schema}.knowledge_group_members WHERE group_id=:group",
                {"group": group_id},
            )
            await self._audit(
                session,
                actor_id,
                None,
                "group_delete",
                group_id,
                {"member_count": len(members)},
            )
            # FK 级联仅撤销组成员和组授权；组不能授予 manager，直接管理员授权保留。
            await self._query(
                session,
                f"DELETE FROM {self.schema}.knowledge_groups WHERE id=:group",
                {"group": group_id},
            )
        for member in members:
            revoke_streams(user_id=member["user_id"])

    async def group_members(self, actor_id, group_id):
        async with self._session(actor_id) as session:
            await self._require_governance(session)
            await self._require_group(session, group_id)
            supported = (
                await self._query(
                    session,
                    "SELECT to_regprocedure(:signature) IS NOT NULL",
                    {
                        "signature": f"{self.schema}.knowledge_group_member_snapshot(uuid)"
                    },
                )
            ).scalar_one()
            if supported:
                return {
                    "items": await self._items(
                        session,
                        f"SELECT user_id,display_name,created_at FROM {self.schema}.knowledge_group_member_snapshot(:group)",
                        {"group": group_id},
                    )
                }
            return {
                "items": await self._items(
                    session,
                    f"""
                SELECT user_id,{self.schema}.knowledge_member_label(user_id) AS display_name,created_at
                FROM {self.schema}.knowledge_group_members WHERE group_id=:group ORDER BY created_at,user_id
            """,
                    {"group": group_id},
                )
            }

    async def group_candidates(self, actor_id, group_id, query):
        async with self._session(actor_id) as session:
            await self._require_governance(session)
            await self._require_group(session, group_id)
            return await self._items(
                session,
                f"""
                WITH candidates AS (
                  SELECT * FROM {self.schema}.knowledge_share_candidates(:query)
                  UNION ALL
                  SELECT CAST(:actor AS uuid),NULL::text,{self.schema}.knowledge_member_label(:actor)
                  WHERE char_length(trim(:query)) BETWEEN 2 AND 128 AND (
                    strpos(lower({self.schema}.knowledge_member_label(:actor)),lower(trim(:query)))>0
                    OR CAST(:actor AS text)=trim(:query))
                )
                SELECT * FROM candidates c WHERE {self.schema}.knowledge_group_can_grant(:group,c.user_id)
                  AND NOT EXISTS(SELECT 1 FROM {self.schema}.knowledge_group_members gm
                    WHERE gm.group_id=:group AND gm.user_id=c.user_id)
                ORDER BY coalesce(nullif(c.display_name,''),c.username),c.user_id
            """,
                {"group": group_id, "actor": actor_id, "query": query},
            )

    async def _require_group(self, session, group_id):
        if not await self._one(
            session,
            f"SELECT id FROM {self.schema}.knowledge_groups WHERE id=:group",
            {"group": group_id},
        ):
            raise KnowledgeSpaceError("group_not_found")

    async def set_group_member(self, actor_id, group_id, user_id, *, enabled):
        db = self.schema
        params = {"group": group_id, "user": user_id}
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self._require_governance(session)
            await self._require_group(session, group_id)
            if enabled:
                authorized = (
                    await self._query(
                        session,
                        f"SELECT {db}.knowledge_group_can_grant(:group,:user)",
                        params,
                    )
                ).scalar_one()
                if not authorized:
                    raise KnowledgeSpaceError(
                        "group_self_grant"
                        if actor_id == user_id
                        else "forbidden"
                    )
                await self._query(
                    session,
                    f"INSERT INTO {db}.knowledge_group_members(group_id,user_id) "
                    "VALUES (:group,:user) ON CONFLICT DO NOTHING",
                    params,
                )
            else:
                await self._query(
                    session,
                    f"DELETE FROM {db}.knowledge_group_members WHERE group_id=:group AND user_id=:user",
                    params,
                )
            await self._query(
                session,
                f"UPDATE {db}.knowledge_groups SET updated_at=now() WHERE id=:group",
                {"group": group_id},
            )
            await self._audit(
                session,
                actor_id,
                None,
                "group_member_update",
                user_id,
                {"group_id": group_id, "enabled": enabled},
            )
        if not enabled:
            revoke_streams(user_id=user_id)

    async def creator_policy(self, actor_id):
        db = self.schema
        async with self._session(actor_id) as session:
            await self._require_governance(session)
            organization = await self._one(
                session,
                f"SELECT creation_mode FROM {db}.knowledge_organizations WHERE id=:org",
                {"org": ORGANIZATION_ID},
            )
            rows = await self._items(
                session,
                f"""
                SELECT 'user' AS principal_type,a.user_id AS principal_id,
                       {db}.knowledge_member_label(a.user_id) AS display_name
                FROM {db}.knowledge_space_creator_grants a WHERE a.user_id IS NOT NULL
                UNION ALL
                SELECT 'group',a.group_id,g.name FROM {db}.knowledge_space_creator_grants a
                JOIN {db}.knowledge_groups g ON g.id=a.group_id
                ORDER BY principal_type,display_name,principal_id
            """,
            )
            return {**organization, "items": rows}

    async def set_creation_mode(self, actor_id, creation_mode):
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self._require_governance(session)
            await self._query(
                session,
                f"UPDATE {self.schema}.knowledge_organizations SET creation_mode=:mode,updated_at=now() "
                "WHERE id=:org",
                {"org": ORGANIZATION_ID, "mode": creation_mode},
            )
            await self._audit(
                session,
                actor_id,
                None,
                "space_creation_mode",
                ORGANIZATION_ID,
                {"creation_mode": creation_mode},
            )

    async def set_creator_permission(
        self, actor_id, principal_id, enabled, *, principal_type="user"
    ):
        db = self.schema
        principal_column = (
            "user_id" if principal_type == "user" else "group_id"
        )
        params = {"org": ORGANIZATION_ID, "principal": principal_id}
        async with self._session(actor_id) as session:
            await self.lock_authorization(session)
            await self._require_governance(session)
            if enabled:
                if principal_type == "user":
                    if not (
                        await self._query(
                            session,
                            f"SELECT {db}.knowledge_active_member(:principal)",
                            params,
                        )
                    ).scalar_one():
                        raise KnowledgeSpaceError("principal_not_found")
                else:
                    await self._require_group(session, principal_id)
                await self._query(
                    session,
                    f"INSERT INTO {db}.knowledge_space_creator_grants (organization_id,{principal_column}) "
                    "VALUES (:org,:principal) ON CONFLICT DO NOTHING",
                    params,
                )
            else:
                await self._query(
                    session,
                    f"DELETE FROM {db}.knowledge_space_creator_grants WHERE organization_id=:org "
                    f"AND {principal_column}=:principal",
                    params,
                )
            await self._audit(
                session,
                actor_id,
                None,
                "space_creator_update",
                principal_id,
                {"enabled": enabled, "principal_type": principal_type},
            )

    async def _move_source(self, session, actor_id, kind, source_id):
        table, field, error = (
            ("knowledge_folders", "parent_id", "folder_not_found")
            if kind == "folder"
            else (
                "enterprise_knowledge_documents",
                "folder_id",
                "document_not_found",
            )
        )
        row = await self._one(
            session,
            f"SELECT id,space_id,{field} AS container_id,updated_at FROM {self.schema}.{table} "
            "WHERE id=:id",
            {"id": source_id},
        )
        if row is None:
            raise KnowledgeSpaceError(error)
        managed_folder = row["id"] if kind == "folder" else row["container_id"]
        await self.require_scope(
            session, actor_id, row["space_id"], managed_folder, action="manage"
        )
        return row

    async def _folder_subtree(self, session, space_id, root):
        rows = await self._items(
            session,
            f"""
            WITH RECURSIVE subtree(id) AS (
                SELECT id FROM {self.schema}.knowledge_folders WHERE id=:root AND space_id=:space
                UNION
                SELECT f.id FROM {self.schema}.knowledge_folders f JOIN subtree p ON p.id=f.parent_id
                WHERE f.space_id=:space
            ) SELECT id FROM subtree ORDER BY id
        """,
            {"root": root, "space": space_id},
        )
        return tuple(row["id"] for row in rows)

    async def _move_access(self, session, space_id, locations):
        # 文档版本沿同一个目录权限链。此处比较全部潜在操作，保守覆盖草稿及日后发布。
        policy = f"{self.schema}.knowledge_actor_can_access_space(u.user_id,:space,loc.folder_id,op.action)"
        rows = await self._items(
            session,
            f"""
            SELECT u.user_id,loc.folder_id,op.action
            FROM {self.schema}.knowledge_active_member_ids() AS u(user_id)
            CROSS JOIN unnest(CAST(:folders AS uuid[])) AS loc(folder_id)
            CROSS JOIN unnest(CAST(:actions AS text[])) AS op(action)
            WHERE {policy}
        """,
            {
                "space": space_id,
                "folders": list(locations),
                "actions": list(MOVE_ACTIONS),
            },
        )
        return {
            (row["folder_id"], row["user_id"], row["action"]) for row in rows
        }

    async def _apply_move(self, session, kind, source_id, space_id, folder_id):
        params = {"id": source_id, "space": space_id, "folder": folder_id}
        if kind == "folder":
            await self._query(
                session,
                f"UPDATE {self.schema}.knowledge_folders SET parent_id=:folder,updated_at=now() "
                "WHERE id=:id AND space_id=:space",
                params,
            )
        else:
            await self._query(
                session,
                f"UPDATE {self.schema}.enterprise_knowledge_documents "
                "SET space_id=:space,folder_id=:folder,updated_at=now() WHERE id=:id",
                params,
            )

    async def _move_plan(
        self, session, actor_id, kind, source_id, space_id, folder_id
    ):
        revision = await self.lock_authorization(session)
        source = await self._move_source(session, actor_id, kind, source_id)
        await self.require_scope(
            session, actor_id, space_id, folder_id, action="manage"
        )
        if kind == "folder":
            subtree = await self._folder_subtree(
                session, source["space_id"], source_id
            )
            if source["space_id"] != space_id or folder_id in subtree:
                raise KnowledgeSpaceError("invalid_destination")
            old_locations = new_locations = subtree
        else:
            old_locations, new_locations = (source["container_id"],), (
                folder_id,
            )
        before = await self._move_access(
            session, source["space_id"], old_locations
        )
        savepoint = await session.begin_nested()
        try:
            await self._apply_move(
                session, kind, source_id, space_id, folder_id
            )
            after = await self._move_access(session, space_id, new_locations)
        finally:
            await savepoint.rollback()
        if kind == "document":
            before = {(source_id, user, action) for _, user, action in before}
            after = {(source_id, user, action) for _, user, action in after}
        added, removed = after - before, before - after
        impact = [
            {
                "action": action,
                "added": len(
                    {user for _, user, value in added if value == action}
                ),
                "removed": len(
                    {user for _, user, value in removed if value == action}
                ),
            }
            for action in MOVE_ACTIONS
        ]
        ticket = hashlib.sha256(
            json.dumps(
                [
                    revision,
                    kind,
                    source_id,
                    source,
                    space_id,
                    folder_id,
                    impact,
                ],
                sort_keys=True,
                default=str,
            ).encode()
        ).hexdigest()
        return (
            {"revision": ticket, "expansion": bool(added), "impact": impact},
            source,
            removed,
        )

    async def preview_move(self, actor_id, *, kind, id, space_id, folder_id):
        async with self._session(actor_id) as session:
            result, _, _ = await self._move_plan(
                session, actor_id, kind, id, space_id, folder_id
            )
            return result

    async def move(
        self,
        actor_id,
        *,
        kind,
        id,
        space_id,
        folder_id,
        revision,
        approve_expansion,
    ):
        async with self._session(actor_id) as session:
            result, source, removed = await self._move_plan(
                session, actor_id, kind, id, space_id, folder_id
            )
            if result["revision"] != revision:
                raise KnowledgeSpaceError("revision_changed")
            if result["expansion"]:
                if not approve_expansion:
                    raise KnowledgeSpaceError("approval_required")
                await self.require_scope(
                    session,
                    actor_id,
                    source["space_id"],
                    source["container_id"],
                    action="publish",
                )
                await self.require_scope(
                    session, actor_id, space_id, folder_id, action="publish"
                )
            await self._apply_move(session, kind, id, space_id, folder_id)
            await self._audit(
                session,
                actor_id,
                space_id,
                f"{kind}_move",
                id,
                {
                    "source_space_id": source["space_id"],
                    "source_folder_id": source["container_id"],
                    "folder_id": folder_id,
                    "impact": result["impact"],
                    "revision": revision,
                },
            )
        for user_id in {user for _, user, _ in removed}:
            revoke_streams(user_id=user_id)
        return {
            **result,
            "id": id,
            "space_id": space_id,
            "folder_id": folder_id,
        }
