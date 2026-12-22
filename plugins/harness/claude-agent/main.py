# -*- coding: utf-8 -*-
"""Register the optional Claude Agent SDK backend without starting the CLI."""

from qwenpaw.plugins.harnesses import (
    HarnessApprovalPreset,
    HarnessCapabilities,
    HarnessCommand,
    HarnessSpec,
)


def create_backend(context, settings):
    from .adapter import ClaudeAgentBackend

    return ClaudeAgentBackend(settings.get("binary"))


class Plugin:
    def register(self, context):
        context.register_harness(
            HarnessSpec(
                id="claude-agent",
                label="Claude Agent",
                create=create_backend,
                description="Run Claude Agent in the chat's working directory.",
                instance_settings_keys=("binary",),
                config_fields=(
                    {
                        "name": "binary",
                        "type": "text",
                        "label": "Claude Code executable",
                        "help": (
                            "Leave empty to use a local Claude Code CLI "
                            "or fall back to the SDK's bundled CLI."
                        ),
                    },
                ),
                capabilities=HarnessCapabilities(
                    model_selection=True,
                    reasoning_effort=True,
                    tool_stream=True,
                    session_resume=True,
                    session_handoff=True,
                    verified_resume=True,
                    handoff_transport="document",
                    attachment_paths=True,
                    qwenpaw_mcp_projection=True,
                    mcp_tool_allowlist=True,
                    commands=(
                        HarnessCommand(
                            "compact",
                            "Compact this Claude Agent session",
                        ),
                    ),
                    approval_presets=(
                        HarnessApprovalPreset(
                            "ask",
                            "Ask before changes",
                            settings={"permission_mode": "default"},
                            mode="ask",
                            is_default=True,
                        ),
                        HarnessApprovalPreset(
                            "acceptEdits",
                            "Auto-accept edits",
                            settings={"permission_mode": "acceptEdits"},
                            mode="workspace-ask",
                        ),
                        HarnessApprovalPreset(
                            "auto",
                            "Auto",
                            settings={"permission_mode": "auto"},
                            mode="auto",
                        ),
                        HarnessApprovalPreset(
                            "bypassPermissions",
                            "Full access",
                            settings={"permission_mode": "bypassPermissions"},
                            mode="full-access",
                        ),
                        HarnessApprovalPreset(
                            "read-only",
                            "Read only",
                            settings={"permission_mode": "read-only"},
                            mode="read-only",
                        ),
                    ),
                ),
            ),
        )


plugin = Plugin()
