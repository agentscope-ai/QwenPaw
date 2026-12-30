# -*- coding: utf-8 -*-
"""The live entry delivers snapshots and owns the helper lifetime."""

import asyncio
import base64
import json
import wave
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
async def test_native_start_retries_only_an_unanswered_handshake(live_input):
    from unittest.mock import AsyncMock

    client = live_input.Client()
    client._close_process = AsyncMock()
    client._connect = AsyncMock(
        side_effect=[
            live_input.NativeError("pawlive_helper_unavailable"),
            None,
        ],
    )
    await client.start()
    assert client._connect.await_count == 2
    client._close_process.assert_awaited_once()

    client._connect.side_effect = live_input.NativeError("protocol_mismatch")
    with pytest.raises(live_input.NativeError, match="protocol_mismatch"):
        await client.start()
    assert client._connect.await_count == 3
    client._close_process.assert_awaited_once()


@pytest.mark.asyncio
async def test_audio_only_keeps_window_images_in_the_planner(live_input):
    from unittest.mock import AsyncMock

    session = live_input.LiveSession(
        None,
        None,
        open_planner=lambda: None,
        routing_mode="full",
        realtime=True,
        voice_audio_only=True,
    )
    scope = (0, "grant")
    session._capture_target = lambda: (scope, {"id": 42})
    session._voice = SimpleNamespace(speaking=True, image=AsyncMock())
    client = SimpleNamespace(request=AsyncMock(return_value={"jpeg": "frame"}))
    reader = asyncio.create_task(session._stream_window(client))
    try:
        await asyncio.wait_for(session._history.changed.wait(), 1)
        assert len(session._history.after(scope, 0)) == 1
        session._voice.image.assert_not_awaited()
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


@pytest.mark.asyncio
async def test_window_wakeup_does_not_swallow_shutdown(live_input):
    session = live_input.LiveSession(None, None, window_history=True)
    observing = asyncio.Event()

    def target():
        observing.set()
        return None, None

    session._capture_target = target
    reader = asyncio.create_task(session._stream_window(None))
    try:
        await observing.wait()
        await asyncio.sleep(0)
        session._window_wake.set()
        reader.cancel()
        done, _ = await asyncio.wait((reader,), timeout=0.1)
        assert reader in done and reader.cancelled()
    finally:
        session._closing = True
        session._window_wake.set()
        await asyncio.gather(reader, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Switch to Safari. Now search for a recipe.", "Safari"),
        ("Switch to Safari. Actually, open Calculator.", "Calculator"),
    ],
)
async def test_voice_handoff_preserves_target_across_sentences(
    live_input,
    text,
    expected,
):
    session = live_input.LiveSession(
        None,
        None,
        realtime=True,
        routing_mode="full",
        open_planner=lambda: None,
    )
    decisions = []
    session._offer_voice = (
        lambda decision, _: decisions.append(decision) or True
    )
    session._task_result = lambda _: {"status": "done"}
    await session._handoff(text, lambda: True)
    (decision,) = decisions
    target = decision.app if decision.route == "plan" else decision.action.app
    assert target == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("suffix", "combined"),
    [("告诉我屏幕上的结果。", True), ("不对，打开天气。", False)],
)
async def test_unsubmitted_desktop_request_survives_a_vad_boundary(
    live_input,
    suffix,
    combined,
):
    session = live_input.LiveSession(
        None,
        None,
        realtime=True,
        routing_mode="full",
        open_planner=lambda: None,
    )
    calls = []
    session._offer_voice = lambda _, request: calls.append(request) or True
    session._task_result = lambda _: {"status": "done"}
    first = "打开计算器，切换成科学模式，用计算器算出二的十次方。"
    assert await session._handoff(suffix, lambda: True, earlier=first) == {
        "status": "done",
    }
    expected = first[:-1] + "，" + suffix if combined else "打开天气。"
    assert calls == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("continuing", "pending", "suffix", "reuse"),
    [
        (True, False, "告诉我屏幕上的结果。", True),
        (True, False, "不对，打开天气。", False),
        (True, False, "打开天气。", False),
        (False, False, "告诉我屏幕上的结果。", False),
        (True, True, "告诉我屏幕上的结果。", False),
    ],
)
async def test_voice_only_reuses_a_completed_preparation_for_the_same_target(
    live_input,
    continuing,
    pending,
    suffix,
    reuse,
):
    from pawlive.actions import Window

    session = live_input.LiveSession(
        None,
        None,
        realtime=True,
        routing_mode="full",
        open_planner=lambda: None,
        foreground=True,
    )
    first = "打开计算器，切换成科学模式。"
    session._transcribed(first, "", False)
    executor = session._executor
    assert executor.snapshot()["pending"]
    if not pending:
        executor._queue = executor._queued_action = None
        executor._armed = True
        executor._current = Window("grant", "计算器", "计算器", "visual")
        executor._deferred_focus = "grant"

    session._speech_start(continuing)
    assert executor.snapshot()["pending"] is None
    session._transcribed(suffix, "", False)
    if suffix.startswith("不对"):
        assert executor._deferred_focus is None
    session._offer_voice = lambda *_: True
    session._task_result = lambda _: {"status": "done"}
    prior = first if continuing else ""
    await session._handoff(suffix, lambda: True, earlier=prior)
    assert executor._deferred_focus == ("grant" if reuse else None)


@pytest.mark.asyncio
async def test_application_audio_is_scoped_to_the_granted_window(live_input):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from pawlive.actions import LocalExecutor, Window
    from pawlive.planner import _messages
    from pawlive.window_audio import WindowAudio, add_window_audio

    audio = WindowAudio()
    source = {"id": 42}
    pcm = b"\x20\x00" * 1600
    executor = LocalExecutor(
        None,
        lambda: None,
        window_rules=(("Safari", "Arena trial"),),
        window_audio=audio,
    )
    live = live_input.LiveApp()
    live._owner = "tester"
    live._session = SimpleNamespace(
        id="sample",
        ready=True,
        _executor=executor,
    )
    app = FastAPI()
    app.include_router(live.router())
    app.dependency_overrides[
        live_input.get_scoped_ctx
    ] = lambda: SimpleNamespace(user_id="tester")
    executor._armed = True
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"Content-Type": "application/octet-stream"},
    ) as client:
        for end_ms, title in [
            (100, "Other tab"),
            (200, "Arena trial"),
            (300, "Arena trial"),
        ]:
            executor._current = Window(
                "granted",
                "Safari",
                title,
                source=source,
            )
            reply = await client.post(
                "/live/sample/window-audio",
                params={"end_ms": end_ms},
                content=pcm,
            )
            assert reply.status_code == 204
            if end_ms == 100:
                assert audio.snapshot((0, "granted", source)) is None
    assert audio.snapshot({"id": 43}) is None
    clip = audio.snapshot(executor._audio_source())
    assert clip[1:] == (100, 300)
    job = SimpleNamespace(
        version=executor.version,
        request="Listen for the cue",
        decision=SimpleNamespace(goal="Listen"),
    )
    assert await executor.listen(job, 5, revision=0)
    assert not await executor.listen(job, 5, revision=1)
    messages = _messages(
        job,
        {
            "controls": [],
            "window_audio": clip,
            "history_cursor": ((0, "private-grant"), 0.0),
            "sound_frames": [(0, "earlier-jpeg")],
        },
        [],
        False,
        0,
        None,
        None,
    )
    content = messages[-1].content[0].text
    assert "private-grant" not in content and "earlier-jpeg" not in content
    add_window_audio(messages, clip)
    source = messages[-1].content[-1].source
    with wave.open(BytesIO(base64.b64decode(source.data))) as rendered:
        assert rendered.getframerate() == 16000
        assert rendered.readframes(3200) == pcm + pcm
    executor.invalidate()
    assert audio.snapshot(executor._audio_source()) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_omni_handoff_uses_matching_user_words_once(
    live_input,
    interrupted,
):
    from pawlive.realtime import Omni

    incoming, outgoing = asyncio.Queue(), asyncio.Queue()

    async def send(data):
        await outgoing.put(json.loads(data))

    async def receive():
        return json.dumps(await incoming.get())

    model = Omni(SimpleNamespace(send=send, recv=receive))
    work, captions, starts = [], [], []
    replies = asyncio.Queue()
    release = asyncio.Event()
    accepted = asyncio.Event()
    next_turn = asyncio.Event()

    async def submit(text, current, *, earlier):
        assert current()
        assert earlier == "，".join(previous)
        work.append(text)
        accepted.set()
        await release.wait()
        return {"status": "verified" if current() else "superseded"}

    def begin(continuing):
        starts.append(continuing)
        if work:
            next_turn.set()

    task = asyncio.create_task(
        model.run(
            begin,
            lambda *fields: captions.append(fields),
            replies.put_nowait,
            submit,
        ),
    )
    try:

        def frame(kind, **fields):
            incoming.put_nowait({"type": kind, **fields})

        previous = ["打开计算器", "按二"]
        for item, clause in enumerate(previous):
            frame("input_audio_buffer.speech_started", item_id=str(item))
            frame(
                "conversation.item.input_audio_transcription.delta",
                item_id=str(item),
                text=clause,
            )
            frame("input_audio_buffer.speech_stopped", item_id=str(item))
        frame("input_audio_buffer.speech_started", item_id="spoken")
        frame("input_audio_buffer.speech_stopped", item_id="spoken")
        frame("input_audio_buffer.committed", item_id="spoken")
        frame("response.created", response={"id": "route"})
        for _ in range(2):
            frame(
                "response.function_call_arguments.done",
                response_id="route",
                call_id="one",
                name="handoff",
            )
        frame("response.done", response={"id": "route"})
        frame(
            "conversation.item.input_audio_transcription.completed",
            item_id="spoken",
            transcript="打开日历",
        )
        await asyncio.wait_for(accepted.wait(), timeout=1)
        if interrupted:
            frame("input_audio_buffer.speech_started", item_id="correction")
            frame(
                "conversation.item.input_audio_transcription.delta",
                item_id="spoken",
                text="过期转写",
            )
            frame("input_audio_buffer.speech_stopped", item_id="correction")
            await asyncio.wait_for(next_turn.wait(), timeout=1)
        release.set()
        output = await asyncio.wait_for(outgoing.get(), timeout=1)
        assert json.loads(output["item"]["output"]) == {
            "status": "superseded" if interrupted else "verified",
        }
        assert output["item"]["call_id"] == "one"
        if interrupted:
            assert outgoing.empty()
            frame(
                "error",
                error={
                    "type": "invalid_request_error",
                    "message": "Unknown function call id: one",
                },
            )
            frame("input_audio_buffer.committed", item_id="correction")
            frame("response.created", response={"id": "after-interruption"})
            frame(
                "response.audio_transcript.done",
                response_id="after-interruption",
                transcript="我还在听。",
            )
            assert await asyncio.wait_for(replies.get(), 1) == "我还在听。"
        else:
            assert outgoing.empty()
            frame(
                "conversation.item.created",
                item={"type": "function_call_output", "call_id": "one"},
            )
            assert (await asyncio.wait_for(outgoing.get(), timeout=1))[
                "type"
            ] == "response.create"
        assert captions == [
            *((clause, "", False) for clause in previous),
            ("打开日历", "", True),
        ]
        assert work == ["打开日历"]
        assert starts == [False, True, True] + ([True] if interrupted else [])
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prior", "latest", "recovered"),
    [
        ("打开阅读器，切换至紧凑布局", "告诉我屏幕上的结果。", True),
        ("请问紧凑布局是什么意思", "告诉我屏幕上的结果。", False),
        (None, "告诉我屏幕上的结果。", False),
        (None, "打开天气，查看北京今天的天气。", True),
        (None, "打开日历。", True),
        (None, "北京今天的天气怎么样？", False),
    ],
)
async def test_omni_recovers_explicit_desktop_commands_without_a_tool_call(
    live_input,
    prior,
    latest,
    recovered,
):
    from pawlive.realtime import Omni

    incoming, sent = asyncio.Queue(), []

    async def recv():
        return json.dumps(await incoming.get())

    async def send(data):
        sent.append(data)

    omni = Omni(SimpleNamespace(recv=recv, send=send))
    reply = asyncio.get_running_loop().create_future()
    work = []

    async def submit(text, current, *, earlier):
        assert current()
        work.append((text, earlier))
        return {"status": "done", "summary": "已确认新布局"}

    task = asyncio.create_task(
        omni.run(
            lambda _: None,
            lambda *_: None,
            reply.set_result,
            submit,
        ),
    )

    def frame(kind, **fields):
        incoming.put_nowait({"type": kind, **fields})

    def utterance(item, text):
        frame("input_audio_buffer.speech_started", item_id=item)
        frame("input_audio_buffer.speech_stopped", item_id=item)
        frame(
            "conversation.item.input_audio_transcription.completed",
            item_id=item,
            transcript=text,
        )

    try:
        if prior:
            utterance("earlier", prior)
        utterance("latest", latest)
        frame("input_audio_buffer.committed", item_id="latest")
        frame("response.created", response={"id": "direct"})
        frame(
            "response.audio.delta",
            response_id="direct",
            delta=base64.b64encode(b"old").decode(),
        )
        frame(
            "response.audio_transcript.done",
            response_id="direct",
            transcript="旧布局仍在屏幕上",
        )
        frame(
            "response.done",
            response={"id": "direct", "status": "completed"},
        )
        assert await asyncio.wait_for(reply, 1) == (
            "已确认新布局" if recovered else "旧布局仍在屏幕上"
        )
        assert work == ([(latest, prior or "")] if recovered else [])
        assert sent == []
        assert [value for value in list(omni.output._queue) if value] == (
            [] if recovered else [b"old"]
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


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
