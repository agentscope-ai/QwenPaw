# -*- coding: utf-8 -*-
import asyncio
import base64
import json
from types import SimpleNamespace

import httpx
import pytest

from scripts.verify import pawlive_run as runner


def test_speech_updates_preserve_task_and_pace():
    task = "在 Safari 搜索 2048，然后打开结果。"
    chunks = list(runner.speech_updates(task))
    assert chunks[-1][1] == task
    assert all(
        b.startswith(a) and t2 > t1
        for (t1, a), (t2, b) in zip(chunks, chunks[1:])
    )
    assert all(not text.endswith(("20", "204")) for _, text in chunks)
    assert list(runner.speech_updates(task, 2))[-1][0] == chunks[-1][0] / 2


@pytest.mark.asyncio
async def test_available_waits_for_realtime_socket(monkeypatch):
    elapsed = 0

    async def sleep(delay):
        nonlocal elapsed
        elapsed += delay

    async def status(_):
        return httpx.Response(
            200,
            json={"busy": elapsed < 2},
            request=httpx.Request("GET", "http://localhost/status"),
        )

    monkeypatch.setattr(runner.asyncio, "sleep", sleep)
    assert await runner.available(SimpleNamespace(get=status)) == {
        "busy": False,
    }


@pytest.mark.parametrize("foreground", [False, True])
def test_benchmark_preserves_foreground_preference(monkeypatch, foreground):
    args = [
        "pawlive_run.py",
        "--benchmark",
        "skydive-arena",
        "--arena-dir",
        "/tmp/arena",
        "--router",
        "provider/quick",
        "--planner",
        "provider/vision",
    ]
    if foreground:
        args.append("--foreground")
    monkeypatch.setattr(runner.sys, "argv", args)
    assert runner.arguments().foreground is foreground


@pytest.mark.asyncio
async def test_benchmark_collects_late_score_after_agent_timeout(tmp_path):
    from scripts.verify.pawlive_arena import Page, SkydiveArena
    from scripts.verify.pawlive_benchmark import Trial, run_benchmark

    loop = asyncio.get_running_loop()
    page = Page("b1", "trial", "", loop.create_future(), loop.create_future())
    page.started = True
    arena = object.__new__(SkydiveArena)
    arena.language, arena.metadata, arena.page = "en", {}, page

    async def prepare(_case):
        return Trial("Play", [("Safari", "Trial")], page.report)

    arena.prepare = prepare
    time_limit = 360

    async def record(_, config, path, completion):
        assert config.timeout == time_limit
        path.mkdir()
        completion.set_result(
            {
                "kind": "report",
                "received_at": loop.time() + 389,
                "game_ms": 389000,
                "report": {
                    "id": "that",
                    "mode": "ladder",
                    "role": "agent",
                    "seed": "live-01",
                    "edition": "advanced",
                    "lang": "en",
                    "complete": True,
                    "rounds": [{}] * 5,
                    "valid": 5,
                    "average": 0,
                },
            },
        )
        return {"outcome": "timeout", "reason": "task_timeout"}, {}

    async def available(_):
        return {"busy": False}

    destination = tmp_path / "trial"
    args = SimpleNamespace(
        bench_case=["b1"],
        bench_repeats=1,
        timeout=time_limit,
        router={},
        planner={},
        speed=1,
        foreground=False,
    )
    assert (
        await run_benchmark(arena, None, args, destination, record, available)
        == 0
    )
    report = json.loads((destination / "benchmark.json").read_text())
    (row,) = report["results"]
    assert row["status"] == "scored" and row["score"] == 0
    assert row["agent_outcome"] == "timeout"
    assert row["game_ms"] == 389000


def test_earlier_completion_does_not_count():
    data = {
        "execution": {
            "version": 3,
            "planner": {"version": 2, "phase": "done"},
        },
        "routing": {
            "version": 3,
            "text_length": 20,
            "decision": {"route": "plan"},
        },
    }
    assert runner.outcome(data, 20) is None
    current = {"version": 3, "phase": "model_done"}
    metrics = runner.timings(
        [
            {"elapsed_ms": 0, "event": "ready", "data": {}},
            {"elapsed_ms": 40, "event": "input", "data": {"text": "x" * 20}},
            {"elapsed_ms": 50, "event": "execution", "data": data},
            {
                "elapsed_ms": 100,
                "event": "tick",
                "data": {
                    **data,
                    "execution": {"version": 3, "planner": current},
                },
            },
        ],
    )
    assert metrics["speech_end_to_planner_done_ms"] == 60
    assert metrics["ready_to_planner_done_ms"] == 100


def test_fixed_input_trial_finishes_if_router_waits_for_more_speech():
    route = {
        "version": 1,
        "text_length": 20,
        "decision": {"route": "listen", "until": "speech"},
    }
    data = {"routing": route, "execution": {"version": 1}}
    assert runner.outcome(data, 20) is None
    assert (
        runner.outcome(data, 20, fixed_input=True)["reason"]
        == "router_needs_more_input"
    )
    data["execution"]["planner"] = {"version": 1, "phase": "executing"}
    assert runner.outcome(data, 20, fixed_input=True) is None


def test_deadline_frame_excludes_late_receipts_and_other_tasks():
    def event(at, kind, **data):
        return {"elapsed_ms": at, "event": kind, "data": data}

    def write(at, action_id, kind="press_key"):
        receipt = dict(
            action_id=action_id,
            version=2,
            action={"type": kind},
            dispatch="sent",
        )
        plan = (
            dict(version=2, turn=1, activity_seconds=1)
            if kind == "press_key"
            else {}
        )
        return event(
            at,
            "execution",
            execution=dict(planner=plan, recent=[receipt]),
        )

    metrics = runner.timings(
        [
            event(0, "input", text="go"),
            write(10, 0, "fit_width"),
            write(100, 1),
            write(150, 1),
            event(160, "observation", version=1),
            event(170, "observation", version=2, prefetched=True),
            event(190, "observation", version=2),
            event(
                800,
                "execution",
                execution={
                    "planner": dict(version=2, turn=3, phase="planning"),
                },
            ),
            event(1050, "observation", version=2, file="before.jpg"),
            event(1099, "observation", version=1, file="stale.jpg"),
            write(1110, 2),
            event(1120, "instruction", version=2, turn=3, line=1),
            event(1120, "observation", version=2, file="after.jpg"),
        ],
    )
    assert metrics["receipts_after_deadline"] == 1
    assert metrics["planner_first_line_wait_ms"] == 320
    assert metrics["activity_first_line_wait_ms"] == 300
    assert runner.needs_reset({"outcome": "failed"}, metrics)
    assert not runner.needs_reset(
        {"reason": "page_load_timeout"},
        {"write_count": 3},
    )
    visit = [
        event(0, "input", text="visit https://example.org"),
        event(1, "instruction", verb="visit"),
        write(2, 1, "set_value"),
        event(3, "instruction", verb="set"),
        event(4, "instruction", verb="press", args={"key": "return"}),
    ]
    assert not runner.needs_reset({}, runner.timings(visit))
    visit.extend([event(5, "instruction", verb="click"), write(6, 2, "click")])
    assert runner.needs_reset({}, runner.timings(visit))
    assert metrics["activity_write_count"] == 1
    assert metrics["last_write_after_start_ms"] == 0
    assert metrics["activity_max_gap_ms"] == 1000
    assert metrics["speech_end_to_first_write_ms"] == 100
    assert metrics["median_receipt_to_observation_ms"] == 50
    assert metrics["last_frame_before_deadline"] == dict(
        file="before.jpg",
        ms_remaining=50,
    )

    blocked = write(320, 4)
    blocked["data"]["execution"]["recent"][0].update(
        dispatch="none",
        error="stale_frame",
    )
    batch = runner.timings(
        [
            event(0, "input", text="go"),
            write(100, 1),
            write(300, 2),
            blocked,
            blocked,
            write(1110, 5),
        ],
    )
    assert batch["activity_stale_before_dispatch"] == 1
    assert batch["median_batch_key_interval_ms"] == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "routing_mode, scored",
    [("three_routes", False), ("full", False), ("full", True)],
)
async def test_runner_streams_input_and_saves_final_frame(
    tmp_path,
    routing_mode,
    scored,
    capsys,
):
    options = (
        dict(
            foreground=True,
            refocus_once=True,
            background_fields=True,
            min_window_width=1280,
        )
        if routing_mode == "full"
        else {}
    )
    args = SimpleNamespace(
        task="输入 PawLive，完成后告诉我。",
        router={"provider_id": "a", "model": "router"},
        planner={"provider_id": "b", "model": "planner"},
        navigation_planner={"provider_id": "b", "model": "fast"},
        hedge_planner=True,
        window=[("fixture", "a")],
        routing_mode=routing_mode,
        speed=1000,
        timeout=2,
        consent_timeout=2,
        **options,
    )
    utterance = asyncio.Event()
    completion = asyncio.get_running_loop().create_future() if scored else None
    prefixes = []
    jpg = b"\xff\xd8fixture-image\xff\xd9"

    def sse(event, data):
        return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield sse(
                "ready",
                {"session_id": "case", "routing_mode": routing_mode},
            )
            await utterance.wait()
            routed = {
                "version": len(prefixes),
                "text_length": len(args.task),
                "calls": 1,
                "source_tick": 2,
            }
            yield sse("route", {"routing": {**routed, "phase": "running"}})
            if routing_mode == "three_routes":
                yield sse(
                    "route",
                    {
                        "execution": {"version": len(prefixes)},
                        "routing": {
                            **routed,
                            "phase": "ready",
                            "latency_ms": 120,
                            "decision": {
                                "route": "reply",
                                "text": "当前只支持本地动作",
                            },
                        },
                    },
                )
                return
            yield sse(
                "route",
                {
                    "routing": {
                        **routed,
                        "phase": "ready",
                        "latency_ms": 120,
                        "decision": {"route": "plan", "goal": "输入 PawLive"},
                    },
                    "execution": {"version": len(prefixes)},
                },
            )
            yield sse("planner_hedge", {"turn": 1})
            yield sse("planner_winner", {"turn": 1, "duplicate": True})
            yield sse(
                "instruction_rejected",
                {
                    "turn": 1,
                    "line": 1,
                    "reason": "planner_invalid_command",
                    "text": "\x1b[2J",
                },
            )
            yield sse(
                "instruction",
                {
                    "turn": 2,
                    "line": 1,
                    "verb": "type",
                    "args": {"text": "PawLive"},
                },
            )
            yield sse("observation_error", {"reason": "stale_frame"})
            receipt = {
                "action_id": 2,
                "action": {"type": "type_text"},
                "dispatch": "sent",
                "effect": "verified",
                "elapsed_ms": 17,
            }
            progress = {"version": len(prefixes), "phase": "executing"}
            for _ in range(2):
                yield sse(
                    "execution",
                    {
                        "execution": {
                            "version": len(prefixes),
                            "planner": progress,
                            "recent": [receipt],
                        },
                    },
                )
            if completion is not None:
                completion.set_result({"score": 0})
                await asyncio.Future()
            yield sse(
                "execution",
                {
                    "execution": {
                        "version": len(prefixes),
                        "planner": {**progress, "phase": "done"},
                    },
                    "routing": {**routed, "decision": {"route": "plan"}},
                },
            )

    frame = {
        "jpeg": base64.b64encode(jpg).decode(),
        "source": "window",
        "session_ms": 400,
        "after_last_action": True,
    }
    stopped = False

    def respond(request):
        nonlocal stopped
        path = request.url.path
        if path == "/live":
            requested = {
                **args.router,
                **options,
                "routing_mode": routing_mode,
                "record": True,
                "window_rules": [["fixture", "a"]],
            }
            if routing_mode == "full":
                requested["planner"] = args.planner
                requested["navigation_planner"] = args.navigation_planner
                requested["hedge_planner"] = True
            if scored:
                requested["external_timeout_s"] = args.timeout
            assert json.loads(request.content) == requested
            return httpx.Response(200, stream=Stream())
        if path.endswith("/transcript"):
            prefixes.append(json.loads(request.content)["text"])
            if prefixes[-1] == args.task:
                utterance.set()
            return httpx.Response(204)
        if path.endswith("/evidence"):
            return httpx.Response(200, json=frame)
        assert path.endswith("/stop")
        stopped = True
        return httpx.Response(200, json={"final_evidence": frame})

    log = runner.RunLog(tmp_path / "case", trace=True)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
        base_url="http://localhost",
    ) as client:
        outcome = await runner.run_case(
            client,
            args,
            log,
            completion=completion,
        )
    stats = log.finish(outcome)
    assert stopped and len(prefixes) > 1
    expected = "planner_done" if routing_mode == "full" else "reply"
    assert outcome["outcome"] == ("benchmark_done" if scored else expected)
    assert outcome["evidence"]["after_last_action"]
    assert (log.directory / "final.jpg").read_bytes() == jpg
    events = (log.directory / "events.jsonl").read_text()
    assert "opaque-a" not in events and frame["jpeg"] not in events
    case = json.loads(events.splitlines()[0])["data"]
    assert case["routing_mode"] == routing_mode
    assert case["planner"] == (
        args.planner if routing_mode == "full" else None
    )
    terminal = capsys.readouterr().err
    assert "[路由 #1 · F2] 请求中" in terminal and "120 ms" in terminal
    assert "opaque-a" not in terminal and frame["jpeg"] not in terminal
    if routing_mode == "full":
        assert stats["hedge_requests"] == stats["hedge_wins"] == 1
        assert "采用补发请求" in terminal
        assert stats["observation_errors"] == {"stale_frame": 1}
        assert stats["writes_by_type"]["type_text"]["count"] == 1
        assert stats["stale_before_dispatch"] == 0
        assert '"route": "plan"' in terminal
        assert "已解析 type" in terminal and "已拒绝" in terminal
        assert "\x1b" not in terminal
        assert terminal.count("[动作回执 #2]") == 1
    else:
        assert '"route": "reply"' in terminal and "当前只支持本地动作" in terminal
        assert "[规划" not in terminal
