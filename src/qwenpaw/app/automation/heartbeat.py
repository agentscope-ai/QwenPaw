# -*- coding: utf-8 -*-
"""Signal each manual or scheduled heartbeat before running the workspace job."""

from ...plugins.events import EventSpec
from . import schedule as clock

requires = (clock,)


def install(events):
    events.register(
        "system:heartbeat",
        EventSpec(
            "heartbeat.tick",
            description="A scheduled or manual heartbeat started",
            schema={"type": "object", "maxProperties": 0},
        ),
    )


async def on_heartbeat(workspace, channel_manager, agent_id):
    from . import signal
    from ..crons.heartbeat import tick as run

    await signal(workspace, "heartbeat", "heartbeat.tick")
    await run(workspace, channel_manager, agent_id)
