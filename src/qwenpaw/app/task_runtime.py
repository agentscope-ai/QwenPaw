# -*- coding: utf-8 -*-
"""In-process registry of background tasks that own an asyncio task.

The persistent store in :mod:`qwenpaw.app.task_store` is the source of
truth for state. The host binds live runners to exact runs and local HTTP
tool calls to their authenticated caller for the duration of each request.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Optional
from uuid import uuid4


@dataclass
class RunningTask:
    """One background task owned by this process."""

    task_id: str
    asyncio_task: Optional[asyncio.Task[Any]] = None
    caller_session_id: Optional[str] = None
    target_session_id: Optional[str] = None
    target_chat_id: Optional[str] = None
    target_agent_id: Optional[str] = None
    parent_task_id: Optional[str] = None
    cancel_reason: Optional[str] = None
    run_id: Optional[str] = None


_REGISTRY: dict[str, RunningTask] = {}
MAX_WAIT_TASKS = 100
_WAIT_POLL_SECONDS = 0.5

# Agent tools call the host over its own HTTP API. Only a live local tool
# request can supply a delegation. Client-provided caller fields are routing
# metadata and must never grant access to another agent's conversation.
CALLER_HEADER = "X-QwenPaw-Task-Caller"
_CALLERS: dict[str, tuple[dict, Any]] = {}


@contextmanager
def bind_caller(identity: dict, call):
    """Keep a caller binding only while the corresponding HTTP call is open."""
    key = uuid4().hex
    _CALLERS[key] = identity, call
    try:
        yield key
    finally:
        _CALLERS.pop(key, None)


def resolve_caller(key: str) -> dict | None:
    binding = _CALLERS.get(key)
    if not binding:
        return None
    identity, call = binding
    if (
        call.is_cancelled
        or not identity.get("caller_session_id")
        or not identity.get("caller_agent_id")
        or call.agent_id != identity["caller_agent_id"]
        or call.session_id != identity["caller_session_id"]
    ):
        return None
    return {**identity, "caller_run_id": call.run_id}


def check_owner(record, session_id, caller):
    """Apply the same session and direct-caller checks to local and HTTP reads."""
    from . import task_store

    if (
        session_id is not None
        and (not session_id or record.get("caller_session_id") != session_id)
    ) or (caller and not task_store.same_caller(record, caller)):
        raise PermissionError("Task belongs to another session")


async def wait_for_tasks(
    task_ids: list[str] | None,
    caller_session_id: str,
    mode: str,
    timeout: float | None,
    caller: dict | None = None,
    inbox=None,
    after: int | None = None,
) -> dict:
    """Wait for a task set, or for the next peer input or uncollected result."""
    from . import task_store

    ids = list(dict.fromkeys(task_ids or ()))
    if after is not None and (len(ids) != 1 or not inbox):
        raise ValueError("A directed wait requires one task and a live inbox")
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        if ids:
            snapshot = await task_store.get_tasks(ids)
            records = []
            for task_id in ids:
                record = snapshot.get(task_id)
                if record is None:
                    raise LookupError(f"Task not found: {task_id}")
                check_owner(record, caller_session_id, caller)
                if after is not None and record.get("revoked_at"):
                    raise PermissionError("The delegation has been revoked")
                records.append(record)
            terminal = (
                item["state"] in task_store.TERMINAL_STATES for item in records
            )
            satisfied = all(terminal) if mode == "all" else any(terminal)
        else:
            if not caller or not inbox:
                raise ValueError(
                    "Waiting for messages requires an active conversation",
                )
            records = await task_store.pending_agent_results(caller)
            satisfied = bool(records)

        # A terminal result survives even if cancellation makes a queued
        # message ineligible for delivery at the next reasoning step.
        if not ids or (after is not None and not satisfied):
            receipt = inbox.agent_input(ids[0] if ids else None)
            if receipt and (after is None or (receipt.sequence or 0) > after):
                if receipt.disposition == "followup_queued":
                    return {"activity": "follow_up"}
                return {"activity": "message"}
        # Leave an explicitly requested continuation to its own turn.
        if not ids and any(
            item.get("follow_up") and not item.get("auto_report")
            for item in records
        ):
            return {"activity": "follow_up"}

        remaining = None if deadline is None else deadline - time.monotonic()
        interrupted = bool(inbox and inbox.pending)
        if (
            satisfied
            or interrupted
            or (remaining is not None and remaining <= 0)
        ):
            result = {
                "mode": mode,
                "satisfied": satisfied,
                "timed_out": not satisfied and not interrupted,
                "tasks": [
                    task_store.task_view(record, include_status=False)
                    for record in records
                ],
            }
            if interrupted and not satisfied:
                result["interrupted"] = "steer"
            return result

        # A cancelled task can already be terminal while its runner
        # is still cleaning up. Read the store independently of runner exit.
        delay = _WAIT_POLL_SECONDS
        if remaining is not None:
            delay = min(delay, remaining)
        if inbox is None:
            await asyncio.sleep(delay)
        else:
            try:
                async with asyncio.timeout(delay):
                    await inbox.wait_for_steer()
            except TimeoutError:
                pass


def track_task_read(tasks: list[dict]) -> None:
    """Hold only the IDs behind a foreground tool's formatted results."""
    from ..tool_calls import get_call_context
    from . import task_store
    from .sessions.runtime import current_tool_run

    run = current_tool_run()
    call = get_call_context()
    if (
        not run
        or not call
        or call.tool_name
        not in ("get_agent_tasks", "wait_agent", "send_message")
        or call.run_id != run.run_id
        or call.is_cancelled
        or call.offload_reason
    ):
        return
    ids = [
        item["task_id"]
        for item in tasks
        if item.get("inject")
        and item.get("state") in task_store.TERMINAL_STATES
        and not (item.get("collected_at") or item.get("applied_at"))
    ]
    if ids:
        run.task_reads[call.tool_call_id] = ids


async def finish_task_read(call_id: str, success: bool) -> None:
    """An interrupted tool or lost response leaves the report available."""
    from . import task_store
    from .sessions.runtime import current_tool_run

    run = current_tool_run()
    if not run or not (ids := run.task_reads.pop(call_id, None)):
        return
    if success and not run.stopping:
        try:
            await task_store.mark_applied(ids, collected=True)
        except Exception:
            logging.getLogger(__name__).warning(
                "Could not acknowledge task results",
                exc_info=True,
            )


def register(entry: RunningTask) -> None:
    _REGISTRY[entry.task_id] = entry


def unregister(task_id: str) -> None:
    _REGISTRY.pop(task_id, None)


def get(task_id: str) -> Optional[RunningTask]:
    return _REGISTRY.get(task_id)


def snapshot() -> dict[str, RunningTask]:
    """Return a shallow copy so callers can iterate while tasks finish."""
    return dict(_REGISTRY)


def clear() -> None:
    """Drop every entry; used on shutdown and by tests."""
    _REGISTRY.clear()
    _CALLERS.clear()
