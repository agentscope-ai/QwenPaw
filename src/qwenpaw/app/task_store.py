# -*- coding: utf-8 -*-
"""Persistent records for console background chat tasks.

``/console/chat/task`` used to keep its registry in a module-level dict, so
every task disappeared on restart and ``check_agent_task`` answered 404 for
a task that had already produced a result. Records now live in
``WORKING_DIR/background_tasks.json`` with atomic writes and a bounded size,
mirroring :mod:`qwenpaw.app.inbox_store`.

The store also records which session submitted the task
(``caller_session_id``) so the caller can list its own tasks and the router
can notify it on completion.

Concurrency: one ``asyncio.Lock`` per process. A multi-worker deployment
needs a database-backed implementation; the function signatures here are
the seam for that swap.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ..constant import WORKING_DIR
from ..utils.io_utils import read_json, run_sync_io, write_json_atomic

logger = logging.getLogger(__name__)

_TASKS_PATH = WORKING_DIR / "background_tasks.json"
_MAX_TASKS = 2000
# asyncio locks are bound to the loop that first uses them. The server runs
# a single loop, but tests (and embedders such as TestClient portals) may
# drive these coroutines from several loops in one process, so the lock is
# created per loop instead of at import time.
_LOCK: asyncio.Lock | None = None
_LOCK_LOOP: asyncio.AbstractEventLoop | None = None


def _lock() -> asyncio.Lock:
    global _LOCK, _LOCK_LOOP
    loop = asyncio.get_running_loop()
    if _LOCK is None or _LOCK_LOOP is not loop:
        _LOCK = asyncio.Lock()
        _LOCK_LOOP = loop
    return _LOCK


_TERMINAL_STATUSES = {"finished"}


def _load_tasks() -> list[dict[str, Any]]:
    if not _TASKS_PATH.exists():
        return []
    try:
        data = read_json(_TASKS_PATH)
    except (ValueError, OSError) as exc:
        logger.warning(
            "Failed to load background tasks from %s: %s",
            _TASKS_PATH,
            exc,
        )
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _save_tasks(tasks: list[dict[str, Any]]) -> None:
    write_json_atomic(_TASKS_PATH, tasks, sort_keys=True)


def _trim(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the newest ``_MAX_TASKS`` records, dropping finished ones first."""
    if len(tasks) <= _MAX_TASKS:
        return tasks
    finished = [
        item for item in tasks if item.get("status") in _TERMINAL_STATUSES
    ]
    running = [
        item for item in tasks if item.get("status") not in _TERMINAL_STATUSES
    ]
    keep = running + finished[: max(_MAX_TASKS - len(running), 0)]
    return sorted(
        keep,
        key=lambda item: item.get("created_at") or 0,
        reverse=True,
    )


async def create_task(record: dict[str, Any]) -> dict[str, Any]:
    """Insert a task record (newest first) and return it."""
    async with _lock():
        tasks = await run_sync_io(_load_tasks)
        tasks.insert(0, record)
        await run_sync_io(_save_tasks, _trim(tasks))
    return record


async def get_task(task_id: str) -> dict[str, Any] | None:
    async with _lock():
        tasks = await run_sync_io(_load_tasks)
    for item in tasks:
        if item.get("task_id") == task_id:
            return item
    return None


async def update_task(task_id: str, **fields: Any) -> dict[str, Any] | None:
    """Merge ``fields`` into one record; returns the updated record."""
    async with _lock():
        tasks = await run_sync_io(_load_tasks)
        target: dict[str, Any] | None = None
        for item in tasks:
            if item.get("task_id") == task_id:
                item.update(fields)
                target = item
                break
        if target is not None:
            await run_sync_io(_save_tasks, tasks)
    return target


async def list_tasks(
    *,
    caller_session_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return newest-first records, optionally scoped to one caller."""
    async with _lock():
        tasks = await run_sync_io(_load_tasks)
    if caller_session_id:
        tasks = [
            item
            for item in tasks
            if item.get("caller_session_id") == caller_session_id
        ]
    if status:
        tasks = [item for item in tasks if item.get("status") == status]
    return tasks[: max(limit, 0)]


async def find_by_client_request(
    *,
    caller_session_id: str | None,
    client_request_id: str,
) -> dict[str, Any] | None:
    """Idempotency lookup for a retried submission."""
    if not client_request_id:
        return None
    async with _lock():
        tasks = await run_sync_io(_load_tasks)
    for item in tasks:
        if (
            item.get("client_request_id") == client_request_id
            and item.get("caller_session_id") == caller_session_id
        ):
            return item
    return None


async def mark_notified(task_id: str, when: float | None = None) -> bool:
    """Claim the single completion notification for ``task_id``.

    Returns ``True`` only for the caller that flips ``notified_at`` from
    null, so duplicate delivery is impossible even when several delivery
    paths race.
    """
    async with _lock():
        tasks = await run_sync_io(_load_tasks)
        for item in tasks:
            if item.get("task_id") != task_id:
                continue
            if item.get("notified_at"):
                return False
            item["notified_at"] = when or time.time()
            await run_sync_io(_save_tasks, tasks)
            return True
    return False


async def reconcile_running(reason: str = "process restarted") -> int:
    """Mark orphaned ``running`` records as failed on startup.

    A record can only be ``running`` while this process owns the asyncio
    task. After a restart nothing owns it, so leaving it ``running`` would
    make the caller poll forever.
    """
    changed = 0
    async with _lock():
        tasks = await run_sync_io(_load_tasks)
        for item in tasks:
            if item.get("status") != "running":
                continue
            item.update(
                {
                    "status": "finished",
                    "result_status": "failed",
                    "finished_at": time.time(),
                    "result": {
                        "status": "failed",
                        "error": {"message": reason},
                    },
                },
            )
            changed += 1
        if changed:
            await run_sync_io(_save_tasks, tasks)
    return changed


async def purge_expired(ttl_seconds: int = 7 * 24 * 3600) -> int:
    """Drop terminal records older than ``ttl_seconds``; returns the count."""
    cutoff = time.time() - ttl_seconds
    async with _lock():
        tasks = await run_sync_io(_load_tasks)
        kept = [
            item
            for item in tasks
            if item.get("status") not in _TERMINAL_STATUSES
            or (item.get("finished_at") or item.get("created_at") or 0)
            >= cutoff
        ]
        removed = len(tasks) - len(kept)
        if removed:
            await run_sync_io(_save_tasks, kept)
    return removed
