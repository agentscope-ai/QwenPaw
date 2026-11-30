"""图片只留在对话，文档入库策略不会破坏历史读取。"""

from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from qwenpaw.knowledge_base.file_policy import is_image_document, document_type_sql
from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeService, EnterpriseKnowledgeError
from qwenpaw.personal_library.service import PersonalLibraryService
from tests.unit.personal_library.test_service import InMemoryRepository


@pytest.mark.parametrize("name,mime", [("PHOTO.PNG", "application/octet-stream"), ("pretend.pdf", "image/jpeg; charset=utf-8"), ("drawing.svg", None)])
@pytest.mark.asyncio
async def test_image_delivery_skips_library_without_deleting_source(tmp_path, name, mime):
    source = tmp_path / name
    source.write_bytes(b"original image bytes")
    repository = InMemoryRepository()
    service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
    assert await service.capture_delivery(
        owner_user_id=uuid4(), source_id=uuid4(), source=source,
        filename=name, media_type=mime, source_kind="generated",
        agent_key="writer", conversation_id=uuid4(),
    ) is None
    assert not repository.documents
    assert source.read_bytes() == b"original image bytes"


@pytest.mark.asyncio
async def test_image_upload_rejected_before_storage_or_database(tmp_path):
    service = PersonalLibraryService(repository=InMemoryRepository(), working_dir=tmp_path)
    with pytest.raises(ValueError, match="知识库仅保存文档"):
        await service.save_upload(owner_user_id=uuid4(), filename="photo.png", content=b"image", media_type="image/png")
    enterprise = EnterpriseKnowledgeService(schema="unused", working_dir=tmp_path, session_factory=AsyncMock())
    with pytest.raises(EnterpriseKnowledgeError, match="images_not_supported"):
        await enterprise.upload(uuid4(), filename="photo.PNG", source=None, limit=None)
    enterprise.sessions.assert_not_called()
    assert not list(tmp_path.rglob("*"))


def test_document_type_filters_validate_categories():
    assert not is_image_document("notes.md", "text/markdown")
    assert "pptx" in document_type_sql("presentation")
    assert "!~" in document_type_sql("other")
    with pytest.raises(ValueError, match="invalid_file_type"):
        document_type_sql("arbitrary-sql")
