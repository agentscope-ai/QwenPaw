# -*- coding: utf-8 -*-
"""Wake the caller when a background-task result is ready.

When a task reaches a terminal state (``completed``, ``failed``,
``cancelled`` or ``timed_out``) and the session that submitted it is idle,
this module starts **one** turn in that session. The turn's input is a
``<task-notification>`` message listing each task's id, title, terminal
state and result summary, so the model reports the outcome without the
user having to ask. Results that finish together are merged into a single
turn (20 documents finishing at once wake the caller once, not twenty
times).

Delivery is exactly-once per task: :func:`qwenpaw.app.task_store.mark_notified`
claims each record before the turn starts, so a later sweep cannot
re-deliver it. Push is best-effort: the record in ``task_store`` stays
queryable through ``check_agent_task`` and the task-list endpoint, and the
caller's model is expected to check on demand, so a lost wake costs a
delayed answer, not the result.

A running turn cannot be interrupted: context injection is applied once
per request, before the agent executes. If the caller is busy the sweep
leaves the record unclaimed and retries on its next pass.

The wake turn is a normal console turn, so the reply is persisted in the
caller's chat and pushed to the frontend like any other answer.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..constant import TASK_NOTIFICATION_MESSAGE_TAG
from ..security.tool_guard.execution_level import ToolExecutionLevel
from .console_push_store import append as push_store_append
from .task_store import list_notifiable, mark_notified, release_notification

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 5.0
MAX_TASKS_PER_WAKE = 50
WAKE_TIMEOUT_SECONDS = 600.0
_PUSH_TEXT_LIMIT = 2000

# One delivery at a time per caller session. The sweep skips a locked key
# instead of waiting: a wake turn can run for minutes. Keyed by the
# running loop as well, because an asyncio lock cannot be shared across
# loops.
_LOCKS: dict[tuple[asyncio.AbstractEventLoop, str], asyncio.Lock] = {}


def _lock_for(caller_session_id: str) -> asyncio.Lock:
    key = (asyncio.get_running_loop(), caller_session_id)
    lock = _LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[key] = lock
    return lock


def _notification_text(records: list[dict[str, Any]]) -> str:
    """Render the wake turn's input.

    Deliberately does not include ``result``: it can be arbitrarily large
    (and may live in an artifact), and the model can fetch it with
    ``check_agent_task`` when it needs it.
    """
    lines = [
        "<task-notification>",
        "Background task update. This is a system notification from the "
        "task runner, not a message from the user.",
    ]
    for record in records:
        task_id = record.get("task_id") or "unknown"
        title = record.get("title") or "background task"
        state = record.get("state") or "finished"
        lines.append(f'- {task_id} "{title}" finished: {state}.')
        error = record.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        # ``summarize_result`` already promotes a failure message to the
        # summary, so print it once, under the field it came from.
        if message:
            lines.append(f"  error: {message}")
        elif record.get("result_summary"):
            lines.append(f"  summary: {record['result_summary']}")
        lines.append(
            f"  Read the full result with "
            f'check_agent_task(task_id="{task_id}").',
        )
    lines.append("</task-notification>")
    lines.append(
        "Tell the user what finished and what still needs attention. "
        "If the task was part of a larger job, continue where appropriate.",
    )
    return "\n".join(lines)


def _build_request(
    records: list[dict[str, Any]],
    *,
    session_id: str,
    user_id: str,
    channel: str,
) -> Any:
    from ..schemas import AgentRequest

    request = AgentRequest(
        input=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _notification_text(records)},
                ],
            },
        ],
        session_id=session_id,
        user_id=user_id or "system",
        channel=channel,
        request_context={
            "source": "task_notification",
            # Nobody is watching this turn: never block on an approval
            # prompt that cannot be answered.
            "approval_level": ToolExecutionLevel.OFF.value,
        },
    )
    # Private attribute, stripped from any client body by the request
    # validator: the notification is not user transcript.
    request._trusted_tag = TASK_NOTIFICATION_MESSAGE_TAG
    return request


async def _last_assistant_text(
    workspace: Any,
    *,
    session_id: str,
    user_id: str,
    channel: str,
) -> str:
    try:
        state = await workspace.session.get_session_state_dict(
            session_id,
            user_id,
            channel,
        )
    except Exception:
        logger.debug("task_notification: read-back failed", exc_info=True)
        return ""
    context = ((state.get("agent") or {}).get("state") or {}).get("context")
    if not isinstance(context, list):
        return ""
    for raw in reversed(context):
        if not isinstance(raw, dict) or raw.get("role") != "assistant":
            continue
        parts = []
        for block in raw.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
        text = "".join(parts).strip()
        if text:
            return text[:_PUSH_TEXT_LIMIT]
    return ""


async def deliver_for_caller(
    multi_agent_manager: Any,
    *,
    caller_agent_id: str,
    caller_session_id: str,
    caller_user_id: str = "",
    caller_channel: str = "console",
) -> int:
    """Wake one caller session if it is idle; return the number delivered."""
    if not caller_agent_id or not caller_session_id:
        return 0
    lock = _lock_for(caller_session_id)
    if lock.locked():
        return 0
    async with lock:
        return await _deliver_locked(
            multi_agent_manager,
            caller_agent_id=caller_agent_id,
            caller_session_id=caller_session_id,
            caller_user_id=caller_user_id,
            caller_channel=caller_channel,
        )


async def _resolve_caller_chat(
    chat_manager: Any,
    *,
    caller_session_id: str,
    caller_user_id: str,
    caller_agent_id: str,
    channel_name: str,
) -> Any:
    """Find the caller's existing chat before falling back to creation.

    Task records written by nested submissions may carry an agent id or a
    defaulted user id instead of the real caller user. Creating a chat
    from those fields would add a second ChatSpec with the same
    session/channel, splitting history and racing the busy check. Prefer
    a user-matched chat, then the session/channel match, and only create
    when no chat exists.
    """
    lookup = getattr(chat_manager, "get_chat_id_by_session", None)
    get_chat = getattr(chat_manager, "get_chat", None)
    if callable(lookup) and callable(get_chat):
        user_filters = (
            [caller_user_id, None] if caller_user_id else [None]
        )
        for user_filter in user_filters:
            try:
                chat_id = await lookup(
                    caller_session_id,
                    channel_name,
                    user_id=user_filter,
                )
                if not chat_id:
                    continue
                chat = await get_chat(chat_id)
            except Exception:
                logger.debug(
                    "task_notification: caller chat lookup failed for %s",
                    caller_session_id,
                    exc_info=True,
                )
                break
            if chat is not None:
                return chat
    return await chat_manager.get_or_create_chat(
        session_id=caller_session_id,
        user_id=caller_user_id or caller_agent_id,
        channel=channel_name,
    )


async def _deliver_locked(
    multi_agent_manager: Any,
    *,
    caller_agent_id: str,
    caller_session_id: str,
    caller_user_id: str,
    caller_channel: str,
) -> int:
    records = await list_notifiable(
        caller_session_id=caller_session_id,
        limit=MAX_TASKS_PER_WAKE,
    )
    pending = [
        record
        for record in records
        if (record.get("caller_agent_id") or "") == caller_agent_id
    ]
    if not pending:
        return 0

    try:
        workspace = await multi_agent_manager.get_agent(caller_agent_id)
    except Exception:
        logger.debug(
            "task_notification: caller agent %s unavailable",
            caller_agent_id,
            exc_info=True,
        )
        return 0
    if workspace is None or workspace.channel_manager is None:
        return 0

    channel_name = caller_channel or "console"
    wake_channel = await workspace.channel_manager.get_channel(channel_name)
    # Only console-family channels run an agent turn in-process. Waking a
    # chat on a messaging channel would need that channel's own delivery
    # path, which does not exist yet.
    if wake_channel is None or not hasattr(wake_channel, "stream_one"):
        return 0
    try:
        chat = await _resolve_caller_chat(
            workspace.chat_manager,
            caller_session_id=caller_session_id,
            caller_user_id=caller_user_id,
            caller_agent_id=caller_agent_id,
            channel_name=channel_name,
        )
    except Exception:
        logger.debug(
            "task_notification: caller chat unavailable for %s",
            caller_session_id,
            exc_info=True,
        )
        return 0

    tracker = workspace.task_tracker
    if await tracker.get_status(chat.id) != "idle":
        return 0

    # Claim before starting the run, so a concurrent sweep pass cannot
    # deliver the same results a second time.
    claimed: list[dict[str, Any]] = []
    for record in pending:
        if await mark_notified(record.get("task_id") or ""):
            claimed.append(record)
    if not claimed:
        return 0

    request = _build_request(
        claimed,
        session_id=caller_session_id,
        user_id=chat.user_id,
        channel=chat.channel,
    )
    queue, is_new_run = await tracker.attach_or_start(
        chat.id,
        request,
        wake_channel.stream_one,
        owner=workspace,
        on_finished=workspace.chat_manager.mark_chat_finished,
        channel_id=channel_name,
    )
    if not is_new_run:
        # Lost the race against another turn; unclaim and retry later.
        await tracker.detach_subscriber(chat.id, queue)
        for record in claimed:
            await release_notification(record["task_id"])
        return 0

    try:

        async def _consume() -> None:
            async for _ in tracker.stream_from_queue(
                queue,
                chat.id,
                cancel_run=True,
            ):
                pass

        await asyncio.wait_for(_consume(), timeout=WAKE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning(
            "task_notification: wake turn timed out for session %s",
            caller_session_id,
        )
        await tracker.request_stop(chat.id, reason="task_notification_timeout")
    except Exception:
        logger.warning(
            "task_notification: wake turn failed for session %s",
            caller_session_id,
            exc_info=True,
        )

    text = await _last_assistant_text(
        workspace,
        session_id=caller_session_id,
        user_id=chat.user_id,
        channel=chat.channel,
    )
    if text:
        await push_store_append(caller_session_id, text)
    return len(claimed)


async def sweep_once(multi_agent_manager: Any) -> int:
    """Wake every idle caller that has un-delivered results."""
    records = await list_notifiable(limit=500)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in records:
        agent_id = record.get("caller_agent_id") or ""
        session_id = record.get("caller_session_id") or ""
        if not agent_id or not session_id:
            continue
        groups.setdefault((agent_id, session_id), []).append(record)

    delivered = 0
    for (agent_id, session_id), items in groups.items():
        try:
            delivered += await deliver_for_caller(
                multi_agent_manager,
                caller_agent_id=agent_id,
                caller_session_id=session_id,
                caller_user_id=str(items[0].get("caller_user_id") or ""),
                caller_channel=str(items[0].get("caller_channel") or ""),
            )
        except Exception:
            logger.warning(
                "task_notification: delivery failed for %s",
                session_id,
                exc_info=True,
            )
    return delivered


async def run_sweep(multi_agent_manager: Any) -> None:
    """Periodic delivery loop; started by the app lifespan."""
    while True:
        try:
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
            await sweep_once(multi_agent_manager)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "task_notification: sweep failed",
                exc_info=True,
            )


__all__ = [
    "SWEEP_INTERVAL_SECONDS",
    "deliver_for_caller",
    "run_sweep",
    "sweep_once",
]
