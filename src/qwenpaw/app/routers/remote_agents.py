# -*- coding: utf-8 -*-
"""Remote agents reached over this service's own SSH identity.

Every route uses the operating-system account running this QwenPaw service,
so access is limited to its owner: an authenticated Console user, or a
direct loopback caller when login is off. Managed/hosted runtimes, Relay
calls, cross-site pages and proxied network callers are refused on the
server, whatever the Console shows.
"""

from __future__ import annotations

import getpass
import os
import socket
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...remote_agents.manager import RemoteAgentManager, RemoteServiceError
from ...remote_agents.ssh import list_ssh_hosts
from ...utils.io_utils import run_sync_io
from ..auth import (
    _RUNTIME_TOKEN_ENV,
    is_cross_site_request,
    is_loopback_ip,
    resolve_client_ip,
)

_PROXY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")
_RELAY_HEADERS = ("x-qwenpaw-runtime-token", "x-qwenpaw-relay-run")


@asynccontextmanager
async def lifespan(app):
    app.state.remote_agent_manager = RemoteAgentManager()
    try:
        yield
    finally:
        await app.state.remote_agent_manager.close()


router = APIRouter(
    prefix="/remote-agents",
    tags=["remote-agents"],
    lifespan=lifespan,
)


def access_denial(request: Request) -> str | None:
    """Return why this caller may not use the host's SSH identity."""
    if os.environ.get(_RUNTIME_TOKEN_ENV):
        return "managed_runtime"
    if any(request.headers.get(name) for name in _RELAY_HEADERS):
        return "relay"
    if is_cross_site_request(request):
        return "cross_site"
    if getattr(request.state, "user", None):
        # AuthMiddleware verified the owner's token for this request.
        return None
    peer = request.client.host if request.client else ""
    # An unauthenticated local console must reach the API at a loopback
    # address as well as from one. A DNS hostname is not a local identity.
    if not is_loopback_ip(peer) or not is_loopback_ip(
        request.url.hostname or "",
    ):
        return "not_local"
    if any(request.headers.get(name) for name in _PROXY_HEADERS):
        # A local reverse proxy may be serving network callers.
        return "proxied"
    if not is_loopback_ip(resolve_client_ip(request)):
        return "not_local"
    return None


def require_owner(request: Request) -> RemoteAgentManager:
    reason = access_denial(request)
    if reason:
        raise HTTPException(
            403,
            {
                "code": f"remote_agents_{reason}",
                "message": "Remote agents are only available to the owner "
                "of this QwenPaw service",
            },
        )
    return request.app.state.remote_agent_manager


def _error(exc: RemoteServiceError) -> JSONResponse:
    return JSONResponse(
        {"detail": exc.message, "code": exc.code},
        status_code=exc.status,
    )


class ConnectBody(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=8088, ge=1, le=65535)


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=1, max_length=1024)


class AgentChoice(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(default="", max_length=256)


class AddAgentsBody(BaseModel):
    agents: list[AgentChoice] = Field(min_length=1, max_length=200)


@router.get("/capability")
async def capability(request: Request):
    """Whether this caller may connect, and where SSH would start from."""
    reason = access_denial(request)
    if reason:
        return {"available": False, "reason": reason}
    return {
        "available": True,
        "origin": {"host": socket.gethostname(), "user": getpass.getuser()},
    }


@router.get("")
async def state(manager: RemoteAgentManager = Depends(require_owner)):
    return await manager.describe()


@router.get("/ssh-hosts")
async def ssh_hosts(_manager: RemoteAgentManager = Depends(require_owner)):
    return {"hosts": await run_sync_io(list_ssh_hosts)}


@router.post("/services")
async def connect(
    body: ConnectBody,
    manager: RemoteAgentManager = Depends(require_owner),
):
    try:
        return await manager.connect(body.host, body.port)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RemoteServiceError as exc:
        return _error(exc)


@router.post("/services/{service_id}/reconnect")
async def reconnect(
    service_id: str,
    manager: RemoteAgentManager = Depends(require_owner),
):
    try:
        return await manager.reconnect(service_id)
    except RemoteServiceError as exc:
        return _error(exc)


@router.post("/services/{service_id}/login")
async def login(
    service_id: str,
    body: LoginBody,
    manager: RemoteAgentManager = Depends(require_owner),
):
    try:
        return await manager.login(service_id, body.username, body.password)
    except RemoteServiceError as exc:
        return _error(exc)


@router.get("/services/{service_id}/agents")
async def remote_agents(
    service_id: str,
    manager: RemoteAgentManager = Depends(require_owner),
):
    try:
        return {"agents": await manager.remote_agents(service_id)}
    except RemoteServiceError as exc:
        return _error(exc)


@router.post("/services/{service_id}/agents")
async def add_agents(
    service_id: str,
    body: AddAgentsBody,
    manager: RemoteAgentManager = Depends(require_owner),
):
    try:
        return await manager.add_agents(
            service_id,
            [(item.id, item.name) for item in body.agents],
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RemoteServiceError as exc:
        return _error(exc)


@router.delete("/services/{service_id}/agents/{agent_id}")
async def remove_agent(
    service_id: str,
    agent_id: str,
    manager: RemoteAgentManager = Depends(require_owner),
):
    return await manager.remove_agent(service_id, agent_id)


@router.delete("/services/{service_id}")
async def release_service(
    service_id: str,
    manager: RemoteAgentManager = Depends(require_owner),
):
    """Close a connection opened in the dialog if nothing was added."""
    return await manager.release_service(service_id)


@router.api_route(
    "/services/{service_id}/proxy/{path:path}",
    methods=["GET", "HEAD", "POST", "PUT", "DELETE"],
    include_in_schema=False,
)
async def proxy(
    service_id: str,
    path: str,
    request: Request,
    manager: RemoteAgentManager = Depends(require_owner),
):
    try:
        return await manager.forward(request, service_id, path)
    except RemoteServiceError as exc:
        return _error(exc)
