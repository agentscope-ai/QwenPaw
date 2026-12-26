# -*- coding: utf-8 -*-
"""Unit tests for ``qwenpaw.app.task_tracker.TaskTracker``.

Covers:
- idle/running status before/after a task
- external task registration round-trip and idempotency
- attach() to non-existent / completed / live runs
- attach_or_start() reuses an in-flight run vs. starting a new one
- request_stop() cancels and reports running state
- detach_subscriber() removes queues and is idempotent
- stream_from_queue() yields events and detaches on consumer exit
- wait_all_done() returns True when idle, False on timeout
- global status counters update via run lifecycle
"""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from qwenpaw.app.replay_store import RECONNECT_REQUIRED_SSE
from qwenpaw.app.task_tracker import TaskTracker

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _drain(queue: asyncio.Queue, n: int) -> list:
    """Read up to ``n`` items from ``queue`` with a small timeout."""
    items = []
    for _ in range(n):
        items.append(await asyncio.wait_for(queue.get(), timeout=1))
    return items


def _make_stream(events: list[str]):
    async def stream(_payload):
        for ev in events:
            await asyncio.sleep(0)  # cooperate
            yield ev

    return stream


# ---------------------------------------------------------------------------
# get_status / has_active_tasks / list_active_tasks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_background_task_tracks_until_completion_and_detaches():
    tracker = TaskTracker()
    release = asyncio.Event()
    start = Mock(side_effect=lambda: asyncio.create_task(release.wait()))
    task = tracker.start_background_task("workflow:report", start)
    try:
        assert await tracker.snapshot_active_tasks() == {
            "workflow:report": task,
        }
        assert await tracker.has_active_tasks_excluding(task) is False
        with pytest.raises(ValueError, match="already tracked"):
            tracker.start_background_task("workflow:report", start)
        start.assert_called_once_with()
        queue = await tracker.attach("workflow:report")
        release.set()
        await task
        assert await tracker.snapshot_active_tasks() == {}
        assert tracker._runs == {}
        assert await queue.get() is not None  # Replay boundary.
        assert await queue.get() is None
    finally:
        release.set()
        await task


@pytest.mark.asyncio
async def test_get_status_idle_for_unknown_run_key():
    tracker = TaskTracker()

    assert await tracker.get_status("missing") == "idle"
    assert await tracker.has_active_tasks() is False
    assert await tracker.list_active_tasks() == []


@pytest.mark.asyncio
async def test_attach_returns_none_for_unknown_run_key():
    tracker = TaskTracker()

    assert await tracker.attach("missing") is None


@pytest.mark.asyncio
async def test_has_active_tasks_excluding_uses_task_identity():
    tracker = TaskTracker()
    started = asyncio.Event()
    release = asyncio.Event()
    producer_sees_other: list[bool] = []

    async def producer(_payload):
        producer_sees_other.append(
            await tracker.has_active_tasks_excluding(
                asyncio.current_task(),
            ),
        )
        started.set()
        await release.wait()
        yield "data: done\n\n"

    queue, _ = await tracker.attach_or_start(
        "tracked-producer",
        None,
        producer,
    )
    await asyncio.wait_for(started.wait(), timeout=1)

    assert producer_sees_other == [False]
    assert await tracker.has_active_tasks_excluding(
        asyncio.current_task(),
    )

    release.set()
    async for _ in tracker.stream_from_queue(queue, "tracked-producer"):
        pass


# ---------------------------------------------------------------------------
# attach_or_start: producer/consumer flow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_attach_or_start_streams_events_and_marks_completion():
    tracker = TaskTracker()
    events = ["data: a\n\n", "data: b\n\n"]

    queue, is_new = await tracker.attach_or_start(
        "run-1",
        payload=None,
        stream_fn=_make_stream(events),
    )

    assert is_new is True

    # Drain the two real events plus the SENTINEL terminator.
    a = await asyncio.wait_for(queue.get(), timeout=1)
    b = await asyncio.wait_for(queue.get(), timeout=1)
    sentinel = await asyncio.wait_for(queue.get(), timeout=1)

    assert [a, b] == events
    assert sentinel is None

    # Completion is idle immediately, while terminal replay remains available
    # for a reconnect that started from a concurrent history request.
    assert await tracker.get_status("run-1") == "idle"
    replay = await tracker.attach("run-1")
    assert replay is not None
    assert await _drain(replay, 4) == [
        *events,
        'data: {"type": "replay_end"}\n\n',
        None,
    ]


@pytest.mark.asyncio
async def test_completed_replay_can_expire_immediately():
    tracker = TaskTracker(reconnect_grace_seconds=0)

    queue, _ = await tracker.attach_or_start(
        "run-expire",
        payload=None,
        stream_fn=_make_stream(["data: done\n\n"]),
    )
    assert await _drain(queue, 2) == ["data: done\n\n", None]

    assert await tracker.attach("run-expire") is None
    assert "run-expire" not in tracker._runs


@pytest.mark.asyncio
async def test_attach_or_start_reports_completion_before_becoming_idle():
    tracker = TaskTracker()
    completions = []

    async def on_finished(run_key, finished_at):
        completions.append((run_key, finished_at))
        assert await tracker.get_status(run_key) == "running"

    event = {f"object": f"response", f"status": f"completed"}
    terminal = f"data: {json.dumps(event)}\n\n"
    queue, _ = await tracker.attach_or_start(
        "run-with-callback",
        payload=None,
        stream_fn=_make_stream([terminal]),
        on_finished=on_finished,
    )
    assert await asyncio.wait_for(queue.get(), timeout=1) == terminal
    assert await asyncio.wait_for(queue.get(), timeout=1) is None

    assert len(completions) == 1
    assert completions[0][0] == "run-with-callback"
    assert await tracker.get_status("run-with-callback") == "idle"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"event", f"expected"),
    [
        ({f"object": f"response", f"status": f"completed"}, 1),
        ({f"object": f"message", f"status": f"completed"}, 0),
        ({f"object": f"response", f"status": f"failed"}, 0),
        ({f"object": f"response", f"status": f"canceled"}, 0),
        ({f"object": f"response", f"status": f"in_progress"}, 0),
        (
            {
                f"object": f"response",
                f"status": f"completed",
                f"error": {f"message": f"model failed"},
            },
            0,
        ),
    ],
)
async def test_completion_callback_requires_successful_response(
    event,
    expected,
):
    tracker = TaskTracker()
    callback = AsyncMock()
    queue, _ = await tracker.attach_or_start(
        f"completion-test",
        payload=None,
        stream_fn=_make_stream([f"data: {json.dumps(event)}\n\n"]),
        on_finished=callback,
    )
    async for _ in tracker.stream_from_queue(queue, f"completion-test"):
        pass

    assert callback.await_count == expected
    assert await tracker.get_status(f"completion-test") == f"idle"


@pytest.mark.asyncio
@pytest.mark.parametrize(f"cancel", [False, True])
async def test_failed_or_canceled_producer_does_not_mark_completion(cancel):
    tracker = TaskTracker()
    callback = AsyncMock()

    async def stream(_payload):
        event = {f"object": f"response", f"status": f"completed"}
        yield f"data: {json.dumps(event)}\n\n"
        if cancel:
            raise asyncio.CancelledError()
        raise RuntimeError(f"stream failed")

    queue, _ = await tracker.attach_or_start(
        f"interrupted-test",
        payload=None,
        stream_fn=stream,
        on_finished=callback,
    )
    async for _ in tracker.stream_from_queue(queue, f"interrupted-test"):
        pass

    callback.assert_not_awaited()
    assert await tracker.get_status(f"interrupted-test") == f"idle"


@pytest.mark.asyncio
async def test_client_disconnect_waits_for_actual_background_completion():
    tracker = TaskTracker()
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()
    callback = AsyncMock(side_effect=lambda *_: finished.set())

    async def stream(_payload):
        started.set()
        await release.wait()
        event = {f"object": f"response", f"status": f"completed"}
        yield f"data: {json.dumps(event)}\n\n"

    queue, _ = await tracker.attach_or_start(
        f"detached-completion",
        payload=None,
        stream_fn=stream,
        on_finished=callback,
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    await tracker.detach_subscriber(f"detached-completion", queue)
    callback.assert_not_awaited()
    assert await tracker.get_status(f"detached-completion") == f"running"

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1)
    callback.assert_awaited_once()
    assert await tracker.get_status(f"detached-completion") == f"idle"


@pytest.mark.asyncio
async def test_attach_or_start_existing_run_returns_buffer_replay():
    tracker = TaskTracker()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_stream(_payload):
        yield "data: first\n\n"
        started.set()
        await release.wait()
        yield "data: second\n\n"

    queue_a, new_a = await tracker.attach_or_start(
        "run-2",
        payload=None,
        stream_fn=slow_stream,
    )
    assert new_a is True

    # Wait until the producer has yielded the first event so the buffer
    # contains something to replay.
    await asyncio.wait_for(started.wait(), timeout=1)
    # Yield once more so the broadcast under the lock completes before
    # the second attach_or_start tries to read the buffer.
    await asyncio.sleep(0)

    queue_b, new_b = await tracker.attach_or_start(
        "run-2",
        payload=None,
        stream_fn=_make_stream([]),  # must NOT be invoked
    )
    assert new_b is False

    # queue_b should be pre-filled with the buffered first event.
    first_b = await asyncio.wait_for(queue_b.get(), timeout=1)
    assert first_b == "data: first\n\n"

    # Let the producer finish.
    release.set()

    # Both queues see the remaining events and the terminator.
    rest_a = await _drain(queue_a, 3)  # first, second, SENTINEL
    rest_b = await _drain(queue_b, 2)  # second, SENTINEL

    assert rest_a == ["data: first\n\n", "data: second\n\n", None]
    assert rest_b == ["data: second\n\n", None]


def _two_events(started: asyncio.Event, release: asyncio.Event):
    async def stream(_payload):
        yield "data: first\n\n"
        started.set()
        await release.wait()
        yield "data: second\n\n"

    return stream


@pytest.mark.asyncio
@pytest.mark.parametrize("started_by", ["chat_input", "voice_input"])
async def test_voice_input_follows_a_run_of_its_user_from_now_on(started_by):
    tracker, owner = TaskTracker(), object()
    started, release = asyncio.Event(), asyncio.Event()
    await tracker.attach_or_start(
        "run-voice",
        None,
        _two_events(started, release),
        owner=owner,
        **{started_by: True},
    )
    await asyncio.wait_for(started.wait(), timeout=1)

    queue, is_new = await tracker.attach_or_start(
        "run-voice",
        None,
        _make_stream([]),  # must NOT be invoked
        owner=owner,
        preempt_notification=True,
        voice_input=True,
    )

    state = tracker._runs["run-voice"]
    assert is_new is False and queue.wait_only is False
    assert queue.run_task is state.task and queue in state.queues
    release.set()
    # Unlike any other subscriber, it gets nothing of what was sent before.
    assert await _drain(queue, 2) == ["data: second\n\n", None]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("same_owner", "fields"),
    [
        (True, {}),  # a scheduled or a background run, for example
        (False, {"chat_input": True}),
        (False, {"voice_input": True}),
    ],
)
async def test_voice_input_only_waits_for_a_run_that_is_not_its_users(
    same_owner,
    fields,
):
    tracker, owner = TaskTracker(), object()
    started, release = asyncio.Event(), asyncio.Event()
    running, _ = await tracker.attach_or_start(
        "run-other",
        None,
        _two_events(started, release),
        owner=owner if same_owner else object(),
        **fields,
    )
    await asyncio.wait_for(started.wait(), timeout=1)

    queue, is_new = await tracker.attach_or_start(
        "run-other",
        None,
        _make_stream([]),  # must NOT be invoked
        owner=owner,
        preempt_notification=True,
        voice_input=True,
    )

    state = tracker._runs["run-other"]
    assert is_new is False and queue.wait_only is True
    assert queue.run_task is state.task
    # It is no subscriber: there is only the end of that run to wait for.
    assert state.queues == [running] and queue.empty()
    assert not state.task.cancelling()
    release.set()
    await asyncio.wait({queue.run_task}, timeout=1)
    assert queue.run_task.done() and queue.empty()
    assert await _drain(running, 3) == [
        "data: first\n\n",
        "data: second\n\n",
        None,
    ]


# ---------------------------------------------------------------------------
# request_stop: cancellation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_stop_cancels_live_run():
    tracker = TaskTracker()
    started = asyncio.Event()
    cancel_reasons = []

    async def long_stream(_payload):
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError as exc:
            cancel_reasons.append(exc.args)
            raise
        yield "never"

    await tracker.attach_or_start(
        "run-cancel",
        payload=None,
        stream_fn=long_stream,
    )
    await asyncio.wait_for(started.wait(), timeout=1)

    assert await tracker.get_status("run-cancel") == "running"

    stopped = await tracker.request_stop("run-cancel", reason="timeout")
    assert stopped is True
    assert cancel_reasons == [("timeout",)]

    # Give the task loop time to process cancellation and cleanup.
    await asyncio.sleep(0.05)

    assert await tracker.get_status("run-cancel") == "idle"


@pytest.mark.asyncio
async def test_request_stop_during_finalization_still_ends_subscribers():
    tracker = TaskTracker()
    callback_started = asyncio.Event()
    callback_release = asyncio.Event()

    async def on_finished(_run_key, _finished_at):
        callback_started.set()
        await callback_release.wait()

    terminal = (
        "data: "
        + json.dumps({"object": "response", "status": "completed"})
        + "\n\n"
    )
    queue, _ = await tracker.attach_or_start(
        "run-stop-finishing",
        payload=None,
        stream_fn=_make_stream([terminal]),
        on_finished=on_finished,
    )
    await asyncio.wait_for(callback_started.wait(), timeout=1)

    stop = asyncio.create_task(tracker.request_stop("run-stop-finishing"))
    await asyncio.sleep(0)  # the producer is cancelled in its callback
    callback_release.set()

    assert await asyncio.wait_for(stop, timeout=1) is True
    assert await _drain(queue, 2) == [terminal, None]
    assert await tracker.get_status("run-stop-finishing") == "idle"
    # Retained like a run that finished undisturbed. The replay store folds
    # the terminal event, so only what follows it is compared.
    replay = await tracker.attach("run-stop-finishing")
    assert replay is not None
    assert (await _drain(replay, 3))[1:] == [
        'data: {"type": "replay_end"}\n\n',
        None,
    ]


@pytest.mark.asyncio
async def test_request_stop_before_the_first_step_still_ends_subscribers():
    tracker = TaskTracker()
    stream = Mock()
    queue, _ = await tracker.attach_or_start(
        "run-stop-unstarted",
        payload=None,
        stream_fn=stream,
    )

    # Nothing has yielded to the loop, so the producer has not taken a step.
    # Its task is cancelled without running any of it, cleanup included.
    assert await tracker.request_stop("run-stop-unstarted") is True
    stream.assert_not_called()

    assert await _drain(queue, 1) == [None]
    assert await tracker.get_status("run-stop-unstarted") == "idle"
    # Retained like any run that ended, with nothing to replay.
    replay = await tracker.attach("run-stop-unstarted")
    assert replay is not None
    assert await _drain(replay, 2) == [
        'data: {"type": "replay_end"}\n\n',
        None,
    ]
    # It never began, so the agent status reports no run for it.
    status = await tracker.get_global_status()
    assert status["last_run_at"] is None and status["last_finish_at"] is None


@pytest.mark.asyncio
async def test_run_stopped_before_its_first_step_spares_its_successor():
    # Without a grace period an ended run is removed from its key at once.
    tracker = TaskTracker(reconnect_grace_seconds=0)
    old_queue, _ = await tracker.attach_or_start(
        "run-reused",
        payload=None,
        stream_fn=Mock(),
    )
    assert await tracker.request_stop("run-reused") is True
    # The stop returns once the task has ended. The bookkeeping of a task
    # that never ran comes after that, so the next run is registered first.
    assert tracker._runs["run-reused"].finish_time is None
    release = asyncio.Event()

    async def stream(_payload):
        await release.wait()
        yield "data: new\n\n"

    new_queue, is_new = await tracker.attach_or_start(
        "run-reused",
        payload=None,
        stream_fn=stream,
    )
    assert is_new is True
    successor = tracker._runs["run-reused"]

    assert await _drain(old_queue, 1) == [None]
    assert tracker._runs.get("run-reused") is successor
    assert await tracker.get_status("run-reused") == "running"
    release.set()
    assert await _drain(new_queue, 2) == ["data: new\n\n", None]
    assert await tracker.get_status("run-reused") == "idle"


@pytest.mark.asyncio
async def test_user_run_preempts_preemptible_notification_run():
    tracker = TaskTracker()
    started = asyncio.Event()
    cancel_reasons = []

    async def notification_stream(_payload):
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError as exc:
            cancel_reasons.append(exc.args)
            raise
        yield "never"

    async def user_stream(_payload):
        await asyncio.sleep(0)
        yield "data: user\n\n"

    notification_queue, is_new = await tracker.attach_or_start(
        "run-preempt",
        payload=None,
        stream_fn=notification_stream,
        preemptible=True,
    )
    assert is_new is True
    await asyncio.wait_for(started.wait(), timeout=1)

    user_queue, is_new_user = await tracker.attach_or_start(
        "run-preempt",
        payload=None,
        stream_fn=user_stream,
        preempt_notification=True,
    )

    assert is_new_user is True
    assert cancel_reasons == [("preempted_by_user",)]
    assert notification_queue.preempted is True
    assert await asyncio.wait_for(notification_queue.get(), timeout=1) is None
    assert (
        await asyncio.wait_for(user_queue.get(), timeout=1) == "data: user\n\n"
    )
    assert await asyncio.wait_for(user_queue.get(), timeout=1) is None
    assert await tracker.get_status("run-preempt") == "idle"


@pytest.mark.asyncio
async def test_user_run_does_not_preempt_normal_run():
    tracker = TaskTracker()
    started = asyncio.Event()
    cancel_reasons = []

    async def normal_stream(_payload):
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError as exc:
            cancel_reasons.append(exc.args)
            raise
        yield "never"

    queue, is_new = await tracker.attach_or_start(
        "run-normal",
        payload=None,
        stream_fn=normal_stream,
    )
    assert is_new is True
    await asyncio.wait_for(started.wait(), timeout=1)

    other_queue, other_new = await tracker.attach_or_start(
        "run-normal",
        payload=None,
        stream_fn=_make_stream(["data: other\n\n"]),
        preempt_notification=True,
    )

    assert other_new is False
    assert queue.preempted is False
    assert other_queue.preempted is False
    assert cancel_reasons == []

    await tracker.request_stop("run-normal")
    assert await tracker.get_status("run-normal") == "idle"


@pytest.mark.asyncio
async def test_preemptible_run_requires_user_preempt_flag():
    tracker = TaskTracker()
    started = asyncio.Event()
    cancel_reasons = []

    async def notification_stream(_payload):
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError as exc:
            cancel_reasons.append(exc.args)
            raise
        yield "never"

    queue, is_new = await tracker.attach_or_start(
        "run-notify-safe",
        payload=None,
        stream_fn=notification_stream,
        preemptible=True,
    )
    assert is_new is True
    await asyncio.wait_for(started.wait(), timeout=1)

    _other_queue, other_new = await tracker.attach_or_start(
        "run-notify-safe",
        payload=None,
        stream_fn=_make_stream(["data: other\n\n"]),
        preemptible=True,
    )

    assert other_new is False
    assert queue.preempted is False
    assert cancel_reasons == []

    await tracker.request_stop("run-notify-safe")
    assert await tracker.get_status("run-notify-safe") == "idle"


@pytest.mark.asyncio
async def test_concurrent_user_runs_only_one_preempts_notification():
    tracker = TaskTracker()
    started = asyncio.Event()

    async def notification_stream(_payload):
        started.set()
        await asyncio.sleep(60)
        yield "never"

    async def user_stream(payload):
        await asyncio.sleep(0)
        yield f"data: {payload}\n\n"

    await tracker.attach_or_start(
        "run-concurrent-preempt",
        payload=None,
        stream_fn=notification_stream,
        preemptible=True,
    )
    await asyncio.wait_for(started.wait(), timeout=1)

    results = await asyncio.gather(
        tracker.attach_or_start(
            "run-concurrent-preempt",
            payload="first",
            stream_fn=user_stream,
            preempt_notification=True,
        ),
        tracker.attach_or_start(
            "run-concurrent-preempt",
            payload="second",
            stream_fn=user_stream,
            preempt_notification=True,
        ),
    )

    assert [is_new for _, is_new in results].count(True) == 1
    assert [is_new for _, is_new in results].count(False) == 1
    for queue, _ in results:
        while True:
            item = await asyncio.wait_for(queue.get(), timeout=1)
            if item is None:
                break
    assert await tracker.get_status("run-concurrent-preempt") == "idle"


@pytest.mark.asyncio
async def test_user_run_waits_for_finishing_notification_run():
    tracker = TaskTracker()
    callback_started = asyncio.Event()
    callback_release = asyncio.Event()

    async def on_finished(_run_key, _finished_at):
        callback_started.set()
        await callback_release.wait()

    terminal = (
        "data: "
        + json.dumps({"object": "response", "status": "completed"})
        + "\n\n"
    )
    notification_queue, _ = await tracker.attach_or_start(
        "run-finishing",
        payload=None,
        stream_fn=_make_stream([terminal]),
        on_finished=on_finished,
        preemptible=True,
    )
    await asyncio.wait_for(callback_started.wait(), timeout=1)

    user_task = asyncio.create_task(
        tracker.attach_or_start(
            "run-finishing",
            payload=None,
            stream_fn=_make_stream(["data: user\n\n"]),
            preempt_notification=True,
        ),
    )
    try:
        await asyncio.sleep(0)
        assert not user_task.done()
        assert notification_queue.preempted is False

        callback_release.set()
        user_queue, is_new = await asyncio.wait_for(user_task, timeout=1)
    finally:
        callback_release.set()
        if not user_task.done():
            user_task.cancel()
        await asyncio.gather(user_task, return_exceptions=True)

    assert is_new is True
    assert notification_queue.preempted is False
    assert (
        await asyncio.wait_for(notification_queue.get(), timeout=1) == terminal
    )
    assert await asyncio.wait_for(notification_queue.get(), timeout=1) is None
    assert (
        await asyncio.wait_for(user_queue.get(), timeout=1) == "data: user\n\n"
    )
    assert await asyncio.wait_for(user_queue.get(), timeout=1) is None
    assert await tracker.get_status("run-finishing") == "idle"


@pytest.mark.asyncio
async def test_preemptible_run_is_sticky_after_completed_response():
    tracker = TaskTracker()
    response_seen = asyncio.Event()
    release = asyncio.Event()

    async def late_cleanup_stream(_payload):
        yield (
            "data: "
            + json.dumps({"object": "response", "status": "completed"})
            + "\n\n"
        )
        response_seen.set()
        await release.wait()

    terminal_queue, is_new = await tracker.attach_or_start(
        "run-completed",
        payload=None,
        stream_fn=late_cleanup_stream,
        preemptible=True,
    )
    assert is_new is True
    await asyncio.wait_for(response_seen.wait(), timeout=1)
    # Let the producer process the terminal event before the next request.
    await asyncio.sleep(0)

    _other_queue, other_new = await tracker.attach_or_start(
        "run-completed",
        payload=None,
        stream_fn=_make_stream(["data: other\n\n"]),
        preempt_notification=True,
    )

    assert other_new is False
    assert terminal_queue.preempted is False
    release.set()
    while True:
        item = await asyncio.wait_for(terminal_queue.get(), timeout=1)
        if item is None:
            break
    assert await tracker.get_status("run-completed") == "idle"


@pytest.mark.asyncio
async def test_request_stop_returns_false_when_no_run():
    tracker = TaskTracker()

    assert await tracker.request_stop("missing") is False


# ---------------------------------------------------------------------------
# Error path: producer exception broadcasts an error SSE.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_producer_exception_emits_error_sse():
    tracker = TaskTracker()

    async def boom(_payload):
        # Make the function an async generator without yielding anything,
        # so attach_or_start treats it like a real stream that errors out.
        if False:  # pylint: disable=using-constant-test
            yield
        raise RuntimeError("kaboom")

    queue, _ = await tracker.attach_or_start(
        "run-error",
        payload=None,
        stream_fn=boom,
    )

    err = await asyncio.wait_for(queue.get(), timeout=1)
    sentinel = await asyncio.wait_for(queue.get(), timeout=1)

    assert err.startswith("data: ")
    payload = json.loads(err[len("data: ") :].rstrip("\n"))
    assert payload == {"error": "internal server error"}
    assert sentinel is None


# ---------------------------------------------------------------------------
# detach_subscriber: idempotent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_detach_subscriber_is_idempotent():
    tracker = TaskTracker()
    started = asyncio.Event()
    release = asyncio.Event()

    async def gated(_payload):
        started.set()
        await release.wait()
        yield "data: done\n\n"

    queue, _ = await tracker.attach_or_start(
        "run-detach",
        payload=None,
        stream_fn=gated,
    )
    await asyncio.wait_for(started.wait(), timeout=1)

    # Detach twice — second call is a no-op.
    await tracker.detach_subscriber("run-detach", queue)
    await tracker.detach_subscriber("run-detach", queue)
    # Detaching a never-registered run also no-ops.
    await tracker.detach_subscriber("nope", queue)

    release.set()
    # Drain to allow producer cleanup.
    await asyncio.sleep(0.05)


# ---------------------------------------------------------------------------
# stream_from_queue: consumer detaches on exit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_from_queue_yields_until_sentinel_and_detaches():
    tracker = TaskTracker()
    events = ["data: 1\n\n", "data: 2\n\n"]

    queue, _ = await tracker.attach_or_start(
        "run-stream",
        payload=None,
        stream_fn=_make_stream(events),
    )

    collected = [
        item async for item in tracker.stream_from_queue(queue, "run-stream")
    ]

    assert collected == events
    # After streaming, run is cleaned up, so detach should be a no-op.
    assert await tracker.get_status("run-stream") == "idle"


@pytest.mark.parametrize("owns_run", [False, True])
async def test_cancel_stream_only_stops_owned_producer_after_cleanup(owns_run):
    tracker = TaskTracker()
    started, release, cleaning, finish, interrupted = (
        asyncio.Event() for _ in range(5)
    )
    cancelled = []

    async def producer(_payload):
        started.set()
        try:
            await release.wait()
            yield "done"
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        finally:
            cleaning.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                interrupted.set()
                raise

    queue, _ = await tracker.attach_or_start("owned", None, producer)
    task = tracker._runs["owned"].task

    async def consume():
        options = {"cancel_run": True} if owns_run else {}
        async for _ in tracker.stream_from_queue(queue, "owned", **options):
            pass

    consumer = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), 1)
    await asyncio.sleep(0)
    consumer.cancel()
    try:
        if owns_run:
            await asyncio.wait_for(cleaning.wait(), 1)
            consumer.cancel()
            done, _ = await asyncio.wait({consumer}, timeout=0.01)
            assert not done and not interrupted.is_set()
        else:
            await consumer
            assert not consumer.cancelled()
            assert not task.done() and not task.cancelling()
            assert not cleaning.is_set()
            assert queue not in tracker._runs["owned"].queues
        release.set()
        finish.set()
        if owns_run:
            with pytest.raises(asyncio.CancelledError):
                await consumer
        await asyncio.gather(task, return_exceptions=True)
        assert cancelled == ([True] if owns_run else [])
        assert task.done()
        assert not interrupted.is_set()
        assert await tracker.get_status("owned") == "idle"
    finally:
        release.set()
        finish.set()
        await asyncio.gather(consumer, task, return_exceptions=True)


async def test_owned_stream_cancellation_never_stops_successor_run(
    monkeypatch,
):
    tracker = TaskTracker()
    release_old, release_new, reading, release_read = (
        asyncio.Event() for _ in range(4)
    )

    async def producer(release):
        await release.wait()
        yield "done"

    queue, _ = await tracker.attach_or_start("same-key", release_old, producer)
    old_task = tracker._runs["same-key"].task
    get = queue.get

    async def held_get():
        reading.set()
        await release_read.wait()
        return await get()

    monkeypatch.setattr(queue, "get", held_get)

    async def consume():
        async for _ in tracker.stream_from_queue(
            queue,
            "same-key",
            cancel_run=True,
        ):
            pass

    consumer = asyncio.create_task(consume())
    await asyncio.wait_for(reading.wait(), 1)
    release_old.set()
    await old_task
    _, is_new = await tracker.attach_or_start(
        "same-key",
        release_new,
        producer,
    )
    assert is_new
    successor = tracker._runs["same-key"].task
    try:
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consumer
        assert not successor.done() and not successor.cancelling()
    finally:
        release_read.set()
        release_new.set()
        await asyncio.gather(consumer, successor, return_exceptions=True)


# ---------------------------------------------------------------------------
# wait_all_done: timeout behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_channel_handoff_excludes_only_transferable_runs_from_drain():
    tracker = TaskTracker()
    owner, other_owner = object(), object()
    release = asyncio.Event()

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
            await tracker.attach_or_start(
                key,
                None,
                stream,
                owner=run_owner,
                channel_id=channel,
                channel_handoff_safe=transferable,
            )
        assert set(
            await tracker.snapshot_active_tasks(
                owner=owner,
                channel_id="wechat",
            ),
        ) == {"cron", "inbound"}
        assert set(
            await tracker.snapshot_active_tasks(
                owner=owner,
                channel_id="wechat",
                channel_handoff=True,
            ),
        ) == {"inbound"}
        assert await tracker.get_status("cron") == "running"
        assert await tracker.request_stop("cron")
        assert await tracker.get_status("cron") == "idle"
        assert await tracker.get_status("inbound") == "running"
    finally:
        release.set()
        await tracker.wait_all_done(1)


@pytest.mark.asyncio
async def test_wait_all_done_returns_true_when_idle():
    tracker = TaskTracker()

    assert await tracker.wait_all_done(timeout=0.5) is True


@pytest.mark.asyncio
async def test_wait_all_done_times_out_when_task_runs():
    tracker = TaskTracker()
    release = asyncio.Event()

    async def producer(_payload):
        await release.wait()
        yield "data: done\n\n"

    queue, _ = await tracker.attach_or_start(
        "run-long",
        payload=None,
        stream_fn=producer,
    )

    try:
        assert await tracker.wait_all_done(timeout=0.2) is False
    finally:
        release.set()
        async for _ in tracker.stream_from_queue(queue, "run-long"):
            pass


@pytest.mark.asyncio
async def test_snapshot_active_tasks_filters_by_owner():
    tracker = TaskTracker()
    owner_a = object()
    owner_b = object()
    release = asyncio.Event()

    async def producer(_payload):
        await release.wait()
        yield "data: done\n\n"

    queue_a, _ = await tracker.attach_or_start(
        "run-owner-a",
        None,
        producer,
        owner=owner_a,
    )
    queue_b, _ = await tracker.attach_or_start(
        "run-owner-b",
        None,
        producer,
        owner=owner_b,
    )

    try:
        snapshot = await tracker.snapshot_active_tasks(owner=owner_a)
        assert list(snapshot) == ["run-owner-a"]
    finally:
        release.set()
        async for _ in tracker.stream_from_queue(queue_a, "run-owner-a"):
            pass
        async for _ in tracker.stream_from_queue(queue_b, "run-owner-b"):
            pass


@pytest.mark.asyncio
async def test_wait_tasks_done_ignores_runs_started_after_snapshot():
    tracker = TaskTracker()
    release_old = asyncio.Event()
    release_new = asyncio.Event()

    async def old_producer(_payload):
        await release_old.wait()
        yield "data: old\n\n"

    async def new_producer(_payload):
        await release_new.wait()
        yield "data: new\n\n"

    old_queue, _ = await tracker.attach_or_start(
        "run-old",
        None,
        old_producer,
    )
    snapshot = await tracker.snapshot_active_tasks()
    new_queue, _ = await tracker.attach_or_start(
        "run-new",
        None,
        new_producer,
    )

    release_old.set()
    assert await tracker.wait_tasks_done(
        list(snapshot.values()),
        timeout=1,
    )
    assert await tracker.get_status("run-new") == "running"

    release_new.set()
    async for _ in tracker.stream_from_queue(old_queue, "run-old"):
        pass
    async for _ in tracker.stream_from_queue(new_queue, "run-new"):
        pass


# ---------------------------------------------------------------------------
# Concurrent attach / start safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_attach_or_start_only_one_producer():
    tracker = TaskTracker()
    invocations = 0
    release = asyncio.Event()

    async def producer(_payload):
        nonlocal invocations
        invocations += 1
        await release.wait()
        yield "data: done\n\n"

    queues = await asyncio.gather(
        tracker.attach_or_start("run-concurrent", None, producer),
        tracker.attach_or_start("run-concurrent", None, producer),
        tracker.attach_or_start("run-concurrent", None, producer),
    )

    new_flags = [is_new for _, is_new in queues]
    assert new_flags.count(True) == 1
    assert invocations == 1

    release.set()
    # Let the producer finish so the test does not leak background tasks.
    for q, _ in queues:
        while True:
            item = await asyncio.wait_for(q.get(), timeout=1)
            if item is None:
                break


@pytest.mark.asyncio
async def test_failed_task_creation_leaves_no_zombie_run(monkeypatch):
    """A failed task creation must not leak a permanent "running" entry.

    Defensive path: ``attach_or_start`` registers the run only *after*
    the producer task exists, so a failure to create it leaves nothing
    behind. This is not reachable in production -- the register/create
    window is synchronous and a running loop cannot be closed -- so the
    failure is injected through the module-level ``_create_task`` seam,
    leaving the process-wide ``asyncio`` module untouched.
    """
    from qwenpaw.app import task_tracker as tracker_mod

    tracker = TaskTracker()

    def _boom(coro):
        coro.close()
        raise RuntimeError("create_task failed")

    monkeypatch.setattr(tracker_mod, "_create_task", _boom)

    with pytest.raises(RuntimeError):
        await tracker.attach_or_start(
            "run-fail",
            None,
            _make_stream(["data: x\n\n"]),
        )

    assert "run-fail" not in tracker._runs
    assert await tracker.list_active_tasks() == []
    assert await tracker.has_active_tasks() is False
    status = await tracker.get_global_status()
    assert status["running_task_count"] == 0
    assert status["status"] == "idle"


# ---------------------------------------------------------------------------
# attach(): replay-end marker for reconnect fast-forward
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_attach_appends_replay_end_marker_after_buffer():
    """Reconnect subscribers get the buffered events, then a
    ``replay_end`` marker, then live events. The marker lets the client
    render the replayed part instantly instead of re-animating it."""
    tracker = TaskTracker()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_stream(_payload):
        yield "data: first\n\n"
        started.set()
        await release.wait()
        yield "data: second\n\n"

    queue_a, _ = await tracker.attach_or_start(
        "run-replay",
        payload=None,
        stream_fn=slow_stream,
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    await asyncio.sleep(0)

    queue_b = await tracker.attach("run-replay")
    assert queue_b is not None

    first = await asyncio.wait_for(queue_b.get(), timeout=1)
    marker = await asyncio.wait_for(queue_b.get(), timeout=1)
    assert first == "data: first\n\n"
    assert marker.startswith("data: ")
    assert json.loads(marker[len("data: ") :].strip()) == {
        "type": "replay_end",
    }

    release.set()
    rest_b = await _drain(queue_b, 2)
    assert rest_b == ["data: second\n\n", None]
    # The original (non-reconnect) subscriber never sees the marker.
    rest_a = await _drain(queue_a, 3)
    assert rest_a == ["data: first\n\n", "data: second\n\n", None]


@pytest.mark.asyncio
async def test_slow_subscriber_is_bounded_and_told_to_reconnect():
    """A stalled client cannot retain an unbounded live event backlog."""
    tracker = TaskTracker(subscriber_queue_max=2)
    events = [f"data: {index}\n\n" for index in range(3)]

    queue, _ = await tracker.attach_or_start(
        "run-slow",
        payload=None,
        stream_fn=_make_stream(events),
    )
    while await tracker.get_status("run-slow") == "running":
        await asyncio.sleep(0)

    assert queue.maxsize == 2
    assert await _drain(queue, 2) == [RECONNECT_REQUIRED_SSE, None]
