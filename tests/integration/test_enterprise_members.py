# -*- coding: utf-8 -*-
"""企业成员昵称展示与名单访问权限在运行角色下的回归。"""

import asyncio
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.app.routers import enterprise_knowledge
from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeService
from test_migrations import _alembic_config


@pytest.mark.integration
@pytest.mark.asyncio
async def test_enterprise_members_show_labels_without_expanding_access(
    postgres_test_schema, tmp_path, monkeypatch
):
    await asyncio.to_thread(
        command.upgrade, _alembic_config(postgres_test_schema), "head"
    )
    engine = create_async_engine(postgres_test_schema.async_url(), poolclass=NullPool)
    sessions = async_sessionmaker(engine)
    schema = f'"{postgres_test_schema.name}"'
    manager, member, legacy, disabled, platform_admin = (uuid4() for _ in range(5))

    @asynccontextmanager
    async def runtime_sessions():
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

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
                text(f"GRANT USAGE ON SCHEMA {schema} TO qwenpaw_runtime")
            )
            for user, username, label, platform_role in (
                (manager, "manager", "企业管理员", "member"),
                (member, "member", "张三", "member"),
                (legacy, "legacy-reader", None, "member"),
                (disabled, "disabled-member", "停用成员昵称", "member"),
                (platform_admin, "admin", "平台管理员", "admin"),
            ):
                await session.execute(
                    text(
                        f"INSERT INTO {schema}.users "
                        "(id,username,display_name,password_hash,platform_role,status) "
                        "VALUES(:id,:username,:label,'test',:platform_role,'active')"
                    ),
                    {
                        "id": user,
                        "username": username,
                        "label": label,
                        "platform_role": platform_role,
                    },
                )
                if user != platform_admin:
                    await session.execute(
                        text(
                            f"INSERT INTO {schema}.enterprise_knowledge_memberships "
                            "(user_id,role,enabled) VALUES(:id,:role,:enabled)"
                        ),
                        {
                            "id": user,
                            "role": "manager" if user == manager else "member",
                            "enabled": user != disabled,
                        },
                    )

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get(
                "/api/enterprise-knowledge/members",
                headers={"X-Test-User": str(manager)},
            )
            assert response.status_code == 200
            rows = {row["user_id"]: row for row in response.json()}
            assert {key: row["display_name"] for key, row in rows.items()} == {
                str(manager): "企业管理员",
                str(member): "张三",
                str(legacy): "legacy-reader",
                str(disabled): "停用成员昵称",
            }
            assert rows[str(disabled)]["enabled"] is False
            assert all("password_hash" not in row for row in rows.values())

            # 普通成员、停用成员以及仅有平台管理员角色都不能读取管理名单。
            for actor in (member, disabled, platform_admin):
                response = await client.get(
                    "/api/enterprise-knowledge/members",
                    headers={"X-Test-User": str(actor)},
                )
                assert response.status_code == 403
                assert response.json() == {"detail": "当前账号没有企业知识库操作权限。"}
    finally:
        await engine.dispose()
