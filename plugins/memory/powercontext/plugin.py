# -*- coding: utf-8 -*-
"""PowerContext memory plugin entry point."""

from backend import PowerContextMemoryConfig, PowerContextMemoryManager
from qwenpaw.memory import BaseMemoryManager
from qwenpaw.plugins.api import PluginApi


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


plugin = PowerContextMemoryPlugin()
