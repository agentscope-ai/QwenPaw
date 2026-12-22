# -*- coding: utf-8 -*-
"""Console MCP connection lifecycle and error reporting."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from qwenpaw.app import driver_config_service
from qwenpaw.app.driver_connection import connection_error_code
from qwenpaw.app.driver_runtime_service import LazyDriverService
from qwenpaw.app.mcp.config_service import MCPConfigService
from qwenpaw.drivers.contracts import DriverCard
from qwenpaw.drivers.credentials.store import AsyncCredentialStore
from qwenpaw.drivers.manager import DriverManager


@pytest.fixture
async def workspace(tmp_path):
    manager = DriverManager(
        tmp_path / "drivers",
        AsyncCredentialStore(tmp_path / "credentials.yaml"),
    )
    await manager.card_store.save(
        DriverCard(
            name="GitHub",
            protocol="mcp",
            endpoint={"transport": "stdio", "command": "example"},
        ),
    )
    return SimpleNamespace(
        workspace_dir=tmp_path,
        driver_manager=manager,
        driver_connections={},
    )


async def test_connection_failure_and_manual_retry(workspace):
    manager = workspace.driver_manager
    gate = asyncio.Event()
    request = httpx.Request("GET", "https://example.org/?key=secret")
    response = httpx.Response(401, request=request)

    async def connect(_name):
        await gate.wait()
        response.raise_for_status()

    manager.reload_driver = AsyncMock(side_effect=connect)
    service = MCPConfigService(workspace)
    await service._driver_config.reload_driver_best_effort("GitHub")
    reader = MCPConfigService(workspace)
    assert (await reader.list_clients())[0].connection_status == "connecting"
    await reader.reconnect("GitHub")
    query = asyncio.create_task(reader.list_tools("GitHub"))
    gate.set()
    await asyncio.gather(*service._driver_config._reload_tasks)
    with pytest.raises(HTTPException) as caught:
        await query
    assert caught.value.status_code == 503
    assert "authentication" in caught.value.detail
    manager.reload_driver.assert_awaited_once_with("GitHub")
    info = (await reader.list_clients())[0]
    assert (info.connection_status, info.connection_error) == (
        "failed",
        "authentication",
    )
    with pytest.raises(HTTPException) as caught:
        await reader.list_tools("GitHub")
    assert caught.value.status_code == 503
    assert "authentication" in caught.value.detail
    assert "secret" not in caught.value.detail

    manager.reload_driver.side_effect = TimeoutError("secret")
    await reader.reconnect("GitHub")
    await asyncio.gather(*reader._driver_config._reload_tasks)
    info = (await reader.list_clients())[0]
    assert (info.connection_status, info.connection_error) == (
        "failed",
        "timeout",
    )
    assert manager.reload_driver.await_count == 2


async def test_late_failure_cannot_replace_new_status(workspace, monkeypatch):
    monkeypatch.setattr(driver_config_service, "_CONNECTION_WAIT_SECONDS", 0)
    gate = asyncio.Event()
    manager = workspace.driver_manager

    async def connect(_name):
        await gate.wait()
        raise TimeoutError

    manager.reload_driver = AsyncMock(side_effect=connect)
    first = MCPConfigService(workspace)
    await first.reconnect("GitHub")
    with pytest.raises(HTTPException) as caught:
        await first.list_tools("GitHub")
    assert (caught.value.status_code, caught.value.detail) == (
        503,
        "MCP client is connecting",
    )
    assert not workspace.driver_connections["GitHub"].finished.is_set()
    manager.reload_driver.side_effect = FileNotFoundError("secret")
    second = MCPConfigService(workspace)
    await second._driver_config.reload_driver_best_effort("GitHub")
    await asyncio.gather(*second._driver_config._reload_tasks)
    gate.set()
    await asyncio.gather(*first._driver_config._reload_tasks)
    info = (await first.list_clients())[0]
    assert (info.connection_status, info.connection_error) == (
        "failed",
        "command",
    )


async def test_superseded_reload_never_starts(workspace):
    manager = workspace.driver_manager
    manager.reload_driver = AsyncMock(return_value=None)
    config = MCPConfigService(workspace)._driver_config
    await config.reload_driver_best_effort("GitHub")
    old = workspace.driver_connections["GitHub"]
    await config.reload_driver_best_effort("GitHub")
    await asyncio.gather(*config._reload_tasks)
    manager.reload_driver.assert_awaited_once_with("GitHub")
    assert old.finished.is_set()
    assert workspace.driver_connections == {}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            RuntimeError("MCP client requires OAuth authorization (HTTP 401)"),
            "authentication",
        ),
        (httpx.ConnectError("secret"), "network"),
        (httpx.ReadTimeout("secret"), "timeout"),
        (RuntimeError("secret"), "connection_failed"),
    ],
)
def test_connection_diagnostics(error, expected):
    assert connection_error_code(error) == expected


async def test_failed_close_does_not_block_later_refresh(workspace):
    runtime = LazyDriverService(workspace)
    runtime._guard = lambda: None
    runtime._reconcile_watcher = AsyncMock()
    runtime._manager = workspace.driver_manager
    manager = workspace.driver_manager
    manager.close_driver = AsyncMock(side_effect=RuntimeError("shutdown"))
    manager.reload_driver = AsyncMock()
    runtime._runtime = AsyncMock(return_value=manager)
    card = await MCPConfigService(workspace).load_card("GitHub")
    card.enabled = False
    await runtime.card_store.save(card)
    with pytest.raises(RuntimeError, match="shutdown"):
        await runtime._refresh(card)
    card.enabled = True
    await asyncio.wait_for(runtime._refresh(card, reload=True), 2)
    manager.reload_driver.assert_awaited_once_with("GitHub")


async def test_disabled_client_cannot_reconnect(workspace):
    service = MCPConfigService(workspace)
    card = await service.load_card("GitHub")
    card.enabled = False
    await workspace.driver_manager.card_store.save(card)
    assert (await service.list_clients())[0].connection_status == "disabled"
    assert await service.list_tools("GitHub") == []
    with pytest.raises(HTTPException) as caught:
        await service.reconnect("GitHub")
    assert caught.value.status_code == 409


async def test_tool_query_exception_is_sanitized(workspace):
    service = MCPConfigService(workspace)
    service._driver_config.list_driver_capabilities = AsyncMock(
        side_effect=RuntimeError("secret"),
    )
    with pytest.raises(HTTPException) as caught:
        await service.list_tools("GitHub")
    assert caught.value.status_code == 502
    assert "secret" not in caught.value.detail
