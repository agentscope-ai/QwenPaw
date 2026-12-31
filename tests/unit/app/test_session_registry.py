# -*- coding: utf-8 -*-
"""Session execution, cancellation and output subscription lifetimes."""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.events import REPLAY_END_SSE
from qwenpaw.app.sessions.runtime import RunRequest
from qwenpaw.exceptions import ReplyDeliveryError
from qwenpaw.schemas import Event, RunStatus
from qwenpaw.tool_calls import CancelReason


async def _drain(queue: asyncio.Queue, n: int) -> list:
    """Read up to ``n`` items from ``queue`` with a small timeout."""
    items = []
    for _ in range(n):
        items.append(await asyncio.wait_for(queue.get(), timeout=1))
    return items


def _make_stream(events: list):
    async def stream(_payload):
        for ev in events:
            await asyncio.sleep(0)  # cooperate
            yield ev

    return stream


@pytest.mark.asyncio
async def test_background_task_tracks_until_completion_and_detaches():
    registry = SessionRegistry()
    release = asyncio.Event()
    start = Mock(side_effect=lambda: asyncio.create_task(release.wait()))
    owner = object()
    task = registry.start_background_task("workflow:report", start, owner)
    try:
        assert (await registry.get_global_status())["last_run_at"] is not None
        assert not await registry.snapshot_active_tasks(owner=object())
        assert await registry.snapshot_active_tasks(owner=owner) == {
            "workflow:report": task,
        }
        assert await registry.has_active_tasks_excluding(task) is False
        with pytest.raises(ValueError, match="already tracked"):
            registry.start_background_task(
                "workflow:report",
                start,
                owner=object(),
            )
        start.assert_called_once_with()
        prefix, queue = await registry.attach_materialized("workflow:report")
        release.set()
        await task
        assert await registry.snapshot_active_tasks() == {}
        assert [event async for event in queue.events(prefix)] == [
            REPLAY_END_SSE,
        ]
    finally:
        release.set()
        await task


@pytest.mark.asyncio
async def test_idle_session_has_no_work_to_stop_or_observe():
    registry = SessionRegistry()

    assert await registry.get_status("missing") == "idle"
    assert await registry.has_active_tasks() is False
    assert await registry.snapshot_active_tasks() == {}
    assert await registry.attach_materialized("missing") is None
    assert not await registry.request_stop("missing")
    assert await registry.wait_all_done(timeout=0)


@pytest.mark.asyncio
async def test_has_active_tasks_excluding_uses_task_identity():
    registry = SessionRegistry()
    started = asyncio.Event()
    release = asyncio.Event()
    producer_sees_other: list[bool] = []

    async def producer(_payload):
        producer_sees_other.append(
            await registry.has_active_tasks_excluding(
                asyncio.current_task(),
            ),
        )
        started.set()
        await release.wait()
        yield "data: done\n\n"

    queue = registry.start_if_idle(
        "tracked-producer",
        RunRequest(None, producer, owner=object()),
    ).events.subscribe()
    await asyncio.wait_for(started.wait(), timeout=1)

    assert producer_sees_other == [False]
    assert await registry.has_active_tasks_excluding(
        asyncio.current_task(),
    )

    release.set()
    async for _ in queue.events():
        pass


@pytest.mark.asyncio
async def test_streams_events_and_releases_finished_execution():
    registry = SessionRegistry()
    events = ["data: a\n\n", "data: b\n\n"]

    run = registry.start_if_idle(
        "run-1",
        RunRequest(None, _make_stream(events), owner=object()),
    )
    assert run is not None
    queue = run.events.subscribe()

    async with asyncio.timeout(2):
        assert [item async for item in queue.events()] == events

    # After completion the registry cleans up the run.
    assert await registry.get_status("run-1") == "idle"


async def test_same_chat_starts_one_producer_for_concurrent_callers():
    registry = SessionRegistry()
    release = asyncio.Event()

    async def stream(_):
        await release.wait()
        yield "data: done\n\n"

    producer = Mock(wraps=stream)

    async def start():
        return registry.start_if_idle(
            "chat",
            RunRequest(None, producer, owner=object()),
        )

    try:
        runs = await asyncio.gather(start(), start(), start())
        (started,) = (run for run in runs if run is not None)
        assert started is registry.active_run("chat")
    finally:
        release.set()
        assert await registry.wait_all_done(1)
    producer.assert_called_once_with(None)


async def test_failed_task_creation_leaves_the_chat_available(monkeypatch):
    from qwenpaw.app.sessions import registry as registry_module

    registry = SessionRegistry()
    work = RunRequest(None, _make_stream(["data: done\n\n"]), owner=object())
    with monkeypatch.context() as patch:
        patch.setattr(
            registry_module,
            "_create_task",
            Mock(side_effect=RuntimeError("create failed")),
        )
        with pytest.raises(RuntimeError, match="create failed"):
            registry.start_if_idle("chat", work)
    assert await registry.attach_materialized("chat") is None
    assert await registry.snapshot_active_tasks() == {}
    assert (await registry.get_global_status())["running_task_count"] == 0
    assert registry.start_if_idle("chat", work) is not None
    assert await registry.wait_all_done(1)


async def test_closing_a_replaced_direct_stream_keeps_its_successor_running():
    registry = SessionRegistry()
    workspace = SimpleNamespace(
        chat_manager=SimpleNamespace(
            get_chat_id_by_session=AsyncMock(return_value="chat"),
        ),
    )
    request = SimpleNamespace(
        session_id="session",
        user_id="user",
        channel="feishu",
    )
    release = asyncio.Event()

    async def stream(_):
        yield "first event"
        await release.wait()

    direct = registry.stream_direct(workspace, request, stream, AsyncMock())
    try:
        async with asyncio.timeout(1):
            assert await anext(direct) == "first event"
            assert await registry.request_stop("chat")
            successor = registry.start_if_idle(
                "chat",
                RunRequest(None, stream, owner=object()),
            )
            await direct.aclose()
            assert successor is registry.active_run("chat")
            assert successor is not None and not successor.task.cancelling()
    finally:
        release.set()
        await direct.aclose()
        assert await registry.wait_all_done(1)


async def test_closing_direct_stream_joins_its_foreground_tools():
    registry = SessionRegistry()
    workspace = SimpleNamespace(chat_manager=None)
    request = SimpleNamespace(channel="api", session_id="session", user_id="u")
    cancel_tools = AsyncMock()

    async def stream(_):
        yield "started"
        await asyncio.Future()

    direct = registry.stream_direct(
        workspace,
        request,
        stream,
        AsyncMock(),
        cancel_tools,
    )
    async with asyncio.timeout(1):
        try:
            assert await anext(direct) == "started"
            [key] = await registry.snapshot_active_tasks()
            run_id = registry.active_run(key).run_id
        finally:
            await direct.aclose()
    cancel_tools.assert_awaited_once()
    assert cancel_tools.await_args.kwargs["run_id"] == run_id
    assert await registry.snapshot_active_tasks() == {}


async def test_waiting_direct_request_does_not_reopen_deleted_chat():
    from qwenpaw.app.sessions.registry import RunUnavailableError

    registry = SessionRegistry()
    lookup = AsyncMock(return_value="original-chat")
    workspace = SimpleNamespace(
        chat_manager=SimpleNamespace(get_chat_id_by_session=lookup),
    )
    request = SimpleNamespace(channel="api", session_id="session", user_id="u")
    looked_up = asyncio.Event()
    deleted = asyncio.Event()
    queued = False

    async def ready():
        nonlocal queued
        if queued:
            await deleted.wait()
        else:
            queued = True
            looked_up.set()

    async def active(_):
        await asyncio.Future()
        yield

    async def unexpected(_):
        pytest.fail("A request waiting on a deleted chat started executing")
        yield

    registry.start_if_idle(
        "original-chat",
        RunRequest(None, active, owner=object()),
    )
    direct = registry.stream_direct(workspace, request, unexpected, ready)
    waiting = asyncio.create_task(anext(direct))
    try:
        async with asyncio.timeout(1):
            await looked_up.wait()
            async with registry.close_chats(["original-chat"]):
                lookup.return_value = "replacement-chat"
            deleted.set()
            with pytest.raises(RunUnavailableError, match="no longer exists"):
                await waiting
    finally:
        deleted.set()
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        await direct.aclose()


async def test_unaddressed_direct_stream_preserves_chat_replay(monkeypatch):
    from qwenpaw.app.sessions.runtime import current_run
    from qwenpaw.schemas import Event, RunStatus

    registry = SessionRegistry(completed_run_max=1)
    lookup = AsyncMock(return_value="chat")
    workspace = SimpleNamespace(
        chat_manager=SimpleNamespace(get_chat_id_by_session=lookup),
    )
    request = SimpleNamespace(channel="api", session_id="session", user_id="u")
    completed = Event(object="response", status=RunStatus.Completed)
    runs = []

    async def stream(_):
        runs.append(current_run.get())
        yield completed

    async def read_direct():
        direct = registry.stream_direct(
            workspace,
            request,
            stream,
            AsyncMock(),
        )
        async with asyncio.timeout(1):
            return [item async for item in direct]

    assert await read_direct() == [completed]
    lookup.return_value = None
    serialize = Mock(return_value=completed.model_dump_json())
    monkeypatch.setattr(Event, "model_dump_json", serialize)

    [event] = await read_direct()
    assert event is completed
    assert runs[-1].outcome == "completed"
    prefix, queue = await registry.attach_materialized("chat")
    [response, marker] = [event async for event in queue.events(prefix)]
    assert json.loads(response.removeprefix("data:"))["status"] == "completed"
    assert marker == REPLAY_END_SSE
    serialize.assert_not_called()


async def test_review_cannot_consume_or_leave_background_tool_results():
    from agentscope.message import Msg, TextBlock

    registry = SessionRegistry()
    terminal = Event(object="response", status=RunStatus.Completed)
    stream = _make_stream([terminal])
    chat = RunRequest(None, stream, owner=object())
    first = registry.start_if_idle("chat", chat)
    unread = first.background_results.start(first.run_id, "one", "tool")
    assert await registry.wait_all_done(1)
    hint = Msg(
        name="system",
        role="assistant",
        content=[TextBlock(text="one")],
    )
    first.background_results.complete(unread, hint)

    payload = SimpleNamespace(_publish_answer=AsyncMock())
    review = RunRequest(payload, stream, chat.owner)
    run = registry.start_if_idle("chat", review)
    late = run.background_results.start(run.run_id, "two", "tool")
    visible = run.background_results.pop_hints(run.run_id)
    assert await registry.wait_all_done(1)
    run.background_results.complete(late, hint)
    assert not visible and not run.background_results

    next_run = registry.start_if_idle("chat", chat)
    assert next_run.background_results.pop_hints(next_run.run_id) == [hint]
    assert await registry.wait_all_done(1)


@pytest.mark.parametrize("outcome", ["failed", "cancelled", "completed"])
async def test_unread_background_results_expire_and_release_idle_chat(
    monkeypatch,
    outcome,
):
    from agentscope.message import Msg, TextBlock
    from qwenpaw.tool_calls import _hint

    registry = SessionRegistry()
    monkeypatch.setattr(_hint, "_MAX_UNREAD", 2)
    monkeypatch.setattr(_hint, "_MAX_UNREAD_BYTES", 2048)
    terminal = Event(object="response", status=RunStatus(outcome))
    work = RunRequest(None, _make_stream([terminal]), owner=object())
    for index in range(5):
        run = registry.start_if_idle("chat", work)
        results = run.background_results
        result = results.start(run.run_id, "tool", "report")
        hint = Msg(
            name="system",
            role="assistant",
            content=[
                TextBlock(text="x" * 4096 if index == 4 else str(index)),
            ],
        )
        if index % 2:
            results.complete(result, hint)
        assert await registry.wait_all_done(1)
        assert run.outcome == outcome
        if not index % 2:
            results.complete(result, hint)
        if outcome != "completed":
            assert not results.pop_hints("later")

    listing = await results.read_background_result()
    assert len(listing.content[0].text.splitlines()) == 2
    latest = await results.read_background_result(run.run_id, "tool")
    assert "limit" in latest.content[0].text
    assert "x" * 4096 not in latest.content[0].text
    assert (
        "No unread"
        in (await results.read_background_result(run.run_id, "tool"))
        .content[0]
        .text
    )
    loop = asyncio.get_running_loop()
    with monkeypatch.context() as patch:
        now = loop.time() + _hint._UNREAD_SECONDS + 1
        patch.setattr(loop, "time", lambda: now)
        tick = asyncio.Event()
        loop.call_later(0, tick.set)
        await tick.wait()
    assert not results
    assert "chat" not in registry._sessions


async def test_deleted_chat_discards_late_background_result():
    from agentscope.message import Msg, TextBlock

    registry = SessionRegistry()
    run = registry.start_if_idle(
        "chat",
        RunRequest(None, _make_stream([]), owner=object()),
    )
    results = run.background_results
    result = results.start(run.run_id, "tool", "report")
    assert await registry.wait_all_done(1)
    async with registry.close_chats(["chat"]):
        assert not results
    results.complete(
        result,
        Msg(name="system", role="assistant", content=[TextBlock(text="late")]),
    )
    assert not results
    assert "chat" not in registry._sessions


async def test_completed_replay_can_expire_immediately():
    registry = SessionRegistry(reconnect_grace_seconds=0)
    event = "data: done\n\n"
    run = registry.start_if_idle(
        "chat",
        RunRequest(None, _make_stream([event]), owner=object()),
    )
    live = run.events.subscribe()
    assert await _drain(live, 2) == [event, None]
    assert await registry.attach_materialized("chat") is None


async def test_completed_replay_expires_by_age_and_completion_order(
    monkeypatch,
):
    registry = SessionRegistry(
        reconnect_grace_seconds=60,
        completed_run_max=1,
    )
    work = RunRequest(None, _make_stream(["data: done\n\n"]), owner=object())
    for chat in ("first", "second"):
        registry.start_if_idle(chat, work)
        assert await registry.wait_all_done(1)
    assert await registry.attach_materialized("first") is None
    assert await registry.attach_materialized("second") is not None

    # Let the loop run every callback due at each point in the grace period.
    loop = asyncio.get_running_loop()
    start = loop.time()
    with monkeypatch.context() as patch:
        now = start
        patch.setattr(loop, "time", lambda: now)
        for elapsed, retained in ((30, True), (61, False)):
            now = start + elapsed
            tick = asyncio.Event()
            loop.call_later(0, tick.set)
            await tick.wait()
            output = await registry.attach_materialized("second")
            assert (output is not None) == retained


@pytest.mark.asyncio
async def test_reports_completion_before_becoming_idle():
    registry = SessionRegistry()
    completions = []

    async def on_finished(run_key, finished_at):
        completions.append((run_key, finished_at))
        assert await registry.get_status(run_key) == "running"

    event = Event(object="response", status=RunStatus.Completed)
    terminal = f"data: {event.model_dump_json()}\n\n"
    queue = registry.start_if_idle(
        "run-with-callback",
        RunRequest(
            None,
            _make_stream([event]),
            owner=object(),
            finished=on_finished,
        ),
    ).events.subscribe()
    assert await asyncio.wait_for(queue.get(), timeout=1) == terminal
    assert await asyncio.wait_for(queue.get(), timeout=1) is None

    assert len(completions) == 1
    assert completions[0][0] == "run-with-callback"
    assert await registry.get_status("run-with-callback") == "idle"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ({"object": "response", "status": "completed"}, 1),
        ({"object": "message", "status": "completed"}, 0),
        ({"object": "response", "status": "failed"}, 0),
        ({"object": "response", "status": "canceled"}, 0),
        ({"object": "response", "status": "in_progress"}, 0),
        (
            {
                "object": "response",
                "status": "completed",
                "error": {"message": "model failed"},
            },
            0,
        ),
    ],
)
async def test_completion_callback_requires_successful_response(
    event,
    expected,
):
    registry = SessionRegistry()
    callback = AsyncMock()
    queue = registry.start_if_idle(
        "completion-test",
        RunRequest(
            None,
            _make_stream(
                [
                    SimpleNamespace(**event),
                    'data: {"object":"response","status":"completed"}\n\n',
                ],
            ),
            owner=object(),
            finished=callback,
        ),
    ).events.subscribe()
    async for _ in queue.events():
        pass

    assert callback.await_count == expected
    assert await registry.get_status("completion-test") == "idle"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "completed"),
    [
        (asyncio.CancelledError(), False),
        (RuntimeError("stream failed"), False),
        (ReplyDeliveryError("reply delivery failed"), True),
    ],
)
async def test_terminal_result_distinguishes_execution_and_delivery_failure(
    failure,
    completed,
):
    registry = SessionRegistry()
    callback = AsyncMock()

    async def stream(_payload):
        yield Event(object="response", status=RunStatus.Completed)
        raise failure

    queue = registry.start_if_idle(
        "interrupted-test",
        RunRequest(None, stream, owner=object(), finished=callback),
    ).events.subscribe()
    async for _ in queue.events():
        pass

    assert callback.await_count == int(completed)
    assert await registry.get_status("interrupted-test") == "idle"


@pytest.mark.asyncio
async def test_client_disconnect_waits_for_actual_background_completion():
    registry = SessionRegistry()
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()
    callback = AsyncMock(side_effect=lambda *_: finished.set())

    async def stream(_payload):
        started.set()
        await release.wait()
        yield Event(object="response", status=RunStatus.Completed)

    queue = registry.start_if_idle(
        "detached-completion",
        RunRequest(None, stream, owner=object(), finished=callback),
    ).events.subscribe()
    await asyncio.wait_for(started.wait(), timeout=1)
    queue.detach()
    callback.assert_not_awaited()
    assert await registry.get_status("detached-completion") == "running"

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1)
    callback.assert_awaited_once()
    assert await registry.get_status("detached-completion") == "idle"


@pytest.mark.asyncio
async def test_request_stop_cancels_live_run():
    registry = SessionRegistry()
    started, release = asyncio.Event(), asyncio.Event()
    cancel_reasons = []

    async def stream(_payload):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError as exc:
            cancel_reasons.append(exc.args)
            raise
        yield "done"

    assert registry.start_if_idle(
        "run-cancel",
        RunRequest(None, stream, owner=object()),
    )
    try:
        async with asyncio.timeout(1):
            await started.wait()
            assert await registry.get_status("run-cancel") == "running"
            assert await registry.request_stop("run-cancel", reason="timeout")
        assert cancel_reasons == [("timeout",)]
        assert await registry.get_status("run-cancel") == "idle"
    finally:
        release.set()
        assert await registry.wait_all_done(1)


@pytest.mark.asyncio
async def test_producer_exception_emits_error_sse():
    registry = SessionRegistry()

    async def boom(_payload):
        # Make the function an async generator without yielding anything,
        # so attach_or_start treats it like a real stream that errors out.
        if False:  # pylint: disable=using-constant-test
            yield
        raise RuntimeError("kaboom")

    queue = registry.start_if_idle(
        "run-error",
        RunRequest(None, boom, owner=object()),
    ).events.subscribe()

    err = await asyncio.wait_for(queue.get(), timeout=1)
    sentinel = await asyncio.wait_for(queue.get(), timeout=1)

    assert err.startswith("data: ")
    payload = json.loads(err[len("data: ") :].rstrip("\n"))
    assert payload == {"error": "internal server error"}
    assert sentinel is None


async def test_cancel_subscriber_leaves_producer_and_detaches():
    registry = SessionRegistry()
    release = asyncio.Event()

    async def producer(_):
        await release.wait()
        yield "data: done\n\n"

    run = registry.start_if_idle(
        "chat",
        RunRequest(None, producer, owner=object()),
    )
    prefix, queue = await registry.attach_materialized("chat")
    reader = queue.events(prefix)
    try:
        assert await asyncio.wait_for(anext(reader), 1) == REPLAY_END_SSE
        pending_read = asyncio.create_task(anext(reader))
        await asyncio.sleep(0)
        pending_read.cancel()
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(pending_read, 1)
        assert queue not in run.events.queues
        queue.detach()  # Releasing a disconnected reader is idempotent.
        assert not run.task.done()
    finally:
        release.set()
        assert await registry.wait_all_done(1)


async def test_channel_handoff_excludes_only_transferable_runs_from_drain():
    registry = SessionRegistry()
    owner, other_owner = object(), object()
    release = asyncio.Event()
    cancel_tools = AsyncMock()

    async def stream(_):
        await release.wait()
        yield "data: done\n\n"

    try:
        for key, run_owner, channel, transferable in (
            ("cron", owner, "wechat", True),
            ("inbound", owner, "wechat", False),
            ("other-owner", other_owner, "wechat", False),
            ("other-channel", owner, "console", False),
        ):
            assert registry.start_if_idle(
                key,
                RunRequest(
                    None,
                    stream,
                    owner=run_owner,
                    channel_id=channel,
                    handoff_safe=transferable,
                    cancel_tools=cancel_tools,
                ),
            )
        assert set(
            await registry.snapshot_active_tasks(
                owner=owner,
                channel_id="wechat",
            ),
        ) == {"cron", "inbound"}
        assert set(
            await registry.snapshot_active_tasks(
                owner=owner,
                channel_id="wechat",
                channel_handoff=True,
            ),
        ) == {"inbound"}
        inbound = registry.active_run("inbound")
        barriers = await registry.begin_owned_stop(
            owner,
            CancelReason.SHUTDOWN,
            channel_id="wechat",
        )
        assert await registry.wait_tasks_done(barriers, timeout=1)
        cancel_tools.assert_awaited_once_with(
            reason=CancelReason.SHUTDOWN,
            run_id=inbound.run_id,
        )
        assert set(await registry.snapshot_active_tasks()) == {
            "cron",
            "other-owner",
            "other-channel",
        }
        assert await registry.request_stop("cron")
        assert await registry.get_status("cron") == "idle"
    finally:
        release.set()
        await registry.wait_all_done(1)


@pytest.mark.asyncio
async def test_wait_all_done_times_out_when_task_runs():
    registry = SessionRegistry()
    release = asyncio.Event()

    async def producer(_payload):
        await release.wait()
        yield "data: done\n\n"

    queue = registry.start_if_idle(
        "run-long",
        RunRequest(None, producer, owner=object()),
    ).events.subscribe()

    try:
        assert not await registry.wait_all_done(timeout=0)
    finally:
        release.set()
        async for _ in queue.events():
            pass


@pytest.mark.asyncio
async def test_wait_all_done_waits_for_other_session_writers():
    registry = SessionRegistry()
    entered, release = asyncio.Event(), asyncio.Event()

    async def writer():
        with registry.session_execution(object()):
            entered.set()
            await release.wait()

    async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
        tasks.create_task(writer())
        await entered.wait()
        assert not await registry.wait_all_done(timeout=0)
        release.set()
        with registry.session_execution(object()):
            assert await registry.wait_all_done(timeout=1)


@pytest.mark.asyncio
async def test_snapshot_active_tasks_filters_by_owner():
    registry = SessionRegistry()
    owner_a = object()
    owner_b = object()
    release = asyncio.Event()

    async def producer(_payload):
        await release.wait()
        yield "data: done\n\n"

    queue_a = registry.start_if_idle(
        "run-owner-a",
        RunRequest(None, producer, owner=owner_a),
    ).events.subscribe()
    queue_b = registry.start_if_idle(
        "run-owner-b",
        RunRequest(None, producer, owner=owner_b),
    ).events.subscribe()

    try:
        snapshot = await registry.snapshot_active_tasks(owner=owner_a)
        assert list(snapshot) == ["run-owner-a"]
    finally:
        release.set()
        async for _ in queue_a.events():
            pass
        async for _ in queue_b.events():
            pass


@pytest.mark.asyncio
async def test_wait_tasks_done_ignores_runs_started_after_snapshot():
    registry = SessionRegistry()
    release_old = asyncio.Event()
    release_new = asyncio.Event()

    async def old_producer(_payload):
        await release_old.wait()
        yield "data: old\n\n"

    async def new_producer(_payload):
        await release_new.wait()
        yield "data: new\n\n"

    old_queue = registry.start_if_idle(
        "run-old",
        RunRequest(None, old_producer, owner=object()),
    ).events.subscribe()
    snapshot = await registry.snapshot_active_tasks()
    new_queue = registry.start_if_idle(
        "run-new",
        RunRequest(None, new_producer, owner=object()),
    ).events.subscribe()

    release_old.set()
    assert await registry.wait_tasks_done(
        list(snapshot.values()),
        timeout=1,
    )
    assert await registry.get_status("run-new") == "running"

    release_new.set()
    async for _ in old_queue.events():
        pass
    async for _ in new_queue.events():
        pass


async def test_same_session_name_in_two_agents_keeps_each_runs_usage():
    from qwenpaw.app.agent_context import (
        set_current_agent_id,
        set_current_session_id,
    )
    from qwenpaw.token_usage.counter import (
        record_session_tokens,
        track_session_tokens,
    )
    from qwenpaw.token_usage.model_wrapper import (
        TokenRecordingModelWrapper,
        set_conversation_context_tokens,
    )

    first_ready, second_ready, first_read = (asyncio.Event() for _ in range(3))
    observed = {}

    async def stream(agent):
        set_current_agent_id(agent)
        set_current_session_id("main")
        if agent == "second":
            await first_ready.wait()
        goal = track_session_tokens("main")
        if agent == "first":
            set_conversation_context_tokens(12)
            first_ready.set()
            await second_ready.wait()
        else:
            set_conversation_context_tokens(34)
            second_ready.set()
            await first_read.wait()
        record_session_tokens("main", 1)
        snapshot = TokenRecordingModelWrapper.peek_usage_for_session("main")
        observed[agent] = (snapshot["context_tokens"], goal.tokens)
        if agent == "first":
            first_read.set()
        yield Event(object="response", status=RunStatus.Completed)

    async with asyncio.timeout(2):
        runs = [
            SessionRegistry().start_if_idle(
                "main",
                RunRequest(agent, stream, owner=object()),
            )
            for agent in ("first", "second")
        ]
        await asyncio.gather(*(run.wait() for run in runs))
    assert observed == {"first": (12, 1), "second": (34, 1)}
