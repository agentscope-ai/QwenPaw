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


@pytest.mark.asyncio
@pytest.mark.parametrize("routing_mode", ["three_routes", "full"])
async def test_runner_streams_input_and_saves_final_frame(
    tmp_path,
    routing_mode,
    capsys,
):
    args = SimpleNamespace(
        task="输入 PawLive，完成后告诉我。",
        router={"provider_id": "a", "model": "router"},
        planner={"provider_id": "b", "model": "planner"},
        window=[("fixture", "a")],
        routing_mode=routing_mode,
        speed=1000,
        timeout=2,
        consent_timeout=2,
    )
    utterance = asyncio.Event()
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
                "routing_mode": routing_mode,
                "record": True,
                "window_rules": [["fixture", "a"]],
            }
            if routing_mode == "full":
                requested["planner"] = args.planner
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
        outcome = await runner.run_case(client, args, log)
    log.finish(outcome)
    assert stopped and len(prefixes) > 1
    assert outcome["outcome"] == (
        "planner_done" if routing_mode == "full" else "reply"
    )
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
        assert '"route": "plan"' in terminal
        assert "已解析 type" in terminal and "已拒绝" in terminal
        assert "\x1b" not in terminal
        assert terminal.count("[动作回执 #2]") == 1
    else:
        assert '"route": "reply"' in terminal and "当前只支持本地动作" in terminal
        assert "[规划" not in terminal
