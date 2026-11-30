# -*- coding: utf-8 -*-
"""在专用 PostgreSQL schema 验证企业知识发布与授权。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.knowledge_base.enterprise import (
    EnterpriseKnowledgeError,
    EnterpriseKnowledgeService,
)
from qwenpaw.knowledge_base.spaces import COMPAT_SPACE_ID, KnowledgeSpaceError
from qwenpaw.app.routers import enterprise_knowledge
from qwenpaw.persistence.database import set_request_user

from test_migrations import _alembic_config


@pytest.mark.asyncio
@pytest.mark.integration
async def test_enterprise_publish_and_membership_revoke(
    postgres_test_schema, tmp_path, monkeypatch
):
    config = _alembic_config(postgres_test_schema)
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_async_engine(
        postgres_test_schema.async_url(), poolclass=NullPool
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    schema = f'"{postgres_test_schema.name}"'
    manager, outsider_admin, author, reader = (uuid4() for _ in range(4))

    @asynccontextmanager
    async def runtime_sessions():
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    async def can_read_version(user_id, version_id) -> bool:
        async with runtime_sessions() as session:
            await set_request_user(session, user_id)
            return (
                await session.execute(
                    text(
                        f"SELECT {schema}.knowledge_enterprise_can_read_version(:version)",
                    ),
                    {"version": version_id},
                )
            ).scalar_one()

    try:
        async with sessions.begin() as session:
            await session.execute(
                text(f"GRANT USAGE ON SCHEMA {schema} TO qwenpaw_runtime")
            )
            for user, role in (
                (manager, "admin"),
                (outsider_admin, "admin"),
                (author, "member"),
                (reader, "member"),
            ):
                await session.execute(
                    text(
                        f"INSERT INTO {schema}.users (id, username, password_hash, platform_role, status) "
                        "VALUES (:id, :name, 'hash', :role, 'active')",
                    ),
                    {"id": user, "name": str(user), "role": role},
                )

        service = EnterpriseKnowledgeService(
            schema=postgres_test_schema.name,
            working_dir=tmp_path,
            session_factory=runtime_sessions,
        )
        assert await service.membership(manager) == {
            "role": None,
            "can_bootstrap": True,
            "can_delete_members": False,
            "can_manage_group_membership": False,
        }
        with pytest.raises(EnterpriseKnowledgeError, match="forbidden"):
            await service.assign(reader, reader, "manager", bootstrap=True)
        await service.assign(manager, manager, "manager", bootstrap=True)
        assert await service.membership(outsider_admin) == {
            "role": None,
            "can_bootstrap": False,
            "can_delete_members": False,
            "can_manage_group_membership": False,
        }
        with pytest.raises(EnterpriseKnowledgeError, match="forbidden"):
            await service.assign(
                outsider_admin, outsider_admin, "manager", bootstrap=True
            )
        with pytest.raises(EnterpriseKnowledgeError, match="last_manager"):
            await service.assign(manager, manager, None)
        for user in (author, reader):
            await service.assign(manager, user, "member")
            await service.spaces.set_member(
                manager,
                COMPAT_SPACE_ID,
                None,
                "user",
                user,
                role="contributor",
            )

        raw = "企业资料正文（属同一内容对象）".encode("utf-8")
        with pytest.raises(EnterpriseKnowledgeError, match="file_too_large"):
            await service.upload(
                author, filename="事故方案.md", source=BytesIO(raw), limit=5
            )
        document = await service.upload(
            author, filename="企业资料.md", source=BytesIO(raw), limit=100
        )
        artifact = await service.upload(
            author, filename="另一个登记.md", source=BytesIO(raw), limit=100
        )
        version = document["current_version_id"]
        doc_id = document["id"]
        assert document["status"] == "draft"
        assert not await can_read_version(author, version)
        assert (await service.read(author, doc_id, published_only=False))[
            "content"
        ] == raw.decode()
        assert (await service.read(manager, doc_id, published_only=False))[
            "content"
        ] == raw.decode()
        assert (
            await service.list_documents(reader, query="", offset=0, limit=10)
        )["total"] == 0
        with pytest.raises(
            EnterpriseKnowledgeError, match="document_not_found"
        ):
            await service.read(reader, doc_id, published_only=False)
        with pytest.raises(EnterpriseKnowledgeError, match="forbidden"):
            await service.set_published(author, doc_id, published=True)

        await service.set_published(manager, doc_id, published=True)
        assert await can_read_version(reader, version)
        assert (await service.reference_documents(reader))[0]["id"] == doc_id
        iterable = await service.read(
            reader, doc_id, version_id=version, limit=9
        )
        assert (
            len(iterable["content"].encode()) <= 9
            and iterable["next_offset"] == 9
        )
        metadata, path = await service.resolve_document(
            reader, doc_id, version_id=version
        )
        assert metadata["name"] == "企业资料.md" and path.read_bytes() == raw
        _, duplicated = await service.resolve_document(author, artifact["id"])
        assert duplicated == path
        assert (
            list(
                (tmp_path / "user_libraries" / ".enterprise_knowledge").glob(
                    ".incoming-*"
                )
            )
            == []
        )
        app = FastAPI()
        app.include_router(enterprise_knowledge.router, prefix="/api")
        monkeypatch.setattr(enterprise_knowledge, "_service", lambda: service)
        monkeypatch.setattr(
            enterprise_knowledge,
            "_actor_id",
            lambda request: UUID(request.headers["X-Test-User"]),
        )
        url = f"/api/enterprise-knowledge/documents/{doc_id}/download?version_id={version}"
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            head = await client.head(url, headers={"X-Test-User": str(reader)})
            assert head.status_code == 200 and head.content == b""
            assert head.headers["Cache-Control"] == "private, no-store"
            assert head.headers["Content-Length"] == str(len(raw))
            partial = await client.get(
                url, headers={"X-Test-User": str(reader), "Range": "bytes=0-5"}
            )
            assert partial.status_code == 206 and partial.content == raw[:6]
            denied = await client.head(
                url, headers={"X-Test-User": str(outsider_admin)}
            )
            assert denied.status_code == 404
        with pytest.raises(
            EnterpriseKnowledgeError, match="document_not_found"
        ):
            await service.resolve_document(outsider_admin, doc_id)

        replacement = "需经理审阅的新企业版本".encode("utf-8")
        with pytest.raises(EnterpriseKnowledgeError, match="forbidden"):
            await service.upload(
                author,
                filename="不允许.md",
                source=BytesIO(replacement),
                limit=100,
                document_id=doc_id,
            )
        updated = await service.upload(
            manager,
            filename="资料新版.md",
            source=BytesIO(replacement),
            limit=100,
            document_id=doc_id,
        )
        pending_version = updated["pending_version_id"]
        assert pending_version is not None and pending_version != version
        assert updated["current_version_id"] == version
        assert (await service.reference_documents(reader))[0][
            "current_version_id"
        ] == version
        assert (await service.read(reader, doc_id))["content"] == raw.decode()
        assert not await can_read_version(manager, pending_version)
        with pytest.raises(
            EnterpriseKnowledgeError, match="document_not_found"
        ):
            await service.read(reader, doc_id, version_id=pending_version)
        assert (
            await service.read(
                manager,
                doc_id,
                version_id=pending_version,
                published_only=False,
            )
        )["content"] == replacement.decode()
        with pytest.raises(EnterpriseKnowledgeError, match="version_changed"):
            await service.set_published(
                manager, doc_id, published=True, expected_version_id=version
            )
        updated = await service.set_published(
            manager,
            doc_id,
            published=True,
            expected_version_id=pending_version,
        )
        assert (
            updated["pending_version_id"] is None
            and updated["current_version_id"] == pending_version
        )
        assert await can_read_version(reader, version)
        assert await can_read_version(reader, pending_version)
        assert (await service.reference_version(reader, version))[
            "id"
        ] == doc_id
        assert (await service.reference_version(reader, version))[
            "version_id"
        ] == version
        assert (await service.reference_version(reader, doc_id))[
            "version_id"
        ] == pending_version
        assert len(await service.versions(manager, doc_id)) == 2
        assert len(await service.versions(reader, doc_id)) == 2
        assert (
            await service.read(
                manager, doc_id, version_id=version, published_only=False
            )
        )["content"] == raw.decode()

        await service.withdraw_version(manager, doc_id, version)
        assert not await can_read_version(reader, version)
        with pytest.raises(
            EnterpriseKnowledgeError, match="document_not_found"
        ):
            await service.reference_version(reader, version)
        assert await can_read_version(reader, pending_version)

        await service.assign(manager, reader, None)
        assert not await can_read_version(reader, pending_version)
        with pytest.raises(
            EnterpriseKnowledgeError, match="document_not_found"
        ):
            await service.resolve_document(reader, doc_id)
        await service.set_published(manager, doc_id, published=False)
        assert not await can_read_version(author, pending_version)
        with pytest.raises(
            EnterpriseKnowledgeError, match="document_not_found"
        ):
            await service.resolve_document(author, doc_id)

        async with sessions.begin() as session:
            await session.execute(
                text(f"DELETE FROM {schema}.users WHERE id=:id"),
                {"id": author},
            )
        await service.set_published(manager, doc_id, published=True)
        await service.assign(manager, reader, "member")
        assert (await service.read(reader, doc_id))[
            "content"
        ] == replacement.decode()
        with pytest.raises(
            RuntimeError, match="knowledge_space_changes_prevent_downgrade"
        ):
            await asyncio.to_thread(
                command.downgrade, config, "0026_knowledge_index_jobs"
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_space_folder_acl_group_self_grant_and_move_revalidation(
    postgres_test_schema, tmp_path, monkeypatch
):
    config = _alembic_config(postgres_test_schema)
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_async_engine(
        postgres_test_schema.async_url(), poolclass=NullPool
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    schema = f'"{postgres_test_schema.name}"'
    governor, maintainer, viewer, other_member, outsider = (
        uuid4() for _ in range(5)
    )

    @asynccontextmanager
    async def runtime_sessions():
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    try:
        async with sessions.begin() as session:
            await session.execute(
                text(f"GRANT USAGE ON SCHEMA {schema} TO qwenpaw_runtime")
            )
            for user in (governor, maintainer, viewer, other_member, outsider):
                await session.execute(
                    text(
                        f"""
                    INSERT INTO {schema}.users (id,username,password_hash,platform_role,status)
                    VALUES (:id,:name,'hash',:role,'active')
                """
                    ),
                    {
                        "id": user,
                        "name": str(user),
                        "role": (
                            "admin"
                            if user in (governor, outsider)
                            else "member"
                        ),
                    },
                )

        enterprise = EnterpriseKnowledgeService(
            schema=postgres_test_schema.name,
            working_dir=tmp_path,
            session_factory=runtime_sessions,
        )
        spaces = enterprise.spaces
        await enterprise.assign(governor, governor, "manager", bootstrap=True)
        for actor in (maintainer, viewer, other_member):
            await enterprise.assign(governor, actor, "member")

        await spaces.set_creation_mode(governor, "selected")
        with pytest.raises(KnowledgeSpaceError, match="forbidden"):
            await spaces.create_space(maintainer, name="尚未授权的库")
        await spaces.set_creator_permission(governor, maintainer, True)
        with pytest.raises(KnowledgeSpaceError, match="forbidden"):
            await spaces.create_space(
                maintainer, name="未审核的全员库", visibility="enterprise"
            )
        private = await spaces.create_space(
            maintainer, name="研发共享", allow_download=True
        )
        space_id = private["id"]
        assert private["role"] == "manager"
        with pytest.raises(KnowledgeSpaceError, match="space_not_found"):
            await spaces.get_space(governor, space_id)
        assert (await spaces.list_spaces(outsider))["items"] == []
        with pytest.raises(KnowledgeSpaceError, match="space_not_found"):
            await spaces.request_access(other_member, space_id, "想查看资料")
        await spaces.update_space(
            maintainer, space_id, {"allow_access_request": True}
        )
        discoverable = await spaces.get_space(other_member, space_id)
        assert (
            discoverable["can_request"]
            and "document_count" not in discoverable
        )
        assert (
            "description" not in discoverable
            and "updated_at" not in discoverable
        )
        with pytest.raises(KnowledgeSpaceError, match="space_not_found"):
            await spaces.list_folders(other_member, space_id)
        queue_entry = await spaces.request_access(
            other_member, space_id, "想查看资料"
        )
        assert (await spaces.request_access(other_member, space_id, "再次点击"))[
            "id"
        ] == queue_entry["id"]
        assert (await spaces.access_requests(maintainer, space_id))["items"][
            0
        ]["id"] == queue_entry["id"]
        await spaces.decide_access(
            maintainer,
            space_id,
            queue_entry["id"],
            approved=True,
            role="viewer",
        )
        assert (await spaces.get_space(other_member, space_id))[
            "role"
        ] == "viewer"
        with pytest.raises(
            KnowledgeSpaceError, match="request_already_decided"
        ):
            await spaces.decide_access(
                maintainer,
                space_id,
                queue_entry["id"],
                approved=True,
                role="contributor",
            )

        await spaces.set_member(
            maintainer, space_id, None, "user", viewer, role="viewer"
        )
        closed = await spaces.create_folder(
            maintainer,
            space_id,
            name="受限目录",
            restricted=True,
            allow_download=False,
        )
        nested = await spaces.create_folder(
            maintainer, space_id, name="子目录", parent_id=closed["id"]
        )
        await spaces.set_member(
            maintainer, space_id, closed["id"], "user", viewer, role="viewer"
        )
        assert {
            item["id"]
            for item in (await spaces.list_folders(viewer, space_id))["items"]
        } == {closed["id"], nested["id"]}
        assert (await spaces.list_folders(other_member, space_id))[
            "items"
        ] == []

        group = await spaces.create_group(governor, "研发团队")
        await spaces.set_member(
            maintainer,
            space_id,
            closed["id"],
            "group",
            group["id"],
            role="viewer",
        )
        with pytest.raises(KnowledgeSpaceError, match="group_self_grant"):
            await spaces.set_group_member(
                governor, group["id"], governor, enabled=True
            )
        with pytest.raises(KnowledgeSpaceError, match="forbidden"):
            await spaces.set_group_member(
                governor, group["id"], other_member, enabled=True
            )

        document = await enterprise.upload(
            maintainer,
            filename="研发文档.md",
            source=BytesIO(b"enterprise workspace"),
            limit=100,
            space_id=space_id,
            folder_id=nested["id"],
        )
        document_id = document["id"]
        assert document["source_kind"] == "uploaded"
        assert (await enterprise.reference_documents(viewer)) == []
        await enterprise.set_published(maintainer, document_id, published=True)
        assert (await enterprise.document(viewer, document_id))[
            "can_download"
        ] is False
        assert (
            await enterprise.read(viewer, document_id, published_only=False)
        )["content"] == "enterprise workspace"
        with pytest.raises(
            EnterpriseKnowledgeError, match="document_not_found"
        ):
            await enterprise.resolve_document(
                viewer, document_id, action="download"
            )
        with pytest.raises(
            EnterpriseKnowledgeError, match="document_not_found"
        ):
            await enterprise.document(other_member, document_id)

        destination = await spaces.create_folder(
            maintainer, space_id, name="同受众允许下载", restricted=True
        )
        await spaces.set_member(
            maintainer,
            space_id,
            destination["id"],
            "user",
            viewer,
            role="viewer",
        )
        move = {
            "kind": "document",
            "id": document_id,
            "space_id": space_id,
            "folder_id": destination["id"],
        }
        preview = await spaces.preview_move(maintainer, **move)
        assert preview["expansion"]
        assert (
            next(
                item
                for item in preview["impact"]
                if item["action"] == "download"
            )["added"]
            > 0
        )
        assert (
            next(
                item for item in preview["impact"] if item["action"] == "view"
            )["added"]
            == 0
        )
        assert (await enterprise.document(maintainer, document_id))[
            "folder_id"
        ] == nested["id"]
        with pytest.raises(KnowledgeSpaceError, match="approval_required"):
            await spaces.move(
                maintainer,
                **move,
                revision=preview["revision"],
                approve_expansion=False,
            )
        await spaces.set_member(
            maintainer,
            space_id,
            destination["id"],
            "user",
            other_member,
            role="viewer",
        )
        with pytest.raises(KnowledgeSpaceError, match="revision_changed"):
            await spaces.move(
                maintainer,
                **move,
                revision=preview["revision"],
                approve_expansion=True,
            )
        preview = await spaces.preview_move(maintainer, **move)
        await spaces.move(
            maintainer,
            **move,
            revision=preview["revision"],
            approve_expansion=True,
        )
        assert (await enterprise.document(other_member, document_id))[
            "folder_id"
        ] == destination["id"]
        assert (
            await enterprise.resolve_document(
                viewer, document_id, action="download"
            )
        )[1].read_bytes() == b"enterprise workspace"
        with pytest.raises(KnowledgeSpaceError, match="invalid_destination"):
            await spaces.preview_move(
                maintainer,
                kind="folder",
                id=closed["id"],
                space_id=space_id,
                folder_id=nested["id"],
            )
        folder_move = {
            "kind": "folder",
            "id": nested["id"],
            "space_id": space_id,
            "folder_id": None,
        }
        preview = await spaces.preview_move(maintainer, **folder_move)
        assert preview["expansion"]
        await spaces.move(
            maintainer,
            **folder_move,
            revision=preview["revision"],
            approve_expansion=True,
        )
        assert (
            next(
                folder
                for folder in (
                    await spaces.list_folders(other_member, space_id)
                )["items"]
                if folder["id"] == nested["id"]
            )["parent_id"]
            is None
        )

        from qwenpaw.app.routers import knowledge_spaces

        app = FastAPI()
        app.include_router(knowledge_spaces.router, prefix="/api")
        monkeypatch.setattr(knowledge_spaces, "_service", lambda: spaces)
        monkeypatch.setattr(
            knowledge_spaces,
            "_actor_id",
            lambda request: UUID(request.headers["X-Test-User"]),
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            scopes = f"/api/knowledge-spaces/{space_id}"
            manager_headers = {"X-Test-User": str(maintainer)}
            assigned = await client.get(
                f"{scopes}/folders/{destination['id']}/members",
                headers=manager_headers,
            )
            assert (
                assigned.status_code == 200
                and len(assigned.json()["items"]) == 2
            )
            candidates = await client.get(
                f"{scopes}/member-candidates", headers=manager_headers
            )
            assert (
                candidates.status_code == 200
                and len(candidates.json()["items"]) == 4
            )
            hidden = await client.get(
                scopes, headers={"X-Test-User": str(outsider)}
            )
            assert hidden.status_code == 404

            governance_headers = {"X-Test-User": str(governor)}
            outsider_headers = {"X-Test-User": str(outsider)}
            orphaned = "/api/knowledge-spaces/orphaned"
            recover = f"{scopes}/recover-manager"
            recovery = {
                "successor_user_id": str(viewer),
                "reason": "原库管理员已离岗，由现有成员继续管理。",
                "confirmed": True,
            }
            assert (
                await client.get(orphaned, headers=outsider_headers)
            ).status_code == 403
            assert (
                await client.post(
                    recover, json=recovery, headers=outsider_headers
                )
            ).status_code == 403
            healthy = await client.get(orphaned, headers=governance_headers)
            assert healthy.json() == {"items": []}
            assert (
                await client.post(
                    recover, json=recovery, headers=governance_headers
                )
            ).status_code == 409

            await enterprise.assign(governor, maintainer, None)
            stale = await client.get(orphaned, headers=governance_headers)
            assert stale.json() == {
                "items": [{"id": str(space_id), "name": "研发共享"}]
            }
            for changes, expected in (
                ({"successor_user_id": str(governor)}, 403),
                ({"successor_user_id": str(outsider)}, 404),
                ({"reason": "  "}, 400),
                ({"confirmed": False}, 400),
            ):
                denied = await client.post(
                    recover,
                    json={**recovery, **changes},
                    headers=governance_headers,
                )
                assert denied.status_code == expected
            assert (
                await client.get(orphaned, headers=governance_headers)
            ).json() == stale.json()

            successors = [viewer, other_member]
            results = await asyncio.gather(
                *[
                    client.post(
                        recover,
                        json={**recovery, "successor_user_id": str(successor)},
                        headers=governance_headers,
                    )
                    for successor in successors
                ]
            )
            assert sorted(response.status_code for response in results) == [
                204,
                409,
            ]
            successor = next(
                actor
                for actor, response in zip(successors, results, strict=True)
                if response.status_code == 204
            )
            restored = await spaces.get_space(successor, space_id)
            assert (
                restored["owner_user_id"] == successor
                and restored["role"] == "manager"
            )
            assert (await enterprise.document(successor, document_id))[
                "can_publish"
            ]
            with pytest.raises(
                EnterpriseKnowledgeError, match="document_not_found"
            ):
                await enterprise.document(governor, document_id)
            assert (
                await client.get(orphaned, headers=governance_headers)
            ).json() == {"items": []}
            async with sessions.begin() as session:
                event = (
                    (
                        await session.execute(
                            text(
                                f"""
                    SELECT actor_id,target_id,details->>'reason' AS reason
                    FROM {schema}.knowledge_space_audit_events
                    WHERE space_id=:space AND action='space_manager_recovered'
                """
                            ),
                            {"space": space_id},
                        )
                    )
                    .mappings()
                    .one()
                )
            assert (
                event["actor_id"],
                event["target_id"],
                event["reason"],
            ) == (
                governor,
                successor,
                recovery["reason"],
            )
    finally:
        await engine.dispose()
