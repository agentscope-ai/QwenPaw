"""真实非特权数据库角色下验证已删除知识的物理回收和并发保护。"""

import asyncio
import hashlib
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.knowledge_base.legacy_catalog import (
    KnowledgeVersionUnavailable,
    LegacyLibraryCatalog,
)
from qwenpaw.knowledge_base.legacy_storage import _object_path
from qwenpaw.knowledge_base.sharing import KnowledgeSharing
from qwenpaw.personal_library.models import (
    PERSONAL_LIBRARY_SCOPE,
    PersonalLibraryDocument,
)
from qwenpaw.personal_library.repository import (
    PostgresPersonalLibraryRepository,
)
from qwenpaw.persistence.database import set_request_user

from test_migrations import _alembic_config


@pytest_asyncio.fixture
async def purge_environment(postgres_test_schema, tmp_path):
    await asyncio.to_thread(
        command.upgrade, _alembic_config(postgres_test_schema), "head"
    )
    engine = create_async_engine(
        postgres_test_schema.async_url(), poolclass=NullPool
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    owner, other = uuid4(), uuid4()
    schema = f'"{postgres_test_schema.name}"'
    async with sessions.begin() as session:
        await session.execute(
            text(f"GRANT USAGE ON SCHEMA {schema} TO qwenpaw_runtime")
        )
        for user in (owner, other):
            await session.execute(
                text(
                    f"INSERT INTO {schema}.users "
                    "(id,username,password_hash,platform_role,status) "
                    "VALUES (:id,:name,'hash','member','active')"
                ),
                {"id": user, "name": str(user)},
            )

    @asynccontextmanager
    async def runtime_sessions():
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    catalog = LegacyLibraryCatalog(
        schema=postgres_test_schema.name,
        working_dir=tmp_path,
        session_factory=runtime_sessions,
    )
    repository = PostgresPersonalLibraryRepository(
        schema=postgres_test_schema.name,
        working_dir=tmp_path,
        session_factory=runtime_sessions,
    )

    def document(user, name, payload, previous=None):
        target = (
            tmp_path
            / "user_libraries"
            / str(user)
            / str(PERSONAL_LIBRARY_SCOPE)
            / name
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        now = datetime.now(UTC)
        if previous:
            return replace(
                previous,
                sha256=hashlib.sha256(payload).hexdigest(),
                size=len(payload),
                updated_at=now,
            )
        return PersonalLibraryDocument(
            id=uuid4(),
            owner_user_id=user,
            agent_id=PERSONAL_LIBRARY_SCOPE,
            name=name,
            relative_path=name,
            media_type="text/markdown",
            size=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            created_at=now,
            updated_at=now,
            source_kind="uploaded",
        )

    try:
        yield (
            owner,
            other,
            repository,
            catalog,
            document,
            runtime_sessions,
            schema,
        )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_purge_keeps_other_live_historical_versions_and_owner_data(
    purge_environment, tmp_path
):
    owner, other, repository, catalog, make_document, sessions, schema = (
        purge_environment
    )
    old, current, independent = (
        b"old shared bytes",
        b"exclusive current",
        b"other current",
    )
    first = await repository.save_document(
        make_document(owner, "first.md", old)
    )
    first = await repository.save_document(
        make_document(owner, "first.md", current, first)
    )
    second = await repository.save_document(
        make_document(owner, "second.md", old)
    )
    second = await repository.save_document(
        make_document(owner, "second.md", independent, second)
    )
    unrelated = await repository.save_document(
        make_document(other, "other.md", current)
    )
    sharing = KnowledgeSharing(
        repository._schema, working_dir=tmp_path, session_factory=sessions
    )
    await sharing.grant(owner, first.id, other)
    assert len(await sharing.received(other)) == 1
    with pytest.raises(KnowledgeVersionUnavailable, match="not_deleted"):
        await catalog.purge_document_objects(
            owner_user_id=owner, document_id=first.id
        )
    with pytest.raises(KnowledgeVersionUnavailable, match="not_deleted"):
        await catalog.purge_document_objects(
            owner_user_id=other, document_id=first.id
        )

    assert await repository.delete_document(
        owner_user_id=owner,
        agent_id=PERSONAL_LIBRARY_SCOPE,
        document_id=first.id,
    )
    result = await catalog.purge_document_objects(
        owner_user_id=owner, document_id=first.id
    )
    assert (
        result.deleted_objects,
        result.deleted_bytes,
        result.retained_objects,
    ) == (1, len(current), 1)
    assert not await sharing.received(other)
    assert (
        await repository.get_version_snapshot(
            owner_user_id=other,
            document_id=unrelated.id,
        )
    ).path.read_bytes() == current
    assert _object_path(
        tmp_path,
        owner,
        hashlib.sha256(old).hexdigest(),
        len(old),
        create=False,
    ).exists()
    assert not _object_path(
        tmp_path, owner, first.sha256, first.size, create=False
    ).exists()
    async with sessions() as session:
        await set_request_user(session, owner)
        assert (
            await session.execute(
                text(
                    f"SELECT count(*) FROM {schema}.knowledge_versions "
                    "WHERE document_id=:id"
                ),
                {"id": first.id},
            )
        ).scalar_one() == 2
        assert (
            await session.execute(
                text(
                    "SELECT status FROM "
                    f"{schema}.knowledge_legacy_library_mappings "
                    "WHERE legacy_id=:id"
                ),
                {"id": first.id},
            )
        ).scalar_one() == "deleted"

    assert await repository.delete_document(
        owner_user_id=owner,
        agent_id=PERSONAL_LIBRARY_SCOPE,
        document_id=second.id,
    )
    second_result = await catalog.purge_document_objects(
        owner_user_id=owner, document_id=second.id
    )
    assert (second_result.deleted_objects, second_result.deleted_bytes) == (
        2,
        len(old) + len(independent),
    )
    repeated = await catalog.purge_document_objects(
        owner_user_id=owner, document_id=first.id
    )
    assert (repeated.deleted_objects, repeated.missing_objects) == (0, 2)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_retiring_unmapped_legacy_file_records_fingerprint_without_copy(
    purge_environment, tmp_path
):
    owner, _, repository, catalog, make_document, sessions, schema = (
        purge_environment
    )
    document = make_document(owner, "legacy.md", b"legacy source")
    async with sessions() as session:
        await set_request_user(session, owner)
        await session.execute(
            text(
                f"INSERT INTO {schema}.user_library_documents "
                "(id,owner_user_id,agent_id,relative_path,name,"
                "media_type,size,sha256) VALUES "
                "(:id,:owner,:agent,:name,:name,'text/markdown',:size,:sha)"
            ),
            {
                "id": document.id,
                "owner": owner,
                "agent": document.agent_id,
                "name": document.name,
                "size": document.size,
                "sha": document.sha256,
            },
        )
    assert await repository.delete_document(
        owner_user_id=owner,
        agent_id=PERSONAL_LIBRARY_SCOPE,
        document_id=document.id,
    )
    async with sessions() as session:
        await set_request_user(session, owner)
        version = (
            await session.execute(
                text(
                    f"SELECT sha256,size FROM {schema}.knowledge_versions "
                    "WHERE document_id=:id"
                ),
                {"id": document.id},
            )
        ).one()
    assert (version.sha256, version.size) == (document.sha256, document.size)
    assert not (tmp_path / "user_libraries" / ".knowledge_objects").exists()
    result = await catalog.purge_document_objects(
        owner_user_id=owner, document_id=document.id
    )
    assert (result.deleted_objects, result.missing_objects) == (0, 1)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_purge_waits_for_inflight_same_owner_publish(
    purge_environment, tmp_path, monkeypatch
):
    owner, _, repository, catalog, make_document, sessions, schema = (
        purge_environment
    )
    payload = b"shared concurrent content"
    deleted = await repository.save_document(
        make_document(owner, "deleted.md", payload)
    )
    assert await repository.delete_document(
        owner_user_id=owner,
        agent_id=PERSONAL_LIBRARY_SCOPE,
        document_id=deleted.id,
    )
    new = make_document(owner, "new.md", payload)
    lock_entered = asyncio.Event()
    original_lock = catalog.lock_owner

    async def observed_lock(session, user_id):
        lock_entered.set()
        await original_lock(session, user_id)

    monkeypatch.setattr(catalog, "lock_owner", observed_lock)
    task = None
    try:
        async with sessions() as session:
            await set_request_user(session, owner)
            await original_lock(session, owner)
            task = asyncio.create_task(
                catalog.purge_document_objects(
                    owner_user_id=owner,
                    document_id=deleted.id,
                )
            )
            await asyncio.wait_for(lock_entered.wait(), timeout=5)
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.05)
            await session.execute(
                text(
                    f"INSERT INTO {schema}.user_library_documents "
                    "(id,owner_user_id,agent_id,relative_path,name,"
                    "media_type,size,sha256) VALUES "
                    "(:id,:owner,:agent,:name,:name,"
                    "'text/markdown',:size,:sha)"
                ),
                {
                    "id": new.id,
                    "owner": owner,
                    "agent": new.agent_id,
                    "name": new.name,
                    "size": new.size,
                    "sha": new.sha256,
                },
            )
            await catalog.register_document(session, new)
        result = await asyncio.wait_for(task, timeout=5)
        assert (result.deleted_objects, result.retained_objects) == (0, 1)
        assert (
            _object_path(
                tmp_path, owner, new.sha256, new.size, create=False
            ).read_bytes()
            == payload
        )
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
