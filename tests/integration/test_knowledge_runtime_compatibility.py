"""真实 PostgreSQL 来源权限保护定时会话复用和计划/循环派生状态。"""

import asyncio
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from alembic import command
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.app.chats.repo.postgres_repo import PostgresConversationRepository as ConversationRepository
from qwenpaw.app.crons.executor import CronExecutor
from qwenpaw.app.routers import loops, plan
from qwenpaw.app import session_resources
from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeService
from tests.unit.app.conftest import make_cron_job_spec
from test_migrations import _alembic_config


@pytest.mark.integration
@pytest.mark.asyncio
async def test_runtime_side_channels_obey_live_knowledge_and_owned_chat(
    postgres_test_schema, tmp_path, monkeypatch,
):
    await asyncio.to_thread(command.upgrade, _alembic_config(postgres_test_schema), "head")
    schema = postgres_test_schema.name
    engine = create_async_engine(postgres_test_schema.async_url(), poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    owner, outsider, clean, private, enterprise_chat = (uuid4() for _ in range(5))
    agent = agent_database_id("default")

    @asynccontextmanager
    async def sessions():
        async with factory.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    try:
        async with factory.begin() as session:
            await session.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO qwenpaw_runtime'))
            await session.execute(text(f'GRANT SELECT ON "{schema}".users,"{schema}".agents,"{schema}".agent_members,"{schema}".conversation_members TO qwenpaw_runtime'))
            await session.execute(text(f'GRANT SELECT,UPDATE ON "{schema}".conversations TO qwenpaw_runtime'))
            for actor in (owner, outsider):
                await session.execute(text(f'INSERT INTO "{schema}".users(id,username,password_hash,status,platform_role) VALUES(:id,:name,\'fixture\',\'active\',\'admin\')'), {"id": actor, "name": str(actor)})
            await session.execute(text(f'INSERT INTO "{schema}".agents(id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key) VALUES(:id,:owner,\'default\',\'active\',\'public\',\'inherit\',\'workspaces/default\')'), {"id": agent, "owner": owner})
            for chat_id in (clean, private, enterprise_chat):
                await session.execute(text(f'INSERT INTO "{schema}".conversations(id,agent_id,owner_user_id,title,status,private_library_used) VALUES(:id,:agent,:owner,\'runtime audit\',\'active\',:private)'), {"id": chat_id, "agent": agent, "owner": owner, "private": chat_id == private})

        repository = ConversationRepository(schema=schema, session_factory=sessions)
        service = EnterpriseKnowledgeService(schema=schema, working_dir=tmp_path, session_factory=sessions)
        await service.assign(owner, owner, "manager", bootstrap=True)
        doc = await service.upload(owner, filename="source.md", source=BytesIO(b"restricted-source"), limit=100)
        await service.set_published(owner, doc["id"], published=True)
        assert await repository.with_user(owner).claim_personal_library_access(
            conversation_id=enterprise_chat, owner_user_id=owner, expected_agent_id=agent,
            knowledge_dependencies=({"source": "enterprise", "version_id": str(doc["version_id"])},), keep_private=False,
        )
        chats = {str(chat_id): SimpleNamespace(id=chat_id, user_id=str(owner), session_id=str(chat_id), channel="console") for chat_id in (clean, private, enterprise_chat)}
        current = {"chat": chats[str(clean)]}
        manager = SimpleNamespace(
            get_or_create_chat=AsyncMock(side_effect=lambda **_kwargs: current["chat"]),
            get_chat=AsyncMock(side_effect=lambda chat_id: chats.get(str(chat_id))),
            get_chat_id_by_session=AsyncMock(side_effect=lambda sid, *_args, **_kwargs: sid if sid in chats else None),
            touch_chat=AsyncMock(), conversation_repository=repository,
        )

        class Workspace:
            agent_id = "default"
            chat_manager = manager
            session = SimpleNamespace(get_session_state_dict=AsyncMock(return_value={}))
            consumed = 0

            async def stream_query(self, _request):
                self.consumed += 1
                yield "normal-event"

        workspace = Workspace()
        history = AsyncMock(return_value=[])
        for method in ("create_trace", "append_trace_from_session_delta", "finalize_trace"):
            monkeypatch.setattr(f"qwenpaw.app.crons.executor.{method}", AsyncMock())
        monkeypatch.setattr("qwenpaw.app.crons.executor.read_session_messages", history)
        monkeypatch.setattr("qwenpaw.identity.runtime.is_multi_user_enabled", lambda: True)
        monkeypatch.setattr("qwenpaw.identity.runtime.get_identity_schema", lambda: schema)
        monkeypatch.setattr(
            "qwenpaw.app.chats.repo.postgres_repo.PostgresConversationRepository",
            lambda **kwargs: ConversationRepository(
                schema=schema, session_factory=sessions, request_user_id=kwargs.get("request_user_id"),
            ),
        )
        executor = CronExecutor(workspace=workspace, channel_manager=AsyncMock())
        job = make_cron_job_spec(job_id="source-context", user_id=str(owner), session_id=str(clean))
        await executor.execute(job)
        assert workspace.consumed == 1
        for chat_id in (private, enterprise_chat):
            current["chat"] = chats[str(chat_id)]
            history.reset_mock()
            with pytest.raises(PermissionError, match="知识库引用"):
                await executor.execute(job)
            history.assert_not_awaited()
            assert workspace.consumed == 1

        actor = {"id": owner}
        monkeypatch.setattr(session_resources, "is_multi_user_enabled", lambda: True)
        monkeypatch.setattr(loops, "is_multi_user_enabled", lambda: True)
        monkeypatch.setattr(session_resources, "get_actor", lambda _request: SimpleNamespace(user_id=actor["id"]))
        monkeypatch.setattr(plan, "request_user_id", lambda _request: str(actor["id"]))
        monkeypatch.setattr(plan, "_get_workspace", AsyncMock(return_value=workspace))
        monkeypatch.setattr(loops, "get_agent_for_request", AsyncMock(return_value=workspace))
        cached = {"id": "p", "name": "secret-plan", "description": "derived", "expected_outcome": "derived"}
        monkeypatch.setattr(plan, "get_live_plan", lambda *_args, **_kwargs: (True, cached))
        app = FastAPI()
        app.include_router(plan.router, prefix="/api")
        app.include_router(loops.router, prefix="/api")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
            route = f"/api/plan/current?session_id={enterprise_chat}"
            assert (await client.get(route)).status_code == 200
            await service.withdraw_version(owner, doc["id"], doc["version_id"])
            response = await client.get(route)
            assert response.status_code == 409 and "secret-plan" not in response.text
            response = await client.get("/api/loops/status", params={"chat_id": str(enterprise_chat)})
            assert response.status_code == 409
            workspace.session.get_session_state_dict.assert_not_awaited()
            actor["id"] = outsider
            assert (await client.get("/api/loops/status", params={"chat_id": str(clean), "session_id": str(clean)})).status_code == 404
    finally:
        await engine.dispose()
