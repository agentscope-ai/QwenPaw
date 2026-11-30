# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.app.chats.repo.conversation import AttachmentRecord
from qwenpaw.personal_library.service import PersonalLibrarySourceDenied, PersonalLibraryService
from tests.unit.personal_library.test_service import InMemoryRepository


@pytest.mark.asyncio
async def test_capture_delivery_is_idempotent_and_rejects_changed_bytes(tmp_path):
    owner, source_id, chat = uuid4(), uuid4(), uuid4()
    source = tmp_path / "交付.md"
    source.write_text("交付正文", encoding="utf-8")
    repository = InMemoryRepository()
    service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
    options = dict(
        owner_user_id=owner, source_id=source_id, source=source,
        filename=source.name, media_type="text/markdown", source_kind="generated",
        agent_key="writer", conversation_id=chat,
        expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        expected_size=source.stat().st_size,
    )
    first, second = await asyncio.gather(
        service.capture_delivery(**options), service.capture_delivery(**options),
    )
    assert first.id == second.id
    assert len(repository.documents) == 1
    assert first.source_kind == "generated"
    assert first.source_conversation_id == chat
    assert first.source_agent_key == "writer"
    assert source.read_text(encoding="utf-8") == "交付正文"

    with pytest.raises(PersonalLibrarySourceDenied, match="knowledge_source_changed"):
        await service.capture_delivery(**{
            **options, "source_id": uuid4(), "expected_sha256": "0" * 64,
        })
    assert len(repository.documents) == 1
    assert not list((tmp_path / "user_libraries").rglob(".upload-*.tmp"))


class AttachmentRepository:
    def __init__(self, record: AttachmentRecord | None) -> None:
        self.record = record

    async def get_attachment(self, *, attachment_id, owner_user_id):
        if (
            self.record is not None
            and self.record.id == attachment_id
            and self.record.owner_user_id == owner_user_id
        ):
            return self.record
        return None


@pytest.mark.asyncio
async def test_copy_attachment_preserves_source_and_sets_library_metadata(tmp_path: Path) -> None:
    owner_id = uuid4()
    source = tmp_path / "user_workspaces" / str(owner_id) / "default" / "media" / "source.pdf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"original attachment")
    attachment = AttachmentRecord(
        id=uuid4(), agent_id=agent_database_id("default"), owner_user_id=owner_id,
        storage_key=str(source), original_name="source.pdf", media_type="application/pdf",
        size=source.stat().st_size, content_hash="hash", created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
    )
    service = PersonalLibraryService(
        repository=InMemoryRepository(), attachment_repository=AttachmentRepository(attachment), working_dir=tmp_path,
    )

    document = await service.copy_from_attachment(
        owner_user_id=owner_id, attachment_id=attachment.id, destination_path="references/source.pdf",
    )

    assert source.read_bytes() == b"original attachment"
    assert document.relative_path == "references/source.pdf"
    assert (tmp_path / "user_libraries" / str(owner_id) / str(agent_database_id("default")) / "references" / "source.pdf").read_bytes() == source.read_bytes()


@pytest.mark.asyncio
async def test_copy_runtime_file_rejects_path_outside_current_users_runtime_root(tmp_path: Path) -> None:
    owner_id, other_id = uuid4(), uuid4()
    other_file = tmp_path / "user_workspaces" / str(other_id) / "default" / "private.md"
    other_file.parent.mkdir(parents=True)
    other_file.write_text("private", encoding="utf-8")
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)

    with pytest.raises(PersonalLibrarySourceDenied):
        await service.copy_from_runtime_file(
            owner_user_id=owner_id, agent_id="default", source_path="../" + str(other_file), destination_path="stolen.md",
        )


@pytest.mark.asyncio
async def test_copy_runtime_file_preserves_current_users_source(tmp_path: Path) -> None:
    owner_id = uuid4()
    source = tmp_path / "user_workspaces" / str(owner_id) / "default" / "notes" / "source.md"
    source.parent.mkdir(parents=True)
    source.write_text("owned runtime file", encoding="utf-8")
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)

    document = await service.copy_from_runtime_file(
        owner_user_id=owner_id, agent_id="default", source_path="notes/source.md", destination_path="references/source.md",
    )

    assert source.read_text(encoding="utf-8") == "owned runtime file"
    assert document.relative_path == "references/source.md"


@pytest.mark.asyncio
async def test_copy_artifact_only_accepts_artifacts_subtree(tmp_path: Path) -> None:
    owner_id = uuid4()
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)
    runtime = tmp_path / "user_workspaces" / str(owner_id) / "default"
    (runtime / "output.md").parent.mkdir(parents=True)
    (runtime / "output.md").write_text("not an artifact", encoding="utf-8")

    with pytest.raises(PersonalLibrarySourceDenied):
        await service.copy_from_artifact(
            owner_user_id=owner_id, agent_id="default", source_path="output.md", destination_path="output.md",
        )


@pytest.mark.asyncio
async def test_artifact_import_streams_and_failed_overwrite_retains_original(tmp_path, monkeypatch):
    class FailingRepository(InMemoryRepository):
        should_fail = False

        async def save_document(self, document):
            if self.should_fail:
                raise RuntimeError("test persistence failure")
            return await super().save_document(document)

    owner = uuid4()
    source = tmp_path / "user_workspaces" / str(owner) / "default" / "artifacts" / "result.bin"
    source.parent.mkdir(parents=True)
    original = b"\xaa\x00\x55" * (1024 * 1024)
    source.write_bytes(original)
    read_bytes = Path.read_bytes

    def read_bytes_without_materializing_source(path):
        assert path != source, "import must use a bounded read"
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes_without_materializing_source)
    repository = FailingRepository()
    service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
    imported = await service.copy_from_artifact(
        owner_user_id=owner, agent_id="default", source_path="artifacts/result.bin",
        destination_path="reports/result.bin",
    )
    assert imported.size == len(original)
    assert imported.sha256 == hashlib.sha256(original).hexdigest()

    repository.should_fail = True
    source.write_bytes(b"new generation")
    with pytest.raises(RuntimeError, match="test persistence failure"):
        await service.copy_from_artifact(
            owner_user_id=owner, agent_id="default", source_path="artifacts/result.bin",
            destination_path="reports/result.bin", overwrite=True,
        )

    record, destination, _ = await service.resolve_owned_download(owner_user_id=owner, document_id=imported.id)
    assert record.sha256 == imported.sha256
    assert destination.read_bytes() == original
    assert read_bytes(source) == b"new generation"
    assert sorted(path.name for path in destination.parent.iterdir()) == [destination.name]
