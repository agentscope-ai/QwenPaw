# -*- coding: utf-8 -*-
"""Console APIs: push messages, chat, and file upload for chat."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import sqlite3
import time
import uuid
from contextlib import aclosing
from functools import partial
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, Literal, Optional, Union

from fastapi import (
    APIRouter,
    Body,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from pydantic import BaseModel, Field
from starlette.responses import Response, StreamingResponse

from qwenpaw.constant import _normalize_resolved_path
from qwenpaw.exceptions import ProviderError
from qwenpaw.schemas import (
    AgentRequest,
    Message,
    TextContent,
    _coerce_content_item,
)
from qwenpaw.tool_calls import CancelReason
from qwenpaw.tool_calls._context import ForegroundChat
from qwenpaw.runtime.console_turn_state import CLIENT_ID
from qwenpaw.runtime.session_commands import parse_session_command, queue_label
from qwenpaw.runtime.session_input import InputReceipt, SessionInput
from qwenpaw.utils.timeout import resolve_stream_task_timeout
from ...providers.thinking import ThinkingPreference
from ...services.session_thinking import (
    decision_model_configured,
    session_model,
    session_preference,
    thinking_view,
)
from ...config.config import ModelSlotConfig, load_agent_config
from ...utils.io_utils import run_sync_io
from ...utils.logging import LOG_FILE_PATH, sanitize_log_value
from ...utils.runtime_readiness import (
    RuntimeNotReadyError,
    http_wait_timeout,
    wait_runtime_ready,
)
from ..sessions.delivery import (
    prepare_channel_run,
    receive_channel,
    workspace_accepts_input,
)
from ..sessions.runtime import SessionRuntime, foreground_tool_cancellation
from ..agent_context import get_agent_for_request
from ..channels.private_reply import PrivateReply, resolve_private_reply
from ..approvals.display import approval_display_fields
from ..chats.harness_settings import (
    SessionBackendUpdate,
    check_harness_admission,
    check_harness_selection,
    save_first_choice,
)
from ..chats.models import ChatUpdate
from ..chats.resolver import is_app_owned_chat
from ..chats.transcript_recorder import (
    regeneration_target_ids,
    submission_turn_id,
)
from ...runtime.backends.session import (
    STARTED_BY_AGENT,
    own_console_chat,
    session_harness,
)
from ...runtime.console_turn_state import REGENERATE_FROM
from ...constant import QWENPAW_CLIENT_MESSAGE_ID_KEY
from ..chats.title_generator import generate_and_update_title
from ..notification_store import snapshot as notification_snapshot
from ..utils import check_upload_size
from .. import task_artifacts, task_runtime, task_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/console", tags=["console"])


# ── Background task store ──


_MAX_TASK_TITLE_CHARS = 200
_MAX_CLIENT_REQUEST_ID_CHARS = 200
_MAX_METADATA_BYTES = 16 * 1024
_MAX_METADATA_KEYS = 64
_MAX_METADATA_DEPTH = 3


class MarkInboxReadRequest(BaseModel):
    event_ids: list[str] = []
    all: bool = False
    source_types: list[str] | None = None
    agent_id: str | None = None


MAX_DEBUG_LOG_LINES = 1000


def _validate_task_metadata(raw: Any) -> Dict[str, Any]:
    """Validate task metadata limits before it reaches the store."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise HTTPException(
            status_code=400,
            detail="metadata must be a JSON object",
        )
    try:
        encoded = json.dumps(raw, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail="metadata must be JSON-serializable",
        ) from exc
    if len(encoded) > _MAX_METADATA_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"metadata exceeds {_MAX_METADATA_BYTES} bytes",
        )

    keys = 0

    def walk(value: Any, depth: int) -> None:
        nonlocal keys
        if isinstance(value, dict):
            if depth > _MAX_METADATA_DEPTH:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "metadata depth exceeds " f"{_MAX_METADATA_DEPTH}"
                    ),
                )
            keys += len(value)
            if keys > _MAX_METADATA_KEYS:
                raise HTTPException(
                    status_code=400,
                    detail=f"metadata exceeds {_MAX_METADATA_KEYS} keys",
                )
            for nested in value.values():
                walk(nested, depth + 1)
        elif isinstance(value, list):
            for nested in value:
                walk(nested, depth)

    walk(raw, 1)
    return raw


def _validate_task_id_field(name: str, raw: Any) -> Optional[str]:
    """Validate one opaque task identifier supplied by a client."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HTTPException(
            status_code=400,
            detail=f"{name} must be a string",
        )
    value = raw.strip()
    if "\r" in value or "\n" in value:
        raise HTTPException(
            status_code=400,
            detail=f"{name} must not contain newlines",
        )
    if len(value) > _MAX_CLIENT_REQUEST_ID_CHARS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{name} exceeds {_MAX_CLIENT_REQUEST_ID_CHARS} characters"
            ),
        )
    return value or None


def _task_title(name: str) -> str:
    text = str(name or "").strip()
    return text[:_MAX_TASK_TITLE_CHARS]


async def _resolve_task_lineage(
    parent_task_id: Optional[str],
    caller_session_id: str,
) -> tuple[Optional[str], int]:
    """Return ``(root_task_id, depth)`` derived from an owned parent.

    Nested submissions execute inside the parent task's target session, so
    the caller must be that target session rather than the parent's caller.
    """
    if not parent_task_id:
        return None, 0
    parent = await task_store.get_task(parent_task_id)
    if parent is None:
        raise HTTPException(
            status_code=404,
            detail=f"Parent task not found: {parent_task_id}",
        )
    if parent.get("target_session_id") != caller_session_id:
        raise HTTPException(
            status_code=403,
            detail="Parent task does not target the calling session",
        )
    if parent.get("state") in task_store.TERMINAL_STATES:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Parent task is already {parent.get('state')}: "
                f"{parent_task_id}"
            ),
        )
    root_task_id = parent.get("root_task_id") or parent_task_id
    depth = int(parent.get("depth") or 0) + 1
    return root_task_id, depth


async def _finish_background_task(
    task_id: str,
    to_state: str,
    result: Optional[Dict[str, Any]],
) -> bool:
    """CAS one task into a terminal state and derive its summary.

    Returns ``True`` only when this call won the compare-and-set. Large
    results are spilled to an artifact before the record is written, so
    the JSON store never carries a multi-megabyte payload.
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


_CANCEL_POLICIES = frozenset({"abandon", "request_cancel", "terminate"})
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


_WAIT_MODES = frozenset({"all", "any"})
_WAIT_MAX_TASKS = 100
_WAIT_MAX_SECONDS = 60.0
_WAIT_POLL_SECONDS = 0.5
_TASK_EVENT_POLL_SECONDS = 1.0
_TASK_EVENT_HEARTBEAT_SECONDS = 15.0


class WaitTasksRequest(BaseModel):
    """Body of ``POST /console/chat/tasks/wait``."""

    caller_session_id: str
    task_ids: list[str]
    mode: str = "all"
    timeout: float = 30.0


async def _owned_task_records(
    task_ids: list[str],
    caller_session_id: str,
) -> list[Dict[str, Any]]:
    """Return owned records in request order, or raise 404 / 403."""
    unique_ids: list[str] = []
    for task_id in task_ids:
        if task_id not in unique_ids:
            unique_ids.append(task_id)
    records = await task_store.get_tasks(unique_ids)
    ordered: list[Dict[str, Any]] = []
    for task_id in unique_ids:
        record = records.get(task_id)
        if record is None:
            raise HTTPException(
                status_code=404,
                detail=f"Task not found: {task_id}",
            )
        if record.get("caller_session_id") != caller_session_id:
            raise HTTPException(
                status_code=403,
                detail="Task belongs to another session",
            )
        ordered.append(record)
    return ordered


def _tasks_satisfied(
    records: list[Dict[str, Any]],
    mode: str,
) -> bool:
    """Whether the ``all`` / ``any`` terminal condition already holds."""
    terminal = [
        record.get("state") in task_store.TERMINAL_STATES for record in records
    ]
    return all(terminal) if mode == "all" else any(terminal)


async def _wait_for_tasks(
    task_ids: list[str],
    *,
    caller_session_id: str,
    mode: str,
    timeout: float,
) -> Dict[str, Any]:
    """Poll owned records until all / any are terminal or timeout."""
    deadline = time.monotonic() + timeout
    while True:
        records = await _owned_task_records(task_ids, caller_session_id)
        satisfied = _tasks_satisfied(records, mode)
        remaining = deadline - time.monotonic()
        if satisfied or remaining <= 0:
            return {
                "mode": mode,
                "satisfied": satisfied,
                "timed_out": not satisfied,
                "tasks": [
                    task_store.task_view(record, include_status=False)
                    for record in records
                ],
            }
        await asyncio.sleep(min(_WAIT_POLL_SECONDS, remaining))


def _sse_frame(event: str, payload: Dict[str, Any]) -> str:
    """Render one server-sent event frame."""
    return (
        f"event: {event}\n"
        f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
    )


def _resolve_effective_stream_task_timeout(
    raw_timeout: Any,
) -> int:
    """Resolve background chat-task timeout in seconds.

    Thin wrapper over :func:`qwenpaw.utils.timeout.resolve_stream_task_timeout`
    so console routes share one parse/default contract with tools.
    """
    return resolve_stream_task_timeout(raw_timeout, field_name="timeout")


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


def _safe_filename(name: str) -> str:
    """Safe basename, alphanumeric/./-/_, max 200 chars."""
    base = Path(name).name if name else "file"
    return re.sub(r"[^\w.\-]", "_", base)[:200] or "file"


def _extract_placeholder_name(content_parts: list) -> tuple[str, str]:
    """Return ``(placeholder_name, first_user_text)`` for a new chat.

    The placeholder name shows up in the session drawer immediately while a
    background task asks the model for a real title. Content shapes match
    ``channels/base.py::_extract_chat_name``: dict blocks like
    ``{"type": "text", "text": "..."}``, raw strings, and objects with a
    ``.text`` attribute. Anything else (audio/image/file blocks) is treated
    as media and gets the generic "Media Message" placeholder.
    """
    if not content_parts:
        return "New Chat", ""
    content = content_parts[0]
    if not content:
        return "Media Message", ""
    if isinstance(content, str):
        first_text = content
    elif isinstance(content, dict):
        text = content.get("text", "")
        first_text = text if isinstance(text, str) else ""
    elif hasattr(content, "text"):
        first_text = content.text or ""
    else:
        first_text = ""
    if not first_text:
        return "Media Message", ""
    return first_text, first_text


async def _starts_on_harness(workspace, chat) -> bool:
    """Whether a chat that a user opened in the Console runs on a Harness."""
    return own_console_chat(chat) and (
        await workspace.chat_harness(workspace.config, chat) != "qwenpaw"
    )


async def _persist_pending_model_settings(workspace, chat, request_context):
    """Bind first-turn model and reasoning before building the runtime.

    Both drafts configure the built-in agent. A chat that starts on a Harness
    keeps them for its return, so they are checked as built-in settings. One
    that no user opened in the Console has them checked for its Agent.
    A setting that cannot be used refuses the message, except in a chat that
    starts on a Harness: there it is left unsaved, as is one whose lookup
    fails.
    """

    async def _view(*args, **kwargs):
        """The view, or None when a chat on a Harness cannot look it up."""
        try:
            return await thinking_view(
                workspace,
                *args,
                native_draft=own_console_chat(chat),
                **kwargs,
            )
        except ProviderError:
            # A provider that cannot answer says nothing of a message for
            # a Harness.
            if not await _starts_on_harness(workspace, chat):
                raise
            return None

    model_unusable = False
    pending_model = request_context.pop(f"session_model", None)
    if pending_model is not None and session_model(chat.meta) is None:
        try:
            selected = ModelSlotConfig.model_validate(pending_model)
        except ValueError as exc:
            raise HTTPException(422, f"Invalid session model") from exc
        view = await _view(model_override=selected)
        if view is None:
            model_unusable = True
        elif view[f"model"] is None:
            # The Harness is read only once a check has failed.
            if not await _starts_on_harness(workspace, chat):
                raise HTTPException(422, f"Model provider is unavailable")
            model_unusable = True
        else:
            chat = await workspace.chat_manager.set_session_model(
                chat.id,
                selected.model_dump(),
            )
            if chat is None:
                raise HTTPException(409, f"Session disappeared before saving")

    pending_thinking = request_context.pop(f"session_thinking", None)
    if pending_thinking is not None:
        try:
            preference = ThinkingPreference.model_validate(pending_thinking)
        except ValueError as exc:
            raise HTTPException(422, f"Invalid thinking preference") from exc
        if model_unusable:
            # It came with that model and must not attach to another.
            return chat
        view = await _view(preference, session_model(chat.meta))
        if view is None:
            return chat
        if preference.level != f"inherit" and view[f"reason"] is not None:
            if not await _starts_on_harness(workspace, chat):
                raise HTTPException(422, f"Invalid session thinking setting")
            return chat
        if session_preference(chat.meta, view[f"model_key"]) is None:
            updated = await workspace.chat_manager.set_session_thinking(
                chat.id,
                preference,
                view[f"model_key"],
            )
            if updated is None:
                raise HTTPException(409, f"Session disappeared before saving")
            chat = updated

    return chat


async def _guard_decision_approval(workspace, request_context, chat):
    """Keep tool approval strict when the requested reviewer is unavailable."""
    if str(request_context.get("approval_level", "")).upper() != "JEV":
        return
    config = await run_sync_io(load_agent_config, workspace.agent_id)
    harness = await workspace.chat_harness(config, chat)
    if not await run_sync_io(decision_model_configured, config, harness):
        request_context["approval_level"] = "STRICT"


def _pending_project_dirs(request_context) -> list | None:
    """The directories a first message chose, primary first, if it did.

    The console can only offer a directory picker *before* a chat exists,
    so the choice arrives in ``request_context`` as ``session_project_dirs``
    (ordered list; the legacy singular ``session_project_dir`` is still
    honoured).
    """
    dirs = request_context.get("session_project_dirs")
    if isinstance(dirs, list) and dirs:
        return dirs
    single = request_context.get("session_project_dir")
    if isinstance(single, str) and single.strip():
        return [single]
    return None


async def _needs_first_project(workspace, chat, selected=None) -> bool:
    """Whether a chat runs only in the first of its project directories.

    A Harness with handoff starts its thread there and resumes only there.
    The built-in agent and any other Harness run in what is left, as they
    always did. ``selected`` is the Harness the chat is about to save.
    """
    if not own_console_chat(chat):
        return False
    harness = selected or await workspace.chat_harness(workspace.config, chat)
    caps = workspace.backend_runtime.approval_capabilities(harness)
    return caps is not None and caps.session_handoff


async def _persist_pending_project_dirs(
    workspace,
    chat,
    native_payload: dict[str, Any],
    first_project: Path | None = None,
):
    """Bind pending project dirs sent with a new chat's first message.

    Entries are validated here rather than trusted: they come from a
    client, and a bad value would otherwise be written into the chat and
    silently steer every later turn.

    ``first_project`` is the first of them as it was when the message was
    checked. The message is refused where the chat must run there and it
    has gone since: the next one never takes its place.

    Never overwrites an existing session override — a chat that already
    has one is not a new chat, and clobbering it would lose the user's
    setting.

    The keys are popped once they have been **consumed** — persisted onto
    the chat, where every later turn reads them from. If persistence does
    not happen (the chat vanished), they are put back so that
    ``ContextVarsSetupHook`` can still honour the user's pick for this
    first turn instead of silently falling back to the agent default.
    """
    request_context = native_payload["meta"].get("request_context")
    if not isinstance(request_context, dict):
        return chat

    chat = await _persist_pending_model_settings(
        workspace,
        chat,
        request_context,
    )
    await _guard_decision_approval(workspace, request_context, chat)

    pending = _pending_project_dirs(request_context)
    sent = {
        key: request_context.pop(key)
        for key in ("session_project_dirs", "session_project_dir")
        if key in request_context
    }
    if pending is None:
        return chat

    from ...services.project_directory import (
        normalize_dir_entry_list,
        session_project_dirs_raw_from_meta,
    )

    if session_project_dirs_raw_from_meta(getattr(chat, "meta", None)):
        return chat

    require_first = first_project is not None and await _needs_first_project(
        workspace,
        chat,
    )
    entries = await asyncio.to_thread(normalize_dir_entry_list, pending)
    if require_first:
        first = entries[0] if entries else None
        if not first or not first.exists or first.path != first_project:
            raise HTTPException(
                422,
                f"Project directory unavailable: {first_project}",
            )
    kept = []
    for entry in entries:
        if entry.exists:
            kept.append({"path": str(entry.path), "label": entry.label})
        else:
            logger.warning(
                "Ignoring pending project dir that is not a directory: %s",
                entry.path,
            )
    if not kept:
        return chat

    updated = await workspace.chat_manager.set_session_project_dirs(
        chat.id,
        kept,
    )
    if updated is None:
        # The chat could not be updated, so nothing persisted the pick.
        # Hand it to the hook rather than dropping it: this turn would
        # otherwise run in the agent default while the console shows the
        # directory the user chose.
        request_context.update(sent)
        return chat
    return updated


async def _check_first_project(
    workspace,
    chat,
    request_context,
    selected,
) -> Path | None:
    """Refuse a first message whose first project directory is missing.

    ``selected`` is the Harness this message chooses, if it does. Returns
    that directory, for _persist_pending_project_dirs to save it and no
    other as the first.
    """
    from ...services.project_directory import (
        normalize_dir_entry_list,
        session_project_dirs_raw_from_meta,
    )

    # What _persist_pending_project_dirs is about to save, left in place.
    pending = _pending_project_dirs(request_context)
    if pending is None or not own_console_chat(chat):
        return None
    entries = await asyncio.to_thread(normalize_dir_entry_list, pending)
    if not entries:
        return None
    if (
        not entries[0].exists
        and not session_project_dirs_raw_from_meta(chat.meta)
        and await _needs_first_project(workspace, chat, selected)
    ):
        raise HTTPException(
            422,
            f"Project directory unavailable: {entries[0].path}",
        )
    return entries[0].path


def _extract_session_and_payload(request_data: Union[AgentRequest, dict]):
    """Extract run_key (ChatSpec.id), session_id, and native payload.

    run_key must be ChatSpec.id (chat_id) so it matches list_chats/get_chat.
    """
    if isinstance(request_data, AgentRequest):
        channel_id = getattr(request_data, "channel", None) or "console"
        sender_id = request_data.user_id or "default"
        session_id = request_data.session_id or "default"
        content_parts = (
            list(request_data.input[0].content) if request_data.input else []
        )
        message_metadata = (
            request_data.input[0].metadata if request_data.input else None
        )
        root_session_id = getattr(request_data, "root_session_id", None)
    else:
        channel_id = request_data.get("channel", "console")
        sender_id = request_data.get("user_id", "default")
        session_id = request_data.get("session_id", "default")
        root_session_id = request_data.get("root_session_id")
        input_data = request_data.get("input", [])
        content_parts = []
        message_metadata = None
        for content_part in input_data:
            if hasattr(content_part, "content"):
                content_parts.extend(list(content_part.content or []))
                message_metadata = getattr(
                    content_part,
                    "metadata",
                    message_metadata,
                )
            elif isinstance(content_part, dict) and "content" in content_part:
                # Coerce raw dicts to typed Content models so downstream
                # getattr checks (e.g. _content_has_text) see real attrs.
                content_parts.extend(
                    _coerce_content_item(c)
                    for c in (content_part["content"] or [])
                )
                if isinstance(content_part.get("metadata"), dict):
                    message_metadata = content_part["metadata"]

    meta: dict = {
        "session_id": session_id,
        "user_id": sender_id,
    }
    if isinstance(root_session_id, str) and root_session_id.strip():
        meta["root_session_id"] = root_session_id.strip()

    # Preserve request_context (e.g. session-level approval_level)
    if isinstance(request_data, AgentRequest):
        rc = getattr(request_data, "request_context", None)
    else:
        rc = request_data.get("request_context")
    if isinstance(rc, dict) and rc:
        meta["request_context"] = rc

    native_payload = {
        "channel_id": channel_id,
        "sender_id": sender_id,
        "content_parts": content_parts,
        "message_metadata": message_metadata,
        "meta": meta,
    }

    if isinstance(request_data, AgentRequest):
        mso = getattr(request_data, "model_slot_override", None)
    else:
        mso = request_data.get("model_slot_override")
    if mso is not None:
        native_payload["model_slot_override"] = mso

    return native_payload


async def _check_previous_submission(workspace, chat, payload) -> None:
    context = payload["meta"].get("request_context") or {}
    metadata = payload.get("message_metadata") or {}
    turn_id = submission_turn_id(
        context,
        metadata.get(QWENPAW_CLIENT_MESSAGE_ID_KEY),
    )
    target = context.get(REGENERATE_FROM)
    if (not turn_id and not target) or workspace.transcript_store is None:
        return
    # Only a chat a user opened in the Console is checked.
    if not own_console_chat(chat):
        return
    identity = dict(
        session_id=chat.session_id,
        user_id=chat.user_id,
        channel=chat.channel,
    )
    if target:
        await workspace.session.ensure_legacy_migrated(**identity)
    status = None
    if turn_id:
        status = await run_sync_io(
            workspace.transcript_store.delivery_status,
            **identity,
            turn_id=turn_id,
        )
    if status:
        messages = {
            "unknown": "Delivery is unconfirmed. Check the tool result before starting a new request.",
            "in_progress": "This submission is already in progress.",
            "completed": "This submission has already completed.",
            "not_sent": "This submission stopped before dispatch. You can regenerate it from the chat.",
        }
        raise HTTPException(
            409,
            detail={
                "code": "harness_delivery_" + status,
                "message": messages[status],
            },
        )
    # A Harness answers the turn's question again, and not from a
    # correction that was sent while the built-in agent replied.
    if target and not await run_sync_io(
        workspace.transcript_store.find_message_position,
        **identity,
        **regeneration_target_ids(target),
        latest_only=True,
        questions_only=await workspace.chat_harness(workspace.config, chat)
        != "qwenpaw",
    ):
        raise HTTPException(
            409,
            "The regeneration target is no longer the last turn",
        )


def _is_reconnect_request(request_data: Union[AgentRequest, dict]) -> bool:
    """Return whether the chat request asks to attach to a running stream.

    ``AgentRequest`` uses ``extra="allow"`` and has no required fields,
    so FastAPI parses ``{"reconnect": true, ...}`` bodies into an
    ``AgentRequest`` instance — a dict-only check silently classified
    every reconnect as a fresh send and restarted a run with an empty
    input. Check both shapes.
    """
    if isinstance(request_data, dict):
        return request_data.get("reconnect") is True
    return getattr(request_data, "reconnect", None) is True


def _chat_registration_fields(native_payload: dict[str, Any]) -> dict:
    """Return first-class subagent fields from an internal request."""
    request_context = native_payload["meta"].get("request_context")
    if not isinstance(request_context, dict):
        return {}
    if request_context.get("_spawn_subagent") is not True:
        # Another agent's chat stays in its group but is not a user's own.
        # Neither is the proactive helper's, which names no calling agent.
        if (
            request_context.get("root_agent_id")
            or request_context.get("_proactive") is True
        ):
            return {"meta": {STARTED_BY_AGENT: True}}
        return {}
    return {
        "source": "subagent",
        "parent_session_id": str(
            request_context.get("parent_session_id") or "",
        )
        or None,
        "root_session_id": str(
            request_context.get("root_session_id") or "",
        )
        or None,
    }


def _derive_notify_policy(
    native_payload: dict[str, Any],
    *,
    parent_task_id: Optional[str],
) -> str:
    """Derive the completion-notification policy on the server.

    Only a top-level user-initiated submission may wake a caller. Internal
    subagent workers (``_spawn_subagent``, or an inter-agent submission
    carrying ``_caller_is_subagent``) and nested submissions inside a
    background task (``parent_task_id``, ``_background_task_id``, or an
    inter-agent submission carrying ``_caller_in_background_task``) report
    through the parent instead of auto-notifying. The request body's own
    ``notify_policy`` field is never consulted.
    """
    if parent_task_id:
        return task_store.NOTIFY_POLICY_NONE
    meta = native_payload.get("meta")
    request_context = (
        meta.get("request_context") if isinstance(meta, dict) else None
    )
    if isinstance(request_context, dict):
        if request_context.get("_spawn_subagent") is True:
            return task_store.NOTIFY_POLICY_NONE
        if request_context.get("_caller_is_subagent") is True:
            return task_store.NOTIFY_POLICY_NONE
        if request_context.get("_caller_in_background_task") is True:
            return task_store.NOTIFY_POLICY_NONE
        background_task_id = request_context.get("_background_task_id")
        if isinstance(background_task_id, str) and background_task_id.strip():
            return task_store.NOTIFY_POLICY_NONE
    return task_store.NOTIFY_POLICY_USER


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _empty_sse_response() -> StreamingResponse:
    """An SSE response that terminates immediately."""

    async def _empty() -> AsyncGenerator[str, None]:
        return
        yield  # pragma: no cover — makes this an async generator

    return StreamingResponse(
        _empty(),
        media_type="text/event-stream",
        headers=dict(_SSE_HEADERS),
    )


def _raise_chat_start_error(receipt: InputReceipt) -> None:
    if (
        receipt.disposition != "rejected"
        or receipt.reason == "idempotency_conflict"
    ):
        raise HTTPException(status_code=409, detail="Input ID already used")
    if receipt.reason == "unknown_session":
        raise HTTPException(status_code=404, detail="Chat not found")
    if receipt.reason == "workspace_unavailable":
        raise HTTPException(status_code=503, detail="Workspace unavailable")
    if receipt.reason == "busy":
        raise HTTPException(
            status_code=409,
            detail=(
                "A task is already running for this chat. Wait for it "
                "to finish or use a different session_id."
            ),
        )
    raise HTTPException(
        status_code=500,
        detail="Could not start chat execution",
    )


def _tail_text_file(
    path: Path,
    *,
    lines: int = 200,
    max_bytes: int = 512 * 1024,
) -> str:
    """Read the last N lines from a text file with bounded memory."""
    path = Path(path)
    if not path.exists() or not path.is_file():
        return ""
    try:
        size = path.stat().st_size
        if size == 0:
            return ""
        with open(path, "rb") as f:
            if size <= max_bytes:
                data = f.read()
            else:
                f.seek(max(size - max_bytes, 0))
                data = f.read()
        text = data.decode("utf-8", errors="replace")
        return "\n".join(text.splitlines()[-lines:])
    except Exception:
        logger.exception("Failed to read backend debug log file")
        return ""


async def _require_runtime_ready_for_chat() -> None:
    """Admit a chat submission only once the runtime is fully ready.

    ``startup_ready`` covers core agents only; plugin projections, tool
    registries and provider state can still be populated afterwards.  A
    short wait absorbs the normal tail of startup, while a long cold start
    returns an explicit 503 instead of letting the request hang or build a
    half-initialised agent.
    """
    try:
        await wait_runtime_ready(timeout=http_wait_timeout())
    except RuntimeNotReadyError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
            headers={"Retry-After": "5"},
        ) from exc


@router.post(
    "/chat",
    status_code=200,
    summary="Chat with console (streaming response)",
    description="Agent API Request Format. See runtime.agentscope.io. "
    "Use body.reconnect=true to attach to a running stream.",
)
async def post_console_chat(
    request_data: Union[AgentRequest, dict],
    request: Request,
) -> StreamingResponse:
    """Stream agent response. Run continues in background after disconnect.
    Stop via POST /console/chat/stop. Reconnect with body.reconnect=true.
    """
    if not _is_reconnect_request(request_data):
        await _require_runtime_ready_for_chat()
    workspace = await get_agent_for_request(request)
    console_channel = await workspace.channel_manager.get_channel("console")
    if console_channel is None:
        raise HTTPException(
            status_code=503,
            detail="Channel Console not found",
        )
    try:
        native_payload = _extract_session_and_payload(request_data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    is_reconnect = _is_reconnect_request(request_data)
    if not is_reconnect and not native_payload["content_parts"]:
        raise HTTPException(status_code=400, detail="Chat input is empty")
    session_id = console_channel.resolve_session_id(
        sender_id=native_payload["sender_id"],
        channel_meta=native_payload["meta"],
    )
    name, first_text = _extract_placeholder_name(
        native_payload["content_parts"],
    )
    manager = workspace.chat_manager
    options = (
        request_data
        if isinstance(request_data, dict)
        else request_data.model_extra or {}
    )
    expected_chat_id = options.get("expected_chat_id")
    sender, channel = native_payload["sender_id"], native_payload["channel_id"]
    if expected_chat_id:
        chat = await manager.get_chat(expected_chat_id)
        if chat is None or (chat.session_id, chat.user_id, chat.channel) != (
            session_id,
            sender,
            channel,
        ):
            raise HTTPException(status_code=404, detail="Chat not found")
    elif is_reconnect:
        chat_id = await manager.get_chat_id_by_session(
            session_id,
            channel,
            sender,
        )
        chat = await manager.get_chat(chat_id) if chat_id else None
        if chat is None:
            return _empty_sse_response()
    else:
        chat = await manager.get_or_create_chat(
            session_id,
            sender,
            channel,
            name=name,
            **_chat_registration_fields(native_payload),
        )
    sessions = workspace.sessions
    response_headers = dict(_SSE_HEADERS)

    replay_prefix = None
    if is_reconnect:
        run = sessions.active_run(chat.id)
        attached = await sessions.attach_materialized(
            chat.id,
            request.query_params.get("expected_run_id"),
        )
        if attached is None:
            return _empty_sse_response()
        replay_prefix, queue = attached
        if run is not None:
            response_headers["X-QwenPaw-Run-Id"] = run.run_id
    else:
        await _check_previous_submission(workspace, chat, native_payload)
        request_context = native_payload["meta"].get("request_context") or {}
        # Only a chat a user opened in the Console is checked for what it
        # chose. Any other is admitted as it always was.
        own = own_console_chat(chat)
        # A message that waited in the page's queue is not held to what the
        # page showed when it was written. It runs as the chat is set when
        # its turn comes: what it names of the chat is then only what it
        # was written for.
        follows = request_context.pop("follows_chat_selection", None) is True
        follows = follows and own
        if follows:
            request_context["follows_chat_selection"] = True
        pending_backend = chosen = None
        if own:
            pending_backend = request_context.pop("session_backend", None)
            runtime = chat.meta.get("runtime_context") or {}
            chosen = runtime.get("backend") or runtime.get(
                "backend_initialized",
            )
        choice = None
        if pending_backend is not None and not chosen:
            try:
                choice = SessionBackendUpdate.model_validate(pending_backend)
            except ValueError as exc:
                raise HTTPException(
                    422,
                    "Invalid session backend selection",
                ) from exc
        # Checked before the choice is saved: a refusal saves nothing of
        # the draft.
        first_project = await _check_first_project(
            workspace,
            chat,
            request_context,
            choice and choice.backend_id,
        )
        if choice is not None:
            chat = await save_first_choice(
                workspace,
                chat,
                choice,
                queued=follows,
            )
        # An older page of the built-in agent sends the level it shows and
        # nothing else. It is judged by the level as it was sent: without a
        # decision model JEV runs as STRICT below, and the page shows JEV.
        shown_level = None
        if (
            own
            and not follows
            and not any(
                request_context.get(key) is not None
                for key in (
                    "expected_session_backend",
                    "expected_approval",
                    "backend_controls",
                )
            )
        ):
            shown_level = request_context.get("approval_level")
        # A project chosen with the first message is the chat's from here on:
        # the checks below judge the chat as it will run.
        chat = await _persist_pending_project_dirs(
            workspace,
            chat,
            native_payload,
            first_project=first_project,
        )
        # Project directories are resolved exactly once, inside
        # ContextVarsSetupHook (from the chat meta persisted above);
        # the router no longer pre-resolves or injects them.
        # Console previews a normal send before releasing the draft. Recheck
        # selection, permissions and the persisted binding here. prepare_turn
        # always verifies the actual account and branch before dispatch. Other
        # callers, commands and regeneration may skip that normal resume path.
        named = {} if follows else request_context
        expected = named.get("expected_session_backend")
        admission = await check_harness_admission(
            workspace,
            chat,
            expected=expected,
            expected_approval=named.get("expected_approval"),
            legacy_controls=named.get("backend_controls"),
            legacy_level=shown_level,
            verify_live=(
                not expected
                or not first_text
                or first_text.lstrip().startswith("/")
                or bool(request_context.get(REGENERATE_FROM))
            ),
            # Judged on the one message that is dispatched.
            resume=not workspace.backend_runtime.leaves_thread(
                native_payload["content_parts"],
            ),
        )
        if admission["issue"]:
            raise HTTPException(409, detail=admission["issue"])
        if admission.get("effective_approval") and not follows:
            # A narrower decision at admission becomes the limit for this
            # dispatch, even if settings change again before registration.
            request_context["expected_approval"] = admission[
                "effective_approval"
            ]
        if shown_level:
            # It states no expectation of its own. What it was admitted with
            # is checked again when its run is registered, so that a change
            # made in another tab meanwhile is not run over.
            request_context["expected_session_backend"] = "qwenpaw"
            request_context["expected_approval"] = (
                admission["effective_approval"] or "inherited"
            )
        if own:
            # What the chat admitted the message with goes to its run.
            native_payload["meta"]["request_context"] = request_context
        # The web UI allocates a Chat UUID before its first message. Give
        # that explicit placeholder the same first-turn naming behavior as
        # get_or_create_chat, without overwriting a user's renamed Chat.
        if (
            first_text
            and not chat.last_finished_at
            and chat.meta.get("console_placeholder_name") == chat.name
        ):
            renamed = await workspace.chat_manager.patch_chat_if_name_matches(
                chat.id,
                chat.name,
                ChatUpdate(name=name),
            )
            if renamed is not None:
                chat = renamed

        agent_request = console_channel.build_agent_request_from_native(
            native_payload,
        )
        metadata = native_payload["message_metadata"] or {}
        message_id = metadata.get(CLIENT_ID)
        delegation = None
        if ForegroundChat.is_local(message_id):
            coordinator = request.app.state.app_services.tool_coordinator
            delegation = coordinator.claim_foreground_chat(
                message_id,
                workspace.agent_id,
                session_id,
            )
            if delegation is None:
                raise HTTPException(
                    409,
                    detail="Foreground caller is no longer active",
                )
        envelope = SessionInput.from_request(chat.id, agent_request)
        if isinstance(message_id, str) and message_id:
            # A browser may retry an unconfirmed submission on either endpoint.
            envelope.input_id = message_id
            envelope.correlation_id = message_id
        stream = None
        reply_id = options.get("private_reply_id")
        if reply_id and expected_chat_id and delegation is None:
            route = await resolve_private_reply(
                workspace,
                chat.channel,
                chat.id,
                request,
            )
            # Quote only the composer text still present after input transforms.
            question = options.get("private_reply_question")
            if not isinstance(question, str) or not any(
                isinstance(part, TextContent) and question in part.text
                for part in native_payload["content_parts"]
            ):
                question = None
            stream = partial(
                console_channel.stream_one,
                private_reply=PrivateReply(
                    target=route if route and route.id == reply_id else None,
                    chat_id=chat.id,
                    received_at=envelope.received_at,
                    question=question,
                ),
            )
        receipt, queue = await receive_channel(
            workspace,
            console_channel,
            envelope,
            agent_request,
            stream=stream,
            start_only=True,
            subscribe=True,
        )
        if queue is None:
            if receipt.reason == "chat_settings_changed":
                # Name what changed, as the check before registration does.
                await check_harness_selection(
                    workspace,
                    await manager.get_chat(chat.id) or chat,
                    expected=request_context.get("expected_session_backend"),
                    expected_approval=request_context.get("expected_approval"),
                )
                raise HTTPException(409, "The chat settings changed.")
            _raise_chat_start_error(receipt)

        if delegation is not None:
            delegation.run_id = receipt.run_id
            if delegation.cancel_reason is not None:
                # The caller stopped while this request was being admitted.
                await sessions.request_stop(
                    chat.id,
                    reason=delegation.cancel_reason.value,
                    expected_run_id=receipt.run_id,
                )

        response_headers["X-QwenPaw-Run-Id"] = receipt.run_id

        # Title generation is only needed when starting a new run.
        if first_text and chat.name == name:
            asyncio.create_task(
                generate_and_update_title(
                    workspace=workspace,
                    chat_id=chat.id,
                    user_message=first_text,
                    placeholder_name=name,
                    request=native_payload,
                ),
            )

    relay_run = request.headers.get("X-QwenPaw-Relay-Run")
    if relay_run:
        # A successor may have started while the snapshot was materialized.
        active = sessions.active_run(chat.id)
        task = (
            active.task if active and active.events is queue.stream else None
        )
        request.app.state.relay_runs.track(relay_run, task)

    async def event_generator() -> AsyncGenerator[str, None]:
        events = queue.events(replay_prefix, recover_overflow=True)
        try:
            async with aclosing(events):
                async for event_data in events:
                    yield event_data
        except Exception as e:
            logger.exception("Console chat stream error")
            yield f"data: {json.dumps({'error': str(e)})}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=response_headers,
    )


@router.post("/chat/command/parse")
async def parse_console_command(
    query: str = Body(),
    rich: bool = Body(False),
) -> dict | None:
    """Resolve slash syntax without executing a command or submitting a turn."""
    return parse_session_command(query, rich)


class ConsoleChatInput(BaseModel):
    chat_id: str
    input: list[Message] = Field(min_length=1)
    intent: Literal["auto", "steer", "follow_up", "interrupt"] = "auto"
    expected_run_id: str | None = None
    submitted_during_run_id: str | None = None
    approval_level: str | None = None
    # What the page showed of a chat a user opened in the Console.
    expected_session_backend: str | None = None
    expected_approval: str | None = None
    input_id: str = Field(
        default_factory=lambda: uuid.uuid4().hex,
        min_length=1,
    )

    def submission_digest(self) -> str:
        """Compare authored input and controls before assigning transcript IDs."""
        submission = self.model_dump(
            mode="json",
            exclude={"chat_id", "input_id", "input"},
        )
        submission["input"] = [
            message.model_dump(
                mode="json",
                exclude={"id"}
                if "id" not in message.model_fields_set
                else None,
            )
            for message in self.input
        ]
        return hashlib.sha256(
            json.dumps(submission, sort_keys=True).encode(),
        ).hexdigest()


async def _get_console_input_chat(request, chat_id):
    workspace, chat = await _get_queue_chat(request, chat_id)
    if chat.channel != "console":
        raise HTTPException(status_code=404, detail="Console chat not found")
    return workspace, chat


@router.post("/chat/input", response_model=InputReceipt)
async def post_console_chat_input(body: ConsoleChatInput, request: Request):
    """Submit input independently of the client receiving the reply."""
    workspace, chat = await _get_console_input_chat(request, body.chat_id)
    if any(
        message.role != "user"
        or message.type != "message"
        or not message.content
        or any(
            getattr(block, "type", None)
            not in ("text", "image", "audio", "video", "file")
            for block in message.content
        )
        for message in body.input
    ):
        raise HTTPException(
            status_code=422,
            detail="Expected authored user input",
        )
    if body.intent in ("steer", "interrupt") and not body.expected_run_id:
        raise HTTPException(status_code=422, detail="Expected a target run ID")
    digest = body.submission_digest()
    request_context: dict[str, Any] = {}
    if body.approval_level:
        request_context["approval_level"] = body.approval_level
        await _guard_decision_approval(workspace, request_context, chat)
    if own_console_chat(chat):
        # An input that waits for its turn runs as the chat is set by then.
        # What its page showed says only what it was written for, and so
        # does the chat as it is now for a page that names nothing.
        harness, approval = await check_harness_selection(workspace, chat)
        written = body.expected_approval
        if not written and (approval or harness == "qwenpaw"):
            written = approval.key if approval else "inherited"
        request_context.update(
            follows_chat_selection=True,
            expected_session_backend=body.expected_session_backend or harness,
        )
        if written:
            request_context["expected_approval"] = written
    for index, message in enumerate(body.input):
        metadata = dict(message.metadata or {})
        if "id" in message.model_fields_set:
            # Callers may reuse their IDs. Transcript rows belong to the host.
            metadata["source_message_id"] = message.id
            message.id = uuid.uuid4().hex
        client_id = body.input_id if index == 0 else message.id
        saved_id = metadata.get(CLIENT_ID)
        if not isinstance(saved_id, str) or not saved_id:
            metadata[CLIENT_ID] = client_id
        message.metadata = metadata
    agent_request = AgentRequest(
        channel=chat.channel,
        session_id=chat.session_id,
        user_id=chat.user_id,
        input=body.input,
        request_context=request_context,
    )
    envelope = SessionInput.from_request(
        chat.id,
        agent_request,
        submission_digest=digest,
    )
    envelope.intent = body.intent
    envelope.input_id = body.input_id
    envelope.expected_run_id = body.expected_run_id
    if not body.expected_run_id:
        envelope.submitted_during_run_id = body.submitted_during_run_id
    receipt = await workspace.deliver(envelope, native_request=agent_request)
    if receipt.reason == "idempotency_conflict":
        raise HTTPException(409, receipt.reason)
    return receipt


def _console_queue_item(work):
    """Expose authored content, never the native request or its private metadata."""
    text, attachments = [], []
    for message in work.envelope.payload.messages:
        for block in message.content:
            if block.type == "text":
                text.append(block.text)
                continue
            kind = block.type.value
            field = "data" if kind == "audio" else f"{kind}_url"
            if url := getattr(block, field, None):
                attachments.append(
                    {
                        "url": url,
                        "name": getattr(block, "filename", None)
                        or getattr(block, "file_name", None),
                        "type": None if kind == "file" else f"{kind}/*",
                    },
                )
    context = work.payload.request_context or {}
    item = {
        "input_id": work.receipt.input_id,
        "status": work.receipt.status,
        "text": "\n".join(text),
        "attachments": attachments,
        "approval_level": context.get("approval_level"),
        "received_at": work.envelope.received_at,
    }
    # What the input was written for says what the level it names is worth.
    # A page that restores the input keeps both.
    for key in ("expected_session_backend", "expected_approval"):
        if context.get(key):
            item[key] = context[key]
    if work.receipt.queue_number is not None:
        item["queue_label"] = queue_label(work.receipt.queue_number)
    return item


@router.get("/chat/queue/{chat_id}")
async def get_console_queue(chat_id: str, request: Request):
    """List editable submissions visible to this Console chat, in admission order."""
    workspace, chat = await _get_console_input_chat(request, chat_id)
    return [
        _console_queue_item(work)
        for work in workspace.sessions.console_queue(chat)
    ]


async def _get_queue_chat(request, chat_id):
    workspace = await get_agent_for_request(request)
    chat = await workspace.chat_manager.get_chat(chat_id)
    if chat is None or is_app_owned_chat(chat):
        raise HTTPException(404, "Chat not found")
    return workspace, chat


@router.post("/chat/queue/{chat_id}/cancel")
async def cancel_console_queue(
    chat_id: str,
    request: Request,
    stop: bool,
    expected_run_id: str | None = None,
) -> dict:
    """Clear Console work and optionally stop the displayed run, including IM."""
    workspace, chat = await _get_queue_chat(request, chat_id)
    sessions = workspace.sessions
    active = sessions.active_run(chat.id)
    # A missing run ID describes an idle chat, never a later reply.
    if (active.run_id if active else None) != expected_run_id:
        raise HTTPException(409, "Chat run changed")
    if stop and active:
        target = sessions.begin_stop(
            chat.id,
            expected_run_id,
            pause_followups=True,
        )
        _, cleared = await _stop_console_run(
            request,
            workspace,
            chat.session_id,
            CancelReason.USER,
            target,
            clear_chat_id=chat.id,
        )
    else:
        cleared = await sessions.clear_console_queue(chat.id)
    return {
        "stopped": stop and active is not None,
        # A claimed steer can still commit before the run finishes.
        "cleared_input_ids": [
            r.input_id for r in cleared if r.status == "deleted"
        ],
    }


@router.post("/chat/queue/{chat_id}/labels")
async def label_console_inputs(
    chat_id: str,
    request: Request,
    input_ids: list[str] = Body(max_length=SessionRuntime.max_pending),
) -> dict[str, str]:
    """Allocate display labels on demand, including local queues in IM chats."""
    workspace, chat = await _get_queue_chat(request, chat_id)
    try:
        numbers = await workspace.sessions.console_queue_numbers(
            workspace.workspace_dir,
            chat,
            input_ids,
        )
    except (OSError, ValueError, OverflowError, sqlite3.Error) as exc:
        raise HTTPException(503, "Queue numbers unavailable") from exc
    return {key: queue_label(number) for key, number in numbers.items()}


@router.post("/chat/queue/{chat_id}/receipts")
async def get_console_input_receipts(
    chat_id: str,
    input_ids: list[str],
    request: Request,
) -> list[InputReceipt | None]:
    """Return one receipt per requested ID, in order, for this chat."""
    workspace, chat = await _get_console_input_chat(request, chat_id)
    return [
        workspace.sessions.console_receipt(chat, input_id)
        for input_id in input_ids
    ]


@router.delete("/chat/input/{chat_id}", response_model=InputReceipt)
async def withdraw_console_input(
    chat_id: str,
    input_id: str,
    request: Request,
    discard: bool = False,
):
    """Withdraw a waiting submission without stopping the active run."""
    workspace, chat = await _get_console_input_chat(request, chat_id)
    receipt, accepted = workspace.sessions.withdraw_console_input(
        chat,
        input_id,
        discard,
    )
    if receipt is None:
        raise HTTPException(
            status_code=404,
            detail="Input receipt unavailable",
        )
    if not accepted:
        raise HTTPException(status_code=409, detail="Input no longer pending")
    return receipt


@router.post("/chat/queue/{chat_id}/pause")
async def pause_console_queue(chat_id: str, request: Request) -> list[str]:
    """Pause waiting Console inputs and return all their IDs."""
    workspace, chat = await _get_console_input_chat(request, chat_id)
    return workspace.sessions.pause_console_queue(chat.id)


@router.post("/chat/queue/{chat_id}/resume", response_model=InputReceipt)
async def resume_console_queue(
    chat_id: str,
    input_id: str,
    request: Request,
    scope: Literal["queue", "next", "input"] = "queue",
    expected_ids: list[str] | None = None,
    expected_run_id: str | None = None,
):
    """Resume all paused inputs (queue), resume one in order (next), or
    interrupt the current reply to send the selected input now (input).
    """
    workspace, chat = await _get_console_input_chat(request, chat_id)
    if not await workspace_accepts_input(workspace):
        raise HTTPException(status_code=503, detail="Workspace unavailable")
    sessions = workspace.sessions
    if scope == "input" and expected_run_id is None:
        active = sessions.active_run(chat.id)
        expected_run_id = active.run_id if active else ""
    channel = await workspace.channel_manager.get_channel("console")
    if channel is None:
        raise HTTPException(
            status_code=503,
            detail="Console channel unavailable",
        )

    # A chat a user opened in the Console runs the Harness it chose.
    harness = await session_harness(workspace, chat.id)

    def prepare(envelope, payload):
        return prepare_channel_run(
            workspace,
            channel,
            envelope,
            payload,
            steering=harness == "qwenpaw",
        )

    if scope != "input":
        receipt, reason = sessions.resume_console_queue(
            chat,
            input_id,
            workspace,
            prepare,
            only_selected=scope == "next",
            expected_ids=expected_ids if scope == "queue" else None,
        )
    else:
        receipt, reason = await sessions.send_console_input_now(
            chat,
            input_id,
            workspace,
            prepare,
            foreground_tool_cancellation(
                getattr(request.app.state, "app_services", None),
                workspace,
                chat.session_id,
            ),
            expected_run_id=expected_run_id,
        )
    if reason:
        status = {
            "unknown_input": 404,
            "busy": 409,
            "queue_changed": 412,
        }[reason]
        raise HTTPException(status_code=status, detail=reason)
    return receipt


@router.post(
    "/chat/stop",
    status_code=200,
    summary="Stop running console chat",
)
async def post_console_chat_stop(
    request: Request,
    chat_id: str = Query(..., description="Chat id (ChatSpec.id) to stop"),
    cancel_reason: CancelReason = Query(default=CancelReason.USER),
    expected_run_id: str | None = None,
    expected_client_message_id: str | None = None,
    initiator: str = Query(
        default="",
        description=(
            "Session that initiated the stop (e.g. the caller session of a "
            "cancelled chat_with_agent). Used for cancel traceability."
        ),
    ),
) -> dict:
    """Stop the running chat and its foreground tool calls."""
    workspace = await get_agent_for_request(request)

    resolved_chat_id = chat_id
    runtime_session_id: str | None = None
    chat_manager = workspace.chat_manager
    if chat_manager:
        chat = await chat_manager.get_chat(chat_id)
        if chat is None:
            if (
                expected_run_id is not None
                or expected_client_message_id is not None
            ):
                candidate = workspace.sessions.console_control_target(
                    chat_id,
                    expected_run_id,
                    expected_client_message_id,
                )
                if not candidate:
                    return {"stopped": False}
            else:
                candidate = await chat_manager.get_chat_id_by_session(
                    session_id=chat_id,
                    channel="console",
                )
            if candidate:
                resolved_chat_id = candidate
                chat = await chat_manager.get_chat(candidate)
                logger.debug(
                    "[STOP API] Resolved session_id=%s to chat_id=%s",
                    sanitize_log_value(chat_id[:12]),
                    sanitize_log_value(candidate),
                )
        if chat is not None:
            runtime_session_id = chat.session_id

    if expected_client_message_id is not None:
        # Before SSE headers arrive, only the initiating submission is known.
        run = workspace.sessions.active_run(resolved_chat_id)
        if (
            not expected_client_message_id
            or run is None
            or run.request.channel_id != "console"
            or run.request.envelope is None
            or run.request.envelope.correlation_id
            != expected_client_message_id
            or (expected_run_id is not None and run.run_id != expected_run_id)
        ):
            return {"stopped": False}
        expected_run_id = run.run_id

    target = workspace.sessions.begin_stop(
        resolved_chat_id,
        expected_run_id,
        pause_followups=cancel_reason == CancelReason.USER,
    )
    if expected_run_id is not None and target is None:
        return {"stopped": False}
    tool_cancelled, _ = await _stop_console_run(
        request,
        workspace,
        runtime_session_id,
        cancel_reason,
        target,
    )
    run_stopped = target is not None
    stopped = run_stopped or tool_cancelled > 0

    # One INFO audit line so a cancelled session can be traced back to WHO
    # stopped it and WHY (user stop / upstream timeout cascade / shutdown),
    # without enabling DEBUG (GH-8252).
    logger.info(
        "[STOP API] chat stop: chat_id=%s reason=%s initiator=%s "
        "stopped=%s run_stopped=%s tools_cancelled=%s",
        sanitize_log_value(resolved_chat_id),
        cancel_reason.value,
        sanitize_log_value(initiator) or "-",
        stopped,
        run_stopped,
        tool_cancelled,
    )
    return {"stopped": stopped}


async def _stop_console_run(
    request,
    workspace,
    session_id,
    reason,
    target,
    clear_chat_id=None,
):
    """Join the pinned run, or stop tools from a legacy untracked request."""
    cancel_tools = (
        foreground_tool_cancellation(
            getattr(request.app.state, "app_services", None),
            workspace,
            session_id,
        )
        if session_id
        else None
    )
    if target is not None:
        cleanup = target.stop(reason, cancel_tools)
        cleared = []
        if clear_chat_id is not None:
            cleared = await workspace.sessions.clear_console_queue(
                clear_chat_id,
            )
        await target.wait()
        return (cleanup.result() if cleanup is not None else 0), cleared
    if cancel_tools is not None:
        return await cancel_tools(reason=reason, run_id=None), []
    return 0, []


@router.post("/upload", response_model=dict, summary="Upload file for chat")
async def post_console_upload(
    request: Request,
    file: UploadFile = File(..., description="File to attach"),
) -> dict:
    """Save to console channel media_dir."""

    workspace = await get_agent_for_request(request)
    console_channel = await workspace.channel_manager.get_channel("console")
    if console_channel is None:
        raise HTTPException(
            status_code=503,
            detail="Channel Console not found",
        )
    media_dir = console_channel.media_dir
    media_dir.mkdir(parents=True, exist_ok=True)
    data = await file.read()
    check_upload_size(data)
    safe_name = _safe_filename(file.filename or "file")
    if file.content_type in {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/bmp",
        "image/tiff",
    } or Path(
        safe_name,
    ).suffix.lower() in {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
        ".tiff",
    }:
        from io import BytesIO
        from PIL import Image

        try:
            with Image.open(BytesIO(data)) as image:
                image.verify()
        except (OSError, SyntaxError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail=(
                    "The image is damaged or unsupported. "
                    "Please upload it again."
                ),
            ) from exc
    stored_name = f"{uuid.uuid4().hex}_{safe_name}"

    path = (media_dir / stored_name).resolve()
    path.write_bytes(data)
    return {
        "url": _normalize_resolved_path(path),
        "file_name": safe_name,
        "size": len(data),
    }


@router.get(
    "/debug/backend-logs",
    response_model=dict,
    summary="Read backend daemon logs for debug page",
)
async def get_backend_debug_logs(
    lines: int = Query(
        200,
        ge=20,
        le=MAX_DEBUG_LOG_LINES,
        description="Number of trailing log lines to return",
    ),
) -> dict:
    """Return the tail of the project log file for the debug UI."""
    log_path = LOG_FILE_PATH.resolve()
    try:
        st = log_path.stat()
        return {
            "path": str(log_path),
            "exists": True,
            "lines": lines,
            "updated_at": st.st_mtime,
            "size": st.st_size,
            "content": _tail_text_file(log_path, lines=lines),
        }
    except FileNotFoundError:
        return {
            "path": str(log_path),
            "exists": False,
            "lines": lines,
            "updated_at": None,
            "size": 0,
            "content": "",
        }


@router.get("/push-messages")
async def get_push_messages(
    session_id: str | None = Query(None, description="Optional session id"),
):
    """
    Return pending push messages and ALL approval requests.

    Messages:
    - With session_id: consumed messages for that session
    - Without session_id: recent messages (all sessions, last 60s)

    Approvals:
    - Always returns ALL pending approvals across all sessions
    - Frontend filters by current session_id for display
    - Includes session_id in each approval for filtering
    """
    from ..console_push_store import get_recent, take
    from ..approvals import get_approval_service

    # Get messages (session-specific or global)
    if session_id:
        messages = await take(session_id)
    else:
        messages = await get_recent()

    # Get ALL pending approvals (not filtered by session)
    approval_svc = get_approval_service()
    # pylint: disable=protected-access
    async with approval_svc._lock:
        all_pending = list(approval_svc._pending.values())

    # Serialize approval data with root_session_id for frontend filtering
    approvals_data = [
        {
            "request_id": p.request_id,
            "session_id": p.session_id,
            "root_session_id": p.root_session_id,
            "owner_agent_id": p.owner_agent_id,
            "agent_id": p.agent_id,
            "tool_name": p.tool_name,
            **approval_display_fields(p),
            "severity": p.severity,
            "findings_count": p.findings_count,
            "findings_summary": p.result_summary,
            "tool_params": p.extra.get("tool_call", {}).get("input", {}),
            "source_type": p.extra.get("source_type", "tool_guard"),
            "driver": p.extra.get("driver"),
            "reasoning": p.extra.get("reasoning", ""),
            "created_at": p.created_at,
            "timeout_seconds": p.timeout_seconds,
        }
        for p in all_pending
    ]

    return {
        f"messages": messages,
        f"pending_approvals": approvals_data,
        f"notification_events": notification_snapshot(),
    }


@router.get("/inbox/events")
async def get_inbox_events(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    source_type: str | None = Query(None),
    source_types: list[str] | None = Query(None),
    status: str | None = Query(None),
    agent_id: str | None = Query(None),
    unread_only: bool = Query(False),
    exclude_acl_pending: bool = Query(False),
    event_id: str | None = Query(None),
):
    from ..inbox_store import query_events
    from .. import community_store

    selected_sources = set(source_types or [])
    if source_type:
        selected_sources.add(source_type)
    # The local store caps itself at 5000. Combine both sources before
    # pagination, so filters/counts also cover community history beyond page 1.
    events, _, _ = await query_events(
        limit=5000,
        source_types=selected_sources or None,
        status=status,
        agent_id=agent_id,
        event_id=event_id,
    )
    source_errors = {}
    community_scope = None
    community_scope_known = False
    if not agent_id and (
        not selected_sources or "community" in selected_sources
    ):
        try:
            (
                community_events,
                community_scope,
            ) = await community_store.inbox_snapshot()
            if any(
                not isinstance(event, dict)
                or not isinstance(event.get("created_at"), (int, float))
                or not math.isfinite(event["created_at"])
                for event in community_events
            ):
                raise ValueError("Invalid community event history")
            events.extend(
                e
                for e in community_events
                if (not status or e.get("status") == status)
                and (not event_id or e.get("id") == event_id)
            )
            community_scope_known = True
        except Exception as exc:
            # A separate credential/history file must not disable local mail.
            # Keep the corrupt file intact; never include its content in logs.
            logger.warning(
                "Community inbox unavailable (%s)",
                type(exc).__name__,
            )
            source_errors["community"] = "community_history_unavailable"
    if exclude_acl_pending:
        events = [
            e
            for e in events
            if not isinstance(e.get("payload"), dict)
            or e["payload"].get("acl_status") != "pending"
        ]
    events.sort(key=lambda e: e.get("created_at", 0), reverse=True)
    unread_count = sum(not bool(e.get("read")) for e in events)
    if unread_only:
        events = [e for e in events if not e.get("read")]
    result = {
        "events": events[offset : offset + limit],
        "total": len(events),
        "unread_count": unread_count,
    }
    if source_errors:
        result["source_errors"] = source_errors
    if community_scope_known:
        result["community_scope"] = community_scope
    return result


@router.post("/inbox/read")
async def post_mark_inbox_read(payload: MarkInboxReadRequest):
    from ..inbox_store import mark_all_read, mark_read, query_events
    from .. import community_store

    sources = set(payload.source_types or [])
    source_errors = {}
    if payload.all:
        updated = 0
        if not sources and not payload.agent_id:
            updated = await mark_all_read()
        elif sources != {"community"}:
            events, _, _ = await query_events(
                limit=5000,
                source_types=sources or None,
                agent_id=payload.agent_id,
                unread_only=True,
            )
            updated = await mark_read([e["id"] for e in events])
        if not payload.agent_id and (not sources or "community" in sources):
            try:
                updated += await community_store.mark_read()
            except Exception as exc:
                if sources == {"community"}:
                    raise HTTPException(
                        503,
                        "community_history_unavailable",
                    ) from None
                logger.warning(
                    "Community inbox unavailable (%s)",
                    type(exc).__name__,
                )
                source_errors["community"] = "community_history_unavailable"
    else:
        local_ids = [
            key
            for key in payload.event_ids
            if not key.startswith("community:")
        ]
        community_ids = [
            key for key in payload.event_ids if key.startswith("community:")
        ]
        updated = await mark_read(local_ids) if local_ids else 0
        if community_ids:
            try:
                updated += await community_store.mark_read(community_ids)
            except Exception as exc:
                if not local_ids:
                    raise HTTPException(
                        503,
                        "community_history_unavailable",
                    ) from None
                logger.warning(
                    "Community inbox unavailable (%s)",
                    type(exc).__name__,
                )
                source_errors["community"] = "community_history_unavailable"
    result = {"updated": updated}
    if source_errors:
        result["source_errors"] = source_errors
    return result


@router.delete("/inbox/events/{event_id}")
async def delete_inbox_event(event_id: str):
    from ..inbox_store import delete_event
    from ..inbox_trace_store import delete_trace
    from .. import community_store

    if event_id.startswith("community:"):
        if not await community_store.delete_event(event_id):
            raise HTTPException(status_code=404, detail="event not found")
        return {"deleted": True, "trace_deleted": False, "run_id": None}
    deleted, run_id, run_id_still_referenced = await delete_event(event_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="event not found")
    trace_deleted = False
    if run_id and not run_id_still_referenced:
        trace_deleted = await delete_trace(run_id)
    return {"deleted": True, "trace_deleted": trace_deleted, "run_id": run_id}


@router.get("/inbox/traces/{run_id}")
async def get_inbox_trace(run_id: str):
    from ..inbox_trace_store import get_trace

    trace = await get_trace(run_id)
    if trace is None:
        raise HTTPException(
            status_code=404,
            detail="trace not found",
        )
    return trace


# ── Background chat task endpoints ──


def _parse_sse_payload(line: str) -> Optional[Dict[str, Any]]:
    """Parse a single SSE data line into a dict."""
    stripped = line.strip()
    if stripped.startswith("data: "):
        try:
            return json.loads(stripped[6:])
        except (json.JSONDecodeError, ValueError):
            return None
    return None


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


@router.post(
    "/chat/task",
    status_code=200,
    summary="Submit a background chat task",
)
# pylint: disable-next=too-many-statements
async def post_console_chat_task(
    request_data: dict,
    request: Request,
) -> dict:
    """Run an agent chat as a background task.

    Accepts a raw JSON object (not the shared ``AgentRequest`` model) so
    task-only fields such as ``timeout`` are not validated on the common
    chat envelope. ``timeout`` is resolved in-handler: omitted/null uses
    the server default; invalid values raise HTTP 400.

    Returns a ``task_id`` immediately. Poll status via
    ``GET /console/chat/task/{task_id}``.
    """
    await _require_runtime_ready_for_chat()
    workspace = await get_agent_for_request(request)
    console_channel = await workspace.channel_manager.get_channel("console")
    if console_channel is None:
        raise HTTPException(
            status_code=503,
            detail="Channel Console not found",
        )

    # Single validation path for task timeout — always HTTP 400 on error.
    try:
        effective_timeout = _resolve_effective_stream_task_timeout(
            request_data.get("timeout"),
        )
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    task_id = f"task-{uuid.uuid4().hex[:12]}"
    native_payload = _extract_session_and_payload(request_data)
    session_id = console_channel.resolve_session_id(
        sender_id=native_payload["sender_id"],
        channel_meta=native_payload["meta"],
    )
    metadata = _validate_task_metadata(request_data.get("metadata"))
    client_request_id = _validate_task_id_field(
        "client_request_id",
        request_data.get("client_request_id"),
    )
    parent_task_id = _validate_task_id_field(
        "parent_task_id",
        request_data.get("parent_task_id"),
    )
    # Ownership defaults to the resolved target session. Internal agent
    # tools send the current turn's session, so nested submissions are
    # owned by the direct caller session.
    caller_session_id = (
        _validate_task_id_field(
            "caller_session_id",
            request_data.get("caller_session_id"),
        )
        or session_id
    )
    caller_agent_id = (
        _validate_task_id_field(
            "caller_agent_id",
            request_data.get("caller_agent_id"),
        )
        or workspace.agent_id
    )
    # Nested tool submissions carry the caller chat owner's user/channel
    # from the executing turn in the current workspace; the target
    # payload's sender can be an agent id or a defaulted value and would
    # not match the caller's chat.
    caller_user_id = (
        _validate_task_id_field(
            "caller_user_id",
            request_data.get("caller_user_id"),
        )
        or native_payload["sender_id"]
    )
    caller_channel = (
        _validate_task_id_field(
            "caller_channel",
            request_data.get("caller_channel"),
        )
        or native_payload["channel_id"]
    )
    root_task_id, depth = await _resolve_task_lineage(
        parent_task_id,
        caller_session_id,
    )

    if client_request_id:
        existing = await task_store.find_by_client_request(
            caller_session_id=caller_session_id,
            client_request_id=client_request_id,
        )
        if existing is not None:
            return {
                "task_id": existing["task_id"],
                "timeout": existing.get("timeout_s") or effective_timeout,
                "deduplicated": True,
            }

    # Derive before run_context receives this task's own
    # ``_background_task_id``; otherwise every task would look nested.
    notify_policy = _derive_notify_policy(
        native_payload,
        parent_task_id=parent_task_id,
    )

    name, _ = _extract_placeholder_name(native_payload["content_parts"])
    chat = await workspace.chat_manager.get_or_create_chat(
        session_id,
        native_payload["sender_id"],
        native_payload["channel_id"],
        name=name,
        **_chat_registration_fields(native_payload),
    )
    await _check_previous_submission(workspace, chat, native_payload)
    chat = await _persist_pending_project_dirs(
        workspace,
        chat,
        native_payload,
    )

    # Expose the task id to the turn itself: tools called inside it use it
    # as the parent of any nested background submission.
    run_context = dict(native_payload["meta"].get("request_context") or {})
    run_context["_background_task_id"] = task_id
    native_payload["meta"]["request_context"] = run_context

    fork_project_dir = ""
    fork_worktree_branch = ""
    fork_scope_id = ""
    rc = request_data.get("request_context")
    if isinstance(rc, dict):
        fork_project_dir = str(rc.get("fork_project_dir") or "")
        fork_worktree_branch = str(
            rc.get("fork_worktree_branch") or "",
        )
        fork_scope_id = str(rc.get("fork_scope_id") or "")

    # Project directories are resolved exactly once, inside
    # ContextVarsSetupHook (fork override included); the router no
    # longer pre-resolves or injects them.

    timed_out = False
    last_response: Optional[Dict[str, Any]] = None
    sessions = workspace.sessions

    # Reserve the chat first, but never execute an unrecorded or duplicate task.
    recorded = asyncio.Event()

    async def _tracked_stream(
        payload: AgentRequest,
    ) -> AsyncGenerator[str, None]:
        """Keep the terminal response for polling, even if usage follows."""
        nonlocal last_response
        await recorded.wait()
        async for sse_line in console_channel.stream_one(payload):
            parsed = _parse_sse_payload(sse_line)
            if parsed and run.observe_response(parsed) is not None:
                last_response = parsed
            yield sse_line

    agent_request = console_channel.build_agent_request_from_native(
        native_payload,
    )
    receipt, _ = await receive_channel(
        workspace,
        console_channel,
        SessionInput.from_request(chat.id, agent_request),
        agent_request,
        _tracked_stream,
        start_only=True,
    )
    if receipt.disposition != "started":
        _raise_chat_start_error(receipt)

    run = sessions.active_run(chat.id)

    try:
        stored, created = await task_store.create_task(
            task_store.new_task_record(
                task_id=task_id,
                client_request_id=client_request_id,
                parent_task_id=parent_task_id,
                root_task_id=root_task_id,
                depth=depth,
                caller_session_id=caller_session_id,
                caller_agent_id=caller_agent_id,
                caller_user_id=caller_user_id,
                caller_channel=caller_channel,
                target_session_id=session_id,
                target_chat_id=chat.id,
                target_agent_id=workspace.agent_id,
                title=_task_title(name),
                metadata=metadata,
                timeout_s=effective_timeout,
                notify_policy=notify_policy,
            ),
        )
    except BaseException:
        # The run is already attached; without a task record it would be
        # an untracked orphan, so stop it before surfacing the error.
        await sessions.request_stop(chat.id, expected_run_id=receipt.run_id)
        raise
    if not created:
        # A concurrent request won the idempotency key after our early
        # lookup. Stop the run we just attached and return the winner.
        await sessions.request_stop(chat.id, expected_run_id=receipt.run_id)
        return {
            "task_id": stored["task_id"],
            "timeout": stored.get("timeout_s") or effective_timeout,
            "deduplicated": True,
        }

    guard_task: Optional[asyncio.Task] = None
    running = task_runtime.RunningTask(
        task_id=task_id,
        caller_session_id=caller_session_id,
        target_session_id=session_id,
        target_chat_id=chat.id,
        target_agent_id=workspace.agent_id,
        parent_task_id=parent_task_id,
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
            await sessions.request_stop(
                chat.id,
                expected_run_id=receipt.run_id,
                reason=_background_task_cancel_reason(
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


@router.get(
    "/chat/task/{task_id}",
    status_code=200,
    summary="Check background chat task status",
)
async def get_console_chat_task(
    task_id: str,
    caller_session_id: str | None = None,
) -> dict:
    """Return the current status of a background chat task.

    ``caller_session_id`` is optional for compatibility; when provided,
    the record must belong to that caller.
    """
    record = await task_store.get_task(task_id)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Task not found: {task_id}",
        )
    if (
        caller_session_id
        and record.get("caller_session_id") != caller_session_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Task belongs to another session",
        )
    view = task_store.task_view(record, include_status=True)
    if (
        record.get("state") in task_store.TERMINAL_STATES
        and record.get("result") is not None
    ):
        view["result"] = record["result"]
    return view


@router.get(
    "/chat/task/{task_id}/events",
    status_code=200,
    summary="Stream background chat task state (SSE)",
)
async def stream_console_chat_task_events(
    task_id: str,
    request: Request,
    caller_session_id: str,
) -> StreamingResponse:
    """Stream ``state`` snapshots as server-sent events.

    Emits the current snapshot immediately, one ``state`` event per
    transition, and a final ``end`` event once the task is terminal. Only
    the owning caller may subscribe; the stream ends when the client
    disconnects.
    """
    record = await task_store.get_task(task_id)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Task not found: {task_id}",
        )
    if record.get("caller_session_id") != caller_session_id:
        raise HTTPException(
            status_code=403,
            detail="Task belongs to another session",
        )

    async def _events() -> AsyncGenerator[str, None]:
        last_state: Optional[str] = None
        last_emit = time.monotonic()
        while True:
            if await request.is_disconnected():
                return
            current = await task_store.get_task(task_id)
            if current is None:
                yield _sse_frame(
                    "error",
                    {"detail": f"Task not found: {task_id}"},
                )
                return
            state = current.get("state")
            if state != last_state:
                last_state = state
                last_emit = time.monotonic()
                yield _sse_frame(
                    "state",
                    task_store.task_view(current, include_status=False),
                )
                if state in task_store.TERMINAL_STATES:
                    yield _sse_frame(
                        "end",
                        {"task_id": task_id, "state": state},
                    )
                    return
            elif time.monotonic() - last_emit >= _TASK_EVENT_HEARTBEAT_SECONDS:
                last_emit = time.monotonic()
                yield ": ping\n\n"
            await asyncio.sleep(_TASK_EVENT_POLL_SECONDS)

    return StreamingResponse(
        _events(),
        media_type="text/event-stream",
        headers=dict(_SSE_HEADERS),
    )


@router.get(
    "/chat/task/{task_id}/artifacts/{name}",
    status_code=200,
    summary="Download a background task result artifact",
)
async def get_console_chat_task_artifact(
    task_id: str,
    name: str,
    caller_session_id: str | None = None,
) -> Response:
    """Download one artifact of a task whose result was spilled.

    ``caller_session_id`` is optional for compatibility with the detail
    endpoint; when provided, the record must belong to that caller. Only
    names listed on the record and inside the task directory are served.
    """
    record = await task_store.get_task(task_id)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Task not found: {task_id}",
        )
    if (
        caller_session_id
        and record.get("caller_session_id") != caller_session_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Task belongs to another session",
        )
    allowed = {
        item.get("name")
        for item in record.get("artifacts") or []
        if isinstance(item, dict)
    }
    if name not in allowed:
        raise HTTPException(
            status_code=404,
            detail=f"Artifact not found: {name}",
        )
    try:
        data = await task_artifacts.read_artifact(task_id, name)
    except (KeyError, ValueError, OSError) as exc:
        raise HTTPException(
            status_code=404,
            detail=f"Artifact not found: {name}",
        ) from exc
    return Response(
        content=data,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
        },
    )


@router.get(
    "/chat/tasks",
    status_code=200,
    summary="List background chat tasks",
)
async def list_console_chat_tasks(
    caller_session_id: str,
    state: str | None = None,
    parent_task_id: str | None = None,
    root_task_id: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> dict:
    """List the caller's tasks, newest first, with cursor pagination."""
    if state is not None and state not in task_store.ALL_STATES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown task state: {state}",
        )
    if not 0 <= limit <= task_store.MAX_TASK_PAGE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=(
                "limit must be between 0 and "
                f"{task_store.MAX_TASK_PAGE_SIZE}"
            ),
        )
    try:
        tasks, next_cursor = await task_store.list_tasks(
            caller_session_id=caller_session_id,
            state=state,
            parent_task_id=parent_task_id,
            root_task_id=root_task_id,
            limit=limit,
            cursor=cursor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "tasks": [
            task_store.task_view(record, include_status=False)
            for record in tasks
        ],
        "next_cursor": next_cursor,
    }


@router.post(
    "/chat/tasks/wait",
    status_code=200,
    summary="Wait for background chat tasks",
)
async def wait_console_chat_tasks(body: WaitTasksRequest) -> dict:
    """Wait until every (``all``) or any (``any``) task is terminal.

    ``timed_out`` reports that the wait deadline (at most 60s) expired
    before the condition was met; each task's own outcome is its
    ``state``. Every id must be owned by ``caller_session_id``.
    """
    if body.mode not in _WAIT_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown wait mode: {body.mode}",
        )
    if not 1 <= len(body.task_ids) <= _WAIT_MAX_TASKS:
        raise HTTPException(
            status_code=400,
            detail=(
                "task_ids must contain between 1 and " f"{_WAIT_MAX_TASKS} ids"
            ),
        )
    if any(not str(task_id).strip() for task_id in body.task_ids):
        raise HTTPException(
            status_code=400,
            detail="task_ids must not contain empty ids",
        )
    if (
        not math.isfinite(body.timeout)
        or not 0 <= body.timeout <= _WAIT_MAX_SECONDS
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "timeout must be a number between 0 and "
                f"{_WAIT_MAX_SECONDS:g} seconds"
            ),
        )
    return await _wait_for_tasks(
        body.task_ids,
        caller_session_id=body.caller_session_id,
        mode=body.mode,
        timeout=body.timeout,
    )


@router.post(
    "/chat/task/{task_id}/cancel",
    status_code=200,
    summary="Cancel a background chat task",
)
async def cancel_console_chat_task(
    task_id: str,
    caller_session_id: str,
    cascade: str = "request_cancel",
) -> dict:
    """Cancel a task, optionally cascading to its descendants.

    The state is written first (CAS ``running -> cancelled``) and the
    runner is stopped afterwards, so a later completion write cannot
    resurrect a cancelled task. Repeated calls are idempotent.

    ``abandon`` stops only this task, ``request_cancel`` also cancels
    every descendant, and ``terminate`` additionally waits for the
    cancelled runners to exit before returning.
    """
    if cascade not in _CANCEL_POLICIES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown cascade policy: {cascade}",
        )
    record = await task_store.get_task(task_id)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Task not found: {task_id}",
        )
    if record.get("caller_session_id") != caller_session_id:
        raise HTTPException(
            status_code=403,
            detail="Task belongs to another session",
        )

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
