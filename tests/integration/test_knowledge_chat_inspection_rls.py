"""验证运行角色的治理与普通会话读取都受当前知识版本权限约束。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.app.chats.repo.postgres_repo import PostgresConversationRepository
from qwenpaw.persistence.database import set_request_user
from test_migrations import _alembic_config


@pytest.mark.asyncio
@pytest.mark.integration
async def test_admin_and_viewer_sql_cannot_bypass_knowledge_acl(
    postgres_test_schema,
):
    config = _alembic_config(postgres_test_schema)
    await asyncio.to_thread(
        command.upgrade, config, "0031_personal_knowledge_folders"
    )
    schema = postgres_test_schema.name
    db = f'"{schema}"'
    engine = create_async_engine(
        postgres_test_schema.async_url(), poolclass=NullPool
    )
    sessions = async_sessionmaker(engine)
    owner, governor, grantee, viewer = (uuid4() for _ in range(4))
    agent, library, enterprise_doc, enterprise_version = (
        uuid4() for _ in range(4)
    )
    personal_doc, personal_version = uuid4(), uuid4()
    plain, private, enterprise, own_shared = (uuid4() for _ in range(4))
    digest = "a" * 64

    async def sql(session, query, **values):
        return await session.execute(text(query.replace("{db}", db)), values)

    @asynccontextmanager
    async def as_actor(user_id):
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            await set_request_user(session, user_id)
            yield session

    async def access(actor, chat):
        async with as_actor(actor) as session:
            result = await sql(
                session,
                """
                SELECT {db}.knowledge_can_admin_inspect_conversation(:chat),
                       EXISTS(SELECT 1 FROM {db}.conversations WHERE id=:chat),
                       EXISTS(SELECT 1 FROM {db}.messages WHERE conversation_id=:chat)
                """,
                chat=chat,
            )
            return tuple(result.one())

    try:
        async with sessions.begin() as session:
            await sql(session, "GRANT USAGE ON SCHEMA {db} TO qwenpaw_runtime")
            await sql(
                session,
                "GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {db} TO qwenpaw_runtime",
            )
            for account, role in (
                (owner, "member"),
                (governor, "admin"),
                (grantee, "admin"),
                (viewer, "member"),
            ):
                await sql(
                    session,
                    "INSERT INTO {db}.users(id,username,password_hash,platform_role,status) VALUES(:id,:name,'hash',:role,'active')",
                    id=account,
                    name=str(account),
                    role=role,
                )
                await sql(
                    session,
                    "INSERT INTO {db}.enterprise_knowledge_memberships(user_id,role) VALUES(:id,'member')",
                    id=account,
                )
            await sql(
                session,
                """
                INSERT INTO {db}.agents (id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key)
                VALUES (:agent,:owner,'Knowledge Agent','active','public','inherit','fixture')
                """,
                agent=agent,
                owner=owner,
            )
            for chat, chat_owner, protected in (
                (plain, owner, False),
                (private, owner, True),
                (enterprise, owner, False),
                (own_shared, governor, True),
            ):
                await sql(
                    session,
                    """
                    INSERT INTO {db}.conversations (id,agent_id,owner_user_id,title,status,private_library_used)
                    VALUES (:chat,:agent,:owner,'Conversation','active',:protected)
                    """,
                    chat=chat,
                    agent=agent,
                    owner=chat_owner,
                    protected=protected,
                )
                await sql(
                    session,
                    """
                    INSERT INTO {db}.messages(id,conversation_id,sequence,role,message_type,content,status)
                    VALUES (:id,:chat,1,'user','message','{"text":"fixture"}','completed')
                    """,
                    id=uuid4(),
                    chat=chat,
                )
            for account in (governor, viewer):
                await sql(
                    session,
                    """
                    INSERT INTO {db}.conversation_members(conversation_id,user_id,role,granted_by)
                    VALUES (:chat,:user,'viewer',:owner)
                    """,
                    chat=enterprise,
                    user=account,
                    owner=owner,
                )
            await sql(
                session,
                """
                INSERT INTO {db}.knowledge_spaces (id,organization_id,name,owner_user_id)
                SELECT :space,id,'Restricted',:owner FROM {db}.knowledge_organizations
                """,
                space=library,
                owner=owner,
            )
            for account in (grantee, viewer):
                await sql(
                    session,
                    "INSERT INTO {db}.knowledge_space_members(space_id,user_id,role) VALUES(:space,:user,'viewer')",
                    space=library,
                    user=account,
                )
            await sql(
                session,
                "INSERT INTO {db}.enterprise_knowledge_objects(sha256,size) VALUES(:digest,1)",
                digest=digest,
            )
            await sql(
                session,
                """
                INSERT INTO {db}.enterprise_knowledge_documents(id,submitter_user_id,space_id,current_version_id,status)
                VALUES (:doc,:owner,:space,:version,'published')
                """,
                doc=enterprise_doc,
                owner=owner,
                space=library,
                version=enterprise_version,
            )
            await sql(
                session,
                """
                INSERT INTO {db}.enterprise_knowledge_versions(id,document_id,sha256,size,name,media_type)
                VALUES (:version,:doc,:digest,1,'source.md','text/markdown')
                """,
                version=enterprise_version,
                doc=enterprise_doc,
                digest=digest,
            )
            await sql(
                session,
                """
                INSERT INTO {db}.knowledge_conversation_dependencies(conversation_id,owner_user_id,source,version_id)
                VALUES (:chat,:owner,'enterprise',:version)
                """,
                chat=enterprise,
                owner=owner,
                version=enterprise_version,
            )
            await sql(
                session,
                """
                INSERT INTO {db}.user_library_documents(id,owner_user_id,agent_id,relative_path,name,media_type,size,sha256)
                VALUES (:doc,:owner,:agent,'source.md','source.md','text/markdown',1,:digest)
                """,
                doc=personal_doc,
                owner=owner,
                agent=agent,
                digest=digest,
            )
            await sql(
                session,
                """
                INSERT INTO {db}.knowledge_documents(owner_user_id,id,name,relative_path)
                VALUES (:owner,:doc,'source.md','source.md')
                """,
                doc=personal_doc,
                owner=owner,
            )
            await sql(
                session,
                "INSERT INTO {db}.knowledge_objects(owner_user_id,sha256,size) VALUES(:owner,:digest,1)",
                owner=owner,
                digest=digest,
            )
            await sql(
                session,
                """
                INSERT INTO {db}.knowledge_versions(owner_user_id,id,document_id,sha256,size,name,relative_path,media_type)
                VALUES (:owner,:version,:doc,:digest,1,'source.md','source.md','text/markdown')
                """,
                owner=owner,
                version=personal_version,
                doc=personal_doc,
                digest=digest,
            )
            await sql(
                session,
                """
                INSERT INTO {db}.knowledge_legacy_library_mappings(owner_user_id,legacy_id,legacy_agent_id,version_id,
                       legacy_relative_path,legacy_updated_at,status)
                VALUES (:owner,:doc,:agent,:version,'source.md',now(),'mapped')
                """,
                owner=owner,
                doc=personal_doc,
                agent=agent,
                version=personal_version,
            )
            await sql(
                session,
                """
                INSERT INTO {db}.knowledge_personal_shares(owner_user_id,document_id,recipient_user_id,version_id)
                VALUES (:owner,:doc,:recipient,:version)
                """,
                owner=owner,
                doc=personal_doc,
                recipient=governor,
                version=personal_version,
            )
            await sql(
                session,
                """
                INSERT INTO {db}.knowledge_conversation_dependencies
                  (conversation_id,owner_user_id,source,knowledge_owner_user_id,version_id)
                VALUES (:chat,:recipient,'shared',:owner,:version)
                """,
                chat=own_shared,
                recipient=governor,
                owner=owner,
                version=personal_version,
            )

        await asyncio.to_thread(
            command.upgrade, config, "0032_knowledge_chat_inspection"
        )
        async with sessions.begin() as session:
            helpers = await sql(
                session,
                """SELECT p.proname,
                          p.prosecdef AND 'search_path=pg_catalog'=ANY(p.proconfig) AS protected,
                          has_function_privilege('qwenpaw_runtime',p.oid,'EXECUTE') AS runtime_execute,
                          EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
                                 WHERE a.grantee=0 AND a.privilege_type='EXECUTE') AS public_execute
                   FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                   WHERE n.nspname=:schema AND proname IN ('_knowledge_chat_references_allowed',
                       'knowledge_can_admin_inspect_conversation','knowledge_can_read_conversation_sources',
                       'knowledge_can_read_conversation_content','knowledge_conversation_sources_denied')""",
                schema=schema,
            )
            assert {row[0]: tuple(row[1:]) for row in helpers} == {
                "_knowledge_chat_references_allowed": (True, False, False),
                "knowledge_can_admin_inspect_conversation": (
                    True,
                    True,
                    False,
                ),
                "knowledge_can_read_conversation_sources": (True, True, False),
                "knowledge_can_read_conversation_content": (True, True, False),
                "knowledge_conversation_sources_denied": (True, True, False),
            }
        assert await access(governor, plain) == (True, True, True)
        assert await access(viewer, plain) == (False, False, False)
        assert await access(governor, private) == (False, False, False)
        assert await access(owner, private) == (False, True, True)
        assert await access(governor, enterprise) == (False, False, False)
        assert await access(grantee, enterprise) == (True, True, True)
        assert await access(viewer, enterprise) == (False, True, True)
        assert await access(governor, own_shared) == (True, True, True)
        assert await access(grantee, own_shared) == (False, False, False)

        # 正常发起者仍能按仓储的写入后查询流程创建会话。
        async with as_actor(owner) as session:
            new_id = uuid4()
            await sql(
                session,
                """
                INSERT INTO {db}.conversations(id,agent_id,owner_user_id,title,status)
                VALUES (:id,:agent,:owner,'New chat','active')
                """,
                id=new_id,
                agent=agent,
                owner=owner,
            )
            result = await sql(
                session,
                "SELECT id FROM {db}.conversations WHERE id=:id",
                id=new_id,
            )
            assert result.scalar_one() == new_id

        async with sessions.begin() as session:
            await sql(
                session,
                "DELETE FROM {db}.knowledge_space_members WHERE space_id=:space AND user_id=:user",
                space=library,
                user=viewer,
            )
            await sql(
                session,
                "UPDATE {db}.knowledge_personal_shares SET revoked_at=now() WHERE document_id=:doc",
                doc=personal_doc,
            )
        assert await access(viewer, enterprise) == (False, False, False)
        assert await access(governor, own_shared) == (False, True, False)
        viewer_repo = PostgresConversationRepository(
            schema=schema,
            session_factory=lambda: as_actor(viewer),
        ).with_user(viewer)
        assert not await viewer_repo.knowledge_dependencies_are_authorized(
            enterprise
        )
        async with as_actor(viewer) as session:
            denied = await sql(
                session,
                "SELECT {db}.knowledge_conversation_sources_denied(:chat)",
                chat=enterprise,
            )
            assert denied.scalar_one()
        async with as_actor(grantee) as session:
            denied = await sql(
                session,
                "SELECT {db}.knowledge_conversation_sources_denied(:chat)",
                chat=own_shared,
            )
            assert not denied.scalar_one()
        async with sessions.begin() as session:
            await sql(
                session,
                """
                UPDATE {db}.knowledge_enterprise_version_publications SET revoked_at=now() WHERE version_id=:version
                """,
                version=enterprise_version,
            )
        assert await access(grantee, enterprise) == (False, False, False)
        assert await access(owner, enterprise) == (False, True, False)

        # 归档原件的可信来源标识可能早已没有会话行，仍须检查保留的依赖记录。
        archived_origin = uuid4()
        archive_repo = PostgresConversationRepository(
            schema=schema,
            session_factory=lambda: as_actor(governor),
        ).with_user(governor)
        assert await archive_repo.knowledge_dependencies_are_authorized(
            archived_origin
        )
        async with sessions.begin() as session:
            await sql(
                session,
                """
                INSERT INTO {db}.knowledge_conversation_dependencies
                  (conversation_id,owner_user_id,source,knowledge_owner_user_id,version_id)
                VALUES (:chat,:recipient,'shared',:owner,:version)
                """,
                chat=archived_origin,
                recipient=governor,
                owner=owner,
                version=personal_version,
            )
        assert not await archive_repo.knowledge_dependencies_are_authorized(
            archived_origin
        )
        with pytest.raises(
            RuntimeError,
            match="knowledge_chat_history_prevents_unsafe_downgrade",
        ):
            await asyncio.to_thread(
                command.downgrade, config, "0031_personal_knowledge_folders"
            )
    finally:
        await engine.dispose()
