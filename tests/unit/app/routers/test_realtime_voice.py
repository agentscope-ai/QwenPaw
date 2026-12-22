# -*- coding: utf-8 -*-
"""Console, isolated worker and chat boundaries of a voice call."""
# pylint: disable=protected-access,redefined-outer-name

import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from qwenpaw.app import realtime_voice
from qwenpaw.app.chats.models import ChatSpec
from qwenpaw.app.realtime_voice import VoiceCall, history_text
from qwenpaw.app.routers import realtime_voice as routes
from qwenpaw.app.voice_dialogue import Conversation, VoiceDialogue
from qwenpaw.plugins.voice import VoiceSpec
from qwenpaw.providers.model_info import ModelInfo
from qwenpaw.providers.openai_provider import OpenAIProvider

QWEN = "qwen-audio-4.0-realtime-preview"
GPT = "gpt-live-1.2"
PATH = "/realtime-voice/sessions"
CAPS = "/realtime-voice/capabilities"


# History


def test_history_is_bounded_dialogue_text():
    context = [
        {"role": "system", "content": "private"},
        {"role": "tool", "content": "private"},
        {"role": "user", "name": "memory", "content": "private index"},
        {"role": "user", "name": "system", "content": "injected"},
        {"role": "user", "content": "token=private-password"},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_call", "text": "private"},
                {"type": "text", "text": "response"},
            ],
        },
        [{"role": "user", "content": "next"}],
    ]
    scroll = {}
    snapshot = {"agent": {"scroll": scroll, "state": {"context": context}}}
    dialogue = [
        {"role": "assistant", "content": "response"},
        {"role": "user", "content": "next"},
    ]
    assert history_text(None) == []
    assert history_text(snapshot) == dialogue
    scroll["continuation_summary"] = {
        "covered_seq": [1, 7],
        "active_task": "Review release notes",
        "status": "in_progress",
    }
    summary, *rest = history_text(snapshot)
    assert "Review release notes" in summary["content"] and rest == dialogue
    scroll["summary_update_failed"] = True
    assert history_text(snapshot) == dialogue
    context.extend([{"role": "user", "content": "x" * 9000}] * 50)
    assert sum(len(x["content"]) for x in history_text(snapshot)) <= 8000


# Provider selection and grants


@pytest.fixture
def voice_app(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(routes.router)
    chat = ChatSpec(session_id="s", user_id="default", channel="console")
    ws = SimpleNamespace(
        agent_id="agent",
        config=SimpleNamespace(backend="qwenpaw", language="en"),
        chat_manager=SimpleNamespace(get_chat=AsyncMock(return_value=chat)),
        transcript_store=SimpleNamespace(
            read_current_usage=Mock(return_value=None),
        ),
        session=SimpleNamespace(
            ensure_legacy_migrated=AsyncMock(),
            get_session_state_dict=AsyncMock(return_value={}),
        ),
        voice_context={},
    )
    ref = SimpleNamespace(
        admit=AsyncMock(),
        activate=AsyncMock(),
        spec=VoiceSpec(id="live", provider_id="dashscope", model=QWEN),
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
    voice_app.ref.spec = VoiceSpec(id="live", provider_id="openai", model=GPT)
    body = {**voice_app.body, "provider_id": "openai", "model": GPT}
    with TestClient(voice_app.app) as client:
        response = client.get(CAPS)
        assert "secret" not in response.text
        assert "https://" not in response.text
        assert {
            (m["provider_id"], m["model"]) for m in response.json()["models"]
        } == {("dashscope", QWEN), ("openai", GPT), ("gateway", GPT)}
        assert client.post(PATH, json=voice_app.body).status_code == 409
        assert client.post(PATH, json=body).json()["input_rate"] == 24000
        grant = voice_app.app.state.voice_grants[""]
        assert grant.endpoint.worker == routes.GPT_LIVE
        openai.base_url = "https://api.openai.com.invalid/v1"
        assert not client.get(CAPS).json()["configured"]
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
    endpoint = routes._live_endpoint(voice_app.provider, QWEN)
    assert (path in endpoint.url) if path else endpoint is None


def test_grants_are_scoped_single_use_and_replaced(monkeypatch, voice_app):
    chat, ws = voice_app.chat, voice_app.ws

    async def serve(socket, grant):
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
        assert client.get(CAPS).json()["enabled"] is False


# Transport


class Browser:
    """The browser's end of a stream, without a server."""

    def __init__(self, app, token):
        self.app = app
        self.frames = asyncio.Queue()
        self.sent = asyncio.Queue()
        self.code = None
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

    async def send_json(self, data):
        self.sent.put_nowait(data)

    async def close(self, code):
        self.code = code

    async def expect(self, kind):
        while True:
            data = await asyncio.wait_for(self.sent.get(), 2)
            if data["type"] == kind:
                return data


@pytest.fixture
def connect(voice_app, monkeypatch):
    worker = AsyncMock()
    worker.register_method = Mock()
    worker.health = {"state": "ready", "component_state": "ready"}
    worker.health_snapshot = lambda: worker.health
    monkeypatch.setattr(routes, "PluginProcess", lambda: worker)
    monkeypatch.setattr(routes, "_launch", lambda *_: None)
    request = SimpleNamespace(app=voice_app.app, state=SimpleNamespace())

    async def run():
        row = await routes.create(routes.StartCall(**voice_app.body), request)
        browser = Browser(voice_app.app, row["token"])
        task = asyncio.create_task(routes.stream(browser, row["session_id"]))
        await browser.expect("ready")
        return browser, task

    run.worker = worker
    return run


async def test_stop_waits_for_every_accepted_audio_frame(connect):
    browser, task = await connect()
    opened = connect.worker.call.await_args.args[1]
    assert opened["api_key"] == "provider-secret"
    assert opened["model"] == QWEN and opened["language"] == "en"
    release = asyncio.Event()
    received = []

    async def upload(_method, frame, **_):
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


async def test_a_new_call_replaces_the_previous_one(voice_app, connect):
    old, old_task = await connect()
    new, new_task = await connect()
    await asyncio.wait_for(old_task, 2)
    assert old.code == 1000 and not new_task.done()
    assert len(voice_app.app.state.voice_grants) == 1
    new.frames.put_nowait('{"type": "stop"}')
    await asyncio.wait_for(new_task, 2)


# Conversation


@pytest.fixture
def call(monkeypatch):
    ws = SimpleNamespace(voice_context={})
    chat = Conversation("agent", "chat", "session", "default", 0)
    dialogue = VoiceDialogue(ws, chat, False)
    dialogue.submit = AsyncMock(return_value=None)
    dialogue.saved = []

    async def save(_self, _workspace, rows):
        dialogue.saved.append(rows)
        return True

    monkeypatch.setattr(Conversation, "save", save)
    return VoiceCall(AsyncMock(), AsyncMock(), dialogue, AsyncMock())


async def say(call, turn, text, *, handoff=True, verified=True):
    await call.event({"type": "input.final", "turn": turn, "text": text})
    if handoff:
        await delegate(call, [turn], verified=verified)


async def delegate(call, turns, *, verified=True):
    await call.event(
        {
            "type": "handoff",
            "turns": turns,
            "reply": "reply-" + "".join(turns),
            "verified": verified,
        },
    )


async def speak(call, ident, text, played="all"):
    await call.event({"type": "output.start", "id": ident})
    await call.event({"type": "output.audio", "id": ident, "pcm": "AQI="})
    await call.event(
        {
            "type": "output.end",
            "id": ident,
            "text": text,
            "interrupted": False,
        },
    )
    if played:
        done = {"type": "output.done", "id": ident, "played": played}
        await call.control(done)


def sent(call, kind):
    messages = [c.args[0] for c in call.socket.send_json.await_args_list]
    return [m for m in messages if m["type"] == kind]


def feedback(call):
    return [c.args[1] for c in call.worker.call.await_args_list]


def submitted(call):
    return [c.args[0].text for c in call.dialogue.submit.await_args_list]


def age(call):
    for exchange in call.exchanges:
        exchange.touched -= realtime_voice.HANDOFF_WINDOW


async def test_request_keeps_the_users_words_and_earlier_speech(call):
    await say(call, "1", "What is 1.5 plus 1?", handoff=False)
    await speak(call, "a", "2.5")
    await say(call, "2", "Check the disk.")
    assert submitted(call) == ["Check the disk."]
    assert call.dialogue.submit.await_args.args[0].reply == "reply-2"
    assert call.dialogue.saved == [
        [("user", "What is 1.5 plus 1?", False), ("assistant", "2.5", False)],
    ]
    # The chat owns the request, so only its context is left to hand over.
    assert [x["content"] for x in call.dialogue.history()] == [
        "What is 1.5 plus 1?",
        "2.5",
    ]
    await speak(call, "b", "I will check it.")
    age(call)
    await call.refresh()
    assert len(call.dialogue.saved) == 1 and not call.exchanges
    call.socket.send_bytes.assert_awaited_with(b"\x01\x02")


async def test_speech_is_stored_once_it_can_no_longer_be_delegated(call):
    await say(call, "1", "Tell me a story.", handoff=False)
    await speak(call, "a", "Once upon a time", played=None)
    age(call)
    await call.refresh()
    assert not call.dialogue.saved  # still speaking
    await call.control({"type": "output.done", "id": "a", "played": "part"})
    await call.refresh()
    assert not call.dialogue.saved
    age(call)
    await call.refresh()
    story = ("assistant", "Once upon a time", True)
    assert call.dialogue.saved == [
        [("user", "Tell me a story.", False), story],
    ]
    # Muting ends the window. Hanging up does too.
    await say(call, "2", "hello", handoff=False)
    await call.control({"type": "input.discard"})
    await call.refresh()
    await say(call, "3", "password=hunter2hunter2", handoff=False)
    await say(call, "4", "bye", handoff=False)
    await speak(call, "b", "never heard", played="none")
    await call.close()
    assert [rows[0][1] for rows in call.dialogue.saved[1:]] == ["hello", "bye"]
    assert len(call.dialogue.saved[-1]) == 1


async def test_unverified_request_needs_the_users_confirmation(call):
    await say(call, "1", "Delete the draft.", verified=False)
    card = sent(call, "proposal")[-1]
    assert card["text"] == "Delete the draft."
    call.dialogue.submit.assert_not_awaited()
    await call.control({"type": "confirm", "command_id": "old"})
    call.dialogue.submit.assert_not_awaited()
    # Speaking again, even a "yes", withdraws the card.
    await say(call, "2", "Yes, approve it.", handoff=False)
    assert feedback(call)[-1]["kind"] == "question"
    confirm = {"type": "confirm", "command_id": card["command_id"]}
    await call.control(confirm)
    call.dialogue.submit.assert_not_awaited()
    await delegate(call, ["1", "2"], verified=False)
    confirm["command_id"] = sent(call, "proposal")[-1]["command_id"]
    age(call)
    await call.refresh()
    await call.control(confirm)
    await call.control(confirm)
    assert submitted(call) == ["Delete the draft.\nYes, approve it."]
    assert not call.dialogue.saved
    await say(call, "3", "And this.", verified=False)
    call.proposal.expiry = 0
    await call.refresh()
    assert len(sent(call, "proposal.closed")) == 3
    assert len(submitted(call)) == 1


@pytest.mark.parametrize(
    "text",
    ["/approve", "x" * 2001, "use password=hunter2hunter2"],
)
async def test_commands_secrets_and_long_text_are_refused(call, text):
    await say(call, "1", text)
    call.dialogue.submit.assert_not_awaited()
    assert "type it" in sent(call, "notice")[-1]["message"]
    assert feedback(call)[-1]["kind"] == "question"


async def test_missing_source_and_failed_submission_are_reported(call):
    await delegate(call, ["gone"])
    call.dialogue.submit.assert_not_awaited()
    assert "repeat" in sent(call, "notice")[-1]["message"]
    call.dialogue.submit.side_effect = RuntimeError("deleted")
    await say(call, "1", "Check the disk.")
    assert "not sent" in sent(call, "notice")[-1]["message"]
    assert call.dialogue.history()[0]["content"] == "Check the disk."
    await call.close()
    assert call.dialogue.saved == [[("user", "Check the disk.", False)]]


async def test_only_the_browser_can_change_the_approval_level(call):
    await call.event({"type": "session.settings", "approval_level": "off"})
    assert call.dialogue.approval_level is None
    await call.control(
        {"type": "session.settings", "approval_level": "strict"},
    )
    assert call.dialogue.approval_level == "STRICT"
    with pytest.raises(ValueError):
        await call.control(
            {"type": "session.settings", "approval_level": "root"},
        )


async def test_answers_and_approvals_are_announced_once(call, monkeypatch):
    requests = [SimpleNamespace(request_id="1", owner_agent_id="agent")]
    service = SimpleNamespace(
        get_pending_by_root_session=AsyncMock(return_value=requests),
    )
    monkeypatch.setattr(
        realtime_voice,
        "get_approval_service",
        lambda: service,
    )
    call.dialogue.poll = AsyncMock(return_value=None)
    call.dialogue.turn = SimpleNamespace(
        latest=SimpleNamespace(reply="reply"),
    )
    call.dialogue.answers.append(("reply", "Looking."))
    await speak(call, "a", "One moment", played=None)
    await call.refresh()
    assert [f["kind"] for f in feedback(call)] == ["result"]
    await call.control({"type": "output.done", "id": "a", "played": "all"})
    for _ in range(2):
        await call.refresh()
    requests.append(SimpleNamespace(request_id="2", owner_agent_id="agent"))
    requests.append(SimpleNamespace(request_id="3", owner_agent_id="other"))
    for _ in range(2):
        await call.refresh()
    kinds = [f["kind"] for f in feedback(call)]
    assert kinds == ["result", "approval", "approval"]
    call.dialogue.turn = None
