# -*- coding: utf-8 -*-
"""Short-lived Console grants and one isolated voice worker per call."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import secrets
import time
import weakref
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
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

from ...plugins.execution import PluginLaunchSpec, PluginProcess
from ...plugins.execution.bootstrap import _hash_code_root
from ...plugins.voice import VOICE, LiveEndpoint, VoiceSpec
from ...providers.model_info import ModelInfo
from ...utils.io_utils import run_async_to_completion, run_sync_io
from ..agent_context import get_agent_for_request
from ..auth import AuthMiddleware, owns_default_console_chat, verify_token
from ..chats.harness_settings import (
    SessionBackendUpdate,
    check_harness_selection,
    save_first_choice,
)
from ..chats.resolver import is_app_owned_chat
from ..realtime_voice import VoiceCall
from ..voice_dialogue import Conversation, VoiceDialogue, context_generation
from ..voice_history import history_text, recent_speech

router = APIRouter(prefix="/realtime-voice", tags=["console"])
logger = logging.getLogger(__name__)

PLUGIN = "voice-chat"
PROTOCOL = 4  # of worker events and feedback, checked by both sides
TOKEN_SECONDS = 30
INPUT_FRAMES = 256  # AUDIO_IN_QUEUE_CAPACITY of Codex
# A timed-out frame may already have arrived. Allow a temporary stall,
# then end the call instead of retrying it or sending later frames past it.
UPLOAD_SECONDS = 20
DRAIN_SECONDS = 5  # that hanging up waits for the queued input
STALLED_SECONDS = 1  # to read what a browser sent that takes no messages
CLOSE_SECONDS = 2  # that the browser has to take the end of the call
# The worker gets a third of this to say goodbye to its provider, so that
# GPT-Live can settle a session. ``CLOSE_SECONDS`` in gpt_live.py fits in it.
STOP_SECONDS = 6


class StartCall(BaseModel):
    chat_id: str
    expected_session_backend: str = "qwenpaw"
    expected_approval: str | None = None
    session_backend: SessionBackendUpdate | None = None
    # The destination shown in the tab. It must match, never override.
    provider_id: str
    model: str


def _live_endpoint(
    spec: VoiceSpec, provider: Any, model: str
) -> LiveEndpoint | None:
    """Bind a supported wire protocol to its own Provider origin."""
    try:
        url = urlsplit(provider.base_url or "")
        host = url.hostname
        _ = url.port  # reject an invalid or out-of-range port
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
    endpoint = spec.endpoint(
        provider.id, model, url.geturl(), provider.is_custom
    )
    if endpoint is None:
        return None
    # The plugin selects the protocol and path, never a different origin
    # for this provider's key.
    try:
        target = urlsplit(endpoint.url)
        if (
            target.scheme not in {"https", "wss"}
            or target.netloc != url.netloc
            or "\\" in endpoint.url
            or target.fragment
        ):
            return None
    except ValueError:
        return None
    return endpoint


def _available(spec: VoiceSpec, provider: Any):
    if not provider or not provider.enabled or not provider.api_key:
        return
    # Chat model discovery can exclude voice-only models. Offer the plugin's
    # suggestion without adding it to the user's chat model list.
    models = {m.id: m for m in provider.configured_models()}
    suggested = spec.suggested_models.get(provider.id)
    if suggested and suggested not in models:
        models[suggested] = (
            provider.get_model_info(suggested)
            or provider.get_discovered_model_info(suggested)
            or ModelInfo(id=suggested, name=suggested)
        )
    for model in models.values():
        if (
            model.id not in provider.hidden_model_ids
            and model.id not in provider.removed_model_ids
            and not model.remote_missing
            and not model.requires_paid_confirmation
            # A chat-completions probe can report a missing or incompatible
            # model even when the Live endpoint supports it.
            and model.availability_status != "permission_denied"
            and (endpoint := _live_endpoint(spec, provider, model.id))
        ):
            yield model, endpoint


def _providers(manager: Any) -> dict[str, Any]:
    return {**manager.custom_providers, **manager.builtin_providers}


def _selection(state: Any, spec: Any) -> tuple[Any, LiveEndpoint | None]:
    provider = _providers(state.provider_manager).get(spec.provider_id)
    for model, endpoint in _available(spec, provider):
        if model.id == spec.model:
            return provider, endpoint
    return provider, None


def _extension(state: Any) -> Any:
    registry = getattr(state, "plugin_registry", None)
    refs = registry.get_extensions(VOICE, plugin_id=PLUGIN) if registry else ()
    return next(iter(refs), None)


# Grants


async def _voice_approval(
    workspace: Any,
    chat: Any,
    expected_approval: str | None,
) -> str:
    """Bind the call to the chat's QwenPaw Harness and current permission."""
    harness, approval = await check_harness_selection(
        workspace,
        chat,
        expected="qwenpaw",
        expected_approval=expected_approval,
    )
    # Chats without their own settings inherit the agent's Harness.
    if harness != "qwenpaw":
        raise HTTPException(409, "Voice Chat requires QwenPaw")
    return approval.key if approval else "inherited"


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
    selection: tuple[str, str]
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

    async def check(self, state: Any) -> Any:
        """Return the authorized provider for this call or revoke access."""
        ws = state.multi_agent_manager.get_loaded_agent(self.chat.agent_id)
        if ws is not self.workspace or not self._admitted():
            raise PermissionError
        parent = await self.chat.current(ws)
        if not _owns(parent, self.username):
            raise PermissionError
        try:
            await _voice_approval(ws, parent, self.chat.expected_approval)
        except HTTPException as exc:
            raise PermissionError from exc
        spec = self.ref.spec  # raises if the plugin was unloaded meanwhile
        provider, endpoint = _selection(state, spec)
        selected = (spec.provider_id, spec.model)
        if selected != self.selection or endpoint != self.endpoint:
            raise PermissionError("Voice model is no longer available")
        return provider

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
async def capabilities(request: Request, harness: str | None = None) -> dict:
    state = request.app.state
    ref = _extension(state)
    disabled = {"enabled": False, "configured": False, "models": []}
    if ref is None:
        return disabled
    spec = ref.spec
    provider, endpoint = _selection(state, spec)
    agent = await get_agent_for_request(request)
    # A gateway's chat model list cannot tell us which deployments speak
    # Live. Show those names only when the user asks to pick an alias.
    models, aliases = [], []
    for item in _providers(state.provider_manager).values():
        for model, target in _available(spec, item):
            choices = aliases if target.gateway_alias else models
            choices.append(
                {
                    "provider_id": item.id,
                    "provider_name": item.name,
                    "model": model.id,
                    "name": model.name,
                },
            )
    return {
        # A draft can name a Harness before there is a chat to look up.
        "enabled": (harness or agent.config.backend) == "qwenpaw",
        "configured": endpoint is not None,
        "provider_id": spec.provider_id,
        "provider_name": provider.name if provider else "",
        "model": spec.model,
        # Setup examples are not selectable until the provider is configured.
        "suggested_models": spec.suggested_models,
        # Local choices only. Account access is checked by the first call.
        "models": models,
        "gateway_aliases": aliases,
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
        if not ref or body.expected_session_backend != "qwenpaw":
            raise HTTPException(409, "Voice Chat is unavailable")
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
        # The first caption already counts as chat history. Save a draft
        # before it arrives, just as Console does for a first typed input.
        if body.session_backend:
            if body.session_backend.backend_id not in (None, "qwenpaw"):
                raise HTTPException(409, "The chat Harness changed")
            parent = await save_first_choice(ws, parent, body.session_backend)
        approval = await _voice_approval(ws, parent, body.expected_approval)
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
                expected_approval=approval,
            ),
            endpoint,
            (body.provider_id, body.model),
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
        shutdown_timeout=STOP_SECONDS,
    )


async def _listen(
    call: VoiceCall,
    audio: asyncio.Queue,
    frame_bytes: int,
) -> bool:
    """Queue input in order. Only an explicit stop asks to drain it.

    As in Codex, a full queue drops the new audio frame. A mute has room of
    its own in the same queue, which keeps it between the old and new frames.
    If it waited for the upload, hanging up would wait behind it.
    """
    while True:
        frame = await call.socket.receive()
        if frame["type"] == "websocket.disconnect":
            call.begin_ending()
            return False
        raw = frame.get("bytes")
        if raw is not None:
            if not 0 < len(raw) <= frame_bytes or len(raw) % 2:
                raise ValueError("invalid voice input")
            if audio.qsize() < INPUT_FRAMES:
                audio.put_nowait({"pcm": base64.b64encode(raw).decode()})
            else:
                logger.warning("Voice input frame dropped, the queue is full")
            continue
        msg = json.loads(frame["text"])
        if msg["type"] == "stop":
            # Worker events can still arrive while the queued audio drains.
            call.begin_ending()
            return True
        if msg["type"] == "input.discard":
            # Only a mute can fill the extra slot. Until it leaves the queue
            # no more audio can enter, so another mute is the same boundary.
            if audio.full():
                continue
            audio.put_nowait({"discard": True})
        await call.control(msg)


async def _upload(call: VoiceCall, audio: asyncio.Queue) -> None:
    """Send one input at a time, and each only once."""
    while True:
        frame = await audio.get()
        await call.worker.call("voice.audio", frame, timeout=UPLOAD_SECONDS)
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


async def _stalled(call: VoiceCall) -> None:
    """End a call whose browser takes no more messages.

    What was heard and the stop may be here already, behind the message that
    blocked. This leaves ``_listen`` a moment to read them in their order.
    """
    await call.stalled.wait()
    await asyncio.sleep(STALLED_SECONDS)
    raise ConnectionError("voice browser takes no more messages")


async def _attached(call: VoiceCall, input_rate: int) -> None:
    """Run until the browser stops or any part of the call fails."""
    audio: asyncio.Queue = asyncio.Queue(INPUT_FRAMES + 1)  # one mute slot
    # 20 ms of PCM16 per frame.
    listener = asyncio.create_task(_listen(call, audio, input_rate // 25))
    stalled = asyncio.create_task(_stalled(call))
    services = {
        asyncio.create_task(_upload(call, audio)),
        asyncio.create_task(_monitor(call)),
        asyncio.create_task(_follow(call)),
    }
    jobs = services | {listener, stalled}
    try:
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        if listener in done and listener.result():
            # The browser's deadline no longer applies once we have its stop.
            # Upload failures and revocation must still end the call promptly.
            stalled.cancel()
            drained = asyncio.create_task(audio.join())
            jobs.add(drained)
            done, _ = await asyncio.wait(
                services | {drained},
                timeout=DRAIN_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                logger.warning("Voice call ended before all input was sent")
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


async def _serve(
    socket: WebSocket,
    grant: Grant,
    process: PluginProcess,
) -> None:
    """Hold the call, and store its last words. The caller closes both ends."""
    state, ws, chat = socket.app.state, grant.workspace, grant.chat
    zh = str(getattr(ws.config, "language", "zh")).startswith("zh")
    ready = False
    voice = grant.ref.spec.state()
    dialogue = VoiceDialogue(ws, chat, zh, voice)
    call = VoiceCall(
        socket,
        process,
        dialogue,
        lambda: grant.check(state),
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
        speech = await run_sync_io(
            recent_speech,
            ws.transcript_store,
            chat,
            voice.startup.max_items,
        )
        history = history_text(snapshot, speech, startup=voice.startup)
        provider = await call.validate()
        opened = await process.call(
            "voice.open",
            {
                "protocol": PROTOCOL,
                "api_key": provider.api_key,
                "model": grant.ref.spec.model,
                "history": history,
                "language": "zh" if zh else "en",
            },
            timeout=20,
        )
        hung_up.cancel()  # from here on _listen reads the stream
        await asyncio.gather(hung_up, return_exceptions=True)
        if opened.get("protocol") != PROTOCOL:
            raise RuntimeError("Incompatible Voice Chat worker protocol")
        ready = True
        await dialogue.mirror_typed()
        await call.send("ready")
        await _attached(call, grant.endpoint.input_rate)
    finally:
        hung_up.cancel()
        # A newer call may cancel this one while it stores its last words.
        await run_async_to_completion(call.close(opened=ready))


async def _close(socket: WebSocket, code: int) -> None:
    """Tell the browser that the call is over, if it still listens."""
    try:
        async with asyncio.timeout(CLOSE_SECONDS):
            await socket.close(code=code)
    except (RuntimeError, OSError, WebSocketDisconnect) as exc:
        logger.info("Voice browser not closed (%s)", type(exc).__name__)


async def _stop(process: PluginProcess) -> None:
    try:
        await process.stop()
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning("Voice worker not stopped (%s)", type(exc).__name__)


@router.websocket("/sessions/{session_id}/stream")
async def stream(socket: WebSocket, session_id: str) -> None:
    await socket.accept()
    grants = _grants(socket.app.state)
    grant = None
    process = None
    code = 1008
    with ExitStack() as using:  # the plugin, until its worker has stopped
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
            using.enter_context(grant.ref.invocation())
            process = PluginProcess()
            await _serve(socket, grant, process)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass  # hung up, or replaced by a newer call
        except Exception as exc:  # pylint: disable=broad-except
            code = 1011
            logger.warning("Voice call ended (%s)", type(exc).__name__)
        finally:
            if grant and grants.get(grant.username) is grant:
                grants.pop(grant.username)
            # The last words are stored by now. The browser can show them
            # while the worker says goodbye, and neither waits for the other.
            # Unload can cancel this task even before stop() gets to run.
            cleanup = [_close(socket, code)]
            if process is not None:
                cleanup.append(_stop(process))
            with suppress(asyncio.CancelledError):
                await run_async_to_completion(
                    asyncio.gather(*cleanup, return_exceptions=True),
                )
