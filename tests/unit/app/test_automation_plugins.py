# -*- coding: utf-8 -*-
"""Workspace clock subscriptions coexist with user jobs across reloads."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw.app import subscriptions
from qwenpaw.app.app_services import AppServiceManager
from qwenpaw.app.automation import Automation, heartbeat as pulse, schedule
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.multi_agent_manager import MultiAgentManager
from qwenpaw.app.subscription_store import SubscriptionSpec
from qwenpaw.app.workspace_registry import WorkspaceRegistry

from . import test_cron_reload
from .conftest import make_cron_job_spec

cron_workspace = test_cron_reload.cron_workspace


@pytest.fixture
async def clocks(tmp_path, monkeypatch, cron_workspace):
    """Use real schedulers and SQLite, with no driver or model required."""
    monkeypatch.setattr("qwenpaw.constant.WORKING_DIR", tmp_path)
    current, _, _ = cron_workspace("agent")
    candidate, _, _ = cron_workspace("agent")
    profile = SimpleNamespace(
        enabled=True,
        workspace_dir=str(current.workspace_dir),
    )
    config = SimpleNamespace(
        agents=SimpleNamespace(profiles={current.agent_id: profile}),
    )
    monkeypatch.setattr(subscriptions, "load_config", lambda: config)
    monkeypatch.setattr(
        "qwenpaw.app.multi_agent_manager.load_config",
        lambda: config,
    )
    services = AppServiceManager()
    manager = MultiAgentManager()
    manager.agents[current.agent_id] = current
    manager._create_workspace = lambda **kwargs: candidate
    chat = ChatSpec(session_id="room", user_id="owner", channel="console")
    for workspace in (current, candidate):
        workspace.set_manager(manager)
        workspace.set_app_services(services)
        workspace._service_manager.services["chat_manager"] = SimpleNamespace(
            get_chat=AsyncMock(return_value=chat),
        )
        workspace.deliver = AsyncMock(wraps=workspace.deliver)
    services.events.start(manager)
    try:
        await current.start()
        manager._publish_workspace_ready(current)
        yield services.events, manager, current, chat
    finally:
        await services.stop()
        await manager.stop_all()


def assert_reference(workspace, chat, topic, data):
    workspace.deliver.assert_awaited_once()
    notice = workspace.deliver.await_args.args[0]
    assert notice.payload.topic == topic
    assert notice.payload.data == data
    assert notice.session_id == chat.id
    assert workspace.sessions.input_receipt(notice).awaiting_execution
    assert not workspace.sessions.active_run(chat.id)


async def test_schedule_works_without_other_providers(tmp_path, monkeypatch):
    monkeypatch.setattr("qwenpaw.constant.WORKING_DIR", tmp_path)
    monkeypatch.setattr(
        "qwenpaw.app.crons.heartbeat.get_heartbeat_config",
        lambda _: SimpleNamespace(enabled=True, every="5m"),
    )
    with pytest.raises(ValueError, match="requires"):
        Automation(pulse)
    services = AppServiceManager(
        automation=Automation(schedule),
    )
    manager = WorkspaceRegistry(app_services=services)
    workspace = manager._create_workspace("clock", str(tmp_path / "clock"))
    components = workspace._service_manager
    try:
        await services.start(manager)
        assert [s["source"] for s in services.events.sources()] == [
            "system:schedule",
        ]
        await components._start_service(components.descriptors["cron_manager"])
        cron = workspace.cron_manager
        await cron.create_or_replace_job(make_cron_job_spec(enabled=False))
        [job] = cron._scheduler.get_jobs()
        assert job.id == "job-1"
    finally:
        await components.stop_all()
        await services.stop()


async def test_schedule_survives_reload_and_unsubscribes_only_its_job(clocks):
    events, manager, old, chat = clocks
    # Drive callbacks directly so a wall-clock boundary cannot add a tick.
    old.cron_manager._scheduler.pause()
    await old.cron_manager.create_or_replace_job(
        make_cron_job_spec(job_id="user-job", enabled=False),
    )
    spec = SubscriptionSpec(
        source="system:schedule",
        topic="schedule.tick",
        parameters={"cron": "*/5 * * * *"},
    )
    async with asyncio.timeout(5):
        rule = await events.subscribe(old, chat, spec)
        assert await events.subscribe(old, chat, spec) == rule
        await events.flush()
        assert await manager.reload_agent(old.agent_id)
        current = await manager.get_agent(old.agent_id)
        scheduler = current.cron_manager._scheduler
        scheduler.pause()
        await events.flush()
        [tick] = [job for job in scheduler.get_jobs() if job.id != "user-job"]
        other = await events.subscribe(
            current,
            chat,
            spec.model_copy(update={"parameters": {"cron": "0 * * * *"}}),
        )
        await events.flush()
        await tick.func(*tick.args, **tick.kwargs)
        assert_reference(current, chat, "schedule.tick", spec.parameters)
        assert await events.unsubscribe(current, chat, rule["id"])
        assert scheduler.get_job(tick.id) is None
        assert len(scheduler.get_jobs()) == 2
        assert await events.unsubscribe(current, chat, other["id"])
        assert scheduler.get_job("user-job").next_run_time is None
        [job] = await current.cron_manager.list_jobs()
        assert job.id == "user-job" and not job.enabled


async def test_manual_heartbeat_publishes_only_to_subscribed_chat(
    clocks,
    monkeypatch,
):
    events, _, workspace, chat = clocks
    heartbeat = AsyncMock()
    monkeypatch.setattr(
        "qwenpaw.app.crons.heartbeat.run_heartbeat_once",
        heartbeat,
    )
    await events.subscribe(
        workspace,
        chat,
        SubscriptionSpec(source="system:heartbeat", topic="heartbeat.tick"),
    )
    cron = workspace.cron_manager
    async with asyncio.timeout(5):
        cron.run_heartbeat_now()
        await asyncio.gather(*cron.snapshot_active_tasks().values())
    heartbeat.assert_awaited_once()
    assert_reference(workspace, chat, "heartbeat.tick", {})
