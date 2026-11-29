# -*- coding: utf-8 -*-
"""真实前端的本人历史 PDF 预览；所有 API 均为本地隔离夹具。"""
import json
from dataclasses import replace
from datetime import UTC, datetime
import hashlib
from io import BytesIO
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlsplit
from uuid import UUID

import pytest

BASE_URL = os.environ.get("WELDON_TEST_CONSOLE_URL", "")
CHAT_ID = "b79144ea-1810-4bb6-9a33-45930ae3d9bb"
ARTIFACT_ID = "bd20d801-5fa2-4dd0-8d5e-691806601b5b"
NAME = "2026-09-17_防水行业新闻简报.pdf"
AGENT = "pdf-test-agent"
OWNER = UUID("11111111-1111-4111-8111-111111111111")
OTHER_USER = UUID("22222222-2222-4222-8222-222222222222")


def _registered_pdf_api(tmp_path, monkeypatch, payload):
    """身份和登记仓库用夹具；文件路径检查、本人授权和响应走实际实现。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from qwenpaw.access.agent_repository import agent_database_id
    from qwenpaw.app.routers import artifacts
    from qwenpaw.artifacts.models import AgentArtifact
    from qwenpaw.artifacts.service import ArtifactService

    relative = f"artifacts/.registered/22b7594a9437e688c1ce8f25/{NAME}"
    path = tmp_path / "user_workspaces" / str(OWNER) / AGENT / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    record = AgentArtifact(
        id=UUID(ARTIFACT_ID), owner_user_id=OWNER, agent_id=agent_database_id(AGENT),
        conversation_id=UUID(CHAT_ID), relative_path=relative, original_name=NAME,
        media_type="application/pdf", size=len(payload), sha256=hashlib.sha256(payload).hexdigest(),
        source_tool="session_artifact_collector", status="active", created_at=datetime.now(UTC),
        deleted_at=None,
    )

    async def get(*, owner_user_id, artifact_id):
        return record if owner_user_id == OWNER and artifact_id == record.id else None

    repository = SimpleNamespace(get=get)
    monkeypatch.setattr(artifacts, "PostgresArtifactRepository", lambda **_: repository)
    monkeypatch.setattr(artifacts, "ArtifactService", lambda **_: ArtifactService(
        repository=repository, working_dir=tmp_path,
    ))
    app = FastAPI()

    @app.middleware("http")
    async def fixture_identity(request, call_next):
        token = request.headers.get("authorization", "")
        user_id = OWNER if token.startswith("Bearer local-pdf-fixture-") else OTHER_USER
        request.state.actor = SimpleNamespace(user_id=user_id)
        return await call_next(request)

    app.include_router(artifacts.router, prefix="/api")
    return TestClient(app), record


def _restored_send_file_messages(record, working_dir, *, conflicting=False):
    """用原始旧消息结构经过真正的历史投影，不直接伪造已修复的 URL。"""
    from qwenpaw.app.chats.artifact_history import normalize_owned_artifact_history
    from qwenpaw.schemas import DataContent, Message, TextContent

    original = (
        f"file:///C:/ProgramData/QwenPaw/working/user_workspaces/{OWNER}/{AGENT}/"
        f"artifacts/.registered/22b7594a9437e688c1ce8f25/{quote(NAME)}"
    )
    call_id = "historical-send-report"
    raw_output = [
        {"type": "data", "source": {"type": "url", "url": original, "media_type": "application/pdf"}},
        {"type": "text", "text": "File sent successfully."},
    ]
    records = [record]
    if conflicting:
        other_version = replace(record, id=UUID("22222222-2222-4222-8222-222222222222"),
            relative_path=f"artifacts/.registered/other-version/{NAME}")
        records.append(other_version)
        raw_output[1]["text"] += f" Download link: /api/console/artifacts/{other_version.id}/download"
    messages = [
        Message(id="question", role="user", content=[TextContent(text="请给我防水简报")]).completed(),
        Message(id="send-call", role="assistant", type="plugin_call", content=[DataContent(data={
            "name": "send_file_to_user", "call_id": call_id,
            "arguments": json.dumps({"file_path": NAME}, ensure_ascii=False),
        })]).completed(),
        Message(id="send-result", role="tool", type="plugin_call_output", content=[DataContent(data={
            "name": "send_file_to_user", "call_id": call_id, "state": "success",
            "output": json.dumps(raw_output, ensure_ascii=False),
        })]).completed(),
        Message(id="answer", role="assistant", content=[TextContent(
            text="这是你的中文简报\n\n[下载《防水简报》](#qwenpaw-artifact-download=" + quote(NAME) + ")",
        )]).completed(),
    ]
    normalize_owned_artifact_history(
        messages, records, owner_user_id=OWNER, agent_key=AGENT,
        conversation_id=UUID(CHAT_ID), working_dir=working_dir,
    )
    restored = json.loads(messages[2].content[0].data["output"])[0]
    if conflicting:
        assert messages[2].content[0].data["artifact_reference_status"] == "ambiguous"
        assert restored["source"]["url"] == original
    else:
        assert restored["source"]["url"] == f"/api/console/artifacts/{ARTIFACT_ID}/download"
        assert restored["name"] == NAME
    assert raw_output[0]["source"]["url"] == original
    return [message.model_dump(mode="json") for message in messages]


@pytest.mark.skipif(not BASE_URL, reason="Set WELDON_TEST_CONSOLE_URL to a local built console")
@pytest.mark.parametrize(("delivery", "scenario"), [
    pytest.param(delivery, scenario, id=f"{delivery}-{scenario}")
    for delivery in ("file_block", "historical_send_file")
    for scenario in ("active", "retired_with_other", "retired_only", "missing_profile")
] + [pytest.param("conflicting_send_file", "active", id="conflicting_send_file-active")])
def test_owned_chinese_pdf_from_chat_survives_browser_tab_and_menu_return(scenario, delivery, tmp_path, monkeypatch):
    from playwright.sync_api import expect, sync_playwright
    from pypdf import PdfWriter

    # Never point this test at a real service. Routes also block every external
    # request so stale historical media cannot send credentials to an old host.
    assert urlsplit(BASE_URL).hostname in {"127.0.0.1", "localhost", "::1"}
    read_only = scenario != "active"
    pdf_buffer = BytesIO()
    pdf = PdfWriter()
    pdf.add_blank_page(width=595, height=842)
    pdf.write(pdf_buffer)
    file_api, registered = _registered_pdf_api(tmp_path, monkeypatch, pdf_buffer.getvalue())
    conflicting = delivery == "conflicting_send_file"
    restored_messages = _restored_send_file_messages(registered, tmp_path, conflicting=conflicting) if delivery != "file_block" else None
    chat = {"id": CHAT_ID, "session_id": CHAT_ID, "user_id": "fixture-user", "channel": "console",
            "name": "本人简报验收", "created_at": "2026-11-21T00:00:00Z", "updated_at": "2026-11-21T00:00:00Z", "meta": {},
            "access_role": "owner", "read_only": read_only, "agent_id": AGENT}
    agent = {"id": AGENT, "name": "简报智能体", "enabled": not read_only,
             "historical_read_only": read_only, "access_role": "user", "can_edit": False}
    other_agent = {"id": "other-agent", "name": "其他智能体", "enabled": True,
                   "access_role": "user", "can_edit": False}
    agents = [] if scenario == "missing_profile" else [agent]
    if scenario == "retired_with_other":
        agents.insert(0, other_agent)
    download = f"/console/artifacts/{ARTIFACT_ID}/download"
    file_reads, errors, unexpected_requests, mutations, artifact_list_reads = [], [], [], [], []
    refresh_count = 0
    refresh_after_expiry = False
    expire_next_read = False

    def api(route):
        nonlocal refresh_count, refresh_after_expiry, expire_next_read
        path = urlsplit(route.request.url).path.removeprefix("/api")
        if path.startswith("/console/artifacts/") and path.endswith("/download"):
            headers = route.request.headers
            file_reads.append({"method": route.request.method, "path": path,
                "agent": headers.get("x-agent-id"), "auth": headers.get("authorization")})
            assert headers.get("x-agent-id") == AGENT
            assert "token=" not in urlsplit(route.request.url).query
            assert headers.get("authorization") == f"Bearer local-pdf-fixture-{refresh_count}"
            if expire_next_read:
                expire_next_read = False
                refresh_after_expiry = True
                route.fulfill(status=401, content_type="application/json", body='{"detail":"token_expired"}')
                return
            response = file_api.request(route.request.method, "/api" + path, headers=headers)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
            return
        if path.startswith("/files/preview/"):
            # Any forgotten old-machine path is a regression, even if another
            # attachment happens to load successfully elsewhere in the page.
            unexpected_requests.append(route.request.url)
            route.abort()
            return
        if path.endswith("/stream"):
            route.fulfill(status=204)
            return
        payload = {}
        if path == "/auth/status":
            payload = {"enabled": True, "mode": "multi_user", "has_users": True}
        elif path == "/auth/refresh":
            refresh_count += 1
            payload = {"token": f"local-pdf-fixture-{refresh_count}", "username": "pdf-owner"}
        elif path == "/me":
            payload = {"user": {"id": "11111111-1111-4111-8111-111111111111", "username": "pdf-owner", "platform_role": "member", "status": "active"}, "preferences": {"language": "zh"}}
        elif path == "/agents":
            payload = {"agents": agents}
        elif path == "/chats":
            payload = [chat] if route.request.headers.get("x-agent-id") == AGENT else []
        elif path == "/chats/page":
            payload = {"items": [chat] if route.request.headers.get("x-agent-id") == AGENT else [],
                       "has_more": False, "next_cursor": None}
        elif path == f"/chats/{CHAT_ID}/spec":
            payload = chat
        elif path == f"/chats/{CHAT_ID}":
            assert route.request.headers.get("x-agent-id") == AGENT
            payload = {"status": "idle", "access_role": "owner", "read_only": read_only, "messages": restored_messages or [
                {"id": "question", "role": "user", "type": "message", "content": [{"type": "text", "text": "请给我防水简报"}]},
                {"id": "answer", "role": "assistant", "type": "message", "status": "completed", "content": [
                    {"type": "text", "text": "这是你的中文简报"},
                    # Same-origin historical links must discard an expired
                    # embedded token and use the current authenticated session.
                    {"type": "file", "file_url": f"{BASE_URL.rstrip('/')}/api{download}?token=expired-token", "filename": NAME},
                ]},
            ]}
        elif path.endswith("/status"):
            payload = {"status": "idle"}
        elif path.endswith("/model") or path == "/model-catalog/default":
            payload = {"active_llm": {"provider_id": "test", "model": "fixture"}, "source": "agent_default", "model_override": None, "locked": False}
        elif path == "/model-catalog":
            payload = {"models": [{"provider_id": "test", "provider_name": "Test", "model": "fixture", "name": "fixture"}]}
        elif path.endswith("/project-dir") or path == "/workspace/project-directory":
            payload = {"project_dir": "/fixture", "source": "workspace_fallback", "exists": True}
        elif path == "/console/artifacts":
            artifact_list_reads.append(path)
            # A later same-named output must not rescue a contradictory old
            # response. Its existence must never trigger list-based selection.
            payload = [{"id": "33333333-3333-4333-8333-333333333333", "original_name": NAME,
                "conversation_id": CHAT_ID, "status": "active", "created_at": "2026-09-18T00:00:00Z"}] if conflicting else []
        elif path in ("/frontend_plugin", "/slash/catalog", "/loops", "/console/attachments"):
            payload = []
        elif path == "/console/push-messages":
            payload = {"messages": [], "pending_approvals": []}
        elif path == "/console/inbox/events":
            payload = {"events": [], "total": 0, "unread_count": 0}
        elif path in ("/runtime-status/current", "/user-input/pending", "/plan/current"):
            payload = None
        if route.request.method not in {"GET", "OPTIONS"} and path != "/auth/refresh":
            mutations.append((route.request.method, path))
            route.fulfill(status=403, content_type="application/json", body='{"detail":"fixture_read_only"}')
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))

    def isolate(route):
        parsed = urlsplit(route.request.url)
        if parsed.scheme in {"data", "blob", "about"}:
            route.continue_()
        elif parsed.netloc != urlsplit(BASE_URL).netloc:
            if parsed.hostname in {"img.alicdn.com", "gw.alicdn.com"} and route.request.resource_type == "image":
                assert "authorization" not in route.request.headers
                assert "x-agent-id" not in route.request.headers
                route.fulfill(status=200, content_type="image/svg+xml",
                              body='<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>')
                return
            unexpected_requests.append(route.request.url)
            route.abort()
        elif parsed.path.startswith("/api/"):
            api(route)
        else:
            route.continue_()

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            # Separate contexts simulate reopening history after logout/login,
            # with no converted-session cache, selected-Agent state or blobs.
            for visit in range(1 if conflicting else 2):
                context = browser.new_context(viewport={"width": 1600, "height": 1000}, locale="zh-CN")
                context.route("**/*", isolate)
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.add_init_script("""
                    window.__fixtureFilePreviewEvents = [];
                    window.addEventListener('qwenpaw:open-file-preview', event => {
                        const target = event.detail?.target;
                        window.__fixtureFilePreviewEvents.push(target ? {
                            source: target.source, path: target.path,
                            artifactUrl: target.artifactUrl,
                        } : null);
                    });
                """)
                page.goto(f"{BASE_URL.rstrip('/')}/chat/{CHAT_ID}", wait_until="networkidle")
                dismiss = page.get_by_text("我知道了", exact=True)
                if dismiss.is_visible(): dismiss.click()
                expect(page.get_by_text("这是你的中文简报", exact=True)).to_be_visible(timeout=20000)
                expect(page.get_by_text(NAME, exact=True).first).to_be_visible()
                if conflicting:
                    expect(page.get_by_role("alert").filter(has_text="文件引用对应多个产物版本")).to_be_visible()
                    expect(page.locator('[class*="bubbleFile"]')).to_have_count(0)
                    downloads = []
                    page.on("download", lambda value: downloads.append(value.suggested_filename))
                    link = page.get_by_role("link", name="下载《防水简报》", exact=True)
                    assert link.get_attribute("href").startswith("#qwenpaw-artifact-ambiguous=")
                    link.click()
                    expect(page.get_by_text("当前回复的文件引用无法唯一恢复，请在产物面板确认对应文件", exact=True)).to_be_visible()
                    assert not file_reads and not artifact_list_reads and not downloads
                    expect(page).to_have_url(f"{BASE_URL.rstrip('/')}/chat/{CHAT_ID}")
                    context.close()
                    continue
                if read_only:
                    # The history remains inspectable but cannot send turns.
                    expect(page.locator('[contenteditable="true"]')).to_have_count(0)
                expire_next_read = visit == 0
                before_refresh = refresh_count
                if delivery == "historical_send_file":
                    page.locator('[class*="bubbleFile"]').first.click()
                    preview_events = page.evaluate("window.__fixtureFilePreviewEvents")
                    assert preview_events and preview_events[-1]["artifactUrl"].endswith("/api" + download)
                else:
                    page.locator(".qwenpaw-bubble-files-download").first.click()
                try:
                    expect(page.locator('embed[src^="blob:"]')).to_be_visible(timeout=15000)
                except AssertionError:
                    print(json.dumps({"file_reads": file_reads, "errors": errors,
                        "preview_events": page.evaluate("window.__fixtureFilePreviewEvents"),
                        "unexpected_requests": unexpected_requests, "mutations": mutations}, ensure_ascii=False))
                    raise
                if visit == 0:
                    assert refresh_after_expiry and refresh_count == before_refresh + 1
                expect(page.get_by_text("访问被拒绝：没有预览此文件的权限。", exact=True)).to_have_count(0)
                if delivery == "historical_send_file":
                    # The original final answer has only a filename marker,
                    # not an explicit ID. It must resolve from the restored
                    # send result rather than an unrelated same-name listing.
                    page.get_by_role("button", name="关闭", exact=True).last.click()
                    expect(page.locator('embed[src^="blob:"]')).to_have_count(0)
                    before_marker = len(file_reads)
                    with page.expect_download() as marker_download:
                        page.get_by_role("link", name="下载《防水简报》", exact=True).click()
                    downloaded = marker_download.value
                    assert downloaded.suggested_filename == NAME
                    assert Path(downloaded.path()).read_bytes() == pdf_buffer.getvalue()
                    assert any(item["method"] == "GET" for item in file_reads[before_marker:])
                    page.locator('[class*="bubbleFile"]').first.click()
                    expect(page.locator('embed[src^="blob:"]')).to_be_visible(timeout=15000)
                other = context.new_page()
                other.goto("about:blank")
                for _ in range(2):
                    other.bring_to_front()
                    page.bring_to_front()
                    expect(page.locator('embed[src^="blob:"]')).to_be_visible()
                for _ in range(2):
                    page.get_by_text("收件箱", exact=True).first.click()
                    page.wait_for_url("**/inbox")
                    page.get_by_text("聊天", exact=True).first.click()
                    expect(page).to_have_url(f"{BASE_URL.rstrip('/')}/chat/{CHAT_ID}")
                    expect(page.get_by_text("这是你的中文简报", exact=True)).to_be_visible(timeout=15000)
                    expect(page.get_by_text("请给我防水简报", exact=True)).to_have_count(1)
                page.reload(wait_until="networkidle")
                expect(page.get_by_text("这是你的中文简报", exact=True)).to_be_visible(timeout=15000)
                expect(page.get_by_text("请给我防水简报", exact=True)).to_have_count(1)
                context.close()
            if conflicting:
                assert not file_reads and not artifact_list_reads
            else:
                assert file_reads and all(x["agent"] == AGENT and x["auth"] for x in file_reads)
                assert all(item["path"] == download for item in file_reads)
            if delivery == "historical_send_file":
                assert any(item["method"] == "HEAD" for item in file_reads)
                assert not artifact_list_reads, "正文必须使用本条发送结果的稳定 ID，不能按同名产物列表选版本"
            for method in ("GET", "HEAD"):
                foreign = file_api.request(method, "/api" + download, headers={
                    "Authorization": "Bearer other-user-fixture", "X-Agent-Id": AGENT,
                })
                assert foreign.status_code == 404
            assert not unexpected_requests, unexpected_requests
            assert not mutations, mutations
            assert not errors, errors
        finally:
            browser.close()
            file_api.close()
