# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name,protected-access
"""Unit tests for qwenpaw.app.task_notification_delivery.

Cover passive handoff, Console notifications and explicit follow-ups.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from qwenpaw.app import task_notification_delivery as delivery
from qwenpaw.app import task_store
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.delivery import (
    deliver,
    notice_budget,
    receive_channel,
)
from qwenpaw.runtime.session_input import SessionInput
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    Message,
    TextContent,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.p0,
]


def _record(task_id: str, **overrides: object) -> dict:
    record: Any = {
        "task_id": task_id,
        "title": f"review {task_id}",
        "state": "completed",
        "result_summary": "last line of output",
        "error": None,
        "result": {"status": "completed", "output": ["x" * 5000]},
        "caller_agent_id": "agent-1",
        "caller_session_id": "session-1",
        "caller_user_id": "user-1",
        "caller_channel": "console",
        "notify_policy": task_store.NOTIFY_POLICY_USER,
        "notify": not (overrides.get("follow_up") or overrides.get("inject")),
        "notified_at": None,
        "wake_started_at": None,
        "follow_up_claimed_at": None,
        "follow_up_started_at": None,
    }
    record.update(overrides)
    return record


class _FakeChannel:
    async def stream_one(self, _payload):
        if False:  # pragma: no cover - async generator with no events
            yield ""


class _FakeTracker:
    def __init__(
        self,
        *,
        status: str = "idle",
        is_new_run: bool = True,
        attach_error: Exception | None = None,
        stream_block: asyncio.Event | None = None,
    ):
        self.status = status
        self.is_new_run = is_new_run
        self.attach_error = attach_error
        self.stream_block = stream_block
        self.attach_started = asyncio.Event()
        self.attached = None
        self.stopped = False

    async def get_status(self, _run_key: str) -> str:
        return self.status

    async def admit(self, work, start_only, resolve_chat):
        assert start_only
        if not await resolve_chat(work.envelope.session_id):
            return SimpleNamespace(disposition="rejected"), None
        self.attached = work
        if self.attach_error is not None:
            raise self.attach_error
        if self.is_new_run:
            async for _ in work.stream(work.payload):
                pass
        self.attach_started.set()
        return (
            SimpleNamespace(
                disposition="started" if self.is_new_run else "rejected",
                run_id="wake-run",
            ),
            None,
        )

    def active_run(self, _key):
        return self

    outcome = "completed"
    final_answer = Message(content=[TextContent(text="private response")])

    async def wait(self):
        if self.stream_block is not None:
            await self.stream_block.wait()

    async def request_stop(self, _run_key, *, reason, expected_run_id):
        assert expected_run_id == "wake-run"
        self.stopped = True


class _FakeChatManager:
    def __init__(self):
        self.chats = {}

    async def get_chat_by_identity(self, session_id, user_id, channel):
        key = f"chat:{session_id}:{user_id}"
        return self.chats.setdefault(
            key,
            SimpleNamespace(
                id=key,
                name="Example",
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                archived=False,
            ),
        )

    async def get_chat(self, chat_id):
        return self.chats.get(chat_id)

    async def mark_chat_finished(self, *_args) -> None:
        return None


class _FakeChannelManager:
    def __init__(self, channel):
        self._channel = channel

    async def get_channel(self, _name: str):
        return self._channel


class _FakeWorkspace:
    agent_id = "agent-1"
    deliver = deliver

    def __init__(self, *, tracker, channel, chat_manager=None):
        self.sessions = tracker
        self.chat_manager = chat_manager or _FakeChatManager()
        self.channel_manager = _FakeChannelManager(channel)
        self.config = SimpleNamespace(backend="qwenpaw")


class _FakeManager:
    def __init__(self, workspace):
        self._workspace = workspace

    async def get_agent(self, _agent_id: str):
        return self._workspace


@pytest.fixture
def pushed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    async def _append(workspace, chat, text: str, kind, event_id) -> None:
        assert kind == "review" and event_id
        calls.append((chat.session_id, text))

    monkeypatch.setattr(delivery.outputs, "notify_chat", _append)
    return calls


@pytest.fixture
def claimed(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    records: dict[str, dict] = {}

    async def _list_notifiable():
        return [
            dict(record)
            for record in records.values()
            if not record.get("notified_at")
            and not record.get("follow_up_claimed_at")
            and record.get("caller_agent_id")
            and record.get("caller_session_id")
        ]

    async def mutate(operation, *_selection):
        return operation(list(records.values()))

    monkeypatch.setattr(task_store, "_mutate", mutate)
    monkeypatch.setattr(delivery, "list_notifiable", _list_notifiable)
    return records


@pytest.fixture
async def sweep():
    scheduler = delivery._NotificationSweep()
    try:
        yield scheduler
        assert not scheduler.in_flight
    finally:
        await scheduler.close()


async def _drain_scheduled(sweep):
    async with asyncio.timeout(2):
        await asyncio.gather(*sweep.in_flight.values())


async def _wake(sweep, manager):
    assert await sweep.schedule(manager) == 1
    (task,) = sweep.in_flight.values()
    return await asyncio.wait_for(task, timeout=2)


def test_task_followup_carries_bounded_results_without_user_input():
    records = [
        _record("task-a", target_agent_id="analyst"),
        _record(
            "task-b",
            target_agent_id="qa",
            state="failed",
            error={"message": "boom"},
        ),
    ]
    request = delivery._build_request(
        records,
        session_id="session-1",
        user_id="user-1",
        channel="console",
    )
    assert not request.input
    assert "approval_level" not in request.request_context
    assert request._notice.content[0].hint == (
        "[Task task-a completed by analyst]\nlast line of output\n\n"
        "[Task task-b failed on qa]\nboom"
    )


def test_notice_cannot_arrive_from_a_request_body():
    request = AgentRequest(input=[], session_id="session-1", _notice="fake")
    assert request._notice is None


@pytest.mark.asyncio
async def test_summary_reaches_inbox_without_starting_a_turn(
    sweep,
    monkeypatch,
    tmp_path,
):
    from qwenpaw.app import inbox_store, notification_store

    monkeypatch.setattr(task_store, "_TASKS_PATH", tmp_path / "tasks.json")
    monkeypatch.setattr(inbox_store, "_INBOX_PATH", tmp_path / "inbox.json")
    monkeypatch.setattr(notification_store, "_EVENTS", [])
    await task_store.create_task(_record("task-a"))
    tracker = _FakeTracker()
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    delivered = await _wake(sweep, manager)

    assert delivered == 1
    assert (await task_store.get_task("task-a"))["wake_started_at"]
    assert await sweep.schedule(manager) == 0
    assert tracker.attached is None
    (message,) = await inbox_store.list_events(source_type="task")
    assert message["source_id"] == "chat:session-1:user-1"
    assert message["id"] == "task-a"
    assert message["body"] == "last line of output"
    assert not notification_store.snapshot()


@pytest.mark.asyncio
async def test_delivery_uses_exact_caller_chat_identity(
    sweep,
    claimed,
    pushed,
):
    tracker = _FakeTracker()
    chat_manager = _FakeChatManager()
    chat = await chat_manager.get_chat_by_identity(
        "session-1",
        "user-1",
        "console",
    )
    claimed["task-a"] = _record(
        "task-a",
        caller_chat_id=chat.id,
        follow_up=True,
    )
    workspace = _FakeWorkspace(
        tracker=tracker,
        channel=_FakeChannel(),
        chat_manager=chat_manager,
    )

    delivered = await _wake(sweep, _FakeManager(workspace))

    assert delivered == 1
    assert tracker.attached.envelope.session_id == "chat:session-1:user-1"


@pytest.mark.asyncio
async def test_delivery_skips_incomplete_and_unbound_addresses(
    sweep,
    claimed,
):
    claimed["task-a"] = _record("task-a", caller_user_id="")
    claimed["task-b"] = _record("task-b", notify=False)
    claimed["task-c"] = _record("task-c", caller_chat_id="gone")
    tracker = _FakeTracker()
    chat_manager = _FakeChatManager()
    workspace = _FakeWorkspace(
        tracker=tracker,
        channel=_FakeChannel(),
        chat_manager=chat_manager,
    )

    delivered = await _wake(sweep, _FakeManager(workspace))

    assert delivered == 0
    assert tracker.attached is None
    assert not chat_manager.chats
    assert all(item["notified_at"] is None for item in claimed.values())


@pytest.mark.asyncio
async def test_claim_rechecks_chat_after_deletion(
    sweep,
    claimed,
    monkeypatch,
    pushed,
):
    workspace = _FakeWorkspace(
        tracker=SessionRegistry(),
        channel=_FakeChannel(),
    )
    chat = await workspace.chat_manager.get_chat_by_identity(
        "session-1",
        "user-1",
        "console",
    )
    claimed["task-a"] = _record("task-a", caller_chat_id=chat.id)
    mark = delivery.mark_notified

    async def delete_before_admission(task_id, follow_up):
        result = await mark(task_id)
        async with workspace.sessions.close_chats([chat.id]):
            del workspace.chat_manager.chats[chat.id]
        return result

    monkeypatch.setattr(delivery, "mark_notified", delete_before_admission)
    assert await _wake(sweep, _FakeManager(workspace)) == 0
    assert claimed["task-a"]["notified_at"] is None
    assert not workspace.chat_manager.chats and not pushed


@pytest.mark.asyncio
async def test_follow_up_is_separate_from_console_summary(
    sweep,
    claimed,
    pushed,
):
    claimed["notice"] = _record("notice")
    claimed["continue"] = _record("continue", follow_up=True)
    tracker = _FakeTracker()
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )
    assert await _wake(sweep, manager) == 1
    assert tracker.attached is None
    assert claimed["continue"]["follow_up_claimed_at"] is None
    assert await _wake(sweep, manager) == 1
    assert tracker.attached.steering
    assert tracker.attached.payload._notice is not None
    assert tracker.attached.approval_override is None
    assert len(pushed) == 1
    assert "private response" not in str(pushed)


@pytest.mark.asyncio
async def test_completion_wakes_the_sweep_after_commit(
    tmp_path,
    monkeypatch,
    pushed,
):
    monkeypatch.setattr(task_store, "_TASKS_PATH", tmp_path / "tasks.json")
    await task_store.create_task(
        _record("done", state="running", follow_up=True),
    )
    tracker = _FakeTracker()
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )
    scanned = asyncio.Event()

    async def scan():
        result = await task_store.list_notifiable()
        scanned.set()
        return result

    monkeypatch.setattr(delivery, "list_notifiable", scan)
    async with asyncio.timeout(2):
        loop = asyncio.create_task(delivery.run_sweep(manager))
        try:
            await scanned.wait()
            assert tracker.attached is None
            await task_store.transition_task("done", to_state="completed")
            await tracker.attach_started.wait()
        finally:
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)


@pytest.mark.asyncio
async def test_results_survive_restart_and_require_authority_at_consumption(
    sweep,
    tmp_path,
    monkeypatch,
    pushed,
):
    monkeypatch.setattr(task_store, "_TASKS_PATH", tmp_path / "tasks.json")
    channel = _FakeChannel()
    channel.channel = "console"
    workspace = _FakeWorkspace(
        tracker=SessionRegistry(receipt_limit=0),
        channel=channel,
    )
    manager = _FakeManager(workspace)
    chat = await workspace.chat_manager.get_chat_by_identity(
        "session-1",
        "user-1",
        "console",
    )
    for task_id in ("build", "tests", "revoked", "expired"):
        await task_store.create_task(
            task_store.new_task_record(
                task_id=task_id,
                caller_agent_id="agent-1",
                caller_chat_id=chat.id,
                caller_session_id=chat.session_id,
                caller_user_id=chat.user_id,
                caller_channel=chat.channel,
                target_agent_id="worker",
                inject=True,
                notify_policy=task_store.NOTIFY_POLICY_USER,
                notify=task_id == "build",
            ),
        )
        await task_store.transition_task(
            task_id,
            to_state="completed",
            result_summary=f"{task_id} done",
        )

    baseline = notice_budget.count
    before_restart = delivery._NotificationSweep()
    try:
        assert await before_restart.schedule(manager) == 2
        await _drain_scheduled(before_restart)
        assert pushed == [(chat.session_id, "build done")]
        assert not workspace.sessions.active_run(chat.id)
        assert await before_restart.schedule(manager) == 0
        assert notice_budget.count == baseline + 4
    finally:
        await before_restart.close()
    assert notice_budget.count == baseline
    assert not (await task_store.get_task("build"))["applied_at"]

    workspace.sessions = SessionRegistry(receipt_limit=0)
    assert await _wake(sweep, manager) == 4
    await task_store.update_task("expired", finished_at=1)
    assert await sweep.schedule(manager) == 0
    assert notice_budget.count == baseline + 3
    await task_store.update_task("revoked", revoked_at=1)
    task_store.notification_event().clear()
    context = []

    async def stream(request):
        inbox = request._run_inbox
        inbox.recorder = SimpleNamespace(ready=True)
        inbox.envelope = request
        inbox.agent = SimpleNamespace(
            name="agent-1",
            model=SimpleNamespace(context_size=32768),
            react_config=SimpleNamespace(max_iters=5),
            state=SimpleNamespace(
                context=context,
                reply_context=SimpleNamespace(structured_schema=None),
                has_awaiting_tool_calls=lambda _: False,
                cur_iter=0,
            ),
        )
        await inbox.apply_context()
        yield AgentResponse(object="response", status="completed")

    channel.stream_one = stream
    request = AgentRequest(
        session_id=chat.session_id,
        user_id=chat.user_id,
        channel=chat.channel,
        input=[Message(role="user", content=[TextContent(text="status?")])],
    )
    receipt, _ = await receive_channel(
        workspace,
        channel,
        SessionInput.from_request(chat.id, request),
        request,
    )
    assert await workspace.sessions.wait_all_done(2)
    assert receipt.status == "completed"
    assert task_store.notification_event().is_set()
    assert len(context) == 2
    hint = " ".join(msg.content[0].hint for msg in context)
    assert "build done" in hint and "worker" in hint
    assert "tests done" in hint
    assert "revoked" not in hint and "expired" not in hint

    async def unavailable(task_ids):
        assert set(task_ids) == {"build", "tests"}
        raise OSError("write failed")

    # The session's own receipt cache is disabled. A failed acknowledgement
    # must retry the write without offering the same notice a second time.
    with monkeypatch.context() as patch:
        patch.setattr(task_store, "mark_applied", unavailable)
        with pytest.raises(OSError, match="write failed"):
            await sweep.schedule(manager)
    assert await sweep.schedule(manager) == 0
    assert (await task_store.get_task("build"))["applied_at"]
    assert not (await task_store.get_task("revoked"))["applied_at"]
    assert not await task_store.list_notifiable()
    assert len(pushed) == 1 and notice_budget.count == baseline


@pytest.mark.asyncio
async def test_pending_result_moves_to_reloaded_workspace(
    sweep,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(task_store, "_TASKS_PATH", tmp_path / "tasks.json")
    sessions = SessionRegistry()
    workspace = _FakeWorkspace(tracker=sessions, channel=_FakeChannel())
    chat = await workspace.chat_manager.get_chat_by_identity(
        "session-1",
        "user-1",
        "console",
    )
    await task_store.create_task(
        task_store.new_task_record(
            task_id="result",
            caller_agent_id=workspace.agent_id,
            caller_chat_id=chat.id,
            caller_session_id=chat.session_id,
            caller_user_id=chat.user_id,
            caller_channel=chat.channel,
            target_agent_id="worker",
            inject=True,
            state="completed",
        ),
    )
    count = notice_budget.count
    assert await _wake(sweep, _FakeManager(workspace)) == 1
    sessions.discard_owned_notices(workspace)
    assert notice_budget.count == count
    replacement = _FakeWorkspace(
        tracker=sessions,
        channel=_FakeChannel(),
        chat_manager=workspace.chat_manager,
    )
    assert await _wake(sweep, _FakeManager(replacement)) == 1
    assert notice_budget.count == count + 1
    async with sessions.close_chats([chat.id]):
        assert notice_budget.count == count


@pytest.mark.asyncio
async def test_busy_caller_is_left_unclaimed(sweep, claimed):
    claimed["task-a"] = _record("task-a")
    tracker = _FakeTracker(status="running")
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    delivered = await _wake(sweep, manager)

    assert delivered == 0
    assert claimed["task-a"]["notified_at"] is None
    assert tracker.attached is None


@pytest.mark.asyncio
async def test_workspace_without_channel_manager_is_skipped(sweep, claimed):
    claimed["task-a"] = _record("task-a")
    workspace = _FakeWorkspace(
        tracker=_FakeTracker(),
        channel=_FakeChannel(),
    )
    workspace.channel_manager = None

    delivered = await _wake(sweep, _FakeManager(workspace))

    assert delivered == 0
    assert claimed["task-a"]["notified_at"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subscribe,follow_up",
    [(True, False), (False, False), (True, True)],
)
async def test_console_input_wins_during_notification_claim(
    sweep,
    claimed,
    pushed,
    monkeypatch,
    subscribe,
    follow_up,
):
    """Preparing a wake cannot occupy the user's execution slot."""
    claimed["task-a"] = _record("task-a", follow_up=follow_up)
    entered, release = asyncio.Event(), asyncio.Event()
    sessions = SessionRegistry()
    channel = _FakeChannel()
    channel.channel = "console"
    workspace = _FakeWorkspace(tracker=sessions, channel=channel)
    chat = await workspace.chat_manager.get_chat_by_identity(
        "session-1",
        "user-1",
        "console",
    )
    original = task_store.mark_wake_started

    async def start(task_ids, continuation):
        result = await original(task_ids, continuation)
        entered.set()
        await release.wait()
        return result

    async def stream(request):
        if request._notice:
            assert follow_up and finish.is_set()
        await finish.wait()
        yield AgentResponse(object="response", status="completed")

    finish = asyncio.Event()
    channel.stream_one = stream
    monkeypatch.setattr(task_store, "mark_wake_started", start)
    manager = _FakeManager(workspace)
    request = AgentRequest(
        session_id=chat.session_id,
        user_id=chat.user_id,
        channel="console",
        input=[Message(role="user", content=[TextContent(text="hello")])],
    )
    async with asyncio.timeout(4):
        wake = asyncio.create_task(_wake(sweep, manager))
        try:
            await entered.wait()
            receipt, _ = await receive_channel(
                workspace,
                channel,
                SessionInput.from_request(chat.id, request),
                request,
                start_only=True,
                subscribe=subscribe,
            )
            assert receipt.disposition == "started"
            release.set()
            assert await wake == 0
            assert not pushed
            assert not claimed["task-a"]["notified_at"]
            assert not claimed["task-a"]["wake_started_at"]
            assert not claimed["task-a"]["follow_up_claimed_at"]
            assert not claimed["task-a"]["follow_up_started_at"]
        finally:
            release.set()
            finish.set()
            await asyncio.gather(wake, return_exceptions=True)
            assert await sessions.wait_all_done(2)
        assert await _wake(sweep, manager) == 1
        assert len(pushed) == (0 if follow_up else 1)


@pytest.mark.asyncio
async def test_shutdown_before_admission_restores_follow_up(
    sweep,
    claimed,
    pushed,
    monkeypatch,
):
    claimed["task-a"] = _record("task-a", follow_up=True)
    sessions = SessionRegistry()
    manager = _FakeManager(
        _FakeWorkspace(tracker=sessions, channel=_FakeChannel()),
    )
    written = asyncio.Event()
    original = task_store.mark_wake_started

    async def interrupt(task_ids, follow_up):
        await original(task_ids, follow_up)
        written.set()
        await asyncio.Future()

    monkeypatch.setattr(task_store, "mark_wake_started", interrupt)
    async with asyncio.timeout(2):
        assert await sweep.schedule(manager) == 1
        await written.wait()
        await sweep.close()
    assert not pushed
    assert not sessions.active_run("chat:session-1:user-1")
    assert not claimed["task-a"]["follow_up_claimed_at"]
    assert not claimed["task-a"]["follow_up_started_at"]


@pytest.mark.asyncio
async def test_follow_up_commits_before_stream_and_never_replays(
    sweep,
    tmp_path,
    monkeypatch,
    pushed,
):
    monkeypatch.setattr(task_store, "_TASKS_PATH", tmp_path / "tasks.json")
    record = _record("analysis", follow_up=True)
    await task_store.create_task(record)
    channel = _FakeChannel()
    manager = _FakeManager(
        _FakeWorkspace(tracker=SessionRegistry(), channel=channel),
    )
    starts = []

    async def stream(request):
        stored = await task_store.get_task("analysis")
        starts.append(stored["follow_up_started_at"])
        yield AgentResponse(object="response", status="failed")

    channel.stream_one = stream
    assert await _wake(sweep, manager) == 1
    assert len(starts) == 1 and starts[0]
    await task_store.reconcile_running()
    assert await sweep.schedule(manager) == 0
    assert not pushed


@pytest.mark.asyncio
async def test_lost_start_race_releases_the_claim(sweep, claimed):
    claimed["task-a"] = _record("task-a", follow_up=True)
    tracker = _FakeTracker(is_new_run=False)
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    delivered = await _wake(sweep, manager)

    assert delivered == 0
    assert claimed["task-a"]["follow_up_claimed_at"] is None
    assert not tracker.stopped


@pytest.mark.asyncio
async def test_build_request_failure_releases_the_claim(
    sweep,
    claimed,
    monkeypatch,
):
    claimed["task-a"] = _record("task-a", follow_up=True)
    tracker = _FakeTracker()
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    def _boom(*_args, **_kwargs):
        raise RuntimeError("cannot build request")

    monkeypatch.setattr(delivery, "_build_request", _boom)

    with pytest.raises(RuntimeError, match="cannot build request"):
        await _wake(sweep, manager)

    assert claimed["task-a"]["follow_up_claimed_at"] is None
    assert tracker.attached is None


@pytest.mark.asyncio
async def test_attach_failure_releases_the_claim(sweep, claimed):
    claimed["task-a"] = _record("task-a", follow_up=True)
    tracker = _FakeTracker(attach_error=RuntimeError("attach failed"))
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    with pytest.raises(RuntimeError, match="attach failed"):
        await _wake(sweep, manager)

    assert claimed["task-a"]["follow_up_claimed_at"] is None


@pytest.mark.asyncio
async def test_claim_failure_releases_earlier_claims(
    sweep,
    claimed,
    monkeypatch,
):
    claimed["task-a"] = _record("task-a")
    claimed["task-b"] = _record("task-b")
    original_mark = delivery.mark_notified

    async def _mark_notified(task_id: str, follow_up: bool) -> bool:
        if task_id == "task-b":
            raise RuntimeError("store unavailable")
        return await original_mark(task_id)

    monkeypatch.setattr(delivery, "mark_notified", _mark_notified)
    tracker = _FakeTracker()
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    with pytest.raises(RuntimeError, match="store unavailable"):
        await _wake(sweep, manager)

    assert claimed["task-a"]["notified_at"] is None
    assert claimed["task-b"]["notified_at"] is None
    assert tracker.attached is None


@pytest.mark.asyncio
async def test_cancelled_wake_stops_the_run(sweep, claimed):
    claimed["task-a"] = _record("task-a", follow_up=True)
    block = asyncio.Event()
    tracker = _FakeTracker(stream_block=block)
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    task = asyncio.create_task(
        _wake(sweep, manager),
    )
    await asyncio.wait_for(tracker.attach_started.wait(), timeout=1.0)
    claimed["task-b"] = _record("task-b")
    assert await sweep.schedule(manager) == 0
    assert claimed["task-b"]["notified_at"] is None
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert tracker.stopped is True
    assert claimed["task-a"]["follow_up_claimed_at"] is not None


@pytest.mark.asyncio
async def test_timeout_stops_the_run_and_keeps_the_claim(
    sweep,
    claimed,
    monkeypatch,
):
    claimed["task-a"] = _record("task-a", follow_up=True)
    monkeypatch.setattr(delivery, "WAKE_TIMEOUT_SECONDS", 0.01)
    block = asyncio.Event()
    tracker = _FakeTracker(stream_block=block)
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    delivered = await _wake(sweep, manager)

    assert delivered == 1
    assert tracker.stopped is True
    assert claimed["task-a"]["follow_up_claimed_at"] is not None


@pytest.mark.asyncio
async def test_sweep_reaches_idle_callers_behind_busy_sessions(
    sweep,
    claimed,
    pushed,
):
    for i in range(4):
        claimed[str(i)] = _record(str(i), caller_session_id=f"busy-{i}")
    claimed["other-user"] = _record(
        "other-user",
        caller_session_id="busy-0",
        caller_user_id="user-2",
    )
    claimed["idle"] = _record("idle")

    class Sessions(_FakeTracker):
        async def get_status(self, chat_id):
            if chat_id.startswith("chat:busy-") and chat_id.endswith(
                ":user-1",
            ):
                return "running"
            return "idle"

    manager = _FakeManager(
        _FakeWorkspace(tracker=Sessions(), channel=_FakeChannel()),
    )
    assert await sweep.schedule(manager) == 4
    await _drain_scheduled(sweep)
    assert not pushed
    # A fresh page of busy callers must not jump ahead of skipped addresses.
    newer = {
        f"new-{i}": _record(f"new-{i}", caller_session_id=f"busy-new-{i}")
        for i in range(4)
    }
    newer.update(claimed)
    claimed.clear()
    claimed.update(newer)
    await sweep.schedule(manager)
    await _drain_scheduled(sweep)

    assert sorted(session for session, _ in pushed) == ["busy-0", "session-1"]
    assert {k for k, v in claimed.items() if v["notified_at"]} == {
        "other-user",
        "idle",
    }


@pytest.mark.asyncio
async def test_sweep_reaches_callers_beyond_first_page(
    sweep,
    tmp_path,
    monkeypatch,
    pushed,
):
    monkeypatch.setattr(task_store, "_TASKS_PATH", tmp_path / "tasks.json")
    tasks = [_record(str(i), created_at=i) for i in range(1, 501)]
    tasks.append(_record("older", created_at=0, caller_session_id="idle"))
    await task_store._mutate(lambda rows: rows.extend(tasks))

    class Sessions(_FakeTracker):
        async def get_status(self, chat_id):
            return "idle" if chat_id == "chat:idle:user-1" else "running"

    manager = _FakeManager(
        _FakeWorkspace(tracker=Sessions(), channel=_FakeChannel()),
    )
    await sweep.schedule(manager)
    await _drain_scheduled(sweep)
    assert [session for session, _ in pushed] == ["idle"]


@pytest.mark.asyncio
async def test_cancel_during_claim_releases_only_our_records(
    sweep,
    claimed,
    monkeypatch,
):
    claimed["first"] = _record("first")
    claimed["second"] = _record("second")
    entered, release = asyncio.Event(), asyncio.Event()
    mark = delivery.mark_notified

    async def slow_claim(task_id, follow_up):
        if task_id == "first":
            await mark(task_id)  # Another worker won this claim.
            return False
        result = await mark(task_id)
        entered.set()
        await release.wait()
        return result

    monkeypatch.setattr(delivery, "mark_notified", slow_claim)
    tracker = _FakeTracker()
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )
    async with asyncio.timeout(2):
        await sweep.schedule(manager)
        try:
            await entered.wait()
            for task in sweep.in_flight.values():
                task.cancel()
        finally:
            release.set()
            await sweep.close()
    assert tracker.attached is None
    assert claimed["first"]["notified_at"] is not None
    assert claimed["second"]["notified_at"] is None


@pytest.mark.asyncio
async def test_sweep_groups_by_full_caller_identity(
    sweep,
    claimed,
    monkeypatch,
):
    claimed["a1"] = _record("a1")
    claimed["a2"] = _record("a2")
    claimed["other-user"] = _record(
        "other-user",
        caller_user_id="user-2",
    )
    claimed["other-channel"] = _record(
        "other-channel",
        caller_channel="web",
    )
    claimed["other-agent"] = _record(
        "other-agent",
        caller_agent_id="agent-2",
        caller_user_id="user-1",
    )
    claimed["same-agent-same-session"] = _record(
        "same-agent-same-session",
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
    )

    calls: list[tuple[str, str, str, str, list[str]]] = []

    async def _deliver(
        _manager,
        *,
        caller_agent_id,
        caller_session_id,
        caller_user_id,
        caller_channel,
        follow_up,
        records=None,
    ):
        calls.append(
            (
                caller_agent_id,
                caller_session_id,
                caller_user_id,
                caller_channel,
                [record["task_id"] for record in records],
            ),
        )
        for record in records:
            claimed[record["task_id"]]["notified_at"] = 1.0
        return len(records)

    monkeypatch.setattr(delivery, "_deliver_caller", _deliver)

    assert await sweep.schedule(object()) == 2
    await _drain_scheduled(sweep)
    assert sorted(calls) == sorted(
        [
            (
                "agent-1",
                "session-1",
                "user-1",
                "console",
                ["a1", "a2", "same-agent-same-session"],
            ),
            (
                "agent-2",
                "session-1",
                "user-1",
                "console",
                ["other-agent"],
            ),
        ],
    )

    calls.clear()
    assert await sweep.schedule(object()) == 1
    await _drain_scheduled(sweep)
    assert calls == [
        ("agent-1", "session-1", "user-2", "console", ["other-user"]),
    ]

    calls.clear()
    assert await sweep.schedule(object()) == 1
    await _drain_scheduled(sweep)
    assert calls == [
        ("agent-1", "session-1", "user-1", "web", ["other-channel"]),
    ]


@pytest.mark.asyncio
async def test_slow_wake_does_not_block_other_groups(
    sweep,
    claimed,
    monkeypatch,
):
    claimed["slow"] = _record(
        "slow",
        caller_agent_id="slow-agent",
    )
    claimed["fast"] = _record(
        "fast",
        caller_agent_id="fast-agent",
    )
    slow_started = asyncio.Event()
    release_slow = asyncio.Event()
    fast_done = asyncio.Event()

    async def _deliver(
        _manager,
        *,
        caller_agent_id,
        records=None,
        **_kwargs,
    ):
        if caller_agent_id == "slow-agent":
            slow_started.set()
            await release_slow.wait()
        else:
            fast_done.set()
        return len(records or [])

    monkeypatch.setattr(delivery, "_deliver_caller", _deliver)

    started = await asyncio.wait_for(
        sweep.schedule(object()),
        timeout=1.0,
    )
    assert started == 2
    await asyncio.wait_for(slow_started.wait(), timeout=1.0)
    await asyncio.wait_for(fast_done.wait(), timeout=1.0)

    release_slow.set()
    await _drain_scheduled(sweep)


@pytest.mark.asyncio
async def test_sweep_skips_caller_already_in_flight(
    sweep,
    claimed,
    monkeypatch,
):
    claimed["slow"] = _record("slow")
    slow_started = asyncio.Event()
    fast_done = asyncio.Event()
    release_slow = asyncio.Event()
    calls: list[str] = []

    async def _deliver(
        _manager,
        *,
        caller_agent_id,
        caller_session_id,
        records=None,
        **_kwargs,
    ):
        calls.append(f"{caller_agent_id}:{caller_session_id}")
        if caller_agent_id == "agent-1":
            slow_started.set()
            await release_slow.wait()
        else:
            for record in records or []:
                claimed[record["task_id"]]["notified_at"] = 1.0
            fast_done.set()
        return len(records or [])

    monkeypatch.setattr(delivery, "_deliver_caller", _deliver)

    assert await sweep.schedule(object()) == 1
    await asyncio.wait_for(slow_started.wait(), timeout=1.0)

    claimed["new"] = _record(
        "new",
        caller_agent_id="agent-2",
        caller_session_id="session-2",
    )
    assert await sweep.schedule(object()) == 1
    await asyncio.wait_for(fast_done.wait(), timeout=1.0)
    await asyncio.sleep(0)
    assert calls == ["agent-1:session-1", "agent-2:session-2"]

    # Only the in-flight slow caller is left; the sweep skips it.
    assert await sweep.schedule(object()) == 0
    release_slow.set()
    await _drain_scheduled(sweep)


@pytest.mark.asyncio
async def test_sweep_respects_concurrency_cap(sweep, claimed, monkeypatch):
    monkeypatch.setattr(delivery, "MAX_CONCURRENT_WAKES", 1)
    claimed["a"] = _record(
        "a",
        caller_agent_id="agent-a",
        follow_up=True,
    )
    claimed["b"] = _record("b", caller_agent_id="agent-b")
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def _deliver(_manager, *, caller_agent_id, records=None, **_kwargs):
        calls.append(caller_agent_id)
        for record in records or []:
            claimed[record["task_id"]]["follow_up_claimed_at"] = 1.0
        started.set()
        await release.wait()
        return len(records or [])

    monkeypatch.setattr(delivery, "_deliver_caller", _deliver)

    assert await sweep.schedule(object()) == 1
    await asyncio.wait_for(started.wait(), timeout=1.0)
    assert await sweep.schedule(object()) == 0

    # A busy follow-up still needs its child's result at the next step.
    claimed["child"] = _record(
        "child",
        caller_agent_id="agent-a",
        caller_chat_id="caller",
        target_agent_id="worker",
        inject=True,
    )
    offered = asyncio.Event()

    async def offer(envelope, context_grant, on_settled=None):
        assert envelope.session_id == "caller"
        offered.set()
        return SimpleNamespace(status="rejected", awaiting_execution=False)

    workspace = SimpleNamespace(agent_id="agent-a", deliver=offer)
    assert await sweep.schedule(_FakeManager(workspace)) == 1
    await asyncio.wait_for(offered.wait(), timeout=1)
    assert calls == ["agent-a"]
    del claimed["child"]

    release.set()
    await _drain_scheduled(sweep)
    assert calls == ["agent-a"]

    assert await sweep.schedule(object()) == 1
    await _drain_scheduled(sweep)
    assert calls == ["agent-a", "agent-b"]


@pytest.mark.asyncio
async def test_sweep_schedules_same_session_for_different_agents(
    sweep,
    claimed,
    monkeypatch,
):
    claimed["a"] = _record("a", caller_agent_id="agent-a")
    claimed["b"] = _record("b", caller_agent_id="agent-b")
    calls: list[str] = []

    async def _deliver(_manager, *, caller_agent_id, records=None, **_kwargs):
        calls.append(f"{caller_agent_id}:{len(records or [])}")
        return len(records or [])

    monkeypatch.setattr(delivery, "_deliver_caller", _deliver)

    assert await sweep.schedule(object()) == 2
    await _drain_scheduled(sweep)
    assert sorted(calls) == ["agent-a:1", "agent-b:1"]


@pytest.mark.asyncio
async def test_sweep_uses_snapshot_records_without_second_scan(
    sweep,
    claimed,
    monkeypatch,
):
    for i in range(51):
        claimed[str(i)] = _record(str(i))
    scans = 0
    original = delivery.list_notifiable

    async def _counting_list(**kwargs):
        nonlocal scans
        scans += 1
        return await original(**kwargs)

    captured: dict[str, Any] = {}

    async def _deliver(_manager, *, records=None, **_kwargs):
        captured["records"] = records
        return len(records or [])

    monkeypatch.setattr(delivery, "list_notifiable", _counting_list)
    monkeypatch.setattr(delivery, "_deliver_caller", _deliver)

    assert await sweep.schedule(object()) == 1
    await _drain_scheduled(sweep)
    assert scans == 1
    assert [record["task_id"] for record in captured["records"]] == [
        str(i) for i in range(50)
    ]

    # All 50 are still pending, and another result has arrived ahead of them.
    newer = {"new": _record("new"), **claimed}
    claimed.clear()
    claimed.update(newer)
    assert await sweep.schedule(object()) == 1
    await _drain_scheduled(sweep)
    assert scans == 2
    assert captured["records"][0]["task_id"] == "50"
