# -*- coding: utf-8 -*-
"""
Heartbeat: run agent with HEARTBEAT.md as query at interval.
Uses config functions (get_heartbeat_config, get_heartbeat_query_path,
load_config) for paths and settings.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from contextlib import aclosing
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any, Dict, Optional

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from ...agents.utils.file_handling import read_text_file_with_encoding_fallback
from ...config import (
    get_heartbeat_config,
    get_heartbeat_query_path,
    load_config,
    read_last_dispatch,
)
from ...constant import (
    HEARTBEAT_FILE,
    HEARTBEAT_TARGET_INBOX,
    HEARTBEAT_TARGET_LAST,
)
from ..channels.schema import DEFAULT_CHANNEL
from ..inbox_store import append_event as append_inbox_event
from ..inbox_execution import InboxExecutionTrace, stream_inbox_query
from ..inbox_trace_store import create_trace, finalize_trace
from .models import _crontab_dow_to_name
from ...utils.io_utils import run_sync_io

logger = logging.getLogger(__name__)

# Pattern for "30m", "1h", "2h30m", "90s"
_EVERY_PATTERN = re.compile(
    r"^(?:(?P<hours>\d+)h)?(?:(?P<minutes>\d+)m)?(?:(?P<seconds>\d+)s)?$",
    re.IGNORECASE,
)

# 5-field cron: minute hour day month day_of_week
_CRON_FIELD_PATTERN = re.compile(
    r"^[\d\*\-/,]+$",
)
# DOW field accepts named abbreviations (mon-sun) per
# POSIX/APScheduler.  Supports: numeric cron chars, named
# abbreviations, or named ranges like mon-fri.
_DOW_NAMED = "(?:mon|tue|wed|thu|fri|sat|sun)"
_DOW_FIELD_PATTERN = re.compile(
    r"^(?:[\d\*\-/,]+|" + _DOW_NAMED + r"(?:-" + _DOW_NAMED + r")?(/[\d]+)?$)",
    re.IGNORECASE,
)
HEARTBEAT_JOB_ID = "_heartbeat"
HEARTBEAT_MISFIRE_GRACE_SECONDS = 60


def schedule(scheduler, agent_id, callback):
    config = get_heartbeat_config(agent_id)
    if getattr(config, "enabled", False):
        scheduler.add_job(
            callback,
            trigger=build_trigger(config.every),
            id=HEARTBEAT_JOB_ID,
            misfire_grace_time=HEARTBEAT_MISFIRE_GRACE_SECONDS,
            replace_existing=True,
        )
    elif scheduler.get_job(HEARTBEAT_JOB_ID):
        scheduler.remove_job(HEARTBEAT_JOB_ID)


def build_trigger(every):
    if is_cron_expression(every):
        minute, hour, day, month, day_of_week = parse_heartbeat_cron(every)
        return CronTrigger(
            minute=minute,
            hour=hour,
            day=day,
            month=month,
            day_of_week=day_of_week,
        )
    interval_seconds = parse_heartbeat_every(every)
    return IntervalTrigger(seconds=interval_seconds)


async def tick(workspace, channel_manager, agent_id):
    """Run the workspace heartbeat, including on standalone schedulers."""
    await run_heartbeat_once(
        workspace=workspace,
        channel_manager=channel_manager,
        agent_id=agent_id,
        workspace_dir=getattr(workspace, "workspace_dir", None),
    )


def is_cron_expression(every: str) -> bool:
    """Return True if *every* looks like a 5-field cron expression.

    The first four fields (minute, hour, day, month) accept only numeric
    cron characters.  The fifth field (day-of-week) additionally accepts
    the three-letter English abbreviations *mon*–*sun* which are valid in
    both POSIX cron and APScheduler's ``CronTrigger``.
    """
    parts = (every or "").strip().split()
    if len(parts) != 5:
        return False
    # First 4 fields: minute, hour, day, month — numeric only
    if not all(_CRON_FIELD_PATTERN.match(p) for p in parts[:4]):
        return False
    # 5th field: day-of-week — numeric OR named abbreviations
    return bool(_DOW_FIELD_PATTERN.match(parts[4]))


def parse_heartbeat_cron(every: str) -> tuple:
    """Parse and normalize a 5-field cron string.

    Returns (minute, hour, day, month, dow).
    """
    parts = every.strip().split()
    if len(parts) == 5:
        parts[4] = _crontab_dow_to_name(parts[4])
    return tuple(parts)


def parse_heartbeat_every(every: str) -> int:
    """Parse interval string (e.g. '30m', '1h') to total seconds.

    Note: cron expressions should be detected via ``is_cron_expression``
    *before* calling this function.
    """
    every = (every or "").strip()
    if not every:
        return 30 * 60  # default 30 min
    m = _EVERY_PATTERN.match(every)
    if not m:
        logger.warning("heartbeat every=%r invalid, using 30m", every)
        return 30 * 60
    hours = int(m.group("hours") or 0)
    minutes = int(m.group("minutes") or 0)
    seconds = int(m.group("seconds") or 0)
    total = hours * 3600 + minutes * 60 + seconds
    if total <= 0:
        return 30 * 60
    return total


def _in_active_hours(active_hours: Any) -> bool:
    """Return True if the current time in user timezone is within
    [start, end].
    """
    if (
        not active_hours
        or not hasattr(active_hours, "start")
        or not hasattr(active_hours, "end")
    ):
        return True
    try:
        start_parts = active_hours.start.strip().split(":")
        end_parts = active_hours.end.strip().split(":")
        start_t = time(
            int(start_parts[0]),
            int(start_parts[1]) if len(start_parts) > 1 else 0,
        )
        end_t = time(
            int(end_parts[0]),
            int(end_parts[1]) if len(end_parts) > 1 else 0,
        )
    except (ValueError, IndexError, AttributeError):
        return True
    user_tz = load_config().user_timezone or "UTC"
    try:
        now = datetime.now(ZoneInfo(user_tz)).time()
    except (ZoneInfoNotFoundError, KeyError):
        logger.warning(
            "Invalid timezone %r in config, falling back to UTC"
            " for heartbeat active hours check.",
            user_tz,
        )
        now = datetime.now(timezone.utc).time()
    if start_t <= end_t:
        return start_t <= now <= end_t
    return now >= start_t or now <= end_t


def _extract_message_preview(msg: dict[str, Any]) -> str | None:
    content = msg.get("content")
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif btype == "thinking" and isinstance(block.get("thinking"), str):
            parts.append(block["thinking"])
        elif btype == "tool_result":
            output = block.get("output")
            if isinstance(output, list):
                for out_block in output:
                    if (
                        isinstance(out_block, dict)
                        and out_block.get("type") == "text"
                        and isinstance(out_block.get("text"), str)
                    ):
                        parts.append(out_block["text"])
    text = "\n".join([p.strip() for p in parts if p and p.strip()]).strip()
    return text or None


def _last_trace_preview(messages: list[dict[str, Any]]) -> str | None:
    for msg in reversed(messages):
        preview = _extract_message_preview(msg)
        if preview:
            return preview
    return None


# pylint: disable=too-many-branches,too-many-statements
async def run_heartbeat_once(
    *,
    workspace: Any,
    channel_manager: Any,
    agent_id: Optional[str] = None,
    workspace_dir: Optional[Path] = None,
) -> None:
    """Run one heartbeat: read HEARTBEAT.md, run agent, optionally
    dispatch to last channel (target=last).
    """
    hb = await run_sync_io(get_heartbeat_config, agent_id)
    if not _in_active_hours(hb.active_hours):
        logger.debug("heartbeat skipped: outside active hours")
        return
    timeout_seconds = hb.timeout_seconds

    # Use workspace_dir if provided, otherwise fall back to global path
    if workspace_dir:
        path = Path(workspace_dir) / HEARTBEAT_FILE
    else:
        path = get_heartbeat_query_path()

    if not await run_sync_io(path.is_file):
        logger.debug("heartbeat skipped: no file at %s", path)
        return

    query_text = (
        await run_sync_io(read_text_file_with_encoding_fallback, path)
    ).strip()
    if not query_text:
        logger.debug("heartbeat skipped: empty query file")
        return

    # Build request: single user message with query text
    req: Dict[str, Any] = {
        "input": [
            {
                "role": "user",
                "content": [{"type": "text", "text": query_text}],
            },
        ],
        "session_id": "main",
        "user_id": "main",
        "channel": DEFAULT_CHANNEL,
        "request_context": {"source": "heartbeat"},
    }

    # Get last_dispatch from per-agent runtime state if agent_id is provided.
    last_dispatch = None
    if agent_id:
        last_dispatch = await run_sync_io(read_last_dispatch, agent_id)
    else:
        # Legacy: try root config
        config = await run_sync_io(load_config)
        last_dispatch = config.last_dispatch

    async def _run(dispatch=None, trace=None) -> None:
        # Deduplicate media-omission notices across messages in this turn.
        notice_dispatch: dict = {}
        async with aclosing(
            stream_inbox_query(workspace, req, trace, scheduled=True),
        ) as stream:
            async for event in stream:
                if dispatch is not None:
                    await channel_manager.send_event(
                        channel=dispatch.channel,
                        user_id=dispatch.user_id,
                        session_id=dispatch.session_id,
                        event=event,
                        meta={},
                        dispatched=notice_dispatch,
                    )

    target = (hb.target or "").strip().lower()
    if target == HEARTBEAT_TARGET_LAST and last_dispatch:
        ld = last_dispatch
        if ld.channel and (ld.user_id or ld.session_id):
            try:
                await asyncio.wait_for(_run(ld), timeout=timeout_seconds)
            except asyncio.TimeoutError:
                logger.warning(
                    "heartbeat run timed out after %ss",
                    timeout_seconds,
                )
            return

    if target == HEARTBEAT_TARGET_INBOX:
        run_id = str(uuid.uuid4())
        trace = InboxExecutionTrace()
        await create_trace(
            run_id,
            meta={
                "source": "heartbeat",
                "task_type": "agent",
                "target": target,
                "query_file": str(path),
                "agent_id": agent_id,
                "session_id": req["session_id"],
                "user_id": req["user_id"],
                "channel": req["channel"],
            },
        )

        try:
            await asyncio.wait_for(_run(trace=trace), timeout=timeout_seconds)
            await finalize_trace(run_id, status="success", trace=trace)
            body = _last_trace_preview(trace.messages) or (
                "Heartbeat task finished successfully."
            )
            await append_inbox_event(
                agent_id=agent_id,
                source_type="heartbeat",
                source_id=HEARTBEAT_JOB_ID,
                event_type="heartbeat_result",
                status="success",
                severity="info",
                title="Heartbeat result",
                body=body,
                payload={
                    "run_id": run_id,
                    "target": target,
                    "query_file": str(path),
                },
            )
        except asyncio.TimeoutError:
            logger.warning(
                "heartbeat run timed out after %ss",
                timeout_seconds,
            )
            await finalize_trace(
                run_id,
                status="timeout",
                trace=trace,
                error=f"timed out after {timeout_seconds}s",
            )
            await append_inbox_event(
                agent_id=agent_id,
                source_type="heartbeat",
                source_id=HEARTBEAT_JOB_ID,
                event_type="heartbeat_timeout",
                status="error",
                severity="error",
                title="Heartbeat timed out",
                body=f"Heartbeat run timed out after {timeout_seconds}s.",
                payload={
                    "run_id": run_id,
                    "target": target,
                    "query_file": str(path),
                },
            )
        except asyncio.CancelledError:
            await finalize_trace(run_id, status="cancelled", trace=trace)
            raise
        except Exception as e:  # pylint: disable=broad-except
            logger.exception("heartbeat run failed (inbox target)")
            await finalize_trace(
                run_id,
                status="error",
                trace=trace,
                error=repr(e),
            )
            await append_inbox_event(
                agent_id=agent_id,
                source_type="heartbeat",
                source_id=HEARTBEAT_JOB_ID,
                event_type="heartbeat_error",
                status="error",
                severity="error",
                title="Heartbeat execution failed",
                body=repr(e),
                payload={
                    "run_id": run_id,
                    "target": target,
                    "query_file": str(path),
                },
            )
            raise
        return

    # target main or no last_dispatch: run agent only, no dispatch
    try:
        await asyncio.wait_for(_run(), timeout=timeout_seconds)
    except asyncio.TimeoutError:
        logger.warning(
            "heartbeat run timed out after %ss",
            timeout_seconds,
        )
