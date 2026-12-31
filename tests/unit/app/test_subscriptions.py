# -*- coding: utf-8 -*-
"""Subscription ownership, recovery and session delivery."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from qwenpaw.app import (
    event_producers,
    inbox_store,
    outputs,
    subscription_store,
    subscriptions,
)
from qwenpaw.app.chats.models import Address, ChatSpec
from qwenpaw.app.outputs import notify_chat
from qwenpaw.app.sessions import SessionRegistry, delivery
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.tool_calls import CancelReason
from qwenpaw.app.subscription_store import (
    Binding,
    SubscriptionSpec,
    SubscriptionStore,
)
from qwenpaw.app.subscriptions import EventService
from qwenpaw.plugins.events import EventSpec
from qwenpaw.schemas import AgentResponse

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

SCHEMA = {"type": "object", "required": ["build"]}


@pytest.fixture
def caller(monkeypatch):
    chat = ChatSpec(session_id="room", user_id="owner", channel="console")
    workspace = SimpleNamespace(
        agent_id="a",
        sessions=SessionRegistry(),
        chat_manager=SimpleNamespace(
            get_chat=AsyncMock(return_value=chat),
            mark_chat_finished=AsyncMock(),
        ),
        channel_manager=SimpleNamespace(get_channel=AsyncMock()),
        config=SimpleNamespace(backend="qwenpaw"),
    )
    workspace.deliver = AsyncMock(wraps=partial(delivery.deliver, workspace))
    profiles = {
        name: SimpleNamespace(enabled=name != "disabled")
        for name in ("a", "b", "disabled")
    }
    config = SimpleNamespace(agents=SimpleNamespace(profiles=profiles))
    monkeypatch.setattr(subscriptions, "load_config", lambda: config)
    monkeypatch.setattr(outputs, "notify_chat", AsyncMock())
    return workspace, chat


@asynccontextmanager
async def running(path, workspace):
    manager = SimpleNamespace(get_agent=AsyncMock(return_value=workspace))
    service = EventService(path)
    service.start(manager)
    try:
        yield service
    finally:
        await service.close()


async def test_reference_survives_restart_and_reload_without_waking(
    tmp_path,
    caller,
):
    workspace, chat = caller
    path = tmp_path / "events.db"
    spec = SubscriptionSpec(source="plugin:ci", topic="done")
    guard = Mock()
    budget = delivery.notice_budget
    baseline = budget.count
    async with running(path, workspace) as service:
        service.register(
            "plugin:ci",
            EventSpec("done", SCHEMA, "Build"),
            guard,
        )
        rule = await service.subscribe(workspace, chat, spec)
        assert await service.subscribe(workspace, chat, spec) == rule
        event = ("ci", "done", {"build": 42}, "one", "a", guard)
        assert (await service.publish(*event))["matched"] == 1
        assert (await service.publish(*event))["duplicate"]
        await service.flush()
        assert budget.count == baseline + 1
        first = workspace.deliver.await_args.args[0]
        assert first.session_id == chat.id
        assert first.payload.data == {"build": 42}
        assert not workspace.sessions.active_run(chat.id)
    assert budget.count == baseline

    workspace.sessions = SessionRegistry()
    async with running(path, workspace) as service:
        remove = service.register(
            "plugin:ci",
            EventSpec("done", {}, "New schema"),
            guard,
        )
        await service.flush()
        assert budget.count == baseline + 1
        remove()
        remove = service.register(
            "plugin:ci",
            EventSpec("done", SCHEMA, "Build"),
            guard,
        )
        await service.flush()
        assert budget.count == baseline + 1
        remove()
        assert budget.count == baseline + 1
        service.register(
            "plugin:ci",
            EventSpec("done", SCHEMA, "Build"),
            guard,
        )
        await service.flush()
        assert budget.count == baseline + 1
        restored = workspace.deliver.await_args.args[0]
        assert restored.delivery_keys == first.delivery_keys
        assert await service.unsubscribe(workspace, chat, rule["id"])
        assert budget.count == baseline + 1
        assert (
            await service.publish(
                "ci",
                "done",
                {"build": 43},
                "two",
                "a",
                guard,
            )
        )["matched"] == 0
        await service.chats_changed("a", [chat.id])
        await service.flush()
        assert budget.count == baseline
        assert not await service.flush()
        workspace.channel_manager.get_channel.assert_not_awaited()
        outputs.notify_chat.assert_not_awaited()


async def test_short_ids_skip_active_and_still_queued_subscriptions(
    tmp_path,
    caller,
    monkeypatch,
):
    workspace, chat = caller
    guard = Mock()
    async with running(tmp_path / "events.db", workspace) as service:
        service.register("plugin:ci", EventSpec("done", SCHEMA), guard)
        spec = SubscriptionSpec(source="plugin:ci", topic="done")
        pending = await service.subscribe(workspace, chat, spec)
        await service.publish("ci", "done", {"build": 1}, "one", "a", guard)
        await service.unsubscribe(workspace, chat, pending["id"])
        active = await service.subscribe(workspace, chat, spec)
        assert len(active["id"]) == 12
        assert int(active["id"], 16) >= 0

        # Force collisions against a removed rule's pending input and a
        # different live rule before a fresh ID is available.
        candidate = "f00deefc1234"
        ids = (pending["id"], active["id"], candidate)
        monkeypatch.setattr(
            subscription_store,
            "uuid4",
            Mock(side_effect=[SimpleNamespace(hex=k + "0" * 20) for k in ids]),
        )
        filtered = spec.model_copy(update={"match": {"build": 2}})
        added = await service.subscribe(workspace, chat, filtered)
        assert added["id"] == candidate
        assert await service.subscribe(workspace, chat, filtered) == added
        assert {
            item["id"] for item in await service.list_subscriptions(*caller)
        } == {
            active["id"],
            candidate,
        }


async def test_full_subscription_id_remains_exact_across_edits(
    tmp_path,
    caller,
):
    path = tmp_path / "events.db"
    key = "abc123de456f" + "a" * 20
    store = SubscriptionStore(path)
    rule = Binding(
        id=key,
        address=Address.of(*caller),
        spec=SubscriptionSpec(source="plugin:ci", topic="done", mode="inject"),
    )
    await store.run(store.add, rule)
    async with running(path, caller[0]) as service:
        service.register("plugin:ci", EventSpec("done", SCHEMA))
        [saved] = await service.list_subscriptions(*caller)
        assert saved["id"] == key
        assert not await service.unsubscribe(*caller, key[:12])
        edited = await service.update(*caller, key, {"mode": "follow_up"})
        assert edited["id"] == key
        assert await service.unsubscribe(*caller, key)


async def test_update_preserves_address_and_previously_received_mode(
    tmp_path,
    caller,
    monkeypatch,
):
    workspace, chat = caller
    guard = Mock()
    monkeypatch.setattr(subscription_store, "MAX_WAITING_NOTICES", 1)
    async with running(tmp_path / "events.db", workspace) as service:
        service.register("plugin:ci", EventSpec("done", SCHEMA), guard)
        rule = SubscriptionSpec(
            source="plugin:ci",
            topic="done",
            match={"build": 1},
        )
        key = (await service.subscribe(workspace, chat, rule))["id"]
        publish = partial(
            service.publish,
            "ci",
            "done",
            {"build": 1},
            workspace_id="a",
            guard=guard,
        )
        await publish("passive")
        updated = await service.update(
            workspace,
            chat,
            key,
            {"target": "inbox"},
        )
        assert updated["id"] == key
        assert updated["match"] == rule.match
        await publish("inbox")
        outputs.notify_chat.assert_awaited_once()
        workspace.deliver.assert_awaited_once()
        assert await service.unsubscribe(workspace, chat, key)
        assert (await service.subscribe(workspace, chat, rule))["id"] != key
        assert (await publish("full"))["deferred"] == 1
        _, pending = await service.store.run(service.store.pending)
        assert [item.event_id for item in pending] == ["passive"]
        assert pending[0].binding.spec.mode == "inject"


async def test_publish_and_unsubscribe_are_scoped_to_the_owner(
    tmp_path,
    caller,
):
    workspace, chat = caller
    guard = Mock()
    spec = SubscriptionSpec(source="plugin:ci", topic="done")
    async with running(tmp_path / "events.db", workspace) as service:
        service.register(
            "plugin:ci",
            EventSpec("done", SCHEMA, "Build"),
            guard,
        )
        rule = await service.subscribe(workspace, chat, spec)
        other = chat.model_copy(update={"user_id": "other"})
        assert not await service.list_subscriptions(workspace, other)
        assert not await service.unsubscribe(workspace, other, rule["id"])

        async def publish(data, target="a", producer=guard):
            return await service.publish(
                "ci",
                "done",
                data,
                "same-id",
                target,
                producer,
            )

        with pytest.raises(ValueError):
            await publish({})
        with pytest.raises(ValueError):
            await publish({"build": 1}, producer=Mock())
        with pytest.raises(ValueError):
            await publish({"build": 1}, target="disabled")
        assert not (await publish({"build": 1}, target="b"))["matched"]
        workspace.chat_manager.get_chat.return_value = other
        assert (await publish({"build": 1}))["matched"] == 1
        with pytest.raises(ValueError):
            await publish({"build": 2})
        workspace.deliver.assert_not_awaited()
        outputs.notify_chat.assert_not_awaited()


async def test_agent_deletion_retires_owned_rules_and_pending(
    tmp_path,
    caller,
):
    workspace, chat = caller
    guard = Mock()
    other = SimpleNamespace(agent_id="b", config=workspace.config)
    path = tmp_path / "events.db"
    async with running(path, workspace) as service:
        service.register("plugin:ci", EventSpec("done", SCHEMA), guard)
        spec = SubscriptionSpec(source="plugin:ci", topic="done")
        keep = await service.subscribe(other, chat, spec)
        owned = await service.subscribe(workspace, chat, spec)
        await service.publish("ci", "done", {"build": 1}, "first", "a", guard)
        await service.release_workspace(workspace)
        assert await service.list_subscriptions(workspace, chat) == [owned]
        await service.agent_deleted("a")
        assert not await service.flush()

    async with running(path, workspace) as service:
        assert not await service.list_subscriptions(workspace, chat)
        assert await service.list_subscriptions(other, chat) == [
            {**keep, "status": "unavailable"},
        ]
        service.register("plugin:ci", EventSpec("done", SCHEMA))
        assert await service.list_subscriptions(other, chat) == [keep]


async def test_queued_trigger_rebinds_on_shutdown_and_respects_revocation(
    tmp_path,
    caller,
):
    workspace, chat = caller
    gate = asyncio.Event()
    called = []
    revoked = set()

    async def authorize(candidate):
        return candidate.event_id not in revoked

    async def wait_for_user(_):
        await gate.wait()
        yield "data: done\\n\\n"

    async def analyze(request, on_completion):
        assert request._publish_answer is None
        revoked.add("first")
        await on_completion(SimpleNamespace(text_content="revoked"))
        called.append(request)
        yield "data: done\\n\\n"

    def busy():
        workspace.sessions.start_if_idle(
            chat.id,
            RunRequest(None, wait_for_user, workspace),
        )

    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=analyze,
    )
    guard = Mock()
    async with asyncio.timeout(3), running(
        tmp_path / "events.db",
        workspace,
    ) as service:
        service.register(
            "plugin:ci",
            EventSpec("done", SCHEMA, "Build"),
            guard,
            authorize=authorize,
        )
        rule = await service.subscribe(
            workspace,
            chat,
            SubscriptionSpec(
                source="plugin:ci",
                topic="done",
                mode="follow_up",
            ),
        )
        busy()
        await service.publish("ci", "done", {"build": 1}, "first", "a", guard)
        assert not called
        await workspace.sessions.stop_owned_runs(
            workspace,
            CancelReason.SHUTDOWN,
        )
        workspace.sessions = SessionRegistry()
        await service.flush()
        assert await workspace.sessions.wait_all_done(1)
        assert len(called) == 1
        outputs.notify_chat.assert_not_awaited()
        busy()
        await service.publish("ci", "done", {"build": 2}, "second", "a", guard)
        assert await service.unsubscribe(workspace, chat, rule["id"])
        gate.set()
        assert await workspace.sessions.wait_all_done(1)
        assert len(called) == 2
        outputs.notify_chat.assert_awaited_once()


@asynccontextmanager
async def reviewing_builds(
    tmp_path,
    caller,
    review,
    **options,
):
    workspace, chat = caller
    guard = Mock()
    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=review,
    )
    async with asyncio.timeout(5), running(
        tmp_path / "events.db",
        workspace,
    ) as service:
        service.register(
            "plugin:ci",
            EventSpec("done", SCHEMA, mode="follow_up"),
            guard,
        )
        rule = SubscriptionSpec(
            source="plugin:ci",
            topic="done",
            **options,
        )
        await service.subscribe(workspace, chat, rule)

        async def matched(build):
            result = await service.publish(
                "ci",
                "done",
                {"build": build},
                str(build),
                "a",
                guard,
            )
            return result["matched"]

        yield service, matched


async def test_follow_up_receives_queued_notice_and_console_stop(
    tmp_path,
    caller,
    monkeypatch,
):
    from qwenpaw.app.routers import console

    workspace, chat = caller
    entered = asyncio.Event()
    context = []

    async def analyze(request, on_completion):
        inbox = request._run_inbox
        inbox.recorder = SimpleNamespace(ready=True)
        inbox.envelope = request
        inbox.agent = SimpleNamespace(
            name="agent",
            model=SimpleNamespace(context_size=32768),
            react_config=SimpleNamespace(max_iters=5),
            state=SimpleNamespace(
                context=context,
                reply_context=SimpleNamespace(structured_schema=None),
                has_awaiting_tool_calls=lambda _: False,
                cur_iter=0,
            ),
        )
        assert await inbox.apply_context()
        entered.set()
        await asyncio.Future()
        yield

    monkeypatch.setattr(
        console,
        "get_agent_for_request",
        AsyncMock(return_value=workspace),
    )
    async with reviewing_builds(tmp_path, caller, analyze) as (
        service,
        matched,
    ):
        guard = Mock()
        unload = service.register(
            "plugin:log",
            EventSpec("detail", SCHEMA),
            guard,
        )
        passive = await service.subscribe(
            workspace,
            chat,
            SubscriptionSpec(source="plugin:log", topic="detail"),
        )
        await service.publish(
            "log",
            "detail",
            {"build": "previous"},
            "1",
            "a",
            guard,
        )
        unload()
        assert await service.unsubscribe(workspace, chat, passive["id"])
        assert not workspace.sessions.active_run(chat.id)
        chat.meta["runtime_context"] = {"backend": "external"}
        assert await matched("current")
        await service.flush()
        assert not entered.is_set()
        assert not workspace.sessions.active_run(chat.id)
        chat.meta["runtime_context"] = {"backend": "qwenpaw"}
        await service.flush()
        await asyncio.wait_for(entered.wait(), timeout=1)
        [notice] = context
        assert "previous" in notice.content[0].hint
        run = workspace.sessions.active_run(chat.id)
        assert "current" in run.request.payload._notice.content[0].hint
        assert "session.subscriptions" in run.tool_features()
        stop = partial(
            console.post_console_chat_stop,
            SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())),
            chat.id,
            CancelReason.USER,
            initiator="",
        )
        assert not (await stop(expected_run_id="stale"))["stopped"]
        assert (await stop(expected_run_id=run.run_id))["stopped"]
        assert run.outcome == "cancelled"
        assert not await service.flush()
        [rule] = await service.list_subscriptions(workspace, chat)
        assert rule["status"] == "active"
        outputs.notify_chat.assert_not_awaited()


async def test_once_is_reserved_at_enqueue_and_isolated_across_edits(
    tmp_path,
    caller,
):
    store = SubscriptionStore(tmp_path / "events.db")
    address = Address.of(*caller)
    spec = SubscriptionSpec(
        source="plugin:ci",
        topic="done",
        mode="follow_up",
        once=True,
    )
    rule = Binding(address=address, spec=spec)
    await store.run(store.add, rule)

    async def publish(event):
        return await store.run(
            store.publish,
            "a",
            spec.source,
            spec.topic,
            event,
            {},
            "",
            None,
            (),
        )

    # Both publishers return receipts before any session has had a turn.
    results = await asyncio.gather(publish("a"), publish("b"))
    [accepted] = [r for r in results if r["matched"]]
    assert accepted["wakeup"]
    assert (await publish(accepted["event_id"]))["wakeup"]
    _, [first] = await store.run(store.pending)
    updated = Binding(
        address=address,
        spec=spec.model_copy(update={"mode": "inject"}),
    )
    await store.run(store.add, updated, rule)
    assert (await publish("c"))["matched"] == 1
    await store.run(store.reject, first)
    assert not (await publish("d"))["matched"]
    _, [latest] = await store.run(store.pending)
    assert latest.event_id == "c"
    assert latest.binding.id == rule.id
    assert latest.binding.spec.mode == "inject"


async def test_once_reserves_first_match_until_completion(tmp_path, caller):
    workspace, chat = caller
    started, release = asyncio.Event(), asyncio.Event()

    async def analyze(request, on_completion):
        started.set()
        await release.wait()
        await on_completion(SimpleNamespace(id="reply", text_content="ready"))
        yield AgentResponse(object="response", status="completed")

    async with reviewing_builds(
        tmp_path,
        caller,
        analyze,
        once=True,
    ) as (service, matched):
        try:
            assert await matched(42)
            await asyncio.wait_for(started.wait(), 1)
            [pending] = await service.list_subscriptions(workspace, chat)
            assert pending["status"] == "pending"
            assert pending["mode"] == "follow_up"
            assert not await matched(43)
        finally:
            release.set()
        assert await workspace.sessions.wait_all_done(1)
        async with asyncio.timeout(2):
            while await service.list_subscriptions(workspace, chat):
                await asyncio.sleep(0)
        outputs.notify_chat.assert_awaited_once()


@pytest.mark.parametrize("interrupted", [False, True])
async def test_failed_once_review_survives_restart_without_replaying_tools(
    tmp_path,
    caller,
    interrupted,
):
    workspace, chat = caller
    path = tmp_path / "events.db"
    source = EventSpec("done", SCHEMA)
    guard, tool = Mock(), Mock()

    async def review(request, on_completion):
        tool()
        if interrupted:
            await service.close()  # Leave the claimed receipt unsettled.
        yield 'data: {"error":"review failed"}\n\n'

    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=review,
    )
    spec = SubscriptionSpec(
        source="plugin:ci",
        topic="done",
        mode="follow_up",
        once=True,
    )
    async with running(path, workspace) as service:
        service.register("plugin:ci", source, guard)
        await service.subscribe(workspace, chat, spec)
        await service.publish("ci", "done", {"build": 1}, "first", "a", guard)
        assert await workspace.sessions.wait_all_done(2)
        tool.assert_called_once()

    workspace.sessions = SessionRegistry()
    async with running(path, workspace) as restored:
        restored.register("plugin:ci", source, guard)
        await restored.flush()
        assert await workspace.sessions.wait_all_done(2)
        [rule] = await restored.list_subscriptions(workspace, chat)
        assert rule["status"] == "failed"
        replacement = await restored.subscribe(workspace, chat, spec)
        assert replacement["id"] != rule["id"]
        tool.assert_called_once()
        outputs.notify_chat.assert_not_awaited()


async def test_subscription_validates_source_and_delivery(tmp_path, caller):
    async with running(tmp_path / "events.db", caller[0]) as service:
        service.register("plugin:ci", EventSpec("done", SCHEMA))
        spec = partial(SubscriptionSpec, source="plugin:ci", topic="done")
        with pytest.raises(ValueError, match="parameters"):
            await service.subscribe(*caller, spec(parameters={"repo": "lib"}))
        with pytest.raises(ValueError, match="mode"):
            spec(mode="steer")
        assert not await service.list_subscriptions(*caller)

        workspace, chat = caller
        chat.meta["runtime_context"] = {"backend": "external"}
        with pytest.raises(ValueError, match="native Console"):
            await service.subscribe(*caller, spec())
        workspace.config.backend = "external"
        chat.meta["runtime_context"] = {"backend": "qwenpaw"}
        await service.subscribe(*caller, spec())
        assert len(await service.list_subscriptions(*caller)) == 1


async def test_denied_delivery_preserves_once(tmp_path, caller):
    workspace, chat = caller
    guard = Mock()

    async def authorize(candidate):
        return candidate.event_id != "denied"

    async with running(tmp_path / "events.db", workspace) as service:
        service.register(
            "plugin:ci",
            EventSpec("done", SCHEMA),
            guard,
            authorize=authorize,
        )
        await service.subscribe(
            workspace,
            chat,
            SubscriptionSpec(
                source="plugin:ci",
                topic="done",
                target="inbox",
                once=True,
            ),
        )
        publish = partial(
            service.publish,
            "ci",
            "done",
            {"build": 1},
            workspace_id="a",
            guard=guard,
        )
        await publish("denied")
        chat.archived_at = datetime.now()
        await publish("archived")
        outputs.notify_chat.assert_not_awaited()
        chat.archived_at = None
        await asyncio.gather(publish("restored"), publish("concurrent"))
        outputs.notify_chat.assert_awaited_once()


async def test_oversized_reference_does_not_block_inbox(tmp_path, caller):
    workspace, chat = caller
    guard = Mock()
    async with running(tmp_path / "events.db", workspace) as service:
        service.register("plugin:ci", EventSpec("done", SCHEMA), guard)
        for destination in ({"target": "inbox"}, {"mode": "inject"}):
            await service.subscribe(
                workspace,
                chat,
                SubscriptionSpec(
                    source="plugin:ci",
                    topic="done",
                    **destination,
                ),
            )
        for _ in range(2):
            receipt = await service.publish(
                "ci",
                "done",
                {"build": "x" * 4080},
                "1",
                "a",
                guard,
            )
            assert receipt["failed"] == 1 and "deferred" not in receipt
        outputs.notify_chat.assert_awaited_once()
        rules = await service.list_subscriptions(workspace, chat)
        assert {rule["target"]: rule["status"] for rule in rules} == {
            "session": "failed",
            "inbox": "active",
        }


async def test_idle_expiry_releases_last_watch(tmp_path, caller, monkeypatch):
    workspace, chat = caller
    now = 1900000000
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(subscriptions, "time", clock)
    monkeypatch.setattr(subscription_store, "time", clock)
    closed = asyncio.Event()

    async def stop():
        closed.set()

    async with asyncio.timeout(3), running(
        tmp_path / "events.db",
        workspace,
    ) as service:
        service.register(
            "plugin:ci",
            EventSpec("done", SCHEMA),
            watch=lambda *_: stop,
        )
        spec = SubscriptionSpec(
            source="plugin:ci",
            topic="done",
            expires_at=now + 60,
        )
        await service.subscribe(workspace, chat, spec)
        now += 61
        service.workspace_ready()
        await closed.wait()
        assert not await service.list_subscriptions(workspace, chat)
        with pytest.raises(ValueError, match="expired"):
            await service.subscribe(workspace, chat, spec)


async def test_expiry_during_shutdown_does_not_restart_watch(
    tmp_path,
    caller,
    monkeypatch,
):
    workspace, chat = caller
    path = tmp_path / "events.db"
    now = 1900000000
    clock = SimpleNamespace(time=lambda: now)
    for module in (subscriptions, subscription_store, event_producers):
        monkeypatch.setattr(module, "time", clock)
    watch = Mock(return_value=AsyncMock())
    source = EventSpec("done", SCHEMA)
    async with running(path, workspace) as service:
        service.register("plugin:ci", source, watch=watch)
        await service.subscribe(
            workspace,
            chat,
            SubscriptionSpec(
                source="plugin:ci",
                topic="done",
                expires_at=now + 60,
            ),
        )
    now += 61
    async with running(path, workspace) as service:
        service.register("plugin:ci", source, watch=watch)
        await service.flush()
    watch.assert_called_once()


async def test_expired_event_releases_unconsumed_reference(
    tmp_path,
    caller,
    monkeypatch,
):
    workspace, chat = caller
    baseline = delivery.notice_budget.count
    guard = Mock()
    async with running(tmp_path / "events.db", workspace) as service:
        service.register(
            "plugin:ci",
            EventSpec("done", SCHEMA, "Build"),
            guard,
        )
        await service.subscribe(
            workspace,
            chat,
            SubscriptionSpec(source="plugin:ci", topic="done"),
        )
        now = subscription_store.time.time()
        clock = SimpleNamespace(time=lambda: now)
        monkeypatch.setattr(subscription_store, "time", clock)
        await service.publish("ci", "done", {"build": 1}, "one", "a", guard)
        now += 2 * 86400
        await service.publish("ci", "done", {"build": 2}, "two", "a", guard)
        second = workspace.deliver.await_args.args[0]
        assert delivery.notice_budget.count == baseline + 2
        now += 6 * 86400
        await service.flush()
        assert delivery.notice_budget.count == baseline + 1
        assert workspace.sessions.input_receipt(second).awaiting_execution
        now += 2 * 86400
        assert not await service.flush()
        assert delivery.notice_budget.count == baseline


async def test_plugin_rule_filters_and_rejects_loops(tmp_path, caller):
    workspace, chat = caller
    address = Address.of(workspace, chat)
    spec = SubscriptionSpec(
        source="plugin:builder",
        mode="inject",
        topic="done",
        match={"ok": True, "score": 1},
    )
    store = SubscriptionStore(tmp_path / "events.db")
    rule = Binding(address=address, spec=spec)
    await store.run(store.add, rule)

    async def matched(event, path=(), **data):
        result = await store.run(
            store.publish,
            "a",
            spec.source,
            spec.topic,
            event,
            data,
            "",
            None,
            path,
        )
        return result["matched"]

    assert not await matched("missing", ok=True)
    assert not await matched("boolean", ok=True, score=True)
    assert not await matched("number", ok=1, score=1)
    assert not await matched("cycle", ("parent", rule.id), ok=True, score=1)
    assert await matched("first", ok=True, score=1) == 1
    _, pending = await store.run(store.pending)
    assert [event.event_id for event in pending] == ["first"]
    assert all(event.binding.address == address for event in pending)


async def test_full_subscription_can_catch_up_without_replaying_to_peers(
    tmp_path,
    caller,
    monkeypatch,
):
    workspace, chat = caller
    monkeypatch.setattr(subscription_store, "MAX_WAITING_NOTICES", 1)
    store = SubscriptionStore(tmp_path / "events.db")
    spec = SubscriptionSpec(source="plugin:ci", topic="done")

    async def subscribe(name):
        address = Address.of(workspace, chat).model_copy(update={"chat": name})
        await store.run(store.add, Binding(address=address, spec=spec))
        return address

    async def publish(key):
        return await store.run(
            store.publish,
            "a",
            spec.source,
            spec.topic,
            key,
            {},
            "",
            None,
            (),
        )

    slow = await subscribe("slow")
    await publish("old")
    await subscribe("ready")
    assert (await publish("new"))["deferred"] == 1
    _, (old, first) = await store.run(store.pending)
    assert first.binding.address.chat == "ready"
    assert (await store.run(store.bindings, slow))[0][2]
    await store.run(store.finish, old.id)
    await subscribe("late")
    assert "deferred" not in await publish("new")
    assert (await publish("new"))["duplicate"]
    _, pending = await store.run(store.pending)
    assert [d.binding.address.chat for d in pending] == [
        "ready",
        "slow",
    ]
    assert not (await store.run(store.bindings, slow))[0][2]


@pytest.mark.parametrize(
    "options",
    [
        {"target": "inbox", "once": True},
        {"mode": "follow_up", "once": True},
    ],
)
async def test_inbox_recovery_does_not_repeat_inference_or_delivery(
    tmp_path,
    caller,
    monkeypatch,
    options,
):
    workspace, chat = caller
    guard = Mock()
    calls = []

    async def analyze(request, on_completion):
        calls.append(request)
        assert request._publish_answer is None
        [rule] = await service.list_subscriptions(workspace, chat)
        assert await service.unsubscribe(workspace, chat, rule["id"])
        await on_completion(SimpleNamespace(text_content="ready"))
        yield "data: done\n\n"

    workspace.channel_manager.get_channel.return_value = SimpleNamespace(
        channel="console",
        stream_one=analyze,
    )
    monkeypatch.setattr(outputs, "notify_chat", notify_chat)
    monkeypatch.setattr(inbox_store, "_INBOX_PATH", tmp_path / "inbox.json")
    save = inbox_store._save_events
    writes = []

    def interrupted(events):
        writes.append(events)
        if len(writes) == 1:
            raise OSError("disk unavailable")
        save(events)
        raise OSError("acknowledgement lost")

    monkeypatch.setattr(inbox_store, "_save_events", interrupted)
    async with asyncio.timeout(5), running(
        tmp_path / "events.db",
        workspace,
    ) as service:
        service.register("plugin:ci", EventSpec("done", SCHEMA), guard)
        await service.subscribe(
            workspace,
            chat,
            SubscriptionSpec(
                source="plugin:ci",
                topic="done",
                **options,
            ),
        )
        await service.publish("ci", "done", {"build": 1}, "first", "a", guard)
        assert await workspace.sessions.wait_all_done(2)
        for _ in range(3):
            await service.flush()
        [event] = await inbox_store.list_events()
        assert event["body"] == (
            "ready" if options.get("mode") else "plugin:ci · done"
        )
        assert len(calls) == int("mode" in options)
        assert len(writes) == 2
        assert not await service.flush()
        receipt = await service.publish(
            "ci",
            "done",
            {"build": 2},
            "next",
            "a",
            guard,
        )
        assert not receipt["matched"]
