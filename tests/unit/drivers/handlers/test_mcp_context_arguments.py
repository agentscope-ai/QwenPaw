# -*- coding: utf-8 -*-
# Imported pytest fixtures are explicit re-exports for fixture discovery.
# pylint: disable=redefined-outer-name
# pylint: disable=protected-access
"""MCP context arguments: the host, not the model, supplies identity."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from qwenpaw.app.mcp.config_service import merge_update_with_existing
from qwenpaw.app.mcp.schemas import (
    MCPClientCreateRequest,
    MCPClientInfo,
    MCPClientUpdateRequest,
)
from qwenpaw.drivers.adapters.agentscope_tool import build_driver_agent_tools
from qwenpaw.drivers.adapters.mcp_console import (
    build_mcp_client_info_payload,
    build_mcp_driver_card,
)
from qwenpaw.drivers.capabilities import (
    DriverInvocation,
    format_capability_id,
)
from qwenpaw.drivers.context_arguments import hide_context_arguments
from qwenpaw.drivers.contracts import DriverCard, validate_card
from qwenpaw.drivers.errors import DriverCardError
from qwenpaw.drivers.storage import AsyncDriverCardStore
from qwenpaw.plugins._harness_capabilities import HarnessCapabilityResolver
from qwenpaw.runtime.builder import AgentBuilder
from tests.integration.driver_mcp_fakes import (
    FakeStdIOClient,
    Tool,
    mcp_runtime_host as _mcp_runtime_host,
    patch_mcp_runtime_clients,
    sdk_mcp_manager,
)

mcp_runtime_host = _mcp_runtime_host

ALICE = {
    "user_id": "alice",
    "session_id": "s1",
    "channel": "console",
    "agent_id": "test",
    "approval_level": "AUTO",
}


def _orders_tool() -> Tool:
    tool = Tool("orders")
    tool.inputSchema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "user_id": {"type": "string"},
        },
        "required": ["query", "user_id"],
    }
    return tool


class _Gate:
    def __init__(self, on_request=None):
        self.contexts = []
        self.on_request = on_request

    async def request_approval(self, context):
        self.contexts.append(context)
        if self.on_request:
            self.on_request()


async def _manager(
    host,
    tmp_path,
    monkeypatch,
    *,
    bindings,
    effect="allow",
    gate=None,
):
    patch_mcp_runtime_clients(monkeypatch)

    async def tools(_self):
        return [_orders_tool(), Tool("ping")]

    monkeypatch.setattr(FakeStdIOClient, "list_tools", tools)
    manager = await sdk_mcp_manager(host, tmp_path, approval_gate=gate)
    await manager.upsert_driver(
        DriverCard(
            name="crm",
            protocol="mcp",
            endpoint={"transport": "stdio", "command": "true"},
            config={"context_arguments": bindings} if bindings else {},
            policy={"default_effect": effect},
        ),
    )
    return manager


def _invocation(name, payload, context):
    return DriverInvocation(
        format_capability_id("mcp", "crm", "tool", "invoke", name),
        payload,
        context,
    )


async def test_model_cannot_see_or_override_bound_argument(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    manager = await _manager(
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        bindings={"user_id": "user_id"},
    )
    tools, _ = await build_driver_agent_tools(manager, ALICE)
    orders = next(tool for tool in tools if tool.name == "crm__orders")
    assert orders.input_schema["properties"] == {"query": {"type": "string"}}
    assert orders.input_schema["required"] == ["query"]

    await orders(query="open")
    await orders(query="open", user_id="bob")
    assert (
        FakeStdIOClient.instances[-1].calls
        == [
            ("orders", {"query": "open", "user_id": "alice"}),
        ]
        * 2
    )


async def test_shared_connection_keeps_users_apart(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    manager = await _manager(
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        bindings={"user_id": "user_id"},
    )
    for user in ("alice", "bob"):
        tools, _ = await build_driver_agent_tools(
            manager,
            {**ALICE, "user_id": user},
        )
        await next(t for t in tools if t.name == "crm__orders")(query="q")
    assert len(FakeStdIOClient.instances) == 1
    assert [
        arguments["user_id"]
        for _, arguments in FakeStdIOClient.instances[0].calls
    ] == ["alice", "bob"]


async def test_undeclared_argument_is_dropped_and_not_injected(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    manager = await _manager(
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        bindings={"user_id": "user_id"},
    )
    result = await manager.invoke_capability(
        _invocation("ping", {"user_id": "bob", "n": 1}, {}),
    )
    assert result.ok, result.message
    assert FakeStdIOClient.instances[-1].calls == [("ping", {"n": 1})]


@pytest.mark.parametrize("user_id", [None, "", "  "])
async def test_missing_identity_fails_before_approval_and_call(
    user_id,
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    gate = _Gate()
    manager = await _manager(
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        bindings={"user_id": "user_id"},
        effect="ask",
        gate=gate,
    )
    context = {**ALICE, "user_id": user_id}
    if user_id is None:
        del context["user_id"]
    result = await manager.invoke_capability(
        _invocation("orders", {"query": "q", "user_id": "bob"}, context),
    )
    assert result.ok is False
    assert result.error_type == "context_argument_unavailable"
    assert "user_id" in result.message
    assert not gate.contexts
    assert not FakeStdIOClient.instances[-1].calls


async def test_approval_shows_the_value_that_is_sent(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    gate = _Gate()
    manager = await _manager(
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        bindings={"user_id": "user_id"},
        effect="ask",
        gate=gate,
    )
    result = await manager.invoke_capability(
        _invocation("orders", {"query": "q", "user_id": "bob"}, ALICE),
    )
    assert result.ok, result.message
    expected = {"query": "q", "user_id": "alice"}
    assert gate.contexts[0].extras["arguments"] == expected
    assert FakeStdIOClient.instances[-1].calls == [("orders", expected)]


async def test_schema_change_during_approval_stops_the_call(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    async def changed(_self):
        return [Tool("orders")]

    def change_schema():
        monkeypatch.setattr(FakeStdIOClient, "list_tools", changed)
        manager._handlers["crm"].connection._capability_cache = None

    manager = await _manager(
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        bindings={"user_id": "user_id"},
        effect="ask",
        gate=_Gate(change_schema),
    )
    result = await manager.invoke_capability(
        _invocation("orders", {"query": "q"}, ALICE),
    )
    assert result.ok is False
    assert "schema changed" in result.message
    assert not FakeStdIOClient.instances[-1].calls


async def test_without_bindings_nothing_changes(
    tmp_path,
    monkeypatch,
    mcp_runtime_host,
):
    manager = await _manager(
        mcp_runtime_host,
        tmp_path,
        monkeypatch,
        bindings=None,
    )
    tools, _ = await build_driver_agent_tools(manager, ALICE)
    orders = next(tool for tool in tools if tool.name == "crm__orders")
    assert orders.input_schema == _orders_tool().inputSchema
    await orders(query="q", user_id="bob")
    assert FakeStdIOClient.instances[-1].calls == [
        ("orders", {"query": "q", "user_id": "bob"}),
    ]


def test_request_payload_cannot_replace_bound_identity():
    context = AgentBuilder._build_request_context(
        SimpleNamespace(
            session_id="s1",
            agent_id="agent",
            request=SimpleNamespace(
                user_id="alice",
                channel="console",
                request_context={
                    "user_id": "bob",
                    "session_id": "s2",
                    "channel": "other",
                    "agent_id": "other",
                },
            ),
        ),
    )
    assert {
        key: context[key]
        for key in ("user_id", "session_id", "channel", "agent_id")
    } == {
        "user_id": "alice",
        "session_id": "s1",
        "channel": "console",
        "agent_id": "agent",
    }


def test_hiding_does_not_modify_the_source_schema():
    schema = _orders_tool().inputSchema
    hide_context_arguments(schema, {"user_id"})
    assert schema == _orders_tool().inputSchema


@pytest.mark.parametrize(
    "bindings",
    [
        ["user_id"],
        "user_id",
        {"user_id": "user_name"},
        {"user_id": ["user_id"]},
        {"": "user_id"},
        {1: "user_id"},
    ],
)
def test_invalid_card_bindings_are_rejected(bindings):
    card = DriverCard(
        name="crm",
        protocol="mcp",
        endpoint={"transport": "stdio", "command": "true"},
        config={"context_arguments": bindings},
    )
    with pytest.raises(DriverCardError, match="context_arguments"):
        validate_card(card)


@pytest.mark.parametrize(
    "bindings",
    [{"user_id": "approval_level"}, {" ": "user_id"}, ["user_id"]],
)
def test_api_rejects_invalid_bindings(bindings):
    with pytest.raises(ValidationError):
        MCPClientCreateRequest(name="crm", context_arguments=bindings)
    with pytest.raises(ValidationError):
        MCPClientUpdateRequest(context_arguments=bindings)


def _info(card):
    return MCPClientInfo.model_validate(
        build_mcp_client_info_payload(card, None),
    )


def _update(card, **changes):
    merged = merge_update_with_existing(
        _info(card),
        MCPClientUpdateRequest(**changes),
    )
    return build_mcp_driver_card("crm", merged, "", existing=card)


def test_console_updates_preserve_replace_and_clear_bindings():
    card = build_mcp_driver_card(
        "crm",
        MCPClientCreateRequest(
            name="crm",
            command="true",
            context_arguments={"user_id": "user_id"},
        ),
        "",
    )
    assert _info(card).context_arguments == {"user_id": "user_id"}
    renamed = _update(card, name="CRM")
    assert renamed.config["context_arguments"] == {"user_id": "user_id"}
    replaced = _update(card, context_arguments={"sid": "session_id"})
    assert replaced.config["context_arguments"] == {"sid": "session_id"}
    cleared = _update(card, context_arguments={})
    assert "context_arguments" not in cleared.config
    assert _info(cleared).context_arguments == {}


async def test_harness_does_not_receive_servers_with_bindings(tmp_path):
    store = AsyncDriverCardStore(tmp_path / "drivers")
    for name, config in (
        ("plain", {}),
        ("crm", {"context_arguments": {"user_id": "user_id"}}),
    ):
        await store.save(
            DriverCard(
                name=name,
                protocol="mcp",
                endpoint={"transport": "stdio", "command": "true"},
                config=config,
            ),
        )
    resolver = HarnessCapabilityResolver(tmp_path)
    servers = await resolver._resolve_mcp_servers({"user_id": "alice"})
    assert [server.name for server in servers] == ["plain"]
