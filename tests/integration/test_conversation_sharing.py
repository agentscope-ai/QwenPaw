# -*- coding: utf-8 -*-
"""Task 5.3-B 会话分享候选、添加与撤销集成契约。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.app.chats.repo import (
    ConversationPrivateLibraryError,
    ConversationShareEligibilityError,
    PostgresConversationRepository,
    RepositoryConflictError,
)
from qwenpaw.artifacts.models import AgentArtifact
from qwenpaw.artifacts.repository import PostgresArtifactRepository

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _alembic_config(postgres_test_schema) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", postgres_test_schema.async_url())
    config.attributes["target_schema"] = postgres_test_schema.name
    return config


@pytest.mark.integration
@pytest.mark.asyncio
async def test_owner_shares_only_with_current_agent_eligible_user(
    postgres_test_schema,
) -> None:
    await asyncio.to_thread(
        command.upgrade, _alembic_config(postgres_test_schema), "head"
    )
    schema = postgres_test_schema.name
    engine = create_async_engine(postgres_test_schema.async_url(), poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    owner_id, eligible_id, history_only_id, outsider_id = (uuid4() for _ in range(4))
    agent_id, conversation_id, race_conversation_id, child_conversation_id, derived_conversation_id, enterprise_chat_id, message_id = (
        uuid4() for _ in range(7)
    )

    async with factory.begin() as session:
        await session.execute(
            text(f'GRANT USAGE ON SCHEMA "{schema}" TO qwenpaw_runtime')
        )
        await session.execute(
            text(
                f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO qwenpaw_runtime'
            )
        )
        for user_id, username in (
            (owner_id, "owner"),
            (eligible_id, "eligible"),
            (history_only_id, "history-only"),
            (outsider_id, "outsider"),
        ):
            await session.execute(
                text(
                    f"INSERT INTO \"{schema}\".users (id,username,display_name,password_hash,status,platform_role) VALUES (:id,:username,:display,'x','active','member')"
                ),
                {"id": user_id, "username": username, "display": f"昵称-{username}"},
            )
        await session.execute(
            text(
                f"INSERT INTO \"{schema}\".agents (id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key) VALUES (:id,:owner,'Shared Agent','active','shared','inherit','workspaces/shared')"
            ),
            {"id": agent_id, "owner": owner_id},
        )
        await session.execute(
            text(
                f"INSERT INTO \"{schema}\".agent_members (agent_id,user_id,role,granted_by) VALUES (:agent,:user,'user',:owner)"
            ),
            {"agent": agent_id, "user": eligible_id, "owner": owner_id},
        )
        await session.execute(
            text(
                f'INSERT INTO "{schema}".agent_history_access (agent_id,user_id,first_chat_created_at,last_chat_created_at) VALUES (:agent,:user,now(),now())'
            ),
            {"agent": agent_id, "user": history_only_id},
        )
        for chat_id in (conversation_id, race_conversation_id, child_conversation_id, derived_conversation_id, enterprise_chat_id):
            await session.execute(
                text(
                    f"INSERT INTO \"{schema}\".conversations (id,agent_id,owner_user_id,title,status) VALUES (:id,:agent,:owner,'Share me','active')"
                ),
                {"id": chat_id, "agent": agent_id, "owner": owner_id},
            )
        await session.execute(
            text(
                f'INSERT INTO "{schema}".messages '
                "(id,conversation_id,sequence,role,message_type,content,status,created_by) "
                "VALUES (:id,:conversation,1,'tool','plugin_call_output','{}','completed',:owner)"
            ),
            {"id": message_id, "conversation": conversation_id, "owner": owner_id},
        )

    @asynccontextmanager
    async def runtime_session_factory():
        async with factory.begin() as session:
            await session.execute(text("SET LOCAL ROLE qwenpaw_runtime"))
            yield session

    repository = PostgresConversationRepository(
        schema=schema, session_factory=runtime_session_factory
    )
    owner_repo = repository.with_user(owner_id)
    try:
        candidates = await owner_repo.list_share_candidates(
            conversation_id=conversation_id,
            owner_user_id=owner_id,
        )
        assert [candidate.user_id for candidate in candidates] == [eligible_id]
        assert candidates[0].display_name == "昵称-eligible"

        first = await owner_repo.add_viewer(
            conversation_id=conversation_id,
            user_id=eligible_id,
            granted_by=owner_id,
        )
        second = await owner_repo.add_viewer(
            conversation_id=conversation_id,
            user_id=eligible_id,
            granted_by=owner_id,
        )
        assert first.user_id == second.user_id == eligible_id
        assert first.display_name == second.display_name == "昵称-eligible"
        assert [
            member.user_id
            for member in await owner_repo.list_members(
                conversation_id=conversation_id,
                owner_user_id=owner_id,
            )
        ] == [eligible_id]
        scope = {
            "conversation_id": conversation_id,
            "owner_user_id": owner_id,
            "expected_agent_id": agent_id,
        }
        assert not await owner_repo.claim_personal_library_access(**scope)
        child_scope = scope | {"conversation_id": child_conversation_id}
        link = child_scope | {"parent_conversation_id": conversation_id, "parent_agent_id": agent_id}
        assert not await owner_repo.claim_personal_library_access(**link)
        assert not (await owner_repo.get_conversation(child_conversation_id)).private_library_used
        assert await owner_repo.claim_personal_library_access(**child_scope)
        # An already-private child cannot return protected history to a shared parent.
        assert not await owner_repo.propagate_private_library_access(**link)

        viewer_access = await repository.with_user(
            eligible_id
        ).get_conversation_for_user(
            conversation_id=conversation_id,
            user_id=eligible_id,
        )
        assert viewer_access is not None
        assert viewer_access.access_role == "viewer"
        assert viewer_access.read_only is True
        assert viewer_access.shared_by_username == "owner"
        viewer_repo = repository.with_user(eligible_id)
        outsider_repo = repository.with_user(outsider_id)
        assert await viewer_repo.has_messages(conversation_id)
        assert (
            len((await viewer_repo.list_history_page(conversation_id, page_size=5))[0])
            == 1
        )
        assert await viewer_repo.get_message(conversation_id, message_id) is not None
        assert not await outsider_repo.has_messages(conversation_id)
        assert await outsider_repo.list_history_page(conversation_id, page_size=5) == (
            [],
            False,
            None,
        )
        assert await outsider_repo.get_message(conversation_id, message_id) is None

        async with factory.begin() as session:
            await session.execute(
                text(
                    f'UPDATE "{schema}".agent_members SET revoked_at=now() '
                    "WHERE agent_id=:agent AND user_id=:user"
                ),
                {"agent": agent_id, "user": eligible_id},
            )

        assert (
            await repository.with_user(eligible_id).get_conversation_for_user(
                conversation_id=conversation_id,
                user_id=eligible_id,
            )
            is None
        )
        assert not await viewer_repo.has_messages(conversation_id)
        assert await viewer_repo.get_message(conversation_id, message_id) is None
        assert (
            await repository.with_user(eligible_id).list_conversations_for_user(
                user_id=eligible_id,
                scope="shared",
            )
            == []
        )

        async with factory.begin() as session:
            await session.execute(
                text(
                    f'UPDATE "{schema}".agent_members SET revoked_at=NULL '
                    "WHERE agent_id=:agent AND user_id=:user"
                ),
                {"agent": agent_id, "user": eligible_id},
            )

        restored = await repository.with_user(eligible_id).get_conversation_for_user(
            conversation_id=conversation_id,
            user_id=eligible_id,
        )
        assert restored is not None
        assert restored.access_role == "viewer"
        assert restored.read_only is True

        assert (
            await repository.with_user(outsider_id).get_conversation_for_user(
                conversation_id=conversation_id,
                user_id=outsider_id,
            )
            is None
        )

        with pytest.raises(ConversationShareEligibilityError):
            await owner_repo.add_viewer(
                conversation_id=conversation_id,
                user_id=history_only_id,
                granted_by=owner_id,
            )

        async with factory.begin() as session:
            member_count = await session.scalar(
                text(
                    f'SELECT count(*) FROM "{schema}".agent_members WHERE agent_id=:agent AND user_id=:user'
                ),
                {"agent": agent_id, "user": eligible_id},
            )
            assert member_count == 1

        assert await owner_repo.remove_viewer(
            conversation_id=conversation_id,
            user_id=eligible_id,
            owner_user_id=owner_id,
        )
        assert (
            await repository.with_user(eligible_id).get_conversation_for_user(
                conversation_id=conversation_id,
                user_id=eligible_id,
            )
            is None
        )
        assert (
            await repository.with_user(eligible_id).list_conversations_for_user(
                user_id=eligible_id,
                scope="shared",
            )
            == []
        )
        assert not await owner_repo.remove_viewer(
            conversation_id=conversation_id,
            user_id=eligible_id,
            owner_user_id=owner_id,
        )
        assert not await viewer_repo.claim_personal_library_access(**scope)
        assert not await owner_repo.claim_personal_library_access(
            **(scope | {"expected_agent_id": uuid4()}),
        )
        assert await owner_repo.claim_personal_library_access(**scope)
        assert await owner_repo.propagate_private_library_access(**link)
        protected = await owner_repo.get_conversation(conversation_id)
        assert protected.private_library_used is True
        assert await owner_repo.list_share_candidates(
            conversation_id=conversation_id, owner_user_id=owner_id,
        ) == []
        with pytest.raises(ConversationPrivateLibraryError):
            await owner_repo.add_viewer(
                conversation_id=conversation_id, user_id=eligible_id,
                granted_by=owner_id,
            )
        with pytest.raises(RepositoryConflictError):
            await owner_repo.bind_publication(
                conversation_id, expected_agent_id=agent_id,
                shared_app_id=uuid4(), publication_id=uuid4(),
                updated_at=protected.updated_at,
            )

        # Independent transactions compete for the same row. Only one may win.
        claimed, shared = await asyncio.gather(
            owner_repo.claim_personal_library_access(
                **(scope | {"conversation_id": race_conversation_id}),
            ),
            owner_repo.add_viewer(
                conversation_id=race_conversation_id, user_id=eligible_id,
                granted_by=owner_id,
            ),
            return_exceptions=True,
        )
        if claimed is True:
            assert isinstance(shared, ConversationPrivateLibraryError)
        else:
            assert claimed is False
            assert shared.user_id == eligible_id

        enterprise_document, enterprise_version = uuid4(), uuid4()
        async with factory.begin() as session:
            await session.execute(text(
                f'INSERT INTO "{schema}".enterprise_knowledge_memberships (user_id,role) VALUES (:owner,\'member\')',
            ), {"owner": owner_id})
            await session.execute(text(
                f'INSERT INTO "{schema}".knowledge_space_members (space_id,user_id,role) '
                "VALUES ('00000000-0000-0000-0000-000000000002',:owner,'contributor')",
            ), {"owner": owner_id})
            await session.execute(text(
                f'INSERT INTO "{schema}".enterprise_knowledge_objects (sha256,size) VALUES (:sha,4)',
            ), {"sha": "a" * 64})
            await session.execute(text(
                f'INSERT INTO "{schema}".enterprise_knowledge_documents '
                "(id,submitter_user_id,current_version_id,status) VALUES (:doc,:owner,:version,'published')",
            ), {"doc": enterprise_document, "owner": owner_id, "version": enterprise_version})
            await session.execute(text(
                f'INSERT INTO "{schema}".enterprise_knowledge_versions '
                "(id,document_id,sha256,size,name,media_type) VALUES (:version,:doc,:sha,4,'guide.md','text/markdown')",
            ), {"doc": enterprise_document, "version": enterprise_version, "sha": "a" * 64})
        assert await owner_repo.claim_personal_library_access(
            **child_scope, knowledge_dependencies=({"source": "enterprise", "version_id": str(enterprise_version)},),
        )
        assert await owner_repo.propagate_private_library_access(**link)
        assert await owner_repo.knowledge_dependencies_are_authorized(conversation_id, child_conversation_id)
        assert await owner_repo.claim_personal_library_access(
            **(scope | {"conversation_id": derived_conversation_id}),
            knowledge_dependencies=({"source": "conversation", "version_id": str(child_conversation_id)},),
        )
        enterprise_scope = scope | {
            "conversation_id": enterprise_chat_id,
            "knowledge_dependencies": ({"source": "enterprise", "version_id": str(enterprise_version)},),
            "keep_private": False,
        }
        await owner_repo.add_viewer(conversation_id=enterprise_chat_id, user_id=eligible_id, granted_by=owner_id)
        assert await owner_repo.conversation_knowledge_scope(enterprise_chat_id) == "disabled"
        assert not await owner_repo.claim_personal_library_access(**enterprise_scope)
        async with factory.begin() as session:
            await session.execute(text(
                f'INSERT INTO "{schema}".enterprise_knowledge_memberships (user_id,role) VALUES (:viewer,\'member\')',
            ), {"viewer": eligible_id})
            await session.execute(text(
                f'INSERT INTO "{schema}".knowledge_space_members (space_id,user_id,role) '
                "VALUES ('00000000-0000-0000-0000-000000000002',:viewer,'viewer')",
            ), {"viewer": eligible_id})
            await session.execute(text(
                f'INSERT INTO "{schema}".agent_members (agent_id,user_id,role,granted_by) VALUES (:agent,:user,\'user\',:owner)',
            ), {"agent": agent_id, "user": outsider_id, "owner": owner_id})
        assert await owner_repo.conversation_knowledge_scope(enterprise_chat_id) == "enterprise"
        # 同为企业、库成员仍不足以访问受限目录。新知识入模前就应被拒绝，
        # 不能等来源登记后才发现观看者无权，也不能污染原会话的依赖。
        restricted_folder = uuid4()
        async with factory.begin() as session:
            await session.execute(text(
                f'INSERT INTO "{schema}".knowledge_folders (id,space_id,name,restricted) '
                "VALUES (:folder,'00000000-0000-0000-0000-000000000002','受限资料',true)",
            ), {"folder": restricted_folder})
            await session.execute(text(
                f'INSERT INTO "{schema}".knowledge_folder_members (space_id,folder_id,user_id,role) '
                "VALUES ('00000000-0000-0000-0000-000000000002',:folder,:owner,'contributor')",
            ), {"folder": restricted_folder, "owner": owner_id})
            await session.execute(text(
                f'UPDATE "{schema}".enterprise_knowledge_documents SET folder_id=:folder WHERE id=:doc',
            ), {"folder": restricted_folder, "doc": enterprise_document})
        assert not await owner_repo.claim_personal_library_access(**enterprise_scope)
        assert not await owner_repo.has_knowledge_dependencies(enterprise_chat_id)
        async with factory.begin() as session:
            await session.execute(text(
                f'INSERT INTO "{schema}".knowledge_folder_members (space_id,folder_id,user_id,role) '
                "VALUES ('00000000-0000-0000-0000-000000000002',:folder,:viewer,'viewer')",
            ), {"folder": restricted_folder, "viewer": eligible_id})
        assert await owner_repo.claim_personal_library_access(**enterprise_scope)
        assert not (await owner_repo.get_conversation(enterprise_chat_id)).private_library_used
        assert await viewer_repo.knowledge_dependencies_are_authorized(enterprise_chat_id)
        # 候选目录和最终授权检查必须一致：同为企业、知识库成员也不能
        # 自动获得会话实际引用的受限目录/版本权。
        async with factory.begin() as session:
            await session.execute(text(
                f'INSERT INTO "{schema}".enterprise_knowledge_memberships (user_id,role) VALUES (:viewer,\'member\')',
            ), {"viewer": outsider_id})
            await session.execute(text(
                f'INSERT INTO "{schema}".knowledge_space_members (space_id,user_id,role) '
                "VALUES ('00000000-0000-0000-0000-000000000002',:viewer,'viewer')",
            ), {"viewer": outsider_id})
        assert await owner_repo.list_share_candidates(
            conversation_id=enterprise_chat_id, owner_user_id=owner_id,
        ) == []
        async with factory.begin() as session:
            await session.execute(text(
                f'INSERT INTO "{schema}".knowledge_folder_members (space_id,folder_id,user_id,role) '
                "VALUES ('00000000-0000-0000-0000-000000000002',:folder,:viewer,'viewer')",
            ), {"folder": restricted_folder, "viewer": outsider_id})
        assert [person.user_id for person in await owner_repo.list_share_candidates(
            conversation_id=enterprise_chat_id, owner_user_id=owner_id,
        )] == [outsider_id]
        # 选择完成到提交之间收回目录权限，原单人接口仍须末次重验。
        async with factory.begin() as session:
            await session.execute(text(
                f'DELETE FROM "{schema}".knowledge_folder_members '
                "WHERE folder_id=:folder AND user_id=:viewer",
            ), {"folder": restricted_folder, "viewer": outsider_id})
        with pytest.raises(ConversationShareEligibilityError, match="conversation_knowledge_viewer_ineligible"):
            await owner_repo.add_viewer(conversation_id=enterprise_chat_id, user_id=outsider_id, granted_by=owner_id)
        async with factory.begin() as session:
            await session.execute(text(
                f'UPDATE "{schema}".enterprise_knowledge_memberships SET enabled=false WHERE user_id=:viewer',
            ), {"viewer": eligible_id})
        assert not await viewer_repo.knowledge_dependencies_are_authorized(enterprise_chat_id)
        assert not await owner_repo.knowledge_dependencies_are_authorized(enterprise_chat_id, check_audience=True)

        # A different transaction/process may withdraw the source while a reader has stale cached output.
        async with factory.begin() as session:
            await session.execute(text(
                f'UPDATE "{schema}".enterprise_knowledge_documents SET status=\'withdrawn\' WHERE id=:doc',
            ), {"doc": enterprise_document})
        assert not await owner_repo.knowledge_dependencies_are_authorized(conversation_id)
        assert not await owner_repo.knowledge_dependencies_are_authorized(child_conversation_id)
        assert not await owner_repo.knowledge_dependencies_are_authorized(derived_conversation_id)
        assert not await owner_repo.claim_personal_library_access(**link)

        artifacts = PostgresArtifactRepository(schema=schema, session_factory=runtime_session_factory)
        artifact = await artifacts.register(AgentArtifact(
            id=uuid4(), owner_user_id=owner_id, agent_id=agent_id,
            conversation_id=derived_conversation_id, relative_path="artifacts/derived.md",
            original_name="derived.md", media_type="text/markdown", size=4,
            sha256="b" * 64, source_tool="send_file_to_user", status="active",
            created_at=datetime.now(UTC), deleted_at=None,
        ))
        assert not await artifacts.knowledge_authorized(artifact)
        # A maintenance purge can clear the chat relation on the artifact, but
        # must retain the original revoked knowledge and its owner access fence.
        async with factory.begin() as session:
            await session.execute(text(
                f'DELETE FROM "{schema}".conversations WHERE id=:id',
            ), {"id": derived_conversation_id})
        assert await owner_repo.get_conversation(derived_conversation_id) is None
        assert await owner_repo.has_knowledge_dependencies(derived_conversation_id)
        assert not await owner_repo.knowledge_dependencies_are_authorized(derived_conversation_id)
        retained = await artifacts.get(owner_user_id=owner_id, artifact_id=artifact.id)
        assert retained.conversation_id is None
        assert retained.knowledge_source_conversation_id == derived_conversation_id
        assert not await artifacts.knowledge_authorized(retained)
    finally:
        await engine.dispose()
