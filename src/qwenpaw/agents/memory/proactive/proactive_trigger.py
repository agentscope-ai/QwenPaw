# -*- coding: utf-8 -*-
"""Trigger logic for proactive conversation feature."""

import asyncio
import logging
from contextvars import Context
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Dict, Optional, Any

from ....checkpoints.runtime import RUNTIME
from .proactive_types import ProactiveConfig
from .proactive_responder import generate_proactive_response
from .proactive_utils import (
    get_last_message_ts,
    ensure_tz_aware,
    is_agent_busy,
)

if TYPE_CHECKING:
    from ....app.workspace import Workspace

logger = logging.getLogger(__name__)

# Global storage for proactive configurations per session
proactive_configs: Dict[str, ProactiveConfig] = {}
proactive_tasks: Dict[str, asyncio.Task] = {}


# Store workspace references to avoid creating duplicate Workspaces
proactive_workspaces: Dict[str, Any] = {}


def enable_proactive_for_session(
    session_id: str,
    idle_minutes: int = 30,
    workspace: Optional["Workspace"] = None,
) -> str:
    """Enable proactive for the given session and start monitoring.

    Args:
        session_id: Session identifier.
        idle_minutes: Idle threshold in minutes before triggering proactive.
        workspace: Current running Workspace to reuse. Must be provided
            to avoid creating duplicate Workspace instances.
    """
    if workspace is None:
        raise ValueError(
            "workspace must be provided to enable_proactive_for_session. "
            "Pass the current HookContext.workspace from the command handler.",
        )

    # Store the workspace reference for the trigger loop to use
    proactive_workspaces[session_id] = workspace

    config = ProactiveConfig(
        enabled=True,
        idle_minutes=idle_minutes,
        last_user_interaction=datetime.now(timezone.utc),
        mode_enabled_time=datetime.now(timezone.utc),
    )
    proactive_configs[session_id] = config

    # Start the proactive trigger loop if not already running
    if session_id not in proactive_tasks or proactive_tasks[session_id].done():
        task = asyncio.create_task(
            _run_trigger_loop(session_id),
            context=Context(),
        )
        proactive_tasks[session_id] = task

    return f"Proactive mode enabled with {idle_minutes} minute idle threshold."


async def disable_proactive_for_session(
    session_id: str,
) -> str:
    """Disable proactive for the given session and clean up resources.

    Cancels the background trigger loop task, removes the session
    entry from both ``proactive_tasks`` and ``proactive_configs``,
    and returns a human-readable confirmation message.
    """
    task = proactive_tasks.pop(session_id, None)
    proactive_configs.pop(session_id, None)
    proactive_workspaces.pop(session_id, None)
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    return "Proactive mode disabled."


def rebind_proactive_workspace(workspace) -> None:
    """Move future checks to the published instance of the same runtime."""
    for key, previous in proactive_workspaces.items():
        if (
            previous is not workspace
            and previous.sessions is workspace.sessions
        ):
            proactive_workspaces[key] = workspace


async def stop_workspace_monitors(workspace) -> None:
    """Release timers that still belong to the retiring workspace."""
    for key in list(proactive_workspaces):
        if proactive_workspaces.get(key) is workspace:
            await disable_proactive_for_session(key)


async def _run_trigger_loop(
    session_id: str,
) -> None:
    """Internal function to run the trigger loop."""
    try:
        await proactive_trigger_loop(session_id)
    except Exception as e:
        logger.error(f"Error in proactive trigger: {e}")


async def is_last_message_proactive(workspace: Any) -> bool:
    """Check if the last message in session was a proactive message."""
    from agentscope.state import AgentState
    from ....app.chats.utils import (
        agentscope_msg_to_message,
        parse_legacy_memory_state,
    )

    try:
        chats = await workspace.chat_manager.list_chats()

        # Find the most recently updated session
        sessions_with_ts = [(ensure_tz_aware(s.updated_at), s) for s in chats]
        _, latest_session = max(sessions_with_ts)

        session_id = latest_session.session_id
        user_id = latest_session.user_id
        channel = latest_session.channel

        state = await workspace.session.get_session_state_dict(
            session_id,
            user_id,
            channel,
        )

        agent_raw = state.get("agent", {})
        messages = []

        state_raw = agent_raw.get("state")
        if isinstance(state_raw, dict):
            try:
                agent_state = AgentState.model_validate(state_raw)
                messages = list(agent_state.context)
            except Exception:
                pass

        if not messages:
            memories_data = agent_raw.get("memory", [])
            if memories_data:
                messages, _summary = parse_legacy_memory_state(memories_data)

        serializable_messages = agentscope_msg_to_message(messages)

        latest_msg = serializable_messages[-1]
        contents = getattr(latest_msg, "contents", [])

        if not contents or not isinstance(contents, list):
            return "[PROACTIVE]" in str(latest_msg)

        for content_item in contents:
            text_content = ""
            if hasattr(content_item, "text"):
                text_content = content_item.text

            if "[PROACTIVE]" in text_content:
                return True

        return False

    except Exception as e:
        logger.warning(f"Could not check if last message was proactive: {e}")
        return False


def _should_trigger_proactive(
    config: ProactiveConfig,
    last_interaction_tz_aware: datetime,
    current_time: datetime,
) -> bool:
    """Determine if proactive trigger conditions are met."""
    elapsed_time = current_time - last_interaction_tz_aware
    elapsed_minutes = elapsed_time.total_seconds() / 60.0

    if elapsed_minutes < config.idle_minutes:
        return False

    if not config.mode_enabled_time:
        return True

    mode_enabled_time_tz_aware = ensure_tz_aware(config.mode_enabled_time)
    time_since_mode_enabled = (
        current_time - mode_enabled_time_tz_aware
    ).total_seconds() / 60.0

    return time_since_mode_enabled >= config.idle_minutes


async def _handle_proactive_trigger(
    session_id: str,
    config: ProactiveConfig,
    last_trigger_attempt: Optional[datetime],
    workspace: "Workspace",
) -> Optional[datetime]:
    """Handle the logic when a proactive trigger is attempted."""
    now_utc = datetime.now(timezone.utc)

    # Check cooldown and running task status
    if config.running_task_id is not None:
        return last_trigger_attempt

    if last_trigger_attempt is not None:
        time_since_last_attempt = (
            now_utc - ensure_tz_aware(last_trigger_attempt)
        ).total_seconds()
        if time_since_last_attempt <= 60:
            return last_trigger_attempt

    # Check if last message is already proactive
    # Added None checks to satisfy MyPy and ensure logic correctness
    if config.last_user_interaction is None:
        return last_trigger_attempt

    last_interaction_tz_aware = ensure_tz_aware(config.last_user_interaction)

    if config.mode_enabled_time is None:
        return last_trigger_attempt

    mode_enabled_time_tz_aware = ensure_tz_aware(config.mode_enabled_time)

    last_interaction_was_before_mode_enabled = (
        last_interaction_tz_aware <= mode_enabled_time_tz_aware
    )

    if not last_interaction_was_before_mode_enabled:
        if await is_last_message_proactive(workspace):
            logger.info("Last Proactive Message Unresponded, skipping")
            return now_utc

    if (
        proactive_workspaces.get(session_id) is not workspace
        or await workspace.sessions.has_active_tasks()
    ):
        return last_trigger_attempt
    logger.info("Triggering proactive response now")

    # Update attempt time
    new_attempt_time = now_utc
    config.running_task_id = f"proactive_{now_utc.timestamp()}"

    async def investigate():
        await RUNTIME.wait_for_background_access(workspace)
        if proactive_workspaces.get(session_id) is workspace:
            return await generate_proactive_response(workspace)
        return None

    try:
        responder_task = workspace.sessions.start_background_task(
            f"proactive:{session_id}",
            lambda: asyncio.create_task(investigate()),
            owner=workspace,
        )

        proactive_msg = await responder_task

        if proactive_msg:
            msg_preview = str(proactive_msg)[:100]
            logger.info(
                f"Proactive message generated for session {session_id}: "
                f"{msg_preview}...",
            )

    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise
    except Exception as e:
        logger.error(f"Error in proactive responder: {e}")
    finally:
        config.running_task_id = None

    return new_attempt_time


async def proactive_trigger_loop(
    session_id: str,
) -> None:
    """Background loop that polls every 30s to detect idle periods."""
    last_trigger_attempt: Optional[datetime] = None

    while True:
        try:
            await asyncio.sleep(30)
            workspace = proactive_workspaces.get(session_id)
            config = proactive_configs.get(session_id)
            if workspace is None or config is None:
                return
            if not config.enabled:
                continue

            if await is_agent_busy(workspace):
                continue

            actual_last_user_time = await get_last_message_ts(
                workspace=workspace,
            )

            if actual_last_user_time is not None:
                # Fix: Always use UTC when converting timestamp
                last_interaction_dt = datetime.fromtimestamp(
                    actual_last_user_time,
                    tz=timezone.utc,
                )
            else:
                last_interaction_dt = config.last_user_interaction

            if last_interaction_dt is None:
                continue

            last_interaction_tz_aware = ensure_tz_aware(last_interaction_dt)
            current_time = datetime.now(timezone.utc)

            if not _should_trigger_proactive(
                config,
                last_interaction_tz_aware,
                current_time,
            ):
                continue

            # Attempt to trigger
            config.last_user_interaction = last_interaction_tz_aware

            last_trigger_attempt = await _handle_proactive_trigger(
                session_id,
                config,
                last_trigger_attempt,
                workspace,
            )

        except asyncio.CancelledError:
            logger.info("Proactive trigger loop cancelled")
            break
        except Exception as e:
            logger.error(f"Error in proactive trigger loop: {e}")
