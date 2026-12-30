# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Real workspace service lifecycle against a loopback Scope fault server.

Only the production memory descriptor runs; unrelated workspace services and
the live PowerContext service are outside this controlled lifecycle check.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from agentscope.message import ToolResultState
from fastapi import FastAPI

from plugins.memory.powercontext.backend.client import PowerContextMemoryClient
from plugins.memory.powercontext.backend.config import PowerContextMemoryConfig
from qwenpaw.app.multi_agent_manager import MultiAgentManager
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.config.config import AgentProfileConfig
from qwenpaw.memory import BaseMemoryManager, MemoryBackendRegistry
from qwenpaw.plugins.api import PluginApi
from qwenpaw.plugins.registry import PluginRegistry

# pylint: disable-next=unused-import
from .test_scope_recovery import fault_server  # noqa: F401
from .test_scope_recovery import make_manager, message, wait_until


def test_registration_rejects_host_without_reload_support(
    register_plugin_contract,
    monkeypatch,
):
    # Pre-release hosts can satisfy the numeric version check before they
    # implement the reload contract.
    monkeypatch.delattr(BaseMemoryManager, "can_reuse_on_reload")
    api = Mock()
    with pytest.raises(RuntimeError, match="can_reuse_on_reload"):
        register_plugin_contract.register(api)
    api.register_memory_backend.assert_not_called()
    api.register_http_router.assert_not_called()


def test_backend_registration_without_http_app(
    register_plugin_contract,
    monkeypatch,
):
    memory_registry = MemoryBackendRegistry()
    monkeypatch.setattr("qwenpaw.memory.memory_registry", memory_registry)
    api = PluginApi("memory-powercontext", config={})
    api.set_registry(PluginRegistry())
    register_plugin_contract.register(api)
    assert memory_registry.get("powercontext") is not None


async def test_console_reports_only_the_selected_agents_last_prepare(
    register_plugin_contract,
    tmp_path,
    scope_server,
):
    app = FastAPI()
    registry = PluginRegistry()
    registry.set_plugin_http_app(app)
    api = PluginApi("memory-powercontext", config={})
    api.set_registry(registry)
    register_plugin_contract.register(api)
    scope_server.healthy.set()
    manager = make_manager(tmp_path, scope_server, token="private-token")
    workspace = SimpleNamespace(memory_manager=manager)
    agents = {"scope-recovery-test": workspace}
    app.state.multi_agent_manager = SimpleNamespace(
        get_loaded_agent=agents.get,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://console",
    ) as browser:

        async def status(agent="scope-recovery-test"):
            response = await browser.get(
                "/api/powercontext/prepare-status",
                headers={"X-Agent-Id": agent},
            )
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            return response.json()

        try:
            await manager.start()
            assert await status() == {"status": "not_run"}
            scope_server.prepare_failure = 422
            assert await manager.auto_memory_search([message()]) is None
            assert await status() == {"status": "invalid_request"}
            assert await status("not-loaded") == {"status": "unavailable"}
            assert len(scope_server.operations) == 1
            scope_server.prepare_failure = 503
            await manager.prepare_context("private query")
            assert await status() == {"status": "unavailable"}
            scope_server.prepare_failure = None
            await manager.prepare_context("private query")
            assert await status() == {"status": "ready"}
            assert len(scope_server.operations) == 3
        finally:
            await manager.close()


@pytest.fixture
async def workspaces(tmp_path, scope_server):
    created = []

    def create():
        workspace = Workspace("scope-reload-test", str(tmp_path))
        workspace._config = AgentProfileConfig(
            id=workspace.agent_id,
            name="Scope reload test",
        )
        workspace.config.running.memory_manager_backend = "powercontext"
        workspace.config.running.memory_backend_configs = {
            "powercontext": PowerContextMemoryConfig(
                base_url=scope_server.url,
                scope_id=scope_server.scope_id,
                timeout=1,
            ).model_dump(),
        }
        manager = workspace._service_manager
        manager.descriptors = {
            "memory_manager": manager.descriptors["memory_manager"],
        }
        created.append(workspace)
        return workspace

    try:
        yield create
    finally:
        scope_server.release_lookup.set()
        for workspace in reversed(created):
            await workspace._service_manager.stop_all(
                final=True,
                preserve_reused=True,
            )


async def reload_memory(old, new):
    reusable = old._service_manager.get_reusable_services()
    await new.set_reusable_components(reusable)
    await new._service_manager.start_all()
    MultiAgentManager._mark_rejected_reusable_services_for_cleanup(
        old,
        new,
        reusable,
    )
    await old._service_manager.stop_all(final=False)


async def assert_memory_available(manager):
    assert len(manager.list_memory_tools()) == 10
    assert manager.get_auto_memory_interval() == 1
    assert (
        await manager.memory_search("scope reload")
    ).state == ToolResultState.SUCCESS
    assert (
        await manager.memory_remember("fact", "scope reload")
    ).state == ToolResultState.SUCCESS


@pytest.mark.parametrize("status", [403, 404])
async def test_reload_recovers_terminal_binding_with_unchanged_config(
    workspaces,
    scope_server,
    status,
):
    scope_server.failure = status
    old = workspaces()
    await old._service_manager.start_all()
    failed_manager = old.memory_manager
    assert not failed_manager.list_memory_tools()
    assert failed_manager.get_auto_memory_interval() == 0
    error = await failed_manager.memory_search("scope reload")
    assert error.state == ToolResultState.ERROR
    assert f"HTTP {status}" in error.content[0].text

    scope_server.healthy.set()
    await asyncio.sleep(0.1)
    assert len(scope_server.lookups) == 1
    assert not scope_server.operations

    new = workspaces()
    await reload_memory(old, new)

    assert new.memory_manager is not failed_manager
    assert len(scope_server.lookups) == 2
    await assert_memory_available(new.memory_manager)


async def test_reload_reuses_healthy_binding(workspaces, scope_server):
    scope_server.healthy.set()
    old = workspaces()
    await old._service_manager.start_all()
    healthy_manager = old.memory_manager

    new = workspaces()
    await reload_memory(old, new)

    assert new.memory_manager is healthy_manager
    assert len(scope_server.lookups) == 1
    await assert_memory_available(new.memory_manager)


async def test_reload_preserves_inflight_transient_recovery(
    workspaces,
    scope_server,
):
    old = workspaces()
    await old._service_manager.start_all()
    recovering_manager = old.memory_manager
    scope_server.hold_lookup.set()
    await wait_until(scope_server.lookup_entered.is_set)
    assert len(scope_server.lookups) == 2

    new = workspaces()
    await reload_memory(old, new)

    assert new.memory_manager is recovering_manager
    assert not new.memory_manager.list_memory_tools()
    assert len(scope_server.lookups) == 2
    scope_server.healthy.set()
    scope_server.release_lookup.set()
    await wait_until(new.memory_manager.list_memory_tools)
    assert len(scope_server.lookups) == 2
    await assert_memory_available(new.memory_manager)


async def test_reload_replaces_terminal_retry_while_client_cleanup_waits(
    workspaces,
    scope_server,
    monkeypatch,
):
    old = workspaces()
    await old._service_manager.start_all()
    failed_manager = old.memory_manager
    closing = asyncio.Event()
    release_close = asyncio.Event()
    close_client = PowerContextMemoryClient.close

    async def pause_first_close(client):
        if not closing.is_set():
            closing.set()
            await release_close.wait()
        await close_client(client)

    monkeypatch.setattr(PowerContextMemoryClient, "close", pause_first_close)
    scope_server.failure = 403
    try:
        await asyncio.wait_for(closing.wait(), timeout=2)
        assert len(scope_server.lookups) == 2
        assert not failed_manager.list_memory_tools()
        scope_server.healthy.set()

        new = workspaces()
        reusable = old._service_manager.get_reusable_services()
        await new.set_reusable_components(reusable)
        await new._service_manager.start_all()

        assert new.memory_manager is not failed_manager
        assert len(scope_server.lookups) == 3
        release_close.set()
        MultiAgentManager._mark_rejected_reusable_services_for_cleanup(
            old,
            new,
            reusable,
        )
        await old._service_manager.stop_all(final=False)
        await assert_memory_available(new.memory_manager)
    finally:
        release_close.set()
