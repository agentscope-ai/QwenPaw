# -*- coding: utf-8 -*-
# Imported pytest fixtures are explicit re-exports for fixture discovery.
# pylint: disable=redefined-outer-name
import asyncio
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from qwenpaw.app.workspace import Workspace
from qwenpaw.drivers.contracts import DriverCard
from qwenpaw.drivers.storage import card_path, dump_card
from tests.integration.driver_mcp_fakes import (
    FakeHttpClient,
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


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
async def test_startup_retries_are_bounded(
    tmp_path,
    mcp_runtime_host,
    monkeypatch,
    caplog,
):
    from qwenpaw.app import driver_runtime_service

    monkeypatch.setattr(
        driver_runtime_service,
        "_MCP_RETRY_DELAYS",
        (0, 0),
        raising=False,
    )
    patch_mcp_runtime_clients(monkeypatch)
    workspace = Workspace("bounded", str(tmp_path / "bounded"))
    attempts = Counter()
    active, peak = 0, 0
    release = asyncio.Event()
    two_retrying = asyncio.Event()

    async def timeout(client, **_kwargs):
        nonlocal active, peak
        name = client.kwargs["name"]
        attempts[name] += 1
        if name == "invalid":
            raise ValueError("Invalid test configuration")
        if name == "remote":
            raise TimeoutError
        if attempts[name] > 1:
            active += 1
            peak = max(peak, active)
            try:
                if active == 2:
                    two_retrying.set()
                await release.wait()
            finally:
                active -= 1
        raise TimeoutError

    monkeypatch.setattr(FakeStdIOClient, "connect", timeout)
    monkeypatch.setattr(FakeHttpClient, "connect", timeout)
    cards = [_mcp_card(f"peer-{i}") for i in range(5)]
    cards += [
        _mcp_card("invalid"),
        DriverCard(
            "remote",
            "mcp",
            {"transport": "sse", "url": "https://example.invalid"},
        ),
    ]
    for card in cards:
        dump_card(
            card,
            card_path(
                workspace.workspace_dir / "drivers",
                card.name,
                protocol="mcp",
            ),
        )
    service = await _start_driver_service(workspace, mcp_runtime_host)
    try:
        await asyncio.wait_for(two_retrying.wait(), 3)
        # A second activation of the five pending cards should share their
        # retries. It re-attempts the unrelated HTTP and invalid cards once.
        await service.activate_protocol("mcp", allow_parallel=True)
    finally:
        release.set()
    async with asyncio.timeout(3):
        while service.manager is not None:
            await asyncio.sleep(0.01)
    assert attempts == {
        **{f"peer-{i}": 3 for i in range(5)},
        "invalid": 2,
        "remote": 2,
    }
    assert peak == 2
    assert caplog.text.count("automatic retries stopped") == 5
    assert not await _active_driver_names(service)


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
@pytest.mark.parametrize(
    "change",
    ["disable", "replace", "delete", "suspend", "shutdown"],
)
async def test_cancel_inflight_startup_retry(
    change,
    tmp_path,
    mcp_runtime_host,
    monkeypatch,
):
    from qwenpaw.app import driver_runtime_service

    monkeypatch.setattr(
        driver_runtime_service,
        "_MCP_RETRY_DELAYS",
        (0, 0),
        raising=False,
    )
    patch_mcp_runtime_clients(monkeypatch)
    workspace = Workspace("changed", str(tmp_path / "changed"))
    card = _mcp_card("peer")
    path = card_path(
        workspace.workspace_dir / "drivers",
        card.name,
        protocol="mcp",
    )
    dump_card(card, path)
    attempts = []
    retrying = asyncio.Event()
    cancelled = asyncio.Event()

    async def connect(client, **_kwargs):
        attempts.append(client.kwargs["command"])
        if len(attempts) == 1:
            raise TimeoutError
        if len(attempts) == 2:
            retrying.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                # A slow transport might still return success after cancellation.
                cancelled.set()
        client.is_connected = True

    monkeypatch.setattr(FakeStdIOClient, "connect", connect)
    service = await _start_driver_service(workspace, mcp_runtime_host)
    await asyncio.wait_for(retrying.wait(), 3)
    if change == "shutdown":
        await service.shutdown_all()
    elif change == "suspend":
        await service.deactivate_protocol("mcp")
    elif change == "delete":
        await service.delete_driver(card.name)
    else:
        if change == "replace":
            card = replace(card, endpoint={"command": "replacement"})
        else:
            card = replace(card, enabled=False)
        dump_card(card, path)
        await service.watcher._check_once()
    assert cancelled.is_set()
    assert attempts == ["fake-mcp", "fake-mcp"] + (
        ["replacement"] if change == "replace" else []
    )
    assert await _active_driver_names(service) == (
        ["peer"] if change == "replace" else []
    )
    assert all(not client.calls for client in FakeStdIOClient.instances)
