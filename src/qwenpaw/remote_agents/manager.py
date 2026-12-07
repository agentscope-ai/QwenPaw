# -*- coding: utf-8 -*-
"""Connect, authorize and forward Console calls to remote QwenPaw services."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from ..utils.io_utils import run_sync_io
from . import store
from .ssh import SshTunnel, TunnelError, validate_host, validate_port

logger = logging.getLogger(__name__)

# Operations the first version forwards, relative to the remote ``/api``.
# Agent configuration, models and skills stay managed on the remote.
_ROUTES: tuple[tuple[frozenset[str], re.Pattern[str]], ...] = tuple(
    (frozenset(methods), re.compile(pattern))
    for methods, pattern in (
        ({"GET", "POST", "PUT", "DELETE"}, r"chats(/[^?#]*)?"),
        ({"POST"}, r"console/chat"),
        ({"POST"}, r"console/chat/stop"),
        ({"POST"}, r"console/upload"),
        ({"GET", "HEAD"}, r"files/preview/.+"),
    )
)
# Agent-free reads: <img>/<a> previews cannot send an agent header.
_AGENT_FREE = re.compile(r"files/preview/.+")
_REQUEST_HEADERS = (
    "accept",
    "content-type",
    "range",
    "last-event-id",
    "x-chat-id",
    "x-root-session-id",
)
_RESPONSE_HEADERS = (
    "content-type",
    "content-encoding",
    "content-disposition",
    "content-range",
    "accept-ranges",
    "cache-control",
    "etag",
    "last-modified",
)
_UNREACHABLE = (
    httpx.ConnectError,
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.ConnectTimeout,
)


class RemoteServiceError(Exception):
    """A failure the Console can show next to the remote service."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def route_allowed(method: str, path: str) -> bool:
    if any(part in {"", ".", ".."} for part in path.split("/")):
        return False
    return any(
        method in methods and pattern.fullmatch(path)
        for methods, pattern in _ROUTES
    )


class RemoteAgentManager:
    """Owns the tunnels this service started and forwards through them."""

    def __init__(self) -> None:
        self._tunnels: dict[str, SshTunnel] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._state: dict[str, dict[str, Any]] = {}
        self._client = httpx.AsyncClient(
            # Tunnels share the loopback hostname; cookies do not distinguish
            # ports. Only the selected service's bearer token is forwarded.
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())),
            timeout=httpx.Timeout(10.0, read=None, write=60.0),
            trust_env=False,
            follow_redirects=False,
        )

    async def close(self) -> None:
        tunnels, self._tunnels = self._tunnels, {}
        for tunnel in tunnels.values():
            with contextlib.suppress(Exception):
                await tunnel.stop()
        await self._client.aclose()

    # -- registry ---------------------------------------------------------

    async def registry(self) -> store.RemoteRegistry:
        return await run_sync_io(store.load_registry)

    async def describe(self) -> dict[str, Any]:
        registry = await self.registry()
        return {
            "services": [
                self._service_view(service)
                for service in registry.services.values()
            ],
            "agents": [
                {
                    **entry.meta,
                    "service_id": entry.service_id,
                    "agent_id": entry.agent_id,
                    "name": entry.name,
                }
                for entry in registry.agents
            ],
        }

    def _service_view(self, service: store.RemoteService) -> dict[str, Any]:
        tunnel = self._tunnels.get(service.id)
        state = dict(self._state.get(service.id, {"state": "idle"}))
        if state.get("state") == "ready" and not (tunnel and tunnel.alive):
            state = {
                "state": "disconnected",
                "error_code": "ssh_disconnected",
                "error_message": "SSH connection closed",
            }
        return {
            "id": service.id,
            "host": service.host,
            "port": service.port,
            **state,
        }

    async def _service(self, service_id: str) -> store.RemoteService:
        service = (await self.registry()).services.get(service_id)
        if service is None:
            raise RemoteServiceError(
                404,
                "unknown_service",
                "Remote service is not connected",
            )
        return service

    # -- tunnels ----------------------------------------------------------

    async def _port(self, service: store.RemoteService) -> int:
        lock = self._locks.setdefault(service.id, asyncio.Lock())
        async with lock:
            tunnel = self._tunnels.get(service.id)
            if tunnel and tunnel.alive and tunnel.local_port:
                return tunnel.local_port
            # Removal may have completed while this request waited for SSH.
            await self._service(service.id)
            tunnel = SshTunnel(service.host, service.port)
            try:
                await tunnel.start()
            except TunnelError as exc:
                self._record(service.id, "error", exc.code, exc.message)
                raise RemoteServiceError(502, exc.code, exc.message) from exc
            finally:
                if tunnel.local_port is None:
                    await tunnel.stop()
            self._tunnels[service.id] = tunnel
            logger.info(
                "Remote agents: SSH tunnel to %s ready (remote port %s)",
                service.host,
                service.port,
            )
            assert tunnel.local_port is not None
            return tunnel.local_port

    async def _drop_tunnel(self, service_id: str) -> None:
        lock = self._locks.get(service_id)
        if lock is not None:
            async with lock:
                tunnel = self._tunnels.pop(service_id, None)
                if tunnel is not None:
                    await tunnel.stop()

    def _record(
        self,
        service_id: str,
        state: str,
        code: str | None = None,
        message: str | None = None,
    ) -> None:
        self._state[service_id] = {
            "state": state,
            **({"error_code": code} if code else {}),
            **({"error_message": message} if message else {}),
        }

    async def _headers(self, service_id: str) -> dict[str, str]:
        token = await run_sync_io(store.load_token, service_id)
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _unreachable(self, service: store.RemoteService) -> RemoteServiceError:
        tunnel = self._tunnels.get(service.id)
        if tunnel is None or not tunnel.alive:
            code = "ssh_disconnected"
            message = "SSH connection closed"
        else:
            code = "remote_service_unreachable"
            message = (
                f"SSH connected, but no QwenPaw answered on the remote "
                f"127.0.0.1:{service.port}"
            )
        self._record(service.id, "error", code, message)
        return RemoteServiceError(502, code, message)

    async def _call(
        self,
        service: store.RemoteService,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> httpx.Response:
        port = await self._port(service)
        headers = {
            **await self._headers(service.id),
            **kwargs.pop("headers", {}),
        }
        try:
            return await self._client.request(
                method,
                f"http://127.0.0.1:{port}/api/{path}",
                headers=headers,
                **kwargs,
            )
        except _UNREACHABLE as exc:
            raise self._unreachable(service) from exc

    # -- public operations ------------------------------------------------

    async def connect(self, host: str, port: int) -> dict[str, Any]:
        """Register (or reuse) a service, open its tunnel and probe it."""
        host = validate_host(host)
        port = validate_port(port)

        def register(registry: store.RemoteRegistry) -> str:
            for saved in registry.services.values():
                if saved.host == host and saved.port == port:
                    return saved.id
            service = store.RemoteService(
                store.service_id_for(host, port),
                host,
                port,
            )
            registry.services[service.id] = service
            store.save_registry(registry)
            return service.id

        service_id = await run_sync_io(store.update_registry, register)
        return await self.probe(service_id)

    async def reconnect(self, service_id: str) -> dict[str, Any]:
        await self._drop_tunnel(service_id)
        return await self.probe(service_id)

    async def probe(self, service_id: str) -> dict[str, Any]:
        service = await self._service(service_id)
        try:
            response = await self._call(service, "GET", "agents")
        except RemoteServiceError:
            return self._service_view(service)
        if response.status_code == 401:
            self._record(
                service.id,
                "login_required",
                "remote_login_required",
                "Sign in to the remote QwenPaw",
            )
        elif response.status_code == 200 and isinstance(
            _json(response).get("agents"),
            list,
        ):
            self._record(service.id, "ready")
            await self._refresh_meta(service.id, _json(response)["agents"])
        else:
            self._record(
                service.id,
                "error",
                "remote_incompatible",
                f"Remote QwenPaw answered HTTP {response.status_code}; "
                "it may be too old for remote agents",
            )
        return self._service_view(service)

    async def login(
        self,
        service_id: str,
        username: str,
        password: str,
    ) -> dict[str, Any]:
        service = await self._service(service_id)
        port = await self._port(service)
        try:
            response = await self._client.post(
                f"http://127.0.0.1:{port}/api/auth/login",
                json={"username": username, "password": password},
            )
        except _UNREACHABLE as exc:
            raise self._unreachable(service) from exc
        if response.status_code != 200:
            detail = _json(response).get("detail")
            raise RemoteServiceError(
                400 if response.status_code == 401 else response.status_code,
                "remote_login_failed",
                detail if isinstance(detail, str) else "Remote login failed",
            )
        token = _json(response).get("token")

        def save_login(registry: store.RemoteRegistry) -> None:
            if registry.services.get(service_id) != service:
                raise RemoteServiceError(
                    404,
                    "unknown_service",
                    "Remote service is not connected",
                )
            store.save_token(
                service_id,
                token if isinstance(token, str) else None,
            )

        await run_sync_io(store.update_registry, save_login)
        return await self.probe(service.id)

    async def remote_agents(self, service_id: str) -> list[dict[str, Any]]:
        service = await self._service(service_id)
        response = await self._call(service, "GET", "agents")
        if response.status_code == 401:
            self._record(
                service.id,
                "login_required",
                "remote_login_required",
                "Sign in to the remote QwenPaw",
            )
            raise RemoteServiceError(
                424,
                "remote_login_required",
                "Sign in to the remote QwenPaw",
            )
        agents = _json(response).get("agents")
        if response.status_code != 200 or not isinstance(agents, list):
            raise RemoteServiceError(
                502,
                "remote_incompatible",
                "Remote QwenPaw did not return an agent list",
            )
        self._record(service.id, "ready")
        await self._refresh_meta(service.id, agents)
        return [
            {
                **store.agent_meta(item),
                "id": item.get("id"),
                "name": item.get("name") or item.get("id"),
                "description": item.get("description") or "",
                "enabled": item.get("enabled", True),
            }
            for item in agents
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item.get("available_in_chat", True) is not False
        ]

    async def _refresh_meta(self, service_id: str, rows: list) -> None:
        """Keep saved entries in step with the remote agent list."""
        latest = {
            item["id"]: item
            for item in rows
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }

        def refresh(registry: store.RemoteRegistry) -> None:
            changed = False
            for entry in registry.agents:
                row = latest.get(entry.agent_id)
                if entry.service_id != service_id or row is None:
                    continue
                meta = store.agent_meta(row)
                if meta != entry.meta:
                    entry.meta = meta
                    changed = True
            if changed:
                store.save_registry(registry)

        if latest:
            await run_sync_io(store.update_registry, refresh)

    async def add_agents(
        self,
        service_id: str,
        agents: list[tuple[str, str]],
    ) -> dict[str, Any]:
        await self._service(service_id)
        agents = [(store.validate_agent_id(a), n) for a, n in agents]
        # Metadata comes from the remote list itself, never from the caller.
        rows = {row["id"]: row for row in await self.remote_agents(service_id)}
        missing = [agent_id for agent_id, _ in agents if agent_id not in rows]
        if missing:
            raise RemoteServiceError(
                404,
                "unknown_remote_agent",
                "The remote QwenPaw has no agent " + ", ".join(missing),
            )

        def add(registry: store.RemoteRegistry) -> None:
            if service_id not in registry.services:
                raise RemoteServiceError(
                    404,
                    "unknown_service",
                    "Remote service is not connected",
                )
            for agent_id, name in agents:
                row = rows[agent_id]
                name = name or row.get("name") or agent_id
                existing = registry.entry(service_id, agent_id)
                if existing is not None:
                    existing.name = name
                    existing.meta = store.agent_meta(row)
                    continue
                registry.agents.append(
                    store.RemoteAgentEntry(
                        service_id,
                        agent_id,
                        name,
                        store.agent_meta(row),
                    ),
                )
            store.save_registry(registry)

        await run_sync_io(store.update_registry, add)
        return await self.describe()

    async def release_service(self, service_id: str) -> dict:
        """Close and forget a service that has no added agents."""
        return await self.remove_agent(service_id, None)

    async def remove_agent(
        self,
        service_id: str,
        agent_id: str | None,
    ) -> dict:
        """Forget one entry; the last entry also closes its service."""

        def remove(registry: store.RemoteRegistry) -> bool:
            registry.agents = [
                a
                for a in registry.agents
                if not (a.service_id == service_id and a.agent_id == agent_id)
            ]
            unused = not any(
                a.service_id == service_id for a in registry.agents
            )
            if unused:
                registry.services.pop(service_id, None)
                store.save_token(service_id, None)
            store.save_registry(registry)
            return unused

        if await run_sync_io(store.update_registry, remove):
            await self._drop_tunnel(service_id)
            self._state.pop(service_id, None)
        return await self.describe()

    async def forward(
        self,
        request: Request,
        service_id: str,
        path: str,
    ) -> Response:
        """Forward one allowed Console call with the service's credentials."""
        method = request.method.upper()
        if not route_allowed(method, path):
            raise RemoteServiceError(
                403,
                "remote_operation_not_supported",
                "This operation is managed on the remote QwenPaw",
            )
        registry = await self.registry()
        service = registry.services.get(service_id)
        if service is None:
            raise RemoteServiceError(
                404,
                "unknown_service",
                "Remote service is not connected",
            )
        headers = {
            name: request.headers[name]
            for name in _REQUEST_HEADERS
            if name in request.headers
        }
        # Compressed bodies pass through untouched, so only ask the remote
        # for encodings this caller accepts.
        headers["accept-encoding"] = request.headers.get(
            "accept-encoding",
            "identity",
        )
        agent_id = request.headers.get("x-agent-id", "")
        if registry.entry(service_id, agent_id) is not None:
            headers["X-Agent-Id"] = agent_id
        elif not (
            not agent_id
            and _AGENT_FREE.fullmatch(path)
            and any(
                entry.service_id == service_id for entry in registry.agents
            )
        ):
            raise RemoteServiceError(
                403,
                "unknown_remote_agent",
                "This remote agent is not added here",
            )
        headers.update(await self._headers(service.id))
        params = [
            (key, value)
            for key, value in request.query_params.multi_items()
            if key != "token"
        ]
        # Stream uploaded attachments so A never needs a full copy in RAM.
        body: AsyncIterator[bytes] | bytes
        if path == "console/upload":
            body = request.stream()
        elif path == "console/chat":
            body = _remote_chat_body(await request.body(), agent_id)
        else:
            body = await request.body()
        port = await self._port(service)
        upstream = self._client.build_request(
            method,
            f"http://127.0.0.1:{port}/api/{path}",
            params=params,
            headers=headers,
            content=body or None,
        )
        try:
            response = await self._client.send(upstream, stream=True)
        except _UNREACHABLE as exc:
            raise self._unreachable(service) from exc
        if response.status_code == 401:
            await response.aclose()
            self._record(
                service.id,
                "login_required",
                "remote_login_required",
                "Sign in to the remote QwenPaw again",
            )
            raise RemoteServiceError(
                424,
                "remote_login_required",
                "Sign in to the remote QwenPaw again",
            )
        if path == "chats/resolve" and response.is_success:
            # QwenPaw's resolver can return a chat owned by another agent
            # on the same service. Remote links name a specific agent.
            try:
                await response.aread()
                resolved = _json(response)
            finally:
                await response.aclose()
            if resolved.get("agent_id") != agent_id:
                raise RemoteServiceError(
                    404,
                    "chat_not_found",
                    "Chat not found on the selected remote agent",
                )
            return JSONResponse(resolved)
        return StreamingResponse(
            response.aiter_raw(),
            status_code=response.status_code,
            headers={
                name: response.headers[name]
                for name in _RESPONSE_HEADERS
                if name in response.headers
            },
            background=BackgroundTask(response.aclose),
        )


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        value = response.json()
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


# Paths on this machine mean nothing (or the wrong thing) on the remote.
_LOCAL_ONLY_CONTEXT = ("session_project_dirs", "session_project_dir")


def _remote_chat_body(body: bytes, agent_id: str) -> bytes:
    """Make a chat turn's context name the remote agent, not this host's."""
    try:
        payload = json.loads(body)
    except ValueError:
        return body
    context = (
        payload.get("request_context") if isinstance(payload, dict) else None
    )
    if not isinstance(context, dict):
        return body
    for key in _LOCAL_ONLY_CONTEXT:
        context.pop(key, None)
    if "agent_id" in context:
        context["agent_id"] = agent_id
    return json.dumps(payload).encode()
