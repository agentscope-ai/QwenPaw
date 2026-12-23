# -*- coding: utf-8 -*-
"""Cancellation-safe workspace service lifecycle tests."""

# pylint: disable=protected-access,redefined-outer-name
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app.workspace.service_manager import (
    ServiceDescriptor,
    ServiceManager,
)
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.app.workspace.workspace import _memory_manager_reuse_compatible
from qwenpaw.app.chats.storage_factory import create_transcript_catalog
from qwenpaw.config.config import AgentProfileConfig
from qwenpaw.constant import WORKING_DIR
from qwenpaw.memory import MemoryBackendContext


async def _wait_for(event: threading.Event) -> None:
    while not event.is_set():
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_transcript_factory_keeps_workspace_lifetime(
    tmp_path,
    monkeypatch,
):
    created = []

    def create(*args, **kwargs):
        store = create_transcript_catalog(*args, **kwargs)
        created.append(store)
        return store

    monkeypatch.setattr(
        "qwenpaw.app.chats.storage_factory.create_transcript_catalog",
        create,
    )
    monkeypatch.setattr(
        "qwenpaw.app.workspace.workspace.load_agent_config",
        lambda agent_id: AgentProfileConfig(id=agent_id, name="Agent"),
    )
    workspace = Workspace("agent-1", str(tmp_path))
    manager = workspace._service_manager
    descriptor = manager.descriptors["transcript_store"]
    await manager._start_service(descriptor)
    store = workspace.transcript_store
    replacement = Workspace("agent-1", str(tmp_path))
    next_manager = replacement._service_manager
    try:
        store.start_turn(
            session_id="session",
            user_id="user",
            channel="console",
            turn_id="turn",
        )
        await manager.stop_all()
        await next_manager.set_reusable("transcript_store", store)
        await next_manager._start_service(
            next_manager.descriptors["transcript_store"],
        )
        assert created == [store]
        assert replacement.transcript_store is store
        assert store.has_session(
            session_id="session",
            user_id="user",
            channel="console",
        )
    finally:
        await next_manager.stop_all(final=True)
        await manager.stop_all(final=True)

    with pytest.raises(RuntimeError, match="closed"):
        store.has_session(
            session_id="session",
            user_id="user",
            channel="console",
        )


@pytest.fixture
def workspace(monkeypatch, tmp_path) -> Workspace:
    instance = Workspace("agent-1", str(tmp_path))
    instance._service_manager = ServiceManager(instance)
    monkeypatch.setattr(
        "qwenpaw.app.workspace.workspace.load_agent_config",
        lambda agent_id: AgentProfileConfig(id=agent_id, name="Agent"),
    )
    monkeypatch.setattr(instance, "_migrate_legacy_weixin_data", lambda: None)
    return instance


def _register(
    workspace: Workspace,
    name: str,
    service_class=None,
    **kwargs,
) -> None:
    workspace._service_manager.register(
        ServiceDescriptor(
            name=name,
            service_class=service_class,
            **kwargs,
        ),
    )


@pytest.mark.asyncio
async def test_required_clean_stop_failure_is_propagated():
    manager = ServiceManager(SimpleNamespace(agent_id="agent-1"))
    service = SimpleNamespace(
        stop=AsyncMock(side_effect=RuntimeError("worker is still alive")),
    )
    descriptor = ServiceDescriptor(
        name="mail_monitor",
        stop_method="stop",
        require_clean_stop=True,
    )
    manager.register(descriptor)
    manager.services[descriptor.name] = service

    with pytest.raises(RuntimeError, match="worker is still alive"):
        await manager.stop_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("async_stop", [True, False])
async def test_required_clean_stop_false_result_is_propagated(async_stop):
    manager = ServiceManager(SimpleNamespace(agent_id="agent-1"))

    if async_stop:
        stop = AsyncMock(return_value=False)
    else:

        def stop():
            return False

    service = SimpleNamespace(stop=stop)
    descriptor = ServiceDescriptor(
        name="memory_manager",
        stop_method="stop",
        require_clean_stop=True,
    )
    manager.register(descriptor)
    manager.services[descriptor.name] = service

    with pytest.raises(RuntimeError, match="reported an incomplete stop"):
        await manager.stop_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("async_stop", [True, False])
async def test_stop_cancellation_is_propagated_after_siblings(async_stop):
    manager = ServiceManager(SimpleNamespace(agent_id="agent-1"))
    sibling_stop = AsyncMock()

    if async_stop:
        cancelled_stop = AsyncMock(side_effect=asyncio.CancelledError)
    else:

        def cancelled_stop():
            raise asyncio.CancelledError

    services = {
        "memory_manager": SimpleNamespace(close=cancelled_stop),
        "sibling": SimpleNamespace(close=sibling_stop),
    }
    for name, service in services.items():
        descriptor = ServiceDescriptor(
            name=name,
            stop_method="close",
            require_clean_stop=name == "memory_manager",
        )
        manager.register(descriptor)
        manager.services[name] = service

    with pytest.raises(asyncio.CancelledError):
        await manager.stop_all(final=True)

    sibling_stop.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_stop_cancellation_does_not_commit_workspace_stopped(workspace):
    class CancelledMemory:
        async def close(self):
            raise asyncio.CancelledError

    _register(
        workspace,
        "memory_manager",
        stop_method="close",
        require_clean_stop=True,
    )
    workspace._service_manager.services["memory_manager"] = CancelledMemory()
    workspace._started = True

    with pytest.raises(asyncio.CancelledError):
        await workspace.stop()

    assert workspace._started


@pytest.mark.asyncio
@pytest.mark.parametrize("present", [True, False])
async def test_reused_service_can_be_rejected_by_configuration(present):
    workspace = SimpleNamespace(agent_id="agent-1", marker="new")
    manager = ServiceManager(workspace)

    class Service:
        marker = "old"

    service = Service() if present else None
    manager.register(
        ServiceDescriptor(
            name="memory_manager",
            service_class=Service,
            reusable=True,
            reuse_compatibility=lambda ws, instance: (
                ws.marker == instance.marker
            ),
        ),
    )
    manager.services["memory_manager"] = service
    manager.reused_services.add("memory_manager")

    await manager.start_all()

    assert "memory_manager" not in manager.reused_services
    assert manager.services["memory_manager"] is not service


def test_memory_reuse_requires_identical_backend_configuration(tmp_path):
    instance = SimpleNamespace(
        context=MemoryBackendContext(
            agent_id="agent-1",
            working_dir=tmp_path,
            host_working_dir=WORKING_DIR,
            backend_config={
                "base_url": "http://old.example",
                "scope_id": "agent:one",
            },
        ),
    )
    config = SimpleNamespace(
        running=SimpleNamespace(
            memory_manager_backend="remote-memory",
            memory_backend_configs={
                "remote-memory": {
                    "base_url": "http://new.example",
                    "scope_id": "agent:one",
                },
            },
        ),
    )
    workspace = SimpleNamespace(
        agent_id="agent-1",
        workspace_dir=tmp_path,
        config=config,
    )

    assert not _memory_manager_reuse_compatible(workspace, instance)


@pytest.mark.parametrize(
    ("language", "token_estimate_divisor"),
    [("zh", 4.0), ("en", 3.0)],
)
def test_memory_reuse_requires_identical_runtime_context(
    tmp_path,
    language,
    token_estimate_divisor,
):
    instance = SimpleNamespace(
        context=MemoryBackendContext(
            agent_id="agent-1",
            working_dir=tmp_path,
            host_working_dir=WORKING_DIR,
            backend_config={},
            language="en",
            token_estimate_divisor=4.0,
        ),
    )
    config = SimpleNamespace(
        language=language,
        running=SimpleNamespace(
            memory_manager_backend="remote-memory",
            memory_backend_configs={"remote-memory": {}},
            light_context_config=SimpleNamespace(
                token_count_estimate_divisor=token_estimate_divisor,
            ),
        ),
    )
    workspace = SimpleNamespace(
        agent_id="agent-1",
        workspace_dir=tmp_path,
        config=config,
    )

    assert not _memory_manager_reuse_compatible(workspace, instance)


@pytest.mark.asyncio
async def test_candidate_cleanup_preserves_only_borrowed_services():
    manager = ServiceManager(SimpleNamespace(agent_id="agent-1"))
    services = {
        name: SimpleNamespace(close=AsyncMock())
        for name in ("borrowed", "candidate_owned", "ordinary")
    }
    for name, service in services.items():
        manager.register(
            ServiceDescriptor(
                name=name,
                stop_method="close",
                reusable=name != "ordinary",
            ),
        )
        manager.services[name] = service
    manager.reused_services.add("borrowed")

    await manager.stop_all(final=True, preserve_reused=True)

    services["borrowed"].close.assert_not_awaited()
    services["candidate_owned"].close.assert_awaited_once_with()
    services["ordinary"].close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_workspace_cleans_up_after_partial_start_failure(workspace):
    closed = AsyncMock()

    class Started:
        async def start(self):
            return None

        async def close(self):
            await closed()

    class Failing:
        async def start(self):
            raise RuntimeError("later service failed")

    _register(
        workspace,
        "started",
        Started,
        start_method="start",
        stop_method="close",
        priority=1,
        concurrent_init=False,
    )
    _register(
        workspace,
        "failing",
        Failing,
        start_method="start",
        priority=2,
        concurrent_init=False,
    )

    with pytest.raises(RuntimeError, match="later service failed"):
        await workspace.start()

    closed.assert_awaited_once_with()
    assert not workspace._started
    assert not workspace._start_attempted


@pytest.mark.asyncio
async def test_concurrent_failure_cancels_sibling_before_cleanup(workspace):
    slow_entered = asyncio.Event()
    slow_cancelled = asyncio.Event()
    closed = AsyncMock()

    class Slow:
        async def start(self):
            slow_entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                slow_cancelled.set()
                raise

        async def close(self):
            await closed()

    class Failing:
        async def start(self):
            await slow_entered.wait()
            raise RuntimeError("concurrent service failed")

    for name, service_class, stop_method in (
        ("slow", Slow, "close"),
        ("failing", Failing, None),
    ):
        _register(
            workspace,
            name,
            service_class,
            start_method="start",
            stop_method=stop_method,
            priority=1,
        )

    with pytest.raises(RuntimeError, match="concurrent service failed"):
        await workspace.start()

    assert slow_cancelled.is_set()
    closed.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking_phase", ["constructor", "start"])
async def test_cleanup_waits_for_sync_lifecycle_work(
    workspace,
    blocking_phase,
):
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    closed = threading.Event()

    class Slow:
        def __init__(self):
            if blocking_phase == "constructor":
                entered.set()
                release.wait()
                finished.set()

        def start(self):
            if blocking_phase == "start":
                entered.set()
                release.wait()
                finished.set()

        def close(self):
            assert finished.is_set()
            closed.set()

    class Failing:
        async def start(self):
            await _wait_for(entered)
            raise RuntimeError("concurrent service failed")

    _register(
        workspace,
        "slow",
        Slow,
        start_method="start",
        stop_method="close",
        priority=1,
    )
    _register(
        workspace,
        "failing",
        Failing,
        start_method="start",
        priority=1,
    )

    task = asyncio.create_task(workspace.start())
    await _wait_for(entered)
    await asyncio.sleep(0)
    try:
        assert not task.done()
        assert not closed.is_set()
    finally:
        release.set()

    with pytest.raises(RuntimeError, match="concurrent service failed"):
        await task
    assert finished.is_set()
    assert closed.is_set()
    assert "slow" in workspace._service_manager.services


@pytest.mark.asyncio
async def test_published_async_factory_is_cleaned_on_sibling_failure(
    workspace,
):
    published = asyncio.Event()
    closed = AsyncMock()

    async def slow_factory(_workspace, _service, publish):
        publish(SimpleNamespace(close=closed))
        published.set()
        await asyncio.Event().wait()

    async def failing_factory(_workspace, _service, _publish):
        await published.wait()
        raise RuntimeError("factory failed")

    for name, factory, stop_method in (
        ("slow", slow_factory, "close"),
        ("failing", failing_factory, None),
    ):
        _register(
            workspace,
            name,
            post_init=factory,
            stop_method=stop_method,
            priority=1,
        )

    with pytest.raises(RuntimeError, match="factory failed"):
        await workspace.start()

    closed.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_optional_service_is_cleaned_before_removal():
    manager = ServiceManager(SimpleNamespace(agent_id="agent-1"))
    closed = AsyncMock()

    async def failing_factory(_workspace, _service, publish):
        publish(SimpleNamespace(close=closed))
        raise RuntimeError("optional startup failed")

    manager.register(
        ServiceDescriptor(
            name="optional",
            post_init=failing_factory,
            stop_method="close",
            optional=True,
        ),
    )

    await manager.start_all()

    closed.assert_awaited_once_with()
    assert "optional" not in manager.services


@pytest.mark.asyncio
async def test_fatal_exception_from_optional_service_aborts_startup():
    manager = ServiceManager(SimpleNamespace(agent_id="agent-1"))

    class FatalConfigurationError(RuntimeError):
        pass

    class FailingService:
        def __init__(self):
            raise FatalConfigurationError("configured backend is unavailable")

    manager.register(
        ServiceDescriptor(
            name="optional",
            service_class=FailingService,
            optional=True,
            fatal_exceptions=(FatalConfigurationError,),
        ),
    )

    with pytest.raises(
        FatalConfigurationError,
        match="configured backend is unavailable",
    ):
        await manager.start_all()


@pytest.mark.asyncio
async def test_optional_cleanup_failure_remains_retryable(workspace):
    close_attempts = 0

    async def close():
        nonlocal close_attempts
        close_attempts += 1
        raise RuntimeError("optional cleanup failed")

    service = SimpleNamespace(close=close)

    async def failing_factory(_workspace, _service, publish):
        publish(service)
        raise RuntimeError("optional startup failed")

    _register(
        workspace,
        "optional",
        post_init=failing_factory,
        stop_method="close",
        optional=True,
    )

    with pytest.raises(RuntimeError, match="optional cleanup failed"):
        await workspace.start()
    assert close_attempts == 2
    assert workspace._start_attempted
    assert workspace._service_manager.services["optional"] is service

    with pytest.raises(RuntimeError, match="optional cleanup failed"):
        await workspace.stop(final=True, preserve_reused=True)
    assert close_attempts == 3
    assert workspace._start_attempted


@pytest.mark.asyncio
async def test_workspace_cleanup_survives_repeated_cancellation(workspace):
    start_entered = asyncio.Event()
    close_entered = asyncio.Event()
    release_close = asyncio.Event()
    close_finished = asyncio.Event()

    class Blocking:
        async def start(self):
            start_entered.set()
            await asyncio.Event().wait()

        async def close(self):
            close_entered.set()
            await release_close.wait()
            close_finished.set()

    _register(
        workspace,
        "blocking",
        Blocking,
        start_method="start",
        stop_method="close",
        concurrent_init=False,
    )

    task = asyncio.create_task(workspace.start())
    await start_entered.wait()
    task.cancel("initial cancellation")
    await close_entered.wait()
    task.cancel("repeated cancellation")
    await asyncio.sleep(0)

    assert not task.done()
    release_close.set()
    with pytest.raises(asyncio.CancelledError, match="initial cancellation"):
        await task
    assert close_finished.is_set()
    assert not workspace._started
    assert not workspace._start_attempted
