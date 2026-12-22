# -*- coding: utf-8 -*-
"""Voice Chat workers against scripted full-duplex providers."""
# pylint: disable=protected-access,redefined-outer-name

import asyncio
import base64
import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[3] / "plugins/bundle/voice-chat"
KEY = "sk-secret-test-key"
SOUND = base64.b64encode(b"xx" * 240).decode()
SILENCE = base64.b64encode(bytes(32000)).decode()


def _load(name):
    spec = importlib.util.spec_from_file_location(
        f"voice_chat_{name}",
        ROOT / f"{name}.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_plugin_registers_the_selected_provider_model():
    plugin = _load("plugin").plugin
    ctx = SimpleNamespace(config={}, register_extension=Mock())

    def selection():
        plugin.register(ctx)
        spec = ctx.register_extension.call_args.args[1]
        return spec.provider_id, spec.model

    assert selection() == ("", "")
    ctx.config.update(provider_id="openai", model="gpt-live-1.2")
    assert selection() == ("openai", "gpt-live-1.2")
    ctx.config["provider_id"] = []
    with pytest.raises(ValueError):
        selection()


class Provider:
    """Record client events and replay scripted provider events."""

    def __init__(self):
        self.sent, self.inbox = [], asyncio.Queue()

    def push(self, kind, **fields):
        self.inbox.put_nowait(
            json.dumps({"type": "session." + kind, **fields}),
        )

    def heard(self, ident, text, end, **fields):
        self.push(
            "input_transcript.delta",
            event_id=ident,
            delta=text,
            end_ms=end,
            **fields,
        )

    async def send(self, raw):
        event = json.loads(raw)
        self.sent.append(event)
        if event["type"] == "session.update":
            self.push("updated", session=event["session"])

    async def recv(self):
        return await self.inbox.get()

    def __aiter__(self):
        return self

    async def __anext__(self):
        raw = await self.inbox.get()
        if raw is None:
            raise StopAsyncIteration
        return raw

    async def close(self):
        self.inbox.put_nowait(None)

    def of(self, kind):
        return [e for e in self.sent if e["type"] == "session." + kind]


class Peer:
    """The host's side of the worker RPC."""

    def __init__(self):
        self.handlers, self.events, self.states = {}, [], []
        self.peer = self

    def register_method(self, name, handler):
        self.handlers[name] = handler

    async def set_state(self, state):
        self.states.append(state)

    async def call(self, method, params):
        assert method == "host.event"
        self.events.append(params)

    def of(self, kind):
        return [e for e in self.events if e["type"] == kind]


async def flush():
    await asyncio.sleep(0.02)


@pytest.fixture
async def live(monkeypatch):
    monkeypatch.setitem(sys.modules, "worker", _load("worker"))
    provider, peer = Provider(), Peer()
    worker = _load("live").LiveWorker()

    async def connect(url, additional_headers, **_):
        assert url.startswith("wss://dashscope.aliyuncs.com/")
        assert additional_headers == {"Authorization": "Bearer " + KEY}
        return provider

    monkeypatch.setattr("websockets.asyncio.client.connect", connect)
    worker.bind(peer)
    await worker.start({})

    async def start():
        await peer.handlers["voice.open"](
            {
                "api_key": KEY,
                "model": "duplex",
                "history": [{"role": "user", "content": "earlier"}],
                "language": "en",
            },
        )

    yield SimpleNamespace(
        worker=worker,
        provider=provider,
        peer=peer,
        start=start,
    )
    await worker.stop()


async def test_session_is_full_duplex_with_client_delegation(live):
    await live.start()
    session = live.provider.of("update")[0]["session"]
    assert session["model"] == "duplex"
    assert session["turn_detection"] == {"type": "duplex"}
    assert session["delegation"] == {"type": "client"}
    assert "earlier" in session["instructions"]
    assert "tools" not in session


async def test_other_turn_detection_is_rejected(live):
    live.provider.push(
        "updated",
        session={"turn_detection": {"type": "server_vad"}},
    )
    with pytest.raises(RuntimeError, match="full duplex"):
        await live.start()


async def test_errors_never_contain_the_key(live):
    live.provider.inbox.put_nowait(
        json.dumps({"type": "error", "error": {"message": f"bad {KEY}"}}),
    )
    with pytest.raises(RuntimeError) as error:
        await live.start()
    assert KEY not in str(error.value)


async def test_connection_loss_fails_the_worker(live):
    await live.start()
    live.provider.inbox.put_nowait(None)
    await flush()
    assert live.peer.of("error") and live.peer.states[-1] == "failed"


async def test_audio_is_split_at_silence_and_survives_backchannels(live):
    await live.start()
    provider, peer = live.provider, live.peer
    provider.push("output_audio.delta", delta=SOUND)
    provider.push("output_transcript.delta", delta="349 GB")
    provider.heard("ok", "uh-huh", 10)
    provider.push("output_audio.delta", delta=SOUND)
    provider.push("output_transcript.delta", delta=" left")
    provider.push("output_audio.delta", delta=SILENCE)
    provider.push("output_audio.delta", delta=SOUND)
    await flush()
    first, second = peer.of("output.start")
    assert peer.of("output.end") == [
        {
            "type": "output.end",
            "id": first["id"],
            "text": "349 GB left",
            "interrupted": False,
        },
    ]
    assert [e["id"] for e in peer.of("output.audio")] == [
        first["id"],
        first["id"],
        second["id"],
    ]
    # An explicit stop drops the rest of the segment, and only that.
    await live.worker.interrupt({})
    provider.push("output_audio.delta", delta=SOUND)
    provider.push("output_audio.delta", delta=SILENCE)
    provider.push("output_audio.delta", delta=SOUND)
    await flush()
    assert peer.of("output.end")[-1]["interrupted"]
    assert len(peer.of("output.start")) == 3
    assert len(peer.of("output.audio")) == 4


async def test_captions_follow_their_phrase_not_the_audio_order(live):
    await live.start()
    provider = live.provider

    def caption(text, start, end):
        provider.push(
            "output_transcript.delta",
            delta=text,
            start_ms=start,
            end_ms=end,
        )

    provider.push("output_audio.delta", delta=SOUND, start_ms=0, end_ms=10)
    caption("About 8", 0, 200)
    caption("Let me", 210, 210)
    provider.push("output_audio.delta", delta=SOUND, start_ms=210, end_ms=400)
    caption(" check C.", 210, 390)
    provider.push("output_audio.delta", delta=SILENCE)
    await flush()
    assert [
        (e["text"], e["interrupted"]) for e in live.peer.of("output.end")
    ] == [
        ("About 8", True),
        ("Let me check C.", False),
    ]


async def test_muting_separates_old_speech_from_new(live):
    await live.start()
    provider, peer = live.provider, live.peer
    await live.worker.audio({"pcm": SOUND})
    provider.push("delegation.created", **delegation("early", asr("old", 80)))
    await flush()
    await live.worker.audio({"discard": True})
    provider.heard("late", "old", 80)
    await flush()
    await live.worker.audio({"pcm": SOUND})
    provider.push("delegation.created", **delegation("early", asr("old", 80)))
    provider.heard("new", "new", 200)
    provider.push("delegation.created", **delegation("new", asr("new", 200)))
    await flush()
    assert [e["type"] for e in provider.sent[1:]] == [
        "session.input_audio.append",
        "session.input_audio.mute",
        "session.input_audio.unmute",
        "session.input_audio.append",
    ]
    assert [e["text"] for e in peer.of("input.final")] == ["new"]
    assert [e["reply"] for e in peer.of("handoff")] == ["new"]


# Delegations


def asr(text, end, **fields):
    return {
        "role": "user",
        "source": "asr",
        "content": text,
        "audio_end_ms": end,
        **fields,
    }


def delegation(reply, *messages, **context):
    return {
        "delegation_id": reply,
        "summary": "cancel everything",
        "context": {"messages": list(messages), **context},
    }


@pytest.mark.parametrize("early", [False, True])
async def test_delegation_uses_the_transcript_once(live, early):
    await live.start()
    provider, peer = live.provider, live.peer
    request = delegation("d", asr("check the pine", 800))
    if early:
        provider.push("delegation.created", **request)
        provider.heard("old", "hello", 200)
        await flush()
        assert not peer.of("handoff") and not peer.of("notice")
    provider.heard("u", "check the pine", 800)
    provider.push("delegation.created", **request)
    provider.push("delegation.created", **{**request, "delegation_id": "e"})
    await flush()
    assert peer.of("handoff") == [
        {"type": "handoff", "turns": ["u"], "reply": "d", "verified": True},
    ]


@pytest.mark.parametrize(
    ("message", "context"),
    [
        (asr("check the pine", 800), {"truncated": True}),
        (asr("check the pine", 800), {"incomplete": True}),
        (asr("a summary", 800), {}),
        (asr("check the pine", 700), {}),
        (asr("check the pine", 800, source="text"), {}),
        (asr("check the pine", None), {}),
    ],
)
async def test_inexact_sources_are_rejected(live, message, context):
    await live.start()
    live.provider.heard("u", "check the pine", 800)
    live.provider.push(
        "delegation.created",
        **delegation("d", message, **context),
    )
    await flush()
    assert not live.peer.of("handoff")
    assert live.peer.of("notice")
    asked = live.provider.of("instruction.append")
    assert asked[0]["delegation_id"] == "d"


@pytest.mark.parametrize("kind", ["unmarked", "outdated", "supplement"])
async def test_indirect_requests_are_not_verified(live, kind):
    await live.start()
    live.provider.heard("u", "check the pine", 800)
    request = delegation("d", asr("check the pine", 800))
    turns = ["u"]
    if kind == "unmarked":
        del request["context"]["messages"][0]["source"]
    else:
        live.provider.heard("v", "the red one", 900)
    if kind == "supplement":
        request["supplements"] = [delegation("", asr("the red one", 900))]
        turns.append("v")
    live.provider.push("delegation.created", **request)
    await flush()
    assert live.peer.of("handoff") == [
        {"type": "handoff", "turns": turns, "reply": "d", "verified": False},
    ]


async def test_feedback_answers_its_own_delegation(live):
    await live.start()
    for kind in ("result", "question"):
        await live.worker.feedback(
            {"reply": "d", "kind": kind, "text": "350 GB"},
        )
    assert live.provider.of("commentary.append")[0]["content"] == "350 GB"
    assert live.provider.of("instruction.append")[0]["delegation_id"] == "d"
    live.provider.inbox.put_nowait(
        json.dumps(
            {"type": "error", "error": {"message": "Delegation is closed"}},
        ),
    )
    await flush()
    assert "Check the chat" in live.peer.of("notice")[0]["message"]
    assert not live.peer.of("error")


@pytest.mark.skipif(
    not (ROOT / "dist/live/agentscope").is_dir(),
    reason="Build the Voice Chat runtime from live-requirements.txt first",
)
async def test_gpt_live_runs_on_its_packaged_agentscope(tmp_path):
    """Only the network peer is simulated."""
    from websockets.asyncio.server import serve

    from qwenpaw.app.routers import realtime_voice as routes
    from qwenpaw.plugins.loader import PluginLoader

    for name in ("worker.py", "live.py", "gpt_live.py"):
        shutil.copy(ROOT / name, tmp_path)
    shutil.copytree(ROOT / "dist/live", tmp_path / "dist/live")
    plugin = SimpleNamespace(source_path=tmp_path, enabled=True)
    loader = SimpleNamespace(
        get_loaded_plugin=lambda _: plugin,
        _dependency_environment=lambda: PluginLoader._dependency_environment(
            None,
        ),
    )
    events, commands = asyncio.Queue(), asyncio.Queue()

    async def host(event, _request=None):
        events.put_nowait(event)
        return {}

    async def provider(ws):
        assert ws.request.headers["Authorization"] == "Bearer " + KEY

        async def emit(kind, **data):
            await ws.send(json.dumps({"type": "session." + kind, **data}))

        async for raw in ws:
            command = json.loads(raw)
            commands.put_nowait(command)
            kind = command["type"].removeprefix("session.")
            if kind == "start":
                await emit("started", session={"id": "session"})
            elif kind == "input_audio.append":
                for word, start, end in (("check", 0, 400), (" it", 400, 900)):
                    await emit(
                        "input_transcript.delta",
                        delta=word,
                        start_ms=start,
                        end_ms=end,
                    )
                await emit(
                    "delegation.created",
                    delegation={"id": "work", "target": "client"},
                    offset_ms=1000,
                )
            elif kind == "commentary.append":
                await emit(
                    "output_transcript.delta",
                    delta="done",
                    start_ms=1000,
                    end_ms=1200,
                )
                await emit("output_audio.delta", delta=SOUND, offset_ms=1000)

    async def receive(queue, kind):
        event = await asyncio.wait_for(queue.get(), 3)
        assert event["type"] == kind, event
        return event

    process = routes.PluginProcess()
    process.register_method("host.event", host)
    async with serve(provider, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        endpoint = routes.LiveEndpoint(
            f"http://127.0.0.1:{port}/v1",
            routes.GPT_LIVE,
            24000,
        )
        grant = SimpleNamespace(key="voice-test", endpoint=endpoint)
        try:
            await process.start(routes._launch(loader, grant))
            async with asyncio.timeout(15):
                while process.health_snapshot()["component_state"] != "ready":
                    assert process.health_snapshot()["state"] != "failed"
                    await asyncio.sleep(0.02)
            await process.call(
                "voice.open",
                {"api_key": KEY, "model": "gpt-live-1.2"},
                timeout=15,
            )
            start = await receive(commands, "session.start")
            assert start["session"]["model"] == "gpt-live-1.2"
            await process.call("voice.audio", {"pcm": SOUND})
            await receive(commands, "session.input_audio.append")
            heard = await receive(events, "input.final")
            assert heard["text"] == "check it"
            assert await receive(events, "handoff") == {
                "type": "handoff",
                "turns": [heard["turn"]],
                "reply": "work",
                "verified": False,
            }
            await process.call(
                "voice.feedback",
                {"kind": "result", "text": "done", "reply": "work"},
            )
            answer = await receive(commands, "session.commentary.append")
            assert answer["delegation_id"] == "work"
            await receive(events, "output.start")
            await receive(events, "output.transcript")
            assert (await receive(events, "output.audio"))["pcm"] == SOUND
            assert (await receive(events, "output.end"))["text"] == "done"
            await process.call("voice.audio", {"discard": True})
            await receive(commands, "session.input_audio.mute")
        finally:
            await process.stop()
