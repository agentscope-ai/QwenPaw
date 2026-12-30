# -*- coding: utf-8 -*-
"""API routes for tool call lifecycle management."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from ...tool_calls import ToolCallEntry, ToolCoordinator

router = APIRouter(prefix="/tool-calls", tags=["tool-calls"])


# ─── Pydantic models ───


class ToolCallInfo(BaseModel):
    run_id: str | None = None
    tool_call_id: str
    instance_id: str
    chat_id: str
    tool_name: str
    session_id: str
    agent_id: str
    status: str
    started_at: float
    elapsed: float
    offload_remaining: float | None
    kill_remaining: float | None
    extra: dict[str, Any]
    end_state: str | None
    force_cancelled: bool
    max_internal_timeout_secs: float | None
    # Present after backgrounding; console uses this to skip fg completions.
    offload_reason: str | None = None


class ListResponse(BaseModel):
    items: list[ToolCallInfo]
    total: int


class CancelRequest(BaseModel):
    force: bool = False


class ExtendRequest(BaseModel):
    seconds: float | None = Field(default=None, gt=0)
    no_deadline: bool = False
    target: str = Field(
        default="offload",
        pattern="^(offload|kill)$",
    )


# ─── Helpers ───


def _get_coordinator(request: Request) -> ToolCoordinator:
    app_services = getattr(request.app.state, "app_services", None)
    if app_services is None:
        raise HTTPException(503, "Service not available")
    coordinator = getattr(app_services, "tool_coordinator", None)
    if coordinator is None:
        raise HTTPException(503, "ToolCoordinator not available")
    return coordinator


def _get_entry(
    request: Request,
    tool_call_id: str,
    session_id: str,
    run_id: str | None,
) -> tuple[ToolCoordinator, ToolCallEntry]:
    """Resolve the scoped call or return the API's not-found response."""
    coordinator = _get_coordinator(request)
    matches = coordinator.matching_entries(
        tool_call_id,
        run_id=run_id,
        session_id=session_id,
        agent_id=request.headers.get("X-Agent-Id"),
        chat_id=request.query_params.get("chat_id"),
        instance_id=request.query_params.get("instance_id"),
    )
    if not matches:
        raise HTTPException(404, "Tool call not found")
    if len(matches) > 1:
        raise HTTPException(409, "Specify a unique tool instance")
    return coordinator, matches[0]


def _entry_to_info(
    entry: ToolCallEntry,
    coordinator: ToolCoordinator,
) -> ToolCallInfo:
    ctx = entry.ctx
    now = asyncio.get_running_loop().time()
    hook = coordinator.hooks.get(ctx.tool_name)
    return ToolCallInfo(
        run_id=ctx.run_id,
        tool_call_id=ctx.tool_call_id,
        instance_id=entry.instance_id,
        chat_id=ctx.chat_id,
        tool_name=ctx.tool_name,
        session_id=ctx.session_id,
        agent_id=ctx.agent_id,
        status=entry.status.value,
        started_at=ctx.started_at,
        elapsed=(entry.completed_at or now) - ctx.started_at,
        **_remaining_snapshot(entry, now),
        extra=ctx.extra,
        end_state=entry.end_state,
        force_cancelled=entry.force_cancelled,
        max_internal_timeout_secs=hook.max_internal_timeout_secs
        if hook is not None
        else None,
        offload_reason=(
            ctx.offload_reason.value
            if ctx.offload_reason is not None
            else None
        ),
    )


def _remaining_snapshot(
    entry: ToolCallEntry,
    now: float,
) -> dict[str, float | None]:
    """Return current remaining values for an entry's deadlines."""
    ctx = entry.ctx
    return {
        "offload_remaining": (
            max(0.0, ctx.offload_deadline - now)
            if ctx.offload_deadline is not None
            else None
        ),
        "kill_remaining": (
            max(0.0, ctx.kill_deadline - now)
            if ctx.kill_deadline is not None
            else None
        ),
    }


# ─── Endpoints ───


@router.get("/{session_id}", response_model=ListResponse)
async def list_calls(
    session_id: str,
    request: Request,
) -> ListResponse:
    coordinator = _get_coordinator(request)
    entries = coordinator.list_entries(
        session_id=session_id,
        agent_id=request.headers.get("X-Agent-Id"),
    )
    chat_id = request.query_params.get("chat_id")
    items = [
        _entry_to_info(entry, coordinator)
        for entry in entries
        if chat_id is None or chat_id == entry.ctx.chat_id
    ]
    return ListResponse(items=items, total=len(items))


@router.get("/{session_id}/{tool_call_id}", response_model=ToolCallInfo)
async def get_call(
    session_id: str,
    tool_call_id: str,
    request: Request,
    run_id: str | None = None,
) -> ToolCallInfo:
    coordinator, entry = _get_entry(request, tool_call_id, session_id, run_id)
    return _entry_to_info(entry, coordinator)


@router.post("/{session_id}/{tool_call_id}/offload", status_code=202)
async def offload_call(
    session_id: str,
    tool_call_id: str,
    request: Request,
    run_id: str | None = None,
) -> dict[str, Any]:
    coordinator, entry = _get_entry(request, tool_call_id, session_id, run_id)
    ok = await coordinator.request_offload(entry)
    if not ok:
        raise HTTPException(
            409,
            "Cannot offload (not running, or kill window too short; "
            "extend timeout first)",
        )
    return {"status": "accepted", "tool_call_id": tool_call_id}


@router.post("/{session_id}/{tool_call_id}/cancel", status_code=202)
async def cancel_call(
    session_id: str,
    tool_call_id: str,
    request: Request,
    body: CancelRequest | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    coordinator, entry = _get_entry(request, tool_call_id, session_id, run_id)
    force = body.force if body else False
    ok = await coordinator.cancel(entry, force=force)
    if not ok:
        raise HTTPException(409, "Cannot cancel")
    return {"status": "accepted", "tool_call_id": tool_call_id}


@router.post(
    "/{session_id}/{tool_call_id}/extend-deadline",
    status_code=202,
)
async def extend_deadline(
    session_id: str,
    tool_call_id: str,
    request: Request,
    body: ExtendRequest,
    run_id: str | None = None,
) -> dict[str, Any]:
    coordinator, entry = _get_entry(request, tool_call_id, session_id, run_id)

    if body.target == "kill":
        ok = await coordinator.extend_kill_deadline(
            entry,
            seconds=body.seconds,
            no_deadline=body.no_deadline,
            session_id=session_id,
            run_id=entry.ctx.run_id,
            agent_id=entry.ctx.agent_id,
        )
    else:
        ok = await coordinator.extend_offload_deadline(
            entry,
            seconds=body.seconds,
            no_deadline=body.no_deadline,
            session_id=session_id,
            run_id=entry.ctx.run_id,
            agent_id=entry.ctx.agent_id,
        )

    if not ok:
        raise HTTPException(
            409,
            "Cannot extend deadline (capped or invalid)",
        )

    return {
        "status": "accepted",
        "tool_call_id": tool_call_id,
        **_remaining_snapshot(entry, asyncio.get_running_loop().time()),
    }


@router.get("/{session_id}/{tool_call_id}/output")
async def get_output(
    session_id: str,
    tool_call_id: str,
    request: Request,
    run_id: str | None = None,
) -> dict[str, Any]:
    _, entry = _get_entry(request, tool_call_id, session_id, run_id)
    content_blocks = []
    if entry.final_response and entry.final_response.content:
        for block in entry.final_response.content:
            content_blocks.append(block.model_dump())
    return {
        "tool_call_id": tool_call_id,
        "is_closed": entry.stream.is_closed,
        "final_state": entry.end_state,
        "content": content_blocks,
    }


@router.get("/{session_id}/{tool_call_id}/stream")
async def stream_output(
    session_id: str,
    tool_call_id: str,
    request: Request,
    run_id: str | None = None,
) -> StreamingResponse:
    _, entry = _get_entry(request, tool_call_id, session_id, run_id)

    async def _generate():
        async for chunk in entry.stream.subscribe():
            data = {"type": "chunk"}
            if hasattr(chunk, "model_dump"):
                data["data"] = chunk.model_dump()
            else:
                data["data"] = str(chunk)
            yield f"data: {json.dumps(data)}\n\n"
        yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(
        _generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
