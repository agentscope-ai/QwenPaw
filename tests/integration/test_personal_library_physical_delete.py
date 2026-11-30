# -*- coding: utf-8 -*-
"""普通运行角色下验证知识删除全链路及重启后清理授权。"""

from dataclasses import replace
from datetime import UTC, datetime
import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from qwenpaw.knowledge_base.legacy_catalog import KnowledgeVersionUnavailable
from qwenpaw.knowledge_base.legacy_storage import _object_path
from qwenpaw.knowledge_base.sharing import KnowledgeSharing
from qwenpaw.personal_library.service import (
    PersonalLibraryNotFound,
    PersonalLibraryService,
)
from qwenpaw.personal_library.models import PersonalLibraryDocument
from qwenpaw.persistence.database import set_request_user

from test_knowledge_object_purge import purge_environment as _purge_environment

purge_environment = _purge_environment


def service_for(repository, tmp_path):
    return PersonalLibraryService(repository=repository, working_dir=tmp_path)


def object_path(tmp_path, document):
    return _object_path(
        tmp_path,
        document.owner_user_id,
        document.sha256,
        document.size,
        create=False,
    )


async def upload(service, owner, name, payload=b"uploaded document"):
    return await service.save_upload(
        owner_user_id=owner,
        filename=name,
        content=payload,
        media_type="text/markdown",
        agent_key=None,
    )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_service_delete_removes_working_copy_all_versions_and_index(
    purge_environment,
    tmp_path,
):
    owner, other, repository, _, _, sessions, schema = purge_environment
    service = service_for(repository, tmp_path)
    first = await upload(service, owner, "report.md", b"first version")
    second = await service.create_text(
        owner_user_id=owner,
        relative_path=first.relative_path,
        content="second version",
        overwrite=True,
        agent_key=None,
    )
    assert first.id == second.id
    first_object, second_object = object_path(tmp_path, first), object_path(
        tmp_path, second
    )
    working = service._resolve(owner, second.agent_id, second.relative_path)
    assert (
        first_object.is_file()
        and second_object.is_file()
        and working.is_file()
    )
    service._refresh_search_index(second, second_object)
    store = service._index_store(owner, second.agent_id)
    assert store.load(str(second.id)).content == "second version"
    legacy_index = service._search_index_path(
        owner, second.agent_id, second.id
    )
    legacy_index.parent.mkdir(exist_ok=True)
    legacy_index.write_text('{"content":"second version"}', encoding="utf-8")

    sharing = KnowledgeSharing(
        repository._schema, working_dir=tmp_path, session_factory=sessions
    )
    share = await sharing.grant(owner, second.id, other, allow_download=True)
    assert (await sharing.read(other, share["version_id"]))[
        "content"
    ] == "second version"

    result = await service.delete(
        owner_user_id=owner,
        document_id=second.id,
        agent_key=None,
        expected_updated_at=second.updated_at,
    )

    assert result == {"deleted": True, "cleanup_pending": False}
    assert not working.exists()
    assert not first_object.exists() and not second_object.exists()
    assert not legacy_index.exists()
    assert store.load(str(second.id)) is None
    assert store.is_retired(str(second.id))
    assert not service._deletions.pending()
    assert not await sharing.received(other)
    with pytest.raises(KnowledgeVersionUnavailable, match="access_denied"):
        await sharing.read(other, share["version_id"])
    with pytest.raises(PersonalLibraryNotFound):
        await service.resolve_download(
            owner_user_id=owner, document_id=second.id
        )
    async with sessions() as db:
        await set_request_user(db, owner)
        assert (
            await db.execute(
                text(
                    "SELECT status FROM "
                    f"{schema}.knowledge_legacy_library_mappings "
                    "WHERE legacy_id=:id",
                ),
                {"id": second.id},
            )
        ).scalar_one() == "deleted"
        assert (
            await db.execute(
                text(
                    f"SELECT count(*) FROM {schema}.knowledge_versions "
                    "WHERE document_id=:id",
                ),
                {"id": second.id},
            )
        ).scalar_one() == 2
        assert (
            await db.execute(
                text(
                    f"SELECT count(*) FROM {schema}.knowledge_personal_shares "
                    "WHERE document_id=:id",
                ),
                {"id": second.id},
            )
        ).scalar_one() == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_shared_object_reclaimed_after_last_live_document(
    purge_environment,
    tmp_path,
):
    owner, _, repository, *_ = purge_environment
    service = service_for(repository, tmp_path)
    first = await upload(service, owner, "first.md", b"shared content")
    second = await upload(service, owner, "second.md", b"shared content")
    shared = object_path(tmp_path, first)
    assert shared == object_path(tmp_path, second)

    assert not (
        await service.delete(
            owner_user_id=owner,
            document_id=first.id,
            agent_key=None,
            expected_updated_at=first.updated_at,
        )
    )["cleanup_pending"]
    assert shared.read_bytes() == b"shared content"
    assert (
        await service.read_owned_text(
            owner_user_id=owner,
            document_id=second.id,
        )
    ).content == "shared content"
    assert not service._resolve(
        owner, first.agent_id, first.relative_path
    ).exists()

    assert not (
        await service.delete(
            owner_user_id=owner,
            document_id=second.id,
            agent_key=None,
            expected_updated_at=second.updated_at,
        )
    )["cleanup_pending"]
    assert not shared.exists()
    assert not service._resolve(
        owner, second.agent_id, second.relative_path
    ).exists()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_restart_retries_failed_cleanup_without_restoring_access(
    purge_environment,
    tmp_path,
    monkeypatch,
):
    owner, other, repository, _, _, sessions, _ = purge_environment
    service = service_for(repository, tmp_path)
    document = await upload(service, owner, "busy.md")
    working = service._resolve(
        owner, document.agent_id, document.relative_path
    )
    snapshot = object_path(tmp_path, document)
    sharing = KnowledgeSharing(
        repository._schema, working_dir=tmp_path, session_factory=sessions
    )
    share = await sharing.grant(owner, document.id, other)
    real_unlink = Path.unlink

    def busy(path, *args, **kwargs):
        if path == working:
            raise PermissionError("temporary file busy")
        return real_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", busy)
        result = await service.delete(
            owner_user_id=owner,
            document_id=document.id,
            agent_key=None,
            expected_updated_at=document.updated_at,
        )
    assert result == {"deleted": True, "cleanup_pending": True}
    assert working.exists() and snapshot.exists()
    assert service._deletions.pending() == [(owner, document.id)]
    assert (
        await repository.get_owned_document(
            owner_user_id=owner, document_id=document.id
        )
        is None
    )
    with pytest.raises(KnowledgeVersionUnavailable, match="access_denied"):
        await sharing.read(other, share["version_id"])

    restarted = service_for(repository, tmp_path)
    await restarted.retry_deletions()
    assert not working.exists() and not snapshot.exists()
    assert not restarted._deletions.pending()
    assert (
        await repository.get_owned_document(
            owner_user_id=owner, document_id=document.id
        )
        is None
    )
    assert not await sharing.received(other)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_pending_file_needs_database_tombstone_to_delete_knowledge(
    purge_environment,
    tmp_path,
):
    owner, _, repository, *_ = purge_environment
    service = service_for(repository, tmp_path)
    document = await upload(service, owner, "still-active.md")
    working = service._resolve(
        owner, document.agent_id, document.relative_path
    )
    snapshot = object_path(tmp_path, document)
    service._deletions.save(document)
    restarted = service_for(repository, tmp_path)

    await restarted.retry_deletions()

    assert working.read_bytes() == b"uploaded document"
    assert snapshot.read_bytes() == b"uploaded document"
    assert (
        await repository.get_owned_document(
            owner_user_id=owner, document_id=document.id
        )
        is not None
    )
    assert not restarted._index_store(owner, document.agent_id).is_retired(
        str(document.id)
    )


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("tamper", ["owner", "path", "sha"])
async def test_pending_manifest_must_match_retired_database_identity(
    purge_environment,
    tmp_path,
    tamper,
):
    owner, other, repository, *_ = purge_environment
    service = service_for(repository, tmp_path)
    deleted = await upload(service, owner, "deleted.md", b"retired original")
    victim = await upload(
        service,
        other if tamper == "owner" else owner,
        "victim.md",
        b"retired original",
    )
    assert await repository.delete_document(
        owner_user_id=owner,
        document_id=deleted.id,
        agent_id=deleted.agent_id,
    )
    original = service._resolve(owner, deleted.agent_id, deleted.relative_path)
    victim_path = service._resolve(
        victim.owner_user_id, victim.agent_id, victim.relative_path
    )
    if tamper == "owner":
        fake = replace(
            deleted,
            owner_user_id=other,
            relative_path=victim.relative_path,
            name=victim.name,
        )
    elif tamper == "path":
        fake = replace(
            deleted, relative_path=victim.relative_path, name=victim.name
        )
    else:
        fake = replace(deleted, sha256="0" * 64)
    service._deletions.save(fake)

    await service_for(repository, tmp_path).retry_deletions()

    assert original.read_bytes() == b"retired original"
    assert victim_path.read_bytes() == b"retired original"
    assert object_path(tmp_path, deleted).is_file()
    assert not service._index_store(
        fake.owner_user_id, fake.agent_id
    ).is_retired(str(fake.id))
    assert (
        await repository.get_owned_document(
            owner_user_id=victim.owner_user_id, document_id=victim.id
        )
        is not None
    )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_legacy_flat_artifact_alias_kept_until_last_document_deleted(
    purge_environment,
    tmp_path,
):
    owner, _, repository, *_ = purge_environment
    service = service_for(repository, tmp_path)
    payload = b"legacy flat bytes"
    flat = tmp_path / "user_libraries" / str(owner) / "产物" / "history.md"
    flat.parent.mkdir(parents=True)
    flat.write_bytes(payload)
    now = datetime.now(UTC)
    first = PersonalLibraryDocument(
        id=uuid4(),
        owner_user_id=owner,
        agent_id=uuid4(),
        relative_path="artifacts/history.md",
        name="history.md",
        media_type="text/markdown",
        size=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        created_at=now,
        updated_at=now,
        source_kind="uploaded",
    )
    second = replace(
        first, id=uuid4(), agent_id=uuid4(), relative_path="产物/history.md"
    )
    first = await repository.save_document(first)
    second = await repository.save_document(second)

    assert not (
        await service.delete(
            owner_user_id=owner,
            document_id=first.id,
            agent_key=None,
            expected_updated_at=first.updated_at,
        )
    )["cleanup_pending"]
    assert flat.read_bytes() == payload
    assert object_path(tmp_path, first).is_file()
    assert (
        await service.read_owned_text(
            owner_user_id=owner,
            document_id=second.id,
        )
    ).content == payload.decode()

    assert not (
        await service.delete(
            owner_user_id=owner,
            document_id=second.id,
            agent_key=None,
            expected_updated_at=second.updated_at,
        )
    )["cleanup_pending"]
    assert not flat.exists()
    assert not object_path(tmp_path, second).exists()
