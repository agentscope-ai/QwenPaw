# -*- coding: utf-8 -*-
"""Session reasoning persists independently from agent and workspace state."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from qwenpaw.app.chats.api import (
    get_chat_thinking,
    get_default_thinking,
    set_chat_model,
    set_chat_thinking,
)
from qwenpaw.app.channels.console.channel import ConsoleChannel
from qwenpaw.app.routers.console import (
    _extract_session_and_payload,
    _persist_pending_project_dirs,
)

from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig
from qwenpaw.exceptions import ProviderError
from qwenpaw.providers.model_info import ModelInfo
from qwenpaw.providers.openai_provider import OpenAIProvider
from qwenpaw.providers.services.aliyun import AliyunTokenPlanProvider
from qwenpaw.providers.thinking import ThinkingControl, ThinkingPreference
from qwenpaw.runtime.backends.session import resolve_chat_harness
from qwenpaw.schemas import AgentRequest
from qwenpaw.services.session_thinking import (
    apply_chat_model_settings,
    apply_session_thinking,
    decision_model_configured,
    session_preference,
    thinking_view,
)


def _workspace(**values):
    """A workspace that resolves a chat's Harness from the chat and Agent."""
    return SimpleNamespace(
        chat_harness=lambda config, chat: resolve_chat_harness(
            config.backend,
            chat,
            None,
        ),
        **values,
    )


@pytest.mark.parametrize("request_form", ["direct", "context", "mapping"])
@pytest.mark.parametrize("slot_form", ["object", "dict", "string"])
async def test_request_model_selects_its_own_thinking(
    request_form,
    slot_form,
):
    """An explicit override must not inherit another model's preference."""
    default = ModelSlotConfig(provider_id="p", model="default")
    selected = ModelSlotConfig(provider_id="p", model="session")
    override = ModelSlotConfig(provider_id="other", model="request:tag")
    config = AgentProfileConfig(
        id="agent",
        name="Agent",
        active_model=default,
        thinking_level="budget",
        thinking_budget=4096,
    )
    chat = SimpleNamespace(
        meta={
            "runtime_context": {
                "model": selected.model_dump(),
                "thinking": {
                    "p:session": {"level": "high"},
                    "other:request:tag": {"level": "low"},
                },
            },
        },
    )
    manager = SimpleNamespace(
        get_chat_id_by_session=AsyncMock(return_value="chat"),
        get_chat=AsyncMock(return_value=chat),
    )
    slot = {
        "object": override,
        "dict": override.model_dump(),
        "string": "other:request:tag",
    }[slot_form]
    values = {
        "channel": "feishu",
        "user_id": "u",
        "request_context": {"model_slot_override": slot},
    }
    if request_form == "direct":
        values["model_slot_override"] = slot
        values["request_context"]["model_slot_override"] = "ignored:model"
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(chat_manager=manager),
        session_id="s",
    )
    if request_form == "mapping":
        ctx.payload = values
    else:
        ctx.request = SimpleNamespace(**values)
    snapshot = await apply_session_thinking(ctx, config)
    assert snapshot.active_model == override
    assert snapshot.thinking_level == "low"
    assert snapshot.thinking_budget is None
    assert config.active_model == default
    assert config.thinking_budget == 4096
    manager.get_chat_id_by_session.assert_awaited_once_with("s", "feishu", "u")


async def test_request_override_works_without_a_registered_chat():
    config = AgentProfileConfig(
        id="agent",
        name="Agent",
        thinking_level="high",
    )
    selected = ModelSlotConfig(provider_id="p", model="m")
    ctx = SimpleNamespace(
        request=SimpleNamespace(model_slot_override=selected),
    )
    with patch(
        "qwenpaw.services.session_thinking.ProviderManager.get_instance",
    ) as factory:
        factory.return_value.active_model = None
        snapshot = await apply_session_thinking(ctx, config)
    assert snapshot.active_model == selected
    assert snapshot.thinking_level == "inherit"
    assert config.active_model is None


async def test_subagent_resolves_parent_conversation_thinking():
    config = AgentProfileConfig(id="agent", name="Agent")
    manager = SimpleNamespace(
        get_chat_id_by_session=AsyncMock(return_value=None),
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(chat_manager=manager),
        session_id="child",
        request=SimpleNamespace(
            channel="console",
            user_id="u",
            request_context={
                "_spawn_subagent": True,
                "parent_session_id": "parent",
            },
        ),
    )
    assert await apply_session_thinking(ctx, config) is config
    manager.get_chat_id_by_session.assert_awaited_once_with(
        "parent",
        "console",
        "u",
    )


async def test_normal_request_keeps_its_own_conversation_identity():
    config = AgentProfileConfig(id="agent", name="Agent")
    manager = SimpleNamespace(
        get_chat_id_by_session=AsyncMock(return_value=None),
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(chat_manager=manager),
        session_id="current",
        request=AgentRequest(
            channel="console",
            user_id="u",
            request_context={
                "parent_session_id": "other",
                "channel": "feishu",
                "user_id": "other-user",
            },
        ),
    )
    assert await apply_session_thinking(ctx, config) is config
    manager.get_chat_id_by_session.assert_awaited_once_with(
        "current",
        "console",
        "u",
    )


@pytest.mark.parametrize("parent_channel", ["console", "feishu"])
@pytest.mark.parametrize("model_override", [None, "p:subagent"])
async def test_console_subagent_inherits_parent_model_and_thinking(
    tmp_path,
    parent_channel,
    model_override,
):
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    parent = await manager.create_chat(
        ChatSpec(
            session_id="parent",
            user_id="alice",
            channel=parent_channel,
        ),
    )
    selected = ModelSlotConfig(provider_id="p", model="selected")
    await manager.set_session_model(parent.id, selected.model_dump())
    expected = (
        ModelSlotConfig(provider_id="p", model="subagent")
        if model_override
        else selected
    )
    await manager.set_session_thinking(
        parent.id,
        ThinkingPreference(level="low"),
        f"{expected.provider_id}:{expected.model}",
    )
    # A more recent chat with the same session must not cross user boundaries.
    other = await manager.create_chat(
        ChatSpec(
            session_id="parent",
            user_id="default",
            channel=parent_channel,
        ),
    )
    await manager.set_session_model(
        other.id,
        {"provider_id": "p", "model": "other-user"},
    )
    request_context = {
        "_spawn_subagent": True,
        "parent_session_id": "parent",
        "channel": parent_channel,
        "user_id": "alice",
    }
    if model_override:
        request_context["model_slot_override"] = model_override
    native = _extract_session_and_payload(
        AgentRequest(session_id="child", request_context=request_context),
    )
    channel = ConsoleChannel(process=AsyncMock(), enabled=True, bot_prefix="")
    request = channel.build_agent_request_from_native(native)
    assert request.channel == "console"
    assert request.user_id == "default"
    config = AgentProfileConfig(
        id="agent",
        name="Agent",
        active_model=ModelSlotConfig(provider_id="p", model="default"),
        thinking_level="high",
    )
    snapshot = await apply_session_thinking(
        SimpleNamespace(
            workspace=SimpleNamespace(chat_manager=manager),
            session_id=request.session_id,
            request=request,
        ),
        config,
    )
    assert snapshot.active_model == expected
    assert snapshot.thinking_level == "low"
    assert config.active_model.model == "default"
    assert config.thinking_level == "high"


@pytest.mark.asyncio
async def test_session_isolation_reload_and_reset(tmp_path):
    path = tmp_path / f"chats.json"
    manager = ChatManager(repo=JsonChatRepository(path))
    first = await manager.create_chat(
        ChatSpec(
            session_id=f"one",
            user_id=f"u",
            channel=f"console",
        ),
    )
    second = await manager.create_chat(
        ChatSpec(
            session_id=f"two",
            user_id=f"u",
            channel=f"console",
        ),
    )
    preference = ThinkingPreference(level=f"budget", budget_tokens=2345)
    await asyncio.gather(
        manager.set_session_thinking(first.id, preference, f"p:m"),
        manager.set_session_project_dirs(
            first.id,
            [
                {f"path": str(tmp_path), f"label": f"Project"},
            ],
        ),
    )
    loaded = await manager.get_chat(first.id)
    assert session_preference(loaded.meta, f"p:m") == preference
    assert loaded.meta[f"runtime_context"][f"project_dirs"]
    manager = ChatManager(repo=JsonChatRepository(path))
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=ModelSlotConfig(provider_id=f"p", model=f"m"),
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(chat_manager=manager),
        session_id=f"one",
        request=SimpleNamespace(channel=f"console", user_id=f"u"),
    )
    snapshot = await apply_session_thinking(ctx, config)
    assert snapshot.thinking_budget == 2345
    assert config.thinking_level == f"inherit"
    ctx.session_id = f"two"
    assert await apply_session_thinking(ctx, config) is config
    assert session_preference((await manager.get_chat(second.id)).meta) is None
    await manager.set_session_thinking(first.id, ThinkingPreference(), f"p:m")
    loaded = await manager.get_chat(first.id)
    assert session_preference(loaded.meta, f"p:m") is None
    assert loaded.meta[f"runtime_context"][f"project_dirs"]


@pytest.mark.asyncio
async def test_inherit_uses_agent_preference():
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        thinking_level=f"high",
    )
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
        ) as factory,
    ):
        manager = factory.return_value
        manager.get_active_model.return_value = SimpleNamespace(
            provider_id=f"p",
            model=f"m",
        )
        manager.get_provider.return_value.thinking_control.return_value = (
            ThinkingControl(kind=f"effort", efforts=[f"low", f"high"])
        )
        view = await thinking_view(
            SimpleNamespace(agent_id=f"agent"),
            ThinkingPreference(),
        )
    assert view[f"effective"][f"level"] == f"high"
    assert view[f"source"] == f"agent"


@pytest.mark.asyncio
async def test_first_message_persists_thinking_without_project_dirs(tmp_path):
    manager = ChatManager(repo=JsonChatRepository(tmp_path / f"chats.json"))
    chat = await manager.create_chat(ChatSpec(session_id=f"new", user_id=f"u"))
    workspace = SimpleNamespace(chat_manager=manager)
    body = {
        f"meta": {
            f"request_context": {
                f"session_thinking": {f"level": f"high"},
            },
        },
    }
    with patch(
        f"qwenpaw.app.routers.console.thinking_view",
        return_value={f"reason": None, f"model_key": f"p:m"},
    ):
        updated = await _persist_pending_project_dirs(workspace, chat, body)
    assert session_preference(updated.meta, f"p:m").level == f"high"
    assert f"session_thinking" not in body[f"meta"][f"request_context"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [None, "agent", "global", "switched"])
async def test_console_decision_approval_requires_configured_model(
    scope,
):
    # A chat that a Codex Agent's user switched to QwenPaw is reviewed too.
    switched = scope == "switched"
    native = {"runtime_context": {"backend": "qwenpaw"}}
    meta = native if switched else {}
    chat = ChatSpec(session_id="s", user_id="u", channel="console", meta=meta)
    workspace = _workspace(agent_id="agent")
    body = {"meta": {"request_context": {"approval_level": "JEV"}}}
    slot = ModelSlotConfig(
        provider_id="aliyun-tokenplan",
        model="decision-model-preview",
    )
    config = AgentProfileConfig(
        id="agent",
        name="Agent",
        backend="codex" if switched else "qwenpaw",
        decision_model=slot if scope in ("agent", "switched") else None,
    )
    provider = AliyunTokenPlanProvider(
        id=slot.provider_id,
        name="Aliyun Token Plan",
        api_key="test-key",
        models=[
            ModelInfo(id=slot.model, name="Preview", model_type="decision"),
        ],
    )
    provider_manager = SimpleNamespace(
        get_active_model=lambda: None,
        get_provider=lambda _provider_id: provider,
        default_models={"decision": slot if scope == "global" else None},
    )
    configured = scope is not None
    with (
        patch(
            "qwenpaw.app.routers.console.load_agent_config",
            return_value=config,
        ),
        patch(
            "qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            "qwenpaw.services.session_thinking.ProviderManager.get_instance",
            return_value=provider_manager,
        ),
    ):
        view = await get_default_thinking(workspace=workspace)
        assert view["decision_model_configured"] is (
            configured and not switched
        )
        await _persist_pending_project_dirs(workspace, chat, body)
    assert body["meta"]["request_context"]["approval_level"] == (
        "JEV" if configured else "STRICT"
    )


def test_decision_model_configured_rejects_unsupported_provider():
    config = AgentProfileConfig(id="agent", name="Agent")
    provider = SimpleNamespace(
        decision_model_protocol=None,
        enabled=True,
        evaluate=lambda **_kwargs: None,
        validate_model_selection=lambda _model, _model_type: None,
    )
    manager = SimpleNamespace(
        default_models={
            "decision": ModelSlotConfig(
                provider_id="openai",
                model="decision-tagged-model",
            ),
        },
        get_provider=lambda _provider_id: provider,
    )
    with patch(
        "qwenpaw.services.session_thinking.ProviderManager.get_instance",
        return_value=manager,
    ):
        assert not decision_model_configured(config)


def test_decision_model_configured_requires_api_key_when_needed():
    config = AgentProfileConfig(id="agent", name="Agent")
    provider = SimpleNamespace(
        decision_model_protocol="systemone",
        enabled=True,
        require_api_key=True,
        api_key="",
        evaluate=lambda **_kwargs: None,
        validate_model_selection=lambda _model, _model_type: None,
    )
    manager = SimpleNamespace(
        default_models={
            "decision": ModelSlotConfig(
                provider_id="aliyun-tokenplan",
                model="decision-model-preview",
            ),
        },
        get_provider=lambda _provider_id: provider,
    )
    with patch(
        "qwenpaw.services.session_thinking.ProviderManager.get_instance",
        return_value=manager,
    ):
        assert not decision_model_configured(config)


@pytest.mark.asyncio
async def test_invalid_setting_is_not_persisted():
    manager = SimpleNamespace(
        set_session_thinking=AsyncMock(),
        get_chat=AsyncMock(return_value=SimpleNamespace(meta={})),
    )
    with patch(
        f"qwenpaw.app.chats.api.thinking_view",
        return_value={f"reason": f"cannot_disable"},
    ):
        with pytest.raises(HTTPException) as raised:
            await set_chat_thinking(
                f"id",
                ThinkingPreference(level=f"off"),
                manager,
                None,
            )
    assert raised.value.status_code == 422
    manager.set_session_thinking.assert_not_awaited()


@pytest.mark.asyncio
async def test_model_preferences_restore_independently(tmp_path):
    manager = ChatManager(repo=JsonChatRepository(tmp_path / f"chats.json"))
    chat = await manager.create_chat(
        ChatSpec(session_id=f"one", user_id=f"u", channel=f"console"),
    )
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=ModelSlotConfig(provider_id=f"p", model=f"default"),
    )
    workspace = SimpleNamespace(chat_manager=manager, agent_id=f"agent")
    ctx = SimpleNamespace(
        workspace=workspace,
        session_id=f"one",
        request=SimpleNamespace(channel=f"console", user_id=f"u"),
    )
    await manager.set_session_thinking(
        chat.id,
        ThinkingPreference(level=f"high"),
        f"p:a",
    )
    await manager.set_session_thinking(
        chat.id,
        ThinkingPreference(level=f"low"),
        f"p:b",
    )
    for model, level in [(f"a", f"high"), (f"b", f"low"), (f"a", f"high")]:
        await manager.set_session_model(
            chat.id,
            {f"provider_id": f"p", f"model": model},
        )
        snapshot = await apply_session_thinking(ctx, config)
        assert snapshot.active_model.model == model
        assert snapshot.thinking_level == level
        assert config.active_model.model == f"default"
        assert config.thinking_level == f"inherit"
    await manager.set_session_thinking(
        chat.id,
        ThinkingPreference(),
        f"p:a",
    )
    loaded = await manager.get_chat(chat.id)
    assert session_preference(loaded.meta, f"p:a") is None
    assert session_preference(loaded.meta, f"p:b").level == f"low"


@pytest.mark.asyncio
@pytest.mark.parametrize("meta", [{}, {"started_by_agent": True}])
async def test_first_message_persists_model_before_thinking(tmp_path, meta):
    manager = ChatManager(repo=JsonChatRepository(tmp_path / f"chats.json"))
    chat = await manager.create_chat(
        ChatSpec(session_id=f"new", user_id=f"u", meta=dict(meta)),
    )
    selected = {f"provider_id": f"p", f"model": f"b"}
    body = {
        f"meta": {
            f"request_context": {
                f"session_model": selected,
                f"session_thinking": {f"level": f"low"},
            },
        },
    }
    with patch(
        f"qwenpaw.app.routers.console.thinking_view",
        return_value={f"model": f"b", f"model_key": f"p:b", f"reason": None},
    ) as view:
        updated = await _persist_pending_project_dirs(
            SimpleNamespace(chat_manager=manager),
            chat,
            body,
        )
    assert updated.meta[f"runtime_context"][f"model"] == selected
    assert session_preference(updated.meta, f"p:b").level == f"low"
    assert view.call_args.args[2].model == f"b"
    assert body[f"meta"][f"request_context"] == {}
    # Only a chat that a user opened has them checked as built-in settings.
    drafts = [call.kwargs["native_draft"] for call in view.call_args_list]
    assert drafts == [not meta, not meta]


@pytest.mark.asyncio
@pytest.mark.parametrize("unusable", ["model", "thinking"])
# The lookup finds it unusable, or the lookup itself fails.
@pytest.mark.parametrize("error", [HTTPException, ProviderError])
@pytest.mark.parametrize(
    "meta, refused",
    [
        ({"runtime_context": {"backend": "codex"}}, False),
        # Back on the built-in agent, and a chat that no user opened.
        ({"runtime_context": {"backend": "qwenpaw"}}, True),
        ({"started_by_agent": True}, True),
    ],
)
async def test_unusable_built_in_settings_do_not_block_a_harness_chat(
    tmp_path,
    unusable,
    error,
    meta,
    refused,
):
    """A chat that starts on a Harness keeps them only for its return."""
    manager = ChatManager(repo=JsonChatRepository(tmp_path / "chats.json"))
    chat = await manager.create_chat(
        ChatSpec(session_id="new", user_id="u", meta=dict(meta)),
    )
    workspace = _workspace(
        chat_manager=manager,
        config=SimpleNamespace(backend="codex"),
    )
    context = {"session_thinking": {"level": "off"}}
    view = {"model": "m", "model_key": "p:m", "reason": "cannot_disable"}
    if unusable == "model":
        # Its provider is gone. The preference that came with it would be
        # valid for the model the chat falls back to.
        context["session_model"] = {"provider_id": "gone", "model": "m"}
        view = {"model": None, "model_key": "p:other", "reason": None}
    body = {"meta": {"request_context": context}}
    lookup = {"return_value": view}
    if error is ProviderError:
        lookup = {"side_effect": ProviderError(message="unavailable")}
    with patch("qwenpaw.app.routers.console.thinking_view", **lookup):
        if refused:
            with pytest.raises(error) as failure:
                await _persist_pending_project_dirs(workspace, chat, body)
            if error is HTTPException:
                assert failure.value.status_code == 422
        else:
            await _persist_pending_project_dirs(workspace, chat, body)
            assert context == {}
    assert (await manager.get_chat(chat.id)).meta == meta


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_backend", ["qwenpaw", "codex"])
async def test_session_routes_use_selected_model_constraints(
    tmp_path,
    agent_backend,
):
    manager = ChatManager(repo=JsonChatRepository(tmp_path / f"chats.json"))
    chat = await manager.create_chat(
        ChatSpec(
            session_id=f"one",
            user_id=f"u",
            meta={"draft": "keep", "runtime_context": {"backend": "qwenpaw"}},
        ),
    )
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        backend=agent_backend,
        thinking_level=f"high",
        active_model=ModelSlotConfig(provider_id=f"p", model=f"a"),
    )
    workspace = _workspace(chat_manager=manager, agent_id=f"agent")
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
        ) as factory,
    ):
        provider = factory.return_value.get_provider.return_value
        provider.thinking_control.return_value = ThinkingControl(
            kind=f"effort",
            efforts=[f"low", f"high"],
        )
        provider.get_context_size.side_effect = lambda model: (
            32000 if model == f"a" else 128000
        )
        if agent_backend == "codex":
            default = await get_default_thinking(workspace=workspace)
            assert default["model"] is None
            preview = await get_default_thinking(
                workspace=workspace,
                harness="qwenpaw",
            )
            assert preview["model"] == "a"
        view = await set_chat_model(
            chat.id,
            ModelSlotConfig(provider_id=f"p", model=f"b"),
            manager,
            workspace,
        )
        assert view[f"model"] == f"b"
        assert view[f"effective_max_input_length"] == 128000
        assert view[f"source"] == f"model"
        await set_chat_thinking(
            chat.id,
            ThinkingPreference(level=f"low"),
            manager,
            workspace,
            model_key=f"p:b",
        )
        view = await get_chat_thinking(chat.id, manager, workspace)
        assert view[f"value"][f"level"] == f"low"
        await set_chat_model(
            chat.id,
            ModelSlotConfig(provider_id=f"p", model=f"a"),
            manager,
            workspace,
        )
        with pytest.raises(HTTPException) as raised:
            await set_chat_thinking(
                chat.id,
                ThinkingPreference(level=f"low"),
                manager,
                workspace,
                model_key=f"p:b",
            )
        assert raised.value.status_code == 409
        view = await get_chat_thinking(chat.id, manager, workspace)
        assert view[f"source"] == f"agent"
        assert view[f"effective"][f"level"] == f"high"
        assert config.active_model.model == f"a"
        await set_chat_thinking(
            chat.id,
            ThinkingPreference(level=f"low"),
            manager,
            workspace,
            model_key=f"p:a",
        )
        view = await set_chat_model(chat.id, None, manager, workspace)
        assert view[f"model_source"] == f"agent"
        assert view[f"model"] == f"a"
        assert view[f"value"][f"level"] == f"inherit"
        assert view[f"effective"][f"level"] == f"high"
        persisted = await manager.get_chat(chat.id)
        assert f"thinking" not in persisted.meta[f"runtime_context"]
        assert persisted.meta[f"draft"] == f"keep"
        assert config.thinking_level == f"high"


@pytest.mark.asyncio
async def test_hub_view_separates_display_name_from_routing_id(monkeypatch):
    model_id = f"ddfc504d910c40d5afb25250933df0000"
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"test-token")
    catalog = {
        f"default_model_id": model_id,
        f"models": [
            {
                f"id": model_id,
                f"name": f"Organization Qwen",
                f"supports_image": False,
                f"supports_agent_thinking": False,
                f"input_token_limit": 32000,
                f"output_token_limit": None,
            },
        ],
    }
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=ModelSlotConfig(
            provider_id=f"hub-managed",
            model=model_id,
        ),
    )
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.providers.hub_managed.directory",
            return_value=catalog,
        ),
    ):
        view = await thinking_view(SimpleNamespace(agent_id=f"agent"))
    assert view[f"model_name"] == f"Organization Qwen"
    assert view[f"model"] == model_id
    assert view[f"model_key"] == f"hub-managed:{model_id}"


@pytest.mark.asyncio
async def test_hub_personal_session_selection_and_reasoning(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"test-token")
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=ModelSlotConfig(provider_id=f"hub-managed", model=f"org"),
    )
    manager = ChatManager(repo=JsonChatRepository(tmp_path / f"chats.json"))
    chat = await manager.create_chat(
        ChatSpec(session_id=f"personal", user_id=f"u", channel=f"console"),
    )
    workspace = _workspace(agent_id=f"agent", chat_manager=manager)
    selected = ModelSlotConfig(provider_id=f"kilo", model=f"qwen")
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
        ) as factory,
        patch(f"qwenpaw.services.session_thinking.managed_slot") as hub,
    ):
        factory.return_value.default_models = {"decision": None}
        provider = factory.return_value.get_provider.return_value
        provider.get_model_info.return_value = SimpleNamespace(name=f"Qwen")
        provider.thinking_control.return_value = ThinkingControl()
        provider.get_context_size.return_value = 128000
        view = await set_chat_model(chat.id, selected, manager, workspace)
        assert view[f"provider_id"] == f"kilo"
        assert view[f"model_name"] == f"Qwen"
        assert view[f"effective_max_input_length"] == 128000
        reread = await get_chat_thinking(chat.id, manager, workspace)
        assert reread[f"model"] == f"qwen"
        ctx = SimpleNamespace(
            workspace=workspace,
            session_id=f"personal",
            request=SimpleNamespace(channel=f"console", user_id=f"u"),
        )
        snapshot = await apply_session_thinking(ctx, config)
        assert snapshot.active_model == selected
        hub.assert_not_called()
        factory.return_value.get_provider.assert_called_with(f"kilo")
        hub.return_value = (config.active_model, {f"models": []})
        with patch(
            f"qwenpaw.services.session_thinking.managed_provider",
            return_value=provider,
        ):
            org = await set_chat_model(
                chat.id,
                config.active_model,
                manager,
                workspace,
            )
            assert org[f"provider_id"] == f"hub-managed"
            assert org[f"model"] == f"org"
        calls = hub.call_count
        personal = await set_chat_model(chat.id, selected, manager, workspace)
        assert personal[f"provider_id"] == f"kilo"
        assert hub.call_count == calls


@pytest.mark.asyncio
async def test_invalid_personal_selection_is_not_persisted(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
    config = AgentProfileConfig(id=f"agent", name=f"Agent")
    manager = ChatManager(repo=JsonChatRepository(tmp_path / f"chats.json"))
    chat = await manager.create_chat(ChatSpec(session_id=f"s", user_id=f"u"))
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
        ) as factory,
        patch(f"qwenpaw.services.session_thinking.managed_slot") as hub,
    ):
        provider = factory.return_value.get_provider.return_value
        provider.get_model_info.return_value = None
        with pytest.raises(HTTPException) as failure:
            await set_chat_model(
                chat.id,
                ModelSlotConfig(provider_id=f"kilo", model=f"missing"),
                manager,
                _workspace(agent_id=f"agent"),
            )
        assert failure.value.status_code == 422
        hub.assert_not_called()
        assert not (await manager.get_chat(chat.id)).meta.get(
            f"runtime_context",
        )


@pytest.mark.asyncio
async def test_thinking_view_falls_back_when_agent_provider_disabled(
    monkeypatch,
):
    """Disabled agent run-config provider falls back to global default."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=ModelSlotConfig(
            provider_id=f"disabled-p",
            model=f"old-model",
        ),
    )
    global_slot = ModelSlotConfig(
        provider_id=f"global-p",
        model=f"global-model",
    )
    disabled_provider = SimpleNamespace(enabled=False)
    global_provider = OpenAIProvider(
        id=f"global-p",
        name=f"Global Provider",
        enabled=True,
        models=[
            ModelInfo(
                id=f"global-model",
                name=f"Global Model",
                max_input_length=65536,
                max_input_length_configured=True,
            ),
        ],
    )
    providers = {
        f"disabled-p": disabled_provider,
        f"global-p": global_provider,
    }
    manager_stub = SimpleNamespace(
        active_model=global_slot,
        get_provider=providers.get,
        get_active_model=lambda: global_slot,
        default_models={f"chat": global_slot, f"decision": None},
    )
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
            return_value=manager_stub,
        ),
    ):
        view = await thinking_view(SimpleNamespace(agent_id=f"agent"))

    assert view[f"provider_id"] == f"global-p"
    assert view[f"model"] == f"global-model"
    assert view[f"model_name"] == f"Global Model"
    assert view[f"model_source"] == f"global"
    assert view[f"effective_max_input_length"] == 65536


@pytest.mark.asyncio
async def test_thinking_view_does_not_fallback_for_explicit_disabled_override(
    monkeypatch,
):
    """Explicit session model overrides to disabled providers stay empty."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    config = AgentProfileConfig(id=f"agent", name=f"Agent")
    global_slot = ModelSlotConfig(
        provider_id=f"global-p",
        model=f"global-model",
    )
    providers = {
        f"disabled-p": SimpleNamespace(enabled=False),
        f"global-p": SimpleNamespace(
            enabled=True,
            get_model_info=lambda _m: SimpleNamespace(
                name=f"Global Model",
                model_type=f"chat",
                thinking_budget=None,
            ),
            thinking_control=lambda _m: ThinkingControl(),
            get_context_size=lambda _m: 65536,
        ),
    }
    manager_stub = SimpleNamespace(
        active_model=global_slot,
        get_provider=providers.get,
        get_active_model=lambda: global_slot,
        default_models={f"chat": global_slot, f"decision": None},
    )
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
            return_value=manager_stub,
        ),
    ):
        view = await thinking_view(
            SimpleNamespace(agent_id=f"agent"),
            model_override=ModelSlotConfig(
                provider_id=f"disabled-p",
                model=f"old-model",
            ),
        )

    assert view[f"provider_id"] is None
    assert view[f"model"] is None


@pytest.mark.asyncio
async def test_thinking_view_returns_empty_when_no_enabled_global_fallback(
    monkeypatch,
):
    """Without an enabled global default, disabled agent slot returns empty."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=ModelSlotConfig(
            provider_id=f"disabled-p",
            model=f"old-model",
        ),
    )
    manager_stub = SimpleNamespace(
        get_provider=lambda _pid: SimpleNamespace(enabled=False),
        get_active_model=lambda: None,
        default_models={f"chat": None, f"decision": None},
    )
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
            return_value=manager_stub,
        ),
    ):
        view = await thinking_view(SimpleNamespace(agent_id=f"agent"))

    assert view[f"provider_id"] is None
    assert view[f"model"] is None


@pytest.mark.asyncio
async def test_thinking_view_falls_back_to_hub_managed_single_fetch(
    monkeypatch,
):
    """Disabled personal slot falls back to hub-managed in a single fetch."""
    model_id = f"org-model-1"
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"test-token")
    catalog = {
        f"default_model_id": model_id,
        f"models": [
            {
                f"id": model_id,
                f"name": f"Organization Qwen",
                f"supports_image": False,
                f"supports_agent_thinking": False,
                f"input_token_limit": 32000,
                f"output_token_limit": None,
            },
        ],
    }
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=ModelSlotConfig(
            provider_id=f"disabled-p",
            model=f"old-model",
        ),
    )
    hub_slot = ModelSlotConfig(provider_id=f"hub-managed", model=model_id)
    manager_stub = SimpleNamespace(
        active_model=hub_slot,
        get_provider=lambda _pid: SimpleNamespace(enabled=False),
        get_active_model=lambda: pytest.fail(f"should read active_model"),
        default_models={f"chat": hub_slot, f"decision": None},
    )
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
            return_value=manager_stub,
        ),
        patch(
            f"qwenpaw.providers.hub_managed.directory",
            return_value=catalog,
        ) as directory_mock,
    ):
        view = await thinking_view(SimpleNamespace(agent_id=f"agent"))

    assert view[f"provider_id"] == f"hub-managed"
    assert view[f"model"] == model_id
    assert view[f"model_name"] == f"Organization Qwen"
    assert view[f"model_source"] == f"global"
    directory_mock.assert_called_once()


@pytest.mark.asyncio
async def test_apply_chat_model_settings_uses_fallback_key_for_disabled_agent(
    monkeypatch,
):
    """Session thinking lookup uses the fallback key when agent slot is off."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=ModelSlotConfig(
            provider_id=f"disabled-p",
            model=f"old-model",
        ),
    )
    global_slot = ModelSlotConfig(
        provider_id=f"global-p",
        model=f"global-model",
    )
    providers = {
        f"disabled-p": SimpleNamespace(enabled=False),
        f"global-p": SimpleNamespace(enabled=True),
    }
    manager_stub = SimpleNamespace(
        get_provider=providers.get,
        get_active_model=lambda: global_slot,
    )
    meta = {
        f"runtime_context": {
            f"thinking": {
                f"global-p:global-model": {
                    f"level": f"high",
                    f"budget_tokens": None,
                },
            },
        },
    }
    with patch(
        f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
        return_value=manager_stub,
    ):
        resolved = await apply_chat_model_settings(config, meta)

    assert resolved.thinking_level == f"high"


@pytest.mark.asyncio
async def test_set_chat_model_propagates_hub_directory_timeout(
    tmp_path,
    monkeypatch,
):
    """Hub catalog timeouts must propagate instead of becoming 422."""
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
    config = AgentProfileConfig(id=f"agent", name=f"Agent")
    manager = ChatManager(repo=JsonChatRepository(tmp_path / f"chats.json"))
    chat = await manager.create_chat(ChatSpec(session_id=f"s", user_id=f"u"))
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.providers.hub_managed.directory",
            side_effect=ProviderError(
                message=(
                    f"Organization model directory unavailable; contact admin"
                ),
            ),
        ),
    ):
        with pytest.raises(
            ProviderError,
            match=f"Organization model directory unavailable",
        ):
            await set_chat_model(
                chat.id,
                ModelSlotConfig(provider_id=f"hub-managed", model=f"org"),
                manager,
                _workspace(agent_id=f"agent"),
            )


@pytest.mark.asyncio
async def test_set_chat_model_returns_422_for_removed_hub_model(
    tmp_path,
    monkeypatch,
):
    """A Hub model missing from a healthy catalog still returns 422."""
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
    config = AgentProfileConfig(id=f"agent", name=f"Agent")
    manager = ChatManager(repo=JsonChatRepository(tmp_path / f"chats.json"))
    chat = await manager.create_chat(ChatSpec(session_id=f"s", user_id=f"u"))
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.providers.hub_managed.directory",
            return_value={f"models": []},
        ),
    ):
        with pytest.raises(HTTPException) as failure:
            await set_chat_model(
                chat.id,
                ModelSlotConfig(provider_id=f"hub-managed", model=f"removed"),
                manager,
                _workspace(agent_id=f"agent"),
            )
    assert failure.value.status_code == 422
    assert not (await manager.get_chat(chat.id)).meta.get(f"runtime_context")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"scenario", f"expected_model", f"expected_reason"),
    [
        (
            f"disabled",
            f"baidu:deepseek",
            f"Provider 'baidu' is disabled",
        ),
        (
            f"missing_provider",
            f"missing:m1",
            f"Provider 'missing' not found",
        ),
        (
            f"missing_model",
            f"openai:removed",
            f"Model 'removed' is no longer available",
        ),
        (
            f"decision_model",
            f"openai:decider",
            f"Model 'decider' is not a chat model",
        ),
    ],
)
async def test_thinking_view_reports_unavailable_session_override(
    monkeypatch,
    scenario,
    expected_model,
    expected_reason,
):
    """Stale session overrides report unavailable metadata for Console UI."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    config = AgentProfileConfig(id=f"agent", name=f"Agent")
    providers = {
        f"baidu": OpenAIProvider(
            id=f"baidu",
            name=f"Baidu",
            enabled=False,
            api_key=f"sk-test",
            models=[ModelInfo(id=f"deepseek", name=f"DeepSeek")],
        ),
        f"openai": OpenAIProvider(
            id=f"openai",
            name=f"OpenAI",
            enabled=True,
            api_key=f"sk-test",
            models=[
                ModelInfo(
                    id=f"decider",
                    name=f"Decider",
                    model_type=f"decision",
                ),
            ],
        ),
    }
    manager_stub = SimpleNamespace(
        active_model=None,
        get_provider=providers.get,
        get_active_model=lambda: None,
        default_models={f"chat": None, f"decision": None},
    )
    provider_id, model_id = expected_model.split(f":", 1)
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
            return_value=manager_stub,
        ),
    ):
        view = await thinking_view(
            SimpleNamespace(agent_id=f"agent"),
            model_override=ModelSlotConfig(
                provider_id=provider_id,
                model=model_id,
            ),
        )
    assert view[f"provider_id"] is None
    assert view[f"model"] is None
    assert view[f"model_source"] == f"session"
    assert view[f"unavailable_model"] == expected_model
    assert view[f"unavailable_reason"] == expected_reason


@pytest.mark.asyncio
async def test_thinking_view_hides_hub_routing_id_when_session_model_gone(
    monkeypatch,
):
    """Unavailable Hub session models report reason without routing UUID."""
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
    monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
    config = AgentProfileConfig(id=f"agent", name=f"Agent")
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.providers.hub_managed.directory",
            return_value={f"models": []},
        ),
    ):
        view = await thinking_view(
            SimpleNamespace(agent_id=f"agent"),
            model_override=ModelSlotConfig(
                provider_id=f"hub-managed",
                model=f"ddfc504d910c40d5afb25250933df0000",
            ),
        )
    assert view[f"provider_id"] is None
    assert view[f"model"] is None
    assert view[f"model_source"] == f"session"
    assert view[f"unavailable_model"] is None
    assert view[f"unavailable_reason"] == (
        f"Organization model is no longer available"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"model_kwargs", f"provider_api_key", f"expected_substr"),
    [
        (
            {
                f"availability_status": f"permission_denied",
                f"availability_message": f"No permission",
            },
            f"sk-test",
            f"No permission",
        ),
        (
            {
                f"availability_status": f"model_not_found",
                f"availability_message": f"Unknown model",
            },
            f"sk-test",
            f"Unknown model",
        ),
        (
            {
                f"availability_status": f"incompatible_api",
                f"availability_message": f"Wrong API",
            },
            f"sk-test",
            f"Wrong API",
        ),
        (
            {f"remote_missing": True},
            f"sk-test",
            f"cannot be used",
        ),
        (
            {f"requires_paid_confirmation": True},
            f"sk-test",
            f"cannot be used",
        ),
        (
            {},
            f"",
            f"cannot be used",
        ),
    ],
)
async def test_thinking_view_validates_session_override_availability(
    monkeypatch,
    model_kwargs,
    provider_api_key,
    expected_substr,
):
    """Session overrides match runtime availability validation in Console."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    config = AgentProfileConfig(id=f"agent", name=f"Agent")
    provider = OpenAIProvider(
        id=f"openai",
        name=f"OpenAI",
        enabled=True,
        api_key=provider_api_key,
        models=[
            ModelInfo(
                id=f"m1",
                name=f"Model 1",
                **model_kwargs,
            ),
        ],
    )
    manager_stub = SimpleNamespace(
        active_model=None,
        get_provider=lambda pid: provider if pid == f"openai" else None,
        get_active_model=lambda: None,
        default_models={f"chat": None, f"decision": None},
    )
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
            return_value=manager_stub,
        ),
    ):
        view = await thinking_view(
            SimpleNamespace(agent_id=f"agent"),
            model_override=ModelSlotConfig(
                provider_id=f"openai",
                model=f"m1",
            ),
        )
    assert view[f"provider_id"] is None
    assert view[f"model"] is None
    assert view[f"model_source"] == f"session"
    assert view[f"unavailable_model"] == f"openai:m1"
    assert expected_substr in (view[f"unavailable_reason"] or f"")


@pytest.mark.asyncio
async def test_thinking_view_keeps_default_model_behavior_without_override(
    monkeypatch,
):
    """Default agent/global views stay unchanged when no override is set."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    slot = ModelSlotConfig(provider_id=f"openai", model=f"m1")
    config = AgentProfileConfig(
        id=f"agent",
        name=f"Agent",
        active_model=slot,
    )
    provider = OpenAIProvider(
        id=f"openai",
        name=f"OpenAI",
        enabled=True,
        api_key=f"sk-test",
        models=[
            ModelInfo(
                id=f"m1",
                name=f"Model 1",
                availability_status=f"permission_denied",
                remote_missing=True,
            ),
        ],
    )
    manager_stub = SimpleNamespace(
        active_model=None,
        get_provider=lambda pid: provider if pid == f"openai" else None,
        get_active_model=lambda: None,
        default_models={f"chat": None, f"decision": None},
    )
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
            return_value=manager_stub,
        ),
    ):
        view = await thinking_view(SimpleNamespace(agent_id=f"agent"))
    assert view[f"provider_id"] == f"openai"
    assert view[f"model"] == f"m1"
    assert view[f"model_source"] == f"agent"
    assert view[f"unavailable_model"] is None
    assert view[f"unavailable_reason"] is None


@pytest.mark.asyncio
async def test_set_chat_model_rejects_unavailable_session_override(
    tmp_path,
    monkeypatch,
):
    """PUT /chats/{id}/model rejects permission_denied and remote_missing."""
    monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
    config = AgentProfileConfig(id=f"agent", name=f"Agent")
    manager = ChatManager(repo=JsonChatRepository(tmp_path / f"chats.json"))
    chat = await manager.create_chat(ChatSpec(session_id=f"s", user_id=f"u"))
    provider = OpenAIProvider(
        id=f"openai",
        name=f"OpenAI",
        enabled=True,
        api_key=f"sk-test",
        models=[
            ModelInfo(
                id=f"denied",
                name=f"Denied",
                availability_status=f"permission_denied",
            ),
            ModelInfo(
                id=f"missing-remote",
                name=f"Missing Remote",
                remote_missing=True,
            ),
        ],
    )
    manager_stub = SimpleNamespace(
        active_model=None,
        get_provider=lambda pid: provider if pid == f"openai" else None,
        get_active_model=lambda: None,
        default_models={f"chat": None, f"decision": None},
    )
    with (
        patch(
            f"qwenpaw.services.session_thinking.load_agent_config",
            return_value=config,
        ),
        patch(
            f"qwenpaw.services.session_thinking.ProviderManager.get_instance",
            return_value=manager_stub,
        ),
    ):
        for model_id in (f"denied", f"missing-remote"):
            with pytest.raises(HTTPException) as failure:
                await set_chat_model(
                    chat.id,
                    ModelSlotConfig(provider_id=f"openai", model=model_id),
                    manager,
                    _workspace(agent_id=f"agent"),
                )
            assert failure.value.status_code == 422
    assert not (await manager.get_chat(chat.id)).meta.get(f"runtime_context")
