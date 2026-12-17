# -*- coding: utf-8 -*-
"""Resolve Console approval choices without starting provider processes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from ...config.config import agent_backend_settings
from ...plugins.harnesses import HarnessApprovalPreset


# Only these declared relationships are portable. Unknown modes are not ordered.
_NARROWER = {
    "full-access": ("workspace", "workspace-ask", "ask", "read-only"),
    "workspace": ("workspace-ask", "ask", "read-only"),
    "workspace-ask": ("ask", "read-only"),
    "ask": ("read-only",),
    "read-only": (),
}


class ApprovalChanged(ValueError):
    """The previously displayed choice no longer covers the current one."""

    def __init__(self, current):
        self.current = current
        super().__init__(
            "The chat permissions changed. Review them before sending."
        )


@dataclass(frozen=True)
class Approval:
    key: str
    settings: dict
    preset: HarnessApprovalPreset | None = None

    def accepts(
        self, expected: str, presets: tuple[HarnessApprovalPreset, ...]
    ) -> bool:
        if expected == self.key:
            return True
        previous = next((p for p in presets if p.id == expected), None)
        return bool(
            previous
            and self.preset
            and self.preset.mode in _NARROWER.get(previous.mode, ()),
        )


def resolve_approval(
    config,
    backend: str,
    presets: tuple[HarnessApprovalPreset, ...],
    runtime=None,
) -> Approval | None:
    """Use only permission fields. Never expose arbitrary Agent settings."""
    runtime = runtime or {}
    intent = runtime.get("harness_approval")
    saved = (runtime.get("harness_settings") or {}).get(backend, {})
    if selected := saved.get("approval_preset"):
        for preset in presets:
            if preset.id == selected and (not intent or preset.mode == intent):
                return Approval(preset.id, preset.settings, preset)
        return Approval("unavailable", {})
    if intent:
        for mode in (intent, *_NARROWER.get(intent, ())):
            for preset in presets:
                if preset.mode == mode:
                    return Approval(preset.id, preset.settings, preset)
        return Approval("unavailable", {})
    if not presets:
        return None
    default = next((p for p in presets if p.is_default), None)
    effective = dict(default.settings) if default else {}
    settings = agent_backend_settings(config, backend)
    for key in {k for preset in presets for k in preset.settings}:
        if settings.get(key) not in (None, ""):
            effective[key] = settings[key]
    for preset in presets:
        if preset.settings == effective:
            return Approval(preset.id, effective, preset)
    digest = hashlib.sha256(json.dumps(effective, sort_keys=True).encode())
    return Approval("custom:" + digest.hexdigest(), effective)


def chat_approval(
    config,
    backend: str,
    chat,
    capabilities,
    expected: str | None = None,
) -> Approval | None:
    """An expectation can stop a dispatch, never grant or restore permissions."""
    runtime = (chat.meta or {}).get("runtime_context") or {}
    if backend == "qwenpaw":
        if runtime.get("harness_approval") not in (None, "full-access"):
            return Approval("unavailable", {})
        return None
    if capabilities is None:
        # Missing plugins are reported by the existing installation check.
        return None
    presets = (
        capabilities.approval_presets if capabilities.session_handoff else ()
    )
    result = resolve_approval(config, backend, presets, runtime)
    if result and result.key == "unavailable":
        return result
    if expected is not None and (
        not result or not result.accepts(expected, presets)
    ):
        raise ApprovalChanged(result.key if result else None)
    return result
