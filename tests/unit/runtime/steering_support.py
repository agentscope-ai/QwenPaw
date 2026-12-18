# -*- coding: utf-8 -*-
"""Exercise a real SDK steering read and its published host events."""

from agentscope.middleware import SteeringMiddleware


async def read_at_sdk_boundary(control):
    async def no_model():
        return
        yield

    sdk = SteeringMiddleware(control)
    async for event in sdk.on_reasoning(control.agent, {}, no_model):
        async for output in control.envelope.translate_event(event):
            yield output
