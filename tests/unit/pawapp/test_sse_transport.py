# -*- coding: utf-8 -*-
"""PawApp progress SSE transport tests."""

import asyncio
import json
from unittest.mock import patch

from qwenpaw.pawapp.task import SSEChannel


async def test_progress_stream_preserves_text_and_drains_before_close():
    channel = SSEChannel()
    await channel.send_event({"step": 1, "text": "進捗"})
    await channel.send_event({"step": 2})
    channel.close()
    await channel.send_event({"step": 3})

    async with asyncio.timeout(1):
        assert [event async for event in channel] == [
            'data: {"step": 1, "text": "進捗"}\n\n',
            'data: {"step": 2}\n\n',
        ]


async def test_full_stream_keeps_buffered_output_and_can_close():
    channel = SSEChannel(max_buffer=1)
    await channel.send_event({"step": 1})
    await channel.send_event({"step": 2})
    channel.close()

    async with asyncio.timeout(1):
        assert [event async for event in channel] == ['data: {"step": 1}\n\n']


async def test_idle_stream_sends_keepalive_and_can_resume():
    channel = SSEChannel()

    async def expire(waiter, timeout):
        assert timeout > 0
        waiter.close()
        raise asyncio.TimeoutError

    async with asyncio.timeout(1):
        async with asyncio.TaskGroup() as tasks:
            reader = channel.__aiter__()
            with patch(
                "qwenpaw.pawapp.task.asyncio.wait_for",
                side_effect=expire,
            ):
                assert await anext(reader) == ": keepalive\n\n"

            read_next = tasks.create_task(anext(reader))
            await channel.send_event({"done": True})
            channel.close()
        assert json.loads(read_next.result().removeprefix("data: ")) == {
            "done": True,
        }
        assert [event async for event in reader] == []
