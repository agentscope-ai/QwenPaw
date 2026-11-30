"""在隔离 PostgreSQL 验证旧目录归类和个人目录授权。"""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.app.routers import personal_knowledge_folders, personal_library
from qwenpaw.knowledge_base.legacy_catalog import LegacyLibraryCatalog
from qwenpaw.personal_library.repository import (
    PostgresPersonalLibraryRepository,
)
from qwenpaw.personal_library.service import PersonalLibraryService
from qwenpaw.personal_library.tree import (
    PersonalKnowledgeTree,
    PersonalKnowledgeTreeError,
)
from qwenpaw.persistence.database import set_request_user
from test_migrations import _alembic_config


@pytest.mark.asyncio
@pytest.mark.integration
async def test_personal_folder_migration_preserves_owned_objects(
    postgres_test_schema,
    tmp_path,
    monkeypatch,
):
    config = _alembic_config(postgres_test_schema)
    await asyncio.to_thread(command.upgrade, config, "0030_knowledge_spaces")
    schema = postgres_test_schema.name
    q = f'"{schema}"'
    engine = create_async_engine(
        postgres_test_schema.async_url(), poolclass=NullPool
    )
    sessions = async_sessionmaker(engine)
    owner, other, agent = uuid4(), uuid4(), uuid4()
    timestamp_fields = (
        "relative_path",
        "name",
        "created_at",
        "updated_at",
        "sha256",
        "size",
        "agent_id",
        "owner_user_id",
    )
    source_paths = {
        uuid4(): (owner, "产品/W8/说明.md"),
        uuid4(): (owner, "artifacts/日报.md"),
        uuid4(): (owner, f"{uuid4()}/合同.md"),
        uuid4(): (owner, "在根目录.md"),
        uuid4(): (other, "产品/W8/说明.md"),
    }
    old_business, old_artifact, old_internal, old_root, foreign_doc = (
        source_paths
    )
    raw = "旧资料内容".encode()
    fingerprint = hashlib.sha256(raw).hexdigest()

    @asynccontextmanager
    async def runtime():
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    async def query(session, sql, **params):
        return await session.execute(text(sql.replace("{schema}", q)), params)

    async def before_after_selection():
        async with sessions.begin() as session:
            return {
                item["id"]: tuple(item[column] for column in timestamp_fields)
                for item in (
                    await query(
                        session,
                        "SELECT * FROM {schema}.user_library_documents "
                        "WHERE id=ANY(CAST(:docs AS uuid[]))",
                        docs=list(source_paths),
                    )
                ).mappings()
            }

    try:
        async with sessions.begin() as session:
            await query(
                session, "GRANT USAGE ON SCHEMA {schema} TO qwenpaw_runtime"
            )
            for user_id, role in ((owner, "member"), (other, "admin")):
                await query(
                    session,
                    "INSERT INTO {schema}.users(id,username,password_hash,platform_role,status) "
                    "VALUES(:id,:name,'unused',:role,'active')",
                    id=user_id,
                    name=str(user_id),
                    role=role,
                )
            for doc_id, (user_id, relative) in source_paths.items():
                await query(
                    session,
                    "INSERT INTO {schema}.user_library_documents "
                    "(id,owner_user_id,agent_id,relative_path,name,media_type,size,sha256) "
                    "VALUES(:id,:owner,:agent,:path,:name,'text/markdown',:size,:sha)",
                    id=doc_id,
                    owner=user_id,
                    agent=agent,
                    path=relative,
                    name=Path(relative).name,
                    size=len(raw),
                    sha=fingerprint,
                )
                file = (
                    tmp_path
                    / "user_libraries"
                    / str(user_id)
                    / str(agent)
                    / relative
                )
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(raw)
        catalog = LegacyLibraryCatalog(
            schema=schema,
            working_dir=tmp_path,
            session_factory=runtime,
        )
        await catalog.process(owner_user_id=owner, apply=True)
        await catalog.process(owner_user_id=other, apply=True)
        snapshot_before = await catalog.get_snapshot(
            owner_user_id=owner,
            document_id=old_business,
        )
        metadata_before = await before_after_selection()
        await asyncio.to_thread(
            command.upgrade, config, "0031_personal_knowledge_folders"
        )
        assert await before_after_selection() == metadata_before
        async with sessions.begin() as session:
            policy = await query(
                session,
                """SELECT c.relrowsecurity AND c.relforcerowsecurity AS forced,
                          EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
                                 WHERE a.grantee=0 AND a.privilege_type='EXECUTE') AS public_execution,
                          has_function_privilege('qwenpaw_runtime',p.oid,'EXECUTE') AS runtime_execution
                   FROM pg_namespace n
                   JOIN pg_class c ON c.relnamespace=n.oid
                   JOIN pg_proc p ON p.pronamespace=n.oid
                   WHERE n.nspname=:schema_name AND c.relname='personal_knowledge_folders'
                     AND p.proname='personal_folder_preserve_tree'""",
                schema_name=schema,
            )
            assert tuple(policy.one()) == (True, False, False)
        repository = PostgresPersonalLibraryRepository(
            schema=schema,
            working_dir=tmp_path,
            session_factory=runtime,
        )
        tree = PersonalKnowledgeTree(schema, session_factory=runtime)
        documents = {
            item.id: item
            for item in await repository.list_documents(
                owner_user_id=owner, agent_id=None
            )
        }
        folders = {
            item["name"]: item for item in (await tree.list(owner))["items"]
        }
        foreign = {
            item["name"]: item for item in (await tree.list(other))["items"]
        }
        assert set(folders) == {"产品", "W8", "历史导入"}
        assert folders["W8"]["parent_id"] == folders["产品"]["id"]
        assert foreign["W8"]["id"] != folders["W8"]["id"]
        assert documents[old_business].folder_id == folders["W8"]["id"]
        assert (
            documents[old_artifact].folder_id
            == documents[old_internal].folder_id
            == folders["历史导入"]["id"]
        )
        assert documents[old_root].folder_id is None
        assert documents[old_business].version_id == snapshot_before.id
        with pytest.raises(PersonalKnowledgeTreeError, match="folder_cycle"):
            await tree.update(
                owner,
                folders["产品"]["id"],
                {"parent_id": folders["W8"]["id"]},
            )
        with pytest.raises(
            PersonalKnowledgeTreeError, match="folder_not_found"
        ):
            await tree.move_document(other, foreign_doc, folders["W8"]["id"])
        with pytest.raises(
            PersonalKnowledgeTreeError, match="library_document_not_found"
        ):
            await tree.move_document(owner, foreign_doc, None)

        with pytest.raises(
            IntegrityError, match="fk_user_library_document_folder"
        ):
            async with runtime() as session:
                await set_request_user(session, other)
                await query(
                    session,
                    "UPDATE {schema}.user_library_documents SET folder_id=:folder WHERE id=:doc",
                    doc=foreign_doc,
                    folder=folders["W8"]["id"],
                )
        async with runtime() as session:
            await set_request_user(session, other)
            found = await query(
                session,
                "SELECT count(*) FROM {schema}.personal_knowledge_folders WHERE id=:id",
                id=folders["W8"]["id"],
            )
            assert found.scalar_one() == 0

        app = FastAPI()
        app.include_router(personal_knowledge_folders.router, prefix="/api")
        app.include_router(personal_library.router, prefix="/api")
        service = PersonalLibraryService(
            repository=repository, working_dir=tmp_path
        )
        monkeypatch.setattr(
            personal_knowledge_folders, "_service", lambda: tree
        )
        monkeypatch.setattr(personal_library, "_get_service", lambda: service)
        for router in (personal_knowledge_folders, personal_library):
            monkeypatch.setattr(
                router,
                "_owner_id",
                lambda request: UUID(request.headers["X-Test-User"]),
            )

        folder_api = "/api/personal-knowledge-folders"
        docs_api = "/api/console/personal-library/documents"
        owner_headers = {"X-Test-User": str(owner)}
        other_headers = {"X-Test-User": str(other)}
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            new_folder = await client.post(
                folder_api, headers=owner_headers, json={"name": "已归档"}
            )
            assert new_folder.status_code == 201
            archived = new_folder.json()["id"]
            first = await client.get(
                f"{docs_api}/page",
                headers=owner_headers,
                params={"folder_id": str(folders["W8"]["id"])},
            )
            assert [row["id"] for row in first.json()["items"]] == [
                str(old_business)
            ]
            rename = await client.patch(
                f"{folder_api}/{folders['W8']['id']}",
                headers=owner_headers,
                json={"name": "W8 产品", "parent_id": archived},
            )
            assert (
                rename.status_code == 200
                and rename.json()["parent_id"] == archived
            )
            move = await client.put(
                f"{folder_api}/documents/{old_business}",
                headers=owner_headers,
                json={"folder_id": None},
            )
            assert move.json() == {"id": str(old_business), "folder_id": None}
            root = await client.get(
                f"{docs_api}/page",
                headers=owner_headers,
                params={"root_only": True},
            )
            assert {row["id"] for row in root.json()["items"]} == {
                str(old_business),
                str(old_root),
            }
            upload = {"file": ("同名.md", b"one", "text/markdown")}
            for target in (archived, str(folders["W8"]["id"])):
                result = await client.post(
                    f"{docs_api}/upload",
                    headers=owner_headers,
                    files=upload,
                    data={"folder_id": target},
                )
                assert (
                    result.status_code == 201
                    and result.json()["folder_id"] == target
                )
            denied = await client.post(
                f"{docs_api}/upload",
                headers=other_headers,
                files=upload,
                data={"folder_id": archived},
            )
            assert denied.status_code == 404

        async with sessions.begin() as session:
            await query(
                session,
                "UPDATE {schema}.users SET username='renamed' WHERE id=:id",
                id=owner,
            )
        assert (await tree.list(owner))["items"]
        assert await before_after_selection() == metadata_before
        snapshot_after = await catalog.get_snapshot(
            owner_user_id=owner,
            document_id=old_business,
        )
        assert (snapshot_after.id, snapshot_after.sha256) == (
            snapshot_before.id,
            snapshot_before.sha256,
        )
        assert snapshot_after.path.read_bytes() == raw
        assert (
            tmp_path
            / "user_libraries"
            / str(owner)
            / str(agent)
            / "产品/W8/说明.md"
        ).read_bytes() == raw
        with pytest.raises(
            RuntimeError, match="personal_knowledge_folders_prevent_downgrade"
        ):
            await asyncio.to_thread(
                command.downgrade, config, "0030_knowledge_spaces"
            )
    finally:
        await engine.dispose()
