# -*- coding: utf-8 -*-
# Imported pytest fixtures are explicit re-exports for fixture discovery.
# pylint: disable=redefined-outer-name
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwenpaw.app.approvals.driver_gate import QwenPawDriverApprovalGate
from qwenpaw.app.approvals.service import ApprovalService
from qwenpaw.app.driver_config_watcher import DriverConfigWatcher
from qwenpaw.app.driver_runtime_service import LazyDriverService
from qwenpaw.app.mcp.config_service import MCPConfigService
from qwenpaw.app.mcp.schemas import (
    MCPAccessPolicy,
    MCPAccessRule,
    MCPClientCreateRequest,
    MCPToolDefaultPolicy,
)
from qwenpaw.config.utils import load_config, save_config
from qwenpaw.drivers.capabilities import DriverInvocation
from qwenpaw.drivers.contracts import (
    DriverCard,
    PolicyRule,
    coerce_driver_policy,
)
from qwenpaw.drivers.credentials.store import AsyncCredentialStore
from qwenpaw.drivers.manager import DriverManager
from qwenpaw.drivers.storage import card_path, dump_card, load_card
from qwenpaw.security.tool_guard.approval import ApprovalDecision
from tests.integration.driver_mcp_fakes import (
    FakeStdIOClient,
    mcp_runtime_host as _mcp_runtime_host,
    sdk_mcp_manager,
    patch_mcp_runtime_clients,
)

mcp_runtime_host = _mcp_runtime_host
_APPROVAL_WAIT_SECONDS = 5


async def _registry_with_policy(
    tmp_path: Path,
    policy: list[PolicyRule],
    host,
) -> DriverManager:
    store = AsyncCredentialStore(tmp_path / "credentials.yaml")
    dump_card(
        DriverCard(
            name="policy_echo",
            protocol="mcp",
            endpoint={"transport": "stdio", "command": "python"},
            policy=policy,
        ),
        card_path(tmp_path / "drivers", "policy_echo", protocol="mcp"),
    )
    manager = await sdk_mcp_manager(
        host,
        tmp_path,
        store,
        approval_gate=QwenPawDriverApprovalGate(),
    )
    await manager.build_drivers()
    return manager


async def _next_pending_request(
    service: ApprovalService,
    task: asyncio.Task,
):
    # pylint: disable=protected-access
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _APPROVAL_WAIT_SECONDS
    while loop.time() < deadline:
        if service._pending:
            return next(iter(service._pending.values()))
        if task.done():
            result = await task
            raise AssertionError(
                "Driver invocation completed before creating approval "
                f"request: {result}",
            )
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    raise AssertionError("Timed out waiting for approval request")


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
async def test_driver_mcp_policy_deny_blocks_client_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="deny")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    result = await manager.invoke_capability(
        DriverInvocation(
            capability.capability_id,
            {"text": "blocked"},
            {"session_id": "s1"},
        ),
    )

    assert result.error_type == "driver_policy_denied"
    assert FakeStdIOClient.instances[0].calls == []


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
@pytest.mark.parametrize("check_watcher", [False, True])
async def test_policy_saved_during_mcp_handshake(
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
    check_watcher: bool,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    workspace = mcp_runtime_host._workspaces["test"]
    runtime = LazyDriverService(workspace)
    workspace._service_manager.services["driver_manager"] = runtime
    mcp_runtime_host.test_driver_managers.append(runtime)
    await runtime.start()
    service = MCPConfigService(workspace)
    started = asyncio.Event()
    release = asyncio.Event()

    async def connect(client, **_kwargs):
        if not started.is_set():
            started.set()
            await release.wait()
        client.is_connected = True

    monkeypatch.setattr(FakeStdIOClient, "connect", connect)
    await service.create_client(
        "policy_echo",
        MCPClientCreateRequest(
            name="echo",
            transport="stdio",
            command="fake",
        ),
    )
    try:
        await asyncio.wait_for(started.wait(), 5)
        attempt = workspace.driver_connections["policy_echo"]
        await service.update_policy(
            "policy_echo",
            MCPAccessPolicy(default_effect="deny"),
        )
        if check_watcher:
            await runtime.watcher._check_once()
        assert workspace.driver_connections.get("policy_echo") is attempt
    finally:
        release.set()
        await asyncio.gather(*service._driver_config._reload_tasks)

    (client,) = await service.list_clients()
    assert (client.connection_status, client.connection_error) == (
        "active",
        None,
    )
    (transport,) = FakeStdIOClient.instances
    capability = next(
        item
        for item in await runtime.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    result = await runtime.invoke_capability(
        DriverInvocation(capability.capability_id, {"text": "blocked"}),
    )
    assert result.error_type == "driver_policy_denied"
    assert transport.calls == []


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
async def test_mcp_policy_update_applies_without_transport_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="allow")],
        mcp_runtime_host,
    )
    capabilities = {
        item.name: item
        for item in await manager.list_capabilities(kind="tool")
    }
    workspace = mcp_runtime_host._workspaces["test"]
    config = load_config()
    config.agents.profiles["test"].workspace_dir = str(tmp_path)
    save_config(config)
    service = MCPConfigService(workspace)

    reload_attempts = 0

    async def fail_transport_reload(_name: str) -> None:
        nonlocal reload_attempts
        reload_attempts += 1
        raise RuntimeError("transport reconnect failed")

    monkeypatch.setattr(manager, "reload_driver", fail_transport_reload)

    updated_policy = MCPAccessPolicy(
        default_effect="deny",
        client_overrides=[
            MCPAccessRule(
                source_value="console",
                subject_type="all",
                effect="allow",
            ),
        ],
        tool_defaults=[
            MCPToolDefaultPolicy(tool_name="echo", effect="deny"),
        ],
    )
    returned_policy = await service.update_policy(
        "policy_echo",
        updated_policy,
    )
    # Let the previous fire-and-forget reload path run, if it was scheduled.
    await asyncio.sleep(0)

    request_context = {
        "session_id": "s1",
        "channel": "console",
        "approval_level": "AUTO",
    }
    allowed_result = await manager.invoke_capability(
        DriverInvocation(
            capabilities["get_secret_status"].capability_id,
            {},
            request_context,
        ),
    )
    denied_result = await manager.invoke_capability(
        DriverInvocation(
            capabilities["echo"].capability_id,
            {"text": "blocked after update"},
            request_context,
        ),
    )

    assert allowed_result.ok is True
    assert denied_result.error_type == "driver_policy_denied"
    assert FakeStdIOClient.instances[0].calls == [
        ("get_secret_status", {}),
    ]
    assert returned_policy == updated_policy
    assert await service.get_policy("policy_echo") == updated_policy
    assert reload_attempts == 0
    assert len(FakeStdIOClient.instances) == 1


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p2
async def test_mcp_policy_updates_serialize_persistence_and_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="allow")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    stored_path = card_path(
        tmp_path / "drivers",
        "policy_echo",
        protocol="mcp",
    )
    first_card = load_card(stored_path)
    first_card.policy = coerce_driver_policy(
        [PolicyRule(subject="*", effect="allow")],
    )
    second_card = load_card(stored_path)
    second_card.policy = coerce_driver_policy(
        [PolicyRule(subject="*", effect="deny")],
    )

    original_save = manager.card_store.save
    first_save_started = asyncio.Event()
    release_first_save = asyncio.Event()
    saved_effects: list[str] = []

    async def controlled_save(card: DriverCard) -> Path:
        saved_effects.append(card.policy.rules[0].effect)
        if len(saved_effects) == 1:
            first_save_started.set()
            await release_first_save.wait()
        return await original_save(card)

    monkeypatch.setattr(manager.card_store, "save", controlled_save)

    first_update = asyncio.create_task(manager.sync_driver_policy(first_card))
    await asyncio.sleep(0)
    first_save_was_started = first_save_started.is_set()
    if not first_save_was_started:
        await first_update
    assert first_save_was_started

    second_update = asyncio.create_task(
        manager.sync_driver_policy(second_card),
    )
    await asyncio.sleep(0)
    updates_were_serialized = saved_effects == ["allow"]

    release_first_save.set()
    await asyncio.gather(first_update, second_update)
    assert updates_were_serialized

    stored_card = load_card(stored_path)
    denied_result = await manager.invoke_capability(
        DriverInvocation(
            capability.capability_id,
            {"text": "blocked after concurrent updates"},
            {"session_id": "s1"},
        ),
    )

    assert [rule.effect for rule in stored_card.policy.rules] == ["deny"]
    assert denied_result.error_type == "driver_policy_denied"
    assert saved_effects == ["allow", "deny"]


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p2
async def test_manual_policy_edit_applies_without_transport_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="allow")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    watcher = DriverConfigWatcher(manager, tmp_path / "drivers")
    baseline = await manager.card_store.snapshot()
    # Ensure the test is independent of filesystem timestamp resolution.
    watcher._last_snapshot = {  # pylint: disable=protected-access
        path_id: (name, modified_at - 1.0)
        for path_id, (name, modified_at) in baseline.items()
    }

    stored_path = card_path(
        tmp_path / "drivers",
        "policy_echo",
        protocol="mcp",
    )
    edited_card = load_card(stored_path)
    edited_card.policy = coerce_driver_policy(
        [PolicyRule(subject="*", effect="deny")],
    )
    dump_card(edited_card, stored_path)

    reload_attempts = 0

    async def fail_transport_reload(_name: str) -> None:
        nonlocal reload_attempts
        reload_attempts += 1
        raise RuntimeError("transport reconnect failed")

    monkeypatch.setattr(manager, "reload_driver", fail_transport_reload)

    await watcher._check_once()  # pylint: disable=protected-access
    denied_result = await manager.invoke_capability(
        DriverInvocation(
            capability.capability_id,
            {"text": "blocked after manual edit"},
            {"session_id": "s1"},
        ),
    )

    assert denied_result.error_type == "driver_policy_denied"
    assert reload_attempts == 0
    assert len(FakeStdIOClient.instances) == 1


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
async def test_manual_endpoint_edit_reloads_transport(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="allow")],
        mcp_runtime_host,
    )
    original_client = FakeStdIOClient.instances[0]
    watcher = DriverConfigWatcher(manager, tmp_path / "drivers")
    baseline = await manager.card_store.snapshot()
    watcher._last_snapshot = {  # pylint: disable=protected-access
        path_id: (name, modified_at - 1.0)
        for path_id, (name, modified_at) in baseline.items()
    }

    stored_path = card_path(
        tmp_path / "drivers",
        "policy_echo",
        protocol="mcp",
    )
    edited_card = load_card(stored_path)
    edited_card.endpoint = {
        **edited_card.endpoint,
        "command": "python-updated",
    }
    dump_card(edited_card, stored_path)

    await watcher._check_once()  # pylint: disable=protected-access

    assert len(FakeStdIOClient.instances) == 2
    assert original_client.is_connected is False
    assert FakeStdIOClient.instances[1].is_connected is True
    assert FakeStdIOClient.instances[1].kwargs["command"] == "python-updated"


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
async def test_driver_mcp_policy_ask_approve_resumes_client_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    service = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.get_approval_service",
        lambda: service,
    )
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="ask")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    task = asyncio.create_task(
        manager.invoke_capability(
            DriverInvocation(
                capability.capability_id,
                {"text": "ok"},
                {"session_id": "s1", "agent_id": "agent", "user_id": "alice"},
            ),
        ),
    )

    pending = await _next_pending_request(service, task)
    assert pending.result_summary == (
        "Tool 'echo' from 'mcp:policy_echo' requires approval for invoke."
    )
    assert pending.extra["display"] == {
        "tool_name": "echo",
        "tool_source": "mcp:policy_echo",
        "approval_behavior": "once",
    }
    await service.resolve_request(
        pending.request_id,
        ApprovalDecision.APPROVED,
    )
    result = await task

    assert result.ok is True
    assert result.value.structured_content == {"echo": {"text": "ok"}}
    assert FakeStdIOClient.instances[0].calls == [("echo", {"text": "ok"})]


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p2
async def test_driver_mcp_policy_ask_session_off_auto_allows_no_persist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    service = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.get_approval_service",
        lambda: service,
    )
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="ask")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    stored_path = card_path(
        tmp_path / "drivers",
        "policy_echo",
        protocol="mcp",
    )
    before_policy = load_card(stored_path).policy

    result = await manager.invoke_capability(
        DriverInvocation(
            capability.capability_id,
            {"text": "auto"},
            {
                "session_id": "s1",
                "agent_id": "agent",
                "user_id": "alice",
                "approval_level": "OFF",
            },
        ),
    )

    after_policy = load_card(stored_path).policy
    assert result.ok is True
    assert result.value.structured_content == {"echo": {"text": "auto"}}
    assert FakeStdIOClient.instances[0].calls == [("echo", {"text": "auto"})]
    # pylint: disable=protected-access
    assert not service._pending
    assert before_policy.default_effect == after_policy.default_effect
    assert [rule.effect for rule in after_policy.rules] == ["ask"]


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p2
async def test_driver_mcp_policy_ask_agent_off_auto_allows_no_persist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    service = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.get_approval_service",
        lambda: service,
    )
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _agent_id: SimpleNamespace(approval_level="OFF"),
    )
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="ask")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    stored_path = card_path(
        tmp_path / "drivers",
        "policy_echo",
        protocol="mcp",
    )
    before_policy = load_card(stored_path).policy
    async with asyncio.timeout(_APPROVAL_WAIT_SECONDS):
        result = await manager.invoke_capability(
            DriverInvocation(
                capability.capability_id,
                {"text": "workspace"},
                {
                    "session_id": "s1",
                    "agent_id": "agent",
                    "user_id": "alice",
                },
            ),
        )

    after_policy = load_card(stored_path).policy
    assert result.ok is True
    assert result.value.structured_content == {"echo": {"text": "workspace"}}
    assert FakeStdIOClient.instances[0].calls == [
        ("echo", {"text": "workspace"}),
    ]
    # pylint: disable=protected-access
    assert not service._pending
    assert before_policy.default_effect == after_policy.default_effect
    assert [rule.effect for rule in after_policy.rules] == ["ask"]


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p2
async def test_driver_mcp_policy_ask_agent_auto_requires_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    service = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.get_approval_service",
        lambda: service,
    )
    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        lambda _agent_id: SimpleNamespace(approval_level="AUTO"),
    )
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="ask")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    task = asyncio.create_task(
        manager.invoke_capability(
            DriverInvocation(
                capability.capability_id,
                {"text": "auto-agent"},
                {"session_id": "s1", "agent_id": "agent", "user_id": "alice"},
            ),
        ),
    )

    pending = await _next_pending_request(service, task)
    assert pending.result_summary == (
        "Tool 'echo' from 'mcp:policy_echo' requires approval for invoke."
    )
    await service.resolve_request(
        pending.request_id,
        ApprovalDecision.APPROVED,
    )
    result = await task

    assert result.ok is True
    assert result.value.structured_content == {"echo": {"text": "auto-agent"}}


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p2
async def test_driver_mcp_policy_ask_active_agent_off_auto_allows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    service = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.get_approval_service",
        lambda: service,
    )
    monkeypatch.setattr(
        "qwenpaw.config.utils.load_config",
        lambda: SimpleNamespace(
            agents=SimpleNamespace(active_agent="active-agent"),
        ),
    )

    def fake_load_agent_config(agent_id: str) -> SimpleNamespace:
        assert agent_id == "active-agent"
        return SimpleNamespace(approval_level="OFF")

    monkeypatch.setattr(
        "qwenpaw.config.config.load_agent_config",
        fake_load_agent_config,
    )
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="ask")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    async with asyncio.timeout(_APPROVAL_WAIT_SECONDS):
        result = await manager.invoke_capability(
            DriverInvocation(
                capability.capability_id,
                {"text": "active-agent"},
                {"session_id": "s1", "user_id": "alice"},
            ),
        )

    assert result.ok is True
    assert result.value.structured_content == {
        "echo": {"text": "active-agent"},
    }
    # pylint: disable=protected-access
    assert not service._pending


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
async def test_driver_mcp_policy_deny_still_blocks_when_session_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="deny")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )

    result = await manager.invoke_capability(
        DriverInvocation(
            capability.capability_id,
            {"text": "blocked"},
            {"session_id": "s1", "agent_id": "agent", "approval_level": "OFF"},
        ),
    )

    assert result.error_type == "driver_policy_denied"
    assert FakeStdIOClient.instances[0].calls == []


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p2
async def test_driver_mcp_policy_allow_session_strict_requires_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_runtime_host,
) -> None:
    patch_mcp_runtime_clients(monkeypatch)
    service = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.get_approval_service",
        lambda: service,
    )
    manager = await _registry_with_policy(
        tmp_path,
        [PolicyRule(subject="*", effect="allow")],
        mcp_runtime_host,
    )
    capability = next(
        item
        for item in await manager.list_capabilities(kind="tool")
        if item.name == "echo"
    )
    task = asyncio.create_task(
        manager.invoke_capability(
            DriverInvocation(
                capability.capability_id,
                {"text": "strict"},
                {
                    "session_id": "s1",
                    "agent_id": "agent",
                    "approval_level": "STRICT",
                },
            ),
        ),
    )

    pending = await _next_pending_request(service, task)
    assert pending.result_summary == (
        "Tool 'echo' from 'mcp:policy_echo' requires approval for invoke."
    )
    await service.resolve_request(
        pending.request_id,
        ApprovalDecision.APPROVED,
    )
    result = await task

    assert result.ok is True
    assert result.value.structured_content == {"echo": {"text": "strict"}}
