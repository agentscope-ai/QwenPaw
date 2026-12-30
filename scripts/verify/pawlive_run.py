#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Exercise the local PawLive desktop API without typing into the PawLive window."""

import argparse
import asyncio
import base64
import json
import re
import sys
import tempfile
import wave
from collections import Counter
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from statistics import median
from time import monotonic

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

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


def outcome(body, text_length, *, fixed_input=False):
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
    if (
        fixed_input
        and route == "listen"
        and decision.get("until") == "speech"
        and not execution.get("pending")
        and (execution.get("planner") or {}).get("version") != version
    ):
        return {"outcome": "failed", "reason": "router_needs_more_input"}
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
            elif route.get("source") == "omni":
                label = "语音预备动作" if route.get("partial") else "语音委派"
                yield label, trace_json(route.get("decision"))
            elif route:
                label = f"路由 #{route['calls']} · F{route['source_tick']}"
                if route["phase"] == "running":
                    yield label, f"请求中 · 输入 {route['text_length']} 字符"
                else:
                    output = route.get("decision") or route.get("error")
                    yield label, f"{route['latency_ms']} ms · {trace_json(output)}"
        elif name == "planner_hedge":
            yield f"规划 · 第 {data['turn']} 轮", "首块等待过久，已向主模型并行补发"
        elif name == "planner_winner":
            yield f"规划 · 第 {data['turn']} 轮", "采用补发请求" if data[
                "duplicate"
            ] else "采用原请求"
        elif name == "planner_stream_started":
            yield f"规划 · 第 {data['turn']} 轮", f"首个响应块 {data['elapsed_ms']} ms"
        elif name == "planner_audio":
            yield (
                f"规划 · 第 {data['turn']} 轮",
                f"应用音频 {data['start_ms']}–{data['end_ms']} ms",
            )
        elif name in {"window_watch", "window_idle"}:
            label = "已找回历史提示帧" if data.get("buffered") else "本地等待结束"
            yield f"观察 · 第 {data['turn']} 轮", f"{label} · {data['elapsed_ms']} ms"
        elif name == "cue_key":
            label = "已确认提示" if data["matched"] else "提示未获确认"
            yield (
                f"定时按键 · 第 {data['turn']} 轮",
                f"{label} · {data['key']} · {data['elapsed_ms']} ms",
            )
        elif name == "cue_region_moving":
            yield "定时按键", f"提示区域在等待前已发生变化 · {trace_json(data['region'])}"
        elif name == "planner_error":
            yield "规划请求失败", trace_json(data)
        elif name in {"instruction", "instruction_rejected"}:
            source = "本地展开" if data.get("prepared") else "规划"
            label = f"{source} · 第 {data['turn']} 轮第 {data['line']} 行"
            if data.get("verb") == "remember":
                label = f"记录事实 · 第 {data['turn']} 轮"
            if data.get("paired"):
                label = f"成对点击 · 第 {data['turn']} 轮第 {data['line']} 步"
            if name == "instruction":
                yield label, f"已解析 {data['verb']} {trace_json(data['args'])}"
            else:
                yield label, f"已拒绝 {trace_json(data['reason'])} · {trace_json(data['text'])}"
        elif name == "unchanged_sequence":
            yield "操作核对", f"第 {data['turn']} 轮连续点击后画面和控件回到了原状"
        elif name == "panel_changed":
            yield "操作核对", f"第 {data['turn']} 轮规划期间面板变化，已取消旧规划"
        elif name == "tracking":
            yield "本地追踪", trace_json(data)
        elif name == "observation_error":
            yield "观察失败", trace_json(data)
        elif name == "window_recovery":
            yield "原窗口复核", trace_json(data)
        elif name == "observation":
            target = {
                key: data[key]
                for key in ("app", "title", "frame")
                if key in data
            }
            label = "复用预取画面" if data.get("prefetched") else "观察"
            yield label, f"{trace_json(target)} · {len(data.get('controls', ()))} 个 AX 控件"
        elif name == "app_lookup":
            yield "找应用", trace_json(data)
        elif name == "input":
            yield f"输入 #{data['part']}", trace_json(data["text"])
        elif name == "speech_final":
            yield "语音转写", trace_json(data["text"])
        elif name == "case":
            yield "模型", trace_json(
                {
                    key: data[key]
                    for key in (
                        "routing_mode",
                        "router",
                        "planner",
                        "recovery_planner",
                        "navigation_planner",
                        "hedge_planner",
                    )
                },
            )
        elif name == "refocus":
            yield "重新聚焦", trace_json(data)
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
                            "background_field",
                            "evidence",
                        )
                        if key in receipt
                    }
                    yield f"动作回执 #{action_id}", trace_json(detail)


def _is_write(item):
    return item["dispatch"] == "sent" and item["action"]["type"] not in {
        "launch_app",
        "switch_window",
        "fit_width",
    }


def timings(records):
    """Time from speech end, excluding target selection and duplicate SSE snapshots."""
    ready = end = reported = text_length = None
    receipts = {}
    stale = {}
    observation_errors = Counter()
    readbacks = []
    written_at = write_version = None
    match_times = []
    planning = {}
    recovery_turns = set()
    hedges = hedge_wins = 0
    navigation_turns = set()
    fast_turns = set()
    first_chunks = []
    first_lines = {}
    rejected = 0
    activity = {}
    activity_version = deadline = None
    commands = []
    prefetched = 0
    voice_events = {}
    for event in records:
        at, data = event["elapsed_ms"], event["data"]
        if event["event"] in {
            "audio_start",
            "speech_final",
            "handoff",
            "first_reply_audio",
        }:
            voice_events.setdefault(event["event"], at)
        if event["event"] == "ready":
            ready = at
        elif event["event"] == "input":
            end = at
            text_length = len(data["text"])
            reported = None
        elif event["event"] == "observation":
            prefetched += bool(data.get("prefetched"))
            if (
                written_at is not None
                and write_version == data.get("version")
                and not data.get("prefetched")
            ):
                readbacks.append(at - written_at)
                written_at = None
            if (
                deadline is not None
                and at <= deadline
                and data.get("version") == activity_version
                and data.get("file")
            ):
                activity["last_frame_before_deadline"] = {
                    "file": data["file"],
                    "ms_remaining": deadline - at,
                }
        elif event["event"] == "observation_error":
            observation_errors[data["reason"]] += 1
        elif event["event"] == "tracking" and data.get("point"):
            match_times.append(data["match_ms"])
        elif event["event"] == "planner_hedge":
            hedges += 1
        elif event["event"] == "planner_winner":
            hedge_wins += data["duplicate"]
        elif event["event"] == "planner_stream_started":
            first_chunks.append(data["elapsed_ms"])
        elif event["event"] == "instruction_rejected":
            rejected += 1
        elif event["event"] == "instruction":
            verb = data.get("verb")
            commands.append(
                data.get("args", {}).get("key") if verb == "press" else verb,
            )
            if data.get("line") != 1:
                continue
            key = (data.get("version"), data["turn"])
            start = planning.get(key)
            if start is not None and not data.get("prepared"):
                first_lines.setdefault(key, at - start)
        if event["event"] not in {"execution", "route", "tick"}:
            continue
        execution = data.get("execution") or {}
        plan = execution.get("planner") or {}
        if reported is None and text_length is not None:
            route = data.get("routing") or {}
            expected = (
                route.get("text_length")
                if route.get("source") == "omni" and not route.get("partial")
                else text_length
            )
            result = outcome(data, expected)
            if result and result["outcome"] in {"planner_done", "model_done"}:
                reported = at
        if event["event"] != "execution":
            continue
        if plan.get("phase") == "planning":
            key = (plan["version"], plan["turn"])
            planning.setdefault(key, at)
            if plan.get("recovery"):
                recovery_turns.add(key)
            if plan.get("navigation_only"):
                navigation_turns.add(key)
            if plan.get("fast_navigation"):
                fast_turns.add(key)
        seconds = plan.get("activity_seconds")
        if seconds and not activity:
            activity = {"activity_start_ms": at, "activity_seconds": seconds}
            activity_version = plan.get("version")
            deadline = at + seconds * 1000
        for item in reversed(execution.get("recent", ())):
            if item["action_id"] in receipts:
                continue
            if (
                item.get("error") in {"stale_frame", "stale_control"}
                and item.get("dispatch") == "none"
            ):
                stale.setdefault(item["action_id"], (at, item.get("version")))
            if item.get("dispatch") == "sent" or not item.get("error"):
                receipts[item["action_id"]] = at, {
                    **item,
                    "turn": plan.get("turn"),
                }
                if _is_write(item):
                    written_at, write_version = at, item.get("version")
    if end is None:
        return {}
    target = {}
    for at, item in receipts.values():
        if item.get("via") == "launch" and item["dispatch"] == "sent":
            target.setdefault("launch_receipt_ms", at)
        if (
            item["action"]["type"] in {"launch_app", "switch_window"}
            and item.get("target")
            and item.get("effect") == "verified"
            and not item.get("error")
        ):
            target.update(
                first_target_via=item.get("via"),
                first_target_elapsed_ms=item.get("elapsed_ms"),
                first_target_before_speech_end_ms=end - at,
            )
            break
    writes = [(at, item) for at, item in receipts.values() if _is_write(item)]
    actions = [at for at, _ in writes]
    by_type = {}
    for at, item in writes:
        counts = by_type.setdefault(
            item["action"]["type"],
            {"count": 0, "first_after_speech_ms": at - end},
        )
        counts["count"] += 1
    native = [
        item["elapsed_ms"]
        for _, item in writes
        if item.get("elapsed_ms") is not None
    ]
    primary = [
        ms
        for key, ms in first_lines.items()
        if key not in recovery_turns | fast_turns
    ]
    recovery = [ms for key, ms in first_lines.items() if key in recovery_turns]
    navigation = [
        ms for key, ms in first_lines.items() if key in navigation_turns
    ]
    gaps = [b - a for a, b in zip(actions, actions[1:])]
    if activity:
        # The timer is armed by the first sent action. Its receipt can
        # precede the corresponding planner event by a few milliseconds.
        start = activity["activity_start_ms"]
        waits = [
            min(ms, deadline - planning[key])
            for key, ms in first_lines.items()
            if key[0] == activity_version and start <= planning[key] < deadline
        ]
        activity["activity_first_lines"] = len(waits)
        activity["activity_first_line_wait_ms"] = sum(waits)
        activity["activity_stale_before_dispatch"] = sum(
            start <= at <= deadline and version == activity_version
            for at, version in stale.values()
        )
        active = []
        key_gaps = []
        last_turn = None
        late = 0
        for at, item in writes:
            if item.get("version", activity_version) != activity_version:
                continue
            if at > deadline:
                late += 1
                continue
            turn = (
                item["turn"] if item["action"]["type"] == "press_key" else None
            )
            if at <= start:
                active = [start]
            else:
                if turn is not None and turn == last_turn:
                    key_gaps.append(at - active[-1])
                active.append(at)
            last_turn = turn
        activity["median_batch_key_interval_ms"] = (
            median(key_gaps) if key_gaps else None
        )
        activity_gaps = [b - a for a, b in zip(active, active[1:])]
        activity["activity_write_count"] = len(active)
        activity["receipts_after_deadline"] = late
        activity["median_activity_write_interval_ms"] = (
            median(activity_gaps) if activity_gaps else None
        )
        if active:
            activity["last_write_after_start_ms"] = active[-1] - start
            activity["activity_max_gap_ms"] = max(
                active[0] - start,
                *activity_gaps,
                deadline - active[-1],
            )

    def between(start, finish):
        return (
            finish - start
            if start is not None and finish is not None
            else None
        )

    return {
        **activity,
        **target,
        "audio_start_to_final_transcript_ms": between(
            voice_events.get("audio_start"),
            voice_events.get("speech_final"),
        ),
        "speech_end_to_handoff_ms": between(end, voice_events.get("handoff")),
        "speech_end_to_reply_audio_ms": between(
            end,
            voice_events.get("first_reply_audio"),
        ),
        "handoff_to_planner_ms": between(
            voice_events.get("handoff"),
            next(iter(planning.values()), None),
        ),
        "session_ready_ms": ready,
        "ready_to_planner_done_ms": reported - ready
        if reported is not None and ready is not None
        else None,
        "speech_end_ms": end,
        "first_receipt_ms": next((at for at, _ in receipts.values()), None),
        "speech_end_to_first_write_ms": actions[0] - end if actions else None,
        "speech_end_to_last_write_ms": actions[-1] - end if actions else None,
        "speech_end_to_planner_done_ms": reported - end
        if reported is not None
        else None,
        "write_count": len(actions),
        # visit expands to a location shortcut, then set/Return.
        "visit_only": 0 < len(actions) <= len(commands)
        and commands == ["visit", "set", "return"][: len(commands)],
        "writes_by_type": by_type,
        "observation_errors": dict(observation_errors),
        "median_write_receipt_ms": median(native) if native else None,
        "median_receipt_to_observation_ms": median(readbacks)
        if readbacks
        else None,
        "stale_before_dispatch": len(stale),
        "planner_first_lines": len(first_lines),
        "planner_first_line_wait_ms": sum(first_lines.values()),
        "recovery_turns": len(recovery_turns),
        "hedge_requests": hedges,
        "hedge_wins": hedge_wins,
        "median_planner_first_chunk_ms": median(first_chunks)
        if first_chunks
        else None,
        "median_planner_first_line_ms": median(first_lines.values())
        if first_lines
        else None,
        "median_primary_first_line_ms": median(primary) if primary else None,
        "median_recovery_first_line_ms": median(recovery)
        if recovery
        else None,
        "recovery_first_lines": len(recovery),
        "navigation_turns": len(navigation_turns),
        "fast_navigation_turns": len(fast_turns),
        "median_navigation_first_line_ms": median(navigation)
        if navigation
        else None,
        "rejected_instructions": rejected,
        "prefetched_views": prefetched,
        "local_matches": len(match_times),
        "median_match_ms": median(match_times) if match_times else None,
        "median_write_interval_ms": median(gaps) if gaps else None,
    }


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
        if name == "observation" and (jpeg := data.pop("jpeg", None)):
            frames = self.directory / "frames"
            frames.mkdir(exist_ok=True)
            path = frames / f"{self.counts[name]:04d}.jpg"
            path.write_bytes(base64.b64decode(jpeg, validate=True))
            data["file"] = str(path.relative_to(self.directory))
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
        with (self.directory / "events.jsonl").open(
            encoding="utf-8",
        ) as events_file:
            metrics = timings(map(json.loads, events_file))
        if "window_audio_chunks" in self.counts:
            metrics["window_audio"] = {
                "relayed_chunks": self.counts["window_audio_chunks"],
                "audible_chunks": self.counts.get(
                    "window_audio_audible_chunks",
                    0,
                ),
                "planner_turns": self.counts.get("planner_audio", 0),
            }
        result = {
            "timings": metrics,
            **result,
            "duration_ms": round((monotonic() - self.start) * 1000),
            "events": self.counts,
        }
        (self.directory / "summary.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self.handle.close()
        return metrics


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
            json={"text": prefix, "final": prefix == args.task},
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


async def render_speech(text, speed):
    voice = "Tingting" if re.search(r"[\u3400-\u9fff]", text) else "Samantha"
    with tempfile.TemporaryDirectory(prefix="pawlive-speech-") as folder:
        source, converted = (
            Path(folder) / "speech.aiff",
            Path(folder) / "speech.wav",
        )
        for command in (
            (
                "/usr/bin/say",
                "-v",
                voice,
                "-r",
                str(round(180 * speed)),
                "-o",
                str(source),
                text,
            ),
            (
                "/usr/bin/afconvert",
                "-f",
                "WAVE",
                "-d",
                "LEI16@16000",
                "-c",
                "1",
                source,
                converted,
            ),
        ):
            process = await asyncio.create_subprocess_exec(*command)
            if await process.wait():
                raise ValueError("speech_synthesis_failed")
        with wave.open(str(converted), "rb") as wav:
            speech = wav.readframes(wav.getnframes())
    if not speech:
        raise ValueError("speech_synthesis_empty")
    return speech


async def feed_audio(socket, speech, text, log):
    start = monotonic()
    log.event("audio_start", {})
    pcm = speech + bytes(32000 * 2)
    for offset in range(0, len(pcm), 640):
        await asyncio.sleep(max(0, start + offset / 32000 - monotonic()))
        await socket.send(pcm[offset : offset + 640])
        if offset <= len(speech) < offset + 640:
            log.event(
                "input",
                {
                    "part": 1,
                    "text": text,
                    "scheduled_ms": round(len(speech) / 32),
                },
            )


async def collect_audio(socket, log):
    with wave.open(str(log.directory / "reply.wav"), "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        first = True
        async for data in socket:
            if isinstance(data, bytes):
                if first:
                    log.event("first_reply_audio", {})
                    first = False
                wav.writeframesraw(data)


async def feed_window_audio(client, path, queue, log):
    while True:
        end_ms, pcm = await queue.get()
        reply = await client.post(
            path + "/window-audio",
            params={"end_ms": end_ms},
            content=pcm,
            headers={"Content-Type": "application/octet-stream"},
        )
        reply.raise_for_status()
        log.counts["window_audio_chunks"] = (
            log.counts.get("window_audio_chunks", 0) + 1
        )
        if any(pcm):
            log.counts["window_audio_audible_chunks"] = (
                log.counts.get("window_audio_audible_chunks", 0) + 1
            )


async def fetch_evidence(client, path, cached, *, prefer_window=False):
    # A router-only action may finish between display frames.
    for attempt in range(5):
        try:
            reply = await client.get(path + "/evidence", timeout=2)
            if reply.is_success:
                cached = reply.json()
        except httpx.HTTPError:
            break
        if attempt == 4 or (
            cached
            and cached.get("after_last_action") is not False
            and (not prefer_window or cached.get("source") == "window")
        ):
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


def window_options(args):
    return {
        key: getattr(args, key, False)
        for key in (
            "foreground",
            "refocus_once",
            "background_fields",
            "min_window_width",
        )
    }


async def run_case(client, args, log, *, completion=None):
    mode = args.routing_mode
    requested = {
        **args.router,
        "routing_mode": mode,
        "record": True,
        "window_rules": args.window,
    }
    if getattr(args, "save_frames", False):
        requested["record_frames"] = True
    if getattr(args, "window_history", False):
        requested["window_history"] = True
    if getattr(args, "voice_audio_only", False):
        requested["voice_audio_only"] = True
    if completion is not None:
        requested["external_timeout_s"] = args.timeout
    window_audio = getattr(args, "window_audio", None)
    if window_audio is not None:
        requested["window_audio"] = True
    options = window_options(args)
    requested.update({key: value for key, value in options.items() if value})
    planner = args.planner if mode == "full" else None
    if planner:
        requested["planner"] = planner
        if getattr(args, "hedge_planner", False):
            requested["hedge_planner"] = True
        for role in ("recovery_planner", "navigation_planner"):
            if alternate := getattr(args, role, None):
                requested[role] = alternate
    log.event(
        "case",
        {
            "task": args.task,
            "router": args.router,
            "planner": planner,
            "hedge_planner": requested.get("hedge_planner", False),
            "recovery_planner": requested.get("recovery_planner"),
            "navigation_planner": requested.get("navigation_planner"),
            "routing_mode": mode,
            "voice_audio_only": requested.get("voice_audio_only", False),
            "speed": args.speed,
            "allowed_windows": args.window,
            **options,
        },
    )
    path = None
    pending_read = None
    feeder = player = app_audio = None
    cached = None
    last_state = {}
    result = {"outcome": "failed", "reason": "stream_ended"}
    spoken_result = None
    spoken_deadline = None
    voice = args.router["model"] == "qwen3.8-omni-flash-realtime"
    speech = await render_speech(args.task, args.speed) if voice else None
    async with (
        AsyncExitStack() as media,
        client.stream(
            "POST",
            "/live",
            json=requested,
            timeout=None,
        ) as response,
    ):
        response.raise_for_status()
        stream = events(response)
        try:
            async with asyncio.timeout(args.consent_timeout):
                kind, data = await anext(stream)
            token = data.pop("media_token", None)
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
            if voice:
                socket = await media.enter_async_context(
                    connect(data["media_url"], proxy=None),
                )
                await socket.send(token)
                player = asyncio.create_task(collect_audio(socket, log))
                feeder = asyncio.create_task(
                    feed_audio(socket, speech, args.task, log),
                )
            else:
                feeder = asyncio.create_task(feed(client, path, args, log))
            if window_audio is not None:
                app_audio = asyncio.create_task(
                    feed_window_audio(client, path, window_audio, log),
                )
            answered = set()
            async with asyncio.timeout(args.timeout):
                while True:
                    # Keep SSE alive through /stop so a timeout still returns evidence.
                    pending_read = asyncio.ensure_future(anext(stream))
                    if completion is not None or spoken_deadline or app_audio:
                        sources = [pending_read]
                        if completion is not None:
                            sources.append(completion)
                        if app_audio:
                            sources.append(app_audio)
                        done, _ = await asyncio.wait(
                            sources,
                            timeout=(
                                max(0, spoken_deadline - monotonic())
                                if spoken_deadline
                                else None
                            ),
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if not done:
                            result = spoken_result
                            break
                        if app_audio and app_audio in done:
                            await app_audio
                        if completion in done:
                            log.event("benchmark_finished", {})
                            result = {"outcome": "benchmark_done"}
                            break
                    kind, data = await asyncio.shield(pending_read)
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
                    route = data.get("routing", {})
                    if (
                        voice
                        and data.get("voice_reply")
                        and not route.get("decision")
                        and log.counts.get("input")
                    ):
                        result = {
                            "outcome": "reply",
                            "message": data["voice_reply"],
                        }
                        break
                    final_input = (
                        feeder.done()
                        if not voice
                        else not route.get("partial")
                    )
                    request_length = (
                        route.get("text_length") if voice else len(args.task)
                    )
                    if final_input:
                        if feeder.done():
                            await feeder
                        terminal = outcome(
                            data,
                            request_length,
                            fixed_input=completion is not None
                            and feeder.done(),
                        )
                        if terminal:
                            if not voice or data.get("voice_reply"):
                                result = terminal
                                break
                            if not spoken_deadline:
                                spoken_result = terminal
                                spoken_deadline = monotonic() + 8
                    pending = (data.get("execution") or {}).get(
                        "pending",
                    ) or {}
                    if (
                        pending.get("phase") == "confirm_launch"
                        and (
                            args.confirm_inferred_app
                            or (
                                final_input
                                and pending.get("text_length")
                                == request_length
                            )
                        )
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
        except (
            httpx.HTTPError,
            WebSocketException,
            ValueError,
            StopAsyncIteration,
        ) as exc:
            result = {"outcome": "failed", "reason": type(exc).__name__}
        except asyncio.CancelledError:
            result = {"outcome": "cancelled", "reason": "interrupted"}
        finally:
            if app_audio:
                app_audio.cancel()
                await asyncio.gather(app_audio, return_exceptions=True)
            if feeder:
                feeder.cancel()
                await asyncio.gather(feeder, return_exceptions=True)
            if path:
                if result["outcome"] in SUCCESS | {"model_done", "unverified"}:
                    cached = await fetch_evidence(
                        client,
                        path,
                        cached,
                        prefer_window=bool(
                            requested.get("record_frames")
                            and planner
                            and result.get("receipt", {}).get("dispatch")
                            == "sent",
                        ),
                    )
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
                if pending_read:
                    pending_read.cancel()
                    await asyncio.gather(pending_read, return_exceptions=True)
                try:
                    result["evidence"] = save_evidence(log, cached)
                except (OSError, ValueError) as exc:
                    log.event(
                        "evidence_unavailable",
                        {"reason": type(exc).__name__},
                    )
            if player:
                player.cancel()
                await asyncio.gather(player, return_exceptions=True)

    return {
        **result,
        "routing": last_state.get("routing"),
        "execution": last_state.get("execution"),
    }


async def available(client):
    # After stop, the SSE slot also waits for the realtime socket to close.
    for delay in (0, 0.1, 0.2, 0.4, 0.8, 1.6, 1.6):
        await asyncio.sleep(delay)
        status = (await client.get("/status")).raise_for_status().json()
        if not status["busy"]:
            break
    return status


async def run_selected_benchmark(client, args, directory):
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from scripts.verify.pawlive_arena import SkydiveArena
    from scripts.verify.pawlive_benchmark import run_benchmark

    arena = SkydiveArena(
        args.arena_dir,
        args.arena_language,
        capture_audio=args.arena_audio,
        foreground=args.foreground,
    )
    if unknown := set(args.bench_case or ()) - set(arena.cases):
        raise ValueError(f"未知 Arena 题号 {', '.join(sorted(unknown))}")
    async with arena.serve():
        return await run_benchmark(
            arena,
            client,
            args,
            directory,
            record_case,
            available,
        )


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
        status = await available(client)
        if status.get("recording") != 2 or status["busy"]:
            print(
                "当前 PawLive 有会话正在运行。"
                if status["busy"]
                else "请先安装 PawLive 0.7.7 或更新版本。",
                file=sys.stderr,
            )
            return 2
        for flag in (
            "navigation_planner",
            "hedge_planner",
            "voice_audio_only",
        ):
            if getattr(args, flag) and not status.get(flag):
                print(f"请先更新支持 {flag} 的 PawLive。", file=sys.stderr)
                return 2
        for key, value in window_options(args).items():
            if (
                value
                and key != "foreground"
                and key not in status.get("window_options", ())
            ):
                print(f"当前 PawLive 不支持 {key}，请先更新插件。", file=sys.stderr)
                return 2
        if args.routing_mode not in status.get("routing_modes", ()):
            print("请先安装支持路由模式切换的 PawLive。", file=sys.stderr)
            return 2
        directory = args.output or Path(
            "pawlive-runs",
        ) / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        if args.benchmark:
            return await run_selected_benchmark(client, args, directory)
        primary, metrics = await record_case(client, args, directory)
        if primary["outcome"] == "cancelled":
            return 130
        if args.reset_task and needs_reset(primary, metrics):
            if (await available(client))["busy"]:
                print("会话仍在使用，未执行复位。", file=sys.stderr)
                return 2
            reset = argparse.Namespace(
                **{**vars(args), "task": args.reset_task},
            )
            result, _ = await record_case(
                client,
                reset,
                directory / "reset",
            )
            if result["outcome"] not in SUCCESS:
                return 1
        return 0 if primary["outcome"] in SUCCESS else 1


def needs_reset(result, metrics):
    # Address-bar edits alone can leave the previous page on screen.
    if not metrics.get("write_count"):
        return False
    return "activity_seconds" in metrics or not (
        metrics.get("visit_only")
        or result.get("reason") == "page_load_timeout"
    )


async def record_case(client, args, directory, *, completion=None):
    log = RunLog(directory, trace=args.trace)
    print(f"日志目录 {directory.resolve()}\n正在启动屏幕采集。", flush=True)
    try:
        result = await run_case(client, args, log, completion=completion)
    except httpx.HTTPStatusError as exc:
        result = {
            "outcome": "failed",
            "reason": f"http_{exc.response.status_code}",
        }
    except (httpx.HTTPError, OSError, ValueError) as exc:
        result = {"outcome": "failed", "reason": type(exc).__name__}
    metrics = log.finish(
        {
            **result,
            "routing_mode": args.routing_mode,
            **window_options(args),
        },
    )
    reason = result.get("reason")
    print(f'结果 {result["outcome"]} · {directory / "summary.json"}')
    if frame := metrics.get("last_frame_before_deadline"):
        print(
            f'截止前 {frame["ms_remaining"]} ms 的画面 · {directory / frame["file"]}',
        )
    if reason == "window_not_uniquely_allowed":
        print("请确认恰好一个窗口匹配 --window 指定的应用和完整标题。浏览器需选中目标标签页。")
    elif reason:
        print(f"原因 {trace_json(reason)}")
    if result["outcome"] in {"model_done", "unverified"}:
        evidence = result.get("evidence") or {}
        print("结果未经独立核验，脚本将返回非零退出码。")
        if evidence.get("file"):
            print(f'请核对 {directory / evidence["file"]}')
    return result, metrics


def positive(value):
    number = float(value)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("需要一个有限正数")
    return number


def configure_benchmark(parser, args):
    if not args.arena_dir or not args.router or not args.planner:
        parser.error("--benchmark 需要 --arena-dir、--router 和 --planner")
    if args.task or args.reset_task or args.window or args.list_models:
        parser.error("评测会管理任务、复位及 Safari 窗口，请勿同时指定这些选项")
    cases = args.bench_case or ()
    if args.bench_repeats < 1 or len(set(cases)) != len(cases):
        parser.error("每题运行次数必须为正，--bench-case 请每题只指定一次")
    args.routing_mode = "full"


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-models", action="store_true")
    parser.add_argument("--benchmark", choices=["skydive-arena"])
    parser.add_argument(
        "--arena-dir",
        type=Path,
        help="MiniSkydive 的 skydive-arena 目录",
    )
    parser.add_argument("--arena-language", choices=["en", "zh"], default="en")
    parser.add_argument(
        "--arena-audio",
        action="store_true",
        help="向支持音频的视觉规划模型提供 Arena 原应用音频",
    )
    parser.add_argument(
        "--bench-case",
        type=str.lower,
        action="append",
        help="可重复指定 Arena 题号，默认运行全部题目",
    )
    parser.add_argument(
        "--bench-repeats",
        type=int,
        default=1,
        help="每题串行运行次数",
    )
    parser.add_argument("--reset-task", help="测试结束后另开会话执行复位指令，回执和截图单独保存")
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
        "--navigation-planner",
        type=model_slot,
        help="计时导航模型 provider/model，仅在连续按键阶段接收任务、画面和近期按键",
    )
    parser.add_argument(
        "--hedge-planner",
        action="store_true",
        help="主规划模型 2 秒无首块时并行补发一次，可能额外计费",
    )
    parser.add_argument(
        "--voice-audio-only",
        action="store_true",
        help="语音路由仅接收音频，授权窗口画面仍可交给视觉规划。",
    )
    parser.add_argument(
        "--recovery-planner",
        type=model_slot,
        help="可选的备用视觉模型 provider/model，接手时会收到任务窗口和控件",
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
        "--save-frames",
        action="store_true",
        help="在本地单独保存每轮授权窗口截图，可能包含敏感内容",
    )
    parser.add_argument(
        "--min-window-width",
        type=int,
        help="规划前临时放宽第一个授权窗口至指定逻辑宽度，范围 320–4096。",
    )
    parser.add_argument(
        "--background-fields",
        action="store_true",
        help="前台实验中允许在失焦后继续用 AX 填写当前表单，提交按钮仍需前台。",
    )
    parser.add_argument(
        "--refocus-once",
        action="store_true",
        help="仅限前台测试。AX 按钮或表单操作因失焦未派发时，核验控件后可重新聚焦一次。",
    )
    parser.add_argument(
        "--foreground",
        action="store_true",
        help="显式聚焦授权窗口，失焦时停止派发。默认在后台操作。",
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
        help="录屏就绪后的任务超时（秒），普通任务默认 100，Arena 默认 360",
    )
    parser.add_argument("--consent-timeout", type=positive, default=75.0)
    parser.add_argument("--output", type=Path, help="本次运行的新目录")
    parser.add_argument(
        "--runtime",
        type=Path,
        default=Path.home() / ".qwenpaw/runtime/shared/runtime.json",
    )
    args = parser.parse_args()
    if args.timeout is None:
        args.timeout = 360.0 if args.benchmark else 100.0
    if args.benchmark:
        configure_benchmark(parser, args)
    elif args.arena_audio:
        parser.error("--arena-audio 需要 --benchmark skydive-arena")
    if not args.list_models:
        if not args.benchmark and (
            not args.task or not args.task.strip() or not args.router
        ):
            parser.error("请提供 --task 和 --router")
        if args.routing_mode == "full" and not args.planner:
            parser.error("--enable-planning 需要 --planner")
        if args.hedge_planner and args.routing_mode != "full":
            parser.error("--hedge-planner 需要 --enable-planning")
        for role in ("recovery_planner", "navigation_planner"):
            alternate = getattr(args, role)
            if alternate and (
                args.routing_mode != "full" or alternate == args.planner
            ):
                parser.error(f"--{role.replace('_', '-')} 要求启用规划且与主规划模型不同")
        if args.routing_mode == "three_routes" and args.planner:
            print("三路模式已忽略 --planner。", file=sys.stderr)
        if (
            args.refocus_once or args.background_fields
        ) and not args.foreground:
            parser.error(
                "--refocus-once 和 --background-fields 仅用于 --foreground",
            )
        if args.min_window_width is not None and not (
            320 <= args.min_window_width <= 4096
            and (args.window or args.benchmark)
            and args.routing_mode == "full"
        ):
            parser.error(
                "--min-window-width 需要 320–4096、--window 和 --enable-planning",
            )
        if args.foreground and not (args.window or args.benchmark):
            parser.error("--foreground 需要 --window")
        if args.task:
            args.task = args.task.strip()
    return args


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main(arguments())))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except RuntimeError as error:
        print(error, file=sys.stderr)
        raise SystemExit(2) from None
    except (KeyError, OSError, ValueError, httpx.HTTPError) as error:
        print(
            f"PawLive 运行失败（{type(error).__name__}）。请确认 QwenPaw 桌面端在线。",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
