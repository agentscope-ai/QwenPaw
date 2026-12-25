# -*- coding: utf-8 -*-
# pylint: disable=too-many-nested-blocks,too-many-branches,too-many-statements
"""API routes for built-in tools management."""

from __future__ import annotations

from enum import Enum
from typing import Any, List, Optional

from fastapi import APIRouter, Body, HTTPException, Path, Request
from pydantic import BaseModel, Field

from ...agents.tools.websearch import factory as search
from ...agents.tools.websearch.credentials import (
    InvalidSettings,
    SettingsConflict,
    builtin_api_key,
    plugin_settings,
    search_credential_path,
)
from ...config import load_config
from ...config.config import AgentProfileConfig, update_agent_config_async
from ...config.utils import mutate_config
from ...drivers.credentials.types import CredentialRecord
from ...governance.tool_registry import DEFAULT_REGISTRY
from ...security.secret_store import (
    is_encrypted,
    mask_secret_value,
    restore_masked_secret_value,
)
from ...utils.io_utils import run_sync_io
from ..driver_config_service import DriverConfigService
from ..utils import schedule_agent_reload

router = APIRouter(prefix="/tools", tags=["tools"])


class ToolConfigFieldType(str, Enum):
    """Tool configuration field types."""

    TEXT = "text"
    PASSWORD = "password"
    NUMBER = "number"
    BOOLEAN = "boolean"
    SELECT = "select"
    TEXTAREA = "textarea"


class ToolConfigField(BaseModel):
    """Tool configuration field definition."""

    name: str = Field(..., description="Field name")
    label: str = Field(..., description="Display label")
    type: ToolConfigFieldType = Field(
        ...,
        description="Field type",
    )
    required: bool = Field(
        default=False,
        description="Whether field is required",
    )
    placeholder: Optional[str] = Field(None, description="Placeholder text")
    help: Optional[str] = Field(None, description="Help text")
    options: Optional[List[str]] = Field(
        None,
        description="Options for select type",
    )
    default: Optional[Any] = Field(None, description="Default value")
    min: Optional[float] = Field(None, description="Minimum value for number")
    max: Optional[float] = Field(None, description="Maximum value for number")


class WebSearchBackendDescriptor(BaseModel):
    id: str
    label: str
    plugin_id: str | None = None
    status: str
    description: str = ""


class ToolInfo(BaseModel):
    """Tool information for API responses."""

    name: str = Field(..., description="Tool function name")
    enabled: bool = Field(..., description="Whether the tool is enabled")
    source_plugin_id: Optional[str] = None
    source_plugin_name: Optional[str] = None
    category: Optional[str] = None
    description: str = Field(default="", description="Tool description")
    async_execution: bool = Field(
        default=False,
        description="Whether to execute the tool asynchronously in background",
    )
    icon: str = Field(default="🔧", description="Emoji icon for the tool")
    web_search_backends: list[WebSearchBackendDescriptor] | None = None
    web_search_error: bool = False
    web_search_current: WebSearchBackendDescriptor | None = None
    requires_config: bool = Field(
        default=False,
        description="Whether tool requires configuration",
    )
    config_fields: Optional[list[ToolConfigField]] = Field(
        None,
        description="Configuration field definitions",
    )
    config_values: Optional[dict[str, Any]] = Field(
        None,
        description="Current configuration values (sensitive fields masked)",
    )


class ToolConfigUpdate(BaseModel):
    """Tool configuration update request."""

    config: dict[str, Any] = Field(
        default_factory=dict,
        description="Tool configuration key-value pairs",
    )


_BUILTIN_TOOL_CONFIG_FIELDS: dict[str, list[dict]] = {
    "web_search": [
        {
            "name": "provider",
            "label": "Provider",
            "type": "select",
            "options": list(search.BUILTINS),
            "default": "anysearch",
        },
        {
            "name": "api_key",
            "label": "API Key (optional)",
            "type": "password",
        },
    ],
}


def _builtin_credential_ref(tool_name: str, config: dict) -> str:
    """Return the credential-store ref for a builtin tool's password field,
    or "" when provider is missing/blank (caller must skip credential I/O).

    Tavily is included: a key is optional (keyless remains the default),
    but when present it lives under ``tool/web_search/tavily`` like any
    other provider slot.
    """
    provider = str(config.get("provider") or "").strip()
    if not provider:
        return ""
    return f"tool/{tool_name}/{provider}"


def _persist_browser_experimental(config: dict[str, Any]) -> None:
    """Persist Browser-card gating before the next process registration."""
    experimental = config.get("experimental")
    if not isinstance(experimental, bool):
        return

    def apply_experimental(application_config: Any) -> None:
        application_config.browser.experimental = experimental

    mutate_config(apply_experimental)


def _build_tool_info(
    tool_config: Any,
    tool_name: str,
    loader=None,
) -> ToolInfo:
    """Build a complete ToolInfo from a tool config, including plugin metadata.

    Reads requires_config, config_fields and config_values from the plugin
    manifest so that every endpoint returns a consistent, complete response.

    Args:
        tool_config: BuiltinToolConfig instance
        tool_name: Tool function name

    Returns:
        Fully populated ToolInfo
    """
    from ...plugins.registry import PluginRegistry

    tool_info = ToolInfo(
        name=tool_config.name,
        enabled=tool_config.enabled,
        description=tool_config.description,
        async_execution=tool_config.async_execution,
        icon=tool_config.icon or "",
    )

    registry = PluginRegistry()
    owner = DEFAULT_REGISTRY.get_owner(tool_name)
    plugin_id = (
        owner
        if owner and owner != "builtin"
        else registry.get_plugin_id_for_tool(tool_name)
    )
    tool_info.source_plugin_id = plugin_id
    manifest = registry.get_plugin_manifest(plugin_id) if plugin_id else None

    if plugin_id:
        tool_info.source_plugin_name = (
            manifest.get("name", plugin_id) if manifest else plugin_id
        )

    if manifest and "meta" in manifest:
        meta = manifest["meta"]

        config_fields_data = None
        requires_config = False

        for t in meta.get("tools", []):
            if isinstance(t, dict) and t.get("name") == tool_name:
                category = t.get("category")
                if isinstance(category, str):
                    tool_info.category = category
                requires_config = t.get("requires_config", False)
                config_fields_data = t.get("config_fields", [])
                break

        if config_fields_data is None:
            requires_config = meta.get("requires_config", False)
            config_fields_data = meta.get("config_fields", [])

        tool_info.requires_config = requires_config

        if config_fields_data:
            tool_info.config_fields = [
                ToolConfigField(**field) for field in config_fields_data
            ]

        if tool_config.config:
            masked_config = dict(tool_config.config)
            for field in config_fields_data:
                if (
                    field.get("type") == "password"
                    and field["name"] in masked_config
                ):
                    if masked_config[field["name"]]:
                        masked_config[field["name"]] = "***"
            tool_info.config_values = masked_config

    if tool_name == "browser":
        config_values: dict[str, Any] = {
            "experimental": load_config().browser.experimental,
        }
        try:
            from ...agents.tools import browser_track_effective

            config_values["experimental_effective"] = browser_track_effective()
        except Exception:
            pass
        tool_info.config_values = config_values
    elif tool_name in _BUILTIN_TOOL_CONFIG_FIELDS:
        tool_info.config_fields = [
            ToolConfigField(**f)
            for f in _BUILTIN_TOOL_CONFIG_FIELDS[tool_name]
        ]
        try:
            items = [
                WebSearchBackendDescriptor(**row)
                for row in search.list_search_providers()
            ]
            tool_info.web_search_backends = items
            tool_info.config_fields[0].options = [item.id for item in items]
            name, owner = search.identity(tool_config.config or {})
            current = next(
                (
                    item
                    for item in items
                    if (item.id, item.plugin_id) == (name, owner)
                ),
                None,
            )
            if current is None:
                current = WebSearchBackendDescriptor(
                    **search.inactive_descriptor(name, owner, loader),
                )
            tool_info.web_search_current = current
            tool_info.config_values = {"provider": name}
            if owner:
                tool_info.config_values["provider_plugin_id"] = owner
        except Exception:
            # A broken search selection must not hide unrelated tools.
            tool_info.web_search_error = True

    return tool_info


async def _search_context(request):
    from ..agent_context import get_agent_for_request

    agent_id = getattr(request.state, "agent_id", None) or request.headers.get(
        "X-Agent-Id",
    )
    try:
        profile, directory = await run_sync_io(search.read_profile, agent_id)
    except search.UnknownAgentError:
        raise HTTPException(404, f"Agent '{agent_id}' not found") from None
    except Exception:
        raise HTTPException(503, "Tool configuration unavailable") from None
    workspace = await get_agent_for_request(request, agent_id=profile.id)
    if directory.resolve() != workspace.workspace_dir.resolve():
        raise HTTPException(503, "Search workspace mismatch")
    return workspace, profile


async def _tool_context(request, tool_name):
    from ..agent_context import get_agent_for_request

    if tool_name == "web_search":
        return await _search_context(request)
    return await get_agent_for_request(request), None


@router.get("", response_model=List[ToolInfo])
async def list_tools(
    request: Request,
) -> List[ToolInfo]:
    """List all built-in tools and enabled status for active agent.

    Returns:
        List of tool information
    """
    _, agent_config = await _search_context(request)

    # Ensure tools config exists with defaults
    if not agent_config.tools or not agent_config.tools.builtin_tools:
        # Fallback to global config if agent config has no tools
        config = load_config()
        tools_config = config.tools if hasattr(config, "tools") else None
        if not tools_config:
            return []
        builtin_tools = tools_config.builtin_tools
    else:
        builtin_tools = agent_config.tools.builtin_tools

    loader = getattr(request.app.state, "plugin_loader", None)

    def project():
        return [
            _build_tool_info(tool_config, tool_config.name, loader)
            for tool_config in builtin_tools.values()
        ]

    return await run_sync_io(project)


@router.patch("/{tool_name}/toggle", response_model=ToolInfo)
async def toggle_tool(
    tool_name: str = Path(...),
    request: Request = None,
) -> ToolInfo:
    """Toggle tool enabled status for active agent.

    Args:
        tool_name: Tool function name
        request: FastAPI request

    Returns:
        Updated tool information

    Raises:
        HTTPException: If tool not found
    """
    from ...config.config import load_agent_config, save_agent_config

    workspace, _ = await _tool_context(request, tool_name)
    agent_config = load_agent_config(workspace.agent_id)

    if (
        not agent_config.tools
        or tool_name not in agent_config.tools.builtin_tools
    ):
        raise HTTPException(
            status_code=404,
            detail=f"Tool '{tool_name}' not found",
        )

    # Toggle enabled status
    tool_config = agent_config.tools.builtin_tools[tool_name]
    tool_config.enabled = not tool_config.enabled

    # Save agent config
    save_agent_config(workspace.agent_id, agent_config)

    if tool_name == "delegate_external_agent" and tool_config.enabled:
        from ..mcp.feature_gate import prepare_mcp_for_request

        await prepare_mcp_for_request(request, workspace.agent_id)

    # Hot reload config (async, non-blocking)
    schedule_agent_reload(request, workspace.agent_id)

    return await run_sync_io(
        _build_tool_info,
        tool_config,
        tool_name,
        getattr(request.app.state, "plugin_loader", None),
    )


@router.patch("/{tool_name}/async-execution", response_model=ToolInfo)
async def update_tool_async_execution(
    tool_name: str = Path(...),
    async_execution: bool = Body(..., embed=True),
    request: Request = None,
) -> ToolInfo:
    """Update tool async_execution setting for active agent.

    Args:
        tool_name: Tool function name
        async_execution: Whether to execute asynchronously
        request: FastAPI request

    Returns:
        Updated tool information

    Raises:
        HTTPException: If tool not found
    """
    from ...config.config import load_agent_config, save_agent_config

    workspace, _ = await _tool_context(request, tool_name)
    agent_config = load_agent_config(workspace.agent_id)

    if (
        not agent_config.tools
        or tool_name not in agent_config.tools.builtin_tools
    ):
        raise HTTPException(
            status_code=404,
            detail=f"Tool '{tool_name}' not found",
        )

    # Update async_execution setting
    tool_config = agent_config.tools.builtin_tools[tool_name]
    tool_config.async_execution = async_execution

    # Save agent config
    save_agent_config(workspace.agent_id, agent_config)

    # Hot reload config (async, non-blocking)
    schedule_agent_reload(request, workspace.agent_id)

    return await run_sync_io(
        _build_tool_info,
        tool_config,
        tool_name,
        getattr(request.app.state, "plugin_loader", None),
    )


async def _search_credentials(workspace):
    await run_sync_io(search_credential_path, workspace.workspace_dir)
    return DriverConfigService(workspace)


async def _save_search_plugin(workspace, data, target, saved):
    if set(data) != {
        "provider",
        "provider_plugin_id",
        "values",
        "secret_changes",
    }:
        raise HTTPException(422, "Expected grouped search settings")
    adapter = search.bind(*target)
    if not adapter:
        raise HTTPException(409, "Search provider changed")
    try:
        service = await _search_credentials(workspace)
        await plugin_settings(
            service.credential_store,
            adapter,
            changes=data,
        )
    except InvalidSettings as exc:
        raise HTTPException(422, f"Invalid search field: {exc}") from None
    except SettingsConflict:
        raise HTTPException(409, "Reload search settings") from None
    except Exception:
        raise HTTPException(503, "Search settings unavailable") from None

    selection = dict(provider=target[0], provider_plugin_id=target[1])

    def select(profile):
        if not adapter.active:
            raise SettingsConflict
        search.ensure_search_tools(profile)
        profile.tools.builtin_tools["web_search"].config = selection

    if target != saved:
        try:
            await update_agent_config_async(workspace.agent_id, select)
        except Exception:
            try:
                profile, _ = await run_sync_io(
                    search.read_profile,
                    workspace.agent_id,
                )
                current = search.selection(profile)
            except Exception:
                current = None
            if current != target:
                raise HTTPException(
                    409,
                    dict(
                        message="Search settings saved. Check selection.",
                        settings_saved=True,
                        selection_saved=False if current else None,
                    ),
                ) from None
    return dict(
        status="success",
        message="Configuration updated",
    )


def _saved_search_for_edit(profile, provider):
    """Allow an explicit replacement for an invalid saved identity."""
    try:
        return search.selection(profile)
    except ValueError:
        if isinstance(provider, str) and provider.strip():
            return None
        raise HTTPException(503, "Search configuration unavailable") from None


@router.get("/{tool_name}/config")
async def get_tool_config(
    tool_name: str = Path(...),
    request: Request = None,
    provider: str | None = None,
    provider_plugin_id: str | None = None,
) -> dict[str, Any]:
    """Get tool configuration (sensitive fields masked).

    Args:
        tool_name: Tool function name
        request: FastAPI request
        provider: Optional provider to query credentials for (builtin tools
            with per-provider credential slots, e.g. web_search). When
            provided, the credential ref is computed from this value instead
            of the currently saved config, so the frontend can show the key
            for a provider the user is *about to* select.

    Returns:
        Tool configuration with sensitive fields masked
    """
    from ...plugins.registry import PluginRegistry

    workspace, profile = await _tool_context(request, tool_name)
    registry = PluginRegistry()

    if tool_name == "web_search":
        try:
            saved = _saved_search_for_edit(profile, provider)
            if provider is None and provider_plugin_id is None:
                name, owner = saved
            else:
                name, owner = search.identity(
                    dict(
                        provider=provider,
                        provider_plugin_id=provider_plugin_id,
                    ),
                )
            result = {"provider": name}
            if owner:
                result["provider_plugin_id"] = owner
                adapter = search.bind(name, owner)
                if not adapter:
                    if (name, owner) != saved:
                        raise HTTPException(409, "Search provider changed")
                    loader = getattr(request.app.state, "plugin_loader", None)
                    result.update(
                        await run_sync_io(
                            search.inactive_descriptor,
                            name,
                            owner,
                            loader,
                        ),
                    )
                    return result
                service = await _search_credentials(workspace)
                result.update(
                    await plugin_settings(
                        service.credential_store,
                        adapter,
                        form=True,
                    ),
                )
                return result
            service = await _search_credentials(workspace)
            record = await service.load_optional_credential(
                _builtin_credential_ref(tool_name, result),
            )
            key = builtin_api_key(record)
            if key:
                result["api_key"] = mask_secret_value(key)
            return result
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                503,
                "Search configuration unavailable",
            ) from None

    config = (
        await run_sync_io(
            registry.get_tool_config,
            tool_name,
            workspace.agent_id,
        )
        or {}
    )

    # Mask sensitive fields
    plugin_id = registry.get_plugin_id_for_tool(tool_name)
    if plugin_id:
        manifest = registry.get_plugin_manifest(plugin_id)
        if manifest and "meta" in manifest:
            meta = manifest["meta"]

            # Try to get tool-specific config fields first
            config_fields = None
            tools = meta.get("tools", [])
            if isinstance(tools, list):
                for tool in tools:
                    if (
                        isinstance(tool, dict)
                        and tool.get("name") == tool_name
                    ):
                        config_fields = tool.get("config_fields", [])
                        break

            # Fallback to global config fields
            if config_fields is None:
                config_fields = meta.get("config_fields", [])

            masked_config = dict(config)
            for field in config_fields:
                if (
                    field.get("type") == "password"
                    and field["name"] in masked_config
                ):
                    if masked_config[field["name"]]:
                        masked_config[field["name"]] = "***"
            return masked_config

    return config


@router.post("/{tool_name}/config")
async def update_tool_config(
    tool_name: str = Path(...),
    body: ToolConfigUpdate = Body(...),
    request: Request = None,
) -> dict[str, str]:
    """Update tool configuration.

    Args:
        tool_name: Tool function name
        body: Configuration update
        request: FastAPI request

    Returns:
        Success response

    Raises:
        HTTPException: 404 if the tool is not found, 500 if the
            update fails for an unexpected reason
    """
    from ...plugins.registry import PluginRegistry

    workspace, profile = await _tool_context(request, tool_name)
    registry = PluginRegistry()

    # Get plugin manifest to check for password fields
    plugin_id = registry.get_plugin_id_for_tool(tool_name)
    requested_config = dict(body.config)
    if tool_name == "web_search":
        saved = _saved_search_for_edit(
            profile,
            requested_config.get("provider"),
        )
        try:
            target = search.identity(requested_config)
        except ValueError:
            raise HTTPException(409, "Invalid search identity") from None
        if target[1]:
            return await _save_search_plugin(
                workspace,
                requested_config,
                target,
                saved,
            )
        if requested_config.keys() - {"provider", "api_key"} or not isinstance(
            requested_config.get("api_key", ""),
            str,
        ):
            raise HTTPException(422, "Invalid builtin settings")
        if is_encrypted(requested_config.get("api_key", "")):
            raise HTTPException(422, "Invalid search credential")
        if requested_config.get("provider", "").strip():
            requested_config["provider"] = target[0]
    password_fields: set[str] = set()

    # Builtin-tool credential slot handling (web_search api_key): the key
    # never lands in agent.json; it lives in the driver credential store
    # under a per-provider ref. The mutation is deferred until after
    # agent.json is committed, with config rollback on credential failure.
    credential_action: tuple[str, ...] = ()
    credential_service: DriverConfigService | None = None
    old_tool_config: dict[str, Any] = {}

    def _restore_tool_config(agent_config: AgentProfileConfig) -> None:
        tool_config = agent_config.tools.builtin_tools[tool_name]
        tool_config.config = dict(old_tool_config)

    if plugin_id:
        manifest = registry.get_plugin_manifest(plugin_id)
        if manifest and "meta" in manifest:
            meta = manifest["meta"]

            # Try to get tool-specific config fields first
            config_fields = None
            tools = meta.get("tools", [])
            if isinstance(tools, list):
                for tool in tools:
                    if (
                        isinstance(tool, dict)
                        and tool.get("name") == tool_name
                    ):
                        config_fields = tool.get("config_fields", [])
                        break

            # Fallback to global config fields
            if config_fields is None:
                config_fields = meta.get("config_fields", [])

            for field in config_fields:
                if field.get("type") == "password":
                    password_fields.add(field["name"])

    elif tool_name in _BUILTIN_TOOL_CONFIG_FIELDS:
        pw_field = next(
            (
                f
                for f in _BUILTIN_TOOL_CONFIG_FIELDS[tool_name]
                if f["type"] == "password"
            ),
            None,
        )
        if pw_field and pw_field["name"] in requested_config:
            incoming = requested_config.pop(pw_field["name"])
            ref = _builtin_credential_ref(tool_name, requested_config)
            if ref:
                try:
                    credential_service = await _search_credentials(workspace)
                    old_record = (
                        await credential_service.load_optional_credential(ref)
                    )
                    old_key = builtin_api_key(old_record)
                except Exception:
                    raise HTTPException(
                        503,
                        "Search credential unavailable",
                    ) from None
                new_key = restore_masked_secret_value(incoming, old_key)
                if new_key:
                    credential_action = ("put", ref, new_key)
                elif old_record:
                    credential_action = ("delete", ref)

    def apply_tool_config(agent_config: AgentProfileConfig) -> None:
        nonlocal old_tool_config
        if tool_name == "web_search":
            search.ensure_search_tools(agent_config)
        if (
            not agent_config.tools
            or tool_name not in agent_config.tools.builtin_tools
        ):
            raise HTTPException(
                status_code=404,
                detail=f"Tool '{tool_name}' not found",
            )

        tool_config = agent_config.tools.builtin_tools[tool_name]
        existing_config = tool_config.config or {}
        if not old_tool_config:
            old_tool_config = dict(existing_config)
        config_to_save = dict(requested_config)
        for field_name in password_fields:
            if (
                config_to_save.get(field_name) == "***"
                and field_name in existing_config
            ):
                config_to_save[field_name] = existing_config[field_name]
        tool_config.config = config_to_save

    # Save tool config for this agent
    try:
        agent_config = await update_agent_config_async(
            workspace.agent_id,
            apply_tool_config,
        )
        persisted_config = dict(
            agent_config.tools.builtin_tools[tool_name].config,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update config: {str(e)}",
        ) from e

    # Credential mutation for builtin tools (web_search api_key) is deferred
    # until agent.json is safely committed, and the config is rolled back if
    # the credential write fails — the two stores cannot drift silently
    # (review #7081, Issue 2).
    if credential_action:
        try:
            if credential_action[0] == "put":
                await credential_service.credential_store.put(
                    CredentialRecord(
                        ref=credential_action[1],
                        kind="static",
                        secrets={"api_key": credential_action[2]},
                    ),
                )
            else:
                await credential_service.credential_store.delete(
                    credential_action[1],
                )
        except Exception:
            try:
                await update_agent_config_async(
                    workspace.agent_id,
                    _restore_tool_config,
                )
            except Exception:
                pass  # Best-effort rollback; the config write already failed.
            raise HTTPException(
                status_code=500,
                detail="Failed to save credential",
            ) from None

    if tool_name == "browser":
        await run_sync_io(
            _persist_browser_experimental,
            persisted_config,
        )
        # Prefetch after an explicit settings save, not during app startup.
        if persisted_config.get("experimental") is True:
            from ...browser.runtime.managed_playwright import (
                start_managed_chromium_download,
            )

            start_managed_chromium_download()

    # Hot reload config to apply changes without full restart
    schedule_agent_reload(request, workspace.agent_id)

    return {"status": "success", "message": "Configuration updated"}
