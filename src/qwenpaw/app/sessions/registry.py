# -*- coding: utf-8 -*-
"""Agent-scoped session directory shared by successive workspace instances."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
from collections import deque
from contextlib import asynccontextmanager, closing, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from typing import NamedTuple
from weakref import WeakValueDictionary

from ...utils.io_utils import run_async_to_completion, run_sync_io
from ...tool_calls._context import CancelReason
from ..._session_request import is_review_request, session_storage_identity
from ...runtime.backends.session import session_harness
from ...runtime.session_input import InputReceipt, InputSource, SessionInput
from .events import DEFAULT_SUBSCRIBER_QUEUE_MAX, RunEventStream
from ...runtime.turn_context import current_turn_usage
from .runtime import AgentRun, RunRequest, SessionRuntime

logger = logging.getLogger(__name__)
_create_task = asyncio.create_task
# Keep Stop decisions after the associated run and session retire.
_RECENT_CONSOLE_STOPS = 4096


async def _release_routes(discarded):
    for work, outcome in discarded:
        try:
            await work.discard(outcome, work.receipt)
        except (Exception, asyncio.CancelledError):
            # The batch is shielded. A cancelled driver must not strand siblings.
            logger.exception("Failed to release unused channel response")
        finally:
            work.release_input()


class RunUnavailableError(ValueError):
    """The caller cannot enter or wait for this conversation."""


class _RetainedReplay(NamedTuple):
    """Keep the output addressable without retaining the task or request."""

    run_id: str
    events: RunEventStream
    timer: asyncio.TimerHandle


def _reserve_queue_numbers(directory, identity, count):
    """Allocate consecutive numbers per chat without retaining chat contents."""
    key = hashlib.sha256(json.dumps(identity).encode()).digest()
    path = Path(directory) / ".queue-sequences.sqlite3"
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS counters "
            "(chat BLOB PRIMARY KEY, last INTEGER NOT NULL)",
        )
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT last FROM counters WHERE chat = ?",
            (key,),
        ).fetchone()
        last = row[0] if row else 0
        if not isinstance(last, int) or last < 0:
            raise ValueError("Invalid queue counter")
        db.execute(
            "INSERT OR REPLACE INTO counters VALUES (?, ?)",
            (key, last + count),
        )
        return last + 1


class SessionRegistry:
    """Keep resident session owners, admission receipts and task snapshots.

    Mutations run synchronously on the owning event loop. Only external work
    (streaming, persistence and joining tasks) yields to another caller.
    """

    def __init__(
        self,
        receipt_limit=4096,
        subscriber_queue_max=DEFAULT_SUBSCRIBER_QUEUE_MAX,
        reconnect_grace_seconds=15.0,
        completed_run_max=16,
    ):
        """Bound subscriber queues, completed replay and admission receipts.

        The receipt limit counts source IDs in settlement order. All IDs for
        one input expire together. A limit of None retains every receipt.
        """
        if receipt_limit is not None and receipt_limit < 0:
            raise ValueError("receipt_limit must be nonnegative")
        if subscriber_queue_max < 2:
            raise ValueError("subscriber queue limit must be at least 2")
        if reconnect_grace_seconds < 0 or completed_run_max < 1:
            raise ValueError("completed replay limits are invalid")
        self._subscriber_queue_max = subscriber_queue_max
        self._reconnect_grace_seconds = reconnect_grace_seconds
        self._completed_run_max = completed_run_max
        self._sessions: dict[str, SessionRuntime] = {}
        self._completed_streams = {}
        self._closing_chats = set()
        self._deletion_epoch = 0
        self.native_fork_lock = asyncio.Lock()
        self._session_tasks = {}
        self._blocked_sessions = set()
        self._stopped_console_runs: dict[tuple[str, str], None] = {}
        self._receipts = {}
        self._settled_batches = deque()
        self._settled_key_count = 0
        self._order = count(1)
        self._number_lock = asyncio.Lock()
        self._writers = WeakValueDictionary()
        self.receipt_limit = receipt_limit
        self._last_start = self._last_finish = None

    @contextmanager
    def session_execution(self, owner: object):
        """Track the workspace before lookup, then bind the actual writer.

        Registration and deletion exclusion are synchronous on this loop.
        Native forks can pass ownership to a shielded task after taking the lock.
        """
        ticket = object()
        self._session_tasks[ticket] = (asyncio.current_task(), owner, None)

        def bind(identity):
            key = session_storage_identity(*identity)
            if key in self._blocked_sessions:
                raise RunUnavailableError("conversation deletion is pending")
            self._session_tasks[ticket] = (asyncio.current_task(), owner, key)

        try:
            yield bind
        finally:
            del self._session_tasks[ticket]

    @asynccontextmanager
    async def stop_session_writers(self, identities):
        """Keep writers excluded until persisted cleanup has finished."""
        identities = {session_storage_identity(*key) for key in identities}
        if identities & self._blocked_sessions:
            raise RunUnavailableError("conversation deletion is pending")
        self._blocked_sessions.update(identities)
        try:
            tasks = {
                task
                for task, _, key in self._session_tasks.values()
                if key in identities
            }
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            yield
        finally:
            self._blocked_sessions.difference_update(identities)

    def state_writer(self, identity):
        """Serialize executions that share the same stored session."""
        key = session_storage_identity(*identity)
        lock = self._writers.get(key)
        if lock is None:
            lock = self._writers[key] = asyncio.Lock()
        return lock

    def is_replying(self, chat):
        """Whether a turn of this chat is running, whoever started it."""
        key = session_storage_identity(
            chat.session_id,
            chat.user_id,
            chat.channel,
        )
        return bool(self.active_run(chat.id)) or any(
            key == bound for _, _, bound in self._session_tasks.values()
        )

    @asynccontextmanager
    async def edit_idle_chat(self, chat, *, or_running=False):
        """Yield whether the chat is idle, holding its writer lock if it is.

        An execution takes that lock before it reads the chat. A run start
        that checks the chat inside this guard is registered before another
        holder resumes, which then finds the chat busy.

        What only the next turn reads may also be edited while one is already
        running, which holds that lock.
        """
        identity = chat.session_id, chat.user_id, chat.channel
        key = session_storage_identity(*identity)

        def closing():
            return (
                chat.id in self._closing_chats or key in self._blocked_sessions
            )

        if closing() or self.is_replying(chat):
            yield or_running and not closing()
            return
        async with self.state_writer(identity):
            yield not (closing() or self.is_replying(chat))

    async def resolve_direct_target(
        self,
        workspace,
        session_id,
        user_id,
        channel,
        wait_ready=None,
    ):
        """Wait for an idle address, preserving any chat found before a wait."""
        chat_id = None
        direct_key = "direct:" + json.dumps([channel, user_id, session_id])
        while True:
            if wait_ready is not None:
                await wait_ready()
            if workspace.chat_manager:
                resolved = await workspace.chat_manager.get_chat_id_by_session(
                    session_id,
                    channel,
                    user_id,
                )
                if chat_id is not None and resolved != chat_id:
                    raise RunUnavailableError("conversation no longer exists")
                chat_id = resolved
            key = chat_id or direct_key
            prior = self.active_run(key)
            if prior is None:
                return key, chat_id
            self.check_wait_target(key)
            await asyncio.wait([prior.task])

    async def stream_direct(
        self,
        workspace,
        request,
        execute,
        wait_ready,
        cancel_tools=None,
        direct_input: SessionInput | None = None,
    ):
        """Stream typed output for a chat or a host-bound direct session."""
        channel = getattr(request, "channel", "") or ""
        if direct_input is None:
            while True:
                key, chat_id = await self.resolve_direct_target(
                    workspace,
                    request.session_id,
                    request.user_id,
                    channel,
                    wait_ready,
                )
                steerable = chat_id is not None and channel == "console"
                if steerable:
                    # A chat a user opened in the Console runs the Harness it
                    # chose. Another run may have started during the lookup.
                    harness = await session_harness(workspace, chat_id)
                    steerable = harness == "qwenpaw"
                if self.active_run(key) is None:
                    break
            if steerable:
                direct_input = SessionInput.from_request(chat_id, request)
        else:
            # The adapter owns this address and rejects overlapping prompts.
            # It has no Console chat or reconnectable Console output.
            key, chat_id = direct_input.session_id, None
            channel = direct_input.source.channel
            if workspace.config.backend != "qwenpaw":
                raise RunUnavailableError("unsupported_backend")
        run = self.start_if_idle(
            key,
            RunRequest(
                request,
                execute,
                workspace,
                channel,
                envelope=direct_input,
                steering=direct_input is not None,
                replayable=chat_id is not None,
                cancel_tools=cancel_tools,
            ),
        )
        if run is None:
            raise RunUnavailableError("conversation already active")
        events = run.events
        reader = events.reader = asyncio.Queue(maxsize=1)
        try:
            while True:
                if not reader.empty():
                    try:
                        yield reader.get_nowait()
                    finally:
                        reader.task_done()
                elif run.task.done():
                    if isinstance(run.error, asyncio.CancelledError):
                        raise run.error
                    if run.task.cancelled():
                        raise asyncio.CancelledError
                    break
                else:
                    events.reader_ready.clear()
                    await events.reader_ready.wait()
        finally:
            # A cancelled runtime may emit its final event during cleanup.
            # Release both pending delivery and future sends before joining it.
            events.reader = None
            if not reader.empty():
                reader.get_nowait()
                reader.task_done()
            if not run.task.done():
                run.stop_work(CancelReason.AGENT)
                await run_async_to_completion(run.wait())
            if isinstance(run.error, Exception):
                raise run.error

    def _new_session(self, chat_id):
        return SessionRuntime(
            chat_id,
            self._archive_receipt,
            self._release_idle,
        )

    def _release_idle(self, chat_id):
        session = self._sessions.get(chat_id)
        if session and session.can_retire:
            del self._sessions[chat_id]

    def active_run(self, key):
        session = self._sessions.get(key)
        return session.active if session else None

    def check_wait_target(self, key):
        """A foreground callback cannot wait for work behind its own turn."""
        run = self.active_run(key)
        turn = current_turn_usage.get()
        if run and (
            run.task is asyncio.current_task()
            or (turn and turn.owner is run.request.payload)
        ):
            raise RunUnavailableError(
                "Cannot wait for the current chat from its own execution. "
                "Use a separate session for dependent work.",
            )

    def console_control_target(self, session_id, run_id, client_id):
        """Resolve an exact delegation, even when multiple callers use the same name."""
        matches = []
        for session in self._active_sessions():
            run = session.active
            envelope = run.request.envelope
            if (
                run.request.channel_id == "console"
                and envelope is not None
                and envelope.source.conversation == session_id
                and (run_id is None or run.run_id == run_id)
                and (client_id is None or envelope.correlation_id == client_id)
            ):
                matches.append(session.chat_id)
        return matches[0] if len(matches) == 1 else None

    def _active_sessions(self):
        return [s for s in self._sessions.values() if s.active is not None]

    def _publish_run(self, session: SessionRuntime, run: AgentRun) -> None:
        """Install the owner and its drain barrier before yielding control."""
        if session.idle.done():
            session.idle = asyncio.get_running_loop().create_future()
        self._forget_replay(session.chat_id)
        session.active = run
        self._sessions[session.chat_id] = session
        self._last_start = datetime.now(timezone.utc)

    def _launch(self, session, work, delayed=False, predecessor=None):
        work.leave_backlog()
        run = AgentRun(
            work,
            RunEventStream(
                self._subscriber_queue_max,
                replayable=work.replayable,
            ),
            predecessor_id=predecessor.run_id if predecessor else None,
            predecessor_start=predecessor.started_at if predecessor else None,
        )

        # Reviews own their offloaded calls. Only ordinary turns may consume
        # unfinished work from another turn in the chat.
        if not is_review_request(work.payload):
            run.background_results = session.background_results

        async def supervise():
            outcome = await run.execute(session.chat_id, delayed)
            await self._settle(session, run, outcome)

        coroutine = supervise()
        try:
            run.task = _create_task(coroutine)
        except BaseException:
            coroutine.close()
            run.close("failed")
            raise
        self._publish_run(session, run)
        if run.inbox:
            run.inbox.has_follow_up = session.has_user_follow_up
            run.inbox.agent_input = session.pending_agent_input
        session.offer_waiting_inputs(run)
        if delayed:
            work.receipt.status = "claimed"
            work.receipt.run_id = run.run_id
            if work.receipt.disposition == "interrupt_accepted":
                if run.inbox:
                    run.inbox.starting_selection = True
                work.receipt.disposition = "started"

        def finished(task):
            # Also runs when cancelled before the coroutine's first turn.
            if session.active is run:
                run.stopping = True
                run.task = asyncio.create_task(
                    self._settle(session, run, "cancelled"),
                )

        run.task.add_done_callback(finished)
        return run

    async def _settle(self, session, run, outcome):
        run.settling = True
        if run.inbox and not run.inbox.closed:
            run.inbox.release()
        discarded = []
        if not run.used_route and run.request.discard:
            discarded.append((run.request, "cancelled"))
        cleanup = None
        while True:
            if run.tool_cleanup is not cleanup:
                cleanup = run.tool_cleanup
                try:
                    await run_async_to_completion(cleanup)
                except (Exception, asyncio.CancelledError):
                    logger.exception("Foreground tools did not stop")
                    run.continue_followups = False
                    for waiting in session.pending:
                        if (
                            not waiting.passive
                            and waiting.receipt.status == "pending"
                        ):
                            waiting.receipt.status = "failed"
                            waiting.receipt.reason = "previous_stop_failed"
                    if run.successor:
                        work = run.successor
                        run.successor = None
                        work.receipt.status = "failed"
                        work.receipt.reason = "previous_stop_failed"
                        session.pending.appendleft(work)
            discarded.extend(session.reconcile(run, outcome))
            if not discarded:
                break

            try:
                await run_async_to_completion(_release_routes(discarded))
            except asyncio.CancelledError:
                run.stopping = True
            discarded.clear()
        if run.stopping:
            outcome = run.outcome or "cancelled"
        run.close(outcome)
        if run.background_results is not session.background_results:
            run.background_results.clear()
        if run.used_route and session.chat_id not in self._closing_chats:
            self._retain_replay(session.chat_id, run)
        if run.request.receipt is not None:
            self._archive_receipt(run.request.envelope, run.request.on_settled)
        work, run.successor = run.successor, None
        predecessor = run if work else None
        if work is None:
            work = session.take_next_run()
        if work is not None:
            try:
                self._launch(
                    session,
                    work,
                    delayed=True,
                    predecessor=predecessor,
                )
                self._last_finish = datetime.now(timezone.utc)
                return
            except Exception:
                logger.exception("Could not launch queued run")
                run.stopping = True
                run.continue_followups = False
                work.receipt.status = "failed"
                work.receipt.reason = "start_failed"
                session.pending.appendleft(work)
                # Keep the old owner until all remaining native routes settle.
                try:
                    await run_async_to_completion(
                        _release_routes(session.reconcile(run, "failed")),
                    )
                except asyncio.CancelledError:
                    pass
        self._retire(session)

    def _retire(self, session):
        session.active = None
        self._last_finish = datetime.now(timezone.utc)
        self._release_idle(session.chat_id)
        session.idle.set_result(None)

    async def _next_queue_number(self, work):
        source = work.envelope.source
        identity = session_storage_identity(
            source.conversation,
            source.session_user,
            source.channel,
        )
        async with self._number_lock:
            return await run_sync_io(
                _reserve_queue_numbers,
                work.owner.workspace_dir,
                identity,
                1,
            )

    async def console_queue_numbers(self, directory, chat, input_ids):
        """Number browser-local items and reuse numbers on live Console receipts."""
        identity = session_storage_identity(
            chat.session_id,
            chat.user_id,
            chat.channel,
        )
        async with self._number_lock:
            # Only live server items own a receipt. A failed item retained
            # in the browser may still share an ID with a terminal receipt.
            waiting = {
                work.receipt.input_id: work.receipt
                for work in self.console_queue(chat)
            }
            numbers = {}
            missing = []
            for input_id in dict.fromkeys(input_ids):
                receipt = waiting.get(input_id)
                if receipt is not None and receipt.queue_number is not None:
                    numbers[input_id] = receipt.queue_number
                else:
                    missing.append(input_id)
            if missing:
                first = await run_sync_io(
                    _reserve_queue_numbers,
                    directory,
                    identity,
                    len(missing),
                )
                for number, input_id in enumerate(missing, first):
                    receipt = waiting.get(input_id)
                    if receipt is not None:
                        if receipt.status not in ("pending", "paused"):
                            continue
                        receipt.queue_number = number
                    numbers[input_id] = number
            return numbers

    async def resolve_destination(self, chat_id, lookup, authorize=None):
        """Discard stale address and permission reads across chat deletion."""
        while chat_id not in self._closing_chats:
            epoch = self._deletion_epoch
            chat = await lookup(chat_id) if lookup else None
            if lookup and chat is None:
                break
            if authorize and (reason := await authorize()):
                return None, reason
            if epoch == self._deletion_epoch:
                if chat_id in self._closing_chats:
                    break
                return chat, None
        return None, "unknown_session"

    async def _admission_error(
        self,
        work: RunRequest,
        start_only,
        resolve_chat,
        authorize,
    ):
        """Complete external reads before the synchronous ownership decision."""
        envelope = work.envelope
        console_input = (
            work.channel_id == envelope.source.channel == "console"
            and (not start_only or envelope.correlation_id is not None)
        )
        store = getattr(work.owner, "transcript_store", None)
        stored = False
        if (
            console_input
            and store is not None
            and self.input_receipt(envelope) is None
        ):
            stored = await run_sync_io(
                store.has_applied_input,
                session_id=work.payload.session_id,
                user_id=work.payload.user_id,
                channel=work.channel_id,
                input_id=envelope.input_id,
            )
        _, reason = await self.resolve_destination(
            envelope.session_id,
            resolve_chat,
            authorize,
        )
        if reason:
            return reason
        # Only a live receipt can verify the full submission, including
        # approval and intent. A transcript alone proves the ID was used.
        if stored and self.input_receipt(envelope) is None:
            return "idempotency_conflict"
        return None

    async def admit(
        self,
        work: RunRequest,
        subscribe=False,
        start_only=False,
        resolve_chat=None,
        authorize=None,
        numbered=False,
    ):
        """Admit once. Producers can request short numbers for waiting inputs."""
        envelope = work.envelope
        number = None
        while True:
            reason = await self._admission_error(
                work,
                start_only,
                resolve_chat,
                authorize,
            )
            if reason:
                return InputReceipt.for_input(envelope, reason), None
            active = self.active_run(envelope.session_id)
            if not active or self.input_receipt(envelope):
                break
            if (
                start_only
                and active.request.preemptible
                and work.is_conversation
                and envelope.intent in ("auto", "follow_up")
                and not envelope.expected_run_id
                and active.request.same_principal(work)
            ):
                # A foreground request needs the execution slot immediately.
                # Once the response is visible, only wait for cleanup.
                if not (active.stopping or active.settling or active.outcome):
                    active.preempted = True
                    active.stop_work(CancelReason.USER)
                await active.wait()
                continue
            if number is not None or not numbered:
                break
            # Revalidate the address and permissions after the durable write.
            try:
                number = await self._next_queue_number(work)
            except (OSError, ValueError, OverflowError, sqlite3.Error):
                logger.exception("Could not allocate a queue number")
                return (
                    InputReceipt.for_input(envelope, "queue_unavailable"),
                    None,
                )
        run = self.active_run(envelope.session_id)
        session = self._sessions.get(envelope.session_id)
        settled = session.take_settled_inputs() if session else []
        prior_receipt = work.receipt
        receipt, queue = self._admit(work, subscribe, start_only)
        accepted = (
            receipt is work.receipt
            and receipt is not prior_receipt
            and receipt.disposition != "rejected"
        )
        if accepted:
            if receipt.disposition in (
                "followup_queued",
                "interrupt_accepted",
                "steer_accepted",
            ):
                receipt.queue_number = number
            self._remember(envelope, receipt)
        stopping = accepted and receipt.disposition == "stopped"
        if settled or stopping:

            async def finish_admission():
                await _release_routes(settled)
                if stopping:
                    await run.wait()
                    if run.tool_cleanup and (
                        run.tool_cleanup.cancelled()
                        or run.tool_cleanup.exception()
                    ):
                        receipt.status, receipt.reason = (
                            "failed",
                            "stop_failed",
                        )
                    else:
                        receipt.status = "completed"
                    self._archive_receipt(envelope)

            await run_async_to_completion(finish_admission())
        return receipt, queue

    async def control_numbered_inputs(self, caller, action, number, authorize):
        """Resolve, authorize and change waiting work on one event-loop turn."""
        envelope = caller.envelope
        reason = await self._admission_error(
            caller,
            False,
            None,
            authorize,
        )
        if reason:
            return InputReceipt.for_input(envelope, reason), ()
        previous = self.input_receipt(envelope)
        if previous:
            return previous, ()
        session = self._sessions.get(envelope.session_id)
        run = session.active if session else None
        items = session.numbered_inputs(caller) if session else []
        if number is not None:
            items = [
                item for item in items if item.receipt.queue_number == number
            ]
            if not items:
                return (
                    self.reject_targeted_input(envelope, "unknown_input"),
                    (),
                )

        receipt = InputReceipt.for_input(envelope)
        receipt.disposition = "recorded"
        receipt.status = "completed"
        discarded = []
        if action == "promote":
            target = envelope.expected_run_id
            if not run or not (
                target == run.run_id or run.can_join_handoff(target)
            ):
                return self.reject_targeted_input(envelope, "stale_run"), ()
            selected = items[0]
            if not run.request.accepts_control_from(selected) or (
                run.successor
                and not run.successor.accepts_control_from(selected)
            ):
                return (
                    self.reject_targeted_input(envelope, "run_control_denied"),
                    (),
                )
            if (
                run.stopping
                and not run.successor
                and not run.accepts_control_during_stop
            ):
                return self.reject_targeted_input(envelope, "busy"), ()
            # No await since selection. Claim the exact request, including its route.
            selected = session.take_pending_input(selected.receipt)
            if selected is None:
                return (
                    self.reject_targeted_input(envelope, "unknown_input"),
                    (),
                )
            if run.can_join_handoff(target):
                session.join_handoff(selected)
            else:
                self._interrupt(session, selected)
        elif action in ("cancel", "stop_all") and session:
            stop = action == "stop_all"
            if stop and run and run.run_id != envelope.expected_run_id:
                return self.reject_targeted_input(envelope, "stale_run"), ()
            discarded = session.cancel_inputs(items, caller if stop else None)
            if stop and run:
                if run.request.accepts_control_from(caller):
                    if not run.stopping:
                        run.stop_work(CancelReason.USER)
                    receipt.run_id = run.run_id
                    receipt.disposition = "stopped"
                else:
                    receipt.reason = "run_control_denied"
        self._remember(envelope, receipt)
        self._archive_receipt(envelope)
        if discarded:
            await run_async_to_completion(_release_routes(discarded))
        return receipt, items

    def _admit(self, work, subscribe=False, start_only=False):
        envelope = work.envelope
        if envelope.session_id in self._closing_chats:
            return InputReceipt.for_input(envelope, "unknown_session"), None
        previous = self.input_receipt(envelope)
        if previous:
            if not previous.matches(envelope):
                return (
                    InputReceipt.for_input(envelope, "idempotency_conflict"),
                    None,
                )
            return previous, None
        receipt = work.receipt = InputReceipt.for_input(envelope)
        receipt.sequence = next(self._order)
        session = self._sessions.get(envelope.session_id)
        if (
            not start_only
            and not envelope.expected_run_id
            and work.is_console_input
            and (envelope.session_id, envelope.submitted_during_run_id)
            in self._stopped_console_runs
        ):
            if session is None:
                session = self._new_session(envelope.session_id)
                self._sessions[envelope.session_id] = session
            if (
                len(session.pending) + len(session.paused)
                >= session.max_pending
            ):
                receipt.reason = "inbox_full"
                return receipt, None
            receipt.disposition = "followup_queued"
            session.park_console_input(work)
            return receipt, None
        if session is None:
            session = self._new_session(envelope.session_id)
        if reason := work.reserve(session.waiting_requests()):
            receipt.reason = reason
            return receipt, None
        try:
            reason = session.admit(work, start_only)
        except BaseException:
            work.release_input()
            raise
        if reason:
            work.release_input()
            if (
                envelope.intent in ("stop", "steer")
                and envelope.source.channel != "console"
            ):
                return self.reject_targeted_input(envelope, reason), None
            receipt.reason = reason
            return receipt, None
        receipt.status = "pending"
        queue = None
        if receipt.disposition == "stopped":
            session.active.stop_work(CancelReason.USER)
        elif receipt.disposition == "interrupt_accepted":
            self._interrupt(session, work)
        elif work.passive:
            self._sessions[session.chat_id] = session
        elif session.active is None:
            try:
                run = self._launch(session, work)
            except Exception:
                work.release_input()
                logger.exception("Could not reserve chat execution")
                receipt.disposition = "rejected"
                receipt.reason = "start_failed"
                return receipt, None
            receipt.run_id = run.run_id
            if subscribe:
                queue = run.events.subscribe()
        return receipt, queue

    def console_receipt(self, chat, input_id):
        source = InputSource(
            channel="console",
            actor=chat.user_id,
            sender=chat.user_id,
            conversation=chat.session_id,
        )
        return self._receipts.get(
            source.delivery_key(chat.id, "input", input_id),
        )

    def withdraw_console_input(self, chat, input_id, discard=False):
        """Return the existing receipt and whether the change was accepted."""
        receipt = self.console_receipt(chat, input_id)
        if receipt is None:
            return None, False
        if receipt.status == ("deleted" if discard else "withdrawn"):
            return receipt, True
        session = self._sessions.get(chat.id)
        accepted = bool(
            session and session.withdraw_console_input(receipt, discard),
        )
        if accepted:
            self._release_idle(session.chat_id)
        return receipt, accepted

    def console_queue(self, chat):
        """Return the editable inputs addressable by this chat's principal."""
        session = self._sessions.get(chat.id)
        if not session or chat.id in self._closing_chats:
            return []
        return [
            item
            for item in session.console_inputs()
            if self.console_receipt(chat, item.receipt.input_id)
            is item.receipt
        ]

    async def clear_console_queue(self, chat_id):
        """Revoke Console work before yielding to any native route cleanup."""
        session = self._sessions.get(chat_id)
        if not session:
            return []
        selected = [
            work
            for work in session.waiting_requests()
            if work.is_console_input and work.receipt.awaiting_execution
        ]
        receipts = [work.receipt for work in selected]
        for item in session.paused:
            item.receipt.status = "deleted"
            self._archive_receipt(item.envelope)
            receipts.append(item.receipt)
        session.paused.clear()
        discarded = session.cancel_inputs(selected)
        self._release_idle(chat_id)
        if discarded:
            await run_async_to_completion(_release_routes(discarded))
        return sorted(receipts, key=lambda receipt: receipt.sequence)

    def pause_console_queue(self, chat_id):
        session = self._sessions.get(chat_id)
        if not session:
            return []
        session.pause_console_queue()
        return [
            work.receipt.input_id for work in session.paused_console_inputs()
        ]

    def resume_console_queue(
        self,
        chat,
        input_id,
        owner,
        prepare,
        only_selected=False,
        expected_ids=None,
    ):
        """Release paused follow-ups in order, behind any current reply."""
        receipt = self.console_receipt(chat, input_id)
        session = self._sessions.get(chat.id)
        if receipt is None:
            return None, "unknown_input"
        if only_selected and receipt.status != "paused":
            return receipt, None
        if (
            receipt.status != "paused"
            or not session
            or chat.id in self._closing_chats
        ):
            return receipt, "busy"
        selected = session.find_paused_console_input(receipt)
        if selected is None:
            return receipt, "busy"
        run = session.active
        if run and (run.request.owner is not owner or run.stopping):
            return receipt, "busy"
        paused = (
            [selected] if only_selected else session.paused_console_inputs()
        )
        # Compare and release on the same event-loop turn, before any launch.
        if expected_ids is not None and expected_ids != [
            item.receipt.input_id for item in paused
        ]:
            return receipt, "queue_changed"
        work = [self._prepare_paused_input(item, prepare) for item in paused]
        if not run:
            head = work.pop(0)
            try:
                self._launch(session, head, delayed=True)
            except Exception:
                head.receipt.status = "paused"
                raise
        session.resume_console_inputs(work)
        return receipt, None

    @staticmethod
    def _prepare_paused_input(item, prepare):
        work = prepare(item.envelope, item.payload)
        work.receipt = item.receipt
        return work

    @staticmethod
    def _joins(run, work):
        """Whether a selection may join the reply that is starting.

        One that follows its chat is not refused for the permission it was
        written with. Where that differs from the reply's, joining leaves
        it a turn of its own, and the chat decides then.
        """
        context = getattr(work.payload, "request_context", None) or {}
        if context.get("follows_chat_selection") is True:
            work = replace(work, stream=None)
        return run.request.accepts_control_from(work)

    def _interrupt(self, session, work, cancel_tools=None):
        """Reserve one successor before closing the exact run's output and task."""
        run = session.active
        if work.is_console_input:
            self.begin_stop(session.chat_id, run.run_id, pause_followups=True)
            session.pause_console_queue()
        session.reserve_next(work)
        if run.successor is work:
            if run.inbox:
                run.inbox.superseded = True
            run.begin_stop()
            run.stop(CancelReason.USER, cancel_tools)

    async def send_console_input_now(
        self,
        chat,
        input_id,
        owner,
        prepare,
        cancel_tools=None,
        expected_run_id=None,
    ):
        """Promote an editable input to the same interrupt used by incoming work."""
        receipt = self.console_receipt(chat, input_id)
        if receipt is None:
            return None, "unknown_input"
        session = self._sessions.get(chat.id)
        if (
            session is None
            or chat.id in self._closing_chats
            or receipt.status not in ("pending", "paused")
        ):
            return receipt, None
        run = session.active
        join = run and run.can_join_handoff(expected_run_id)
        if (
            run
            and expected_run_id is not None
            and run.run_id != expected_run_id
            and not join
        ):
            return receipt, "queue_changed"
        if join and receipt.run_id == run.run_id:
            # A retried selection must keep its place in the successor's inbox.
            return receipt, None
        if receipt.disposition == "interrupt_accepted" or (
            run and run.request.owner is not owner
        ):
            return receipt, None
        if receipt.status == "paused":
            selected = session.find_paused_console_input(receipt)
            if selected is None:
                return receipt, None
            work = self._prepare_paused_input(selected, prepare)
            if not run:
                receipt.disposition = "interrupt_accepted"
                try:
                    self._launch(session, work, delayed=True)
                except Exception:
                    receipt.status = "paused"
                    raise
            if join and not self._joins(run, work):
                return receipt, "queue_changed"
            session.paused.remove(selected)
        else:
            if join and not any(
                item.receipt is receipt and self._joins(run, item)
                for item in session.pending
            ):
                return receipt, "queue_changed"
            work = session.take_pending_input(receipt, owner) if run else None
        if join and work:
            session.join_handoff(work)
        elif run and work:
            self._interrupt(session, work, cancel_tools)
            await run.wait()
        return receipt, None

    @asynccontextmanager
    async def close_chats(self, chat_ids):
        """Fence chat execution while its owner removes the address."""
        keys = set(chat_ids)
        if keys & self._closing_chats:
            raise RunUnavailableError("Conversation deletion in progress")
        self._closing_chats.update(keys)
        try:
            runs = [
                run
                for key in keys
                if (run := self.active_run(key)) is not None
            ]
            for key in keys:
                self.check_wait_target(key)
            for key in keys:
                session = self._sessions.get(key)
                if session and session.active:
                    self._cancel_reserved_input(session, session.active)
                    session.active.stop(CancelReason.AGENT)
            if runs:
                await run_async_to_completion(
                    asyncio.gather(*(run.wait() for run in runs)),
                )
            for key in keys:
                self._forget_replay(key)
                if session := self._sessions.get(key):
                    session.discard_notices()
                self.discard_retained_work(key)
            yield
        finally:
            self._closing_chats.difference_update(keys)
            self._deletion_epoch += 1

    def discard_retained_work(self, chat_id=None):
        """Release paused requests and tool results on deletion or final shutdown."""
        for key, session in list(self._sessions.items()):
            if chat_id is not None and key != chat_id:
                continue
            for work in session.paused:
                work.receipt.status = "cancelled"
                self._archive_receipt(work.envelope)
            session.paused.clear()
            session.background_results.clear()
            self._release_idle(session.chat_id)

    def reject_targeted_input(self, envelope, reason):
        """A replay of a native control event must keep its original decision."""
        previous = self.input_receipt(envelope)
        if previous:
            return previous
        receipt = InputReceipt.for_input(envelope, reason)
        if envelope.source.event_ids:
            self._remember(envelope, receipt)
            self._archive_receipt(envelope)
        return receipt

    def input_receipt(self, envelope):
        """Find the admission covering these source IDs, or report an overlap."""
        keys = envelope.delivery_keys
        found = [self._receipts.get(key) for key in keys]
        if all(value is None for value in found):
            return None
        if all(value is found[0] for value in found):
            return found[0]
        return InputReceipt.for_input(envelope, "overlapping_batch")

    def active_payloads(self, chat_id):
        session = self._sessions.get(chat_id)
        if not session:
            return ()
        return (
            *((session.active.request.payload,) if session.active else ()),
            *(entry.payload for entry in session.waiting_requests()),
            *(entry.payload for entry in session.paused),
        )

    def _remember(self, envelope, receipt):
        if receipt.sequence is None:
            receipt.sequence = next(self._order)
        self._receipts.update((key, receipt) for key in envelope.delivery_keys)

    def _archive_receipt(self, envelope, on_settled=None):
        """Retain completed receipts and allow retry of released work."""
        keys = envelope.delivery_keys
        if on_settled and (receipt := self._receipts.get(keys[0])):
            released = receipt.reason in (
                "workspace_released",
                "producer_released",
            )
            if released:
                for key in keys:
                    self._receipts.pop(key, None)
            try:
                on_settled(receipt)
            except Exception:
                logger.exception("Input settlement callback failed")
            if released:
                return
        if self.receipt_limit is None:
            return
        self._settled_batches.append(keys)
        self._settled_key_count += len(keys)
        while self._settled_key_count > self.receipt_limit:
            expired = self._settled_batches.popleft()
            for key in expired:
                del self._receipts[key]
            self._settled_key_count -= len(expired)

    def start_background_task(self, run_key, start, owner: object):
        """Register an externally managed task until its resource cleanup ends."""
        if self.active_run(run_key):
            raise ValueError(f"Task is already tracked: {run_key}")
        if run_key in self._closing_chats:
            raise RuntimeError("Chat is closing")
        session = self._sessions.get(run_key) or self._new_session(run_key)
        run = AgentRun(
            RunRequest(None, None, owner),
            RunEventStream(self._subscriber_queue_max),
            task=start(),
            background_results=session.background_results,
        )
        self._publish_run(session, run)

        def finished(task):
            outcome = (
                "cancelled"
                if task.cancelled()
                else "failed"
                if task.exception()
                else "completed"
            )
            run.close(outcome)
            self._retire(session)

        run.task.add_done_callback(finished)
        return run.task

    async def cancel_work(
        self,
        work: RunRequest,
        reason: CancelReason,
    ) -> bool:
        """Cancel only the submitted work, whether waiting or executing."""
        session = self._sessions.get(work.envelope.session_id)
        if session is None:
            return False
        run = session.active
        if run and run.request is work:
            cleanup = run.stop_work(reason)
            await run.wait()
            if cleanup is not None:
                cleanup.result()
            return True
        if session.cancel_pending(work):
            if work.discard:
                await run_async_to_completion(
                    _release_routes([(work, "cancelled")]),
                )
            return True
        return False

    def start_if_idle(self, key: str, work: RunRequest) -> AgentRun | None:
        """Start one trusted host job without subscribing to its output."""
        if self.active_run(key):
            return None
        if key in self._closing_chats:
            raise RuntimeError("Chat is closing")
        return self._launch(
            self._sessions.get(key) or self._new_session(key),
            work,
        )

    async def get_status(self, run_key):
        return "running" if self.active_run(run_key) else "idle"

    async def get_global_status(self):
        active = self._active_sessions()
        return dict(
            status="running" if active else "idle",
            running_task_count=len(active),
            last_run_at=self._last_start,
            last_finish_at=self._last_finish,
        )

    async def has_active_tasks(self):
        return bool(self._active_sessions())

    async def has_active_tasks_excluding(self, excluded_task):
        return any(
            s.active.task is not excluded_task for s in self._active_sessions()
        )

    async def snapshot_active_tasks(
        self,
        owner=None,
        channel_id=None,
        *,
        channel_handoff=False,
        drain=False,
    ):
        snapshot = {}
        tracked = set()
        for session in self._active_sessions():
            run = session.active
            tracked.add(run.task)
            work = run.request
            if owner is not None and work.owner is not owner:
                continue
            if channel_id is not None and work.channel_id != channel_id:
                continue
            if channel_handoff and work.handoff_safe:
                continue
            snapshot[session.chat_id] = (
                session.idle
                if drain and run.task is not asyncio.current_task()
                else run.task
            )
        for task, task_owner, identity in self._session_tasks.values():
            if channel_id is not None and (
                identity is None or identity[2] != channel_id
            ):
                continue
            if task not in tracked and (owner is None or task_owner is owner):
                snapshot[f"session:{id(task)}"] = task
        return snapshot

    async def wait_tasks_done(self, tasks, timeout=300.0):
        if not tasks:
            return True
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        return not pending

    async def wait_all_done(self, timeout=300.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            snapshot = await self.snapshot_active_tasks(drain=True)
            tasks = set(snapshot.values()) - {asyncio.current_task()}
            if not tasks:
                return True
            if not await self.wait_tasks_done(tasks, deadline - loop.time()):
                return False

    def _forget_replay(self, chat_id):
        entry = self._completed_streams.pop(chat_id, None)
        if entry is not None:
            entry.timer.cancel()

    def _retain_replay(self, chat_id, run):
        """Keep recent terminal output available to reconnecting clients."""
        self._forget_replay(chat_id)
        if run.events.replay is None or self._reconnect_grace_seconds == 0:
            return
        timer = asyncio.get_running_loop().call_later(
            self._reconnect_grace_seconds,
            self._forget_replay,
            chat_id,
        )
        self._completed_streams[chat_id] = _RetainedReplay(
            run.run_id,
            run.events,
            timer,
        )
        if len(self._completed_streams) > self._completed_run_max:
            self._forget_replay(next(iter(self._completed_streams)))

    async def attach_materialized(self, chat_id, expected_run_id=None):
        source = self.active_run(chat_id) or self._completed_streams.get(
            chat_id,
        )
        if source is None or source.events.replay is None:
            return None
        if expected_run_id is not None and source.run_id != expected_run_id:
            return None
        return await source.events.attach_materialized()

    def begin_stop(self, key, expected_run_id=None, pause_followups=False):
        """Pin the target run before its tool cancellation yields control."""
        run = self.active_run(key)
        if run is None or (
            expected_run_id is not None and run.run_id != expected_run_id
        ):
            return None
        run.begin_stop()
        if pause_followups and run.accepts_control_during_stop:
            run.pause_console = True
            if run.request.channel_id == "console":
                self._stopped_console_runs[key, run.run_id] = None
                if len(self._stopped_console_runs) > _RECENT_CONSOLE_STOPS:
                    del self._stopped_console_runs[
                        next(iter(self._stopped_console_runs))
                    ]
        return run

    async def request_stop(
        self,
        run_key,
        *,
        reason=CancelReason.USER,
        expected_run_id=None,
    ):
        run = self.begin_stop(run_key, expected_run_id)
        if run is None:
            return False
        run.stop(CancelReason(reason))
        await run.wait()
        return True

    def _cancel_reserved_input(self, session, run):
        run.continue_followups = False
        work = run.successor
        if work is not None:
            run.successor = None
            work.receipt.status = "cancelled"
            session.pending.appendleft(work)

    async def begin_owned_stop(
        self,
        owner,
        reason: CancelReason,
        channel_id=None,
    ):
        """Stop retiring work and return barriers for bounded channel drain.

        A channel swap preserves runs that can route through its replacement.
        Workspace shutdown also stops those runs.
        """
        snapshot = await self.snapshot_active_tasks(
            owner=owner,
            channel_id=channel_id,
            channel_handoff=channel_id is not None,
        )
        tasks = set(snapshot.values())
        if asyncio.current_task() in tasks:
            raise RuntimeError("A workspace request cannot await its own stop")
        barriers = set()
        for session in self._active_sessions():
            run = session.active
            if run.task in tasks:
                tasks.remove(run.task)
                # Return unstarted work to its durable sender before stopping.
                current = run.request
                if (
                    reason == CancelReason.SHUTDOWN
                    and not run.stopping
                    and not run.settling
                    and not run.used_route
                    and current.on_settled
                    and current.receipt is not None
                ):
                    current.receipt.reason = "workspace_released"
                for work in list(session.pending):
                    if work.on_settled:
                        self.release_output(
                            owner,
                            work.envelope.source,
                            work.receipt,
                        )
                self._cancel_reserved_input(session, run)
                run.stop(reason)
                barriers.add(session.idle)
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel(reason.value)
        return barriers | tasks

    async def stop_owned_runs(self, owner, reason: CancelReason) -> None:
        """Cancel and join the workspace's runs and independent session writers."""
        barriers = await self.begin_owned_stop(owner, reason)
        await run_async_to_completion(
            asyncio.gather(*barriers, return_exceptions=True),
        )
        self.discard_owned_notices(owner)

    def release_output(self, owner, source, receipt):
        """Withdraw this producer's unconsumed reference or queued trigger."""
        session = self._sessions.get(receipt.session_id)
        if session:
            session.discard_notices(owner, source.channel_principal, receipt)
            self._release_idle(session.chat_id)

    def discard_owned_notices(self, owner, producer=None):
        """Release unconsumed inputs whose workspace and policy are retiring."""
        for session in list(self._sessions.values()):
            session.discard_notices(owner, producer)
            self._release_idle(session.chat_id)
