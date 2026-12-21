# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name,protected-access
"""Unit tests for qwenpaw.app.task_notification_delivery.

The wake turn is started through a fake workspace/tracker pair: these
tests assert the claim/rollback protocol between the sweep and the
persisted store, not the agent runtime.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from qwenpaw.app import task_notification_delivery as delivery
from qwenpaw.constant import TASK_NOTIFICATION_MESSAGE_TAG
from qwenpaw.app.sessions import SessionRegistry
from qwenpaw.app.sessions.delivery import receive_channel
from qwenpaw.app.sessions.runtime import current_run
from qwenpaw.runtime.session_input import SessionInput
from qwenpaw.schemas import (
    AgentRequest,
    AgentResponse,
    Message,
    TextContent,
    TextSegment,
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
        "notified_at": None,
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
        queue_preempted: bool = False,
    ):
        self.status = status
        self.is_new_run = is_new_run
        self.attach_error = attach_error
        self.stream_block = stream_block
        self.queue_preempted = queue_preempted
        self.attach_started = asyncio.Event()
        self.attached = None
        self.stopped = False

    async def get_status(self, _run_key: str) -> str:
        return self.status

    async def admit(self, work, start_only):
        assert start_only
        self.attached = work
        self.attach_started.set()
        if self.attach_error is not None:
            raise self.attach_error
        return (
            SimpleNamespace(
                disposition="started" if self.is_new_run else "rejected",
                run_id="wake-run",
            ),
            None,
        )

    def active_run(self, _key):
        return self

    @property
    def preempted(self):
        return self.queue_preempted

    outcome = "completed"
    final_answer = Message(content=[TextContent(text="doc_003 完成，12 条发现")])

    async def wait(self):
        if self.stream_block is not None:
            await self.stream_block.wait()

    async def request_stop(self, _run_key, *, reason, expected_run_id):
        assert expected_run_id == "wake-run"
        self.stopped = True


class _FakeChatManager:
    def __init__(self):
        self.get_or_create_calls: list[dict[str, Any]] = []

    async def get_or_create_chat(self, **kwargs):
        self.get_or_create_calls.append(kwargs)
        return SimpleNamespace(
            id=(
                f"chat:{kwargs.get('session_id')}:" f"{kwargs.get('user_id')}"
            ),
            session_id=kwargs.get("session_id"),
            user_id=kwargs.get("user_id") or "user-1",
            channel=kwargs.get("channel") or "console",
        )

    async def mark_chat_finished(self, *_args) -> None:
        return None


class _ForbiddenLookupChatManager(_FakeChatManager):
    async def get_chat_id_by_session(self, *_args, **_kwargs):
        raise AssertionError("notification must not look up chats by user")

    async def get_chat(self, *_args, **_kwargs):
        raise AssertionError("notification must not look up chats by user")


class _FakeChannelManager:
    def __init__(self, channel):
        self._channel = channel

    async def get_channel(self, _name: str):
        return self._channel


class _FakeWorkspace:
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

    async def _append(session_id: str, text: str) -> None:
        calls.append((session_id, text))

    monkeypatch.setattr(delivery, "push_store_append", _append)
    return calls


@pytest.fixture
def claimed(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    records: dict[str, dict] = {}

    async def _list_notifiable(*, caller_session_id=None, limit=500):
        pending = [
            dict(record)
            for record in records.values()
            if not record.get("notified_at")
            and record.get("caller_agent_id")
            and record.get("caller_session_id")
            and (
                not caller_session_id
                or record.get("caller_session_id") == caller_session_id
            )
        ]
        return pending[:limit]

    async def _mark_notified(task_id: str) -> bool:
        record = records.get(task_id)
        if record is None or record.get("notified_at"):
            return False
        record["notified_at"] = 1.0
        return True

    async def _release_notification(task_id: str) -> bool:
        record = records.get(task_id)
        if record is None:
            return False
        record["notified_at"] = None
        return True

    monkeypatch.setattr(delivery, "list_notifiable", _list_notifiable)
    monkeypatch.setattr(delivery, "mark_notified", _mark_notified)
    monkeypatch.setattr(
        delivery,
        "release_notification",
        _release_notification,
    )
    return records


async def _drain_scheduled() -> None:
    loop = asyncio.get_running_loop()
    tasks = [
        task
        for (task_loop, _agent_id, _session_id), task in list(
            delivery._IN_FLIGHT.items(),
        )
        if task_loop is loop and task is not None and not task.done()
    ]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.sleep(0)


def _assert_no_in_flight() -> None:
    loop = asyncio.get_running_loop()
    assert not [key for key in delivery._IN_FLIGHT if key[0] is loop]


def test_notification_text_names_tasks_but_not_full_results():
    text = delivery._notification_text([_record("task-a")])

    assert "<task-notification>" in text
    assert 'task-a "review task-a"' in text
    assert "finished: completed" in text
    assert "summary: last line of output" in text
    assert 'check_agent_task(task_id="task-a")' in text
    # The result body can be arbitrarily large; it must not be inlined.
    assert "x" * 5000 not in text


def test_notification_text_reports_a_failure_once():
    text = delivery._notification_text(
        [
            _record(
                "task-b",
                state="failed",
                result_summary="boom",
                error={"message": "boom"},
            ),
        ],
    )

    assert "finished: failed" in text
    assert "error: boom" in text
    # The summary already carries the failure message; print it once.
    assert text.count("boom") == 1


def test_build_request_uses_trusted_tag_and_disables_approval():
    request = delivery._build_request(
        [_record("task-a")],
        session_id="session-1",
        user_id="user-1",
        channel="console",
    )

    assert request.session_id == "session-1"
    assert request.user_id == "user-1"
    assert request.channel == "console"
    assert request.request_context["approval_level"] == "off"
    assert request._trusted_tag == TASK_NOTIFICATION_MESSAGE_TAG


def test_trusted_tag_cannot_arrive_from_a_request_body():
    from qwenpaw.schemas import AgentRequest

    request = AgentRequest(
        input=[],
        session_id="session-1",
        _trusted_tag=TASK_NOTIFICATION_MESSAGE_TAG,
    )

    assert request._trusted_tag is None


@pytest.mark.asyncio
async def test_delivery_wakes_idle_caller_once(pushed, claimed):
    claimed["task-a"] = _record("task-a")
    tracker = _FakeTracker()
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    delivered = await delivery.deliver_for_caller(
        manager,
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
        caller_channel="console",
    )

    assert delivered == 1
    assert claimed["task-a"]["notified_at"] is not None
    assert tracker.attached is not None
    assert tracker.attached.preemptible is True
    assert pushed == [("session-1", "doc_003 完成，12 条发现")]
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_delivery_uses_exact_caller_chat_identity(claimed):
    claimed["task-a"] = _record("task-a")
    tracker = _FakeTracker()
    chat_manager = _ForbiddenLookupChatManager()
    workspace = _FakeWorkspace(
        tracker=tracker,
        channel=_FakeChannel(),
        chat_manager=chat_manager,
    )

    delivered = await delivery.deliver_for_caller(
        _FakeManager(workspace),
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
        caller_channel="console",
    )

    assert delivered == 1
    assert chat_manager.get_or_create_calls == [
        {
            "session_id": "session-1",
            "user_id": "user-1",
            "channel": "console",
        },
    ]
    assert tracker.attached.envelope.session_id == "chat:session-1:user-1"
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_delivery_falls_back_to_agent_user_only_when_missing(
    claimed,
):
    claimed["task-a"] = _record("task-a", caller_user_id="")
    tracker = _FakeTracker()
    chat_manager = _FakeChatManager()
    workspace = _FakeWorkspace(
        tracker=tracker,
        channel=_FakeChannel(),
        chat_manager=chat_manager,
    )

    delivered = await delivery.deliver_for_caller(
        _FakeManager(workspace),
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="",
        caller_channel="console",
    )

    assert delivered == 1
    assert chat_manager.get_or_create_calls[0]["user_id"] == "agent-1"
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_busy_caller_is_left_unclaimed(claimed):
    claimed["task-a"] = _record("task-a")
    tracker = _FakeTracker(status="running")
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    delivered = await delivery.deliver_for_caller(
        manager,
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
        caller_channel="console",
    )

    assert delivered == 0
    assert claimed["task-a"]["notified_at"] is None
    assert tracker.attached is None


@pytest.mark.asyncio
async def test_workspace_without_channel_manager_is_skipped(claimed):
    claimed["task-a"] = _record("task-a")
    workspace = _FakeWorkspace(
        tracker=_FakeTracker(),
        channel=_FakeChannel(),
    )
    workspace.channel_manager = None

    delivered = await delivery.deliver_for_caller(
        _FakeManager(workspace),
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
        caller_channel="console",
    )

    assert delivered == 0
    assert claimed["task-a"]["notified_at"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize("subscribe", [True, False], ids=["chat", "task"])
async def test_console_input_waits_for_notification_cleanup(
    claimed,
    pushed,
    answered,
    subscribe,
):
    """Foreground and background submissions take priority over notifications."""
    claimed["task-a"] = _record("task-a")
    entered, release, cleaned = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    sessions = SessionRegistry()
    channel = _FakeChannel()
    channel.channel = "console"
    workspace = _FakeWorkspace(tracker=sessions, channel=channel)
    chat = await workspace.chat_manager.get_or_create_chat(
        session_id="session-1",
        user_id="user-1",
        channel="console",
    )

    async def get_chat(chat_id):
        assert chat_id == chat.id
        return chat

    workspace.chat_manager.get_chat = get_chat

    async def stream(request):
        if request._trusted_tag:
            if answered or entered.is_set():
                msg = Message(
                    role="assistant",
                    status="completed",
                    content=[TextContent(text="task-a finished")],
                )
                msg._segment = TextSegment()
                yield AgentResponse(object="response", output=[msg])
            if not entered.is_set():
                entered.set()
                try:
                    await release.wait()
                finally:
                    cleaned.set()
        else:
            assert cleaned.is_set()
            await release.wait()

    channel.stream_one = stream

    async def notify():
        return await delivery.deliver_for_caller(
            _FakeManager(workspace),
            caller_agent_id="agent-1",
            caller_session_id="session-1",
            caller_user_id="user-1",
            caller_channel="console",
        )

    async def user_input():
        request = AgentRequest(
            session_id=chat.session_id,
            user_id=chat.user_id,
            channel="console",
            input=[Message(role="user", content=[TextContent(text="hello")])],
        )
        receipt, _ = await receive_channel(
            workspace,
            channel,
            SessionInput.from_request(chat.id, request),
            request,
            start_only=True,
            subscribe=subscribe,
        )
        return receipt.disposition

    async with asyncio.timeout(4):
        wake = asyncio.create_task(notify())
        try:
            await entered.wait()
            run = sessions.active_run(chat.id)
            first = asyncio.create_task(user_input())
            second = asyncio.create_task(user_input())
            if answered:
                await asyncio.sleep(0)
                assert not first.done() and not second.done()
                release.set()
            assert sorted(await asyncio.gather(first, second)) == [
                "rejected",
                "started",
            ]
            assert run.preempted is not answered
            assert await wake == int(answered)
            assert (claimed["task-a"]["notified_at"] is not None) == answered
        finally:
            release.set()
            await sessions.wait_all_done(2)
        if not answered:
            assert pushed == []
            assert await notify() == 1
        assert pushed == [("session-1", "task-a finished")]
        _assert_no_in_flight()


@pytest.mark.asyncio
async def test_preempted_timeout_does_not_stop_replacement_run(
    claimed,
    pushed,
    monkeypatch,
):
    claimed["task-a"] = _record("task-a")
    monkeypatch.setattr(delivery, "WAKE_TIMEOUT_SECONDS", 0.01)
    block = asyncio.Event()
    tracker = _FakeTracker(
        stream_block=block,
        queue_preempted=True,
    )
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    delivered = await delivery.deliver_for_caller(
        manager,
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
        caller_channel="console",
    )

    assert delivered == 0
    assert tracker.stopped is False
    assert claimed["task-a"]["notified_at"] is None
    assert pushed == []
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_preempted_cancelled_wake_does_not_stop_replacement_run(
    claimed,
    pushed,
):
    claimed["task-a"] = _record("task-a")
    block = asyncio.Event()
    tracker = _FakeTracker(
        stream_block=block,
        queue_preempted=True,
    )
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    task = asyncio.create_task(
        delivery.deliver_for_caller(
            manager,
            caller_agent_id="agent-1",
            caller_session_id="session-1",
            caller_user_id="user-1",
            caller_channel="console",
        ),
    )
    await asyncio.wait_for(tracker.attach_started.wait(), timeout=1.0)
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert tracker.stopped is False
    assert claimed["task-a"]["notified_at"] is None
    assert pushed == []
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_lost_start_race_releases_the_claim(claimed):
    claimed["task-a"] = _record("task-a")
    tracker = _FakeTracker(is_new_run=False)
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    delivered = await delivery.deliver_for_caller(
        manager,
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
        caller_channel="console",
    )

    assert delivered == 0
    assert claimed["task-a"]["notified_at"] is None
    assert not tracker.stopped


@pytest.mark.asyncio
async def test_build_request_failure_releases_the_claim(
    claimed,
    monkeypatch,
):
    claimed["task-a"] = _record("task-a")
    tracker = _FakeTracker()
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    def _boom(*_args, **_kwargs):
        raise RuntimeError("cannot build request")

    monkeypatch.setattr(delivery, "_build_request", _boom)

    with pytest.raises(RuntimeError, match="cannot build request"):
        await delivery.deliver_for_caller(
            manager,
            caller_agent_id="agent-1",
            caller_session_id="session-1",
            caller_user_id="user-1",
            caller_channel="console",
        )

    assert claimed["task-a"]["notified_at"] is None
    assert tracker.attached is None
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_attach_failure_releases_the_claim(claimed):
    claimed["task-a"] = _record("task-a")
    tracker = _FakeTracker(attach_error=RuntimeError("attach failed"))
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    with pytest.raises(RuntimeError, match="attach failed"):
        await delivery.deliver_for_caller(
            manager,
            caller_agent_id="agent-1",
            caller_session_id="session-1",
            caller_user_id="user-1",
            caller_channel="console",
        )

    assert claimed["task-a"]["notified_at"] is None
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_claim_failure_releases_earlier_claims(claimed, monkeypatch):
    claimed["task-a"] = _record("task-a")
    claimed["task-b"] = _record("task-b")
    original_mark = delivery.mark_notified

    async def _mark_notified(task_id: str) -> bool:
        if task_id == "task-b":
            raise RuntimeError("store unavailable")
        return await original_mark(task_id)

    monkeypatch.setattr(delivery, "mark_notified", _mark_notified)
    tracker = _FakeTracker()
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    with pytest.raises(RuntimeError, match="store unavailable"):
        await delivery.deliver_for_caller(
            manager,
            caller_agent_id="agent-1",
            caller_session_id="session-1",
            caller_user_id="user-1",
            caller_channel="console",
        )

    assert claimed["task-a"]["notified_at"] is None
    assert claimed["task-b"]["notified_at"] is None
    assert tracker.attached is None
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_cancelled_wake_stops_the_run(claimed):
    claimed["task-a"] = _record("task-a")
    block = asyncio.Event()
    tracker = _FakeTracker(stream_block=block)
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    task = asyncio.create_task(
        delivery.deliver_for_caller(
            manager,
            caller_agent_id="agent-1",
            caller_session_id="session-1",
            caller_user_id="user-1",
            caller_channel="console",
        ),
    )
    await asyncio.wait_for(tracker.attach_started.wait(), timeout=1.0)
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert tracker.stopped is True
    assert claimed["task-a"]["notified_at"] is not None
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_timeout_stops_the_run_and_keeps_the_claim(
    claimed,
    monkeypatch,
):
    claimed["task-a"] = _record("task-a")
    monkeypatch.setattr(delivery, "WAKE_TIMEOUT_SECONDS", 0.01)
    block = asyncio.Event()
    tracker = _FakeTracker(stream_block=block)
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    delivered = await delivery.deliver_for_caller(
        manager,
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
        caller_channel="console",
    )

    assert delivered == 1
    assert tracker.stopped is True
    assert claimed["task-a"]["notified_at"] is not None
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_deliver_for_caller_rejects_duplicate_in_flight(claimed):
    claimed["task-a"] = _record("task-a")
    block = asyncio.Event()
    tracker = _FakeTracker(stream_block=block)
    manager = _FakeManager(
        _FakeWorkspace(tracker=tracker, channel=_FakeChannel()),
    )

    first = asyncio.create_task(
        delivery.deliver_for_caller(
            manager,
            caller_agent_id="agent-1",
            caller_session_id="session-1",
            caller_user_id="user-1",
            caller_channel="console",
        ),
    )
    await asyncio.wait_for(tracker.attach_started.wait(), timeout=1.0)
    second = await delivery.deliver_for_caller(
        manager,
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
        caller_channel="console",
    )
    assert second == 0
    block.set()
    assert await first == 1
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_sweep_groups_by_full_caller_identity(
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

    assert await delivery.sweep_once(object()) == 2
    await _drain_scheduled()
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
    assert await delivery.sweep_once(object()) == 1
    await _drain_scheduled()
    assert calls == [
        ("agent-1", "session-1", "user-2", "console", ["other-user"]),
    ]

    calls.clear()
    assert await delivery.sweep_once(object()) == 1
    await _drain_scheduled()
    assert calls == [
        ("agent-1", "session-1", "user-1", "web", ["other-channel"]),
    ]
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_slow_wake_does_not_block_other_groups(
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
        delivery.sweep_once(object()),
        timeout=1.0,
    )
    assert started == 2
    await asyncio.wait_for(slow_started.wait(), timeout=1.0)
    await asyncio.wait_for(fast_done.wait(), timeout=1.0)

    release_slow.set()
    await _drain_scheduled()
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_sweep_skips_caller_already_in_flight(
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

    assert await delivery.sweep_once(object()) == 1
    await asyncio.wait_for(slow_started.wait(), timeout=1.0)

    claimed["new"] = _record(
        "new",
        caller_agent_id="agent-2",
        caller_session_id="session-2",
    )
    assert await delivery.sweep_once(object()) == 1
    await asyncio.wait_for(fast_done.wait(), timeout=1.0)
    await asyncio.sleep(0)
    assert calls == ["agent-1:session-1", "agent-2:session-2"]

    # Only the in-flight slow caller is left; the sweep skips it.
    assert await delivery.sweep_once(object()) == 0
    release_slow.set()
    await _drain_scheduled()
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_sweep_respects_concurrency_cap(claimed, monkeypatch):
    monkeypatch.setattr(delivery, "MAX_CONCURRENT_WAKES", 1)
    claimed["a"] = _record("a", caller_agent_id="agent-a")
    claimed["b"] = _record("b", caller_agent_id="agent-b")
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def _deliver(_manager, *, caller_agent_id, records=None, **_kwargs):
        calls.append(caller_agent_id)
        for record in records or []:
            claimed[record["task_id"]]["notified_at"] = 1.0
        started.set()
        await release.wait()
        return len(records or [])

    monkeypatch.setattr(delivery, "_deliver_caller", _deliver)

    assert await delivery.sweep_once(object()) == 1
    await asyncio.wait_for(started.wait(), timeout=1.0)
    assert await delivery.sweep_once(object()) == 0

    release.set()
    await _drain_scheduled()
    assert calls == ["agent-a"]

    assert await delivery.sweep_once(object()) == 1
    await _drain_scheduled()
    assert calls == ["agent-a", "agent-b"]
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_sweep_schedules_same_session_for_different_agents(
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

    assert await delivery.sweep_once(object()) == 2
    await _drain_scheduled()
    assert sorted(calls) == ["agent-a:1", "agent-b:1"]
    _assert_no_in_flight()


@pytest.mark.asyncio
async def test_sweep_uses_snapshot_records_without_second_scan(
    claimed,
    monkeypatch,
):
    claimed["a"] = _record("a")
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

    assert await delivery.sweep_once(object()) == 1
    await _drain_scheduled()
    assert scans == 1
    assert [record["task_id"] for record in captured["records"]] == ["a"]
    _assert_no_in_flight()
