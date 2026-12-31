# -*- coding: utf-8 -*-
# Imported pytest fixtures are explicit re-exports for fixture discovery.
# pylint: disable=protected-access,redefined-outer-name

import logging
import re

import pytest

from qwenpaw.drivers.capabilities import (
    CapabilityExposure,
    DriverCapability,
    parse_capability_id,
)
from qwenpaw.drivers.contracts import DriverCard
from qwenpaw.drivers.manager import _disambiguate_colliding_tool_names
from tests.integration.driver_mcp_fakes import (
    FakeStdIOClient,
    Tool,
    mcp_runtime_host as _mcp_runtime_host,
    patch_mcp_runtime_clients,
    sdk_mcp_manager,
)

mcp_runtime_host = _mcp_runtime_host


async def discover(host, tmp_path, monkeypatch, driver, names, display=""):
    patch_mcp_runtime_clients(monkeypatch)

    async def tools(_self):
        return [Tool(name) for name in names]

    monkeypatch.setattr(FakeStdIOClient, "list_tools", tools)
    manager = await sdk_mcp_manager(host, tmp_path)
    await manager.upsert_driver(
        DriverCard(
            name=driver,
            protocol="mcp",
            endpoint={"transport": "stdio", "command": "synthetic"},
            config={"display_name": display},
        ),
    )
    return await manager.list_capabilities()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "-MCP__get_consensus_forecast",
            "-MCP__get_consensus_forecast",
        ),
        ("-A__get_esg_data", "-A__get_esg_data"),
        ("-__bond_basic_info", "-__bond_basic_info"),
        ("_get_esg_data", "_get_esg_data"),
        ("get_esg_data", "get_esg_data"),
        ("pat.batch_plan", "pat_batch_plan"),
        ("123", "123"),
        ("", "tool"),
    ],
)
async def test_sanitize_tool_name(
    name: str,
    expected: str,
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    capability = (
        await discover(
            mcp_runtime_host,
            tmp_path,
            monkeypatch,
            "source",
            [name],
        )
    )[0]
    assert capability.exposure.tool_name == "source__" + expected


@pytest.mark.parametrize(
    ("display_name", "fallback", "expected"),
    [
        ("MCP", "fallback", "MCP"),
        ("-MCP", "fallback", "tool_-MCP"),
        ("123MCP", "fallback", "tool_123MCP"),
        ("_MCP", "fallback", "tool__MCP"),
        ("-123-MCP", "fallback", "tool_-123-MCP"),
        ("123", "fallback", "tool_123"),
        ("---", "fallback", "tool_---"),
        ("", "-driver", "tool_-driver"),
        ("...", "client.with.dot", "client_with_dot"),
    ],
)
async def test_tool_namespace_starts_with_letter(
    display_name: str,
    fallback: str,
    expected: str,
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    capability = (
        await discover(
            mcp_runtime_host,
            tmp_path,
            monkeypatch,
            fallback,
            ["echo"],
            display_name,
        )
    )[0]
    assert capability.exposure.namespace == expected


async def test_mcp_capability_sanitizes_only_exposed_tool_name(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    original_name = "-__bond_basic_info"
    capability = (
        await discover(
            mcp_runtime_host,
            tmp_path,
            monkeypatch,
            "bond-driver",
            [original_name],
            "-MCP",
        )
    )[0]

    assert capability.name == original_name
    assert parse_capability_id(capability.capability_id)[-1] == original_name
    assert capability.exposure.namespace == "tool_-MCP"
    assert capability.exposure.tool_name == "tool_-MCP__-__bond_basic_info"
    assert re.fullmatch(
        r"[A-Za-z][A-Za-z0-9_-]*",
        capability.exposure.tool_name,
    )


async def test_exposed_tool_names_remain_unique(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    original_names = ["foo", "-foo", "_foo", "123foo"]
    discovered = await discover(
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        "test-driver",
        original_names,
        "-MCP",
    )
    capabilities = sorted(
        discovered,
        key=lambda cap: original_names.index(cap.name),
    )

    exposed_names = [
        capability.exposure.tool_name for capability in capabilities
    ]
    assert exposed_names == [
        "tool_-MCP__foo",
        "tool_-MCP__-foo",
        "tool_-MCP___foo",
        "tool_-MCP__123foo",
    ]
    assert len(set(exposed_names)) == len(original_names)
    assert all(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name) for name in exposed_names
    )
    assert [capability.name for capability in capabilities] == original_names
    assert [
        parse_capability_id(capability.capability_id)[-1]
        for capability in capabilities
    ] == original_names


async def test_exposed_tool_names_are_unique_across_driver_namespaces(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    driver_names = ["mcp-driver", "dash-mcp-driver", "numeric-mcp-driver"]
    display_names = ["MCP", "-MCP", "123MCP"]
    original_name = "shared_tool"
    capabilities = []
    for driver_name, display_name in zip(driver_names, display_names):
        capabilities.extend(
            await discover(
                mcp_runtime_host,
                tmp_path,
                monkeypatch,
                driver_name,
                [original_name],
                display_name,
            ),
        )

    assert [capability.exposure.namespace for capability in capabilities] == [
        "MCP",
        "tool_-MCP",
        "tool_123MCP",
    ]
    exposed_names = [
        capability.exposure.tool_name for capability in capabilities
    ]
    assert len(set(exposed_names)) == len(capabilities)
    assert all(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name) for name in exposed_names
    )
    assert [capability.name for capability in capabilities] == [
        original_name,
    ] * len(capabilities)
    parsed_ids = [
        parse_capability_id(capability.capability_id)
        for capability in capabilities
    ]
    assert [parsed_id[1] for parsed_id in parsed_ids] == driver_names
    assert [parsed_id[-1] for parsed_id in parsed_ids] == [
        original_name,
    ] * len(capabilities)


async def test_distinct_display_names_keep_current_names_together(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    """Unique namespaces stay unsuffixed when listed on one manager."""
    patch_mcp_runtime_clients(monkeypatch)

    async def tools(_self):
        return [Tool("shared_tool")]

    monkeypatch.setattr(FakeStdIOClient, "list_tools", tools)
    manager = await sdk_mcp_manager(mcp_runtime_host, tmp_path)
    cards = (
        ("mcp-driver", "MCP", "MCP", "MCP__shared_tool"),
        ("other-driver", "Other", "Other", "Other__shared_tool"),
        ("foo-a", "Foo A", "Foo_A", "Foo_A__shared_tool"),
        ("foo-b", "Foo B", "Foo_B", "Foo_B__shared_tool"),
    )
    for driver_name, display_name, _namespace, _tool_name in cards:
        await manager.upsert_driver(
            DriverCard(
                name=driver_name,
                protocol="mcp",
                endpoint={"transport": "stdio", "command": "synthetic"},
                config={"display_name": display_name},
            ),
        )

    by_driver = {
        capability.driver_name: capability
        for capability in await manager.list_capabilities()
    }
    assert set(by_driver) == {item[0] for item in cards}
    for driver_name, _display_name, namespace, tool_name in cards:
        assert by_driver[driver_name].exposure.namespace == namespace
        assert by_driver[driver_name].exposure.tool_name == tool_name


@pytest.mark.parametrize(
    (
        "left_name",
        "left_display",
        "right_name",
        "right_display",
        "base_name",
    ),
    [
        (
            "weknora-dali",
            "WeKnora 大沥水务知识库",
            "weknora-yejia",
            "WeKnora 叶家文件库（只读）",
            "WeKnora___search_knowledge",
        ),
        (
            "foo-jia",
            "Foo 甲",
            "foo-yi",
            "Foo 乙",
            "Foo___search_knowledge",
        ),
    ],
)
async def test_shared_latin_prefix_display_names_do_not_collide(
    left_name,
    left_display,
    right_name,
    right_display,
    base_name,
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
) -> None:
    """Display names that sanitize to one namespace must not overwrite."""
    patch_mcp_runtime_clients(monkeypatch)

    async def tools(_self):
        return [Tool("search_knowledge")]

    monkeypatch.setattr(FakeStdIOClient, "list_tools", tools)
    manager = await sdk_mcp_manager(mcp_runtime_host, tmp_path)
    for driver_name, display_name in (
        (left_name, left_display),
        (right_name, right_display),
    ):
        await manager.upsert_driver(
            DriverCard(
                name=driver_name,
                protocol="mcp",
                endpoint={"transport": "stdio", "command": "synthetic"},
                config={"display_name": display_name},
            ),
        )

    capabilities = await manager.list_capabilities()
    exposed = [item.exposure.tool_name for item in capabilities]
    assert len(capabilities) == 2
    assert len(set(exposed)) == len(exposed)
    assert all(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name) for name in exposed
    )
    by_driver = {item.driver_name: item for item in capabilities}
    assert set(by_driver) == {left_name, right_name}
    for driver_name, item in by_driver.items():
        assert item.name == "search_knowledge"
        parsed = parse_capability_id(item.capability_id)
        assert parsed[1] == driver_name
        assert parsed[-1] == "search_knowledge"
        assert item.exposure.tool_name == f"{base_name}__{driver_name}"


async def test_whitelist_disabled_twin_keeps_live_tool_name(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
    caplog,
) -> None:
    """A disabled whitelist copy must not rename the registered tool."""
    patch_mcp_runtime_clients(monkeypatch)

    async def tools(_self):
        return [Tool("search_knowledge")]

    monkeypatch.setattr(FakeStdIOClient, "list_tools", tools)
    manager = await sdk_mcp_manager(mcp_runtime_host, tmp_path)
    cards = (
        ("weknora-dali", "WeKnora 大沥水务知识库", None),
        (
            "weknora-yejia",
            "WeKnora 叶家文件库（只读）",
            ["other_tool"],
        ),
    )
    for driver_name, display_name, whitelist in cards:
        config: dict[str, object] = {"display_name": display_name}
        if whitelist is not None:
            config["tools"] = whitelist
        await manager.upsert_driver(
            DriverCard(
                name=driver_name,
                protocol="mcp",
                endpoint={"transport": "stdio", "command": "synthetic"},
                config=config,
            ),
        )

    caplog.set_level(logging.WARNING, logger="qwenpaw.drivers.manager")
    capabilities = await manager.list_capabilities()
    by_driver = {item.driver_name: item for item in capabilities}
    assert set(by_driver) == {"weknora-dali", "weknora-yejia"}
    live = by_driver["weknora-dali"]
    disabled = by_driver["weknora-yejia"]
    assert live.enabled is True
    assert disabled.enabled is False
    short_name = "WeKnora___search_knowledge"
    assert live.exposure.tool_name == short_name
    assert disabled.exposure.tool_name == short_name
    assert "Duplicate exposed tool name" not in caplog.text


def _capability(
    driver_name: str,
    *,
    enabled: bool,
    as_tool: bool,
    tool_name: str = "shared",
) -> DriverCapability:
    return DriverCapability(
        capability_id=(f"driver://mcp/{driver_name}/tool/echo#invoke"),
        driver_name=driver_name,
        protocol="mcp",
        kind="tool",
        action="invoke",
        name="echo",
        exposure=CapabilityExposure(as_tool, tool_name, "ns"),
        enabled=enabled,
    )


def test_hidden_exposure_does_not_rename_registered_tool(
    caplog,
) -> None:
    """Tools AgentScope will not register must not force a suffix."""
    caplog.set_level(logging.WARNING, logger="qwenpaw.drivers.manager")
    updated = _disambiguate_colliding_tool_names(
        [
            _capability("live", enabled=True, as_tool=True),
            _capability("hidden", enabled=True, as_tool=False),
            _capability("off", enabled=False, as_tool=True),
        ],
    )
    assert [item.exposure.tool_name for item in updated] == [
        "shared",
        "shared",
        "shared",
    ]
    assert "Duplicate exposed tool name" not in caplog.text
