# -*- coding: utf-8 -*-
"""Task tracker for background runs: streaming, reconnect, multi-subscriber.

``run_key`` is typically ``ChatSpec.id`` (chat_id). Per run: task, queues,
folded replay store. Reconnects get replay + new events. Terminal replay is
retained briefly so a history request cannot race with run cleanup.
"""

from __future__ import annotations

import asyncio
import json
import logging
import weakref
from collections import OrderedDict, deque
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
)
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Literal, Optional
from uuid import uuid4

from .._session_signals import SessionSaveResult
from ..runtime.input_context import ChatInputContext
from ..runtime.reply_cycle import (
    InputStateEvent,
    InternalResultInput,
    ReplyCycleContext,
    ReplyContentEvent,
)

from .._session_request import session_storage_identity
from .replay_store import (
    RECONNECT_REQUIRED_SSE,
    REPLAY_UNAVAILABLE_SSE,
    ReplayStore,
)
from .replay_snapshot import ReplayPrefix, materialize_replay
from .replay_persistence import replay_receipt

logger = logging.getLogger(__name__)

_SENTINEL = None
_DEFAULT_SUBSCRIBER_QUEUE_MAX = 256
_DEFAULT_RECONNECT_GRACE_SECONDS = 15.0
_DEFAULT_COMPLETED_RUN_MAX = 16
_MAX_STEER_INPUTS = 32
_MAX_STEER_IDEMPOTENCY_KEYS = 256

# Indirection so tests can simulate a failing task creation without
# patching the process-wide ``asyncio`` module.
_create_task = asyncio.create_task

# Emitted to reconnect subscribers right after the replayed events, so
# the client can render the replayed part instantly (no token-by-token
# re-animation) and switch to live streaming afterwards.
REPLAY_END_SSE = f"data: {json.dumps({'type': 'replay_end'})}\n\n"


class _SubscriberQueue(asyncio.Queue):
    """Bound both event count and retained text, excluding replay prefixes."""

    def __init__(self, maxsize: int) -> None:
        super().__init__(maxsize=maxsize)
        self._text_size = 0
        self.run_task: asyncio.Future | None = None
        self.lifecycle = True
        self.run_id = ""

    def put_nowait(self, item: Any) -> None:
        size = len(item) * 4 if isinstance(item, str) else 0
        if self._text_size + size > 8 * 1024 * 1024:
            raise asyncio.QueueFull
        super().put_nowait(item)
        self._text_size += size

    def get_nowait(self) -> Any:
        item = super().get_nowait()
        self._text_size -= len(item) * 4 if isinstance(item, str) else 0
        return item


class RunUnavailableError(ValueError):
    """The conversation was removed or is being deleted."""


def _response_success(sse: str) -> bool | None:
    """Track the latest response terminal without retaining replay text."""
    for line in reversed(sse.splitlines()):
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line.removeprefix("data:"))
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("error"):
            return False
        if event.get("object") == "response":
            return event.get("status") == "completed"
    return None


def response_outcome(
    object_type: object,
    status: object,
    error: object,
) -> Literal["completed", "failed", "cancelled"] | None:
    """Classify terminal responses and stream errors."""
    if error:
        return "failed"
    if object_type != "response":
        return None
    if status == "completed":
        return "completed"
    if status == "cancelled":
        return "cancelled"
    if status == "failed":
        return "failed"
    return None


def _has_successful_response(events: list[str]) -> bool:
    """Require a successful response terminal, not just message completion."""
    for sse in reversed(events):
        for line in reversed(sse.splitlines()):
            if not line.startswith(f"data:"):
                continue
            try:
                event = json.loads(line.removeprefix(f"data:"))
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            outcome = response_outcome(
                event.get("object"),
                event.get("status"),
                event.get("error"),
            )
            if outcome is not None:
                return outcome == "completed"
    return False


@dataclass(frozen=True)
class RunOutcome:
    """Execution result, independent of the renderer's response completion."""

    run_id: str
    status: Literal["completed", "failed", "cancelled"]
    error: str = ""
    persistence: str = "unknown"


@dataclass(frozen=True)
class RunStarted:
    run_id: str
    replay: bool = False


def _stream_error(sse: str) -> str:
    """Read run errors; failed tool messages are not run failures."""
    for line in sse.splitlines():
        if not line.startswith("data: "):
            continue
        try:
            payload = json.loads(line[6:])
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("object") not in {None, "response"}:
            continue
        error = payload.get("error")
        if error or payload.get("status") == "failed":
            if isinstance(error, dict):
                return str(error.get("message") or error.get("code") or error)
            return str(error or "Run failed")
    return ""


@dataclass(frozen=True)
class RunInput:
    """One ordered user input accepted by an active Chat run."""

    content_parts: tuple[Any, ...]
    idempotency_key: str
    message_metadata: dict[str, Any] | None = None
    request_context: dict[str, Any] | None = None
    model_slot_override: Any = None
    mode: Literal["queue", "steer"] = "steer"
    timeline_order: int = 0

    def __post_init__(self) -> None:
        content_parts = tuple(self.content_parts)
        idempotency_key = self.idempotency_key.strip()
        if (
            not content_parts
            or not idempotency_key
            or self.mode not in {"queue", "steer"}
            or self.timeline_order < 0
        ):
            raise ValueError(
                "run input content, identity and mode are required"
            )
        object.__setattr__(self, "content_parts", content_parts)
        object.__setattr__(self, "idempotency_key", idempotency_key)
        for name in ("message_metadata", "request_context"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, dict(value))


class RunInputMailbox:
    """Bounded ordered mailbox consumed by the owning Agent loop."""

    def __init__(self, capacity: int = _MAX_STEER_INPUTS) -> None:
        self.input_context: ChatInputContext | None = None
        self._capacity = capacity
        self._pending: deque[RunInput | InternalResultInput] = deque()
        self._seen: set[str] = set()
        self._seen_order: deque[str] = deque()
        self._accepting = True

    def submit(self, item: RunInput | InternalResultInput) -> str:
        if not self._accepting:
            return "closed"
        if item.idempotency_key in self._seen:
            return "duplicate"
        if len(self._pending) >= self._capacity:
            return "full"
        self._seen.add(item.idempotency_key)
        self._seen_order.append(item.idempotency_key)
        while len(self._seen_order) > _MAX_STEER_IDEMPOTENCY_KEYS:
            self._seen.discard(self._seen_order.popleft())
        self._pending.append(item)
        return "accepted"

    def drain_steer(self) -> list[RunInput]:
        """Consume leading corrections before the next model request."""
        items: list[RunInput] = []
        while self._pending and self._pending[0].mode == "steer":
            items.append(self._pending.popleft())
        return items

    def drain_after_reply(self) -> list[RunInput]:
        """Consume one queued request or one consecutive steer batch."""
        if not self._pending:
            return []
        first = self._pending.popleft()
        items = [first]
        if first.mode == "steer":
            while self._pending and self._pending[0].mode == "steer":
                items.append(self._pending.popleft())
        return items

    @property
    def accepting(self) -> bool:
        """Whether the owning run can still consume newly submitted input."""
        return self._accepting

    def close(self) -> None:
        self._accepting = False


@dataclass
class _RunState:
    """Per-run state (task, queues, replay), guarded by tracker lock."""

    task: asyncio.Future
    run_id: str = ""
    queues: list[asyncio.Queue] = field(default_factory=list)
    replay: ReplayStore = field(default_factory=ReplayStore)
    start_time: Optional[datetime] = None
    finish_time: Optional[datetime] = None
    owner: object | None = None
    channel_id: str | None = None
    channel_handoff_safe: bool = False
    mailbox: RunInputMailbox = field(default_factory=RunInputMailbox)
    reply_cycle: ReplyCycleContext | None = None
    named_subscribers: dict[str, asyncio.Queue] = field(default_factory=dict)
    persistence: SessionSaveResult = field(default_factory=SessionSaveResult)
    on_finished: Callable[[str, datetime], Awaitable[Any]] | None = None

    input_events: list[InputStateEvent] = field(default_factory=list)
    successful: bool = False

    def publish(self, event: Any) -> None:
        """Fold SSE for reconnect and retain input facts for Voice observers."""
        if isinstance(event, str):
            self.replay.append(event, replay_receipt.get())
        elif isinstance(event, InputStateEvent):
            self.input_events.append(event)
        self.broadcast(event)

    def broadcast(self, event: Any) -> None:
        """Detach slow subscribers without blocking the producer."""
        for queue in self.queues.copy():
            if not isinstance(event, str) and event is not None:
                if not getattr(queue, "lifecycle", True):
                    continue
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                TaskTracker._reset_slow_subscriber(queue)
                self.queues.remove(queue)


async def _await_finishing(task: asyncio.Future) -> None:
    """Wait for a closing run; its failures are already rendered as SSE."""
    with suppress(Exception):
        await asyncio.shield(task)


class TaskTracker:
    """Per-agent tracker: run_key -> RunState.

    All mutations to _runs under _lock. Producer broadcasts under lock.
    Subscribers use bounded per-connection queues; a slow subscriber receives
    an explicit reconnect marker and is detached without delaying the run.
    A workspace reload reuses the same tracker so active runs remain
    reconnectable.
    """

    def __init__(
        self,
        *,
        subscriber_queue_max: int = _DEFAULT_SUBSCRIBER_QUEUE_MAX,
        reconnect_grace_seconds: float = _DEFAULT_RECONNECT_GRACE_SECONDS,
        completed_run_max: int = _DEFAULT_COMPLETED_RUN_MAX,
    ) -> None:
        if subscriber_queue_max < 2:
            raise ValueError("subscriber queue limit must be at least 2")
        if reconnect_grace_seconds < 0 or completed_run_max < 1:
            raise ValueError("completed replay limits are invalid")
        self._lock = asyncio.Lock()
        self.native_fork_lock = asyncio.Lock()
        self._runs: dict[str, _RunState] = {}
        self._blocked_runs: set[str] = set()
        self._session_tasks: dict[tuple[str, str, str], dict] = {}
        self._blocked_sessions: set[tuple[str, str, str]] = set()
        self._subscriber_queue_max = subscriber_queue_max
        self._reconnect_grace_seconds = reconnect_grace_seconds
        self._completed_run_max = completed_run_max
        self._outcomes: OrderedDict[str, deque[RunOutcome]] = OrderedDict()
        self._global_last_run_at: Optional[datetime] = None
        self._global_last_finish_at: Optional[datetime] = None
        self.background_results: dict[str, Any] = {}
        self.reply_views: dict[str, Any] = {}
        self.conversation_views: dict[str, Any] = {}
        self._input_contexts: dict[str, ChatInputContext] = {}
        self._retired_chats: set[str] = set()
        self._start_listeners: dict[str, dict[str, Callable]] = {}

    def input_context(self, run_key: str) -> ChatInputContext:
        """Return the Chat input source shared across successive runs."""
        if run_key in self._blocked_runs:
            raise RunUnavailableError("Conversation deletion in progress")
        if run_key in self._retired_chats:
            raise RuntimeError("This Chat has been released")
        return self._input_contexts.setdefault(run_key, ChatInputContext())

    def release_input_context(self, run_key: str) -> None:
        self._retired_chats.add(run_key)
        context = self._input_contexts.pop(run_key, None)
        if context is not None:
            context.close()

    def close_input_contexts(self) -> None:
        self._retired_chats.update(self._input_contexts)
        for context in self._input_contexts.values():
            context.close()
        self._input_contexts.clear()

    def subscribe_starts(
        self, run_key: str, identity: str, callback: Callable
    ) -> None:
        """Attach an observer before a short run can finish."""
        self._start_listeners.setdefault(run_key, {})[identity] = callback

    def unsubscribe_starts(self, run_key: str, identity: str) -> None:
        listeners = self._start_listeners.get(run_key, {})
        listeners.pop(identity, None)
        if not listeners:
            self._start_listeners.pop(run_key, None)

    def _reconnect_queue(self, *, unavailable: bool = False) -> asyncio.Queue:
        """Return a terminal queue instructing the client to resync."""
        queue: asyncio.Queue = _SubscriberQueue(
            maxsize=self._subscriber_queue_max,
        )
        queue.put_nowait(
            REPLAY_UNAVAILABLE_SSE if unavailable else RECONNECT_REQUIRED_SSE,
        )
        queue.put_nowait(_SENTINEL)
        return queue

    def _attach_queue(
        self,
        state: _RunState,
        *,
        prefix: tuple = (),
    ) -> asyncio.Queue:
        """Create a bounded subscriber from the replay snapshot."""
        replay = list(state.replay.replay())
        marker_count = len(prefix) + bool(state.run_id) + 1
        if state.replay.requires_resync or (
            len(replay) + marker_count > self._subscriber_queue_max
            or sum(map(len, replay)) * 4 > 8 * 1024 * 1024 - 1024
        ):
            return self._reconnect_queue(
                unavailable=state.replay.recovery_unavailable,
            )
        queue: asyncio.Queue = _SubscriberQueue(
            maxsize=self._subscriber_queue_max,
        )
        queue.run_task = state.task
        for event in prefix:
            queue.put_nowait(event)
        if state.run_id:
            queue.put_nowait(RunStarted(state.run_id, replay=True))
        for sse in replay:
            queue.put_nowait(sse)
        queue.put_nowait(REPLAY_END_SSE)
        state.queues.append(queue)
        return queue

    def _completed_queue(self, state: _RunState) -> asyncio.Queue:
        """Return terminal replay for the history-to-live handoff window."""
        replay = list(state.replay.replay())
        if state.replay.requires_resync or (
            len(replay) + 2 > self._subscriber_queue_max
            or sum(map(len, replay)) * 4 > 8 * 1024 * 1024 - 1024
        ):
            return self._reconnect_queue(
                unavailable=state.replay.recovery_unavailable,
            )
        queue: asyncio.Queue = _SubscriberQueue(
            maxsize=self._subscriber_queue_max,
        )
        for sse in replay:
            queue.put_nowait(sse)
        queue.put_nowait(REPLAY_END_SSE)
        queue.put_nowait(_SENTINEL)
        return queue

    @staticmethod
    def _reset_slow_subscriber(queue: asyncio.Queue) -> None:
        """Replace queued events with a reconnect marker and EOF."""
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(RECONNECT_REQUIRED_SSE)
        queue.put_nowait(_SENTINEL)

    @staticmethod
    def _is_running(state: _RunState) -> bool:
        return state.finish_time is None and not state.task.done()

    def _prune_completed_locked(self) -> None:
        completed: list[tuple[datetime, str]] = []
        for run_key, state in self._runs.items():
            if state.finish_time is not None:
                completed.append((state.finish_time, run_key))
        completed.sort()
        for _finish_time, run_key in completed[: -self._completed_run_max]:
            self._runs.pop(run_key, None)

    async def _expire_completed(
        self,
        run_key: str,
        state: _RunState,
    ) -> None:
        """Remove a completed run unless a newer run replaced it."""
        async with self._lock:
            if self._runs.get(run_key) is state:
                self._runs.pop(run_key, None)

    def _retain_completed_locked(
        self,
        run_key: str,
        state: _RunState,
    ) -> None:
        """Retain bounded terminal replay for the reconnect grace period."""
        self._prune_completed_locked()
        if self._reconnect_grace_seconds == 0:
            self._runs.pop(run_key, None)
            return

        tracker_ref = weakref.ref(self)

        def expire() -> None:
            tracker = tracker_ref()
            if tracker is not None:
                # pylint: disable-next=protected-access
                _create_task(tracker._expire_completed(run_key, state))

        asyncio.get_running_loop().call_later(
            self._reconnect_grace_seconds,
            expire,
        )

    @asynccontextmanager
    async def session_execution(self, identity, can_start, *, owner=None):
        """Track all workspace writers, including callers outside channels."""
        identity = session_storage_identity(*identity)
        task = asyncio.current_task()
        async with self._lock:
            if identity in self._blocked_sessions or not await can_start():
                raise RunUnavailableError("conversation deletion is pending")
            self._session_tasks.setdefault(identity, {})[task] = owner
        try:
            yield
        finally:
            async with self._lock:
                tasks = self._session_tasks.get(identity)
                if tasks is not None:
                    tasks.pop(task, None)
                    if not tasks:
                        self._session_tasks.pop(identity, None)

    @asynccontextmanager
    async def stop_session_writers(self, identities):
        """Keep writers excluded until persisted cleanup has finished."""
        identities = {session_storage_identity(*key) for key in identities}
        async with self._lock:
            if identities & self._blocked_sessions:
                raise RunUnavailableError("conversation deletion is pending")
            self._blocked_sessions.update(identities)
            tasks = set().union(
                *(self._session_tasks.get(key, {}) for key in identities),
            )
        try:
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            yield
        finally:
            async with self._lock:
                self._blocked_sessions.difference_update(identities)

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    def start_background_task(
        self,
        run_key: str,
        start: Callable[[], asyncio.Task],
    ) -> asyncio.Task:
        """Admit and track an externally owned task on the current loop.

        Registration is synchronous so admission cannot race an idle check.
        The caller must keep the task alive until its resources settle.
        """
        state = self._runs.get(run_key)
        if state is not None and not state.task.done():
            raise ValueError(f"Task is already tracked: {run_key}")
        task = start()
        state = _RunState(task=task)
        self._runs[run_key] = state

        def finished(_completed):
            if self._runs.get(run_key) is state:
                for queue in state.queues:
                    queue.put_nowait(_SENTINEL)
                self._runs.pop(run_key)

        task.add_done_callback(finished)
        return task

    async def get_status(self, run_key: str) -> str:
        """Return ``'idle'`` or ``'running'``."""
        async with self._lock:
            state = self._runs.get(run_key)
        if state is None or not self._is_running(state):
            return "idle"
        return "running"

    @asynccontextmanager
    async def idle_guard(self, run_key: str) -> AsyncIterator[None]:
        """Wait for one run key to be idle and prevent a concurrent start."""
        while True:
            await self._lock.acquire()
            state = self._runs.get(run_key)
            if state is None or state.task.done():
                try:
                    yield
                finally:
                    self._lock.release()
                return
            active_task = state.task
            self._lock.release()
            await asyncio.wait({active_task})

    async def get_global_status(self) -> dict:
        """Get global agent status summary.

        Returns:
            dict with keys:
                - status: 'idle' | 'running'
                - running_task_count: int
                - last_run_at: Optional[datetime]
                - last_finish_at: Optional[datetime]
        """
        async with self._lock:
            running_count = sum(
                1 for state in self._runs.values() if self._is_running(state)
            )
            status = "running" if running_count > 0 else "idle"

            return {
                "status": status,
                "running_task_count": running_count,
                "last_run_at": self._global_last_run_at,
                "last_finish_at": self._global_last_finish_at,
            }

    async def has_active_tasks(self) -> bool:
        """Check if any tasks are currently running.

        Returns:
            bool: True if any tasks are active, False otherwise
        """
        async with self._lock:
            for state in self._runs.values():
                if self._is_running(state):
                    return True
            return False

    async def has_active_tasks_excluding(
        self,
        excluded_task: asyncio.Future | None,
    ) -> bool:
        """Check for active tasks other than ``excluded_task``."""
        async with self._lock:
            return any(
                self._is_running(state) and state.task is not excluded_task
                for state in self._runs.values()
            )

    async def list_active_tasks(self) -> list[str]:
        """List all currently running task keys.

        Returns:
            list[str]: List of active run_keys
        """
        async with self._lock:
            return [
                run_key
                for run_key, state in self._runs.items()
                if self._is_running(state)
            ]

    async def snapshot_active_tasks(
        self,
        owner: object | None = None,
        channel_id: str | None = None,
        *,
        channel_handoff: bool = False,
    ) -> dict[str, asyncio.Future]:
        """Snapshot active tasks; handoff omits only dynamically routed runs.

        The omission affects this drain snapshot, never tracking or stopping.
        """
        async with self._lock:
            tasks = {
                run_key: state.task
                for run_key, state in self._runs.items()
                if self._is_running(state)
                and (owner is None or state.owner is owner)
                and (channel_id is None or state.channel_id == channel_id)
                and not (channel_handoff and state.channel_handoff_safe)
            }
            for identity, writers in self._session_tasks.items():
                if channel_id is not None and identity[2] != channel_id:
                    continue
                for task, task_owner in writers.items():
                    if (
                        not task.done()
                        and task not in tasks.values()
                        and (owner is None or task_owner is owner)
                    ):
                        tasks.setdefault(f"session:{id(task)}", task)
            return tasks

    async def wait_tasks_done(
        self,
        tasks: list[asyncio.Future],
        timeout: float = 300.0,
    ) -> bool:
        """Wait for a fixed task snapshot without cancelling on timeout."""
        if not tasks:
            return True

        async def _wait_snapshot() -> None:
            await asyncio.gather(
                *(asyncio.shield(task) for task in tasks),
                return_exceptions=True,
            )

        try:
            await asyncio.wait_for(_wait_snapshot(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def wait_all_done(self, timeout: float = 300.0) -> bool:
        """Wait for all active tasks to complete.

        Args:
            timeout: Maximum time to wait in seconds (default: 300s = 5min)

        Returns:
            bool: True if all tasks completed, False if timeout occurred
        """

        async def _wait_loop() -> None:
            while await self.has_active_tasks():
                await asyncio.sleep(0.5)

        try:
            await asyncio.wait_for(_wait_loop(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def attach(
        self, run_key: str, *, include_finished: bool = False
    ) -> asyncio.Queue | None:
        """Attach to an existing run.

        Returns a new queue pre-filled with the folded replay plus a
        ``replay_end`` marker. A recently completed run also returns its
        terminal replay during the reconnect grace period. Returns ``None``
        after that replay expires.
        """
        async with self._lock:
            state = self._runs.get(run_key)
            outcomes = (
                tuple(self._outcomes.get(run_key, ()))
                if include_finished
                else ()
            )
            if state is not None and self._is_running(state):
                return self._attach_queue(state, prefix=outcomes)
            if state is not None and not include_finished:
                return self._completed_queue(state)
            if not include_finished:
                return None
            queue: asyncio.Queue = asyncio.Queue()
            for outcome in (*outcomes, _SENTINEL):
                queue.put_nowait(outcome)
            return queue

    async def attach_materialized(
        self,
        run_key: str,
        *,
        expected_task: asyncio.Future | None = None,
        lifecycle: bool = False,
    ) -> tuple[list[str] | ReplayPrefix, asyncio.Queue] | None:
        """Atomically subscribe, then materialize the fixed replay prefix.

        Future events enter a bounded queue while the captured prefix is
        folded off the event loop. The caller must publish the returned
        prefix and ``REPLAY_END_SSE`` before consuming that queue.
        """
        async with self._lock:
            state = self._runs.get(run_key)
            if state is None or (
                expected_task is not None and state.task is not expected_task
            ):
                return None
            if state.replay.requires_resync:
                return [], self._reconnect_queue(
                    unavailable=state.replay.recovery_unavailable,
                )
            durable = state.replay.capture()
            materialized = state.replay.is_materialized
            replay = [] if durable else list(state.replay.replay())
            queue: asyncio.Queue = _SubscriberQueue(
                maxsize=self._subscriber_queue_max,
            )
            queue.run_task = state.task
            queue.lifecycle = lifecycle
            queue.run_id = state.run_id
            if self._is_running(state):
                state.queues.append(queue)
            else:
                if lifecycle:
                    for outcome in self._outcomes.get(run_key, ()):
                        if outcome.run_id == state.run_id:
                            queue.put_nowait(outcome)
                queue.put_nowait(_SENTINEL)

        try:
            snapshot: list[str] | ReplayPrefix
            if durable is not None:
                snapshot = durable
            elif materialized:
                snapshot = replay
            else:
                snapshot = await asyncio.to_thread(materialize_replay, replay)
        except BaseException:
            await self.detach_subscriber(run_key, queue)
            raise
        return snapshot, queue

    async def attach_live_once_with_identity(
        self,
        run_key: str,
        subscriber_id: str,
    ) -> tuple[asyncio.Queue, str] | None:
        """Attach one named subscriber and return its immutable run ID."""
        async with self._lock:
            state = self._runs.get(run_key)
            if state is None or state.task.done():
                return None
            if subscriber_id in state.named_subscribers:
                return None
            queue: asyncio.Queue = asyncio.Queue()
            # Typed observers need current execution facts even when attached
            # after the first reply boundary, but do not replay tool output.
            for event in state.input_events:
                queue.put_nowait(event)
            state.queues.append(queue)
            state.named_subscribers[subscriber_id] = queue
            return queue, state.run_id

    async def claim_live_subscriber(
        self,
        run_key: str,
        subscriber_id: str,
        queue: asyncio.Queue,
    ) -> bool:
        """Claim an existing queue as the named subscriber for its run."""
        async with self._lock:
            state = self._runs.get(run_key)
            if state is None or state.task.done() or queue not in state.queues:
                return True
            existing = state.named_subscribers.get(subscriber_id)
            if existing is not None:
                return existing is queue
            state.named_subscribers[subscriber_id] = queue
            return True

    async def detach_subscriber(
        self,
        run_key: str,
        queue: asyncio.Queue,
    ) -> None:
        """Remove *queue* from *run_key*'s subscriber list.

        Idempotent if the run ended or *queue* was already removed.
        """
        async with self._lock:
            state = self._runs.get(run_key)
            if state is None:
                return
            with suppress(ValueError):
                state.queues.remove(queue)
            for subscriber_id, subscriber in list(
                state.named_subscribers.items(),
            ):
                if subscriber is queue:
                    del state.named_subscribers[subscriber_id]

    async def request_stop(
        self,
        run_key: str,
        *,
        reason: str = "user",
    ) -> bool:
        """Cancel the run. Returns ``True`` if it was running."""
        logger.debug("[STOP] request_stop called for run_key=%s", run_key)
        async with self._lock:
            state = self._runs.get(run_key)
            results = self.background_results.get(run_key)
            if results is not None:
                input_ids = (
                    state.reply_cycle.pending_input_ids()
                    if state is not None and state.reply_cycle is not None
                    else tuple(
                        {
                            i
                            for w in results.works.values()
                            if not w.settled
                            for i in w.input_ids
                        }
                    )
                )
                results.cancel_inputs(input_ids)
            logger.debug(
                "[STOP] run_key=%s state=%s done=%s",
                run_key,
                "found" if state else "not_found",
                state.task.done() if state else "N/A",
            )
            if state is None or not self._is_running(state):
                logger.debug(
                    "[STOP] Cannot stop run_key=%s (not running)",
                    run_key,
                )
                return False
            logger.debug(
                "[STOP] Calling task.cancel() for run_key=%s",
                run_key,
            )
            task = state.task
            if not task.cancelling():
                task.cancel(reason)
            logger.debug("[STOP] task.cancel() called for run_key=%s", run_key)
        try:
            await task
        except asyncio.CancelledError:
            pass
        return True

    @asynccontextmanager
    async def prevent_new_runs(self, run_keys: list[str]):
        """Exclude run registration while deleting conversations."""
        keys = set(run_keys)
        async with self._lock:
            if keys & self._blocked_runs:
                raise RunUnavailableError("Conversation deletion in progress")
            self._blocked_runs.update(keys)
        try:
            yield
        finally:
            async with self._lock:
                self._blocked_runs.difference_update(keys)

    async def submit_or_start(
        self,
        run_key: str,
        payload: Any,
        stream_fn: Callable[..., Coroutine],
        run_input: RunInput,
        owner: object | None = None,
        *,
        accepted_sse: str | None = None,
        reserve_timeline_order: Callable[[], Awaitable[int]] | None = None,
    ) -> tuple[asyncio.Queue | None, str, str]:
        """Atomically steer an active run or start a new one.

        The returned status is ``started``, ``accepted``, ``duplicate`` or
        ``full``. Accepted and duplicate active-run submissions receive a new
        complete replay subscriber; a new run receives its initial events.
        """
        while True:
            async with self._lock:
                manager = getattr(owner, "chat_manager", None)
                can_start = getattr(manager, "can_start_run", None)
                if run_key in self._blocked_runs or (
                    can_start is not None and not await can_start(run_key)
                ):
                    raise RunUnavailableError("Conversation was deleted")
                # Preparation can outlive Chat deletion, including while
                # waiting for the preceding run to finish.
                self.input_context(run_key)
                state = self._runs.get(run_key)
                if state is not None and not state.task.done():
                    if not state.mailbox.accepting:
                        finishing_task = state.task
                    else:
                        status = state.mailbox.submit(run_input)
                        if status == "full":
                            return None, status, state.run_id
                        if status == "accepted":
                            if state.reply_cycle is not None:
                                state.reply_cycle.accept_input(
                                    run_input.idempotency_key
                                )
                            if accepted_sse:
                                state.publish(accepted_sse)
                        return self._attach_queue(state), status, state.run_id
                else:
                    queue, _ = self._start_locked(
                        run_key,
                        payload,
                        stream_fn,
                        owner,
                        [accepted_sse] if accepted_sse else None,
                        on_finished=getattr(
                            manager, "mark_chat_finished", None
                        ),
                        initial_input_id=run_input.idempotency_key,
                        reserve_timeline_order=reserve_timeline_order,
                    )
                    return queue, "started", self._runs[run_key].run_id

            # Retry after cleanup so this input starts the next run.
            await _await_finishing(finishing_task)

    async def submit_result(self, run_key: str, work: Any) -> str:
        """Admit an assistant result under the Chat single-writer lock."""
        owner = work.owner
        while True:
            await owner.refresh_runtime()
            async with self._lock:
                if (
                    run_key in self._blocked_runs
                    or run_key in self._retired_chats
                ):
                    work.delivery = "cancelled"
                    return work.delivery
                if work.delivery in {
                    "cancelled",
                    "queued",
                    "observed",
                    "replied",
                    "delivered",
                }:
                    return work.delivery
                state = self._runs.get(run_key)
                if (
                    state is not None
                    and not state.task.done()
                    and not state.mailbox.accepting
                ):
                    finishing_task = state.task
                else:
                    item = owner.make_input(work)
                    if state is not None and not state.task.done():
                        status = state.mailbox.submit(item)
                        if status != "accepted":
                            work.delivery, work.error = (
                                "failed",
                                f"Result mailbox {status}",
                            )
                            return status
                    elif owner.source_saves.get(work.source_run_id) != "saved":
                        work.delivery = "failed"
                        work.error = (
                            "The originating tool receipt was not saved"
                        )
                        return "failed"
                    else:
                        payload = dict(owner.payload)
                        payload.pop("content_parts", None)
                        payload.pop("message_metadata", None)
                        meta = dict(payload.get("meta") or {})
                        context = dict(meta.get("request_context") or {})
                        context["_internal_result"] = item
                        meta["request_context"] = context
                        payload["meta"] = meta
                        queue, _ = self._start_locked(
                            run_key,
                            payload,
                            owner.stream_fn,
                            owner.workspace,
                            None,
                            initial_input_id=item.input_ids[0],
                            reserve_timeline_order=owner.reserve_order,
                        )
                        state = self._runs[run_key]
                        state.queues.remove(queue)
                    work.delivery, work.consumer_run = "queued", state.run_id
                    return "accepted"
            try:
                await asyncio.shield(finishing_task)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
            except Exception:
                pass

    async def attach_or_start(
        self,
        run_key: str,
        payload: Any,
        stream_fn: Callable[[Any], AsyncIterator[str]],
        owner: object | None = None,
        on_finished: Callable[[str, datetime], Awaitable[Any]] | None = None,
        channel_id: str | None = None,
        *,
        can_start: Callable[[], Awaitable[bool]] | None = None,
        channel_handoff_safe: bool = False,
        initial_events: list[str] | None = None,
    ) -> tuple[asyncio.Queue, bool]:
        """Attach to an existing run or start a new one.

        Returns ``(queue, is_new_run)``.
        ``on_finished`` runs only after a successful response terminal and
        normal producer exhaustion; cleanup runs for every outcome.
        """
        while True:
            async with self._lock:
                if run_key in self._blocked_runs or (
                    can_start is not None and not await can_start()
                ):
                    raise RunUnavailableError(
                        "Conversation was deleted or deletion needs retry",
                    )
                state = self._runs.get(run_key)
                if state is not None and not state.task.done():
                    if state.mailbox.accepting:
                        return self._attach_queue(state), False
                    # The Agent has committed its final result and closed the
                    # mailbox, but the producer still needs to flush the last
                    # SSE events. Wait outside the tracker lock, then create a
                    # new turn in this same Chat instead of attaching the new
                    # input to a run that can no longer consume it.
                    finishing_task = state.task
                else:
                    return self._start_locked(
                        run_key,
                        payload,
                        stream_fn,
                        owner,
                        initial_events,
                        on_finished=on_finished,
                        channel_id=channel_id,
                        channel_handoff_safe=channel_handoff_safe,
                    )

            await _await_finishing(finishing_task)

    def _start_locked(
        self,
        run_key: str,
        payload: Any,
        stream_fn: Callable[..., Coroutine],
        owner: object | None,
        initial_events: list[str] | None,
        *,
        channel_id: str | None = None,
        channel_handoff_safe: bool = False,
        initial_input_id: str | None = None,
        reserve_timeline_order: Callable[[], Awaitable[int]] | None = None,
        on_finished: Callable[[str, datetime], Awaitable[Any]] | None = None,
    ) -> tuple[asyncio.Queue, bool]:
        """Create a run while the caller holds :attr:`lock`."""
        my_queue = _SubscriberQueue(maxsize=self._subscriber_queue_max)
        run_id = uuid4().hex
        run = _RunState(
            task=asyncio.Future(),  # placeholder, replaced below
            run_id=run_id,
            queues=[my_queue],
            channel_id=channel_id,
            channel_handoff_safe=channel_handoff_safe,
            owner=owner,
            on_finished=on_finished,
        )
        run.broadcast(RunStarted(run_id))
        for event in initial_events or ():
            run.publish(event)
        run.mailbox.input_context = self.input_context(run_key)
        results = self.background_results.get(run_key)
        result_input = (
            payload.get("meta", {})
            .get("request_context", {})
            .get("_internal_result")
            if isinstance(payload, dict)
            else None
        )
        resumed_from = dict(results.input_runs) if results is not None else {}

        def publish_input_state(event: InputStateEvent) -> None:
            # Synchronous on the producer's event loop; no yielding.
            for input_id in event.input_ids:
                previous = resumed_from.get(input_id, "")
                owned_event = replace(
                    event,
                    input_ids=(input_id,),
                    resumed_from=event.resumed_from
                    or (previous if previous != run_id else ""),
                )
                if results is not None:
                    results.input_runs[input_id] = run_id
                    if event.status == "cancelled":
                        results.cancel_inputs((input_id,))
                run.mailbox.input_context.observe_state(owned_event)
                run.publish(owned_event)

        if initial_input_id:
            from .chats.replies import ChatReplyView

            reply_view = self.reply_views.setdefault(run_key, ChatReplyView())

            def publish_reply_content(
                event: ReplyContentEvent, message: Any
            ) -> None:
                reply_view.observe(message, event.run_id)
                conversation = self.conversation_views.get(run_key)
                if conversation is not None:
                    conversation.observe_message(message)
                run.publish(event)

            run.reply_cycle = ReplyCycleContext(
                run_id,
                initial_input_id,
                reserve_timeline_order,
                on_input_state=publish_input_state,
                on_reply_content=publish_reply_content,
                has_pending_work=results.pending
                if results is not None
                else None,
                is_input_cancelled=results.cancelled_inputs.__contains__
                if results is not None
                else None,
            )
            if isinstance(result_input, InternalResultInput):
                run.reply_cycle.activate(result_input.input_ids)
            else:
                # Admission precedes the producer's first event-loop tick.
                # Publish its identity now so later queued inputs cannot be
                # observed (or numbered) ahead of the initial request.
                publish_input_state(
                    InputStateEvent(run_id, (initial_input_id,), "queued")
                )

        if isinstance(payload, dict):
            meta = payload.setdefault("meta", {})
            request_context = meta.setdefault("request_context", {})
            if isinstance(request_context, dict):
                request_context["_run_input_mailbox"] = run.mailbox
                request_context["_session_save_result"] = run.persistence
                if run.reply_cycle is not None:
                    request_context["_reply_cycle_context"] = run.reply_cycle

        tracker_ref = weakref.ref(self)

        async def _producer() -> None:
            replay_receipt.set(None)
            start_time = datetime.now(timezone.utc)
            outcome = RunOutcome(run_id, "completed")

            try:
                tracker = tracker_ref()
                if tracker is not None:
                    async with tracker.lock:
                        run.start_time = start_time
                        # pylint: disable=protected-access
                        tracker._global_last_run_at = start_time

                if run.reply_cycle is not None:
                    run.reply_cycle.start_inputs(
                        run.reply_cycle.snapshot.responds_to_input_ids
                    )
                async for sse in stream_fn(payload):
                    terminal = _response_success(sse)
                    if terminal is not None:
                        run.successful = terminal
                    error = _stream_error(sse)
                    if error:
                        outcome = RunOutcome(run_id, "failed", error)
                    tracker = tracker_ref()
                    if tracker is None:
                        return
                    async with tracker.lock:
                        run.publish(sse)
            except asyncio.CancelledError:
                outcome = RunOutcome(run_id, "cancelled")
                logger.debug("run cancelled run_key=%s", run_key)
            except Exception as exc:
                outcome = RunOutcome(
                    run_id, "failed", str(exc) or type(exc).__name__
                )
                logger.exception("run error run_key=%s", run_key)
                error = json.dumps({"error": "internal server error"})
                tracker = tracker_ref()
                if tracker is not None:
                    async with tracker.lock:
                        run.publish(f"data: {error}\n\n")
            finally:
                tracker = tracker_ref()
                if tracker is not None:
                    await tracker._finish_run(run_key, run, outcome)

        run.task = _create_task(_producer())
        my_queue.run_task = run.task
        self._runs[run_key] = run

        def cancelled_before_start(task: asyncio.Task) -> None:
            tracker = tracker_ref()
            if (
                task.cancelled()
                and run.start_time is None
                and tracker is not None
            ):
                asyncio.create_task(
                    tracker._finish_run(
                        run_key,
                        run,
                        RunOutcome(run_id, "cancelled"),
                    )
                )

        run.task.add_done_callback(cancelled_before_start)
        for identity, callback in self._start_listeners.get(
            run_key, {}
        ).items():
            queue: asyncio.Queue = asyncio.Queue()
            queue.put_nowait(RunStarted(run_id))
            for event in run.input_events:
                queue.put_nowait(event)
            run.queues.append(queue)
            run.named_subscribers[identity] = queue
            try:
                callback(queue, run_id)
            except Exception:
                run.queues.remove(queue)
                run.named_subscribers.pop(identity, None)
                logger.exception("Run observer failed to attach: %s", run_id)
        return my_queue, True

    async def _finish_run(
        self,
        run_key: str,
        run: _RunState,
        outcome: RunOutcome,
    ) -> None:
        # Retire live references even for ordinary Chats with no Voice reader.
        # A save flag alone is insufficient: verify the actual stored content.
        view = self.reply_views.get(run_key)
        if view is not None and run.persistence.status == "saved":
            view.saved(run.run_id)
        if (
            view is not None
            and run.persistence.status == "saved"
            and run.owner is not None
        ):
            try:
                chat = await run.owner.chat_manager.get_chat(run_key)
                if chat is not None:
                    replies = await view.read(run.owner.session, chat)
                    conversation = self.conversation_views.get(run_key)
                    if conversation is not None:
                        from .chats.conversation_view import reply_item

                        conversation.observe(
                            reply_item(reply) for reply in replies
                        )
            except Exception:
                logger.warning(
                    "Reply readback failed for %s; retaining live source",
                    run_key,
                    exc_info=True,
                )
        async with self.lock:
            if run.finish_time is not None:
                return
            run.mailbox.close()
            results = self.background_results.get(run_key)
            if results is not None:
                results.finish_run(
                    run.run_id, run.persistence.status, outcome.error
                )
                if run.reply_cycle is not None:
                    run.reply_cycle.settle_background_inputs(
                        results.settled_inputs(run.run_id)
                    )
            if run.reply_cycle is not None:
                run.reply_cycle.finish_run(outcome.status)
            finish_time = datetime.now(timezone.utc)
            final_outcome = replace(
                outcome,
                persistence=run.persistence.status,
            )

        if (
            run.successful
            and outcome.status == "completed"
            and run.on_finished is not None
        ):
            try:
                await run.on_finished(run_key, finish_time)
            except Exception:  # pylint: disable=broad-except
                logger.exception(
                    "run completion callback failed run_key=%s",
                    run_key,
                )

        async with self.lock:
            outcomes = self._outcomes.setdefault(run_key, deque(maxlen=64))
            outcomes.append(final_outcome)
            self._outcomes.move_to_end(run_key)
            while len(self._outcomes) > 256:
                self._outcomes.popitem(last=False)
            run.finish_time = finish_time
            self._global_last_finish_at = finish_time
            run.broadcast(final_outcome)
            run.broadcast(_SENTINEL)
            run.queues.clear()
            run.named_subscribers.clear()
            if self._runs.get(run_key) is run:
                if run.start_time is None:
                    self._runs.pop(run_key)
                else:
                    self._retain_completed_locked(run_key, run)

    async def stream_from_queue(
        self,
        queue: asyncio.Queue,
        run_key: str,
        *,
        cancel_run: bool = False,
        recover_overflow: bool = False,
        lifecycle: bool = False,
    ) -> AsyncGenerator[str, None]:
        """Render SSE data, excluding internal execution outcomes."""
        stream = self.stream_events_from_queue(
            queue,
            run_key,
            cancel_run=cancel_run,
            recover_overflow=recover_overflow,
        )
        try:
            async for event in stream:
                if isinstance(event, str):
                    yield event
                    continue
                if not lifecycle:
                    continue
                if isinstance(event, RunStarted):
                    data = {
                        "type": "run_started",
                        "run_id": event.run_id,
                        "replay": event.replay,
                    }
                elif isinstance(event, RunOutcome):
                    data = {
                        "type": "run_sealed",
                        "run_id": event.run_id,
                        "persistence": event.persistence,
                    }
                else:
                    continue
                yield f"data: {json.dumps(data)}\n\n"
        finally:
            await stream.aclose()

    async def stream_events_from_queue(
        self,
        queue: asyncio.Queue,
        run_key: str,
        *,
        cancel_run: bool = False,
        recover_overflow: bool = False,
    ) -> AsyncGenerator[
        str | RunOutcome | RunStarted | InputStateEvent | ReplyContentEvent,
        None,
    ]:
        """Yield SSE data and its authoritative outcome until the sentinel.

        Always detaches *queue* from *run_key* when this stream ends or is
        closed (including client disconnect), so reconnects do not leak queues.
        Channel queue executions opt into cancelling and joining their exact
        producer; ordinary subscribers leave the run alive on disconnect.
        """

        async def owned_task():
            async with self._lock:
                state = self._runs.get(run_key)
                return (
                    state.task
                    if state is not None and queue in state.queues
                    else None
                )

        producer = None
        try:
            if cancel_run:
                producer = await owned_task()
            while True:
                try:
                    event = await queue.get()
                    if event is _SENTINEL:
                        break
                    if recover_overflow and event == RECONNECT_REQUIRED_SSE:
                        attached = await self.attach_materialized(
                            run_key,
                            expected_task=queue.run_task,
                            lifecycle=queue.lifecycle,
                        )
                        if attached is not None:
                            prefix, replacement = attached
                            if prefix:
                                await self.detach_subscriber(run_key, queue)
                                queue = replacement
                                if isinstance(prefix, ReplayPrefix):
                                    async for item in prefix:
                                        yield item
                                else:
                                    for item in prefix:
                                        yield item
                                yield REPLAY_END_SSE
                                continue
                            await self.detach_subscriber(run_key, replacement)
                    yield event
                except asyncio.CancelledError:
                    if cancel_run:
                        raise
                    break
        finally:
            if cancel_run and asyncio.current_task().cancelling():
                from ..utils.io_utils import run_async_to_completion

                async def stop_and_detach():
                    # Capture may itself have been cancelled waiting on the
                    # lock. The exact subscriber queue excludes later runs
                    # that reuse this key.
                    task = producer or await owned_task()
                    if task is not None:
                        if not task.done() and not task.cancelling():
                            task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    await self.detach_subscriber(run_key, queue)

                await run_async_to_completion(stop_and_detach())
            else:
                await self.detach_subscriber(run_key, queue)
