# -*- coding: utf-8 -*-
"""Shared Platform account for local and hosted QwenPaw Community login."""

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi import Request

from qwenpaw.app import community_credentials as credentials
from qwenpaw.app import community_store as store
from qwenpaw.app.community_connection import CommunityConnectionService
from qwenpaw.app.routers import remote_access
from qwenpaw.app.routers.community_connection import router


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_STATE_PATH", tmp_path / "community.json")
    monkeypatch.setattr(store, "_LOCK", asyncio.Lock())
    monkeypatch.setattr(
        credentials,
        "_CREDENTIAL_PATH",
        tmp_path / "secrets" / "community_credentials.json",
    )
    monkeypatch.delenv("QWENPAW_PLATFORM_MANAGED", raising=False)


def session(account_id="alice", token="shared-access"):
    return SimpleNamespace(
        user_id=account_id,
        display_name=account_id.title(),
        access_token=token,
        refresh_token=f"refresh-{account_id}",
        expires_at=time.time() + 3600,
    )


@pytest.mark.asyncio
async def test_local_platform_session_drives_community_requests():
    requests = []
    users = {
        "shared-access": ("alice", "Alice"),
        "refreshed-access": ("alice", "Alice"),
        "bob-access": ("bob", "Bob"),
    }

    def handler(request):
        requests.append(request)
        if request.url.path == "/api/cli/v1/me":
            token = request.headers["authorization"].removeprefix("Bearer ")
            account_id, name = users[token]
            return httpx.Response(
                200,
                json={
                    "user_id": account_id,
                    "username": name,
                    "user": {"id": account_id, "display_name": name},
                },
            )
        return httpx.Response(
            200,
            json={"success": True, "data": {"ok": True}},
        )

    state = {"value": (session(), "https://platform-pre.agentscope.io")}

    async def provider():
        return state["value"]

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
        platform_session_provider=provider,
    )
    status = await service.status(local=True)
    assert status["status"] == "connected"
    assert status["managed_by_platform"] is True
    assert status["platform_url"] == "https://platform-pre.agentscope.io"
    assert status["account"]["id"] == "alice"
    saved = await store.get_connection()
    assert saved["source"] == "platform"
    assert saved["platform_url"] == "https://platform-pre.agentscope.io"
    assert credentials.load()["password"] == ""
    connection_id = saved["connection_id"]

    await service.community_request("GET", "/api/v1/community/articles")
    assert requests[-1].url.host == "platform-pre.agentscope.io"
    await service.community_request(
        "POST",
        "/api/v1/community/articles",
        account_id="alice",
        json={},
    )
    assert requests[-1].headers["authorization"] == "Bearer shared-access"
    assert requests[-1].url.host == "platform-pre.agentscope.io"

    state["value"] = (
        session(token="refreshed-access"),
        "https://platform-pre.agentscope.io",
    )
    status = await service.status(local=True)
    assert status["account"]["id"] == "alice"
    saved = await store.get_connection()
    assert saved["access_token"] == "refreshed-access"
    assert saved["connection_id"] == connection_id
    assert not any(
        request.url.path == "/api/cli/v1/auth/refresh" for request in requests
    )

    state["value"] = (
        session("bob", "bob-access"),
        "https://platform-pre.agentscope.io",
    )
    status = await service.status(local=True)
    assert status["account"]["id"] == "bob"
    state["value"] = None
    status = await service.status(local=True)
    assert status["status"] == "disconnected"
    assert status["managed_by_platform"] is False
    assert status["account"] is None


@pytest.mark.asyncio
async def test_platform_session_prevents_saved_password_relogin():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "user_id": "alice",
                "username": "Alice",
                "user": {"id": "alice", "display_name": "Alice"},
            },
        )

    async def provider():
        return session(), "https://platform.agentscope.io"

    credentials.save("alice@example.com", "old-password")
    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
        platform_session_provider=provider,
    )
    await service.ensure_password_connection()
    assert not any(
        request.url.path == "/api/cli/v1/auth/login" for request in requests
    )
    saved = await store.get_connection()
    assert saved["source"] == "platform"
    assert saved["account_id"] == "alice"


@pytest.mark.asyncio
async def test_hosted_platform_route_links_and_revokes_community_tokens(
    monkeypatch,
):
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/api/cli/v1/me":
            return httpx.Response(
                200,
                json={
                    "user_id": "bob",
                    "username": "Bob",
                    "user": {"id": "bob", "display_name": "Bob"},
                },
            )
        if request.url.path == "/api/cli/v1/oauth/revoke":
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"success": True, "data": {}})

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
    )
    app = FastAPI()
    app.include_router(router)
    app.state.community_connection_service = service
    body = {
        "access_token": "hosted-access-secret",
        "refresh_token": "hosted-refresh-secret",
        "expires_in": 3600,
        "platform_url": "https://platform-pre.agentscope.io",
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=app,
            client=("172.16.0.10", 12345),
        ),
        base_url="http://deployment.qwenpaw.platform-pre.agentscope.io",
    ) as client:
        denied = await client.post(
            "/community/connection/platform",
            json=body,
        )
        assert denied.status_code == 403
        assert denied.json()["detail"] == "platform_session_unavailable"
        monkeypatch.setenv("QWENPAW_PLATFORM_MANAGED", "true")
        wrong_type = await client.post(
            "/community/connection/platform",
            headers={"Content-Type": "text/plain"},
            content=json.dumps(body),
        )
        assert wrong_type.status_code == 415
        missing = await client.post(
            "/community/connection/platform",
            json={"platform_url": "https://platform-pre.agentscope.io"},
        )
        assert missing.status_code == 422
        assert "hosted-access-secret" not in missing.text
        linked = await client.post(
            "/community/connection/platform",
            json=body,
        )
        assert linked.status_code == 200
        assert linked.json()["managed_by_platform"] is True
        assert "hosted-access-secret" not in linked.text
        status = await client.get("/community/connection")
        assert status.json()["status"] == "connected"
        assert status.json()["managed_by_platform"] is True
        assert status.json()["platform_url"] == (
            "https://platform-pre.agentscope.io"
        )
        assert status.json()["account"]["id"] == "bob"
        assert "hosted-access-secret" not in status.text
        assert requests[-1].url.host == "platform-pre.agentscope.io"
        disconnected = await client.delete("/community/connection")
        assert disconnected.status_code == 200
        assert disconnected.json()["remote_revoked"] is True
        assert requests[-1].url.path == "/api/cli/v1/oauth/revoke"
        assert requests[-1].url.host == "platform-pre.agentscope.io"
    assert await store.get_connection() is None


def test_platform_base_for_request_resolves_official_hosts():
    def request(host: str, forwarded: list[str] | None = None) -> Request:
        headers = [(b"host", host.encode())]
        for value in forwarded or []:
            headers.append((b"x-forwarded-host", value.encode()))
        return Request(
            {
                "type": "http",
                "scheme": "https",
                "path": "/",
                "headers": headers,
            },
        )

    assert (
        remote_access.platform_base_for_request(
            request("deployment.qwenpaw.platform-pre.agentscope.io"),
        )
        == "https://platform-pre.agentscope.io"
    )
    assert (
        remote_access.platform_base_for_request(
            request("deployment.qwenpaw.platform.agentscope.io"),
        )
        == "https://platform.agentscope.io"
    )
    assert (
        remote_access.platform_base_for_request(
            request(
                "internal:8088",
                ["deployment.qwenpaw.platform-pre.agentscope.io"],
            ),
        )
        == "https://platform-pre.agentscope.io"
    )
    assert (
        remote_access.platform_base_for_request(request("evil.test")) is None
    )
