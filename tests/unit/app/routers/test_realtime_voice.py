# -*- coding: utf-8 -*-
"""Console, isolated worker and chat boundaries of a voice call."""
# pylint: disable=protected-access,redefined-outer-name

import asyncio
import base64
import gc
import json
import socket
import time
import weakref
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect as dial
from websockets.asyncio.server import serve

from qwenpaw.app import auth, realtime_voice
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.routers import realtime_voice as routes
from qwenpaw.app.sessions.registry import SessionRegistry
from qwenpaw.app.voice_dialogue import Conversation, VoiceDialogue
from qwenpaw.app.workspace.workspace import Workspace
from qwenpaw.plugins.execution.process import CallUnknown
from qwenpaw.plugins.harnesses import HarnessCapabilities
from qwenpaw.plugins.loader import PluginLoader
from qwenpaw.providers.model_info import ModelInfo
from qwenpaw.providers.openai_provider import OpenAIProvider
from qwenpaw.runtime.hooks import HookRegistry
from qwenpaw.utils.io_utils import run_async_to_completion

from ...plugins.voice_chat_support import copy_worker_sources, load

QWEN = "qwen-audio-4.0-realtime-preview"
GPT = "gpt-live-1.2"
PATH = "/realtime-voice/sessions"
CAPS = "/realtime-voice/capabilities"

PLUGIN = load("plugin")


def voice_spec(provider_id, model):
    """What the real plugin registers."""
    config = {"provider_id": provider_id, "model": model}
    ctx = SimpleNamespace(config=config, register_extension=Mock())
    PLUGIN.plugin.register(ctx)
    return ctx.register_extension.call_args.args[1]


# Provider selection and grants


@pytest.fixture
def voice_app(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(routes.router)
    chat = ChatSpec(session_id="s", user_id="default", channel="console")
    ws = SimpleNamespace(
        agent_id="agent",
        config=SimpleNamespace(backend="qwenpaw", language="en"),
        backend_runtime=SimpleNamespace(
            approval_capabilities=Mock(return_value=None),
        ),
        chat_manager=SimpleNamespace(get_chat=AsyncMock(return_value=chat)),
        transcript_store=SimpleNamespace(
            legacy_harness=Mock(return_value=None),
            read_current_usage=Mock(return_value=None),
            recent_text_by_prefix=Mock(return_value=[]),
            has_pending_session_deletion=Mock(return_value=False),
            append_context=Mock(return_value=True),
        ),
        session=SimpleNamespace(
            ensure_legacy_migrated=AsyncMock(),
            get_session_state_dict=AsyncMock(return_value={}),
        ),
        plugins=SimpleNamespace(hook_registry=HookRegistry()),
        sessions=SessionRegistry(),
    )
    ws.chat_harness = Workspace.chat_harness.__get__(ws)
    ref = SimpleNamespace(
        admit=AsyncMock(),
        activate=AsyncMock(),
        spec=voice_spec("dashscope", QWEN),
        invocation=nullcontext,
    )
    provider = OpenAIProvider(
        id="dashscope",
        name="DashScope",
        enabled=True,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="provider-secret",
        extra_models=[ModelInfo(id=QWEN, name="Voice", source="user")],
    )
    monkeypatch.setattr(
        routes,
        "get_agent_for_request",
        AsyncMock(return_value=ws),
    )
    app.state.plugin_registry = SimpleNamespace(
        get_extensions=lambda *_, **__: [ref],
    )
    app.state.multi_agent_manager = SimpleNamespace(
        get_loaded_agent=lambda _: ws,
    )
    app.state.provider_manager = SimpleNamespace(
        builtin_providers={provider.id: provider},
        custom_providers={},
    )
    app.state.plugin_loader = SimpleNamespace(
        get_loaded_plugin=lambda _: SimpleNamespace(source_path=tmp_path),
    )
    return SimpleNamespace(
        app=app,
        chat=chat,
        ws=ws,
        ref=ref,
        provider=provider,
        body={"chat_id": chat.id, "provider_id": "dashscope", "model": QWEN},
    )


def test_voice_suggestions_need_a_choice_but_no_chat_model(voice_app):
    voice_app.provider.extra_models.clear()
    voice_app.ref.spec = voice_spec("", "")
    manager = voice_app.app.state.provider_manager
    for provider_id in ("openai", "openai-response"):
        manager.builtin_providers[provider_id] = OpenAIProvider(
            id=provider_id,
            name=provider_id,
            base_url="https://api.openai.com/v1",
            api_key="openai-secret",
            enabled=True,
        )
    manager.custom_providers["gateway"] = OpenAIProvider(
        id="gateway",
        name="Gateway",
        is_custom=True,
        base_url="https://gateway.example/v1",
        api_key="gateway-secret",
        enabled=True,
    )
    with TestClient(voice_app.app) as client:
        choices = client.get(CAPS).json()
        assert not choices["configured"]
        assert {(m["provider_id"], m["model"]) for m in choices["models"]} == {
            ("dashscope", QWEN),
            ("openai", GPT),
            ("openai-response", GPT),
        }
        assert client.post(PATH, json=voice_app.body).status_code == 409
        voice_app.ref.spec = voice_spec("dashscope", QWEN)
        assert client.get(CAPS).json()["configured"]
        assert (
            client.post(PATH, json=voice_app.body).json()["input_rate"]
            == 16000
        )
        assert not voice_app.provider.configured_models()


@pytest.mark.parametrize(
    "excluded",
    [
        {"api_key": ""},
        {"enabled": False},
        {"base_url": "https://dashscope-intl.aliyuncs.com/v1"},
        {"hidden_model_ids": [QWEN]},
        {"removed_model_ids": [QWEN]},
        {
            "discovered_models": [
                ModelInfo(id=QWEN, name=QWEN, remote_missing=True)
            ]
        },
        {
            "models": [
                ModelInfo(id=QWEN, name=QWEN, requires_paid_confirmation=True)
            ]
        },
        {
            "extra_models": [
                ModelInfo(
                    id=QWEN, name=QWEN, availability_status="permission_denied"
                )
            ]
        },
    ],
)
def test_voice_suggestion_cannot_restore_an_excluded_model(
    voice_app, excluded
):
    provider = voice_app.provider
    provider.extra_models.clear()
    for field, value in excluded.items():
        setattr(provider, field, value)
    with TestClient(voice_app.app) as client:
        choices = client.get(CAPS).json()
        assert not choices["configured"] and not choices["models"]
        assert choices["suggested_models"]["dashscope"] == QWEN
        assert choices["suggested_models"]["openai"] == GPT
        assert client.post(PATH, json=voice_app.body).status_code == 409


@pytest.mark.parametrize("status", ["incompatible_api", "model_not_found"])
def test_chat_probe_does_not_decide_live_support(voice_app, status):
    voice_app.provider.extra_models[0].availability_status = status
    with TestClient(voice_app.app) as client:
        assert client.get(CAPS).json()["configured"]
        assert client.post(PATH, json=voice_app.body).status_code == 200


def test_models_are_configured_available_and_bound_to_their_origin(voice_app):
    names = (GPT, "gpt-realtime-2", "gpt-live-hidden", "gpt-live-gone", QWEN)
    openai = OpenAIProvider(
        id="openai",
        name="OpenAI",
        base_url="https://api.openai.com/v1",
        enabled=True,
        api_key="openai-secret",
        extra_models=[ModelInfo(id=m, name=m, source="user") for m in names],
        hidden_model_ids=["gpt-live-hidden"],
    )
    openai.extra_models[-2].remote_missing = True
    gateway = openai.model_copy(
        update={
            "id": "gateway",
            "is_custom": True,
            "base_url": "https://gateway.example/v1",
        },
    )
    manager = voice_app.app.state.provider_manager
    manager.builtin_providers["openai"] = openai
    manager.custom_providers["gateway"] = gateway
    voice_app.ref.spec = voice_spec("openai", GPT)
    body = {**voice_app.body, "provider_id": "openai", "model": GPT}
    with TestClient(voice_app.app) as client:
        response = client.get(CAPS)
        assert "secret" not in response.text
        assert "https://" not in response.text
        assert len(response.json()["models"]) == 3
        assert {
            (m["provider_id"], m["model"], m["name"])
            for m in response.json()["models"]
        } == {
            ("dashscope", QWEN, "Voice"),
            ("openai", GPT, GPT),
            ("gateway", GPT, GPT),
        }
        # Only a custom gateway can rename its deployments. Their names
        # don't establish Live support, even if they look like voice models.
        assert {
            (m["provider_id"], m["model"])
            for m in response.json()["gateway_aliases"]
        } == {("gateway", "gpt-realtime-2"), ("gateway", QWEN)}
        assert client.post(PATH, json=voice_app.body).status_code == 409
        assert client.post(PATH, json=body).json()["input_rate"] == 24000
        grant = voice_app.app.state.voice_grants[""]
        assert grant.endpoint.worker == "gpt_live:OpenAILiveWorker"
        openai.base_url = "https://api.openai.com.invalid/v1"
        assert not client.get(CAPS).json()["configured"]
        assert client.post(PATH, json=body).status_code == 409


def test_gateway_alias_requires_a_saved_and_still_configured_model(voice_app):
    gateway = OpenAIProvider(
        id="proxy",
        name="Proxy",
        is_custom=True,
        base_url="https://gateway.example/team/v1",
        enabled=True,
        api_key="gateway-secret",
        extra_models=[
            ModelInfo(id="voice-prod", name="Production"),
            ModelInfo(id="private", name="Private"),
            ModelInfo(
                id="denied",
                name="Denied",
                availability_status="permission_denied",
            ),
        ],
        hidden_model_ids=["private"],
        discovered_models=[ModelInfo(id="other", name="Other")],
    )
    state = voice_app.app.state
    state.provider_manager.custom_providers[gateway.id] = gateway
    body = {**voice_app.body, "provider_id": gateway.id, "model": "voice-prod"}
    with TestClient(voice_app.app) as client:
        choices = client.get(CAPS).json()
        assert [m["model"] for m in choices["gateway_aliases"]] == [
            "voice-prod",
        ]
        assert client.post(PATH, json=body).status_code == 409
        voice_app.ref.spec = voice_spec(gateway.id, "voice-prod")
        assert client.get(CAPS).json()["configured"]
        assert client.post(PATH, json=body).json()["input_rate"] == 24000
        grant = state.voice_grants[""]
        assert grant.endpoint.worker == "gpt_live:OpenAILiveWorker"
        assert grant.endpoint.url == gateway.base_url
        assert grant.selection == ("proxy", "voice-prod")

        gateway.removed_model_ids = ["voice-prod"]
        choices = client.get(CAPS).json()
        assert not choices["configured"] and not choices["gateway_aliases"]
        assert client.post(PATH, json=body).status_code == 409


@pytest.mark.parametrize(
    ("url", "path"),
    [
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", "/v1/realtime?"),
        ("https://team.cn-beijing.maas.aliyuncs.com/v1", "/v1/live?"),
        ("https://team.cn-beijing.maas.aliyuncs.com.invalid", None),
        ("http://dashscope.aliyuncs.com", None),
        ("https://key@dashscope.aliyuncs.com", None),
        ("https://dashscope.aliyuncs.com:8443", None),
    ],
)
def test_dashscope_key_only_goes_to_dashscope(voice_app, url, path):
    voice_app.provider.base_url = url
    endpoint = routes._live_endpoint(
        voice_app.ref.spec, voice_app.provider, QWEN
    )
    assert (path in endpoint.url) if path else endpoint is None


def test_a_plugin_cannot_redirect_the_provider_key(voice_app):
    endpoint = routes.LiveEndpoint(
        "wss://other.invalid", "live:LiveWorker", 16000
    )
    voice_app.ref.spec = replace(
        voice_app.ref.spec, endpoint=lambda *_: endpoint
    )
    with TestClient(voice_app.app) as client:
        assert not client.get(CAPS).json()["configured"]
        assert client.post(PATH, json=voice_app.body).status_code == 409


@pytest.mark.parametrize("backend", ["codex", "qoder"])
def test_voice_rejects_external_chats_and_drafts(voice_app, backend):
    ws, chat = voice_app.ws, voice_app.chat
    capabilities = HarnessCapabilities(
        session_resume=True,
        session_handoff=backend == "codex",
        verified_resume=backend == "codex",
    )
    ws.backend_runtime.approval_capabilities.return_value = capabilities
    body = voice_app.body
    with TestClient(voice_app.app) as client:
        shown = client.get(CAPS, params={"harness": backend}).json()
        assert not shown["enabled"]
        draft = {"backend_id": backend}
        for selection in (
            {"expected_session_backend": backend},
            {"session_backend": draft},
        ):
            response = client.post(PATH, json={**body, **selection})
            assert response.status_code == 409
        # A stale or older page can still name QwenPaw or omit its selection.
        chat.meta = {"runtime_context": {"backend": backend}}
        assert client.post(PATH, json=body).status_code == 409
        voice_app.ref.admit.assert_not_awaited()


def test_voice_uses_the_chat_selection_over_the_agent_default(voice_app):
    ws, chat = voice_app.ws, voice_app.chat
    ws.config.backend = "codex"
    ws.transcript_store.read_provider_state = Mock(
        return_value={
            "has_history": False,
            "binding": None,
            "has_failed_delivery": False,
        },
    )

    async def edit(chat_id, change):
        assert chat_id == chat.id
        chat.meta = {"runtime_context": change({})}
        return chat

    ws.chat_manager.edit_runtime_context = edit
    with TestClient(voice_app.app) as client:
        assert not client.get(CAPS).json()["enabled"]
        assert client.get(CAPS + "?harness=qwenpaw").json()["enabled"]
        body = {
            **voice_app.body,
            "expected_session_backend": "qwenpaw",
            "session_backend": {"backend_id": "qwenpaw"},
        }
        assert client.post(PATH, json=body).status_code == 200
        state = voice_app.app.state
        grant = state.voice_grants[""]
        assert chat.meta["runtime_context"]["backend"] == "qwenpaw"
        client.portal.call(grant.check, state)
        ws.config.backend = "qoder"
        client.portal.call(grant.check, state)
        chat.meta["runtime_context"]["backend"] = "codex"
        with pytest.raises(PermissionError):
            client.portal.call(grant.check, state)


def test_grants_are_scoped_single_use_and_replaced(monkeypatch, voice_app):
    chat, ws = voice_app.chat, voice_app.ws

    async def serve(socket, grant, _process):
        await grant.check(socket.app.state)
        await socket.send_json({"type": "ready"})
        await socket.receive_json()

    monkeypatch.setattr(routes, "_serve", serve)
    with TestClient(voice_app.app) as client:

        def issue():
            return client.post(PATH, json=voice_app.body)

        def stream(row):
            return client.websocket_connect(
                f"{PATH}/{row['session_id']}/stream",
            )

        def rejected(row, token):
            with stream(row) as sock, pytest.raises(WebSocketDisconnect):
                sock.send_json({"type": "auth", "token": token})
                sock.receive_json()

        chat.user_id = "other"
        assert issue().status_code == 404
        chat.user_id = "default"
        chat.archived_at = chat.created_at
        assert issue().status_code == 404
        chat.archived_at = None
        first, second = issue().json(), issue().json()
        rejected(first, first["token"])
        rejected(second, "incorrect")
        with stream(second) as sock:
            sock.send_json({"type": "auth", "token": second["token"]})
            assert sock.receive_json() == {"type": "ready"}
            rejected(second, second["token"])
            sock.send_json({"type": "stop"})
        rejected(second, second["token"])
        third = issue().json()
        # The chat was cleared before the call connected.
        ws.transcript_store.read_current_usage.return_value = (1, None)
        rejected(third, third["token"])
        ws.config.backend = "other"
        assert issue().status_code == 409
        # The settings page still lists the models, for the other agents.
        shown = client.get(CAPS).json()
        assert shown["enabled"] is False
        assert [m["model"] for m in shown["models"]] == [QWEN]
        assert (shown["provider_id"], shown["model"]) == ("dashscope", QWEN)


# Transport


def asked(app, peer="", **forwarded):
    """A request for a call that the middleware let in without a login."""
    return SimpleNamespace(
        app=app,
        state=SimpleNamespace(),
        client=SimpleNamespace(host=peer) if peer else None,
        headers={
            name.replace("_", "-"): value for name, value in forwarded.items()
        },
    )


class Browser:
    """The browser's end of a stream, without a server."""

    def __init__(self, app, token):
        self.app = app
        self.client = SimpleNamespace(host="127.0.0.1")
        self.url = SimpleNamespace(hostname="127.0.0.1")
        self.headers = {"origin": "http://127.0.0.1:8088"}
        self.frames = asyncio.Queue()
        self.sent = asyncio.Queue()
        self.code = None
        self.full = False  # its buffers, so that no write ever returns
        self.tried = []  # what was sent since then
        self.frames.put_nowait(json.dumps({"type": "auth", "token": token}))

    async def accept(self):
        return None

    async def receive_json(self):
        return json.loads(await self.frames.get())

    async def receive(self):
        frame = await self.frames.get()
        if frame is None:
            return {"type": "websocket.disconnect", "code": 1006}
        kind = "bytes" if isinstance(frame, bytes) else "text"
        return {"type": "websocket.receive", kind: frame}

    async def _take(self, data):
        if self.full:
            self.tried.append(data)
            await asyncio.Event().wait()

    async def send_json(self, data):
        await self._take(data)
        self.sent.put_nowait(data)

    async def send_bytes(self, data):
        await self._take(data)

    async def close(self, code):
        assert self.code is None  # a call is closed only once
        await self._take(code)
        self.code = code

    async def expect(self, kind):
        while True:
            data = await asyncio.wait_for(self.sent.get(), 2)
            if data["type"] == kind:
                return data


@pytest.fixture
def connect(voice_app, monkeypatch):
    worker = AsyncMock()
    worker.call.return_value = {"protocol": 4}
    worker.register_method = Mock()
    worker.health = {"state": "ready", "component_state": "ready"}
    worker.health_snapshot = lambda: worker.health
    monkeypatch.setattr(routes, "PluginProcess", lambda: worker)
    monkeypatch.setattr(routes, "_launch", lambda *_: None)
    request = asked(voice_app.app)

    async def run(request=request):
        row = await routes.create(routes.StartCall(**voice_app.body), request)
        browser = Browser(voice_app.app, row["token"])
        task = asyncio.create_task(routes.stream(browser, row["session_id"]))
        run.ready = await browser.expect("ready")
        return browser, task

    run.worker = worker
    return run


@pytest.mark.parametrize("read_error", [False, True])
async def test_plugin_receives_separate_context_sources(
    voice_app,
    connect,
    read_error,
):
    ws = voice_app.ws
    context = [
        {"role": "user", "content": f"typed {i}"} for i in range(50)
    ] + [
        {"role": "assistant", "content": "长" * 1800 + "末尾修改"},
        {"role": "tool", "content": "tool output"},
        {"role": "user", "content": "token=private-password " + "a" * 1400},
    ]
    ws.session.get_session_state_dict.return_value = {
        "agent": {
            "scroll": {
                "continuation_summary": {
                    "covered_seq": [1, 7],
                    "active_task": "Review release notes",
                    "status": "in_progress",
                },
            },
            "state": {"context": context},
        },
    }
    ws.transcript_store.recent_text_by_prefix.return_value = [
        ("u", "user", "old speech"),
        ("a", "assistant", "spoken response"),
    ]
    if read_error:
        ws.transcript_store.recent_text_by_prefix.side_effect = OSError()
    browser, task = await connect()
    history = connect.worker.call.await_args.args[1]["history"]
    if not read_error:
        speech = history[-1]
        assert (
            "USER: old speech\nASSISTANT: spoken response" in speech["content"]
        )
        assert speech["role"] == "user"
        history = history[:-1]
    # The summary is only sent once it is turned on.
    start, *recent, end = history
    assert "Review release notes" not in str(history)
    assert start["role"] == end["role"] == "developer"
    assert len(recent) == 10
    assert recent[0] == {"role": "user", "content": "typed 41"}
    assert recent[-1] == {
        "role": "assistant",
        "content": "长" * 1196 + "末尾修改",
    }
    assert end["content"].startswith("</recent_background_task_conversation>")
    browser.frames.put_nowait('{"type": "stop"}')
    await asyncio.wait_for(task, 2)


@pytest.mark.parametrize("frame", ['{"type": "stop"}', None, "{"])
async def test_hanging_up_before_ready_never_reaches_the_provider(
    connect,
    voice_app,
    frame,
):
    worker = connect.worker
    worker.call.return_value = {"protocol": 4}
    worker.health = {"state": "starting", "component_state": "starting"}
    request = asked(voice_app.app)
    row = await routes.create(routes.StartCall(**voice_app.body), request)
    browser = Browser(voice_app.app, row["token"])
    task = asyncio.create_task(routes.stream(browser, row["session_id"]))
    await asyncio.sleep(0.05)
    assert not task.done()
    browser.frames.put_nowait(frame)
    await asyncio.wait_for(task, 2)
    worker.call.assert_not_awaited()
    worker.stop.assert_awaited_once()
    assert browser.code == 1000 and browser.sent.empty()
    assert not routes._grants(voice_app.app.state)


async def test_stop_waits_for_every_accepted_audio_frame(connect):
    browser, task = await connect()
    opened = connect.worker.call.await_args.args[1]
    assert opened["api_key"] == "provider-secret"
    assert opened["model"] == QWEN and opened["language"] == "en"
    release = asyncio.Event()
    received = []

    async def upload(_method, frame, **_):
        if _method != "voice.audio":
            return {}
        await release.wait()
        received.append(frame)

    connect.worker.call.side_effect = upload
    for frame in (b"ab", '{"type": "input.discard"}', b"cd"):
        browser.frames.put_nowait(frame)
    browser.frames.put_nowait('{"type": "stop"}')
    await asyncio.sleep(0.05)
    assert not task.done()
    release.set()
    await asyncio.wait_for(task, 2)
    assert received == [{"pcm": "YWI="}, {"discard": True}, {"pcm": "Y2Q="}]
    assert browser.code == 1000
    connect.worker.stop.assert_awaited_once()


CLIP = [
    {"type": "output.start", "id": "c"},
    {
        "type": "output.transcript",
        "id": "c",
        "text": "Bye",
        "sources": ["p"],
        "parts": [["p", "Bye"]],
    },
    {"type": "output.audio", "id": "c", "pcm": "AQI="},
]


@pytest.mark.parametrize("end", ["stop", "offline", "timeout", "switch"])
async def test_hanging_up_takes_the_last_words_of_the_worker(
    voice_app,
    connect,
    monkeypatch,
    end,
):
    """GPT-Live keeps words for 0.6 s, to join them into one utterance."""
    rows, worker, submit = [], connect.worker, AsyncMock()

    async def save(_self, _workspace, new, _key):
        rows.append(new)
        return True

    monkeypatch.setattr(Conversation, "save", save)
    monkeypatch.setattr(VoiceDialogue, "submit", submit)
    worker.call.return_value = {"protocol": 4}
    browser, task = await connect()
    event = worker.register_method.call_args.args[1]
    words = {"turn": "t", "text": "goodbye", "generation": 0}
    entry = {"role": "user", "text": "goodbye", "sources": ["t"]}
    handoff = {
        "event_id": "e",
        "reply": "r",
        "generation": 0,
        "missing": False,
    }

    async def finish(method, _params, timeout):
        if method == "voice.finish":
            # The reply comes once every event of it was acknowledged.
            await event({"type": "input.final", **words})
            await event({"type": "handoff", **handoff, "entries": [entry]})
            for clip in CLIP:  # which nobody hears any more
                await event(clip)
            if end == "timeout":
                assert timeout == realtime_voice.FINISH_SECONDS == 1
                raise TimeoutError
        return {}

    worker.call.side_effect = finish
    if end == "switch":
        voice_app.chat.meta = {"runtime_context": {"backend": "external"}}
    else:
        browser.frames.put_nowait(
            None if end == "offline" else '{"type": "stop"}'
        )
    await asyncio.wait_for(task, 3)
    asked = [c.args[0] for c in worker.call.await_args_list]
    assert asked.count("voice.finish") == 1
    assert rows == [("user", "goodbye", False)]
    # Only the chat gets them, and they start no work.
    submit.assert_not_awaited()
    assert browser.sent.empty()
    assert browser.code == (1011 if end == "switch" else 1000)
    worker.stop.assert_awaited_once()


@pytest.mark.parametrize("end", ["stop", "offline"])
async def test_a_call_is_ending_once_the_browser_stopped_or_left(
    connect,
    monkeypatch,
    end,
):
    """The worker's events go on while the host lets go of the input."""
    rows, worker, submit = [], connect.worker, AsyncMock()

    async def save(_self, _workspace, new, _key):
        rows.append(new)
        return True

    monkeypatch.setattr(Conversation, "save", save)
    monkeypatch.setattr(VoiceDialogue, "submit", submit)
    worker.call.return_value = {"protocol": 4}
    browser, task = await connect()
    event = worker.register_method.call_args.args[1]
    busy, release = asyncio.Event(), asyncio.Event()
    entry = {"role": "user", "text": "goodbye", "sources": ["t"]}
    late = [
        {"type": "input.final", "turn": "t", "text": "goodbye"},
        {"type": "handoff", "event_id": "e", "reply": "r", "missing": False},
        *CLIP,
    ]

    async def arrive():
        for item in late:
            await event({"generation": 0, "entries": [entry], **item})

    async def upload(method, _frame, **_):
        if method == "voice.audio":
            busy.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await arrive()  # while the jobs of the call are cancelled
                raise
        return {}

    worker.call.side_effect = upload
    browser.frames.put_nowait(b"ab")
    await asyncio.wait_for(busy.wait(), 2)
    if end == "stop":
        browser.frames.put_nowait('{"type": "stop"}')
        await asyncio.sleep(0.05)
        assert not task.done()  # the frame is still being uploaded
        await arrive()
        release.set()
    else:
        browser.frames.put_nowait(None)
    await asyncio.wait_for(task, 2)
    # The words are kept. They start no work, and nothing of it was played.
    submit.assert_not_awaited()
    assert rows == [("user", "goodbye", False)]
    assert browser.sent.empty() and browser.code == 1000


# A browser that takes no more messages


@pytest.fixture
def ending(connect, monkeypatch):
    """What a call stores as it ends, with every limit cut short."""
    turns, submit = {}, AsyncMock()

    async def save(_self, _workspace, row, key):
        turns[key] = row  # none yet if it only keeps a place
        return True

    monkeypatch.setattr(Conversation, "save", save)
    monkeypatch.setattr(VoiceDialogue, "submit", submit)
    monkeypatch.setattr(realtime_voice, "WRITE_SECONDS", 0.4)
    monkeypatch.setattr(routes, "STALLED_SECONDS", 0.2)
    monkeypatch.setattr(routes, "CLOSE_SECONDS", 0.2)

    async def finish(method, _params, **_):
        if method == "voice.finish":
            words = {"turn": "t", "text": "last words", "generation": 0}
            entry = {"role": "user", "text": "last words", "sources": ["t"]}
            handoff = {"event_id": "e", "reply": "r", "generation": 0}
            for item in (
                {"type": "input.final", **words},
                {
                    "type": "handoff",
                    **handoff,
                    "missing": False,
                    "entries": [entry],
                },
            ):
                await connect.worker.register_method.call_args.args[1](item)
        return {"protocol": 4}

    connect.worker.call.side_effect = finish
    return SimpleNamespace(
        rows=lambda: [row for row in turns.values() if row],
        submit=submit,
    )


STOP = '{"type": "stop"}'
HEARD = '{"type": "output.done", "id": "c", "played": "all"}'


@pytest.mark.parametrize("kind", ["audio", "json"])
@pytest.mark.parametrize("sent", [[STOP], [HEARD, STOP], [HEARD], []])
async def test_a_call_ends_in_time_if_the_browser_takes_nothing(
    connect,
    ending,
    kind,
    sent,
):
    """Closing the player reports what was heard before the stop."""
    browser, task = await connect()
    event = connect.worker.register_method.call_args.args[1]
    for clip in CLIP:
        await event(clip)
    browser.full = True
    blocked = {
        "audio": CLIP[-1],
        "json": {"type": "notice", "message": "Slow down."},
    }[kind]
    question = {"turn": "q", "text": "question", "generation": 0}
    events = asyncio.gather(  # as many as the worker has on their way
        *(event(blocked) for _ in range(7)),
        event({"type": "input.final", **question}),
    )
    while not browser.tried:
        await asyncio.sleep(0)
    for frame in sent:
        browser.frames.put_nowait(frame)
    started = time.monotonic()
    await asyncio.wait_for(task, 3)
    assert time.monotonic() - started < 2  # one write, a moment, one close
    assert await events == [{}] * 8  # each was handled to its end
    assert ending.rows() == [
        ("assistant", "Bye", HEARD not in sent),
        ("user", "question", False),
        ("user", "last words", False),
    ]
    ending.submit.assert_not_awaited()
    # The message that blocked and the end of the call, once each.
    assert len(browser.tried) == 2 and browser.code is None
    assert browser.tried[1] == (1000 if STOP in sent else 1011)
    connect.worker.stop.assert_awaited_once()


async def test_a_connection_with_full_buffers_keeps_the_last_words(
    voice_app,
    connect,
    ending,
    monkeypatch,
):
    """The real server and client. Only the worker is simulated."""
    ended, close = asyncio.Event(), routes._close

    async def closing(*args):
        await close(*args)
        ended.set()

    monkeypatch.setattr(routes, "_close", closing)
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    listener.bind(("127.0.0.1", 0))
    config = uvicorn.Config(voice_app.app, log_level="error", lifespan="off")
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    row = await routes.create(
        routes.StartCall(**voice_app.body),
        asked(voice_app.app),
    )
    client = await dial(
        f"ws://127.0.0.1:{listener.getsockname()[1]}{PATH}"
        f"/{row['session_id']}/stream",
        max_queue=1,  # it reads no further than this
        compression=None,
        ping_interval=None,
        close_timeout=0.1,
    )
    try:
        await client.send(json.dumps({"type": "auth", "token": row["token"]}))
        assert json.loads(await client.recv()) == {"type": "ready"}
        event = connect.worker.register_method.call_args.args[1]
        for clip in CLIP:
            await event(clip)
        audio = {**CLIP[-1], "pcm": base64.b64encode(bytes(2**17)).decode()}
        for _ in range(200):
            blocked = asyncio.create_task(event(audio))
            await asyncio.wait({blocked}, timeout=0.1)
            if not blocked.done():
                break
        assert not blocked.done()
        await client.send(HEARD)
        await client.send(STOP)
        await asyncio.wait_for(ended.wait(), 3)
        assert await blocked == {}
    finally:
        client.transport.abort()
        server.should_exit = True
        await asyncio.wait_for(serving, 5)
    assert ending.rows() == [
        ("assistant", "Bye", False),
        ("user", "last words", False),
    ]
    ending.submit.assert_not_awaited()
    connect.worker.stop.assert_awaited_once()


async def test_unloading_just_as_the_call_ends_still_stops_the_worker(
    connect,
    monkeypatch,
):
    async def serve(socket, _grant, _process):
        await socket.send_json({"type": "ready"})
        asyncio.get_running_loop().call_soon(asyncio.current_task().cancel)

    monkeypatch.setattr(routes, "_serve", serve)
    browser, task = await connect()
    await asyncio.wait_for(task, 2)
    connect.worker.stop.assert_awaited_once()
    assert browser.code == 1000


@pytest.mark.parametrize("stuck", ["browser", "worker"])
async def test_neither_end_of_a_call_waits_for_the_other(
    voice_app,
    connect,
    ending,
    stuck,
):
    release, using = asyncio.Event(), []

    @contextmanager
    def invocation():
        using.append(True)
        yield
        using.clear()

    async def stop():
        assert ending.rows() == [("user", "last words", False)]
        if stuck == "worker":  # which finishes even if it is cancelled
            await run_async_to_completion(release.wait())
            raise RuntimeError("still running")

    voice_app.ref.invocation = invocation
    connect.worker.stop.side_effect = stop
    browser, task = await connect()
    browser.full = stuck == "browser"
    browser.frames.put_nowait(STOP)
    await asyncio.sleep(0.05)
    connect.worker.stop.assert_awaited_once()
    assert not task.done()
    if stuck == "worker":
        assert browser.code == 1000
        task.cancel()  # the plugin is being unloaded, and waits as well
        await asyncio.sleep(0.05)
        assert not task.done() and using
        release.set()
    await asyncio.wait_for(task, 2)
    assert not using and not routes._grants(voice_app.app.state)


@pytest.fixture
async def stalled(connect):
    """A call whose worker is busy with the first of its audio frames."""
    connect.worker.call.return_value = {"protocol": 4}
    browser, task = await connect()
    busy = asyncio.Event()
    stall = SimpleNamespace(
        browser=browser,
        task=task,
        release=asyncio.Event(),
        received=[],
        error=None,
    )

    async def upload(_method, frame, **_):
        if _method != "voice.audio":
            return {}
        stall.received.append(frame)
        busy.set()
        await stall.release.wait()
        if stall.error:
            raise stall.error
        return {}

    connect.worker.call.side_effect = upload
    browser.frames.put_nowait(b"\0\0")
    await asyncio.wait_for(busy.wait(), 2)
    return stall


def pcm(number):
    return number.to_bytes(2, "little")


DISCARD = json.dumps({"type": "input.discard"})


async def test_stop_still_drains_audio_after_a_browser_write_times_out(
    stalled,
    connect,
    monkeypatch,
):
    """The stop behind a playback receipt has its own upload deadline."""
    monkeypatch.setattr(realtime_voice, "WRITE_SECONDS", 0.05)
    monkeypatch.setattr(routes, "STALLED_SECONDS", 0.05)
    monkeypatch.setattr(routes, "DRAIN_SECONDS", 1)
    browser = stalled.browser
    event = connect.worker.register_method.call_args.args[1]
    await event(CLIP[0])
    browser.full = True
    blocked = asyncio.create_task(event(CLIP[-1]))
    await asyncio.sleep(0)
    browser.frames.put_nowait(pcm(1))
    browser.frames.put_nowait(HEARD)
    browser.frames.put_nowait(STOP)
    await asyncio.wait_for(blocked, 1)
    browser.full = False
    # Upload resumes after the time allowed to read the stop.
    await asyncio.sleep(0.15)
    stalled.release.set()
    await asyncio.wait_for(stalled.task, 2)
    assert stalled.received == [
        {"pcm": base64.b64encode(pcm(i)).decode()} for i in (0, 1)
    ]
    assert browser.code == 1000


async def test_a_full_queue_drops_only_new_audio(stalled):
    limit, frames = routes.INPUT_FRAMES, stalled.browser.frames
    assert limit == 256
    for number in range(1, limit + 3):  # the last two find no room
        frames.put_nowait(pcm(number))
    frames.put_nowait(DISCARD)
    frames.put_nowait(DISCARD)  # no intervening audio, still one boundary
    await asyncio.sleep(0.05)
    assert len(stalled.received) == 1
    stalled.release.set()
    await asyncio.sleep(0.05)
    frames.put_nowait(pcm(999))
    frames.put_nowait('{"type": "stop"}')
    await asyncio.wait_for(stalled.task, 2)
    kept = [*range(limit + 1), 999]
    audio = [
        {"pcm": base64.b64encode(pcm(number)).decode()} for number in kept
    ]
    assert stalled.received == [
        *audio[:-1],
        {"discard": True},
        audio[-1],
    ]
    assert stalled.browser.code == 1000


@pytest.mark.parametrize(
    ("end", "code"),
    [("offline", 1000), ("worker", 1011)],
)
async def test_a_call_with_a_full_queue_still_ends(stalled, end, code):
    for number in range(routes.INPUT_FRAMES + 1):
        stalled.browser.frames.put_nowait(pcm(number))
    if end == "offline":
        stalled.browser.frames.put_nowait(None)
    else:
        stalled.browser.frames.put_nowait(DISCARD)
        await asyncio.sleep(0.05)
        stalled.error = ConnectionError("worker lost")
        stalled.release.set()
    await asyncio.wait_for(stalled.task, 2)
    assert stalled.browser.code == code
    assert len(stalled.received) == 1


async def test_hanging_up_waits_only_so_long_for_a_stalled_upload(
    stalled,
    monkeypatch,
):
    monkeypatch.setattr(routes, "DRAIN_SECONDS", 0.1)
    for number in range(routes.INPUT_FRAMES + 1):
        stalled.browser.frames.put_nowait(pcm(number))
    # Repeated mutes must not block the listener behind a stalled upload.
    for _ in range(routes.INPUT_FRAMES):
        stalled.browser.frames.put_nowait(DISCARD)
    stalled.browser.frames.put_nowait('{"type": "stop"}')
    await asyncio.wait_for(stalled.task, 2)
    assert stalled.browser.code == 1000
    assert len(stalled.received) == 1


@pytest.fixture
def provider(voice_app, monkeypatch, tmp_path):
    """A real worker process, connected to a provider on this machine."""
    app = voice_app.app
    root = tmp_path / "worker"
    root.mkdir()
    copy_worker_sources(root)
    app.state.plugin_loader = SimpleNamespace(
        get_loaded_plugin=lambda _: SimpleNamespace(
            source_path=root,
            enabled=True,
        ),
        _dependency_environment=lambda: (
            PluginLoader._dependency_environment(None)
        ),
    )
    process, launch = routes.PluginProcess(), routes._launch
    monkeypatch.setattr(routes, "PluginProcess", lambda: process)
    received = asyncio.Queue()

    # Exercise the real process and network stack. Only the first RPC
    # waits, either before sending a frame or before acknowledging it.
    (root / "delayed.py").write_text(
        """\
import asyncio
from live import LiveWorker


class DelayedWorker(LiveWorker):
    async def audio(self, params, request):
        before = self.config.pop("before", 0)
        after = self.config.pop("after", 0)
        if before:
            await asyncio.sleep(before)
        result = await super().audio(params, request)
        if after:
            await asyncio.sleep(after)
        return result
""",
    )

    async def answer(ws):
        async for raw in ws:
            msg = json.loads(raw)
            if msg["type"] == "session.update":
                reply = {"type": "session.updated", "session": msg["session"]}
                await ws.send(json.dumps(reply))
            elif msg["type"].startswith("session.input_audio."):
                kind = msg["type"].rsplit(".", 1)[1]
                audio = msg.get("audio")
                received.put_nowait(base64.b64decode(audio) if audio else kind)

    @asynccontextmanager
    async def run(position, seconds):
        async with serve(answer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            url = f"ws://127.0.0.1:{port}/api-ws/v1/realtime?model=live"
            monkeypatch.setattr(
                routes,
                "_launch",
                lambda *args: replace(
                    launch(*args),
                    entrypoint="delayed:DelayedWorker",
                    config={"url": url, position: seconds},
                ),
            )
            request = asked(app)
            row = await routes.create(
                routes.StartCall(**voice_app.body),
                request,
            )
            browser = Browser(app, row["token"])
            task = asyncio.create_task(
                routes.stream(browser, row["session_id"]),
            )
            try:
                ready = await asyncio.wait_for(browser.sent.get(), 22)
                assert ready["type"] == "ready"
                yield browser, task
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    return SimpleNamespace(
        run=run,
        received=received,
        process=process,
    )


@pytest.mark.parametrize("position", ["before", "after"])
async def test_a_pause_of_the_upload_keeps_the_call_and_its_order(
    provider,
    position,
):
    async with provider.run(position, 2.5) as (browser, task):
        for frame in (pcm(1), pcm(2), DISCARD, pcm(3)):
            browser.frames.put_nowait(frame)
        async with asyncio.timeout(8):
            sent = [await provider.received.get() for _ in range(5)]
        browser.frames.put_nowait('{"type": "stop"}')
        await asyncio.wait_for(task, 8)
    assert sent == [pcm(1), pcm(2), "mute", "unmute", pcm(3)]
    assert provider.received.empty()  # so nothing was sent again
    assert browser.code == 1000
    assert not provider.process.health_snapshot()["unknown_outcomes"]


async def test_a_worker_that_takes_no_input_any_more_ends_the_call(
    provider,
    monkeypatch,
):
    monkeypatch.setattr(routes, "UPLOAD_SECONDS", 0.3)
    async with provider.run("before", 60) as (browser, task):
        for frame in (pcm(1), pcm(2)):
            browser.frames.put_nowait(frame)
        await asyncio.wait_for(task, 8)
    assert browser.code == 1011
    assert provider.received.empty()  # nor did the second frame overtake


async def test_a_stop_that_the_provider_does_not_get_keeps_the_call(connect):
    """GPT-Live cannot be told while the upload has the connection."""
    browser, task = await connect()
    interrupted = asyncio.Event()

    async def stuck(method, _params, **_):
        if method == "voice.interrupt":
            interrupted.set()
            raise CallUnknown("1", method, 1)
        return {}

    connect.worker.call.side_effect = stuck
    browser.frames.put_nowait('{"type": "interrupt"}')
    browser.frames.put_nowait(b"ab")
    await asyncio.wait_for(interrupted.wait(), 2)
    browser.frames.put_nowait('{"type": "stop"}')
    await asyncio.wait_for(task, 2)
    assert browser.code == 1000
    methods = [c.args[0] for c in connect.worker.call.await_args_list]
    assert methods[1:3] == ["voice.interrupt", "voice.audio"]


async def test_typed_runs_are_followed_during_the_call(
    voice_app, connect, monkeypatch
):
    chat_id = voice_app.chat.id
    sessions = voice_app.ws.sessions
    browser, task = await connect()
    assert chat_id in sessions._input_observers
    browser.frames.put_nowait('{"type": "stop"}')
    await asyncio.wait_for(task, 2)
    assert chat_id not in sessions._input_observers


@pytest.mark.parametrize(
    ("event", "code"),
    [("offline", 1000), ("frame", 1011), ("worker", 1011), ("revoked", 1011)],
)
async def test_call_ends_with_its_transport_worker_or_grant(
    voice_app,
    connect,
    event,
    code,
):
    browser, task = await connect()
    if event == "offline":
        browser.frames.put_nowait(None)
    elif event == "frame":
        browser.frames.put_nowait(b"x" * 700)
    elif event == "worker":
        connect.worker.health["component_state"] = "failed"
    else:
        voice_app.chat.archived_at = voice_app.chat.created_at
    await asyncio.wait_for(task, 3)
    assert browser.code == code
    assert not voice_app.app.state.voice_grants
    connect.worker.stop.assert_awaited_once()


@pytest.mark.parametrize("change", ["disable", "hide", "endpoint", "model"])
async def test_call_ends_when_its_voice_selection_is_revoked(
    voice_app, connect, change
):
    browser, task = await connect()
    provider = voice_app.provider
    if change == "disable":
        provider.enabled = False
    elif change == "hide":
        provider.hidden_model_ids = [QWEN]
    elif change == "endpoint":
        provider.base_url = "https://example.cn-beijing.maas.aliyuncs.com"
    else:
        # Two models can have the very same transport URL.
        other = "qwen-audio-4.0-realtime"
        provider.extra_models.append(
            ModelInfo(id=other, name="Other", source="user")
        )
        voice_app.ref.spec = voice_spec("dashscope", other)
    await asyncio.wait_for(task, 3)
    assert browser.code == 1011
    assert not voice_app.app.state.voice_grants
    connect.worker.stop.assert_awaited_once()


@pytest.mark.parametrize("opened", [{}, {"protocol": 3}])
async def test_an_older_worker_cannot_open_a_call(voice_app, connect, opened):
    connect.worker.call.return_value = opened
    request = asked(voice_app.app)
    row = await routes.create(routes.StartCall(**voice_app.body), request)
    browser = Browser(voice_app.app, row["token"])
    stream = routes.stream(browser, row["session_id"])
    await asyncio.wait_for(stream, 3)
    assert browser.code == 1011 and browser.sent.empty()  # never "ready"
    assert connect.worker.call.await_args.args[1]["protocol"] == 4
    connect.worker.stop.assert_awaited_once()


async def test_a_report_is_never_lost_and_never_handled_twice():
    wake, release = asyncio.Event(), asyncio.Event()
    running, most, count = 0, 0, 0

    async def refresh():
        nonlocal running, most, count
        running, count = running + 1, count + 1
        most = max(most, running)
        await release.wait()
        running -= 1

    call = SimpleNamespace(dialogue=SimpleNamespace(wake=wake))
    call.refresh = refresh
    task = asyncio.create_task(routes._follow(call))
    await asyncio.sleep(0.02)
    assert not count  # nothing was reported
    wake.set()
    await asyncio.sleep(0.02)
    for _ in range(3):
        wake.set()  # while it is still busy with the first one
    release.set()
    await asyncio.sleep(0.02)
    assert (count, most) == (2, 1) and not wake.is_set()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_new_call_replaces_the_previous_one(voice_app, connect):
    old, old_task = await connect()
    new, new_task = await connect()
    await asyncio.wait_for(old_task, 2)
    assert old.code == 1000 and not new_task.done()
    assert len(voice_app.app.state.voice_grants) == 1
    assert not voice_app.app.state.voice_attempts  # none is being made
    new.frames.put_nowait('{"type": "stop"}')
    await asyncio.wait_for(new_task, 2)


async def test_an_overtaken_request_cannot_end_the_newer_call(
    voice_app,
    connect,
):
    """The user hung up while the request was under way, and called again."""
    admit = voice_app.ref.admit
    held, release = asyncio.Event(), asyncio.Event()

    async def hold():
        held.set()
        await release.wait()

    voice_app.ref.admit = hold
    request = asked(voice_app.app)
    body = routes.StartCall(**voice_app.body)
    abandoned = asyncio.create_task(routes.create(body, request))
    await held.wait()
    voice_app.ref.admit = admit
    browser, task = await connect()
    grant = voice_app.app.state.voice_grants[""]
    release.set()
    with pytest.raises(HTTPException) as refused:
        await abandoned
    assert refused.value.status_code == 409
    assert voice_app.app.state.voice_grants[""] is grant
    assert not task.cancelling() and not voice_app.app.state.voice_attempts
    browser.frames.put_nowait('{"type": "stop"}')
    await asyncio.wait_for(task, 2)


# Grants that end without a call ending them


@pytest.fixture
def security(monkeypatch):
    """Everybody has to log in, except one host behind one proxy."""
    settings = SimpleNamespace(
        login=True,
        allow_no_auth_hosts=["192.0.2.7"],
        trusted_proxies=["10.0.0.1"],
    )

    def cached():
        networks = auth._parse_networks(settings.trusted_proxies)
        return SimpleNamespace(security=settings), networks

    monkeypatch.setattr(auth, "is_auth_enabled", lambda: settings.login)
    monkeypatch.setattr(auth, "has_registered_users", lambda: True)
    monkeypatch.setattr(auth, "_get_config_cached", cached)
    return settings


@pytest.mark.parametrize("change", ["host", "proxy", "login"])
async def test_a_grant_without_a_login_ends_with_what_allowed_it(
    voice_app,
    security,
    change,
):
    state = voice_app.app.state
    if change == "login":
        security.login = False  # nobody has to log in yet
        request = asked(voice_app.app, "203.0.113.9")
        kept = ("203.0.113.9", {})
    else:
        proxied = {"x_forwarded_for": "192.0.2.7"}
        request = asked(voice_app.app, "10.0.0.1", **proxied)
        kept = ("10.0.0.1", {"x-forwarded-for": "192.0.2.7"})
    request.headers.update(authorization="Bearer secret", cookie="secret")
    await routes.create(routes.StartCall(**voice_app.body), request)
    grant = state.voice_grants[""]
    # Of the request, only where it came from is kept.
    assert (grant.login, grant.exemption) == ("", kept)
    await grant.check(state)
    if change == "host":
        security.allow_no_auth_hosts.remove("192.0.2.7")
    elif change == "proxy":  # so the proxy itself is the client now
        security.trusted_proxies.clear()
    else:
        security.login = True
    with pytest.raises(PermissionError):
        await grant.check(state)


@pytest.mark.parametrize("when", ["before the connection", "during the call"])
async def test_a_withdrawn_exemption_ends_the_call(
    voice_app,
    connect,
    security,
    when,
):
    request = asked(voice_app.app, "192.0.2.7")
    if when == "during the call":
        browser, task = await connect(request)
        security.allow_no_auth_hosts.clear()
    else:
        row = await routes.create(routes.StartCall(**voice_app.body), request)
        security.allow_no_auth_hosts.clear()
        browser = Browser(voice_app.app, row["token"])
        task = asyncio.create_task(routes.stream(browser, row["session_id"]))
    await asyncio.wait_for(task, 3)
    assert browser.code == 1011
    assert not voice_app.app.state.voice_grants
    if when == "before the connection":  # so the provider was never reached
        connect.worker.call.assert_not_awaited()
        assert browser.sent.empty()


async def test_a_grant_that_no_call_took_is_dropped_when_it_expires(
    voice_app,
    monkeypatch,
):
    monkeypatch.setattr(routes, "TOKEN_SECONDS", 0.05)
    grants = routes._grants(voice_app.app.state)
    body = routes.StartCall(**voice_app.body)
    await routes.create(body, asked(voice_app.app))
    unused = weakref.ref(grants[""])
    await asyncio.sleep(0.2)
    gc.collect()
    # Nothing holds it any more, so neither its workspace nor its plugin.
    assert not grants and unused() is None


async def test_an_expired_grant_leaves_the_one_that_replaced_it(
    voice_app,
    monkeypatch,
):
    grants = routes._grants(voice_app.app.state)
    body, request = routes.StartCall(**voice_app.body), asked(voice_app.app)
    monkeypatch.setattr(routes, "TOKEN_SECONDS", 0.05)
    await routes.create(body, request)
    monkeypatch.setattr(routes, "TOKEN_SECONDS", 30)
    await routes.create(body, request)
    newer = grants[""]
    await asyncio.sleep(0.2)  # the first one has expired by now
    assert grants[""] is newer


async def test_a_call_goes_on_after_its_grant_expired(
    voice_app,
    connect,
    monkeypatch,
):
    monkeypatch.setattr(routes, "TOKEN_SECONDS", 0.3)
    grants = routes._grants(voice_app.app.state)
    browser, task = await connect()
    grant = grants[""]
    await asyncio.sleep(0.5)
    assert grant.expires < time.monotonic()
    assert grants[""] is grant and not task.done()
    browser.frames.put_nowait(b"ab")
    browser.frames.put_nowait('{"type": "stop"}')
    await asyncio.wait_for(task, 2)
    sent = [c.args for c in connect.worker.call.await_args_list]
    assert ("voice.audio", {"pcm": "YWI="}) in sent
    # The call removes it, as it does with one that has not expired.
    assert browser.code == 1000 and not grants


@pytest.mark.parametrize(
    "worker", ["live:LiveWorker", "gpt_live:OpenAILiveWorker"]
)
def test_every_worker_runs_on_the_host_packages(tmp_path, worker):
    """Also with the AgentScope copy that an older build left behind."""
    (tmp_path / "dist/live").mkdir(parents=True)
    env = SimpleNamespace(
        python_executable="python",
        support_root=tmp_path,
        dependency_paths=(tmp_path / "host",),
    )
    plugin = SimpleNamespace(source_path=tmp_path, enabled=True)
    loader = SimpleNamespace(
        get_loaded_plugin=lambda _: plugin,
        _dependency_environment=lambda: env,
    )
    endpoint = routes.LiveEndpoint("wss://x", worker, 16000)
    grant = SimpleNamespace(key="call", endpoint=endpoint)
    spec = routes._launch(loader, grant)
    assert spec.entrypoint == worker
    assert spec.dependency_paths == env.dependency_paths
