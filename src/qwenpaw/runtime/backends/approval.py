# -*- coding: utf-8 -*-
"""Resolve Console approval choices without starting provider processes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from ...config.config import agent_backend_settings
from ...plugins.harnesses import HarnessApprovalMode, HarnessApprovalPreset


# AUTO is the native rule-based implementation of chat auto approval.
# SMART and JEV use native-specific risk and decision-model policies.
_NATIVE_MODES: dict[str, HarnessApprovalMode | None] = {
    "STRICT": "ask",
    "AUTO": "auto",
    "OFF": "full-access",
    "SMART": None,
    "JEV": None,
}
NATIVE_PRESETS = tuple(
    HarnessApprovalPreset(
        level,
        level,
        settings={"approval_level": level},
        mode=mode,
    )
    for level, mode in _NATIVE_MODES.items()
)


# Compare only presets of the same Harness during admission and migration.
_NARROWER = {
    "full-access": ("auto", "workspace-ask", "workspace", "ask", "read-only"),
    "auto": ("workspace-ask", "ask", "read-only"),
    # Never grant an escalation path to a no-escalation workspace.
    "workspace": ("read-only",),
    "workspace-ask": ("ask", "read-only"),
    "ask": ("read-only",),
    "read-only": (),
}


class ApprovalChanged(ValueError):
    """The previously displayed choice no longer covers the current one."""

    def __init__(self, current):
        self.current = current
        super().__init__(
            "The chat permissions changed. Review them before sending.",
        )


@dataclass(frozen=True)
class Approval:
    key: str
    settings: dict
    preset: HarnessApprovalPreset | None = None

    def accepts(
        self,
        expected: str,
        presets: tuple[HarnessApprovalPreset, ...],
    ) -> bool:
        if expected == self.key:
            return True
        previous = next((p for p in presets if p.id == expected), None)
        return bool(
            previous
            and self.preset
            and previous.mode is not None
            and self.preset.mode in _NARROWER.get(previous.mode, ()),
        )


def resolve_approval(
    config,
    backend: str,
    presets: tuple[HarnessApprovalPreset, ...],
    runtime=None,
) -> Approval | None:
    """Use only permission fields. Never expose arbitrary Agent settings."""
    saved = (runtime or {}).get("harness_settings") or {}
    if selected := saved.get(backend, {}).get("approval_preset"):
        for preset in presets:
            if preset.id == selected:
                return Approval(preset.id, preset.settings, preset)
        return Approval("unavailable", {})
    if backend == "qwenpaw" or not presets:
        return None
    default = next((p for p in presets if p.is_default), None)
    effective = dict(default.settings) if default else {}
    settings = agent_backend_settings(config, backend)
    for key in {k for preset in presets for k in preset.settings}:
        if settings.get(key) not in (None, ""):
            effective[key] = settings[key]
    if not effective and default is None:
        # Let the native runtime resolve its own defaults and managed policy.
        return Approval("inherited", {})
    for preset in presets:
        if preset.settings == effective:
            return Approval(preset.id, effective, preset)
    digest = hashlib.sha256(json.dumps(effective, sort_keys=True).encode())
    return Approval("custom:" + digest.hexdigest(), effective)


def chat_approval(
    config,
    backend: str,
    runtime,
    capabilities,
    expected: str | None = None,
) -> Approval | None:
    """An expectation can stop a dispatch, never grant or restore permissions."""
    if capabilities and getattr(capabilities, "session_modes", False):
        saved = (runtime or {}).get("harness_settings") or {}
        selection = saved.get(backend, {}).get("session_mode")
        if not selection:
            return Approval("unavailable", {})
        # No implicit ordering between an agent's native modes. On every
        # dispatch the plugin rechecks the opaque ID against the live session.
        if expected is not None and expected != selection["id"]:
            raise ApprovalChanged(selection["id"])
        return Approval(selection["id"], {"session_mode": selection})
    if backend == "qwenpaw":
        presets = NATIVE_PRESETS
    elif capabilities is None:
        # Missing plugins are reported by the existing installation check.
        return None
    else:
        presets = (
            capabilities.approval_presets
            if capabilities.session_handoff
            else ()
        )
    result = resolve_approval(config, backend, presets, runtime)
    if backend == "qwenpaw" and result is None and expected == "inherited":
        return None
    if result and result.key == "unavailable":
        return result
    if expected is not None and (
        not result or not result.accepts(expected, presets)
    ):
        raise ApprovalChanged(result.key if result else None)
    return result


def shown_by_older_client(capabilities, controls) -> str | None:
    """The permission an older client showed for the message it sends.

    Such a client names its own permission with every message. The chat's
    permission decides now, so that one is only what the user expected.
    """
    if not capabilities or not capabilities.session_handoff:
        return None
    for preset in capabilities.approval_presets:
        if controls in (preset.id, preset.settings):
            return preset.id
    return "unavailable"


def preview_switch(
    config,
    capabilities_for,
    runtime,
    source,
    target,
    *,
    session_modes=(),
):
    """Resolve both sides without starting a CLI or modifying a chat."""

    def resolve(backend):
        approval = chat_approval(
            config,
            backend,
            runtime,
            capabilities_for(backend),
        )
        return approval.key if approval else None

    preview: dict = {
        "expected_switch": {
            "source": source,
            "source_approval": resolve(source),
            "target": target,
            "target_approval": resolve(target),
        },
    }
    if session_modes:
        preview["session_modes"] = [
            {
                "id": p.id,
                "name": p.name,
                "description": p.description,
                "is_default": p.is_default,
                "mode": p.mode,
            }
            for p in session_modes
        ]
    return preview
