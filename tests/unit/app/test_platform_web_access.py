# -*- coding: utf-8 -*-
"""Integration boundaries for account enrollment and streamed operations."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI, Request
from websockets.asyncio.server import serve
from websockets.exceptions import InvalidProxyStatus

from qwenpaw.app import auth, base_path
from qwenpaw.app.routers import remote_access
from qwenpaw.app.routers.console_frontend import (
    create_console_frontend_router,
)
from qwenpaw.app.routers.remote_access import router as platform_router
from qwenpaw.hub import platform_access
from qwenpaw.hub.models import RuntimeState
from qwenpaw.hub.platform_access import HubPlatformConnections
from qwenpaw.remote_access.identity import RelayKeyPair
from qwenpaw.remote_access.operation_dispatcher import RelayLocalApi
from qwenpaw.remote_access.platform_client import (
    EnrollmentToken,
    PlatformRelayClient,
    PlatformSession,
    RelayConnectTicket,
    RegisteredNode,
    RelayPlatformError,
)
from qwenpaw.remote_access.node_transport import (
    RelayNodeTransport,
    RelayOperationDispatcher,
)
from qwenpaw.remote_access.proxy import proxy_for_url
from qwenpaw.remote_access.protocol import (
    RelayFrame,
    RelayFrameType,
    RelayOperation,
    decode_frame,
)
from qwenpaw.remote_access.runtime import PlatformRuntimeConnection
from qwenpaw.security import secret_store


@pytest.fixture(autouse=True)
def isolated_key(monkeypatch):
    monkeypatch.setattr(secret_store, "_cached_master_key", b"k" * 32)
    monkeypatch.setattr(secret_store, "_cached_fernet", None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (401, b"", "platform_error"),
        (403, b"<html>Forbidden</html>", "platform_error"),
        (404, b"[]", "platform_error"),
        (503, b'{"error":{"code":"busy"}}', "busy"),
        (200, b"not JSON", "invalid_response"),
    ],
)
async def test_control_plane_preserves_error_status(status, body, code):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(status, content=body),
        ),
    ) as http:
        client = PlatformRelayClient("https://platform.test", client=http)
        with pytest.raises(RelayPlatformError) as error:
            await client.account_request("GET", "/test", "token")
    assert error.value.status_code == (502 if status == 200 else status)
    assert error.value.code == code


@pytest.fixture
def proxy_env(monkeypatch):
    for key in list(os.environ):
        if key.lower().endswith("_proxy"):
            monkeypatch.delenv(key)
    return monkeypatch


def test_remote_proxy_selection_keeps_environment_and_ws_discovery(proxy_env):
    rules = "[::1],[2001:db8::2]:443,.internal.test,https://*.cdn.test"
    proxy_env.setenv("no_proxy", rules)
    proxy_env.setenv("https_proxy", "proxy.example:8181")
    proxy_env.setenv("all_proxy", "http://fallback.example")
    assert proxy_for_url("https://[::1]:8088") is None
    assert proxy_for_url("https://[2001:db8::2]") is None
    expected = "http://proxy.example:8181"
    assert proxy_for_url("https://[2001:db8::2]:8443") == expected
    assert proxy_for_url("https://sub.internal.test") is None
    assert proxy_for_url("https://sub.cdn.test") is None
    assert proxy_for_url("http://external.test") == "http://fallback.example"
    assert proxy_for_url("wss://[2001:db8::2]:443") is None
    assert proxy_for_url("wss://[2001:db8::2]:8443") == expected
    assert os.environ["no_proxy"] == rules


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["ALL_PROXY", "HTTPS_PROXY", "WSS_PROXY"])
async def test_relay_wss_connects_through_selected_proxy(proxy_env, setting):
    requests = []

    async def reject_tunnel(reader, writer):
        request = await reader.readuntil(b"\r\n\r\n")
        requests.append(request.splitlines()[0])
        writer.write(b"HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(reject_tunnel, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        if setting == "WSS_PROXY":
            proxy_env.setenv("HTTPS_PROXY", "http://unused.invalid")
        proxy = f"127.0.0.1:{port}"
        if setting != "HTTPS_PROXY":
            proxy = f"http://{proxy}"
        proxy_env.setenv(setting, proxy)
        transport = RelayNodeTransport(RelayOperationDispatcher({}))
        async with asyncio.timeout(5):
            with pytest.raises(InvalidProxyStatus) as error:
                await transport.run(
                    websocket_url="wss://relay.invalid/ws",
                    ticket="ticket",
                    dpop_nonce="nonce",
                    key_pair=RelayKeyPair.generate(),
                    node_id="node",
                )
        assert error.value.response.status_code == 503
        assert requests == [b"CONNECT relay.invalid:443 HTTP/1.1"]


@pytest.mark.asyncio
async def test_platform_and_sdk_clients_respect_ipv6_proxy_port(monkeypatch):
    async def respond(reader, writer):
        request = await reader.readuntil(b"\r\n\r\n")
        routed = request.startswith(b"GET http://")
        body = (
            b'{"data":{"proxy":true}}'
            if routed
            else (b'{"data":{"proxy":false}}')
        )
        writer.write(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n" + body,
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    try:
        direct = await asyncio.start_server(respond, "::1", 0)
    except OSError:
        pytest.skip("IPv6 loopback is unavailable")
    async with (
        direct,
        await asyncio.start_server(
            respond,
            "127.0.0.1",
            0,
        ) as proxy,
    ):
        port = direct.sockets[0].getsockname()[1]
        proxy_port = proxy.sockets[0].getsockname()[1]
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy_port}")
        monkeypatch.setenv("no_proxy", f".internal.test,[::1]:{port}")
        targets = [(port, False), (1 if port != 1 else 2, True)]
        async with httpx.AsyncClient() as sdk_http:
            for target, routed in targets:
                origin = f"http://[::1]:{target}"
                expected = {"proxy": routed}
                response = await sdk_http.get(f"{origin}/test")
                assert response.json()["data"] == expected
                platform = PlatformRelayClient(origin)
                data = await platform.account_request("GET", "/test", "token")
                assert data == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform_url", "proof_origin"),
    [
        ("http://[::1]", "http://[::1]"),
        ("http://[::1]:80", "http://[::1]"),
        ("http://[::1]:19088", "http://[::1]:19088"),
        ("http://127.0.0.1:19088", "http://127.0.0.1:19088"),
        ("https://PLATFORM.test:443", "https://platform.test"),
    ],
)
async def test_oauth_binding_retry_refresh_and_local_logout(
    tmp_path,
    monkeypatch,
    platform_url,
    proof_origin,
):
    node_id = "89d70541-db48-4bbb-9a18-9e1976832276"
    old_id = "fba5a649-b8c7-46a8-ad7e-94991dc0e816"
    old_node = {
        "id": old_id,
        "name": "Office",
        "created_at": "2026-01-02T03:04:05",
    }
    nodes = [{**old_node, "public_key_thumbprint": "private"}]

    class Platform:
        base_url = platform_url
        fail = True

        def __init__(self, _url):
            pass

        async def exchange_oauth_code(self, **_kwargs):
            return PlatformSession(
                "cloud-user",
                "Cloud",
                "access",
                "refresh",
                time.time() - 1,
            )

        async def create_oauth_enrollment(self, **_kwargs):
            if self.fail:
                assert (
                    await service.status()
                ).status == "authorization_pending"
                raise RelayPlatformError(
                    "ASP.BIZ.QWENPAW_RELAY_NODE_QUOTA_EXCEEDED",
                    "Quota",
                    status_code=409,
                )
            return EnrollmentToken("enrollment", 60, 1, "enrollment-nonce")

        async def account_request(self, method, path, token, body):
            def respond(request):
                assert request.headers["Authorization"] == "Bearer new-access"
                if request.url.path == "/api/v1/qwenpaw-relay/quota":
                    data = {
                        "used": len(nodes),
                        "limit": 1,
                        "can_bind": not nodes,
                    }
                elif request.url.path == "/api/v1/qwenpaw-relay/nodes":
                    data = nodes
                elif request.url.path == "/api/v1/qwenpaw-web/targets":
                    data = [
                        {"kind": "bound", "id": old_id, "online": False},
                        {"kind": "bound", "id": node_id, "online": True},
                        {"kind": "cloud", "id": old_id, "online": True},
                        {"kind": "bound", "id": "bad", "online": "false"},
                    ]
                else:
                    assert request.method == "DELETE"
                    assert request.url.path == (
                        f"/api/v1/qwenpaw-relay/nodes/{old_id}"
                    )
                    nodes.clear()
                    data = None
                return httpx.Response(200, json={"data": data})

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(respond),
            ) as http:
                return await PlatformRelayClient(
                    self.base_url,
                    client=http,
                ).account_request(method, path, token, body)

        async def register_node(self, **kwargs):
            def register_response(request):
                path = "/api/v1/qwenpaw-relay/nodes"
                encoded = request.headers["DPoP"].split(".")[1]
                padding = "=" * (-len(encoded) % 4)
                claims = json.loads(
                    base64.urlsafe_b64decode(encoded + padding),
                )
                assert request.url.path == path
                assert claims["htu"] == proof_origin + path
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "node": {
                                "id": node_id,
                                "credential_generation": 1,
                            },
                            "node_credential": "node-secret",
                            "dpop_nonce": "nonce",
                        },
                    },
                )

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(register_response),
            ) as client:
                return await PlatformRelayClient(
                    self.base_url,
                    client=client,
                ).register_node(**kwargs)

        async def refresh_session(self, session):
            def refresh_response(request):
                assert request.url.path == "/api/cli/v1/oauth/refresh"
                assert json.loads(request.content) == {
                    "refresh_token": "refresh",
                }
                return httpx.Response(
                    200,
                    json={
                        "access_token": "new-access",
                        "refresh_token": "new-refresh",
                        "expires_in": 3600,
                        "token_type": "Bearer",
                    },
                )

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(refresh_response),
            ) as client:
                return await PlatformRelayClient(
                    self.base_url,
                    client=client,
                ).refresh_session(session)

        async def revoke_oauth_refresh_token(self, _refresh):
            raise RelayPlatformError("offline", "Offline", status_code=503)

    connection = PlatformRuntimeConnection(tmp_path, "http://127.0.0.1:19088")
    store = connection.store
    service = connection.account
    monkeypatch.setattr(service, "_client_factory", Platform)
    login = await service.start(
        platform_url=Platform.base_url,
        name="Office",
        callback_origin="http://127.0.0.1:19088",
    )
    query = parse_qs(urlsplit(login.authorization_url).query)
    nonce = urlsplit(query["redirect_uri"][0]).path.split("/")[-1]
    with pytest.raises(ValueError):
        await service.complete_oauth(
            nonce=nonce,
            state_value="wrong",
            code="code",
        )
    app = FastAPI()
    app.state.platform_connection = connection
    app.include_router(platform_router, prefix="/api")
    app.include_router(remote_access.callback_router)
    api = "/api/remote-access/platform"
    path = api + "/nodes"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
    ) as client:
        old = f"{path}/{old_id}"
        assert (await client.get(path)).status_code == 409
        assert (await client.get(f"{path}/status")).status_code == 409
        assert (await client.delete(old)).status_code == 409
        callback = await client.get(
            f"/callback/{nonce}",
            params={"state": query["state"][0], "code": "code"},
        )
        assert "Node limit reached" in callback.text
        assert (await service.status()).logged_in
        assert (await service.status()).status == "not_connected"
        assert (await service.status()).node_id is None
        assert (await client.get(path)).json() == {
            "quota": {"used": 1, "limit": 1, "can_bind": False},
            "nodes": [old_node],
        }
        presence = await client.get(f"{path}/status")
        assert presence.json() == {old_id: False, node_id: True}
        assert presence.headers["cache-control"] == "no-store"
        denied = await client.delete(
            old,
            headers={"Origin": "https://other.test"},
        )
        assert denied.status_code == 403
        assert (await client.delete(path + "/invalid")).status_code == 422
        assert nodes
        assert (await client.delete(old)).status_code == 204
        assert (await client.get(path)).json()["quota"]["can_bind"]
        Platform.fail = False
        assert (await service.bind()).node_id == node_id
        assert (await client.delete(f"{path}/{node_id}")).status_code == 409
    assert store.load().session.access_token == "new-access"
    raw = store.path.read_text()
    assert "new-access" not in raw and "new-refresh" not in raw
    saved = json.loads(raw)
    for invalid in (
        {"account_id": []},
        {"account_name": {}},
        {"runtime_id": 1},
        {"session": {**saved["session"], "expires_at": float("inf")}},
        {
            "registered_node": {
                **saved["registered_node"],
                "credential_generation": -1,
            },
        },
    ):
        store.path.write_text(json.dumps(saved | invalid), encoding="utf-8")
        invalid_status = await service.status()
        assert invalid_status.status == "recovery_required"
        assert invalid_status.account_id is None
        assert invalid_status.account_name is None
    store.path.write_text(raw, encoding="utf-8")
    with pytest.raises(RelayPlatformError):
        await service.logout()
    assert not (await service.status()).logged_in
    assert (await service.status()).node_id == node_id

    store.path.write_text("{", encoding="utf-8")
    await connection.start()
    assert store.path.exists()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
    ) as client:
        assert (await client.get(api)).json()["status"] == "recovery_required"
        assert (await client.delete(api)).json() == {
            "remote_cleanup_confirmed": False,
        }
        (backup,) = tmp_path.glob("*.corrupt")
        assert backup.read_text(encoding="utf-8") == "{"
        assert (await client.get(api)).json()["status"] == "not_connected"
        retry = await client.post(api + "/login", json={"name": "Office"})
        assert retry.json()["status"] == "authorization_pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("mount", ["", "/review-mount"])
async def test_platform_login_callback_under_mount(tmp_path, mount):
    origin = "https://console.test:8443"
    app = FastAPI()
    connection = PlatformRuntimeConnection(tmp_path, "http://127.0.0.1")
    app.state.platform_connection = connection
    app.include_router(platform_router, prefix="/api")
    app.add_middleware(base_path.BasePathMiddleware, base_path=mount)
    login_path = f"{mount}/api/remote-access/platform/login"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=origin,
    ) as client:
        denied = await client.post(
            login_path,
            json={"name": "Office"},
            headers={"origin": "https://other.test"},
        )
        assert denied.status_code == 403
        # The Web App uses its own session, even for an embedded Console.
        base = f"{mount}/api/remote-access/platform"
        for method, route in (
            ("POST", "/mobile"),
            ("GET", "/nodes"),
            ("GET", "/nodes/status"),
            ("DELETE", "/nodes/00000000-0000-0000-0000-000000000001"),
            ("POST", "/logout"),
        ):
            denied = await client.request(
                method,
                base + route,
                headers={"Origin": "https://platform.agentscope.io"},
            )
            assert denied.status_code == 403
        login = await client.post(
            login_path,
            json={"name": "Office"},
            headers={"origin": origin},
        )
    assert login.status_code == 200, login.text
    query = parse_qs(urlsplit(login.json()["authorization_url"]).query)
    (redirect_uri,) = query["redirect_uri"]
    nonce = urlsplit(redirect_uri).path.split("/")[-1]
    assert connection.account.accepts_callback(nonce)
    assert redirect_uri == f"{origin}{mount}/callback/{nonce}"


@pytest.fixture
def platform_login_app(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(platform_router, prefix="/api")
    app.include_router(remote_access.callback_router)
    connection = PlatformRuntimeConnection(tmp_path, "http://127.0.0.1")
    app.state.platform_connection = connection
    platform = Mock(spec=PlatformRelayClient, base_url="https://platform.test")
    platform.exchange_oauth_code.return_value = PlatformSession(
        "user-1",
        "Alice",
        "access",
        "refresh",
        time.time() + 3600,
    )
    platform.register_node.return_value = RegisteredNode(
        "node",
        "node-secret",
        "nonce",
        1,
    )
    monkeypatch.setattr(
        connection.account,
        "_client_factory",
        lambda _: platform,
    )
    monkeypatch.setattr(connection, "start", AsyncMock())
    return app, platform


def test_platform_managed_detection_uses_sandbox_marker_and_cache(
    monkeypatch,
):
    monkeypatch.delenv("QWENPAW_PLATFORM_MANAGED", raising=False)
    monkeypatch.setattr(remote_access.sys, "platform", "darwin")
    monkeypatch.setattr(
        remote_access.Path,
        "is_file",
        Mock(side_effect=AssertionError("unexpected filesystem probe")),
    )
    assert not remote_access.detect_platform_managed()

    seen = []

    def probe(path):
        seen.append(path.name)
        return True

    monkeypatch.setattr(remote_access.sys, "platform", "linux")
    monkeypatch.setattr(remote_access.Path, "is_file", probe)
    assert remote_access.detect_platform_managed()
    assert seen == ["qwenpaw-platform-managed"]

    app = FastAPI()
    monkeypatch.setattr(
        remote_access.Path,
        "is_file",
        Mock(side_effect=AssertionError("unexpected per-request probe")),
    )
    app.state.platform_managed = False
    assert not remote_access.app_platform_managed(app)
    app.state.platform_managed = True
    assert remote_access.app_platform_managed(app)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "zone",
    [None, "platform.agentscope.io", "platform-pre.agentscope.io"],
)
async def test_hosted_console_cannot_start_local_relay(monkeypatch, zone):
    if zone:
        monkeypatch.delenv("QWENPAW_PLATFORM_MANAGED", raising=False)
    else:
        monkeypatch.setenv("QWENPAW_PLATFORM_MANAGED", "true")
        assert remote_access.is_platform_managed()
    networks = auth._parse_networks(["172.16.0.0/12"])
    monkeypatch.setattr(auth, "_get_config_cached", lambda: (None, networks))
    create = Mock(side_effect=AssertionError("must not create a local Relay"))
    monkeypatch.setattr(
        remote_access,
        "create_local_platform_connection",
        create,
    )
    app = FastAPI()
    app.state.relay_runs = None
    app.include_router(platform_router, prefix="/api")
    app.include_router(remote_access.callback_router)
    app.add_middleware(auth.TrustedProxySchemeMiddleware)
    api = "/api/remote-access/platform"
    headers = {"X-Forwarded-Proto": "https"}
    if zone:
        headers["X-Forwarded-Host"] = f"deployment-1.qwenpaw.{zone}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("172.16.2.3", 54321)),
        base_url=f"http://8088-default--sandbox.{zone or 'test'}",
        headers=headers,
    ) as client:
        for path in ("/login", "/bind", "/reconnect", "/mobile", "/logout"):
            result = await client.post(api + path, json={"name": "Office"})
            assert result.status_code == 403, result.text
        assert (await client.delete(api)).status_code == 403
        assert (
            await client.get("/callback/n?code=x&state=y")
        ).status_code == 403
    create.assert_not_called()


async def _authorize_platform(client, api):
    login = await client.post(api + "/login", json={"name": "Office"})
    query = parse_qs(urlsplit(login.json()["authorization_url"]).query)
    return await client.get(
        urlsplit(query["redirect_uri"][0]).path,
        params={"state": query["state"][0], "code": "code"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mismatch",
    [None, "qwenpaw_id", "public_key_thumbprint"],
)
async def test_existing_node_requires_explicit_disconnect(
    platform_login_app,
    mismatch,
):
    app, platform = platform_login_app
    node_id = "89d70541-db48-4bbb-9a18-9e1976832276"
    platform.create_oauth_enrollment.return_value = EnrollmentToken(
        "enroll",
        60,
        1,
        "nonce",
    )

    async def register_existing(**kwargs):
        node = {
            "id": node_id,
            "qwenpaw_id": kwargs["qwenpaw_id"],
            "public_key_thumbprint": kwargs["key_pair"].thumbprint(),
            "credential_generation": 1,
        }
        if mismatch:
            node[mismatch] = "another-device"
        data = {"node": node, "node_credential": None, "dpop_nonce": None}
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"data": data}),
            ),
        ) as http:
            upstream = PlatformRelayClient(platform.base_url, client=http)
            return await upstream.register_node(**kwargs)

    platform.register_node.side_effect = register_existing
    api = "/api/remote-access/platform"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8088",
        headers={"Accept-Language": "zh-CN"},
    ) as client:
        callback = await _authorize_platform(client, api)
        status = (await client.get(api)).json()
        assert status["logged_in"] and status["node_id"] is None
        platform.account_request.assert_not_awaited()
        if mismatch:
            assert callback.status_code == 502
            assert status["status"] == "not_connected"
            assert (
                not app.state.platform_connection.store.load().recovery_node_id
            )
            return
        assert callback.status_code == 200
        assert "Disconnect this device" in callback.text
        assert status["status"] == "recovery_required"
        assert node_id not in callback.text
        assert platform.register_node.await_count == 1
        retry_bind = await client.post(api + "/bind")
        assert retry_bind.status_code == 409
        assert platform.register_node.await_count == 1
        assert (await client.post(api + "/logout")).status_code == 200
        assert (await client.get(api)).json()["status"] == "not_connected"
        assert (await _authorize_platform(client, api)).status_code == 200
        assert platform.register_node.await_count == 1
        relogin = (await client.get(api)).json()
        assert relogin["status"] == "recovery_required"
        assert relogin["logged_in"]
        denied = await client.delete(
            api,
            headers={"Origin": "https://other.test"},
        )
        assert denied.status_code == 403
        assert all(
            call.args[0] != "DELETE"
            for call in platform.account_request.await_args_list
        )
        assert (await client.delete(api)).json()["remote_cleanup_confirmed"]
        platform.account_request.assert_any_await(
            "DELETE",
            f"/api/v1/qwenpaw-relay/nodes/{node_id}",
            "access",
        )
        platform.register_node.side_effect = None
        assert (await _authorize_platform(client, api)).status_code == 200
        assert (await client.get(api)).json()["status"] == "connected"
        assert platform.register_node.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("refusals", [1, 3])
async def test_platform_callback_retries_node_save_without_registering_twice(
    platform_login_app,
    monkeypatch,
    refusals,
):
    app, platform = platform_login_app
    connection = app.state.platform_connection
    node = platform.register_node.return_value
    original_replace = os.replace
    attempts = []

    def replace_when_available(source, target):
        if target == connection.store.path and platform.register_node.called:
            attempts.append(source)
            if len(attempts) <= refusals:
                error = PermissionError("platform-node.json is busy")
                error.winerror = 5
                raise error
        original_replace(source, target)

    monkeypatch.setattr(
        "qwenpaw.utils.io_utils.sys",
        SimpleNamespace(platform="win32"),
    )
    monkeypatch.setattr(os, "replace", replace_when_available)
    api = "/api/remote-access/platform"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8088",
    ) as client:
        callback = await _authorize_platform(client, api)
        if refusals == 3:
            assert callback.status_code == 409
            assert "platform-node.json" not in callback.text
            status = (await client.get(api)).json()
            assert status["logged_in"] and not status["node_id"]
            retry = await client.post(api + "/bind")
            assert retry.status_code == 200, retry.text
        else:
            assert callback.status_code == 200, callback.text
        assert len(attempts) == refusals + 1
        platform.exchange_oauth_code.assert_awaited_once()
        platform.register_node.assert_awaited_once()
        assert connection.store.load().registered_node == node
        assert "node-secret" not in connection.store.path.read_text()


@pytest.mark.parametrize(
    "peer,hosts",
    [
        ("203.0.113.5", ["app.qwenpaw.platform.agentscope.io"]),
        ("172.16.2.3", ["other.test"]),
        ("172.16.2.3", ["app.qwenpaw.platform.agentscope.io"] * 2),
        ("172.16.2.3", ["a,b.qwenpaw.platform.agentscope.io"]),
        ("172.16.2.3", ["a@b.qwenpaw.platform.agentscope.io"]),
        ("172.16.2.3", ["app.qwenpaw.platform.agentscope.io/path"]),
    ],
)
def test_platform_gateway_ignores_untrusted_hosts(monkeypatch, peer, hosts):
    networks = auth._parse_networks(["172.16.0.0/12"])
    monkeypatch.setattr(auth, "_get_config_cached", lambda: (None, networks))
    backend = "8088-sandbox.platform.agentscope.io"
    request = Request(
        {
            "type": "http",
            "scheme": "https",
            "path": "/",
            "client": (peer, 54321),
            "headers": [(b"host", backend.encode())]
            + [(b"x-forwarded-host", value.encode()) for value in hosts],
        },
    )
    assert not remote_access._via_platform_gateway(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("mount", ["", "/review-mount"])
async def test_relay_version_under_active_runtime_mount(
    tmp_path,
    monkeypatch,
    mount,
):
    monkeypatch.setattr(base_path, "_server_base_path", mount)
    monkeypatch.setenv("QWENPAW_BASE_PATH", "/next-startup")
    monkeypatch.setattr(remote_access, "SECRET_DIR", tmp_path)
    app = FastAPI()
    app.state.relay_runs = None
    app.include_router(platform_router, prefix="/api")
    app.add_middleware(base_path.BasePathMiddleware, base_path=mount)

    @app.get("/api/version")
    async def version():
        return {"version": "test"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
    ) as client:
        status = await client.get(f"{mount}/api/remote-access/platform")
        assert status.status_code == 200
        relay = app.state.platform_connection._local_api
        monkeypatch.setattr(relay, "_client", client)
        response = await relay.dispatcher().dispatch(
            RelayOperation.CONSOLE_REQUEST,
            b'{"method":"GET","path":"/version"}',
        )
        async with response as result:
            assert result.status == 200
            body = b"".join([chunk async for chunk in result.body])
            assert json.loads(body) == {"version": "test"}


@pytest.mark.asyncio
async def test_sse_is_delivered_before_completion_and_cancel_closes_upstream():
    first = asyncio.Event()
    complete = asyncio.Event()
    closed = asyncio.Event()
    caller_thread = threading.get_ident()

    def endpoint():
        assert threading.get_ident() != caller_thread
        return (
            "http://127.0.0.1:19088",
            {"X-QwenPaw-Runtime-Token": "boundary"},
        )

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"text":"first"}\n\n'
            first.set()
            await complete.wait()
            yield b"data: [DONE]\n\n"

        async def aclose(self):
            closed.set()

    async def respond(request):
        assert request.url.path == "/api/console/chat"
        assert request.headers["x-agent-id"] == "personal"
        assert request.headers["x-qwenpaw-runtime-token"] == "boundary"
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Stream(),
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
    ) as client:
        dispatcher = RelayLocalApi(
            endpoint,
            client=client,
        ).dispatcher()
        response = await dispatcher.dispatch(
            RelayOperation.CONSOLE_REQUEST,
            json.dumps(
                {
                    "method": "POST",
                    "path": "/console/chat",
                    "agent_id": "personal",
                    "body": base64.b64encode(b'{"input": []}').decode("ascii"),
                },
            ).encode(),
        )
        async with response as result:
            chunk = await anext(result.body)
            assert b"first" in chunk and not complete.is_set()
        assert closed.is_set()
        closed.clear()
        frames = []
        delivered = asyncio.Event()
        transport = RelayNodeTransport(dispatcher)

        class Socket:
            async def send(self, wire):
                frame = decode_frame(wire)
                frames.append(frame)
                if frame.frame_type == RelayFrameType.DATA:
                    delivered.set()

        socket = Socket()
        await transport._receive(
            socket,
            RelayFrame(
                RelayFrameType.OPEN,
                stream_id="chat",
                request_id="chat",
                metadata={"operation_id": "console.request"},
            ),
        )
        await transport._receive(
            socket,
            RelayFrame(
                RelayFrameType.DATA,
                stream_id="chat",
                payload=json.dumps(
                    {
                        "method": "POST",
                        "path": "/console/chat",
                        "agent_id": "personal",
                        "body": "",
                    },
                ).encode(),
            ),
        )
        await transport._receive(
            socket,
            RelayFrame(RelayFrameType.END, stream_id="chat"),
        )
        task = transport._tasks["chat"]
        await asyncio.wait_for(delivered.wait(), timeout=1)
        assert b"first" in frames[-1].payload and not complete.is_set()
        await transport._receive(
            socket,
            RelayFrame(RelayFrameType.CANCEL, stream_id="chat"),
        )
        await asyncio.gather(task, return_exceptions=True)
        assert closed.is_set()
        for path in (
            "/hub/users",
            "/auth/login",
            "/remote-access/platform",
            "/models/../envs",
            "https://other.test/models",
        ):
            with pytest.raises(ValueError):
                await dispatcher.dispatch(
                    RelayOperation.CONSOLE_REQUEST,
                    json.dumps({"method": "GET", "path": path}).encode(),
                )
        with pytest.raises(ValueError):
            await dispatcher.dispatch(
                RelayOperation.CONSOLE_REQUEST,
                json.dumps(
                    {"method": "GET", "path": "/models", "agent_id": ".."},
                ).encode(),
            )


@pytest.mark.asyncio
async def test_hub_bindings_are_scoped_to_local_user_and_runtime_owner(
    tmp_path,
    monkeypatch,
):
    users = {
        name: SimpleNamespace(user_id=name, disabled=False)
        for name in ("alice", "bob")
    }
    runtimes = {
        name: SimpleNamespace(
            runtime_id=name,
            owner_user_id=name,
            tenant_id=name,
            state=RuntimeState.RUNNING,
            host="127.0.0.1",
            port=19088,
        )
        for name in users
    }
    hub = HubPlatformConnections(
        tmp_path,
        SimpleNamespace(get_user=users.get),
        SimpleNamespace(get=runtimes.get),
        SimpleNamespace(
            get_runtime_secret=lambda **kw: kw["runtime_id"],
            get_or_create_system_secret=lambda _name: (
                "stable-hub-vault-secret"
            ),
        ),
    )
    for name in users:
        connection = hub.get(name)
        state = connection.store.create(
            platform_url="https://platform.test",
            qwenpaw_id=name,
            name=name,
        )
        connection.store.save(
            replace(
                state,
                account_id="same-cloud-account",
                runtime_id=name,
                session=PlatformSession(
                    "same-cloud-account",
                    "Cloud",
                    f"{name}-access",
                    f"{name}-refresh",
                    time.time() + 3600,
                ),
            ),
        )
    alice, bob = hub.get("alice"), hub.get("bob")
    assert alice.store.path != bob.store.path
    key = alice.store.load().key_pair.thumbprint()
    monkeypatch.setattr(secret_store, "_cached_master_key", b"x" * 32)
    monkeypatch.setattr(secret_store, "_cached_fernet", None)
    restored = HubPlatformConnections(
        tmp_path,
        hub.auth,
        hub.runtimes,
        hub.credentials,
    )
    loaded = restored.get("alice").store.load()
    assert loaded.key_pair.thumbprint() == key
    assert loaded.session.access_token == "alice-access"
    assert "alice-access" not in restored.get("alice").store.path.read_text()
    for name in users:
        assert hub._endpoint(name) == (
            "http://127.0.0.1:19088",
            {"X-QwenPaw-Runtime-Token": name},
        )

    first_pool = alice._local_api._http_client()
    close_first_pool = first_pool.aclose

    async def fail_close():
        await close_first_pool()
        raise RuntimeError("Pool shutdown interrupted")

    monkeypatch.setattr(first_pool, "aclose", fail_close)
    with pytest.raises(RuntimeError, match="Pool shutdown interrupted"):
        await alice.close()
    pool = alice._local_api._http_client()
    assert pool is not first_pool

    alice_starting = asyncio.Event()
    fail_start = asyncio.Event()
    alice_closing = asyncio.Event()
    release_close = asyncio.Event()
    started = asyncio.Event()
    closed = asyncio.Event()
    close_pool = pool.aclose

    async def start_alice():
        alice_starting.set()
        await fail_start.wait()
        raise ValueError("Unusable binding")

    async def slow_close():
        alice_closing.set()
        await release_close.wait()
        await close_pool()

    async def start_bob():
        started.set()

    async def close_bob():
        closed.set()

    monkeypatch.setattr(alice, "start", start_alice)
    monkeypatch.setattr(pool, "aclose", slow_close)
    monkeypatch.setattr(platform_access, "_CLOSE_TIMEOUT", 0.05)
    monkeypatch.setattr(bob, "start", start_bob)
    monkeypatch.setattr(bob, "close", close_bob)
    watcher = asyncio.create_task(hub.watch())
    try:
        await asyncio.wait_for(alice_starting.wait(), timeout=5)
        await asyncio.wait_for(started.wait(), timeout=5)
        fail_start.set()
        await asyncio.wait_for(alice_closing.wait(), timeout=5)
    finally:
        watcher.cancel()
        try:
            await asyncio.wait_for(alice_closing.wait(), timeout=5)
            await asyncio.wait_for(closed.wait(), timeout=5)
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(watcher), timeout=5)
            assert not pool.is_closed
        finally:
            release_close.set()
            await alice.close()
            await asyncio.gather(watcher, return_exceptions=True)
    assert pool.is_closed

    runtimes["alice"].owner_user_id = "bob"
    with pytest.raises(ValueError, match="ownership"):
        hub._endpoint("alice")
    del runtimes["alice"]
    with pytest.raises(ValueError, match="no longer exists"):
        hub._endpoint("alice")
    users["bob"].disabled = True
    with pytest.raises(ValueError, match="disabled"):
        hub._endpoint("bob")


@pytest.mark.asyncio
async def test_manual_retry_reuses_binding_and_reports_ticket_errors(
    tmp_path,
    monkeypatch,
):
    connection = PlatformRuntimeConnection(tmp_path, "http://localhost")
    store = connection.store
    state = store.create(
        platform_url="https://platform.test",
        qwenpaw_id="local",
        name="Office",
    )
    node = RegisteredNode("node", "secret", "nonce", 1)
    store.save(replace(state, registered_node=node))
    attempts = []
    close_socket = asyncio.Event()
    auth_retries = asyncio.Event()
    auth_delays = []

    async def relay(socket):
        await socket.recv()
        await close_socket.wait()

    async def ticket(_client, registered, _key):
        attempts.append(registered)
        if len(attempts) == 2:
            port = server.sockets[0].getsockname()[1]
            return RelayConnectTicket(
                "ticket",
                f"ws://127.0.0.1:{port}",
                60,
                "proof",
                "rotated",
            )
        status = (
            503 if len(attempts) == 1 else (401, 403, 404)[len(attempts) - 3]
        )
        raise RelayPlatformError(
            "private detail",
            "secret",
            status_code=status,
        )

    monkeypatch.setattr(
        PlatformRelayClient,
        "create_node_connect_ticket",
        ticket,
    )

    def jitter(delay):
        if connection.supervisor.status == "authorization_required":
            auth_delays.append(delay)
            if len(auth_delays) < 3:
                return 0
            auth_retries.set()
        return 3600

    monkeypatch.setattr(connection.supervisor, "_jitter", jitter)
    app = FastAPI()
    app.state.platform_connection = connection
    app.include_router(platform_router)
    path = "/remote-access/platform"
    async with (
        serve(relay, "127.0.0.1", 0) as server,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost",
        ) as client,
    ):
        await connection.start()
        try:

            async def wait_for_status(expected):
                async with asyncio.timeout(5):
                    while True:
                        data = (await client.get(path)).json()
                        if data["transport_status"] == expected:
                            return data
                        await asyncio.sleep(0)

            first = await wait_for_status("reconnecting")
            assert first["transport_error"]["reason"] == "service"
            assert first["transport_error"]["occurred_at"] > 0
            cross_origin = await client.post(
                path + "/reconnect",
                headers={"Origin": "https://other.test"},
            )
            assert cross_origin.status_code == 403
            assert (await client.post(path + "/reconnect")).status_code == 204
            online = await wait_for_status("online")
            assert online["transport_error"] is None
            assert (await client.post(path + "/reconnect")).status_code == 204
            close_socket.set()
            closed = await wait_for_status("reconnecting")
            assert closed["transport_error"] is None
            assert (await client.post(path + "/reconnect")).status_code == 204
            await asyncio.wait_for(auth_retries.wait(), timeout=5)
            second = await wait_for_status("authorization_required")
            assert second["transport_error"]["reason"] == "authorization"
            assert second["node_id"] == first["node_id"] == node.node_id
            rotated = replace(node, dpop_nonce="rotated")
            assert auth_delays == [30, 30, 30]
            assert attempts == [node, node, rotated, rotated, rotated]
            assert store.load().registered_node == rotated
        finally:
            close_socket.set()
            await connection.close()


@pytest.mark.asyncio
async def test_disconnect_immediately_after_manual_retry(
    tmp_path,
    monkeypatch,
):
    connection = PlatformRuntimeConnection(tmp_path, "http://localhost")
    store = connection.store
    state = store.create(
        platform_url="https://platform.test",
        qwenpaw_id="local",
        name="Office",
    )
    node = RegisteredNode("node", "secret", "nonce", 1)
    store.save(replace(state, registered_node=node))

    async def offline(*_args):
        raise RelayPlatformError("offline", "Unavailable", status_code=503)

    monkeypatch.setattr(
        PlatformRelayClient,
        "create_node_connect_ticket",
        offline,
    )
    supervisor = connection.supervisor
    backoff = asyncio.Event()

    def enter_backoff(_delay):
        backoff.set()
        return 3600

    monkeypatch.setattr(supervisor, "_jitter", enter_backoff)
    await connection.start()
    task = supervisor._task
    try:
        async with asyncio.timeout(5):
            await backoff.wait()
            supervisor.retry_now()
            await connection.disconnect()
        assert not store.path.exists()
        assert task.cancelled()
        assert supervisor.status == "stopped"
    finally:
        if not task.done():
            task.cancel()
        await connection.close()


@pytest.mark.asyncio
async def test_relay_shutdown_waits_for_nonce_write_before_disconnect(
    tmp_path,
    monkeypatch,
):
    connection = PlatformRuntimeConnection(tmp_path, "http://127.0.0.1:19088")
    store = connection.store
    state = store.create(
        platform_url="https://platform.test",
        qwenpaw_id="local",
        name="Office",
    )
    store.save(
        replace(
            state,
            registered_node=RegisteredNode("node", "key", "old", 1),
        ),
    )
    loop = asyncio.get_running_loop()
    writing = asyncio.Event()
    release = threading.Event()
    save = store.save

    async def connect_ticket(*_args):
        return SimpleNamespace(next_credential_dpop_nonce="rotated")

    def slow_save(value):
        loop.call_soon_threadsafe(writing.set)
        assert release.wait(timeout=5)
        save(value)

    monkeypatch.setattr(
        PlatformRelayClient,
        "create_node_connect_ticket",
        connect_ticket,
    )
    monkeypatch.setattr(store, "save", slow_save)
    await connection.start()
    writing_task = connection.supervisor._task
    await asyncio.wait_for(writing.wait(), timeout=5)
    closing = asyncio.create_task(connection.close())
    disconnecting = asyncio.create_task(connection.disconnect())
    try:
        completed, _ = await asyncio.wait(
            (writing_task, closing, disconnecting),
            timeout=0.05,
        )
        assert not completed
        assert writing_task.cancelling()
        assert store.path.exists()
    finally:
        release.set()
        await asyncio.wait_for(
            asyncio.gather(closing, disconnecting),
            timeout=5,
        )
    assert not store.path.exists()


@pytest.mark.asyncio
async def test_versioned_console_assets_stream_with_bounded_backpressure(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / "console"
    root.mkdir()
    index = root / "index.html"
    index.write_text(
        '<meta name="qwenpaw-console-protocol" content="1">release one',
    )
    content = b"console chunk;" * 200_000
    (root / "bundle.js").write_bytes(content)
    private = tmp_path / "private.txt"
    private.write_text("private")
    app = FastAPI()
    monkeypatch.setattr(auth, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(
        auth,
        "_load_auth_data",
        lambda: {"user": {"username": "owner"}, "jwt_secret": "s" * 64},
    )
    monkeypatch.setattr(
        auth,
        "_get_config_cached",
        lambda: (
            SimpleNamespace(
                security=SimpleNamespace(
                    allow_no_auth_hosts=[],
                ),
            ),
            0,
        ),
    )
    app.add_middleware(auth.AuthMiddleware)
    app.include_router(create_console_frontend_router(str(root)))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
    ) as client:
        assert (await client.get("/api/console/frontend")).status_code == 401
        client.headers.update(auth.platform_runtime_headers())
        manifest = (await client.get("/api/console/frontend")).json()
        assert manifest["protocol"] == 1
        prefix = f"/console/frontend/assets/{manifest['build']}"
        escape = await client.get(f"/api{prefix}/%2e%2e%2fprivate.txt")
        assert escape.status_code == 404
        transport = RelayNodeTransport(
            RelayLocalApi("http://127.0.0.1", client=client).dispatcher(),
        )
        sent = asyncio.Queue()
        frames = []

        class Socket:
            async def send(self, wire):
                sent.put_nowait(decode_frame(wire))

        socket = Socket()
        await transport._receive(
            socket,
            RelayFrame(
                RelayFrameType.OPEN,
                stream_id="asset",
                request_id="asset",
                metadata={
                    "operation_id": "console.request",
                    "schema_version": 1,
                },
            ),
        )
        await transport._receive(
            socket,
            RelayFrame(
                RelayFrameType.DATA,
                stream_id="asset",
                payload=json.dumps(
                    {"method": "GET", "path": f"{prefix}/bundle.js"},
                ).encode(),
            ),
        )
        await transport._receive(
            socket,
            RelayFrame(RelayFrameType.END, stream_id="asset"),
        )
        task = transport._tasks["asset"]
        task.add_done_callback(lambda _: sent.put_nowait(None))

        async def receive_frame():
            frame = await sent.get()
            if frame is None:
                await task
                pytest.fail(f"Relay task ended after {len(frames)} frames")
            assert frame.frame_type is not RelayFrameType.ERROR, frame.metadata
            frames.append(frame)
            return frame

        try:
            async with asyncio.timeout(10):
                meta = await receive_frame()
                assert meta.frame_type is RelayFrameType.RESULT_META
                assert meta.metadata["status"] == 200
                for _ in range(8):
                    frame = await receive_frame()
                    assert frame.frame_type is RelayFrameType.DATA
                assert sent.empty()
                assert not task.done()
                while frame.frame_type is RelayFrameType.DATA:
                    await transport._receive(
                        socket,
                        RelayFrame(
                            RelayFrameType.WINDOW_UPDATE,
                            stream_id="asset",
                        ),
                    )
                    frame = await receive_frame()
                assert frame.frame_type is RelayFrameType.END
                await task
        except TimeoutError:
            pytest.fail(
                f"Timed out after {len(frames)} frames "
                f"(Relay task done: {task.done()})",
            )
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        chunks = [f.payload for f in frames if f.frame_type == "data"]
        assert b"".join(chunks) == content
        assert max(map(len, chunks)) <= 64 * 1024
        index.write_text("<html>release two</html>")
        assert (await client.get(f"/api{prefix}/bundle.js")).status_code == 409
