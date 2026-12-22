# -*- coding: utf-8 -*-
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest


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
