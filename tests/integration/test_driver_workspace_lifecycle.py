# -*- coding: utf-8 -*-
# Imported pytest fixtures are explicit re-exports for fixture discovery.
# pylint: disable=redefined-outer-name
import asyncio
import os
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


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
@pytest.mark.parametrize("cancel_first_waiter", [False, True])
async def test_config_refresh_waits_for_retired_retry_cleanup(
    cancel_first_waiter,
    tmp_path,
    mcp_runtime_host,
    monkeypatch,
):
    """A card edit must survive pending cleanup and a cancelled waiter."""
    # pylint: disable=protected-access
    from qwenpaw.app import driver_runtime_service

    monkeypatch.setattr(
        driver_runtime_service,
        "_MCP_RETRY_DELAYS",
        (0, 0),
    )
    patch_mcp_runtime_clients(monkeypatch)
    workspace = Workspace("cleanup", str(tmp_path / "cleanup"))
    card = _mcp_card("peer")
    path = card_path(
        workspace.workspace_dir / "drivers",
        card.name,
        protocol="mcp",
    )
    dump_card(card, path)
    attempts = []
    retry_client = None
    closing = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()
    waiters = []

    async def connect(client, **_kwargs):
        nonlocal retry_client
        attempts.append(client.kwargs["command"])
        if len(attempts) == 2:
            retry_client = client
        if client.kwargs["command"] == "fake-mcp":
            raise TimeoutError
        client.is_connected = True

    async def close(client, ignore_errors=True):
        del ignore_errors
        if client is retry_client:
            closing.set()
            await release.wait()
            closed.set()
        client.is_connected = False

    async def list_tools(_client):
        return []

    monkeypatch.setattr(FakeStdIOClient, "connect", connect)
    monkeypatch.setattr(FakeStdIOClient, "close", close)
    monkeypatch.setattr(FakeStdIOClient, "list_tools", list_tools)

    try:
        service = await _start_driver_service(workspace, mcp_runtime_host)
        await asyncio.wait_for(closing.wait(), 3)
        watcher = service.watcher
        # Advance the genuine watcher manually to avoid unrelated poll ticks.
        await watcher.stop()
        before = watcher._last_snapshot.copy()
        retry = service._mcp_retries[card.name].task
        assert attempts == ["fake-mcp", "fake-mcp"]
        assert len(service.manager._closing) == 1
        cleanup = next(iter(service.manager._closing.values()))
        assert not cleanup.done()

        replacement = replace(card, endpoint={"command": "replacement"})
        dump_card(replacement, path)
        assert await watcher._snapshot() != before
        first = asyncio.create_task(watcher._check_once())
        waiters.append(first)
        await asyncio.wait_for(
            asyncio.gather(retry, return_exceptions=True),
            3,
        )
        done, _ = await asyncio.wait({first}, timeout=0.05)
        assert first not in done
        assert not cleanup.done()
        assert attempts == ["fake-mcp", "fake-mcp"]

        if cancel_first_waiter:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert not cleanup.done()
            assert watcher._last_snapshot == before
            latest = replace(card, endpoint={"command": "latest"})
            dump_card(latest, path)
            second = asyncio.create_task(watcher._check_once())
            waiters.append(second)
            done, _ = await asyncio.wait({second}, timeout=0.05)
            assert second not in done
            assert not cleanup.done()
            assert attempts == ["fake-mcp", "fake-mcp"]
        else:
            second = first

        release.set()
        await asyncio.wait_for(second, 3)
        assert closed.is_set()
        assert cleanup.done()
        assert await _active_driver_names(service) == ["peer"]
        assert attempts == ["fake-mcp", "fake-mcp"] + [
            "latest" if cancel_first_waiter else "replacement",
        ]
        assert watcher._last_snapshot == await watcher._snapshot()
        assert all(not client.calls for client in FakeStdIOClient.instances)
    finally:
        release.set()
        await asyncio.gather(*waiters, return_exceptions=True)


def _write_changed_card(card, path):
    """Give the synthetic watcher edit a distinct file timestamp."""
    previous = path.stat().st_mtime_ns
    dump_card(card, path)
    os.utime(path, ns=(path.stat().st_atime_ns, previous + 1_000_000_000))


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.p1
@pytest.mark.parametrize("case", ["same_source", "unrelated", "failed"])
async def test_config_refresh_after_cancelled_replacement_cleanup(
    case,
    tmp_path,
    mcp_runtime_host,
    monkeypatch,
):
    """A cancelled ordinary refresh leaves its own pending cleanup intact."""
    # pylint: disable=protected-access
    patch_mcp_runtime_clients(monkeypatch)
    workspace = Workspace("cleanup", str(tmp_path / "cleanup"))
    cards_dir = workspace.workspace_dir / "drivers"
    peer = _mcp_card("peer")
    other = replace(
        _mcp_card("other"),
        endpoint={"command": "other-initial"},
    )
    peer_path = card_path(cards_dir, peer.name, protocol="mcp")
    other_path = card_path(cards_dir, other.name, protocol="mcp")
    dump_card(peer, peer_path)
    dump_card(other, other_path)
    attempts = []
    closing = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()
    close_failures = []
    waiters = []
    cleanup = None

    async def connect(client, **_kwargs):
        command = client.kwargs["command"]
        attempts.append(command)
        if command == "replacement-fails":
            raise TimeoutError("synthetic replacement open failed")
        client.is_connected = True

    async def close(client, ignore_errors=True):
        del ignore_errors
        if client.kwargs["command"] == "replacement-fails":
            closing.set()
            await release.wait()
            if case == "failed" and not close_failures:
                close_failures.append(True)
                raise RuntimeError("synthetic cleanup failed once")
            closed.set()
        client.is_connected = False

    async def list_tools(_client):
        return []

    monkeypatch.setattr(FakeStdIOClient, "connect", connect)
    monkeypatch.setattr(FakeStdIOClient, "close", close)
    monkeypatch.setattr(FakeStdIOClient, "list_tools", list_tools)

    try:
        service = await _start_driver_service(workspace, mcp_runtime_host)
        watcher = service.watcher
        await watcher.stop()
        initial_snapshot = watcher._last_snapshot.copy()
        assert sorted(await _active_driver_names(service)) == ["other", "peer"]
        assert sorted(attempts) == ["fake-mcp", "other-initial"]

        replacement = replace(
            peer,
            endpoint={"command": "replacement-fails"},
        )
        _write_changed_card(replacement, peer_path)
        assert await watcher._snapshot() != initial_snapshot
        first = asyncio.create_task(watcher._check_once())
        waiters.append(first)
        await asyncio.wait_for(closing.wait(), 3)
        closing_peer = [
            (handler, task)
            for handler, task in service.manager._closing.items()
            if handler.name == peer.name
        ]
        assert len(closing_peer) == 1
        retiring_handler, cleanup = closing_peer[0]
        assert not cleanup.done()

        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not cleanup.done()
        assert not closed.is_set()
        assert watcher._last_snapshot == initial_snapshot

        if case == "unrelated":
            latest_other = replace(
                other,
                endpoint={"command": "other-latest"},
            )
            _write_changed_card(latest_other, other_path)
            # Use the same ordinary config refresh API for a separate source;
            # the watcher itself intentionally processes names sequentially.
            await asyncio.wait_for(service.refresh_driver(other.name), 3)
            assert attempts.count("other-latest") == 1
            assert not cleanup.done()
            assert not closed.is_set()
            assert sorted(await _active_driver_names(service)) == [
                "other",
                "peer",
            ]
            release.set()
            await asyncio.wait_for(asyncio.shield(cleanup), 3)
            assert closed.is_set()
        else:
            latest = replace(peer, endpoint={"command": "peer-latest"})
            _write_changed_card(latest, peer_path)
            assert await watcher._snapshot() != initial_snapshot
            second = asyncio.create_task(watcher._check_once())
            waiters.append(second)
            done, _ = await asyncio.wait({second}, timeout=0.2)
            assert "peer-latest" not in attempts

            if case == "same_source":
                assert second not in done, (
                    "latest config refresh completed while its own "
                    "retired replacement cleanup remained pending"
                )
            release.set()
            await asyncio.wait_for(second, 3)
            result = (
                await asyncio.gather(cleanup, return_exceptions=True)
            )[0]
            if case == "failed":
                assert isinstance(result, RuntimeError)
                assert close_failures == [True]
                assert retiring_handler in service.manager._failed_cleanup
                with pytest.raises(RuntimeError, match="cleanup has not stopped"):
                    await service.refresh_driver(peer.name)
                assert "peer-latest" not in attempts
            else:
                assert result is None
                assert closed.is_set()
                assert attempts.count("peer-latest") == 1
                assert (
                    service.manager._handlers[peer.name].card.endpoint
                    == latest.endpoint
                )
                assert watcher._last_snapshot == await watcher._snapshot()
            assert sorted(await _active_driver_names(service)) == [
                "other",
                "peer",
            ]
        assert attempts.count("replacement-fails") == 1
        assert all(not client.calls for client in FakeStdIOClient.instances)
    finally:
        release.set()
        await asyncio.gather(*waiters, return_exceptions=True)
        if cleanup is not None:
            await asyncio.gather(cleanup, return_exceptions=True)
