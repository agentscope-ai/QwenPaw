# -*- coding: utf-8 -*-
"""Remote agents: access policy, forwarding rules, storage and SSH argv."""

import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from starlette.requests import Request

from qwenpaw.app import auth
from qwenpaw.app.routers import remote_agents as router_module
from qwenpaw.remote_agents import manager as manager_module
from qwenpaw.remote_agents import ssh, store
from qwenpaw.remote_agents.manager import (
    RemoteAgentManager,
    RemoteServiceError,
    route_allowed,
)


def _request(
    *,
    peer="127.0.0.1",
    host="127.0.0.1:8088",
    headers=None,
    user=None,
    path="/api/remote-agents",
    method="GET",
    query=b"",
    body=b"",
):
    raw = [
        (k.lower().encode(), v.encode()) for k, v in (headers or {}).items()
    ]
    raw.append((b"host", host.encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": query,
        "headers": raw,
        "client": (peer, 5000),
        "server": ("127.0.0.1", 8088),
        "scheme": "http",
        "state": {"user": user} if user else {},
    }
    sent = {"done": False}

    async def receive():
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


@pytest.fixture(autouse=True)
def _no_trusted_proxies(monkeypatch):
    config = SimpleNamespace(security=SimpleNamespace(allow_no_auth_hosts=[]))
    monkeypatch.setattr(auth, "_get_config_cached", lambda: (config, []))
    monkeypatch.setattr(auth, "CORS_ORIGINS", "")
    monkeypatch.delenv("QWENPAW_RUNTIME_INTERNAL_TOKEN", raising=False)


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({}, None),
        ({"host": "console.example"}, "not_local"),
        ({"host": "[::1]:8088", "peer": "::1"}, None),
        ({"peer": "10.0.0.5"}, "not_local"),
        ({"peer": "10.0.0.5", "user": "owner"}, None),
        ({"headers": {"X-Forwarded-For": "127.0.0.1"}}, "proxied"),
        ({"headers": {"X-Real-IP": "127.0.0.1"}}, "proxied"),
        ({"headers": {"Forwarded": "for=127.0.0.1"}}, "proxied"),
        ({"headers": {"Origin": "https://evil.example"}}, "cross_site"),
        (
            {"headers": {"Origin": "https://evil.example"}, "user": "owner"},
            "cross_site",
        ),
        ({"headers": {"Origin": "http://127.0.0.1:5173"}}, None),
        ({"headers": {"X-QwenPaw-Relay-Run": "x"}}, "relay"),
        ({"headers": {"X-QwenPaw-Runtime-Token": "x"}}, "relay"),
    ],
)
def test_access_policy(kwargs, reason):
    assert router_module.access_denial(_request(**kwargs)) == reason


def test_managed_runtime_never_uses_host_ssh(monkeypatch):
    monkeypatch.setenv("QWENPAW_RUNTIME_INTERNAL_TOKEN", "secret")
    request = _request(user="owner")
    assert router_module.access_denial(request) == "managed_runtime"


def test_relay_cannot_reach_remote_agents():
    from qwenpaw.remote_access.operation_dispatcher import CONSOLE_API_ROOTS

    assert "remote-agents" not in CONSOLE_API_ROOTS


@pytest.mark.parametrize(
    ("method", "path", "allowed"),
    [
        ("GET", "chats", True),
        ("PUT", "chats/abc", True),
        ("POST", "console/chat", True),
        ("POST", "console/chat/stop", True),
        ("POST", "console/upload", True),
        ("GET", "files/preview/tmp/a.png", True),
        ("GET", "console/chat", False),
        ("GET", "agents", False),
        ("PUT", "agents/default", False),
        ("POST", "models/active", False),
        ("GET", "chats/../agents", False),
        ("GET", "files/preview/../x", False),
    ],
)
def test_forwarded_operations(method, path, allowed):
    assert route_allowed(method, path) is allowed


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ENTRIES_PATH", tmp_path / "remote_agents.json")
    monkeypatch.setattr(
        store,
        "CREDENTIALS_PATH",
        tmp_path / "secret" / "remote_agent_credentials.json",
    )
    return tmp_path


def test_store_keeps_tokens_out_of_entries(isolated_store):
    service = store.RemoteService("devbox-8088", "devbox", 8088)
    store.save_registry(
        store.RemoteRegistry(
            {service.id: service},
            [store.RemoteAgentEntry(service.id, "default", "Default")],
        ),
    )
    store.save_token(service.id, "remote-token-value")

    entries = (isolated_store / "remote_agents.json").read_text()
    secret = isolated_store / "secret" / "remote_agent_credentials.json"
    assert "remote-token-value" not in entries
    assert "remote-token-value" not in secret.read_text()
    assert store.load_token(service.id) == "remote-token-value"
    loaded = store.load_registry()
    assert loaded.entry(service.id, "default").name == "Default"
    store.save_token(service.id, None)
    assert store.load_token(service.id) is None


def test_service_identity_preserves_host_and_port():
    endpoints = [
        ("me@devbox", 8088),
        ("me_devbox", 8088),
        ("me@devbox", 8089),
        ("a" * 80 + "x", 8088),
        ("a" * 80 + "y", 8088),
    ]
    ids = {store.service_id_for(host, port) for host, port in endpoints}
    assert len(ids) == len(endpoints)
    with pytest.raises(ValueError):
        store.validate_agent_id("../etc")


async def test_concurrent_connections_preserve_existing_entries(
    manager,
    monkeypatch,
):
    async def probe(service_id):
        return service_id

    monkeypatch.setattr(manager, "probe", probe)
    hosts = ["devbox", "me@devbox", "me_devbox", "other"]
    ids = await asyncio.gather(*(manager.connect(h, 8088) for h in hosts))
    assert ids[0] == "devbox-8088"  # The saved identity still owns its chats.
    assert len(set(ids)) == len(hosts)
    registry = store.load_registry()
    assert [registry.services[k].host for k in ids] == hosts
    assert registry.entry(ids[0], "default") is not None


@pytest.fixture
async def manager(isolated_store, monkeypatch):
    service = store.RemoteService("devbox-8088", "devbox", 8088)
    store.save_registry(
        store.RemoteRegistry(
            {service.id: service},
            [store.RemoteAgentEntry(service.id, "default", "Default")],
        ),
    )
    store.save_token(service.id, "remote-token")
    instance = RemoteAgentManager()

    async def fixed_port(_service):
        return 18999

    monkeypatch.setattr(instance, "_port", fixed_port)
    yield instance
    await instance.close()


@respx.mock
async def test_forward_uses_service_credentials(manager):
    route = respx.post("http://127.0.0.1:18999/api/console/chat").mock(
        return_value=httpx.Response(
            200,
            text="data: hi\n\n",
            headers={"Set-Cookie": "instance=one; Path=/"},
        ),
    )
    request = _request(
        method="POST",
        path="/api/remote-agents/services/devbox-8088/proxy/console/chat",
        query=b"token=local-token&x=1",
        headers={
            "Authorization": "Bearer local-token",
            "Cookie": "session=local",
            "X-Agent-Id": "default",
            "Content-Type": "application/json",
        },
        body=b'{"stream":true}',
    )
    response = await manager.forward(request, "devbox-8088", "console/chat")
    assert response.status_code == 200
    sent = route.calls.last.request
    assert sent.headers["authorization"] == "Bearer remote-token"
    assert sent.headers["x-agent-id"] == "default"
    assert "cookie" not in sent.headers
    assert sent.url.params.get("token") is None
    assert sent.url.params.get("x") == "1"
    assert json.loads(sent.content) == {"stream": True}
    assert not manager._client.cookies


@respx.mock
async def test_forward_resolution_stays_on_the_selected_agent(manager):
    route = respx.get("http://127.0.0.1:18999/api/chats/resolve")
    request = _request(headers={"X-Agent-Id": "default"})
    route.respond(json={"agent_id": "default", "chat": {"id": "shared"}})
    result = await manager.forward(request, "devbox-8088", "chats/resolve")
    assert json.loads(result.body)["chat"]["id"] == "shared"
    route.respond(json={"agent_id": "reviewer", "chat": {"id": "elsewhere"}})
    with pytest.raises(RemoteServiceError) as exc:
        await manager.forward(request, "devbox-8088", "chats/resolve")
    assert exc.value.status == 404


@respx.mock
async def test_forward_rejects_unadded_agents(manager):
    request = _request(headers={"X-Agent-Id": "reviewer"})
    with pytest.raises(RemoteServiceError) as exc:
        await manager.forward(request, "devbox-8088", "chats")
    assert exc.value.code == "unknown_remote_agent"
    with pytest.raises(RemoteServiceError) as exc:
        await manager.forward(request, "other-8088", "files/preview/a")
    assert exc.value.code == "unknown_service"


@respx.mock
async def test_remote_login_expiry_is_not_a_local_401(manager):
    respx.get("http://127.0.0.1:18999/api/chats").mock(
        return_value=httpx.Response(401, json={"detail": "expired"}),
    )
    request = _request(headers={"X-Agent-Id": "default"})
    with pytest.raises(RemoteServiceError) as exc:
        await manager.forward(request, "devbox-8088", "chats")
    assert exc.value.status == 424
    assert exc.value.code == "remote_login_required"


async def test_remove_last_entry_forgets_service(manager):
    state = await manager.remove_agent("devbox-8088", "default")
    assert state == {"services": [], "agents": []}
    assert store.load_token("devbox-8088") is None


async def test_release_waits_for_an_opening_tunnel(
    isolated_store,
    monkeypatch,
):
    service = store.RemoteService("fixture", "devbox", 8088)
    store.save_registry(store.RemoteRegistry({service.id: service}, []))
    starting = asyncio.Event()
    ready = asyncio.Event()
    tunnel = SimpleNamespace(local_port=None, stop=AsyncMock())

    async def start():
        starting.set()
        await ready.wait()
        tunnel.local_port = 18000

    tunnel.start = start
    monkeypatch.setattr(manager_module, "SshTunnel", lambda *_: tunnel)
    instance = RemoteAgentManager()
    try:
        opening = asyncio.create_task(instance._port(service))
        await asyncio.wait_for(starting.wait(), 2)
        closing = asyncio.create_task(instance.release_service(service.id))
        # The registry can already release the entry before SSH is ready.
        async with asyncio.timeout(2):
            while (await instance.registry()).services:
                await asyncio.sleep(0)
        ready.set()
        await asyncio.gather(opening, closing)
        tunnel.stop.assert_awaited_once()
        assert not instance._tunnels
    finally:
        ready.set()
        await instance.close()


def test_ssh_argv_pins_loopback_and_host():
    tunnel = ssh.SshTunnel("devbox", 8088)
    argv = tunnel.argv(40000)
    assert argv[argv.index("-L") + 1] == "127.0.0.1:40000:127.0.0.1:8088"
    assert argv[-2:] == ["--", "devbox"]
    assert "BatchMode=yes" in argv
    with pytest.raises(ValueError):
        ssh.validate_host("-oProxyCommand=touch /tmp/x")
    with pytest.raises(ValueError):
        ssh.validate_host("host name")


def test_list_ssh_hosts_reads_config_only(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.write_text(
        "Host devbox gpu-*\n  HostName 10.0.0.2\nHost !bad prod\nHost *\n",
    )
    monkeypatch.setenv(ssh.SSH_COMMAND_ENV, f"ssh -F {config}")
    assert ssh.list_ssh_hosts() == ["devbox", "prod"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell script")
async def test_tunnel_reports_host_key_failure(tmp_path, monkeypatch):
    fake = tmp_path / "fake-ssh"
    fake.write_text(
        "#!/bin/sh\necho 'Host key verification failed.' >&2\nexit 255\n",
    )
    fake.chmod(0o755)
    monkeypatch.setenv(ssh.SSH_COMMAND_ENV, str(fake))
    tunnel = ssh.SshTunnel("devbox", 8088)
    with pytest.raises(ssh.TunnelError) as exc:
        await tunnel.start(timeout=5)
    assert exc.value.code == "ssh_host_key"
    assert not tunnel.alive


def test_manager_module_has_no_wildcard_routes():
    # Agent configuration stays on the remote service.
    patterns = [p.pattern for _m, p in manager_module._ROUTES]
    assert not any(p.startswith("agents") for p in patterns)


async def test_release_keeps_services_with_entries(manager):
    state = await manager.release_service("devbox-8088")
    assert [s["id"] for s in state["services"]] == ["devbox-8088"]
    assert store.load_token("devbox-8088") == "remote-token"


_REMOTE_LIST = {
    "agents": [
        {
            "id": "default",
            "name": "Default",
            "description": "remote default",
            "enabled": True,
            "backend": "qwenpaw",
            "backend_capabilities": {"workspace_ui": True},
            "workspace_dir": "/srv/remote/default",
        },
        {
            "id": "coder",
            "name": "Coder",
            "description": "",
            "enabled": True,
            "backend": "codex",
            "backend_status": "available",
            "backend_capabilities": {"attachments": True, "commands": []},
            "backend_model": "gpt-x",
        },
    ],
}


@respx.mock
async def test_added_agents_keep_the_remote_backend(manager):
    respx.get("http://127.0.0.1:18999/api/agents").mock(
        return_value=httpx.Response(200, json=_REMOTE_LIST),
    )
    # The caller only names agents; metadata comes from the remote list.
    state = await manager.add_agents("devbox-8088", [("coder", "")])
    coder = next(a for a in state["agents"] if a["agent_id"] == "coder")
    assert coder["backend"] == "codex"
    assert coder["backend_model"] == "gpt-x"
    assert coder["backend_capabilities"] == {
        "attachments": True,
        "commands": [],
    }
    assert coder["name"] == "Coder"
    # Remote paths are not kept here.
    assert "workspace_dir" not in coder
    # Saved metadata survives a restart without reaching the remote.
    described = await RemoteAgentManager().describe()
    saved = next(a for a in described["agents"] if a["agent_id"] == "coder")
    assert saved["backend"] == "codex"


@respx.mock
async def test_listing_refreshes_saved_metadata(manager):
    respx.get("http://127.0.0.1:18999/api/agents").mock(
        return_value=httpx.Response(200, json=_REMOTE_LIST),
    )
    await manager.remote_agents("devbox-8088")
    entry = store.load_registry().entry("devbox-8088", "default")
    assert entry.meta["backend"] == "qwenpaw"
    assert entry.meta["description"] == "remote default"


@respx.mock
async def test_add_rejects_agents_missing_on_the_remote(manager):
    respx.get("http://127.0.0.1:18999/api/agents").mock(
        return_value=httpx.Response(200, json=_REMOTE_LIST),
    )
    with pytest.raises(RemoteServiceError) as exc:
        await manager.add_agents("devbox-8088", [("ghost", "Ghost")])
    assert exc.value.code == "unknown_remote_agent"
    assert store.load_registry().entry("devbox-8088", "ghost") is None


@respx.mock
async def test_chat_context_names_the_remote_agent(manager):
    route = respx.post("http://127.0.0.1:18999/api/console/chat").mock(
        return_value=httpx.Response(200, text="data: hi\n\n"),
    )
    body = {
        "stream": True,
        "request_context": {
            "agent_id": "remote:devbox-8088:default",
            "session_project_dirs": [{"path": "/home/me/local-project"}],
            "session_project_dir": "/home/me/local-project",
            "approval_level": "STRICT",
        },
    }
    request = _request(
        method="POST",
        path="/api/remote-agents/services/devbox-8088/proxy/console/chat",
        headers={"X-Agent-Id": "default", "Content-Type": "application/json"},
        body=json.dumps(body).encode(),
    )
    await manager.forward(request, "devbox-8088", "console/chat")
    sent = json.loads(route.calls.last.request.content)
    assert sent["request_context"] == {
        "agent_id": "default",
        "approval_level": "STRICT",
    }
