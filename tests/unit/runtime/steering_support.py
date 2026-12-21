# -*- coding: utf-8 -*-
"""Exercise a run input boundary and its published host events."""


async def consume_steer_events(control):
    return [
        output
        for event in await control.consume_steer()
        async for output in control.envelope.translate_event(event)
    ]
