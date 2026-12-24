# -*- coding: utf-8 -*-
"""Tests for the ``qwenpaw task`` headless CLI command."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from click.testing import CliRunner

from qwenpaw.agents import model_factory
from qwenpaw.cli.main import cli
from qwenpaw.cli.task_cmd import _read_instruction
from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig
from qwenpaw.exceptions import ProviderError
from qwenpaw.providers.openai_provider import OpenAIProvider
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.runtime.builder import AgentBuilder


# ── _read_instruction ────────────────────────────────────────────────


def test_read_instruction_returns_raw_text() -> None:
    assert _read_instruction("do something") == "do something"


def test_read_instruction_reads_file_content(tmp_path) -> None:
    md = tmp_path / "task.md"
    md.write_text("# Instruction\nDo the thing.", encoding="utf-8")
    assert _read_instruction(str(md)) == "# Instruction\nDo the thing."


def test_read_instruction_nonexistent_path_returns_raw() -> None:
    result = _read_instruction("/nonexistent/path/to/file.md")
    assert result == "/nonexistent/path/to/file.md"


# ── CLI surface ──────────────────────────────────────────────────────


def test_task_command_registered_in_cli() -> None:
    result = CliRunner().invoke(cli, ["task", "--help"])
    assert result.exit_code == 0
    for flag in (
        "--instruction",
        "--model",
        "--no-guard",
        "--skills-dir",
        "--output-dir",
        "--max-iters",
        "--timeout",
        "--agent-id",
    ):
        assert flag in result.output


def test_task_rejects_empty_instruction(monkeypatch) -> None:
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        MagicMock(),
    )
    result = CliRunner().invoke(cli, ["task", "-i", "   "])
    assert result.exit_code != 0
    assert (
        "empty" in result.output.lower()
        or "empty" in (result.stderr_bytes or b"").decode().lower()
    )


def test_task_reports_missing_agent_without_traceback(monkeypatch) -> None:
    from qwenpaw.exceptions import ConfigurationException

    missing_agent = "missing-agent"

    def _raise_missing_agent(agent_id: str) -> None:
        raise ConfigurationException(
            config_key="agent",
            message=f"Agent '{agent_id}' not found in config",
        )

    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        _raise_missing_agent,
    )

    result = CliRunner().invoke(
        cli,
        [
            "task",
            "-i",
            "hello",
            "--agent-id",
            missing_agent,
        ],
    )
    output = result.output
    if result.stderr_bytes:
        output = f"{output}\n{result.stderr_bytes.decode()}"

    assert result.exit_code == 1
    assert "Error loading agent config" in output
    assert f"Agent '{missing_agent}' not found in config" in output
    assert "Traceback" not in output


# ── --model flag ─────────────────────────────────────────────────────


def test_model_flag_overrides_agent_config(monkeypatch) -> None:
    from qwenpaw.config.config import AgentProfileConfig

    fake_config = AgentProfileConfig(id="default", name="Default")
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _aid: fake_config,
    )
    monkeypatch.setattr(
        "qwenpaw.cli.task_cmd._run_task",
        AsyncMock(
            return_value={"status": "success", "response": "", "usage": {}},
        ),
    )

    CliRunner().invoke(
        cli,
        ["task", "-i", "hello", "-m", "dashscope/qwen3.6-plus"],
    )

    assert fake_config.active_model is not None
    assert fake_config.active_model.provider_id == "dashscope"
    assert fake_config.active_model.model == "qwen3.6-plus"


def test_model_flag_without_slash(monkeypatch) -> None:
    from qwenpaw.config.config import AgentProfileConfig

    fake_config = AgentProfileConfig(id="default", name="Default")
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _aid: fake_config,
    )
    monkeypatch.setattr(
        "qwenpaw.cli.task_cmd._run_task",
        AsyncMock(
            return_value={"status": "success", "response": "", "usage": {}},
        ),
    )

    CliRunner().invoke(cli, ["task", "-i", "hello", "-m", "gpt-4o"])

    assert fake_config.active_model is not None
    assert fake_config.active_model.provider_id == ""
    assert fake_config.active_model.model == "gpt-4o"


# ── --output-dir ─────────────────────────────────────────────────────


def test_output_dir_writes_result_json(monkeypatch, tmp_path) -> None:
    from qwenpaw.config.config import AgentProfileConfig

    out_dir = tmp_path / "results"

    fake_config = AgentProfileConfig(id="default", name="Default")
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _aid: fake_config,
    )

    async def _fake_run_task(**kwargs):
        result = {
            "status": "success",
            "elapsed_seconds": 1.0,
            "response": "42",
            "usage": {},
        }
        od = kwargs.get("output_dir")
        if od:
            p = Path(od)
            p.mkdir(parents=True, exist_ok=True)
            (p / "result.json").write_text(
                json.dumps(result, indent=2),
                encoding="utf-8",
            )
        return result

    monkeypatch.setattr("qwenpaw.cli.task_cmd._run_task", _fake_run_task)

    result = CliRunner().invoke(
        cli,
        ["task", "-i", "hello", "--output-dir", str(out_dir)],
    )

    assert result.exit_code == 0
    result_file = out_dir / "result.json"
    assert result_file.exists()
    data = json.loads(result_file.read_text())
    assert data["status"] == "success"
    assert data["response"] == "42"


# ── Exit codes & stdout ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "status",
    ["error", "timeout"],
)
def test_exit_code_one_on_failure(monkeypatch, status) -> None:
    from qwenpaw.config.config import AgentProfileConfig

    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _aid: AgentProfileConfig(id="default", name="Default"),
    )
    monkeypatch.setattr(
        "qwenpaw.cli.task_cmd._run_task",
        AsyncMock(
            return_value={
                "status": status,
                "response": "",
                "usage": {},
            },
        ),
    )

    result = CliRunner().invoke(cli, ["task", "-i", "hello"])
    assert result.exit_code == 1


def test_stdout_json_and_default_context(monkeypatch) -> None:
    """Happy-path: valid JSON on stdout, exit 0, no headless overrides."""
    from qwenpaw.config.config import AgentProfileConfig

    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _aid: AgentProfileConfig(id="default", name="Default"),
    )

    captured_ctx: dict = {}

    async def _fake_run_task(**kwargs):
        captured_ctx.update(kwargs["request_context"])
        return {
            "status": "success",
            "elapsed_seconds": 1.5,
            "response": "hello",
            "usage": {},
        }

    monkeypatch.setattr("qwenpaw.cli.task_cmd._run_task", _fake_run_task)

    result = CliRunner().invoke(cli, ["task", "-i", "hello"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["status"] == "success"
    assert "usage" in data
    assert "elapsed_seconds" in data
    assert "_headless_tool_guard" not in captured_ctx
    assert "_headless_skills_dir" not in captured_ctx


# ── Full CLI → request_context → component e2e ──────────────────────


def test_e2e_cli_no_guard_and_skills_dir(monkeypatch, tmp_path):
    """Full chain: CLI flags → _run_task kwargs.

    Verifies ``--no-guard`` propagates via ``request_context``,
    ``--skills-dir`` is forwarded as a dedicated ``skills_dir`` kwarg
    (no longer embedded in ``request_context``), and neither flag
    pollutes environment variables.
    """
    from qwenpaw.config.config import AgentProfileConfig

    skills_dir = tmp_path / "my_skills"
    skill_sub = skills_dir / "e2e-skill"
    skill_sub.mkdir(parents=True)
    (skill_sub / "SKILL.md").write_text(
        "---\nname: e2e-skill\ndescription: test\n---\n",
    )

    fake_config = AgentProfileConfig(
        id="e2e",
        name="E2E",
        workspace_dir=str(tmp_path / "workspace"),
    )
    (tmp_path / "workspace").mkdir()
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _aid: fake_config,
    )

    captured: dict = {}

    async def _spy_run_task(**kwargs):
        ctx = kwargs["request_context"]
        captured["request_context"] = dict(ctx)
        captured["skills_dir"] = kwargs.get("skills_dir")
        captured["env_tool_guard"] = os.environ.get(
            "QWENPAW_TOOL_GUARD_ENABLED",
        )
        captured["env_skills_dir"] = os.environ.get("QWENPAW_SKILLS_DIR")
        captured["guard_bypassed"] = (
            ctx.get("_headless_tool_guard", "true").lower() == "false"
        )
        return {
            "status": "success",
            "response": "ok",
            "elapsed_seconds": 0.01,
            "usage": {},
        }

    monkeypatch.setattr("qwenpaw.cli.task_cmd._run_task", _spy_run_task)

    result = CliRunner().invoke(
        cli,
        [
            "task",
            "-i",
            "do the thing",
            "--no-guard",
            "--skills-dir",
            str(skills_dir),
            "--agent-id",
            "e2e",
        ],
    )

    assert result.exit_code == 0, result.output

    ctx = captured["request_context"]
    assert ctx["_headless_tool_guard"] == "false"
    assert "_headless_skills_dir" not in ctx
    assert ctx["session_id"] == "headless-task"
    assert ctx["agent_id"] == "e2e"
    assert captured["skills_dir"] == str(skills_dir)
    assert captured["env_tool_guard"] is None
    assert captured["env_skills_dir"] is None
    assert captured["guard_bypassed"] is True
    data = json.loads(result.output)
    assert data["status"] == "success"


# ── _isolated_skills_workspace ───────────────────────────────────────


def test_isolated_workspace_creates_overlay(tmp_path):
    """Overlay workspace symlinks skills and pre-populates manifest."""
    from qwenpaw.cli.task_cmd import _isolated_skills_workspace
    from qwenpaw.agents.skill_system import resolve_effective_skills

    skills_dir = tmp_path / "ext_skills"
    (skills_dir / "alpha").mkdir(parents=True)
    (skills_dir / "alpha" / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: Test alpha skill\n---\n# alpha\n",
        encoding="utf-8",
    )
    (skills_dir / "beta").mkdir(parents=True)
    (skills_dir / "beta" / "SKILL.md").write_text(
        "---\nname: beta\ndescription: Test beta skill\n---\n# beta\n",
        encoding="utf-8",
    )
    (skills_dir / "not-a-skill").mkdir(parents=True)

    base_ws = tmp_path / "real_workspace"
    base_ws.mkdir()
    (base_ws / "AGENTS.md").write_text("agent prompt")

    with _isolated_skills_workspace(
        str(skills_dir),
        base_ws,
    ) as overlay:
        assert overlay is not None
        assert overlay != base_ws

        assert (overlay / "skills").is_symlink()
        assert (overlay / "skills").resolve() == skills_dir.resolve()

        manifest_path = overlay / "skill.json"
        assert manifest_path.exists()
        manifest = json.loads(manifest_path.read_text())
        assert "alpha" in manifest["skills"]
        assert "beta" in manifest["skills"]
        assert "not-a-skill" not in manifest["skills"]
        assert manifest["skills"]["alpha"]["enabled"] is True

        assert (overlay / "AGENTS.md").is_symlink()
        assert (overlay / "AGENTS.md").read_text() == "agent prompt"

        resolved = resolve_effective_skills(overlay, "console")
        assert sorted(resolved) == ["alpha", "beta"]

    assert not overlay.exists()


def test_isolated_workspace_none_without_skills_dir(tmp_path):
    """Without skills_dir the context manager yields base_workspace as-is."""
    from qwenpaw.cli.task_cmd import _isolated_skills_workspace

    base_ws = tmp_path / "ws"
    base_ws.mkdir()

    with _isolated_skills_workspace(None, base_ws) as result:
        assert result == base_ws


def test_isolated_workspace_does_not_pollute_real_workspace(tmp_path):
    """Real workspace must have zero new files after overlay teardown."""
    from qwenpaw.cli.task_cmd import _isolated_skills_workspace

    skills_dir = tmp_path / "skills_src"
    (skills_dir / "s1").mkdir(parents=True)
    (skills_dir / "s1" / "SKILL.md").write_text("# s1\n")

    real_ws = tmp_path / "workspace"
    real_ws.mkdir()
    original_contents = set(real_ws.iterdir())

    with _isolated_skills_workspace(str(skills_dir), real_ws):
        pass

    assert set(real_ws.iterdir()) == original_contents


# ── _run_task ────────────────────────────────────────────────────────


@pytest.mark.parametrize("outcome", ["success", "error", "timeout"])
async def test_run_task_sends_a_valid_user_message(
    monkeypatch,
    outcome,
) -> None:
    """``_run_task`` must build a message AgentScope 2.0 accepts.

    ``Msg.content`` is typed ``list[ContentBlock]``, so a bare string
    raises a pydantic ``ValidationError`` that the surrounding
    ``except Exception`` turns into ``status="error"`` — the task never
    reaches the agent.
    """
    from qwenpaw.config.config import AgentProfileConfig
    from qwenpaw.cli.task_cmd import _run_task
    from qwenpaw.modes.default import resolve_max_iterations

    captured: dict = {}

    class _FakeAgent:
        model = None

        async def close(self):
            captured["closed"] = True

        async def reply(self, msgs):
            captured["msgs"] = list(msgs)
            if outcome == "error":
                raise RuntimeError("model failed")
            if outcome == "timeout":
                raise TimeoutError()
            reply = MagicMock()
            reply.get_text_content.return_value = "done"
            return reply

    class _FakeBuilder:
        async def build(self, ctx):
            captured["ctx"] = ctx
            return _FakeAgent()

    monkeypatch.setattr(
        "qwenpaw.runtime.builder.AgentBuilder",
        _FakeBuilder,
    )

    result = await _run_task(
        instruction="do the thing",
        agent_config=AgentProfileConfig(id="default", name="Default"),
        request_context={"_headless_tool_guard": "false"},
        max_iters=1,
        timeout=30,
        output_dir=None,
    )

    assert result["status"] == outcome
    assert result["response"] == ("done" if outcome == "success" else "")
    msg = captured["msgs"][0]
    assert msg.role == "user"
    assert msg.content[0].type == "text"
    assert msg.content[0].text == "do the thing"

    assert resolve_max_iterations(captured["ctx"].agent_config.running) == 1
    assert captured["ctx"].request.request_context == {
        "_headless_tool_guard": "false",
    }
    assert captured["closed"]


@pytest.mark.parametrize(
    f"flag_value",
    [
        f"dashscope/qwen3.6-plus",
        f"ollama/qwen3:8b",
    ],
)
def test_model_flag_marks_request_source_without_model_slot_override(
    monkeypatch,
    flag_value: str,
) -> None:
    """CLI --model records request source without forcing catalog override."""
    fake_config = AgentProfileConfig(id=f"default", name=f"Default")
    monkeypatch.setattr(
        f"qwenpaw.config.config.load_agent_config",
        lambda _aid: fake_config,
    )
    captured_ctx: dict = {}

    async def _fake_run_task(**kwargs):
        captured_ctx.update(kwargs[f"request_context"])
        return {
            f"status": f"success",
            f"elapsed_seconds": 0.1,
            f"response": f"ok",
            f"usage": {},
        }

    monkeypatch.setattr(f"qwenpaw.cli.task_cmd._run_task", _fake_run_task)

    result = CliRunner().invoke(
        cli,
        [f"task", f"-i", f"hello", f"-m", flag_value],
    )

    assert result.exit_code == 0, result.output
    assert f"model_slot_override" not in captured_ctx
    assert fake_config.active_model_source() == f"request"


def test_task_cli_disabled_model_override_raises_without_fallback(
    monkeypatch,
    tmp_path,
) -> None:
    """Explicit CLI --model on a disabled provider never falls back."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    global_slot = ModelSlotConfig(provider_id=f"global-p", model=f"g1")
    global_calls: list[str] = []

    def _forbid_global_model(model_id: str):
        global_calls.append(model_id)
        raise AssertionError(f"must not fall back to global provider")

    providers = {
        f"disabled-p": SimpleNamespace(id=f"disabled-p", enabled=False),
        f"global-p": SimpleNamespace(
            id=f"global-p",
            enabled=True,
            get_chat_model_instance=_forbid_global_model,
        ),
    }
    manager = SimpleNamespace(
        active_model=global_slot,
        get_active_model=lambda: global_slot,
        get_provider=providers.get,
    )
    fake_config = AgentProfileConfig(
        id=f"default",
        name=f"Default",
        workspace_dir=str(tmp_path),
    )
    monkeypatch.setattr(
        f"qwenpaw.config.config.load_agent_config",
        lambda _aid: fake_config,
    )
    monkeypatch.setattr(ProviderManager, f"get_instance", lambda: manager)
    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(get_instance=lambda: manager),
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.ensure_skills_initialized",
        lambda _ws: None,
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.resolve_effective_skills",
        lambda _ws, _ch: [],
    )
    monkeypatch.setattr(
        AgentBuilder,
        f"_init_governor",
        staticmethod(lambda *_a, **_kw: None),
    )
    monkeypatch.setattr(
        AgentBuilder,
        f"_collect_driver_tools_and_prompts",
        AsyncMock(return_value=([], [])),
    )

    result = CliRunner().invoke(
        cli,
        [f"task", f"-i", f"secret task", f"-m", f"disabled-p/m1"],
    )

    assert result.exit_code != 0
    assert isinstance(result.exception, ProviderError)
    assert f"Provider 'disabled-p' is disabled" in str(result.exception)
    assert not global_calls


def test_task_cli_allows_unlisted_model_on_enabled_openai_provider(
    monkeypatch,
    tmp_path,
) -> None:
    """CLI --model keeps baseline support for unlisted OpenAI model IDs."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    provider = OpenAIProvider(
        id=f"custom-openai",
        name=f"Custom OpenAI",
        base_url=f"https://api.example/v1",
        api_key=f"sk-test",
        models=[],
        extra_models=[],
        enabled=True,
    )
    manager = SimpleNamespace(
        active_model=None,
        get_active_model=lambda: None,
        get_provider=lambda pid: provider if pid == f"custom-openai" else None,
    )
    fake_config = AgentProfileConfig(
        id=f"default",
        name=f"Default",
        workspace_dir=str(tmp_path),
    )
    monkeypatch.setattr(
        f"qwenpaw.config.config.load_agent_config",
        lambda _aid: fake_config,
    )
    monkeypatch.setattr(ProviderManager, f"get_instance", lambda: manager)
    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(get_instance=lambda: manager),
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.ensure_skills_initialized",
        lambda _ws: None,
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.resolve_effective_skills",
        lambda _ws, _ch: [],
    )
    monkeypatch.setattr(
        AgentBuilder,
        f"_init_governor",
        staticmethod(lambda *_a, **_kw: None),
    )
    monkeypatch.setattr(
        AgentBuilder,
        f"_collect_driver_tools_and_prompts",
        AsyncMock(return_value=([], [])),
    )
    fake_toolkit = SimpleNamespace(tool_groups=[SimpleNamespace(tools=[])])
    monkeypatch.setattr(
        AgentBuilder,
        f"build_toolkit",
        AsyncMock(return_value=fake_toolkit),
    )
    monkeypatch.setattr(
        AgentBuilder,
        f"_build_offloader",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        AgentBuilder,
        f"_build_scroll_components",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        AgentBuilder,
        f"_build_middlewares",
        lambda *_a, **_kw: [],
    )
    built_models: list = []

    class _FakeAgent:
        def __init__(self, **kwargs):
            self.toolkit = fake_toolkit
            self.model = kwargs[f"model"]
            built_models.append(self.model)

        async def reply(self, _msgs):
            reply = MagicMock()
            reply.get_text_content.return_value = f"ok"
            return reply

        async def close(self):
            return None

    monkeypatch.setattr(f"qwenpaw.agents.react_agent.QwenPawAgent", _FakeAgent)

    result = CliRunner().invoke(
        cli,
        [f"task", f"-i", f"hello", f"-m", f"custom-openai/unlisted-model-v9"],
    )

    assert result.exit_code == 0, result.output
    assert len(built_models) == 1
    assert built_models[0].model_key == f"custom-openai:unlisted-model-v9"
