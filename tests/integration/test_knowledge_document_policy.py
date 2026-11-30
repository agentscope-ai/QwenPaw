"""在隔离 PostgreSQL 验证文档筛选、分页与历史图片兼容。"""

import asyncio
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.personal_library.repository import PostgresPersonalLibraryRepository
from test_migrations import _alembic_config


@pytest.mark.asyncio
@pytest.mark.integration
async def test_type_filter_counts_before_paging_and_keeps_legacy_image_record(postgres_test_schema, tmp_path):
    await asyncio.to_thread(command.upgrade, _alembic_config(postgres_test_schema), "head")
    engine = create_async_engine(postgres_test_schema.async_url(), poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    owner, other, agent = uuid4(), uuid4(), uuid4()
    schema = f'"{postgres_test_schema.name}"'
    docs = [(owner, "a.PDF", "application/pdf"), (owner, "b.pdf", "application/pdf"),
            (owner, "notes.md", "text/markdown"), (owner, "picture.PNG", "application/octet-stream"),
            (owner, "disguised.pdf", "image/jpeg"), (other, "foreign.pdf", "application/pdf")]
    image_id = None
    try:
        async with sessions.begin() as db:
            for uid in (owner, other):
                await db.execute(text(f"INSERT INTO {schema}.users(id,username,password_hash,platform_role,status) VALUES(:id,:name,'unused','member','active')"), {"id": uid, "name": str(uid)})
            for uid, name, mime in docs:
                identifier = uuid4()
                if name == "picture.PNG":
                    image_id = identifier
                await db.execute(text(f"INSERT INTO {schema}.user_library_documents(id,owner_user_id,agent_id,relative_path,name,media_type,size,sha256) VALUES(:id,:owner,:agent,:name,:name,:mime,1,:sha)"),
                                 {"id": identifier, "owner": uid, "agent": agent, "name": name, "mime": mime, "sha": "0" * 64})
        repository = PostgresPersonalLibraryRepository(schema=postgres_test_schema.name, session_factory=sessions.begin, working_dir=tmp_path)
        page, total = await repository.list_documents_page(owner_user_id=owner, agent_id=None, query="", file_type="pdf", offset=1, limit=1)
        assert total == 2 and [doc.name for doc in page] == ["b.pdf"]
        page, total = await repository.list_documents_page(owner_user_id=owner, agent_id=None, query="", offset=0, limit=20)
        assert total == 3 and all("picture" not in doc.name and "disguised" not in doc.name for doc in page)
        # 展示过滤没有删除旧元数据，也没有扩大其他用户的稳定 ID 读取权限。
        assert (await repository.get_owned_document(owner_user_id=owner, document_id=image_id)).name == "picture.PNG"
        assert await repository.get_owned_document(owner_user_id=other, document_id=image_id) is None
    finally:
        await engine.dispose()
