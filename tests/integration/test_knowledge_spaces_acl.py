"""Verify scoped publication, migrations, and grants with the runtime role."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.persistence.database import set_request_user
from test_migrations import _alembic_config


@pytest.mark.integration
@pytest.mark.asyncio
async def test_enterprise_scope_and_retained_publications(
    postgres_test_schema,
):
    config = _alembic_config(postgres_test_schema)
    await asyncio.to_thread(
        command.upgrade, config, "0029_knowledge_dependencies"
    )
    db = f'"{postgres_test_schema.name}"'
    engine = create_async_engine(
        postgres_test_schema.async_url(), poolclass=NullPool
    )
    sessions = async_sessionmaker(engine)
    organization = UUID(int=1)
    compat = UUID(int=2)
    governor, manager, reader, outsider = (uuid4() for _ in range(4))
    old_doc, old_current, old_pending = (uuid4() for _ in range(3))
    restricted, outer, inner, group, doc, version = (uuid4() for _ in range(6))
    digest = "a" * 64

    async def sql(session, query, **values):
        return await session.execute(text(query.replace("{db}", db)), values)

    @asynccontextmanager
    async def as_actor(user_id):
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            await set_request_user(session, user_id)
            yield session

    async def scalar(user_id, query, **values):
        async with as_actor(user_id) as session:
            return (await sql(session, query, **values)).scalar_one()

    async def access(user_id, target, action="reference"):
        return await scalar(
            user_id,
            "SELECT {db}.knowledge_can_access_version(:target,:action)",
            target=target,
            action=action,
        )

    try:
        async with sessions.begin() as session:
            await sql(session, "GRANT USAGE ON SCHEMA {db} TO qwenpaw_runtime")
            for actor, role in (
                (governor, "admin"),
                (manager, "member"),
                (reader, "member"),
                (outsider, "admin"),
            ):
                await sql(
                    session,
                    "INSERT INTO {db}.users(id,username,password_hash,platform_role,status) "
                    "VALUES (:actor,:name,'hash',:role,'active')",
                    actor=actor,
                    name=str(actor),
                    role=role,
                )
            for actor, role in (
                (governor, "manager"),
                (manager, "member"),
                (reader, "member"),
            ):
                await sql(
                    session,
                    "INSERT INTO {db}.enterprise_knowledge_memberships(user_id,role) VALUES(:actor,:role)",
                    actor=actor,
                    role=role,
                )
            await sql(
                session,
                "INSERT INTO {db}.enterprise_knowledge_objects(sha256,size) VALUES(:digest,1)",
                digest=digest,
            )
            await sql(
                session,
                "INSERT INTO {db}.enterprise_knowledge_documents(id,submitter_user_id,current_version_id,pending_version_id,status) "
                "VALUES (:doc,:author,:current,:pending,'published')",
                doc=old_doc,
                author=governor,
                current=old_current,
                pending=old_pending,
            )
            for identifier in (old_current, old_pending):
                await sql(
                    session,
                    "INSERT INTO {db}.enterprise_knowledge_versions(id,document_id,sha256,size,name,media_type) "
                    "VALUES (:id,:doc,:digest,1,'legacy.txt','text/plain')",
                    id=identifier,
                    doc=old_doc,
                    digest=digest,
                )
        await asyncio.to_thread(
            command.upgrade, config, "0030_knowledge_spaces"
        )
        assert (
            await scalar(
                reader,
                "SELECT space_id FROM {db}.enterprise_knowledge_documents WHERE id=:doc",
                doc=old_doc,
            )
            == compat
        )
        assert await access(reader, old_current)
        assert not await access(reader, old_pending)
        assert not await access(outsider, old_current)
        assert (
            await scalar(
                reader,
                "SELECT evidence FROM {db}.knowledge_enterprise_version_publications WHERE version_id=:version",
                version=old_current,
            )
            == "legacy_current"
        )

        async with as_actor(governor) as session:
            await sql(
                session,
                "INSERT INTO {db}.knowledge_groups(id,organization_id,name,created_by) VALUES(:group,:org,'组',:creator)",
                group=group,
                org=organization,
                creator=governor,
            )
        async with as_actor(manager) as session:
            await sql(
                session,
                "INSERT INTO {db}.knowledge_spaces(id,organization_id,name,owner_user_id,allow_access_request) "
                "VALUES (:space,:org,'受限库',:owner,true)",
                space=restricted,
                org=organization,
                owner=manager,
            )
            await sql(
                session,
                "INSERT INTO {db}.knowledge_space_members(space_id,user_id,role) VALUES (:space,:reader,'contributor')",
                space=restricted,
                reader=reader,
            )
            await sql(
                session,
                "INSERT INTO {db}.knowledge_folders(id,space_id,parent_id,name,restricted,allow_download) "
                "VALUES (:outer,:space,NULL,'外层',true,false),(:inner,:space,:outer,'内层',true,true)",
                space=restricted,
                inner=inner,
                outer=outer,
            )
            await sql(
                session,
                "INSERT INTO {db}.knowledge_folder_members(space_id,folder_id,user_id,role) "
                "VALUES (:space,:inner,:reader,'contributor')",
                space=restricted,
                inner=inner,
                reader=reader,
            )
            await sql(
                session,
                "INSERT INTO {db}.knowledge_space_group_grants(space_id,group_id,role) VALUES (:space,:group,'viewer')",
                space=restricted,
                group=group,
            )
            await sql(
                session,
                "INSERT INTO {db}.enterprise_knowledge_documents(id,submitter_user_id,current_version_id,space_id,folder_id) "
                "VALUES (:doc,:author,:version,:space,:folder)",
                doc=doc,
                author=manager,
                version=version,
                space=restricted,
                folder=inner,
            )
            await sql(
                session,
                "INSERT INTO {db}.enterprise_knowledge_versions(id,document_id,sha256,size,name,media_type,created_by) "
                "VALUES (:version,:doc,:digest,1,'scope.txt','text/plain',:author)",
                version=version,
                doc=doc,
                digest=digest,
                author=manager,
            )
            await sql(
                session,
                "UPDATE {db}.enterprise_knowledge_documents SET status='published' WHERE id=:doc",
                doc=doc,
            )

        assert not await access(reader, version)
        assert not await access(governor, version)
        assert await access(manager, version)
        assert not await access(manager, version, "download")
        assert (
            await scalar(
                governor,
                "SELECT name FROM {db}.knowledge_discover_spaces() WHERE id=:space",
                space=restricted,
            )
            == "受限库"
        )
        assert not await scalar(
            governor,
            "SELECT EXISTS(SELECT 1 FROM {db}.knowledge_spaces WHERE id=:space)",
            space=restricted,
        )
        assert not await scalar(
            outsider,
            "SELECT EXISTS(SELECT 1 FROM {db}.knowledge_discover_spaces())",
        )
        assert not await scalar(
            governor,
            "SELECT EXISTS(SELECT 1 FROM {db}.enterprise_knowledge_versions WHERE id=:version)",
            version=version,
        )
        assert not await scalar(
            governor,
            "SELECT EXISTS(SELECT 1 FROM {db}.knowledge_space_members WHERE space_id=:space)",
            space=restricted,
        )
        async with as_actor(governor) as session:
            changed = await sql(
                session,
                "UPDATE {db}.knowledge_space_members SET role='manager' WHERE space_id=:space",
                space=restricted,
            )
            assert changed.rowcount == 0
        request = uuid4()
        async with as_actor(governor) as session:
            await sql(
                session,
                "INSERT INTO {db}.knowledge_space_access_requests(id,space_id,requester_user_id,reason) "
                "VALUES (:id,:space,:actor,'请求查看')",
                id=request,
                space=restricted,
                actor=governor,
            )
            changed = await sql(
                session,
                "UPDATE {db}.knowledge_space_access_requests SET status='approved',decided_at=now(),decided_by=:actor "
                "WHERE id=:id",
                id=request,
                actor=governor,
            )
            assert changed.rowcount == 0
        assert not await access(governor, version)
        assert (
            await scalar(
                manager,
                "SELECT action FROM {db}.knowledge_space_audit_events WHERE target_id=:id",
                id=request,
            )
            == "access_request_submit"
        )
        with pytest.raises(DBAPIError, match="knowledge_last_space_manager"):
            async with as_actor(manager) as session:
                await sql(
                    session,
                    "DELETE FROM {db}.knowledge_space_members WHERE space_id=:space AND user_id=:manager",
                    space=restricted,
                    manager=manager,
                )
        with pytest.raises(
            DBAPIError, match="knowledge_group_membership_forbidden"
        ):
            async with as_actor(governor) as session:
                await sql(
                    session,
                    "INSERT INTO {db}.knowledge_group_members(group_id,user_id) VALUES (:group,:actor)",
                    group=group,
                    actor=governor,
                )
        with pytest.raises(DBAPIError, match="permission denied"):
            async with as_actor(governor) as session:
                await sql(
                    session,
                    "UPDATE {db}.knowledge_group_members SET user_id=:actor WHERE group_id=:group",
                    group=group,
                    actor=governor,
                )
        with pytest.raises(DBAPIError, match="knowledge_folder_cycle"):
            async with as_actor(manager) as session:
                await sql(
                    session,
                    "UPDATE {db}.knowledge_folders SET parent_id=:inner WHERE id=:outer",
                    inner=inner,
                    outer=outer,
                )
        with pytest.raises(DBAPIError, match="permission denied for function"):
            await scalar(
                governor,
                "SELECT {db}.knowledge_actor_can_access_version(:manager,:version,'reference')",
                manager=manager,
                version=version,
            )

        async with as_actor(manager) as session:
            await sql(
                session,
                "INSERT INTO {db}.knowledge_folder_members(space_id,folder_id,user_id,role) "
                "VALUES (:space,:outer,:reader,'viewer')",
                space=restricted,
                outer=outer,
                reader=reader,
            )
        assert await access(reader, version)
        assert not await access(reader, version, "download")
        assert (
            await scalar(
                reader,
                "SELECT {db}.knowledge_space_role(:space,:folder)",
                space=restricted,
                folder=inner,
            )
            == "viewer"
        )
        async with as_actor(reader) as session:
            changed = await sql(
                session,
                "UPDATE {db}.enterprise_knowledge_documents "
                "SET space_id=:compat,folder_id=NULL,status='withdrawn',current_version_id=:other WHERE id=:doc",
                compat=compat,
                other=old_current,
                doc=doc,
            )
            assert changed.rowcount == 0
        assert await access(reader, version)

        async with as_actor(governor) as session:
            await sql(
                session,
                "UPDATE {db}.enterprise_knowledge_documents SET current_version_id=:pending,pending_version_id=NULL "
                "WHERE id=:doc",
                pending=old_pending,
                doc=old_doc,
            )
        assert await access(reader, old_pending)
        assert await access(reader, old_current)
        async with as_actor(governor) as session:
            await sql(
                session,
                "UPDATE {db}.knowledge_enterprise_version_publications SET revoked_at=now(),revoked_by=:actor "
                "WHERE version_id=:version",
                actor=governor,
                version=old_current,
            )
            await sql(
                session,
                "UPDATE {db}.enterprise_knowledge_documents SET status='withdrawn' WHERE id=:doc",
                doc=old_doc,
            )
        assert not await access(reader, old_pending)
        async with as_actor(governor) as session:
            await sql(
                session,
                "UPDATE {db}.enterprise_knowledge_documents SET status='published' WHERE id=:doc",
                doc=old_doc,
            )
        assert await access(reader, old_pending)
        assert not await access(reader, old_current)

        async def recover(actor, recipient):
            return await scalar(
                actor,
                "SELECT {db}.knowledge_recover_space_manager(:space,:recipient,'交接记录')",
                space=restricted,
                recipient=recipient,
            )

        assert await recover(governor, reader) == "space_not_orphaned"
        async with sessions.begin() as session:
            await sql(
                session,
                "UPDATE {db}.users SET status='disabled' WHERE id=:manager",
                manager=manager,
            )
        assert not await access(manager, version)
        assert await scalar(
            governor,
            "SELECT EXISTS(SELECT 1 FROM {db}.knowledge_orphaned_spaces() WHERE id=:space)",
            space=restricted,
        )
        assert not await scalar(
            reader,
            "SELECT EXISTS(SELECT 1 FROM {db}.knowledge_orphaned_spaces())",
        )
        assert await recover(governor, governor) == "forbidden"
        assert await recover(governor, outsider) == "principal_not_found"
        assert await recover(governor, reader) == "ok"
        assert await recover(governor, reader) == "space_not_orphaned"
        assert not await access(governor, version)
        assert (
            await scalar(
                reader,
                "SELECT owner_user_id FROM {db}.knowledge_spaces WHERE id=:space",
                space=restricted,
            )
            == reader
        )
        assert (
            await scalar(
                reader,
                "SELECT actor_id FROM {db}.knowledge_space_audit_events WHERE space_id=:space AND action='space_manager_recovered'",
                space=restricted,
            )
            == governor
        )
        with pytest.raises(
            RuntimeError, match="knowledge_space_changes_prevent_downgrade"
        ):
            await asyncio.to_thread(
                command.downgrade, config, "0029_knowledge_dependencies"
            )
    finally:
        await engine.dispose()
