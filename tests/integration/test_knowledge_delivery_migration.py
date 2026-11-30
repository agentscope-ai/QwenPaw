# -*- coding: utf-8 -*-
"""核对真实 PostgreSQL 中可信附件和已发送交付的迁移边界。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.knowledge_base.delivery_catalog import DeliveryCatalog
from qwenpaw.personal_library.models import PERSONAL_LIBRARY_SCOPE
from qwenpaw.personal_library.repository import (
    PostgresPersonalLibraryRepository,
)

from test_migrations import _alembic_config


@pytest.mark.asyncio
@pytest.mark.integration
async def test_delivery_migration_accepts_only_verified_owned_deliveries(
    postgres_test_schema, tmp_path
):
    await asyncio.to_thread(
        command.upgrade, _alembic_config(postgres_test_schema), "head"
    )
    engine = create_async_engine(
        postgres_test_schema.async_url(), poolclass=NullPool
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    schema = f'"{postgres_test_schema.name}"'
    owner, other = uuid4(), uuid4()
    key = "migration-fixture-agent"
    agent, conversation, message = agent_database_id(key), uuid4(), uuid4()
    root = tmp_path / "user_workspaces" / str(owner) / key
    saved, sent, unsent, ambiguous, broken, lost = (uuid4() for _ in range(6))
    delivered, collector = uuid4(), uuid4()
    body = "可校验的文件内容".encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()
    files = {
        saved: root / "documents" / "已保存.md",
        sent: root / "media" / "已发送.md",
        unsent: root / "media" / "仅绑定会话.md",
        ambiguous: root / "media" / "旧路径指纹.md",
        broken: root / "documents" / "文件错误.md",
        lost: root / "documents" / "找不到.md",
        delivered: root / "artifacts" / ".registered" / "sent" / "明确交付.md",
        collector: root / "artifacts" / str(conversation) / "中间文件.md",
    }
    for identifier, path in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if identifier != lost:
            path.write_bytes(body)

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
            await session.execute(
                text(
                    f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO qwenpaw_runtime",
                )
            )
            await session.execute(
                text(
                    f"GRANT UPDATE ON {schema}.attachments TO qwenpaw_runtime",
                )
            )
            for user in (owner, other):
                await session.execute(
                    text(
                        f"INSERT INTO {schema}.users (id,username,password_hash,platform_role,status) "
                        "VALUES (:id,:username,'hash','member','active')",
                    ),
                    {"id": user, "username": str(user)},
                )
            await session.execute(
                text(
                    f"INSERT INTO {schema}.agents "
                    "(id,owner_user_id,name,status,visibility,default_model_mode,draft_workspace_key) "
                    "VALUES (:id,:owner,'Agent','active','private','inherited',:key)",
                ),
                {"id": agent, "owner": owner, "key": key},
            )
            await session.execute(
                text(
                    f"INSERT INTO {schema}.conversations (id,agent_id,owner_user_id,title,status) "
                    "VALUES (:id,:agent,:owner,'Chat','active')",
                ),
                {"id": conversation, "agent": agent, "owner": owner},
            )
            await session.execute(
                text(
                    f"INSERT INTO {schema}.messages (id,conversation_id,sequence,role,message_type,content,status,created_by) "
                    "VALUES (:id,:chat,1,'user','message',CAST(:content AS jsonb),'completed',:owner)",
                ),
                {
                    "id": message,
                    "chat": conversation,
                    "owner": owner,
                    "content": json.dumps(
                        {
                            "content": [
                                {
                                    "type": "file",
                                    "attachment_id": str(identifier),
                                }
                                for identifier in (sent, ambiguous)
                            ]
                        }
                    ),
                },
            )
            for identifier in (saved, sent, unsent, ambiguous, broken, lost):
                path = files[identifier]
                is_saved = identifier in (saved, broken, lost)
                expected = digest
                if identifier == broken:
                    expected = "f" * 64
                elif identifier == ambiguous:
                    expected = hashlib.sha256(
                        str(path).encode("utf-8")
                    ).hexdigest()
                await session.execute(
                    text(
                        f"INSERT INTO {schema}.attachments "
                        "(id,agent_id,owner_user_id,conversation_id,message_id,storage_key,original_name,media_type,size,content_hash,"
                        "lifecycle,saved_path,saved_at) VALUES "
                        "(:id,:agent,:owner,:chat,:message,:path,:name,'text/markdown',:size,:digest,:lifecycle,"
                        ":saved_path,CASE WHEN :lifecycle='saved' THEN now() ELSE NULL END)",
                    ),
                    {
                        "id": identifier,
                        "agent": agent,
                        "owner": owner,
                        "chat": conversation,
                        "message": None if is_saved else message,
                        "path": str(path),
                        "name": path.name,
                        "size": 0 if identifier == ambiguous else len(body),
                        "digest": f"sha256:{expected}",
                        "lifecycle": "saved" if is_saved else "temporary",
                        "saved_path": path.name if is_saved else None,
                    },
                )
            for identifier, source in (
                (delivered, "send_file_to_user"),
                (collector, "session_artifact_collector"),
            ):
                path = files[identifier]
                await session.execute(
                    text(
                        f"INSERT INTO {schema}.user_agent_artifacts (id,agent_id,owner_user_id,conversation_id,relative_path,"
                        "original_name,media_type,size,sha256,source_tool,status) VALUES "
                        "(:id,:agent,:owner,:chat,:path,:name,'text/markdown',:size,:digest,:source,'active')",
                    ),
                    {
                        "id": identifier,
                        "agent": agent,
                        "owner": owner,
                        "chat": conversation,
                        "path": path.relative_to(root).as_posix(),
                        "name": path.name,
                        "size": len(body),
                        "digest": digest,
                        "source": source,
                    },
                )

        catalog = DeliveryCatalog(
            schema=postgres_test_schema.name,
            working_dir=tmp_path,
            session_factory=runtime_sessions,
        )
        attachment_page = await catalog.process(
            kind="attachments", owner_user_id=owner, limit=3
        )
        next_page = await catalog.process(
            kind="attachments",
            owner_user_id=owner,
            after_id=attachment_page.next_after_id,
        )
        assert {
            row.source_id: row.status
            for row in (*attachment_page.results, *next_page.results)
        } == {
            saved: "ready",
            sent: "ready",
            unsent: "needs_review",
            ambiguous: "legacy_fingerprint",
            broken: "mismatch",
            lost: "missing",
        }
        assert not (tmp_path / "user_libraries").exists()
        assert not (
            await catalog.process(kind="attachments", owner_user_id=other)
        ).results
        attachments = await catalog.process(
            kind="attachments", owner_user_id=owner, apply=True
        )
        artifacts = await catalog.process(
            kind="artifacts", owner_user_id=owner, apply=True
        )
        expected = {
            row.source_id: row.document_id
            for row in (*attachments.results, *artifacts.results)
            if row.status == "mapped"
        }
        assert set(expected) == {saved, sent, delivered}
        assert (
            next(
                row for row in artifacts.results if row.source_id == collector
            ).status
            == "needs_review"
        )
        retried = await catalog.process(
            kind="attachments", owner_user_id=owner, apply=True
        )
        assert {
            row.source_id: row.document_id
            for row in retried.results
            if row.status == "mapped"
        } == {saved: expected[saved], sent: expected[sent]}
        library = PostgresPersonalLibraryRepository(
            schema=postgres_test_schema.name,
            session_factory=runtime_sessions,
            working_dir=tmp_path,
        )
        documents = await library.list_documents(
            owner_user_id=owner, agent_id=None
        )
        assert len(documents) == 3
        assert {document.source_kind for document in documents} == {
            "uploaded",
            "generated",
        }
        assert all(document.source_agent_key == key for document in documents)
        assert (
            files[saved].read_bytes()
            == files[sent].read_bytes()
            == files[delivered].read_bytes()
            == body
        )
        snapshots = [
            await library.get_version_snapshot(
                owner_user_id=owner, document_id=doc.id
            )
            for doc in documents
        ]
        assert (
            len({snapshot.path for snapshot in snapshots}) == 1
        )  # 本人同字节原件共用对象

        assert await library.delete_document(
            owner_user_id=owner,
            agent_id=PERSONAL_LIBRARY_SCOPE,
            document_id=expected[sent],
        )
        retried = await catalog.process(
            kind="attachments", owner_user_id=owner, apply=True
        )
        assert (
            next(
                row for row in retried.results if row.source_id == sent
            ).status
            == "deleted"
        )
        assert (
            len(
                await library.list_documents(
                    owner_user_id=owner, agent_id=None
                )
            )
            == 2
        )
    finally:
        await engine.dispose()
