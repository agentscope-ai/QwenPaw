"""Finish workspace file operations before releasing recording locks."""

import asyncio
import json
import os
from contextvars import copy_context
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile


async def run_sync_io(operation, /, *args, **kwargs):
    worker = asyncio.get_running_loop().run_in_executor(
        None,
        copy_context().run,
        partial(operation, *args, **kwargs),
    )
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            worker.exception()
        raise


def write_json_atomic(path: Path, data) -> None:
    handle = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
