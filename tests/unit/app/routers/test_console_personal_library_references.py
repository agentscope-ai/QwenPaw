# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile
from starlette.requests import Request

from qwenpaw.access.actor import ActorContext, ActorType
from qwenpaw.access.agent_repository import agent_database_id
from qwenpaw.agents.tools.personal_library import build_personal_library_tools
from qwenpaw.app.console_delegation import ConsoleDelegation
from qwenpaw.app.routers import console
from qwenpaw.identity.models import PlatformRole
from qwenpaw.personal_library.service import PersonalLibraryService
from tests.unit.personal_library.test_runtime_access import GrantRepository


def _request(user_id) -> Request:
    request = Request({"type": "http", "headers": []})
    request.state.actor = ActorContext(
        user_id=user_id,
        actor_type=ActorType.USER,
        platform_role=PlatformRole.MEMBER,
        admin_mode=False,
        request_id="personal-library-reference-test",
    )
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [[], ["read_file", "view_image"], ["personal_library_search"], ["personal_library_read"]])
async def test_automatic_library_access_respects_subtask_tools(monkeypatch, allowed):
    def unexpected_lookup():
        pytest.fail("restricted subtask queried personal library")

    monkeypatch.setattr(console, "_personal_library_service", unexpected_lookup)
    payload = {
        "meta": {"request_context": {"subagent_allowed_tools": allowed}},
        "content_parts": [{"type": "text", "text": "参见样稿说明.md"}],
    }
    await console._resolve_personal_library_references(_request(uuid4()), SimpleNamespace(agent_id="ppt"), payload)
    assert "personal_library_references" not in payload["meta"]["request_context"]


@pytest.mark.asyncio
@pytest.mark.parametrize("refs", [{}, "", None, False])
async def test_rejects_malformed_unified_reference_values(monkeypatch, refs):
    payload = {"meta": {"request_context": {"file_references": refs}}}
    with pytest.raises(HTTPException) as caught:
        await console._resolve_personal_library_references(_request(uuid4()), SimpleNamespace(agent_id="default"), payload)
    assert caught.value.status_code == 400


@pytest.mark.asyncio
async def test_deleted_attachment_cannot_be_replayed_into_chat(monkeypatch, tmp_path):
    owner, chat, identifier = uuid4(), uuid4(), uuid4()
    path = tmp_path / "deleted.txt"
    path.write_text("retained bytes", encoding="utf-8")
    record = SimpleNamespace(id=identifier, owner_user_id=owner, agent_id=agent_database_id("default"),
        conversation_id=chat, lifecycle="deleted", storage_key=str(path))
    class Repository:
        def with_user(self, user):
            return self
        async def get_attachment(self, **kwargs):
            return record
    workspace = SimpleNamespace(agent_id="default", chat_manager=SimpleNamespace(conversation_repository=Repository()))
    payload = {"content_parts": [{"type":"file", "file_url":f"/api/console/attachments/{identifier}"}]}
    monkeypatch.setattr(console, "is_multi_user_enabled", lambda: True)
    with pytest.raises(HTTPException) as caught:
        await console._resolve_console_attachment_refs(_request(owner), workspace, payload, conversation_id=str(chat))
    assert caught.value.status_code == 404


@pytest.mark.asyncio
async def test_plain_filename_prompt_resolves_own_authorized_document(monkeypatch, tmp_path):
    owner = uuid4()
    repository = GrantRepository()
    service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
    document = await service.create_text(owner_user_id=owner, relative_path="AI写作需求文档.md", content="用户的真实需求")
    await repository.set_grant(owner_user_id=owner, agent_id=agent_database_id("default"), enabled=True)
    monkeypatch.setattr(console, "_personal_library_service", lambda: service)
    payload = {"content_parts": [{"type": "text", "text": "帮我看下我这个 ai 写作需求文档 有没有需要优化的地方"}]}
    await console._resolve_personal_library_references(_request(owner), SimpleNamespace(agent_id="default"), payload)
    context = payload["meta"]["request_context"]
    assert context["personal_library_references"][0]["document_id"] == str(document.id)
    assert context["personal_library_retrieval_trace"] == {
        "mode": "automatic",
        "documents": [{"document_id": str(document.id), "name": "AI写作需求文档.md"}],
    }


@pytest.mark.asyncio
async def test_automatic_and_tool_reads_start_near_body_match(monkeypatch, tmp_path):
    owner = uuid4()
    repository = GrantRepository()
    service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
    await repository.set_grant(
        owner_user_id=owner, agent_id=agent_database_id("default"), enabled=True,
    )
    query = "末尾归档标记"
    passage = f"{query}及阈值为 72"
    document = await service.create_text(
        owner_user_id=owner,
        relative_path="notes.md",
        content="普通内容\n" * 15_000 + passage,
    )
    monkeypatch.setattr(console, "_personal_library_service", lambda: service)
    payload = {"content_parts": [{"type": "text", "text": query}]}
    await console._resolve_personal_library_references(
        _request(owner), SimpleNamespace(agent_id="default"), payload,
    )
    reference, = payload["meta"]["request_context"]["personal_library_references"]
    assert reference["document_id"] == str(document.id)
    assert passage in reference["content"]

    search, read = build_personal_library_tools(
        service=service, owner_user_id=owner, agent_key="default",
    )
    hit, = await search(query)
    assert hit["offset"] > 65_536
    response = await read(hit["document_id"], offset=hit["offset"])
    assert passage in response["content"]


@pytest.mark.asyncio
async def test_private_knowledge_does_not_enter_shared_chat(monkeypatch, tmp_path):
    owner = uuid4()
    service = PersonalLibraryService(repository=GrantRepository(), working_dir=tmp_path)
    document = await service.create_text(
        owner_user_id=owner, agent_key="origin", relative_path="private.md",
        content="私有文档唯一正文",
    )
    monkeypatch.setattr(console, "_personal_library_service", lambda: service)
    claim = AsyncMock(return_value=False)
    workspace = SimpleNamespace(
        agent_id="different-agent", workspace_dir=tmp_path,
        chat_manager=SimpleNamespace(conversation_repository=None),
    )

    automatic = {"content_parts": [{"type": "text", "text": "私有文档唯一正文"}]}
    await console._resolve_personal_library_references(
        _request(owner), workspace, automatic, claim_access=claim,
    )
    assert not automatic["meta"]["request_context"].get("personal_library_references")
    claim.assert_awaited_once()

    explicit = {"meta": {"request_context": {
        "file_references": [{"source": "personal_library", "id": str(document.id)}],
    }}}
    with pytest.raises(HTTPException) as caught:
        await console._resolve_personal_library_references(
            _request(owner), workspace, explicit, claim_access=claim,
        )
    assert caught.value.status_code == 403
    assert not explicit["meta"]["request_context"].get("personal_library_references")

    search, read = build_personal_library_tools(
        service=service, owner_user_id=owner, agent_key=workspace.agent_id,
        claim_access=claim,
    )
    assert not await search("私有文档唯一正文")
    with pytest.raises(FileNotFoundError):
        await read(str(document.id))


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_delegated_knowledge_claim_binds_both_chats(monkeypatch, tmp_path, allowed):
    owner, parent, child = uuid4(), uuid4(), uuid4()
    request = _request(owner)
    request.scope["qwenpaw.subtask"] = ConsoleDelegation(
        AsyncMock(), uuid4(), owner, "parent", str(parent), target_agent_id="child",
    )
    repository = SimpleNamespace(
        propagate_private_library_access=AsyncMock(return_value=allowed),
        claim_personal_library_access=AsyncMock(return_value=False),
        conversation_knowledge_scope=AsyncMock(return_value="private"),
    )
    repository.with_user = lambda user: repository if user == owner else None
    workspace = SimpleNamespace(
        agent_id="child", chat_manager=SimpleNamespace(conversation_repository=repository),
    )
    service = PersonalLibraryService(repository=GrantRepository(), working_dir=tmp_path)
    await service.create_text(owner_user_id=owner, relative_path="private.md", content="仅主子私聊可读的段落")
    monkeypatch.setattr(console, "is_multi_user_enabled", lambda: True)
    monkeypatch.setattr(console, "_personal_library_service", lambda: service)
    monkeypatch.setattr(console, "_console_library_tools", AsyncMock(return_value={
        "personal_library_read", "personal_library_search",
    }))
    payload = {"meta": {"request_context": {}}, "content_parts": [{"type": "text", "text": "仅主子私聊可读的段落"}]}
    expected = {
        "owner_user_id": owner,
        "conversation_id": child,
        "expected_agent_id": agent_database_id("child"),
        "parent_conversation_id": parent,
        "parent_agent_id": agent_database_id("parent"),
    }
    if allowed:
        # A viewer may have been added after admission, so the final claim
        # must still include the parent, and no content or trace may escape.
        await console._prepare_console_library(request, workspace, payload, str(child))
        repository.claim_personal_library_access.assert_awaited_once_with(**expected)
    else:
        with pytest.raises(HTTPException) as caught:
            await console._prepare_console_library(request, workspace, payload, str(child))
        assert caught.value.detail == "private_library_delegation_requires_private_chats"
        repository.claim_personal_library_access.assert_not_awaited()
    repository.propagate_private_library_access.assert_awaited_once_with(**expected)
    assert "personal_library_references" not in payload["meta"]["request_context"]
    assert "personal_library_retrieval_trace" not in payload["meta"]["request_context"]


@pytest.mark.asyncio
async def test_shared_version_requires_successful_dependency_record_before_model_injection(monkeypatch):
    owner, author, version = uuid4(), uuid4(), uuid4()
    dependency = {"source": "shared", "owner_user_id": str(author), "version_id": str(version)}
    content = SimpleNamespace(
        document=SimpleNamespace(id=version, name="share.md", relative_path="share.md"),
        content="撤权后禁止发送的正文", truncated=False,
        knowledge_dependency=dependency,
    )
    service = SimpleNamespace(read_text_for_agent=AsyncMock(return_value=content))
    monkeypatch.setattr(console, "_personal_library_service", lambda: service)
    claim = AsyncMock(return_value=False)
    payload = {"meta": {"request_context": {"personal_library_document_ids": [str(version)]}}}
    with pytest.raises(HTTPException) as denied:
        await console._resolve_personal_library_references(
            _request(owner), SimpleNamespace(agent_id="default"), payload, claim_access=claim,
        )
    assert denied.value.detail == "knowledge_access_revoked"
    claim.assert_awaited_once_with(knowledge_dependencies=(dependency,), keep_private=True)
    assert "personal_library_references" not in payload["meta"]["request_context"]
    assert "personal_library_retrieval_trace" not in payload["meta"]["request_context"]


@pytest.mark.asyncio
async def test_shared_chat_explicit_reference_uses_enterprise_only_catalog(monkeypatch):
    owner, version = uuid4(), uuid4()
    dependency = {"source": "enterprise", "version_id": str(version)}
    content = SimpleNamespace(
        document=SimpleNamespace(id=version, name="corp.md", relative_path="corp.md"),
        content="企业已发布内容", truncated=False, knowledge_dependency=dependency,
    )
    service = SimpleNamespace(read_text_for_agent=AsyncMock(return_value=content))

    def service_factory(*, enterprise_only=False):
        assert enterprise_only
        return service

    monkeypatch.setattr(console, "_personal_library_service", service_factory)
    claim = AsyncMock(return_value=True)
    payload = {"meta": {"request_context": {"personal_library_document_ids": [str(version)]}}}
    await console._resolve_personal_library_references(
        _request(owner), SimpleNamespace(agent_id="default"), payload,
        claim_access=claim, knowledge_scope="enterprise",
    )
    claim.assert_awaited_once_with(knowledge_dependencies=(dependency,), keep_private=False)
    ref, = payload["meta"]["request_context"]["personal_library_references"]
    assert ref["content"] == "企业已发布内容"


@pytest.mark.asyncio
@pytest.mark.parametrize("capture_fails", [False, True])
async def test_chat_upload_captures_knowledge_or_retains_retryable_attachment(monkeypatch, tmp_path, capture_fails):
    owner = uuid4()
    data = b"abc" * (1024 * 512)

    class BoundedRead(BytesIO):
        def read(self, size=-1):
            assert 0 < size <= 1024 * 1024
            return super().read(size)

    file = UploadFile(file=BoundedRead(data), filename="技术资料.txt")
    repository = SimpleNamespace(add_attachment=AsyncMock())
    repository.with_user = lambda user: repository if user == owner else None
    workspace = SimpleNamespace(agent_id="source", chat_manager=SimpleNamespace(conversation_repository=repository))
    document = SimpleNamespace(id=uuid4())
    capture = AsyncMock(return_value=document)
    if capture_fails:
        capture.side_effect = RuntimeError("index store unavailable")
    monkeypatch.setattr(console, "_require_console_conversation_write", AsyncMock())
    monkeypatch.setattr(console, "_console_channel", AsyncMock(return_value=SimpleNamespace(media_dir=tmp_path)))
    monkeypatch.setattr(console, "_resolve_console_upload_dir", AsyncMock(return_value=tmp_path))
    monkeypatch.setattr(console, "_personal_library_service", lambda: SimpleNamespace(capture_delivery=capture))
    monkeypatch.setattr(console, "is_multi_user_enabled", lambda: True)
    request = _request(owner)
    if capture_fails:
        with pytest.raises(HTTPException) as error:
            await console._post_console_upload(request, file, None, workspace)
        assert error.value.status_code == 503
        assert error.value.detail["code"] == "knowledge_upload_retry_required"
        attachment_id = error.value.detail["attachment_id"]
    else:
        result = await console._post_console_upload(request, file, None, workspace)
        assert result["knowledge_document_id"] == str(document.id)
        attachment_id = result["attachment_id"]
    record = repository.add_attachment.await_args.args[0]
    assert attachment_id == str(record.id)
    assert record.content_hash == "sha256:" + hashlib.sha256(data).hexdigest()
    path = Path(record.storage_key)
    assert path.read_bytes() == data
    capture.assert_awaited_once_with(
        owner_user_id=owner, source_id=record.id, source=path,
        filename="技术资料.txt", media_type="text/plain",
        source_kind="uploaded", agent_key="source", conversation_id=None,
    )


@pytest.mark.asyncio
async def test_automatic_personal_library_retrieval_emits_visible_tool_trace():
    async def source(_payload):
        yield 'data: {"type":"result","object":"message"}\n\n'

    payload = {
        "meta": {
            "request_context": {
                "personal_library_retrieval_trace": {
                    "mode": "automatic",
                    "documents": [
                        {"document_id": str(uuid4()), "name": "产品说明.docx"},
                    ],
                },
            },
        },
    }

    lines = [
        line
        async for line in console._with_personal_library_retrieval_trace(source)(
            payload,
        )
    ]
    wires = [json.loads(line.removeprefix("data: ").strip()) for line in lines]

    assert [wire.get("type") for wire in wires] == [
        "plugin_call",
        "plugin_call_output",
        "result",
    ]
    call_data = wires[0]["content"][0]["data"]
    result_data = wires[1]["content"][0]["data"]
    assert call_data["name"] == "personal_library_search"
    assert result_data["name"] == "personal_library_search"
    assert result_data["state"] == "success"
    assert "产品说明.docx" in result_data["output"]
    assert call_data["call_id"] == result_data["call_id"]


@pytest.mark.asyncio
async def test_plain_filename_does_not_resolve_ambiguous_or_ungranted_documents(monkeypatch, tmp_path):
    owner = uuid4()
    repository = GrantRepository()
    service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
    for path in ["a/AI写作需求文档.md", "b/AI写作需求文档.md"]:
        await service.create_text(owner_user_id=owner, relative_path=path, content="私有")
    monkeypatch.setattr(console, "_personal_library_service", lambda: service)
    for enabled in [False, True]:
        await repository.set_grant(owner_user_id=owner, agent_id=agent_database_id("default"), enabled=enabled)
        payload = {"content_parts": [{"type": "text", "text": "帮我优化AI写作需求文档"}]}
        await console._resolve_personal_library_references(_request(owner), SimpleNamespace(agent_id="default"), payload)
        assert not payload["meta"]["request_context"].get("personal_library_references")


@pytest.mark.asyncio
async def test_resolves_only_authenticated_users_selected_document(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    repository = GrantRepository()
    service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
    document = await service.create_text(
        owner_user_id=owner_id,
        relative_path="AI写作需求文档.md",
        content="只属于当前用户的验收正文",
    )
    await repository.set_grant(
        owner_user_id=owner_id,
        agent_id=agent_database_id("default"),
        enabled=True,
    )
    monkeypatch.setattr(console, "_personal_library_service", lambda: service)
    payload = {
        "meta": {
            "request_context": {
                "personal_library_document_ids": [str(document.id)],
                "personal_library_references": [{"content": "客户端伪造内容"}],
            },
        },
    }

    await console._resolve_personal_library_references(
        _request(owner_id),
        SimpleNamespace(agent_id="default"),
        payload,
    )

    context = payload["meta"]["request_context"]
    assert "personal_library_document_ids" not in context
    assert context["personal_library_references"] == [
        {
            "document_id": str(document.id),
            "name": "AI写作需求文档.md",
            "relative_path": "AI写作需求文档.md",
            "content": "只属于当前用户的验收正文",
            "truncated": False,
        },
    ]


@pytest.mark.asyncio
async def test_rejects_reference_owned_by_another_user(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    owner_id, other_id = uuid4(), uuid4()
    repository = GrantRepository()
    service = PersonalLibraryService(repository=repository, working_dir=tmp_path)
    document = await service.create_text(
        owner_user_id=owner_id,
        relative_path="private.md",
        content="owner only",
    )
    await repository.set_grant(
        owner_user_id=other_id,
        agent_id=agent_database_id("default"),
        enabled=True,
    )
    monkeypatch.setattr(console, "_personal_library_service", lambda: service)
    payload = {
        "meta": {
            "request_context": {
                "personal_library_document_ids": [str(document.id)],
            },
        },
    }

    with pytest.raises(HTTPException) as raised:
        await console._resolve_personal_library_references(
            _request(other_id),
            SimpleNamespace(agent_id="default"),
            payload,
        )

    assert raised.value.status_code == 404
    assert raised.value.detail == "personal_library_reference_unavailable"
