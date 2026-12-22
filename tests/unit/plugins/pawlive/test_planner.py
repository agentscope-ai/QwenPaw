# -*- coding: utf-8 -*-
"""Core contracts for streaming and versioned visual work."""

import asyncio
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.asyncio


@pytest.fixture
def visual(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    return importlib.import_module("pawlive.planner")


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
