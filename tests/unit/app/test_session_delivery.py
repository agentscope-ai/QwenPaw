# -*- coding: utf-8 -*-
"""Public admission, authorization and replay at a stable chat address."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, sentinel

import pytest

from qwenpaw.app.chats.manager import ChatManager
from qwenpaw.app.chats.repo import JsonChatRepository
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.delivery import StartWork
from qwenpaw.app.sessions.runtime import (
    InputBudget,
    RunRequest,
    SessionRuntime,
)
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.runtime.session_input import (
    ExternalNotice,
    InputSource,
    SessionInput,
)
from qwenpaw.schemas import AgentRequest, Event, Message, RunStatus

DONE = Event(object="response", status=RunStatus.Completed)


def user_input(chat, text, event_ids=()):
    request = AgentRequest(
        session_id=chat,
        channel="console",
        user_id="user",
        input=[
            Message(role="user", content=[{"type": "text", "text": text}]),
        ],
        channel_meta={"_sdk_message_ids": event_ids},
    )
    return SessionInput.from_request(chat, request)


@pytest.mark.parametrize("legacy", [0, 400])
async def test_queue_numbers_follow_the_native_chat_across_restarts(
    tmp_path,
    legacy,
):
    owner = SimpleNamespace(workspace_dir=tmp_path)
    if legacy:
        (tmp_path / ".queue-sequence").write_text(
            str(legacy),
            encoding="ascii",
        )

    async def numbers(registry, chat_id, conversation, count):
        release = asyncio.Event()

        async def stream(_request):
            await release.wait()
            yield DONE

        async def submit():
            request = AgentRequest(
                channel="im",
                session_id=conversation,
                user_id="alice",
            )
            envelope = SessionInput.from_request(chat_id, request)
            envelope.intent = "follow_up"
            work = RunRequest(request, stream, owner, "im", envelope=envelope)
            receipt, _ = await registry.admit(work, numbered=True)
            return receipt

        try:
            assert (await submit()).disposition == "started"
            return [(await submit()).queue_number for _ in range(count)]
        finally:
            release.set()
            assert await registry.wait_all_done(3)

    first = SessionRegistry()
    assert await numbers(first, "one", "room-1", 2) == [legacy + 1, legacy + 2]
    assert await numbers(first, "two", "room-2", 1) == [legacy + 1]
    # Recreating a chat can change its internal ID while IM commands still
    # arrive at exactly the same address.
    assert await numbers(SessionRegistry(), "new", "room-1", 1) == [legacy + 3]
    results = await asyncio.gather(
        numbers(SessionRegistry(), "two", "room-2", 1),
        numbers(SessionRegistry(), "two", "room-2", 1),
    )
    assert sorted(results) == [[legacy + 2], [legacy + 3]]


@pytest.fixture
def notice_workspace(tmp_path):
    calls = []

    async def stream(request):
        calls.append(request.input)
        yield DONE

    channel = SimpleNamespace(channel="console", stream_one=stream)
    workspace = SimpleNamespace(
        stream_query=stream,
        chat_manager=ChatManager(
            repo=JsonChatRepository(tmp_path / "chats.json"),
        ),
        sessions=SessionRegistry(),
        config=SimpleNamespace(backend="test"),
        channel_manager=SimpleNamespace(
            get_channel=AsyncMock(return_value=channel),
        ),
    )
    workspace.deliver = Workspace.deliver.__get__(workspace)
    return workspace, calls


def build_notice(chat_id, *event_ids, generation=None):
    return SessionInput(
        session_id=chat_id,
        source=InputSource(
            channel="ci",
            actor="ci",
            sender="ci",
            conversation="build",
            event_ids=event_ids,
            generation=generation,
        ),
        payload=ExternalNotice(topic="build", data={"passed": True}),
        causation_id="build-42",
    )


async def test_context_admission_limits_and_authority(
    notice_workspace,
    monkeypatch,
):
    workspace, calls = notice_workspace
    chat, other = [
        await workspace.chat_manager.get_or_create_chat(
            name,
            "user",
            "console",
        )
        for name in ("target", "other")
    ]
    workspace.sessions.notice_policy = lambda event, view: (
        "inject_context" if event.source.actor == "ci" else None
    )
    first = build_notice(chat.id, "1")
    assert (await workspace.deliver(first)).reason == "unsupported_backend"
    workspace.config.backend = "qwenpaw"
    stranger = build_notice(chat.id, "other-agent")
    stranger.source = stranger.source.model_copy(update={"actor": "other"})
    assert (await workspace.deliver(stranger)).reason == "unauthorized_source"
    stale = build_notice(chat.id, "late")
    stale.expected_run_id = "finished"
    assert (await workspace.deliver(stale)).reason == "stale_run"
    control = build_notice(chat.id, "control")
    control.intent = "steer"
    assert (await workspace.deliver(control)).reason == "run_control_denied"
    scoped = build_notice(chat.id, "thread")
    scoped.route.fields["thread_id"] = "private"
    assert (await workspace.deliver(scoped)).reason == "scoped_context"
    large = build_notice(chat.id, "large")
    large.payload.data = "测" * 1400
    assert (await workspace.deliver(large)).reason == "input_too_large"

    budget = InputBudget(65, 128 * 1024)
    monkeypatch.setattr("qwenpaw.app.sessions.delivery.notice_budget", budget)
    accepted = [
        await workspace.deliver(build_notice(chat.id, str(i)))
        for i in range(64)
    ]
    assert all(item.status == "pending" for item in accepted)
    assert await workspace.deliver(first) is accepted[1]
    assert (
        await workspace.deliver(build_notice(chat.id, "full"))
    ).reason == "inbox_full"
    other_receipt = await workspace.deliver(build_notice(other.id, "1"))
    assert other_receipt.status == "pending"
    assert (
        await workspace.deliver(build_notice(other.id, "2"))
    ).reason == "capacity"
    async with workspace.sessions.close_chats([chat.id]):
        assert all(item.status == "cancelled" for item in accepted)
        assert budget.count == 1
    workspace.sessions.discard_owned_notices(workspace)
    assert other_receipt.status == "cancelled"
    assert budget.count == budget.used == 0
    assert not calls


async def test_notice_starts_only_work_authorized_by_policy(notice_workspace):
    workspace, calls = notice_workspace
    chat = await workspace.chat_manager.get_or_create_chat(
        "chat",
        "human",
        "console",
    )
    notice = build_notice(chat.id, "42")
    assert (await workspace.deliver(notice)).reason == "unauthorized_source"
    assert not calls

    mandate = user_input(chat.id, "summarize build status").payload

    def grant_work(envelope, session):
        assert session.chat.id == envelope.session_id
        assert session.active_run_id is None
        return StartWork(mandate)

    workspace.sessions.notice_policy = grant_work
    receipt = await workspace.deliver(notice)
    assert (receipt.disposition, receipt.guarantee) == (
        "started",
        "process_local",
    )
    assert await workspace.sessions.wait_all_done(1)
    [messages] = calls
    assert messages[0].content == mandate.messages[0].content
    assert messages[0].metadata["session_input_origin"]["actor"] == "ci"


async def test_stopping_policy_work_joins_its_foreground_tools(
    notice_workspace,
):
    workspace, _ = notice_workspace
    workspace.agent_id = "worker"
    chat = await workspace.chat_manager.get_or_create_chat(
        "chat",
        "human",
        "console",
    )
    entered, cleaning, release = (asyncio.Event() for _ in range(3))

    async def stream(_request):
        entered.set()
        await asyncio.Future()
        yield DONE

    async def cancel(session, *, agent_id, reason, run_id):
        assert (session, agent_id, run_id) == (
            "chat",
            "worker",
            receipt.run_id,
        )
        cleaning.set()
        await release.wait()

    workspace.stream_query = stream
    workspace.app_services = SimpleNamespace(
        tool_coordinator=SimpleNamespace(cancel_running_for_session=cancel),
    )
    workspace.sessions.notice_policy = lambda *_: StartWork(
        user_input(chat.id, "summarize build status").payload,
    )
    async with asyncio.timeout(2):
        receipt = await workspace.deliver(build_notice(chat.id, "42"))
        await entered.wait()
        stopping = asyncio.create_task(
            workspace.sessions.request_stop(chat.id),
        )
        try:
            await cleaning.wait()
            assert not stopping.done()
        finally:
            release.set()
        assert await stopping
        assert receipt.status == "cancelled"


@pytest.mark.parametrize("renewed_text", ["summarize", "delete"])
async def test_queued_notice_rechecks_the_policy_instruction(
    notice_workspace,
    renewed_text,
):
    workspace, calls = notice_workspace
    chat = await workspace.chat_manager.get_or_create_chat(
        "chat",
        "human",
        "console",
    )
    release = asyncio.Event()

    async def busy(_):
        await release.wait()
        yield DONE

    instruction = "summarize"

    def policy(envelope, view):
        return StartWork(user_input(chat.id, instruction).payload)

    workspace.sessions.notice_policy = policy
    workspace.sessions.start_if_idle(
        chat.id,
        RunRequest(None, busy, workspace),
    )
    try:
        receipt = await workspace.deliver(build_notice(chat.id, "42"))
        assert receipt.disposition == "followup_queued"
        instruction = renewed_text
    finally:
        release.set()
        assert await workspace.sessions.wait_all_done(1)
    if renewed_text == "summarize":
        assert receipt.status == "completed"
        assert calls[0][0].content[0].text == renewed_text
    else:
        assert receipt.reason == "authorization_changed"
        assert not calls


async def test_recorded_notice_retries_are_scoped_to_the_destination(
    notice_workspace,
):
    workspace, calls = notice_workspace
    record_only = lambda *_: "record_context"
    workspace.sessions.notice_policy = record_only
    manager = workspace.chat_manager
    for key in ("first", "second"):
        chat = await manager.get_or_create_chat(key, "human", "console")
        notice = build_notice(chat.id, "42")
        first, repeat = await asyncio.gather(
            workspace.deliver(notice),
            workspace.deliver(notice),
        )
        assert first.model_dump() == repeat.model_dump()
        assert first.disposition == "recorded"
        [record] = (await manager.get_chat(chat.id)).meta["session_notices"]
        assert record["causation_id"] == "build-42"

    # Restart the registry with a small receipt cache; chat notices persist.
    workspace.sessions = SessionRegistry(
        receipt_limit=3,
        notice_policy=record_only,
    )
    overlap = await workspace.deliver(build_notice(chat.id, "42", "43"))
    assert overlap.reason == "overlapping_batch"
    assert (await workspace.deliver(notice)).input_id == first.input_id

    original = await workspace.deliver(build_notice(chat.id, "44", "45"))
    for event_id in ("46", "47"):
        fresh = await workspace.deliver(build_notice(chat.id, event_id))
        assert fresh.disposition == "recorded"
    retry = await workspace.deliver(
        build_notice(chat.id, "45", "44", "44", generation="2"),
    )
    assert (retry.disposition, retry.input_id) == (
        "recorded",
        original.input_id,
    )
    assert not calls
    assert not await workspace.sessions.has_active_tasks()


@pytest.mark.parametrize("cleanup", ["delete_chat", "stop_workspace"])
async def test_idle_inject_owns_no_execution_slot_and_settles_on_cleanup(
    notice_workspace,
    cleanup,
    monkeypatch,
):
    workspace, calls = notice_workspace
    workspace.config.backend = "qwenpaw"
    sessions = workspace.sessions
    sessions.max_runs = 1
    monkeypatch.setattr(SessionRuntime, "max_pending", 1)
    sessions.notice_policy = lambda *_: "inject"
    chat = await workspace.chat_manager.get_or_create_chat(
        "waiting",
        "human",
        "console",
    )
    release = asyncio.Event()
    sessions.start_background_task(
        "occupied",
        lambda: asyncio.create_task(release.wait()),
        owner=sentinel.workspace,
    )
    try:
        notice = build_notice(chat.id, "control")
        notice.intent = "interrupt"
        assert (await workspace.deliver(notice)).reason == "run_control_denied"
        receipt = await workspace.deliver(build_notice(chat.id, "42"))
        assert receipt.status == "pending"
        assert (
            await workspace.deliver(build_notice(chat.id, "43"))
        ).reason == "inbox_full"
        assert await sessions.list_active_tasks() == ["occupied"]
        if cleanup == "delete_chat":
            async with sessions.close_chats([chat.id]):
                assert receipt.status == "cancelled"
        else:
            workspace._manager = None
            await Workspace.cancel_active_requests(workspace)
            assert receipt.status == "cancelled"
        assert not calls
    finally:
        release.set()
        assert await sessions.wait_all_done(1)


@pytest.mark.parametrize("producer", ["notice", "task"])
async def test_deletion_during_address_lookup_rejects_late_admission(
    notice_workspace,
    monkeypatch,
    producer,
):
    workspace, calls = notice_workspace
    workspace.config.backend = "qwenpaw"
    sessions = workspace.sessions
    sessions.notice_policy = lambda *_: "inject_context"
    manager = workspace.chat_manager
    chat = await manager.get_or_create_chat("s", "user", "console")
    lookup = manager.get_chat

    async def lookup_and_delete(chat_id):
        result = await lookup(chat_id)
        if result is not None:
            async with sessions.close_chats([chat_id]):
                await manager.delete_chats([chat_id])
        return result

    monkeypatch.setattr(manager, "get_chat", lookup_and_delete)
    if producer == "notice":
        result = await workspace.deliver(build_notice(chat.id, "late"))
    else:
        result, _ = await sessions.admit(
            RunRequest(
                None,
                workspace.stream_query,
                workspace,
                envelope=user_input(chat.id, "late"),
            ),
            resolve_chat=manager.get_chat,
        )
    assert result.reason == "unknown_session"
    assert not sessions.active_payloads(chat.id)
    assert not calls


async def test_retired_workspace_releases_only_its_passive_context(
    tmp_path,
    notice_workspace,
):
    replacement, _ = notice_workspace
    replacement.config.backend = "qwenpaw"
    replacement.sessions.notice_policy = lambda *_: "inject"
    old = Workspace("shared", str(tmp_path / "old"))
    old.set_sessions(replacement.sessions)
    old._config = replacement.config
    old._service_manager = SimpleNamespace(
        services={"chat_manager": replacement.chat_manager},
        stop_all=AsyncMock(),
    )
    old._started = True
    chat = await old.chat_manager.get_or_create_chat("s", "u", "console")
    previous = await old.deliver(build_notice(chat.id, "previous"))
    current = await replacement.deliver(build_notice(chat.id, "current"))

    await old.stop(final=False)
    assert previous.status == "cancelled"
    assert current.status == "pending"
    assert not await replacement.sessions.has_active_tasks()


async def test_external_notice_and_human_submission_have_separate_receipts(
    notice_workspace,
):
    workspace, calls = notice_workspace
    workspace.config.backend = "qwenpaw"
    workspace.sessions.notice_policy = lambda *_: "inject"
    chat = await workspace.chat_manager.get_or_create_chat(
        "s",
        "user",
        "console",
    )
    human = user_input("s", "my question")
    human.session_id = chat.id
    notice = human.model_copy(
        update={"payload": ExternalNotice(topic="stock", data=3)},
    )

    accepted = await workspace.deliver(notice)
    assert workspace.sessions.console_receipt(chat, human.input_id) is None
    submitted = await workspace.deliver(human)
    assert await workspace.sessions.wait_all_done(1)
    assert submitted.status == "completed"
    assert calls[0][0].content[0].text == "my question"
    assert await workspace.deliver(notice) is accepted
    assert (
        workspace.sessions.console_receipt(chat, human.input_id) is submitted
    )


async def test_retries_and_revoked_followup_are_scoped_to_one_input():
    sessions, release = SessionRegistry(), asyncio.Event()
    executed = []

    async def stream(payload):
        executed.append(payload)
        await release.wait()
        yield DONE

    async def submit(text, ids, allowed=True):
        envelope = user_input("one", text, ids)
        work = RunRequest(
            text,
            stream,
            owner=sentinel.workspace,
            envelope=envelope,
            reauthorize=AsyncMock(return_value=allowed),
        )
        receipt, _ = await sessions.admit(work)
        return receipt

    try:
        first = await submit("A", ("m1", "m2"))
        retry = await submit("retry", ("m2",))
        assert retry.model_dump() == first.model_dump()
        assert (
            await submit("partial", ("m2", "m3"))
        ).reason == "overlapping_batch"
        denied = await submit("B", ("m3",), False)
        accepted = await submit("C", ("m4",))
    finally:
        release.set()
        assert await sessions.wait_all_done(1)
    assert executed == ["A", "C"]
    assert (
        denied.reason == "authorization_changed" and denied.status == "failed"
    )
    assert accepted.status == "completed"


@pytest.mark.parametrize(
    "change",
    [
        "revoke_queued",
        "restart_at_admission",
        "restart_at_acl",
        "replace_at_acl",
    ],
)
async def test_native_input_stays_with_its_authorized_channel(
    notice_workspace,
    tmp_path,
    monkeypatch,
    change,
):
    from qwenpaw.app.channels.access_control import get_access_control_store
    from qwenpaw.app.channels.isolated_proxy import IsolatedChannelProxy
    from qwenpaw.channel_protocol.models import IdentityParams

    workspace, _ = notice_workspace
    sessions = workspace.sessions
    release = asyncio.Event()
    executed = []

    async def stream(request):
        executed.append(request.acl_sender_id)
        await release.wait()
        yield DONE

    proxy = object.__new__(IsolatedChannelProxy)
    proxy.channel = "im"
    generation = 1
    proxy._identity = lambda: IdentityParams("im", "instance", generation)
    proxy.stream_one = stream
    proxy._text_merge = {}
    proxy.channel_process = SimpleNamespace(call=AsyncMock())
    workspace.channel_manager.get_channel.return_value = proxy
    workspace.workspace_dir = tmp_path
    proxy._workspace = workspace
    proxy._ingress_open = True
    proxy._language = "en"
    proxy.access_control_dm = True
    proxy.send_content_parts = AsyncMock()
    acl = get_access_control_store(tmp_path)
    acl.add_to_whitelist("im", "alice")
    acl.add_to_whitelist("im", "bob")
    chat = await workspace.chat_manager.get_or_create_chat(
        "thread",
        "room",
        "im",
    )

    async def submit(sender):
        request = AgentRequest(
            session_id="thread",
            channel="im",
            user_id="room",
            acl_sender_id=sender,
            channel_meta={"response_handle": sender},
        )
        envelope = proxy._session_input(
            chat.id,
            request,
            proxy.session_source(),
        )
        return await workspace.deliver(envelope, native_request=request)

    try:
        await submit("alice")
        if change == "restart_at_admission":

            async def restart():
                nonlocal generation
                generation += 1

            workspace.wait_execution_ready = restart
        queued = await submit("bob")
        if change == "revoke_queued":
            assert queued.disposition == "followup_queued"
            acl.add_to_blacklist("im", "bob")
        elif change in ("restart_at_acl", "replace_at_acl"):
            check = acl.check_or_add_pending

            def change_channel(*args, **kwargs):
                nonlocal generation
                result = check(*args, **kwargs)
                if change == "restart_at_acl":
                    generation += 1
                else:
                    workspace.channel_manager.get_channel.return_value = (
                        object()
                    )
                return result

            monkeypatch.setattr(acl, "check_or_add_pending", change_channel)
    finally:
        release.set()
        assert await sessions.wait_all_done(1)
    assert executed == ["alice"]
    if change == "restart_at_admission":
        assert (queued.disposition, queued.reason) == (
            "rejected",
            "stale_generation",
        )
        proxy.channel_process.call.assert_not_awaited()
        return
    assert (queued.status, queued.reason) == (
        "failed",
        "authorization_changed",
    )
    finishes = [
        (
            method,
            params["generation"],
            params["response_handle"],
            params["outcome"],
        )
        for (method, params), _ in proxy.channel_process.call.await_args_list
    ]
    if change == "restart_at_acl":
        assert not finishes
        proxy.send_content_parts.assert_not_awaited()
        return
    if change == "replace_at_acl":
        assert finishes == [("channel.response.finish", 1, "bob", "cancelled")]
        proxy.send_content_parts.assert_not_awaited()
        return
    assert finishes == [("channel.response.finish", 1, "bob", "completed")]
    proxy.send_content_parts.assert_awaited_once()
    assert proxy.send_content_parts.await_args.args[0] == "bob"


async def test_receipt_window_starts_when_the_session_releases_an_input():
    sessions = SessionRegistry(receipt_limit=2)
    release = asyncio.Event()
    chat = SimpleNamespace(id="one", session_id="one", user_id="user")

    async def stream(text):
        if text == "running":
            await release.wait()
        yield DONE

    async def submit(envelope, text):
        receipt, _ = await sessions.admit(
            RunRequest(
                text,
                stream,
                owner=sentinel.workspace,
                channel_id="console",
                envelope=envelope,
            ),
        )
        return receipt

    active = user_input(chat.id, "running", ("a", "b"))
    waiting = user_input(chat.id, "later")
    try:
        started = await submit(active, "running")
        paused = await submit(waiting, "later")
        sessions.pause_console_queue(chat.id)
        for index in range(3):
            other = user_input("two", str(index))
            await submit(other, str(index))
            await asyncio.wait_for(sessions.active_run("two").wait(), 1)
        assert sessions.input_receipt(active) is started
        assert sessions.input_receipt(waiting) is paused
        assert paused.status == "paused"
    finally:
        release.set()
        assert await sessions.wait_all_done(1)

    assert sessions.input_receipt(other) is None
    assert sessions.input_receipt(active) is started
    assert sessions.withdraw_console_input(chat, waiting.input_id) == (
        paused,
        True,
    )
    for event_id in ("a", "b"):
        assert (
            sessions.input_receipt(user_input(chat.id, "", (event_id,)))
            is None
        )
    assert sessions.input_receipt(waiting).status == "withdrawn"


async def test_workspace_shutdown_joins_cleanup_after_early_cancellation():
    workspace = SimpleNamespace(sessions=SessionRegistry(), _manager=None)
    entered_cleanup, release = asyncio.Event(), asyncio.Event()

    async def unused_stream(_):
        raise AssertionError("Cancelled before the producer started")
        yield

    async def discard(_outcome, _receipt):
        entered_cleanup.set()
        await release.wait()

    envelope = user_input("one", "A")
    await workspace.sessions.admit(
        RunRequest(
            None,
            unused_stream,
            owner=workspace,
            envelope=envelope,
            discard=discard,
        ),
    )
    workspace.sessions.active_run("one").task.cancel()
    shutdown = asyncio.create_task(Workspace.cancel_active_requests(workspace))
    try:
        await asyncio.wait_for(entered_cleanup.wait(), 1)
        done, _ = await asyncio.wait((shutdown,), timeout=0.01)
        assert not done
    finally:
        release.set()
        await asyncio.wait_for(shutdown, 1)
        assert await workspace.sessions.wait_all_done(1)


async def test_closing_chat_releases_sibling_routes_after_cancelled_cleanup(
    monkeypatch,
):
    from qwenpaw.app.channels import input_capacity
    from qwenpaw.app.channels.unified_queue_manager import _AdmissionQueue

    sessions = SessionRegistry()
    budget = input_capacity.InputBudget(3, 1024)
    monkeypatch.setattr(input_capacity, "admitted", budget)
    released = []

    async def stream(_):
        await asyncio.Future()
        yield DONE

    async def discard(_, receipt):
        released.append(receipt.input_id)
        if len(released) == 1:
            raise asyncio.CancelledError

    inputs = [user_input("one", text) for text in "ABC"]
    inputs[1].intent = "interrupt"
    inputs[2].intent = "follow_up"
    queue = _AdmissionQueue(2)
    for envelope in inputs:
        queue.hold_batch(1)
        with input_capacity.receiving_batch(None, queue.transfer_batch(1)):
            await sessions.admit(
                RunRequest(
                    None,
                    stream,
                    owner=sentinel.workspace,
                    envelope=envelope,
                    discard=discard,
                    reserve_input=input_capacity.reserve_channel_input,
                ),
            )
    occupied = queue.backlog, budget.count
    async with sessions.close_chats(["one"]):
        assert occupied == (2, 3)
        assert released == [entry.input_id for entry in inputs]
        assert budget.count == budget.used == queue.backlog == 0


async def test_admitted_followup_runs_after_previous_response_fails():
    sessions = SessionRegistry()
    executed = []

    async def stream(text):
        executed.append(text)
        if text == "A":
            yield Event(object="response", status=RunStatus.Failed)
        else:
            yield DONE

    first, _ = await sessions.admit(
        RunRequest(
            "A",
            stream,
            owner=sentinel.workspace,
            envelope=user_input("one", "A"),
        ),
    )
    followup, _ = await sessions.admit(
        RunRequest(
            "B",
            stream,
            owner=sentinel.workspace,
            envelope=user_input("one", "B"),
        ),
    )
    assert followup.disposition == "followup_queued"
    assert await sessions.wait_all_done(1)
    assert first.status == "failed" and followup.status == "completed"
    assert executed == ["A", "B"]


@pytest.mark.parametrize(("limit", "submitted"), [(None, 513), (2, 3)])
async def test_run_capacity_applies_only_when_configured(limit, submitted):
    sessions = (
        SessionRegistry() if limit is None else SessionRegistry(max_runs=limit)
    )
    release = asyncio.Event()

    async def stream(_):
        await release.wait()
        yield DONE

    async def submit(index):
        receipt, _ = await sessions.admit(
            RunRequest(
                None,
                stream,
                owner=sentinel.workspace,
                envelope=user_input(str(index), "A"),
            ),
        )
        return receipt

    try:
        receipts = await asyncio.gather(*(submit(i) for i in range(submitted)))
        accepted = submitted if limit is None else limit
        assert [r.disposition for r in receipts[:accepted]] == [
            "started",
        ] * accepted
        assert [r.reason for r in receipts[accepted:]] == ["capacity"] * (
            submitted - accepted
        )
    finally:
        release.set()
        assert await sessions.wait_all_done(3)


async def test_stale_native_stop_at_capacity_cannot_stop_the_next_run():
    sessions = SessionRegistry(max_runs=1)
    release = asyncio.Event()

    async def stream(_):
        await release.wait()
        yield DONE

    async def submit(chat, text, target=None):
        envelope = user_input(
            "origin" if target else chat,
            text,
            ("stop-event",) if target else (),
        )
        envelope.session_id = chat
        envelope.source = envelope.source.model_copy(update={"channel": "im"})
        if target:
            envelope.intent = "stop"
            envelope.expected_run_id = target
        receipt, _ = await sessions.admit(
            RunRequest(
                None,
                stream,
                owner=sentinel.workspace,
                envelope=envelope,
            ),
        )
        return receipt

    try:
        await submit("other", "busy")
        rejected = await submit("unresolved", "/stop", "finished-run")
        release.set()
        assert await sessions.wait_all_done(1)
        release.clear()

        current = await submit("chat", "new work")
        retried = await submit("chat", "/stop", current.run_id)
        assert rejected.reason == "stale_run"
        assert retried is rejected
        assert not sessions.active_run("chat").stopping
    finally:
        release.set()
        assert await sessions.wait_all_done(1)


async def test_backlog_overflow_detaches_reader_without_stopping_run():
    sessions = SessionRegistry(subscriber_queue_max=2)
    release = asyncio.Event()
    entered, saw_backlog = asyncio.Event(), asyncio.Event()
    reader = None

    async def stream(_):
        for _ in range(6):
            yield "data: {}\n\n"
        entered.set()
        await release.wait()
        yield DONE

    async def consume(queue):
        async for event in queue.events():
            if "reconnect_required" in event:
                saw_backlog.set()

    async with asyncio.timeout(3):
        receipt, queue = await sessions.admit(
            RunRequest(
                None,
                stream,
                owner=sentinel.workspace,
                envelope=user_input("chat", "A"),
            ),
            subscribe=True,
        )
        try:
            await entered.wait()
            reader = asyncio.create_task(consume(queue))
            await saw_backlog.wait()
            await asyncio.wait_for(reader, 1)
            assert await sessions.get_status(receipt.session_id) == "running"
        finally:
            release.set()
            if reader is not None:
                await asyncio.wait_for(reader, 1)
            assert await sessions.wait_all_done(1)
    assert receipt.status == "completed"


async def test_default_admission_accepts_more_than_1024_pending_inputs():
    sessions, release = SessionRegistry(), asyncio.Event()

    async def stream(_):
        await release.wait()
        yield DONE

    try:
        receipts = []
        for index in range(1026):
            receipt, _ = await sessions.admit(
                RunRequest(
                    None,
                    stream,
                    owner=sentinel.workspace,
                    envelope=user_input("chat", str(index)),
                ),
            )
            receipts.append(receipt)
        assert receipts[0].disposition == "started"
        assert all(
            receipt.disposition == "followup_queued"
            for receipt in receipts[1:]
        )
    finally:
        release.set()
        assert await sessions.wait_all_done(3)


def test_stream_defaults_keep_large_replay_and_many_subscribers():
    from qwenpaw.app.sessions.events import RunEventStream

    events = RunEventStream()
    for index in range(65_537):
        snapshot = (
            'data: {"id":"m","object":"message","role":"assistant",'
            '"type":"message","status":"in_progress",'
            f'"content":[{{"type":"text","text":"revision {index}"}}]}}\n\n'
        )
        events.publish(snapshot)
    replay = events.subscribe(replay_end=True)
    snapshot = json.loads(replay.get_nowait().removeprefix("data: "))
    assert snapshot["content"][-1]["text"] == "revision 65536"
    assert "replay_end" in replay.get_nowait()
    assert replay.empty()

    events = RunEventStream()
    subscribers = [events.subscribe() for _ in range(257)]
    frame = f"data: {DONE.model_dump_json()}\n\n"
    events.publish(frame)
    assert all(queue.get_nowait() == frame for queue in subscribers)


@pytest.mark.parametrize(
    "change",
    ["actor", "sender", "thread_id", "sdk_reply_to", "approval_level"],
)
async def test_other_principal_or_reply_target_cannot_interrupt(change):
    sessions = SessionRegistry()
    release = asyncio.Event()
    executed = []

    async def stream(request):
        executed.append(request.input[0].content[0].text)
        await release.wait()
        yield DONE

    async def submit(text, intent, different=False, target=None):
        identity = dict(
            actor="operator",
            sender="alice",
            thread_id="prices",
            sdk_reply_to="room",
            approval_level="STRICT",
        )
        if change == "sdk_reply_to":
            identity["thread_id"] = ""
        if different:
            identity[change] = "OFF" if change == "approval_level" else "other"
        request = AgentRequest(
            user_id="group",
            channel="im",
            session_id="room",
            acl_sender_id=identity["actor"],
            input=[
                Message(role="user", content=[{"type": "text", "text": text}]),
            ],
            channel_meta={
                "_sdk_sender_id": identity["sender"],
                "_sdk_message_ids": ("same-event",)
                if change == "sender" and intent == "interrupt"
                else (),
                "sdk_reply_to": identity["sdk_reply_to"],
                "thread_id": identity["thread_id"],
            },
            request_context={"approval_level": identity["approval_level"]},
        )
        envelope = SessionInput.from_request("chat", request)
        envelope.intent = intent
        envelope.expected_run_id = target
        receipt, _ = await sessions.admit(
            RunRequest(
                request,
                stream,
                owner=sentinel.workspace,
                envelope=envelope,
                steering=True,
            ),
        )
        return receipt

    first = await submit("stocks", "interrupt")
    try:
        stale = await submit("old", "steer", target="previous-run")
        assert stale.reason == "stale_run"
        unauthorized = await submit(
            "other",
            "steer",
            different=True,
            target=first.run_id,
        )
        assert unauthorized.reason == "run_not_accepting_steering"
        denied = await submit(
            "stop",
            "stop",
            different=True,
            target=first.run_id,
        )
        assert denied.reason == "run_control_denied"
        second = await submit("dinner", "interrupt", different=True)
        assert second.disposition == "followup_queued"
        assert not sessions.active_run("chat").stopping
    finally:
        release.set()
        assert await sessions.wait_all_done(2)
    assert executed == ["stocks", "dinner"]
    assert first.run_id != second.run_id
