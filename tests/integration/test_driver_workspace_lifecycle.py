# -*- coding: utf-8 -*-
# Imported pytest fixtures are explicit re-exports for fixture discovery.
# pylint: disable=redefined-outer-name
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from qwenpaw.app.driver_runtime_service import LazyDriverService
from qwenpaw.app.mcp.config_service import MCPConfigService
from qwenpaw.app.mcp.schemas import (
    MCPAccessPolicy,
    MCPClientCreateRequest,
    MCPClientUpdateRequest,
)
from qwenpaw.app.workspace import Workspace
from qwenpaw.drivers.contracts import DriverCard
from qwenpaw.drivers.storage import card_path, dump_card
from tests.integration.driver_mcp_fakes import (
    FakeStdIOClient,
    mcp_runtime_host as _mcp_runtime_host,
    patch_mcp_runtime_clients,
)

mcp_runtime_host = _mcp_runtime_host


def _mcp_card(name: str) -> DriverCard:
    return DriverCard(
        name=name,
        protocol="mcp",
        endpoint={"transport": "stdio", "command": "fake-mcp"},
    )


async def _start_driver_service(workspace: Workspace, host):
    # pylint: disable=protected-access
    host._workspaces[workspace.agent_id] = workspace
    descriptor = workspace._service_manager.descriptors["driver_manager"]
    await workspace._service_manager._start_service(descriptor)
    host.test_driver_managers.append(workspace.driver_manager)
    return workspace.driver_manager


async def _active_driver_names(manager) -> list[str]:
    infos = await manager.list_drivers()
    return [info.name for info in infos if info.status == "active"]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.p1
async def test_driver_manager_uses_per_workspace_storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    workspace_one = Workspace("agent-one", str(tmp_path / "one"))
    workspace_two = Workspace("agent-two", str(tmp_path / "two"))
    dump_card(
        _mcp_card("driver-one"),
        card_path(
            workspace_one.workspace_dir / "drivers",
            "driver-one",
            protocol="mcp",
        ),
    )
    dump_card(
        _mcp_card("driver-two"),
        card_path(
            workspace_two.workspace_dir / "drivers",
            "driver-two",
            protocol="mcp",
        ),
    )

    manager_one = await _start_driver_service(workspace_one, mcp_runtime_host)
    manager_two = await _start_driver_service(workspace_two, mcp_runtime_host)

    assert await _active_driver_names(manager_one) == ["driver-one"]
    assert await _active_driver_names(manager_two) == ["driver-two"]


@pytest.fixture
async def echo_service(
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
):
    # pylint: disable=protected-access
    patch_mcp_runtime_clients(monkeypatch)
    workspace = mcp_runtime_host._workspaces["test"]
    runtime = LazyDriverService(workspace)
    workspace._service_manager.services["driver_manager"] = runtime
    mcp_runtime_host.test_driver_managers.append(runtime)
    await runtime.start()
    service = MCPConfigService(workspace)
    await service.create_client(
        "echo",
        MCPClientCreateRequest(name="echo", command="fake-mcp"),
    )
    await asyncio.gather(*service._driver_config._reload_tasks)
    await runtime.watcher.stop()
    return workspace, runtime, service


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.p1
@pytest.mark.parametrize("error", [TimeoutError, RuntimeError])
async def test_published_replacement_survives_old_cleanup_failure(
    echo_service,
    monkeypatch: pytest.MonkeyPatch,
    error,
) -> None:
    # pylint: disable=protected-access
    workspace, runtime, service = echo_service
    manager = runtime.manager
    old = manager._handlers["echo"]
    shutdown = old.shutdown

    async def fail_once():
        monkeypatch.setattr(old, "shutdown", shutdown)
        raise error("retired handler cleanup failed")

    monkeypatch.setattr(old, "shutdown", fail_once)
    await service.update_client(
        "echo",
        MCPClientUpdateRequest(command="replacement"),
    )
    await asyncio.gather(*service._driver_config._reload_tasks)
    assert manager._handlers["echo"] is not old
    assert manager._failed_cleanup == {old}
    assert workspace.driver_connections == {}
    (info,) = await service.list_clients()
    assert (info.connection_status, info.connection_error) == ("active", None)
    assert {tool.name for tool in await service.list_tools("echo")} == {
        "echo",
        "get_secret_status",
    }
    with pytest.raises(RuntimeError, match="cleanup has not stopped"):
        await manager.reload_driver("echo")
    await runtime.close_driver("echo")
    assert not manager._failed_cleanup


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.p1
async def test_failed_handshake_is_visible_with_old_handler_still_active(
    echo_service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pylint: disable=protected-access
    workspace, runtime, service = echo_service
    watcher = runtime.watcher
    await watcher._check_once()
    old = runtime.manager._handlers["echo"]
    monkeypatch.setattr(
        FakeStdIOClient,
        "connect",
        AsyncMock(side_effect=TimeoutError("handshake")),
    )
    await service.reconnect("echo")
    await asyncio.gather(*service._driver_config._reload_tasks)
    assert runtime.manager._handlers["echo"] is old
    (info,) = await service.list_clients()
    assert (info.connection_status, info.connection_error) == (
        "failed",
        "timeout",
    )
    with pytest.raises(HTTPException) as caught:
        await service.list_tools("echo")
    assert caught.value.status_code == 503

    failed = workspace.driver_connections["echo"]
    await service.update_policy("echo", MCPAccessPolicy(default_effect="deny"))
    assert await watcher._snapshot() != watcher._last_snapshot
    await watcher._check_once()
    assert workspace.driver_connections.get("echo") is failed
    assert runtime.manager._handlers["echo"] is old
    assert len(FakeStdIOClient.instances) == 2
    with pytest.raises(HTTPException) as after_policy:
        await service.list_tools("echo")
    assert after_policy.value.detail == caught.value.detail


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.p1
@pytest.mark.parametrize("stage", ["initial", "recheck"])
async def test_watcher_disables_after_reconnect_finishes_during_read(
    echo_service,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    # pylint: disable=protected-access
    workspace, runtime, service = echo_service
    watcher = runtime.watcher
    await watcher._check_once()
    old = runtime.manager._handlers["echo"]
    shutdown = old.shutdown
    closing = asyncio.Event()
    release = asyncio.Event()

    async def slow_shutdown():
        closing.set()
        await release.wait()
        await shutdown()

    monkeypatch.setattr(old, "shutdown", slow_shutdown)
    await service.reconnect("echo")
    try:
        await asyncio.wait_for(closing.wait(), 5)
        attempt = workspace.driver_connections["echo"]
        assert runtime.manager._handlers["echo"] is not old
        card = await service.load_card("echo")
        card.enabled = False
        await runtime.card_store.save(card)
        target, method = (
            (runtime, "_load")
            if stage == "initial"
            else (runtime.card_store, "load")
        )
        load = getattr(target, method)

        async def finish_during_read(*args, **kwargs):
            result = await load(*args, **kwargs)
            release.set()
            await asyncio.wait_for(attempt.finished.wait(), 5)
            return result

        monkeypatch.setattr(target, method, finish_during_read)
        await watcher._check_once()
        assert release.is_set()
    finally:
        release.set()
        await asyncio.gather(*service._driver_config._reload_tasks)
    assert workspace.driver_connections == {}
    assert not runtime.is_driver_active("echo")
    assert len(FakeStdIOClient.instances) == 2
    assert not any(c.is_connected for c in FakeStdIOClient.instances)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.p1
@pytest.mark.parametrize("reenabled", [False, True])
async def test_api_disable_rechecks_skipped_watcher_close(
    monkeypatch: pytest.MonkeyPatch,
    echo_service,
    reenabled: bool,
) -> None:
    # pylint: disable=protected-access
    workspace, runtime, service = echo_service
    watcher = runtime.watcher
    await watcher._check_once()
    (transport,) = FakeStdIOClient.instances
    close = AsyncMock(wraps=runtime.manager.close_driver)
    monkeypatch.setattr(runtime.manager, "close_driver", close)
    config = service._driver_config
    reload_driver = config.reload_driver_best_effort
    load = runtime.card_store.load
    reconcile = runtime._reconcile_watcher
    reading = asyncio.Event()
    waiting = asyncio.Event()

    async def load_during_disable(*args, **kwargs):
        if not reading.is_set():
            reading.set()
            await asyncio.wait_for(waiting.wait(), 5)
            if reenabled:
                # Simulate an external edit while the API is waiting.
                latest = await service.load_card("echo")
                latest.enabled = True
                await runtime.card_store.save(latest)
        return await load(*args, **kwargs)

    async def signal_api_refresh():
        await reconcile()
        if "echo" in workspace.driver_connections and reading.is_set():
            waiting.set()

    async def reload_after_watcher_starts(name):
        # The disabled card is on disk, but the API has no attempt yet.
        tick = asyncio.create_task(watcher._check_once())
        try:
            await asyncio.wait_for(reading.wait(), 5)
            await reload_driver(name)
            await tick
        finally:
            tick.cancel()
            await asyncio.gather(tick, return_exceptions=True)

    monkeypatch.setattr(runtime.card_store, "load", load_during_disable)
    monkeypatch.setattr(runtime, "_reconcile_watcher", signal_api_refresh)
    monkeypatch.setattr(
        config,
        "reload_driver_best_effort",
        reload_after_watcher_starts,
    )
    await service.toggle_client("echo")
    await asyncio.gather(*config._reload_tasks)
    assert waiting.is_set()
    if reenabled:
        close.assert_not_awaited()
    else:
        close.assert_awaited_once_with("echo")
    assert runtime.is_driver_active("echo") is reenabled
    assert transport.is_connected is reenabled
    assert workspace.driver_connections == {}
    await watcher._check_once()
    assert close.await_count == (0 if reenabled else 1)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.p1
@pytest.mark.parametrize("stage", ["loading", "connecting", "active"])
async def test_reenable_during_disabled_card_read(
    monkeypatch: pytest.MonkeyPatch,
    echo_service,
    stage: str,
) -> None:
    # pylint: disable=protected-access
    workspace, runtime, service = echo_service
    disabled_read = asyncio.Event()
    resume_disable = asyncio.Event()
    new_ready = asyncio.Event()
    resume_enable = asyncio.Event()
    original_load = runtime._load

    async def load(name):
        card = await original_load(name)
        if not card.enabled:
            disabled_read.set()
            await resume_disable.wait()
        elif stage == "loading":
            new_ready.set()
            await resume_enable.wait()
        return card

    async def connect(client, **_kwargs):
        if stage == "connecting":
            new_ready.set()
            await resume_enable.wait()
        client.is_connected = True

    monkeypatch.setattr(runtime, "_load", load)
    monkeypatch.setattr(FakeStdIOClient, "connect", connect)
    try:
        await service.toggle_client("echo")
        await asyncio.wait_for(disabled_read.wait(), 5)
        old = workspace.driver_connections["echo"]
        await service.toggle_client("echo")
        new = workspace.driver_connections["echo"]
        ready = new.finished if stage == "active" else new_ready
        await asyncio.wait_for(ready.wait(), 5)
        resume_disable.set()
        await asyncio.wait_for(old.finished.wait(), 5)
        if stage != "active":
            assert workspace.driver_connections.get("echo") is new
            assert not new.finished.is_set()
            (info,) = await service.list_clients()
            assert info.connection_status == "connecting"
    finally:
        resume_disable.set()
        resume_enable.set()
        await asyncio.gather(*service._driver_config._reload_tasks)

    (info,) = await service.list_clients()
    assert (info.enabled, info.connection_status, info.connection_error) == (
        True,
        "active",
        None,
    )
    assert [c.is_connected for c in FakeStdIOClient.instances] == [False, True]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.p1
async def test_stale_watcher_disable_after_completed_reload(
    echo_service,
) -> None:
    # pylint: disable=protected-access
    workspace, runtime, service = echo_service
    card = await service.load_card("echo")
    card.enabled = False
    await runtime.card_store.save(card)
    stale = await runtime._load("echo")
    assert workspace.driver_connections == {}

    await service.toggle_client("echo")
    await asyncio.gather(*service._driver_config._reload_tasks)
    assert workspace.driver_connections == {}
    assert runtime.is_driver_active("echo")

    await runtime._refresh(stale)
    assert runtime.is_driver_active("echo")
    assert [c.is_connected for c in FakeStdIOClient.instances] == [False, True]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.p1
@pytest.mark.parametrize("delay_reload", [False, True])
async def test_reenable_during_mcp_shutdown(
    monkeypatch: pytest.MonkeyPatch,
    echo_service,
    delay_reload: bool,
) -> None:
    # pylint: disable=protected-access
    workspace, runtime, service = echo_service
    closing = asyncio.Event()
    release_close = asyncio.Event()
    loading = asyncio.Event()
    release_load = asyncio.Event()
    original_load = runtime._load
    watcher = None

    async def close(client, **_kwargs):
        closing.set()
        await release_close.wait()
        client.is_connected = False

    async def load(name):
        card = await original_load(name)
        loading.set()
        if delay_reload:
            await release_load.wait()
        return card

    monkeypatch.setattr(FakeStdIOClient, "close", close)
    try:
        await service.toggle_client("echo")
        await asyncio.wait_for(closing.wait(), 5)
        old = workspace.driver_connections["echo"]
        monkeypatch.setattr(runtime, "_load", load)
        await service.toggle_client("echo")
        new = workspace.driver_connections["echo"]
        await asyncio.wait_for(loading.wait(), 5)
        if not delay_reload:
            # The watcher observes the same enable before shutdown finishes.
            loading.clear()
            watcher = asyncio.create_task(runtime.refresh_driver("echo"))
            await asyncio.wait_for(loading.wait(), 5)
            assert not new.finished.is_set()
        release_close.set()
        await asyncio.wait_for(old.finished.wait(), 5)
        if delay_reload:
            assert workspace.driver_connections.get("echo") is new
            (info,) = await service.list_clients()
            assert info.connection_status == "connecting"
    finally:
        release_load.set()
        release_close.set()
        await asyncio.gather(*service._driver_config._reload_tasks)
        if watcher is not None:
            await watcher

    (info,) = await service.list_clients()
    assert (info.connection_status, info.connection_error) == ("active", None)
    assert len(FakeStdIOClient.instances) == 2
