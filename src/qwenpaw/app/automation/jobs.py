# -*- coding: utf-8 -*-
"""Background job recovery, retention and caller-scoped completion events."""

import asyncio
import logging
from functools import partial

from ...plugins.events import EventSpec
from ..task_messaging import ReturnRoute

logger = logging.getLogger(__name__)


def install(events):
    for state in ("completed", "failed", "timed_out"):
        events.register(
            "system:jobs",
            EventSpec(
                "job." + state,
                description="A delegated job returned to this conversation",
                schema={
                    "type": "object",
                    "required": ["task_id", "state", "agent_id"],
                    "properties": {"state": {"const": state}},
                },
            ),
            authorize=_authorized,
        )


async def _authorized(delivery):
    from .. import task_store

    address = delivery.binding.address
    return await task_store.can_apply_result(
        {
            "task_id": delivery.task_id,
            "parent_task_id": delivery.parent_id,
            "caller_agent_id": address.workspace,
            "caller_chat_id": address.chat,
            "caller_user_id": address.user,
            "caller_channel": address.channel,
            "caller_session_id": address.session,
            "target_agent_id": delivery.data["agent_id"],
            "state": delivery.data["state"],
        },
        reviewing=delivery.claimed
        and delivery.binding.spec.mode == "follow_up",
    )


async def route(events, record, details):
    if (
        record.get("source") != "agent"
        or not record.get("finished_at")
        or record.get("notify")
        or record.get("notified_at")
        or record.get("follow_up")
    ):
        return False
    task_id = record["task_id"]
    caller = ReturnRoute.from_task(record)
    result = await events.publish_system(
        caller.address.workspace,
        "jobs",
        "job." + record["state"],
        details,
        task_id,
        route=caller,
        path=tuple(record.get("trigger_path", ())),
    )
    if not result:
        return False
    # A full or passive listener must never hold up the caller's report.
    if record.get("auto_report"):
        return bool(result.get("wakeup"))
    if result.get("deferred"):
        raise ValueError("Job delivery deferred until subscription has space")
    return result["matched"] > result.get("failed", 0)


async def start(manager, events):
    from .. import task_store, task_notification_delivery

    try:
        count = await task_store.reconcile_running()
        if count:
            logger.warning(
                "Marked %d orphaned background task(s) as failed",
                count,
            )
    except Exception:
        logger.warning("Background task reconciliation failed", exc_info=True)
    return (
        asyncio.create_task(
            task_notification_delivery.run_sweep(
                manager,
                partial(route, events),
            ),
        ),
        asyncio.create_task(task_store.run_purge_loop()),
    )
