"""用户组 CRUD 在运行角色下的权限、级联撤销和旧库兼容。"""

import asyncio
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.knowledge_base import spaces
from qwenpaw.knowledge_base.spaces import KnowledgeSpaceError, KnowledgeSpaceService
from qwenpaw.persistence.database import set_request_user
from test_migrations import _alembic_config


@pytest.mark.integration
@pytest.mark.asyncio
async def test_groups_preserve_scoped_acl_and_revoke_access_after_removal(
    postgres_test_schema, monkeypatch
):
    config = _alembic_config(postgres_test_schema)
    await asyncio.to_thread(command.upgrade, config, "0032_knowledge_chat_inspection")
    db = f'"{postgres_test_schema.name}"'
    engine = create_async_engine(postgres_test_schema.async_url(), poolclass=NullPool)
    factory = async_sessionmaker(engine)
    governor, manager, first, second, platform_admin = (uuid4() for _ in range(5))
    doc, version = uuid4(), uuid4()
    revoked = []
    monkeypatch.setattr(
        spaces, "revoke_streams", lambda **kwargs: revoked.append(kwargs["user_id"])
    )

    @asynccontextmanager
    async def runtime_session():
        async with factory.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    @asynccontextmanager
    async def as_actor(actor):
        async with runtime_session() as session:
            await set_request_user(session, actor)
            yield session

    async def scalar(actor_id, sql, **params):
        async with as_actor(actor_id) as session:
            return (await session.execute(text(sql), params)).scalar_one()

    async def can_read(actor):
        return await scalar(
            actor,
            f"SELECT {db}.knowledge_can_access_version(:version,'view')",
            version=version,
        )

    service = KnowledgeSpaceService(
        schema=postgres_test_schema.name, session_factory=runtime_session
    )
    try:
        async with factory.begin() as session:
            await session.execute(
                text(f"GRANT USAGE ON SCHEMA {db} TO qwenpaw_runtime")
            )
            for user, role, label in (
                (governor, "admin", "治理管理员"),
                (manager, "member", "知识库管理员"),
                (first, "member", "第一位成员"),
                (second, "member", "第二位成员"),
                (platform_admin, "admin", "仅平台管理员"),
            ):
                await session.execute(
                    text(
                        f"INSERT INTO {db}.users(id,username,display_name,password_hash,platform_role,status) "
                        "VALUES(:id,:name,:label,'test',:role,'active')"
                    ),
                    {"id": user, "name": str(user), "label": label, "role": role},
                )
                await session.execute(
                    text(
                        f"INSERT INTO {db}.enterprise_knowledge_memberships(user_id,role) VALUES(:id,:role)"
                    ),
                    {"id": user, "role": "manager" if user == governor else "member"},
                )

        group = await service.create_group(governor, "  研发组  ")
        group_id = group["id"]
        assert group["name"] == "研发组"
        assert group["member_count"] == 0
        assert group["created_by_display_name"] == "治理管理员"
        assert not (await service.list_groups(governor))["can_delete"]
        with pytest.raises(KnowledgeSpaceError, match="group_delete_unavailable"):
            await service.delete_group(governor, group_id)
        updated = await service.update_group(governor, group_id, " 技术组 ")
        assert updated["name"] == "技术组"
        assert updated["updated_at"] >= group["updated_at"]
        for invalid in ("   ", "a/b", "名" * 129):
            with pytest.raises(KnowledgeSpaceError, match="invalid_name"):
                await service.update_group(governor, group_id, invalid)
        await service.create_group(governor, "占用名称")
        with pytest.raises(KnowledgeSpaceError, match="duplicate_name"):
            await service.update_group(governor, group_id, "占用名称")

        for actor in (manager, platform_admin):
            listed = await service.list_groups(actor)
            assert not listed["can_manage"] and not listed["can_delete"]
            with pytest.raises(KnowledgeSpaceError, match="forbidden"):
                await service.get_group(actor, group_id)
            with pytest.raises(KnowledgeSpaceError, match="forbidden"):
                await service.update_group(actor, group_id, "越权")
            with pytest.raises(KnowledgeSpaceError, match="forbidden"):
                await service.delete_group(actor, group_id)
        await service.set_group_member(governor, group_id, first, enabled=True)
        await service.set_group_member(governor, group_id, second, enabled=True)
        assert (await service.get_group(governor, group_id))["member_count"] == 2
        space = await service.create_space(manager, name="受限知识库")
        space_id = space["id"]
        await service.set_member(
            manager, space_id, None, "group", group_id, role="viewer"
        )
        with pytest.raises(KnowledgeSpaceError, match="invalid_role"):
            await service.set_member(
                manager, space_id, None, "group", group_id, role="manager"
            )
        # 治理管理员不持有此知识库的管理权限，不能通过改组成员扩大访问。
        with pytest.raises(KnowledgeSpaceError, match="group_self_grant"):
            await service.set_group_member(governor, group_id, governor, enabled=True)
        with pytest.raises(KnowledgeSpaceError, match="forbidden"):
            await service.set_group_member(
                governor, group_id, platform_admin, enabled=True
            )

        async with as_actor(manager) as session:
            await session.execute(
                text(
                    f"INSERT INTO {db}.enterprise_knowledge_objects(sha256,size) VALUES(:digest,1)"
                ),
                {"digest": "a" * 64},
            )
            await session.execute(
                text(
                    f"INSERT INTO {db}.enterprise_knowledge_documents(id,submitter_user_id,current_version_id,space_id) "
                    "VALUES(:doc,:author,:version,:space)"
                ),
                {"doc": doc, "author": manager, "version": version, "space": space_id},
            )
            await session.execute(
                text(
                    f"INSERT INTO {db}.enterprise_knowledge_versions(id,document_id,sha256,size,name,media_type,created_by) "
                    "VALUES(:version,:doc,:digest,1,'report.txt','text/plain',:author)"
                ),
                {"version": version, "doc": doc, "digest": "a" * 64, "author": manager},
            )
            await session.execute(
                text(
                    f"UPDATE {db}.enterprise_knowledge_documents SET status='published' WHERE id=:doc"
                ),
                {"doc": doc},
            )
        assert await can_read(first)
        assert await can_read(second)
        assert not await can_read(governor)
        assert not await can_read(platform_admin)

        await asyncio.to_thread(command.upgrade, config, "0033_knowledge_groups_crud")
        assert (await service.list_groups(governor))["can_delete"]
        # DELETE grant 本身并不授予普通平台管理员删除行的能力。
        async with as_actor(platform_admin) as session:
            denied = await session.execute(
                text(f"DELETE FROM {db}.knowledge_groups WHERE id=:id"),
                {"id": group_id},
            )
            assert denied.rowcount == 0
        await service.set_group_member(governor, group_id, first, enabled=False)
        assert revoked == [first]
        assert not await can_read(first)
        assert await can_read(second)
        assert (await service.get_group(governor, group_id))["member_count"] == 1

        await service.set_creator_permission(
            governor, group_id, True, principal_type="group"
        )
        await service.delete_group(governor, group_id)
        assert revoked == [first, second]
        assert not await can_read(second)
        assert await can_read(manager)
        assert not await can_read(governor)
        for table in (
            "knowledge_group_members",
            "knowledge_space_group_grants",
            "knowledge_space_creator_grants",
        ):
            assert not await scalar(
                governor,
                f"SELECT EXISTS(SELECT 1 FROM {db}.{table} WHERE group_id=:group)",
                group=group_id,
            )
        assert await scalar(
            manager,
            f"SELECT role='manager' FROM {db}.knowledge_space_members WHERE space_id=:space AND user_id=:actor",
            space=space_id,
            actor=manager,
        )
        assert (
            await scalar(
                governor,
                f"SELECT count(*) FROM {db}.knowledge_space_audit_events WHERE action='group_delete' AND target_id=:id",
                id=group_id,
            )
            == 1
        )
        with pytest.raises(KnowledgeSpaceError, match="group_not_found"):
            await service.get_group(governor, group_id)
        await asyncio.to_thread(
            command.downgrade, config, "0032_knowledge_chat_inspection"
        )
        assert not (await service.list_groups(governor))["can_delete"]
    finally:
        await engine.dispose()
