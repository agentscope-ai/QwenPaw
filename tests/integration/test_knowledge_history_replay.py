"""真实会话权限约束历史只读、检查点回放与新会话身份。"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.access.actor import ActorContext, ActorType
from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.app.chats import api
from qwenpaw.app.chats.access import conversation_knowledge_is_available
from qwenpaw.app.chats.historical_workspace import OwnerHistoryRepository
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import ConversationPrivateLibraryError
from qwenpaw.app.chats.repo.conversation import ConversationRecord, MessageRecord
from qwenpaw.app.chats.repo.json_repo import JsonChatRepository
from qwenpaw.app.chats.repo.postgres_repo import PostgresConversationRepository
from qwenpaw.app.routers import checkpoints
from qwenpaw.checkpoints.models import RestoreResult
from qwenpaw.checkpoints.policy import session_file_path
from qwenpaw.identity.models import PlatformRole
from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeService
from tests.integration.test_skill_governance_repository import skill_database  # noqa: F401


@pytest.mark.asyncio
async def test_knowledge_permissions_survive_history_and_checkpoint_replay(
    skill_database, tmp_path, monkeypatch
):
    schema = skill_database.name
    engine = create_async_engine(skill_database.async_url(), poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    owner, viewer = uuid4(), uuid4()
    agent_key = "history-replay"
    agent_id = agent_database_id(agent_key)

    @asynccontextmanager
    async def sessions():
        async with factory.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    repository = PostgresConversationRepository(schema=schema, session_factory=sessions)
    bound = repository.with_user(owner)

    async def register(spec):
        await bound.create_conversation(ConversationRecord(
            id=UUID(spec.id), agent_id=agent_id, owner_user_id=UUID(spec.user_id),
            title=spec.name, status="active", created_at=spec.created_at, updated_at=spec.updated_at,
        ))

    manager = ChatManager(
        repo=JsonChatRepository(tmp_path / "chats.json"),
        on_chat_created=register, conversation_repository=repository,
    )
    try:
        async with factory.begin() as session:
            await session.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO qwenpaw_runtime'))
            await session.execute(text(f'GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA "{schema}" TO qwenpaw_runtime'))
            for user, role in ((owner,"admin"),(viewer,"member")):
                await session.execute(text(f'''INSERT INTO "{schema}".users
                    (id,username,password_hash,status,platform_role) VALUES (:id,:name,'x','active',:role)'''),
                    {"id":user,"name":str(user),"role":role})
            await session.execute(text(f'''INSERT INTO "{schema}".agents
                (id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key)
                VALUES (:id,:owner,'Replay Agent','active','public','inherit','fixture')'''),
                {"id":agent_id,"owner":owner})
        source = await manager.create_chat(ChatSpec(
            id=str(uuid4()), session_id="source-session", user_id=str(owner), channel="console", name="Source",
        ))
        enterprise = EnterpriseKnowledgeService(schema=schema, working_dir=tmp_path, session_factory=sessions)
        await enterprise.assign(owner,owner,"manager",bootstrap=True)
        space = await enterprise.spaces.create_space(owner,name="Replay source")
        document = await enterprise.upload(owner,filename="source.md",source=BytesIO(b"protected content"),limit=128,space_id=space["id"])
        document = await enterprise.set_published(owner,document["id"],published=True)
        assert await bound.claim_personal_library_access(
            conversation_id=UUID(source.id),owner_user_id=owner,expected_agent_id=agent_id,
            knowledge_dependencies=({"source":"enterprise","version_id":str(document["version_id"])},),
            keep_private=True,
        )

        async def append(chat_id):
            await bound.save_message(MessageRecord(
                id=uuid4(),conversation_id=UUID(chat_id),sequence=1,role="assistant",
                message_type="message",content={"text":"protected derived response"},
                status="completed",created_by=owner,created_at=datetime.now(UTC),
            ))

        await append(source.id)
        historical = OwnerHistoryRepository(repository,user_id=owner,agent_id=agent_id)
        async with factory.begin() as session:
            await session.execute(text(f'UPDATE "{schema}".agents SET status=\'disabled\' WHERE id=:id'),{"id":agent_id})
        assert len(await historical.list_messages(UUID(source.id))) == 1
        await enterprise.set_published(owner,document["id"],published=False)
        assert not await conversation_knowledge_is_available(
            repository=historical,user_id=owner,conversation_ids=(source.id,),
        )
        with pytest.raises(RuntimeError,match="source_knowledge_access_revoked"):
            await historical.list_messages(UUID(source.id))

        # 恢复当前有效授权后，复制也必须先把私有标记与实际版本依赖登记到新会话。
        await enterprise.set_published(owner,document["id"],published=True)
        async with factory.begin() as session:
            await session.execute(text(f'UPDATE "{schema}".agents SET status=\'active\' WHERE id=:id'),{"id":agent_id})
        copied_ids = []

        async def copy_session(**kwargs):
            new_id = await manager.get_chat_id_by_session(
                kwargs["new_session_id"],kwargs["new_channel"],user_id=kwargs["new_user_id"],
            )
            new_record = await bound.get_conversation(UUID(new_id))
            assert new_record.private_library_used
            assert await bound.has_knowledge_dependencies(UUID(new_id))
            assert await bound.knowledge_dependencies_are_authorized(UUID(new_id))
            copied_ids.append(new_id)
            path = session_file_path(tmp_path,session_id=kwargs["new_session_id"],user_id=str(owner),channel="console")
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text('{"context":"protected content"}',encoding="utf-8")
            return RestoreResult(target=kwargs["target"],commit=kwargs["target"],restored_paths=(),pre_restore_ref=None,dry_run=False)

        service = SimpleNamespace(
            workspace=SimpleNamespace(chat_manager=manager,agent_id=agent_key),
            conversation_workspace_dir=tmp_path,restore_session_copy=copy_session,
        )
        body = checkpoints.RestoreRequest(commit="a"*40,session_id=source.session_id)
        result = await checkpoints._restore_as_new_chat_unlocked(service,body,user_id=str(owner),dry_run=False)
        restored = result["new_chat_id"]
        assert copied_ids == [restored]
        assert (await bound.get_conversation(UUID(restored))).private_library_used
        with pytest.raises(ConversationPrivateLibraryError):
            await bound.add_viewer(conversation_id=UUID(restored),user_id=viewer,granted_by=owner)
        await append(restored)
        await enterprise.set_published(owner,document["id"],published=False)
        assert not await bound.knowledge_dependencies_are_authorized(UUID(restored))
        with pytest.raises(RuntimeError,match="source_knowledge_access_revoked"):
            await historical.list_messages(UUID(restored))
        before = len(await manager.list_chats())
        with pytest.raises(HTTPException) as denied:
            await checkpoints._restore_as_new_chat_unlocked(service,body,user_id=str(owner),dry_run=False)
        assert denied.value.status_code == 409
        assert copied_ids == [restored] and len(await manager.list_chats()) == before

        # 通过实际新建 API 请求复用源 session，服务端必须签发全新寻址。
        monkeypatch.setattr(api,"is_multi_user_enabled",lambda:True)
        actor = ActorContext(owner,ActorType.USER,PlatformRole.ADMIN,False,"replay-test")
        monkeypatch.setattr(api,"get_actor",lambda _:actor)
        fresh = await api.create_chat(
            ChatSpec(session_id=source.session_id,user_id=str(owner),channel="console"),
            SimpleNamespace(),mgr=manager,
        )
        assert fresh.session_id == fresh.id and fresh.session_id != source.session_id
        assert not (await bound.get_conversation(UUID(fresh.id))).private_library_used
        assert await manager.get_chat_id_by_session(source.session_id,"console",user_id=str(owner)) == source.id
    finally:
        await engine.dispose()
