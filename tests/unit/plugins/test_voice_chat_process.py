# -*- coding: utf-8 -*-
"""Voice Chat workers in their own process, as the host launches them."""
# pylint: disable=protected-access

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from websockets.asyncio.server import serve

from qwenpaw.app.routers import realtime_voice as routes
from qwenpaw.plugins.loader import PluginLoader

from .voice_chat_support import (
    KEY,
    OPENED,
    SILENCE,
    SOUND,
    asr,
    copy_worker_sources,
    delegation,
    load,
)


async def receive(queue, kind):
    event = await asyncio.wait_for(queue.get(), 3)
    assert event["type"] == kind, event
    return event


@asynccontextmanager
async def running(root, endpoint, events):
    """The real worker process, launched as the host does it."""
    copy_worker_sources(root)
    plugin = SimpleNamespace(source_path=root, enabled=True)
    loader = SimpleNamespace(
        get_loaded_plugin=lambda _: plugin,
        _dependency_environment=lambda: PluginLoader._dependency_environment(
            None,
        ),
    )

    async def host(event, _request=None):
        events.put_nowait(event)
        return {}

    process = routes.PluginProcess()
    process.register_method("host.event", host)
    grant = SimpleNamespace(key="voice-test", endpoint=endpoint)
    try:
        await process.start(routes._launch(loader, grant))
        async with asyncio.timeout(15):
            while process.health_snapshot()["component_state"] != "ready":
                assert process.health_snapshot()["state"] != "failed"
                await asyncio.sleep(0.02)
        yield process
    finally:
        await process.stop()


@pytest.mark.parametrize("legacy_recording", [False, True])
async def test_dashscope_runs_in_its_process_on_the_host_agentscope(
    tmp_path, legacy_recording
):
    """Only the network peer is simulated."""
    events, commands = asyncio.Queue(), asyncio.Queue()
    params = {"protocol": 4, "api_key": KEY, "model": "duplex"}
    directory = tmp_path / "recordings"
    directory.mkdir()
    if legacy_recording:
        # Even an older host requesting a recording must leave no files.
        params["test_recording"] = {
            "directory": str(directory),
            "rate": 16000,
            "chat": "chat1234",
        }

    async def provider(ws):
        assert ws.request.headers["Authorization"] == "Bearer " + KEY
        assert ws.request.path == "/api-ws/v1/realtime?model=live"

        async def emit(kind, **data):
            await ws.send(json.dumps({"type": "session." + kind, **data}))

        async for raw in ws:
            command = json.loads(raw)
            commands.put_nowait(command)
            kind = command["type"].removeprefix("session.")
            if kind == "update":
                await emit("updated", session=command["session"])
            elif kind == "input_audio.append":
                request = delegation("work", asr("check it", 900))
                await emit("delegation.created", **request)
                await emit(
                    "input_transcript.delta",
                    event_id="u",
                    delta="check it",
                    end_ms=900,
                )
            elif kind == "commentary.append":
                times = {"start_ms": 1000, "end_ms": 1010}
                await emit("output_transcript.delta", delta="done", **times)
                await emit("output_audio.delta", delta=SOUND, end_ms=1010)
                await emit("output_audio.delta", delta=SILENCE)
                await emit("closed")

    async with serve(provider, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        endpoint = routes.LiveEndpoint(
            f"ws://127.0.0.1:{port}/api-ws/v1/realtime?model=live",
            "live:LiveWorker",
            16000,
        )
        async with running(tmp_path, endpoint, events) as process:
            opened = await process.call("voice.open", params, timeout=15)
            assert opened == OPENED
            start = await receive(commands, "session.update")
            assert start["session"]["turn_detection"] == {"type": "duplex"}
            await process.call("voice.audio", {"pcm": SOUND})
            sent = await receive(commands, "session.input_audio.append")
            assert sent["audio"] == SOUND
            assert (await receive(events, "delegation"))["reply"] == "work"
            assert (await receive(events, "input.final"))["turn"] == "u"
            item = await receive(events, "handoff")
            assert item["reply"] == "work" and not item["missing"]
            assert [e["text"] for e in item["entries"]] == ["check it"]
            assert item["input_source"] == "u"
            result = {"kind": "result", "text": "done", "reply": "work"}
            await process.call("voice.feedback", result)
            answer = await receive(commands, "session.commentary.append")
            assert answer["delegation_id"] == "work"
            await receive(events, "output.start")
            await receive(events, "output.transcript")
            assert (await receive(events, "output.audio"))["pcm"] == SOUND
            assert (await receive(events, "output.end"))["text"] == "done"
            await receive(events, "error")  # the provider ended the session
    assert not list(directory.iterdir())


@pytest.mark.parametrize("model", ["gpt-live-1.2", "voice-prod"])
async def test_gpt_live_runs_in_its_process_on_the_host_agentscope(
    tmp_path, model
):
    """Only the network peer is simulated."""
    rules = load("worker")._RULES
    events, commands = asyncio.Queue(), asyncio.Queue()

    async def provider(ws):
        assert ws.request.headers["Authorization"] == "Bearer " + KEY
        assert ws.request.path == "/v1/live/sessions"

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
            elif kind == "input_audio.mute":
                times = {"start_ms": 1300, "end_ms": 1400}
                await emit("input_transcript.delta", delta="late", **times)
            elif kind == "commentary.append":
                await emit(
                    "output_transcript.delta",
                    delta="done",
                    start_ms=1000,
                    end_ms=1200,
                )
                await emit("output_audio.delta", delta=SOUND, offset_ms=1000)
            elif kind == "close":
                await emit("closed", usage={"seconds": 1})

    async with serve(provider, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        endpoint = routes.LiveEndpoint(
            f"http://127.0.0.1:{port}/v1",
            "gpt_live:OpenAILiveWorker",
            24000,
        )
        async with running(tmp_path, endpoint, events) as process:
            history = (
                load("plugin")
                .CallState()
                .startup(
                    [
                        {"role": "assistant", "content": "old answer"},
                        {"role": "user", "content": "prior task"},
                    ],
                    [],
                    "",
                )
            )
            opened = await process.call(
                "voice.open",
                {
                    "protocol": 4,
                    "api_key": KEY,
                    "model": model,
                    "history": history,
                },
                timeout=15,
            )
            assert opened == OPENED
            start = await receive(commands, "session.start")
            session = start["session"]
            assert session.pop("instructions") == rules
            initial = session.pop("input")
            assert [it["role"] for it in initial] == [
                "developer",
                "user",
                "assistant",
                "developer",
            ]
            assert [it["content"][0]["text"] for it in initial] == [
                it["content"] for it in history
            ]
            assert [it["content"][0]["type"] for it in initial] == [
                "input_text",
                "input_text",
                "output_text",
                "input_text",
            ]
            assert session == {
                "model": model,
                "audio": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "output": {"voice": "marin"},
                },
                "delegation": {"type": "client"},
                "store": False,
            }
            await process.call("voice.audio", {"pcm": SOUND})
            await receive(commands, "session.input_audio.append")
            assert (await receive(events, "delegation"))["reply"] == "work"
            # The words that are here go out without waiting for a pause.
            heard = await receive(events, "input.final")
            assert heard["text"] == "check it" and heard["generation"] == 0
            item = await receive(events, "handoff")
            assert item["reply"] == "work" and not item["missing"]
            assert item["entries"] == [
                {
                    "role": "user",
                    "text": "check it",
                    "sources": [heard["turn"]],
                },
            ]
            result = {"kind": "result", "text": "done", "reply": "work"}
            await process.call("voice.feedback", result)
            answer = await receive(commands, "session.commentary.append")
            assert answer["delegation_id"] == "work"
            assert answer["content"] == "done"
            await receive(events, "output.start")
            await receive(events, "output.transcript")
            assert (await receive(events, "output.audio"))["pcm"] == SOUND
            assert (await receive(events, "output.end"))["text"] == "done"
            await process.call("voice.audio", {"discard": True})
            await receive(commands, "session.input_audio.mute")
            late = await receive(events, "input.final")
            assert late["text"] == "late" and late["generation"] == 0
            # Hanging up does not wait 0.6 s for more words either.
            await process.call("voice.audio", {"discard": True})
            await receive(commands, "session.input_audio.mute")
            await asyncio.sleep(0.1)
            assert events.empty()
            await process.call("voice.finish", {}, timeout=1)
            assert events.get_nowait()["text"] == "late"
        # Hanging up lets the service settle the usage.
        await receive(commands, "session.close")


@pytest.mark.parametrize("delay", [0, 1.2, None])
async def test_gpt_live_has_time_to_say_goodbye(tmp_path, delay):
    """The service can take a second to confirm the end of a session."""
    codes = asyncio.Queue()

    async def provider(ws):
        async for raw in ws:
            kind = json.loads(raw)["type"]
            if kind == "session.start":
                await ws.send('{"type": "session.started"}')
            elif kind == "session.close" and delay is not None:
                await asyncio.sleep(delay)
                await ws.send('{"type": "session.closed"}')
        codes.put_nowait(ws.close_code)

    async with serve(provider, "127.0.0.1", 0) as server:
        endpoint = routes.LiveEndpoint(
            f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1",
            "gpt_live:OpenAILiveWorker",
            24000,
        )
        async with running(tmp_path, endpoint, asyncio.Queue()) as process:
            params = {"protocol": 4, "api_key": KEY, "model": "gpt-live-1.2"}
            assert await process.call("voice.open", params) == OPENED
            started = time.monotonic()
            result = await process.stop()
            elapsed = time.monotonic() - started
        # The worker ended by itself, also if the service never answers.
        assert result.exited and result.acknowledged and not result.forced
        assert await asyncio.wait_for(codes.get(), 1) == 1000
        assert (delay or 0) <= elapsed < routes.STOP_SECONDS / 2
    assert routes.PluginLaunchSpec.shutdown_timeout == 2  # for other plugins
