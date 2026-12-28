# -*- coding: utf-8 -*-
"""Tests for the ephemeral ACP OpenAI-compatible provider."""

# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from acp import RequestError, text_block

from qwenpaw.agents.acp.runtime_provider import (
    QWENPAW_MODEL_INFO_ENV,
    RUNTIME_OPENAI_PROVIDER_ID,
    OpenAIRuntimeProviderConfig,
)
from qwenpaw.agents.acp.server import QwenPawACPAgent
from qwenpaw.config.config import ModelSlotConfig
from qwenpaw.providers.multimodal_prober import ProbeResult
from qwenpaw.providers.provider_manager import ProviderManager


class _FakeManager:
    def __init__(self) -> None:
        self.custom_providers = {}
        self.active_model = ModelSlotConfig(
            provider_id="original",
            model="original-model",
        )

    def get_provider(self, provider_id):  # noqa: ANN001
        return self.custom_providers.get(provider_id)

    async def list_provider_info(self):
        return [
            SimpleNamespace(
                id=provider.id,
                models=[
                    SimpleNamespace(id=model.id, name=model.name)
                    for model in provider.models
                ],
                extra_models=[],
            )
            for provider in self.custom_providers.values()
        ]


class _FakeConn:
    def __init__(self) -> None:
        self.updates = []

    async def session_update(self, session_id, update):  # noqa: ANN001
        self.updates.append((session_id, update))


class _FakeWorkspace:
    def __init__(self) -> None:
        self.requests = []

    async def stream_query(self, request):  # noqa: ANN001
        self.requests.append(request)
        for event in ():
            yield event


def _config() -> OpenAIRuntimeProviderConfig:
    return OpenAIRuntimeProviderConfig(
        base_url="https://policy.example.test/v1",
        api_key="execution-secret",
        model="policy",
    )


def test_runtime_provider_requires_complete_environment():
    with pytest.raises(ValueError) as exc_info:
        OpenAIRuntimeProviderConfig.from_env(
            {
                "OPENAI_BASE_URL": "https://policy.example.test/v1",
                "OPENAI_API_KEY": "execution-secret",
            },
        )

    assert "OPENAI_MODEL" in str(exc_info.value)
    assert "execution-secret" not in str(exc_info.value)


@pytest.mark.parametrize(
    "provider_url",
    [
        "policy.example.test/v1",
        "file:///tmp/policy.sock",
        "",
    ],
)
def test_runtime_provider_rejects_invalid_base_url(provider_url):
    with pytest.raises(ValueError):
        OpenAIRuntimeProviderConfig.from_env(
            {
                "OPENAI_BASE_URL": provider_url,
                "OPENAI_API_KEY": "execution-secret",
                "OPENAI_MODEL": "policy",
            },
        )


def test_runtime_provider_builds_openai_provider():
    provider = _config().build_provider()

    assert provider.id == RUNTIME_OPENAI_PROVIDER_ID
    assert provider.base_url == "https://policy.example.test/v1"
    assert provider.api_key == "execution-secret"
    assert provider.has_model("policy")


def test_runtime_provider_applies_model_info():
    config = OpenAIRuntimeProviderConfig.from_env(
        {
            "OPENAI_BASE_URL": "https://policy.example.test/v1",
            "OPENAI_API_KEY": "execution-secret",
            "OPENAI_MODEL": "policy",
            QWENPAW_MODEL_INFO_ENV: (
                '{"max_input_tokens":32768,"max_output_tokens":4096}'
            ),
        },
    )

    provider = config.build_provider()
    model = provider.models[0]

    assert config.max_input_tokens == 32768
    assert config.max_output_tokens == 4096
    assert model.max_input_length == 32768
    assert model.max_input_length_configured is True
    assert model.generate_kwargs["max_tokens"] == 4096
    assert provider.get_context_size("policy") == 32768
    assert (
        provider.get_effective_generate_kwargs("policy")["max_tokens"] == 4096
    )


@pytest.mark.parametrize(
    "model_info",
    [
        "[]",
        "not-json",
        '{"max_input_tokens":0}',
        '{"max_input_tokens":999}',
        '{"max_input_tokens":1.0}',
        '{"max_input_tokens":"1000"}',
        '{"max_input_tokens":Infinity}',
        '{"max_output_tokens":NaN}',
        '{"max_output_tokens":true}',
    ],
)
def test_runtime_provider_rejects_invalid_model_info(model_info):
    with pytest.raises(ValueError, match=QWENPAW_MODEL_INFO_ENV):
        OpenAIRuntimeProviderConfig.from_env(
            {
                "OPENAI_BASE_URL": "https://policy.example.test/v1",
                "OPENAI_API_KEY": "execution-secret",
                "OPENAI_MODEL": "policy",
                QWENPAW_MODEL_INFO_ENV: model_info,
            },
        )


async def test_runtime_provider_is_registered_only_in_memory(monkeypatch):
    manager = _FakeManager()
    original_model = manager.active_model
    agent = QwenPawACPAgent(
        agent_id="default",
        runtime_provider=_config(),
    )
    monkeypatch.setattr(
        "qwenpaw.agents.acp.server.ProviderManager.get_instance",
        lambda: manager,
    )

    await agent._install_runtime_provider()

    provider = manager.custom_providers[RUNTIME_OPENAI_PROVIDER_ID]
    assert provider.api_key == "execution-secret"
    assert manager.active_model == _config().model_slot

    agent._remove_runtime_provider()

    assert not manager.custom_providers
    assert manager.active_model is original_model


async def test_runtime_provider_initialization_uses_sync_io(monkeypatch):
    manager = _FakeManager()
    operations = []
    agent = QwenPawACPAgent(
        agent_id="default",
        runtime_provider=_config(),
    )

    def get_manager():
        return manager

    async def fake_run_sync_io(operation):
        operations.append(operation)
        return operation()

    monkeypatch.setattr(
        "qwenpaw.agents.acp.server.ProviderManager.get_instance",
        get_manager,
    )
    monkeypatch.setattr(
        "qwenpaw.agents.acp.server.run_sync_io",
        fake_run_sync_io,
    )

    await agent._install_runtime_provider()

    assert operations == [get_manager]


async def test_runtime_provider_credentials_are_not_persisted(
    isolated_secret_dir,
):
    agent = QwenPawACPAgent(
        agent_id="default",
        runtime_provider=_config(),
    )

    await agent._install_runtime_provider()

    stored_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in isolated_secret_dir.rglob("*")
        if path.is_file()
    )
    assert "execution-secret" not in stored_text
    assert "policy.example.test" not in stored_text

    agent._remove_runtime_provider()


async def test_runtime_provider_forces_model_override(monkeypatch):
    manager = _FakeManager()
    workspace = _FakeWorkspace()
    agent = QwenPawACPAgent(
        agent_id="default",
        runtime_provider=_config(),
    )
    monkeypatch.setattr(agent, "_require_mcp", AsyncMock())
    agent.on_connect(_FakeConn())
    monkeypatch.setattr(
        "qwenpaw.agents.acp.server.ProviderManager.get_instance",
        lambda: manager,
    )

    async def _fake_workspace():
        return workspace

    monkeypatch.setattr(agent, "_ensure_workspace", _fake_workspace)
    await agent._install_runtime_provider()
    response = await agent.new_session(cwd="/task")

    await agent.set_session_model(
        model_id="policy",
        session_id=response.session_id,
    )
    await agent.prompt(
        prompt=[text_block("hello")],
        session_id=response.session_id,
    )

    assert workspace.requests
    assert workspace.requests[0].model_slot_override == _config().model_slot


async def test_runtime_provider_is_advertised_as_current_model(monkeypatch):
    manager = _FakeManager()
    agent = QwenPawACPAgent(
        agent_id="default",
        runtime_provider=_config(),
    )
    monkeypatch.setattr(
        "qwenpaw.agents.acp.server.ProviderManager.get_instance",
        lambda: manager,
    )
    await agent._install_runtime_provider()

    model_state = await agent._build_model_state()

    assert model_state is not None
    assert model_state.current_model_id == "runtime-openai:policy"
    assert [model.model_id for model in model_state.available_models] == [
        "runtime-openai:policy",
    ]


async def test_runtime_provider_rejects_other_model(monkeypatch):
    agent = QwenPawACPAgent(
        agent_id="default",
        runtime_provider=_config(),
    )
    monkeypatch.setattr(agent, "_require_mcp", AsyncMock())
    monkeypatch.setattr(agent, "_advertise_commands", AsyncMock())
    response = await agent.new_session(cwd="/task")

    with pytest.raises(RequestError) as exc_info:
        await agent.set_session_model(
            model_id="fallback-model",
            session_id=response.session_id,
        )

    assert exc_info.value.code == -32602
    assert exc_info.value.data == {
        "model_id": "fallback-model",
        "details": "Runtime model must be 'policy'",
    }


async def test_runtime_failure_is_an_acp_request_error(monkeypatch):
    """Unexpected internal errors keep the JSON-RPC error contract."""

    async def _raise_runtime_error():
        raise RuntimeError("upstream returned secret-token")

    class _FailingWorkspace:
        async def stream_query(self, request):  # noqa: ANN001
            del request
            yield await _raise_runtime_error()

    agent = QwenPawACPAgent(
        agent_id="default",
        runtime_provider=_config(),
    )
    monkeypatch.setattr(agent, "_require_mcp", AsyncMock())
    conn = _FakeConn()
    agent.on_connect(conn)

    async def _fake_workspace():
        return _FailingWorkspace()

    monkeypatch.setattr(agent, "_ensure_workspace", _fake_workspace)
    response = await agent.new_session(cwd="/task")

    with pytest.raises(RequestError) as exc_info:
        await agent.prompt(
            prompt=[text_block("hello")],
            session_id=response.session_id,
        )

    assert exc_info.value.code == -32603
    assert exc_info.value.data == {
        "details": "QwenPaw runtime failed",
    }
    assert "secret-token" not in str(conn.updates)


async def test_cancel_stops_active_prompt(monkeypatch):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    class _BlockingWorkspace:
        async def stream_query(self, request):  # noqa: ANN001
            del request
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            yield

    agent = QwenPawACPAgent(
        agent_id="default",
        runtime_provider=_config(),
    )
    monkeypatch.setattr(agent, "_require_mcp", AsyncMock())
    agent.on_connect(_FakeConn())

    async def _fake_workspace():
        return _BlockingWorkspace()

    monkeypatch.setattr(agent, "_ensure_workspace", _fake_workspace)
    response = await agent.new_session(cwd="/task")
    prompt_task = asyncio.create_task(
        agent.prompt(
            prompt=[text_block("hello")],
            session_id=response.session_id,
        ),
    )
    await asyncio.wait_for(started.wait(), timeout=1)

    await agent.cancel(session_id=response.session_id)
    result = await asyncio.wait_for(prompt_task, timeout=1)

    assert cancelled.is_set()
    assert result.stop_reason == "cancelled"


@pytest.mark.parametrize(f"protocol", [f"chat", f"responses", f"anthropic"])
def test_acp_protocol_and_overrides_are_private(protocol):
    config = OpenAIRuntimeProviderConfig(
        base_url=f"https://custom.example/v1",
        api_key=f"test",
        model=f"deployment",
        protocol=protocol,
        max_output_tokens=128,
        model_overrides={
            f"template_id": f"openai/gpt-5.6",
            f"supports_image": False,
            f"generate_kwargs": {f"temperature": 0.2},
        },
    )
    first = config.build_provider()
    second = config.build_provider()
    assert first.wire_protocol == protocol
    assert first.resolve_model_info(f"deployment").supports_image is False
    assert config.model_overrides[f"generate_kwargs"] == {f"temperature": 0.2}
    first.models[0].generate_kwargs[f"temperature"] = 0.9
    assert second.models[0].generate_kwargs[f"temperature"] == 0.2


@pytest.mark.parametrize(f"failure", [RuntimeError, asyncio.CancelledError])
async def test_failed_workspace_start_cleans_up(
    monkeypatch,
    tmp_path,
    failure,
):
    """Failed startup must not leave partially started services."""
    from unittest.mock import AsyncMock, Mock
    from qwenpaw.app.workspace import workspace as workspace_module

    workspace = SimpleNamespace(
        agent_id="default",
        workspace_dir=tmp_path,
        bootstrap_plugins=Mock(),
        set_app_services=Mock(),
        start=AsyncMock(side_effect=failure(f"Startup stopped")),
        stop=AsyncMock(),
    )
    monkeypatch.setattr(
        workspace_module,
        f"Workspace",
        Mock(return_value=workspace),
    )
    agent = QwenPawACPAgent(agent_id=f"default", workspace_dir=tmp_path)
    with pytest.raises(failure):
        await agent._ensure_workspace()
    bootstrap = workspace.bootstrap_plugins.call_args.kwargs
    names = [spec.name for spec in bootstrap["builtin_command_specs"]]
    assert {"tools", "tool-bg", "tool-cancel"} <= set(names)
    assert bootstrap["builtin_hook_clses"]
    workspace.stop.assert_awaited_once_with(final=True)
    assert agent._workspace is None
    assert not agent._workspace_ready
    await agent._shutdown_workspace()


async def test_ephemeral_provider_probe_never_persists_and_reinstalls(
    isolated_secret_dir,
    monkeypatch,
):
    """Probing runtime-openai must update memory only and allow reinstall."""
    agent = QwenPawACPAgent(
        agent_id=f"default",
        runtime_provider=_config(),
    )
    await agent._install_runtime_provider()
    manager = ProviderManager.get_instance()

    async def fake_probe(candidate, model_id, image_only=False):
        del candidate, model_id, image_only
        return ProbeResult(
            supports_image=False,
            supports_video=None,
            image_message=f"no image",
            video_message=f"skipped",
        )

    monkeypatch.setattr(
        manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID).__class__,
        f"probe_model_multimodal",
        fake_probe,
    )

    result = await manager.probe_model_multimodal(
        RUNTIME_OPENAI_PROVIDER_ID,
        f"policy",
        image_only=True,
    )
    assert result[f"supports_image"] is False

    updated = manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID)
    assert updated is not None
    assert updated.models[0].supports_image is False
    persisted_file = manager.custom_path / f"{RUNTIME_OPENAI_PROVIDER_ID}.json"
    assert not persisted_file.exists()

    await manager.save_provider_config_async(RUNTIME_OPENAI_PROVIDER_ID)
    manager._save_provider(updated)
    assert not persisted_file.exists()

    stored_text = f"\n".join(
        path.read_text(encoding=f"utf-8")
        for path in isolated_secret_dir.rglob(f"*")
        if path.is_file()
    )
    assert f"execution-secret" not in stored_text

    # Unregister must still succeed even though probing rebuilt the provider.
    agent._remove_runtime_provider()
    assert manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID) is None

    # Re-installing must not raise "already exists".
    await agent._install_runtime_provider()
    assert manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID) is not None
    agent._remove_runtime_provider()


@pytest.mark.parametrize(f"use_async", [True, False])
async def test_disable_ephemeral_provider_preserves_saved_default(use_async):
    """Disabling the ACP override must not remove the saved chat model."""
    manager = ProviderManager.get_instance()
    saved = ModelSlotConfig(provider_id=f"openai", model=f"gpt-4o")
    manager.save_active_model(saved)
    manager.active_model = saved
    agent = QwenPawACPAgent(agent_id=f"default", runtime_provider=_config())
    await agent._install_runtime_provider()

    provider_id = RUNTIME_OPENAI_PROVIDER_ID
    config = {f"enabled": False}
    if use_async:
        assert await manager.update_provider_async(provider_id, config)
    else:
        assert manager.update_provider(provider_id, config)
    assert manager.active_model is None
    assert manager.load_active_model() == saved

    agent._remove_runtime_provider()
    assert manager.active_model == saved
    assert manager.load_active_model() == saved


async def test_ephemeral_probe_does_not_revert_sync_update(monkeypatch):
    """A sync update during a probe must win within the same ACP session."""
    agent = QwenPawACPAgent(agent_id=f"default", runtime_provider=_config())
    await agent._install_runtime_provider()
    manager = ProviderManager.get_instance()
    provider_id = RUNTIME_OPENAI_PROVIDER_ID
    assert await manager.update_provider_async(
        provider_id,
        {f"generate_kwargs": {f"temperature": 0.3}},
    )
    provider = manager.get_provider(provider_id)
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def slow_probe(candidate, model_id, image_only=False):
        del model_id, image_only
        assert candidate.generate_kwargs[f"temperature"] == 0.3
        probe_started.set()
        await release_probe.wait()
        return ProbeResult(
            supports_image=False,
            supports_video=None,
            image_message=f"no image",
            video_message=f"skipped",
        )

    monkeypatch.setattr(type(provider), f"probe_model_multimodal", slow_probe)
    task = asyncio.create_task(
        manager.probe_model_multimodal(
            provider_id,
            f"policy",
            image_only=True,
        ),
    )
    try:
        await asyncio.wait_for(probe_started.wait(), timeout=2.0)
        assert manager.update_provider(
            provider_id,
            {f"generate_kwargs": {f"temperature": 0.5}},
        )
        revision = manager._provider_revision(provider_id)
    finally:
        release_probe.set()
        await asyncio.wait_for(task, timeout=2.0)

    live = manager.get_provider(provider_id)
    assert live.generate_kwargs[f"temperature"] == 0.5
    assert live.models[0].supports_image is None
    assert manager._provider_revision(provider_id) == revision
    agent._remove_runtime_provider()


async def test_ephemeral_probe_after_unregister_does_not_resurrect_provider(
    isolated_secret_dir,
    monkeypatch,
):
    """A probe finishing after unregister must not re-add stale credentials."""
    del isolated_secret_dir
    agent = QwenPawACPAgent(
        agent_id=f"default",
        runtime_provider=_config(),
    )
    await agent._install_runtime_provider()
    manager = ProviderManager.get_instance()

    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def slow_probe(candidate, model_id, image_only=False):
        del candidate, model_id, image_only
        probe_started.set()
        await release_probe.wait()
        return ProbeResult(
            supports_image=False,
            supports_video=None,
            image_message=f"no image",
            video_message=f"skipped",
        )

    monkeypatch.setattr(
        manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID).__class__,
        f"probe_model_multimodal",
        slow_probe,
    )

    probe_task = asyncio.create_task(
        manager.probe_model_multimodal(
            RUNTIME_OPENAI_PROVIDER_ID,
            f"policy",
            image_only=True,
        ),
    )
    await asyncio.wait_for(probe_started.wait(), timeout=2.0)

    agent._remove_runtime_provider()
    assert manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID) is None

    release_probe.set()
    await asyncio.wait_for(probe_task, timeout=2.0)

    # Stale probe must not resurrect the unregistered provider.
    assert manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID) is None


async def test_ephemeral_probe_from_old_session_does_not_overwrite_reinstall(
    isolated_secret_dir,
    monkeypatch,
):
    """A stale probe must not overwrite a newly installed runtime provider."""
    del isolated_secret_dir
    first_agent = QwenPawACPAgent(
        agent_id=f"default",
        runtime_provider=_config(),
    )
    await first_agent._install_runtime_provider()
    manager = ProviderManager.get_instance()

    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def slow_probe(candidate, model_id, image_only=False):
        del candidate, model_id, image_only
        probe_started.set()
        await release_probe.wait()
        return ProbeResult(
            supports_image=False,
            supports_video=None,
            image_message=f"no image",
            video_message=f"skipped",
        )

    monkeypatch.setattr(
        manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID).__class__,
        f"probe_model_multimodal",
        slow_probe,
    )

    probe_task = asyncio.create_task(
        manager.probe_model_multimodal(
            RUNTIME_OPENAI_PROVIDER_ID,
            f"policy",
            image_only=True,
        ),
    )
    await asyncio.wait_for(probe_started.wait(), timeout=2.0)

    first_agent._remove_runtime_provider()
    second_cfg = OpenAIRuntimeProviderConfig(
        base_url=f"https://replacement.example.test/v1",
        api_key=f"replacement-secret",
        model=f"policy",
    )
    second_agent = QwenPawACPAgent(
        agent_id=f"default",
        runtime_provider=second_cfg,
    )
    await second_agent._install_runtime_provider()
    replacement_session = manager.get_provider(
        RUNTIME_OPENAI_PROVIDER_ID,
    )._request_session

    release_probe.set()
    await asyncio.wait_for(probe_task, timeout=2.0)

    live = manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID)
    assert live is not None
    assert live._request_session == replacement_session
    assert live.api_key == f"replacement-secret"
    assert live.models[0].supports_image is None
    second_agent._remove_runtime_provider()


async def test_ephemeral_unregister_during_snapshot_rebuild_does_not_resurrect(
    isolated_secret_dir,
    monkeypatch,
):
    """Unregistering while snapshot rebuild runs in a thread must win."""
    del isolated_secret_dir
    agent = QwenPawACPAgent(
        agent_id=f"default",
        runtime_provider=_config(),
    )
    await agent._install_runtime_provider()
    manager = ProviderManager.get_instance()
    live_provider = manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID)
    assert live_provider is not None

    stale_snapshot = live_provider.configuration_snapshot()
    stale_snapshot.models[0].supports_image = False

    rebuild_started = threading.Event()
    release_rebuild = threading.Event()
    provider_cls = stale_snapshot.__class__
    original_snapshot = provider_cls.configuration_snapshot

    def blocking_snapshot(self):
        if self is stale_snapshot:
            rebuild_started.set()
            release_rebuild.wait(timeout=5.0)
        return original_snapshot(self)

    monkeypatch.setattr(
        provider_cls,
        f"configuration_snapshot",
        blocking_snapshot,
    )

    commit_task = asyncio.create_task(
        manager._commit_ephemeral_provider_snapshot(
            RUNTIME_OPENAI_PROVIDER_ID,
            stale_snapshot,
        ),
    )
    while not rebuild_started.is_set():
        await asyncio.sleep(0.01)

    agent._remove_runtime_provider()
    assert manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID) is None

    release_rebuild.set()
    installed = await asyncio.wait_for(commit_task, timeout=2.0)

    assert installed is False
    assert manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID) is None


async def test_ephemeral_reinstall_during_snapshot_rebuild_does_not_overwrite(
    isolated_secret_dir,
    monkeypatch,
):
    """Reinstalling a new session during rebuild must not be clobbered."""
    del isolated_secret_dir
    first_agent = QwenPawACPAgent(
        agent_id=f"default",
        runtime_provider=_config(),
    )
    await first_agent._install_runtime_provider()
    manager = ProviderManager.get_instance()
    old_provider = manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID)
    assert old_provider is not None

    stale_snapshot = old_provider.configuration_snapshot()
    stale_snapshot.models[0].supports_image = False

    rebuild_started = threading.Event()
    release_rebuild = threading.Event()
    provider_cls = stale_snapshot.__class__
    original_snapshot = provider_cls.configuration_snapshot

    def blocking_snapshot(self):
        if self is stale_snapshot:
            rebuild_started.set()
            release_rebuild.wait(timeout=5.0)
        return original_snapshot(self)

    monkeypatch.setattr(
        provider_cls,
        f"configuration_snapshot",
        blocking_snapshot,
    )

    commit_task = asyncio.create_task(
        manager._commit_ephemeral_provider_snapshot(
            RUNTIME_OPENAI_PROVIDER_ID,
            stale_snapshot,
        ),
    )
    while not rebuild_started.is_set():
        await asyncio.sleep(0.01)

    first_agent._remove_runtime_provider()
    second_cfg = OpenAIRuntimeProviderConfig(
        base_url=f"https://replacement.example.test/v1",
        api_key=f"replacement-secret",
        model=f"policy",
    )
    second_agent = QwenPawACPAgent(
        agent_id=f"default",
        runtime_provider=second_cfg,
    )
    await second_agent._install_runtime_provider()
    replacement_session = manager.get_provider(
        RUNTIME_OPENAI_PROVIDER_ID,
    )._request_session

    release_rebuild.set()
    installed = await asyncio.wait_for(commit_task, timeout=2.0)

    assert installed is False
    live = manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID)
    assert live is not None
    assert live._request_session == replacement_session
    assert live.api_key == f"replacement-secret"
    assert live.models[0].supports_image is None
    second_agent._remove_runtime_provider()


async def test_ephemeral_provider_update_async_stays_in_memory_and_unregisters(
    isolated_secret_dir,
):
    """Updating runtime-openai config must never persist or break removal."""
    agent = QwenPawACPAgent(
        agent_id=f"default",
        runtime_provider=_config(),
    )
    await agent._install_runtime_provider()
    manager = ProviderManager.get_instance()
    persisted_file = manager.custom_path / f"{RUNTIME_OPENAI_PROVIDER_ID}.json"

    updated_ok = await manager.update_provider_async(
        RUNTIME_OPENAI_PROVIDER_ID,
        {f"generate_kwargs": {f"temperature": 0.3}},
    )
    assert updated_ok is True
    live = manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID)
    assert live is not None
    assert live.generate_kwargs[f"temperature"] == 0.3
    assert not persisted_file.exists()

    # Sync update_provider must also stay in memory and keep session ownership.
    sync_ok = manager.update_provider(
        RUNTIME_OPENAI_PROVIDER_ID,
        {f"generate_kwargs": {f"temperature": 0.5}},
    )
    assert sync_ok is True
    live_sync = manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID)
    assert live_sync is not None
    assert live_sync.generate_kwargs[f"temperature"] == 0.5
    assert not persisted_file.exists()

    # Direct low-level snapshot save must also be a no-op for ephemeral IDs.
    manager._save_provider_snapshot(RUNTIME_OPENAI_PROVIDER_ID, live_sync)
    assert not persisted_file.exists()

    stored_text = f"\n".join(
        path.read_text(encoding=f"utf-8")
        for path in isolated_secret_dir.rglob(f"*")
        if path.is_file()
    )
    assert f"execution-secret" not in stored_text

    # Unregister must succeed cleanly and allow re-installation.
    agent._remove_runtime_provider()
    assert manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID) is None
    assert not persisted_file.exists()

    await agent._install_runtime_provider()
    assert manager.get_provider(RUNTIME_OPENAI_PROVIDER_ID) is not None
    agent._remove_runtime_provider()
