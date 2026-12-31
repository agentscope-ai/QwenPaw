# -*- coding: utf-8 -*-
"""Workspace scheduling and subscription timers share the existing scheduler."""

from uuid import uuid4

from ...plugins.events import EventSpec


def install(events):
    events.register(
        "system:schedule",
        EventSpec(
            "schedule.tick",
            description="Cron in this workspace's timezone",
            schema={"type": "object", "required": ["cron"]},
            parameters_schema={
                "type": "object",
                "properties": {"cron": {"type": "string"}},
                "required": ["cron"],
                "additionalProperties": False,
            },
        ),
        watch=_watch,
        validate=_validate,
    )


def _validate(parameters):
    from apscheduler.triggers.cron import CronTrigger

    CronTrigger.from_crontab(parameters["cron"])


def _watch(workspace, parameters, emit):
    from ..crons.contracts import ServiceCronJob
    from ..subscription_store import fingerprint

    async def tick():
        await emit(parameters, uuid4().hex)

    cron = workspace.cron_manager
    job = cron.register_service_job(
        "subscription",
        ServiceCronJob(
            key=fingerprint(parameters),
            cron=parameters["cron"],
            callback=tick,
        ),
    )

    async def stop():
        cron.unregister_service_job(job)

    return stop


def configure(sm):
    from ...config.timezone import normalize_tz
    from ...config.utils import load_config
    from ..crons.manager import CronManager
    from ..crons.repo.json_repo import JsonJobRepository
    from ..workspace.service_manager import ServiceDescriptor

    sm.register(
        ServiceDescriptor(
            name="cron_manager",
            service_class=CronManager,
            init_args=lambda ws: {
                "repo": JsonJobRepository(
                    str(ws.workspace_dir / "jobs.json"),
                ),
                "workspace": ws,
                "channel_manager": ws.channel_manager,
                "timezone": normalize_tz(
                    load_config().user_timezone or "UTC",
                )
                or "UTC",
                "agent_id": ws.agent_id,
                "start_paused": ws.cron_start_paused,
                "heartbeat": ws.automation.heartbeat,
            },
            start_method="start",
            stop_method="stop",
            priority=40,
            concurrent_init=False,
        ),
    )


def handoff(old, new):
    cron = getattr(new, "cron_manager", None)
    if cron is not None:
        cron.handoff_from(getattr(old, "cron_manager", None), resume=False)


def ready(workspace):
    cron = getattr(workspace, "cron_manager", None)
    if cron is not None:
        cron.resume_scheduling()
