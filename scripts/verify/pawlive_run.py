#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Exercise the local PawLive desktop API without typing into the PawLive window."""

import argparse
import asyncio
import base64
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from time import monotonic

import httpx

TOKEN = re.compile(r"[A-Za-z0-9]+(?:[.'-][A-Za-z0-9]+)*|[^\s]")
PAUSE = {char: 0.17 for char in ",，、:："}
PAUSE.update({char: 0.32 for char in ".。!?！？;；"})
SUCCESS = {"verified_action", "planner_done", "reply"}


def speech_updates(text, speed=1.0):
    """Yield (time since speech began, cumulative transcript)."""
    elapsed = last = 0.0
    end = 0
    for part in TOKEN.finditer(text):
        word = part[0]
        elapsed += PAUSE.get(
            word,
            0.37 if word[0].isascii() and word[0].isalnum() else 0.24,
        )
        if elapsed - last >= 0.65 or word in PAUSE:
            last = elapsed
            end = part.end()
            yield elapsed / speed, text[:end]
    if end != len(text):
        yield elapsed / speed, text


def model_slot(value):
    provider, sep, model = value.partition("/")
    if not (provider and sep and model):
        raise argparse.ArgumentTypeError("模型格式为 provider/model")
    return {"provider_id": provider, "model": model}


def window_rule(value):
    app, _, title = value.partition("=")
    if not app.strip():
        raise argparse.ArgumentTypeError("窗口格式为 应用 或 应用=完整标题")
    return app.strip().casefold(), title.strip().casefold()


def outcome(body, text_length):
    routing = body.get("routing") or {}
    execution = body.get("execution") or {}
    version = execution.get("version")
    if (
        routing.get("text_length") != text_length
        or routing.get("version") != version
    ):
        return None
    if routing.get("phase") == "failed":
        return {"outcome": "failed", "reason": routing.get("error")}
    decision = routing.get("decision") or {}
    route = decision.get("route")
    if route == "reply":
        return {"outcome": "reply", "message": decision.get("text")}
    if route == "plan":
        plan = execution.get("planner") or {}
        phase = plan.get("phase")
        if plan.get("version") == version and phase in {
            "done",
            "model_done",
            "blocked",
            "cancelled",
        }:
            return {
                "outcome": {
                    "done": "planner_done",
                    "model_done": "model_done",
                    "blocked": "failed",
                    "cancelled": "cancelled",
                }[phase],
                "reason": plan.get("reason"),
                "message": plan.get("message"),
            }
    if route == "local":
        receipt = next(
            (
                item
                for item in execution.get("recent", ())
                if item["version"] == version
            ),
            None,
        )
        if receipt:
            return {
                "outcome": "failed"
                if receipt.get("error")
                else "verified_action"
                if receipt["effect"] == "verified"
                else "unverified",
                "reason": receipt.get("error"),
                "receipt": receipt,
            }
    return None


def trace_json(value):
    text = json.dumps(value, ensure_ascii=False)
    return re.sub(
        r"[\x7f-\x9f\u2028-\u202e\u2066-\u2069]",
        lambda m: f"\\u{ord(m[0]):04x}",
        text,
    )


class TerminalTrace:
    """Display model output separately from desktop execution receipts."""

    def __init__(self):
        self.plan = None
        self.receipts = set()
        self.confirmation_id = None

    def lines(self, name, data):
        if name == "route":
            route = data.get("routing") or {}
            if route.get("phase") == "idle":
                yield "路由", "已丢弃过时的结果"
            elif route:
                label = f"路由 #{route['calls']} · F{route['source_tick']}"
                if route["phase"] == "running":
                    yield label, f"请求中 · 输入 {route['text_length']} 字符"
                else:
                    output = route.get("decision") or route.get("error")
                    yield label, f"{route['latency_ms']} ms · {trace_json(output)}"
        elif name in {"instruction", "instruction_rejected"}:
            label = f"规划 · 第 {data['turn']} 轮第 {data['line']} 行"
            if name == "instruction":
                yield label, f"已解析 {data['verb']} {trace_json(data['args'])}"
            else:
                yield label, f"已拒绝 {trace_json(data['reason'])} · {trace_json(data['text'])}"
        elif name == "observation":
            target = {
                key: data[key]
                for key in ("app", "title", "frame")
                if key in data
            }
            yield "观察", f"{trace_json(target)} · {len(data.get('controls', ()))} 个 AX 控件"
        elif name == "app_lookup":
            yield "找应用", trace_json(data)
        elif name == "input":
            yield f"输入 #{data['part']}", trace_json(data["text"])
        elif name == "case":
            yield "模型", trace_json(
                {
                    key: data[key]
                    for key in ("routing_mode", "router", "planner")
                },
            )
        elif name == "error":
            yield "会话", trace_json(data.get("code"))

        if name in {"route", "execution", "stopped", "stop"}:
            execution = data.get("execution") or {}
            pending = execution.get("pending") or {}
            if (
                pending.get("phase") == "confirm_launch"
                and pending["action_id"] != self.confirmation_id
            ):
                self.confirmation_id = pending["action_id"]
                yield "候选应用", trace_json(pending["proposed_app"])
            plan = execution.get("planner")
            if plan and plan != self.plan:
                self.plan = plan
                yield "规划状态", trace_json(plan)
            for receipt in reversed(execution.get("recent", ())):
                action_id = receipt["action_id"]
                if action_id not in self.receipts:
                    self.receipts.add(action_id)
                    detail = {
                        key: receipt[key]
                        for key in (
                            "action",
                            "dispatch",
                            "effect",
                            "error",
                            "elapsed_ms",
                        )
                        if key in receipt
                    }
                    yield f"动作回执 #{action_id}", trace_json(detail)


class RunLog:
    def __init__(self, directory, *, trace=False):
        self.directory = directory
        self.start = monotonic()
        self.counts = {}
        self.trace = TerminalTrace() if trace else None
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.handle = (directory / "events.jsonl").open(
            "w",
            encoding="utf-8",
            buffering=1,
        )

    def event(self, name, data):
        self.counts[name] = self.counts.get(name, 0) + 1
        elapsed_ms = round((monotonic() - self.start) * 1000)
        self.handle.write(
            json.dumps(
                {
                    "at": datetime.now()
                    .astimezone()
                    .isoformat(timespec="milliseconds"),
                    "elapsed_ms": elapsed_ms,
                    "event": name,
                    "data": data,
                },
                ensure_ascii=False,
            )
            + "\n",
        )
        if self.trace:
            for label, message in self.trace.lines(name, data):
                print(
                    f"[+{elapsed_ms / 1000:.3f}s] [{label}] {message}",
                    file=sys.stderr,
                    flush=True,
                )

    def finish(self, result):
        result = {
            **result,
            "duration_ms": round((monotonic() - self.start) * 1000),
            "events": self.counts,
        }
        (self.directory / "summary.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self.handle.close()


async def events(response):
    event = "message"
    data = []
    async for line in response.aiter_lines():
        if not line:
            if data:
                yield event, json.loads("\n".join(data))
            event, data = "message", []
        elif line.startswith("event:"):
            event = line[6:].lstrip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        yield event, json.loads("\n".join(data))


async def feed(client, path, args, log):
    start = monotonic()
    for number, (offset, prefix) in enumerate(
        speech_updates(args.task, args.speed),
        1,
    ):
        await asyncio.sleep(max(0, start + offset - monotonic()))
        response = await client.post(
            path + "/transcript",
            json={"text": prefix},
        )
        response.raise_for_status()
        log.event(
            "input",
            {
                "part": number,
                "text": prefix,
                "scheduled_ms": round(offset * 1000),
            },
        )


async def fetch_evidence(client, path, cached):
    # A router-only action may finish between display frames.
    for attempt in range(5):
        try:
            reply = await client.get(path + "/evidence", timeout=2)
            if reply.is_success:
                cached = reply.json()
        except httpx.HTTPError:
            break
        if (
            cached and cached.get("after_last_action") is not False
        ) or attempt == 4:
            break
        await asyncio.sleep(0.25)
    return cached


def save_evidence(log, cached):
    if not cached or not cached.get("jpeg"):
        log.event("evidence_unavailable", {})
        return None
    jpg = base64.b64decode(cached["jpeg"], validate=True)
    if not jpg.startswith(b"\xff\xd8"):
        raise ValueError("invalid screenshot payload")
    (log.directory / "final.jpg").write_bytes(jpg)
    evidence = {key: value for key, value in cached.items() if key != "jpeg"}
    evidence["file"] = "final.jpg"
    log.event("evidence", evidence)
    return evidence


async def run_case(client, args, log):
    mode = args.routing_mode
    requested = {
        **args.router,
        "routing_mode": mode,
        "record": True,
        "window_rules": args.window,
    }
    planner = args.planner if mode == "full" else None
    if planner:
        requested["planner"] = planner
    log.event(
        "case",
        {
            "task": args.task,
            "router": args.router,
            "planner": planner,
            "routing_mode": mode,
            "speed": args.speed,
            "allowed_windows": args.window,
        },
    )
    path = None
    feeder = None
    cached = None
    last_state = {}
    result = {"outcome": "failed", "reason": "stream_ended"}
    async with client.stream(
        "POST",
        "/live",
        json=requested,
        timeout=None,
    ) as response:
        response.raise_for_status()
        stream = events(response)
        try:
            async with asyncio.timeout(args.consent_timeout):
                kind, data = await anext(stream)
            log.event(kind, data)
            if kind != "ready":
                return {"outcome": "failed", "reason": data.get("code", kind)}
            path = f"/live/{data['session_id']}"
            if data.get("routing_mode") != mode:
                result = {
                    "outcome": "failed",
                    "reason": "routing_mode_mismatch",
                }
                return result
            feeder = asyncio.create_task(feed(client, path, args, log))
            answered = set()
            async with asyncio.timeout(args.timeout):
                async for kind, data in stream:
                    cached = data.pop("final_evidence", None) or cached
                    log.event(kind, data)
                    if kind in {"error", "stopped"}:
                        result = {
                            "outcome": "failed"
                            if kind == "error"
                            else "cancelled",
                            "reason": data.get("code", kind),
                        }
                        break
                    if kind not in {"tick", "route", "execution"}:
                        continue
                    last_state = data
                    final_input = feeder.done()
                    if final_input:
                        await feeder
                        terminal = outcome(data, len(args.task))
                        if terminal:
                            result = terminal
                            break
                        pending = (data.get("execution") or {}).get(
                            "pending",
                        ) or {}
                        if (
                            pending.get("phase") == "confirm_launch"
                            and pending.get("text_length") == len(args.task)
                            and pending["action_id"] not in answered
                        ):
                            action_id = pending["action_id"]
                            answered.add(action_id)
                            confirmation = await client.post(
                                path + "/launch-confirmation",
                                json={
                                    "action_id": action_id,
                                    "confirmed": args.confirm_inferred_app,
                                },
                            )
                            if confirmation.status_code != 409:
                                confirmation.raise_for_status()
                            log.event(
                                "launch_confirmation",
                                {
                                    "action_id": action_id,
                                    "app": pending["proposed_app"],
                                    "confirmed": args.confirm_inferred_app,
                                    "status": confirmation.status_code,
                                },
                            )
        except TimeoutError:
            result = {
                "outcome": "timeout",
                "reason": "task_timeout" if path else "consent_timeout",
            }
        except (httpx.HTTPError, ValueError, StopAsyncIteration) as exc:
            result = {"outcome": "failed", "reason": type(exc).__name__}
        except asyncio.CancelledError:
            result = {"outcome": "cancelled", "reason": "interrupted"}
        finally:
            if feeder:
                feeder.cancel()
                await asyncio.gather(feeder, return_exceptions=True)
            if path:
                if result["outcome"] in SUCCESS | {"model_done", "unverified"}:
                    cached = await fetch_evidence(client, path, cached)
                try:
                    stopped = await client.post(path + "/stop", timeout=3)
                    final = stopped.json() if stopped.is_success else {}
                    frame = final.pop("final_evidence", None)
                    if frame and (
                        not cached
                        or frame["session_ms"] >= cached["session_ms"]
                    ):
                        cached = frame
                    log.event("stop", {"status": stopped.status_code, **final})
                except (httpx.HTTPError, ValueError) as exc:
                    log.event("stop_failed", {"reason": type(exc).__name__})
                try:
                    result["evidence"] = save_evidence(log, cached)
                except (OSError, ValueError) as exc:
                    log.event(
                        "evidence_unavailable",
                        {"reason": type(exc).__name__},
                    )

    return {
        **result,
        "routing": last_state.get("routing"),
        "execution": last_state.get("execution"),
    }


async def main(args):
    runtime = json.loads(args.runtime.read_text())
    port = int(runtime["port"])
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}/api/pawlive",
        trust_env=False,
        timeout=8,
        headers={"X-QwenPaw-Control-Token": runtime["token"]},
    ) as client:
        if args.list_models:
            models = (
                (await client.get("/models"))
                .raise_for_status()
                .json()["models"]
            )
            for model in models:
                if (
                    model.get("model_type") == "decision"
                    or model.get("image_support") is not False
                ):
                    print(f'{model["provider_id"]}/{model["model"]}')
            return 0
        status = (await client.get("/status")).raise_for_status().json()
        if status.get("recording") != 2 or status["busy"]:
            print(
                "当前 PawLive 有会话正在运行。"
                if status["busy"]
                else "请先安装 PawLive 0.7.7 或更新版本。",
                file=sys.stderr,
            )
            return 2
        if args.routing_mode not in status.get("routing_modes", ()):
            print("请先安装支持路由模式切换的 PawLive。", file=sys.stderr)
            return 2
        directory = args.output or Path(
            "pawlive-runs",
        ) / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        log = RunLog(directory, trace=args.trace)
        print(f"日志目录 {directory.resolve()}\n正在启动屏幕采集。", flush=True)
        try:
            result = await run_case(client, args, log)
        except httpx.HTTPStatusError as exc:
            result = {
                "outcome": "failed",
                "reason": f"http_{exc.response.status_code}",
            }
        except (httpx.HTTPError, OSError, ValueError) as exc:
            result = {"outcome": "failed", "reason": type(exc).__name__}
        log.finish({**result, "routing_mode": args.routing_mode})
        print(f'结果 {result["outcome"]} · {directory / "summary.json"}')
        if result["outcome"] == "cancelled":
            return 130
        return 0 if result["outcome"] in SUCCESS else 1


def positive(value):
    number = float(value)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("需要一个有限正数")
    return number


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-models", action="store_true")
    parser.add_argument("--task", help="逐段追加给 PawLive 的任务原文")
    parser.add_argument(
        "--router",
        type=model_slot,
        help="快速路由模型 provider/model",
    )
    parser.add_argument(
        "--planner",
        type=model_slot,
        help="视觉规划模型 provider/model",
    )
    parser.add_argument(
        "--enable-planning",
        dest="routing_mode",
        action="store_const",
        const="full",
        default="three_routes",
        help="恢复视觉规划，默认只走三条路由",
    )
    parser.add_argument(
        "--trace",
        action="store_true",
        help="实时显示路由、规划指令与执行回执",
    )
    parser.add_argument(
        "--confirm-inferred-app",
        action="store_true",
        help="允许打开 --window 指定范围内的模型推测应用",
    )
    parser.add_argument(
        "--window",
        action="append",
        type=window_rule,
        default=[],
        help="允许的后台窗口，应用 或 应用=完整标题，可重复",
    )
    parser.add_argument(
        "--speed",
        type=positive,
        default=1.0,
        help="相对自然语速的倍数",
    )
    parser.add_argument(
        "--timeout",
        type=positive,
        default=100.0,
        help="录屏就绪后的任务超时（秒）",
    )
    parser.add_argument("--consent-timeout", type=positive, default=75.0)
    parser.add_argument("--output", type=Path, help="本次运行的新目录")
    parser.add_argument(
        "--runtime",
        type=Path,
        default=Path.home() / ".qwenpaw/runtime/shared/runtime.json",
    )
    args = parser.parse_args()
    if not args.list_models:
        if not args.task or not args.task.strip() or not args.router:
            parser.error("请提供 --task 和 --router")
        if args.routing_mode == "full" and not args.planner:
            parser.error("--enable-planning 需要 --planner")
        if args.routing_mode == "three_routes" and args.planner:
            print("三路模式已忽略 --planner。", file=sys.stderr)
        args.task = args.task.strip()
    return args


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main(arguments())))
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (KeyError, OSError, ValueError, httpx.HTTPError) as error:
        print(
            f"PawLive 运行失败（{type(error).__name__}）。请确认 QwenPaw 桌面端在线。",
            file=sys.stderr,
        )
        raise SystemExit(2)
