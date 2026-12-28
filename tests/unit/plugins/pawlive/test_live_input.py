# -*- coding: utf-8 -*-
"""The live entry delivers snapshots and owns the helper lifetime."""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from starlette.requests import ClientDisconnect


@pytest.fixture
def live_input(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive import live

    return live


@pytest.mark.asyncio
async def test_live_input_delivers_append_and_real_frame_pair(live_input):
    live = live_input
    messages = []
    in_flight = asyncio.Event()
    finish = asyncio.Event()

    @asynccontextmanager
    async def model():
        async def ask(msgs):
            messages.append(msgs[1].content)
            if len(messages) == 1:
                in_flight.set()
                await finish.wait()
            return '{"route":"local","action":{"type":"switch_window","app":"日历"}}'

        yield ask

    class Client:
        closed = False

        async def start(self):
            pass

        async def request(self, method, **params):
            if method == "begin_input":
                return {"display_id": 1}
            seq = params["seq"]
            if seq in {0, 3}:
                await asyncio.sleep(0.060)
            rgb = Image.new("RGB", (4, 3), (seq * 12, 0, 0))
            buffer = BytesIO()
            rgb.save(buffer, format="JPEG")
            return {
                "display_id": 1,
                "seq": seq,
                "width": 4,
                "height": 3,
                "bounds": [0, 0, 4, 3],
                "change": "changed",
                "jpeg": base64.b64encode(buffer.getvalue()).decode(),
                "age_ms": 0,
            }

        async def close(self):
            self.closed = True

    requests = []

    class LocalClient(Client):
        def advance_local(self, version):
            pass

        async def request(self, method, **params):
            requests.append((method, params))
            if method == "resolve_local":
                return {
                    "candidates": [
                        {
                            "candidate": "calendar",
                            "app": "日历",
                            "title": "",
                            "number": 1,
                        },
                    ],
                }
            if method == "bind_local":
                return {"grant": "approved", "app": "日历", "title": ""}
            if method == "use_local":
                return {
                    "app": "日历",
                    "title": "",
                    "receipt": {
                        "dispatch": "none",
                        "effect": "verified",
                        "via": "target",
                        "error": None,
                    },
                }
            return {}

    client = Client()
    session = live.LiveSession(
        client,
        model,
        period_s=0.100,
        client_factory=LocalClient,
    )
    events = session.events()
    try:
        event, _ = await anext(events)
        assert event == "ready"
        session.update_transcript("切到 Safari")
        await asyncio.wait_for(in_flight.wait(), 2)
        session.update_transcript("切到 Safari，不，切到")

        async def at_tick(target):
            while True:
                _, body = await asyncio.wait_for(anext(events), 2)
                if body["tick"] >= target:
                    return body

        await at_tick(2)
        session.update_transcript("切到 Safari，不，切到日历")
        third = await at_tick(3)
        fourth = await at_tick(4)
        assert third["current"] is None and fourth["previous"] is None
        assert fourth["submitted"] == 4 and not fourth["routing"].get(
            "decision",
        )
        finish.set()
        fifth = await at_tick(5)
        assert fifth["routing"]["decision"]["action"]["app"] == "日历"
        assert fifth["routing"]["source_tick"] == 4
        sixth = await at_tick(6)
        assert sixth["routing"] == fifth["routing"]
        assert sixth["execution"]["pending"] is None
        assert sixth["execution"]["recent"][0]["effect"] == "verified"
        assert sixth["execution"]["target"]["app"] == "日历"
        assert all(params.get("app") != "Safari" for _, params in requests)
        assert [method for method, _ in requests].count("bind_local") == 1
    finally:
        await events.aclose()
    first, latest = messages
    assert [block.text for block in first[1:-1:2]] == [
        "previous F0",
        "current F1",
    ]
    assert first[-1].text == "CURRENT USER INPUT\n切到 Safari"
    for part in first[2:-1:2]:
        with Image.open(BytesIO(base64.b64decode(part.source.data))) as image:
            image.load()
            assert image.size == (4, 3)
    context = json.loads(latest[0].text)
    assert (context["previous"], context["current"]) == (None, 4)
    assert context["pending_text"] == "切到 Safari，不，切到日历"
    assert context["added_text"] == ""
    assert client.closed
    assert session.transcript.snapshot().text == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("routing_mode", ["three_routes", "full"])
async def test_disconnect_before_first_sse_event_releases_session(
    live_input,
    routing_mode,
):
    live = live_input
    from pawlive.router_model import RouterModel

    closed = []
    selected = RouterModel(
        provider_id="p",
        provider_name="Test",
        model="m",
        model_name="Model",
        image_support=True,
    )

    async def catalog():
        return [selected]

    class Client:
        async def close(self):
            closed.append(True)

    app = live.LiveApp(client_factory=Client, catalog=catalog)
    routes = {route.path: route.endpoint for route in app.router().routes}
    from fastapi import HTTPException

    ctx = SimpleNamespace(user_id="test", agent_id="test")
    with pytest.raises(HTTPException) as removed:
        await routes["/live"](
            live.LiveStart(provider_id="other", model="m"),
            ctx,
        )
    assert removed.value.status_code == 400 and app._session is None

    slot = {"provider_id": selected.provider_id, "model": selected.model}
    mode = {"routing_mode": "full"} if routing_mode == "full" else {}
    response = await routes["/live"](
        live.LiveStart(**slot, planner=slot, **mode),
        ctx,
    )
    assert app._session.routing_mode == routing_mode
    assert app._session._planning == (routing_mode == "full")

    async def send(_message):
        raise OSError("peer disconnected")

    with pytest.raises(ClientDisconnect):
        await response(
            {"type": "http", "asgi": {"spec_version": "2.4"}},
            None,
            send,
        )
    assert not (await routes["/status"]())["busy"]
    assert closed == [True]


@pytest.mark.asyncio
async def test_decision_model_can_route_but_cannot_plan(live_input):
    live = live_input
    from pawlive.router_model import RouterModel

    slot = {"provider_id": "local", "model": "piccolo"}

    async def catalog():
        return [
            RouterModel(
                **slot,
                provider_name="Local",
                model_name="Piccolo",
                model_type="decision",
                image_support=False,
            ),
        ]

    class Client:
        async def close(self):
            pass

    def open_decision(selected):
        return selected.model

    from fastapi import HTTPException

    app = live.LiveApp(
        client_factory=Client,
        catalog=catalog,
        open_decision=open_decision,
    )
    start = next(
        route.endpoint
        for route in app.router().routes
        if route.path == "/live"
    )
    ctx = SimpleNamespace(user_id="test")
    with pytest.raises(HTTPException, match="planner_model_unavailable"):
        await start(
            live.LiveStart(**slot, routing_mode="full", planner=slot),
            ctx,
        )
    await start(live.LiveStart(**slot), ctx)
    try:
        assert app._session._decision_model
        assert app._session._open_model() == "piccolo"
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_recording_keeps_intermediate_events_and_final_evidence(
    live_input,
):
    from time import monotonic

    live = live_input
    session = live.LiveSession(live.Client(), None, record=True)
    timestamp = monotonic()
    session._accept(
        {
            "seq": 0,
            "display_id": 1,
            "width": 4,
            "height": 3,
            "bounds": [0, 0, 4, 3],
            "change": "unknown",
            "jpeg": base64.b64encode(b"desktop").decode(),
        },
        timestamp,
        timestamp,
    )
    session._emit("route", {"phase": "running"})
    session._emit("execution", {"phase": "executing"})
    assert [session._events.get_nowait()[0] for _ in range(2)] == [
        "route",
        "execution",
    ]
    assert session.evidence()["source"] == "display"
    session._executor.version = 1
    session._executor.latest_view = timestamp + 1, {
        "version": 1,
        "source": "window",
        "jpeg": base64.b64encode(b"target").decode(),
    }
    session._executor.last_write_at = timestamp
    final = (await session.stop())["final_evidence"]
    assert final["source"] == "window" and final["after_last_action"]
    assert base64.b64decode(final["jpeg"]) == b"target"


@pytest.mark.asyncio
async def test_correction_does_not_wait_for_an_obsolete_model_call(live_input):
    from pawlive.scheduler import Frame, Speech

    session = live_input.LiveSession(
        None,
        None,
        routing_mode="full",
        open_planner=object(),
    )
    session._scheduler.accept_frame(
        Frame(1, 0, 0, (0, 0, 2, 2), 2, 2, b"test"),
    )
    session._scheduler.publish(1, 1000, Speech())
    started, cancelled, states = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Queue(),
    )

    async def ask(_):
        if not started.is_set():
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        return '{"route":"reply","text":"已停止"}'

    session._router = live_input.FastRouter(
        session._inbox,
        ask,
        session.transcript.snapshot,
        states.put_nowait,
    )
    worker = asyncio.create_task(session._router.run())
    try:
        session.update_transcript("查看文件", True)
        await asyncio.wait_for(started.wait(), 1)
        session.update_transcript("查看文件，不对，停止", True)
        await asyncio.wait_for(cancelled.wait(), 1)
        async with asyncio.timeout(1):
            while (state := await states.get())["phase"] in {
                "running",
                "idle",
            }:
                pass
        assert state["decision"]["text"] == "已停止"
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
async def test_stream_prepares_once_and_routes_whole_request(live_input):
    from pawlive.scheduler import Speech

    session = live_input.LiveSession(
        None,
        None,
        routing_mode="full",
        open_planner=object(),
    )
    session._scheduler.publish(0, 0, Speech())
    launches = []

    def launch(_, decision, text):
        launches.append(decision.action.app)
        return True

    session._router = live_input.FastRouter(
        session._inbox,
        None,
        session.transcript.snapshot,
        lambda _: None,
        offer_local=launch,
    )
    for partial in ("打开文稿，", "打开文稿，检查", "打开文稿，检查标题"):
        session.update_transcript(partial, False)
        assert session._inbox.peek() is None
    assert launches == ["文稿"]
    version = session._executor.version
    session.update_transcript(partial + "，不对，改用其他窗口", False)
    assert session._executor.version > version
    assert launches == ["文稿"]
    replacement = partial + "，不对，改用其他窗口查看，不对，打开预览，检查"
    session.update_transcript(replacement, False)
    version = session._executor.version
    text = replacement + "附件"
    session.update_transcript(text, False)
    assert session._executor.version == version
    session.update_transcript(text, True)
    assert session._inbox.peek().speech.text == text
    assert launches == ["文稿", "预览"]
