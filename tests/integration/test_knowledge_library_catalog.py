# -*- coding: utf-8 -*-
"""在隔离 PostgreSQL schema 与持久目录预演个人资料的增量回填。"""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.knowledge_base.legacy_catalog import (
    KnowledgeVersionUnavailable,
    LegacyLibraryCatalog,
)
from qwenpaw.personal_library.models import (
    PERSONAL_LIBRARY_SCOPE,
    PersonalLibraryDocument,
)
from qwenpaw.personal_library.repository import (
    PostgresPersonalLibraryRepository,
)
from qwenpaw.personal_library.service import PersonalLibraryService
from qwenpaw.persistence.database import set_request_user

from test_migrations import _alembic_config


@pytest.mark.asyncio
@pytest.mark.integration
async def test_catalog_scan_backfill_versions_and_ownership(
    postgres_test_schema, tmp_path: Path
):
    config = _alembic_config(postgres_test_schema)
    schema = f'"{postgres_test_schema.name}"'
    await asyncio.to_thread(
        command.upgrade, config, "0024_owner_history_durability"
    )
    engine = create_async_engine(
        postgres_test_schema.async_url(), poolclass=NullPool
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    owner, another_owner = uuid4(), uuid4()
    agent_a, agent_b, other_agent = uuid4(), uuid4(), uuid4()
    original = "相同的资料内容".encode()
    changed = "预演替换后的内容".encode()
    same_sha = hashlib.sha256(original).hexdigest()
    good_a, good_b, missing, mismatch, other = (uuid4() for _ in range(5))
    old_documents = [
        (good_a, owner, agent_a, "旧说明.md"),
        (good_b, owner, agent_b, "同字节另一文档名.md"),
        (missing, owner, agent_a, "没有原件.md"),
        (mismatch, owner, agent_b, "损坏.md"),
        (other, another_owner, other_agent, "另一个用户.md"),
    ]

    async def insert_document(session, record):
        identifier, user_id, agent_id, name = record
        await session.execute(
            text(
                f"INSERT INTO {schema}.user_library_documents "
                "(id, owner_user_id, agent_id, relative_path, name, media_type, size, sha256) "
                "VALUES (:id, :owner, :agent, :name, :name, 'text/markdown', :size, :sha)",
            ),
            {
                "id": identifier,
                "owner": user_id,
                "agent": agent_id,
                "name": name,
                "size": len(original),
                "sha": same_sha,
            },
        )

    async def count(table: str, *, condition: str = "") -> int:
        async with sessions.begin() as session:
            return (
                await session.execute(
                    text(
                        f"SELECT count(*) FROM {schema}.{table} {condition}",
                    )
                )
            ).scalar_one()

    @asynccontextmanager
    async def runtime_sessions():
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    try:
        async with sessions.begin() as session:
            await session.execute(
                text(f"GRANT USAGE ON SCHEMA {schema} TO qwenpaw_runtime")
            )
            for user in (owner, another_owner):
                await session.execute(
                    text(
                        f"INSERT INTO {schema}.users (id, username, password_hash, platform_role, status) "
                        "VALUES (:id, :name, 'hash', 'member', 'active')",
                    ),
                    {"id": user, "name": str(user)},
                )
            for agent, user in (
                (agent_a, owner),
                (agent_b, owner),
                (other_agent, another_owner),
            ):
                await session.execute(
                    text(
                        f"INSERT INTO {schema}.agents "
                        "(id, owner_user_id, name, status, visibility, default_model_mode, draft_workspace_key) "
                        "VALUES (:id, :owner, 'Agent', 'active', 'private', 'inherited', :key)",
                    ),
                    {"id": agent, "owner": user, "key": str(agent)},
                )
            for record in old_documents:
                await insert_document(session, record)

        library = tmp_path / "user_libraries"
        owner_root = library / str(owner)
        first = owner_root / "旧说明.md"  # Agent 隔离前的平铺布局
        second = owner_root / str(agent_b) / "同字节另一文档名.md"
        bad = owner_root / str(agent_b) / "损坏.md"
        other_file = (
            library / str(another_owner) / str(other_agent) / "另一个用户.md"
        )
        for path, content in (
            (first, original),
            (second, original),
            (bad, b"bad"),
            (other_file, original),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

        catalog = LegacyLibraryCatalog(
            schema=postgres_test_schema.name,
            working_dir=tmp_path,
            session_factory=runtime_sessions,
        )
        scan_a = await catalog.process(owner_user_id=owner, limit=2)
        scan_b = await catalog.process(
            owner_user_id=owner, after_id=scan_a.next_after_id, limit=2
        )
        assert {
            r.legacy_id: r.status for r in (*scan_a.results, *scan_b.results)
        } == {
            good_a: "ready",
            good_b: "ready",
            missing: "missing",
            mismatch: "mismatch",
        }
        assert scan_b.next_after_id is None
        assert not (owner_root / str(agent_a)).exists()
        assert not (library / ".knowledge_objects").exists()

        await asyncio.to_thread(command.upgrade, config, "head")
        async with sessions.begin() as session:
            await session.execute(
                text(f"DELETE FROM {schema}.agents WHERE id = :id"),
                {"id": agent_a},
            )
            await insert_document(
                session,
                (uuid4(), owner, PERSONAL_LIBRARY_SCOPE, "新个人资料.md"),
            )
        assert await count("user_library_documents") == 6
        repository = PostgresPersonalLibraryRepository(
            schema=postgres_test_schema.name,
            session_factory=runtime_sessions,
            working_dir=tmp_path,
        )
        service = PersonalLibraryService(
            repository=repository, working_dir=tmp_path
        )
        items, total = await service.list_page(
            owner_user_id=owner, agent_key=None
        )
        assert total == 5
        assert {good_a, good_b, missing, mismatch} < {doc.id for doc in items}
        matched, total = await service.list_page(
            owner_user_id=owner,
            agent_key=None,
            query="旧说明",
        )
        assert total == 1 and matched[0].id == good_a
        document, path, _ = await service.resolve_owned_download(
            owner_user_id=owner,
            document_id=good_a,
        )
        assert document.agent_id == agent_a and path.read_bytes() == original

        first_result = await catalog.process(owner_user_id=owner, apply=True)
        assert sum(r.object_created for r in first_result.results) == 1
        retry = await catalog.process(owner_user_id=owner, apply=True)
        assert not any(r.object_created for r in retry.results)
        await catalog.process(owner_user_id=another_owner, apply=True)
        assert (
            await count("knowledge_objects") == 2
        )  # 字节相同，两个所有者独立存储
        assert await count("knowledge_versions") == 3
        assert await count("knowledge_legacy_library_mappings") == 6
        assert first.read_bytes() == second.read_bytes() == original

        second.write_bytes(changed)
        async with sessions.begin() as session:
            await session.execute(
                text(
                    f"UPDATE {schema}.user_library_documents SET sha256 = :sha, size = :size, "
                    "updated_at = now() WHERE id = :id",
                ),
                {
                    "sha": hashlib.sha256(changed).hexdigest(),
                    "size": len(changed),
                    "id": good_b,
                },
            )
            await session.execute(
                text(
                    f"DELETE FROM {schema}.user_library_documents WHERE id = :id"
                ),
                {"id": good_a},
            )
        reconciled = await catalog.process(owner_user_id=owner, apply=True)
        assert reconciled.deleted == 1
        assert await count("knowledge_versions") == 4
        assert (
            await count(
                "knowledge_legacy_library_mappings",
                condition="WHERE status = 'deleted' AND version_id IS NULL",
            )
            == 1
        )

        # 盘点也应识别墓碑，即使旧入口错误地重新写出了相同 ID 的登记。
        async with sessions.begin() as session:
            await insert_document(session, old_documents[0])
        scan = await catalog.process(owner_user_id=owner)
        assert (
            next(
                result for result in scan.results if result.legacy_id == good_a
            ).status
            == "deleted"
        )
        assert (
            await repository.get_owned_document(
                owner_user_id=owner, document_id=good_a
            )
            is None
        )

        timestamp = datetime.now(UTC)
        live = PersonalLibraryDocument(
            id=uuid4(),
            owner_user_id=owner,
            agent_id=PERSONAL_LIBRARY_SCOPE,
            relative_path="在线资料.md",
            name="在线资料.md",
            media_type="text/markdown",
            size=len(original),
            sha256=same_sha,
            created_at=timestamp,
            updated_at=timestamp,
            source_kind="uploaded",
        )
        writable = (
            owner_root / str(PERSONAL_LIBRARY_SCOPE) / live.relative_path
        )
        writable.parent.mkdir(exist_ok=True)
        writable.write_bytes(original)
        await repository.save_document(live)
        first_version = await repository.get_version_snapshot(
            owner_user_id=owner, document_id=live.id
        )
        assert (
            first_version is not None
            and first_version.path.read_bytes() == original
        )
        assert (await repository.index_jobs.statuses(owner))[
            live.id
        ] == "pending"

        writable.write_bytes(changed)
        # 流式写原件与数据库提交之间的读者，只能看到上一次成功提交的快照。
        unchanged = await repository.get_version_snapshot(
            owner_user_id=owner, document_id=live.id
        )
        assert (
            unchanged is not None and unchanged.path.read_bytes() == original
        )
        changed_document = replace(
            live, size=len(changed), sha256=hashlib.sha256(changed).hexdigest()
        )
        await repository.save_document(changed_document)
        latest = await repository.get_version_snapshot(
            owner_user_id=owner, document_id=live.id
        )
        preserved = await repository.get_version_snapshot(
            owner_user_id=owner,
            document_id=live.id,
            version_id=first_version.id,
        )
        assert (
            latest is not None
            and latest.id != first_version.id
            and latest.path.read_bytes() == changed
        )
        assert (
            preserved is not None and preserved.path.read_bytes() == original
        )
        writable.unlink()
        rerun = await catalog.process(owner_user_id=owner, apply=True)
        assert (
            next(
                result
                for result in rerun.results
                if result.legacy_id == live.id
            ).status
            == "mapped"
        )
        latest = await repository.get_version_snapshot(
            owner_user_id=owner, document_id=live.id
        )
        assert latest is not None and latest.path.read_bytes() == changed
        writable.write_bytes(changed)

        with pytest.raises(KnowledgeVersionUnavailable):
            await repository.get_version_snapshot(
                owner_user_id=another_owner,
                document_id=live.id,
                version_id=first_version.id,
            )
        assert await repository.delete_document(
            owner_user_id=owner,
            agent_id=PERSONAL_LIBRARY_SCOPE,
            document_id=live.id,
        )
        assert live.id not in await repository.index_jobs.statuses(owner)
        with pytest.raises(KnowledgeVersionUnavailable):
            await repository.get_version_snapshot(
                owner_user_id=owner,
                document_id=live.id,
                version_id=first_version.id,
            )
        with pytest.raises(KnowledgeVersionUnavailable):
            await repository.save_document(changed_document)
        assert (
            await repository.get_owned_document(
                owner_user_id=owner, document_id=live.id
            )
            is None
        )

        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            await set_request_user(session, another_owner)
            for table in (
                "knowledge_objects",
                "knowledge_documents",
                "knowledge_versions",
                "knowledge_legacy_library_mappings",
            ):
                rows = (
                    (
                        await session.execute(
                            text(f"SELECT owner_user_id FROM {schema}.{table}")
                        )
                    )
                    .scalars()
                    .all()
                )
                assert rows == [another_owner]

        with pytest.raises(
            RuntimeError, match="knowledge_catalog_data_prevents_downgrade"
        ):
            await asyncio.to_thread(
                command.downgrade, config, "0024_owner_history_durability"
            )
    finally:
        await engine.dispose()
