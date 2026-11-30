"""真实运行角色下验证管理员只读排查及普通用户隔离。"""

from contextlib import asynccontextmanager
from uuid import uuid4
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.pool import NullPool
from tests.integration.test_skill_governance_repository import (
    skill_database,
)  # noqa: F401
from qwenpaw.app.chats.repo.postgres_repo import PostgresConversationRepository


@pytest.mark.asyncio
async def test_admin_inspection_is_agent_scoped_read_only_and_checks_live_role(
    skill_database,
):
    schema = skill_database.name
    engine = create_async_engine(skill_database.async_url(), poolclass=NullPool)
    factory = async_sessionmaker(engine)
    admin, owner, outsider, agent_a, agent_b, chat_a, chat_b = [
        uuid4() for _ in range(7)
    ]
    try:
        async with factory.begin() as session:
            await session.execute(
                text(f'GRANT USAGE ON SCHEMA "{schema}" TO qwenpaw_runtime')
            )
            await session.execute(
                text(
                    f'GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA "{schema}" TO qwenpaw_runtime'
                )
            )
            for user, name, role in [
                (admin, "admin", "admin"),
                (owner, "owner", "member"),
                (outsider, "outsider", "member"),
            ]:
                await session.execute(
                    text(
                        f"""INSERT INTO "{schema}".users
                    (id,username,password_hash,status,platform_role) VALUES (:id,:name,'x','active',:role)"""
                    ),
                    {"id": user, "name": name, "role": role},
                )
            for agent in [agent_a, agent_b]:
                await session.execute(
                    text(
                        f"""INSERT INTO "{schema}".agents
                    (id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key)
                    VALUES (:id,:owner,'Private Agent','active','private','inherit','fixture')"""
                    ),
                    {"id": agent, "owner": owner},
                )
            for chat, agent in [(chat_a, agent_a), (chat_b, agent_b)]:
                await session.execute(
                    text(
                        f"""INSERT INTO "{schema}".conversations
                    (id,agent_id,owner_user_id,title,status) VALUES (:id,:agent,:owner,'Private history','active')"""
                    ),
                    {"id": chat, "agent": agent, "owner": owner},
                )
                await session.execute(
                    text(
                        f"""INSERT INTO "{schema}".messages
                    (id,conversation_id,sequence,role,message_type,content,status)
                    VALUES (:id,:chat,1,'user','message','{{"text":"private"}}','completed')"""
                    ),
                    {"id": uuid4(), "chat": chat},
                )

        @asynccontextmanager
        async def runtime_sessions():
            async with factory.begin() as session:
                await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
                yield session

        repo = PostgresConversationRepository(
            schema=schema, session_factory=runtime_sessions
        )
        admin_repo = repo.with_user(admin)
        assert [
            row["id"] for row in await admin_repo.list_conversations_for_admin(agent_a)
        ] == [chat_a]
        assert await admin_repo.get_conversation_for_admin(agent_a, chat_b) is None
        assert (
            await admin_repo.get_conversation_for_admin(agent_a, chat_a)
        ).id == chat_a
        assert len(await admin_repo.list_messages(chat_a)) == 1
        assert (
            await repo.with_user(outsider).list_conversations_for_admin(agent_a) == []
        )
        assert await repo.with_user(owner).list_conversations_for_admin(agent_a) == []
        assert await repo.with_user(outsider).list_messages(chat_a) == []
        assert len(await repo.with_user(owner).list_messages(chat_a)) == 1
        # 管理员获得 SELECT 权限，不获得其他用户消息的写权限。
        async with admin_repo._session() as session:
            result = await session.execute(
                text(
                    f"""UPDATE "{schema}".messages SET content='{{}}'
                WHERE conversation_id=:chat RETURNING id"""
                ),
                {"chat": chat_a},
            )
            assert result.all() == []
        async with factory.begin() as session:
            await session.execute(
                text(f"UPDATE \"{schema}\".users SET status='disabled' WHERE id=:id"),
                {"id": admin},
            )
        assert await admin_repo.list_conversations_for_admin(agent_a) == []
        assert await admin_repo.list_messages(chat_a) == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("use_runtime_role", [False, True])
async def test_admin_inspection_respects_private_and_enterprise_knowledge(
    skill_database, tmp_path, monkeypatch, use_runtime_role
):
    from io import BytesIO
    from types import SimpleNamespace
    from fastapi import HTTPException
    from qwenpaw.access.actor import ActorContext, ActorType
    from qwenpaw.identity.models import PlatformRole
    from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeService
    from qwenpaw.app.routers import agent_members
    from unittest.mock import AsyncMock
    from qwenpaw.access.agent_repository import agent_database_id

    schema = skill_database.name
    engine = create_async_engine(skill_database.async_url(), poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    inspector, owner, viewer, ordinary, private, enterprise_chat = [uuid4() for _ in range(6)]
    agent_key = "compatibility-inspection"
    agent = agent_database_id(agent_key)
    message_ids = {}

    @asynccontextmanager
    async def sessions():
        async with factory.begin() as session:
            if use_runtime_role:
                await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    try:
        async with factory.begin() as session:
            await session.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO qwenpaw_runtime'))
            await session.execute(text(f'GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA "{schema}" TO qwenpaw_runtime'))
            for user, name, role in ((inspector, "inspector", "admin"), (owner, "owner", "admin"), (viewer,"viewer","member")):
                await session.execute(text(f'''INSERT INTO "{schema}".users
                    (id,username,password_hash,status,platform_role)
                    VALUES (:id,:name,'x','active',:role)'''), {"id":user,"name":name,"role":role})
            await session.execute(text(f'''INSERT INTO "{schema}".agents
                (id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key)
                VALUES (:id,:owner,'Private Agent','active','private','inherit','fixture')'''),
                {"id":agent,"owner":owner})
            await session.execute(text(f'''INSERT INTO "{schema}".agent_members
                (agent_id,user_id,role,granted_by) VALUES (:agent,:viewer,'user',:owner)'''),
                {"agent":agent,"viewer":viewer,"owner":owner})
            for chat in (ordinary, private, enterprise_chat):
                await session.execute(text(f'''INSERT INTO "{schema}".conversations
                    (id,agent_id,owner_user_id,title,status,private_library_used)
                    VALUES (:id,:agent,:owner,'Diagnostic record','active',:private)'''),
                    {"id":chat,"agent":agent,"owner":owner,"private":chat==private})
                message_ids[chat] = uuid4()
                await session.execute(text(f'''INSERT INTO "{schema}".messages
                    (id,conversation_id,sequence,role,message_type,content,status)
                    VALUES (:id,:chat,1,'user','message','{{"text":"private history"}}','completed')'''),
                    {"id":message_ids[chat],"chat":chat})

        enterprise = EnterpriseKnowledgeService(
            schema=schema, working_dir=tmp_path, session_factory=sessions
        )
        await enterprise.assign(owner, owner, "manager", bootstrap=True)
        space = await enterprise.spaces.create_space(owner, name="Restricted library")
        doc = await enterprise.upload(owner, filename="policy.md", source=BytesIO(b"restricted source"),
                                      limit=128, space_id=space["id"])
        doc = await enterprise.set_published(owner, doc["id"], published=True)
        repo = PostgresConversationRepository(schema=schema, session_factory=sessions)
        owner_repo, admin_repo = repo.with_user(owner), repo.with_user(inspector)
        assert await owner_repo.claim_personal_library_access(
            conversation_id=enterprise_chat, owner_user_id=owner, expected_agent_id=agent,
            knowledge_dependencies=({"source":"enterprise","version_id":str(doc["version_id"])},),
            keep_private=False,
        )
        assert await admin_repo.get_conversation_for_admin(agent, ordinary) is not None
        assert await owner_repo.get_conversation_for_admin(agent, private) is not None
        assert [r["id"] for r in await admin_repo.list_conversations_for_admin(agent)] == [ordinary]

        actor = ActorContext(inspector, ActorType.USER, PlatformRole.ADMIN, False, "test")
        monkeypatch.setattr(agent_members,"get_admin_conversation_repository",lambda _:admin_repo)
        governance = SimpleNamespace(require_admin_agent=AsyncMock())
        for chat in (private, enterprise_chat):
            assert await admin_repo.get_conversation_for_admin(agent, chat) is None
            with pytest.raises(HTTPException) as denied:
                await agent_members.get_admin_conversation(
                    agent_key, chat, actor, governance, view="raw"
                )
            assert denied.value.status_code == 404
            if use_runtime_role:
                assert await admin_repo.list_messages(chat) == []
                assert await admin_repo.get_message(chat, message_ids[chat]) is None
                assert (await admin_repo.list_raw_message_page(chat))[0] == []
                assert (await admin_repo.list_history_page(chat,page_size=5))[0] == []
        assert len(await owner_repo.list_messages(private)) == 1

        await enterprise.assign(owner,inspector,"member")
        await enterprise.spaces.set_member(owner,space["id"],None,"user",inspector,role="viewer")
        assert await admin_repo.get_conversation_for_admin(agent,enterprise_chat) is not None
        assert len(await admin_repo.list_messages(enterprise_chat)) == 1
        granted = await agent_members.get_admin_conversation(
            agent_key, enterprise_chat, actor, governance, view="raw"
        )
        assert len(granted["messages"]) == 1
        await enterprise.assign(owner,viewer,"member")
        await enterprise.spaces.set_member(owner,space["id"],None,"user",viewer,role="viewer")
        await owner_repo.add_viewer(conversation_id=enterprise_chat,user_id=viewer,granted_by=owner)
        viewer_repo = repo.with_user(viewer)
        assert await viewer_repo.get_conversation_for_user(conversation_id=enterprise_chat,user_id=viewer) is not None
        await enterprise.set_published(owner,doc["id"],published=False)
        assert await admin_repo.get_conversation_for_admin(agent,enterprise_chat) is None
        assert await viewer_repo.get_conversation_for_user(conversation_id=enterprise_chat,user_id=viewer) is None
        assert await viewer_repo.list_conversations_for_user(user_id=viewer) == []
        assert await owner_repo.get_conversation_for_user(conversation_id=enterprise_chat,user_id=owner) is not None
        assert await admin_repo.get_conversation_for_admin(agent,ordinary) is not None
        assert await owner_repo.get_conversation_for_admin(agent,private) is not None
        if use_runtime_role:
            assert await admin_repo.list_messages(enterprise_chat) == []
    finally:
        await engine.dispose()
