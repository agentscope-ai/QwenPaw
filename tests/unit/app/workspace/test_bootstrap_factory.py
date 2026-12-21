# -*- coding: utf-8 -*-
"""Shared workspace bootstrap for the web and ACP hosts."""
from __future__ import annotations

from qwenpaw.app.workspace.bootstrap_factory import WorkspaceBootstrapFactory
from qwenpaw.checkpoints.hooks import (
    CheckpointAutoSnapshotHook,
    CheckpointQueryGateHook,
)
from qwenpaw.modes.default import DefaultMode
from qwenpaw.tool_calls import ToolCoordinator


def test_workspace_bootstrap_preserves_host_commands_and_builtin_services():
    class HostCommand:
        name = "host-command"

    host_command = HostCommand()
    kwargs = WorkspaceBootstrapFactory.build_bootstrap_kwargs(
        ToolCoordinator(),
        extra_command_specs=[host_command],
    )
    commands = kwargs["builtin_command_specs"]
    names = [spec.name for spec in commands]
    assert host_command in commands
    for name in ("tools", "tool-bg", "tool-cancel"):
        assert names.count(name) == 1
    assert CheckpointQueryGateHook in kwargs["builtin_hook_clses"]
    assert CheckpointAutoSnapshotHook in kwargs["builtin_hook_clses"]
    assert DefaultMode in kwargs["builtin_mode_clses"]
    assert isinstance(kwargs["builtin_tool_funcs"], (list, tuple))
