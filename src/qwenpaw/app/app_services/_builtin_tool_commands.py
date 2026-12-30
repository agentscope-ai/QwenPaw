# -*- coding: utf-8 -*-
"""HITL slash commands for tool-call management.

Provides ``/tools``, ``/tool-bg``, and ``/tool-cancel`` as
:class:`CommandSpec` instances registered into the per-workspace
:class:`SlashCommandRegistry` via lifespan bootstrap.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...runtime.slash_command_registry import CommandSpec

if TYPE_CHECKING:
    from agentscope.message import Msg

    from ...tool_calls import ToolCallEntry, ToolCoordinator


def _owned_entries(
    coordinator: "ToolCoordinator",
    ctx: Any,
    call_id: str | None = None,
    run_id: str | None = None,
) -> list["ToolCallEntry"]:
    """Keep slash commands inside the request's own tool scope."""
    if not ctx.session_id or not ctx.agent_id:
        return []
    request = getattr(ctx, "request", None)
    chat_id = getattr(request, "_tool_chat_id", "")
    if not chat_id:
        return []
    if call_id is not None:
        return coordinator.matching_entries(
            call_id,
            run_id=run_id,
            session_id=ctx.session_id,
            agent_id=ctx.agent_id,
            chat_id=chat_id,
        )
    return [
        entry
        for entry in coordinator.list_entries(session_id=ctx.session_id)
        if entry.ctx.agent_id == ctx.agent_id and entry.ctx.chat_id == chat_id
    ]


async def _handle_tools(
    coordinator: "ToolCoordinator",
    ctx: Any,
    _args: str,
) -> "Msg":
    """List active tool calls in the current session."""
    from agentscope.message import Msg
    from agentscope.message._block import TextBlock

    active = _owned_entries(coordinator, ctx)
    if not active:
        text = "No active tool calls."
    else:
        lines = [f"Active tool calls ({len(active)}):"]
        for e in active:
            elapsed = ""
            try:
                import asyncio

                elapsed_s = (
                    asyncio.get_running_loop().time() - e.ctx.started_at
                )
                elapsed = f" {elapsed_s:.1f}s"
            except Exception:
                pass
            run = f" (run `{e.ctx.run_id}`)" if e.ctx.run_id else ""
            lines.append(
                f"- `{e.ctx.tool_call_id}`{run} "
                f"**{e.ctx.tool_name}** [{e.status.value}]{elapsed}",
            )
        text = "\n".join(lines)
    return Msg(
        name="assistant",
        role="assistant",
        content=[TextBlock(type="text", text=text)],
    )


async def _handle_tool_bg(
    coordinator: "ToolCoordinator",
    ctx: Any,
    args: str,
) -> "Msg":
    """Move a running tool call to background."""
    from agentscope.message import Msg
    from agentscope.message._block import TextBlock

    ids = args.split()
    if not 1 <= len(ids) <= 2:
        return Msg(
            name="assistant",
            role="assistant",
            content=[
                TextBlock(
                    type="text",
                    text="Usage: `/tool-bg <call_id> [run_id]`",
                ),
            ],
        )
    from ...tool_calls import OffloadReason

    call_id, *run = ids
    matches = _owned_entries(
        coordinator,
        ctx,
        call_id,
        run[0] if run else None,
    )
    ok = len(matches) == 1 and await coordinator.request_offload(
        matches[0],
        reason=OffloadReason.USER,
    )
    text = (
        f"Tool call `{call_id[:8]}` moved to background."
        if ok
        else f"Tool call `{call_id[:8]}` not found or already offloaded."
    )
    return Msg(
        name="assistant",
        role="assistant",
        content=[TextBlock(type="text", text=text)],
    )


async def _handle_tool_cancel(
    coordinator: "ToolCoordinator",
    ctx: Any,
    args: str,
) -> "Msg":
    """Cancel a running tool call."""
    from agentscope.message import Msg
    from agentscope.message._block import TextBlock

    ids = args.split()
    if not 1 <= len(ids) <= 2:
        return Msg(
            name="assistant",
            role="assistant",
            content=[
                TextBlock(
                    type="text",
                    text="Usage: `/tool-cancel <call_id> [run_id]`",
                ),
            ],
        )
    from ...tool_calls import CancelReason

    call_id, *run = ids
    matches = _owned_entries(
        coordinator,
        ctx,
        call_id,
        run[0] if run else None,
    )
    ok = len(matches) == 1 and await coordinator.cancel(
        matches[0],
        reason=CancelReason.USER,
    )
    text = (
        f"Tool call `{call_id[:8]}` cancelled."
        if ok
        else f"Tool call `{call_id[:8]}` not found."
    )
    return Msg(
        name="assistant",
        role="assistant",
        content=[TextBlock(type="text", text=text)],
    )


def build_tool_command_specs(
    tool_coordinator: "ToolCoordinator",
) -> list[CommandSpec]:
    """Create the three HITL command specs bound to *tool_coordinator*."""
    tc = tool_coordinator

    async def _tools_handler(ctx: Any, args: str) -> "Msg":
        return await _handle_tools(tc, ctx, args)

    async def _tool_bg_handler(ctx: Any, args: str) -> "Msg":
        return await _handle_tool_bg(tc, ctx, args)

    async def _tool_cancel_handler(ctx: Any, args: str) -> "Msg":
        return await _handle_tool_cancel(tc, ctx, args)

    return [
        CommandSpec(
            name="tools",
            handler=_tools_handler,
            category="control",
            help_text="List active tool calls in the current session.",
        ),
        CommandSpec(
            name="tool-bg",
            handler=_tool_bg_handler,
            category="control",
            help_text="Move a running tool call to background.",
        ),
        CommandSpec(
            name="tool-cancel",
            handler=_tool_cancel_handler,
            category="control",
            help_text="Cancel a running tool call.",
        ),
    ]


__all__ = ["build_tool_command_specs"]
