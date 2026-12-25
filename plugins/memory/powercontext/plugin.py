# -*- coding: utf-8 -*-
"""PowerContext memory plugin entry point."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from backend import PowerContextMemoryConfig, PowerContextMemoryManager
from qwenpaw.memory import BaseMemoryManager
from qwenpaw.plugins.api import PluginApi

router = APIRouter()


@router.get("/prepare-status")
async def prepare_status(request: Request) -> JSONResponse:
    """Report the selected agent's last Prepare without loading an agent."""
    host = getattr(request.app.state, "multi_agent_manager", None)
    agent_id = request.headers.get("X-Agent-Id")
    workspace = host.get_loaded_agent(agent_id) if host and agent_id else None
    manager = workspace.memory_manager if workspace else None
    status = (
        manager.last_prepare_status
        if isinstance(manager, PowerContextMemoryManager)
        else "unavailable"
    )
    return JSONResponse(
        {"status": status},
        headers={"Cache-Control": "no-store"},
    )


class PowerContextMemoryPlugin:
    def register(self, api: PluginApi) -> None:
        # QwenPaw compares beta builds by their target release. Some builds
        # meet the version floor but would reuse a permanently failed manager.
        if not callable(
            getattr(BaseMemoryManager, "can_reuse_on_reload", None),
        ):
            raise RuntimeError(
                "PowerContext requires a QwenPaw build with "
                "BaseMemoryManager.can_reuse_on_reload support. "
                "Upgrade QwenPaw together with the plugin.",
            )
        api.register_memory_backend(
            backend_id="powercontext",
            factory=PowerContextMemoryManager,
            label="PowerContext",
            config_schema=PowerContextMemoryConfig,
            metadata={
                "description": "PowerContext memory",
                "network_access": True,
                "secret_fields": ["token"],
                "tools": PowerContextMemoryManager.TOOL_POLICIES,
            },
        )
        # Standalone loaders can register memory without a Console HTTP app.
        registry = api._registry  # pylint: disable=protected-access
        if registry is not None and registry.get_plugin_http_app() is not None:
            api.register_http_router(router, prefix="/powercontext")


plugin = PowerContextMemoryPlugin()
