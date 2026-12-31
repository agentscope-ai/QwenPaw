# -*- coding: utf-8 -*-
"""Inspect and switch the loop owned by one conversation."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from copy import deepcopy

from fastapi import HTTPException

from ...modes.base import AgentMode
from ...modes.catalog import LoopModeInfo, build_loop_catalog
from ...runtime.hooks import HookContext
from ...schemas import AgentRequest
from ...utils.io_utils import run_async_to_completion
from ..agent_context import scoped_session_id
from .models import ChatSpec, ChatUpdate

logger = logging.getLogger(__name__)


def loop_context(
    workspace,
    session_id: str,
    saved: dict | None,
    chat: ChatSpec | None,
) -> HookContext:
    """Read both legacy flat and nested agent snapshots."""
    agent_state = saved or {}
    if isinstance(agent_state.get("agent"), dict):
        agent_state = agent_state["agent"]
    state = agent_state.get("mode_state")
    agent_id = workspace.agent_id
    return HookContext(
        request=AgentRequest(
            session_id=session_id,
            user_id=chat.user_id if chat else "",
            channel=chat.channel if chat else "",
        ),
        agent_id=agent_id,
        root_agent_id=agent_id,
        root_session_id=session_id,
        workspace_dir=getattr(workspace, "workspace_dir", None),
        app_services=getattr(workspace, "_app_services", None),
        session_id=session_id,
        session_state=agent_state,
        mode_state=state if isinstance(state, dict) else {},
        workspace=workspace,
        agent_config=workspace.config,
        agent=getattr(workspace, "agent", None),
    )


def inspect_loop_modes(
    ctx: HookContext,
    *,
    strict: bool = False,
) -> tuple[dict[str, LoopModeInfo], list[tuple[LoopModeInfo, AgentMode]]]:
    """Use the same catalog and session scope for status and switching."""
    catalog, ids = build_loop_catalog(ctx.workspace)
    by_id = {item.id: item for item in catalog}
    active = []
    with scoped_session_id(ctx.session_id):
        for mode in ctx.workspace.plugins.modes:
            descriptor = by_id.get(ids.get(mode.name, ""))
            if descriptor is None or descriptor.id == "default":
                continue
            try:
                if mode.is_active(ctx):
                    active.append((descriptor, mode))
            except Exception as exc:
                logger.warning(
                    "Failed to inspect loop mode '%s'",
                    mode.name,
                    exc_info=True,
                )
                if strict:
                    raise HTTPException(
                        409, "Cannot verify active loop"
                    ) from exc
    return by_id, active


@asynccontextmanager
async def idle_loop_chat(workspace, chat_id: str):
    """Exclude runs and other mode changes during a loop transition."""
    mgr = workspace.chat_manager
    chat = await mgr.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    sessions = workspace.sessions
    async with sessions.edit_idle_chat(chat) as idle:
        if not idle:
            raise HTTPException(409, "Stop the current run before switching")
        # Register the writer so deletion waits for any in-flight storage
        # updates, including rollback, before removing the conversation.
        with sessions.session_execution(workspace) as bind:
            bind((chat.session_id, chat.user_id, chat.channel))
            # A previous switch may have finished since the first lookup.
            chat = await mgr.get_chat(chat_id)
            if chat is None:
                raise HTTPException(404, "Chat not found")
            yield chat


async def switch_chat_loop(
    workspace,
    chat_id: str,
    patch: ChatUpdate,
    expected_active_mode_id: str | None,
) -> ChatSpec:
    """Reserve an idle conversation until both stores and gates agree."""
    async with idle_loop_chat(workspace, chat_id) as chat:
        saved = await workspace.session.get_session_state_dict(
            chat.session_id,
            chat.user_id,
            chat.channel,
        )
        ctx = loop_context(workspace, chat.session_id, saved, chat)
        catalog, active = inspect_loop_modes(ctx, strict=True)
        if (
            patch.loop_mode_id != "default"
            and patch.loop_mode_id not in catalog
        ):
            raise HTTPException(422, "Unknown loop mode")
        current = active[0][0].id if active else None
        if len(active) > 1 or current != expected_active_mode_id:
            raise HTTPException(409, "Active loop changed, refresh the chat")
        exiting = (
            active[0][1] if active and current != patch.loop_mode_id else None
        )
        return await run_async_to_completion(
            _apply_selection(chat, patch, ctx, saved, exiting),
        )


async def _apply_selection(
    chat: ChatSpec,
    patch: ChatUpdate,
    ctx: HookContext,
    saved: dict | None,
    exiting: AgentMode | None,
) -> ChatSpec:
    if exiting and patch.model_fields_set != {"loop_mode_id"}:
        raise HTTPException(422, "Switch the active loop separately")
    mgr = ctx.workspace.chat_manager
    updated = await mgr.patch_chat(chat.id, patch)
    if updated is None:
        raise HTTPException(404, "Chat not found")
    if exiting is None:
        return updated

    # Perform fallible storage writes before releasing any live gates.
    key = ["mode_state", exiting.name]
    if saved and isinstance(saved.get("agent"), dict):
        key.insert(0, "agent")
    previous = deepcopy(ctx.mode_state.get(exiting.name))
    removed = False
    try:
        if exiting.name in ctx.mode_state:
            await ctx.workspace.session.update_session_state(
                chat.session_id,
                key,
                None,
                chat.user_id,
                chat.channel,
                create_if_not_exist=False,
                delete=True,
            )
            removed = True
        with scoped_session_id(chat.session_id):
            await exiting.on_loop_exit(ctx)
            ctx.mode_state.pop(exiting.name, None)
            if exiting.is_active(ctx):
                raise HTTPException(409, "This loop cannot be exited")
    except Exception:
        try:
            if removed:
                await ctx.workspace.session.update_session_state(
                    chat.session_id,
                    key,
                    previous,
                    chat.user_id,
                    chat.channel,
                )
        finally:
            await mgr.patch_chat(
                chat.id,
                ChatUpdate(loop_mode_id=chat.loop_mode_id),
            )
        raise
    return updated
