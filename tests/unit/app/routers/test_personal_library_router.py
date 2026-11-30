# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from io import BytesIO
from uuid import UUID, uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from starlette.requests import Request
from starlette.datastructures import UploadFile

from qwenpaw.access.actor import ActorContext, ActorType
from qwenpaw.identity.models import PlatformRole
from qwenpaw.personal_library.service import PersonalLibraryService
from tests.unit.personal_library.test_service import InMemoryRepository


def _request(user_id: UUID) -> Request:
    request = Request({"type": "http", "headers": []})
    request.state.actor = ActorContext(
        user_id=user_id,
        actor_type=ActorType.USER,
        platform_role=PlatformRole.MEMBER,
        admin_mode=False,
        request_id="personal-library-router-test",
    )
    return request


async def _workspace(_request):
    return SimpleNamespace(agent_id="default")


@pytest.mark.asyncio
async def test_index_routes_are_scoped_and_rebuild_cannot_accept_foreign_ids(monkeypatch, tmp_path):
    from qwenpaw.app.routers import personal_library as router

    owner, other = uuid4(), uuid4()
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)
    monkeypatch.setattr(router, "_get_service", lambda: service)
    monkeypatch.setattr(router, "get_agent_for_request", _workspace)
    doc = await service.create_text(owner_user_id=owner, relative_path="private.md", content="私人旅行计划")
    assert await router.index_status(_request(other)) == []
    with pytest.raises(HTTPException) as denied:
        await router.rebuild_index(_request(other), router.RebuildLibraryIndex(document_ids=[doc.id]))
    assert denied.value.status_code == 404
    result = await router.rebuild_index(_request(owner), router.RebuildLibraryIndex(document_ids=[doc.id]))
    assert result[0]["status"] == "ready"
    assert result[0]["document_id"] == str(doc.id)


@pytest.mark.asyncio
async def test_router_creates_and_reads_own_markdown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from qwenpaw.app.routers import personal_library as router

    user_id = uuid4()
    service = PersonalLibraryService(
        repository=InMemoryRepository(),
        working_dir=tmp_path,
    )
    monkeypatch.setattr(router, "_get_service", lambda: service)
    monkeypatch.setattr(router, "get_agent_for_request", _workspace)

    created = await router.create_text_document(
        request=_request(user_id),
        payload=router.CreateTextDocument(path="notes/hello.md", content="# hello"),
    )
    loaded = await router.read_text_document(
        request=_request(user_id),
        document_id=created.id,
        offset=0,
        limit=65_536,
    )

    assert created.relative_path == "notes/hello.md"
    assert loaded.content == "# hello"


@pytest.mark.asyncio
async def test_router_hides_another_users_document(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from qwenpaw.app.routers import personal_library as router

    owner_id, other_id = uuid4(), uuid4()
    service = PersonalLibraryService(
        repository=InMemoryRepository(),
        working_dir=tmp_path,
    )
    monkeypatch.setattr(router, "_get_service", lambda: service)
    monkeypatch.setattr(router, "get_agent_for_request", _workspace)
    created = await router.create_text_document(
        request=_request(owner_id),
        payload=router.CreateTextDocument(path="private.md", content="owner only"),
    )

    with pytest.raises(HTTPException) as raised:
        await router.read_text_document(
                request=_request(other_id),
                document_id=created.id,
                offset=0,
                limit=65_536,
        )

    assert raised.value.status_code == 404


@pytest.mark.asyncio
async def test_router_downloads_own_binary_and_hides_it_from_other_users(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from qwenpaw.app.routers import personal_library as router

    owner_id, other_id = uuid4(), uuid4()
    service = PersonalLibraryService(
        repository=InMemoryRepository(),
        working_dir=tmp_path,
    )
    monkeypatch.setattr(router, "_get_service", lambda: service)
    monkeypatch.setattr(router, "get_agent_for_request", _workspace)
    document = await service.save_upload(
        owner_user_id=owner_id,
        filename="报告.pdf",
        content=b"%PDF-1.4 test",
        media_type="application/octet-stream",
    )

    response = await router.download_document(
        request=_request(owner_id),
        document_id=document.id,
    )
    assert Path(response.path).read_bytes() == b"%PDF-1.4 test"
    assert response.media_type == "application/pdf"

    with pytest.raises(HTTPException) as raised:
        await router.download_document(
            request=_request(other_id),
            document_id=document.id,
        )
    assert raised.value.status_code == 404


@pytest.mark.asyncio
async def test_router_upload_binds_document_to_authenticated_user(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from qwenpaw.app.routers import personal_library as router

    owner_id, other_id = uuid4(), uuid4()
    service = PersonalLibraryService(
        repository=InMemoryRepository(),
        working_dir=tmp_path,
    )
    monkeypatch.setattr(router, "_get_service", lambda: service)
    monkeypatch.setattr(router, "get_agent_for_request", _workspace)

    created = await router.upload_document(
        request=_request(owner_id),
        file=UploadFile(filename="guide.txt", file=BytesIO(b"owner only")),
    )

    assert created.name == "guide.txt"
    with pytest.raises(HTTPException) as raised:
        await router.read_text_document(
            request=_request(other_id),
            document_id=created.id,
            offset=0,
            limit=65_536,
        )
    assert raised.value.status_code == 404


@pytest.mark.asyncio
async def test_multipart_upload_keeps_bytes_and_rejects_over_limit(monkeypatch, tmp_path):
    from qwenpaw.app.routers import personal_library as router

    owner = uuid4()
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)
    monkeypatch.setattr(router, "_get_service", lambda: service)
    monkeypatch.setattr(router, "get_agent_for_request", _workspace)
    monkeypatch.setattr("qwenpaw.constant.UPLOAD_MAX_SIZE_MB", 1)
    app = FastAPI()

    @app.middleware("http")
    async def identity(request, call_next):
        request.state.actor = _request(owner).state.actor
        return await call_next(request)

    app.include_router(router.router, prefix="/api")
    base = "/api/console/personal-library/documents"
    payload = b"\x00\xa5" * (512 * 1024)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        uploaded = await client.post(
            f"{base}/upload", files={"file": ("图例.bin", payload, "application/octet-stream")},
        )
        assert uploaded.status_code == 201
        record = uploaded.json()
        assert record["name"] == "图例.bin"
        assert record["size"] == len(payload)
        assert record["sha256"] == hashlib.sha256(payload).hexdigest()
        assert (await client.get(f"{base}/{record['id']}/download")).content == payload

        rejected = await client.post(
            f"{base}/upload", files={"file": ("too-big.bin", payload + b"x", "application/octet-stream")},
        )
        assert rejected.status_code == 400
        assert "Maximum is 1 MB" in rejected.json()["detail"]
    assert not list(tmp_path.rglob("too-big.bin"))
    assert not list(tmp_path.rglob(".upload-*.tmp"))


@pytest.mark.asyncio
async def test_stream_limit_without_multipart_size_discards_staging(monkeypatch, tmp_path):
    from qwenpaw.app.routers import personal_library as router

    class BoundedRead(BytesIO):
        def read(self, size=-1):
            assert 0 < size <= 1024 * 1024
            return super().read(size)

    owner = uuid4()
    repository = InMemoryRepository()
    service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
    monkeypatch.setattr(router, "_get_service", lambda: service)
    monkeypatch.setattr(router, "get_agent_for_request", _workspace)
    monkeypatch.setattr("qwenpaw.constant.UPLOAD_MAX_SIZE_MB", 1)

    with pytest.raises(HTTPException) as raised:
        await router.upload_document(
            _request(owner),
            UploadFile(filename="oversize.bin", file=BoundedRead(b"x" * (1024 * 1024 + 1))),
        )
    assert raised.value.status_code == 400
    assert await service.list_page(owner_user_id=owner, agent_key="default") == ([], 0)
    assert not list(tmp_path.rglob("oversize.bin"))
    assert not list(tmp_path.rglob(".upload-*.tmp"))


@pytest.mark.asyncio
@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("source", ["attachment", "runtime_file", "artifact"])
async def test_imports_validate_source_agent_and_use_the_right_destination(
    monkeypatch, tmp_path, scoped, source,
):
    from qwenpaw.app.routers import personal_library as router

    owner = uuid4()
    document = await PersonalLibraryService(
        repository=InMemoryRepository(), working_dir=tmp_path,
    ).create_text(owner_user_id=owner, relative_path="note.md", content="saved")
    import_source = AsyncMock(return_value=document)
    service = SimpleNamespace(**{f"copy_from_{source}": import_source})
    monkeypatch.setattr(router, "_get_service", lambda: service)
    attachments = Mock()
    workspace = SimpleNamespace(
        agent_id="source-agent",
        chat_manager=SimpleNamespace(conversation_repository=attachments),
    )
    require_runtime = AsyncMock(return_value=workspace)
    monkeypatch.setattr(router, "get_agent_for_request", require_runtime)
    request = _request(owner)
    if scoped:
        request.scope["path_params"] = {"agentId": workspace.agent_id}

    if source == "attachment":
        attachment_id = uuid4()
        payload = router.AttachmentImport(attachment_id=attachment_id, destination_path="note.md")
        await router.import_attachment(request, payload)
        attachments.with_user.assert_called_once_with(owner)
        source_fields = {
            "attachment_id": attachment_id,
            "attachment_repository": attachments.with_user.return_value,
            "agent_key": workspace.agent_id,
        }
    else:
        payload = router.RuntimeFileImport(source_path="outputs/note.md", destination_path="note.md")
        await getattr(router, f"import_{source}")(request, payload)
        source_fields = {"source_path": "outputs/note.md", "agent_id": workspace.agent_id}

    require_runtime.assert_awaited_once_with(request)
    import_source.assert_awaited_once_with(
        owner_user_id=owner, destination_path="note.md", overwrite=False,
        owner_wide=not scoped, **source_fields,
    )


@pytest.mark.asyncio
async def test_cancelled_upload_keeps_committed_document(tmp_path):
    entered = asyncio.Event()
    resume = asyncio.Event()

    class DelayedRepository(InMemoryRepository):
        async def save_document(self, document):
            entered.set()
            await resume.wait()
            return await super().save_document(document)

    owner = uuid4()
    service = PersonalLibraryService(repository=DelayedRepository(), working_dir=tmp_path)
    upload = asyncio.create_task(service.save_upload(
        owner_user_id=owner, filename="committed.txt", content=BytesIO(b"committed bytes"),
        media_type="text/plain",
    ))
    await asyncio.wait_for(entered.wait(), timeout=5)
    upload.cancel()
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await upload

    documents, total = await service.list_page(owner_user_id=owner, agent_key="default")
    assert total == 1
    [document] = documents
    _, path, _ = await service.resolve_owned_download(owner_user_id=owner, document_id=document.id)
    assert path.read_bytes() == b"committed bytes"
