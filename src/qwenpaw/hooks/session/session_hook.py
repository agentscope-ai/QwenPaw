# -*- coding: utf-8 -*-
"""Session load/save lifecycle hooks.

Loads persisted session state into ``ctx.session_state`` (PRE_AGENT_BUILD)
so the builder can inject it into the newly-constructed agent. Saves
agent state back to session storage after the response completes.
"""

from __future__ import annotations

import asyncio
import logging

from ..._session_request import is_ephemeral_request, is_review_request
from ..base import LifecycleHook
from ..cron.cron_hook import archived_cron_messages, restore_cron_context
from ...runtime._state_utils import StateProxy
from ...runtime.console_turn_state import (
    prepare_console_regeneration,
    repair_invalid_history_images,
    rewind_legacy_harness_turn,
    stamp_console_turn,
)
from ...runtime.hooks import HookContext, HookResult
from ...runtime.phases import Phase
from ...utils.io_utils import run_sync_io
from ..._session_signals import (
    SESSION_SAVE_SUCCEEDED_KEY,
    TRANSCRIPT_RECORDING_READY_KEY,
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
    TURN_COMMIT_KEY,
)

logger = logging.getLogger(__name__)


def _is_ephemeral_request(ctx: HookContext) -> bool:
    return is_ephemeral_request(ctx.request)


async def _rewind_harness_turn(ctx: HookContext, user_id, channel) -> bool:
    """Take out a regenerated Harness turn that ids do not find.

    The transcript knows what such a turn added to the context: the end of
    what a Harness saved, or nothing. It is read only for a chat that a
    user opened in the Console: the runtime names a handoff, which may be
    empty, for no other.
    """
    request_context = getattr(ctx.request, "request_context", None) or {}
    turn_id = request_context.get(TRANSCRIPT_TURN_ID_CONTEXT_KEY)
    ready = turn_id and request_context.get(TRANSCRIPT_RECORDING_READY_KEY)
    store = getattr(ctx.workspace, "transcript_store", None)
    state = ctx.session_state
    if (
        state is None
        or "harness_handoff" not in ctx.extras
        or not ready
        or store is None
    ):
        return False
    identity = dict(
        session_id=ctx.session_id,
        user_id=user_id,
        channel=channel,
        turn_id=str(turn_id),
    )
    context = (state.get("state") or {}).get("context") or [{}]
    if (context[-1].get("metadata") or {}).get("third_party_backend"):
        turn = await run_sync_io(store.replaced_append, **identity)
        if turn is not None:
            return rewind_legacy_harness_turn(state, turn)
    # A Harness turn that saved no context left nothing to take out.
    return await run_sync_io(store.replaces_unsaved_harness_turn, **identity)


class SessionLoadHook(LifecycleHook):
    """Load persisted session state before agent construction."""

    phase = Phase.PRE_AGENT_BUILD
    name = "session_load"
    priority = 10

    async def run(self, ctx: HookContext) -> HookResult:
        if _is_ephemeral_request(ctx):
            return HookResult()
        if ctx.workspace is None:
            return HookResult()
        session = getattr(ctx.workspace, "session", None)
        if session is None:
            return HookResult()
        try:
            request = ctx.request
            user_id = getattr(request, "user_id", "") or ctx.session_id
            channel = getattr(request, "channel", "") or ""

            proxy = StateProxy()
            await session.load_session_state(
                session_id=ctx.session_id,
                user_id=user_id,
                channel=channel,
                agent=proxy,
            )
            if proxy.data:
                ctx.session_state = proxy.data
                mode_state = proxy.data.get("mode_state")
                if isinstance(mode_state, dict):
                    loaded_mode_state = dict(mode_state)
                    loaded_mode_state.update(ctx.mode_state)
                    ctx.mode_state = loaded_mode_state
        except Exception:
            logger.exception("session_load: failed")
            raise
        if ctx.session_state:
            try:
                prepare_console_regeneration(ctx.session_state, ctx.request)
            except ValueError:
                if not await _rewind_harness_turn(ctx, user_id, channel):
                    raise
            if getattr(ctx.request, "channel", None) == "console":
                await asyncio.to_thread(
                    repair_invalid_history_images,
                    ctx.session_state,
                )
        return HookResult()


class SessionSaveHook(LifecycleHook):
    """Persist agent state after response completion."""

    phase = Phase.POST_RESPONSE
    name = "session_save"
    priority = 90

    async def run(self, ctx: HookContext) -> HookResult:
        ctx.extras[SESSION_SAVE_SUCCEEDED_KEY] = False
        if _is_ephemeral_request(ctx):
            return HookResult()
        if is_review_request(ctx.request):
            # The transcript commits the public answer after authorization.
            # Keep the original state, never the review's tool trace.
            pending = ctx.request.request_context.get(TURN_COMMIT_KEY)
            if pending is not None:
                pending["review_base"] = ctx.session_state or {}
            return HookResult()
        if ctx.workspace is None or ctx.agent is None:
            return HookResult()
        session = getattr(ctx.workspace, "session", None)
        if session is None:
            return HookResult()
        try:
            request = ctx.request
            user_id = getattr(request, "user_id", "") or ctx.session_id
            channel = getattr(request, "channel", "") or ""

            from ...runtime.turn_context import save_usage_with_history

            if save_usage_with_history():
                from ...token_usage.turn_usage import attach_turn_usage

                await attach_turn_usage(
                    session_id=ctx.session_id,
                    agent_id=ctx.workspace.agent_id,
                    agent_state=getattr(ctx.agent, "state", None),
                    archived_messages=archived_cron_messages(ctx),
                )
            restore_cron_context(ctx)
            proxy = StateProxy()
            proxy.data = ctx.agent.state_dict()
            stamp_console_turn(proxy.data, request, "completed")
            proxy.data["mode_state"] = ctx.mode_state
            save = session.save_session_state
            save_kwargs = {}
            request_context = getattr(request, "request_context", None) or {}
            turn_id = request_context.get(TRANSCRIPT_TURN_ID_CONTEXT_KEY)
            if (
                turn_id
                and request_context.get(TRANSCRIPT_RECORDING_READY_KEY)
                and callable(
                    getattr(type(session), "save_turn_session_state", None),
                )
            ):
                save = session.save_turn_session_state
                save_kwargs["turn_id"] = str(turn_id)
                if TURN_COMMIT_KEY in request_context:
                    save_kwargs["pending_commit"] = request_context[
                        TURN_COMMIT_KEY
                    ]
            await save(
                session_id=ctx.session_id,
                user_id=user_id,
                channel=channel,
                agent=proxy,
                **save_kwargs,
            )
            ctx.extras[SESSION_SAVE_SUCCEEDED_KEY] = (
                "pending_commit" not in save_kwargs
            )
        except Exception:
            logger.exception("session_save: failed")
            raise
        return HookResult()


__all__ = ["SessionLoadHook", "SessionSaveHook"]
