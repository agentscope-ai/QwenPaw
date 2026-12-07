# -*- coding: utf-8 -*-
"""Persistent remote agent entries and per-service login credentials.

Entries (service host/port, remote agent id and display name) live in the
working directory. Remote login tokens are kept apart, encrypted, in the
secret directory so they never appear in agent lists, URLs or logs.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from ..constant import SECRET_DIR, WORKING_DIR
from ..security.secret_store import decrypt, encrypt, is_encrypted
from ..utils.io_utils import get_sync_path_lock, read_json, write_json_atomic

ENTRIES_PATH = WORKING_DIR / "remote_agents.json"
CREDENTIALS_PATH = SECRET_DIR / "remote_agent_credentials.json"
_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_T = TypeVar("_T")


def service_id_for(host: str, port: int) -> str:
    """Stable identity from SSH host and remote port, never the tunnel."""
    return hashlib.sha256(f"{host}:{port}".encode("ascii")).hexdigest()


def validate_agent_id(agent_id: str) -> str:
    if not isinstance(agent_id, str) or not _AGENT_ID_RE.fullmatch(agent_id):
        raise ValueError("Invalid remote agent id")
    if agent_id in {".", ".."}:
        raise ValueError("Invalid remote agent id")
    return agent_id


@dataclass
class RemoteService:
    id: str
    host: str
    port: int


# Remote list fields kept with an entry so the Console treats the agent as
# what it is on its service (e.g. a Codex backend), even while offline.
_META_STRINGS = (
    "description",
    "backend",
    "backend_status",
    "backend_model",
    "backend_reasoning_effort",
)


def agent_meta(item: dict[str, Any]) -> dict[str, Any]:
    """Keep the descriptive fields of one remote agent-list row."""
    meta: dict[str, Any] = {
        key: item[key]
        for key in _META_STRINGS
        if isinstance(item.get(key), str)
    }
    capabilities = item.get("backend_capabilities")
    if isinstance(capabilities, dict):
        meta["backend_capabilities"] = capabilities
    if isinstance(item.get("enabled"), bool):
        meta["enabled"] = item["enabled"]
    return meta


@dataclass
class RemoteAgentEntry:
    service_id: str
    agent_id: str
    name: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class RemoteRegistry:
    services: dict[str, RemoteService]
    agents: list[RemoteAgentEntry]

    def entry(self, service_id: str, agent_id: str):
        for item in self.agents:
            if item.service_id == service_id and item.agent_id == agent_id:
                return item
        return None


def _reject_symlink(path: Path) -> None:
    if path.is_symlink():
        raise OSError(f"{path.name} must not be a symlink")


def load_registry() -> RemoteRegistry:
    with get_sync_path_lock(ENTRIES_PATH):
        _reject_symlink(ENTRIES_PATH)
        if not ENTRIES_PATH.exists():
            return RemoteRegistry({}, [])
        raw = read_json(ENTRIES_PATH)
    services: dict[str, RemoteService] = {}
    agents: list[RemoteAgentEntry] = []
    if not isinstance(raw, dict):
        return RemoteRegistry(services, agents)
    for item in raw.get("services", []):
        try:
            service = RemoteService(
                str(item["id"]),
                str(item["host"]),
                int(item["port"]),
            )
        except (KeyError, TypeError, ValueError):
            continue
        services[service.id] = service
    for item in raw.get("agents", []):
        try:
            entry = RemoteAgentEntry(
                str(item["service_id"]),
                validate_agent_id(item["agent_id"]),
                str(item.get("name") or item["agent_id"]),
                agent_meta(item.get("meta") or {}),
            )
        except (KeyError, TypeError, ValueError):
            continue
        if entry.service_id in services:
            agents.append(entry)
    return RemoteRegistry(services, agents)


def update_registry(operation: Callable[[RemoteRegistry], _T]) -> _T:
    """Hold the registry lock across a worker's read, mutation and save."""
    with get_sync_path_lock(ENTRIES_PATH):
        return operation(load_registry())


def save_registry(registry: RemoteRegistry) -> None:
    with get_sync_path_lock(ENTRIES_PATH):
        _reject_symlink(ENTRIES_PATH)
        ENTRIES_PATH.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(
            ENTRIES_PATH,
            {
                "version": 1,
                "services": [asdict(s) for s in registry.services.values()],
                "agents": [asdict(a) for a in registry.agents],
            },
        )


def _load_credentials() -> dict[str, str]:
    _reject_symlink(CREDENTIALS_PATH)
    if not CREDENTIALS_PATH.exists():
        return {}
    raw = read_json(CREDENTIALS_PATH)
    payload = raw.get("payload") if isinstance(raw, dict) else None
    if not isinstance(payload, str) or not is_encrypted(payload):
        return {}
    plaintext = decrypt(payload)
    if plaintext == payload:
        return {}
    data = json.loads(plaintext)
    return {str(k): v for k, v in data.items() if isinstance(v, str) and v}


def load_token(service_id: str) -> str | None:
    with get_sync_path_lock(CREDENTIALS_PATH):
        try:
            return _load_credentials().get(service_id)
        except (OSError, ValueError):
            return None


def save_token(service_id: str, token: str | None) -> None:
    """Store or clear (``None``) one service's remote login token."""
    with get_sync_path_lock(CREDENTIALS_PATH):
        try:
            tokens = _load_credentials()
        except (OSError, ValueError):
            tokens = {}
        if token:
            tokens[service_id] = token
        else:
            tokens.pop(service_id, None)
        CREDENTIALS_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            CREDENTIALS_PATH.parent.chmod(0o700)
        write_json_atomic(
            CREDENTIALS_PATH,
            {"version": 1, "payload": encrypt(json.dumps(tokens))},
            new_file_mode=0o600,
        )
