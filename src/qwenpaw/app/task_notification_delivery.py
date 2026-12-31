# -*- coding: utf-8 -*-
"""Deliver completed tasks to the existing chat of the direct caller.

Active job routes take precedence over the ordinary Console report.
Passive results wait for a natural reasoning step. A persisted claim
excludes competing attempts. Recovery releases unstarted claims and
does not replay work that might already have had effects.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import weakref
from collections import Counter
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any

from ..runtime.backends.session import session_harness
from ..runtime.session_input import (
    ExternalNotice,
    InputReceipt,
    InputSource,
    SessionInput,
)
from ..tool_calls._context import CancelReason
from ..utils.io_utils import run_async_to_completion
from . import outputs, task_store
from .sessions.delivery import workspace_accepts_input
from .sessions.runtime import RunRequest, foreground_tool_cancellation
from .task_store import list_notifiable, mark_notified, release_notification

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 5.0
MAX_TASKS_PER_WAKE = 50
WAKE_TIMEOUT_SECONDS = 600.0
MAX_CONCURRENT_WAKES = 4

_Caller = tuple[str, str, str, str, str, str]
_DeliveryKey = tuple[str, str, bool]


def _task_details(record: dict[str, Any]) -> dict[str, str]:
    """Bound externally supplied fields and leave full results in the store."""
    details = {
        "task_id": record["task_id"][:128],
        "state": record["state"],
    }
    if agent := record.get("target_agent_id"):
        details["agent_id"] = agent
    # A review's task title is derived from its private assignment.
    if not task_store.from_private_review(record):
        details["title"] = (record.get("title") or "background task")[:128]
    error = record.get("error")
    message = error.get("message") if isinstance(error, dict) else None
    if message:
        details["error"] = str(message)[:280]
    elif record.get("result_summary"):
        details["summary"] = record["result_summary"][:280]
    return details


class _TaskResult(ExternalNotice):
    """Keep the structured result until it enters the caller's context."""

    topic: str = "task_result"

    def render(self, source: InputSource) -> str:
        tasks = self.data if isinstance(self.data, list) else [self.data]
        blocks = []
        for task in tasks:
            state = task["state"]
            heading = f"Task {task['task_id']} {state}"
            if agent := task.get("agent_id"):
                preposition = "by" if state == "completed" else "on"
                heading += f" {preposition} {agent}"
            result = task.get("error") or task.get("summary")
            blocks.append(
                f"[{heading}]\n{result}" if result else f"[{heading}]",
            )
        return "\n\n".join(blocks)


def _build_request(records, *, session_id, user_id, channel):
    """Give the caller the same bounded evidence as a passive job result."""
    details = [_task_details(record) for record in records]
    source = InputSource(
        channel="task",
        actor="task_runner",
        sender="task_runner",
        conversation=session_id,
    )
    notice = _TaskResult(data=details)
    return outputs.follow_up_request(
        session_id,
        user_id,
        channel,
        source,
        notice,
    )


async def _release_claims(
    records: list[dict[str, Any]],
    follow_up: bool,
) -> None:
    async def release():
        for record in records:
            await release_notification(record["task_id"], follow_up)

    await run_async_to_completion(release())


def _matches_caller(chat, record) -> bool:
    return (
        chat is not None
        and not chat.archived
        and chat.session_id == record["caller_session_id"]
        and chat.user_id == record["caller_user_id"]
        and chat.channel == record["caller_channel"]
        and chat.id == (record.get("caller_chat_id") or chat.id)
    )


async def _caller_workspace(manager, agent_id):
    try:
        workspace = await manager.get_agent(agent_id)
    except Exception:
        logger.debug(
            "task_notification: caller agent %s unavailable",
            agent_id,
            exc_info=True,
        )
        return None
    if workspace is None or workspace.agent_id != agent_id:
        return None
    return workspace


async def _deliver_caller(
    multi_agent_manager: Any,
    *,
    caller_agent_id: str,
    caller_session_id: str,
    caller_user_id: str,
    caller_channel: str,
    follow_up: bool,
    records: list[dict[str, Any]],
) -> int:
    workspace = await _caller_workspace(multi_agent_manager, caller_agent_id)
    if (
        workspace is None
        or workspace.channel_manager is None
        or caller_channel != "console"
    ):
        return 0

    wake_channel = await workspace.channel_manager.get_channel(caller_channel)
    if wake_channel is None or not hasattr(wake_channel, "stream_one"):
        return 0
    first = records[0]
    if chat_id := first.get("caller_chat_id"):
        chat = await workspace.chat_manager.get_chat(chat_id)
    else:
        chat = await workspace.chat_manager.get_chat_by_identity(
            caller_session_id,
            caller_user_id,
            caller_channel,
        )
    sessions = workspace.sessions
    if (
        not _matches_caller(chat, first)
        or (
            follow_up
            and await session_harness(workspace, chat.id) != "qwenpaw"
        )
        or await sessions.get_status(chat.id) != "idle"
    ):
        return 0

    if not chat_id and first.get("auto_report"):
        # v2 stored only a conversation identity. Its replacement may reuse
        # that identity, so check each job in the batch against creation time.
        records = [
            item
            for item in records
            if (item.get("created_at") or item.get("finished_at") or 0)
            >= chat.created_at.timestamp()
        ]

    claimed: list[dict[str, Any]] = []
    started = False

    async def send_summary(items):
        nonlocal started
        lines = []
        for item in items:
            summary = item.get("result_summary")
            if len(items) == 1 and item["state"] == "completed" and summary:
                lines.append(summary)
            else:
                name = item.get("title") or item["task_id"]
                label = f"{name} · {item['state']}"
                lines.append(f"{label} · {summary}" if summary else label)
        text = "\n".join(lines)
        await outputs.notify_chat(
            workspace,
            chat,
            text,
            "review",
            items[0]["task_id"],
        )

        started = True

    async def claim(record):
        if await mark_notified(record["task_id"], follow_up=follow_up):
            claimed.append(record)

    async def resolve_chat(key):
        # Storage writes can span chat deletion or workspace replacement.
        if not await workspace_accepts_input(workspace):
            return None
        current = await workspace.channel_manager.get_channel(caller_channel)
        if current is not wake_channel:
            return None
        target = await workspace.chat_manager.get_chat(key)
        return target if _matches_caller(target, first) else None

    try:
        # Account for completed storage writes even under cancellation.
        for record in records:
            await run_async_to_completion(claim(record))
        # A visible run is already stoppable. Commit before admission so a
        # user Stop can never requeue it. Failed admissions return the claim.
        if not claimed:
            return 0
        ids = [item["task_id"] for item in claimed]
        if not await task_store.mark_wake_started(ids, follow_up):
            return 0

        if not follow_up:
            if (
                not await resolve_chat(chat.id)
                or await sessions.get_status(chat.id) != "idle"
            ):
                return 0
            # The same chat already contains the original answer.
            await run_async_to_completion(send_summary(claimed))
            return len(claimed)

        request = _build_request(
            claimed,
            session_id=caller_session_id,
            user_id=chat.user_id,
            channel=chat.channel,
        )
        work = RunRequest(
            request,
            wake_channel.stream_one,
            workspace,
            caller_channel,
            workspace.chat_manager.mark_chat_finished,
            envelope=SessionInput.from_request(chat.id, request),
            steering=True,
            cancel_tools=foreground_tool_cancellation(
                getattr(workspace, "app_services", None),
                workspace,
                caller_session_id,
            ),
        )
        automatic = first.get("auto_report", False)
        work.preemptible = automatic
        if automatic:

            async def live_results():
                current = await task_store.get_tasks(ids)
                return [
                    item
                    for item in claimed
                    if (task := current.get(item["task_id"]))
                    and task.get("follow_up_started_at")
                    and task_store.report_is_live(task)
                ]

            async def allowed():
                return bool(
                    len(await live_results()) == len(claimed)
                    and await resolve_chat(chat.id),
                )

            async def stream(payload):
                if not await allowed():
                    return
                async with aclosing(
                    wake_channel.stream_one(payload, on_completion=completed),
                ) as events:
                    async for event in events:
                        yield event

            notified = False

            async def notify(text):
                nonlocal notified
                await outputs.notify_chat(
                    workspace,
                    chat,
                    text,
                    "review",
                    ids[0],
                )
                notified = True

            # Keep user questions and unrelated notices for their own turn.
            work.steering = False
            completed = outputs.notification_grant(work, allowed, notify)
            work.stream = stream
            work.reauthorize = allowed
        receipt, _ = await sessions.admit(
            work,
            start_only=True,
            resolve_chat=resolve_chat,
        )
        if receipt.disposition != "started":
            return 0
        started = True
        run = await _finish_wake(sessions, chat, receipt)
        if automatic and not notified and (run.preempted or not run.stopping):
            # Automatic batching does not tie independent grants together.
            # Never replay tools or publish a mixed answer after revocation.
            live = await live_results()
            if live and await resolve_chat(chat.id):
                await run_async_to_completion(send_summary(live))
        return len(claimed)
    finally:
        if claimed and not started:
            await _release_claims(claimed, follow_up)


async def _finish_wake(sessions, chat, receipt):
    """Wait for this wake only, even after a user turn takes over."""
    run = sessions.active_run(chat.id)
    try:
        await asyncio.wait_for(run.wait(), timeout=WAKE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        await sessions.request_stop(
            chat.id,
            reason=CancelReason.TIMEOUT,
            expected_run_id=receipt.run_id,
        )
    except asyncio.CancelledError:
        await sessions.request_stop(
            chat.id,
            reason=CancelReason.SHUTDOWN,
            expected_run_id=receipt.run_id,
        )
        raise
    return run


@dataclass
class _PendingResult:
    """Keep the receipt through registry eviction, without pinning an agent."""

    receipt: InputReceipt
    workspace: weakref.ReferenceType
    producer: tuple

    def withdraw(self) -> None:
        owner = self.workspace()
        if owner is not None and self.receipt.awaiting_execution:
            owner.sessions.discard_owned_notices(owner, self.producer)


async def _offer_result(workspace, record) -> _PendingResult | None:
    """Bind a passive result to the original delegation and chat."""
    task_id = record["task_id"]
    source = InputSource(
        channel="task",
        actor="task_runner",
        sender=record["target_agent_id"],
        conversation=record["caller_session_id"],
        account=task_id,
        event_ids=(task_id,),
    )
    # The grant can outlive the sweep. Do not capture the result or artifacts.
    binding = {
        key: record.get(key)
        for key in (
            "task_id",
            "parent_task_id",
            "state",
            "target_agent_id",
            "caller_agent_id",
            "caller_chat_id",
            "caller_session_id",
            "caller_user_id",
            "caller_channel",
        )
    }

    async def authorized(chat):
        if not _matches_caller(chat, binding):
            return False
        return await task_store.can_apply_result(binding)

    def settled(receipt):
        if receipt.status == "applied":
            task_store.notification_event().set()

    receipt = await outputs.deliver_reference(
        workspace,
        record["caller_chat_id"],
        source,
        _TaskResult(data=_task_details(record)),
        authorized,
        settled,
    )
    if receipt.awaiting_execution or receipt.status == "applied":
        return _PendingResult(
            receipt,
            weakref.ref(workspace),
            source.channel_principal,
        )
    return None


def _next_batch(records, cursor):
    """Remember the first untried task even if an entire batch is rejected."""
    if len(records) <= MAX_TASKS_PER_WAKE:
        return records, None
    if cursor:
        for index, record in enumerate(records):
            if record["task_id"] == cursor:
                records = records[index:] + records[:index]
                break
    return records[:MAX_TASKS_PER_WAKE], records[MAX_TASKS_PER_WAKE]["task_id"]


class _NotificationSweep:
    """Own the active deliveries and caller order for one app lifespan."""

    def __init__(self, route=None) -> None:
        self._route = route
        self.in_flight: dict[_DeliveryKey, asyncio.Task[int]] = {}
        self._order: dict[_Caller, str | None] = {}
        self._pending: dict[str, _PendingResult] = {}

    def _done(self, key: _DeliveryKey, task: asyncio.Task[int]) -> None:
        del self.in_flight[key]
        if task.cancelled():
            return
        if exc := task.exception():
            logger.warning(
                "task_notification: delivery failed for %s",
                key[1],
                exc_info=exc,
            )
        elif task.result():
            # A job may now need a report, or another result may have
            # arrived while this caller's delivery slot was occupied.
            task_store.notification_event().set()

    async def close(self) -> None:
        tasks = list(self.in_flight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self._reconcile(set())

    async def _reconcile(self, eligible: set[str]) -> None:
        applied = []
        for task_id, result in list(self._pending.items()):
            if result.receipt.status == "applied":
                applied.append(task_id)
                continue
            if task_id not in eligible:
                result.withdraw()
            elif result.receipt.awaiting_execution:
                continue
            del self._pending[task_id]
        if applied:
            # Keep the receipts if the write fails, even after their entries
            # have aged out of the registry's normal retry window.
            await task_store.mark_applied(applied)
            for task_id in applied:
                del self._pending[task_id]

    async def _dispatch_result(self, workspace, record) -> bool:
        """Route one completion before offering the default delivery."""
        task_id = record["task_id"]
        private = task_store.from_private_review(record)
        if self._route or record.get("auto_report") or private:
            if not await task_store.can_apply_result(record):
                return False
            routed = self._route and await self._route(
                record,
                _task_details(record),
            )
            # Private work stays queryable without opening a public turn.
            if routed or private:
                await task_store.update_task(task_id, event_handled=True)
                return True
            if record.get("auto_report"):
                await task_store.update_task(task_id, follow_up=True)
                return True

        result = await _offer_result(workspace, record)
        if result is None:
            return False
        self._pending[task_id] = result
        return True

    async def _dispatch_results(self, manager, records) -> int:
        workspace = await _caller_workspace(
            manager,
            records[0]["caller_agent_id"],
        )
        if workspace is None:
            return 0
        accepted = 0
        for record in records:
            if record["task_id"] in self._pending:
                continue
            try:
                if await self._dispatch_result(workspace, record):
                    accepted += 1
            except Exception:
                # Backpressure on one job must not stall its siblings.
                logger.exception("Could not route task %s", record["task_id"])
        return accepted

    async def schedule(self, multi_agent_manager: Any) -> int:
        """Allow a running follow-up to receive its own delegated results."""
        groups: dict[_Caller, list[dict[str, Any]]] = {}
        eligible = set()
        for record in await list_notifiable():
            if not record.get("caller_user_id") or not record.get(
                "caller_channel",
            ):
                continue
            address = (
                record["caller_agent_id"],
                record["caller_session_id"],
                record["caller_user_id"],
                record["caller_channel"],
                record.get("caller_chat_id") or "",
            )
            if record.get("notify"):
                groups.setdefault((*address, "summary"), []).append(record)
            if record.get("follow_up"):
                output = "report" if record.get("auto_report") else "follow_up"
                groups.setdefault((*address, output), []).append(record)
            if record.get("inject"):
                if not record.get("caller_chat_id") or not record.get(
                    "target_agent_id",
                ):
                    continue
                eligible.add(record["task_id"])
                prior = self._pending.get(record["task_id"])
                if prior and (
                    prior.receipt.awaiting_execution
                    or prior.receipt.status == "applied"
                ):
                    continue
                groups.setdefault((*address, "inject"), []).append(record)
        await self._reconcile(eligible)

        # Each lane has its own concurrency bound. Long follow-ups must not
        # occupy the short-lived slots for handing results to active runs.
        counts = Counter(key[2] for key in self.in_flight)
        order = dict.fromkeys((*self._order, *groups))
        skipped = {}
        attempted = {}
        for caller in order:
            if caller not in groups:
                continue
            agent_id, session_id, user_id, channel, _, output = caller
            passive = output == "inject"
            key = agent_id, session_id, passive
            cursor = self._order.get(caller)
            if (
                key in self.in_flight
                or counts[passive] >= MAX_CONCURRENT_WAKES
            ):
                skipped[caller] = cursor
                continue
            batch, attempted[caller] = _next_batch(groups[caller], cursor)
            if passive:
                delivery = self._dispatch_results(multi_agent_manager, batch)
            else:
                delivery = _deliver_caller(
                    multi_agent_manager,
                    caller_agent_id=agent_id,
                    caller_session_id=session_id,
                    caller_user_id=user_id,
                    caller_channel=channel,
                    follow_up=output != "summary",
                    records=batch,
                )
            task = asyncio.create_task(delivery)
            self.in_flight[key] = task
            task.add_done_callback(functools.partial(self._done, key))
            counts[passive] += 1
        self._order = skipped | attempted
        return len(attempted)


async def run_sweep(multi_agent_manager: Any, route=None) -> None:
    """Scan on startup and committed changes, with periodic reconciliation."""
    sweep = _NotificationSweep(route)
    changed = task_store.notification_event()
    try:
        while True:
            changed.clear()
            try:
                await sweep.schedule(multi_agent_manager)
            except Exception:
                logger.warning(
                    "task_notification: sweep failed",
                    exc_info=True,
                )
            try:
                async with asyncio.timeout(SWEEP_INTERVAL_SECONDS):
                    await changed.wait()
            except asyncio.TimeoutError:
                pass
    finally:
        await sweep.close()
