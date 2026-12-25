# -*- coding: utf-8 -*-
# Imported pytest fixtures are explicit re-exports for fixture discovery.
# pylint: disable=redefined-outer-name
# pylint: disable=protected-access
"""MCP per-tool whitelist: discovery tags, assembly filters, invoke rejects."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from qwenpaw.app.mcp.config_service import MCPConfigService
from qwenpaw.drivers.adapters.agentscope_tool import build_driver_agent_tools
from qwenpaw.drivers.capabilities import (
    CapabilityExposure,
    DriverCapability,
    DriverInvocation,
    DriverInvocationResult,
    format_capability_id,
    mcp_tool_is_enabled,
    mcp_tool_whitelist,
)
from qwenpaw.drivers.contracts import DriverCard
from tests.integration.driver_mcp_fakes import (
    FakeStdIOClient,
    Tool,
    mcp_runtime_host as _mcp_runtime_host,
    patch_mcp_runtime_clients,
    sdk_mcp_manager,
)

mcp_runtime_host = _mcp_runtime_host


async def _handler(tools_config, host, tmp_path, monkeypatch, *, names=None):
    patch_mcp_runtime_clients(monkeypatch)

    async def tools(_self):
        return [Tool(name) for name in (names or ["read", "write"])]

    monkeypatch.setattr(FakeStdIOClient, "list_tools", tools)
    manager = await sdk_mcp_manager(host, tmp_path)
    await manager.upsert_driver(
        DriverCard(
            name="fs",
            protocol="mcp",
            endpoint={"transport": "stdio", "command": "true"},
            config={"tools": tools_config},
            policy={"default_effect": "allow"},
        ),
    )
    return manager._handlers["fs"]  # test-only cache/metadata observation


async def test_cached_discovery_respects_current_whitelist(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    handler = await _handler(None, mcp_runtime_host, tmp_path, monkeypatch)
    await handler.list_capabilities()
    connection = handler.connection
    timestamp, specs = connection._capability_cache
    connection._capability_cache = (timestamp - 11, specs)
    client = connection._client
    client.list_tools = AsyncMock(side_effect=httpx.ReadTimeout("private"))
    card = await handler.manager.card_store.load("fs", protocol="mcp")
    card.config["tools"] = ["read"]
    await handler.manager.card_store.save(card)
    await handler.manager.refresh_driver("fs")

    tools, _ = await build_driver_agent_tools(handler.manager, {})
    assert [tool.name for tool in tools] == ["fs__read"]
    await tools[0]()
    assert client.calls == [("read", {})]
    assert connection._capability_cache == (timestamp - 11, specs)
    client.list_tools = AsyncMock(return_value=[])
    assert await handler.list_capabilities() == []


async def test_discovery_cache_expires_and_auth_failure_invalidates(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    handler = await _handler(None, mcp_runtime_host, tmp_path, monkeypatch)
    await handler.list_capabilities()
    connection = handler.connection
    timestamp, specs = connection._capability_cache
    connection._capability_cache = (timestamp - 61, specs)
    client = connection._client
    client.list_tools = AsyncMock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        await handler.list_capabilities()
    connection._capability_cache = (timestamp - 11, specs)
    denied = httpx.HTTPStatusError(
        "denied",
        request=httpx.Request("GET", "https://example.org"),
        response=httpx.Response(403),
    )
    client.list_tools = AsyncMock(side_effect=denied)
    with pytest.raises(httpx.HTTPStatusError):
        await handler.list_capabilities()
    client.list_tools.assert_awaited_once()
    client.list_tools = AsyncMock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        await handler.list_capabilities()


async def test_first_discovery_retries_only_the_listing(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    handler = await _handler(None, mcp_runtime_host, tmp_path, monkeypatch)
    client = handler.connection._client
    client.list_tools = AsyncMock(
        side_effect=[httpx.ConnectError("offline"), [Tool("read")]],
    )
    tools, _ = await build_driver_agent_tools(handler.manager, {})
    assert [tool.name for tool in tools] == ["fs__read"]
    assert client.list_tools.await_count == 2
    assert client.calls == []


async def test_close_during_discovery_does_not_reuse_cached_tools(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    handler = await _handler(None, mcp_runtime_host, tmp_path, monkeypatch)
    await handler.list_capabilities()
    connection = handler.connection
    timestamp, specs = connection._capability_cache
    connection._capability_cache = (timestamp - 11, specs)
    client = connection._client

    async def disconnect():
        await connection.close()
        raise TimeoutError

    client.list_tools = AsyncMock(side_effect=disconnect)
    with pytest.raises(TimeoutError):
        await handler.list_capabilities()
    client.list_tools.assert_awaited_once()
    assert connection._capability_cache is None


@pytest.mark.parametrize(
    ("whitelist", "name", "expected"),
    [
        (None, "write", True),
        ([], "write", False),
        (["read"], "read", True),
        (["read"], "write", False),
        ("read", "write", True),
    ],
)
def test_mcp_tool_is_enabled(
    whitelist: Any,
    name: str,
    expected: bool,
) -> None:
    assert mcp_tool_is_enabled(mcp_tool_whitelist(whitelist), name) is expected


@pytest.mark.parametrize(
    ("whitelist", "expected"),
    [
        (None, True),
        (["read"], True),
        (["write"], False),
        ([], False),
    ],
)
async def test_mcp_capability_enabled_from_whitelist(
    whitelist: list[str] | None,
    expected: bool,
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    handler = await _handler(
        whitelist,
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        names=["read"],
    )
    capability = (await handler.list_capabilities())[0]
    assert capability.name == "read"
    assert capability.enabled is expected
    assert capability.exposure.as_tool is True


async def test_mcp_prefixed_tool_name_uses_raw_whitelist_key(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    handler = await _handler(
        ["read"],
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        names=["mcp__fs__read"],
    )
    capability = (await handler.list_capabilities())[0]
    assert capability.name == "read"
    assert capability.enabled is True


@pytest.mark.asyncio
async def test_build_driver_agent_tools_omits_disabled() -> None:
    enabled = DriverCapability(
        capability_id="on",
        driver_name="fs",
        protocol="mcp",
        kind="tool",
        action="invoke",
        name="read",
        exposure=CapabilityExposure(as_tool=True, tool_name="fs__read"),
        enabled=True,
    )
    disabled = DriverCapability(
        capability_id="off",
        driver_name="fs",
        protocol="mcp",
        kind="tool",
        action="invoke",
        name="write",
        exposure=CapabilityExposure(as_tool=True, tool_name="fs__write"),
        enabled=False,
    )

    class _Manager:
        async def list_capabilities(
            self,
            **_kwargs: Any,
        ) -> list[DriverCapability]:
            return [enabled, disabled]

        async def invoke_capability(self, *_args: Any, **_kwargs: Any) -> Any:
            return DriverInvocationResult(ok=True)

    tools, _hints = await build_driver_agent_tools(_Manager(), {})
    assert [tool.name for tool in tools] == ["fs__read"]


@pytest.mark.asyncio
async def test_build_driver_agent_tools_missing_enabled_stays_open() -> None:
    cap = SimpleNamespace(
        exposure=CapabilityExposure(as_tool=True, tool_name="fs__read"),
        name="read",
        description="",
        input_schema={},
    )

    class _Manager:
        async def list_capabilities(self, **_kwargs: Any) -> list[Any]:
            return [cap]

        async def invoke_capability(self, *_args: Any, **_kwargs: Any) -> Any:
            return DriverInvocationResult(ok=True)

    tools, _hints = await build_driver_agent_tools(_Manager(), {})
    assert [tool.name for tool in tools] == ["fs__read"]


@pytest.mark.asyncio
async def test_list_capabilities_reads_card_config_tools(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    handler = await _handler(["read"], mcp_runtime_host, tmp_path, monkeypatch)
    capabilities = await handler.list_capabilities()
    assert {item.name: item.enabled for item in capabilities} == {
        "read": True,
        "write": False,
    }


@pytest.mark.asyncio
async def test_sync_runtime_metadata_updates_tool_whitelist(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    handler = await _handler(["read"], mcp_runtime_host, tmp_path, monkeypatch)
    assert {
        item.name: item.enabled for item in await handler.list_capabilities()
    } == {"read": True, "write": False}

    await handler.manager.card_store.save(
        DriverCard(
            name="fs",
            protocol="mcp",
            endpoint={"transport": "stdio", "command": "true"},
            config={"tools": ["read", "write"]},
        ),
    )
    await handler.manager.refresh_driver("fs")
    capabilities = await handler.list_capabilities()
    assert {item.name: item.enabled for item in capabilities} == {
        "read": True,
        "write": True,
    }


@pytest.mark.asyncio
async def test_list_capabilities_disabled_tools_omitted_from_toolkit(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    handler = await _handler(["read"], mcp_runtime_host, tmp_path, monkeypatch)
    capabilities = await handler.list_capabilities()

    class _Manager:
        async def list_capabilities(
            self,
            **_kwargs: Any,
        ) -> list[DriverCapability]:
            return capabilities

        async def invoke_capability(self, *_args: Any, **_kwargs: Any) -> Any:
            return DriverInvocationResult(ok=True)

    tools, _hints = await build_driver_agent_tools(_Manager(), {})
    assert [tool.name for tool in tools] == ["fs__read"]


@pytest.mark.asyncio
async def test_list_capabilities_non_list_whitelist_is_open(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    handler = await _handler("read", mcp_runtime_host, tmp_path, monkeypatch)
    capabilities = await handler.list_capabilities()
    assert all(item.enabled for item in capabilities)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tools_config", "tool_name", "disabled"),
    [
        (["read"], "write", True),
        (["read"], "read", False),
        ([], "read", True),
    ],
)
async def test_invoke_capability_whitelist_contract(
    tools_config: list[str],
    tool_name: str,
    disabled: bool,
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    handler = await _handler(
        tools_config,
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
    )
    result = await handler.invoke_capability(
        DriverInvocation(
            capability_id=format_capability_id(
                "mcp",
                "fs",
                "tool",
                "invoke",
                tool_name,
            ),
            payload={},
        ),
    )
    if disabled:
        assert result.ok is False
        assert result.error_type == "tool_disabled"
        assert result.metadata == {
            "driver_name": "fs",
            "tool_name": tool_name,
        }
        return
    assert result.error_type != "tool_disabled"


def _whitelist_service(*, refresh_fails: bool) -> tuple[Any, ...]:
    card = DriverCard(
        name="fs",
        protocol="mcp",
        endpoint={"transport": "stdio", "command": "true"},
        config={"tools": ["write"]},
    )
    saves: list[bool] = []
    refreshed: list[str] = []
    reloads: list[str] = []

    class _Store:
        async def load_card(self, *_args: Any, **_kwargs: Any) -> DriverCard:
            return card

        async def save_card(
            self,
            saved: DriverCard,
            *,
            reload_driver: bool = True,
        ) -> None:
            card.config = dict(saved.config)
            saves.append(reload_driver)

        async def list_driver_capabilities(
            self,
            *_args: Any,
            **_kwargs: Any,
        ) -> list[Any]:
            return []

        async def reload_driver_best_effort(self, name: str) -> None:
            reloads.append(name)

    class _Manager:
        async def refresh_driver(self, name: str) -> None:
            refreshed.append(name)
            if refresh_fails:
                raise RuntimeError("refresh failed")

        async def reload_driver(self, name: str) -> None:
            raise AssertionError("reload_driver should not run")

    service = MCPConfigService(SimpleNamespace(driver_manager=_Manager()))
    service._driver_config = _Store()

    async def commit(saved, _record, *, reload_driver=True, **_snapshot):
        # This fixture isolates refresh behavior; the MCP journey covers CAS.
        await service._driver_config.save_card(
            saved,
            reload_driver=reload_driver,
        )

    service._commit_client = commit
    return service, card, saves, refreshed, reloads


@pytest.mark.asyncio
async def test_update_tool_whitelist_refreshes_without_reload() -> None:
    service, card, saves, refreshed, reloads = _whitelist_service(
        refresh_fails=False,
    )
    result = await service.update_tool_whitelist("fs", ["read"])
    assert saves == [False]
    assert refreshed == ["fs"]
    assert not reloads
    assert card.config["tools"] == ["read"]
    assert result == []


@pytest.mark.asyncio
async def test_update_tool_whitelist_rejects_when_refresh_fails() -> None:
    service, card, saves, refreshed, reloads = _whitelist_service(
        refresh_fails=True,
    )
    with pytest.raises(HTTPException) as caught:
        await service.update_tool_whitelist("fs", ["read"])
    assert caught.value.status_code == 502
    assert saves == [False]
    assert refreshed == ["fs"]
    assert not reloads
    assert card.config["tools"] == ["read"]
