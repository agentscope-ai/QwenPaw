"""多用户交付在实际消息序列化后保留稳定产物引用及失败边界。"""
from types import SimpleNamespace
from urllib.parse import quote
from uuid import UUID

import pytest
from agentscope.message import Msg, ToolResultBlock, ToolResultState

from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.agents.tools.send_file import send_file_to_user
from qwenpaw.artifacts.service import ArtifactNotFound, ArtifactService
from qwenpaw.config.context import (
    set_current_project_dir,
    set_current_request_context,
    set_current_workspace_dir,
)


@pytest.fixture
def private_delivery_context(monkeypatch):
    scope = {
        "user_id": "11111111-1111-4111-8111-111111111111",
        "agent_id": "report-agent",
        "conversation_id": "22222222-2222-4222-8222-222222222222",
    }
    from unittest.mock import AsyncMock
    from qwenpaw.personal_library.service import PersonalLibraryService

    monkeypatch.setattr(PersonalLibraryService, "capture_delivery", AsyncMock(return_value=None))
    monkeypatch.setattr("qwenpaw.identity.runtime.is_multi_user_enabled", lambda: True)
    set_current_project_dir(None)
    set_current_workspace_dir(None)
    set_current_request_context(scope)
    try:
        yield scope
    finally:
        set_current_project_dir(None)
        set_current_workspace_dir(None)
        set_current_request_context(None)


def write_generated_file(path):
    if path.suffix == ".pdf":
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        with path.open("wb") as stream:
            writer.write(stream)
    elif path.suffix == ".png":
        from PIL import Image

        Image.new("RGB", (2, 2), "white").save(path)
    else:
        path.write_text("交付给当前用户的说明文档", encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["防水简报.pdf", "产品宣传图.png", "交付说明.txt"])
@pytest.mark.parametrize("old_system", ["windows", "linux"])
async def test_serialized_private_delivery_keeps_stable_id_after_moving_runtime(
    tmp_path, monkeypatch, private_delivery_context, name, old_system,
):
    import json
    from unittest.mock import AsyncMock

    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history
    from qwenpaw.app.chats.utils import agentscope_msg_to_message

    scope = private_delivery_context
    source = tmp_path / name
    write_generated_file(source)
    archive = tmp_path / "artifacts" / ".registered" / "content-snapshot" / name
    archive.parent.mkdir(parents=True)
    archive.write_bytes(source.read_bytes())
    record = SimpleNamespace(
        id=UUID("33333333-3333-4333-8333-333333333333"),
        owner_user_id=UUID(scope["user_id"]),
        agent_id=agent_database_id(scope["agent_id"]),
        conversation_id=UUID(scope["conversation_id"]),
        relative_path=f"artifacts/.registered/content-snapshot/{name}",
        original_name=name, status="active",
    )
    publish = AsyncMock(return_value=record)
    download = AsyncMock(return_value=(record, archive))
    monkeypatch.setattr(ArtifactService, "publish", publish)
    monkeypatch.setattr(ArtifactService, "download_path", download)
    set_current_project_dir(tmp_path)

    result = await send_file_to_user(str(source))

    assert result.state == ToolResultState.SUCCESS
    publish.assert_awaited_once_with(
        owner_user_id=UUID(scope["user_id"]), agent_key=scope["agent_id"],
        source=source, conversation_id=UUID(scope["conversation_id"]),
        trusted_source_roots=(tmp_path,),
    )
    download.assert_awaited_once_with(
        owner_user_id=UUID(scope["user_id"]), agent_key=scope["agent_id"],
        artifact_id=record.id,
    )
    expected = f"/api/console/artifacts/{record.id}/download"
    assert result.content[0].name == name
    assert str(result.content[0].source.url) == archive.as_uri()
    assert f"Download link: {expected}\n" in result.content[1].text
    assert "?token=" not in result.content[1].text

    # 使用实际 AgentScope 消息模型序列化；不能用手写前端 output 代替交付事实。
    outcome = ToolResultBlock(
        id="delivered-file-call", name="send_file_to_user",
        state=result.state, output=result.content,
    )
    stored = Msg(name="assistant", role="assistant", content=[outcome])
    restored = Msg.model_validate_json(stored.model_dump_json())
    messages = agentscope_msg_to_message([restored])
    blocks = json.loads(messages[0].content[0].data["output"])
    assert blocks[0]["name"] == name
    assert expected in blocks[1]["text"]

    # 搬迁后原始 DataBlock 仍保存旧机器地址，稳定交付 ID 不应随目录丢失。
    old_root = "file:///C:/old-runtime" if old_system == "windows" else "file:///srv/old-runtime"
    blocks[0]["source"]["url"] = f"{old_root}/exports/{quote(name)}"
    messages[0].content[0].data["output"] = json.dumps(blocks, ensure_ascii=False)
    normalize_owned_artifact_history(
        messages, [record], owner_user_id=record.owner_user_id,
        agent_key=scope["agent_id"], conversation_id=record.conversation_id,
        working_dir=tmp_path / "moved-runtime",
    )
    shown = json.loads(messages[0].content[0].data["output"])
    assert shown[0]["source"]["url"] == expected
    assert shown[0]["name"] == name
    assert expected in shown[1]["text"]


@pytest.mark.asyncio
async def test_private_delivery_without_conversation_does_not_fall_back(
    tmp_path, monkeypatch, private_delivery_context,
):
    from unittest.mock import AsyncMock, Mock

    source = tmp_path / "说明.txt"
    write_generated_file(source)
    set_current_project_dir(tmp_path)
    set_current_request_context({
        key: value for key, value in private_delivery_context.items()
        if key != "conversation_id"
    })
    publish = AsyncMock()
    fallback = Mock()
    monkeypatch.setattr(ArtifactService, "publish", publish)
    monkeypatch.setattr("qwenpaw.agents.tools.send_file._publish_to_outputs", fallback)

    result = await send_file_to_user(str(source))

    assert result.state == ToolResultState.ERROR
    assert all(block.type != "data" for block in result.content)
    assert "authenticated_artifact_context_required" in result.content[0].text
    publish.assert_not_awaited()
    fallback.assert_not_called()
    assert source.is_file() and not (tmp_path / "artifacts").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["publish", "archive_read"])
async def test_archive_failure_never_becomes_success_or_legacy_delivery(
    tmp_path, monkeypatch, private_delivery_context, phase,
):
    from unittest.mock import AsyncMock, Mock

    source = tmp_path / "说明.txt"
    write_generated_file(source)
    set_current_project_dir(tmp_path)
    publish = AsyncMock(return_value=SimpleNamespace(id=UUID("33333333-3333-4333-8333-333333333333")))
    download = AsyncMock(side_effect=ArtifactNotFound("artifact_not_found"))
    if phase == "publish":
        publish.side_effect = OSError("archive_write_failed")
    fallback = Mock()
    monkeypatch.setattr(ArtifactService, "publish", publish)
    monkeypatch.setattr(ArtifactService, "download_path", download)
    monkeypatch.setattr("qwenpaw.agents.tools.send_file._publish_to_outputs", fallback)

    result = await send_file_to_user(str(source))

    assert result.state == ToolResultState.ERROR
    assert all(block.type != "data" for block in result.content)
    assert "artifact_send_failed_retryable" in result.content[0].text
    assert "File sent successfully" not in result.content[0].text
    fallback.assert_not_called()
    assert source.is_file()
    if phase == "publish":
        download.assert_not_awaited()
