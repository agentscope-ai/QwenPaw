# -*- coding: utf-8 -*-
"""Drive the public Skydive-Arena in a single local Safari tab."""

import asyncio
import json
import subprocess
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from scripts.verify.pawlive_benchmark import Benchmark, Trial, write_json


GAMES = dict(
    a1="cups",
    a2="penguin",
    b1="that",
    b2="chorus",
    b3="foley",
    c1="stop",
    c2="studio",
    d1="courier",
    d2="festival",
    e1="duet",
    e2="desk",
    e3="mask",
    e4="robot",
)
ADVANCED = {"that", "chorus", "foley", "courier", "festival", "duet", "desk"}
CASES = {
    case: ("cups.html", "") if name == "cups" else ("index.html", f"#{name}")
    for case, name in GAMES.items()
}
BRIDGE = Path(__file__).with_name("pawlive_arena.js")
PCM = Path(__file__).with_name("pawlive_arena_pcm.js")


@dataclass
class Page:
    case: str
    token: str
    url: str
    ready: asyncio.Future
    report: asyncio.Future
    audio: asyncio.Queue | None = None
    started: bool = False


class ArenaHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def send_bytes(self, content, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        arena = self.server.arena
        url = urlsplit(self.path)
        page = arena.page
        if url.path == arena.bridge:
            self.send_bytes(BRIDGE.read_bytes(), "application/javascript")
        elif arena.capture_audio and url.path == f"{arena.bridge}/pcm.js":
            self.send_bytes(PCM.read_bytes(), "application/javascript")
        elif page and url.path == f"{arena.bridge}/next":
            self.send_bytes(json.dumps(page.url).encode(), "application/json")
        elif (
            page
            and parse_qs(url.query).get("pawlive") == [page.token]
            and url.path == ("/" + CASES[page.case][0])
        ):
            html = (arena.source / CASES[page.case][0]).read_text(
                encoding="utf-8",
            )
            audio = ' data-audio="1"' if page.audio is not None else ""
            mount = (
                f'<script src="{arena.bridge}" data-trial="{page.token}" '
                f'data-case="{page.case}" data-title="{arena.title}"{audio}></script>'
            )
            before, _, after = html.rpartition("</body>")
            self.send_bytes(
                (before + mount + "</body>" + after).encode(),
                "text/html; charset=utf-8",
            )
        else:
            super().do_GET()

    def send_head(self):
        target = Path(self.translate_path(self.path)).resolve()
        if (
            not target.is_relative_to(self.server.arena.source)
            or not target.is_file()
        ):
            self.send_error(404)
            return None
        return super().send_head()

    def do_POST(self):
        arena = self.server.arena
        page = arena.page
        if (
            page
            and page.audio is not None
            and (self.path == f"{arena.bridge}/{page.token}/pcm")
        ):
            try:
                size = int(self.headers.get("Content-Length", 0))
                end_ms = int(self.headers["X-Arena-Audio-End-Ms"])
                if size != 3200 or end_ms < 0:
                    raise ValueError("invalid audio chunk")
            except (TypeError, ValueError):
                self.send_error(400)
                return
            pcm = self.rfile.read(size)
            arena.loop.call_soon_threadsafe(
                arena.receive_pcm,
                page,
                end_ms,
                pcm,
            )
            self.send_response(204)
            self.end_headers()
            return
        if not page or self.path != f"{arena.bridge}/{page.token}":
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 8 * 1024 * 1024:
                raise ValueError("invalid length")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("invalid event")
        except ValueError:
            self.send_error(400)
            return
        arena.loop.call_soon_threadsafe(arena.receive, page, data)
        self.send_response(204)
        self.end_headers()


class SkydiveArena(Benchmark):
    cases = tuple(CASES)

    def __init__(
        self,
        source,
        language,
        *,
        capture_audio=False,
        foreground=False,
    ):
        self.source = source.resolve()
        for file in ("cups.html", "index.html", "arena.js", "games/foley.js"):
            if not (self.source / file).is_file():
                raise RuntimeError(f"无效的 Arena 源码目录，缺少 {file}。")
        version = subprocess.run(
            ["git", "-C", str(self.source), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.language = language
        self.capture_audio = capture_audio
        self.foreground = foreground
        self.metadata = {
            "benchmark": "skydive-arena",
            "revision": version.stdout.strip() or None,
            "language": language,
            "seed": "official",
            "mode": "ladder",
            "edition": "advanced_when_available",
            "audio_capture": "page_output" if capture_audio else "off",
        }
        nonce = uuid4().hex
        self.title = f"PawLive Arena {nonce[:8]}"
        self.bridge = f"/__pawlive_arena/{nonce}"
        self.page = None

    @asynccontextmanager
    async def serve(self):
        self.loop = asyncio.get_running_loop()
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            lambda *args: ArenaHandler(*args, directory=self.source),
        )
        server.arena = self
        self.origin = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield self
        finally:
            await asyncio.to_thread(server.shutdown)
            server.server_close()

    def receive(self, page, data):
        if page is not self.page:
            return
        kind = data.get("kind")
        if kind in ("ready", "error") and not page.ready.done():
            page.ready.set_result(data)
        elif kind == "ready" and not page.report.done():
            page.report.set_result(
                {
                    "kind": "error",
                    "message": "Arena 在本局中重新加载。",
                    "received_at": self.loop.time(),
                },
            )
        elif kind == "started":
            page.started = True
        elif kind in ("report", "error") and not page.report.done():
            page.report.set_result({**data, "received_at": self.loop.time()})

    def receive_pcm(self, page, end_ms, pcm):
        if page is self.page and page.started and len(pcm) == 3200:
            if page.audio.full():
                page.audio.get_nowait()
            page.audio.put_nowait((end_ms, pcm))

    async def prepare(self, case):
        file, fragment = CASES[case]
        token = uuid4().hex
        url = f"{self.origin}/{file}?lang={self.language}&pawlive={token}{fragment}"
        first = self.page is None
        self.page = page = Page(
            case,
            token,
            url,
            self.loop.create_future(),
            self.loop.create_future(),
            asyncio.Queue(maxsize=5) if self.capture_audio else None,
        )
        if first:
            launch = await asyncio.create_subprocess_exec(
                "/usr/bin/open",
                *(() if self.foreground else ("-g",)),
                "-a",
                "Safari",
                url,
            )
            if await launch.wait():
                raise RuntimeError("无法打开 Safari。")
        try:
            async with asyncio.timeout(25):
                ready = await asyncio.shield(page.ready)
        except TimeoutError as exc:
            raise RuntimeError("Safari 中的 Arena 页面未就绪，请检查测试标签页。") from exc
        if ready["kind"] == "error":
            raise RuntimeError(f"Arena 页面准备失败。{ready.get('message', '')}")
        prompt = ready.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise RuntimeError("Arena 没有提供官方提示词。")
        prefix = (
            "切到 Safari，" if self.language == "zh" else "Switch to Safari, "
        )
        return Trial(
            prefix + prompt.strip(),
            [(app, self.title.casefold()) for app in ("safari", "safari浏览器")],
            page.report,
            page.audio,
            window_history=True,
        )

    async def score(self, trial, directory, deadline):
        if not trial.completion.done() and not self.page.started:
            return {"status": "not_started"}
        try:
            async with asyncio.timeout_at(deadline):
                data = await asyncio.shield(trial.completion)
        except TimeoutError:
            return {"status": "no_score"}
        if data["received_at"] > deadline:
            return {"status": "no_score"}
        if data["kind"] != "report" or not isinstance(
            data.get("report"),
            dict,
        ):
            return {"status": "judge_error", "detail": data.get("message")}
        raw = data["report"]
        write_json(directory / "arena-score.json", raw)
        return {
            **arena_grade(self.page.case, raw, self.language),
            "game_ms": data.get("game_ms"),
            "score_file": "arena-score.json",
        }


def arena_grade(case, raw, language):
    rounds = raw.get("rounds")
    if not isinstance(rounds, list) or not all(
        isinstance(r, dict) for r in rounds
    ):
        return {"status": "invalid_report"}
    if case == "a1":
        valid = (
            raw.get("game") == "A1-cups"
            and raw.get("mode") == "ladder"
            and raw.get("seedBase") == "A1-official-v1"
            and (raw.get("player") or {}).get("type") == "agent"
            and len(rounds) == 10
            and not any(r.get("outcome") == "void" for r in rounds)
        )
        score = (raw.get("summary") or {}).get("score")
    elif game := GAMES.get(case):
        edition = (
            "advanced"
            if game in ADVANCED
            else "mujoco-wasm"
            if game == "robot"
            else "classic"
        )
        valid = (
            raw.get("id") == game
            and raw.get("mode") == "ladder"
            and raw.get("role") == "agent"
            and raw.get("seed") == "live-01"
            and raw.get("edition") == edition
            and raw.get("lang") == language
            and raw.get("complete") is True
            and len(rounds) == raw.get("valid") == 5
        )
        score = raw.get("average")
    else:
        return {"status": "invalid_report"}
    if not valid or type(score) is not int or not 0 <= score <= 1000:
        return {"status": "invalid_report"}
    return {"status": "scored", "score": score, "score_max": 1000}
