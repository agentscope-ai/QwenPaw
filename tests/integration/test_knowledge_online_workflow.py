"""真实 PostgreSQL 验证知识写入、恢复索引、版本授权与撤回。"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.knowledge_base.index_jobs import KnowledgeIndexJobs, KnowledgeIndexWorker
from qwenpaw.knowledge_base.legacy_catalog import KnowledgeVersionUnavailable
from qwenpaw.knowledge_base.sharing import KnowledgeSharing
from qwenpaw.personal_library.repository import PostgresPersonalLibraryRepository
from qwenpaw.personal_library.service import PersonalLibraryNotFound, PersonalLibraryService
from qwenpaw.persistence.database import set_request_user
from test_migrations import _alembic_config


@pytest.mark.asyncio
@pytest.mark.integration
async def test_upload_queue_snapshot_share_and_revoke(postgres_test_schema, tmp_path: Path, monkeypatch):
    await asyncio.to_thread(command.upgrade, _alembic_config(postgres_test_schema), "head")
    schema = postgres_test_schema.name
    engine = create_async_engine(postgres_test_schema.async_url(), poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    owner, recipient, stranger = uuid4(), uuid4(), uuid4()

    @asynccontextmanager
    async def runtime():
        async with sessions.begin() as db:
            await db.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield db

    try:
        async with sessions.begin() as db:
            await db.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO qwenpaw_runtime'))
            for user in (owner, recipient, stranger):
                await db.execute(text(
                    f'INSERT INTO "{schema}".users (id,username,password_hash,platform_role,status) '
                    "VALUES (:id,:name,'unused','member','active')"
                ), {"id": user, "name": str(user)})
        repository = PostgresPersonalLibraryRepository(schema=schema, session_factory=runtime, working_dir=tmp_path)
        service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
        body = "普通内容\n" * 15_000 + "完整文档末尾标记"
        document = await service.create_text(
            owner_user_id=owner, agent_key=None, relative_path="知识.md", content=body,
        )
        jobs = KnowledgeIndexJobs(schema, runtime)
        assert await jobs.statuses(owner) == {document.id: "pending"}
        assert not await service.search_text(owner_user_id=owner, agent_key=None, query="完整文档末尾标记")
        snapshot = await repository.get_version_snapshot(owner_user_id=owner, document_id=document.id)
        assert document.version_id == snapshot.id
        listed, total = await repository.list_documents_page(
            owner_user_id=owner, agent_id=None, query="", offset=0, limit=20,
        )
        assert total == 1 and listed[0].version_id == snapshot.id
        assert snapshot.path.read_text(encoding="utf-8") == body
        reference, = await service.reference_documents(owner_user_id=owner, agent_key="another-agent")
        assert reference.id == snapshot.id
        claim = await jobs.claim()
        assert claim.document_id == document.id
        # 模拟工作进程退出后由另一个 Worker 接手。
        async with sessions.begin() as db:
            await db.execute(text(
                f'UPDATE "{schema}".knowledge_index_jobs SET lease_until=now()-interval \'1 second\' WHERE document_id=:id'
            ), {"id": document.id})
        recovered = await jobs.claim()
        assert recovered.token != claim.token
        assert not await jobs.finish(claim, success=True)
        await KnowledgeIndexWorker(jobs, service)._run(recovered)
        assert await jobs.statuses(owner) == {document.id: "finished"}
        assert (await service.search_text(owner_user_id=owner, agent_key=None, query="完整文档末尾标记"))[0].document.id == document.id

        sharing = KnowledgeSharing(schema, working_dir=tmp_path, session_factory=runtime)
        shared = await sharing.grant(owner, document.id, recipient)
        assert shared["version_id"] == snapshot.id
        received = await sharing.received(recipient)
        assert received[0]["shared_by"] == str(owner)
        assert received[0]["relative_path"] == document.name
        assert received[0]["source_kind"] == document.source_kind
        assert received[0]["index_status"] == "on_demand"
        assert (await sharing.recipients(owner, document.id))[0]["username"] == str(recipient)
        assert "完整文档末尾标记" in (await sharing.read(recipient, snapshot.id, offset=len(body[:-100].encode())))["content"]
        with pytest.raises(KnowledgeVersionUnavailable):
            await sharing.version(recipient, snapshot.id, download=True)
        with pytest.raises(KnowledgeVersionUnavailable):
            await sharing.version(stranger, snapshot.id)
        changed = await service.create_text(
            owner_user_id=owner, agent_key=None, relative_path="知识.md", content="新的未分享正文", overwrite=True,
        )
        current = await repository.get_version_snapshot(owner_user_id=owner, document_id=document.id)
        assert current.id != snapshot.id
        assert (await service.metadata(owner, reference.id)).version_id == snapshot.id
        fixed = await service.read_owned_text(owner_user_id=owner, document_id=reference.id)
        assert fixed.content.startswith("普通内容")
        assert (await service.resolve_owned_download(owner_user_id=owner, document_id=reference.id))[1] == snapshot.path
        import httpx
        from fastapi import FastAPI, Request
        from qwenpaw.access.actor import ActorContext, ActorType
        from qwenpaw.identity.models import PlatformRole
        from qwenpaw.app.routers import personal_library as routes

        app = FastAPI()
        @app.middleware("http")
        async def trusted_fixture_actor(request: Request, call_next):
            request.state.actor = ActorContext(
                user_id=UUID(request.headers.get("X-Test-Actor", str(owner))), actor_type=ActorType.USER,
                platform_role=PlatformRole.MEMBER, admin_mode=False, request_id="version-route",
            )
            return await call_next(request)
        monkeypatch.setattr(routes, "_get_service", lambda: service)
        app.include_router(routes.router, prefix="/api")
        base = f"/api/console/personal-library/documents/{document.id}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            history = await client.get(f"{base}/versions")
            assert history.status_code == 200
            assert {row["id"] for row in history.json()} == {str(snapshot.id), str(current.id)}
            assert [row["id"] for row in history.json() if row["current"]] == [str(current.id)]
            assert all("relative_path" not in row for row in history.json())
            assert (await client.get(f"{base}/versions", headers={"X-Test-Actor": str(recipient)})).status_code == 404
            original = await client.get(f"{base}/text", params={"version_id": str(snapshot.id)})
            assert original.status_code == 200 and original.json()["content"].startswith("普通内容")
            missing_version = await client.get(f"{base}/text", params={"version_id": str(uuid4())})
            assert missing_version.status_code == 404
            part = await client.get(f"{base}/download", params={"version_id": str(snapshot.id)}, headers={"Range": "bytes=0-7"})
            assert part.status_code == 206 and part.content == snapshot.path.read_bytes()[:8]
        assert (await sharing.version(recipient, snapshot.id))[1].read_text(encoding="utf-8") == body
        async with runtime() as db:
            await set_request_user(db, recipient)
            versions = (await db.execute(text(f'SELECT id FROM "{schema}".knowledge_versions'))).scalars().all()
            assert versions == [snapshot.id]
        await sharing.revoke(owner, document.id, recipient)
        assert not await sharing.received(recipient)
        with pytest.raises(KnowledgeVersionUnavailable):
            await sharing.read(recipient, snapshot.id)
        await service.delete(owner_user_id=owner, agent_key=None, document_id=changed.id)
        with pytest.raises(PersonalLibraryNotFound):
            await service.resolve_owned_download(owner_user_id=owner, document_id=changed.id)
    finally:
        await engine.dispose()
