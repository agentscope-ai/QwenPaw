# -*- coding: utf-8 -*-
"""Tests for CloudPaw prompt and toolkit patches."""

import importlib.util
import sys
import types
from pathlib import Path

import pytest
from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionMode
from agentscope.state import AgentState
from agentscope.tool import FunctionTool, ToolChunk

from qwenpaw.modes.coding.code_mode import CodeModeTool
from qwenpaw.runtime.builder import AgentBuilder


def _load_mission_prompts(monkeypatch):
    """Load mission prompts without importing the full qwenpaw package."""
    for package_name in (
        "qwenpaw",
        "qwenpaw.modes",
        "qwenpaw.modes.mission",
    ):
        package = types.ModuleType(package_name)
        package.__path__ = []
        monkeypatch.setitem(sys.modules, package_name, package)

    prompts_path = (
        Path(__file__).parents[3]
        / "src"
        / "qwenpaw"
        / "modes"
        / "mission"
        / "prompts.py"
    )
    spec = importlib.util.spec_from_file_location(
        "qwenpaw.modes.mission.prompts",
        prompts_path,
    )
    assert spec is not None
    assert spec.loader is not None
    mission_prompts = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(
        sys.modules,
        "qwenpaw.modes.mission.prompts",
        mission_prompts,
    )
    spec.loader.exec_module(mission_prompts)

    mission_handler = types.ModuleType("qwenpaw.modes.mission.handler")
    mission_handler.build_master_prompt = mission_prompts.build_master_prompt
    monkeypatch.setitem(
        sys.modules,
        "qwenpaw.modes.mission.handler",
        mission_handler,
    )
    return mission_prompts, mission_handler


def test_mission_patch_accepts_upstream_prompt_kwargs(monkeypatch):
    """Both patched prompt paths accept the upstream mission kwargs."""
    mission_prompts, mission_handler = _load_mission_prompts(monkeypatch)

    from plugins.bundle.cloudpaw.hooks import _patch_mission_master_prompt

    _patch_mission_master_prompt()

    prompt_kwargs = {
        "loop_dir": "/tmp/mission-loop",
        "verification_instructions": "Check the regression scenario.",
        "max_retries_per_story": 7,
    }
    default_prompt = mission_prompts.build_master_prompt(
        agent_id="default",
        **prompt_kwargs,
    )
    cloudpaw_prompt = mission_handler.build_master_prompt(
        agent_id="cloud-orchestrator",
        **prompt_kwargs,
    )

    assert "Check the regression scenario." in default_prompt
    assert "Max 7 retries per story" in default_prompt
    assert "Check the regression scenario." in cloudpaw_prompt
    for prompt in (default_prompt, cloudpaw_prompt):
        before, waiting, after = prompt.partition(
            '"current_phase": "waiting_user"',
        )
        assert waiting
        assert "/tmp/mission-loop/loop_config.json" in before
        assert '"current_phase": "execution"' in after


@pytest.mark.parametrize("registered", [False, True])
async def test_cloudpaw_code_mode_tools_remain_callable(
    monkeypatch,
    registered,
):
    """Injected tools run through CPython without replacing existing tools."""
    from plugins.bundle.cloudpaw import hooks
    from plugins.bundle.cloudpaw.hooks import _patch_build_toolkit

    async def cloudpaw_probe():
        """Return a result without external services."""
        return ToolChunk(content=[TextBlock(text="plugin-result")])

    existing = FunctionTool(cloudpaw_probe)
    monkeypatch.setattr(hooks, "_ORCHESTRATOR_PLUGIN_TOOLS", (cloudpaw_probe,))
    monkeypatch.setattr(
        AgentBuilder,
        "build_toolkit",
        AgentBuilder.build_toolkit,
    )
    monkeypatch.setattr(CodeModeTool, "sandbox_config", lambda _self: None)
    _patch_build_toolkit()
    toolkit = await AgentBuilder().build_toolkit(
        types.SimpleNamespace(
            coding_mode=types.SimpleNamespace(enabled=True),
        ),
        agent_id=hooks.BUILTIN_ORCHESTRATION_AGENT_ID,
        extra_tools=[existing] if registered else [],
    )
    if registered:
        assert await toolkit.get_tool("cloudpaw_probe") is existing
    schemas = await toolkit.get_tool_schemas()
    assert [schema["function"]["name"] for schema in schemas] == [
        "run_code",
    ]
    state = AgentState()
    state.permission_context.mode = PermissionMode.BYPASS
    result = await toolkit.code.call(
        "r = await tools.cloudpaw_probe()\ntext(r['content'][0]['text'])",
        state,
    )
    assert result.state == ToolResultState.SUCCESS
    assert result.content[0].text == "plugin-result"
