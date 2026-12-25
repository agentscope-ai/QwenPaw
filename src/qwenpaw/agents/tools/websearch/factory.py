# -*- coding: utf-8 -*-
"""Resolve a single search provider without cross-provider fallback."""

import json
import re
from pathlib import Path

from ....app.agent_context import peek_current_agent_id as get_current_agent_id
from ....config.config import (
    AgentProfileConfig,
    Config,
    _read_agent_config_snapshot,
    _sanitize_loop_config,
)
from ....config.context import get_current_workspace_dir
from ....config.utils import (
    _normalize_working_dir_bound_paths,
    get_config_path,
    get_plugins_dir,
    sanitize_mcp_clients,
)
from ....plugins.discovery import discover_plugins
from ....plugins.registry import PluginRegistry
from ....plugins.settings import is_plugin_enabled
from .anysearch import AnySearchProvider
from .base import SearchProvider
from .firecrawl import FirecrawlProvider
from .plugin import PluginSearchProvider
from .tavily import TavilyProvider

BUILTINS = {
    "tavily": ("Tavily", TavilyProvider),
    "anysearch": ("AnySearch", AnySearchProvider),
    "firecrawl": ("Firecrawl", FirecrawlProvider),
}


def read_config_strict():
    """Search must never select a default after a failed read or repair."""
    data = json.loads(get_config_path().read_bytes())
    return Config.model_validate(_normalize_working_dir_bound_paths(data))


def ensure_search_tools(profile, config=None):
    """Inherit legacy tool settings without copying global credentials."""
    if profile.tools is None:
        root = config if config is not None else read_config_strict()
        profile.tools = root.tools.model_copy(deep=True)
        profile.tools.builtin_tools["web_search"].config = {}


class UnknownAgentError(LookupError):
    """An explicit agent ID is absent from a readable registry."""


def read_profile(agent_id):
    """Read an existing profile before lazy startup can recreate it."""
    config = read_config_strict()
    agents = config.agents
    if agent_id and agent_id not in agents.profiles:
        raise UnknownAgentError(agent_id)
    agent_id = agent_id or agents.active_agent
    reference = agents.profiles[agent_id]
    directory = Path(reference.workspace_dir).expanduser()
    raw, _ = _read_agent_config_snapshot(directory / "agent.json")
    # Mirror the loader's optional settings handling without disk repair.
    data = json.loads(raw)
    if isinstance(data, dict):
        sanitize_mcp_clients(data, agent_id)
        _sanitize_loop_config(data, agent_id)
    profile = AgentProfileConfig.model_validate(data)
    if reference.id != agent_id or profile.id != agent_id:
        raise ValueError("Agent identity mismatch")
    ensure_search_tools(profile, config)
    return profile, directory


def load_agent_config(agent_id):
    profile, directory = read_profile(agent_id)
    workspace = get_current_workspace_dir()
    if workspace is not None and directory.resolve() != workspace.resolve():
        raise ValueError("Search workspace mismatch")
    return profile


def selection(profile):
    tool = profile.tools.builtin_tools.get("web_search")
    return identity(tool.config if tool else {})


def identity(config):
    name = config.get("provider", "")
    owner = config.get("provider_plugin_id")
    if isinstance(name, str):
        if owner is None:
            name = name.strip().lower() or "anysearch"
            if name in BUILTINS:
                return name, None
        elif (
            isinstance(owner, str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", owner)
            and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name)
            and name not in BUILTINS
        ):
            return name, owner
    raise ValueError("Invalid search provider")


def bind(name, owner):
    item = PluginRegistry().get_web_search_backend(name)
    if item and item.plugin_id == owner and item.active:
        return item
    return None


def get_search_provider() -> SearchProvider:
    agent_id = get_current_agent_id()
    config = load_agent_config(agent_id)
    name, owner = selection(config)
    if owner is None:
        return BUILTINS[name][1]()
    adapter = bind(name, owner)
    if not adapter:
        raise LookupError("Search plugin unavailable")
    workspace = get_current_workspace_dir()
    if not workspace:
        raise ValueError("Missing workspace")
    return PluginSearchProvider(adapter, config.id, workspace)


def list_search_providers():
    result = [
        dict(id=name, label=label, plugin_id=None, status="available")
        for name, (label, _) in BUILTINS.items()
    ]
    for name, item in PluginRegistry().get_web_search_backends().items():
        if item.active:
            result.append(
                dict(
                    id=name,
                    label=item.spec.label,
                    plugin_id=item.plugin_id,
                    description=item.spec.description,
                    status="available",
                ),
            )
    return result


def inactive_descriptor(name, owner, loader):
    """Consult installed metadata only for an unmatched saved identity."""
    result = dict(id=name, plugin_id=owner, label=name, status="missing")
    record = loader.get_loaded_plugin(owner) if loader else None
    manifest = record.manifest if record else None
    if manifest is None:
        directory = get_plugins_dir()
        discovery = discover_plugins([directory])
        manifest = next(
            (m for m, _ in discovery.plugins if m.id == owner),
            None,
        )
        if manifest is None and any(
            issue.source_path in (directory, directory / owner)
            for issue in discovery.issues
        ):
            raise ValueError("Cannot read search plugin metadata")
    if manifest is None:
        return result
    rows = (manifest.meta or {}).get("web_search")
    row = (
        next(
            (r for r in rows if isinstance(r, dict) and r.get("id") == name),
            None,
        )
        if isinstance(rows, list)
        else None
    )
    label = (row or {}).get("label")
    result["label"] = (
        label if isinstance(label, str) and label else manifest.name or name
    )
    enabled = is_plugin_enabled(
        (read_config_strict().plugins or {}).get(owner),
    )
    if not enabled:
        result["status"] = "disabled"
    elif record and record.status == "active" and not row:
        result["status"] = "unavailable"
    else:
        result["status"] = "failed"
    return result
