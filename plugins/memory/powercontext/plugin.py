# -*- coding: utf-8 -*-
"""PowerContext memory plugin entry point."""

from packaging.version import Version
from qwenpaw.__version__ import __version__ as host_version
from qwenpaw.plugins.api import PluginApi

MIN_QWENPAW_VERSION = "2.3.0b3"


class PowerContextMemoryPlugin:
    """Register the PowerContext backend and its governance metadata."""

    def register(self, api: PluginApi) -> None:
        if Version(host_version) < Version(MIN_QWENPAW_VERSION):
            raise RuntimeError(
                "PowerContext memory plugin requires QwenPaw >= "
                f"{MIN_QWENPAW_VERSION}; current version is {host_version}. "
                "Please upgrade QwenPaw.",
            )

        # Older hosts may not provide qwenpaw.memory.
        from .backend import (
            PowerContextMemoryConfig,
            PowerContextMemoryManager,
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
                "tools": {
                    "memory_search": {
                        "policy_name": "PowerContextMemorySearch",
                        "tool_type": "network",
                        "target_param": "query",
                    },
                    "memory_remember": {
                        "policy_name": "PowerContextMemoryRemember",
                        "tool_type": "network",
                    },
                },
            },
        )


plugin = PowerContextMemoryPlugin()
