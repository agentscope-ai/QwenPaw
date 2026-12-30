# -*- coding: utf-8 -*-
"""Explicit skill invocation selects a model for just one request."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.exceptions import ProviderError
from qwenpaw.runtime.slash_command_registry import SlashCommandRegistry
from qwenpaw.runtime.builder import AgentBuilder
from qwenpaw.runtime.builtin_commands import _skill_fallback_handler
from qwenpaw.services.session_thinking import apply_session_thinking
from .test_builtin_commands_skill_fallback import (
    _install_skill,
    _workspace_ctx,
)


def profile():
    return AgentProfileConfig(
        id="agent",
        name="Agent",
        active_model={"provider_id": "default", "model": "large"},
        thinking_level="high",
        skill_models={"deploy": {"provider_id": "local", "model": "small"}},
    )


async def dispatch(tmp_path, query):
    ctx = _workspace_ctx(tmp_path, content=[{"type": "text", "text": query}])
    ctx.agent_id = "agent"
    ctx.session_id = "s"
    ctx.workspace_dir = ctx.workspace.workspace_dir
    ctx.workspace.plugins = None
    ctx.extras = {}
    ctx.request.request_context = {}
    _install_skill(
        ctx.workspace_dir,
        "deploy",
        {"name": "Another", "model": "untrusted:other"},
        "skill body",
    )
    registry = SlashCommandRegistry()
    registry.register_fallback(_skill_fallback_handler)
    await registry.dispatch(query, ctx)
    return ctx


@pytest.mark.parametrize("query", ["/DEPLOY now", "/[deploy] now"])
async def test_skill_turn_and_followup(tmp_path, query):
    config = profile()
    ctx = await dispatch(tmp_path, query)
    selected = await apply_session_thinking(ctx, config)
    assert selected.active_model == ModelSlotConfig(
        provider_id="local",
        model="small",
    )
    assert selected.thinking_level == "inherit"
    assert config.active_model.model == "large"
    assert config.thinking_level == "high"
    for plain in ("continue", "/missing now", "/deploy"):
        other = await dispatch(tmp_path, plain)
        other.request.request_context["invoked_skill"] = "deploy"
        assert (await apply_session_thinking(other, config)) == config


@pytest.mark.parametrize("override", [None, "request:manual"])
async def test_skill_respects_session_and_request(
    tmp_path,
    monkeypatch,
    override,
):
    ctx = await dispatch(tmp_path, "/deploy now")
    ctx.request.model_slot_override = override
    meta = {
        "runtime_context": {"model": {"provider_id": "p", "model": "saved"}},
    }
    ctx.workspace.chat_manager = SimpleNamespace(
        get_chat_id_by_session=AsyncMock(return_value="chat"),
        get_chat=AsyncMock(return_value=SimpleNamespace(meta=meta)),
    )
    monkeypatch.setattr(ProviderManager, "get_instance", lambda: object())
    selected = await apply_session_thinking(ctx, profile())
    assert selected.active_model.model == ("manual" if override else "saved")


@pytest.mark.parametrize(
    "bad",
    [{"model": "m"}, {"provider_id": "p", "model": " "}],
)
def test_invalid_skill_binding_rejected(bad):
    with pytest.raises(ValidationError, match="skill_models"):
        AgentProfileConfig(
            id="agent",
            name="Agent",
            skill_models={"deploy": bad},
        )


@pytest.mark.parametrize("disabled", [False, True])
async def test_builder_passes_bound_slot_to_factory(
    tmp_path,
    monkeypatch,
    disabled,
):
    ctx = await dispatch(tmp_path, "/deploy now")
    ctx.agent_config = profile()
    builder = AgentBuilder()
    monkeypatch.setattr(builder, "_init_governor", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        builder,
        "_collect_driver_tools_and_prompts",
        AsyncMock(return_value=([], [])),
    )
    monkeypatch.setattr(
        "qwenpaw.agents.skill_system.ensure_skills_initialized",
        lambda _ws: None,
    )

    class StopAtFactory(Exception):
        pass

    def capture(model):
        assert model == "small"
        raise StopAtFactory

    provider = SimpleNamespace(
        enabled=not disabled,
        validate_chat_model_override=capture,
    )
    manager = SimpleNamespace(
        get_provider=lambda name: provider if name == "local" else None,
    )
    monkeypatch.setattr(ProviderManager, "get_instance", lambda: manager)
    monkeypatch.setattr("qwenpaw.agents.model_factory.hub_mode", lambda: False)
    if disabled:
        with pytest.raises(ProviderError, match="disabled"):
            await builder.build(ctx)
    else:
        with pytest.raises(StopAtFactory):
            await builder.build(ctx)
    assert ctx.agent_config.active_model == profile().skill_models["deploy"]
    assert ctx.agent_config.active_model_source() == "skill"
