# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..constant import WORKING_DIR
from ..utils.io_utils import (
    read_json,
    run_sync_io,
    unlink_async,
    write_json_atomic,
)
from .visible_output import visible_text

if TYPE_CHECKING:
    from .inbox_execution import InboxExecutionTrace

_TRACE_DIR = WORKING_DIR / "inbox_traces"
_LOCK = asyncio.Lock()


def _trace_path(run_id: str) -> Path:
    return _TRACE_DIR / f"{run_id}.json"


def _read_trace(run_id: str) -> dict[str, Any]:
    path = _trace_path(run_id)
    if not path.exists():
        return {
            "run_id": run_id,
            "created_at": time.time(),
            "completed_at": None,
            "status": "running",
            "meta": {},
            "events": [],
        }
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError("invalid trace file")
    data.setdefault("events", [])
    return data


def _write_trace(run_id: str, payload: dict[str, Any]) -> None:
    path = _trace_path(run_id)
    write_json_atomic(
        path,
        payload,
        sort_keys=True,
    )


async def create_trace(
    run_id: str,
    *,
    meta: dict[str, Any] | None = None,
) -> None:
    async with _LOCK:
        payload = {
            "run_id": run_id,
            "created_at": time.time(),
            "completed_at": None,
            "status": "running",
            "meta": meta or {},
            "events": [],
        }
        await run_sync_io(_write_trace, run_id, payload)


async def finalize_trace(
    run_id: str,
    *,
    status: str,
    trace: InboxExecutionTrace | None = None,
    error: str | None = None,
) -> None:
    async with _LOCK:
        payload = await run_sync_io(_read_trace, run_id)
        payload["status"] = status
        payload["completed_at"] = time.time()
        if trace is not None:
            payload["events"] = trace.events
            if trace.run_id is not None:
                payload["meta"]["execution_run_id"] = trace.run_id
        if error is not None:
            payload["error"] = error
        await run_sync_io(_write_trace, run_id, payload)


async def get_trace(run_id: str) -> dict[str, Any] | None:
    path = _trace_path(run_id)
    if not path.exists():
        return None
    async with _LOCK:
        return await run_sync_io(_read_visible_trace, run_id)


def _read_visible_trace(run_id: str) -> dict[str, Any]:
    trace = _read_trace(run_id)
    # Earlier executions stored raw assistant snapshots. Only project the
    # freshly decoded read result, never the file used by the trace writer.
    for entry in trace["events"] or []:
        event = entry.get("event") if isinstance(entry, dict) else None
        if not isinstance(event, dict):
            continue
        role = event.get("role")
        content = event.get("content")
        if isinstance(content, str):
            event["content"] = visible_text(content, role)
        elif isinstance(content, list):
            for block in content:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "text"
                    and isinstance(block.get("text"), str)
                ):
                    block["text"] = visible_text(block["text"], role)
    return trace


async def delete_trace(run_id: str) -> bool:
    if not run_id:
        return False
    path = _trace_path(run_id)
    async with _LOCK:
        if not path.exists():
            return False
        await unlink_async(path)
    return True
