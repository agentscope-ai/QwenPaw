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

from qwenpaw.exceptions import ProviderError
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.runtime.commands.control.base import ControlContext
from qwenpaw.runtime.commands.control.model_handler import ModelCommandHandler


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
        name="openai",
        require_api_key=True,
        api_key="k",
        models=("m1",),
        extra_models=(),
    ):
        def _model(mid):
            return SimpleNamespace(
                id=mid,
                model_type="chat",
                supports_image=False,
                supports_video=False,
            )

        return SimpleNamespace(
            id=name,
            provider_id=name,
            name=name,
            require_api_key=require_api_key,
            api_key=api_key,
            models=[_model(m) for m in models],
            extra_models=[_model(m) for m in extra_models],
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

    @classmethod
    def _hub_list_manager(cls, tmp_path, active_slot):
        personal_info = cls._provider_info(
            name=f"personal",
            models=(f"gpt-personal",),
        )
        disabled_info = cls._provider_info(
            name=f"disabled",
            api_key=f"",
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
# _reset_model
# ---------------------------------------------------------------------------


class TestResetModel:
    async def test_no_global_model_fails(self, handler):
        manager = SimpleNamespace(get_active_model=lambda: None)
        with patch(
            "qwenpaw.providers.provider_manager.ProviderManager.get_instance",
            return_value=manager,
        ):
            result = await handler._reset_model(_context())
        assert "Reset Failed" in result

    async def test_reset_clears_agent_model(self, handler):
        global_model = SimpleNamespace(provider_id="openai", model="gpt")
        manager = SimpleNamespace(get_active_model=lambda: global_model)
        ctx = _context(
            active_model=SimpleNamespace(provider_id="x", model="y"),
        )
        applied = {}

        async def fake_update(agent_id, mutator):
            persisted = SimpleNamespace(
                active_model=SimpleNamespace(provider_id="x", model="y"),
            )
            mutator(persisted)
            applied["active_model"] = persisted.active_model
            return persisted

        with (
            patch(
                "qwenpaw.providers.provider_manager"
                ".ProviderManager.get_instance",
                return_value=manager,
            ),
            patch(
                "qwenpaw.config.config.update_agent_config_async",
                fake_update,
            ),
        ):
            await handler._reset_model(ctx)
        assert ctx.workspace.config.active_model is None
        assert applied["active_model"] is None


class TestConversationOverrides:
    @pytest.fixture
    def context(self):
        from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig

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

    @pytest.mark.parametrize("reset", [False, True])
    async def test_default_updates_preserve_and_explain_session_override(
        self,
        handler,
        context,
        reset,
    ):
        from qwenpaw.config.config import ModelSlotConfig

        persisted = context.workspace.config.model_copy(deep=True)

        async def update(_agent_id, mutator):
            mutator(persisted)

        manager = SimpleNamespace(
            get_active_model=lambda: ModelSlotConfig(
                provider_id="global",
                model="global",
            ),
        )
        with (
            patch.object(
                handler,
                "_validate_model",
                AsyncMock(return_value=(True, "")),
            ),
            patch("qwenpaw.config.config.update_agent_config_async", update),
            patch(
                "qwenpaw.providers.provider_manager"
                ".ProviderManager.get_instance",
                return_value=manager,
            ),
        ):
            result = (
                await handler._reset_model(context)
                if reset
                else await handler._switch_model(context, "openai:new-default")
            )
        assert "keeps its session override" in result
        assert "openai:selected" in result
        assert persisted.active_model == (
            None
            if reset
            else ModelSlotConfig(provider_id="openai", model="new-default")
        )
        current = await handler._show_current_model(context)
        assert "Model: `selected`" in current

    async def test_model_inherit_cannot_clear_a_parent_chat(
        self,
        handler,
        context,
    ):
        context.args = {"_raw_args": "inherit"}
        context.payload = {
            "request_context": {
                "_spawn_subagent": True,
                "parent_session_id": "parent",
            },
        }
        manager = context.workspace.chat_manager
        chat = manager.get_chat.return_value
        chat.session_id = "parent"
        chat.user_id = context.user_id
        manager.set_session_model = AsyncMock()
        await handler.handle(context)
        manager.set_session_model.assert_not_awaited()

    async def test_model_inherit_without_saved_selection_keeps_thinking(
        self,
        handler,
        context,
    ):
        context.args = {"_raw_args": "inherit"}
        manager = context.workspace.chat_manager
        chat = manager.get_chat.return_value
        chat.session_id = context.session_id
        chat.user_id = context.user_id
        chat.meta = {
            "runtime_context": {"thinking": {"model": {"level": "high"}}},
        }
        manager.set_session_model = AsyncMock()
        result = await handler.handle(context)
        assert "already" in result
        manager.set_session_model.assert_not_awaited()


@pytest.mark.parametrize("channel", ["feishu", "console"])
async def test_model_inherit_recovers_only_the_current_chat(
    handler,
    tmp_path,
    channel,
):
    """Exercise the command adapter and persisted chat settings together."""
    from qwenpaw.app.chats.manager import ChatManager
    from qwenpaw.app.chats.repo import JsonChatRepository
    from qwenpaw.config.config import AgentProfileConfig, ModelSlotConfig
    from qwenpaw.runtime.builtin_commands import _make_control_adapter
    from qwenpaw.services.session_thinking import apply_session_thinking

    path = tmp_path / "chats.json"
    manager = ChatManager(repo=JsonChatRepository(path))
    default = ModelSlotConfig(provider_id="active", model="default")
    config = AgentProfileConfig(
        id="default",
        name="Agent",
        active_model=default,
    )
    ctx = SimpleNamespace(
        workspace=SimpleNamespace(config=config, chat_manager=manager),
        session_id="shared",
        agent_id="default",
        request=SimpleNamespace(channel=channel, user_id="owner"),
    )
    stale = {"provider_id": "disabled", "model": "old"}
    for user in ("owner", "other"):
        chat = await manager.get_or_create_chat("shared", user, channel)
        await manager.set_session_model(chat.id, stale)

    command = _make_control_adapter(handler, "model")
    shown = await command.handler(ctx, "")
    assert "/model inherit" in shown.content[0].text
    result = await command.handler(ctx, "inherit")
    assert "agent default" in result.content[0].text

    # Reload from disk so an in-memory config change cannot pass this test.
    reloaded = ChatManager(repo=JsonChatRepository(path))
    ctx.workspace.chat_manager = reloaded
    with patch.object(ProviderManager, "get_instance") as get_manager:
        get_manager.return_value.get_provider.return_value.enabled = True
        resolved = await apply_session_thinking(ctx, config)
    assert resolved.active_model == default
    assert config.active_model == default
    other_id = await reloaded.get_chat_id_by_session(
        "shared",
        channel,
        "other",
    )
    other = await reloaded.get_chat(other_id)
    assert other.meta["runtime_context"]["model"] == stale
    again = await command.handler(ctx, "inherit")
    assert "already" in again.content[0].text
