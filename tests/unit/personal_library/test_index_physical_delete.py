# -*- coding: utf-8 -*-
"""删除回收派生空间，且迟到的解析任务不能复活已删除索引。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from uuid import uuid4

import pytest

from qwenpaw.personal_library.derived_index import LibraryIndexStore
from qwenpaw.personal_library.search_index import INDEX_VERSION, build_search_index
from qwenpaw.personal_library.service import PersonalLibraryService
from tests.unit.personal_library.test_service import InMemoryRepository


def save_index(store, document, content):
    index = build_search_index(
        document_id=str(document.id), sha256=document.sha256,
        filename=document.name, content=content,
    )
    return store.save(
        document, version=INDEX_VERSION, size=document.size, mtime_ns=1,
        status="ready", index=index,
    )


@pytest.mark.asyncio
async def test_retire_reclaims_disk_and_preserves_other_document_and_owner(tmp_path):
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)
    owner = uuid4()
    deleted = await service.create_text(
        owner_user_id=owner, relative_path="large.md", content="原件",
    )
    kept = await service.create_text(
        owner_user_id=owner, relative_path="kept.md", content="保留资料",
    )
    store = LibraryIndexStore(tmp_path, owner, deleted.agent_id)
    other = LibraryIndexStore(tmp_path, uuid4(), deleted.agent_id)
    other_document = replace(deleted, owner_user_id=uuid4())
    save_index(store, deleted, "large-text " * 300_000)
    save_index(other, other_document, "其他用户相同 ID")
    before = store.path.stat().st_size
    other_before = other.path.read_bytes()

    store.retire(str(deleted.id))

    assert store.path.stat().st_size < before / 4
    assert store.load(str(deleted.id)) is None
    assert store.load(str(kept.id)).content == "保留资料"
    assert other.path.read_bytes() == other_before
    assert other.load(str(deleted.id)).content == "其他用户相同 ID"
    with store.connection() as conn:
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
    store.retire(str(deleted.id))  # 重试幂等。


@pytest.mark.asyncio
async def test_late_save_is_rejected_after_retirement(tmp_path, monkeypatch):
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)
    document = await service.create_text(
        owner_user_id=uuid4(), relative_path="late.md", content="迟到的正文",
    )
    store = LibraryIndexStore(tmp_path, document.owner_user_id, document.agent_id)
    other_instance = LibraryIndexStore(tmp_path, document.owner_user_id, document.agent_id)
    entered, resume = Event(), Event()

    def delayed_postings(_text):
        entered.set()
        assert resume.wait(5)
        return {"迟到"}

    monkeypatch.setattr(
        "qwenpaw.personal_library.derived_index._document_postings", delayed_postings,
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(save_index, other_instance, document, "迟到的正文")
        assert entered.wait(5)
        try:
            store.retire(str(document.id))
        finally:
            resume.set()
        assert pending.result(timeout=5) is False
    assert other_instance.load(str(document.id)) is None
    assert not other_instance.candidates(["迟到"])


@pytest.mark.asyncio
async def test_service_removes_legacy_json_and_skips_stale_parse(tmp_path, monkeypatch):
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)
    document = await service.create_text(
        owner_user_id=uuid4(), relative_path="legacy.md", content="可读原件",
    )
    _, original, _ = await service.resolve_download(
        owner_user_id=document.owner_user_id, document_id=document.id,
    )
    legacy = service._search_index_path(document.owner_user_id, document.agent_id, document.id)
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_text('{"content":"旧正文"}', encoding="utf-8")
    assert service._delete_index(document, strict=True)
    assert not legacy.exists()

    def unexpected_parse(*_args, **_kwargs):
        raise AssertionError("删除后的旧任务不能再解析正文")

    monkeypatch.setattr(
        "qwenpaw.personal_library.service.extract_searchable_text", unexpected_parse,
    )
    assert service._refresh_search_index(document, original) is None
    assert original.read_text(encoding="utf-8") == "可读原件"


@pytest.mark.asyncio
async def test_retirement_survives_store_reopen_and_corruption_repair(tmp_path):
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)
    document = await service.create_text(
        owner_user_id=uuid4(), relative_path="removed.md", content="已经删除",
    )
    store = LibraryIndexStore(tmp_path, document.owner_user_id, document.agent_id)
    store.retire(str(document.id))
    store.path.write_bytes(b"corrupted derived index")
    reopened = LibraryIndexStore(tmp_path, document.owner_user_id, document.agent_id)
    reopened.repair()
    assert reopened.is_retired(str(document.id))
    assert save_index(reopened, document, "旧任务重试") is False
    assert reopened.load(str(document.id)) is None


@pytest.mark.asyncio
async def test_index_cleanup_failure_is_reported_in_strict_mode(tmp_path, monkeypatch):
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)
    document = await service.create_text(
        owner_user_id=uuid4(), relative_path="busy.md", content="占用文件",
    )

    def fail(*_args):
        raise PermissionError("index is busy")

    monkeypatch.setattr(LibraryIndexStore, "retire", fail)
    with pytest.raises(PermissionError, match="index is busy"):
        service._delete_index(document, strict=True)
    assert service._delete_index(document) is False
