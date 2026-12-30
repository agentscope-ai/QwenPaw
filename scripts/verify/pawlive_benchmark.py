# -*- coding: utf-8 -*-
"""Serial desktop trials with scoring independent of the agent."""

import argparse
import asyncio
import json
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from statistics import median

SCORE_GRACE_SECONDS = 60


@dataclass(frozen=True)
class Trial:
    prompt: str
    windows: list[tuple[str, str]]
    completion: asyncio.Future
    audio: asyncio.Queue | None = None
    window_history: bool = False


class Benchmark(ABC):
    cases: tuple[str, ...]
    metadata: dict

    @abstractmethod
    async def prepare(self, case: str) -> Trial:
        """Reset the environment and return the task and its independent signal."""

    @abstractmethod
    async def score(
        self,
        trial: Trial,
        directory: Path,
        deadline: float,
    ) -> dict:
        """Collect the trial's official result and preserve its evidence."""


def write_json(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


async def run_benchmark(benchmark, client, args, directory, record, available):
    results = []
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    for case in args.bench_case or benchmark.cases:
        for repeat in range(1, args.bench_repeats + 1):
            if (await available(client))["busy"]:
                raise RuntimeError("PawLive 已有会话，停止后再运行评测。")
            folder = directory / f"{case}-{repeat:02}"
            trial = await benchmark.prepare(case)
            config = argparse.Namespace(
                **{
                    **vars(args),
                    "task": trial.prompt,
                    "window": trial.windows,
                    "window_audio": trial.audio,
                    "window_history": trial.window_history,
                    "save_frames": True,
                },
            )
            loop = asyncio.get_running_loop()
            started = loop.time()
            result, metrics = await record(
                client,
                config,
                folder,
                completion=trial.completion,
            )
            if result["outcome"] == "cancelled":
                return 130
            agent_wall_ms = round((loop.time() - started) * 1000)
            ready_delay = (metrics.get("session_ready_ms") or 0) / 1000
            score_deadline = (
                started + ready_delay + args.timeout + SCORE_GRACE_SECONDS
            )
            judgement = await benchmark.score(trial, folder, score_deadline)
            row = {
                "case": case,
                "repeat": repeat,
                **judgement,
                "agent_outcome": result["outcome"],
                "agent_reason": result.get("reason"),
                "agent_wall_ms": agent_wall_ms,
                "trial_wall_ms": round((loop.time() - started) * 1000),
                "timings": metrics,
                "directory": folder.name,
            }
            results.append(row)
            write_json(folder / "benchmark.json", row)
            report = {
                **benchmark.metadata,
                "router": args.router,
                "planner": args.planner,
                "speed": args.speed,
                "foreground": args.foreground,
                "agent_timeout_s": args.timeout,
                "score_grace_s": SCORE_GRACE_SECONDS,
                "results": results,
                "by_case": summarize(results),
            }
            write_json(directory / "benchmark.json", report)
            print(
                f'{case} #{repeat} · {row["status"]} · {row.get("score")} · {folder}',
                flush=True,
            )
    return int(any(r["status"] != "scored" for r in results))


def summarize(results):
    totals = {}
    for case in dict.fromkeys(row["case"] for row in results):
        rows = [row for row in results if row["case"] == case]
        scores = [row["score"] for row in rows if row["status"] == "scored"]
        totals[case] = {
            "attempts": len(rows),
            "status_counts": dict(Counter(row["status"] for row in rows)),
            "median_score": median(scores) if scores else None,
        }
    return totals
