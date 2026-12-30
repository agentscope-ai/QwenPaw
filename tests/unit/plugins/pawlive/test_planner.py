# -*- coding: utf-8 -*-
"""Core contracts for streaming and versioned visual work."""

import asyncio
import base64
import importlib
import json
from io import BytesIO
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import pytest
from PIL import Image

pytestmark = pytest.mark.asyncio


@pytest.fixture
def visual(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    return importlib.import_module("pawlive.planner")


@pytest.mark.parametrize("status", ["completed", "cancelled"])
async def test_realtime_planner_sends_media_and_checks_completion(
    visual,
    monkeypatch,
    status,
):
    from contextlib import asynccontextmanager

    from agentscope.message import Msg, TextBlock

    from pawlive import realtime
    from pawlive.window_audio import add_window_audio

    out = BytesIO()
    Image.new("RGB", (2000, 1100), "green").save(out, format="JPEG")
    image = base64.b64encode(out.getvalue()).decode()
    messages = [
        Msg(
            name="system",
            role="system",
            content=[TextBlock(text="Use one command.")],
        ),
        Msg(
            name="user",
            role="user",
            content=[
                TextBlock(text="Current"),
                visual.image_block(image),
                TextBlock(text="Earlier"),
                visual.image_block(image),
            ],
        ),
    ]
    pcm = b"\x01\x00" * 3200
    add_window_audio(messages, (pcm, 100, 300))
    sent = []
    events = iter(
        [
            {"type": "session.created"},
            {"type": "session.updated"},
            {"type": "input_audio_buffer.committed"},
            {"type": "response.text.delta", "delta": "press "},
            {"type": "response.text.delta", "delta": "4"},
            {"type": "response.done", "response": {"status": status}},
        ],
    )

    class Socket:
        async def send(self, data):
            sent.append(json.loads(data))

        async def recv(self):
            return json.dumps(next(events))

    @asynccontextmanager
    async def connection(**_):
        yield realtime.Omni(Socket())

    monkeypatch.setattr(realtime, "_connection", connection)
    stream = visual.stream_text(realtime.planner_model, messages)
    assert await anext(stream) == "press "
    assert await anext(stream) == "4"
    if status == "completed":
        assert [part async for part in stream] == ["\n"]
    else:
        with pytest.raises(ValueError, match="planner_stream_incomplete"):
            await anext(stream)

    assert [event["type"] for event in sent] == [
        "session.update",
        "input_audio_buffer.append",
        "input_image_buffer.append",
        "input_audio_buffer.append",
        "input_image_buffer.append",
        "input_audio_buffer.append",
        "input_audio_buffer.commit",
        "response.create",
    ]
    assert sent[0]["session"]["modalities"] == ["text"]
    assert sent[0]["session"]["turn_detection"] is None
    assert "[attached image 1]" in sent[0]["session"]["instructions"]
    assert "[attached image 2]" in sent[0]["session"]["instructions"]
    assert base64.b64decode(sent[1]["audio"]) == pcm.ljust(32000, b"\0")
    assert base64.b64decode(sent[3]["audio"]) == bytes(32000)
    with Image.open(BytesIO(base64.b64decode(sent[2]["image"]))) as frame:
        assert frame.width <= 1920 and frame.height <= 1080


@pytest.mark.parametrize(
    ("command", "sequence"),
    [
        ("watch 10 10 80 80 500</｜DSML｜ parameter>", False),
        ("watch 10 10 80 80 500</｜DSML｜ parameter>", True),
        ("wait 2500", False),
    ],
)
async def test_watch_recovers_a_cue_that_ended_during_planning(
    visual,
    command,
    sequence,
):
    from pawlive.actions import LocalExecutor, Window
    from pawlive.window_frames import WindowFrames

    def jpeg(size, color):
        with BytesIO() as out:
            Image.new("RGB", (size, size), color).save(out, format="JPEG")
            return base64.b64encode(out.getvalue()).decode()

    current = jpeg(100, "black")
    flash = jpeg(48, "white")
    recovered = []
    history = WindowFrames()
    desktop = LocalExecutor(
        None,
        lambda: None,
        window_rules=[("Safari", "test")],
        window_frames=history,
    )
    desktop._armed = True
    desktop._current = Window(
        "same",
        "Safari",
        "test",
        "visual",
        source={"id": 1},
    )

    async def observe(*_, **__):
        return {
            "app": "Safari",
            "title": "test",
            "frame": "current",
            "captured_us": 1,
            "jpeg": current,
            "width": 100,
            "height": 100,
            "coordinate_available": True,
            "controls": [],
        }

    desktop._read_view = observe

    async def stream(messages):
        pictures = [
            block.source.data
            for block in messages[-1].content
            if block.type == "data"
        ]
        recovered.append(pictures)
        if len(recovered) == 1:
            yield "watch 10 10 80 80 500 cue_frame\n"
        elif len(recovered) == 2:
            scope, _ = desktop.history_target()
            history.append((1, "old"), monotonic(), jpeg(48, "red"))
            history.append(scope, monotonic(), flash)
            if sequence:
                history.append(scope, monotonic(), jpeg(48, "gray"))
            history.append(scope, monotonic(), jpeg(48, "black"))
            yield command + "\n"
        elif len(recovered) == 3:
            yield "click 100 100?\n"
        else:
            yield 'done "The flash ended."\n'

    job = SimpleNamespace(
        version=0,
        request="Watch for a brief flash",
        decision=SimpleNamespace(goal="Watch"),
    )
    planner = visual.VisualPlanner(
        stream,
        external_timeout_s=0.5 if command.startswith("wait") else None,
    )
    await asyncio.wait_for(planner.run(job, desktop), 1)
    assert recovered[:2] == [[current], [current]]
    assert recovered[3] == [current]
    live, cue = recovered[2]
    assert live == current
    if sequence:
        with Image.open(BytesIO(base64.b64decode(cue))) as result:
            panel = (result.width - 8) // 3
            colors = [
                result.getpixel((index * (panel + 4) + panel // 2, 10))[0]
                for index in range(3)
            ]
            assert colors == [255, 128, 0]
    else:
        assert cue == flash


async def test_planner_remembers_and_revises_facts_only_for_the_same_window(
    visual,
):
    from unittest.mock import AsyncMock

    from pawlive.actions import LocalExecutor, Window
    from pawlive.window_frames import WindowFrames

    desktop = LocalExecutor(None, lambda: None, window_frames=WindowFrames())
    desktop._armed = True
    desktop._current = Window(
        "one",
        "Safari",
        "First",
        "visual",
        source={"id": 1},
    )
    desktop.execute_step = AsyncMock()
    observed = 0

    async def observe(*_, **__):
        nonlocal observed
        observed += 1
        if observed == 4:
            desktop._current = Window(
                "two",
                "Safari",
                "Second",
                "visual",
                source={"id": 2},
            )
        return {
            "app": "Safari",
            "title": desktop._current.title,
            "frame": str(observed),
            "captured_us": observed,
            "controls": [],
        }

    desktop._read_view = observe
    notes = []

    async def stream(messages):
        view = json.loads(messages[-1].content[0].text)["CURRENT_VIEW"]
        notes.append(view.get("task_facts"))
        yield (
            'remember "delivery" "blue parcel"\n',
            'remember "delivery" "green parcel"\n',
            'remember "label" "plain sticker"\n',
            'done "Observed the second window."\n',
        )[len(notes) - 1]

    job = SimpleNamespace(
        version=0,
        request="Follow the displayed delivery instructions",
        decision=SimpleNamespace(goal="Check the delivery"),
    )
    await asyncio.wait_for(visual.VisualPlanner(stream).run(job, desktop), 1)
    assert notes == [
        {},
        {"delivery": "blue parcel"},
        {"delivery": "green parcel"},
        {},
    ]
    desktop.execute_step.assert_not_awaited()
    with pytest.raises(visual.InvalidCommand, match="planner_invalid_command"):
        list(
            visual.LineParser({}).feed('remember "delivery" "green parcel"\n'),
        )


async def test_planner_splits_a_joined_fact_and_wait_but_not_ui_actions(
    visual,
):
    view = {"task_facts": {}, "width": 100, "height": 100}
    steps = list(
        visual.LineParser(view).feed(
            'remember "cue" "said wait 500" wait 4000\n',
        ),
    )
    assert [(step.verb, step.args) for step in steps] == [
        ("remember", {"topic": "cue", "fact": "said wait 500"}),
        ("wait", {"ms": 4000}),
    ]
    with pytest.raises(visual.InvalidCommand):
        list(
            visual.LineParser(view).feed(
                'remember "cue" "ready" click 20 20\n',
            ),
        )


@pytest.mark.parametrize(
    ("trigger", "still_visible", "already_moving"),
    [
        (signal, visible, False)
        for signal in ("ffffff", "change", "sound", '"Play now"')
        for visible in (True, False)
    ]
    + [("change", True, True)],
)
async def test_cue_key_uses_a_current_confirmed_trigger(
    visual,
    still_visible,
    trigger,
    already_moving,
    monkeypatch,
):
    from pawlive import actions
    from pawlive.actions import LocalExecutor, Window
    from pawlive.window_audio import WindowAudio
    from pawlive.window_frames import WindowFrames

    def picture(color):
        with BytesIO() as out:
            Image.new("RGB", (100, 100), color).save(out, format="PNG")
            return base64.b64encode(out.getvalue()).decode()

    dark, light = picture("black"), picture("white")
    monkeypatch.setattr(actions, "TESSERACT", "tesseract")
    monkeypatch.setattr(
        actions,
        "region_has_text",
        lambda jpeg, bounds, label: jpeg == light and label == "Play now",
    )
    history = WindowFrames()
    audio = WindowAudio() if trigger == "sound" else None
    desktop = LocalExecutor(
        None,
        lambda: None,
        window_frames=history,
        window_audio=audio,
        window_rules=(("safari", "test"),) if audio else None,
    )
    desktop._armed = True
    desktop._current = Window(
        "same",
        "Safari",
        "test",
        "visual",
        source={"id": 1},
    )
    observed = sent = 0
    turns = []

    async def observe(*_, **__):
        nonlocal observed
        observed += 1
        return {
            "app": "Safari",
            "title": "test",
            "frame": str(observed),
            "captured_us": observed,
            "jpeg": light if observed > 1 and still_visible else dark,
            "width": 100,
            "height": 100,
            "coordinate_available": True,
            "controls": [],
            "focus_role": (
                "AXTextField"
                if audio and observed > 1 and not still_visible
                else None
            ),
        }

    async def dispatch(_, method, **fields):
        nonlocal sent
        sent += 1
        assert method == "act_local"
        assert fields["frame"] == "2"
        expected = {"type": "press_key", "key": "3"}
        if not audio:
            expected["cue_region"] = (10, 10, 45, 45)
        assert fields["action"] == expected
        return {
            "receipt": {
                "effect": "verified",
                "dispatch": "sent",
                "error": None,
            },
        }

    desktop._read_view = observe
    desktop._request = dispatch
    if audio:
        listen = desktop.listen

        async def onset(job, ms, revision):
            asyncio.get_running_loop().call_soon(
                desktop.add_window_audio,
                100,
                b"\x10\x00" * 1600,
            )
            return await listen(job, ms, revision)

        desktop.listen = onset

    async def stream(messages):
        turns.append(messages)
        if len(turns) == 1:
            if audio:
                yield "cue_key 500 3 sound\n"
            else:
                scope, _ = desktop.history_target()
                if already_moving:
                    history.append(scope, monotonic() - 0.2, light)
                history.append(scope, monotonic(), light)
                yield f"cue_key 10 10 45 45 {trigger} 500 3\n"
        else:
            yield 'done "Results visible."\n'

    job = SimpleNamespace(
        version=0,
        tick=1,
        text_length=50,
        request="Play the full ladder. Advance after 4 seconds.",
        decision=SimpleNamespace(goal="Play the full ladder."),
    )
    planner = visual.VisualPlanner(stream, external_timeout_s=30)
    await asyncio.wait_for(planner.run(job, desktop), 2)
    assert sent == int(still_visible and not already_moving)
    assert any(
        "application runs the trial clock" in block.text
        for block in turns[0][0].content
    )
    assert all("for 4s" not in block.text for block in turns[0][0].content)


@pytest.mark.parametrize("verb", ["say", "done"])
async def test_benchmark_waits_after_an_unverified_report(visual, verb):
    from unittest.mock import AsyncMock, Mock

    view = {
        "width": 100,
        "height": 80,
        "controls": [],
        "history_cursor": ((0, "trial"), 0),
        "jpeg": "AA==",
    }
    desktop = Mock()
    desktop.observe = AsyncMock(return_value=view)
    desktop.watch_frames = AsyncMock(side_effect=[("AA==", False), None])

    async def stream(messages):
        data = json.loads(messages[-1].content[0].text)
        if data["RECENT_RESULTS"]:
            assert (
                data["RECENT_RESULTS"][-1]["status"] == "intermediate_report"
            )
            yield 'done "Final results."\n'
        else:
            yield f'{verb} "I stopped at this screen."\n'

    job = SimpleNamespace(
        version=0,
        request="Complete all trial stages",
        decision=SimpleNamespace(goal="Complete all trial stages"),
    )
    await visual.VisualPlanner(stream, external_timeout_s=10).run(job, desktop)
    assert desktop.watch_frames.await_count == 2
    desktop.execute_step.assert_not_called()
    assert desktop.report_plan.call_args.kwargs["phase"] == "model_done"


async def test_invalid_watch_lists_the_exact_form_on_retry(visual):
    view = {"width": 100, "height": 80, "controls": []}
    with pytest.raises(visual.InvalidCommand, match="planner_invalid_command"):
        list(visual.LineParser(view).feed("watch 1 2 30 40 500 space\n"))
    job = SimpleNamespace(
        request="Wait for the cue",
        decision=SimpleNamespace(goal="Watch"),
    )
    recent = [
        {
            "status": "command_rejected_before_dispatch",
            "reason": "planner_invalid_command",
            "command": ["watch", "1"],
        },
    ]
    prompt = (
        visual._messages(job, view, recent, False, 1, None, None)[-1]
        .content[-1]
        .text
    )
    assert (
        "Retry with exactly one of these forms. watch X Y X2 Y2 MS." in prompt
    )


async def test_drag_feedback_checks_endpoints_despite_other_animation(visual):
    from unittest.mock import AsyncMock, Mock

    def view(background_changed):
        image = Image.new("RGB", (160, 120), "black")
        if background_changed:
            image.paste("white", (0, 0, 160, 25))
        with BytesIO() as output:
            image.save(output, format="PNG")
            return dict(
                width=160,
                height=120,
                jpeg=base64.b64encode(output.getvalue()).decode(),
            )

    desktop = Mock()
    desktop.observe = AsyncMock(side_effect=[view(False), view(True)])
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    statuses = []

    async def stream(messages):
        results = json.loads(messages[-1].content[0].text)["RECENT_RESULTS"]
        if not results:
            yield "drag 25 70 130 75\n"
        else:
            statuses.append(results[-1].get("status"))
            yield 'say "The item has not moved."\n'

    job = SimpleNamespace(
        version=0,
        request="Move the card",
        decision=SimpleNamespace(goal="Move the card"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    desktop.execute_step.assert_awaited_once()
    assert statuses == ["no_progress"]


@pytest.mark.parametrize("reason", ["stop", "length", None])
async def test_stream_preserves_lines_without_replaying_terminal(
    visual,
    reason,
):
    from types import SimpleNamespace as Chunk

    async def model(_):
        async def chunks():
            yield Chunk(
                content=[{"type": "text", "text": 'type #1 "中'}],
                is_last=False,
            )
            yield Chunk(
                content=[
                    {"type": "thinking", "text": "click 0 0"},
                    {"type": "text", "text": '文"\r\nset #2 60'},
                ],
                is_last=False,
            )
            yield Chunk(
                content=[
                    {"type": "text", "text": 'type #1 "中文"\r\nset #2 60'},
                ],
                is_last=True,
                metadata={
                    "qwenpaw_model_completion": {"finish_reason": reason},
                },
            )

        return chunks()

    view = {
        "width": 100,
        "height": 100,
        "controls": [
            {"ref": 1, "actions": ["type"]},
            {"ref": 2, "actions": ["set_value"], "min": 0, "max": 100},
        ],
    }
    parser = visual.LineParser(view)
    output = []

    async def read():
        async for chunk in visual.stream_text(model, []):
            output.extend(parser.feed(chunk))

    if reason == "length":
        with pytest.raises(ValueError, match="planner_stream_incomplete"):
            await read()
    else:
        await read()
    assert [(step.verb, step.args) for step in output] == (
        [("type", {"ref": 1, "text": "中文"})]
        + ([("set", {"ref": 2, "value": 60})] if reason == "stop" else [])
    )


async def test_normalize_quotes_only_in_reports(visual):
    parser = visual.LineParser({})
    assert not list(parser.feed("done “本轮"))
    assert next(parser.feed("完成”\n")).args == {"text": "本轮完成"}
    reader = visual.LineParser({"read_only": True})
    wrapped = '"{"answer":"已就绪"}"'
    assert reader.parse("done " + wrapped).args == {"text": "已就绪"}
    assert parser.parse('done {"result":"已保存"}').args == {"text": "已保存"}
    assert parser.parse('press "2"') == parser.parse("press 2")
    with pytest.raises(ValueError):
        reader.parse("type " + wrapped)
    with pytest.raises(ValueError):
        parser.parse("type “本轮完成”")


async def test_scroll_direction_matches_native_axes(visual):
    parser = visual.LineParser({"width": 100, "height": 100})
    for direction, delta in (("down", "0 120"), ("left", "-120 0")):
        assert parser.parse(f"scroll 20 30 {direction} 120") == parser.parse(
            f"scroll 20 30 {delta}",
        )
    with pytest.raises(ValueError):
        parser.parse("scroll 20 30 down -120")


async def test_continuous_pointer_commands_require_the_observed_hold(visual):
    view = {"width": 100, "height": 100, "pointer_hold": True}
    before = visual.LineParser(view)
    assert before.parse("hold 20 30").native == "hold"
    path = before.parse("drag 20 30 30 10 40 30")
    assert path.native == "drag_path"
    assert path.args["points"] == [(20, 30), (30, 10), (40, 30)]
    assert before.parse("drag 20 30 40 30").native == "drag"
    assert len(before.parse("drag" + " 20 30" * 16).args["points"]) == 16
    with pytest.raises(
        visual.InvalidCommand,
        match="planner_drag_path_too_long",
    ):
        before.parse("drag" + " 20 30" * 17)
    with pytest.raises(visual.InvalidCommand):
        before.parse("drag 20 30 30 100 40 30")
    with pytest.raises(visual.InvalidCommand):
        before.parse("drag_to 30 40")
    with pytest.raises(visual.InvalidCommand):
        before.parse("release")
    held = visual.LineParser({**view, "pointer_held": True})
    assert held.parse("drag_to 30 40").args == {"x": 30, "y": 40}
    assert held.parse("release").args == {}
    with pytest.raises(visual.InvalidCommand):
        held.parse("hold 20 30")
    with pytest.raises(visual.InvalidCommand):
        held.parse("drag 20 30 30 10 40 30")


async def test_offscreen_list_click_only_reveals_the_row(visual):
    item = dict(
        ref=3,
        role="AXRow",
        label="Details",
        actions=["click"],
        image_rect=[40, 620, 320, 30],
        intersects_window=False,
    )
    view = dict(
        width=800,
        height=600,
        controls=[item],
        coordinate_available=True,
    )
    parser = visual.LineParser(view)
    step = next(parser.feed("click #3\n"))
    assert step.barrier and step.verb == "scroll"
    assert step.args == dict(x=200, y=300, dx=0, dy=300)
    moved = dict(item, image_rect=[48, 625, 320, 30])
    latest = dict(view, controls=[moved])
    assert parser.recheck_scroll(step, latest).args["x"] == 208
    for update in (dict(label="Other"), dict(intersects_window=True)):
        changed = dict(view, controls=[dict(moved, **update)])
        assert parser.recheck_scroll(step, changed) is None
    item["actions"].append("scroll")
    assert next(visual.LineParser(view).feed("click #3\n")).verb == "show"
    item.update(intersects_window=True, image_rect=[40, 320, 320, 30])
    assert next(visual.LineParser(view).feed("click #3\n")).verb == "click"


async def test_reject_prose_without_waiting_for_the_whole_stream(visual):
    parser = visual.LineParser({"width": 100, "height": 100})
    assert not list(parser.feed("cl"))
    assert not list(parser.feed("ick 20 "))
    assert next(parser.feed("30\n")).args == {"x": 20, "y": 30}
    with pytest.raises(ValueError, match="planner_invalid_command"):
        list(parser.feed("I will "))


@pytest.mark.parametrize("invalidate", [False, True])
async def test_first_line_runs_while_followup_is_generated(visual, invalidate):
    started = asyncio.Event()
    predicted = asyncio.Event()
    release = asyncio.Event()
    writes = []
    snapshot = {
        "width": 100,
        "height": 100,
        "controls": [
            {"ref": 1, "actions": ["type"]},
            {"ref": 2, "actions": ["set_value"]},
        ],
    }
    observed = 0

    async def stream(_):
        if observed > 1:
            yield 'done "完成"\n'
            return
        yield 'type #1 "PawLive"\n'
        await started.wait()
        yield "set #2 60\n"
        predicted.set()

    class Desktop:
        async def observe(self, _):
            nonlocal observed
            observed += 1
            return {"frame": str(observed), **snapshot}

        async def execute_step(self, _, view, step):
            writes.append(step.verb)
            if step.verb == "type":
                started.set()
                await release.wait()
            return {"dispatch": "sent", "effect": "verified", "error": None}

        def report_plan(self, **_):
            pass

        def check_job(self, _):
            if invalidate and release.is_set():
                raise visual.NativeError("stale_action")

    job = SimpleNamespace(
        version=1,
        request="输入 PawLive，设置为 60",
        decision=SimpleNamespace(goal="输入及设值"),
    )
    task = asyncio.create_task(
        visual.VisualPlanner(stream).run(job, Desktop()),
    )
    await asyncio.wait_for(predicted.wait(), 1)
    assert writes == ["type"]
    release.set()
    if invalidate:
        with pytest.raises(visual.NativeError, match="stale_action"):
            await task
        assert writes == ["type"]
    else:
        await task
        assert writes == ["type", "set"]


@pytest.mark.parametrize("changed", [None, "checkbox", "menu"])
async def test_predicted_option_requires_verified_form(visual, changed):
    from unittest.mock import AsyncMock, Mock

    def form(at="08:00", checked=0, text="", label="Size"):
        return dict(
            surface="sheet",
            controls=[
                dict(
                    ref=1,
                    role="AXTextField",
                    actions=["set_value"],
                    replaceable=True,
                    value=text,
                ),
                dict(
                    ref=2,
                    role="AXPopUpButton",
                    actions=["select"],
                    label=label,
                ),
                dict(
                    ref=3,
                    role="AXTimeField",
                    actions=["set_value"],
                    value=f"2026-04-17T{at}:00",
                ),
                dict(
                    ref=4,
                    role="AXCheckBox",
                    actions=["click"],
                    value=checked,
                ),
            ],
        )

    desktop = Mock()
    fresh = form("11:30", 1, "Draft", "Other" if changed == "menu" else "Size")
    desktop.observe = AsyncMock(
        side_effect=[
            form(),
            form("11:30"),
            form("11:30", int(changed != "checkbox")),
            fresh,
            fresh,
        ],
    )
    sent = []

    async def execute(_, view, step):
        sent.append(step.verb)
        effect = "unverified" if step.verb == "click" else "verified"
        return dict(dispatch="sent", effect=effect, error=None)

    desktop.execute_step = execute

    async def stream(_):
        if sent:
            yield 'say "review"\n'
        else:
            yield 'set #3 "11:30"\nclick #4\nset #1 "Draft"\nselect #2 "Small"\n'

    job = SimpleNamespace(
        version=1,
        request="11:30, enable preview, Draft, Small",
        decision=SimpleNamespace(goal="edit"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert (
        sent
        == ["set", "click", "set", "select"][
            : {None: 4, "checkbox": 2, "menu": 3}[changed]
        ]
    )


@pytest.mark.parametrize("changed", [False, True])
async def test_predicted_button_requires_same_control_on_fresh_frame(
    visual,
    changed,
):
    frames = []
    sent = []

    class Desktop:
        async def observe(self, _):
            frames.append(len(frames) + 1)
            return {
                "frame": frames[-1],
                "jpeg": "YQ==" if len(frames) != 2 else "Yg==",
                "controls": [
                    {
                        "ref": i,
                        "role": "AXButton",
                        "actions": ["click"],
                        "label": (
                            "different"
                            if changed and len(frames) > 1 and i == 2
                            else str(i)
                        ),
                    }
                    for i in (1, 2)
                ],
            }

        async def execute_step(self, _, view, step):
            sent.append((view["frame"], step.args["ref"]))
            return {"dispatch": "sent", "effect": "unverified", "error": None}

        async def wait(self, *_):
            pass

        def report_plan(self, **_):
            pass

        def check_job(self, _):
            pass

    attempts = 0

    async def stream(messages):
        nonlocal attempts
        attempts += 1
        if len(frames) > 1:
            assert ("unchanged_sequence" in str(messages[-1].content)) == (
                not changed
            )
        if attempts == 1 or (not changed and attempts == 2):
            yield "press #1\n"
            await asyncio.sleep(0)
            yield "press #2\n"
        else:
            yield 'done "ok"\n'

    job = SimpleNamespace(
        version=1,
        request="press both",
        decision=SimpleNamespace(goal="both"),
    )
    await visual.VisualPlanner(stream).run(job, Desktop())
    assert attempts == (2 if changed else 3)
    assert sent == ([(1, 1)] if changed else [(1, 1), (2, 2)])


async def test_one_relabel_requires_the_pressed_key_echo_and_same_target(
    visual,
):
    keys = [
        dict(
            ref=i,
            role="AXButton",
            actions=["click"],
            intersects_window=True,
            label=name,
            image_rect=[i, 0, 1, 1],
        )
        for i, name in enumerate(("A", "B", "Reset"), 1)
    ]
    text = dict(ref=4, role="AXStaticText", value="")
    old = dict(controls=[*keys, text])
    new = dict(
        controls=[
            *keys[:2],
            dict(keys[2], label="Undo"),
            dict(text, value="A"),
        ],
    )

    def stable(ref):
        step = visual.LineParser(old).parse(f"click #{ref}")
        return visual._sequence_stable("buttons", old, old, new, {}, step, "A")

    assert stable(2)
    assert not stable(3)
    new["controls"][-1]["value"] = "Z"
    assert not stable(2)


async def test_unchanged_panel_blocks_alternating_pairs_and_stops(visual):
    from unittest.mock import AsyncMock, Mock

    targets = iter([(1, 2), (3, 4), (1, 2), (3, 2)])

    async def stream(_):
        start, end = next(targets)
        yield f"click #{start}\nclick #{end}\n"

    desktop = Mock()
    desktop.wait = AsyncMock()
    desktop.observe = AsyncMock(
        return_value={
            "jpeg": "YQ==",
            "controls": [
                dict(ref=i, role="AXButton", label=str(i), actions=["click"])
                for i in range(1, 5)
            ],
        },
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    job = SimpleNamespace(
        version=1,
        request="select",
        decision=SimpleNamespace(goal="select"),
    )
    with pytest.raises(visual.NativeError, match="no_progress_terminal"):
        await visual.VisualPlanner(stream).run(job, desktop)
    assert [
        call.args[2].args["ref"]
        for call in desktop.execute_step.await_args_list
    ] == [1, 2, 3, 4, 3, 2]


async def test_external_panel_update_cancels_inflight_plan(
    visual,
    monkeypatch,
):
    from unittest.mock import AsyncMock, Mock

    monkeypatch.setattr(visual, "PANEL_POLL_SECONDS", 0.01)

    def snapshot(state):
        return {
            "jpeg": "YQ==",
            "controls": [
                dict(ref=i, role="AXButton", label=str(i), actions=["click"])
                for i in (1, 2)
            ]
            + [dict(ref=3, role="AXStaticText", value=state)],
        }

    start, pending, ready = map(snapshot, ("start", "pending", "ready"))
    desktop = Mock()
    desktop.wait = AsyncMock()
    desktop.observe = AsyncMock(
        side_effect=[
            start,
            start,
            pending,
            snapshot("animating"),
            ready,
            ready,
        ],
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    cancelled = asyncio.Event()

    async def stream(messages):
        state = str(messages[-1].content)
        assert "animating" not in state
        if "pending" in state:
            try:
                await asyncio.sleep(1)
                yield "click #1\n"
            finally:
                cancelled.set()
        elif "ready" in state:
            yield 'done "ok"\n'
        else:
            yield "click #1\nclick #2\n"

    job = SimpleNamespace(
        version=1,
        request="select",
        decision=SimpleNamespace(goal="select"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert cancelled.is_set() and desktop.execute_step.await_count == 2
    assert desktop.report_plan.call_args.kwargs["phase"] == "model_done"


async def test_recurring_wait_skips_intermediate_stable_frames(visual):
    from unittest.mock import AsyncMock, Mock

    timing = visual._PanelTiming()
    ready = dict(app="Example", title="Ready")
    loading = dict(ready, title="Loading")
    timing.waited = loading
    desktop = Mock()
    desktop.wait = AsyncMock()
    updated = dict(loading, jpeg="AQ==")
    desktop.observe = AsyncMock(side_effect=[loading, updated, updated])
    assert await timing.settle(desktop, None, loading) == updated
    timing.remember(ready)
    desktop.observe = AsyncMock(side_effect=[loading, ready, ready])
    assert await timing.settle(desktop, None, loading) == ready


async def test_wait_wakes_on_controls_not_animation(visual):
    from unittest.mock import AsyncMock, Mock

    view = dict(jpeg="AA==", controls=[])
    ready = dict(view, controls=[{"ref": 1}])
    desktop = Mock(wait=AsyncMock())
    desktop.observe = AsyncMock(side_effect=[dict(view, jpeg="AQ=="), ready])
    assert await visual._PanelTiming().wait(desktop, None, view, 1500) == ready
    assert sum(call.args[1] for call in desktop.wait.await_args_list) == 400


async def test_repeated_wait_keeps_aligned_cue_until_the_window_changes(
    visual,
):
    from unittest.mock import AsyncMock, Mock

    view = dict(
        app="Example",
        title="Trial",
        jpeg="AA==",
        width=100,
        height=100,
        controls=[],
        sound_revision=1,
        history_cursor=((1, "trial"), 0),
    )
    cue = dict(
        view,
        sound_frames=[(-50, "AQ==")],
        window_audio=(b"\x10\x00" * 1600, 0, 100),
    )
    next_window = dict(view, title="Next", history_cursor=((1, "next"), 0))
    desktop = Mock()
    desktop.observe = AsyncMock(side_effect=[cue, view, next_window])
    desktop.wait = AsyncMock()
    desktop.wait_for_activity = AsyncMock(return_value=None)
    media = []

    async def stream(messages):
        media.append(
            [
                block.source.media_type
                for block in messages[-1].content
                if block.type == "data"
            ],
        )
        yield "wait 100\n" if len(media) < 3 else 'done "ready"\n'

    job = SimpleNamespace(
        version=1,
        request="React to the scene",
        decision=SimpleNamespace(goal="React"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert media == [
        ["image/jpeg", "audio/wav", "image/jpeg"],
        ["image/jpeg", "audio/wav", "image/jpeg"],
        ["image/jpeg"],
    ]
    desktop.wait_for_activity.assert_awaited_once_with(
        job,
        view,
        visual.IDLE_WATCH_MS,
    )


async def test_quiet_window_wakes_on_new_sound_without_waiting_for_the_image(
    visual,
):
    from unittest.mock import AsyncMock

    from pawlive.actions import LocalExecutor, Window
    from pawlive.window_audio import WindowAudio

    desktop = LocalExecutor(
        None,
        lambda: None,
        window_rules=[("Example", "Trial")],
        window_audio=WindowAudio(),
    )
    desktop._armed = True
    desktop._current = Window("grant", "Example", "Trial", source={"id": 1})

    async def pending_frame(*_):
        await asyncio.sleep(10)

    desktop.watch_frames = AsyncMock(side_effect=pending_frame)
    job = SimpleNamespace(version=0)
    asyncio.get_running_loop().call_soon(
        desktop.add_window_audio,
        100,
        b"\x20\x00" * 1600,
    )
    await asyncio.wait_for(
        desktop.wait_for_activity(
            job,
            dict(width=100, height=100, sound_revision=0),
            1500,
        ),
        0.3,
    )
    assert desktop.window_audio.revision == 1
    desktop.watch_frames.assert_awaited_once()


@pytest.mark.parametrize("submit", [None, "stable", "changed"])
async def test_live_search_rechecks_before_submitting(visual, submit):
    from unittest.mock import AsyncMock, Mock

    field = dict(
        ref=1,
        role="AXTextField",
        label="Search",
        actions=["click", "type", "set_value"],
        value="",
        replaceable=True,
        intersects_window=True,
        image_rect=[5, 5, 150, 30],
    )
    initial = dict(controls=[field])
    echo = dict(
        controls=[dict(field, value="Blue")],
        focus_ref=1,
        focus_role="AXTextField",
    )
    result = dict(
        ref=2,
        label="Blue sea",
        role="AXButton",
        actions=["click", "scroll"],
        intersects_window=True,
    )
    request = "Find Blue"
    if submit:
        request += ", click the Search button"
        button = dict(result, ref=3, label="Search", actions=["click"])
        initial["controls"].append(button)
        echo["controls"].append(button)
    ready = dict(echo, controls=[*echo["controls"], result])
    if submit == "changed":
        echo = ready
    desktop = Mock(wait=AsyncMock())
    desktop.observe = AsyncMock(side_effect=[initial, echo, ready])
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="verified", error=None),
    )

    async def stream(messages):
        state = json.loads(messages[-1].content[0].text)
        if not state["RECENT_RESULTS"]:
            assert state["CURRENT_VIEW"]["controls"]["#1"]["verbs"] == ["type"]
            yield 'type #1 "Blue"\n'
            yield "click #3\n" if submit else "press return\n"
        else:
            if not submit:
                assert (
                    state["CURRENT_VIEW"]["controls"]["#2"]["label"]
                    == "Blue sea"
                )
            yield 'say "check"\n'

    job = SimpleNamespace(
        version=1,
        request=request,
        decision=SimpleNamespace(goal=request),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    verbs = [
        call.args[-1].verb for call in desktop.execute_step.await_args_list
    ]
    assert verbs == (["type", "click"] if submit == "stable" else ["type"])
    if not submit:
        desktop.wait.assert_awaited_once()


@pytest.mark.parametrize("changed", ["", "focus", "value", "text"])
async def test_focus_predicts_only_one_checked_edit(visual, changed):
    from unittest.mock import AsyncMock, Mock

    field = dict(
        ref=1,
        label="Find",
        role="AXTextField",
        actions=["click", "type"],
        image_rect=[10, 20, 90, 30],
        intersects_window=True,
        value="",
    )
    initial = dict(controls=[field])
    focused = dict(
        focus_ref=None if changed == "focus" else 1,
        focus_role="AXTextField",
        controls=[dict(field, value="other" if changed == "value" else "")],
    )
    desktop = Mock()
    desktop.observe = AsyncMock(side_effect=[initial, focused, focused])
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    plans = iter(['click #1\ntype #1 "Blue"\npress return\n', 'say "check"\n'])

    async def stream(_):
        yield next(plans)

    job = SimpleNamespace(
        version=1,
        request="Find Red" if changed == "text" else "Find Blue",
        decision=SimpleNamespace(goal="Find Blue"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert desktop.execute_step.await_count == (1 if changed else 2)
    if not changed:
        _, current, step = desktop.execute_step.call_args.args
        assert current is focused and step.args == {"ref": 1, "text": "Blue"}


@pytest.mark.parametrize("linked", [False, True])
async def test_field_sequence_rechecks_previous_value_and_next_target(
    visual,
    linked,
):
    from unittest.mock import AsyncMock, Mock

    field = dict(
        ref=1,
        role="AXTextField",
        actions=["set_value"],
        replaceable=True,
    )
    slider = dict(ref=2, role="AXSlider", actions=["set_value"], value=10)
    initial = {"controls": [dict(field, value="old"), slider]}
    changed = {
        "controls": [
            dict(field, value="new"),
            dict(slider, value=15 if linked else 10),
        ],
    }
    desktop = Mock()
    desktop.observe = AsyncMock(side_effect=[initial, changed, changed])
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="verified", error=None),
    )
    plans = iter(['set #1 "new"\nset #2 60\n', 'say "check"\n'])

    async def stream(_):
        yield next(plans)

    job = SimpleNamespace(
        version=1,
        request="edit",
        decision=SimpleNamespace(goal="edit"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert desktop.execute_step.await_count == (1 if linked else 2)
    if not linked:
        assert desktop.execute_step.call_args.args[1] is changed


@pytest.mark.parametrize("echo", ["Blue", "Blueberry", ""])
async def test_inline_navigation_requires_exact_edit_echo(visual, echo):
    from unittest.mock import AsyncMock, Mock

    field = dict(
        ref=2,
        role="AXTextArea",
        label="Entry ",
        image_rect=[5, 10, 40, 10],
        intersects_window=True,
    )
    initial = dict(focus_role="AXTable", controls=[field])
    edited = dict(
        focus_role="AXTextArea",
        controls=[dict(field, label="Entry " + echo)],
    )
    desktop = Mock()
    desktop.observe = AsyncMock(side_effect=[initial, edited, initial])
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    plans = iter(['type "Blue"\npress tab\n', 'say "check"\n'])

    async def stream(messages):
        if desktop.execute_step.await_count == 2:
            assert '["Entry ","Blue"]' in str(messages[-1].content)
        yield next(plans)

    job = SimpleNamespace(
        version=1,
        request="edit",
        decision=SimpleNamespace(goal="edit"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert desktop.execute_step.await_count == (2 if echo == "Blue" else 1)


@pytest.mark.parametrize(
    "target, value, background, count",
    [
        ("B", "", False, 4),
        ("C", "", False, 2),
        ("B", "taken", False, 2),
        ("B", "", True, 9),
        ("C", "", True, 3),
        ("B", "taken", True, 3),
    ],
)
async def test_grid_prediction_requires_empty_adjacent_cell(
    visual,
    target,
    value,
    background,
    count,
):
    import base64
    import io
    from unittest.mock import AsyncMock, Mock

    from PIL import Image, ImageDraw

    image = Image.new("L", (100, 100), 255)
    draw = ImageDraw.Draw(image)
    for i in range(10, 100, 20):
        draw.line((i, 20, i, 99), fill=190)
    for i in range(20, 100, 12):
        draw.line((10, i, 99, i), fill=190)
    output = io.BytesIO()
    image.save(output, "JPEG")
    jpeg = base64.b64encode(output.getvalue()).decode()

    def view(address, content="", editing=False):
        return dict(
            width=100,
            height=100,
            jpeg=jpeg,
            background=background,
            title="new",
            focus_role=(
                "AXTextArea"
                if editing
                else ("AXWindow" if background else "AXGrid")
            ),
            controls=[
                dict(
                    ref=1,
                    role="AXComboBox",
                    value=address,
                    intersects_window=True,
                ),
                dict(
                    ref=2,
                    role="AXTextArea",
                    label=f"Entry {address} {content}",
                    image_rect=[1, 1, 30, 10],
                    intersects_window=True,
                ),
            ],
        )

    frames = []
    for address, text in [
        ("A3", "Blue"),
        (target + "3", "Red"),
        ("A4", "Green"),
    ]:
        frames.append(
            view(
                address,
                value if address.endswith("3") and address != "A3" else "",
            ),
        )
        if background:
            frames.append(view(address, editing=True))
        frames.append(view(address, text, True))
    request = "edit"
    if background:
        request = "新建工作簿，随机填写示例"
        # Returning from a row can temporarily yield an incomplete AX tree.
        frames.insert(-3, dict(view("A4"), controls=[], truncated=True))
        frames.insert(
            -2,
            dict(
                view("A4", editing=True),
                controls=[dict(ref=1, role="AXButton")],
                truncated=True,
            ),
        )
        origin = dict(view("A3"), title="original", focus_role="AXLayoutArea")
        assert not visual._direct_new_grid("新建工作簿，不对，停下", origin)
        assert not visual._direct_new_grid("新建工作表", origin)
        if count == 9:
            # Text in A3 spills into the left edge of the still-empty B3.
            draw.rectangle((23, 47, 34, 52), fill=30)
            output = io.BytesIO()
            image.save(output, "JPEG")
            covered = dict(
                view("B3"),
                jpeg=base64.b64encode(output.getvalue()).decode(),
            )
            assert (
                visual.grid_point(covered, visual.blank_cell(covered)) is None
            )
            frames[3] = covered
            frames.insert(0, view("A3"))
            frames.append(dict(view("A4"), controls=[], truncated=True))
        frames.insert(0, origin)
    desktop = Mock()
    desktop.wait = AsyncMock()
    desktop.observe = AsyncMock(side_effect=[*frames, view("A5")])
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    plans = iter(
        [
            (
                'row ["Blue","Red"]\n["Green", ""]\nwait 200\n'
                if background
                else 'type "Blue"\npress tab\ntype "Red"\npress return\ntype "Green"\npress return\n'
            ),
            'say "check"\n',
        ],
    )

    draws = []

    async def stream(messages):
        if background and desktop.execute_step.await_count == 1:
            assert desktop.execute_step.await_args.args[2].args == {
                "key": "cmd+n",
            }
            state = json.loads(messages[-1].content[0].text)
            if count == 9 and not draws:
                draws.extend(state["RANDOM_ROWS"])
                assert len({letter for letter, _ in draws}) == len(draws)
                yield 'row ["First","Second"]\n'
                await asyncio.sleep(0)
                assert desktop.execute_step.await_count == 1
                yield 'row ["Third","","Fourth"]\n'
                return
            assert state["RANDOM_ROWS"]
            if draws:
                assert state["RANDOM_ROWS"] == draws
        yield next(plans)

    job = SimpleNamespace(
        version=1,
        request=request,
        decision=SimpleNamespace(goal="edit"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert desktop.execute_step.await_count == count + int(background)
    if background and count == 9:
        desktop.wait.assert_any_await(job, 200)
    clicks = [
        call.args[2].args
        for call in desktop.execute_step.await_args_list
        if call.args[2].verb == "double"
    ]
    points = [(20, 50), (43, 50), (20, 62)] if background else []
    assert clicks == [dict(x=x, y=y, count=2) for x, y in points[: count // 3]]


@pytest.mark.parametrize(
    "first",
    ['done "already visible"', "click 5 5", "press cmd+n"],
)
async def test_creation_cannot_be_proved_by_a_preexisting_result(
    visual,
    first,
):
    from unittest.mock import AsyncMock, Mock

    async def stream(_):
        yield first + "\n"

    desktop = Mock()
    desktop.observe = AsyncMock(
        return_value={"width": 10, "height": 10, "focus_role": "AXGrid"},
    )
    desktop.wait = AsyncMock()
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    job = SimpleNamespace(
        version=1,
        request="新建一个文档",
        decision=SimpleNamespace(goal="create"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert desktop.execute_step.await_count == int(first == "press cmd+n")
    assert desktop.report_plan.call_args.kwargs["phase"] == "blocked"
    assert not visual.CREATE_NEW.search("请不要新建文档")


async def test_daily_rows_distinguish_repeated_weekdays(visual, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    today = visual.date(2026, 12, 31)
    rows = [
        dict(ref=i, label=f"{name}, entry", actions=["click"])
        for i, name in enumerate(
            "Today Friday Saturday Sunday Monday Tuesday Wednesday Thursday".split(),
            1,
        )
    ]
    dates = visual._daily_rows(rows, today)
    assert dates["2026-12-31"] == "#1"
    assert dates["2027-01-07"] == "#8"
    for host_day in (visual.date(2026, 12, 30), visual.date(2027, 1, 1)):
        assert visual._daily_rows(rows, host_day) == dates
    rows[1]["label"] = "Sunday"
    assert not visual._daily_rows(rows, today)
    rows[1]["label"] = "Friday"

    class HostDate(visual.date):
        @classmethod
        def today(cls):
            return cls(2027, 1, 1)

    monkeypatch.setattr(visual, "date", HostDate)
    desktop = Mock()
    desktop.observe = AsyncMock(
        side_effect=[
            dict(controls=rows),
            dict(controls=[], surface="popover"),
        ],
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    states = []

    async def stream(messages):
        states.append(json.loads(messages[-1].content[0].text))
        yield "click #1\n" if len(states) == 1 else 'say "check"\n'

    job = SimpleNamespace(
        version=1,
        request="Inspect this Thursday",
        decision=SimpleNamespace(goal="Inspect"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert len(states) == 2
    assert all(s["LIST_TODAY"] == "2026-12-31" for s in states)
    assert "Today" in states[1]["THIS_WEEK"]["Thursday 周四"]


async def test_direct_create_requires_unambiguous_toolbar_action(visual):
    button = dict(
        ref=7,
        role="AXMenuButton",
        label="添加记录",
        actions=["click"],
        image_rect=[12, 0, 44, 52],
        intersects_window=True,
    )
    view = dict(app="列表", height=600, controls=[button])

    def choose(text, screen):
        return visual._direct_create(
            text,
            dict(screen, creation_controls=visual._creation_controls(screen)),
        )

    request = "打开列表，新建一条本周五的记录，名称为示例"
    assert choose(request, view) == "click #7\n"
    assert choose("打开列表，2026年12月25日创建一条记录", view) == "click #7\n"
    assert choose("打开列表，二零二六年十二月创建一条记录", view) == "click #7\n"
    for text in ("打开列表，如何新建记录", "新建记录，不对，停下", "新增分类"):
        assert not choose(text, view)
    assert not choose(request, dict(view, surface="sheet"))
    duplicate = dict(view, controls=[button, dict(button, ref=8)])
    assert not choose(request, duplicate)
    chooser = dict(
        view,
        surface="popover",
        controls=[
            dict(button, label="新建记录"),
            dict(button, label="新建分类", ref=8),
        ],
    )
    assert (
        visual._direct_create(request, chooser, chooser=True) == "click #7\n"
    )
    button["image_rect"][1] = 320
    assert not choose(request, view)


@pytest.mark.parametrize("opened", [True, False])
@pytest.mark.parametrize(
    "uncertain",
    [None, "effect_unknown", "window_focus_unverified"],
)
async def test_creation_never_edits_an_existing_row(visual, opened, uncertain):
    from unittest.mock import AsyncMock, Mock

    view = {
        "controls": [
            dict(
                ref=1,
                role="AXStaticText",
                label="新建记录",
                actions=["click"],
            ),
            dict(
                ref=2,
                role="AXMenuButton",
                label="添加记录",
                actions=["click"],
            ),
        ],
    }
    form = {
        "surface": "popover",
        "controls": [
            dict(ref=3, role="AXTextField", actions=["type"]),
        ],
    }
    outputs = iter(
        ["click #1", "click #2", 'type #3 "Maple"', 'done "ok"', 'done "ok"'],
    )

    async def stream(_):
        yield next(outputs) + "\n"

    desktop = Mock()
    desktop.wait = AsyncMock()
    desktop.observe = AsyncMock(
        side_effect=[view, view] + [form if opened else view] * 4,
    )
    sent = dict(dispatch="sent", effect="unverified", error=None)
    timeout = dict(
        dispatch="unknown" if uncertain == "effect_unknown" else "sent",
        effect="unverified",
        error=uncertain,
    )
    desktop.execute_step = AsyncMock(
        side_effect=[timeout if uncertain else sent, sent],
    )
    job = SimpleNamespace(
        version=1,
        request="在列表中添加一条记录",
        decision=SimpleNamespace(goal="create"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    refs = [
        call.args[-1].args["ref"]
        for call in desktop.execute_step.await_args_list
    ]
    assert refs == ([2, 3] if opened else [2])
    assert desktop.report_plan.call_args.kwargs["phase"] == "blocked"


@pytest.mark.parametrize(
    "request_text, clicks",
    [("读出当前标题", 0), ("What does the banner show?", 0), ("点击预览按钮", 1)],
)
async def test_readback_cannot_dispatch_another_action(
    visual,
    request_text,
    clicks,
):
    from unittest.mock import AsyncMock, Mock

    desktop = Mock()
    desktop.observe = AsyncMock(
        return_value=dict(
            jpeg="AA==",
            controls=[
                dict(ref=1, role="AXButton", label="预览", actions=["click"]),
            ],
        ),
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )

    async def stream(_):
        yield "click #1\n"

    job = SimpleNamespace(
        version=1,
        request=request_text,
        decision=SimpleNamespace(goal=request_text),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert desktop.execute_step.await_count == clicks
    assert desktop.report_plan.call_args.kwargs["phase"] == "blocked"


async def test_creation_review_never_reopens_an_existing_record(visual):
    from unittest.mock import AsyncMock, Mock

    existing = dict(ref=1, role="AXStaticText", label="Oak", actions=["click"])
    add = dict(ref=2, role="AXButton", label="新增", actions=["click"])
    desktop = Mock()
    desktop.observe = AsyncMock(
        side_effect=[
            dict(controls=[existing, add]),
            dict(
                surface="popover",
                controls=[
                    dict(ref=3, role="AXTextField", actions=["confirm"]),
                ],
            ),
            dict(
                jpeg="AA==",
                controls=[existing, add, dict(existing, ref=4, label="Maple")],
            ),
        ],
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="verified", error=None),
    )

    async def stream(messages):
        n = desktop.execute_step.await_count
        if n == 2:
            assert json.loads(messages[-1].content[0].text)["NEW_TEXT"] == [
                "Maple",
            ]
        yield ["click #2", "confirm #3", "click #1"][n] + "\n"

    job = SimpleNamespace(
        version=1,
        request="新建一条记录",
        decision=SimpleNamespace(goal="Maple"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert desktop.execute_step.await_count == 2
    assert desktop.report_plan.call_args.kwargs["phase"] == "blocked"


@pytest.mark.parametrize("failure", ["invalid", "timeout", "outage"])
async def test_recovery_uses_fresh_view_and_returns_to_primary(
    visual,
    failure,
):
    from unittest.mock import AsyncMock, Mock

    calls = []

    async def primary(_):
        calls.append("primary")
        if len(calls) == 1:
            if failure == "outage":
                raise ConnectionError
            if failure == "timeout":
                raise TimeoutError
            yield "invalid command\n"
        else:
            yield 'done "ok"\n'

    async def recovery(_):
        calls.append("recovery")
        if failure == "outage":
            raise ConnectionError
        yield "click 500 500\n"

    desktop = Mock()
    desktop.wait = AsyncMock()
    desktop.observe = AsyncMock(
        side_effect=[
            dict(width=w, height=100, controls=[]) for w in (100, 200, 300)
        ],
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="verified", error=None),
    )
    job = SimpleNamespace(
        version=1,
        request="go",
        decision=SimpleNamespace(goal="go"),
    )
    backup = visual.VisualPlanner(recovery, "gemini")
    await visual.VisualPlanner(primary, recovery=backup).run(job, desktop)
    assert calls == ["primary", "recovery", "primary"]
    if failure == "outage":
        desktop.wait.assert_awaited_once_with(job, 1000)
        desktop.execute_step.assert_not_called()
        assert desktop.observe.await_count == 3
        return
    desktop.execute_step.assert_awaited_once()
    assert desktop.execute_step.await_args.args[2].args == {"x": 100, "y": 50}


async def test_live_stream_can_outlast_idle_timeout_but_not_budget(visual):
    events = []

    async def stream(_):
        for _ in range(5):
            await asyncio.sleep(0.03)
            yield ""
        yield 'done "ok"\n'

    planner = visual.VisualPlanner(
        stream,
        trace=lambda kind, fields: events.append((kind, fields)),
    )
    for budget in (1, 0.12):
        queue = asyncio.Queue()
        await planner._produce(
            queue,
            visual.LineParser({}),
            [],
            1,
            1,
            timeout=0.1,
            budget=budget,
        )
        result = queue.get_nowait()
        if budget == 1:
            assert result.verb == "done"
        else:
            assert result.reason == "planner_timeout"
    text_started = [
        fields for kind, fields in events if kind == "planner_stream_started"
    ]
    assert len(text_started) == 1
    assert text_started[0]["elapsed_ms"] >= 125


@pytest.mark.parametrize("winner", [0, 1, None])
async def test_delayed_planner_keeps_one_stream(visual, monkeypatch, winner):
    monkeypatch.setattr(visual, "HEDGE_DELAY", 0.01)
    started = asyncio.Event()
    closed = []
    calls = []

    async def stream(messages):
        index = len(calls)
        calls.append(messages)
        if index:
            started.set()
        try:
            await started.wait()
            if index != winner:
                await asyncio.Future()
            yield 'done "'
            yield f'{index}"\n'
        finally:
            closed.append(index)

    queue = asyncio.Queue()
    planner = visual.VisualPlanner(stream, hedge=True)
    task = asyncio.create_task(
        planner._produce(queue, visual.LineParser({}), ["same"], 1, 1),
    )
    await asyncio.wait_for(started.wait(), 1)
    if winner is None:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await asyncio.wait_for(task, 1)
        assert queue.get_nowait().args["text"] == str(winner)
    assert queue.empty()
    assert calls == [["same"], ["same"]]
    assert sorted(closed) == [0, 1]


async def test_active_primary_keeps_streaming_with_recovery(
    visual,
    monkeypatch,
):
    from unittest.mock import AsyncMock, Mock

    monkeypatch.setattr(visual, "STREAM_IDLE", 0.15)
    monkeypatch.setattr(visual, "STREAM_BUDGET", 0.45)
    monkeypatch.setattr(visual, "HEDGE_DELAY", 0.08)
    calls = []

    async def stream(_):
        calls.append(1)
        for _ in range(4):
            await asyncio.sleep(0.045)
            yield ""
        yield 'done "read"\n'

    desktop = Mock()
    desktop.observe = AsyncMock(return_value={})
    job = SimpleNamespace(
        version=1,
        request="read",
        decision=SimpleNamespace(goal="read"),
    )
    planner = visual.VisualPlanner(stream, recovery=Mock(), hedge=True)
    await planner.run(job, desktop)
    assert len(calls) == 1
    desktop.observe.assert_awaited_once()
    assert desktop.report_plan.call_args.kwargs["message"] == "read"


@pytest.mark.parametrize(
    "errors,reason",
    [
        ([0, 0], "planner_timeout"),
        ([429, 429], "planner_rate_limited"),
        ([0, 429, 429], "planner_rate_limited"),
        ([503, 503], "planner_model_failed"),
        ([401], "planner_model_failed"),
    ],
)
async def test_first_line_retry_takes_one_new_observation(
    visual,
    errors,
    reason,
):
    from unittest.mock import AsyncMock, Mock

    async def stream(_):
        if status := errors[desktop.observe.await_count - 1]:
            error = RuntimeError()
            error.status_code = status
            error.headers = {"Retry-After": "2"}
            raise error
        raise TimeoutError
        yield

    desktop = Mock()
    desktop.observe = AsyncMock(return_value={"width": 10, "height": 10})
    desktop.wait = AsyncMock()
    job = SimpleNamespace(
        version=1,
        request="read",
        decision=SimpleNamespace(goal="read"),
    )
    with pytest.raises(visual.NativeError, match=reason):
        await visual.VisualPlanner(stream).run(job, desktop)
    if 429 in errors:
        desktop.wait.assert_awaited_once_with(job, 2000)
    assert desktop.observe.await_count == len(errors)
    desktop.execute_step.assert_not_called()


async def test_unchanged_unverified_input_is_not_typed_twice(visual):
    from unittest.mock import AsyncMock, Mock

    async def stream(_):
        yield 'type "sample"\n'

    desktop = Mock()
    desktop.observe = AsyncMock(return_value={"width": 10, "height": 10})
    desktop.execute_step = AsyncMock(
        return_value={
            "dispatch": "sent",
            "effect": "unverified",
            "error": None,
        },
    )
    job = SimpleNamespace(
        version=1,
        request="type",
        decision=SimpleNamespace(goal="type"),
    )
    with pytest.raises(visual.NativeError, match="effect_unknown"):
        await visual.VisualPlanner(stream).run(job, desktop)
    desktop.execute_step.assert_awaited_once()


@pytest.mark.parametrize("name", ["Safari浏览器", "Safari"])
async def test_already_selected_safari_reaches_search_actions(visual, name):
    observed = 0
    commands = []

    async def stream(_):
        if observed == 1:
            yield f'window "{name}" "起始页"\nclick 60 20\n'
        elif observed == 2:
            yield 'type "2048小游戏"\n'
        elif observed == 3:
            yield "press return\n"
        else:
            yield 'done "已搜索"\n'

    class Desktop:
        async def observe(self, _):
            nonlocal observed
            observed += 1
            return {
                "width": 100,
                "height": 100,
                "app": "Safari浏览器",
                "app_alias": "Safari",
                "title": "起始页",
            }

        async def execute_step(self, _, view, step):
            commands.append(step.verb)
            assert step.verb != "window"
            return {"dispatch": "sent", "effect": "unverified", "error": None}

        def report_plan(self, **_):
            pass

        def check_job(self, _):
            pass

    request = "打开safari，搜索2048小游戏"
    await visual.VisualPlanner(stream).run(
        SimpleNamespace(
            version=1,
            request=request,
            decision=SimpleNamespace(goal=request),
        ),
        Desktop(),
    )
    assert commands == ["click", "type", "press"]


async def test_model_cannot_add_a_window_title_or_switch_to_unrequested_app(
    visual,
):
    from pawlive.actions import LocalExecutor

    executor = LocalExecutor(None, lambda: None)
    job = SimpleNamespace(request="打开safari，搜索2048小游戏")
    initial = executor._named_target(job, "Safari", "起始页", initial=True)
    assert initial.app == "Safari" and initial.title is None
    with pytest.raises(visual.NativeError, match="target_not_requested"):
        executor._named_target(job, "Mail", None)


@pytest.mark.parametrize(
    "verb, stale, focus, attempts",
    [
        ("type", True, 1, 2),
        ("set", True, 1, 2),
        ("set", True, 2, 1),
        ("set", False, 1, 1),
    ],
)
async def test_location_commit_only_retries_unsent_same_field(
    visual,
    verb,
    stale,
    focus,
    attempts,
):
    from unittest.mock import AsyncMock, Mock

    url = "https://example.org/"
    miss = verb == "set" and stale
    lines = iter(
        [
            "press cmd+l",
            *([f'type "{url}"'] if miss else []),
            f'{verb} #1 "{url}"\npress return',
            'done "end"',
        ],
    )

    async def stream(_):
        yield next(lines) + "\n"

    def field(value, ref=1):
        return dict(
            focus_ref=ref,
            focus_role="AXTextField",
            controls=[
                dict(
                    ref=1,
                    role="AXTextField",
                    value=value,
                    actions=["type", "set_value"],
                    replaceable=True,
                ),
            ],
        )

    desktop = Mock()
    desktop.observe = AsyncMock(
        side_effect=[
            {},
            *[field("")] * (1 + miss),
            field(url),
            field(url, focus),
            {},
        ],
    )
    sent = dict(dispatch="sent", effect="verified", error=None)
    refused = dict(
        dispatch="none",
        effect="not_applicable",
        error="stale_frame",
    )
    desktop.execute_step = AsyncMock(
        side_effect=[
            sent,
            *[refused] * miss,
            sent,
            refused if stale else sent,
            sent,
        ],
    )
    job = SimpleNamespace(
        version=1,
        request="Visit " + url,
        decision=SimpleNamespace(goal=url),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert desktop.execute_step.await_count == 2 + miss + attempts


@pytest.mark.parametrize(
    "echo,recovered",
    [(True, False), (False, False), (None, False), (True, True)],
)
async def test_visit_checks_location_before_submit(visual, echo, recovered):
    from unittest.mock import AsyncMock, Mock, patch

    url = "https://example.org/docs"

    async def stream(_):
        assert desktop.execute_step.await_count >= 2
        yield 'done "loaded"\n'

    def browser(ref, value="", focus=True):
        field = dict(
            ref=ref,
            label="Smart Search Field",
            role="AXTextField",
            actions=["set_value", "confirm", "press_key"],
            intersects_window=True,
            replaceable=True,
            image_rect=[50, 10, 300, 30],
            value=value,
        )
        return dict(
            app="Browser",
            height=600,
            controls=[field],
            focus_ref=ref if focus else None,
            focus_role="AXTextField" if focus else None,
        )

    observed = browser(2, url if echo else "https://example.org/other")
    if echo is True:
        active = dict(observed, width=800, locked_location=2)
        assert "#2" not in visual._model_view(active, False)["controls"]
        parser = visual.LineParser(active, timed=True)
        for line in (
            'set #2 "https://example.org/"',
            "press cmd+l",
            "press return",
            'type "example"',
            "click 200 20",
        ):
            with pytest.raises(visual.InvalidCommand):
                parser.parse(line)
        assert parser.parse("click 200 200").native == "click"
    desktop = Mock()
    desktop.wait = AsyncMock()
    desktop.observe = AsyncMock(
        side_effect=[
            browser(1, focus=False),
            browser(2),
            observed,
            *([observed] if recovered else []),
            {},
            {},
            {},
        ],
    )
    sent = dict(dispatch="sent", effect="verified", error=None)
    desktop.execute_step = AsyncMock(return_value=sent)
    if recovered:
        missed = dict(
            dispatch="none",
            effect="not_applicable",
            error="window_not_found",
            reobserved=True,
        )
        desktop.execute_step.side_effect = [sent, sent, missed, sent]
    job = SimpleNamespace(
        version=1,
        request=f"打开 Browser，进入{url} 页面，查看文档",
        decision=SimpleNamespace(goal=url),
    )
    assert visual._direct_visit(f"重新进入 {url}，等待加载", browser(1), url)
    assert not visual._direct_visit(f"输入 {url}", browser(1), url)
    assert not visual._direct_visit(f"进入{url}，不对，停下", browser(1), url)
    assert not visual._direct_visit(job.request, {"app": "Other"}, url)
    old = dict(browser(1, url, False), title="Starting")
    focused = dict(browser(2, url), title="Ready")
    check = Mock(wait=AsyncMock(), observe=AsyncMock(return_value=focused))
    assert await visual._focused_location(check, job, old, focused) == focused
    check.observe.assert_awaited_once()
    with pytest.raises(visual.NativeError, match="keyboard_target_unknown"):
        await visual._focused_location(
            check,
            job,
            old,
            dict(browser(2, "other"), title="Ready"),
        )
    loading = browser(1, url, False)
    loading["controls"].append(
        dict(
            role="AXButton",
            label="Stop loading this page",
            image_rect=[350, 10, 20, 20],
        ),
    )
    check.observe = AsyncMock(side_effect=[loading, focused, focused])
    assert visual._page_loading(loading, loading)
    body = dict(
        role="AXButton",
        actions=["click"],
        intersects_window=True,
        image_rect=[30, 200, 90, 40],
    )
    ready = dict(loading, title="Docs", controls=[*loading["controls"], body])
    assert not visual._page_loading(loading, ready)
    assert visual._page_loading(ready, ready)
    reload = Mock(
        wait=AsyncMock(),
        observe=AsyncMock(
            side_effect=[ready, dict(loading, title="Docs"), ready, ready],
        ),
    )
    # Old body still present after nine seconds, then cleared and repainted.
    with patch.object(visual, "monotonic", side_effect=[0, 0, 9, 10, 11]):
        assert (
            await visual._PanelTiming().settle(
                reload,
                job,
                ready,
                navigating=ready,
            )
            == ready
        )
    assert not visual._transitioning(ready, ready, None, None)
    assert visual._transitioning(dict(ready, change=True), ready, None, None)
    assert (
        await visual._PanelTiming().settle(
            check,
            job,
            loading,
            navigating=loading,
        )
        == focused
    )
    view = {"visit_url": url}
    assert list(visual.LineParser(view).feed(f'visit "{url}"\n')) == list(
        visual.LineParser(view).feed("visit\n"),
    )
    with pytest.raises(visual.InvalidCommand):
        next(visual.LineParser(view).feed(f'visit "{url}/other"\n'))
    if echo is None:
        desktop.execute_step.return_value = dict(
            dispatch="none",
            effect="not_applicable",
            error="keyboard_target_unknown",
        )
        with pytest.raises(
            visual.NativeError,
            match="keyboard_target_unknown",
        ):
            await visual.VisualPlanner(stream).run(job, desktop)
        assert desktop.execute_step.await_count == 1
        return
    await visual.VisualPlanner(stream).run(job, desktop)
    steps = [
        call.args[2].args for call in desktop.execute_step.await_args_list
    ]
    assert steps[:2] == [{"key": "cmd+l"}, {"ref": 2, "value": url}]
    if recovered:
        attempted = desktop.execute_step.await_args_list[2].args[1]
        assert attempted["pending_address"] == url
    assert steps[2:] == [{"key": "return"}] * (echo + recovered)
    assert desktop.wait.await_count == int(echo)
    assert (desktop.report_plan.call_args.kwargs["phase"] == "done") == echo


async def test_equivalent_clicks_stop_when_the_panel_does_not_change(
    visual,
    monkeypatch,
):
    view = {
        "width": 200,
        "height": 100,
        "controls": [
            {"ref": 1, "image_rect": [10, 20, 30, 40], "actions": ["click"]},
        ],
    }
    parse = visual.LineParser(view).parse
    history = []
    assert not visual._cycling(history, view, parse("click #1"))
    assert not visual._cycling(history, view, parse("click 25 40"))
    assert visual._cycling(history, view, parse("press #1"))
    assert not visual._cycling(
        history,
        dict(view, change=True),
        parse("click #1"),
    )
    history = []
    stable = dict(view, change=False)
    for x in (75, 75, 96):
        assert not visual._cycling(history, stable, parse(f"click {x} 40"))
    assert visual._cycling(history, stable, parse("click 75 40"))
    history = []
    click = parse("click #1")
    for revision in (1, 2, 3):
        assert not visual._cycling(
            history,
            dict(stable, sound_revision=revision),
            click,
        )
    assert not visual._cycling(history, dict(stable, sound_revision=3), click)
    assert visual._cycling(history, dict(stable, sound_revision=3), click)

    from unittest.mock import AsyncMock, Mock

    desktop = Mock()
    desktop.observe = AsyncMock(return_value=view)
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    job = SimpleNamespace(
        version=1,
        request="open",
        decision=SimpleNamespace(goal="open"),
    )

    async def stuck(_):
        yield "click 25 40\n"

    with pytest.raises(visual.NativeError, match="no_progress_terminal"):
        await visual.VisualPlanner(stuck).run(job, desktop)
    assert desktop.observe.await_count == 4
    assert desktop.execute_step.await_count == 2

    # A hidden web page can alternate AX buttons while its pixels stay frozen.
    monkeypatch.setattr(visual, "_location", lambda _: {"ref": 9})
    desktop.execute_step.reset_mock()
    desktop.observe.side_effect = [
        dict(
            view,
            title="Page",
            jpeg="AA==",
            controls=[dict(view["controls"][0], role="AXButton", label=label)],
        )
        for label in ("Open", "Confirm", "Open")
    ]

    async def alternate(_):
        yield "click #1\n"

    await visual.VisualPlanner(alternate).run(job, desktop)
    assert desktop.execute_step.await_count == 2
    assert desktop.report_plan.call_args.kwargs["phase"] == "blocked"


@pytest.mark.parametrize("resumes", [True, False])
async def test_web_dialog_waits_for_pixels_and_distinct_buttons(
    visual,
    monkeypatch,
    resumes,
):
    from unittest.mock import AsyncMock, Mock

    monkeypatch.setattr(visual, "_location", lambda _: {"ref": 9})

    def button(ref, label, y):
        return dict(
            ref=ref,
            label=label,
            role="AXButton",
            actions=["click"],
            image_rect=[10, y, 80, 20],
        )

    page = dict(background=True, jpeg="AA==", controls=[button(1, "Open", 50)])
    pending = dict(page, controls=[button(2, "OK", 0), button(3, "Back", 0)])
    painted = dict(page, jpeg="AQ==", controls=[button(4, "Back", 30)])
    desktop = Mock()
    desktop.wait = AsyncMock()
    desktop.observe = AsyncMock(
        side_effect=[page, pending, dict(pending, jpeg="Ag==")]
        + ([painted] if resumes else [pending] * 3),
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    plans = iter(["click #1\n", 'done "read"\n'])

    async def stream(_):
        yield next(plans)

    job = SimpleNamespace(
        version=1,
        request="read",
        decision=SimpleNamespace(goal="read"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    desktop.execute_step.assert_awaited_once()
    assert desktop.wait.await_count == (2 if resumes else 4)
    assert desktop.report_plan.call_args.kwargs["phase"] == (
        "model_done" if resumes else "blocked"
    )


async def test_timed_arrows_only_continue_through_a_local_update(visual):
    import base64
    import io

    from PIL import Image

    def view(box):
        image = Image.new("L", (128, 80), 255)
        image.paste(0, box)
        out = io.BytesIO()
        image.save(out, format="PNG")
        return dict(
            controls=[
                dict(ref=1, role="AXButton", label="Stop", actions=["click"]),
            ],
            jpeg=base64.b64encode(out.getvalue()),
            change=True,
        )

    old, new = view((40, 30, 50, 40)), view((60, 30, 70, 40))
    _, second, third = visual.LineParser(old, timed=True).feed(
        "press left\npress up\npress down\n",
    )
    assert visual._same_navigation(old, new, second)
    assert not visual._same_navigation(old, new, third)
    assert visual._same_navigation(new, view((70, 30, 80, 40)), third, old)
    # Each step is small, but together they cross the whole window.
    start = view((0, 10, 10, 20))
    middle = view((40, 30, 50, 40))
    end = view((80, 50, 90, 60))
    assert visual._same_navigation(start, middle, second)
    assert visual._same_navigation(middle, end, second)
    assert not visual._same_navigation(middle, end, third, start)
    assert not visual._same_navigation(old, dict(new, controls=[]), second)
    assert not visual._same_navigation(
        old,
        dict(new, controls=[], change=False),
    )
    assert not visual._same_navigation(old, view((0, 0, 80, 60)), second)
    # Same controls, same sequence, different canvas contents.
    history = []
    for i in range(3):
        for key in (second, third):
            frame = dict(view((40 + i, 30, 50, 40)), change=False)
            assert not visual._cycling(history, frame, key, timed=True)
    assert any(
        visual._cycling(history, frame, key, timed=True)
        for key in (second, third) * 3
    )

    keys = visual.LineParser(old, timed=True, navigation_only=True)
    assert next(keys.feed("press right\n")).navigation
    assert not list(keys.feed("down "))
    assert next(keys.feed("\n")).args == {"key": "down"}
    with pytest.raises(visual.InvalidCommand):
        next(keys.feed("left then right\n"))
    with pytest.raises(visual.InvalidCommand):
        next(visual.LineParser(old).feed("left\n"))
    with pytest.raises(visual.InvalidCommand):
        next(keys.feed("press return\n"))


async def test_longer_predictions_require_one_advancing_arrow_batch(visual):
    job = SimpleNamespace(request="浏览幻灯片三分钟")
    assert visual._duration(job.request) == 180
    assert visual._duration("从十秒改为三分钟") == 0
    sent = dict(turn=2, args={"key": "right"}, dispatch="sent")

    def extended(first=sent, change=True):
        messages = visual._navigation_messages(
            job,
            dict(jpeg="AA==", change=change),
            [first, sent, sent, sent],
            100,
            fast=True,
        )
        return "SIX" in messages[0].content[0].text

    assert extended()
    assert not extended(change=False)
    assert not extended(dict(sent, turn=1))
    assert not extended(dict(sent, dispatch="none"))


async def test_timed_key_stream_stops_at_line_budget(visual):
    async def stream(_):
        yield "begin\n" + "press right\n" * visual.MAX_LINES

    queue = asyncio.Queue()
    await visual.VisualPlanner(stream)._produce(
        queue,
        visual.LineParser({}, timed=True),
        [],
        1,
        1,
    )
    assert [queue.get_nowait().verb for _ in range(queue.qsize())] == [
        "begin",
        *(["press"] * (visual.MAX_LINES - 1)),
    ]


async def test_navigation_model_yields_to_primary_on_rejected_action(visual):
    from unittest.mock import AsyncMock, Mock

    desktop = Mock()
    desktop.observe = AsyncMock(
        side_effect=[
            dict(title="Slides", jpeg=image)
            for image in (
                "AA==",
                "AQ==",
                "Ag==",
                "Aw==",
            )
        ],
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    seen = []

    async def primary(messages):
        seen.append(("primary", desktop.observe.await_count))
        yield 'say "stop"\n' if len(seen) > 1 else "begin\npress right\n"

    async def navigate(messages):
        seen.append(("navigation", desktop.observe.await_count))
        recent = json.loads(messages[-1].content[0].text)["recent_keys"]
        yield "press down\n" if len(recent) == 1 else "press pageup\n"

    job = SimpleNamespace(
        version=1,
        request="浏览幻灯片20秒",
        decision=SimpleNamespace(goal="slides"),
    )
    await visual.VisualPlanner(
        primary,
        navigation=visual.VisualPlanner(navigate),
    ).run(job, desktop)
    assert seen == [
        ("primary", 1),
        ("navigation", 2),
        ("navigation", 3),
        ("primary", 4),
    ]
    assert [
        c.args[-1].args["key"] for c in desktop.execute_step.await_args_list
    ] == [
        "right",
        "down",
    ]


async def test_timed_navigation_replans_once_per_stalled_screen(visual):
    from unittest.mock import AsyncMock, Mock

    a, b = (
        dict(title="Slides", jpeg=jpeg, change=False)
        for jpeg in ("AA==", "AQ==")
    )
    desktop = Mock()
    desktop.observe = AsyncMock(side_effect=[a, a, a, b, b, b])
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    commands = iter(
        [
            "begin\npress right\npress right",
            "press left\npress right\npress right",
            "press right",
        ],
    )

    async def stream(_):
        yield next(commands) + "\n"

    job = SimpleNamespace(
        version=1,
        request="浏览幻灯片20秒",
        decision=SimpleNamespace(goal="slides"),
    )
    with pytest.raises(visual.NativeError, match="no_progress_terminal"):
        await visual.VisualPlanner(stream).run(job, desktop)
    assert [
        c.args[-1].args["key"] for c in desktop.execute_step.await_args_list
    ] == ["right", "left", "right"]


@pytest.mark.parametrize("external", [False, True])
async def test_external_clock_can_wait_for_a_new_scene_after_a_blocked_click(
    visual,
    external,
):
    from unittest.mock import AsyncMock, Mock

    old = dict(
        app="Safari",
        title="Trial",
        jpeg="AA==",
        width=100,
        height=100,
        history_cursor=((0, "grant"), 0),
    )
    new = dict(old, jpeg="AQ==")
    desktop = Mock()
    desktop.observe = AsyncMock(
        side_effect=[old, new, dict(new, history_cursor=None)],
    )
    desktop.watch_frames = AsyncMock(return_value=(new["jpeg"], False))
    desktop.execute_step = AsyncMock(
        side_effect=[
            dict(
                dispatch="none",
                effect="not_applicable",
                error="no_progress_terminal",
            ),
            dict(dispatch="sent", effect="verified", error=None),
        ],
    )
    commands = iter(
        ["click 10 20\n", "click 50 60\n", 'done "Next scene handled."\n'],
    )

    async def stream(_):
        yield next(commands)

    job = SimpleNamespace(
        version=0,
        request="Respond to each new scene",
        decision=SimpleNamespace(goal="Handle the trial"),
    )
    run = visual.VisualPlanner(
        stream,
        external_timeout_s=5 if external else None,
    ).run(job, desktop)
    if external:
        await run
        assert [
            c.args[-1].args for c in desktop.execute_step.await_args_list
        ] == [{"x": 10, "y": 20}, {"x": 50, "y": 60}]
        desktop.watch_frames.assert_awaited_once()
    else:
        with pytest.raises(visual.NativeError, match="no_progress_terminal"):
            await run
        desktop.execute_step.assert_awaited_once()
        desktop.watch_frames.assert_not_awaited()


@pytest.mark.parametrize("exhaust", [False, True])
async def test_stalled_navigation_tries_only_remaining_proposed_keys(
    visual,
    exhaust,
):
    from unittest.mock import AsyncMock, Mock

    desktop = Mock()
    desktop.observe = AsyncMock(
        return_value=dict(title="Slides", jpeg="AA==", change=False),
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    commands = iter(
        [
            "begin\npress down",
            "press left\npress down\npress left\npress up",
            "press up\npress down",
            *(["press right\npress down"] if exhaust else []),
            "press left",
        ],
    )

    async def stream(messages):
        command = next(commands)
        if command == "press left":
            assert "unchanged_keys" in messages[-1].content[0].text
            assert (
                "All four arrow keys" in messages[-1].content[-1].text
            ) == exhaust
        yield command + "\n"

    job = SimpleNamespace(
        version=1,
        request="浏览幻灯片20秒",
        decision=SimpleNamespace(goal="slides"),
    )
    with pytest.raises(visual.NativeError, match="no_progress_terminal"):
        await visual.VisualPlanner(stream).run(job, desktop)
    assert [
        c.args[-1].args["key"] for c in desktop.execute_step.await_args_list
    ] == ["down", "left", "up"] + (["right"] if exhaust else [])


async def test_timed_replan_reuses_the_frame_that_stopped_prediction(visual):
    from unittest.mock import AsyncMock, Mock

    views = [
        dict(title="Slides", jpeg="AA==", change=True),
        dict(title="Slides", jpeg="AQ==", change=True),
        dict(title="Slides", jpeg="Ag==", change=True),
        dict(title="Slides", jpeg="Aw==", change=True),
        dict(title="Slides", jpeg="BA==", change=True),
        dict(title="Slides", jpeg="BQ==", change=True),
    ]
    desktop = Mock()
    desktop.observe = AsyncMock(side_effect=views)
    desktop.wait = AsyncMock()
    stale = dict(dispatch="none", effect="not_applicable", error="stale_frame")
    desktop.execute_step = AsyncMock(
        side_effect=[
            dict(dispatch="sent", effect="unverified", error=None),
            stale,
            stale,
            dict(dispatch="sent", effect="unverified", error=None),
            dict(dispatch="sent", effect="unverified", error=None),
        ],
    )

    async def stream(messages):
        if not desktop.execute_step.await_count:
            yield "begin\npress right\npress left\n"
        elif desktop.execute_step.await_count < 3:
            data = json.loads(messages[-1].content[0].text)
            assert data["recent_keys"] == ["right"]
            yield (
                "press down\n"
                if desktop.execute_step.await_count == 1
                else "press up\n"
            )
        elif desktop.execute_step.await_count == 3:
            assert "recent_keys" not in messages[-1].content[0].text
            desktop.wait.assert_not_awaited()
            yield "press left\n"
        elif desktop.execute_step.await_count == 4:
            desktop.wait.assert_awaited_once_with(job, 200)
            yield "press down\n"
        else:
            assert [c.args[1] for c in desktop.wait.await_args_list] == [
                200,
                198,
            ]
            yield 'say "blocked"\n'

    job = SimpleNamespace(
        version=1,
        request="浏览幻灯片20秒",
        decision=SimpleNamespace(goal="slides"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    assert desktop.observe.await_count == 6
    assert [
        call.args[-1].args["key"]
        for call in desktop.execute_step.await_args_list
    ] == [
        "right",
        "down",
        "up",
        "left",
        "down",
    ]
    assert desktop.report_plan.call_args.kwargs["message"] == "blocked"


@pytest.mark.parametrize("timed", [True, False])
async def test_only_active_navigation_can_outgrow_setup_budget(
    visual,
    monkeypatch,
    timed,
):
    from unittest.mock import AsyncMock, Mock

    monkeypatch.setattr(visual, "MAX_WRITES", 3)
    monkeypatch.setattr(visual, "MAX_TURNS", 4)
    desktop = Mock()
    desktop.observe = AsyncMock(
        side_effect=[dict(title="Slides", jpeg=f"0{i}==") for i in range(7)],
    )
    desktop.execute_step = AsyncMock(
        return_value=dict(dispatch="sent", effect="unverified", error=None),
    )
    monkeypatch.setattr(
        visual,
        "monotonic",
        lambda: desktop.execute_step.await_count,
    )

    async def stream(_):
        n = desktop.execute_step.await_count
        if not n and timed:
            yield "begin\n"
        yield 'done "finished"\n' if n == 5 else "press right\n"

    job = SimpleNamespace(
        version=1,
        request="浏览幻灯片4秒",
        decision=SimpleNamespace(goal="slides"),
    )
    run = visual.VisualPlanner(stream).run(job, desktop)
    if timed:
        await run
        assert desktop.execute_step.await_count == 5
    else:
        with pytest.raises(visual.NativeError, match="planner_action_limit"):
            await run
        assert desktop.execute_step.await_count == 3


@pytest.mark.parametrize(
    "late, left_ms",
    [("press right", 0), ('say "nearly over"', 0), ("press left", 30)],
)
async def test_activity_excludes_setup_and_drops_late_keys(
    visual,
    monkeypatch,
    late,
    left_ms,
):
    from unittest.mock import AsyncMock, Mock

    clock = [0]
    monkeypatch.setattr(visual, "monotonic", lambda: clock[0])
    sent = []
    plans = iter(
        [
            "press cmd+l\n",
            "Invalid output\n",
            "begin\npress up\n",
            "Invalid output\n",
            "begin\npress pagedown\npress down\n" + late + "\n",
            'done "finished"\n',
        ],
    )

    async def stream(messages):
        plan = next(plans)
        if plan.startswith("done"):
            assert "Time is up" in messages[-1].content[-1].text
        yield plan

    async def execute(_, view, step):
        if step.args["key"] == "up":
            return dict(
                dispatch="none",
                effect="not_applicable",
                error="stale_frame",
            )
        sent.append(step.args["key"])
        clock[0] += 10 if len(sent) == 1 else 1 - left_ms / 1000
        return dict(
            dispatch="sent",
            effect="unverified",
            error=None,
            elapsed_ms=220,
        )

    async def wait(_, ms):
        assert left_ms <= ms <= left_ms + 1
        clock[0] += ms / 1000

    desktop = Mock()
    desktop.wait = wait
    desktop.observe = AsyncMock(
        return_value={"title": "Slides", "jpeg": "AA=="},
    )
    desktop.execute_step = execute
    request = "浏览幻灯片1秒"
    job = SimpleNamespace(
        version=1,
        request=request,
        decision=SimpleNamespace(goal=request),
    )
    await visual.VisualPlanner(stream, trace=Mock()).run(job, desktop)
    assert sent == ["cmd+l", "pagedown", "down"]
    desktop.observe.assert_awaited_with(job, pixels_only=True)
    assert desktop.report_plan.call_args.kwargs["phase"] == "model_done"
    assert not visual._same_navigation({}, {"focus_role": "AXTextField"})
    with pytest.raises(ValueError):
        visual.LineParser({}).parse("begin")


async def test_timed_report_keeps_result_before_dismissing_it(
    visual,
    monkeypatch,
):
    from unittest.mock import AsyncMock, Mock

    sent = []
    monkeypatch.setattr(visual, "monotonic", lambda: len(sent))
    desktop = Mock()
    views = [
        {"jpeg": "AA==", "controls": [{"ref": 1, "actions": ["click"]}]},
        {"jpeg": "AQ==", "controls": [{"ref": 1, "actions": ["click"]}]},
        {"jpeg": "Ag=="},
        {"jpeg": "Aw==", "controls": [{"ref": 1, "actions": ["click"]}]},
        {"jpeg": "BA=="},
    ]

    desktop.wait = AsyncMock()

    async def observe(_):
        if len(sent) == 1 and not desktop.wait.await_count:
            # During the overlay transition no result action is clickable yet.
            return dict(
                jpeg="BQ==",
                change=True,
                controls=[{"ref": 1}, {"ref": 2}],
            )
        return views[len(sent)]

    async def execute(_, view, step):
        sent.append(step.verb)
        return dict(dispatch="sent", effect="verified", error=None)

    reports = []

    async def stream(messages):
        if len(sent) == 4:
            reports.extend(
                b.text if hasattr(b, "text") else b.source.data
                for b in messages[-1].content[1:]
            )
        yield [
            "begin\npress down",
            "click #1",
            "press left",
            "click #1",
            'done "finished"',
        ][len(sent)] + "\n"

    desktop.observe = observe
    desktop.execute_step = execute
    job = SimpleNamespace(
        version=1,
        request="浏览3秒",
        decision=SimpleNamespace(goal="浏览"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    desktop.wait.assert_awaited_once_with(job, 180)
    assert reports == [
        "CURRENT",
        "BA==",
        "EARLIER (oldest first)",
        "AQ==",
        "Aw==",
    ]


async def test_model_and_parser_share_coordinates_and_verbs(visual):
    rect = [400, 100, 80, 20]
    view = {
        "width": 800,
        "height": 400,
        "controls": [
            {"ref": 1, "image_rect": rect, "actions": ["set_value", "scroll"]},
        ],
    }
    control = visual._model_view(view, True)["controls"]["#1"]
    assert control["verbs"] == ["set", "show"]
    assert control["image_rect"] == [500, 250, 100, 50]
    step = visual.LineParser(view, normalized=True).parse("click 500,250")
    assert step.args == {"x": 400, "y": 100}
    assert view["controls"][0]["image_rect"] == rect
    assert visual.LineParser(view).parse("wait 2000").args == {"ms": 2000}
    with pytest.raises(visual.InvalidCommand):
        visual.LineParser(view).parse(f"wait {visual.MAX_WAIT_MS + 1}")


async def test_commands_reflect_available_targets(visual):
    field = {"role": "AXTextField", "actions": ["type", "set_value"]}
    slider = {"role": "AXSlider", "actions": ["set_value"]}
    view = {"controls": [dict(field, ref=7), dict(slider, ref=3)]}

    def commands():
        return visual.command_help(
            visual._model_view(view, False),
            labels=False,
        )

    help_text = commands()
    assert 'type #7 "text"' in help_text and "set #3 NUMBER" in help_text
    assert 'set #3 "' not in help_text and 'click "' not in help_text
    view["controls"].append(dict(field, ref=9))
    assert 'type #N "text"' in commands()


async def test_direct_setting_requires_one_matching_menu(visual):
    rect = [10, 10, 30, 30]
    button = dict(role="AXButton", label="更改布局", image_rect=rect)
    menu = dict(
        role="AXMenuButton",
        ref=7,
        actions=["select"],
        image_rect=rect,
        intersects_window=True,
    )
    view = dict(app="阅读器", controls=[button, menu])
    choose = visual._direct_setting
    text = "打开阅读器，切换到紧凑阅读器布局，然后检查目录"
    assert choose(text, view) == 'select #7 "紧凑"\n'
    assert choose(text, dict(view, app="编辑器")) is None
    assert choose(text + "，不对，取消", view) is None
    assert choose("如何切换到紧凑布局", view) is None
    assert choose("切换到深色主题", view) is None
    assert choose(text, dict(view, controls=[menu])) is None
    assert (
        choose(text, dict(view, controls=[button, menu, dict(menu, ref=8)]))
        is None
    )
    view["controls"] = [dict(menu, label="View")]
    assert choose("Switch to Outline view", view) == 'select #7 "Outline"\n'


@pytest.mark.parametrize("state", ["open", "closed", "changed"])
async def test_menu_choice_recovers_only_an_unsent_click(visual, state):
    from unittest.mock import AsyncMock, Mock

    button = dict(role="AXMenuButton", ref=1, actions=["select", "click"])
    item = dict(button, role="AXMenuItem", ref=2, label="Compact view")
    menu = dict(surface="menu", controls=[item], title="Expanded")
    desktop = Mock()
    desktop.wait = AsyncMock()
    origin = dict(controls=[button], title="Expanded", jpeg="YQ==")
    closed = state != "open"
    restored = dict(origin, jpeg="Yw==") if state == "changed" else origin
    desktop.observe = AsyncMock(
        side_effect=[
            origin,
            menu,
            *(
                [dict(origin, jpeg="Yg==", change=True), restored]
                if closed
                else []
            ),
            dict(title="Compact", change=True, controls=[item]),
            dict(title="Compact", controls=[]),
        ],
    )
    desktop.execute_step = AsyncMock(
        side_effect=[
            dict(
                dispatch="sent",
                effect="unverified",
                error="menu_option_not_found",
            ),
            *(
                [
                    dict(
                        dispatch="none",
                        effect="not_applicable",
                        error="stale_frame",
                    ),
                ]
                if closed
                else []
            ),
            dict(dispatch="sent", effect="verified", error=None),
        ],
    )
    commands = ['select #1 "Compact"', 'click "Compact view"']
    if state == "changed":
        commands.append('select #1 "Compact view"')
    commands.append('done "ok"')
    prompts = []

    async def stream(messages):
        command = commands.pop(0)
        prompts.append(messages[-1].content)
        if command.startswith("done"):
            assert desktop.observe.await_count == 4 + 2 * closed
        yield command + "\n"

    job = SimpleNamespace(
        version=1,
        request="Use Compact view",
        decision=SimpleNamespace(goal="compact"),
    )
    await visual.VisualPlanner(stream).run(job, desktop)
    if state == "changed":
        context = json.loads(prompts[2][0].text)
        assert (
            context["CURRENT_VIEW"]["menu_retry"] == 'select #1 "Compact view"'
        )
    expected = [{"ref": 1, "option": "Compact"}, {"ref": 2}]
    if closed:
        expected.append({"ref": 1, "option": "Compact view"})
    assert [
        call.args[2].args for call in desktop.execute_step.await_args_list
    ] == expected
    with pytest.raises(visual.InvalidCommand):
        visual.LineParser(menu).parse('select #2 "Compact"')


async def test_compact_buttons_preserve_distinct_targets_and_state(visual):
    button = {
        "role": "AXButton",
        "actions": ["click"],
        "label": "Add",
        "intersects_window": True,
        "image_rect": [10, 20, 30, 40],
    }
    view = {
        "controls": [
            dict(button, ref=1, label="1,000"),
            dict(button, ref=2),
            dict(button, ref=3, image_rect=[110, 20, 30, 40]),
        ],
    }
    model = visual._model_view(view, False)
    assert model["click_buttons"] == {"#1": "1,000"}
    assert (
        model["controls"]["#2"]["image_rect"]
        != model["controls"]["#3"]["image_rect"]
    )
    parse = visual.LineParser(view).parse
    assert parse('click "1,000"') == parse("click #1")
    web = {"controls": [dict(button, ref=4, actions=["click", "scroll"])]}
    assert visual.LineParser(web).parse('click "Add"').args == {"ref": 4}
    assert visual._model_view(web, False)["controls"]["#4"]["verbs"] == [
        "click",
        "show",
    ]
    with pytest.raises(ValueError):
        parse('click "Add"')
    item = dict(
        ref=4,
        role="AXMenuItem",
        actions=["click", "select"],
        label="Export",
    )
    menu = {"surface": "menu", "controls": [item]}
    assert visual.LineParser(menu).parse('click "Export"').args == {"ref": 4}
    assert visual._model_view(menu, False)["controls"]["#4"]["verbs"] == [
        "click",
        "select",
    ]
    assert visual._readouts(view)["#1"] == "1,000"
    grid = [
        dict(
            button,
            ref=i + 10,
            label=str(i),
            image_rect=[i % 3, i // 3, 1, 1],
        )
        for i in reversed(range(9))
    ]
    model = visual._model_view({"controls": grid + view["controls"]}, False)
    assert model["button_rows"] == [list("012"), list("345"), list("678")]
    assert model["click_buttons"] == {"#1": "1,000"}

    # An invalid destination delivered later must not leave the source selected.
    async def stream(_):
        yield 'click "1"\n'
        await asyncio.sleep(0)
        assert queue.empty()
        yield 'click "missing"\n'

    parser = visual.LineParser({"controls": grid})
    queue = asyncio.Queue()
    await visual.VisualPlanner(stream)._produce(queue, parser, [], 1, 1)
    assert isinstance(queue.get_nowait(), visual.InvalidCommand)
    assert queue.empty()
    duplicate = {
        "controls": [*view["controls"], dict(button, ref=4, label="1,000")],
    }
    assert not visual._same_panel(view, duplicate, 1)


@pytest.mark.parametrize("request_text", ["Enter 07 and 35", "输入零七和三十五"])
async def test_keypad_compares_literal_digits_with_sent_keys(
    visual,
    request_text,
):
    view = {
        "controls": [
            dict(
                ref=i + 1,
                role="AXButton",
                label=str(i),
                actions=["click"],
                intersects_window=True,
            )
            for i in range(10)
        ],
    }
    job = SimpleNamespace(
        request=request_text,
        decision=SimpleNamespace(goal="Enter numbers"),
    )
    click = dict(action="click", args={}, dispatch="sent", turn=2)
    recent = [
        dict(click, label="7", turn=1),
        dict(click, label="3", dispatch="none"),
        dict(click, label="8"),
        dict(click, label="5"),
    ]
    blocks = visual._messages(job, view, recent, False, 1, None, None)[
        -1
    ].content
    assert json.loads(blocks[0].text)["KEYPAD"] == {
        "requested_digits": ["07", "35"],
        "last_keys_sent": ["8", "5"],
    }
    parser = visual.LineParser(view, request=request_text)
    assert not list(parser.feed("digits 0"))
    assert [step.args["ref"] for step in parser.feed("7\n")] == [1, 8]
    with pytest.raises(visual.InvalidCommand):
        next(parser.feed("digits 85\n"))
    parser.count = parser.line_limit - 1
    with pytest.raises(visual.InvalidCommand, match="planner_output_limit"):
        next(parser.feed("digits 35\n"))
    assert parser.count == parser.line_limit - 1


async def test_grid_addresses_require_unique_consistent_rows(visual):
    controls = [
        dict(
            ref=i + 1,
            role="AXButton",
            actions=["click"],
            intersects_window=True,
            image_rect=[i % 4, i // 4, 1, 1],
            label=("Reserved, " if i == 5 else "") + f"{col}{row}",
        )
        for i, (row, col) in enumerate(
            (row, col) for row in (12, 11, 10) for col in "ABCD"
        )
    ]
    view = {"controls": controls}
    assert visual._model_view(view, False)["cell_rows"][1]["B11"] == "Reserved"
    click = dict(
        turn=1,
        action="click",
        label="Reserved, A12",
        args={"ref": 1},
        dispatch="sent",
    )
    job = SimpleNamespace(
        request="move",
        decision=SimpleNamespace(goal="move"),
    )
    blocks = visual._messages(
        job,
        dict(view, jpeg="AQ=="),
        [click],
        False,
        1,
        None,
        "AA==",
    )[-1].content
    state = json.loads(blocks[0].text)
    assert len(blocks) == 3 and state["NONEMPTY_ADDRESSES"] == ["B11"]
    assert state["RECENT_RESULTS"] == [
        {"turn": 1, "click": "A12", "result": "sent"},
    ]
    parse = visual.LineParser(view).parse
    assert parse('click "B11"') == parse('click "Reserved, B11"')

    async def stream(_):
        yield 'click "B11"'
        assert queue.empty()
        yield ' "C10"\nclick "D10"\n'

    queue = asyncio.Queue()
    await visual.VisualPlanner(stream)._produce(
        queue,
        visual.LineParser(view),
        [],
        1,
        1,
    )
    assert [queue.get_nowait().args["ref"] for _ in range(2)] == [6, 11]
    assert queue.empty()
    assert [
        step.args["ref"]
        for step in visual.LineParser(view).feed(
            'click "Reserved, B11" "C10"\n',
        )
    ] == [6, 11]
    for args in (
        '"B11" "',
        '"B11" "X99"',
        '"B11" "Reserved, B11"',
        '"Stale, B11" "C10"',
        '"A11" "C10"',
    ):
        with pytest.raises(visual.InvalidCommand):
            next(visual.LineParser(view).feed(f"click {args}\n"))

    for extra in ("B11", "Other, B11", "A9"):
        controls[0]["label"] = extra
        assert "cell_rows" not in visual._model_view(view, False)
        if extra != "B11":
            with pytest.raises(visual.InvalidCommand):
                parse('click "B11"')


async def test_date_edits_require_a_date_control_and_fresh_view(visual):
    field = dict(
        ref=1,
        role="AXDateTimeArea",
        actions=["set_value"],
        value="2028-02-28T09:00:00",
    )
    view = {
        "controls": [
            field,
            dict(ref=2, role="AXSlider", actions=["set_value"]),
        ],
    }
    assert visual._model_view(view, False)["controls"]["#1"]["value"] == {
        "date": "2028-02-28",
        "time": "09:00",
    }
    assert field["value"] == "2028-02-28T09:00:00"
    field["image_rect"] = [10, 12, 100, 30]
    view["controls"].append(dict(field, ref=3, image_rect=[115, 14, 55, 28]))
    controls = visual._model_view(view, False)["controls"]
    assert controls["#1"]["format_hint"] == "YYYY-MM-DD"
    assert controls["#3"]["format_hint"] == "HH:MM"
    assert "format_hint" not in field
    parser = visual.LineParser(view)
    assert parser.parse('set #1 "2028-02-29"').barrier
    assert parser.parse('set #1 "13:30"').args["value"] == "13:30"
    for line in (
        'set #1 "2027-02-29"',
        'set #1 "2028-02-29T13:30:00"',
        'set #1 "24:00"',
        'set #2 "13:30"',
        "set #1 1",
    ):
        with pytest.raises(ValueError):
            parser.parse(line)


async def test_replacement_requires_a_fully_observed_editable_field(visual):
    field = {"role": "AXTextField", "actions": ["type", "set_value"]}
    view = {
        "controls": [dict(field, ref=1, replaceable=True), dict(field, ref=2)],
    }
    parse = visual.LineParser(view).parse
    assert parse('set #1 "new"').barrier
    assert visual._model_view(view, False)["controls"]["#2"]["verbs"] == [
        "type",
    ]
    with pytest.raises(ValueError):
        parse('set #2 "new"')

    async def stream(_):
        yield 'type #2 "new"\npress return\n'

    queue = asyncio.Queue()
    await visual.VisualPlanner(stream)._produce(
        queue,
        visual.LineParser(view),
        [],
        1,
        1,
    )
    assert queue.get_nowait().verb == "type" and queue.empty()


async def test_slider_extrema_use_observed_range(visual):
    view = {
        "width": 200,
        "height": 100,
        "controls": [
            {"ref": 7, "actions": ["set_value"], "min": 0.1, "max": 1.0},
            {"ref": 8, "actions": ["set_value"]},
        ],
    }
    parser = visual.LineParser(view)
    for token, expected in (("max", 1.0), ("min", 0.1), ("0.5", 0.5)):
        (step,) = parser.feed(f"set #7 {token}\n")
        assert step.args == {"ref": 7, "value": expected}

    for command, reason in (
        ("set #7 100", "planner_value_out_of_range"),
        ("set #8 max", "planner_control_bounds_unknown"),
        ("set #9 max", "planner_control_unavailable"),
    ):
        with pytest.raises(ValueError, match=reason):
            list(visual.LineParser(view).feed(command + "\n"))


async def test_invalid_brightness_command_replans_without_dispatch(visual):
    observed = 0
    writes = []
    view = {
        "width": 200,
        "height": 100,
        "controls": [
            {"ref": 7, "actions": ["set_value"], "min": 0, "max": 1},
        ],
    }

    async def stream(messages):
        if observed == 1:
            yield "set #7 100\n"
        elif observed == 2:
            assert "planner_value_out_of_range" in str(messages[-1].content)
            yield "set #7 max\n"
        else:
            yield 'done "已调到最高"\n'

    class Desktop:
        async def observe(self, _):
            nonlocal observed
            observed += 1
            return view

        async def execute_step(self, _, current, step):
            writes.append(step.args)
            return {"dispatch": "sent", "effect": "verified", "error": None}

        def report_plan(self, **_):
            pass

        def check_job(self, _):
            pass

    request = "将屏幕亮度调到最高"
    await visual.VisualPlanner(stream).run(
        SimpleNamespace(
            version=1,
            request=request,
            decision=SimpleNamespace(goal=request),
        ),
        Desktop(),
    )
    assert writes == [{"ref": 7, "value": 1}]


@pytest.mark.parametrize(
    "mode",
    ["foreground", "background", "single", "start"],
)
async def test_tracking_rechecks_only_unsent_points(visual, mode):
    import base64
    import io
    from unittest.mock import AsyncMock, Mock

    from PIL import Image

    background = mode != "foreground"
    single = mode == "single"

    def frame(*centers, scale=1):
        image = Image.new("L", (240, 100), 240)
        w, h = 11 * scale, 16 * scale
        for x in centers:
            image.paste(25, (x - w, 50 - h, x + w + scale, 50 + h + scale))
        output = io.BytesIO()
        image.save(output, "JPEG")
        return dict(
            width=240,
            height=100,
            jpeg=base64.b64encode(output.getvalue()).decode(),
            background=background,
            target_click=background,
            controls=[
                dict(
                    ref=1,
                    value="https://example.org/",
                    label="Smart Search Field",
                    role="AXTextField",
                    actions=["set_value", "confirm", "press_key"],
                    intersects_window=True,
                    replaceable=True,
                    image_rect=[10, 2, 200, 10],
                ),
            ],
        )

    desktop = Mock()
    frames = [frame(50), frame(135)]
    if mode == "background":
        tracker = visual.Tracker(frames[0], 50, 50)
        assert tracker.locate(frame(53)) is None
        assert tracker.locate(frame(66), recheck=True) is None
        assert tracker.locate(frame(66, 165)) is None
        assert tracker.locate(frame(66)) == {"x": 66, "y": 50}
        assert tracker.locate(frame(66)) is None
        preview = visual.Tracker(frame(50, scale=2), 50, 50)
        assert preview.locate_start(frame(150), frame(135)) is None
        assert preview.locate_start(frame(135, 195), frame(135)) is None
        assert preview.locate_start(frame(135), frame(135)) == {
            "x": 135,
            "y": 50,
        }
        assert preview.locate(frame(185)) == {"x": 185, "y": 50}
        edge = frame(220)
        adjust = visual.Tracker.visible_point
        assert adjust(frames[0], edge, 226, 50) == {"x": 216, "y": 50}
        assert adjust(edge, edge, 226, 50) is None
        assert adjust(frames[0], edge, 239, 50) is None
        clipped = frame(234)
        point = adjust(frames[0], clipped, 226, 50)
        assert point == {"x": 226, "y": 50}
        assert visual.Tracker(clipped, **point).patch is None
        assert adjust(clipped, clipped, 226, 50) is None
    history = []
    for n, x in enumerate((50, 52, 49)):
        view = dict(frames[0], controls=[dict(ref=n)], change=False)
        step = visual.LineParser(view, allow_follow=True).parse(
            f"follow {x} 50",
        )
        assert visual._cycling(history, view, step, moving=True) == (n == 2)
    assert not visual._cycling(history, frames[1], step, moving=True)
    sent = dict(dispatch="sent", effect="unverified", error=None)
    receipts = [] if single else [sent]
    if background:
        frames.insert(1 if single else 2, frame(51 if single else 136))
        receipts.append(
            dict(
                dispatch="none",
                effect="not_applicable",
                error="stale_frame",
            ),
        )
    if mode == "background":
        frames.insert(1, frame())  # Between disappearance and the next paint.
    desktop.observe = AsyncMock(side_effect=frames + [frame(50, 190)] * 3)
    desktop.execute_step = AsyncMock(side_effect=receipts + [sent])
    request = "依次点击四个移动的矩形"
    if mode == "start":
        request = "依次点击2个移动的矩形"
        desktop.wait = AsyncMock()
        result = frame(60)
        result["controls"].extend(
            dict(
                ref=i,
                role="AXStaticText",
                value=f"{i} kg",
                intersects_window=i == 2,
            )
            for i in (2, 3)
        )
        desktop.observe.side_effect = [
            frame(50),
            frame(51),
            frame(51),  # One stale paint after a dispatched click.
            dict(frame(135), change=True),  # The start screen disappears.
            frame(135),
            frame(185),
            result,
            result,
        ]
        interrupted = dict(sent, error="window_not_found", refresh=True)
        desktop.execute_step.side_effect = [
            receipts[-1],
            sent,
            interrupted,
            sent,
        ]
    assert visual.repeat_limit("不要" + request) == 0
    assert visual.repeat_limit("连续点击三十个移动的矩形") == 30
    assert visual.repeat_limit("连续点击一百三十个移动的矩形") == 0
    assert visual.repeat_limit("依次点击4个按钮") == 0
    assert visual.repeat_limit("连续点击移动的矩形，观察10秒") == 0
    job = SimpleNamespace(
        version=1,
        request=request,
        decision=SimpleNamespace(goal=request),
    )

    if mode == "background":

        async def waiting(_):
            yield "wait 250\n"

        idle = Mock(observe=AsyncMock(return_value=frame()), wait=AsyncMock())
        await visual.VisualPlanner(waiting).run(job, idle)
        assert idle.wait.await_count == 2
        assert idle.report_plan.call_args.kwargs["phase"] == "blocked"

    async def stream(messages):
        if desktop.execute_step.await_count:
            if background:
                assert "target X Y" not in messages[0].content[0].text
                assert "start X Y" not in messages[0].content[0].text
            if mode == "start":
                data = json.loads(messages[-1].content[0].text)
                assert data["visible_text"] == ["2 kg"]
                retry = data["recent"][-1].get("status") == "readout_mismatch"
                yield 'done "2 kg"\n' if retry else 'done "3 kg"\n'
                return
            yield 'say "Which rectangle?"\n'
        elif mode == "start":
            assert "start X Y" in messages[0].content[0].text
            yield "start 209 500\n"
        elif single:
            yield "target 209 500\n"
        else:
            yield "follow 209 500\n" if background else "follow 50 50\n"

    await visual.VisualPlanner(stream).run(job, desktop)
    steps = [call.args[-1] for call in desktop.execute_step.await_args_list]
    assert steps[0].args == {"x": 50, "y": 50}
    if mode == "start":
        assert desktop.report_plan.call_args.kwargs["message"] == "2 kg"
        desktop.wait.assert_awaited_once_with(job, 50)
        assert [s.verb for s in steps] == [
            "start",
            "start",
            "follow",
            "follow",
        ]
        assert [s.args["x"] for s in steps] == [50, 50, 135, 185]
        assert [s.barrier for s in steps] == [False, False, False, True]
        desktop.observe.side_effect = [frame(50), frame(50), frame(50)]
        desktop.execute_step.reset_mock()
        desktop.execute_step.side_effect = [interrupted]
        with pytest.raises(visual.NativeError, match="window_not_found"):
            await visual.VisualPlanner(stream).run(job, desktop)
        desktop.execute_step.assert_awaited_once()
    else:
        assert len(steps) == 2 + (mode == "background")
        assert abs(steps[1].args["x"] - (50 if single else 135)) <= 2
        assert steps[-1].args == steps[1].args
    assert {s.native for s in steps} == {
        "target_click" if background else "click",
    }
    assert (
        desktop.observe.await_args_list[1].kwargs["pixels_only"]
        is not background
    )
    parser = visual.LineParser(frame(50))
    if background:
        for line in ("click #1", "press cmd+l", "visit", "start 209 500"):
            with pytest.raises(ValueError):
                parser.parse(line)
        with pytest.raises(ValueError):
            list(parser.feed("click 50 50\n"))
        assert next(parser.feed("target 50 50\n")).verb == "target"
    else:
        assert next(parser.feed("click 50 50\n")).native == "click"
    with pytest.raises(ValueError):
        visual.LineParser({}).parse("target 50 50")
    with pytest.raises(ValueError):
        visual.LineParser(frame(50)).parse("follow 50 50")
