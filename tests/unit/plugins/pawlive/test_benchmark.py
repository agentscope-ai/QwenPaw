# -*- coding: utf-8 -*-
import asyncio
import json
from types import SimpleNamespace

import pytest

from scripts.verify.pawlive_arena import arena_grade
from scripts.verify.pawlive_benchmark import Benchmark, Trial, run_benchmark


def test_arena_accepts_zero_but_rejects_partial_and_invalid_rounds():
    cups = {
        "game": "A1-cups",
        "player": {"type": "agent"},
        "mode": "ladder",
        "seedBase": "A1-official-v1",
        "rounds": [{"outcome": "timeout"}] * 10,
        "summary": {"score": 0},
    }
    foley = {
        "id": "foley",
        "role": "agent",
        "mode": "ladder",
        "seed": "live-01",
        "edition": "advanced",
        "lang": "en",
        "complete": True,
        "valid": 5,
        "rounds": [{}] * 5,
        "average": 80,
    }
    assert arena_grade("a1", cups, "en")["score"] == 0
    assert arena_grade("b3", foley, "en")["score"] == 80
    void = {**cups, "rounds": cups["rounds"][:9] + [{"outcome": "void"}]}
    assert arena_grade("a1", void, "en")["status"] == "invalid_report"
    assert arena_grade("b3", {**foley, "complete": False}, "en") == {
        "status": "invalid_report",
    }


@pytest.mark.asyncio
async def test_serial_runner_keeps_agent_and_benchmark_results_separate(
    tmp_path,
):
    calls = []

    class Fixture(Benchmark):
        cases = ("first", "second")
        metadata = {"benchmark": "fixture"}

        async def prepare(self, case):
            calls.append(("prepare", case))
            return Trial(
                case,
                [("safari", "trial")],
                asyncio.get_running_loop().create_future(),
            )

        async def score(self, trial, directory, deadline):
            calls.append(("score", trial.prompt))
            assert directory.is_dir()
            return (
                {"status": "scored", "score": 0}
                if trial.completion.done()
                else {"status": "no_score"}
            )

    async def record(client, args, directory, *, completion):
        calls.append(("record", args.task))
        directory.mkdir()
        assert args.window == [("safari", "trial")] and args.save_frames
        if args.task == "first":
            completion.set_result(None)
        return {"outcome": "model_done"}, {"session_ready_ms": 5}

    async def available(_client):
        return {"busy": False}

    args = SimpleNamespace(
        bench_case=None,
        bench_repeats=2,
        timeout=20,
        router={"model": "router"},
        planner={"model": "planner"},
        speed=1,
        foreground=True,
    )
    output = tmp_path / "fixture"
    code = await run_benchmark(
        Fixture(),
        None,
        args,
        output,
        record,
        available,
    )
    assert code == 1
    expected = [
        (phase, case)
        for case in ("first", "first", "second", "second")
        for phase in ("prepare", "record", "score")
    ]
    assert calls == expected
    report = json.loads((output / "benchmark.json").read_text())
    assert report["by_case"]["first"]["median_score"] == 0
    assert report["by_case"]["second"]["status_counts"] == {"no_score": 2}
