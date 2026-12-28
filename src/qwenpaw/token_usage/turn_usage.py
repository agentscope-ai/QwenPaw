# -*- coding: utf-8 -*-
"""Per-turn token/context usage: compute, reconcile, persist."""

from __future__ import annotations

import logging
from typing import Any

from ..utils.io_utils import run_sync_io
from .model_wrapper import TokenRecordingModelWrapper

logger = logging.getLogger(__name__)

TURN_USAGE_META_KEY = "qwenpaw_turn_usage"


def fmt_tokens(n: int) -> str:
    """Format token count for terminal output."""
    return f"{n / 1000:.1f}K" if n >= 1000 else str(n)


def reconcile_turn_completion_from_stats(
    turn: dict[str, Any],
    stats: dict[str, Any],
) -> dict[str, Any]:
    """Patch under-reported ``completion_tokens`` from state estimate."""
    latest_out = int(stats.get("latest_assistant_tokens", 0) or 0)
    actual_out = int(turn.get("completion_tokens", 0) or 0)
    if latest_out > 0 and actual_out <= 1 and latest_out > actual_out:
        prompt_tokens = int(turn.get("prompt_tokens", 0) or 0)
        return {
            **turn,
            "completion_tokens": latest_out,
            "total_tokens": prompt_tokens + latest_out,
            "estimated": True,
        }
    return turn


def _turn_from_stats(stats: dict[str, Any]) -> dict[str, Any] | None:
    """Build estimated turn usage from a context-stats snapshot."""
    est = int(stats.get("estimated_tokens", 0) or 0)
    if est <= 0:
        return None
    latest_out = int(stats.get("latest_assistant_tokens", 0) or 0)
    return {
        "provider_id": "",
        "model_name": "",
        "prompt_tokens": max(est - latest_out, 0),
        "completion_tokens": latest_out,
        "total_tokens": est,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_eligible_input_tokens": 0,
        "cache_observed": False,
        "cache_hit_rate": None,
        "estimated": True,
    }


def _message_turn_usage(msg: Any) -> dict[str, Any] | None:
    """Read persisted per-turn usage from one message."""
    metadata = getattr(msg, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    payload = metadata.get(TURN_USAGE_META_KEY)
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    return usage if isinstance(usage, dict) else None


def add_session_cache_usage(
    turn: dict[str, Any] | None,
    messages: Any,
    previous_usage: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Add token-weighted cache totals for the current durable session."""
    if turn is None:
        return None
    cache_read = 0
    cache_eligible = 0
    cache_observed = False
    if previous_usage is not None:
        cache_read = int(
            previous_usage.get(f"session_cache_read_tokens", 0) or 0,
        )
        cache_eligible = int(
            previous_usage.get(f"session_cache_eligible_input_tokens", 0) or 0,
        )
        cache_observed = bool(
            previous_usage.get(f"session_cache_observed", False),
        )
    current = find_turn_closing_assistant_in_context(messages)
    history = () if previous_usage is not None else messages or []
    for msg in reversed(history):
        if msg is current:
            continue
        usage = _message_turn_usage(msg)
        if usage is None:
            continue
        if "session_cache_observed" in usage:
            cache_read += int(
                usage.get("session_cache_read_tokens", 0) or 0,
            )
            cache_eligible += int(
                usage.get(
                    "session_cache_eligible_input_tokens",
                    0,
                )
                or 0,
            )
            cache_observed = cache_observed or bool(
                usage.get("session_cache_observed", False),
            )
            break
        if not usage.get("cache_observed", False):
            continue
        cache_read += int(usage.get("cache_read_tokens", 0) or 0)
        cache_eligible += int(
            usage.get("cache_eligible_input_tokens", 0) or 0,
        )
        cache_observed = True
    if turn.get("cache_observed", False):
        cache_read += int(turn.get("cache_read_tokens", 0) or 0)
        cache_eligible += int(
            turn.get("cache_eligible_input_tokens", 0) or 0,
        )
        cache_observed = True
    return {
        **turn,
        "session_cache_read_tokens": cache_read,
        "session_cache_eligible_input_tokens": cache_eligible,
        "session_cache_observed": cache_observed,
        "session_cache_hit_rate": (
            cache_read / cache_eligible * 100 if cache_eligible > 0 else None
        ),
    }


async def snapshot_context_usage_for_state(
    state: Any,
    agent_id: str,
    preferred_max_input_length: int = 0,
) -> dict[str, Any] | None:
    """Character-based token estimate from ``AgentState``."""
    try:
        from ..config.config import (
            load_agent_config,
            get_model_max_input_length,
        )
        from ..agents.utils.context_stats import estimate_context_tokens
        from ..agents.utils.estimate_token_counter import (
            EstimatedTokenCounter,
        )

        max_input_length = int(preferred_max_input_length or 0)
        if max_input_length <= 0:
            agent_config = load_agent_config(agent_id)
            max_input_length = int(
                (await run_sync_io(get_model_max_input_length, agent_config))
                or 0,
            )
        if max_input_length <= 0:
            return None

        stats = await estimate_context_tokens(
            state,
            EstimatedTokenCounter(),
            max_input_length,
        )
        details = stats.pop("messages_detail", None) or []

        last_user_idx = -1
        for idx, msg_stat in enumerate(details):
            if getattr(msg_stat, "role", "") == "user":
                last_user_idx = idx
        latest_assistant_tokens = 0
        start = last_user_idx + 1
        for msg_stat in reversed(details[start:]):
            if getattr(msg_stat, "role", "") == "assistant":
                latest_assistant_tokens = int(
                    getattr(msg_stat, "total_tokens", 0) or 0,
                )
                break
        stats["latest_assistant_tokens"] = latest_assistant_tokens
        return stats
    except Exception:
        logger.debug("Failed to snapshot context usage", exc_info=True)
        return None


async def resolve_turn_usage(
    *,
    session_id: str,
    agent_id: str,
    session: Any,
    user_id: str,
    channel: str,
    estimate_missing_usage: bool = True,
    runtime_state: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, Any | None]:
    """Resolve turn/ctx from provider usage + full agent-state estimate."""
    turn = TokenRecordingModelWrapper.pop_usage_for_session(session_id)
    if session is None:
        return turn, None, None

    scroll: dict[str, Any] = {}
    agent_state = (
        _agent_state_from_snapshot(runtime_state, scroll)
        if runtime_state is not None
        else await _load_agent_state(
            session=session,
            session_id=session_id,
            user_id=user_id,
            scroll=scroll,
            channel=channel,
        )
    )
    if agent_state is None:
        return turn, None, None

    # Usage is estimated on the model view. Return the untouched state to
    # persist_turn_usage so the checkpoint never replaces the original reply.
    usage_state = agent_state
    if scroll.get("turn_checkpoints"):
        from ..agents.context.scroll.active_turn import (
            load_checkpoints,
            project_messages,
        )

        messages = project_messages(
            agent_state.context,
            load_checkpoints(scroll),
        )
        usage_state = agent_state.model_copy(update={"context": messages})

    turn, ctx = await _resolve_usage_from_state(
        turn,
        usage_state,
        agent_id,
        estimate_missing_usage=estimate_missing_usage,
    )
    turn = add_session_cache_usage(turn, getattr(agent_state, "context", None))
    return turn, ctx, agent_state


async def _resolve_usage_from_state(
    turn: dict[str, Any] | None,
    agent_state: Any,
    agent_id: str,
    *,
    estimate_missing_usage: bool = True,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    context_size = int((turn or {}).get("context_size", 0) or 0)
    stats = await snapshot_context_usage_for_state(
        agent_state,
        agent_id,
        preferred_max_input_length=context_size,
    )
    if not stats:
        return turn, None

    ctx = {
        "estimated_tokens": stats["estimated_tokens"],
        "max_input_length": stats["max_input_length"],
        "context_usage_ratio": stats["context_usage_ratio"],
    }
    if turn is None and estimate_missing_usage:
        turn = _turn_from_stats(stats)
    elif turn is not None:
        turn = reconcile_turn_completion_from_stats(turn, stats)
    return turn, ctx


def find_turn_closing_assistant_in_context(messages: Any) -> Any | None:
    """Last assistant message after the latest user message."""
    if not messages:
        return None
    for msg in reversed(messages):
        role = getattr(msg, "role", None)
        if role == "user":
            break
        if role == "assistant":
            return msg
    return None


def _write_turn_usage_meta(
    msg: Any,
    turn: dict[str, Any] | None,
    ctx: dict[str, Any] | None,
) -> bool:
    """Write usage meta onto an assistant message."""
    if msg is None or (turn is None and ctx is None):
        return False
    meta = getattr(msg, "metadata", None)
    if not isinstance(meta, dict):
        meta = {}
        msg.metadata = meta
    meta[TURN_USAGE_META_KEY] = {
        "usage": turn,
        "context_usage": ctx,
    }
    return True


async def attach_turn_usage(
    *,
    session_id: str,
    agent_id: str,
    agent_state: Any,
    archived_messages: list[Any],
    context_manager: Any = None,
) -> None:
    """Attach usage to the current turn before its state is saved."""
    turn = TokenRecordingModelWrapper.pop_usage_for_session(session_id)
    if agent_state is None:
        return
    try:
        usage_state = agent_state
        if hasattr(context_manager, "project_model_messages"):
            projected = context_manager.project_model_messages(
                agent_state.context,
            )
            usage_state = agent_state.model_copy(update={"context": projected})
        turn, ctx = await _resolve_usage_from_state(
            turn,
            usage_state,
            agent_id,
        )
        messages = agent_state.context
        msg = find_turn_closing_assistant_in_context(messages)
        turn = add_session_cache_usage(turn, [*archived_messages, *messages])
        _write_turn_usage_meta(msg, turn, ctx)
    except Exception:
        logger.warning("turn usage attachment skipped", exc_info=True)


async def _load_agent_state(
    *,
    session: Any,
    session_id: str,
    user_id: str,
    channel: str,
    scroll: dict | None = None,
) -> Any | None:
    """Load ``AgentState`` from session store."""
    try:
        state = await session.get_session_state_dict(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            allow_not_exist=True,
        )
    except Exception:
        logger.debug("get_session_state_dict skipped", exc_info=True)
        return None
    return _agent_state_from_snapshot(state, scroll)


def _agent_state_from_snapshot(
    state: dict[str, Any],
    scroll: dict | None = None,
) -> Any | None:
    """Parse the agent component of a persisted or pending snapshot."""
    if not state:
        return None
    agent_raw = state.get("agent", {})
    if scroll is not None and isinstance(agent_raw.get("scroll"), dict):
        scroll.update(agent_raw["scroll"])
    state_raw = agent_raw.get("state")
    if not isinstance(state_raw, dict):
        return None
    try:
        from agentscope.state import AgentState

        return AgentState.model_validate(state_raw)
    except Exception:
        logger.debug("AgentState parse skipped", exc_info=True)
        return None


async def persist_turn_usage(
    *,
    session: Any,
    session_id: str,
    user_id: str,
    channel: str,
    turn: dict[str, Any] | None,
    ctx: dict[str, Any] | None,
    agent_state: Any | None = None,
) -> None:
    """Attach turn/ctx meta to the closing assistant."""
    if turn is None and ctx is None:
        return
    if agent_state is None:
        agent_state = await _load_agent_state(
            session=session,
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        )
    if agent_state is None:
        return
    try:
        msg = find_turn_closing_assistant_in_context(
            getattr(agent_state, "context", None),
        )
        if _write_turn_usage_meta(msg, turn, ctx):
            await session.update_session_state(
                session_id=session_id,
                key="agent.state",
                value=agent_state.model_dump(mode="json"),
                user_id=user_id,
                channel=channel,
                create_if_not_exist=False,
            )
    except Exception:
        logger.warning(
            "update_session_state for turn usage skipped",
            exc_info=True,
        )


async def commit_turn_usage(
    *,
    session: Any,
    agent_id: str,
    session_id: str,
    user_id: str,
    channel: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve and persist usage for a finished channel turn."""
    if not session_id:
        return None, None
    try:
        turn, ctx, agent_state = await resolve_turn_usage(
            session_id=session_id,
            agent_id=agent_id,
            session=session,
            user_id=user_id,
            channel=channel,
        )
        if turn is None and ctx is None:
            return None, None
        if turn:
            logger.info("Usage for session %s: %s", session_id, turn)
        if session is not None:
            try:
                await persist_turn_usage(
                    session=session,
                    session_id=session_id,
                    user_id=user_id,
                    channel=channel,
                    turn=turn,
                    ctx=ctx,
                    agent_state=agent_state,
                )
            except Exception:
                logger.warning("turn usage persist skipped", exc_info=True)
        return turn, ctx
    except Exception:
        logger.warning("turn usage commit skipped", exc_info=True)
        return None, None


def discard_turn_usage(session_id: str) -> None:
    """Drop staged usage for a channel turn."""
    if session_id:
        TokenRecordingModelWrapper.pop_usage_for_session(session_id)
