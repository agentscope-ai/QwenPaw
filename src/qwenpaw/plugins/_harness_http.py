# -*- coding: utf-8 -*-
"""One host-owned management gateway for active harness contributions."""

# HTTP integration bridges SDK contexts to host-owned route registration.
# pylint: disable=protected-access

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .activity import PluginBusyError
from .errors import SDKError
from .harnesses import HarnessLogin, HarnessOperationNotSupportedError
from .resources import ResourceOwner


class _Settings(BaseModel):
    settings: dict[str, Any] = Field(default_factory=dict)
    device_code: bool = False
    # ``settings`` is an unsaved draft of the device settings. A field that it
    # leaves empty is cleared, where an Agent's inherits the saved value.
    device_preview: bool = False
    expected_instances: list[dict[str, Any]] | None = None


def _merge_device_settings(entry, config, changes, expected_instances=None):
    fields = {field["name"]: field for field in entry.device_fields}
    defaults = config.setdefault("harness_defaults", {})
    if not isinstance(defaults, dict) or not isinstance(
        defaults.get(entry.spec.id, {}),
        dict,
    ):
        raise HTTPException(409, "Existing harness defaults must be an object")
    values = defaults.setdefault(entry.spec.id, {})
    if entry.spec.create is None:
        instances = changes.get("instances")
        if set(changes) != {"instances"} or not isinstance(instances, list):
            raise HTTPException(422, "Expected a list of Harness instances")
        if expected_instances != values.get("instances", []):
            raise HTTPException(409, {"code": "harness_instances_changed"})
        values["instances"] = instances
        return config
    for name, value in changes.items():
        if name not in fields:
            raise HTTPException(422, f"Unknown device setting: {name}")
        if value is None or value == "":
            values.pop(name, None)
            continue
        field = fields[name]
        kind = field.get("type", "text")
        valid = (
            (kind == "text" and isinstance(value, str))
            or (kind == "boolean" and type(value) is bool)
            or (kind == "select" and value in field.get("options", []))
            or (
                kind == "number"
                and type(value) in (int, float)
                and field.get("min", value) <= value <= field.get("max", value)
            )
        )
        if not valid:
            raise HTTPException(422, f"Invalid device setting: {name}")
        values[name] = value
    return config


def _console_capabilities(caps):
    result = asdict(caps)
    # A local file reader can receive upload paths in its prompt.
    result["attachments"] = caps.attachments or caps.attachment_paths
    return result


def backend_catalog(registry):
    """Describe backends without discovery, status calls or factories."""
    rows = [
        {
            "id": "qwenpaw",
            "label": "QwenPaw",
            "plugin_id": None,
            "status": "available",
            "capabilities": {},
            "config_fields": [],
        },
    ]
    for descriptor in registry.backend_registry.descriptors():
        rows.append(
            {
                "id": descriptor.id,
                "label": descriptor.label,
                "plugin_id": descriptor.plugin_id,
                "status": descriptor.status,
                "capabilities": (
                    _console_capabilities(descriptor.capabilities)
                    if descriptor.capabilities
                    else {}
                ),
                "config_fields": list(descriptor.config_fields),
                **(
                    {"settings_only": True} if descriptor.settings_only else {}
                ),
                **(
                    {"instance_of": descriptor.instance_of}
                    if descriptor.instance_of
                    else {}
                ),
            },
        )
    return rows


class _Gateway:
    def __init__(self, registry, app):
        self.registry, self.app = registry, app
        self.entries: dict[str, ResourceOwner] = {}
        self.routes = []

    def refresh(self):
        for route in self.routes:
            if route in self.app.router.routes:
                self.app.router.routes.remove(route)
        self.routes = []
        self.app.openapi_schema = None
        snapshot = dict(self.entries)
        router = APIRouter(prefix="/harnesses", tags=["harnesses"])

        def owner(provider_id, expected_owner):
            try:
                return self.registry.backend_registry.require(
                    provider_id,
                    owner=expected_owner,
                )
            except SDKError as exc:
                raise HTTPException(
                    409,
                    {"code": "backend_unavailable", "backend_id": provider_id},
                ) from exc

        async def authorized_entry(provider_id, request):
            from ..app.agent_context import get_agent_for_request

            await get_agent_for_request(request)
            if provider_id not in snapshot:
                raise HTTPException(404, "Backend is unavailable")
            return owner(provider_id, snapshot[provider_id])

        @router.get("/{provider_id}/device-settings")
        async def device_settings(provider_id: str, request: Request):
            entry = await authorized_entry(provider_id, request)
            return {
                "fields": entry.device_fields,
                "settings": entry.device_settings(),
            }

        @router.patch("/{provider_id}/device-settings")
        async def update_device_settings(
            provider_id: str,
            body: _Settings,
            request: Request,
        ):
            entry = await authorized_entry(provider_id, request)

            def merge(config):
                current = owner(provider_id, entry.owner)
                return _merge_device_settings(
                    current,
                    config,
                    body.settings,
                    body.expected_instances,
                )

            try:
                report = await request.app.state.plugin_loader.lifecycle.update_config(
                    entry.owner.plugin_id,
                    merge,
                )
            except PluginBusyError as exc:
                raise HTTPException(409, exc.detail) from exc
            if not report.ok:
                raise HTTPException(409, "; ".join(report.errors))
            return {"ok": True}

        async def dispatch(
            provider_id,
            request,
            operation,
            settings=None,
            **arguments,
        ):
            # Resolve the trusted Agent before constructing any backend.
            from ..app.agent_context import get_agent_for_request

            expected_owner = snapshot.get(provider_id)
            if expected_owner is None:
                raise HTTPException(
                    404,
                    {"code": "backend_unavailable", "backend_id": provider_id},
                )
            owner(provider_id, expected_owner)
            workspace = await get_agent_for_request(request)
            owner(provider_id, expected_owner)
            values = settings
            if values is None:
                from ..config.config import (
                    agent_backend_settings,
                    load_agent_config_async,
                )

                config = await load_agent_config_async(workspace.agent_id)
                owner(provider_id, expected_owner)
                values = agent_backend_settings(config, provider_id)
            try:
                result = await workspace.backend_runtime.call(
                    provider_id,
                    operation,
                    values,
                    **arguments,
                )
                entry = owner(provider_id, expected_owner)
            except HarnessOperationNotSupportedError as exc:
                raise HTTPException(
                    409,
                    {
                        "code": f"{operation}_not_supported",
                        "message": str(exc),
                    },
                ) from exc
            except PluginBusyError as exc:
                raise HTTPException(409, exc.detail) from exc
            except SDKError as exc:
                raise HTTPException(
                    409,
                    {"code": "backend_unavailable", "message": str(exc)},
                ) from exc
            return entry, result

        @router.get("")
        async def catalog(request: Request):
            from ..app.agent_context import get_agent_for_request

            await get_agent_for_request(request)
            return {"providers": backend_catalog(self.registry)[1:]}

        @router.post("/{provider_id}/status")
        async def status(
            provider_id: str,
            request: Request,
            body: _Settings | None = None,
        ):
            entry, result = await dispatch(
                provider_id,
                request,
                "status",
                body.settings if body is not None else None,
                device_preview=body is not None and body.device_preview,
            )
            return {
                **asdict(result),
                # Host admission is separate from vendor install/login state.
                "available": True,
                "id": entry.spec.id,
                "name": entry.spec.label,
                "capabilities": _console_capabilities(entry.spec.capabilities),
            }

        @router.post("/{provider_id}/login")
        async def login(provider_id: str, body: _Settings, request: Request):
            _, result = await dispatch(
                provider_id,
                request,
                "start_login",
                body.settings,
                device_code=body.device_code,
                device_preview=body.device_preview,
            )
            return result.data if isinstance(result, HarnessLogin) else result

        @router.post("/{provider_id}/logout")
        async def logout(provider_id: str, body: _Settings, request: Request):
            await dispatch(
                provider_id,
                request,
                "logout",
                body.settings,
                device_preview=body.device_preview,
            )
            return {"ok": True}

        @router.post("/{provider_id}/models")
        async def configured_models(
            provider_id: str,
            body: _Settings,
            request: Request,
        ):
            _, rows = await dispatch(
                provider_id,
                request,
                "models",
                body.settings,
                device_preview=body.device_preview,
            )
            return {"models": [asdict(row) for row in rows]}

        def listing(operation, key):
            async def endpoint(provider_id: str, request: Request):
                _, result = await dispatch(provider_id, request, operation)
                return {key: [asdict(item) for item in result]}

            return endpoint

        for suffix, operation, key in (
            ("models", "models", "models"),
            ("skills", "discover_skills", "skills"),
            ("mcp", "discover_mcp", "servers"),
        ):
            router.add_api_route(
                "/{provider_id}/" + suffix,
                listing(operation, key),
                methods=["GET"],
            )
        from .registry import _mount_plugin_http_on_app

        self.routes = _mount_plugin_http_on_app(
            self.app,
            router,
            full_path_prefix="/api",
            tags=["harnesses"],
        )


def install_gateway(registry, app):
    """Keep the host management API available even without contributions."""
    gateway = getattr(registry, "_harness_gateway", None)
    if gateway is None:
        gateway = registry._harness_gateway = _Gateway(registry, app)
    elif gateway.app is app:
        return gateway
    else:
        for route in gateway.routes:
            if route in gateway.app.router.routes:
                gateway.app.router.routes.remove(route)
        gateway.app.openapi_schema = None
        gateway.routes = []
        gateway.app = app
    gateway.refresh()
    return gateway


def activate_gateway(context, backend_id):
    registry = context._api._registry
    app = registry.get_plugin_http_app()
    if app is None:
        return
    gateway = install_gateway(registry, app)
    gateway.entries[backend_id] = context.resources.owner
    gateway.refresh()


def release_gateway(context, backend_id):
    registry = context._api._registry
    gateway = getattr(registry, "_harness_gateway", None)
    if gateway is not None:
        if gateway.entries.get(backend_id) == context.resources.owner:
            del gateway.entries[backend_id]
            gateway.refresh()
