# -*- coding: utf-8 -*-
"""Background jobs route only to their direct caller's authorized rules."""

import asyncio
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwenpaw import constant
from qwenpaw.app import outputs, subscription_store, subscriptions, task_store
from qwenpaw.app.app_services.app_service_manager import AppServiceManager
from qwenpaw.app.automation import jobs
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.sessions import SessionRegistry, delivery
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.app.subscription_store import SubscriptionSpec
from qwenpaw.app.task_notification_delivery import _NotificationSweep
from qwenpaw.runtime.session_input import SessionInput
from qwenpaw.schemas import AgentRequest, AgentResponse, Message, TextContent

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class Workspace(SimpleNamespace):
    deliver = delivery.deliver


@pytest.fixture
async def host(tmp_path, monkeypatch):
    monkeypatch.setattr(constant, "WORKING_DIR", tmp_path)
    monkeypatch.setattr(task_store, "_TASKS_PATH", tmp_path / "tasks.json")
    profiles = {"a": SimpleNamespace(enabled=True)}
    config = SimpleNamespace(agents=SimpleNamespace(profiles=profiles))
    monkeypatch.setattr(subscriptions, "load_config", lambda: config)
    monkeypatch.setattr(outputs, "notify_chat", AsyncMock())
    chat = ChatSpec(session_id="room", user_id="owner", channel="console")
    workspace = Workspace(
        agent_id="a",
        config=SimpleNamespace(backend="qwenpaw"),
        sessions=SessionRegistry(),
        app_services=AppServiceManager(),
        chat_manager=SimpleNamespace(get_chat=AsyncMock(return_value=chat)),
        channel_manager=SimpleNamespace(get_channel=AsyncMock()),
    )
    workspace.deliver = AsyncMock(wraps=workspace.deliver)
    manager = SimpleNamespace(get_agent=AsyncMock(return_value=workspace))
    events = workspace.app_services.events
    events.start(manager)
    sweep = _NotificationSweep(partial(jobs.route, events))

    async def scan():
        async with asyncio.timeout(3):
            await sweep.schedule(manager)
            await asyncio.gather(*sweep.in_flight.values())
            await events.flush()

    try:
        yield workspace, chat, events, scan
    finally:
        await sweep.close()
        await workspace.app_services.stop()


async def finish(chat, task_id, state="completed", **fields):
    record = task_store.new_task_record(
        notify_policy=task_store.NOTIFY_POLICY_USER,
        task_id=task_id,
        source="agent",
        caller_agent_id="a",
        caller_chat_id=chat.id,
        caller_session_id=chat.session_id,
        caller_user_id=chat.user_id,
        caller_channel=chat.channel,
        target_agent_id="worker",
        inject=True,
        **fields,
    )
    await task_store.create_task(record)
    _, changed = await task_store.transition_task(
        task_id,
        to_state=state,
        result_summary="analysis",
        result={"raw": "private payload"},
    )
    assert changed


async def test_only_direct_job_rule_receives_one_bounded_result(host):
    workspace, chat, events, scan = host
    spec = SubscriptionSpec(source="system:jobs", topic="job.completed")
    other = chat.model_copy(update={"id": "other", "user_id": "stranger"})
    await events.subscribe(workspace, other, spec)
    rule = await events.subscribe(workspace, chat, spec)
    await finish(
        chat,
        "analysis",
        trigger_path=("review",),
        private_review=True,
        title="private assignment",
    )
    _, changed = await task_store.transition_task(
        "analysis",
        to_state="failed",
    )
    assert not changed
    await scan()
    await scan()
    workspace.deliver.assert_awaited_once()
    envelope = workspace.deliver.await_args.args[0]
    assert envelope.session_id == chat.id
    assert envelope.source.account == rule["id"]
    assert envelope.payload.topic == "job.completed"
    assert envelope.payload.data["task_id"] == "analysis"
    assert envelope.payload.data["summary"] == "analysis"
    assert "private assignment" not in str(envelope.payload.data)
    assert "private payload" not in str(envelope.payload.data)
    assert not workspace.sessions.active_run(chat.id)
    outputs.notify_chat.assert_not_awaited()
    assert await events.unsubscribe(workspace, chat, rule["id"])
    await scan()
    workspace.deliver.assert_awaited_once()


async def test_no_replay_or_private_fallback_and_filtered_jobs_still_report(
    host,
):
    workspace, chat, events, scan = host
    await finish(chat, "before", title="Build")
    await finish(chat, "private", private_review=True)
    rule = await events.subscribe(
        workspace,
        chat,
        SubscriptionSpec(
            source="system:jobs",
            topic="job.completed",
            match={"task_id": "cycle"},
            target="inbox",
        ),
    )
    reports = []

    async def report(request, on_completion):
        reports.append(request._notice.content[0].hint)
        await on_completion(SimpleNamespace(text_content="filtered report"))
        yield AgentResponse(object="response", status="completed")

    workspace.chat_manager.mark_chat_finished = AsyncMock()
    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=report,
    )
    await finish(chat, "filtered", auto_report=True)
    await finish(chat, "cycle", trigger_path=(rule["id"],))
    await scan()
    await scan()
    assert len(reports) == 1 and "filtered" in reports[0]
    notices = {
        call.args[0].payload.data["task_id"]: call.args[0].payload
        for call in workspace.deliver.await_args_list
    }
    assert set(notices) == {"before", "cycle"}
    assert notices["before"].topic == "task_result"
    assert notices["before"].data["title"] == "Build"
    outputs.notify_chat.assert_awaited_once()


@pytest.mark.parametrize("mode", ["inject", "follow_up"])
async def test_only_active_job_delivery_replaces_default_report(host, mode):
    workspace, chat, events, scan = host
    sources = []

    async def report(request, on_completion):
        sources.append(request.request_context["source"])
        await on_completion(SimpleNamespace(text_content="report"))
        yield AgentResponse(object="response", status="completed")

    workspace.chat_manager.mark_chat_finished = AsyncMock()
    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=report,
    )
    await events.subscribe(
        workspace,
        chat,
        SubscriptionSpec(
            source="system:jobs",
            topic="job.completed",
            mode=mode,
        ),
    )
    await finish(chat, "build", auto_report=True)
    for _ in range(3):
        await scan()
        assert await workspace.sessions.wait_all_done(2)
    assert sources == [
        "task_notification" if mode == "inject" else "subscription",
    ]
    outputs.notify_chat.assert_awaited_once()


async def test_explicit_continuation_and_tool_read_do_not_reinject(host):
    workspace, chat, events, scan = host
    requests = []

    async def analyze(request):
        requests.append(request._notice.content[0].hint)
        yield AgentResponse(object="response", status="completed")

    workspace.chat_manager.mark_chat_finished = AsyncMock()
    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=analyze,
    )
    await events.subscribe(
        workspace,
        chat,
        SubscriptionSpec(source="system:jobs", topic="job.completed"),
    )
    await finish(chat, "continue-once", follow_up=True)
    await finish(chat, "already-read")
    await task_store.mark_applied(["already-read"], collected=True)
    await scan()
    await scan()
    assert len(requests) == 1 and "continue-once" in requests[0]
    workspace.deliver.assert_not_awaited()


async def test_delete_retires_only_the_removed_callers_grants(host):
    workspace, chat, _, _ = host
    services = workspace.app_services
    await finish(chat, "review", follow_up=True)
    await finish(chat.model_copy(update={"id": "other"}), "passive")
    await services.chats_changed("a", [])
    assert len(await task_store.list_notifiable()) == 2
    await services.chats_changed("a", [chat.id])
    [remaining] = await task_store.list_notifiable()
    assert remaining["task_id"] == "passive"
    await services.agent_deleted("a")
    assert not await task_store.list_notifiable()


async def test_full_rule_retries_without_blocking_another_result(
    host,
    monkeypatch,
):
    workspace, chat, events, scan = host
    await events.subscribe(
        workspace,
        chat,
        SubscriptionSpec(source="system:jobs", topic="job.completed"),
    )
    monkeypatch.setattr(subscription_store, "MAX_WAITING_NOTICES", 1)
    await finish(chat, "first")
    await scan()
    await finish(chat, "unrelated", "failed")
    await finish(chat, "retry")
    await finish(chat, "auto", auto_report=True)
    await scan()
    assert (await task_store.get_task("auto"))["follow_up"]
    await task_store.mark_applied(["auto"], collected=True)

    def received():
        return [
            (call.args[0].payload.topic, call.args[0].payload.data["task_id"])
            for call in workspace.deliver.await_args_list
        ]

    assert received() == [
        ("job.completed", "first"),
        ("task_result", "unrelated"),
    ]
    monkeypatch.setattr(subscription_store, "MAX_WAITING_NOTICES", 2)
    await scan()
    assert received()[2:] == [("job.completed", "retry")]


@pytest.mark.parametrize("state", ["failed", "timed_out"])
async def test_job_trigger_rechecks_authority_after_busy_turn(host, state):
    workspace, chat, events, scan = host
    gate = asyncio.Event()
    calls = []

    async def busy(_):
        await gate.wait()
        yield AgentResponse(object="response", status="completed")

    async def analyze(request, on_completion):
        calls.append(request._notice.content[0].hint)
        yield AgentResponse(object="response", status="completed")

    workspace.chat_manager.mark_chat_finished = AsyncMock()
    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=analyze,
    )
    await events.subscribe(
        workspace,
        chat,
        SubscriptionSpec(
            source="system:jobs",
            topic="job." + state,
            mode="follow_up",
        ),
    )
    workspace.sessions.start_if_idle(
        chat.id,
        RunRequest(None, busy, workspace),
    )
    try:
        await finish(chat, "blocked", state)
        await finish(chat, "permitted", state)
        await scan()
        assert not calls
        await task_store.update_task("blocked", revoked_at=1)
    finally:
        gate.set()
        assert await workspace.sessions.wait_all_done(2)
    assert len(calls) == 1 and "permitted" in calls[0]
    assert "blocked" not in calls[0]
    workspace.deliver.assert_not_awaited()


@pytest.mark.parametrize("mode", ["reply", "revoked"])
async def test_read_during_review_preserves_only_live_grants(host, mode):
    from qwenpaw.app.routers.console import get_console_chat_task

    workspace, chat, events, scan = host
    calls = []

    async def analyze(request, on_completion):
        calls.append(request)
        caller = await task_store.get_task("report")
        result = await get_console_chat_task("report", caller=caller)
        assert result["result"] == {"raw": "private payload"}
        if mode == "revoked":
            await task_store.update_task("report", revoked_at=1)
        await on_completion(SimpleNamespace(text_content="reviewed"))
        yield AgentResponse(object="response", status="completed")

    workspace.chat_manager.mark_chat_finished = AsyncMock()
    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=analyze,
    )
    await events.subscribe(
        workspace,
        chat,
        SubscriptionSpec(
            source="system:jobs",
            topic="job.completed",
            mode="follow_up",
        ),
    )
    await finish(chat, "report", auto_report=True)
    await scan()
    assert await workspace.sessions.wait_all_done(2)
    await scan()
    assert len(calls) == 1
    assert not (await task_store.get_task("report"))["collected_at"]
    assert outputs.notify_chat.await_count == int(mode != "revoked")


@pytest.mark.parametrize("outcome", ["ok", "revoke", "failed"])
async def test_console_report_batches_unread_results_once_when_idle(
    host,
    outcome,
):
    workspace, chat, _, scan = host
    requests = []

    async def summarize(request, on_completion):
        requests.append(request._notice.content[0].hint)
        if outcome == "failed":
            yield 'data: {"error":"review failed"}\n\n'
            return
        if outcome == "revoke":
            await task_store.update_task("one-job", revoked_at=1)
        await on_completion(SimpleNamespace(text_content="done"))
        yield AgentResponse(object="response", status="completed")

    workspace.chat_manager.mark_chat_finished = AsyncMock()
    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=summarize,
    )
    await finish(chat, "one-job", auto_report=True)
    await finish(chat, "two-jobs", state="timed_out", auto_report=True)
    await finish(chat, "read-job", auto_report=True)
    await scan()
    await task_store.mark_applied(["read-job"], collected=True)
    await finish(chat, "stopped-job", state="cancelled", auto_report=True)
    await scan()
    await scan()
    assert len(requests) == 1
    assert "one-job" in requests[0] and "two-jobs" in requests[0]
    assert "read-job" not in requests[0] and "stopped-job" in requests[0]
    outputs.notify_chat.assert_awaited_once()
    body = outputs.notify_chat.await_args.args[2]
    if outcome == "ok":
        assert body == "done"
    else:
        assert ("one-job" in body) == (outcome == "failed")
        assert "two-jobs · timed_out" in body
        assert "stopped-job · cancelled" in body
        assert "read-job" not in body and "private payload" not in body
    workspace.deliver.assert_not_awaited()


async def test_same_chat_job_reports_existing_answer_without_a_second_turn(
    host,
):
    workspace, chat, _, scan = host
    await task_store.create_task(
        task_store.new_task_record(
            notify_policy=task_store.NOTIFY_POLICY_USER,
            task_id="local",
            caller_agent_id="a",
            caller_chat_id=chat.id,
            caller_session_id=chat.session_id,
            caller_user_id=chat.user_id,
            caller_channel=chat.channel,
            target_chat_id=chat.id,
            notify=True,
            auto_report=True,
        ),
    )
    await task_store.transition_task(
        "local",
        to_state="completed",
        result_summary="Build passed",
    )
    outputs.notify_chat.side_effect = [OSError(), None]
    with pytest.raises(OSError):
        await scan()
    await scan()
    await scan()
    assert outputs.notify_chat.await_count == 2
    outputs.notify_chat.assert_awaited_with(
        workspace,
        chat,
        "Build passed",
        "review",
        "local",
    )
    channel = workspace.channel_manager.get_channel.return_value
    channel.stream_one.assert_not_called()


async def test_user_can_start_a_turn_during_an_automatic_report(host):
    workspace, chat, _, scan = host
    entered = asyncio.Event()
    seen = []

    async def stream(request, on_completion=None):
        if on_completion:
            seen.append("tool")
            await task_store.mark_applied(["job"], collected=True)
            entered.set()
            await asyncio.Event().wait()
        else:
            seen.append(request.input[0].text_content)
        yield AgentResponse(object="response", status="completed")

    workspace.chat_manager.mark_chat_finished = AsyncMock()
    channel = SimpleNamespace(channel="console", stream_one=stream)
    workspace.channel_manager.get_channel.return_value = channel
    await finish(chat, "job", auto_report=True)
    await scan()
    wake = asyncio.create_task(scan())
    question = AgentRequest(
        request_context={"approval_level": "AUTO"},
        channel=chat.channel,
        session_id=chat.session_id,
        user_id=chat.user_id,
        input=[Message(role="user", content=[TextContent(text="Hi")])],
    )
    try:
        async with asyncio.timeout(3):
            await entered.wait()
            receipt, _ = await delivery.receive_channel(
                workspace,
                channel,
                SessionInput.from_request(chat.id, question),
                question,
                start_only=True,
            )
            assert receipt.disposition == "started"
            await wake
            assert await workspace.sessions.wait_all_done(1)
            await scan()
            assert seen == ["tool", "Hi"]
            outputs.notify_chat.assert_awaited_once_with(
                workspace,
                chat,
                "analysis",
                "review",
                "job",
            )
    finally:
        if not wake.done():
            wake.cancel()
        await asyncio.gather(wake, return_exceptions=True)


async def test_migrated_results_do_not_follow_a_recreated_chat(host):
    workspace, chat, _, scan = host
    workspace.chat_manager.get_chat_by_identity = AsyncMock(return_value=chat)
    workspace.chat_manager.mark_chat_finished = AsyncMock()
    seen = []

    async def stream(request, on_completion):
        seen.append(request._notice.content[0].hint)
        yield AgentResponse(object="response", status="completed")

    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=stream,
    )
    for task_id, offset in (("old-job", -1), ("new-job", 1)):
        item = task_store.new_task_record(
            notify_policy=task_store.NOTIFY_POLICY_USER,
            task_id=task_id,
            caller_agent_id="a",
            caller_session_id=chat.session_id,
            caller_user_id=chat.user_id,
            caller_channel=chat.channel,
            follow_up=True,
            auto_report=True,
        )
        item["created_at"] = chat.created_at.timestamp() + offset
        await task_store.create_task(item)
        await task_store.transition_task(task_id, to_state="completed")
    await scan()
    assert len(seen) == 1 and "new-job" in seen[0] and "old-job" not in seen[0]
