# -*- coding: utf-8 -*-
"""Short-lived Console grants and one isolated voice worker per call."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import secrets
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import (
    APIRouter,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel

from ...constant import WORKING_DIR
from ...plugins.execution import PluginLaunchSpec, PluginProcess
from ...plugins.execution.bootstrap import _hash_code_root
from ...plugins.voice import VOICE
from ...utils.io_utils import run_async_to_completion, run_sync_io
from ..agent_context import get_agent_for_request
from ..auth import AuthMiddleware, owns_default_console_chat, verify_token
from ..chats.resolver import is_app_owned_chat
from ..realtime_voice import VoiceCall, history_text
from ..voice_dialogue import Conversation, VoiceDialogue, context_generation

router = APIRouter(prefix="/realtime-voice", tags=["console"])
logger = logging.getLogger(__name__)

PLUGIN = "voice-chat"
PROTOCOL = 3  # of worker events and feedback, checked by both sides
GPT_LIVE = "gpt_live:OpenAILiveWorker"
OUTDATED = "Voice Chat 0.16.4 or newer is required. Update the plugin."
TOKEN_SECONDS = 30
INPUT_FRAMES = 256  # AUDIO_IN_QUEUE_CAPACITY of Codex
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
PROXY_HEADERS = (
    "forwarded",
    "via",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
)


class StartCall(BaseModel):
    chat_id: str
    # The destination shown in the tab. It must match, never override.
    provider_id: str
    model: str


@dataclass(frozen=True)
class LiveEndpoint:
    url: str
    worker: str
    input_rate: int


# Provider selection


def _live_endpoint(provider: Any, model: str) -> LiveEndpoint | None:
    """Bind a supported wire protocol to its own Provider origin."""
    try:
        url = urlsplit(provider.base_url or "")
        host, port = url.hostname, url.port
    except ValueError:
        return None
    if (
        not host
        or url.scheme != "https"
        or url.username is not None
        or url.query
        or url.fragment
        or "\\" in provider.base_url
    ):
        return None
    if provider.id == "dashscope":
        if port not in (None, 443) or not re.fullmatch(
            r"qwen-audio-[0-9.]+-realtime(?:-preview)?(?:-\d{4}-\d{2}-\d{2})?",
            model,
        ):
            return None
        if host == "dashscope.aliyuncs.com":
            path = "realtime"
        elif re.fullmatch(
            r"[a-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com",
            host,
        ):
            path = "live"
        else:
            return None
        # This "model" names the Qwen-Audio-Live service and is the same for
        # every model. The worker selects ``model`` in its session.update.
        return LiveEndpoint(
            f"wss://{host}/api-ws/v1/{path}?model=qwen-audio-3.1-live",
            "live:LiveWorker",
            16000,
        )
    if provider.id in ("openai", "openai-response"):
        if host != "api.openai.com" or port not in (None, 443):
            return None
    elif not provider.is_custom:
        return None
    # Custom OpenAI-compatible gateways must implement the Live endpoint.
    if not re.fullmatch(r"gpt-live(?:-[A-Za-z0-9._-]+)?", model):
        return None
    return LiveEndpoint(url.geturl().rstrip("/"), GPT_LIVE, 24000)


def _available(provider: Any):
    if not provider or not provider.enabled or not provider.api_key:
        return
    for model in provider.configured_models():
        if (
            model.id not in provider.hidden_model_ids
            and provider.model_available(model)
            and (endpoint := _live_endpoint(provider, model.id))
        ):
            yield model, endpoint


def _providers(manager: Any) -> dict[str, Any]:
    return {**manager.custom_providers, **manager.builtin_providers}


def _selection(state: Any, spec: Any) -> tuple[Any, LiveEndpoint | None]:
    provider = _providers(state.provider_manager).get(spec.provider_id)
    for model, endpoint in _available(provider):
        if model.id == spec.model:
            return provider, endpoint
    return provider, None


def _extension(state: Any) -> Any:
    registry = getattr(state, "plugin_registry", None)
    refs = registry.get_extensions(VOICE, plugin_id=PLUGIN) if registry else ()
    return next(iter(refs), None)


# Grants


def _owns(chat: Any, username: str) -> bool:
    return bool(
        chat
        and chat.channel == "console"
        and chat.source == "chat"
        and not chat.archived
        and not is_app_owned_chat(chat)
        and (
            chat.user_id == username
            or (
                chat.user_id == "default"
                and (not username or owns_default_console_chat(username))
            )
        ),
    )


@dataclass
class Grant:
    """One user's permission to talk in one chat with one model."""

    username: str
    workspace: Any
    ref: Any
    chat: Conversation
    endpoint: LiveEndpoint
    login: str = field(repr=False)
    # Without a login: what let the request in, see ``_exemption``.
    exemption: Any = field(default=None, repr=False)
    token: str = field(
        default_factory=lambda: secrets.token_urlsafe(32),
        repr=False,
    )
    expires: float = field(
        default_factory=lambda: time.monotonic() + TOKEN_SECONDS,
    )
    key: str = field(default_factory=lambda: uuid4().hex)
    connection: asyncio.Task | None = None

    async def check(self, state: Any) -> None:
        """Raise once the login, chat, workspace or plugin is revoked."""
        ws = state.multi_agent_manager.get_loaded_agent(self.chat.agent_id)
        if (
            ws is not self.workspace
            or ws.config.backend != "qwenpaw"
            or not self._admitted()
            or not _owns(await self.chat.current(ws), self.username)
        ):
            raise PermissionError
        _ = self.ref.spec  # raises if the plugin was unloaded meanwhile

    def _admitted(self) -> bool:
        """Whether the login still holds, or the exemption from one.

        A request without a login was let in for where it came from. The
        settings that decided so can change, and so can whether anybody
        has to log in.
        """
        if self.username:
            return verify_token(self.login) == self.username
        peer, headers = self.exemption
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": f"/api{router.prefix}/sessions",
                "client": (peer, 0) if peer else None,
                "headers": [
                    (name.encode("latin-1"), value.encode("latin-1"))
                    for name, value in headers.items()
                ],
            },
        )
        # The middleware's own decision, for a request like the first one.
        # pylint: disable-next=protected-access
        return AuthMiddleware._should_skip_auth(request)


def _exemption(request: Request) -> tuple[str, dict[str, str]]:
    """What the middleware let a request without a login in by.

    That is its direct peer and what a proxy said of the client. Nothing
    else of the request is kept, and no credential.
    """
    peer = request.client.host if request.client else ""
    headers = {
        name: request.headers[name]
        for name in ("x-forwarded-for", "x-real-ip")
        if name in request.headers
    }
    return peer, headers


def _grants(state: Any) -> dict[str, Grant]:
    """Return the current grant of every user."""
    if not hasattr(state, "voice_grants"):
        state.voice_grants = {}
    return state.voice_grants


def _expire(grants: dict[str, Grant], grant: Grant) -> None:
    """Drop the grant when it expires, unless a call has taken it.

    Unused, it would stay for as long as its user starts no other call,
    with its workspace, its plugin and its login. A call that connected
    removes it when it ends.
    """
    username, unused = grant.username, weakref.ref(grant)

    def drop() -> None:
        current = grants.get(username)
        if (
            current is not None
            and current is unused()
            and current.connection is None
        ):
            del grants[username]

    asyncio.get_running_loop().call_later(
        max(0.0, grant.expires - time.monotonic()),
        drop,
    )


def _attempts(state: Any) -> dict[str, object]:
    """Return every user's newest request for a call that is being made."""
    if not hasattr(state, "voice_attempts"):
        state.voice_attempts = {}
    return state.voice_attempts


# HTTP


@router.get("/capabilities")
async def capabilities(request: Request) -> dict:
    state = request.app.state
    ref = _extension(state)
    disabled = {"enabled": False, "configured": False, "models": []}
    if ref is None:
        return disabled
    spec = ref.spec
    if spec.state is None:
        # Its page would open the microphone before the call is refused.
        return {**disabled, "reason": OUTDATED}
    provider, endpoint = _selection(state, spec)
    agent = await get_agent_for_request(request)
    return {
        # The model is set for every agent. Only this one cannot be called.
        "enabled": agent.config.backend == "qwenpaw",
        "configured": endpoint is not None,
        "provider_id": spec.provider_id,
        "provider_name": provider.name if provider else "",
        "model": spec.model,
        # Configured models only, without remote discovery.
        "models": [
            {
                "provider_id": item.id,
                "provider_name": item.name,
                "model": model.id,
                "name": model.name,
            }
            for item in _providers(state.provider_manager).values()
            for model, _ in _available(item)
        ],
    }


@router.post("/sessions")
async def create(body: StartCall, request: Request) -> dict:
    state = request.app.state
    username = getattr(request.state, "user", "")
    # Named before the first wait. A request that the user's next one has
    # overtaken would end that newer call, so it gets no grant.
    attempts = _attempts(state)
    attempt = attempts[username] = object()
    try:
        ws = await get_agent_for_request(request)
        ref = _extension(state)
        if ws.config.backend != "qwenpaw" or not ref:
            raise HTTPException(409, "Voice Chat is unavailable")
        if ref.spec.state is None:
            raise HTTPException(409, OUTDATED)
        _, endpoint = _selection(state, ref.spec)
        if endpoint is None or (body.provider_id, body.model) != (
            ref.spec.provider_id,
            ref.spec.model,
        ):
            raise HTTPException(
                409,
                "Voice model changed. Refresh before calling.",
            )
        parent = await ws.chat_manager.get_chat(body.chat_id)
        if not _owns(parent, username):
            raise HTTPException(404, "Chat not found")
        await ref.admit()
        await ref.activate()
        identity = {
            "session_id": parent.session_id,
            "user_id": parent.user_id,
            "channel": "console",
        }
        await ws.session.ensure_legacy_migrated(**identity)
        grant = Grant(
            username,
            ws,
            ref,
            Conversation(
                ws.agent_id,
                parent.id,
                parent.session_id,
                parent.user_id,
                await context_generation(ws, identity),
            ),
            endpoint,
            # pylint: disable-next=protected-access
            AuthMiddleware._extract_token(request) if username else "",
            None if username else _exemption(request),
        )
        if attempts.get(username) is not attempt:
            raise HTTPException(409, "A newer call was started")
        previous = _grants(state).get(username)
        _grants(state)[username] = grant
        _expire(_grants(state), grant)
        if previous and previous.connection:
            previous.connection.cancel()
    finally:
        if attempts.get(username) is attempt:
            del attempts[username]
    return {
        "session_id": grant.key,
        "token": grant.token,
        "input_rate": endpoint.input_rate,
    }


# The call


def _launch(loader: Any, grant: Grant) -> PluginLaunchSpec:
    plugin = loader.get_loaded_plugin(PLUGIN)
    if not plugin or not plugin.enabled:
        raise PermissionError
    # pylint: disable-next=protected-access
    env = loader._dependency_environment()
    root = plugin.source_path
    return PluginLaunchSpec(
        python_executable=env.python_executable,
        support_root=env.support_root,
        code_root=root,
        dependency_paths=env.dependency_paths,
        source_revision=_hash_code_root(root),
        plugin_id=PLUGIN,
        instance_id=grant.key,
        generation=1,
        entrypoint=grant.endpoint.worker,
        config={"url": grant.endpoint.url},
        startup_timeout=15,
    )


def _test_directory(socket: WebSocket, chat: Conversation) -> Path | None:
    """Where to record the microphone for local QA, normally nowhere.

    Only a file on this machine turns it on. The request cannot, and one
    that did not come straight from a local browser gets no recording.
    """
    if chat.user_id != "default" or not socket.client:
        return None
    try:
        # A local proxy hides the remote peer and can rewrite the host, but
        # the browser still names the page that opened the call.
        origin = urlsplit(socket.headers.get("origin", "")).hostname
        hosts = {socket.client.host, socket.url.hostname, origin}
        if not hosts <= LOOPBACK or any(
            name in socket.headers for name in PROXY_HEADERS
        ):
            return None
        root = WORKING_DIR.resolve() / "plugin-data" / PLUGIN
        switch = root / "test-recordings" / ".enabled"
        # A link anywhere below the working directory resolves elsewhere.
        if switch.resolve() == switch and switch.is_file():
            return switch.parent
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _test_recording(socket: WebSocket, grant: Grant) -> dict:
    if grant.endpoint.worker == GPT_LIVE:
        return {}
    directory = _test_directory(socket, grant.chat)
    if directory is None:
        return {}
    return {
        "test_recording": {
            "directory": str(directory),
            "rate": grant.endpoint.input_rate,
            "chat": grant.chat.chat_id[:8],
        },
    }


async def _listen(
    call: VoiceCall,
    audio: asyncio.Queue,
    frame_bytes: int,
) -> None:
    """Queue the input in order.

    As in Codex, a full queue drops the new audio frame, while text waits for
    room. A mute waits too, as one queue keeps the order of all three here.
    """
    while True:
        frame = await call.socket.receive()
        if frame["type"] == "websocket.disconnect":
            call.begin_ending()
            return
        raw = frame.get("bytes")
        if raw is not None:
            if not 0 < len(raw) <= frame_bytes or len(raw) % 2:
                raise ValueError("invalid voice input")
            try:
                audio.put_nowait({"pcm": base64.b64encode(raw).decode()})
            except asyncio.QueueFull:
                logger.warning("Voice input frame dropped, the queue is full")
            continue
        msg = json.loads(frame["text"])
        if msg["type"] == "stop":
            # Before the wait: the worker's events go on during it.
            call.begin_ending()
            await audio.join()
            return
        if msg["type"] == "input.text":
            # Nothing but the text is used, in order with the audio.
            if call.admits(msg.get("text")):
                await audio.put({"text": msg["text"]})
            else:
                await call.send("input.refused")
            continue
        if msg["type"] == "input.discard":
            # Keep the mute boundary between the old and new PCM frames.
            await audio.put({"discard": True})
        await call.control(msg)


async def _upload(call: VoiceCall, audio: asyncio.Queue) -> None:
    while True:
        frame = await audio.get()
        method = "voice.text" if "text" in frame else "voice.audio"
        result = await call.worker.call(method, frame, timeout=2)
        if "text" in frame and result.get("refused"):
            await call.send("input.refused")  # too long, and not sent
        audio.task_done()


async def _monitor(call: VoiceCall) -> None:
    """Check the call every second, and what the chat does not report.

    That is a new approval, a run that can take input again without having
    sent anything, and a row or receipt that could not be read or written.
    """
    while True:
        await call.validate()
        health = call.worker.health_snapshot()
        if health["state"] != "ready" or health["component_state"] != "ready":
            raise ConnectionError("voice worker stopped")
        call.dialogue.wake.set()
        await asyncio.sleep(1)


async def _follow(call: VoiceCall) -> None:
    """Forward what the chat produced as soon as it reports it."""
    wake = call.dialogue.wake
    while True:
        await wake.wait()
        wake.clear()  # first, so that a report during the refresh counts
        await call.refresh()


async def _attached(call: VoiceCall, input_rate: int) -> None:
    """Run until the browser stops or any part of the call fails."""
    audio: asyncio.Queue = asyncio.Queue(maxsize=INPUT_FRAMES)
    jobs = [
        asyncio.create_task(job)
        for job in (
            _listen(call, audio, input_rate // 25),  # 20 ms of PCM16
            _upload(call, audio),
            _monitor(call),
            _follow(call),
        )
    ]
    try:
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for job in done:
            job.result()
    finally:
        call.begin_ending()  # however it ended, and before the jobs do
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)


async def _hung_up(socket: WebSocket) -> None:
    """Return once the browser stops or leaves a call that is not ready.

    Anything else it sends until then is dropped. No audio has come yet
    that a mute could discard.
    """
    while True:
        frame = await socket.receive()
        if frame["type"] == "websocket.disconnect":
            return
        try:
            if json.loads(frame.get("text") or "{}").get("type") == "stop":
                return
        except (ValueError, AttributeError):
            return  # a frame that cannot be read ends the call later too


async def _serve(socket: WebSocket, grant: Grant) -> None:
    state, ws, chat = socket.app.state, grant.workspace, grant.chat
    zh = str(getattr(ws.config, "language", "zh")).startswith("zh")
    process = PluginProcess()
    voice = grant.ref.spec.state()
    dialogue = VoiceDialogue(ws, chat, zh, voice.replies)
    call = VoiceCall(
        socket,
        process,
        dialogue,
        lambda: grant.check(state),
        voice,
    )
    process.register_method("host.event", call.event)
    # Hanging up while the call is set up ends it here, like a newer call
    # does. A provider that was not reached yet never gets the chat.
    serving = asyncio.current_task()
    hung_up = asyncio.create_task(_hung_up(socket))
    hung_up.add_done_callback(lambda t: t.cancelled() or serving.cancel())
    try:
        await call.validate()
        await process.start(
            await run_sync_io(_launch, state.plugin_loader, grant),
        )
        async with asyncio.timeout(15):
            while process.health_snapshot()["component_state"] != "ready":
                if process.health_snapshot()["state"] == "failed":
                    raise ConnectionError("voice worker failed to start")
                await asyncio.sleep(0.02)
        snapshot = await ws.session.get_session_state_dict(**chat.identity)
        await call.validate()
        provider, endpoint = _selection(state, grant.ref.spec)
        if endpoint != grant.endpoint:
            raise PermissionError("Voice model changed during connection")
        opened = await process.call(
            "voice.open",
            {
                "protocol": PROTOCOL,
                "api_key": provider.api_key,
                "model": grant.ref.spec.model,
                "history": history_text(snapshot, dialogue.history()),
                "language": "zh" if zh else "en",
                "transcript_chunks": True,  # plugins before 0.16.6 ignore it
                "run_events": True,  # and those before 0.16.7 this
                **_test_recording(socket, grant),
            },
            timeout=20,
        )
        hung_up.cancel()  # from here on _listen reads the stream
        await asyncio.gather(hung_up, return_exceptions=True)
        if opened.get("protocol") != PROTOCOL:
            raise RuntimeError("Voice Chat 0.15.3 or newer is required")
        call.accepts_text = opened.get("text") is True
        call.finishes = opened.get("finish") is True
        # Only such a plugin has voice.run and voice.played.
        dialogue.wants_events = opened.get("run_events") is True
        if opened.get("standalone") is True:  # not before plugin 0.16.2
            await dialogue.mirror_typed()
        await call.send("ready", text=call.accepts_text)
        await _attached(call, grant.endpoint.input_rate)
    finally:
        hung_up.cancel()
        try:
            # A newer call may cancel this one while it stores its last words.
            await run_async_to_completion(call.close())
        finally:
            await process.stop()


@router.websocket("/sessions/{session_id}/stream")
async def stream(socket: WebSocket, session_id: str) -> None:
    await socket.accept()
    grants = _grants(socket.app.state)
    grant = None
    code = 1008
    try:
        auth = await asyncio.wait_for(socket.receive_json(), 5)
        offered = next(
            (g for g in grants.values() if g.key == session_id),
            None,
        )
        if (
            offered is None
            or offered.connection
            or offered.expires < time.monotonic()
            or auth.get("type") != "auth"
            or not secrets.compare_digest(
                offered.token,
                str(auth.get("token", "")),
            )
        ):
            return
        grant = offered
        grant.connection = asyncio.current_task()
        code = 1000
        with grant.ref.invocation():
            await _serve(socket, grant)
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass  # hung up, or replaced by a newer call
    except Exception as exc:  # pylint: disable=broad-except
        code = 1011
        logger.warning("Voice call ended (%s)", type(exc).__name__)
    finally:
        if grant and grants.get(grant.username) is grant:
            grants.pop(grant.username)
        try:
            await socket.close(code=code)
        except (RuntimeError, OSError, WebSocketDisconnect):
            pass
