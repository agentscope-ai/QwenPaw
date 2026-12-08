# -*- coding: utf-8 -*-
"""OpenViking memory plugin entry point."""

from packaging.version import Version
from qwenpaw.__version__ import __version__ as host_version
from qwenpaw.plugins.api import PluginApi

from .backend import OpenVikingMemoryConfig, OpenVikingMemoryManager

MIN_QWENPAW_VERSION = "2.3.0b3"


class OpenVikingMemoryPlugin:
    """Register the OpenViking backend and its governance metadata."""

    def register(self, api: PluginApi) -> None:
        if Version(host_version) < Version(MIN_QWENPAW_VERSION):
            raise RuntimeError(
                "OpenViking memory plugin requires QwenPaw >= "
                f"{MIN_QWENPAW_VERSION}; current version is {host_version}. "
                "Please upgrade QwenPaw.",
            )

        api.register_memory_backend(
            backend_id="openviking",
            factory=OpenVikingMemoryManager,
            label="OpenViking",
            config_schema=OpenVikingMemoryConfig,
            metadata={
                "description": "OpenViking long-term memory",
                "network_access": True,
                "secret_fields": ["api_key"],
                "tools": {
                    "memory_search": {
                        "policy_name": "OpenVikingMemorySearch",
                        "tool_type": "network",
                        "target_param": "query",
                    },
                },
            },
        )


plugin = OpenVikingMemoryPlugin()
