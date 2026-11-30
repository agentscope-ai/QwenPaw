"""在实际权限和对象存储下验证企业知识的不可变聊天引用。"""

import asyncio
from contextlib import asynccontextmanager
from io import BytesIO
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeService
from qwenpaw.knowledge_base.spaces import COMPAT_SPACE_ID
from qwenpaw.personal_library.repository import PostgresPersonalLibraryRepository
from qwenpaw.personal_library.service import PersonalLibraryNotFound, PersonalLibraryService
from test_migrations import _alembic_config


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pinned_enterprise_reference_survives_new_publication_and_obeys_revocation(
    postgres_test_schema, tmp_path,
):
    await asyncio.to_thread(command.upgrade, _alembic_config(postgres_test_schema), "head")
    schema = postgres_test_schema.name
    engine = create_async_engine(postgres_test_schema.async_url(), poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    owner, unrelated_admin = uuid4(), uuid4()

    @asynccontextmanager
    async def runtime():
        async with factory.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    try:
        async with factory.begin() as session:
            await session.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO qwenpaw_runtime'))
            for actor in (owner, unrelated_admin):
                await session.execute(text(
                    f'INSERT INTO "{schema}".users(id,username,password_hash,platform_role,status) '
                    "VALUES(:id,:name,'fixture','admin','active')"
                ), {"id": actor, "name": str(actor)})
        enterprise = EnterpriseKnowledgeService(schema=schema, working_dir=tmp_path, session_factory=runtime)
        await enterprise.assign(owner, owner, "manager", bootstrap=True)
        first = await enterprise.upload(owner, filename="产品说明.md", source=BytesIO("首版不可变正文".encode()), limit=100)
        await enterprise.set_published(owner, first["id"], published=True)
        first_version = first["current_version_id"]
        library = PersonalLibraryService(
            repository=PostgresPersonalLibraryRepository(schema=schema, session_factory=runtime, working_dir=tmp_path),
            working_dir=tmp_path,
        )
        refs = await library.reference_documents(owner_user_id=owner, agent_key="different-agent")
        assert [ref.id for ref in refs] == [first_version]
        second = await enterprise.upload(owner, filename="产品说明.md", source=BytesIO("新版正文".encode()), limit=100, document_id=first["id"])
        await enterprise.set_published(owner, first["id"], published=True)
        second_version = second["pending_version_id"]
        assert [ref.id for ref in await library.reference_documents(owner_user_id=owner, agent_key="another-agent")] == [second_version]
        selected = await library.read_text_for_agent(agent_key="different-agent", owner_user_id=owner, document_id=first_version)
        assert selected.content == "首版不可变正文"
        assert selected.knowledge_dependency == {"source": "enterprise", "version_id": str(first_version)}
        legacy = await library.read_text_for_agent(agent_key="different-agent", owner_user_id=owner, document_id=first["id"])
        assert legacy.content == "新版正文"
        assert legacy.knowledge_dependency["version_id"] == str(second_version)
        assert not await library.reference_documents(owner_user_id=unrelated_admin, agent_key="another-agent")
        with pytest.raises(PersonalLibraryNotFound):
            await library.read_text_for_agent(agent_key="different-agent", owner_user_id=unrelated_admin, document_id=first_version)
        await enterprise.withdraw_version(owner, first["id"], first_version)
        with pytest.raises(PersonalLibraryNotFound):
            await library.read_text_for_agent(agent_key="different-agent", owner_user_id=owner, document_id=first_version)
        assert (await library.read_text_for_agent(agent_key="different-agent", owner_user_id=owner, document_id=second_version)).content == "新版正文"
        await enterprise.spaces.update_space(owner, COMPAT_SPACE_ID, {"allow_reference": False})
        assert (await enterprise.read(owner, first["id"], published_only=False))["content"] == "新版正文"
        with pytest.raises(PersonalLibraryNotFound):
            await library.read_text_for_agent(agent_key="different-agent", owner_user_id=owner, document_id=second_version)
    finally:
        await engine.dispose()
