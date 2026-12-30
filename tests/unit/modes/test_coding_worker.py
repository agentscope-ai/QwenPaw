# -*- coding: utf-8 -*-
"""Subprocess and host communication in the standalone Code Mode worker."""

import asyncio

from qwenpaw.modes.coding._process import WorkerProcess


async def test_python_child_does_not_block_worker_rpc():
    """Keep the host pipe open while the child starts, then use it again."""
    code = """
import subprocess
import sys

subprocess.run([sys.executable, "-c", "pass"], check=True, timeout=5)
text(await search_tools("probe"))
"""
    async with asyncio.timeout(20), WorkerProcess() as worker:
        await worker.send({"tools": [], "code": code})
        call = await worker.receive()
        assert call["kind"] == "call", call
        assert call["name"] == "search_tools"
        await worker.send({"id": call["id"], "result": "reply"})
        assert await worker.receive() == {"kind": "text", "value": "reply"}
        assert await worker.receive() == {"kind": "done"}
