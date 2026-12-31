# -*- coding: utf-8 -*-
"""Background tasks shared by sessions and external callers.

Each task has one durable JSON record in SQLite. Indexed projections narrow
reads, while admission, terminal transitions and group claims run under the
same writer lock as artifact cleanup. Import the previous JSON file once.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import sqlite3
import time
import zlib
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, TypeVar

from filelock import FileLock

from ..constant import WORKING_DIR
from ..utils.io_utils import read_json, run_sync_io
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
_NOTIFICATION_EVENT: asyncio.Event | None = None
_NOTIFICATION_LOOP: asyncio.AbstractEventLoop | None = None


def notification_event() -> asyncio.Event:
    """Coalesce local terminal writes. The store remains authoritative."""
    global _NOTIFICATION_EVENT, _NOTIFICATION_LOOP
    loop = asyncio.get_running_loop()
    if _NOTIFICATION_EVENT is None or _NOTIFICATION_LOOP is not loop:
        _NOTIFICATION_LOOP = loop
        _NOTIFICATION_EVENT = asyncio.Event()
    return _NOTIFICATION_EVENT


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


def _legacy_records() -> tuple[list[dict], str | None]:
    """Decode without changing the source until the import commits."""
    try:
        data = read_json(_TASKS_PATH)
    except ValueError as exc:
        return [], str(exc)
    if not isinstance(data, list):
        return [], "expected a list"
    valid = {}
    for item in data:
        if (
            isinstance(item, dict)
            and isinstance(item.get("task_id"), str)
            and item["task_id"]
        ):
            valid.setdefault(item["task_id"], item)
    reason = (
        "missing or duplicate task identity"
        if len(valid) != len(data)
        else None
    )
    tasks = list(valid.values())
    for item in tasks:
        # Only an explicit null v2 claim permits a report. A timestamp
        # may represent work that already ran. Never replay it.
        pending = (
            is_notifiable_record(item)
            and "notified_at" in item
            and item["notified_at"] is None
            and item.get("caller_channel") == "console"
            and all(item.get(key) for key in _CALLER_FIELDS)
        )
        item.update(
            notify=False,
            inject=False,
            auto_report=pending,
            follow_up=pending,
            follow_up_started_at=None,
        )
    return tasks, reason


def _database_path():
    return _TASKS_PATH.with_suffix(".sqlite3")


def _encode(item):
    # Small records repeat the same keys. Compress each independently to
    # keep point reads cheap, including for tasks with large outputs.
    raw = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
    return zlib.compress(raw.encode(), level=1)


def _decode(raw):
    return json.loads(zlib.decompress(raw))


def _write(db, item, previous=None):
    encoded = _encode(item)
    if encoded == previous:
        return

    # Index candidates only. The sweep still checks live ownership, expiry
    # and the parent's state in the same snapshot.
    finished = _finished_at(item)
    pending = (
        finished is not None
        and not item.get("revoked_at")
        and (
            _can_notify(item, False)
            or _can_notify(item, True)
            or (not item.get("event_handled") and _uncollected(item))
        )
    )
    db.execute(
        "INSERT OR REPLACE INTO tasks"
        "(task_id, created, session, request, parent, root, "
        "finished, pending, record) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (
            item["task_id"],
            item.get("created_at") or 0,
            item.get("caller_session_id"),
            item.get("client_request_id"),
            item.get("parent_task_id"),
            item.get("root_task_id"),
            finished,
            bool(pending),
            encoded,
        ),
    )


def _initialize(db):
    # The schema and import commit together, even on concurrent first use.
    if db.execute("PRAGMA user_version").fetchone()[0]:
        return
    with FileLock(str(_lock_path()), timeout=_FILE_LOCK_TIMEOUT), db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0]:
            return
        db.execute(
            "CREATE TABLE tasks(task_id TEXT PRIMARY KEY, created REAL, "
            "session TEXT, request TEXT, parent TEXT, root TEXT, "
            "finished REAL, pending INTEGER, record BLOB)",
        )
        for name, columns in (
            ("age", "created, task_id"),
            ("request", "request, session"),
            ("caller", "session, created, task_id"),
            ("retention", "finished"),
            ("delivery", "pending"),
            ("children", "parent"),
            ("tree", "root"),
        ):
            db.execute(f"CREATE INDEX {name} ON tasks({columns})")
        migrate = _TASKS_PATH.exists()
        legacy, reason = _legacy_records() if migrate else ([], None)
        for item in legacy:
            _write(db, item)
        if db.execute("SELECT count(*) FROM tasks").fetchone()[0] != len(
            legacy,
        ):
            raise ValueError("Incomplete task migration")
        db.execute("PRAGMA user_version = 1")
        db.commit()
        # A failed transaction leaves the original intact. Keeping a second
        # live copy after commit would bypass retention and permit replay.
        if reason is not None:
            _move_corrupt_store_aside(reason)
        elif migrate:
            try:
                _TASKS_PATH.unlink()
            except OSError:
                logger.warning(
                    "Could not remove migrated task file",
                    exc_info=True,
                )


@contextmanager
def _database():
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.touch(mode=0o600)
    with closing(sqlite3.connect(path, timeout=_FILE_LOCK_TIMEOUT)) as db:
        _initialize(db)
        yield db


def _read(where="1", args=(), caller=None, state=None, limit=None):
    with _database() as db:
        rows = db.execute(
            f"SELECT record FROM tasks WHERE {where} "
            "ORDER BY created DESC, task_id DESC",
            args,
        )
        result = []
        for (raw,) in rows:
            item = _decode(raw)
            if caller and not same_caller(item, caller):
                continue
            if state and item.get("state") != state:
                continue
            result.append(item)
            if limit and len(result) >= limit:
                break
        return result


@contextmanager
def _writer():
    # Keep the file lock through artifact removal, which is outside SQLite.
    with _database() as db, FileLock(
        str(_lock_path()),
        timeout=_FILE_LOCK_TIMEOUT,
    ), db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def _remove(db, rows):
    """Commit removal before reclaiming artifacts."""
    db.executemany("DELETE FROM tasks WHERE task_id=?", rows)
    db.commit()
    for (task_id,) in rows:
        _task_artifacts.delete_task_artifacts_sync(task_id)


def _update_locked(mutator, where, args):
    with _writer() as db:
        before = dict(
            db.execute(
                f"SELECT task_id, record FROM tasks WHERE {where}",
                args,
            ),
        )
        tasks = [_decode(raw) for raw in before.values()]
        result = mutator(tasks)
        for item in tasks:
            _write(db, item, before.get(item["task_id"]))
        # Running tasks can temporarily exceed the cap. Recheck when they
        # finish, even if no more submissions arrive.
        excess = (
            db.execute("SELECT count(*) FROM tasks").fetchone()[0] - _MAX_TASKS
        )
        if excess > 0:
            _remove(
                db,
                db.execute(
                    "SELECT task_id FROM tasks WHERE finished IS NOT NULL "
                    "ORDER BY created, task_id LIMIT ?",
                    (excess,),
                ).fetchall(),
            )
        return result


async def _mutate(
    mutator: Callable[[list[dict[str, Any]]], _T],
    where: str = "1",
    args: tuple = (),
) -> _T:
    async with _lock():
        return await run_sync_io(_update_locked, mutator, where, args)


def _members(ids):
    return "task_id IN (SELECT value FROM json_each(?))", (
        json.dumps(list(ids)),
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


def from_private_review(record: dict) -> bool:
    """Older event delegations recorded only the triggering subscriptions."""
    return record.get("private_review", bool(record.get("trigger_path")))


def new_task_record(
    *,
    task_id: str,
    caller_session_id: str | None = None,
    caller_agent_id: str | None = None,
    caller_user_id: str | None = None,
    caller_channel: str | None = None,
    caller_chat_id: str | None = None,
    inject: bool = False,
    notify: bool = False,
    follow_up: bool = False,
    auto_report: bool = False,
    source: str = "console",
    target_session_id: str | None = None,
    target_chat_id: str | None = None,
    target_user_id: str | None = None,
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
    trigger_path: tuple[str, ...] = (),
    private_review: bool = False,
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
        "caller_chat_id": caller_chat_id,
        "inject": inject,
        "trigger_path": list(trigger_path),
        "private_review": private_review,
        "notify": notify,
        "follow_up": follow_up,
        "auto_report": auto_report,
        "source": source,
        "applied_at": None,
        "collected_at": None,
        "wake_started_at": None,
        "follow_up_claimed_at": None,
        "follow_up_started_at": None,
        "target_session_id": target_session_id,
        "target_chat_id": target_chat_id,
        "target_user_id": target_user_id,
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
    "wake_started_at",
    "follow_up_claimed_at",
    "follow_up_started_at",
    "applied_at",
    "collected_at",
    "revoked_at",
    "inject",
    "notify",
    "follow_up",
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


_CALLER_FIELDS = (
    "caller_agent_id",
    "caller_session_id",
    "caller_user_id",
    "caller_channel",
)


def same_caller(record: dict, caller: dict) -> bool:
    """The root conversation and the agent executing work are not owners."""
    return all(
        record.get(key) == caller.get(key) for key in _CALLER_FIELDS
    ) and (
        not record.get("caller_chat_id")
        or "caller_chat_id" not in caller
        or record["caller_chat_id"] == caller.get("caller_chat_id")
    )


class InactiveParentError(ValueError):
    """The parent closed while its child was being admitted."""


async def create_task(
    record: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Insert a record, enforcing the idempotency key.

    Returns ``(record, created)``. A repeated
    client request ID from the same caller returns the existing record
    with ``created=False`` instead of inserting a duplicate.
    """
    task_id = str(record.get("task_id") or "")
    if not task_id:
        raise ValueError("task_id is required")
    client_request_id = record.get("client_request_id")

    def mutate(tasks: list[dict[str, Any]]) -> tuple[dict[str, Any], bool]:
        if client_request_id:
            for item in tasks:
                if (
                    same_caller(item, record)
                    and item.get("client_request_id") == client_request_id
                ):
                    return item, False
        # A concurrent cascade either sees this child or wins the lock first.
        parent = record.get("parent_task_id")
        if (
            parent
            and record.get("source") == "agent"
            and not any(
                item["task_id"] == parent
                and item.get("state") == STATE_RUNNING
                and not item.get("revoked_at")
                for item in tasks
            )
        ):
            raise InactiveParentError("Parent task is no longer active")
        for item in tasks:
            if item.get("task_id") == task_id:
                raise ValueError(f"duplicate task_id: {task_id}")
        tasks.insert(0, record)
        return record, True

    return await _mutate(
        mutate,
        "task_id IN (?,?) OR (request=? AND session IS ?)",
        (
            task_id,
            record.get("parent_task_id"),
            client_request_id or None,
            record.get("caller_session_id"),
        ),
    )


async def get_task(task_id: str) -> dict[str, Any] | None:
    tasks = await run_sync_io(_read, "task_id=?", (task_id,))
    return tasks[0] if tasks else None


async def get_tasks(task_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Read a batch from the same snapshot."""
    tasks = await run_sync_io(_read, *_members(task_ids))
    return {item["task_id"]: item for item in tasks}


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

    return await _mutate(mutate, "task_id=?", (task_id,))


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

    result, changed = await _mutate(mutate, "task_id=?", (task_id,))
    if (
        changed
        and result
        and any(result.get(key) for key in ("inject", "notify", "follow_up"))
    ):
        notification_event().set()
    return result, changed


async def list_tasks(
    *,
    caller_session_id: str | None = None,
    caller: dict | None = None,
    state: str | None = None,
    parent_task_id: str | None = None,
    root_task_id: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Return newest-first records and a cursor for the next page."""
    filters = []
    args = []
    for field, value in (
        (
            "session",
            caller_session_id or (caller or {}).get("caller_session_id"),
        ),
        ("parent", parent_task_id),
        ("root", root_task_id),
    ):
        if value:
            filters.append(f"{field}=?")
            args.append(value)
    if state in ALL_STATES:
        filters.append(
            "finished IS NULL"
            if state == STATE_RUNNING
            else "finished IS NOT NULL",
        )
    if cursor:
        filters.append("(created, task_id) < (?, ?)")
        args.extend(_decode_cursor(cursor))
    page_size = max(0, min(int(limit), MAX_TASK_PAGE_SIZE))
    tasks = await run_sync_io(
        _read,
        " AND ".join(filters) or "1",
        args,
        caller,
        state,
        page_size + 1,
    )
    page = tasks[:page_size]
    next_cursor = (
        _encode_cursor(page[-1])
        if page_size > 0 and len(tasks) > page_size
        else None
    )
    return page, next_cursor


async def counted_task_page(
    caller_session_id: str,
    matches: Callable[[dict[str, Any]], bool],
    limit: int,
    cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None, int]:
    """Count all matches in one snapshot, retaining only the requested page."""
    before = _decode_cursor(cursor) if cursor else None

    def read():
        page = []
        total = 0
        next_cursor = None
        with _database() as db:
            rows = db.execute(
                "SELECT record FROM tasks WHERE session=? "
                "ORDER BY created DESC, task_id DESC",
                (caller_session_id,),
            )
            for (raw,) in rows:
                item = _decode(raw)
                if not matches(item):
                    continue
                total += 1
                if before and _sort_key(item) >= before:
                    continue
                if len(page) < limit:
                    page.append(item)
                elif page and not next_cursor:
                    next_cursor = _encode_cursor(page[-1])
        return page, next_cursor, total

    return await run_sync_io(read)


async def find_by_client_request(
    *,
    caller_session_id: str | None,
    client_request_id: str,
    caller: dict | None = None,
) -> dict[str, Any] | None:
    """Idempotency lookup for a retried submission."""
    if not client_request_id:
        return None
    tasks = await run_sync_io(
        _read,
        "request=? AND session IS ?",
        (client_request_id, caller_session_id),
        caller,
    )
    return tasks[0] if tasks else None


async def revoke_caller(
    agent_id: str,
    chat_ids: set[str] | None = None,
) -> None:
    """Retire deleted callers without removing task history."""
    if not _TASKS_PATH.exists() and not _database_path().exists():
        return

    def revoke(tasks):
        now = time.time()
        for item in tasks:
            if (
                item.get("caller_agent_id") == agent_id
                and (
                    chat_ids is None or item.get("caller_chat_id") in chat_ids
                )
                and not item.get("revoked_at")
            ):
                item["revoked_at"] = now

    await _mutate(revoke)
    notification_event().set()


async def set_task_follow_up(
    task_id: str,
    caller: dict,
    enabled: bool,
) -> bool:
    """Change a live direct delegation before it can dispatch a result."""

    def mutate(tasks):
        for item in tasks:
            if item["task_id"] != task_id:
                continue
            if (
                item.get("state") != STATE_RUNNING
                or item.get("source") != "agent"
                or item.get("parent_task_id")
                or item.get("revoked_at")
                or not (item.get("inject") or item.get("follow_up"))
                or not item.get("caller_chat_id")
                or not same_caller(item, caller)
            ):
                return False
            # An existing delegation keeps its passive result when the
            # operator withdraws permission to start another turn.
            item["auto_report"] = False
            item["follow_up"] = enabled
            return True
        return False

    return await _mutate(mutate, "task_id=?", (task_id,))


def _uncollected(item: dict) -> bool:
    return (
        item.get("inject") is True
        and not item.get("follow_up")
        and item.get("state") in TERMINAL_STATES
        and item["state"] != STATE_CANCELLED
        and not item.get("applied_at")
        and not item.get("collected_at")
    )


def _pending_result(item: dict, by_id: dict, cutoff: float) -> bool:
    return _uncollected(item) and _delegation_valid(item, by_id, cutoff)


def _delegation_valid(item: dict, by_id: dict, cutoff: float) -> bool:
    parent = item.get("parent_task_id")
    return (
        (item.get("inject") is True or item.get("follow_up") is True)
        and item["state"] != STATE_CANCELLED
        and not item.get("revoked_at")
        and all(item.get(field) for field in _CALLER_FIELDS)
        and bool(item.get("caller_chat_id") and item.get("target_agent_id"))
        and not _is_purgeable(item, cutoff)
        and (
            not parent
            or (
                parent in by_id
                and by_id[parent].get("state")
                not in {STATE_CANCELLED, STATE_TIMED_OUT}
                and not by_id[parent].get("revoked_at")
            )
        )
    )


async def can_delegate(
    task_id: str,
    parent_task_id: str | None,
    require_running: bool = False,
) -> bool:
    """Recheck a queued message against cancellation, revocation and expiry."""
    records = await get_tasks([task_id, parent_task_id or ""])
    current = records.get(task_id)
    return bool(
        current
        and current.get("source") == "agent"
        and (
            current["state"] == STATE_RUNNING
            or (not require_running and current["state"] == STATE_COMPLETED)
        )
        and _delegation_valid(
            current,
            records,
            time.time() - _TERMINAL_TTL_SECONDS,
        ),
    )


async def can_apply_result(record: dict, reviewing: bool = False) -> bool:
    """Reading the report during a started review does not revoke its grant."""
    task_id = record["task_id"]
    records = await get_tasks([task_id, record.get("parent_task_id") or ""])
    current = records.get(task_id)
    return (
        current is not None
        and same_caller(current, record)
        and all(
            current.get(key) == record.get(key)
            for key in (
                "caller_chat_id",
                "target_agent_id",
                "state",
                "parent_task_id",
            )
        )
        and (reviewing or _uncollected(current))
        and _delegation_valid(
            current,
            records,
            time.time() - _TERMINAL_TTL_SECONDS,
        )
    )


async def mark_applied(
    task_ids: Iterable[str],
    collected: bool = False,
) -> None:
    """Retire passive delivery after use or explicit retrieval."""
    applied = set(task_ids)
    timestamp = "collected_at" if collected else "applied_at"

    def mutate(tasks):
        now = time.time()
        for item in tasks:
            if (
                item.get("task_id") in applied
                and item.get("inject") is True
                and item.get("state") in TERMINAL_STATES
                and not item.get(timestamp)
            ):
                item[timestamp] = now

    if applied:
        await _mutate(mutate, *_members(applied))


def report_is_live(item: dict) -> bool:
    """A completed task can be reported once while its grant remains live."""
    return (
        not item.get("revoked_at")
        and not _is_purgeable(item, time.time() - _TERMINAL_TTL_SECONDS)
        and (
            # The review itself may fetch full results before notifying.
            bool(item.get("follow_up_started_at"))
            or not (item.get("collected_at") or item.get("applied_at"))
        )
    )


def _can_notify(item: dict, follow_up: bool) -> bool:
    if item.get("revoked_at"):
        return False
    if (not follow_up or item.get("auto_report")) and not is_notifiable_record(
        item,
    ):
        return False
    if not follow_up:
        return item.get("notify") is True and not item.get("notified_at")
    if item.get("follow_up_claimed_at"):
        return False
    if item.get("auto_report") and not item.get("notify"):
        # Cancellation has no job event or passive result to route first.
        ready = item.get("follow_up") or item.get("state") == STATE_CANCELLED
        return bool(ready and report_is_live(item))
    if not item.get("follow_up"):
        return False
    return item.get("state") not in {STATE_CANCELLED, STATE_TIMED_OUT}


async def pending_agent_results(caller: dict) -> list[dict]:
    """Results for an active caller that cannot wait for its own idle report."""
    tasks = await run_sync_io(
        _read,
        "session=? AND pending=1",
        (caller["caller_session_id"],),
        caller,
    )
    parents = {
        item["parent_task_id"] for item in tasks if item.get("parent_task_id")
    }
    by_id = await get_tasks(parents) if parents else {}
    cutoff = time.time() - _TERMINAL_TTL_SECONDS
    return [
        item
        for item in tasks
        if item.get("source") == "agent"
        and item.get("caller_chat_id") == caller["caller_chat_id"]
        and item.get("inject")
        and not from_private_review(item)
        and not item.get("event_handled")
        and (
            _pending_result(item, by_id, cutoff)
            or (_can_notify(item, True) and report_is_live(item))
        )
    ]


async def list_notifiable(
    *,
    caller_session_id: str | None = None,
    limit: int = _MAX_TASKS,
) -> list[dict[str, Any]]:
    """Return terminal tasks with only still-pending delivery flags enabled.

    The sweep needs the entire retained set so busy callers cannot hide
    other callers behind a page boundary.
    """
    tasks = await run_sync_io(
        _read,
        "pending=1 OR task_id IN (SELECT parent FROM tasks "
        "WHERE pending=1 AND parent IS NOT NULL)",
    )
    by_id = {item["task_id"]: item for item in tasks}
    cutoff = time.time() - _TERMINAL_TTL_SECONDS
    pending = []
    for item in tasks:
        if (
            item.get("state") not in TERMINAL_STATES
            or not item.get("caller_session_id")
            or not item.get("caller_agent_id")
            or (
                caller_session_id
                and item["caller_session_id"] != caller_session_id
            )
        ):
            continue
        inject = not item.get("event_handled") and _pending_result(
            item,
            by_id,
            cutoff,
        )
        notify = _can_notify(item, False)
        follow_up = _can_notify(item, True)
        if inject or notify or follow_up:
            pending.append(
                dict(item, inject=inject, notify=notify, follow_up=follow_up),
            )
    pending.sort(key=_sort_key, reverse=True)
    return pending[: max(0, min(int(limit), _MAX_TASKS))]


def _wake_fields(follow_up: bool) -> tuple[str, str]:
    if follow_up:
        return "follow_up_claimed_at", "follow_up_started_at"
    return "notified_at", "wake_started_at"


async def mark_notified(
    task_id: str,
    when: float | None = None,
    follow_up: bool = False,
) -> bool:
    """Claim one notification or follow-up independently of other outputs."""
    claim, _ = _wake_fields(follow_up)

    def mutate(tasks: list[dict[str, Any]]) -> bool:
        for item in tasks:
            if item.get("task_id") != task_id:
                continue
            if item.get("state") not in TERMINAL_STATES:
                return False
            if not _can_notify(item, follow_up):
                return False
            item[claim] = when or time.time()
            return True
        return False

    return await _mutate(mutate, "task_id=?", (task_id,))


async def mark_wake_started(
    task_ids: Iterable[str],
    follow_up: bool = False,
) -> bool:
    """Commit the batch immediately before the first non-replayable effect."""
    ids = set(task_ids)
    claim, started = _wake_fields(follow_up)

    def mutate(tasks):
        batch = [item for item in tasks if item["task_id"] in ids]
        if len(batch) != len(ids) or any(
            not item.get(claim)
            or item.get(started)
            or item.get("revoked_at")
            or (item.get("auto_report") and not report_is_live(item))
            for item in batch
        ):
            return False
        now = time.time()
        for item in batch:
            item[started] = now
        return True

    return await _mutate(mutate, *_members(ids))


async def release_notification(task_id: str, follow_up: bool = False) -> bool:
    """A worker that has not dispatched any effect can return its claim."""
    updated = await update_task(
        task_id,
        **dict.fromkeys(_wake_fields(follow_up)),
    )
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
            # Old records lack this field. Their effects may have run.
            for claim, started in (_wake_fields(False), _wake_fields(True)):
                if item.get(started, False) is None and item.get(claim):
                    item[claim] = None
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


def _finished_at(item):
    if item.get("state") in TERMINAL_STATES:
        return item.get("finished_at") or item.get("created_at") or 0
    return None


def _is_purgeable(item: dict[str, Any], cutoff: float) -> bool:
    finished = _finished_at(item)
    return finished is not None and finished < cutoff


async def purge_expired(ttl_seconds: int = _TERMINAL_TTL_SECONDS) -> int:
    """Expire finished tasks and reclaim orphaned artifacts."""
    cutoff = time.time() - ttl_seconds

    def purge():
        with _writer() as db:
            rows = db.execute(
                "SELECT task_id FROM tasks WHERE finished < ?",
                (cutoff,),
            ).fetchall()
            _remove(db, rows)
            _task_artifacts.cleanup_orphans_sync(
                {key for (key,) in db.execute("SELECT task_id FROM tasks")},
            )
            return len(rows)

    async with _lock():
        return await run_sync_io(purge)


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
