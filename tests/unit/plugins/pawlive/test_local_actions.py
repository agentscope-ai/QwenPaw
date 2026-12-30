# -*- coding: utf-8 -*-
import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("gesture", ["steps", "path"])
async def test_plan_uses_one_stroke_or_releases_its_held_pointer(
    monkeypatch,
    gesture,
):
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import Job, LocalExecutor, Window
    from pawlive.client import NativeError
    from pawlive.instructions import Command
    from pawlive.routing import Plan

    native = []
    executor = LocalExecutor(None, lambda: None)
    executor._armed = True
    executor._current = Window("test-window", "Safari", "test", "visual")
    job = Job(0, 0, 4, Plan(route="plan", goal="drag"), "drag")

    async def request(_, method, **fields):
        assert method == "act_local" and fields["grant"] == "test-window"
        action = fields["action"]["type"]
        if action == "drag_path":
            assert fields["action"]["points"] == [(2, 3), (3, 5), (4, 3)]
        native.append((action, fields["frame"]))
        return {
            "receipt": {
                "effect": "unverified",
                "dispatch": "sent",
                "error": None,
            },
            "pointer_held": action in {"hold", "drag_to"},
        }

    async def run(job, desktop):
        if gesture == "path":
            frame = {"frame": "frame-1", "width": 80, "height": 60}
            command = Command(
                "drag",
                "drag_path",
                {"points": [(2, 3), (3, 5), (4, 3)]},
                1,
                True,
            )
            assert (await desktop.execute_step(job, frame, command))[
                "dispatch"
            ] == "sent"
            return
        for index, verb in enumerate(("hold", "drag_to"), 1):
            command = Command(verb, verb, {"x": index, "y": 3}, index, True)
            await desktop.execute_step(
                job,
                {"frame": f"frame-{index}"},
                command,
            )
        raise NativeError("planner_timeout")

    executor._request = request
    executor._planner = SimpleNamespace(run=run)
    async with AsyncExitStack() as clients:
        if gesture == "path":
            await executor._run_plan(job, clients)
        else:
            with pytest.raises(NativeError, match="planner_timeout"):
                await executor._run_plan(job, clients)
    assert (
        native
        == {
            "steps": [
                ("hold", "frame-1"),
                ("drag_to", "frame-2"),
                ("release", ""),
            ],
            "path": [("drag_path", "frame-1")],
        }[gesture]
    )


@pytest.mark.asyncio
async def test_preview_is_one_shot_and_cannot_cross_a_correction(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import LocalExecutor, Window

    reads = []
    ready = asyncio.Event()

    async def read(item, pixels_only=False):
        reads.append(item.version)
        ready.set()
        return {"frame": len(reads), "captured_us": 1}

    executor = LocalExecutor(None, lambda: None)
    executor._read_view = read
    executor._armed = True
    executor._current = Window("A", "A", "", "visual")
    worker = asyncio.create_task(executor.run())
    try:
        for correct in (False, True):
            ready.clear()
            executor.prefetch()
            await asyncio.wait_for(ready.wait(), 1)
            if correct:
                executor.invalidate()
            job = SimpleNamespace(version=executor.version)
            await executor.observe(job)
        await executor.observe(job)
        assert reads == [0, 0, 1, 1]
    finally:
        executor.stop()
        await worker


@pytest.mark.asyncio
async def test_resize_retries_only_observation_until_cancelled(monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import LocalExecutor, NativeError, Window

    executor = LocalExecutor(None, lambda: None)
    executor._armed = True
    executor._current = Window("A", "A", "", "visual")
    job = SimpleNamespace(version=executor.version)
    stale = NativeError("stale_frame")
    executor._read_view = AsyncMock(
        side_effect=[NativeError("window_not_found")]
        + [stale] * 3
        + [{"captured_us": 1, "frame": "fresh", "title": "New"}, stale],
    )
    wait = executor.wait
    executor.wait = AsyncMock()
    assert (await executor.observe(job))["frame"] == "fresh"
    assert executor.snapshot()["target"]["title"] == "New"
    assert executor._current.grant == "A"
    executor.wait = wait
    asyncio.get_running_loop().call_soon(executor.invalidate)
    with pytest.raises(NativeError, match="stale_action"):
        await executor.observe(job)
    assert executor._read_view.await_count == 6


@pytest.mark.asyncio
async def test_selection_history_and_cancellation(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import LocalExecutor
    from pawlive.client import NativeError
    from pawlive.routing import Local
    from pawlive.scheduler import Progress, Speech

    writes = []
    advances = []
    entered = asyncio.Event()
    disconnected = asyncio.Event()
    resolving = asyncio.Event()
    resume = asyncio.Event()
    pause_selection = False
    notify = asyncio.Event()
    available = {"A", "B"}
    bound = []
    multiple = False

    class Native:
        async def start(self):
            pass

        def advance_local(self, version):
            advances.append(version)

        async def close(self):
            pass

        async def request(self, method, **params):
            if method == "resolve_local":
                app = params["app"]
                if pause_selection:
                    resolving.set()
                    await resume.wait()
                candidates = [
                    {
                        "candidate": name,
                        "app": name,
                        "title": "",
                        "number": 1,
                        "grant": name if name in bound else None,
                    }
                    for name in (["B", app] if multiple else [app])
                    if name in available
                ]
                return {"candidates": candidates}
            if method == "bind_local":
                grant = params["candidate"]
                bound.append(grant)
                return {"grant": grant}
            if method == "use_local":
                if params["action"]["type"] == "check":
                    return {
                        "app": params["grant"],
                        "title": "",
                        "receipt": {
                            "dispatch": "none",
                            "effect": "verified",
                            "error": None,
                        },
                    }
                writes.append(params)
                entered.set()
                await disconnected.wait()
                raise NativeError("native_connection_lost")
            return {}

    executor = LocalExecutor(Native, notify.set)

    def request(action, **params):
        executor.invalidate()
        version = executor.version
        packet = SimpleNamespace(
            tick=version,
            speech=Speech(text="test"),
            progress=Progress(version),
            current=None,
        )
        local = Local.model_validate(
            {"route": "local", "action": {"type": action, **params}},
        )
        assert executor.offer(packet, local)
        assert not executor.offer(packet, local)
        return version

    async def until(predicate):
        async with asyncio.timeout(2):
            while True:
                notify.clear()
                result = predicate(executor.snapshot())
                if result:
                    return result
                await notify.wait()

    async def receipt(version, status):
        return await until(
            lambda snap: next(
                (
                    r
                    for r in snap["recent"]
                    if r["version"] == version and r["dispatch"] == status
                ),
                None,
            ),
        )

    async def select(name):
        return await receipt(request("switch_window", app=name), "none")

    worker = asyncio.create_task(executor.run())
    try:
        assert (await select("A"))["effect"] == "verified"
        pause_selection = True
        version = request("switch_window", app="B")
        await asyncio.wait_for(resolving.wait(), 2)
        executor.invalidate()
        pause_selection = False
        resume.set()
        assert (await receipt(version, "none"))["error"] == "stale_action"
        await select("B")
        back = request("previous_window")
        assert (await receipt(back, "none"))["target"]["app"] == "A"
        multiple = True
        assert (await select("A"))["target"]["app"] == "B"
        multiple = False
        assert (await select("A"))["target"]["app"] == "A"
        assert bound == ["A", "B"]
        back = request("previous_window")
        assert (await receipt(back, "none"))["target"]["app"] == "B"

        available.remove("B")
        failed = request("switch_window", app="B")
        assert (await receipt(failed, "none"))["error"] == "window_not_found"
        scroll = dict(direction="down", unit="step", count=1)
        missing = request("scroll", **scroll)
        assert (await receipt(missing, "none"))["error"] == "target_required"
        assert not writes

        reselect = request("switch_window", app="A")
        assert (await receipt(reselect, "none"))["effect"] == "verified"
        sent = request("scroll", **scroll)
        await asyncio.wait_for(entered.wait(), 2)
        queued = request("scroll", **scroll)
        executor.stop()
        disconnected.set()
        assert (await receipt(queued, "none"))["error"] == "stale_action"
        assert (await receipt(sent, "unknown"))[
            "error"
        ] == "native_connection_lost"
        assert len(writes) == 1 and advances[-1] > queued
    finally:
        executor.stop()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await executor.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    ["allowed", "forbidden", "duplicate", "replaced"],
)
async def test_new_window_requires_same_app_and_window_permission(
    monkeypatch,
    scenario,
):
    from unittest.mock import AsyncMock

    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import LocalExecutor, Window
    from pawlive.client import NativeError

    executor = LocalExecutor(
        None,
        lambda: None,
        window_rules=[
            ("Editor", "Original" if scenario == "forbidden" else ""),
        ],
    )
    original = Window("a", "Editor", "Original", "visual")
    executor._current = original
    executor._armed = True
    executor.wait = AsyncMock()
    sibling = {"app": "Editor", "bundle": "editor", "title": "Other"}
    before = [dict(sibling, grant="a", title="Original"), sibling]
    child = dict(sibling, candidate="new", title="Untitled")
    after = [child, before[0], dict(sibling, candidate="regenerated")]
    if scenario == "duplicate":
        child["title"] = sibling["title"]
    if scenario == "replaced":
        after[-1]["title"] = "Different"
    executor._windows = AsyncMock(side_effect=[before, after])
    executor._bind = AsyncMock(return_value="b")
    follow = executor._follow_new_window(None, original, before)
    if scenario == "allowed":
        await follow
        executor._bind.assert_awaited_once_with(None, child, scope="visual")
        assert executor._armed and executor._current.grant == "b"
        assert executor._previous == original
    else:
        with pytest.raises(NativeError, match="window_not_uniquely_allowed"):
            await follow
        assert not executor._armed
        executor._bind.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rules, expected",
    [(None, "a"), ([("safari", "B")], "b"), ([], None)],
)
async def test_auto_target_selection_respects_recorded_window_rules(
    monkeypatch,
    rules,
    expected,
):
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import LocalExecutor
    from pawlive.client import NativeError

    executor = LocalExecutor(None, None, window_rules=rules)
    candidates = [
        {
            "candidate": k,
            "app": "Safari",
            "title": k,
            "bundle": "com.apple.Safari",
        }
        for k in ("a", "b")
    ]
    if expected:
        assert executor._target_candidate(candidates)["candidate"] == expected
    else:
        with pytest.raises(NativeError, match="window_not_uniquely_allowed"):
            executor._target_candidate(candidates)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source",
    [
        "system",
        "catalog",
        "screenshot",
        "missing",
        "denied",
        "declined",
        "stale",
    ],
)
async def test_only_inferred_app_launch_waits_for_confirmation(
    monkeypatch,
    source,
):
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import LocalExecutor
    from pawlive.client import NativeError
    from pawlive.routing import Local
    from pawlive.scheduler import Frame, Progress, Speech

    notify = asyncio.Event()
    calls = []
    frame = Frame(3, 0, 1, (0, 0, 2, 2), 2, 2, b"desktop")
    candidate = {
        "candidate": "window-a",
        "app": "Calendar",
        "title": "Today",
        "number": 1,
    }
    installed = {
        "id": "app:/Calendar.app",
        "app": "Calendar",
        "bundle": "com.apple.iCal",
    }

    class Native:
        async def start(self):
            pass

        def advance_local(self, _):
            pass

        async def close(self):
            pass

        async def request(self, method, **params):
            calls.append((method, params.get("app")))
            if method == "resolve_local":
                return {"candidates": []}
            if method == "list_local_apps":
                return {"apps": [installed]}
            if method == "find_local_app":
                if source in {"system", "denied"} or params["app"] in {
                    installed["id"],
                    installed["bundle"],
                }:
                    return {"app": "Calendar"}
                raise NativeError("app_not_found")
            if method == "launch_local":
                return {
                    "receipt": {
                        "dispatch": "sent",
                        "effect": "verified",
                        "error": None,
                        "via": "launch",
                    },
                    "candidates": [candidate],
                }
            if method == "bind_local":
                assert params["candidate"] == candidate["candidate"]
                return {"grant": "allowed"}
            if method == "use_local":
                assert params["grant"] == "allowed"
                return {
                    "app": "Calendar",
                    "title": "Today",
                    "receipt": {"effect": "verified"},
                }
            assert method == "begin_local"
            return {}

    async def identify(app, screenshot):
        assert screenshot is frame
        calls.append(("screenshot", app))
        return "com.apple.iCal" if source == "screenshot" else None

    async def suggest(app, catalog):
        assert catalog == [installed]
        return (
            installed if source in {"catalog", "declined", "stale"} else None
        )

    executor = LocalExecutor(
        Native,
        notify.set,
        window_rules=[] if source == "denied" else None,
    )
    executor.find_app = identify
    executor.suggest_app = suggest

    async def wait_for(key, predicate):
        async with asyncio.timeout(2):
            while True:
                notify.clear()
                result = executor.snapshot()[key]
                if result and predicate(result):
                    return result
                await notify.wait()

    worker = asyncio.create_task(executor.run())
    try:
        executor.invalidate()
        task = "打开日历"
        packet = SimpleNamespace(
            tick=3,
            speech=Speech(text=task),
            progress=Progress(1),
            current=frame,
        )
        decision = Local.model_validate(
            {"route": "local", "action": {"type": "launch_app", "app": "日历"}},
        )
        assert executor.offer(packet, decision, task)
        if source in {"catalog", "screenshot", "declined", "stale"}:
            pending = await wait_for(
                "pending",
                lambda p: p["phase"] == "confirm_launch",
            )
            assert pending["proposed_app"] == "Calendar"
            assert not any(command == "launch_local" for command, _ in calls)
            if source == "stale":
                executor.invalidate()
                assert not executor.confirm_launch(pending["action_id"], True)
            else:
                assert executor.confirm_launch(
                    pending["action_id"],
                    source != "declined",
                )
        recent = await wait_for("recent", bool)
        assert recent[0]["elapsed_ms"] >= 0
        if source in {"system", "catalog", "screenshot"}:
            assert (
                recent[0]["window_selected"]
                and recent[0]["target"]["app"] == "Calendar"
            )
        else:
            assert (
                recent[0]["error"]
                == {
                    "missing": "app_not_found",
                    "denied": "app_not_allowed",
                    "declined": "app_launch_declined",
                    "stale": "stale_action",
                }[source]
            )
            assert not any(command == "launch_local" for command, _ in calls)
        expected = [
            ("begin_local", None),
            ("resolve_local", "日历"),
            ("find_local_app", "日历"),
        ]
        if source not in {"system", "denied"}:
            expected.append(("list_local_apps", None))
        if source in {"catalog", "declined", "stale"}:
            expected.append(("find_local_app", installed["id"]))
        if source in {"screenshot", "missing"}:
            expected.append(("screenshot", "日历"))
        if source == "screenshot":
            expected.append(("find_local_app", "com.apple.iCal"))
        assert calls[: len(expected)] == expected
    finally:
        executor.stop()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await executor.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed",
    [None, "title", "bundle", "delayed", "missing"],
)
async def test_launch_waits_for_allowed_title_and_rechecks_binding(
    monkeypatch,
    changed,
):
    from unittest.mock import AsyncMock

    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import LocalExecutor
    from pawlive.client import NativeError
    from pawlive.routing import LaunchApp

    executor = LocalExecutor(None, None, window_rules=[("Editor", "Notes")])
    action = executor._action(
        SimpleNamespace(version=executor.version),
        {},
        "visual",
    )
    opened = dict(
        app="Editor",
        bundle="test.editor",
        title="",
        candidate="temp",
    )
    ready = dict(opened, title="Notes", candidate="ready")
    if changed == "bundle":
        ready["bundle"] = "other.editor"
    delayed = changed in {"delayed", "missing"}
    executor.wait = AsyncMock()
    executor._request = AsyncMock(
        side_effect=[
            dict(candidates=[]),
            dict(app="Editor"),
            dict(
                candidates=[] if delayed else [opened],
                receipt=dict(dispatch="sent", error=None),
            ),
            *([dict(apps=[opened])] if delayed else []),
            *[dict(candidates=[])] * (5 if changed == "missing" else 1),
            dict(candidates=[ready]),
            dict(grant="selected"),
            dict(
                app="Editor",
                title="Other" if changed == "title" else "Notes",
            ),
        ],
    )
    request = LaunchApp(type="launch_app", app="Editor")
    errors = {
        "missing": "window_not_found",
        "bundle": "target_changed",
        "title": "window_not_uniquely_allowed",
    }
    if changed in errors:
        with pytest.raises(NativeError, match=errors[changed]):
            await executor._select(action, request)
        assert not executor._armed
    else:
        assert (await executor._select(action, request))["window_selected"]
    calls = executor._request.await_args_list
    assert sum(call.args[1] == "launch_local" for call in calls) == 1
    assert all(
        call.kwargs["app"] == "test.editor"
        for call in calls[3:]
        if call.args[1] == "resolve_local"
    )
    bound = [c.kwargs["candidate"] for c in calls if c.args[1] == "bind_local"]
    assert bound == ([] if changed in {"missing", "bundle"} else ["ready"])


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_missing_window_requires_same_grant_and_replan(
    monkeypatch,
    changed,
):
    from unittest.mock import AsyncMock, Mock

    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import (
        Job,
        LocalExecutor,
        NativeError,
        VisualPlanner,
        Window,
    )

    desktop = LocalExecutor(None, lambda: None)
    desktop._armed = desktop._connected = True
    desktop._current = Window("A", "App", "Slides", "visual")
    job = Job(0, 1, 1, SimpleNamespace(goal="slides"), "浏览幻灯片20秒")
    sent = {"receipt": dict(dispatch="sent", effect="verified", error=None)}
    frame = dict(title="Slides", captured_us=1, frame="a", jpeg="AA==")
    fresh = dict(frame, frame="c", jpeg="Ag==")
    if changed:
        fresh["title"] = "Other"
    request = AsyncMock(
        side_effect=[
            frame,
            sent,
            dict(frame, frame="b", jpeg="AQ=="),
            NativeError("window_not_found"),
            fresh,
            sent,
            dict(frame, frame="d"),
        ],
    )
    desktop._client = Mock(request=request)
    plans = iter(
        ["begin\npress right\npress down", "press left", 'say "stop"'],
    )

    async def stream(_):
        yield next(plans) + "\n"

    run = VisualPlanner(stream).run(job, desktop)
    if changed:
        with pytest.raises(NativeError, match="window_not_found"):
            await run
    else:
        await run
    assert all(call.kwargs["grant"] == "A" for call in request.await_args_list)
    assert [
        (c.kwargs["frame"], c.kwargs["action"]["key"])
        for c in request.await_args_list
        if c.args[0] == "act_local"
    ] == [("a", "right"), ("b", "down")] + ([] if changed else [("c", "left")])


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("surface", ["sheet", None])
async def test_refocus_once_never_replays_a_write(
    monkeypatch,
    changed,
    surface,
):
    from unittest.mock import AsyncMock, Mock

    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import Job, LocalExecutor, NativeError, Window

    executor = LocalExecutor(
        None,
        lambda: None,
        foreground=True,
        refocus_once=True,
    )
    executor._armed = executor._connected = True
    executor._current = Window("A", "App", "Draft", "visual")
    job = Job(0, 1, 1, None, "edit")
    view = dict(frame="before", surface=surface, controls=[dict(ref=2)])
    fresh = dict(view, frame="after", captured_us=1)
    if changed:
        fresh["controls"] = [dict(ref=2, value="other")]
    verb, native = ("set", "set_value") if surface else ("click", "click")
    step = SimpleNamespace(verb=verb, native=native, args={"ref": 2})
    lost = NativeError("focus_lost")
    sent = dict(dispatch="sent", effect="verified", error=None)
    request = AsyncMock(side_effect=[lost, {}, fresh, {"receipt": sent}, lost])
    executor._client = Mock(request=request)
    result = await executor.execute_step(job, view, step)
    if changed:
        assert result["error"] == "focus_lost"
    else:
        assert result["dispatch"] == "sent"
        second = await executor.execute_step(job, fresh, step)
        assert second["error"] == "focus_lost"
    calls = request.await_args_list
    assert all(c.kwargs["grant"] == "A" for c in calls)
    assert sum(c.args[0] == "use_local" for c in calls) == 1
    assert [c.kwargs["frame"] for c in calls if c.args[0] == "act_local"] == (
        ["before"] if changed else ["before", "after", "after"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        ([("Excel", "workbook 3")], ("excel", "workbook 3")),
        ([("Excel", "")], None),
        ([("Excel", "workbook 2"), ("Excel", "workbook 3")], None),
    ],
)
async def test_plan_can_default_to_only_one_explicitly_granted_window(
    monkeypatch,
    rules,
    expected,
):
    from unittest.mock import AsyncMock

    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import Job, LocalExecutor
    from pawlive.routing import Plan

    executor = LocalExecutor(None, lambda: None, window_rules=rules)
    executor._choose_visual = AsyncMock()
    executor._planner = SimpleNamespace(run=AsyncMock())
    job = Job(
        0,
        1,
        1,
        Plan(route="plan", goal="Fill the rows"),
        "Fill the rows",
    )
    await executor._run_plan(job, None)
    request = executor._choose_visual.await_args.args[-1]
    assert ((request.app, request.title) if request else None) == expected


@pytest.mark.asyncio
async def test_prepared_foreground_target_activates_once_before_planning(
    monkeypatch,
):
    from unittest.mock import AsyncMock, Mock

    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive.actions import LocalExecutor, Preview

    executor = LocalExecutor(None, lambda: None, foreground=True)
    executor._client = Mock(request=AsyncMock(return_value={}))
    executor._connected = True
    executor._armed = True
    executor._deferred_focus = "A"
    executor.invalidate()
    assert not executor._armed and executor._deferred_focus is None
    executor._armed = True
    executor._deferred_focus = "A"
    executor.invalidate(prepared=True)
    assert executor._armed
    job = SimpleNamespace(
        version=executor.version,
        target=SimpleNamespace(title="A"),
    )
    executor._current = SimpleNamespace(grant="A", alias="A")
    preview = Preview(job.version, "A")
    cached = await executor._read_view(preview)
    executor._preview = preview, asyncio.get_running_loop().time(), cached
    executor._client.request.return_value = {
        "captured_us": 1,
        "frame": "focused",
    }
    view = await executor.observe(job)
    for frame in (view["frame"], "next"):
        await executor._request(
            job,
            "act_local",
            grant="A",
            write=True,
            frame=frame,
            action={"type": "press_key", "key": "cmd+f"},
        )
    calls = executor._client.request.await_args_list
    assert [c.kwargs["frame"] for c in calls if c.args[0] == "act_local"] == [
        "focused",
        "next",
    ]
    assert [
        call.args[0] for call in executor._client.request.await_args_list
    ] == [
        "observe_local",
        "use_local",
        "observe_local",
        "act_local",
        "act_local",
    ]
