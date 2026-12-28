# -*- coding: utf-8 -*-
"""Tests for the /model control command handler.

Covers handle() dispatch routing, the format-validation guards of
_switch_model and _show_model_info, _show_current_model (agent-specific
vs global fallback vs none), _list_models configured-provider
filtering, and _reset_model, with ProviderManager patched.
"""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig
from qwenpaw.exceptions import ProviderError
from qwenpaw.providers.openai_provider import OpenAIProvider
from qwenpaw.providers.provider import ModelInfo, ProviderInfo
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.providers.thinking import ThinkingPreference
from qwenpaw.runtime.commands.control.base import ControlContext
from qwenpaw.runtime.commands.control.model_handler import ModelCommandHandler
from qwenpaw.services.session_thinking import apply_session_thinking


def _context(active_model=None, raw_args=""):
    config = SimpleNamespace(active_model=active_model, id="default")
    workspace = SimpleNamespace(config=config, agent_id="default")
    return ControlContext(
        workspace=workspace,
        payload={},
        channel=None,
        session_id="console:user1",
        user_id="user1",
        agent_id="default",
        args={"_raw_args": raw_args},
    )


@pytest.fixture
def handler():
    return ModelCommandHandler()


# ---------------------------------------------------------------------------
# handle() dispatch
# ---------------------------------------------------------------------------


class TestHandleDispatch:
    async def test_empty_args_shows_current_model(self, handler):
        async def fake_show(context):
            return "CURRENT"

        with patch.object(handler, "_show_current_model", fake_show):
            result = await handler.handle(_context(raw_args=""))
        assert result == "CURRENT"

    async def test_help_flags(self, handler):
        for flag in ("-h", "--help", "help", "HELP"):
            result = await handler.handle(_context(raw_args=flag))
            assert "Model Management Commands" in result

    async def test_list_dispatches(self, handler):
        async def fake_list(context):
            return "LISTED"

        with patch.object(handler, "_list_models", fake_list):
            result = await handler.handle(_context(raw_args="list"))
        assert result == "LISTED"

    async def test_reset_dispatches(self, handler):
        async def fake_reset(context):
            return "RESET"

        with patch.object(handler, "_reset_model", fake_reset):
            result = await handler.handle(_context(raw_args="reset"))
        assert result == "RESET"

    async def test_info_without_spec_shows_usage(self, handler):
        result = await handler.handle(_context(raw_args="info"))
        assert "Missing Model Specification" in result

    async def test_info_with_spec_dispatches(self, handler):
        async def fake_info(context, spec):
            return f"INFO:{spec}"

        with patch.object(handler, "_show_model_info", fake_info):
            result = await handler.handle(_context(raw_args="info openai:gpt"))
        assert result == "INFO:openai:gpt"

    async def test_other_args_treated_as_switch(self, handler):
        async def fake_switch(context, spec):
            return f"SWITCH:{spec}"

        with patch.object(handler, "_switch_model", fake_switch):
            result = await handler.handle(_context(raw_args="openai:gpt-4o"))
        assert result == "SWITCH:openai:gpt-4o"


# ---------------------------------------------------------------------------
# _switch_model format guards
# ---------------------------------------------------------------------------


class TestSwitchModelFormat:
    async def test_no_colon_rejected(self, handler):
        result = await handler._switch_model(_context(), "openai-gpt")
        assert "Invalid Format" in result
        assert "`/model <provider>:<model>`" in result

    async def test_empty_provider_rejected(self, handler):
        result = await handler._switch_model(_context(), ":gpt-4o")
        assert "Provider and model cannot be empty" in result

    async def test_empty_model_rejected(self, handler):
        result = await handler._switch_model(_context(), "openai:")
        assert "Provider and model cannot be empty" in result

    async def test_whitespace_parts_rejected(self, handler):
        result = await handler._switch_model(_context(), "   :   ")
        assert "Provider and model cannot be empty" in result

    async def test_invalid_model_reports_error(self, handler):
        async def fake_validate(provider_id, model_id):
            return False, "Model not found"

        with patch.object(handler, "_validate_model", fake_validate):
            result = await handler._switch_model(_context(), "openai:ghost")
        assert "Switch Failed" in result
        assert "Model not found" in result


# ---------------------------------------------------------------------------
# _show_model_info guards
# ---------------------------------------------------------------------------


class TestShowModelInfo:
    async def test_no_colon_rejected(self, handler):
        result = await handler._show_model_info(_context(), "badformat")
        assert "Invalid Format" in result

    async def test_unknown_provider_reports(self, handler):
        manager = SimpleNamespace(get_provider=lambda pid: None)
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._show_model_info(_context(), "ghost:model")
        assert "Provider Not Found" in result


# ---------------------------------------------------------------------------
# _show_current_model
# ---------------------------------------------------------------------------


class TestShowCurrentModel:
    async def test_agent_specific_model(self, handler):
        model = SimpleNamespace(provider_id="openai", model="gpt-4o")
        result = await handler._show_current_model(
            _context(active_model=model),
        )
        assert "Current Model" in result
        assert "agent-specific" in result
        assert "openai" in result
        assert "gpt-4o" in result

    async def test_falls_back_to_global(self, handler):
        manager = SimpleNamespace(
            get_active_model=lambda: SimpleNamespace(
                provider_id="anthropic",
                model="claude",
            ),
        )
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._show_current_model(
                _context(active_model=None),
            )
        assert "global default" in result
        assert "anthropic" in result

    async def test_no_model_configured(self, handler):
        manager = SimpleNamespace(get_active_model=lambda: None)
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._show_current_model(
                _context(active_model=None),
            )
        assert "No Active Model" in result

    async def test_agent_model_without_provider_falls_back(self, handler):
        manager = SimpleNamespace(get_active_model=lambda: None)
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._show_current_model(
                _context(
                    active_model=SimpleNamespace(provider_id="", model=""),
                ),
            )
        assert "No Active Model" in result

    async def test_disabled_agent_model_shows_global_default_fallback(
        self,
        handler,
        monkeypatch,
    ):
        monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
        providers = {
            f"disabled": SimpleNamespace(enabled=False),
            f"personal": SimpleNamespace(enabled=True),
        }
        global_slot = SimpleNamespace(
            provider_id=f"personal",
            model=f"global",
        )
        manager = SimpleNamespace(
            get_provider=providers.get,
            get_active_model=lambda: global_slot,
        )
        with patch(
            f"qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._show_current_model(
                _context(
                    active_model=SimpleNamespace(
                        provider_id=f"disabled",
                        model=f"old",
                    ),
                ),
            )
        assert f"global default" in result
        assert f"`personal`" in result
        assert f"`global` ✓" in result
        assert f"disabled" not in result

    async def test_disabled_agent_model_without_usable_default_shows_none(
        self,
        handler,
        monkeypatch,
    ):
        monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
        manager = SimpleNamespace(
            get_provider=lambda _pid: SimpleNamespace(enabled=False),
            get_active_model=lambda: None,
        )
        with patch(
            f"qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._show_current_model(
                _context(
                    active_model=SimpleNamespace(
                        provider_id=f"disabled",
                        model=f"old",
                    ),
                ),
            )
        assert f"No Active Model" in result

    async def test_request_override_on_disabled_provider_is_preserved(
        self,
        handler,
        monkeypatch,
    ):
        monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
        ctx = _context(
            active_model=SimpleNamespace(
                provider_id=f"personal",
                model=f"global",
            ),
        )
        ctx.payload = {f"model_slot_override": f"disabled:explicit"}
        result = await handler._show_current_model(ctx)
        assert f"request override" in result
        assert f"`disabled`" in result
        assert f"`explicit` ✓" in result

    @pytest.mark.parametrize(
        f"agent_model",
        [
            None,
            SimpleNamespace(provider_id=f"disabled", model=f"old"),
        ],
    )
    async def test_removed_hub_global_default_shows_no_active_model(
        self,
        handler,
        monkeypatch,
        agent_model,
    ):
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
        hub_slot = SimpleNamespace(
            provider_id=f"hub-managed",
            model=f"removed",
        )
        manager = SimpleNamespace(
            active_model=hub_slot,
            get_provider=lambda _pid: SimpleNamespace(enabled=False),
            get_active_model=lambda: pytest.fail(f"should read active_model"),
        )
        with (
            patch(
                f"qwenpaw.providers.provider_manager.ProviderManager.get_instance",
                return_value=manager,
            ),
            patch(
                f"qwenpaw.providers.hub_managed.directory",
                return_value={f"models": []},
            ) as directory_mock,
        ):
            result = await handler._show_current_model(
                _context(active_model=agent_model),
            )
        assert f"No Active Model" in result
        assert f"removed" not in result
        directory_mock.assert_called_once()

    async def test_hub_directory_failure_propagates_in_show_current_model(
        self,
        handler,
        monkeypatch,
    ):
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
        hub_slot = SimpleNamespace(
            provider_id=f"hub-managed",
            model=f"org-model",
        )
        manager = SimpleNamespace(
            active_model=hub_slot,
            get_provider=lambda _pid: SimpleNamespace(enabled=False),
        )
        with (
            patch(
                f"qwenpaw.providers.provider_manager.ProviderManager.get_instance",
                return_value=manager,
            ),
            patch(
                f"qwenpaw.providers.hub_managed.directory",
                side_effect=ProviderError(
                    message=(
                        f"Organization model directory unavailable; "
                        f"contact admin"
                    ),
                ),
            ) as directory_mock,
        ):
            with pytest.raises(
                ProviderError,
                match=f"Organization model directory unavailable",
            ):
                await handler._show_current_model(
                    _context(
                        active_model=SimpleNamespace(
                            provider_id=f"disabled",
                            model=f"old",
                        ),
                    ),
                )
        directory_mock.assert_called_once()

    async def test_available_hub_global_default_shows_current_model_once(
        self,
        handler,
        monkeypatch,
    ):
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
        hub_slot = SimpleNamespace(
            provider_id=f"hub-managed",
            model=f"org-model",
        )
        manager = SimpleNamespace(
            active_model=hub_slot,
            get_provider=lambda _pid: SimpleNamespace(enabled=False),
        )
        with (
            patch(
                f"qwenpaw.providers.provider_manager.ProviderManager.get_instance",
                return_value=manager,
            ),
            patch(
                f"qwenpaw.providers.hub_managed.directory",
                return_value={f"models": [{f"id": f"org-model"}]},
            ) as directory_mock,
        ):
            result = await handler._show_current_model(
                _context(
                    active_model=SimpleNamespace(
                        provider_id=f"disabled",
                        model=f"old",
                    ),
                ),
            )
        assert f"global default" in result
        assert f"`hub-managed`" in result
        assert f"`org-model` ✓" in result
        directory_mock.assert_called_once()


# ---------------------------------------------------------------------------
# _list_models
# ---------------------------------------------------------------------------


class TestListModels:
    @staticmethod
    def _provider_info(
        name=f"openai",
        require_api_key=True,
        api_key=f"k",
        models=(f"m1",),
        extra_models=(),
        enabled=True,
        hidden_model_ids=(),
        removed_model_ids=(),
    ):
        def _model(mid):
            return ModelInfo(id=mid, name=mid)

        return ProviderInfo(
            id=name,
            name=name,
            enabled=enabled,
            require_api_key=require_api_key,
            api_key=api_key,
            models=[_model(m) for m in models],
            extra_models=[_model(m) for m in extra_models],
            hidden_model_ids=list(hidden_model_ids),
            removed_model_ids=list(removed_model_ids),
        )

    async def test_no_configured_providers(self, handler):
        manager = SimpleNamespace(
            get_active_model=lambda: None,
            list_provider_info=AsyncMock(return_value=[]),
        )
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._list_models(_context())
        assert "No Providers Configured" in result

    async def test_provider_without_api_key_filtered(self, handler):
        infos = [self._provider_info(require_api_key=True, api_key="")]
        manager = SimpleNamespace(
            get_active_model=lambda: None,
            list_provider_info=AsyncMock(return_value=infos),
        )
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._list_models(_context())
        assert "No Providers Configured" in result

    async def test_provider_without_models_filtered(self, handler):
        infos = [self._provider_info(models=(), extra_models=())]
        manager = SimpleNamespace(
            get_active_model=lambda: None,
            list_provider_info=AsyncMock(return_value=infos),
        )
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._list_models(_context())
        assert "No Providers Configured" in result

    async def test_extra_models_count_for_keep(self, handler):
        infos = [self._provider_info(models=(), extra_models=("x",))]
        manager = SimpleNamespace(
            get_active_model=lambda: None,
            list_provider_info=AsyncMock(return_value=infos),
        )
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._list_models(_context())
        assert "No Providers Configured" not in result
        assert "openai" in result

    async def test_hidden_and_removed_models_filtered(self, handler):
        infos = [
            self._provider_info(
                models=(f"visible", f"hidden", f"removed"),
                hidden_model_ids=(f"hidden",),
                removed_model_ids=(f"removed",),
            ),
        ]
        manager = SimpleNamespace(
            get_active_model=lambda: None,
            list_provider_info=AsyncMock(return_value=infos),
        )
        with patch(
            f"qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._list_models(_context())
        assert f"`visible`" in result
        assert f"`hidden`" not in result
        assert f"`removed`" not in result

    @classmethod
    def _hub_list_manager(cls, tmp_path, active_slot):
        personal_info = cls._provider_info(
            name=f"personal",
            models=(f"gpt-personal",),
        )
        disabled_info = cls._provider_info(
            name=f"disabled",
            enabled=False,
            api_key=f"k",
            models=(f"old",),
        )
        manager = ProviderManager.__new__(ProviderManager)
        manager.root_path = tmp_path
        manager.default_models = {f"chat": active_slot}
        manager.builtin_providers = {
            f"personal": SimpleNamespace(
                enabled=True,
                get_info=AsyncMock(return_value=personal_info),
            ),
            f"disabled": SimpleNamespace(
                enabled=False,
                get_info=AsyncMock(return_value=disabled_info),
            ),
        }
        manager.custom_providers = {}
        manager._plugin_registry = SimpleNamespace(
            list_provider_infos=lambda: [],
            get_provider=lambda _pid: None,
        )
        return manager

    @staticmethod
    def _hub_catalog_entry(model_id: str) -> dict:
        return {
            f"id": model_id,
            f"name": model_id,
            f"supports_image": False,
            f"input_token_limit": 128000,
            f"output_token_limit": 4096,
            f"supports_agent_thinking": False,
        }

    @pytest.mark.parametrize(
        f"agent_model",
        [
            None,
            SimpleNamespace(provider_id=f"disabled", model=f"old"),
        ],
    )
    async def test_hub_directory_outage_degrades_and_lists_personal_models(
        self,
        handler,
        monkeypatch,
        tmp_path,
        agent_model,
    ):
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
        hub_slot = SimpleNamespace(
            provider_id=f"hub-managed",
            model=f"org-model",
        )
        manager = self._hub_list_manager(tmp_path, hub_slot)
        with (
            patch(
                f"qwenpaw.providers.provider_manager"
                f".ProviderManager.get_instance",
                return_value=manager,
            ),
            patch(
                f"qwenpaw.providers.hub_managed.directory",
                side_effect=ProviderError(
                    message=(
                        f"Organization model directory unavailable; "
                        f"contact admin"
                    ),
                ),
            ) as directory_mock,
        ):
            result = await handler._list_models(
                _context(active_model=agent_model),
            )
        assert f"personal" in result
        assert f"`gpt-personal`" in result
        assert f"**[ACTIVE]**" not in result
        directory_mock.assert_called_once()

    @pytest.mark.parametrize(
        f"agent_model",
        [
            None,
            SimpleNamespace(provider_id=f"disabled", model=f"old"),
        ],
    )
    async def test_hub_global_default_marks_active_with_single_directory_fetch(
        self,
        handler,
        monkeypatch,
        tmp_path,
        agent_model,
    ):
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
        hub_slot = SimpleNamespace(
            provider_id=f"hub-managed",
            model=f"org-model",
        )
        manager = self._hub_list_manager(tmp_path, hub_slot)
        catalog = {f"models": [self._hub_catalog_entry(f"org-model")]}
        with (
            patch(
                f"qwenpaw.providers.provider_manager"
                f".ProviderManager.get_instance",
                return_value=manager,
            ),
            patch(
                f"qwenpaw.providers.hub_managed.directory",
                return_value=catalog,
            ) as directory_mock,
        ):
            result = await handler._list_models(
                _context(active_model=agent_model),
            )
        assert f"`org-model` **[ACTIVE]**" in result
        assert f"`gpt-personal`" in result
        directory_mock.assert_called_once()

    async def test_removed_hub_global_default_lists_without_active_marker(
        self,
        handler,
        monkeypatch,
        tmp_path,
    ):
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
        (tmp_path / f"hub-model-selection.json").write_text(
            json.dumps({f"selected": [f"other-model"]}),
            encoding=f"utf-8",
        )
        hub_slot = SimpleNamespace(
            provider_id=f"hub-managed",
            model=f"removed",
        )
        manager = self._hub_list_manager(tmp_path, hub_slot)
        catalog = {f"models": [self._hub_catalog_entry(f"other-model")]}
        with (
            patch(
                f"qwenpaw.providers.provider_manager"
                f".ProviderManager.get_instance",
                return_value=manager,
            ),
            patch(
                f"qwenpaw.providers.hub_managed.directory",
                return_value=catalog,
            ) as directory_mock,
        ):
            result = await handler._list_models(_context(active_model=None))
        assert f"`other-model`" in result
        assert f"removed" not in result
        assert f"**[ACTIVE]**" not in result
        directory_mock.assert_called_once()


# ---------------------------------------------------------------------------
# Session model writes
# ---------------------------------------------------------------------------


class TestSessionModelWrites:
    @pytest.fixture
    def context(self, tmp_path, monkeypatch):
        ctx = _context()
        ctx.session_id = f"feishu:conversation"
        ctx.payload = {f"channel": f"feishu", f"user_id": ctx.user_id}
        ctx.workspace.config = AgentProfileConfig(
            id=f"default",
            name=f"Agent",
            active_model=ModelSlotConfig(
                provider_id=f"demo",
                model=f"agent-default",
            ),
        )
        ctx.workspace.chat_manager = ChatManager(
            repo=JsonChatRepository(tmp_path / f"chats.json"),
        )
        monkeypatch.setattr(
            f"qwenpaw.config.config.update_agent_config_async",
            AsyncMock(side_effect=AssertionError(f"Unexpected agent write")),
        )
        return ctx

    @pytest.mark.parametrize("existing", [False, True])
    async def test_switch_updates_current_session(
        self,
        handler,
        context,
        existing,
    ):
        manager = context.workspace.chat_manager
        other = await manager.get_or_create_chat(
            context.session_id,
            f"another-user",
            f"feishu",
        )
        old_model = {f"provider_id": f"offline", f"model": f"unreachable"}
        if existing:
            chat = await manager.get_or_create_chat(
                context.session_id,
                context.user_id,
                f"feishu",
            )
            await manager.set_session_model(chat.id, old_model)

        provider = OpenAIProvider(
            id=f"demo",
            name=f"Demo",
            api_key=f"sk-test",
            models=[ModelInfo(id=f"replacement", name=f"Replacement")],
        )
        provider_mgr = SimpleNamespace(
            get_provider=lambda pid: provider if pid == f"demo" else None,
        )
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=provider_mgr,
        ):
            context.args[f"_raw_args"] = f"demo:replacement"
            result = await handler.handle(context)

        assert f"Model Switched" in result
        assert f"this conversation" in result.lower()
        found = await manager.get_or_create_chat(
            context.session_id,
            context.user_id,
            f"feishu",
        )
        if existing:
            assert found.id == chat.id
        assert found.meta[f"runtime_context"][f"model"] == {
            f"provider_id": f"demo",
            f"model": f"replacement",
        }
        assert (await manager.get_chat(other.id)).meta == {}
        default = context.workspace.config
        assert default.active_model.model == f"agent-default"
        next_turn = await apply_session_thinking(context, default)
        assert next_turn.active_model.model == f"replacement"
        context.args[f"_raw_args"] = f""
        assert f"Model: `replacement`" in await handler.handle(context)

    @pytest.mark.parametrize(
        "default_source",
        [f"agent-specific", f"global default", None],
    )
    async def test_reset_clears_only_session_model_and_thinking(
        self,
        handler,
        context,
        default_source,
    ):
        manager = context.workspace.chat_manager
        chat = await manager.get_or_create_chat(
            context.session_id,
            context.user_id,
            f"feishu",
        )
        await manager.set_session_model(
            chat.id,
            {f"provider_id": f"demo", f"model": f"pinned"},
        )
        await manager.set_session_thinking(
            chat.id,
            ThinkingPreference(level=f"high"),
            f"demo:pinned",
        )
        config = context.workspace.config
        if default_source != f"agent-specific":
            config.active_model = None
        global_model = (
            ModelSlotConfig(provider_id=f"demo", model=f"global-model")
            if default_source == f"global default"
            else None
        )
        providers = SimpleNamespace(get_active_model=lambda: global_model)
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=providers,
        ):
            context.args[f"_raw_args"] = f"reset"
            result = await handler.handle(context)

        assert f"Model Reset" in result
        if default_source is None:
            assert f"No default model is configured" in result
        else:
            assert default_source in result
        stored = await manager.get_chat(chat.id)
        assert stored.meta[f"runtime_context"] == {}
        if default_source == f"agent-specific":
            assert config.active_model.model == f"agent-default"

    @pytest.mark.parametrize(
        ("command", "message"),
        [
            (f"", f"agent-default"),
            (f"reset", f"already inherits"),
            (f"demo:missing", f"Switch Failed"),
        ],
    )
    async def test_lookup_reset_and_invalid_switch_do_not_create_chat(
        self,
        handler,
        context,
        command,
        message,
    ):
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=SimpleNamespace(get_provider=lambda _: None),
        ):
            context.args[f"_raw_args"] = command
            result = await handler.handle(context)
        assert message in result
        assert await context.workspace.chat_manager.list_chats() == []

    @pytest.mark.parametrize("command", [f"reset", f"demo:replacement"])
    async def test_missing_user_does_not_target_another_chat(
        self,
        handler,
        context,
        command,
    ):
        manager = context.workspace.chat_manager
        other = await manager.get_or_create_chat(
            context.session_id,
            context.user_id,
            f"feishu",
        )
        selected = {f"provider_id": f"demo", f"model": f"pinned"}
        await manager.set_session_model(other.id, selected)
        context.user_id = f""
        context.payload[f"user_id"] = f""
        with patch.object(
            handler,
            f"_validate_model",
            AsyncMock(return_value=(True, f"")),
        ):
            context.args[f"_raw_args"] = command
            result = await handler.handle(context)
        assert f"Failed" in result
        stored = await manager.get_chat(other.id)
        assert stored.meta[f"runtime_context"][f"model"] == selected

    async def test_failed_write_preserves_the_previous_model(
        self,
        handler,
        context,
    ):
        manager = context.workspace.chat_manager
        chat = await manager.get_or_create_chat(
            context.session_id,
            context.user_id,
            f"feishu",
        )
        selected = {f"provider_id": f"demo", f"model": f"pinned"}
        await manager.set_session_model(chat.id, selected)
        context.args[f"_raw_args"] = f"demo:replacement"
        with (
            patch.object(
                handler,
                f"_validate_model",
                AsyncMock(return_value=(True, f"")),
            ),
            patch.object(manager._repo, f"save", side_effect=OSError),
        ):
            result = await handler.handle(context)
        assert f"Switch Failed" in result
        stored = await manager.get_chat(chat.id)
        assert stored.meta[f"runtime_context"][f"model"] == selected

    @pytest.mark.parametrize(
        (f"target", f"provider_kwargs", f"model_kwargs", f"expected_error"),
        [
            (f"candidate:m1", {f"enabled": False}, {}, f"disabled"),
            (f"candidate:m1", {f"api_key": f""}, {}, f"unavailable"),
            (
                f"candidate:m1",
                {},
                {f"availability_status": f"permission_denied"},
                f"permission_denied",
            ),
            (
                f"candidate:m1",
                {},
                {f"remote_missing": True},
                f"unavailable",
            ),
            (
                f"candidate:m1",
                {},
                {f"model_type": f"decision"},
                f"not a chat model",
            ),
            (f"candidate:missing", {}, {}, f"not found"),
        ],
    )
    async def test_list_and_switch_share_availability_rules(
        self,
        handler,
        context,
        target,
        provider_kwargs,
        model_kwargs,
        expected_error,
    ):
        manager = context.workspace.chat_manager
        chat = await manager.get_or_create_chat(
            context.session_id,
            context.user_id,
            f"feishu",
        )
        previous = {f"provider_id": f"demo", f"model": f"pinned"}
        await manager.set_session_model(chat.id, previous)
        provider_options = {f"api_key": f"sk-test", **provider_kwargs}
        provider = OpenAIProvider(
            id=f"candidate",
            name=f"Candidate",
            is_custom=True,
            models=[ModelInfo(id=f"m1", name=f"M1", **model_kwargs)],
            **provider_options,
        )
        info = await provider.get_info(include_candidates=False)
        assert len(info.models) == 1
        provider_mgr = SimpleNamespace(
            get_provider=lambda pid: (
                provider if pid == f"candidate" else None
            ),
            list_provider_info=AsyncMock(return_value=[info]),
        )
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=provider_mgr,
        ):
            context.args[f"_raw_args"] = f"list"
            listed = await handler.handle(context)
            context.args[f"_raw_args"] = target
            switched = await handler.handle(context)

        target_model = target.split(f":", 1)[1]
        assert f"`{target_model}`" not in listed
        if target_model == f"m1":
            assert f"candidate" not in listed
        else:
            assert f"`m1`" in listed
        assert f"Switch Failed" in switched
        assert expected_error in switched.lower()
        stored = await manager.get_chat(chat.id)
        assert stored.meta[f"runtime_context"][f"model"] == previous

    async def test_switch_reports_provider_error_from_lookup(
        self,
        handler,
        context,
    ):
        def failing_provider(_pid):
            raise ProviderError(
                message=(
                    f"Organization model directory unavailable; "
                    f"contact admin"
                ),
            )

        providers = SimpleNamespace(get_provider=failing_provider)
        context.args[f"_raw_args"] = f"hub-managed:org-model"
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=providers,
        ):
            result = await handler.handle(context)
        assert f"Switch Failed" in result
        assert f"Organization model directory unavailable" in result
        assert await context.workspace.chat_manager.list_chats() == []

    async def test_reset_shows_global_fallback_when_agent_provider_disabled(
        self,
        handler,
        context,
        monkeypatch,
    ):
        monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
        manager = context.workspace.chat_manager
        chat = await manager.get_or_create_chat(
            context.session_id,
            context.user_id,
            f"feishu",
        )
        await manager.set_session_model(
            chat.id,
            {f"provider_id": f"demo", f"model": f"pinned"},
        )
        context.workspace.config.active_model = ModelSlotConfig(
            provider_id=f"disabled",
            model=f"old",
        )
        providers = {
            f"disabled": SimpleNamespace(enabled=False),
            f"personal": SimpleNamespace(enabled=True),
        }
        global_slot = ModelSlotConfig(
            provider_id=f"personal",
            model=f"global-model",
        )
        provider_mgr = SimpleNamespace(
            get_provider=providers.get,
            get_active_model=lambda: global_slot,
        )
        context.args[f"_raw_args"] = f"reset"
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=provider_mgr,
        ):
            result = await handler.handle(context)
        assert f"Model Reset" in result
        assert f"global default" in result
        assert f"`personal:global-model`" in result
        stored = await manager.get_chat(chat.id)
        assert stored.meta[f"runtime_context"] == {}

    async def test_reset_succeeds_when_hub_directory_verification_fails(
        self,
        handler,
        context,
        monkeypatch,
    ):
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
        manager = context.workspace.chat_manager
        chat = await manager.get_or_create_chat(
            context.session_id,
            context.user_id,
            f"feishu",
        )
        await manager.set_session_model(
            chat.id,
            {f"provider_id": f"demo", f"model": f"pinned"},
        )
        context.workspace.config.active_model = None
        hub_slot = ModelSlotConfig(
            provider_id=f"hub-managed",
            model=f"org-model",
        )
        provider_mgr = SimpleNamespace(active_model=hub_slot)
        context.args[f"_raw_args"] = f"reset"
        with (
            patch.object(
                ProviderManager,
                f"get_instance",
                return_value=provider_mgr,
            ),
            patch(
                f"qwenpaw.providers.hub_managed.directory",
                side_effect=ProviderError(
                    message=(
                        f"Organization model directory unavailable; "
                        f"contact admin"
                    ),
                ),
            ),
        ):
            result = await handler.handle(context)
        assert f"Model Reset" in result
        assert f"Could not verify the default model" in result
        assert f"Organization model directory unavailable" in result
        stored = await manager.get_chat(chat.id)
        assert stored.meta[f"runtime_context"] == {}

    async def test_switch_uses_context_channel_when_payload_omits_channel(
        self,
        handler,
        context,
    ):
        manager = context.workspace.chat_manager
        context.payload = {}
        context.channel = SimpleNamespace(channel=f"feishu")
        context.args[f"_raw_args"] = f"demo:replacement"
        with patch.object(
            handler,
            f"_validate_model",
            AsyncMock(return_value=(True, f"")),
        ):
            result = await handler.handle(context)
        assert f"Model Switched" in result
        chat_id = await manager.get_chat_id_by_session(
            context.session_id,
            f"feishu",
            context.user_id,
        )
        assert chat_id is not None
        stored = await manager.get_chat(chat_id)
        assert stored.meta[f"runtime_context"][f"model"] == {
            f"provider_id": f"demo",
            f"model": f"replacement",
        }


class TestConversationOverrides:
    @pytest.fixture
    def context(self):
        ctx = _context()
        ctx.workspace.config = AgentProfileConfig(
            id="default",
            name="Agent",
            active_model=ModelSlotConfig(
                provider_id="openai",
                model="default",
            ),
        )
        ctx.workspace.chat_manager = SimpleNamespace(
            get_chat_id_by_session=AsyncMock(return_value="chat"),
            get_chat=AsyncMock(
                return_value=SimpleNamespace(
                    meta={
                        "runtime_context": {
                            "model": {
                                "provider_id": "openai",
                                "model": "selected",
                            },
                        },
                    },
                ),
            ),
        )
        return ctx

    async def test_show_and_list_mark_the_session_model(
        self,
        handler,
        context,
    ):
        result = await handler._show_current_model(context)
        assert "session override" in result
        assert "Model: `selected`" in result
        info = TestListModels._provider_info(models=("default", "selected"))
        manager = SimpleNamespace(
            list_provider_info=AsyncMock(return_value=[info]),
        )
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            listed = await handler._list_models(context)
        assert "`selected` **[ACTIVE]**" in listed
        assert "`default` **[ACTIVE]**" not in listed

    async def test_request_override_wins_in_model_display(
        self,
        handler,
        context,
    ):
        context.payload = {
            "request_context": {
                "model_slot_override": "other:explicit",
            },
        }
        result = await handler._show_current_model(context)
        assert "request override" in result
        assert "`explicit`" in result
        assert "`selected`" not in result

    @pytest.mark.parametrize(
        (f"provider_kind", f"expected_reason"),
        [
            (f"disabled", f"disabled"),
            (f"missing", f"not found"),
            (f"deleted_model", f"not found"),
            (f"decision_model", f"not a chat model"),
        ],
    )
    async def test_show_current_model_flags_unavailable_session_override(
        self,
        handler,
        context,
        monkeypatch,
        provider_kind,
        expected_reason,
    ):
        monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
        if provider_kind == f"missing":
            provider = None
        elif provider_kind == f"disabled":
            provider = OpenAIProvider(
                id=f"openai",
                name=f"OpenAI",
                enabled=False,
                api_key=f"sk-test",
                models=[ModelInfo(id=f"selected", name=f"Selected")],
            )
        elif provider_kind == f"deleted_model":
            provider = OpenAIProvider(
                id=f"openai",
                name=f"OpenAI",
                enabled=True,
                api_key=f"sk-test",
                models=[ModelInfo(id=f"other", name=f"Other")],
            )
        else:
            provider = OpenAIProvider(
                id=f"openai",
                name=f"OpenAI",
                enabled=True,
                api_key=f"sk-test",
                models=[
                    ModelInfo(
                        id=f"selected",
                        name=f"Selected",
                        model_type=f"decision",
                    ),
                ],
            )
        manager = SimpleNamespace(
            get_provider=lambda pid: provider if pid == f"openai" else None,
        )
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=manager,
        ):
            result = await handler._show_current_model(context)
        assert f"✓" not in result
        assert f"Unavailable" in result
        assert expected_reason in result.lower()
        assert f"/model reset" in result

    async def test_show_current_model_flags_unavailable_hub_session_override(
        self,
        handler,
        context,
        monkeypatch,
    ):
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_TOKEN", f"token")
        monkeypatch.setenv(f"QWENPAW_HUB_MODEL_URL", f"https://hub.example")
        context.workspace.chat_manager.get_chat = AsyncMock(
            return_value=SimpleNamespace(
                meta={
                    f"runtime_context": {
                        f"model": {
                            f"provider_id": f"hub-managed",
                            f"model": f"retired",
                        },
                    },
                },
            ),
        )
        with patch(
            f"qwenpaw.providers.hub_managed.directory",
            return_value={f"models": []},
        ):
            result = await handler._show_current_model(context)
        assert f"✓" not in result
        assert f"Unavailable" in result
        assert f"/model reset" in result

    async def test_show_current_model_keeps_check_for_healthy_session_override(
        self,
        handler,
        context,
        monkeypatch,
    ):
        monkeypatch.delenv(f"QWENPAW_HUB_MODEL_TOKEN", raising=False)
        provider = OpenAIProvider(
            id=f"openai",
            name=f"OpenAI",
            enabled=True,
            api_key=f"sk-test",
            models=[ModelInfo(id=f"selected", name=f"Selected")],
        )
        manager = SimpleNamespace(
            get_provider=lambda pid: provider if pid == f"openai" else None,
        )
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=manager,
        ):
            result = await handler._show_current_model(context)
        assert f"Model: `selected` ✓" in result
        assert f"Unavailable" not in result

    async def test_reset_existing_chat_without_override_reports_already(
        self,
        handler,
        tmp_path,
    ):
        manager = ChatManager(
            repo=JsonChatRepository(tmp_path / f"chats.json"),
        )
        chat = await manager.get_or_create_chat(
            f"feishu:room",
            f"user1",
            f"feishu",
        )
        ctx = _context(
            active_model=ModelSlotConfig(provider_id=f"demo", model=f"def"),
            raw_args=f"reset",
        )
        ctx.session_id = f"feishu:room"
        ctx.payload = {f"channel": f"feishu", f"user_id": f"user1"}
        ctx.workspace.chat_manager = manager
        with (
            patch.object(
                manager,
                f"set_session_model",
                wraps=manager.set_session_model,
            ) as set_mock,
            patch.object(
                ProviderManager,
                f"get_instance",
                return_value=SimpleNamespace(get_provider=lambda _pid: None),
            ),
        ):
            result = await handler.handle(ctx)
        assert f"already inherits" in result
        set_mock.assert_not_awaited()
        assert (await manager.get_chat(chat.id)).meta == {}

    async def test_reset_subagent_echoes_default_not_parent_override(
        self,
        handler,
        tmp_path,
    ):
        manager = ChatManager(
            repo=JsonChatRepository(tmp_path / f"chats.json"),
        )
        parent = await manager.get_or_create_chat(
            f"feishu:parent",
            f"user1",
            f"feishu",
        )
        await manager.set_session_model(
            parent.id,
            {f"provider_id": f"demo", f"model": f"parent-pinned"},
        )
        ctx = _context(
            active_model=ModelSlotConfig(
                provider_id=f"demo",
                model=f"agent-default",
            ),
            raw_args=f"reset",
        )
        ctx.session_id = f"feishu:child"
        ctx.payload = {
            f"channel": f"feishu",
            f"user_id": f"user1",
            f"request_context": {
                f"_spawn_subagent": True,
                f"parent_session_id": f"feishu:parent",
            },
        }
        ctx.workspace.chat_manager = manager
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=SimpleNamespace(get_provider=lambda _pid: None),
        ):
            result = await handler.handle(ctx)
        assert f"`demo:agent-default`" in result
        assert f"parent-pinned" not in result

    async def test_list_models_deduplicates_extra_models(self, handler):
        infos = [
            TestListModels._provider_info(
                models=(f"shared", f"base"),
                extra_models=(f"shared", f"custom"),
            ),
        ]
        manager = SimpleNamespace(
            get_active_model=lambda: None,
            list_provider_info=AsyncMock(return_value=infos),
        )
        with patch.object(
            ProviderManager,
            f"get_instance",
            return_value=manager,
        ):
            result = await handler._list_models(_context())
        assert result.count(f"`shared`") == 1
        assert f"`shared` *(user-added)*" in result
        assert f"Total: 1 provider(s), 3 model(s)" in result

    async def test_save_session_model_without_chat_manager_returns_failure(
        self,
        handler,
    ):
        ctx = _context(raw_args=f"reset")
        result = await handler.handle(ctx)
        assert f"Reset Failed" in result
