# -*- coding: utf-8 -*-
"""One device settings panel, one lazy backend per saved ACP command."""

import re
from functools import partial
from importlib import import_module

from qwenpaw.plugins.errors import SDKError
from qwenpaw.plugins.harnesses import HarnessCapabilities, HarnessSpec


def create(instance, context, settings):
    # Resolve within the plugin loader package, separate from the ACP SDK.
    adapter = import_module(".adapter", __package__)

    # Chat preferences and per-request overrides cannot change the executable.
    return adapter.ACPBackend(context.workspace_id, instance)


def instances(rows):
    if not isinstance(rows, list):
        raise SDKError("Expected a list of ACP instances")
    seen = set()
    names = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {
            "id",
            "name",
            "command",
            "args",
        }:
            raise SDKError("Invalid ACP instance")
        key, name, command, args = (
            row[k] for k in ("id", "name", "command", "args")
        )
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"acp-[a-f0-9]{32}", key)
            or key in seen
        ):
            raise SDKError("Invalid or duplicate ACP instance ID")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 64
            or not name.isprintable()
            or name.strip().casefold() in names
        ):
            raise SDKError("Invalid or duplicate ACP name")
        if (
            not isinstance(command, str)
            or not command.strip()
            or not command.isprintable()
            or not isinstance(args, list)
            or any(not isinstance(arg, str) or "\x00" in arg for arg in args)
        ):
            raise SDKError("Invalid ACP command or arguments")
        names.add(name.strip().casefold())
        seen.add(key)
        yield HarnessSpec(
            id=key,
            label=name.strip(),
            instance_of="acp",
            create=partial(create, row),
            capabilities=HarnessCapabilities(
                session_handoff=True,
                session_modes=True,
                tool_stream=True,
            ),
        )


class Plugin:
    def register(self, context):
        config = context.config.get("harness_defaults", {}).get("acp", {})
        specs = list(instances(config.get("instances", [])))
        context.register_harness(
            HarnessSpec(
                id="acp",
                label="ACP",
                create=None,
                capabilities=HarnessCapabilities(),
            ),
        )
        for spec in specs:
            context.register_harness(spec)


plugin = Plugin()
