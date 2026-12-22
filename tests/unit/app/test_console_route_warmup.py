# -*- coding: utf-8 -*-
"""Exercise console route warmup without starting a real workspace."""

import asyncio
import threading
from unittest.mock import Mock

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from starlette.routing import Match

from qwenpaw.app import _app


@pytest.mark.asyncio
async def test_warmup_matches_off_loop_until_first_full_match():
    app = FastAPI()
    caller = threading.get_ident()
    threads = []

    def match(scope):
        threads.append(threading.get_ident())
        return Match.FULL, {}

    partial = Mock()
    partial.matches.return_value = Match.PARTIAL, {}
    full = Mock()
    full.matches.side_effect = match
    later = Mock()
    app.router.routes.extend([partial, full, later])
    await _app._warm_console_routes(app)
    partial.matches.assert_called_once()
    scope = full.matches.call_args.args[0]
    assert scope["method"] == "GET"
    assert scope["path"] == "/chat"
    assert len(threads) == 1 and threads[0] != caller
    later.matches.assert_not_called()


@pytest.mark.asyncio
async def test_warmup_does_not_dispatch_or_change_route_order():
    app = FastAPI()
    router = APIRouter()
    calls = []

    @router.get("/chat")
    async def chat():
        calls.append("chat")
        return "chat"

    app.include_router(router)
    routes = list(app.router.routes)
    await _app._warm_console_routes(app)
    assert app.router.routes == routes
    assert not calls
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        assert (await client.get("/chat")).json() == "chat"
        assert (await client.post("/chat")).status_code == 405
    assert calls == ["chat"]


@pytest.mark.asyncio
async def test_match_failure_does_not_fail_startup():
    app = FastAPI()
    broken = Mock()
    broken.matches.side_effect = RuntimeError("test failure")
    app.router.routes.append(broken)
    await _app._warm_console_routes(app)
    broken.matches.assert_called_once()


@pytest.mark.asyncio
async def test_shutdown_waits_for_in_flight_match():
    app = FastAPI()
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()

    def match(scope):
        loop.call_soon_threadsafe(started.set)
        if release.wait(timeout=5):
            finished.set()
        return Match.NONE, {}

    route = Mock()
    route.matches.side_effect = match
    app.router.routes.append(route)
    task = asyncio.create_task(_app._warm_console_routes(app))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()
