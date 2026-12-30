# -*- coding: utf-8 -*-
"""Persistent records for console background chat tasks.

``/console/chat/task`` used to keep its registry in a module-level dict, so
every task disappeared on restart. Records now live in
``WORKING_DIR/background_tasks.json`` with atomic writes, a cross-process
file lock, and a bounded size.

The only persisted lifecycle field is ``state``:

``running`` / ``completed`` / ``failed`` / ``cancelled`` / ``timed_out``

The legacy ``status`` field is not stored here; readers that need it compute
``running`` / ``finished`` from ``state``. This keeps one source of truth and
avoids a second, drift-prone state machine.

Concurrency: one ``asyncio.Lock`` per event loop serialises callers in this
process, and ``FileLock`` serialises read-modify-write cycles across
processes. Reads rely on atomic replacement and do not take the file lock.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Iterable, TypeVar

from filelock import FileLock

from ..constant import WORKING_DIR
from ..utils.io_utils import read_json, run_sync_io, write_json_atomic
from . import task_artifacts as _task_artifacts

logger = logging.getLogger(__name__)

_TASKS_PATH = WORKING_DIR / "background_tasks.json"
_MAX_TASKS = 2000
MAX_TASK_PAGE_SIZE = 200
_TERMINAL_TTL_SECONDS = 7 * 24 * 3600
_FILE_LOCK_TIMEOUT = 30.0

STATE_RUNNING = "running"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"
STATE_TIMED_OUT = "timed_out"

TERMINAL_STATES = frozenset(
    {
        STATE_COMPLETED,
        STATE_FAILED,
        STATE_CANCELLED,
        STATE_TIMED_OUT,
    },
)
ALL_STATES = frozenset({STATE_RUNNING, *TERMINAL_STATES})

NOTIFY_POLICY_USER = "user"
NOTIFY_POLICY_NONE = "none"
NOTIFY_POLICIES = frozenset({NOTIFY_POLICY_USER, NOTIFY_POLICY_NONE})


def is_notifiable_record(record: dict[str, Any]) -> bool:
    """Return whether a stored task record may trigger a notification."""
    return record.get("notify_policy") == NOTIFY_POLICY_USER


# asyncio locks are bound to the loop that first uses them. The server runs
# one loop, but tests and embedders may drive these coroutines from several
# loops in one process, so the lock is created per loop instead of import.
_LOCK: asyncio.Lock | None = None
_LOCK_LOOP: asyncio.AbstractEventLoop | None = None

_T = TypeVar("_T")


def _lock() -> asyncio.Lock:
    global _LOCK, _LOCK_LOOP
    loop = asyncio.get_running_loop()
    if _LOCK is None or _LOCK_LOOP is not loop:
        _LOCK = asyncio.Lock()
        _LOCK_LOOP = loop
    return _LOCK


def _sort_key(item: dict[str, Any]) -> tuple[float, str]:
    return (
        float(item.get("created_at") or 0),
        str(item.get("task_id") or ""),
    )


def _lock_path() -> Path:
    return _TASKS_PATH.with_name(_TASKS_PATH.name + ".lock")


def _move_corrupt_store_aside(reason: str) -> None:
    """Rename the current store file so its contents stay recoverable."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    quarantine = _TASKS_PATH.with_name(
        f"{_TASKS_PATH.name}.corrupt-{stamp}",
    )
    counter = 1
    while quarantine.exists():
        quarantine = _TASKS_PATH.with_name(
            f"{_TASKS_PATH.name}.corrupt-{stamp}-{counter}",
        )
        counter += 1
    try:
        os.replace(_TASKS_PATH, quarantine)
    except FileNotFoundError:
        return
    except OSError:
        logger.warning(
            "Failed to quarantine corrupt background task store %s",
            _TASKS_PATH,
            exc_info=True,
        )
        return
    logger.warning(
        "Quarantined corrupt background task store %s as %s: %s",
        _TASKS_PATH,
        quarantine,
        reason,
    )


def _quarantine_corrupt_store(reason: str, *, locked: bool) -> None:
    """Move a corrupt store aside instead of letting the next save wipe it.

    Mutators already hold the cross-process lock. Readers take the lock
    and re-check first, so a concurrent writer that already repaired the
    file cannot have its replacement quarantined.
    """
    if locked:
        _move_corrupt_store_aside(reason)
        return
    lock_path = _lock_path()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(lock_path), timeout=_FILE_LOCK_TIMEOUT):
        try:
            data = read_json(_TASKS_PATH)
        except ValueError:
            pass
        except OSError:
            return
        else:
            if isinstance(data, list):
                return
        _move_corrupt_store_aside(reason)


def _load_tasks(*, locked: bool = False) -> list[dict[str, Any]]:
    if not _TASKS_PATH.exists():
        return []
    try:
        data = read_json(_TASKS_PATH)
    except ValueError as exc:
        logger.warning(
            "Failed to load background tasks from %s: %s",
            _TASKS_PATH,
            exc,
        )
        _quarantine_corrupt_store(
            f"invalid JSON: {exc}",
            locked=locked,
        )
        return []
    except OSError as exc:
        logger.warning(
            "Failed to load background tasks from %s: %s",
            _TASKS_PATH,
            exc,
        )
        return []
    if not isinstance(data, list):
        logger.warning(
            "Background task store %s is not a list",
            _TASKS_PATH,
        )
        _quarantine_corrupt_store(
            "top-level value is not a list",
            locked=locked,
        )
        return []
    return [item for item in data if isinstance(item, dict)]


def _save_tasks(tasks: list[dict[str, Any]]) -> None:
    write_json_atomic(
        _TASKS_PATH,
        tasks,
        sort_keys=True,
        retry_windows_replace=True,
    )


def _trim(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the newest ``_MAX_TASKS`` records, dropping terminal ones first."""
    if len(tasks) <= _MAX_TASKS:
        return tasks
    ordered = sorted(tasks, key=_sort_key, reverse=True)
    terminal = [
        item for item in ordered if item.get("state") in TERMINAL_STATES
    ]
    active = [
        item for item in ordered if item.get("state") not in TERMINAL_STATES
    ]
    keep = active + terminal[: max(_MAX_TASKS - len(active), 0)]
    return sorted(keep, key=_sort_key, reverse=True)


def _update_locked(
    mutator: Callable[[list[dict[str, Any]]], _T],
    after_save: Callable[[list[dict[str, Any]], _T], None] | None = None,
) -> _T:
    """Run one read-modify-write cycle under the cross-process lock.

    ``after_save`` runs while the lock is still held, with the post-trim
    task list that was just persisted, for cleanup that must not race a
    concurrent mutation.
    """
    _TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(_lock_path()), timeout=_FILE_LOCK_TIMEOUT):
        tasks = _load_tasks(locked=True)
        result = mutator(tasks)
        saved = _trim(tasks)
        _save_tasks(saved)
        if after_save is not None:
            after_save(saved, result)
        return result


async def _mutate(
    mutator: Callable[[list[dict[str, Any]]], _T],
    *,
    after_save: Callable[[list[dict[str, Any]], _T], None] | None = None,
) -> _T:
    async with _lock():
        return await run_sync_io(
            _update_locked,
            mutator,
            after_save,
        )


def _encode_cursor(item: dict[str, Any]) -> str:
    payload = json.dumps(
        {
            "created_at": float(item.get("created_at") or 0),
            "task_id": str(item.get("task_id") or ""),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[float, str]:
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        data = json.loads(
            base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"),
        )
        return float(data["created_at"]), str(data["task_id"])
    except (
        KeyError,
        TypeError,
        ValueError,
        UnicodeDecodeError,
        binascii.Error,
    ) as exc:
        raise ValueError("invalid task cursor") from exc


def new_task_record(
    *,
    task_id: str,
    caller_session_id: str | None = None,
    caller_agent_id: str | None = None,
    caller_user_id: str | None = None,
    caller_channel: str | None = None,
    target_session_id: str | None = None,
    target_chat_id: str | None = None,
    target_agent_id: str | None = None,
    title: str = "",
    parent_task_id: str | None = None,
    root_task_id: str | None = None,
    depth: int = 0,
    client_request_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    timeout_s: float | None = None,
    notify_policy: str = NOTIFY_POLICY_NONE,
    state: str = STATE_RUNNING,
) -> dict[str, Any]:
    """Build a record with all lifecycle fields present.

    Ownership and parent/root values are expected to be derived by the
    caller from the authenticated session; they are not accepted from the
    request body directly. ``notify_policy`` is likewise server-derived;
    the default is fail-closed so only an explicit ``user`` policy can
    trigger a completion notification.
    """
    if notify_policy not in NOTIFY_POLICIES:
        raise ValueError(f"invalid notify_policy: {notify_policy}")
    now = time.time()
    return {
        "task_id": task_id,
        "client_request_id": client_request_id,
        "parent_task_id": parent_task_id,
        "root_task_id": root_task_id or parent_task_id or task_id,
        "depth": depth,
        "caller_session_id": caller_session_id,
        "caller_agent_id": caller_agent_id,
        "caller_user_id": caller_user_id,
        "caller_channel": caller_channel,
        "target_session_id": target_session_id,
        "target_chat_id": target_chat_id,
        "target_agent_id": target_agent_id,
        "title": title,
        "metadata": dict(metadata or {}),
        "notify_policy": notify_policy,
        "state": state,
        "result": None,
        "result_summary": None,
        "error": None,
        "artifacts": [],
        "timeout_s": timeout_s,
        "created_at": now,
        "started_at": now if state == STATE_RUNNING else None,
        "finished_at": None if state == STATE_RUNNING else now,
        "cancel_requested_at": None,
        "notified_at": None,
    }


def legacy_status(record: dict[str, Any]) -> str:
    """Project ``state`` onto the existing ``running`` / ``finished`` API."""
    return (
        STATE_RUNNING if record.get("state") == STATE_RUNNING else "finished"
    )


_TASK_VIEW_FIELDS = (
    "task_id",
    "client_request_id",
    "parent_task_id",
    "root_task_id",
    "depth",
    "title",
    "metadata",
    "state",
    "result_summary",
    "error",
    "artifacts",
    "timeout_s",
    "created_at",
    "started_at",
    "finished_at",
    "cancel_requested_at",
    "notified_at",
)


def task_view(
    record: dict[str, Any],
    *,
    include_status: bool = True,
    include_result: bool = False,
) -> dict[str, Any]:
    """Project one stored record onto the public API shape.

    ``status`` is the compatibility projection of ``state`` and is only
    included on the existing detail endpoint. The list endpoint is new and
    returns ``state`` only.
    """
    view = {field: record.get(field) for field in _TASK_VIEW_FIELDS}
    view["metadata"] = dict(view.get("metadata") or {})
    view["artifacts"] = list(view.get("artifacts") or [])
    if include_status:
        view["status"] = legacy_status(record)
    if include_result:
        view["result"] = record.get("result")
    return view


def summarize_result(
    result: Any,
    *,
    limit: int = 280,
) -> str | None:
    """Return a short human-readable summary of a task result."""
    if not isinstance(result, dict):
        return None
    if result.get("status") == "failed":
        error = result.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        text = str(message or "Task failed")
    else:
        text = ""
        output = result.get("output")
        last = output[-1] if isinstance(output, list) and output else None
        if isinstance(last, dict):
            content = last.get("content")
            if isinstance(content, list):
                parts = [
                    str(item.get("text") or "")
                    for item in content
                    if isinstance(item, dict) and item.get("type") == "text"
                ]
                text = "\n".join(parts).strip()
        text = text or "Task completed"
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3]}..."


async def create_task(
    record: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Insert a record, enforcing the idempotency key.

    Returns ``(record, created)``. A repeated
    ``(caller_session_id, client_request_id)`` returns the existing record
    with ``created=False`` instead of inserting a duplicate.
    """
    task_id = str(record.get("task_id") or "")
    if not task_id:
        raise ValueError("task_id is required")
    caller_session_id = record.get("caller_session_id")
    client_request_id = record.get("client_request_id")

    def mutate(tasks: list[dict[str, Any]]) -> tuple[dict[str, Any], bool]:
        if client_request_id:
            for item in tasks:
                if (
                    item.get("caller_session_id") == caller_session_id
                    and item.get("client_request_id") == client_request_id
                ):
                    return item, False
        for item in tasks:
            if item.get("task_id") == task_id:
                raise ValueError(f"duplicate task_id: {task_id}")
        tasks.insert(0, record)
        return record, True

    return await _mutate(mutate)


async def get_task(task_id: str) -> dict[str, Any] | None:
    tasks = await run_sync_io(_load_tasks)
    for item in tasks:
        if item.get("task_id") == task_id:
            return item
    return None


async def get_tasks(
    task_ids: Iterable[str],
) -> dict[str, dict[str, Any]]:
    """Return the existing records, keyed by ``task_id``, in one read.

    Callers polling a whole batch (wait, event streams) use this instead
    of reloading the file once per id.
    """
    wanted = {str(task_id) for task_id in task_ids}
    if not wanted:
        return {}
    tasks = await run_sync_io(_load_tasks)
    return {
        item["task_id"]: item
        for item in tasks
        if item.get("task_id") in wanted
    }


async def update_task(
    task_id: str,
    **fields: Any,
) -> dict[str, Any] | None:
    """Merge non-lifecycle fields into one record.

    ``state`` changes must go through :func:`transition_task` so every
    terminal transition keeps its compare-and-set semantics.
    """
    if "state" in fields:
        raise ValueError("use transition_task for state changes")
    if "task_id" in fields:
        raise ValueError("task_id is immutable")

    def mutate(tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
        for item in tasks:
            if item.get("task_id") == task_id:
                item.update(fields)
                return item
        return None

    return await _mutate(mutate)


async def transition_task(
    task_id: str,
    *,
    to_state: str,
    expected_state: str = STATE_RUNNING,
    **fields: Any,
) -> tuple[dict[str, Any] | None, bool]:
    """Compare-and-set one lifecycle transition.

    Returns ``(record, changed)``. A missing task returns ``(None, False)``;
    a record already outside ``expected_state`` returns the current record
    with ``changed=False``. Only the first terminal writer wins.
    """
    if to_state not in TERMINAL_STATES:
        raise ValueError(f"not a terminal state: {to_state}")
    if "state" in fields or "task_id" in fields:
        raise ValueError("state and task_id are managed by transition_task")

    def mutate(
        tasks: list[dict[str, Any]],
    ) -> tuple[dict[str, Any] | None, bool]:
        for item in tasks:
            if item.get("task_id") != task_id:
                continue
            if item.get("state") != expected_state:
                return item, False
            item["state"] = to_state
            item["finished_at"] = time.time()
            item.update(fields)
            return item, True
        return None, False

    return await _mutate(mutate)


async def list_tasks(
    *,
    caller_session_id: str | None = None,
    state: str | None = None,
    parent_task_id: str | None = None,
    root_task_id: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Return newest-first records and a cursor for the next page."""
    tasks = await run_sync_io(_load_tasks)
    if caller_session_id:
        tasks = [
            item
            for item in tasks
            if item.get("caller_session_id") == caller_session_id
        ]
    if state:
        tasks = [item for item in tasks if item.get("state") == state]
    if parent_task_id:
        tasks = [
            item
            for item in tasks
            if item.get("parent_task_id") == parent_task_id
        ]
    if root_task_id:
        tasks = [
            item for item in tasks if item.get("root_task_id") == root_task_id
        ]

    tasks.sort(key=_sort_key, reverse=True)
    if cursor:
        cursor_key = _decode_cursor(cursor)
        tasks = [item for item in tasks if _sort_key(item) < cursor_key]

    page_size = max(0, min(int(limit), MAX_TASK_PAGE_SIZE))
    page = tasks[:page_size]
    next_cursor = (
        _encode_cursor(page[-1])
        if page_size > 0 and len(tasks) > page_size
        else None
    )
    return page, next_cursor


async def find_by_client_request(
    *,
    caller_session_id: str | None,
    client_request_id: str,
) -> dict[str, Any] | None:
    """Idempotency lookup for a retried submission."""
    if not client_request_id:
        return None
    tasks = await run_sync_io(_load_tasks)
    for item in tasks:
        if (
            item.get("client_request_id") == client_request_id
            and item.get("caller_session_id") == caller_session_id
        ):
            return item
    return None


async def list_notifiable(
    *,
    caller_session_id: str | None = None,
    limit: int | None = 500,
) -> list[dict[str, Any]]:
    """Return newest-first terminal records that still owe a notification.

    ``notified_at`` is the claim: a record owes exactly one notification
    once it reaches a terminal state, and the delivery sweep skips any
    record that already carries it. Records without a caller cannot be
    woken and are left alone. Only records whose server-derived
    ``notify_policy`` is ``user`` are notifiable; internal/nested tasks
    and legacy records missing the field are skipped (fail-closed).

    ``limit`` caps the returned records; ``None`` returns every retained
    pending record (the store keeps at most ``_MAX_TASKS``).
    """
    tasks = await run_sync_io(_load_tasks)
    pending = [
        item
        for item in tasks
        if item.get("state") in TERMINAL_STATES
        and not item.get("notified_at")
        and is_notifiable_record(item)
        and item.get("caller_session_id")
        and item.get("caller_agent_id")
        and (
            not caller_session_id
            or item.get("caller_session_id") == caller_session_id
        )
    ]
    pending.sort(key=_sort_key, reverse=True)
    if limit is None:
        return pending
    return pending[: max(0, min(int(limit), _MAX_TASKS))]


async def mark_notified(task_id: str, when: float | None = None) -> bool:
    """Claim the single completion notification for ``task_id``.

    Returns ``True`` only for the caller that flips ``notified_at`` from
    null on a terminal record whose ``notify_policy`` is ``user``, so
    duplicate delivery is impossible even when several delivery paths
    race and non-notifiable records can never be claimed.
    """

    def mutate(tasks: list[dict[str, Any]]) -> bool:
        for item in tasks:
            if item.get("task_id") != task_id:
                continue
            if item.get("state") not in TERMINAL_STATES:
                return False
            if not is_notifiable_record(item):
                return False
            if item.get("notified_at"):
                return False
            item["notified_at"] = when or time.time()
            return True
        return False

    return await _mutate(mutate)


async def release_notification(task_id: str) -> bool:
    """Release a notification claim so a later sweep can retry."""
    updated = await update_task(task_id, notified_at=None)
    return updated is not None


async def reconcile_running(reason: str = "process restarted") -> int:
    """Mark orphaned ``running`` records as failed on startup.

    A record can only be ``running`` while this process owns the asyncio
    task. After a restart nothing owns it, so leaving it ``running`` would
    make the caller poll forever.
    """
    now = time.time()

    def mutate(tasks: list[dict[str, Any]]) -> int:
        changed = 0
        for item in tasks:
            if item.get("state") != STATE_RUNNING:
                continue
            item["state"] = STATE_FAILED
            item["finished_at"] = now
            item["error"] = {"message": reason}
            item["result"] = {
                "status": "failed",
                "error": {"message": reason},
            }
            item["result_summary"] = reason
            changed += 1
        return changed

    return await _mutate(mutate)


def _is_purgeable(item: dict[str, Any], cutoff: float) -> bool:
    """A record is dropped once it is terminal and older than the cutoff."""
    if item.get("state") not in TERMINAL_STATES:
        return False
    finished = item.get("finished_at") or item.get("created_at") or 0
    return finished < cutoff


async def purge_expired(ttl_seconds: int = _TERMINAL_TTL_SECONDS) -> int:
    """Drop terminal records older than ``ttl_seconds``; returns the count.

    Artifacts of removed records are deleted too, and artifact
    directories with no surviving record are swept, so spilled results do
    not outlive their task.
    """
    cutoff = time.time() - ttl_seconds

    def mutate(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        removed = [item for item in tasks if _is_purgeable(item, cutoff)]
        if removed:
            dropped = {id(item) for item in removed}
            tasks[:] = [item for item in tasks if id(item) not in dropped]
        return removed

    def cleanup(
        saved: list[dict[str, Any]],
        removed: list[dict[str, Any]],
    ) -> None:
        # Runs under the same lock as the record removal, so a task
        # created concurrently cannot have its artifact swept as an
        # orphan between the save and the sweep.
        if not removed:
            return
        for item in removed:
            _task_artifacts.delete_task_artifacts_sync(
                str(item.get("task_id") or ""),
            )
        _task_artifacts.cleanup_orphans_sync(
            {str(item.get("task_id") or "") for item in saved},
        )

    removed = await _mutate(mutate, after_save=cleanup)
    return len(removed)


PURGE_INTERVAL_SECONDS = 3600.0


async def run_purge_loop(
    interval_seconds: float = PURGE_INTERVAL_SECONDS,
) -> None:
    """Periodic retention loop; started by the app lifespan."""
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            removed = await purge_expired()
            if removed:
                logger.info(
                    "Purged %d expired background task(s)",
                    removed,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "Background task purge failed",
                exc_info=True,
            )
