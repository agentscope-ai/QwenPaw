# -*- coding: utf-8 -*-
"""Process-local ownership of one chat and one execution at a time."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import deque
from collections.abc import Mapping
from contextlib import aclosing
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from time import monotonic_ns, time
from typing import Any, AsyncIterator, Awaitable, Callable
from uuid import uuid4

from ...exceptions import ReplyDeliveryError
from ...runtime.session_input import (
    ExternalNotice,
    InputReceipt,
    InputSource,
    SessionInput,
    UserInput,
)
from ...runtime.steer import RunInbox
from ...runtime.turn_context import turn_usage_for
from ...schemas import AgentRequest
from ...security.tool_guard.execution_level import ToolExecutionLevel
from ...tool_calls._hint import BackgroundToolResults
from ..replay_persistence import replay_receipt
from .events import RunEventStream

logger = logging.getLogger(__name__)
current_run = ContextVar("qwenpaw_session_run", default=None)
# Tool calls may outlive their writer. Keep only a weak handle to its owner.
tool_run: ContextVar[Callable[[], AgentRun | None] | None] = ContextVar(
    "qwenpaw_tool_run",
    default=None,
)


def current_tool_run() -> AgentRun | None:
    owner = tool_run.get()
    return owner() if owner else None


def require_tool_run() -> AgentRun:
    """Check the foreground tool identity against the still-active run."""
    from ...tool_calls import get_call_context

    run = current_tool_run()
    call = get_call_context()
    if not run or run.stopping or not call or call.is_cancelled:
        raise ValueError("A live host conversation is required")
    work = run.request
    if (
        not work.envelope
        or not work.payload
        or (call.run_id, call.agent_id, call.session_id)
        != (run.run_id, work.owner.agent_id, work.payload.session_id)
        or work.owner.sessions.active_run(work.envelope.session_id) is not run
    ):
        raise ValueError("A live host conversation is required")
    return run


def foreground_tool_cancellation(services, workspace, session_id):
    """Bind foreground tool cleanup to the execution's agent and session."""
    coordinator = getattr(services, "tool_coordinator", None)
    if coordinator is not None:
        return partial(
            coordinator.cancel_running_for_session,
            session_id,
            agent_id=workspace.agent_id,
        )
    return None


def response_outcome(object_type, status, error):
    """Classify terminal responses and stream errors."""
    if error:
        return "failed"
    if object_type == "response" and status in (
        "completed",
        "failed",
        "cancelled",
    ):
        return status
    return None


def stream_outcome(event):
    """Apply the same terminal rules to native events and decoded wire events."""
    read = event.get if isinstance(event, Mapping) else partial(getattr, event)
    return response_outcome(
        read("object", None),
        read("status", None),
        read("error", None),
    )


@dataclass
class InputCharge:
    """A producer's payload reservation and its shorter-lived waiting slot."""

    size: int
    refund: Callable[[int], None]
    release_slot: Callable[[], None] | None = None

    def leave_backlog(self):
        if self.release_slot is not None:
            release, self.release_slot = self.release_slot, None
            release()

    def release(self):
        self.leave_backlog()
        self.refund(self.size)


class InputBudget:
    """Charge before scheduling, including callbacks arriving from SDK threads."""

    def __init__(self, limit, max_bytes):
        self.limit = limit
        self.max_bytes = max_bytes
        self.count = self.used = 0
        self._lock = threading.Lock()

    def reserve(self, size):
        with self._lock:
            if self.count >= self.limit or self.used + size > self.max_bytes:
                return None
            self.count += 1
            self.used += size
        return InputCharge(size, self.release)

    def release(self, size):
        with self._lock:
            self.count -= 1
            self.used -= size


@dataclass
class RunRequest:
    """Host-owned execution resources captured at admission."""

    payload: Any
    stream: Callable[[Any], AsyncIterator[Any]] | None
    owner: object
    channel_id: str | None = None
    finished: Callable[[str, datetime], Awaitable[Any]] | None = None
    handoff_safe: bool = False
    envelope: SessionInput | None = None
    receipt: InputReceipt | None = None
    steering: bool = False
    cancel_if_returned: bool = False
    reauthorize: Callable[[], Awaitable[bool]] | None = None
    # A durable sender owns retries. Wake it synchronously on settlement.
    on_settled: Callable[[InputReceipt], None] | None = None
    discard: Callable[
        [str, InputReceipt | None],
        Awaitable[None],
    ] | None = None
    cancel_tools: Callable[..., Awaitable[int]] | None = None
    reserve_input: Callable[
        [Any, list[InputCharge]],
        tuple[InputCharge | None, str | None],
    ] | None = None
    input_charge: InputCharge | None = field(default=None, init=False)
    replayable: bool = True
    # A host-bound session owner for work that has no authored input.
    stop_user: str | None = None
    # App tasks can receive data without opening an authored control surface.
    notices_only: bool = False
    # Additional principal permitted to steer this exact execution only.
    controller: InputSource | None = None
    # Inherit the trigger path from the delegating run.
    trigger_path: tuple[str, ...] = ()
    caller: Callable[[], AgentRun | None] | None = None
    preemptible: bool = False

    @property
    def is_conversation(self) -> bool:
        """Include event wakeups in their original Console chat."""
        context = getattr(self.payload, "request_context", None) or {}
        return bool(
            self.channel_id == "console"
            and self.envelope
            and self.payload
            and not self.caller
            and not self.controller
            and not context.get("_background_task_id")
            and context.get("source") != "task_notification",
        )

    @property
    def passive(self) -> bool:
        return self.envelope is not None and isinstance(
            self.envelope.payload,
            ExternalNotice,
        )

    @property
    def approval_override(self) -> ToolExecutionLevel | None:
        context = getattr(self.payload, "request_context", None) or {}
        value = context.get("approval_level")
        return ToolExecutionLevel.from_config(value) if value else None

    def accepts_control_from(self, work):
        """Control of an existing turn must keep its approval policy."""
        return self.same_principal(work) and (
            self.envelope is None
            or work.stream is None
            or self.approval_override == work.approval_override
        )

    def same_principal(self, work):
        """Match the session owner, authenticated author and reply route."""
        original = self.envelope
        incoming = work.envelope
        if (
            self.owner is not work.owner
            or not incoming.source.actor
            or not isinstance(incoming.payload, UserInput)
        ):
            return False
        source = incoming.source
        stop = incoming.intent == "stop"
        if original is None:
            return (
                stop
                and self.stop_user is not None
                and self.channel_id == source.channel
                and not incoming.route.shares_session_between_senders
                and self.stop_user == source.session_user
                and self.stop_user in (source.actor, source.sender)
            )
        same_conversation = original.source.conversation == source.conversation
        if (
            self.controller is not None
            and incoming.intent == "steer"
            and incoming.expected_run_id
            and work.stream is None
            and work.reauthorize is not None
            and same_conversation
            and self.controller.channel_principal == source.channel_principal
        ):
            return True
        return (
            isinstance(original.payload, UserInput)
            and original.source.channel_principal == source.channel_principal
            and (
                # A targeted cross-chat Stop retains the origin's reply route.
                (stop and not same_conversation)
                or (
                    same_conversation
                    and original.route.scope == incoming.route.scope
                )
            )
        )

    @property
    def is_console_input(self) -> bool:
        return (
            self.channel_id == "console"
            and self.envelope.source.channel == "console"
            and isinstance(self.envelope.payload, UserInput)
        )

    @property
    def is_waiting_console_input(self) -> bool:
        """Editable Console work excludes claimed, turn-bound and passive inputs."""
        return (
            self.is_console_input
            and not self.cancel_if_returned
            and not self.envelope.requires_active_run
            and self.receipt.status == "pending"
            and self.receipt.disposition != "interrupt_accepted"
        )

    def cancel_input(self):
        self.receipt.status = (
            "deleted" if self.is_console_input else "cancelled"
        )

    def reserve(self, waiting):
        """Reserve synchronously after deduplication, before publishing ownership."""
        if self.reserve_input is None:
            return None
        charges = [
            item.input_charge
            for item in waiting
            if item.input_charge and item.passive == self.passive
        ]
        self.input_charge, reason = self.reserve_input(
            self.envelope if self.passive else self.payload,
            charges,
        )
        return reason

    def release_input(self):
        if self.input_charge:
            self.input_charge.release()
            self.input_charge = None

    def leave_backlog(self):
        if self.input_charge:
            self.input_charge.leave_backlog()


@dataclass(frozen=True)
class PausedConsoleInput:
    """A waiting input retained by its chat across workspace replacements."""

    payload: AgentRequest
    envelope: SessionInput
    receipt: InputReceipt


@dataclass
class AgentRun:
    request: RunRequest
    events: RunEventStream
    run_id: str = field(default_factory=lambda: uuid4().hex)
    task: asyncio.Future | None = None
    inbox: RunInbox | None = field(default=None, init=False)
    # A replacement workspace can retain paused Console inputs even when
    # the retiring owner must not launch any more work.
    continue_followups: bool = False
    pause_console: bool = False
    stopping: bool = False
    error: BaseException | None = None
    outcome: str | None = None
    entered: bool = False
    used_route: bool = False
    successor: RunRequest | None = None
    predecessor_id: str | None = None
    predecessor_start: int | None = None
    started_at: int = field(default_factory=monotonic_ns, init=False)
    # Compare journal timestamps against this run, including after a restart.
    created_at: float = field(default_factory=time, init=False)
    tool_cleanup: asyncio.Task | None = None
    settling: bool = False
    preempted: bool = False
    background_results: BackgroundToolResults = field(
        default_factory=BackgroundToolResults,
    )
    # Explicit reads replace automatic reports only once saved in context.
    task_reads: dict[str, list[str]] = field(default_factory=dict)

    def __post_init__(self):
        if self.request.steering or self.request.notices_only:
            self.inbox = RunInbox()
            self.request.payload._run_inbox = self.inbox

    def tool_features(self):
        """Session capabilities offered only during this run."""
        features = set()
        if self.stopping:
            return features
        if self.request.is_conversation:
            features.add("session.subscriptions")
        return features

    def observe_response(self, event):
        """Record a terminal response and return its outcome, ignoring progress."""
        outcome = stream_outcome(event)
        if outcome is not None:
            self.outcome = outcome
        return outcome

    def record_delivery_error(self, error):
        """Report this run's first native send failure independently of execution."""
        if self.error is None:
            if not isinstance(error, ReplyDeliveryError):
                failure = ReplyDeliveryError("Native reply delivery failed")
                failure.__cause__ = error
                error = failure
            self.error = error
            self.events.publish('data: {"type":"delivery_error"}\n\n')

    def target_at(self, received_at):
        """Only the handover directly following arrival may absorb a late Send Now."""
        if self.started_at <= received_at:
            return self.run_id
        if (
            self.predecessor_start is not None
            and self.predecessor_start <= received_at
        ):
            return self.predecessor_id
        return None

    def can_join_handoff(self, target_id: str | None) -> bool:
        """Keep consecutive selections together until the first can be saved."""
        if self.stopping or not target_id:
            return False
        if target_id == self.predecessor_id:
            return True
        return (
            target_id == self.run_id
            and self.inbox is not None
            and self.inbox.starting_selection
        )

    @property
    def accepts_control_during_stop(self) -> bool:
        return self.continue_followups and not self.pause_console

    def begin_stop(self):
        """Stopping one task preserves independent work unless the queue is closed."""
        if not self.stopping:
            self.continue_followups = True
            self.stopping = True

    def stop_work(self, reason):
        self.begin_stop()
        return self.stop(reason)

    def stop(self, reason, cancel_tools=None):
        """Close output immediately and supervise one foreground cleanup for this run."""
        cancel_tools = self.request.cancel_tools or cancel_tools
        if self.tool_cleanup is None and cancel_tools is not None:
            self.tool_cleanup = asyncio.create_task(
                cancel_tools(reason=reason, run_id=self.run_id),
            )
        self.cancel(reason.value)
        return self.tool_cleanup

    def offer_input(self, work):
        """Offer a distinct authored input without transferring its reply route."""
        if (
            not self.request.steering
            or self.inbox is None
            or self.inbox.closed
        ):
            return "run_not_accepting_steering"
        try:
            self.inbox.offer(
                work.envelope,
                work.receipt,
                self.run_id,
                work.leave_backlog,
                authorize=work.reauthorize,
            )
        except ValueError as exc:
            return str(exc)
        work.receipt.disposition = "steer_accepted"
        work.receipt.run_id = self.run_id
        return None

    def offer_notice(self, work):
        """Only a live inbox in the owning workspace can receive context."""
        if (
            self.stopping
            or not self.inbox
            or self.inbox.closed
            or self.request.owner is not work.owner
            or self.request.envelope is None
        ):
            return False
        self.inbox.offer_notice(
            work.envelope,
            work.receipt,
            self.run_id,
            work.reauthorize,
        )
        return True

    async def execute(self, chat_id, delayed):
        request = self.request
        replay_receipt.set(None)
        self.entered = True
        outcome = "failed"
        token = current_run.set(self)
        try:
            if self.stopping:
                return "cancelled"
            if (
                delayed
                and request.reauthorize
                and not await request.reauthorize()
            ):
                request.receipt.reason = "authorization_changed"
                return outcome
            self.used_route = True
            with turn_usage_for(
                request.payload if request.payload is not None else request,
            ):
                async with aclosing(request.stream(request.payload)) as stream:
                    async for event in stream:
                        if (
                            isinstance(event, str)
                            and self.events.reader is None
                        ):
                            self.events.publish(event)
                        else:
                            self.observe_response(event)
                            await self.events.publish_native(event)
            outcome = self.outcome or "failed"
        except asyncio.CancelledError as exc:
            self.error = exc
            outcome = (self.outcome if self.stopping else None) or "cancelled"
        except ReplyDeliveryError as exc:
            self.record_delivery_error(exc)
            outcome = self.outcome or "failed"
            logger.warning(
                "Chat output delivery failed (%s)",
                type(exc).__name__,
            )
        except Exception as exc:
            self.error = exc
            logger.exception("Chat execution failed")
            self.events.publish('data: {"error": "internal server error"}\n\n')
        finally:
            current_run.reset(token)
        if outcome == "completed" and request.finished:
            try:
                await request.finished(chat_id, datetime.now(timezone.utc))
            except Exception:
                logger.exception("Chat finish timestamp update failed")
        return outcome

    def close(self, outcome):
        terminal_seen = self.outcome is not None
        self.outcome = outcome
        self.request.release_input()
        self.background_results.finish_run(self.run_id, outcome)
        if self.inbox:
            if not self.inbox.closed:
                self.inbox.release()
            self.request.payload._run_inbox = None
        if self.request.receipt:
            self.request.receipt.status = outcome
        if (
            outcome == "cancelled"
            and self.request.channel_id == "console"
            and not terminal_seen
        ):
            self.events.publish(
                'data: {"object":"response","status":"cancelled",'
                '"metadata":{"cancel_reason":"send_now"}}\n\n'
                if self.successor
                else 'data: {"object":"response","status":"cancelled"}\n\n',
            )
        self.events.close()

    def cancel(self, reason: str) -> None:
        """Request cancellation while letting a reserved run reach cleanup."""
        self.stopping = True
        if (
            (self.entered or self.request.stream is None)
            and not self.settling
            and not self.task.cancelling()
        ):
            self.task.cancel(reason)

    async def wait(self) -> None:
        """Join execution and any cleanup without giving the waiter custody."""
        while True:
            task = self.task
            if task is None:
                return
            await asyncio.gather(asyncio.shield(task), return_exceptions=True)
            if self.task is task:
                return


class SessionRuntime:
    """Serialize admission and ownership transfers on the agent's event loop."""

    # Per chat, allow several full native ingress batches while bounding retained work.
    max_pending = 4096

    def __init__(self, chat_id, archive_receipt, release_idle):
        self.chat_id = chat_id
        self.background_results = BackgroundToolResults(
            lambda: release_idle(chat_id),
        )
        self._archive_receipt = archive_receipt
        self.active: AgentRun | None = None
        self.pending: deque[RunRequest] = deque()
        self.paused: deque[PausedConsoleInput] = deque()
        self.idle = asyncio.get_running_loop().create_future()

    @property
    def can_retire(self):
        return self.active is None and not (
            self.pending or self.paused or self.background_results
        )

    def waiting_requests(self):
        """A reserved successor still owns waiting resources until launch."""
        if self.active and self.active.successor:
            yield self.active.successor
        yield from self.pending

    def admit(self, work, start_only):
        envelope, receipt = work.envelope, work.receipt
        run = self.active
        if envelope.intent in ("stop", "interrupt") and not isinstance(
            envelope.payload,
            UserInput,
        ):
            return "run_control_denied"
        if envelope.expected_run_id and (
            run is None or run.run_id != envelope.expected_run_id
        ):
            return "stale_run"
        if run is None and envelope.requires_active_run:
            return "no_active_run"
        if envelope.intent == "stop":
            if (
                not envelope.expected_run_id
                or not run.request.accepts_control_from(work)
            ):
                return "run_control_denied"
            if run.stopping:
                return "run_already_stopping"
            receipt.disposition = "stopped"
            receipt.run_id = run.run_id
            return None
        if run is None and not work.passive:
            receipt.disposition = "started"
            return None
        if run and start_only:
            return "busy"
        if run and not work.passive:
            if run.request.owner is not work.owner:
                return "busy"
            if run.stopping and run.successor is None:
                if not run.continue_followups:
                    return "busy"
                if run.pause_console and (
                    work.channel_id == "console"
                    or envelope.intent != "follow_up"
                ):
                    return "busy"
        compatible = run is not None and run.request.accepts_control_from(work)
        if envelope.intent == "interrupt":
            target = envelope.submitted_during_run_id
            if run.can_join_handoff(target):
                if not compatible:
                    return "stale_run"
                if len(self.pending) + len(self.paused) >= self.max_pending:
                    return "inbox_full"
                self.join_handoff(work)
                return None
            if target and target != run.run_id:
                return "stale_run"
            successor = run.successor
            if compatible and (
                not run.stopping
                or (successor is None and run.accepts_control_during_stop)
                or (
                    successor is not None
                    and successor.accepts_control_from(work)
                )
            ):
                if (
                    successor
                    and len(self.pending) + len(self.paused)
                    >= self.max_pending
                ):
                    return "inbox_full"
                receipt.disposition = "interrupt_accepted"
                return None
            if envelope.requires_active_run:
                return "run_not_accepting_interrupt"
        if len(self.pending) + len(self.paused) >= self.max_pending:
            return "inbox_full"
        if work.passive:
            if work.reauthorize is None:
                return "unauthorized_source"
            offered = run and run.offer_notice(work)
            if not offered and envelope.requires_active_run:
                return "run_not_accepting_steering"
            receipt.disposition = "accepted_pending"
            self.pending.append(work)
            return None
        if (
            envelope.intent in ("auto", "steer")
            and not run.stopping
            and envelope.submitted_during_run_id in (None, run.run_id)
            and compatible
        ):
            reason = run.offer_input(work)
            if reason and envelope.requires_active_run:
                return reason
        if receipt.disposition != "steer_accepted":
            if envelope.requires_active_run:
                return "run_not_accepting_steering"
            receipt.disposition = "followup_queued"
        self.pending.append(work)
        return None

    def reserve_next(self, work):
        """Preserve send order while the old execution drains its resources."""
        work.receipt.disposition = "interrupt_accepted"
        work.receipt.run_id = None
        if self.active.successor is not None:
            self._queue_selection(work)
            return
        if work.envelope.requires_active_run:
            # Send now takes responsibility for executing this input independently.
            work.envelope = work.envelope.model_copy(
                update={"intent": "auto", "expected_run_id": None},
            )
        self.active.successor = work
        work.receipt.status = "claimed"

    def _queue_selection(self, work):
        # A selection keeps its priority even if the run cannot steer and
        # its receipt changes to followup_queued.
        work.envelope = work.envelope.model_copy(
            update={"intent": "interrupt", "expected_run_id": None},
        )
        work.receipt.status = "pending"
        index = 0
        for entry in self.pending:
            if entry.envelope.intent != "interrupt":
                break
            index += 1
        self.pending.insert(index, work)

    def join_handoff(self, work):
        """Offer another selection without cancelling the new run's initial input."""
        self._queue_selection(work)
        self._offer_selected(self.active, work)

    @staticmethod
    def _offer_selected(run, work):
        if not run.request.accepts_control_from(work) or run.offer_input(work):
            work.receipt.disposition = "followup_queued"
            work.receipt.run_id = None

    def offer_waiting_inputs(self, run):
        for work in self.pending:
            if work.receipt.status != "pending":
                continue
            if work.passive:
                run.offer_notice(work)
            elif work.receipt.disposition == "interrupt_accepted":
                # An incompatible policy or backend needs an independent turn.
                self._offer_selected(run, work)

    def numbered_inputs(self, caller):
        """Project only ordinary, unclaimed inputs in the caller's reply scope."""
        return [
            work
            for work in self.pending
            if work.receipt.queue_number is not None
            and work.receipt.disposition == "followup_queued"
            and work.receipt.status == "pending"
            and work.channel_id == caller.channel_id
            and work.accepts_control_from(caller)
        ]

    def cancel_inputs(self, selected, stop_caller=None):
        """Revoke ownership before any route or tool cleanup can yield."""
        run = self.active
        if stop_caller and run:
            reserved = run.successor
            if reserved and reserved.accepts_control_from(stop_caller):
                selected.append(reserved)
            selected.extend(
                work
                for work in self.pending
                if work.receipt.disposition
                in ("interrupt_accepted", "steer_accepted")
                and work.receipt.status in ("pending", "claimed")
                and work.accepts_control_from(stop_caller)
            )
        for work in selected:
            if run and run.successor is work:
                run.successor = None
                self.pending.appendleft(work)
            if (
                work.receipt.status == "claimed"
                and work.receipt.disposition == "steer_accepted"
            ):
                # The SDK may still commit this claim. Cancel only a returned offer.
                work.cancel_if_returned = True
                continue
            if run and run.inbox:
                run.inbox.withdraw_offer(work.receipt)
            work.cancel_input()
        return self.take_settled_inputs()

    def take_settled_inputs(self):
        """Return consumed inputs whose native routes can now be closed."""
        settled = []
        waiting = deque()
        for entry in self.pending:
            if entry.receipt.awaiting_execution:
                waiting.append(entry)
            else:
                self._release_pending(entry)
                if entry.discard:
                    settled.append(
                        (
                            entry,
                            "completed"
                            if entry.receipt.status == "applied"
                            else "cancelled",
                        ),
                    )
        self.pending = waiting
        return settled

    def _release_pending(self, work):
        work.leave_backlog()
        if not work.discard:
            work.release_input()
        self._archive_receipt(work.envelope, work.on_settled)

    def pending_agent_input(
        self,
        task_id: str | None = None,
    ) -> InputReceipt | None:
        """Observe the next peer input or the latest input from one task."""
        items = reversed(self.pending) if task_id is not None else self.pending
        for work in items:
            if work.receipt.status != "pending":
                continue
            source = work.envelope.source
            if task_id is not None:
                if source.channel != "agent" or source.account != task_id:
                    continue
            elif source.channel != "agent" and not (
                source.channel == "subscription"
                and source.actor == "system:jobs"
            ):
                continue
            if work.passive or work.receipt.disposition == "followup_queued":
                return work.receipt
        return None

    def has_user_follow_up(self) -> bool:
        """Yield automatic continuations only to independently queued user work."""
        return any(
            work.receipt.disposition == "followup_queued"
            and work.receipt.status == "pending"
            and isinstance(work.envelope.payload, UserInput)
            for work in self.pending
        )

    def take_next_run(self):
        """Leave passive context with the session until another input wakes it."""
        for index, work in enumerate(self.pending):
            if not work.passive:
                del self.pending[index]
                return work
        return None

    def cancel_pending(self, work: RunRequest) -> bool:
        """Withdraw an unclaimed follow-up using the original submission."""
        for index, waiting in enumerate(self.pending):
            if (
                waiting is work
                and work.receipt.disposition == "followup_queued"
            ):
                del self.pending[index]
                work.receipt.status = "cancelled"
                self._release_pending(work)
                return True
        return False

    def discard_notices(self, owner=None, producer=None, receipt=None):
        waiting = deque()
        for work in self.pending:
            if (
                (work.passive if receipt is None else receipt is work.receipt)
                and (owner is None or work.owner is owner)
                and (
                    producer is None
                    or work.envelope.source.channel_principal == producer
                )
            ):
                if self.active and self.active.inbox:
                    self.active.inbox.withdraw_offer(work.receipt)
                if work.receipt.awaiting_execution:
                    work.receipt.status = "cancelled"
                    work.receipt.reason = (
                        "producer_released"
                        if producer
                        else "workspace_released"
                        if owner
                        else "session_deleted"
                    )
                self._release_pending(work)
            else:
                waiting.append(work)
        self.pending = waiting

    def withdraw_console_input(self, receipt, discard=False):
        """Release a buffered Console input before its execution claims it."""
        if receipt.status == "paused":
            item = self.find_paused_console_input(receipt)
            if item is None:
                return False
            self.paused.remove(item)
        else:
            item = self.take_pending_input(receipt)
            if item is None:
                return False
        receipt.status = "deleted" if discard else "withdrawn"
        self._archive_receipt(item.envelope)
        return True

    def park_console_input(self, work: RunRequest):
        """Keep an admitted input editable until the user resumes it."""
        assert work.envelope is not None and work.receipt is not None
        work.receipt.status = "paused"
        work.receipt.disposition = "followup_queued"
        work.receipt.run_id = None
        self.paused.append(
            PausedConsoleInput(work.payload, work.envelope, work.receipt),
        )

    def pause_console_queue(self):
        """Park unclaimed Console follow-ups without interrupting the reply."""
        inbox = self.active.inbox if self.active else None
        waiting = deque()
        for work in self.pending:
            if work.is_waiting_console_input:
                if inbox:
                    inbox.withdraw_offer(work.receipt)
                self.park_console_input(work)
            else:
                waiting.append(work)
        self.pending = waiting

    def console_inputs(self):
        """Inbox offers reference the same requests already in pending."""
        waiting = [
            work for work in self.pending if work.is_waiting_console_input
        ]
        return sorted(
            [*waiting, *self.paused],
            key=lambda item: item.receipt.sequence,
        )

    def paused_console_inputs(self) -> list[PausedConsoleInput]:
        # An earlier input may have been resumed, then paused again while the
        # same reply was still running. Preserve its original admission order.
        return sorted(self.paused, key=lambda item: item.receipt.sequence or 0)

    def find_paused_console_input(
        self,
        receipt: InputReceipt,
    ) -> PausedConsoleInput | None:
        return next(
            (item for item in self.paused if item.receipt is receipt),
            None,
        )

    def resume_console_inputs(self, queue):
        for work in queue:
            work.receipt.status = "pending"
            self.pending.append(work)
        self.paused = deque(
            work for work in self.paused if work.receipt.status == "paused"
        )

    def take_pending_input(
        self,
        receipt: InputReceipt,
        owner=None,
    ) -> RunRequest | None:
        """Remove an unclaimed input and revoke its offer to the active run."""
        if receipt.status != "pending":
            return None
        for index, work in enumerate(self.pending):
            if work.receipt.disposition == "interrupt_accepted":
                continue
            if work.receipt is not receipt or (
                owner is not None and work.owner is not owner
            ):
                continue
            inbox = self.active.inbox if self.active else None
            if inbox:
                inbox.withdraw_offer(receipt)
            del self.pending[index]
            return work
        return None

    def reconcile(self, run, outcome):
        """Return resources no longer assigned to an execution."""
        if run.pause_console and run.successor is None:
            self.pause_console_queue()
        for work in self.pending:
            receipt = work.receipt
            if receipt.status != "pending":
                continue
            if work.cancel_if_returned:
                work.cancel_input()
                continue
            if not work.envelope.requires_active_run:
                if work.passive:
                    receipt.run_id = None
                    continue
                if (
                    not run.stopping
                    or run.successor is not None
                    or run.continue_followups
                ):
                    # An unread offer now waits for an independent turn.
                    if receipt.disposition == "steer_accepted":
                        receipt.disposition = "followup_queued"
                        receipt.run_id = None
                    continue
            if run.stopping or outcome == "cancelled":
                receipt.status = "cancelled"
                receipt.reason = "preceding_run_stopped"
            elif work.envelope.requires_active_run:
                receipt.status = "unconsumed"
        return self.take_settled_inputs()
