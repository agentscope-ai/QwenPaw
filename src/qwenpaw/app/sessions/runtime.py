# -*- coding: utf-8 -*-
"""Process-local ownership of one chat and one execution at a time."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from contextlib import aclosing
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable
from uuid import uuid4

from ...security.tool_guard.execution_level import ToolExecutionLevel
from ...tool_calls._hint import BackgroundToolResults
from ...runtime.session_input import InputReceipt, SessionInput, reply_scope
from ..replay_persistence import replay_receipt
from .events import RunEventStream

if TYPE_CHECKING:
    from ...schemas import AgentRequest

logger = logging.getLogger(__name__)
current_run = ContextVar("qwenpaw_session_run", default=None)


@dataclass
class RunRequest:
    """Host-owned execution resources captured at admission."""

    payload: Any
    stream: Callable[[Any], AsyncIterator[Any]] | None
    owner: object | None = None
    channel_id: str | None = None
    finished: Callable[[str, datetime], Awaitable[Any]] | None = None
    handoff_safe: bool = False
    envelope: SessionInput | None = None
    receipt: InputReceipt | None = None
    steering: bool = False
    reauthorize: Callable[[], Awaitable[bool]] | None = None
    discard: Callable[[str], Awaitable[None]] | None = None
    send_now_ready: asyncio.Future[bool] | None = None
    release_channel_slots: Callable[[], None] | None = None
    replayable: bool = True

    @property
    def approval_override(self) -> ToolExecutionLevel | None:
        context = getattr(self.payload, "request_context", None) or {}
        value = context.get("approval_level")
        return ToolExecutionLevel.from_config(value) if value else None

    def leave_backlog(self):
        if self.release_channel_slots is not None:
            self.release_channel_slots()
            self.release_channel_slots = None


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
    inbox: Any = None
    pause_followups: bool = False
    stopping: bool = False
    error: BaseException | None = None
    outcome: str | None = None
    entered: bool = False
    used_route: bool = False
    next_console_input: RunRequest | None = None
    background_results: BackgroundToolResults = field(
        default_factory=BackgroundToolResults,
    )

    def __post_init__(self):
        if self.request.steering:
            from ...runtime.steer import RunInbox

            self.inbox = RunInbox()
            self.request.payload._run_inbox = self.inbox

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
                request.send_now_ready is not None
                and not await asyncio.shield(request.send_now_ready)
            ):
                request.receipt.reason = "previous_stop_failed"
                return outcome
            if (
                delayed
                and request.reauthorize
                and not await request.reauthorize()
            ):
                request.receipt.reason = "authorization_changed"
                return outcome
            self.used_route = True
            async with aclosing(request.stream(request.payload)) as stream:
                async for event in stream:
                    if isinstance(event, str) and self.events.reader is None:
                        self.events.publish(event)
                    else:
                        await self.events.publish_native(event)
            outcome = self.events.outcome or "failed"
            if outcome == "completed" and request.finished:
                try:
                    await request.finished(chat_id, datetime.now(timezone.utc))
                except Exception:
                    logger.exception("Chat finish timestamp update failed")
        except asyncio.CancelledError as exc:
            self.error = exc
            outcome = "cancelled"
        except Exception as exc:
            self.error = exc
            logger.exception("Chat execution failed")
            self.events.publish('data: {"error": "internal server error"}\n\n')
        finally:
            current_run.reset(token)
        return outcome

    def close(self, outcome):
        self.outcome = outcome
        self.background_results.finish_run(self.run_id, outcome)
        if self.inbox:
            self.inbox.release()
            self.request.payload._run_inbox = None
        if self.request.receipt:
            self.request.receipt.status = outcome
        if (
            outcome == "cancelled"
            and self.request.channel_id == "console"
            and self.events.outcome is None
        ):
            self.events.publish(
                'data: {"object":"response","status":"cancelled"}\n\n',
            )
        self.events.close()

    def cancel(self, reason: str) -> None:
        """Request cancellation while letting a reserved run reach cleanup."""
        self.stopping = True
        if (
            self.entered or self.request.stream is None
        ) and not self.task.cancelling():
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

    # Hosts may opt into a per-session pending input limit.
    max_pending: int | None = None

    def __init__(self, chat_id, archive_receipt):
        self.chat_id = chat_id
        self.background_results = BackgroundToolResults()
        self._archive_receipt = archive_receipt
        self.active: AgentRun | None = None
        self.pending: deque[RunRequest] = deque()
        self.paused: deque[PausedConsoleInput] = deque()
        self.idle = asyncio.get_running_loop().create_future()

    @property
    def can_retire(self):
        return self.active is None and not (
            self.paused or self.background_results
        )

    def admit(self, work, start_only):
        envelope, receipt = work.envelope, work.receipt
        run = self.active
        if envelope.expected_run_id and (
            run is None or run.run_id != envelope.expected_run_id
        ):
            return "stale_run"
        if run is None:
            if envelope.intent == "steer":
                return "no_active_run"
            receipt.disposition = "started"
            return None
        if start_only or run.request.owner is not work.owner or run.stopping:
            return "busy"
        current = run.request.envelope
        if run.inbox:
            self._release_consumed_inputs()
        limit = self.max_pending
        if limit is not None:
            waiting = sum(
                item.receipt.awaiting_execution for item in self.pending
            )
            if waiting + len(self.paused) >= limit:
                return "inbox_full"
        same_principal = (
            current is not None
            and bool(envelope.source.actor)
            and envelope.source.actor == current.source.actor
            and envelope.source.account == current.source.account
            and envelope.source.conversation == current.source.conversation
            and envelope.source.channel == current.source.channel
            and envelope.source.generation == current.source.generation
        )
        if (
            envelope.intent != "follow_up"
            and envelope.submitted_during_run_id in (None, run.run_id)
            and same_principal
            # Turn-only inputs inherit the target run's policy. Requests that
            # can execute independently bring their own approval override.
            and (
                work.stream is None
                or work.approval_override == run.request.approval_override
            )
            and reply_scope(envelope.route.fields)
            == reply_scope(current.route.fields)
            and run.inbox
            and not run.inbox.closed
        ):
            try:
                run.inbox.offer(
                    envelope,
                    receipt,
                    run.run_id,
                    work.leave_backlog,
                )
            except ValueError as exc:
                if envelope.requires_active_run:
                    return str(exc)
            else:
                receipt.disposition = "steer_accepted"
                receipt.run_id = run.run_id
        if receipt.disposition != "steer_accepted":
            if envelope.requires_active_run:
                return "run_not_accepting_steering"
            receipt.disposition = "followup_queued"
        self.pending.append(work)
        return None

    def _release_consumed_inputs(self):
        """Reclaim settled steering inputs that have no native reply to close."""
        waiting = deque()
        for entry in self.pending:
            if entry.discard or entry.receipt.awaiting_execution:
                waiting.append(entry)
            else:
                self._release_pending(entry)
        self.pending = waiting

    def _release_pending(self, work):
        work.leave_backlog()
        self._archive_receipt(work.envelope)

    def withdraw_console_input(self, receipt, discard=False):
        """Release a buffered Console input before its execution claims it."""
        if receipt.status == "paused":
            item = self.find_paused_console_input(receipt)
            if item is None:
                return False
            self.paused.remove(item)
        else:
            item = self.take_pending_console_input(receipt)
            if item is None:
                return False
        receipt.status = "deleted" if discard else "withdrawn"
        self._archive_receipt(item.envelope)
        return True

    def park_console_input(self, work: RunRequest):
        """Keep an admitted input editable until the user resumes it."""
        assert work.envelope is not None and work.receipt is not None
        work.receipt.status = "paused"
        self.paused.append(
            PausedConsoleInput(work.payload, work.envelope, work.receipt),
        )

    def pause_console_queue(self):
        """Park unclaimed Console follow-ups without interrupting the reply."""
        inbox = self.active.inbox if self.active else None
        waiting = deque()
        for work in self.pending:
            envelope, receipt = work.envelope, work.receipt
            if (
                work.channel_id == "console"
                and envelope.source.channel == "console"
                and not envelope.requires_active_run
                and receipt.status == "pending"
            ):
                if inbox:
                    inbox.withdraw_offer(receipt)
                self.park_console_input(work)
            else:
                waiting.append(work)
        self.pending = waiting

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

    def take_pending_console_input(
        self,
        receipt: InputReceipt,
        owner=None,
    ) -> RunRequest | None:
        """Remove an unclaimed input and revoke its offer to the active run."""
        if receipt.status != "pending":
            return None
        for index, work in enumerate(self.pending):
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
        if run.inbox:
            run.inbox.release()
        if run.pause_followups and (run.stopping or outcome == "cancelled"):
            self.pause_console_queue()
        waiting = deque()
        discarded = []
        for work in self.pending:
            receipt = work.receipt
            if receipt.status == "pending":
                if run.stopping or outcome == "cancelled":
                    receipt.status = "cancelled"
                    receipt.reason = "preceding_run_stopped"
                elif work.envelope.requires_active_run:
                    receipt.status = "unconsumed"
                else:
                    waiting.append(work)
                    continue
            self._release_pending(work)
            if work.discard:
                discarded.append(
                    (
                        work,
                        "completed"
                        if receipt.status == "applied"
                        else "cancelled",
                    ),
                )
        self.pending = waiting
        return discarded
