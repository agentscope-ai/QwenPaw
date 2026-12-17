# -*- coding: utf-8 -*-
"""Channel configuration classification, canonical diffing, and apply status."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
import time
from typing import Any, Literal

from ...config.config import BaseChannelConfig
from ...plugins.official_channel_catalog import official_channel_owners

# Maximum time to wait for a busy channel to become naturally idle before
# forcibly interrupting its in-flight work and replacing the channel.
CHANNEL_CONFIG_DRAIN_WAIT_TIMEOUT = 60.0
CHANNEL_FORCE_CANCEL_GRACE_TIMEOUT = 3.0
CHANNEL_FORCE_POST_STOP_TIMEOUT = 5.0
CHANNEL_DRAIN_POLL_INTERVAL = 0.25

# Audited stateless host-only policy and display fields safe for 0ms in-place
# updates on official channels (never read by official channel workers).
HOST_ONLY_ACL_FIELDS: frozenset[str] = frozenset(
    {
        "access_control_dm",
        "access_control_group",
        "dm_policy",
        "group_policy",
        "allow_from",
        "deny_message",
    },
)
HOST_ONLY_DISPLAY_FIELDS: frozenset[str] = frozenset(
    {
        "show_tool_calls",
        "show_tool_results",
        "tool_call_max_length",
        "tool_result_max_length",
    },
)
HOST_ONLY_HOT_APPLY_FIELDS: frozenset[str] = (
    HOST_ONLY_ACL_FIELDS | HOST_ONLY_DISPLAY_FIELDS
)

_BASE_CHANNEL_DEFAULTS: dict[str, Any] = BaseChannelConfig().model_dump(
    mode="json",
)


def is_official_hot_apply_channel(channel_key: str) -> bool:
    """Return True if *channel_key* is eligible for host-only hot-apply."""
    return channel_key == "console" or channel_key in official_channel_owners()


def canonicalize_channel_config(ch_cfg: Any) -> dict[str, Any]:
    """Convert one channel config section into a canonical plain dict."""
    if ch_cfg is None:
        return {"enabled": False}
    if hasattr(ch_cfg, "model_dump"):
        raw = ch_cfg.model_dump(mode="json")
    elif isinstance(ch_cfg, dict):
        raw = deepcopy(ch_cfg)
    else:
        raw = deepcopy(vars(ch_cfg))
    merged = deepcopy(_BASE_CHANNEL_DEFAULTS)
    merged.update(raw)
    merged["enabled"] = bool(merged.get("enabled", False))
    allow_from = merged.get("allow_from")
    if isinstance(allow_from, (set, tuple)):
        merged["allow_from"] = list(allow_from)
    elif allow_from is None:
        merged["allow_from"] = []
    return merged


def canonicalize_channels_map(
    workspace_config: Any,
) -> dict[str, dict[str, Any]]:
    """Extract canonical per-channel config dicts from *workspace_config*."""
    channels = getattr(workspace_config, "channels", None)
    if channels is None:
        return {}
    result: dict[str, dict[str, Any]] = {}
    if isinstance(channels, dict):
        for key, value in channels.items():
            if value is not None:
                result[str(key)] = canonicalize_channel_config(value)
        return result
    if hasattr(channels, "model_dump"):
        dumped = channels.model_dump(mode="json")
        for key, value in dumped.items():
            if isinstance(value, dict):
                result[str(key)] = canonicalize_channel_config(value)
        return result
    for key, value in vars(channels).items():
        if key.startswith("_") or value is None:
            continue
        result[str(key)] = canonicalize_channel_config(value)
    return result


def canonicalize_non_channel_config(workspace_config: Any) -> dict[str, Any]:
    """Extract canonical non-channel agent configuration for diffing."""
    if workspace_config is None:
        return {}
    if hasattr(workspace_config, "model_dump"):
        return workspace_config.model_dump(mode="json", exclude={"channels"})
    if isinstance(workspace_config, dict):
        return {
            key: deepcopy(value)
            for key, value in workspace_config.items()
            if key != "channels"
        }
    return {
        key: deepcopy(value)
        for key, value in vars(workspace_config).items()
        if not key.startswith("_") and key != "channels"
    }


def agent_config_digest(agent_config: Any) -> bytes:
    """Return a stable content digest for *agent_config*.

    Reuses ``AgentProfileConfig.source_digest()`` when captured on disk load
    and falls back to a canonical JSON SHA-256 digest for synthetic configs.
    """
    source_digest_fn = getattr(agent_config, "source_digest", None)
    if callable(source_digest_fn):
        digest = source_digest_fn()
        if isinstance(digest, (bytes, bytearray)):
            return bytes(digest)
    if hasattr(agent_config, "model_dump"):
        payload: Any = agent_config.model_dump(mode="json")
    elif isinstance(agent_config, dict):
        payload = agent_config
    else:
        payload = {
            key: value
            for key, value in vars(agent_config).items()
            if not key.startswith("_")
        }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).digest()


def diff_channel_config(
    applied_cfg: dict[str, Any],
    target_cfg: dict[str, Any],
) -> set[str]:
    """Return the set of keys whose canonical values differ."""
    left = canonicalize_channel_config(applied_cfg)
    right = canonicalize_channel_config(target_cfg)
    all_keys = set(left) | set(right)
    return {key for key in all_keys if left.get(key) != right.get(key)}


def classify_channel_change(
    channel_key: str,
    *,
    applied_cfg: dict[str, Any],
    target_cfg: dict[str, Any],
    is_running: bool,
) -> Literal["noop", "hot_apply", "replace"]:
    """Decide whether a channel config change is a noop, hot-apply, or swap."""
    left = canonicalize_channel_config(applied_cfg)
    right = canonicalize_channel_config(target_cfg)
    changed = {
        key
        for key in (set(left) | set(right))
        if left.get(key) != right.get(key)
    }
    target_enabled = bool(right.get("enabled", False))
    applied_enabled = bool(left.get("enabled", False))
    if not changed and is_running == target_enabled:
        return "noop"
    running_enabled = is_running and applied_enabled and target_enabled
    if (
        running_enabled
        and is_official_hot_apply_channel(channel_key)
        and changed <= HOST_ONLY_HOT_APPLY_FIELDS
    ):
        return "hot_apply"
    return "replace"


@dataclass
class ChannelApplyStatus:
    """Observable status of the latest single-channel config application."""

    state: str = "idle"
    mode: str = "none"
    deadline_at: float | None = None
    interrupted_count: int = 0
    rolled_back: bool = False
    error: str | None = None
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        """Serialize status for /config/channels/schemas responses."""
        return {
            "state": self.state,
            "mode": self.mode,
            "deadline_at": self.deadline_at,
            "interrupted_count": self.interrupted_count,
            "rolled_back": self.rolled_back,
            "error": self.error,
            "updated_at": self.updated_at,
        }
