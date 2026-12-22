# -*- coding: utf-8 -*-
"""Shared Platform account for local and hosted QwenPaw Community login."""

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request

from qwenpaw.app import community_connection as module
from qwenpaw.app import community_credentials as credentials
from qwenpaw.app import community_store as store
from qwenpaw.app.community_connection import CommunityConnectionError
from qwenpaw.app.community_connection import CommunityConnectionService
from qwenpaw.app.routers import console
from qwenpaw.app.routers.community_connection import router
from qwenpaw.security import secret_store


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_STATE_PATH", tmp_path / "community.json")
    monkeypatch.setattr(store, "_LOCK", asyncio.Lock())
    monkeypatch.setattr(
        credentials,
        "_CREDENTIAL_PATH",
        tmp_path / "secrets" / "community_credentials.json",
    )
    monkeypatch.setattr(
        secret_store,
        "_cached_fernet",
        Fernet(Fernet.generate_key()),
    )
    monkeypatch.delenv("QWENPAW_PLATFORM_MANAGED", raising=False)
    previous = module._ACTIVE_SERVICE
    yield
    module._ACTIVE_SERVICE = previous


def session(account_id="alice", token="shared-access"):
    return SimpleNamespace(
        user_id=account_id,
        display_name=account_id.title(),
        access_token=token,
        refresh_token=f"refresh-{account_id}-{token}",
        expires_at=time.time() + 3600,
    )


def event(remote_id="mentions:m1", created_at=10):
    return {
        "remote_id": remote_id,
        "event_type": "mention",
        "title": "A mention",
        "body": "Details",
        "created_at": created_at,
        "read": False,
    }


async def _inbox_events():
    return await console.get_inbox_events(
        limit=50,
        offset=0,
        source_type=None,
        source_types=None,
        status=None,
        agent_id=None,
        unread_only=False,
        exclude_acl_pending=False,
        event_id=None,
    )


@pytest.mark.asyncio
async def test_local_platform_session_drives_requests_without_storing_tokens():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/api/cli/v1/me":
            pytest.fail("local shared sessions must not duplicate /me")
        return httpx.Response(
            200,
            json={"success": True, "data": {"ok": True}},
        )

    state = {"value": (session(), "https://platform.agentscope.io")}
    provider_calls = []

    async def provider(*, force_refresh=False):
        provider_calls.append(force_refresh)
        return state["value"]

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
        platform_session_provider=provider,
    )
    status = await service.status(local=True)
    assert status["status"] == "connected"
    assert status["managed_by_platform"] is True
    assert status["platform_url"] == "https://platform.agentscope.io"
    assert status["account"]["id"] == "alice"
    saved = await store.get_connection()
    assert saved["source"] == "platform"
    assert saved["platform_url"] == "https://platform.agentscope.io"
    assert saved["connection_id"]
    for key in ("access_token", "refresh_token", "expires_at"):
        assert key not in saved
    raw = store._STATE_PATH.read_text(encoding="utf-8")
    assert "shared-access" not in raw
    assert "refresh-alice-shared-access" not in raw
    assert credentials.load()["password"] == ""
    assert credentials.load_platform_session() is None
    connection_id = saved["connection_id"]

    await service.community_request("GET", "/api/v1/community/articles")
    assert requests[-1].url.host == "platform.agentscope.io"
    assert "authorization" not in requests[-1].headers
    await service.community_request(
        "POST",
        "/api/v1/community/articles",
        account_id="alice",
        json={},
    )
    assert requests[-1].headers["authorization"] == "Bearer shared-access"
    assert requests[-1].url.host == "platform.agentscope.io"

    state["value"] = (
        session(token="refreshed-access"),
        "https://platform.agentscope.io",
    )
    status = await service.status(local=True)
    assert status["account"]["id"] == "alice"
    saved = await store.get_connection()
    assert saved["connection_id"] == connection_id
    assert "access_token" not in saved
    raw = store._STATE_PATH.read_text(encoding="utf-8")
    assert "refreshed-access" not in raw
    await service.community_request(
        "POST",
        "/api/v1/community/articles",
        account_id="alice",
        json={},
    )
    assert requests[-1].headers["authorization"] == "Bearer refreshed-access"
    assert not any(
        request.url.path == "/api/cli/v1/auth/refresh" for request in requests
    )
    assert provider_calls

    state["value"] = (
        session("bob", "bob-access"),
        "https://platform.agentscope.io",
    )
    status = await service.status(local=True)
    assert status["account"]["id"] == "alice"
    assert (await store.get_connection())["connection_id"] == connection_id

    state["value"] = None
    status = await service.status(local=True)
    assert status["status"] == "disconnected"
    assert status["managed_by_platform"] is False
    assert status["account"] is None
    assert await store.get_connection() is None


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

    async def provider(force_refresh=False):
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
async def test_platform_logout_clears_scope_inbox_and_allows_password_reconnect():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path in {
            "/api/cli/v1/auth/login",
            "/api/cli/v1/auth/refresh",
        }:
            return httpx.Response(
                200,
                json={
                    "access_token": "password-access",
                    "refresh_token": "password-refresh",
                    "expires_in": 3600,
                },
            )
        if request.url.path == "/api/cli/v1/me":
            return httpx.Response(
                200,
                json={"user": {"id": "alice", "display_name": "Alice"}},
            )
        return httpx.Response(200, json={})

    state = {"value": (session(), "https://platform.agentscope.io")}

    async def provider(force_refresh=False):
        return state["value"]

    credentials.save("alice@example.com", "secret")
    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
        platform_session_provider=provider,
    )
    status = await service.status(local=True)
    connection = await store.get_connection()
    await store.ingest(
        "alice",
        [event()],
        {},
        connection_id=connection["connection_id"],
    )
    inbox = await _inbox_events()
    assert inbox["total"] == 1
    assert inbox["community_scope"]
    assert status["status"] == "connected"

    state["value"] = None
    inbox = await _inbox_events()
    assert inbox["total"] == 0
    assert inbox["events"] == []
    assert inbox["community_scope"] is None
    assert await store.get_connection() is None
    assert "shared-access" not in store._STATE_PATH.read_text(
        encoding="utf-8",
    )

    await service.ensure_password_connection()
    reconnected = await store.get_connection()
    assert reconnected["account_id"] == "alice"
    assert reconnected.get("source") is None
    assert any(
        request.url.path == "/api/cli/v1/auth/login" for request in requests
    )


@pytest.mark.asyncio
async def test_transient_platform_failure_preserves_history_without_switching():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/api/cli/v1/auth/login":
            return httpx.Response(
                200,
                json={
                    "access_token": "password-access",
                    "refresh_token": "password-refresh",
                    "expires_in": 3600,
                },
            )
        return httpx.Response(200, json={})

    state = {"mode": "active"}

    async def provider(force_refresh=False):
        if state["mode"] == "error":
            raise RuntimeError("temporary platform outage")
        return session(), module.PLATFORM

    credentials.save("alice@example.com", "secret")
    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
        platform_session_provider=provider,
    )
    await service.status(local=True)
    connection = await store.get_connection()
    connection_id = connection["connection_id"]
    await store.ingest(
        "alice",
        [event()],
        {},
        connection_id=connection_id,
    )

    state["mode"] = "error"
    status = await service.status(local=True)
    assert status["status"] == "expired"
    assert status["account"]["id"] == "alice"
    assert (await store.get_connection())["connection_id"] == connection_id
    assert (await _inbox_events())["total"] == 1
    await service.ensure_password_connection()
    assert not any(
        request.url.path == "/api/cli/v1/auth/login" for request in requests
    )

    state["mode"] = "active"
    status = await service.status(local=True)
    assert status["status"] == "connected"
    assert (await store.get_connection())["connection_id"] == connection_id


@pytest.mark.asyncio
async def test_public_reads_do_not_trigger_local_account_switch():
    def handler(request):
        return httpx.Response(200, json={"success": True, "data": {"ok": 1}})

    state = {"value": (session("alice", "alice-access"), module.PLATFORM)}

    async def provider(force_refresh=False):
        return state["value"]

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
        platform_session_provider=provider,
    )
    await service.status(local=True)
    connection = await store.get_connection()
    await store.ingest(
        "alice",
        [event()],
        {},
        connection_id=connection["connection_id"],
    )
    state["value"] = (session("bob", "bob-access"), module.PLATFORM)
    result = await service.community_request(
        "GET",
        "/api/v1/community/articles",
    )
    assert result == {"ok": 1}
    saved = await store.get_connection()
    assert saved["account_id"] == "alice"
    assert saved["connection_id"] == connection["connection_id"]
    assert (await _inbox_events())["total"] == 1


@pytest.mark.asyncio
async def test_local_401_refreshes_get_once_but_never_retries_writes():
    calls = []
    session_state = {"value": session(token="stale-token")}

    async def provider(*, force_refresh=False):
        calls.append(force_refresh)
        if force_refresh:
            session_state["value"] = session(token="fresh-token")
        return session_state["value"], module.PLATFORM

    def handler(request):
        token = request.headers.get("authorization", "")
        if token == "Bearer stale-token":
            return httpx.Response(401, json={})
        return httpx.Response(200, json={"success": True, "data": {"ok": 1}})

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
        platform_session_provider=provider,
    )
    await service.status(local=True)
    calls.clear()
    result = await service.community_request(
        "GET",
        "/api/v1/community/articles/post",
        personalized=True,
    )
    assert result == {"ok": 1}
    assert calls == [False, True]
    saved = await store.get_connection()
    assert saved["connection_id"]
    assert "fresh-token" not in store._STATE_PATH.read_text(encoding="utf-8")

    session_state["value"] = session(token="stale-token")
    calls.clear()
    with pytest.raises(
        CommunityConnectionError,
        match="authorization_expired",
    ):
        await service.community_request(
            "POST",
            "/api/v1/community/articles",
            account_id="alice",
            json={},
        )
    assert True not in calls


@pytest.mark.asyncio
async def test_hosted_bridge_encrypts_tokens_and_refresh_preserves_source(
    monkeypatch,
):
    requests = []
    tokens = {
        "access": "hosted-access-secret",
        "refresh": "hosted-refresh-secret",
    }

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
        if request.url.path == "/api/cli/v1/auth/refresh":
            tokens.update(
                {
                    "access": "rotated-access-secret",
                    "refresh": "rotated-refresh-secret",
                },
            )
            return httpx.Response(
                200,
                json={
                    "access_token": tokens["access"],
                    "refresh_token": tokens["refresh"],
                    "expires_in": 3600,
                },
            )
        if request.url.path == "/api/cli/v1/oauth/revoke":
            return httpx.Response(200, json={})
        return httpx.Response(
            200,
            json={"success": True, "data": {"title": "Post"}},
        )

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
    )
    app = FastAPI()
    app.include_router(router)
    app.state.community_connection_service = service
    body = {
        "access_token": "hosted-access-secret",
        "refresh_token": "hosted-refresh-secret",
        "expires_in": 1,
        "platform_url": "https://platform.agentscope.io",
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=app,
            client=("172.16.0.10", 12345),
        ),
        base_url="http://deployment.qwenpaw.platform.agentscope.io",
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
            json={"platform_url": "https://platform.agentscope.io"},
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
        assert "hosted-refresh-secret" not in linked.text
        status = await client.get("/community/connection")
        assert status.json()["account"]["id"] == "bob"
        assert status.json()["managed_by_platform"] is True
        assert "hosted-access-secret" not in status.text

    raw_state = store._STATE_PATH.read_text(encoding="utf-8")
    assert "hosted-access-secret" not in raw_state
    assert "hosted-refresh-secret" not in raw_state
    state_connection = await store.get_connection()
    assert state_connection["source"] == "platform_hosted"
    connection_id = state_connection["connection_id"]
    for key in ("access_token", "refresh_token", "expires_at"):
        assert key not in state_connection
    session_path = credentials._platform_session_path()
    raw_session = session_path.read_text(encoding="utf-8")
    assert "hosted-access-secret" not in raw_session
    assert "hosted-refresh-secret" not in raw_session
    assert json.loads(raw_session)["payload"].startswith("ENC:")
    stored_session = credentials.load_platform_session()
    assert stored_session["access_token"] == "hosted-access-secret"

    result = await service.community_request(
        "GET",
        "/api/v1/community/articles/post",
        personalized=True,
    )
    assert result == {"title": "Post"}
    assert tokens["access"] == "rotated-access-secret"
    refresh_calls = [
        request
        for request in requests
        if request.url.path == "/api/cli/v1/auth/refresh"
    ]
    assert len(refresh_calls) == 1
    refreshed = await store.get_connection()
    assert refreshed["connection_id"] == connection_id
    assert refreshed["source"] == "platform_hosted"
    assert "rotated-access-secret" not in store._STATE_PATH.read_text(
        encoding="utf-8",
    )
    assert "rotated-access-secret" not in session_path.read_text(
        encoding="utf-8",
    )
    assert (
        credentials.load_platform_session()["access_token"]
        == "rotated-access-secret"
    )
    status = await service.status(local=False)
    assert status["managed_by_platform"] is True
    assert status["account"]["id"] == "bob"
    assert (
        len(
            [
                request
                for request in requests
                if request.url.path == "/api/cli/v1/auth/refresh"
            ],
        )
        == 1
    )

    disconnected = await service.disconnect()
    assert disconnected == {"disconnected": True, "remote_revoked": True}
    assert requests[-1].url.path == "/api/cli/v1/oauth/revoke"
    assert await store.get_connection() is None
    assert credentials.load_platform_session() is None
    assert not session_path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "error_code"),
    [(401, "authorization_expired"), (503, "platform_unavailable")],
)
async def test_failed_first_validation_never_saves_fallback_connection(
    status_code,
    error_code,
):
    def handler(request):
        if request.url.path == "/api/cli/v1/me":
            return httpx.Response(status_code, json={})
        return httpx.Response(
            200,
            json={"success": True, "data": {"id": "post"}},
        )

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(CommunityConnectionError, match=error_code):
        await service.connect_platform_session(
            access_token="hosted-access",
            refresh_token="hosted-refresh",
            expires_in=3600,
            platform_url="https://platform.agentscope.io",
        )
    assert await store.get_connection() is None
    assert credentials.load_platform_session() is None
    detail = await service.community_request(
        "GET",
        "/api/v1/community/articles/post",
        personalized=True,
    )
    assert detail == {"id": "post"}
    status = await service.status(local=False)
    assert status["status"] == "disconnected"
    assert status["account"] is None
    assert await store.get_connection() is None


@pytest.mark.asyncio
async def test_failed_validation_keeps_existing_connection_and_messages():
    mode = {"fail": False}

    def handler(request):
        if request.url.path == "/api/cli/v1/me":
            if mode["fail"]:
                return httpx.Response(503, json={})
            return httpx.Response(
                200,
                json={"user": {"id": "bob", "display_name": "Bob"}},
            )
        return httpx.Response(200, json={"data": {}})

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
    )
    await service.connect_platform_session(
        access_token="bob-access",
        refresh_token="bob-refresh",
        expires_in=3600,
        platform_url="https://platform.agentscope.io",
    )
    connection = await store.get_connection()
    connection_id = connection["connection_id"]
    await store.ingest(
        "bob",
        [event()],
        {},
        connection_id=connection_id,
    )
    mode["fail"] = True
    with pytest.raises(
        CommunityConnectionError,
        match="platform_unavailable",
    ):
        await service.connect_platform_session(
            access_token="alice-access",
            refresh_token="alice-refresh",
            expires_in=3600,
            platform_url="https://platform.agentscope.io",
        )
    saved = await store.get_connection()
    assert saved["account_id"] == "bob"
    assert saved["connection_id"] == connection_id
    events, scope = await store.inbox_snapshot()
    assert len(events) == 1
    assert scope
    assert credentials.load_platform_session()["access_token"] == "bob-access"
    assert (await service.status(local=False))["account"]["id"] == "bob"


@pytest.mark.asyncio
async def test_stale_hosted_bridge_cannot_overwrite_newer_account():
    alice_entered = asyncio.Event()
    alice_release = asyncio.Event()
    requests = []

    async def handler(request):
        requests.append(request)
        token = request.headers.get("authorization", "")
        if request.url.path == "/api/cli/v1/me":
            if "alice" in token:
                alice_entered.set()
                await alice_release.wait()
                return httpx.Response(
                    200,
                    json={"user": {"id": "alice", "display_name": "Alice"}},
                )
            return httpx.Response(
                200,
                json={"user": {"id": "bob", "display_name": "Bob"}},
            )
        return httpx.Response(200, json={"data": {}})

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
    )
    stale = asyncio.create_task(
        service.connect_platform_session(
            access_token="alice-access",
            refresh_token="alice-refresh",
            expires_in=3600,
            platform_url="https://platform.agentscope.io",
        ),
    )
    await asyncio.wait_for(alice_entered.wait(), timeout=1)
    newer = await service.connect_platform_session(
        access_token="bob-access",
        refresh_token="bob-refresh",
        expires_in=3600,
        platform_url="https://platform.agentscope.io",
    )
    assert newer["account"]["id"] == "bob"
    bob = await store.get_connection()
    await store.ingest(
        "bob",
        [event()],
        {},
        connection_id=bob["connection_id"],
    )
    alice_release.set()
    with pytest.raises(CommunityConnectionError, match="connection_changed"):
        await stale
    saved = await store.get_connection()
    assert saved["account_id"] == "bob"
    assert saved["connection_id"] == bob["connection_id"]
    events, _ = await store.inbox_snapshot()
    assert [item["remote_id"] for item in events] == ["mentions:m1"]
    assert credentials.load_platform_session()["access_token"] == "bob-access"


@pytest.mark.asyncio
async def test_disconnect_invalidates_in_flight_hosted_bridge():
    entered = asyncio.Event()
    release = asyncio.Event()

    async def handler(request):
        if request.url.path == "/api/cli/v1/me":
            entered.set()
            await release.wait()
            return httpx.Response(
                200,
                json={"user": {"id": "alice", "display_name": "Alice"}},
            )
        return httpx.Response(200, json={"data": {}})

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
    )
    pending = asyncio.create_task(
        service.connect_platform_session(
            access_token="slow-access",
            refresh_token="slow-refresh",
            expires_in=3600,
            platform_url="https://platform.agentscope.io",
        ),
    )
    await asyncio.wait_for(entered.wait(), timeout=1)
    await service.disconnect()
    release.set()
    with pytest.raises(CommunityConnectionError, match="connection_changed"):
        await pending
    assert await store.get_connection() is None
    assert credentials.load_platform_session() is None


@pytest.mark.asyncio
async def test_concurrent_same_account_binding_merges_without_resetting():
    entered = asyncio.Event()
    release = asyncio.Event()
    requests = []

    async def handler(request):
        requests.append(request)
        token = request.headers.get("authorization", "")
        if request.url.path == "/api/cli/v1/me":
            if token == "Bearer slow-access":
                entered.set()
                await release.wait()
            return httpx.Response(
                200,
                json={"user": {"id": "alice", "display_name": "Alice"}},
            )
        return httpx.Response(200, json={"data": {}})

    service = CommunityConnectionService(
        transport=httpx.MockTransport(handler),
    )
    slow = asyncio.create_task(
        service.connect_platform_session(
            access_token="slow-access",
            refresh_token="slow-refresh",
            expires_in=3600,
            platform_url="https://platform.agentscope.io",
        ),
    )
    await asyncio.wait_for(entered.wait(), timeout=1)
    await service.connect_platform_session(
        access_token="fast-access",
        refresh_token="fast-refresh",
        expires_in=3600,
        platform_url="https://platform.agentscope.io",
    )
    connection = await store.get_connection()
    await store.ingest(
        "alice",
        [event()],
        {},
        connection_id=connection["connection_id"],
    )
    release.set()
    merged = await slow
    assert merged["account"]["id"] == "alice"
    saved = await store.get_connection()
    assert saved["connection_id"] == connection["connection_id"]
    events, _ = await store.inbox_snapshot()
    assert len(events) == 1
    assert credentials.load_platform_session()["access_token"] == "fast-access"
