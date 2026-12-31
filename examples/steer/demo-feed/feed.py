# -*- coding: utf-8 -*-
"""Two SDK sources. Only the external news socket is simulated."""

import asyncio

from qwenpaw.plugins.events import EventSpec


class Feed:
    def register(self, ctx):
        ctx.register_event(
            EventSpec(
                "deploy.health",
                {
                    "type": "object",
                    "required": ["service", "health"],
                    "properties": {
                        "service": {"type": "string"},
                        "health": {"enum": ["green", "red"]},
                    },
                },
                "Health checks from the deploy pipeline",
                mode="follow_up",
            ),
        )

        # The harness supplies one queue per feed. A real plug-in would connect
        # to its vendor here and use the vendor's stable event IDs for retries.
        ctx.streams = {}

        async def watch(workspace_id, parameters):
            symbol = parameters["symbol"]
            key = workspace_id, symbol
            queue = ctx.streams[key] = asyncio.Queue()
            try:
                while True:
                    event_id, headline, receipt = await queue.get()
                    result = await ctx.publish(
                        "market.news",
                        {"text": f"{symbol}：{headline}"},
                        event_id,
                        workspace_id,
                    )
                    receipt.set_result(result)
            finally:
                del ctx.streams[key]

        ctx.register_event(
            EventSpec(
                "market.news",
                {
                    "type": "object",
                    "required": ["text"],
                    "properties": {
                        "text": {"type": "string"},
                    },
                },
                "Company announcements by ticker",
                parameters_schema={
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                    "additionalProperties": False,
                },
                watch=watch,
                mode="follow_up",
            ),
        )


plugin = Feed()
