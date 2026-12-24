# -*- coding: utf-8 -*-
# pylint: disable=protected-access,redefined-outer-name,unused-argument
"""Conversation commands must share normal turns' model-selection scope."""

import logging
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.message import Msg, TextBlock
from agentscope.model import ChatModelBase
from agentscope.state import AgentState

from qwenpaw.agents import model_factory
from qwenpaw.agents.command_handler import CommandHandler
from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig
from qwenpaw.config.runtime import RuntimeParameters
from qwenpaw.exceptions import ProviderError
from qwenpaw.providers import hub_managed
from qwenpaw.providers.provider import ModelInfo
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.runtime import builtin_commands
from qwenpaw.runtime.builder import AgentBuilder
from qwenpaw.services.session_config import resolve_runtime_parameters


@pytest.fixture
async def conversation(tmp_path, monkeypatch):
    default = ModelSlotConfig(provider_id="default", model="M1")
    selected = ModelSlotConfig(provider_id="session", model="M2")
    config = AgentProfileConfig(
        id="agent",
        name="Agent",
        active_model=default,
        thinking_level="high",
    )
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    chat = await manager.create_chat(
        ChatSpec(session_id="s", user_id="u", channel="console"),
    )
    await manager.set_session_model(chat.id, selected.model_dump())
    # A colliding session belonging to another user must never win lookup.
    other = await manager.create_chat(
        ChatSpec(session_id="s", user_id="other", channel="console"),
    )
    await manager.set_session_model(
        other.id,
        {"provider_id": "wrong-user", "model": "private"},
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(
            chat_manager=manager,
            memory_manager=None,
            workspace_dir="",
        ),
        workspace_dir=tmp_path,
        agent_id="agent",
        session_id="s",
        request=SimpleNamespace(
            channel="console",
            user_id="u",
            request_context={},
        ),
        extras={},
    )
    state = AgentState()
    state.context.append(
        Msg(
            name="user",
            role="user",
            content=[TextBlock(type="text", text="Conversation content")],
        ),
    )
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _: config,
    )
    monkeypatch.setattr(
        "qwenpaw.agents.command_handler.load_agent_config",
        lambda _: config,
    )
    monkeypatch.setattr(
        builtin_commands,
        "_load_agent_state",
        AsyncMock(return_value=(state, {})),
    )
    monkeypatch.setattr(builtin_commands, "_save_agent_state", AsyncMock())
    return ctx, config, selected, state


@pytest.mark.parametrize("strategy", ["scroll", "native"])
@pytest.mark.parametrize(
    "selection",
    ["session", "request", "context", "inherit"],
)
async def test_compact_uses_effective_model(
    conversation,
    monkeypatch,
    strategy,
    selection,
):
    ctx, config, selected, _state = conversation
    config.running.light_context_config.strategy = strategy
    config.running.light_context_config.context_compact_config.enabled = True
    override = ModelSlotConfig(provider_id="request", model="M3")
    expected = selected
    if selection == "request":
        ctx.request.model_slot_override = override.model_dump()
        expected = override
    elif selection == "context":
        ctx.request.request_context = {"model_slot_override": "request:M3"}
        expected = override
    elif selection == "inherit":
        chat_id = await ctx.workspace.chat_manager.get_chat_id_by_session(
            "s",
            "console",
            "u",
        )
        await ctx.workspace.chat_manager.set_session_model(chat_id, None)
        expected = config.active_model
    model = object()
    factory = AsyncMock(return_value=(model, None))
    monkeypatch.setattr(
        "qwenpaw.agents.model_factory.create_model_and_formatter_async",
        factory,
    )
    built = []

    def make_agent(**kwargs):
        agent = SimpleNamespace(**kwargs)
        agent.compress_context = AsyncMock()
        built.append(agent)
        return agent

    monkeypatch.setattr("agentscope.agent.Agent", make_agent)
    scroll = SimpleNamespace(
        load_state=lambda _: None,
        compress=AsyncMock(),
        to_dict=lambda: {},
        describe_index=lambda: "",
        describe_summary=lambda: "",
        last_compress={},
        close=lambda: None,
    )
    monkeypatch.setattr(
        CommandHandler,
        "_build_standalone_scroll_manager",
        AsyncMock(return_value=scroll if strategy == "scroll" else None),
    )
    prompt_configs = []

    def build_prompt(_builder, _ctx, cfg):
        prompt_configs.append(cfg)
        return "System prompt"

    monkeypatch.setattr(AgentBuilder, "build_prompt", build_prompt)
    lookup = AsyncMock(
        wraps=ctx.workspace.chat_manager.get_chat_id_by_session,
    )
    monkeypatch.setattr(
        ctx.workspace.chat_manager,
        "get_chat_id_by_session",
        lookup,
    )
    await builtin_commands._make_conversation_adapter("compact").handler(
        ctx,
        "",
    )
    used = factory.await_args.kwargs["agent_config"]
    assert prompt_configs[0] is used
    lookup.assert_awaited_once()
    assert used.active_model == expected
    assert used.thinking_level == (
        "high" if selection == "inherit" else "inherit"
    )
    assert config.active_model.model == "M1"
    assert config.thinking_level == "high"
    assert built[0].model is model
    if strategy == "scroll":
        assert scroll.compress.await_args.args[0] is built[0]
    else:
        built[0].compress_context.assert_awaited_once()


@pytest.mark.parametrize("selection", ["session", "request"])
async def test_history_reports_effective_context_window(
    conversation,
    monkeypatch,
    selection,
):
    ctx, config, _selected, _state = conversation
    if selection == "request":
        ctx.request.model_slot_override = "request:M3"
    monkeypatch.setattr(
        "qwenpaw.agents.command_handler.get_model_max_input_length",
        lambda cfg: {"M1": 1000, "M2": 2000, "M3": 3000}[
            cfg.active_model.model
        ],
    )
    formatter = AsyncMock(return_value="History")
    monkeypatch.setattr(
        "qwenpaw.agents.command_handler.format_history_str",
        formatter,
    )
    await builtin_commands._make_conversation_adapter("history").handler(
        ctx,
        "",
    )
    assert formatter.await_args.args[2] == (
        3000 if selection == "request" else 2000
    )
    assert config.active_model.model == "M1"


async def test_standalone_system_prompt_reports_session_model(
    conversation,
    monkeypatch,
):
    ctx, config, _selected, _state = conversation
    monkeypatch.setattr(
        AgentBuilder,
        "build_prompt",
        lambda self, context, cfg: self._build_env_context(context, cfg),
    )
    result = await builtin_commands._make_conversation_adapter(
        "system_prompt",
    ).handler(ctx, "")
    text = result.get_text_content()
    assert "powered by M2" in text
    assert "powered by M1" not in text
    assert config.active_model.model == "M1"


class _StopAfterPrecheck(RuntimeError):
    """Sentinel raised once AgentBuilder passes model pre-validation."""


async def test_builder_incomplete_override_keeps_valid_agent_model(
    tmp_path,
    monkeypatch,
):
    """Incomplete request overrides must not mask a valid agent model."""
    agent_slot = ModelSlotConfig(provider_id=f"agent-p", model=f"agent-m")
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=agent_slot,
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(
            chat_manager=None,
            memory_manager=None,
            workspace_dir=str(tmp_path),
            plugins=None,
        ),
        workspace_dir=tmp_path,
        agent_id=f"agent",
        session_id=f"s",
        request=SimpleNamespace(
            channel=f"console",
            user_id=f"u",
            model_slot_override={f"model": f"s"},
            request_context={},
        ),
        extras={},
    )
    monkeypatch.setattr(
        ProviderManager,
        f"get_instance",
        lambda: SimpleNamespace(get_active_model=lambda: None),
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.ensure_skills_initialized",
        lambda _ws: (_ for _ in ()).throw(_StopAfterPrecheck()),
    )

    with RuntimeParameters(profile=config).scope():
        ctx.parameters, _ = await resolve_runtime_parameters(ctx)
    ctx.agent_config = ctx.parameters.config
    with pytest.raises(_StopAfterPrecheck):
        await AgentBuilder().build(ctx)

    assert ctx.agent_config.active_model == agent_slot


async def test_builder_global_model_fallback_offloads_manager_init(
    tmp_path,
    monkeypatch,
):
    """Cold-start ProviderManager.get_instance() runs on a worker thread."""
    caller_thread = threading.get_ident()
    init_threads: list[int] = []
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=None,
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(
            chat_manager=None,
            memory_manager=None,
            workspace_dir=str(tmp_path),
            plugins=None,
        ),
        workspace_dir=tmp_path,
        agent_id=f"agent",
        session_id=f"s",
        request=SimpleNamespace(
            channel=f"console",
            user_id=f"u",
            request_context={},
        ),
        extras={},
    )

    def record_get_instance():
        init_threads.append(threading.get_ident())
        return SimpleNamespace(
            get_active_model=lambda: ModelSlotConfig(
                provider_id=f"global-p",
                model=f"global-m",
            ),
        )

    monkeypatch.setattr(
        ProviderManager,
        f"get_instance",
        record_get_instance,
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.ensure_skills_initialized",
        lambda _ws: (_ for _ in ()).throw(_StopAfterPrecheck()),
    )

    with RuntimeParameters(profile=config).scope():
        ctx.parameters, _ = await resolve_runtime_parameters(ctx)
    ctx.agent_config = ctx.parameters.config
    with pytest.raises(_StopAfterPrecheck):
        await AgentBuilder().build(ctx)

    assert init_threads
    assert all(tid != caller_thread for tid in init_threads)


class _StubChatModel(ChatModelBase):
    """Minimal ChatModelBase for AgentBuilder fallback tests."""

    def __init__(self, model_id: str) -> None:
        super().__init__(
            credential=None,
            model=model_id,
            parameters=ChatModelBase.Parameters(),
            stream=True,
            context_size=32768,
        )
        self.formatter = None

    async def __call__(self, *args, **kwargs):
        raise NotImplementedError


def _make_capability_provider(
    provider_id: str,
    model_id: str,
    *,
    enabled: bool,
    supports_image: bool,
):
    info = ModelInfo(
        id=model_id,
        name=model_id,
        supports_image=supports_image,
        supports_video=False,
        supports_multimodal=supports_image,
    )
    return SimpleNamespace(
        id=provider_id,
        name=provider_id,
        enabled=enabled,
        models=[info],
        extra_models=[],
        all_models=lambda: [info],
        get_model_info=lambda mid: info if mid == model_id else None,
        resolve_model_info=lambda mid: info if mid == model_id else None,
        validate_chat_model=lambda _mid: None,
        get_chat_model_instance=lambda mid: _StubChatModel(mid),
        get_context_size=lambda _mid: 32768,
        get_max_input_length=lambda _mid: 32768,
    )


@pytest.mark.parametrize(
    (
        f"disabled_supports_image",
        f"global_supports_image",
        f"expect_text_only_hint",
    ),
    [
        (False, True, False),
        (True, False, True),
    ],
)
async def test_builder_fallback_prompt_uses_effective_model_capabilities(
    tmp_path,
    monkeypatch,
    caplog,
    disabled_supports_image: bool,
    global_supports_image: bool,
    expect_text_only_hint: bool,
):
    """Disabled-provider fallback builds prompt hints from the active model."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    disabled_slot = ModelSlotConfig(
        provider_id=f"disabled-p",
        model=f"disabled-m",
    )
    global_slot = ModelSlotConfig(
        provider_id=f"global-p",
        model=f"global-m",
    )
    providers = {
        f"disabled-p": _make_capability_provider(
            f"disabled-p",
            f"disabled-m",
            enabled=False,
            supports_image=disabled_supports_image,
        ),
        f"global-p": _make_capability_provider(
            f"global-p",
            f"global-m",
            enabled=True,
            supports_image=global_supports_image,
        ),
    }
    manager = SimpleNamespace(
        active_model=global_slot,
        get_active_model=lambda: global_slot,
        get_provider=providers.get,
    )
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=disabled_slot,
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(
            chat_manager=None,
            memory_manager=None,
            workspace_dir=str(tmp_path),
            plugins=None,
        ),
        workspace_dir=tmp_path,
        agent_id=f"agent",
        agent_config=config,
        session_id=f"s",
        session_state=None,
        request=SimpleNamespace(
            channel=f"console",
            user_id=f"u",
            request_context={},
        ),
        extras={},
    )
    monkeypatch.setattr(
        ProviderManager,
        f"get_instance",
        lambda: manager,
    )
    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(get_instance=lambda: manager),
    )
    monkeypatch.setattr(
        model_factory,
        f"_install_model_formatter",
        lambda _model, **_kwargs: None,
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.ensure_skills_initialized",
        lambda _ws: None,
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.resolve_effective_skills",
        lambda _ws, _ch: [],
    )
    builder = AgentBuilder()
    monkeypatch.setattr(builder, f"_init_governor", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        builder,
        f"_collect_driver_tools_and_prompts",
        AsyncMock(return_value=([], [])),
    )
    fake_toolkit = SimpleNamespace(
        tool_groups=[SimpleNamespace(tools=[])],
    )
    monkeypatch.setattr(
        builder,
        f"build_toolkit",
        AsyncMock(return_value=fake_toolkit),
    )
    monkeypatch.setattr(builder, f"_build_offloader", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        builder,
        f"_build_scroll_components",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(builder, f"_build_middlewares", lambda *_a, **_kw: [])
    captured: dict = {}

    def fake_agent(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            toolkit=fake_toolkit,
            system_prompt=kwargs[f"system_prompt"],
            model=kwargs[f"model"],
        )

    monkeypatch.setattr(f"qwenpaw.agents.react_agent.QwenPawAgent", fake_agent)

    with caplog.at_level(logging.INFO):
        agent = await builder.build(ctx)

    assert agent.model.model_key == f"global-p:global-m"
    assert captured[f"agent_config"].active_model == global_slot
    assert ctx.agent_config.active_model == global_slot
    assert config.active_model == disabled_slot
    assert (
        f"You can only understand text content" in agent.system_prompt
    ) is expect_text_only_hint
    assert f"model=global-p/global-m" in caplog.text


@pytest.mark.parametrize(
    (f"hub_supports_image", f"expect_text_only_hint"),
    [
        (False, True),
        (True, False),
    ],
)
async def test_builder_hub_fallback_reuses_model_info_with_single_fetch(
    tmp_path,
    monkeypatch,
    hub_supports_image: bool,
    expect_text_only_hint: bool,
):
    """Hub fallback builds prompt hints from model info without a 2nd fetch."""
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
    disabled_slot = ModelSlotConfig(
        provider_id=f"disabled-p",
        model=f"disabled-m",
    )
    hub_slot = ModelSlotConfig(
        provider_id=hub_managed.PROVIDER_ID,
        model=f"org-model",
    )
    disabled_provider = _make_capability_provider(
        f"disabled-p",
        f"disabled-m",
        enabled=False,
        supports_image=not hub_supports_image,
    )
    providers = {f"disabled-p": disabled_provider}
    directory_calls: list[bool] = []
    catalog = {
        f"models": [
            {
                f"id": f"org-model",
                f"name": f"Org Model",
                f"supports_image": hub_supports_image,
                f"supports_video": False,
                f"input_token_limit": 128000,
                f"output_token_limit": 4096,
                f"supports_agent_thinking": False,
            },
        ],
    }

    def single_shot_directory():
        directory_calls.append(True)
        if len(directory_calls) > 1:
            raise ProviderError(
                message=f"Organization model directory unavailable",
            )
        return catalog

    def get_provider(provider_id: str):
        if provider_id == hub_managed.PROVIDER_ID:
            return hub_managed.managed_provider()
        return providers.get(provider_id)

    manager = SimpleNamespace(
        active_model=hub_slot,
        get_active_model=lambda: pytest.fail(f"should read active_model"),
        get_provider=get_provider,
    )
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=disabled_slot,
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(
            chat_manager=None,
            memory_manager=None,
            workspace_dir=str(tmp_path),
            plugins=None,
        ),
        workspace_dir=tmp_path,
        agent_id=f"agent",
        agent_config=config,
        session_id=f"s",
        session_state=None,
        request=SimpleNamespace(
            channel=f"console",
            user_id=f"u",
            request_context={},
        ),
        extras={},
    )
    monkeypatch.setattr(hub_managed, f"directory", single_shot_directory)
    monkeypatch.setattr(
        hub_managed.ManagedProvider,
        f"get_chat_model_instance",
        lambda _self, mid: _StubChatModel(mid),
    )
    monkeypatch.setattr(
        ProviderManager,
        f"get_instance",
        lambda: manager,
    )
    monkeypatch.setattr(
        model_factory,
        f"ProviderManager",
        SimpleNamespace(get_instance=lambda: manager),
    )
    monkeypatch.setattr(
        model_factory,
        f"_install_model_formatter",
        lambda _model, **_kwargs: None,
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.ensure_skills_initialized",
        lambda _ws: None,
    )
    monkeypatch.setattr(
        f"qwenpaw.agents.skill_system.resolve_effective_skills",
        lambda _ws, _ch: [],
    )
    builder = AgentBuilder()
    monkeypatch.setattr(builder, f"_init_governor", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        builder,
        f"_collect_driver_tools_and_prompts",
        AsyncMock(return_value=([], [])),
    )
    fake_toolkit = SimpleNamespace(
        tool_groups=[SimpleNamespace(tools=[])],
    )
    monkeypatch.setattr(
        builder,
        f"build_toolkit",
        AsyncMock(return_value=fake_toolkit),
    )
    monkeypatch.setattr(builder, f"_build_offloader", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        builder,
        f"_build_scroll_components",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(builder, f"_build_middlewares", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        f"qwenpaw.agents.react_agent.QwenPawAgent",
        lambda **kwargs: SimpleNamespace(
            toolkit=fake_toolkit,
            system_prompt=kwargs[f"system_prompt"],
            model=kwargs[f"model"],
        ),
    )

    agent = await builder.build(ctx)

    assert len(directory_calls) == 1
    assert agent.model.model_key == f"hub-managed:org-model"
    assert (
        f"You can only understand text content" in agent.system_prompt
    ) is expect_text_only_hint
