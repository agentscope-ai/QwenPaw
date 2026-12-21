# -*- coding: utf-8 -*-
"""Platform login, binding, and mobile handoff for the Console."""

from __future__ import annotations

import re
import sys
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from ...constant import EnvVarLoader, SECRET_DIR
from ...remote_access.platform_client import RelayPlatformError
from ...remote_access.run_state import RelayRuns
from ...remote_access.runtime import PlatformRuntimeConnection
from ...tauri.env import DESKTOP_APP_ENV, DESKTOP_CORS_ORIGINS
from ...utils.http import is_loopback_host, probe_host_for_bind_host
from ..auth import (
    is_trusted_proxy,
    platform_runtime_headers,
    runtime_token_matches,
)
from ..base_path import get_runtime_base_path

router = APIRouter(prefix="/remote-access/platform", tags=["Platform"])
callback_router = APIRouter()
runtime_router = APIRouter(
    prefix="/api/remote-access",
    include_in_schema=False,
)


class LoginBody(BaseModel):
    """Start one PKCE login in the selected Platform environment."""

    name: str = Field(min_length=1, max_length=128)


class ApprovalBody(BaseModel):
    """Verification code shown on the phone before login approval."""

    verification_code: str = Field(pattern=r"^\d{6}$")


def create_local_platform_connection(
    host: str,
    port: int,
    runs: RelayRuns,
) -> PlatformRuntimeConnection:
    """Connect Relay to this server's listener and active mount."""
    base_url = httpx.URL(
        scheme="http",
        host=probe_host_for_bind_host(host),
        port=port,
        path=get_runtime_base_path(),
    )
    return PlatformRuntimeConnection(
        SECRET_DIR,
        lambda: (str(base_url), platform_runtime_headers()),
        runs=runs,
    )


def detect_platform_managed() -> bool:
    # Resumed Linux sandboxes can predate the launch environment variable.
    if EnvVarLoader.get_bool("QWENPAW_PLATFORM_MANAGED"):
        return True
    return (
        sys.platform.startswith("linux")
        and Path("/tmp/qwenpaw-platform-managed").is_file()
    )


def is_platform_managed() -> bool:
    return detect_platform_managed()


def app_platform_managed(app) -> bool:
    cached = getattr(getattr(app, "state", None), "platform_managed", None)
    if cached is None:
        return EnvVarLoader.get_bool("QWENPAW_PLATFORM_MANAGED")
    return bool(cached)


def platform_base_for_request(request: Request) -> str | None:
    """Resolve the official Platform origin for a hosted Console request."""
    candidates = [
        *request.headers.getlist("x-forwarded-host"),
        request.headers.get("host", ""),
        request.url.hostname or "",
    ]
    for raw in candidates:
        host = raw.strip().lower().split(":", 1)[0]
        if host == "platform.agentscope.io" or host.endswith(
            ".platform.agentscope.io",
        ):
            return "https://platform.agentscope.io"
    return None


def is_hosted_platform_request(request: Request) -> bool:
    return app_platform_managed(request.app) or _via_platform_gateway(request)


def _via_platform_gateway(request: Request) -> bool:
    hosts = request.headers.getlist("x-forwarded-host")
    if len(hosts) != 1 or not is_trusted_proxy(request):
        return False
    console = re.fullmatch(
        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.qwenpaw\."
        r"(platform\.agentscope\.io)",
        hosts[0].lower(),
    )
    return bool(
        console and (request.url.hostname or "").endswith(f".{console[1]}"),
    )


async def _service(request: Request) -> PlatformRuntimeConnection:
    scoped = getattr(request.state, "platform_connection", None)
    if scoped is not None:
        return scoped
    if app_platform_managed(request.app) or _via_platform_gateway(request):
        raise HTTPException(
            status_code=403,
            detail="Use the hosted Platform session instead of a Relay node",
        )
    service = getattr(request.app.state, "platform_connection", None)
    if service is None:
        server = request.scope.get("server")
        if not server:
            raise HTTPException(status_code=503, detail="No Runtime endpoint")
        host, port = server
        service = create_local_platform_connection(
            host,
            port,
            request.app.state.relay_runs,
        )
        request.app.state.platform_connection = service
        await service.start()
    return service


@runtime_router.post("/relay-runs/{node_id}")
async def sync_runs(
    node_id: UUID,
    finished: list[str],
    request: Request,
) -> dict[str, list[str]]:
    """Share task lifetimes only with the owning Hub control plane."""
    if not runtime_token_matches(
        EnvVarLoader.get_str("QWENPAW_RUNTIME_INTERNAL_TOKEN", ""),
        request.headers.get("X-QwenPaw-Runtime-Token", ""),
    ):
        raise HTTPException(status_code=403, detail="Invalid Runtime token")
    runs = request.app.state.relay_runs
    runs.select_node(str(node_id))
    runs.acknowledge(finished)
    return runs.report()


def _same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    expected = urlsplit(str(request.base_url))
    if (
        origin in DESKTOP_CORS_ORIGINS
        and EnvVarLoader.get_bool(DESKTOP_APP_ENV)
        and is_loopback_host(expected.hostname or "")
    ):
        return
    if origin is not None and origin != (
        f"{expected.scheme}://{expected.netloc}"
    ):
        raise HTTPException(status_code=403, detail="Invalid request origin")


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, RelayPlatformError):
        return HTTPException(
            status_code=409 if exc.status_code == 401 else exc.status_code,
            detail=str(exc),
        )
    return HTTPException(status_code=409, detail=str(exc))


@router.get("")
async def status(request: Request) -> dict:
    """Show account identity separately from live transport status."""
    service = await _service(request)
    return {
        **asdict(await service.account.status()),
        "transport_status": service.supervisor.status,
        "transport_error": service.supervisor.transport_error,
    }


@router.post("/reconnect", status_code=204)
async def reconnect(request: Request) -> Response:
    """Retry a waiting Relay connection with its existing binding."""
    _same_origin(request)
    (await _service(request)).supervisor.retry_now()
    return Response(status_code=204)


@router.post("/login")
async def login(body: LoginBody, request: Request) -> dict:
    """Sign in without creating another standalone local account."""
    _same_origin(request)
    mount = request.scope.get("root_path", "").rstrip("/")
    try:
        result = await (await _service(request)).account.start(
            platform_url=EnvVarLoader.get_str(
                "QWENPAW_PLATFORM_URL",
                "https://platform.agentscope.io",
            ),
            name=body.name.strip(),
            callback_origin=str(request.base_url).removesuffix(f"{mount}/"),
            callback_base_path=mount,
        )
        prepare = getattr(request.state, "prepare_platform_login", None)
        if prepare is not None:
            try:
                await prepare()
            except Exception:
                (await _service(request)).account.cancel_login()
                raise
        return asdict(result)
    except (ValueError, RelayPlatformError) as exc:
        raise _error(exc) from exc


@router.post("/bind")
async def bind(request: Request) -> dict:
    """Retry registration using the current protected cloud session."""
    _same_origin(request)
    service = await _service(request)
    try:
        result = await service.account.bind()
        await service.close()
        await service.start()
        return asdict(result)
    except (ValueError, RelayPlatformError) as exc:
        raise _error(exc) from exc


@router.post("/mobile")
async def mobile(request: Request) -> dict:
    """Issue a short-lived, single-use QR login, never a Node token."""
    _same_origin(request)
    try:
        return await (await _service(request)).mobile_login()
    except (ValueError, RelayPlatformError) as exc:
        raise _error(exc) from exc


@router.api_route("/mobile/{request_id}", methods=["GET", "DELETE"])
async def mobile_status(request_id: UUID, request: Request) -> dict:
    """Read or cancel this user's pending mobile login."""
    _same_origin(request)
    try:
        return dict(
            await (await _service(request)).account.account_request(
                request.method,
                f"/api/v1/qwenpaw-web/login-requests/{request_id}",
            ),
        )
    except (ValueError, RelayPlatformError) as exc:
        raise _error(exc) from exc


@router.post("/mobile/{request_id}/approve")
async def approve(
    request_id: UUID,
    body: ApprovalBody,
    request: Request,
) -> dict:
    """Approve the phone shown in the current local Console session."""
    _same_origin(request)
    try:
        return dict(
            await (await _service(request)).account.account_request(
                "POST",
                f"/api/v1/qwenpaw-web/login-requests/{request_id}/approve",
                body.model_dump(),
            ),
        )
    except (ValueError, RelayPlatformError) as exc:
        raise _error(exc) from exc


@router.post("/logout")
async def logout(request: Request) -> dict:
    """End only the Console's cloud login, leaving Node binding explicit."""
    _same_origin(request)
    try:
        await (await _service(request)).account.logout()
    except (ValueError, RelayPlatformError) as exc:
        raise _error(exc) from exc
    return {"ok": True}


@router.delete("")
async def disconnect(request: Request) -> dict:
    """Revoke only this binding, preserving other devices and accounts."""
    _same_origin(request)
    service = await _service(request)
    try:
        return {"remote_cleanup_confirmed": await service.disconnect()}
    except OSError as exc:
        raise HTTPException(
            status_code=409,
            detail="Could not remove the local Platform binding",
        ) from exc


@callback_router.get("/callback/{nonce}", response_class=HTMLResponse)
async def callback(
    nonce: str,
    state: str,
    code: str,
    request: Request,
) -> HTMLResponse:
    """Complete a validated Console PKCE callback from Platform."""
    try:
        service = await _service(request)
        result = await service.account.complete_oauth(
            nonce=nonce,
            state_value=state,
            code=code,
        )
        await service.start()
    except (ValueError, RelayPlatformError) as exc:
        raise _error(exc) from exc
    message = "Platform connected. Return to QwenPaw."
    if result.status == "recovery_required":
        message = (
            "Signed in to Platform, but the local node credential is missing. "
            "Return to QwenPaw, select Disconnect node under Platform account, "
            "then sign in again."
        )
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8>"
        "<title>QwenPaw Platform</title>"
        f"<p>{message}</p>",
        headers={"Cache-Control": "no-store"},
    )
