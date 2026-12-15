# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name,protected-access
"""Unit tests for qwenpaw.app.task_notification_delivery.

The wake turn is started through a fake workspace/tracker pair: these
tests assert the claim/rollback protocol between the sweep and the
persisted store, not the agent runtime.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from qwenpaw.app import task_notification_delivery as delivery
from qwenpaw.constant import TASK_NOTIFICATION_MESSAGE_TAG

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
    def __init__(self, *, status: str = "idle", is_new_run: bool = True):
        self.status = status
        self.is_new_run = is_new_run
        self.attached: tuple | None = None
        self.detached = False
        self.stopped = False

    async def get_status(self, _run_key: str) -> str:
        return self.status

    async def attach_or_start(self, *args, **_kwargs):
        self.attached = args
        return SimpleNamespace(), self.is_new_run

    async def detach_subscriber(self, _run_key: str, _queue) -> None:
        self.detached = True

    async def stream_from_queue(self, _queue, _run_key, **_kwargs):
        if False:  # pragma: no cover - async generator with no events
            yield ""

    async def request_stop(self, _run_key: str, **_kwargs) -> None:
        self.stopped = True


class _FakeSession:
    def __init__(self, text: str = "doc_003 完成，12 条发现"):
        self.text = text

    async def get_session_state_dict(self, *_args) -> dict:
        return {
            "agent": {
                "state": {
                    "context": [
                        {
                            "role": "assistant",
                            "content": [{"type": "text", "text": self.text}],
                        },
                    ],
                },
            },
        }


class _FakeChatManager:
    def __init__(self, *, existing_chats: list[Any] | None = None):
        self.existing_chats = existing_chats or []
        self.get_or_create_calls: list[dict[str, Any]] = []

    async def get_chat_id_by_session(
        self,
        session_id: str,
        channel: str,
        user_id: str | None = None,
    ):
        matches = [
            chat
            for chat in self.existing_chats
            if chat.session_id == session_id
            and chat.channel == channel
            and (not user_id or chat.user_id == user_id)
        ]
        if not matches:
            return None
        return max(matches, key=lambda chat: chat.updated_at).id

    async def get_chat(self, chat_id: str):
        for chat in self.existing_chats:
            if chat.id == chat_id:
                return chat
        return None

    async def get_or_create_chat(self, **kwargs):
        self.get_or_create_calls.append(kwargs)
        return SimpleNamespace(
            id="chat-1",
            user_id=kwargs.get("user_id") or "user-1",
            channel=kwargs.get("channel") or "console",
        )

    async def mark_chat_finished(self, *_args) -> None:
        return None


class _FakeChannelManager:
    def __init__(self, channel):
        self._channel = channel

    async def get_channel(self, _name: str):
        return self._channel


class _FakeWorkspace:
    def __init__(self, *, tracker, channel):
        self.task_tracker = tracker
        self.chat_manager = _FakeChatManager()
        self.channel_manager = _FakeChannelManager(channel)
        self.session = _FakeSession()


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

    async def _list_notifiable(**_kwargs):
        return [dict(record) for record in records.values()]

    async def _mark_notified(task_id: str) -> bool:
        record = records.get(task_id)
        if record is None or record.get("notified_at"):
            return False
        record["notified_at"] = 1.0
        return True

    async def _release_notification(task_id: str) -> bool:
        records[task_id]["notified_at"] = None
        return True

    monkeypatch.setattr(delivery, "list_notifiable", _list_notifiable)
    monkeypatch.setattr(delivery, "mark_notified", _mark_notified)
    monkeypatch.setattr(
        delivery,
        "release_notification",
        _release_notification,
    )
    return records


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
    assert pushed == [("session-1", "doc_003 完成，12 条发现")]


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
    )

    assert delivered == 0
    assert claimed["task-a"]["notified_at"] is None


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
    )

    assert delivered == 0
    assert claimed["task-a"]["notified_at"] is None
    assert tracker.detached is True


@pytest.mark.asyncio
async def test_delivery_reuses_caller_chat_when_recorded_user_is_wrong(
    claimed,
):
    """A nested task record may carry an agent or default user id.

    The wake turn must still land in the caller's existing session/channel
    chat instead of creating a duplicate ChatSpec.
    """
    claimed["task-a"] = _record("task-a", caller_user_id="agent-2")
    tracker = _FakeTracker()
    workspace = _FakeWorkspace(tracker=tracker, channel=_FakeChannel())
    existing = SimpleNamespace(
        id="existing-chat",
        session_id="session-1",
        channel="console",
        user_id="real-user",
        updated_at=1.0,
    )
    workspace.chat_manager = _FakeChatManager(existing_chats=[existing])
    manager = _FakeManager(workspace)

    delivered = await delivery.deliver_for_caller(
        manager,
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="agent-2",
        caller_channel="console",
    )

    assert delivered == 1
    assert tracker.attached is not None
    assert tracker.attached[0] == "existing-chat"
    assert workspace.chat_manager.get_or_create_calls == []


@pytest.mark.asyncio
async def test_delivery_prefers_user_matched_chat(claimed):
    claimed["task-a"] = _record("task-a", caller_user_id="user-1")
    tracker = _FakeTracker()
    workspace = _FakeWorkspace(tracker=tracker, channel=_FakeChannel())
    own = SimpleNamespace(
        id="own-chat",
        session_id="session-1",
        channel="console",
        user_id="user-1",
        updated_at=1.0,
    )
    other = SimpleNamespace(
        id="other-chat",
        session_id="session-1",
        channel="console",
        user_id="user-2",
        updated_at=2.0,
    )
    workspace.chat_manager = _FakeChatManager(
        existing_chats=[own, other],
    )

    delivered = await delivery.deliver_for_caller(
        _FakeManager(workspace),
        caller_agent_id="agent-1",
        caller_session_id="session-1",
        caller_user_id="user-1",
        caller_channel="console",
    )

    assert delivered == 1
    assert tracker.attached is not None
    assert tracker.attached[0] == "own-chat"


@pytest.mark.asyncio
async def test_sweep_groups_by_caller_and_skips_claimed(claimed, monkeypatch):
    claimed["a1"] = _record("a1")
    claimed["a2"] = _record("a2")
    claimed["b1"] = _record(
        "b1",
        caller_agent_id="agent-2",
        caller_session_id="session-2",
    )
    claimed["done"] = _record("done", notified_at=1.0)
    claimed["orphan"] = _record(
        "orphan",
        caller_agent_id="",
        caller_session_id="",
    )

    calls: list[tuple[str, str, list[str]]] = []

    async def _deliver(
        manager,
        *,
        caller_agent_id,
        caller_session_id,
        **kwargs,
    ):
        pending = [
            task_id
            for task_id, record in claimed.items()
            if record["caller_agent_id"] == caller_agent_id
            and record["caller_session_id"] == caller_session_id
            and not record["notified_at"]
        ]
        calls.append((caller_agent_id, caller_session_id, pending))
        return len(pending)

    monkeypatch.setattr(delivery, "deliver_for_caller", _deliver)

    assert await delivery.sweep_once(object()) == 3
    assert sorted(calls) == [
        ("agent-1", "session-1", ["a1", "a2"]),
        ("agent-2", "session-2", ["b1"]),
    ]
