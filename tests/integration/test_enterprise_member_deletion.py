"""隔离数据库验证成员删除、历史保留、重新加入和旧版本兼容。"""

import asyncio
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from alembic import command
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.app.routers import enterprise_knowledge
from qwenpaw.knowledge_base import enterprise
from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeService
from qwenpaw.persistence.database import set_request_user
from test_migrations import _alembic_config


@pytest_asyncio.fixture
async def member_runtime(postgres_test_schema, tmp_path, monkeypatch):
    config = _alembic_config(postgres_test_schema)
    await asyncio.to_thread(command.upgrade, config, "0033_knowledge_groups_crud")
    engine = create_async_engine(postgres_test_schema.async_url(), poolclass=NullPool)
    sessions = async_sessionmaker(engine)
    db = f'"{postgres_test_schema.name}"'
    manager, target, member, platform_admin = (uuid4() for _ in range(4))
    revoked = []
    monkeypatch.setattr(
        enterprise, "revoke_streams", lambda **kwargs: revoked.append(kwargs["user_id"])
    )

    @asynccontextmanager
    async def runtime_sessions():
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    async def scalar(sql, **params):
        async with sessions.begin() as session:
            return (await session.execute(text(sql), params)).scalar_one()

    service = EnterpriseKnowledgeService(
        schema=postgres_test_schema.name,
        working_dir=tmp_path,
        session_factory=runtime_sessions,
    )
    app = FastAPI()
    app.include_router(enterprise_knowledge.router, prefix="/api")
    monkeypatch.setattr(enterprise_knowledge, "_service", lambda: service)
    monkeypatch.setattr(
        enterprise_knowledge,
        "_actor_id",
        lambda request: UUID(request.headers["X-Test-User"]),
    )
    try:
        async with sessions.begin() as session:
            await session.execute(
                text(f"GRANT USAGE ON SCHEMA {db} TO qwenpaw_runtime")
            )
            for user, role, label in (
                (manager, "member", "企业管理员"),
                (target, "member", "待删除成员"),
                (member, "member", "接任成员"),
                (platform_admin, "admin", "仅平台管理员"),
            ):
                await session.execute(
                    text(
                        f"INSERT INTO {db}.users(id,username,display_name,password_hash,platform_role,status) "
                        "VALUES(:id,:name,:label,'test',:role,'active')"
                    ),
                    {"id": user, "name": str(user), "label": label, "role": role},
                )
                if user != platform_admin:
                    await session.execute(
                        text(
                            f"INSERT INTO {db}.enterprise_knowledge_memberships(user_id,role) VALUES(:id,:role)"
                        ),
                        {
                            "id": user,
                            "role": "manager" if user == manager else "member",
                        },
                    )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            yield SimpleNamespace(
                config=config,
                engine=engine,
                sessions=sessions,
                runtime_sessions=runtime_sessions,
                service=service,
                db=db,
                manager=manager,
                target=target,
                member=member,
                platform_admin=platform_admin,
                client=client,
                scalar=scalar,
                revoked=revoked,
            )
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_delete_compatibility_cleanup_history_and_rejoin(member_runtime):
    r = member_runtime
    headers = {"X-Test-User": str(r.manager)}
    endpoint = f"/api/enterprise-knowledge/members/{r.target}/record"
    assert (await r.service.membership(r.manager))["can_delete_members"] is False
    response = await r.client.delete(endpoint, headers=headers)
    assert response.status_code == 409
    assert "尚未启用" in response.json()["detail"]
    assert len(await r.service.members(r.manager)) == 3
    await asyncio.to_thread(command.upgrade, r.config, "head")
    assert (await r.service.membership(r.manager))["can_delete_members"] is True
    for actor in (r.member, r.platform_admin):
        assert (await r.service.membership(actor))["can_delete_members"] is False
        response = await r.client.delete(endpoint, headers={"X-Test-User": str(actor)})
        assert response.status_code == 403
        async with r.runtime_sessions() as session:
            await set_request_user(session, actor)
            raw = (
                await session.execute(
                    text(f"SELECT {r.db}.knowledge_delete_enterprise_member(:target)"),
                    {"target": r.target},
                )
            ).scalar_one()
            assert raw["code"] == "forbidden"
    assert (await r.client.delete(endpoint, headers=headers)).status_code == 409

    spaces = r.service.spaces
    space = await spaces.create_space(r.manager, name="企业资料")
    sid = space["id"]
    await spaces.set_member(r.manager, sid, None, "user", r.target, role="contributor")
    folder = await spaces.create_folder(
        r.manager, sid, name="受限目录", restricted=True
    )
    await spaces.set_member(
        r.manager, sid, folder["id"], "user", r.target, role="viewer"
    )
    group = await spaces.create_group(r.manager, "历史授权组")
    await spaces.set_group_member(r.manager, group["id"], r.target, enabled=True)
    await spaces.set_member(r.manager, sid, None, "group", group["id"], role="viewer")
    await spaces.set_creator_permission(r.manager, r.target, True)
    await spaces.set_creator_permission(
        r.manager, group["id"], True, principal_type="group"
    )
    await spaces.set_creation_mode(r.manager, "selected")
    document = await r.service.upload(
        r.target,
        filename="保留文档.md",
        source=BytesIO(b"kept"),
        limit=1000,
        space_id=sid,
    )
    pending, personal, agent, chat = (uuid4() for _ in range(4))
    async with r.sessions.begin() as session:
        await session.execute(
            text(
                f"INSERT INTO {r.db}.knowledge_space_access_requests(id,space_id,requester_user_id) VALUES(:id,:space,:user)"
            ),
            {"id": pending, "space": sid, "user": r.target},
        )
        await session.execute(
            text(
                f"INSERT INTO {r.db}.agents(id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key) "
                "VALUES(:id,:user,'保留智能体','active','private','inherited','member-delete-test')"
            ),
            {"id": agent, "user": r.target},
        )
        await session.execute(
            text(
                f"INSERT INTO {r.db}.user_library_documents(id,owner_user_id,agent_id,relative_path,name,media_type,size,sha256) "
                "VALUES(:id,:user,:agent,'personal.md','个人文档','text/plain',4,:digest)"
            ),
            {"id": personal, "user": r.target, "agent": agent, "digest": "a" * 64},
        )
        await session.execute(
            text(
                f"INSERT INTO {r.db}.conversations(id,agent_id,owner_user_id,title,status) VALUES(:id,:agent,:user,'保留对话','active')"
            ),
            {"id": chat, "agent": agent, "user": r.target},
        )

    await r.service.assign(r.manager, r.target, None)
    assert (await r.client.delete(endpoint, headers=headers)).status_code == 204
    assert r.revoked[-1] == r.target
    assert r.target not in {
        row["user_id"] for row in await r.service.members(r.manager)
    }
    assert await r.scalar(
        f"SELECT deleted_at IS NOT NULL AND NOT enabled FROM {r.db}.enterprise_knowledge_memberships WHERE user_id=:target",
        target=r.target,
    )
    for table in (
        "knowledge_space_members",
        "knowledge_folder_members",
        "knowledge_group_members",
        "knowledge_space_creator_grants",
    ):
        assert (
            await r.scalar(
                f"SELECT count(*) FROM {r.db}.{table} WHERE user_id=:target",
                target=r.target,
            )
            == 0
        )
    assert (
        await r.scalar(
            f"SELECT status FROM {r.db}.knowledge_space_access_requests WHERE id=:id",
            id=pending,
        )
        == "rejected"
    )
    for table, identity in (
        ("users", r.target),
        ("user_library_documents", personal),
        ("agents", agent),
        ("conversations", chat),
        ("enterprise_knowledge_documents", document["id"]),
    ):
        assert (
            await r.scalar(
                f"SELECT count(*) FROM {r.db}.{table} WHERE id=:id", id=identity
            )
            == 1
        )
    assert (await r.service.document(r.manager, document["id"]))[
        "submitted_by_display_name"
    ] == "待删除成员"
    assert (
        await r.scalar(
            f"SELECT count(*) FROM {r.db}.knowledge_space_audit_events WHERE action='enterprise_member_delete' AND target_id=:target",
            target=r.target,
        )
        == 1
    )
    assert (await r.client.delete(endpoint, headers=headers)).status_code == 404
    # 执行权限撤销只关闭删除按钮，不能让已删除成员重新出现在名单里。
    async with r.sessions.begin() as session:
        await session.execute(
            text(
                f"REVOKE EXECUTE ON FUNCTION {r.db}.knowledge_delete_enterprise_member(uuid) FROM qwenpaw_runtime"
            )
        )
    assert (await r.service.membership(r.manager))["can_delete_members"] is False
    assert r.target not in {
        row["user_id"] for row in await r.service.members(r.manager)
    }
    async with r.sessions.begin() as session:
        await session.execute(
            text(
                f"GRANT EXECUTE ON FUNCTION {r.db}.knowledge_delete_enterprise_member(uuid) TO qwenpaw_runtime"
            )
        )
    with pytest.raises(
        RuntimeError, match="deleted_enterprise_members_prevent_downgrade"
    ):
        await asyncio.to_thread(
            command.downgrade, r.config, "0033_knowledge_groups_crud"
        )
    await r.service.assign(r.manager, r.target, "member")
    assert await r.scalar(
        f"SELECT deleted_at IS NULL AND enabled FROM {r.db}.enterprise_knowledge_memberships WHERE user_id=:target",
        target=r.target,
    )
    async with r.runtime_sessions() as session:
        await set_request_user(session, r.target)
        assert (
            await session.execute(
                text(f"SELECT {r.db}.knowledge_space_role(:space,NULL)"), {"space": sid}
            )
        ).scalar_one() is None
        assert not (
            await session.execute(text(f"SELECT {r.db}.knowledge_can_create_space()"))
        ).scalar_one()
    # 没有墓碑时允许回到0033；旧功能仍工作，删除能力关闭。
    await asyncio.to_thread(command.downgrade, r.config, "0033_knowledge_groups_crud")
    assert (await r.service.membership(r.manager))["can_delete_members"] is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_deletion_handover_last_manager_and_surviving_manager(member_runtime):
    r = member_runtime
    await asyncio.to_thread(command.upgrade, r.config, "head")
    headers = {"X-Test-User": str(r.manager)}
    endpoint = f"/api/enterprise-knowledge/members/{r.target}/record"
    response = await r.client.delete(
        f"/api/enterprise-knowledge/members/{r.manager}", headers=headers
    )
    assert response.status_code == 409
    assert "至少一名" in response.json()["detail"]
    assert (
        await r.client.delete(
            f"/api/enterprise-knowledge/members/{r.manager}/record", headers=headers
        )
    ).status_code == 409
    owned = await r.service.spaces.create_space(r.target, name="需要交接的资料库")
    surviving = await r.service.spaces.create_space(r.target, name="保留原所有者署名")
    archived = await r.service.spaces.create_space(r.target, name="已归档资料库")
    async with r.sessions.begin() as session:
        await session.execute(
            text(f"UPDATE {r.db}.knowledge_spaces SET archived_at=now() WHERE id=:id"),
            {"id": archived["id"]},
        )
    await r.service.spaces.set_member(
        r.target, surviving["id"], None, "user", r.member, role="manager"
    )
    await r.service.assign(r.manager, r.target, None)
    response = await r.client.delete(endpoint, headers=headers)
    assert response.status_code == 409
    assert "需要交接的资料库" in response.json()["detail"]
    assert "保留原所有者署名" not in response.json()["detail"]
    assert "已归档资料库" not in response.json()["detail"]
    assert await r.scalar(
        f"SELECT deleted_at IS NULL FROM {r.db}.enterprise_knowledge_memberships WHERE user_id=:user",
        user=r.target,
    )
    await r.service.spaces.recover_manager(
        r.manager, owned["id"], r.member, reason="成员离开后交接", confirmed=True
    )
    assert (await r.client.delete(endpoint, headers=headers)).status_code == 204
    assert (
        await r.scalar(
            f"SELECT owner_user_id FROM {r.db}.knowledge_spaces WHERE id=:id",
            id=surviving["id"],
        )
        == r.target
    )
    async with r.runtime_sessions() as session:
        await set_request_user(session, r.member)
        for space in (owned, surviving):
            assert (
                await session.execute(
                    text(f"SELECT {r.db}.knowledge_space_role(:space,NULL)"),
                    {"space": space["id"]},
                )
            ).scalar_one() == "manager"
    await r.service.assign(r.manager, r.target, "member")
    async with r.runtime_sessions() as session:
        await set_request_user(session, r.target)
        for space in (surviving, archived):
            assert (
                await session.execute(
                    text(f"SELECT {r.db}.knowledge_space_role(:space,NULL)"),
                    {"space": space["id"]},
                )
            ).scalar_one() is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_member_delete_serializes_with_restore_and_rechecks_actor(member_runtime):
    r = member_runtime
    await asyncio.to_thread(command.upgrade, r.config, "head")
    await r.service.assign(r.manager, r.target, None)
    pid_ready = asyncio.Event()
    pending_pid = None

    @asynccontextmanager
    async def traced_sessions():
        nonlocal pending_pid
        async with r.runtime_sessions() as session:
            pending_pid = (
                await session.execute(text("SELECT pg_backend_pid()"))
            ).scalar_one()
            pid_ready.set()
            yield session

    other = EnterpriseKnowledgeService(
        schema=r.db.strip('"'),
        working_dir=r.service.directory,
        session_factory=traced_sessions,
    )

    async def wait_until_blocked():
        await asyncio.wait_for(pid_ready.wait(), 5)

        async def waiting():
            while not await r.scalar(
                "SELECT cardinality(pg_blocking_pids(:pid))>0", pid=pending_pid
            ):
                await asyncio.sleep(0.01)

        await asyncio.wait_for(waiting(), 5)

    # 先恢复、后删除：删除在组织锁释放后重新检查enabled，不能删除已恢复成员。
    async with r.runtime_sessions() as session:
        await set_request_user(session, r.manager)
        await session.execute(text(f"SELECT {r.db}.knowledge_acl_lock()"))
        pending = asyncio.create_task(other.delete_member_record(r.manager, r.target))
        try:
            await wait_until_blocked()
            await session.execute(
                text(
                    f"SELECT {r.db}.qwenpaw_enterprise_knowledge_assign(:target,'member')"
                ),
                {"target": r.target},
            )
        except BaseException:
            pending.cancel()
            raise
    with pytest.raises(enterprise.EnterpriseKnowledgeError, match="member_not_removed"):
        await asyncio.wait_for(pending, 5)

    # 先删除、后重新加入：恢复必须等待授权清理提交，不能复活旧授权。
    space = await r.service.spaces.create_space(r.manager, name="并发授权资料库")
    await r.service.spaces.set_member(
        r.manager, space["id"], None, "user", r.target, role="viewer"
    )
    await r.service.assign(r.manager, r.target, None)
    pid_ready.clear()
    async with r.runtime_sessions() as session:
        await set_request_user(session, r.manager)
        await session.execute(text(f"SELECT {r.db}.knowledge_acl_lock()"))
        result = (
            await session.execute(
                text(f"SELECT {r.db}.knowledge_delete_enterprise_member(:target)"),
                {"target": r.target},
            )
        ).scalar_one()
        assert result["code"] == "ok"
        pending = asyncio.create_task(other.assign(r.manager, r.target, "member"))
        try:
            await wait_until_blocked()
        except BaseException:
            pending.cancel()
            raise
    await asyncio.wait_for(pending, 5)
    assert await r.scalar(
        f"SELECT enabled AND deleted_at IS NULL FROM {r.db}.enterprise_knowledge_memberships WHERE user_id=:target",
        target=r.target,
    )
    assert (
        await r.scalar(
            f"SELECT count(*) FROM {r.db}.knowledge_space_members WHERE user_id=:target",
            target=r.target,
        )
        == 0
    )

    # 排队期间操作者失去管理权：函数拿到锁后必须重新鉴权。
    await r.service.assign(r.manager, r.member, "manager")
    await r.service.assign(r.manager, r.target, None)
    pid_ready.clear()
    async with r.runtime_sessions() as session:
        await set_request_user(session, r.member)
        await session.execute(text(f"SELECT {r.db}.knowledge_acl_lock()"))
        pending = asyncio.create_task(other.delete_member_record(r.manager, r.target))
        try:
            await wait_until_blocked()
            result = (
                await session.execute(
                    text(
                        f"SELECT {r.db}.qwenpaw_enterprise_knowledge_assign(:target,NULL)"
                    ),
                    {"target": r.manager},
                )
            ).scalar_one()
            assert result == "ok"
        except BaseException:
            pending.cancel()
            raise
    with pytest.raises(enterprise.EnterpriseKnowledgeError, match="forbidden"):
        await asyncio.wait_for(pending, 5)
    assert await r.scalar(
        f"SELECT deleted_at IS NULL FROM {r.db}.enterprise_knowledge_memberships WHERE user_id=:target",
        target=r.target,
    )
