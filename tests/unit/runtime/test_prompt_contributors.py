# -*- coding: utf-8 -*-
"""Tests for runtime prompt contributors."""

from types import SimpleNamespace

import pytest

from qwenpaw.runtime.prompt_contributors import (
    WorkspacePromptFilesContributor,
    build_default_prompt_manager,
)


def _ctx(tmp_path, system_prompt_files):
    return SimpleNamespace(
        workspace_dir=str(tmp_path),
        agent_id="test_agent",
        extras={
            "agent_config": SimpleNamespace(
                system_prompt_files=system_prompt_files,
                language="en",
            ),
            "heartbeat_enabled": False,
            "language": "en",
            "memory_manager": None,
        },
    )


def test_workspace_prompt_files_respects_disabled_files(tmp_path):
    """Configured prompt file list gates SOUL.md and PROFILE.md."""
    (tmp_path / "AGENTS.md").write_text("agents body", encoding="utf-8")
    (tmp_path / "SOUL.md").write_text("soul body", encoding="utf-8")
    (tmp_path / "PROFILE.md").write_text("profile body", encoding="utf-8")

    prompt = build_default_prompt_manager().build_sync(
        _ctx(tmp_path, ["AGENTS.md"]),
    )

    assert "# AGENTS.md" in prompt
    assert "agents body" in prompt
    assert "# SOUL.md" not in prompt
    assert "soul body" not in prompt
    assert "# PROFILE.md" not in prompt
    assert "profile body" not in prompt


def test_workspace_prompt_files_empty_list_disables_workspace_markdown(
    tmp_path,
):
    """An empty configured list is meaningful and disables markdown files."""
    (tmp_path / "AGENTS.md").write_text("agents body", encoding="utf-8")
    (tmp_path / "SOUL.md").write_text("soul body", encoding="utf-8")
    (tmp_path / "PROFILE.md").write_text("profile body", encoding="utf-8")

    fragment = WorkspacePromptFilesContributor().contribute_sync(
        _ctx(tmp_path, []),
    )

    assert fragment is None


def test_workspace_prompt_files_preserves_configured_order_and_custom_files(
    tmp_path,
):
    """Configured file order is the rendered prompt order."""
    (tmp_path / "AGENTS.md").write_text("agents body", encoding="utf-8")
    (tmp_path / "PROFILE.md").write_text("profile body", encoding="utf-8")
    (tmp_path / "CUSTOM.md").write_text("custom body", encoding="utf-8")

    fragment = WorkspacePromptFilesContributor().contribute_sync(
        _ctx(tmp_path, ["PROFILE.md", "CUSTOM.md", "AGENTS.md"]),
    )

    assert fragment is not None
    assert fragment.index("# PROFILE.md") < fragment.index("# CUSTOM.md")
    assert fragment.index("# CUSTOM.md") < fragment.index("# AGENTS.md")


def test_workspace_prompt_files_skips_parent_traversal(tmp_path):
    """Configured prompt files cannot escape the workspace via ``..``."""
    outside = tmp_path.parent / f"{tmp_path.name}_secret.md"
    outside.write_text("secret body", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("agents body", encoding="utf-8")

    fragment = WorkspacePromptFilesContributor().contribute_sync(
        _ctx(tmp_path, [f"../{outside.name}", "AGENTS.md"]),
    )

    assert fragment is not None
    body = str(fragment)
    assert "secret body" not in body
    assert "agents body" in body


def test_workspace_prompt_files_skips_symlink_escape(tmp_path):
    """Configured prompt files cannot escape through symlinks."""
    outside = tmp_path.parent / f"{tmp_path.name}_symlink_secret.md"
    outside.write_text("secret body", encoding="utf-8")
    link = tmp_path / "LINK.md"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")

    fragment = WorkspacePromptFilesContributor().contribute_sync(
        _ctx(tmp_path, ["LINK.md"]),
    )

    assert fragment is None


@pytest.mark.parametrize(
    "channel, meta, origin, allowed, expect_hint",
    [
        ("console", {}, {}, None, True),
        ("console", {"is_group": False}, {"source": "chat"}, None, True),
        ("console", {"is_group": True}, {}, None, False),
        ("console", {}, {"channel_meta": {"is_group": True}}, None, False),
        ("console", {}, {"_spawn_subagent": True}, None, False),
        ("console", {}, {"root_agent_id": "caller"}, None, False),
        ("console", {}, {"source": "cron"}, None, False),
        ("console", {}, {}, ["execute_shell_command"], False),
        ("console", {}, {}, ["send_file_to_user"], False),
        ("dingtalk", {}, {"channel": "console"}, None, False),
        (None, {}, {}, None, False),
    ],
)
@pytest.mark.asyncio
async def test_shell_file_delivery_hint_scope(
    tmp_path,
    channel,
    meta,
    origin,
    allowed,
    expect_hint,
):
    """Suggest delivery only for direct Console chats with both tools."""
    from agentscope.tool import FunctionTool

    from qwenpaw.agents.tools import execute_shell_command, send_file_to_user
    from qwenpaw.config.config import AgentProfileConfig
    from qwenpaw.runtime.builder import AgentBuilder

    ctx = _ctx(tmp_path, [])
    ctx.request = SimpleNamespace(
        channel=channel,
        channel_meta=meta,
        request_context=origin,
    )
    config = AgentProfileConfig(id="test_agent", name="test")
    builder = AgentBuilder()
    await builder.build_toolkit(
        config,
        ctx=ctx,
        workspace_dir=str(tmp_path),
        request_context={"subagent_allowed_tools": allowed},
        extra_tools=[
            FunctionTool(execute_shell_command),
            FunctionTool(send_file_to_user),
        ],
    )
    prompt = builder.build_prompt(ctx, config)
    assert ("`send_file_to_user`" in prompt) is expect_hint
