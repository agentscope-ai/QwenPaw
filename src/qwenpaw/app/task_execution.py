# -*- coding: utf-8 -*-
"""Run durable background tasks on an admitted session, independent of transport."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import aclosing
from functools import partial
from typing import Any, Dict, Optional

from ..tool_calls import CancelReason
from ..utils.logging import sanitize_log_value
from . import task_artifacts, task_runtime, task_store
from .sessions.delivery import authorize_console_run
from .sessions.runtime import RunRequest

logger = logging.getLogger(__name__)


class AdmissionRejected(Exception):
    """The requesting transport maps this receipt to its own error format."""

    def __init__(self, receipt):
        super().__init__(receipt.reason)
        self.receipt = receipt


async def _finish_background_task(
    task_id: str,
    to_state: str,
    result: Optional[Dict[str, Any]],
) -> bool:
    """CAS one task into a terminal state and derive its summary.

    Returns ``True`` only when this call won the compare-and-set. Large
    results are spilled to an artifact before the record is written, so
    the task record stays small.
    """
    inline_result, artifacts = await task_artifacts.prepare_result(
        task_id,
        result,
    )
    _, changed = await task_store.transition_task(
        task_id,
        to_state=to_state,
        result=inline_result,
        artifacts=artifacts,
        result_summary=task_store.summarize_result(result),
        error=(result or {}).get("error"),
    )
    return changed


async def _finalize_background_task(
    task_id: str,
    to_state: str,
    result: Optional[Dict[str, Any]],
) -> bool:
    """Write a terminal state, degrading to a minimal record on failure.

    If artifact spilling or the store write raises, the record must still
    leave ``running``; otherwise it stays stranded until a restart
    reconciles it. A failed completion degrades to ``failed`` rather than
    claiming success without its result.
    """
    try:
        return await _finish_background_task(task_id, to_state, result)
    except Exception as exc:
        logger.exception(
            "Failed to persist terminal state for task %s",
            task_id,
        )
        if to_state == task_store.STATE_COMPLETED:
            fallback_state = task_store.STATE_FAILED
            fallback_result: Dict[str, Any] = {
                "status": "failed",
                "error": {
                    "message": f"Failed to persist task result: {exc}",
                },
            }
        else:
            fallback_state = to_state
            fallback_result = (
                result
                if isinstance(result, dict)
                else {
                    "status": "failed",
                    "error": {"message": str(exc)},
                }
            )
        try:
            _, changed = await task_store.transition_task(
                task_id,
                to_state=fallback_state,
                result=fallback_result,
                result_summary=task_store.summarize_result(fallback_result),
                error=fallback_result.get("error"),
            )
            return changed
        except Exception:
            logger.exception(
                "Failed to persist fallback terminal state for task %s",
                task_id,
            )
            return False


_CANCEL_RUNNER_WAIT_SECONDS = 5.0


async def _collect_descendant_tasks(
    task_id: str,
) -> list[Dict[str, Any]]:
    """Return every transitive child of ``task_id`` from the store."""
    descendants: list[Dict[str, Any]] = []
    frontier = [task_id]
    while frontier:
        parent = frontier.pop()
        cursor: Optional[str] = None
        while True:
            page, cursor = await task_store.list_tasks(
                parent_task_id=parent,
                limit=task_store.MAX_TASK_PAGE_SIZE,
                cursor=cursor,
            )
            for record in page:
                descendants.append(record)
                frontier.append(str(record.get("task_id") or ""))
            if not cursor:
                break
    return [item for item in descendants if item.get("task_id")]


def _background_task_cancel_reason(
    running: Optional[task_runtime.RunningTask],
    *,
    timed_out: bool,
) -> CancelReason:
    if timed_out:
        return CancelReason.TASK_TIMEOUT
    if running is not None and running.cancel_reason:
        return CancelReason(running.cancel_reason)
    return CancelReason.USER


async def _cancel_task_record(
    task_id: str,
    *,
    reason: str,
    wait: bool,
    cancel_reason: CancelReason = CancelReason.USER,
) -> tuple[Optional[Dict[str, Any]], bool]:
    """Mark one task cancelled, then stop its in-process runner."""
    result = {"status": "failed", "error": {"message": reason}}
    record, changed = await task_store.transition_task(
        task_id,
        to_state=task_store.STATE_CANCELLED,
        result=result,
        result_summary=task_store.summarize_result(result),
        error=result["error"],
        cancel_requested_at=time.time(),
    )
    if changed:
        running = task_runtime.get(task_id)
        atask = running.asyncio_task if running is not None else None
        if running is not None:
            running.cancel_reason = cancel_reason.value
        if atask is not None and not atask.done():
            atask.cancel(cancel_reason.value)
            if wait:
                done, pending = await asyncio.wait(
                    {atask},
                    timeout=_CANCEL_RUNNER_WAIT_SECONDS,
                )
                for finished in done:
                    if not finished.cancelled():
                        finished.exception()
                if pending:
                    logger.warning(
                        "Task %s did not stop within %.1fs after cancel",
                        task_id,
                        _CANCEL_RUNNER_WAIT_SECONDS,
                    )
    return record, changed


async def _cancel_descendant_tasks(
    task_id: str,
    *,
    reason: str,
    wait: bool,
    cancel_reason: CancelReason = CancelReason.USER,
) -> list[Dict[str, Any]]:
    """Cancel every transitive child and report what actually changed."""
    cancelled: list[Dict[str, Any]] = []
    for child in await _collect_descendant_tasks(task_id):
        child_id = str(child["task_id"])
        record, changed = await _cancel_task_record(
            child_id,
            reason=reason,
            wait=wait,
            cancel_reason=cancel_reason,
        )
        if changed and record is not None:
            cancelled.append(record)
    return cancelled


def _background_task_cancel_error(
    *,
    timed_out: bool,
    timeout_seconds: int,
) -> Dict[str, Any]:
    """Build the error payload for a cancelled background chat task."""
    if timed_out:
        return {
            "message": f"Task timed out after {timeout_seconds}s",
            "code": "timeout",
        }
    return {"message": "Task cancelled"}


async def _finalize_background_fork(
    project_dir: str,
    branch: str,
    *,
    scope_id: str,
) -> bool:
    """Finish an in-flight fork commit before publishing a *success* result.

    Cancelling ``asyncio.to_thread`` cannot stop the Git worker. If the
    parent task is cancelled (timeout or manual cancel), re-raise immediately
    so the task API can publish a terminal failure. The Git worker keeps
    running as detached bookkeeping and must not rewrite that failure into
    ``completed``.
    """
    from qwenpaw.agents.fork_project import finalize_fork_worktree_or_fail

    finalizer = asyncio.create_task(
        asyncio.to_thread(
            finalize_fork_worktree_or_fail,
            project_dir,
            branch,
            message=f"fork worker {branch}",
            expected_scope=scope_id or None,
        ),
    )

    def _log_detached(task: asyncio.Task) -> None:
        try:
            task.result()
        except Exception:
            logger.warning(
                "Detached fork finalize failed for %s",
                sanitize_log_value(branch),
                exc_info=True,
            )

    try:
        return await asyncio.shield(finalizer)
    except asyncio.CancelledError:
        if not finalizer.done():
            finalizer.add_done_callback(_log_detached)
        raise


async def _mark_background_fork_failed(
    project_dir: str,
    branch: str,
    *,
    scope_id: str,
    reason: str,
    context: str,
) -> None:
    """Best-effort fork failure bookkeeping for background tasks."""
    if not project_dir or not branch:
        return
    try:
        from qwenpaw.agents.fork_project import mark_fork_failed

        await asyncio.to_thread(
            mark_fork_failed,
            project_dir,
            branch,
            reason=reason,
            expected_scope=scope_id or None,
        )
    except Exception:
        logger.warning(
            "mark_fork_failed after %s failed for %s",
            context,
            sanitize_log_value(branch),
            exc_info=True,
        )


async def cancel(record, cascade="request_cancel"):
    """Cancel an authorized task and optionally its descendants."""
    task_id = record["task_id"]
    wait = cascade == "terminate"
    current, changed = await _cancel_task_record(
        task_id,
        reason="Task cancelled",
        wait=wait,
    )
    descendants: list[Dict[str, Any]] = []
    if cascade in {"request_cancel", "terminate"}:
        cancelled_children = await _cancel_descendant_tasks(
            task_id,
            reason="Parent task cancelled",
            wait=wait,
        )
        descendants = [
            {
                "task_id": item.get("task_id"),
                "state": item.get("state"),
            }
            for item in cancelled_children
        ]
    return {
        "task_id": task_id,
        "state": (current or record).get("state"),
        "cancelled": changed,
        "cascade": cascade,
        "descendants": descendants,
    }


async def submit(work: RunRequest, record: dict, decode=None):
    """Reserve the session before writing. Never execute an unrecorded task."""
    workspace = work.owner
    sessions = workspace.sessions
    task_id = record["task_id"]
    session_id = record["target_session_id"]
    chat_id = record["target_chat_id"]
    effective_timeout = record["timeout_s"]
    context = getattr(work.payload, "request_context", None) or {}
    fork_project_dir = str(context.get("fork_project_dir") or "")
    fork_worktree_branch = str(context.get("fork_worktree_branch") or "")
    fork_scope_id = str(context.get("fork_scope_id") or "")

    timed_out = False
    last_response = None
    recorded = asyncio.Event()
    stream = work.stream

    async def tracked_stream(payload):
        nonlocal last_response
        await recorded.wait()
        async with aclosing(stream(payload)) as events:
            async for event in events:
                parsed = decode(event) if decode else event
                if parsed and run.observe_response(parsed) is not None:
                    last_response = (
                        parsed
                        if isinstance(parsed, dict)
                        else parsed.model_dump(mode="json")
                    )
                yield event

    work.stream = tracked_stream
    receipt, _ = await sessions.admit(
        work,
        start_only=True,
        resolve_chat=workspace.chat_manager.get_chat,
        authorize=partial(authorize_console_run, work)
        if work.channel_id == "console"
        else None,
    )
    if receipt.disposition != "started":
        raise AdmissionRejected(receipt)
    run = sessions.active_run(chat_id)

    try:
        stored, created = await task_store.create_task(record)
    except BaseException:
        # The run is already attached; without a task record it would be
        # an untracked orphan, so stop it before surfacing the error.
        await sessions.cancel_work(work, CancelReason.USER)
        raise
    if not created:
        # A concurrent request won the idempotency key after our early
        # lookup. Stop the run we just attached and return the winner.
        await sessions.cancel_work(work, CancelReason.USER)
        return {
            "task_id": stored["task_id"],
            "timeout": stored.get("timeout_s") or effective_timeout,
            "deduplicated": True,
        }

    guard_task: Optional[asyncio.Task] = None
    running = task_runtime.RunningTask(
        task_id=task_id,
        run_id=receipt.run_id,
        caller_session_id=record["caller_session_id"],
        target_session_id=session_id,
        target_chat_id=chat_id,
        target_agent_id=workspace.agent_id,
        parent_task_id=record["parent_task_id"],
    )

    async def _fail(error: Any) -> None:
        # Keep the channel's structured error (including backend error codes).
        if not isinstance(error, dict):
            error = {"message": str(error or "Background task failed")}
        await _finalize_background_task(
            task_id,
            task_store.STATE_FAILED,
            {"status": "failed", "error": error},
        )
        await _mark_background_fork_failed(
            fork_project_dir,
            fork_worktree_branch,
            scope_id=fork_scope_id,
            reason=error.get("message") or "Background task failed",
            context="task error",
        )

    async def _run() -> None:
        finalize_started = False
        try:
            await run.wait()
            if run.outcome == "cancelled":
                raise asyncio.CancelledError
            if run.error is not None:
                raise run.error
            if last_response is None:
                await _fail("Stream ended without a response terminal")
                return
            if run.outcome == "failed":
                await _fail(last_response.get("error"))
                return

            # Fork subagents: commit dirty worktree so branch tips are
            # mergeable before exposing a completed task result.
            if fork_project_dir and fork_worktree_branch:
                finalize_started = True
                try:
                    finalized = await _finalize_background_fork(
                        fork_project_dir,
                        fork_worktree_branch,
                        scope_id=fork_scope_id,
                    )
                except Exception:
                    logger.warning(
                        "Background fork finalize failed for %s (%s)",
                        sanitize_log_value(fork_worktree_branch),
                        sanitize_log_value(fork_project_dir),
                        exc_info=True,
                    )
                    await _mark_background_fork_failed(
                        fork_project_dir,
                        fork_worktree_branch,
                        scope_id=fork_scope_id,
                        reason="Fork finalization raised an exception",
                        context="finalize error",
                    )
                    finalized = False
                if not finalized:
                    await _finalize_background_task(
                        task_id,
                        task_store.STATE_FAILED,
                        {
                            "status": "failed",
                            "error": {
                                "message": "Failed to finalize fork worktree",
                            },
                        },
                    )
                    return

            # The result is ready; stop the timeout guard so it cannot
            # cancel the terminal write below.
            if guard_task is not None and not guard_task.done():
                guard_task.cancel()
            result = {"session_id": session_id, **last_response}
            await _finalize_background_task(
                task_id,
                task_store.STATE_COMPLETED,
                result,
            )
        except asyncio.CancelledError:
            await sessions.cancel_work(
                work,
                _background_task_cancel_reason(
                    running,
                    timed_out=timed_out,
                ),
            )
            cancel_error = _background_task_cancel_error(
                timed_out=timed_out,
                timeout_seconds=effective_timeout,
            )
            terminal_state = (
                task_store.STATE_TIMED_OUT
                if timed_out
                else task_store.STATE_CANCELLED
            )
            changed = await _finalize_background_task(
                task_id,
                terminal_state,
                {
                    "status": "failed",
                    "error": cancel_error,
                },
            )
            if timed_out and changed:
                await _cancel_descendant_tasks(
                    task_id,
                    reason="Parent task timed out",
                    wait=False,
                    cancel_reason=CancelReason.TASK_TIMEOUT,
                )
            # In-flight Git finalize is detached bookkeeping; do not race
            # it with mark_fork_failed or let it flip this result later.
            if not finalize_started:
                await _mark_background_fork_failed(
                    fork_project_dir,
                    fork_worktree_branch,
                    scope_id=fork_scope_id,
                    reason=str(cancel_error["message"]),
                    context="cancel",
                )
            return
        except Exception as exc:
            await _fail(exc)

    atask = asyncio.create_task(_run())
    running.asyncio_task = atask
    task_runtime.register(running)
    recorded.set()

    def _unregister(_task: asyncio.Task) -> None:
        task_runtime.unregister(task_id)

    atask.add_done_callback(_unregister)

    async def _timeout_guard() -> None:
        nonlocal timed_out
        try:
            await asyncio.sleep(effective_timeout)
        except asyncio.CancelledError:
            return
        if not atask.done():
            timed_out = True
            running.cancel_reason = CancelReason.TASK_TIMEOUT.value
            atask.cancel(CancelReason.TASK_TIMEOUT.value)

    guard_task = asyncio.create_task(_timeout_guard())

    def _stop_timeout_guard(_task: asyncio.Task) -> None:
        if not guard_task.done():
            guard_task.cancel()

    atask.add_done_callback(_stop_timeout_guard)

    return {"task_id": task_id, "timeout": effective_timeout}
