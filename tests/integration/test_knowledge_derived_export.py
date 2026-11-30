"""真实 PostgreSQL 授权限制衍生文件的所有原件出口。"""

import asyncio
import hashlib
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import pytest
from alembic import command
from agentscope.message import ToolResultState
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.app import owned_content
from qwenpaw.app.chats.repo import PostgresConversationRepository
from qwenpaw.app.routers import artifacts, files, personal_library
from qwenpaw.artifacts.repository import PostgresArtifactRepository
from qwenpaw.artifacts.service import ArtifactExportDenied, ArtifactService
from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeService
from qwenpaw.knowledge_base.sharing import KnowledgeSharing
from qwenpaw.personal_library.repository import (
    PostgresPersonalLibraryRepository,
)
from qwenpaw.personal_library.service import (
    PersonalLibraryService,
    PersonalLibrarySourceDenied,
)
from test_migrations import _alembic_config


@pytest.mark.asyncio
@pytest.mark.integration
async def test_restricted_sources_gate_derived_downloads_and_delivery(
    postgres_test_schema, tmp_path, monkeypatch
):
    await asyncio.to_thread(
        command.upgrade, _alembic_config(postgres_test_schema), "head"
    )
    schema = postgres_test_schema.name
    engine = create_async_engine(
        postgres_test_schema.async_url(), poolclass=NullPool
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    owner, sharer, chat, shared_chat, relayed_chat = (
        uuid4() for _ in range(5)
    )
    agent_key = "export-test"
    agent = agent_database_id(agent_key)

    @asynccontextmanager
    async def sessions():
        async with factory.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    try:
        async with factory.begin() as session:
            await session.execute(
                text(f'GRANT USAGE ON SCHEMA "{schema}" TO qwenpaw_runtime')
            )
            await session.execute(
                text(
                    f'GRANT SELECT ON "{schema}".agents,"{schema}".agent_members,"{schema}".users TO qwenpaw_runtime'
                )
            )
            await session.execute(
                text(
                    f'GRANT SELECT,UPDATE ON "{schema}".conversations TO qwenpaw_runtime'
                )
            )
            await session.execute(
                text(
                    f'GRANT SELECT ON "{schema}".conversation_members TO qwenpaw_runtime'
                )
            )
            for user, role in ((owner, "admin"), (sharer, "member")):
                await session.execute(
                    text(f"""
                    INSERT INTO "{schema}".users(id,username,password_hash,status,platform_role)
                    VALUES (:id,:name,'x','active',:role)
                """),
                    {"id": user, "name": str(user), "role": role},
                )
            await session.execute(
                text(f"""
                INSERT INTO "{schema}".agents(id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key)
                VALUES (:id,:owner,'Export test','active','private','inherit','workspaces/export-test')
            """),
                {"id": agent, "owner": owner},
            )
            for chat_id in (chat, shared_chat, relayed_chat):
                await session.execute(
                    text(f"""
                    INSERT INTO "{schema}".conversations(id,agent_id,owner_user_id,title,status)
                    VALUES (:id,:agent,:owner,'Export test','active')
                """),
                    {"id": chat_id, "agent": agent, "owner": owner},
                )

        library = PersonalLibraryService(
            repository=PostgresPersonalLibraryRepository(
                schema=schema,
                working_dir=tmp_path,
                session_factory=sessions,
            ),
            working_dir=tmp_path,
        )
        enterprise = EnterpriseKnowledgeService(
            schema=schema, working_dir=tmp_path, session_factory=sessions
        )
        await enterprise.assign(owner, owner, "manager", bootstrap=True)
        space = await enterprise.spaces.create_space(
            owner, name="禁止衍生导出的测试库"
        )
        document = await enterprise.upload(
            owner,
            filename="policy.md",
            source=BytesIO(b"source"),
            limit=99,
            space_id=space["id"],
        )
        document = await enterprise.set_published(
            owner, document["id"], published=True
        )
        conversations = PostgresConversationRepository(
            schema=schema, session_factory=sessions
        ).with_user(owner)
        repo = PostgresArtifactRepository(
            schema=schema, session_factory=sessions
        )
        service = ArtifactService(repository=repo, working_dir=tmp_path)
        runtime_root = tmp_path / "user_workspaces" / str(owner) / agent_key
        source = runtime_root / "artifacts" / str(chat) / "result.md"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"# derivative\n")
        alias = runtime_root / "legacy-result.md"
        alias.write_bytes(source.read_bytes())
        unregistered = runtime_root / "new-untracked.md"
        unregistered.write_bytes(b"untracked work with no matching artifact")
        unregistered_chat_paths = [
            runtime_root / "artifacts" / str(candidate) / "new-untracked.md"
            for candidate in (uuid4(), relayed_chat)
        ]
        for path in unregistered_chat_paths:
            path.parent.mkdir(parents=True)
            path.write_bytes(unregistered.read_bytes())
        upload = tmp_path / "user-original.md"
        upload.write_bytes(b"# user's own original\n")
        archived = await service.publish(
            owner_user_id=owner,
            agent_key=agent_key,
            source=source,
            conversation_id=chat,
            source_tool="session_artifact_collector",
        )
        innocent_path = runtime_root / "innocent.md"
        innocent_path.write_bytes(b"A" * source.stat().st_size)
        innocent = await service.publish(
            owner_user_id=owner,
            agent_key=agent_key,
            source=innocent_path,
            conversation_id=shared_chat,
            source_tool="session_artifact_collector",
        )
        _, innocent_archive = await service.download_owned_path(
            owner_user_id=owner, artifact_id=innocent.id
        )
        ordinary_path = runtime_root / "legacy-ordinary.md"
        ordinary_path.write_bytes(b"B" * source.stat().st_size)
        ordinary = await repo.register(
            replace(
                innocent,
                id=uuid4(),
                relative_path=ordinary_path.name,
                sha256=hashlib.sha256(ordinary_path.read_bytes()).hexdigest(),
            )
        )
        assert ordinary.id != innocent.id
        generated = await library.capture_delivery(
            owner_user_id=owner,
            source_id=archived.id,
            source=source,
            filename=source.name,
            media_type="text/markdown",
            source_kind="generated",
            agent_key=agent_key,
            conversation_id=chat,
        )
        original = await library.capture_delivery(
            owner_user_id=owner,
            source_id=uuid4(),
            source=upload,
            filename=upload.name,
            media_type="text/markdown",
            source_kind="uploaded",
            agent_key=agent_key,
            conversation_id=chat,
        )
        assert await conversations.claim_personal_library_access(
            conversation_id=chat,
            owner_user_id=owner,
            expected_agent_id=agent,
            knowledge_dependencies=(
                {
                    "source": "enterprise",
                    "version_id": str(document["version_id"]),
                },
            ),
        )
        assert await conversations.knowledge_dependencies_are_authorized(chat)
        assert not await conversations.knowledge_dependencies_are_authorized(
            chat, action="export"
        )
        innocent_archive.write_bytes(source.read_bytes())
        ordinary_path.write_bytes(b"C" * source.stat().st_size)
        assert (
            await service.download_path(
                owner_user_id=owner,
                agent_key=agent_key,
                artifact_id=archived.id,
                action="reference",
            )
        )[0].id == archived.id

        from qwenpaw.access import dependencies
        from qwenpaw.app import agent_context
        from qwenpaw.artifacts import repository as artifact_repository_module
        from qwenpaw.identity import runtime
        from qwenpaw.agents.tools import send_file

        async def workspace_access(*args, **kwargs):
            return SimpleNamespace(agent_id=agent_key)

        actor = lambda request: SimpleNamespace(user_id=owner)
        monkeypatch.setattr(dependencies, "get_actor", actor)
        monkeypatch.setattr(owned_content, "get_actor", actor)
        monkeypatch.setattr(owned_content, "WORKING_DIR", tmp_path)
        monkeypatch.setattr(
            agent_context, "get_agent_for_request", workspace_access
        )
        monkeypatch.setattr(runtime, "is_multi_user_enabled", lambda: True)
        monkeypatch.setattr(runtime, "get_identity_schema", lambda: schema)
        monkeypatch.setattr(
            artifact_repository_module,
            "PostgresArtifactRepository",
            lambda **kwargs: repo,
        )
        monkeypatch.setattr(files, "WORKING_DIR", tmp_path)
        monkeypatch.setattr(files, "_ALLOWED_ROOT", tmp_path)
        monkeypatch.setattr(
            artifacts, "_owner_scope", lambda request: (service, owner)
        )
        monkeypatch.setattr(
            personal_library, "_owner_id", lambda request: owner
        )
        monkeypatch.setattr(personal_library, "_get_service", lambda: library)
        monkeypatch.setattr(
            send_file,
            "get_current_request_context",
            lambda: {
                "user_id": str(owner),
                "agent_id": agent_key,
                "conversation_id": str(chat),
            },
        )
        monkeypatch.setattr(
            send_file, "_resolve_file_path", lambda supplied: str(source)
        )

        app = FastAPI()
        for route in (artifacts.router, personal_library.router, files.router):
            app.include_router(route, prefix="/api")

        artifact_url = f"/api/console/artifacts/{archived.id}/download"
        library_url = f"/api/console/personal-library/documents/{generated.id}"
        generated_version = (
            await library.metadata(owner, generated.id)
        ).version_id
        assert generated_version is not None
        pinned_url = f"{library_url}/download?version_id={generated_version}"
        original_url = (
            f"/api/console/personal-library/documents/{original.id}/download"
        )
        legacy_urls = [
            f"/api/files/preview/{quote(path.as_posix(), safe='/')}"
            for path in (source, alias, runtime_root / archived.relative_path)
        ]

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            assert (await client.get(library_url + "/text")).status_code == 200
            for path in (unregistered, *unregistered_chat_paths):
                untracked_url = (
                    f"/api/files/preview/{quote(path.as_posix(), safe='/')}"
                )
                untracked_denial = await client.get(untracked_url)
                assert untracked_denial.status_code == 403
                assert (
                    "来源资料不允许导出" in untracked_denial.json()["detail"]
                )
            corrupt_archive_urls = (
                f"/api/console/artifacts/{innocent.id}/download",
                f"/api/files/preview/{quote(innocent_archive.as_posix(), safe='/')}",
            )
            for url in corrupt_archive_urls:
                assert (await client.get(url)).status_code == 404
                assert (await client.head(url)).status_code == 404
                assert (
                    await client.get(url, headers={"Range": "bytes=0-3"})
                ).status_code == 404
            ordinary_url = f"/api/files/preview/{quote(ordinary_path.as_posix(), safe='/')}"
            assert (await client.get(ordinary_url)).status_code == 403
            for path in (
                artifact_url,
                library_url + "/download",
                pinned_url,
                *legacy_urls,
            ):
                for method, headers in (
                    ("GET", {}),
                    ("HEAD", {}),
                    ("GET", {"Range": "bytes=0-3"}),
                ):
                    denial = await client.request(
                        method, path, headers=headers
                    )
                    assert denial.status_code == 403, (
                        path,
                        denial.status_code,
                    )
                    if method != "HEAD":
                        assert "来源资料不允许导出" in denial.json()["detail"]
            assert (
                await client.get(original_url)
            ).content == upload.read_bytes()
            with pytest.raises(ArtifactExportDenied):
                await service.require_workspace_export(owner, agent_key)
            with pytest.raises(
                PersonalLibrarySourceDenied,
                match="knowledge_source_export_denied",
            ):
                await library.copy_from_artifact(
                    owner_user_id=owner,
                    agent_id=agent_key,
                    source_path=source.relative_to(runtime_root).as_posix(),
                    destination_path="copy.md",
                    owner_wide=True,
                )
            with pytest.raises(
                PersonalLibrarySourceDenied,
                match="knowledge_source_export_denied",
            ):
                await library.copy_from_runtime_file(
                    owner_user_id=owner,
                    agent_id=agent_key,
                    source_path=alias.name,
                    destination_path="alias.md",
                    owner_wide=True,
                )

            # Tool delivery follows the same live DB gate. The tool constructs
            # its own services, so wire only the isolation fixture roots here.
            import qwenpaw.artifacts.service as artifacts_module

            real_class = artifacts_module.ArtifactService
            with monkeypatch.context() as patched:
                patched.setattr(
                    artifacts_module,
                    "ArtifactService",
                    lambda **kwargs: service,
                )
                result = await send_file.send_file_to_user(str(source))
                assert result.state == ToolResultState.ERROR
                assert (
                    len(result.content) == 1
                    and "文件未发送" in result.content[0].text
                )
                assert "/download" not in result.content[0].text
            assert artifacts_module.ArtifactService is real_class

            await enterprise.spaces.update_space(
                owner,
                space["id"],
                {
                    "allow_download": True,
                    "allow_export": True,
                    "approve_expansion": True,
                },
            )
            assert await conversations.knowledge_dependencies_are_authorized(
                chat, action="export"
            )
            for path in (
                artifact_url,
                library_url + "/download",
                pinned_url,
                *legacy_urls,
            ):
                result = await client.get(path, headers={"Range": "bytes=0-3"})
                assert (
                    result.status_code == 206
                    and result.content == source.read_bytes()[:4]
                ), (path, result.status_code)
            saved = await library.copy_from_artifact(
                owner_user_id=owner,
                agent_id=agent_key,
                source_path=source.relative_to(runtime_root).as_posix(),
                destination_path="copy.md",
                owner_wide=True,
            )
            assert (
                saved.source_kind == "generated"
                and saved.source_conversation_id == chat
            )
            relayed = await service.publish(
                owner_user_id=owner,
                agent_key=agent_key,
                source=source,
                conversation_id=relayed_chat,
            )
            assert await conversations.has_knowledge_dependencies(relayed_chat)
            assert await conversations.knowledge_dependencies_are_authorized(
                relayed_chat, action="export"
            )
            await service.require_workspace_export(owner, agent_key)
            await enterprise.withdraw_version(
                owner, document["id"], document["version_id"]
            )
            assert (await client.get(artifact_url)).status_code == 403
            assert (
                await client.get(
                    f"/api/console/artifacts/{relayed.id}/download"
                )
            ).status_code == 403
            assert (
                await client.get(
                    f"/api/console/personal-library/documents/{saved.id}/download"
                )
            ).status_code == 403
            assert (
                await client.get(original_url)
            ).content == upload.read_bytes()

        origin = await library.create_text(
            owner_user_id=sharer,
            relative_path="shared.md",
            content="shared source",
            agent_key=None,
        )
        sharing = KnowledgeSharing(
            schema, working_dir=tmp_path, session_factory=sessions
        )
        grant = await sharing.grant(
            sharer, origin.id, owner, allow_download=False
        )
        assert await conversations.claim_personal_library_access(
            conversation_id=shared_chat,
            owner_user_id=owner,
            expected_agent_id=agent,
            knowledge_dependencies=(
                {
                    "source": "shared",
                    "owner_user_id": str(sharer),
                    "version_id": str(grant["version_id"]),
                },
            ),
        )
        assert await conversations.knowledge_dependencies_are_authorized(
            shared_chat
        )
        assert not await conversations.knowledge_dependencies_are_authorized(
            shared_chat, action="export"
        )
        await sharing.grant(sharer, origin.id, owner, allow_download=True)
        assert await conversations.knowledge_dependencies_are_authorized(
            shared_chat, action="export"
        )
        await sharing.revoke(sharer, origin.id, owner)
        assert not await conversations.knowledge_dependencies_are_authorized(
            shared_chat, action="export"
        )
    finally:
        await engine.dispose()
