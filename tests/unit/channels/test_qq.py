# -*- coding: utf-8 -*-
"""QQ native gateway, routing, media and heartbeat with local wire peers."""

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import socket
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
import pytest_asyncio
import websocket
from websockets.sync.server import serve
from qwenpaw.agents.context.scroll.serialize import strip_headline
from qwenpaw.app.channels.isolated_proxy import (
    ChannelDeliveryError,
    IsolatedChannelProxy,
)
from qwenpaw.app.channels.process_supervisor import LaunchSpec
from qwenpaw.app.channels.unified_queue_manager import EnqueueResult
from qwenpaw.channel_protocol.models import ResponseFinishParams, SendParams
from qwenpaw.channel_protocol.response_lifecycle import ResponseResourceRef
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.plugins.architecture import PluginManifest
from qwenpaw.plugins.channel_adapter import describe_channel
from tests.channel_support.driver import ROOT, bind, module


async def eventually(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize(
    f"status, body, codes, ip_rejected",
    [
        (
            401,
            {
                f"code": 11298,
                f"err_code": 40023002,
                f"trace_id": f"a" * 32,
            },
            (f"code=11298", f"err_code=40023002", f"trace_id={f'a' * 32}"),
            True,
        ),
        (200, {f"err_code": 40023002}, (f"err_code=40023002",), True),
        (
            403,
            {f"message": f"接口访问源IP不在白名单"},
            (),
            True,
        ),
        (403, {f"code": 11251}, (f"code=11251",), False),
        (502, None, (), False),
    ],
)
def test_gateway_lookup_reports_platform_rejection(
    status,
    body,
    codes,
    ip_rejected,
    caplog,
    monkeypatch,
):
    monkeypatch.setenv(f"QQ_API_BASE", f"https://qq.test")
    monkeypatch.setenv(f"QQ_TOKEN_URL", f"https://qq.test/getAppAccessToken")
    platform = module(f"qq", f"platform").QQPlatform(
        {
            f"app_id": f"local-app",
            f"client_secret": f"local-secret",
            f"max_reconnect_attempts": 1,
        },
        None,
        None,
    )

    def handle(request):
        if request.url.path.endswith(f"/getAppAccessToken"):
            return httpx.Response(200, json={f"access_token": f"local-token"})
        assert request.url.path == f"/gateway"
        if body is None:
            return httpx.Response(status, text=f"invalid gateway content")
        return httpx.Response(status, json={**body, f"secret": f"local-token"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        platform._sync_http = client
        state = platform._state
        assert not platform._ws_connect_once(state, SimpleNamespace())
        assert state.reconnect_attempts == 1

    assert f"HTTP {status}" in caplog.text
    assert (f"源 IP 不在 QQ 开放平台白名单" in caplog.text) == ip_rejected
    for code in codes:
        assert code in caplog.text
    for sensitive in (
        f"local-token",
        f"local-secret",
        f"invalid gateway content",
    ):
        assert sensitive not in caplog.text


@pytest.fixture
def local_qq_gateway(monkeypatch):
    states = []
    platform = module(f"qq", f"platform").QQPlatform(
        {
            f"app_id": f"local-app",
            f"client_secret": f"local-secret",
            f"max_reconnect_attempts": -1,
        },
        None,
        states.append,
    )

    def handle(request):
        if request.url.path.endswith(f"/getAppAccessToken"):
            return httpx.Response(200, json={f"access_token": f"local-token"})
        assert request.url.path == f"/gateway"
        return httpx.Response(200, json={f"url": f"ws://qq.test"})

    monkeypatch.setattr(platform, f"_bridge", lambda *_args: None)
    monkeypatch.setattr(
        platform._stop_event,
        f"wait",
        lambda _delay: platform._stop_event.is_set(),
    )
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        platform._sync_http = client
        yield platform, states


def gateway_websocket(*frames):
    ws = Mock(spec=websocket.WebSocket)
    ws.sock = object()
    ws.connected = True
    ws.recv.side_effect = [
        *(json.dumps(frame) for frame in frames),
        websocket.WebSocketConnectionClosedException(),
    ]

    def release():
        ws.sock = None
        ws.connected = False

    ws.close.side_effect = ws.shutdown.side_effect = release
    return ws


@pytest.mark.parametrize(f"failure", [f"socket", f"heartbeat"])
def test_cleanup_error_does_not_interrupt_reconnect(
    local_qq_gateway,
    monkeypatch,
    caplog,
    failure,
):
    platform, states = local_qq_gateway
    first = gateway_websocket(
        {f"op": 0, f"t": f"READY", f"s": 1, f"d": {f"session_id": f"local"}},
    )
    second = gateway_websocket({f"op": 0, f"t": f"RESUMED", f"s": 2})
    connect = Mock(side_effect=[first, second])
    monkeypatch.setattr(websocket, f"create_connection", connect)

    if failure == f"socket":
        first.close.side_effect = OSError(f"close handshake failed")
    else:
        controller = module(f"qq", f"platform")._HeartbeatController
        join = controller.join

        def join_first_fails(heartbeat):
            join(heartbeat)
            if heartbeat._ws is first:
                raise RuntimeError(f"QQ_HEARTBEAT_STOP_INCOMPLETE")

        monkeypatch.setattr(controller, f"join", join_first_fails)

    assert platform._ws_connect_once(platform._state, websocket)
    assert first.sock is None
    assert platform._ws is None
    assert platform._state.reconnect_attempts == 1
    assert platform._ws_connect_once(platform._state, websocket)

    assert connect.call_count == 2
    assert states == [f"connected", f"disconnected"] * 2
    assert platform._close_errors == []
    assert not platform._heartbeats
    assert f"continuing reconnect" in caplog.text


def test_failed_state_publish_error_is_logged(monkeypatch, caplog):
    """Failure-state delivery errors must not disappear into except: pass."""
    platform = module(f"qq", f"platform").QQPlatform(
        {
            f"app_id": f"local-app",
            f"client_secret": f"local-secret",
        },
        None,
        lambda *_args: None,
    )
    platform._loop = object()
    monkeypatch.setattr(
        platform,
        f"_ws_connect_once",
        lambda *_args: False,
    )

    def failed_publish(*_args):
        raise RuntimeError(f"state publication failed")

    monkeypatch.setattr(platform, f"_bridge", failed_publish)
    platform._run_ws_forever()
    assert f"failed to publish platform failure state" in caplog.text


async def test_stop_reports_close_failure(local_qq_gateway, monkeypatch):
    platform, _ = local_qq_gateway
    ws = gateway_websocket()
    ws.close.side_effect = OSError(f"close handshake failed")
    monkeypatch.setattr(websocket, f"create_connection", Mock(return_value=ws))

    def recv():
        platform._stop_event.set()
        raise websocket.WebSocketConnectionClosedException()

    ws.recv.side_effect = recv
    assert not platform._ws_connect_once(platform._state, websocket)
    with pytest.raises(RuntimeError, match=f"QQ_NATIVE_CLOSE_FAILED"):
        await platform.stop()
    assert ws.sock is None
    assert platform._ws is None


@pytest.mark.parametrize(f"can_release", [True, False])
async def test_stop_retries_retained_socket_off_loop(
    local_qq_gateway,
    monkeypatch,
    can_release,
):
    platform, _ = local_qq_gateway
    ws = gateway_websocket()
    ws.close.side_effect = OSError(f"close handshake failed")
    ws.shutdown.side_effect = OSError(f"socket shutdown failed")
    monkeypatch.setattr(websocket, f"create_connection", Mock(return_value=ws))

    assert platform._ws_connect_once(platform._state, websocket)
    assert platform._ws is ws
    assert not platform._close_errors
    platform._sync_http.close()
    loop_thread = threading.current_thread()
    shutdown_threads = []

    def retry_shutdown():
        shutdown_threads.append(threading.current_thread())
        if not can_release:
            raise OSError(f"socket shutdown still failing")
        ws.sock = None

    ws.shutdown.side_effect = retry_shutdown
    if can_release:
        await platform.stop()
        assert ws.sock is None
        assert platform._ws is None
    else:
        with pytest.raises(RuntimeError, match=f"QQ_NATIVE_CLOSE_FAILED"):
            await platform.stop()
        assert ws.sock is not None
        assert platform._ws is ws
    ws.close.assert_called_once()
    assert ws.shutdown.call_count == 2
    assert len(shutdown_threads) == 1
    assert shutdown_threads[0] is not loop_thread


async def test_stop_finishes_cleanup_when_heartbeat_join_fails():
    platform = module(f"qq", f"platform").QQPlatform({}, None, None)
    error = RuntimeError(f"QQ_HEARTBEAT_STOP_INCOMPLETE")
    join = Mock(side_effect=[error, None, None])
    platform._heartbeats.update((Mock(join=join), Mock(join=join)))

    async with httpx.AsyncClient() as client:
        platform._http = client
        with pytest.raises(
            RuntimeError,
            match=f"QQ_HEARTBEAT_STOP_INCOMPLETE",
        ):
            await platform.stop()
        assert join.call_count == 2
        assert client.is_closed
        assert len(platform._heartbeats) == 1
        assert not platform._close_errors

        await platform.stop()
        assert join.call_count == 3
        assert not platform._heartbeats


async def test_stop_retries_heartbeat_after_gateway_join_timeout(
    local_qq_gateway,
    monkeypatch,
):
    platform, _ = local_qq_gateway
    ws = gateway_websocket()
    monkeypatch.setattr(
        websocket,
        f"create_connection",
        Mock(return_value=ws),
    )

    def recv():
        platform._stop_event.set()
        raise websocket.WebSocketConnectionClosedException()

    ws.recv.side_effect = recv
    error = RuntimeError(f"QQ_HEARTBEAT_STOP_INCOMPLETE")
    join = Mock(side_effect=[error, error, None])
    controller = module(f"qq", f"platform")._HeartbeatController
    monkeypatch.setattr(controller, f"join", join)

    assert not platform._ws_connect_once(platform._state, websocket)
    platform._sync_http.close()  # _run_ws_forever normally closes this client.
    with pytest.raises(RuntimeError, match=f"QQ_HEARTBEAT_STOP_INCOMPLETE"):
        await platform.stop()
    assert join.call_count == 2
    assert len(platform._heartbeats) == 1

    await platform.stop()
    assert join.call_count == 3
    assert not platform._heartbeats
    assert not platform._close_errors


@pytest.mark.parametrize(f"socket_released", [True, False])
def test_stop_during_retained_socket_cleanup_skips_reconnect(
    local_qq_gateway,
    monkeypatch,
    caplog,
    socket_released,
):
    platform, _ = local_qq_gateway
    ws = gateway_websocket()
    platform._ws = ws
    release = ws.shutdown.side_effect

    def shutdown():
        platform._stop_event.set()
        if not socket_released:
            raise OSError(f"socket shutdown failed")
        release()

    ws.shutdown.side_effect = shutdown
    connect = Mock(return_value=gateway_websocket())
    monkeypatch.setattr(websocket, f"create_connection", connect)

    assert not platform._ws_connect_once(platform._state, websocket)
    assert platform._state.reconnect_attempts == 0
    assert f"retrying cleanup" not in caplog.text
    connect.assert_not_called()


def test_stop_during_dial_failure_skips_backoff(
    local_qq_gateway,
    monkeypatch,
    caplog,
):
    platform, _ = local_qq_gateway
    platform.config[f"max_reconnect_attempts"] = 1

    def connect(*_args, **_kwargs):
        platform._stop_event.set()
        raise OSError(f"gateway connection failed")

    monkeypatch.setattr(websocket, f"create_connection", connect)

    assert not platform._ws_connect_once(platform._state, websocket)
    assert platform._state.reconnect_attempts == 0
    assert f"max reconnect attempts reached" not in caplog.text


def test_reconnect_retries_unreleased_socket(local_qq_gateway, monkeypatch):
    platform, _ = local_qq_gateway
    first = gateway_websocket()
    first.close.side_effect = OSError(f"close handshake failed")
    release = first.shutdown.side_effect

    def shutdown():
        if first.shutdown.call_count <= 2:
            raise OSError(f"socket shutdown failed")
        release()

    first.shutdown.side_effect = shutdown
    second = gateway_websocket()
    connect = Mock(side_effect=[first, second])
    monkeypatch.setattr(websocket, f"create_connection", connect)

    assert platform._ws_connect_once(platform._state, websocket)
    assert platform._ws_connect_once(platform._state, websocket)
    assert platform._ws is first
    assert connect.call_count == 1
    assert platform._ws_connect_once(platform._state, websocket)
    assert connect.call_count == 2
    assert first.sock is None
    assert platform._ws is None


def test_peer_close_releases_native_socket(local_qq_gateway, monkeypatch):
    platform, _ = local_qq_gateway
    local, peer = socket.socketpair()
    with local, peer:
        ws = websocket.WebSocket()
        ws.sock = local
        ws.connected = True
        frame = websocket.ABNF(
            fin=1,
            opcode=websocket.ABNF.OPCODE_CLOSE,
            mask_value=0,
            data=b"\x03\xe8",  # Normal closure.
        )
        peer.sendall(frame.format())
        monkeypatch.setattr(
            websocket,
            f"create_connection",
            Mock(return_value=ws),
        )

        assert platform._ws_connect_once(platform._state, websocket)
        assert local.fileno() == -1
        assert platform._ws is None


def test_socket_setup_failure_releases_socket(local_qq_gateway, monkeypatch):
    platform, _ = local_qq_gateway
    ws = gateway_websocket()
    ws.settimeout.side_effect = OSError(f"setting socket timeout failed")
    monkeypatch.setattr(websocket, f"create_connection", Mock(return_value=ws))

    assert platform._ws_connect_once(platform._state, websocket)
    assert ws.sock is None
    assert platform._ws is None
    ws.recv.assert_not_called()


def test_reconnect_reaps_only_exited_heartbeat_controllers():
    """Repeated disconnects must not accumulate exited heartbeat owners."""
    platform = module(f"qq", f"platform").QQPlatform({}, None, None)

    class Timer:
        def __init__(self, alive):
            self.alive = alive

        def is_alive(self):
            return self.alive

    def controller(alive):
        hb = platform_module._HeartbeatController(None, None, None)
        hb._timers = {Timer(alive)}
        return hb

    platform_module = module(f"qq", f"platform")
    live = controller(True)
    platform._heartbeats.add(live)
    for _ in range(3):
        platform._heartbeats.add(controller(False))
        platform._reap_heartbeats()
        assert platform._heartbeats == {live}


class Gateway:
    def __init__(self):
        self.calls, self.frames, self.connections = [], [], []
        self.drop_next = 0
        self.reject_next_stream = None
        # QQ answers ``40007`` when a ``replace`` slice does not start with the
        # content it already delivered, so a test can opt into that contract.
        self.reject_prefix_rewrites = False
        self.delivered = {}

    def rows(self, path):
        return [r for r in self.calls if r["path"] == path]

    def api_rows(self):
        return [
            r for r in self.calls if r["path"] not in {"/token", "/gateway"}
        ]

    def prefix_conflict(self, payload):
        if (
            not self.reject_prefix_rewrites
            or not isinstance(payload, dict)
            or payload.get("input_mode") != "replace"
        ):
            return False
        text = payload["content_raw"]
        key = (payload["msg_id"], payload["msg_seq"])
        if not text.startswith(self.delivered.get(key, "")):
            return True
        self.delivered[key] = text
        return False

    def start(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_request(self):
                raw = self.rfile.read(
                    int(self.headers.get("Content-Length", 0)),
                )
                payload = json.loads(raw) if raw else None
                owner.calls.append(
                    {
                        "path": self.path,
                        "body": payload,
                        "raw": raw,
                        "auth": self.headers.get("Authorization"),
                        "method": self.command,
                        "content_type": self.headers.get("Content-Type", ""),
                    },
                )
                if (
                    self.path.endswith("/stream_messages")
                    and owner.reject_next_stream is not None
                ):
                    status = owner.reject_next_stream
                    owner.reject_next_stream = None
                    self.respond(status, {"message": "slice rejected"})
                    return
                if owner.prefix_conflict(payload):
                    self.respond(
                        400,
                        {"code": 40007, "message": "prefix rewritten"},
                    )
                    return
                if owner.drop_next:
                    # Accept the request, then lose the response: the native
                    # side has already applied it while the worker cannot know.
                    owner.drop_next -= 1
                    self.close_connection = True
                    return
                value = (
                    {"access_token": "native-token", "expires_in": 7200}
                    if self.path == "/token"
                    else (
                        {"url": owner.ws_url}
                        if self.path == "/gateway"
                        else (
                            {"file_info": "native-file-info"}
                            if self.path.endswith("/files")
                            else {"id": "sent"}
                        )
                    )
                )
                self.respond(200, value)

            def respond(self, status, value):
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET = handle_request

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http_thread = threading.Thread(target=self.http.serve_forever)
        self.http_thread.start()
        self.ws = serve(self.gateway, "127.0.0.1", 0, close_timeout=1)
        self.ws_thread = threading.Thread(target=self.ws.serve_forever)
        self.ws_thread.start()
        self.ws_url = f"ws://127.0.0.1:{self.ws.socket.getsockname()[1]}"
        self.base = f"http://127.0.0.1:{self.http.server_port}"
        return self

    def gateway(self, connection):
        self.connections.append(connection)
        connection.send(
            json.dumps({"op": 10, "d": {"heartbeat_interval": 100}}),
        )
        for raw in connection:
            value = json.loads(raw)
            self.frames.append(value)
            if value["op"] == 2:
                self.push(
                    {
                        "op": 0,
                        "s": 1,
                        "t": "READY",
                        "d": {"session_id": "native-session"},
                    },
                )
            elif value["op"] == 1:
                self.push({"op": 11})

    def push(self, payload):
        self.connections[-1].send(json.dumps(payload))

    def stop(self):
        for connection in self.connections:
            connection.close()
        self.ws.shutdown()
        self.http.shutdown()
        self.http.server_close()
        for thread in (self.ws_thread, self.http_thread):
            thread.join(3)
            assert not thread.is_alive()


@pytest_asyncio.fixture
async def native_driver(tmp_path, monkeypatch):
    server = Gateway().start()
    monkeypatch.setenv("QQ_API_BASE", server.base)
    monkeypatch.setenv("QQ_TOKEN_URL", server.base + "/token")
    driver = module("qq").QQDriver()
    peer, identity = bind("qq", driver, tmp_path)
    try:
        await driver.start(
            {
                "app_id": "local-app",
                "client_secret": "local-secret",
                "workspace_dir": str(tmp_path),
                "bot_prefix": "[Bot] ",
                "markdown_enabled": True,
            },
        )
        await eventually(lambda: driver._connected)
        yield driver, peer, identity.to_mapping(), server
    finally:
        await driver.stop()
        server.stop()


async def open_route(peer, identity, target="qq:c2c:user-A", **meta):
    result = await peer.methods["channel.response.open"](
        {**identity, "to_handle": target, "meta": meta},
        None,
    )
    return result["response_handle"]


async def send(
    peer,
    identity,
    handle,
    parts,
    *,
    delivery="delivery-A",
    source="direct",
    **fields,
):
    params = SendParams.from_mapping(
        {
            **identity,
            "to_handle": handle,
            "delivery_id": delivery,
            "operation": "message.create",
            "content_parts": parts,
            "content_source": source,
            **fields,
        },
    )
    return await peer.methods["channel.send"](params, None)


TEXT = [{"type": "text", "text": "  exact answer  "}]


@pytest.mark.parametrize(
    "target,path",
    [
        ("qq:c2c:user-A", "/v2/users/user-A/messages"),
        ("qq:group:group-A", "/v2/groups/group-A/messages"),
        ("qq:guild:channel-A", "/channels/channel-A/messages"),
        ("qq:dm:guild-A", "/dms/guild-A/messages"),
    ],
)
async def test_native_text_targets(native_driver, target, path):
    driver, peer, identity, server = native_driver
    handle = await open_route(
        peer,
        identity,
        target,
        message_id="original-msg",
    )
    result = await send(peer, identity, handle, TEXT)
    assert result["state"] == "acknowledged"
    row = server.api_rows()[0]
    assert row["path"] == path
    assert row["body"]["markdown"] == {"content": "exact answer"}
    assert row["body"]["msg_id"] == "original-msg"
    assert row["auth"] == "QQBot native-token"
    assert len(server.rows("/token")) == 1
    assert server.rows("/token")[0]["body"] == {
        "appId": "local-app",
        "clientSecret": "local-secret",
    }


async def test_image_upload_then_native_media_reply(native_driver, caplog):
    caplog.set_level(logging.DEBUG, logger=f"qwenpaw_channel_qq.media")
    _, peer, identity, server = native_driver
    handle = await open_route(peer, identity)
    result = await send(
        peer,
        identity,
        handle,
        [{"type": "image", "image_url": "https://cdn.example/p.png"}],
        source="media",
    )
    assert result["state"] == "acknowledged"
    upload, message = server.api_rows()
    assert upload["path"] == "/v2/users/user-A/files"
    assert upload["body"] == {
        "file_type": 1,
        "srv_send_msg": False,
        "url": "https://cdn.example/p.png",
    }
    assert message["path"] == "/v2/users/user-A/messages"
    assert message["body"]["msg_type"] == 7
    assert message["body"]["media"] == {"file_info": "native-file-info"}
    assert f"QQ image send acknowledged: destination=c2c" in caplog.text
    assert f"native-file-info" not in caplog.text
    assert f"https://cdn.example/p.png" not in caplog.text


@pytest.mark.parametrize(
    "event,author,coordinates,session,conversation",
    [
        (
            "C2C_MESSAGE_CREATE",
            {"user_openid": "actor-A"},
            {},
            "qq:c2c:actor-A",
            "actor-A",
        ),
        (
            "GROUP_AT_MESSAGE_CREATE",
            {"member_openid": "actor-A"},
            {"group_openid": "group-A"},
            "qq:group:group-A",
            "group-A",
        ),
        (
            "GROUP_MESSAGE_CREATE",
            {"member_openid": "actor-A"},
            {"group_openid": "group-A"},
            "qq:group:group-A",
            "group-A",
        ),
        (
            "GROUP_MESSAGE_CREATE",
            {"id": "actor-A"},
            {"group_openid": "group-A"},
            "qq:group:group-A",
            "group-A",
        ),
        (
            "AT_MESSAGE_CREATE",
            {"id": "actor-A"},
            {"channel_id": "channel-A", "guild_id": "guild-A"},
            "qq:guild:channel-A",
            "channel-A",
        ),
        (
            "DIRECT_MESSAGE_CREATE",
            {"id": "actor-A"},
            {"channel_id": "channel-A", "guild_id": "guild-A"},
            "qq:dm:guild-A",
            "guild-A",
        ),
    ],
)
async def test_native_events_map_sender_and_conversation(
    native_driver,
    event,
    author,
    coordinates,
    session,
    conversation,
    caplog,
):
    caplog.set_level(logging.INFO)
    driver, peer, _, server = native_driver
    server.push(
        {
            "op": 0,
            "s": 2,
            "t": event,
            "d": {
                "id": "incoming-A",
                "content": " hello ",
                "author": author,
                "thread_id": "untrusted-thread",
                **coordinates,
            },
        },
    )
    await eventually(lambda: driver._platform._state.last_seq == 2)
    assert len(peer.batches) == 1
    actual = peer.batches[0]["events"][0]
    assert actual["event_id"] == "message:incoming-A"
    assert actual["sender_id"] == actual["acl_sender_id"] == "actor-A"
    assert actual["conversation"] == {
        "id": conversation,
        "type": (
            "group"
            if event
            in {
                "GROUP_AT_MESSAGE_CREATE",
                "GROUP_MESSAGE_CREATE",
                "AT_MESSAGE_CREATE",
            }
            else "dm"
        ),
        "thread_id": None,
    }
    assert (
        actual["metadata"]["session_id"]
        == actual["metadata"]["debounce_key"]
        == session
    )
    assert actual["content_parts"] == [{"type": "text", "text": "hello"}]
    assert f"QQ gateway event {event}" in caplog.text
    assert f"incoming-A" not in caplog.text


@pytest.mark.parametrize(f"require_mention", [False, True])
@pytest.mark.parametrize(
    f"event,mentions,mentioned",
    [
        (f"GROUP_AT_MESSAGE_CREATE", None, True),
        (f"AT_MESSAGE_CREATE", None, True),
        (f"C2C_MESSAGE_CREATE", None, False),
        (f"GROUP_MESSAGE_CREATE", None, False),
        (f"GROUP_MESSAGE_CREATE", [], False),
        (
            f"GROUP_MESSAGE_CREATE",
            [{f"id": f"other-user", f"is_you": False}],
            False,
        ),
        (
            f"GROUP_MESSAGE_CREATE",
            [{f"id": f"bot-A", f"is_you": True}],
            True,
        ),
        (
            f"GROUP_MESSAGE_CREATE",
            [
                {f"id": f"other-user", f"is_you": False},
                {f"id": f"bot-A", f"is_you": True},
            ],
            True,
        ),
    ],
)
async def test_native_events_follow_host_mention_policy(
    native_driver,
    monkeypatch,
    require_mention,
    event,
    mentions,
    mentioned,
):
    driver, peer, identity, server = native_driver
    content = (
        f"<@bot-A> hello"
        if mentioned and event == f"GROUP_MESSAGE_CREATE"
        else f"hello"
    )
    source = ROOT / f"plugins" / f"channel" / f"qq"
    description = describe_channel(
        source,
        PluginManifest.from_dict(
            json.loads(
                (source / f"plugin.json").read_text(encoding=f"utf-8"),
            ),
        ),
    )
    prepared = description.prepare_proxy_config(
        {f"enabled": True, f"require_mention": require_mention},
    )
    host = description.create_proxy(
        None,
        prepared.config,
        python_executable=sys.executable,
        support_root=ROOT / f"src",
        instance_id=identity[f"instance_id"],
        generation=identity[f"generation"],
        qwenpaw_version=f"1.0.0",
        prepared_config=prepared,
    )
    queued = []

    async def enqueue(payload):
        queued.append(payload)
        return EnqueueResult(accepted=True)

    host.set_enqueue_async(enqueue)
    call = peer.call
    acks = []

    async def host_call(name, params):
        if name == f"event.batch":
            peer.batches.append(params)
            ack = await host._event_batch(params, None)
            acks.append(ack)
            return ack
        return await call(name, params)

    monkeypatch.setattr(peer, f"call", host_call)
    data = {
        f"id": f"incoming-A",
        f"content": content,
        f"author": {
            f"member_openid": f"actor-A",
            f"user_openid": f"actor-A",
            f"id": f"actor-A",
        },
        f"group_openid": f"group-A",
        f"channel_id": f"channel-A",
        f"guild_id": f"guild-A",
        **({} if mentions is None else {f"mentions": mentions}),
    }
    server.push({f"op": 0, f"s": 2, f"t": event, f"d": data})
    await eventually(lambda: bool(acks))
    actual = peer.batches[0][f"events"][0]
    ack = acks[0]
    allowed = (
        not require_mention
        or actual[f"conversation"][f"type"] == f"dm"
        or mentioned
    )
    assert ack[f"accepted_event_ids"] == (
        [actual[f"event_id"]] if allowed else []
    )
    assert ack[f"rejected_events"] == (
        []
        if allowed
        else [
            {
                f"event_id": actual[f"event_id"],
                f"reason_code": f"MENTION_REQUIRED",
                f"retryable": False,
            },
        ]
    )
    assert len(queued) == int(allowed)
    assert actual[f"metadata"][f"bot_mentioned"] is mentioned
    assert actual[f"content_parts"] == [
        {f"type": f"text", f"text": f"hello"},
    ]
    assert actual[f"metadata"][f"incoming_raw"][f"content"] == content
    await eventually(lambda: driver._platform._state.last_seq == 2)
    server.push(
        {
            f"op": 0,
            f"s": 3,
            f"t": f"GROUP_MESSAGE_CREATE",
            f"d": {
                **data,
                f"id": f"incoming-B",
                f"content": f"<@bot-A> next message",
                f"mentions": [{f"id": f"bot-A", f"is_you": True}],
            },
        },
    )
    await eventually(lambda: driver._platform._state.last_seq == 3)
    assert len(server.connections) == 1
    assert len(queued) == int(allowed) + 1
    assert queued[-1][f"content_parts"][0].text == f"next message"
    followup = peer.batches[-1][f"events"][0]
    result = await send(
        peer,
        identity,
        followup[f"response_handle"],
        TEXT,
    )
    assert result[f"state"] == f"acknowledged"
    reply = server.api_rows()[-1]
    assert reply[f"path"] == f"/v2/groups/group-A/messages"
    assert reply[f"body"][f"msg_id"] == f"incoming-B"


@pytest.mark.parametrize(f"openid_key", [f"member_openid", f"id"])
@pytest.mark.parametrize(f"is_you", [False, True])
@pytest.mark.parametrize(
    f"content,expected",
    [
        (f" <@bot-A> hello ", f"hello"),
        (f"hello<@bot-A> world", f"hello world"),
        (f"<@bot-A>hello<@bot-A>", f"hello"),
        (
            f"<@bot-A><@other-user> hello <@all>",
            f"<@other-user> hello <@all>",
        ),
        (f"<@bot-A>", None),
        (f"<@bot-A>\nhello\n  world", f"hello\n  world"),
    ],
)
async def test_full_group_messages_strip_only_self_mentions(
    native_driver,
    openid_key,
    is_you,
    content,
    expected,
):
    driver, peer, _, server = native_driver
    data = {
        f"id": f"incoming-A",
        f"content": content,
        f"author": {f"member_openid": f"actor-A"},
        f"group_openid": f"group-A",
        f"mentions": [
            {openid_key: f"bot-A", f"is_you": is_you},
            {f"id": f"other-user", f"is_you": False},
        ],
    }
    server.push(
        {f"op": 0, f"s": 2, f"t": f"GROUP_MESSAGE_CREATE", f"d": data},
    )
    await eventually(lambda: driver._platform._state.last_seq == 2)
    expected_text = expected if is_you else content.strip()
    if expected_text is None:
        assert not peer.batches
        return
    actual = peer.batches[0][f"events"][0]
    assert actual[f"content_parts"] == [
        {f"type": f"text", f"text": expected_text},
    ]
    assert actual[f"metadata"][f"bot_mentioned"] is is_you
    assert actual[f"metadata"][f"incoming_raw"] == data


async def test_self_mention_only_keeps_attachments(native_driver):
    driver, peer, _, server = native_driver
    attachments = [
        {f"content_type": f"voice", f"asr_refer_text": f"voice message"},
    ]
    server.push(
        {
            f"op": 0,
            f"s": 2,
            f"t": f"GROUP_MESSAGE_CREATE",
            f"d": {
                f"id": f"incoming-A",
                f"content": f"<@bot-A>",
                f"author": {f"member_openid": f"actor-A"},
                f"group_openid": f"group-A",
                f"mentions": [{f"id": f"bot-A", f"is_you": True}],
                f"attachments": attachments,
            },
        },
    )
    await eventually(lambda: driver._platform._state.last_seq == 2)
    actual = peer.batches[0][f"events"][0]
    assert actual[f"content_parts"] == [
        {f"type": f"text", f"text": f"voice message"},
    ]
    assert actual[f"metadata"][f"bot_mentioned"] is True
    assert actual[f"metadata"][f"incoming_raw"][f"attachments"] == attachments


async def test_heartbeat_and_stop_close_native_resources(
    native_driver,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger=f"qwenpaw_channel_qq.platform")
    driver, _, _, server = native_driver
    platform = driver._platform
    await eventually(lambda: any(frame["op"] == 1 for frame in server.frames))
    assert next(frame for frame in server.frames if frame["op"] == 1)["d"] == 1
    await eventually(lambda: f"QQ heartbeat acknowledged" in caplog.text)
    identify = next(frame for frame in server.frames if frame["op"] == 2)
    assert identify["d"] == {
        "token": "QQBot native-token",
        "intents": (1 << 30) | (1 << 12) | (1 << 25) | (1 << 1) | (1 << 26),
        "shard": [0, 1],
    }
    pong = server.connections[-1].ping(b"independent-native-ping")
    assert await asyncio.to_thread(pong.wait, 1)
    thread, client, sync_client, socket = (
        platform._ws_thread,
        platform._http,
        platform._sync_http,
        platform._ws,
    )
    await driver.stop()
    assert not thread.is_alive() and client.is_closed and sync_client.is_closed
    assert not socket.connected
    assert platform._ws_thread is None and driver._platform is None
    await driver.stop()


async def send_stream(
    peer,
    identity,
    handle,
    *,
    operation,
    sequence,
    accumulated_text,
    delivery="delivery-A",
    target_delivery_id=None,
    stream_type="message",
):
    fields = {
        **identity,
        "to_handle": handle,
        "delivery_id": delivery,
        "operation": operation,
        "stream_type": stream_type,
        "sequence": sequence,
        "accumulated_text": accumulated_text,
    }
    if target_delivery_id is not None:
        fields["target_delivery_id"] = target_delivery_id
    params = SendParams.from_mapping(fields)
    return await peer.methods["channel.send"](params, None)


async def test_stream_slices_extend_the_delivered_prefix(
    native_driver,
    caplog,
):
    driver, peer, identity, server = native_driver
    driver_logger = type(driver).__module__
    caplog.set_level(logging.DEBUG, logger=driver_logger)
    driver._config["streaming_enabled"] = True
    server.reject_prefix_rewrites = True
    handle = await open_route(
        peer,
        identity,
        "qq:c2c:user-A",
        message_id="original-msg",
    )
    start = await send_stream(
        peer,
        identity,
        handle,
        operation="stream.start",
        sequence=0,
        accumulated_text="...",
    )
    assert start["state"] == "acknowledged"
    # The host opens every stream with a placeholder slice. QQ rejects a later
    # ``replace`` slice that does not start with what it already delivered, so
    # the placeholder must never reach the wire: the stream opens with real
    # text instead.
    assert server.api_rows() == []
    assert not any(record.name == driver_logger for record in caplog.records)
    first = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-B",
        operation="stream.delta",
        sequence=1,
        target_delivery_id="delivery-A",
        accumulated_text="first",
    )
    assert first["state"] == "acknowledged"
    second = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-C",
        operation="stream.delta",
        sequence=2,
        target_delivery_id="delivery-A",
        accumulated_text="first more",
    )
    assert second["state"] == "acknowledged"
    end = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-D",
        operation="stream.end",
        sequence=3,
        target_delivery_id="delivery-A",
        accumulated_text="first more now",
    )
    assert end["state"] == "acknowledged"
    assert [
        (record.levelno, record.message)
        for record in caplog.records
        if record.name == driver_logger
    ] == [
        (logging.DEBUG, f"QQ stream opened type=message"),
        (logging.DEBUG, f"QQ stream ended type=message index=2"),
    ]

    rows = server.api_rows()
    assert [row["path"] for row in rows] == [
        "/v2/users/user-A/stream_messages",
    ] * 3
    assert [row["auth"] for row in rows] == ["QQBot native-token"] * 3
    first_row, middle, last = (row["body"] for row in rows)
    assert first_row == {
        "input_mode": "replace",
        "input_state": 1,
        "index": 0,
        "content_type": "markdown",
        "content_raw": "first",
        "msg_id": "original-msg",
        "msg_seq": 1,
    }
    assert middle == {
        "input_mode": "replace",
        "input_state": 1,
        "index": 1,
        "content_type": "markdown",
        "content_raw": "first more",
        "msg_id": "original-msg",
        "msg_seq": 1,
        "stream_msg_id": "sent",
    }
    assert last == {
        "input_mode": "replace",
        "input_state": 10,
        "index": 2,
        "content_type": "markdown",
        "content_raw": "first more now",
        "msg_id": "original-msg",
        "msg_seq": 1,
        "stream_msg_id": "sent",
    }


@pytest.fixture
def host_proxy(native_driver, monkeypatch):
    driver, peer, identity, _ = native_driver
    driver._config["streaming_enabled"] = True
    code_root = ROOT / "plugins" / "channel" / "qq"
    descriptor_path = code_root / "channel.json"
    descriptor = SharedChannelDescriptor.load(descriptor_path)
    proxy = IsolatedChannelProxy(
        None,
        descriptor=descriptor,
        launch_spec=LaunchSpec(
            python_executable=sys.executable,
            support_root=ROOT,
            code_root=code_root,
            descriptor_path=descriptor_path,
            source_revision="test",
            descriptor=descriptor,
            requirements=(),
            qwenpaw_version="1.0.0",
            config={"streaming_enabled": True},
            **identity,
        ),
    )

    async def call(method, params):
        if method == "channel.send":
            params = SendParams.from_mapping(params)
        return await peer.methods[method](params, None)

    monkeypatch.setattr(proxy.channel_process, "call", call)
    monkeypatch.setattr(
        proxy.channel_process,
        "health_snapshot",
        lambda: {"state": "ready", "platform_state": "connected", **identity},
    )
    return proxy


@pytest.mark.parametrize("first_operation", ["delta", "end"])
@pytest.mark.parametrize("status", [400, 500])
async def test_host_falls_back_only_when_qq_rejects_opening(
    native_driver,
    host_proxy,
    caplog,
    first_operation,
    status,
):
    _, peer, identity, server = native_driver
    proxy = host_proxy
    proxy_logger = IsolatedChannelProxy.__module__
    caplog.set_level(logging.INFO, logger=proxy_logger)
    handle = await open_route(peer, identity, message_id="original-msg")
    meta = {"response_handle": handle}
    args = (None, handle, None, meta, "message")
    await proxy.on_streaming_start(*args)
    server.reject_next_stream = status

    async def deliver():
        if first_operation == "delta":
            await proxy.on_streaming_delta(*args, accumulated_text="first")
        await proxy.on_streaming_end(*args, accumulated_text="full answer")

    rows = server.api_rows
    if status == 500:
        with pytest.raises(ChannelDeliveryError) as rejected:
            await deliver()
        assert rejected.value.side_effect_possible
        assert len(rows()) == 1
        assert rows()[0]["path"].endswith("/stream_messages")
    else:
        await deliver()
        assert [row["path"].rsplit("/", 1)[-1] for row in rows()] == [
            "stream_messages",
            "messages",
        ]
        assert rows()[-1]["body"]["markdown"] == {"content": "full answer"}
        assert meta["_isolated_streams"] == {}
        # A sealed draft without an open card remains in history only.
        sealed = SimpleNamespace(metadata={"segment_end": "steering"})
        await proxy.on_streaming_end(
            None,
            handle,
            sealed,
            meta,
            "message",
            "superseded draft",
        )
        assert len(rows()) == 2
    fallback_logs = [
        (record.levelno, record.message)
        for record in caplog.records
        if record.name == proxy_logger
        and f"using non-streaming reply path" in record.message
    ]
    if status == 500:
        assert fallback_logs == []
    else:
        assert fallback_logs == [
            (
                logging.INFO,
                f"qq stream open rejected at stream.{first_operation}; "
                f"using non-streaming reply path",
            ),
        ]


async def test_steering_closes_qq_card_with_only_its_dispatched_prefix(
    native_driver,
    host_proxy,
    monkeypatch,
):
    from agentscope.event import EventType
    from qwenpaw.app.channels import isolated_proxy
    from qwenpaw.runtime.envelope import Envelope
    from qwenpaw.schemas import AgentRequest, Message, TextContent

    _, peer, identity, server = native_driver
    server.reject_prefix_rewrites = True
    handle = await open_route(peer, identity, message_id="original-msg")
    meta = {"response_handle": handle}
    request = AgentRequest(session_id="one", user_id="alice")
    envelope = Envelope(session_id="one")
    host_proxy._STREAM_DELTA_MIN_INTERVAL_S = 0
    now = 10.0
    monkeypatch.setattr(
        isolated_proxy,
        "time",
        SimpleNamespace(monotonic=lambda: now),
    )
    preview_sent, suffix_pending = asyncio.Event(), asyncio.Event()
    release, suffix_settled = asyncio.Event(), asyncio.Event()
    original = host_proxy._send_operation

    async def send(target, meta, operation, **fields):
        body = fields.get("accumulated_text", "")
        if operation == "stream.delta" and body.endswith("not yet sent"):
            suffix_pending.set()
            await release.wait()
        result = await original(target, meta, operation, **fields)
        if operation == "stream.delta":
            if body == "stock":
                preview_sent.set()
            elif body.endswith("not yet sent"):
                suffix_settled.set()
        return result

    monkeypatch.setattr(host_proxy, "_send_operation", send)

    async def emit(kind, text="", block="stock"):
        event = SimpleNamespace(type=kind, block_id=block, delta=text)
        async for output in envelope.translate_event(event):
            await enqueue(output)

    try:
        async with asyncio.timeout(3):
            async with host_proxy._native_reply_sender(
                request,
                handle,
                meta,
            ) as enqueue:
                await emit(EventType.TEXT_BLOCK_DELTA, "stock")
                await preview_sent.wait()
                now += 1
                await emit(EventType.TEXT_BLOCK_DELTA, " not yet sent")
                await suffix_pending.wait()
                await emit(EventType.TEXT_BLOCK_END)
                boundary = [
                    event async for event in envelope.close_input_segment()
                ]
                correction = Message(
                    role="user",
                    object="message",
                    content=[TextContent(text="dinner?")],
                ).completed()
                envelope.publish_input_boundary("hint", boundary)
                envelope.publish_steer("hint", correction)
                release.set()
                await suffix_settled.wait()
                await emit(EventType.HINT_BLOCK, block="hint")
                await emit(EventType.TEXT_BLOCK_DELTA, "dinner", block="meal")
                await emit(EventType.TEXT_BLOCK_END, block="meal")
                async for output in envelope.finalize():
                    await enqueue(output)
    finally:
        release.set()
        await host_proxy._stop_stream_flushes(meta)

    assert [
        (row["body"]["content_raw"], row["body"]["input_state"])
        for row in server.api_rows()
    ] == [("stock", 1), ("stock", 10), ("dinner", 1), ("dinner", 10)]


@pytest.mark.parametrize(
    ("first", "suffix"),
    [("answer  ", ""), ("  answer\n\n\n", "more")],
)
async def test_stream_end_preserves_prefix_after_scroll_cleanup(
    native_driver,
    first,
    suffix,
):
    _, peer, identity, server = native_driver
    server.reject_prefix_rewrites = True
    handle = await open_route(peer, identity, message_id="original-msg")
    await send_stream(
        peer,
        identity,
        handle,
        operation="stream.start",
        sequence=0,
        accumulated_text="...",
    )
    await send_stream(
        peer,
        identity,
        handle,
        operation="stream.delta",
        sequence=1,
        accumulated_text=first,
        delivery="delivery-B",
        target_delivery_id="delivery-A",
    )
    final = await send_stream(
        peer,
        identity,
        handle,
        operation="stream.end",
        sequence=2,
        accumulated_text=strip_headline(f"{first}{suffix}\n⟦ title ⟧"),
        delivery="delivery-C",
        target_delivery_id="delivery-A",
    )
    assert final["state"] == "acknowledged"
    rows = [row["body"] for row in server.api_rows()]
    assert [row["content_raw"] for row in rows] == [first, f"{first}{suffix}"]
    assert [row["input_state"] for row in rows] == [1, 10]


async def test_stream_policy_is_c2c_only(native_driver):
    driver, peer, identity, _ = native_driver
    anchored = await open_route(
        peer,
        identity,
        "qq:c2c:user-A",
        message_id="original-msg",
    )
    group = await open_route(
        peer,
        identity,
        "qq:group:group-A",
        message_id="original-msg",
    )
    assert driver.response_policy(anchored).streaming is False
    driver._config["streaming_enabled"] = True
    assert driver.response_policy(anchored).streaming is True
    assert driver.response_policy(group).streaming is False
    # A stream is a passive reply: without the inbound ``msg_id`` anchor QQ
    # would reject every slice, so such routes stay on the message path.
    unanchored = await open_route(peer, identity, "qq:c2c:user-B")
    assert driver.response_policy(unanchored).streaming is False


async def test_stream_start_rejects_non_c2c_route(native_driver):
    driver, peer, identity, server = native_driver
    driver._config["streaming_enabled"] = True
    platform = driver._platform
    route = {"message_type": "group", "group_openid": "group-A"}
    with pytest.raises(Exception) as excinfo:
        await platform.start_stream(route, "text")
    assert getattr(excinfo.value, "reason_code", "") == (
        "STREAM_ROUTE_UNSUPPORTED"
    )
    assert server.api_rows() == []


async def test_lost_slice_response_keeps_index_monotonic(native_driver):
    driver, peer, identity, server = native_driver
    driver._config["streaming_enabled"] = True
    handle = await open_route(
        peer,
        identity,
        "qq:c2c:user-A",
        message_id="original-msg",
    )
    assert (
        await send_stream(
            peer,
            identity,
            handle,
            operation="stream.start",
            sequence=0,
            accumulated_text="...",
        )
    )["state"] == "acknowledged"
    assert (
        await send_stream(
            peer,
            identity,
            handle,
            delivery="delivery-B",
            operation="stream.delta",
            sequence=1,
            target_delivery_id="delivery-A",
            accumulated_text="first",
        )
    )["state"] == "acknowledged"
    server.drop_next = 1
    lost = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-C",
        operation="stream.delta",
        sequence=2,
        target_delivery_id="delivery-A",
        accumulated_text="first more",
    )
    assert lost["state"] == "unknown"
    recovered = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-D",
        operation="stream.delta",
        sequence=3,
        target_delivery_id="delivery-A",
        accumulated_text="first more still",
    )
    assert recovered["state"] == "acknowledged"
    # QQ accepted index 1 even though its response was lost, so the next
    # slice continues at 2 instead of resending an index QQ already saw.
    assert [row["body"]["index"] for row in server.api_rows()] == [0, 1, 2]
    assert server.api_rows()[-1]["body"]["content_raw"] == "first more still"


async def test_stream_type_is_preserved_and_validated(native_driver):
    driver, peer, identity, server = native_driver
    driver._config["streaming_enabled"] = True
    handle = await open_route(peer, identity, "qq:c2c:user-A")
    start = await send_stream(
        peer,
        identity,
        handle,
        operation="stream.start",
        sequence=0,
        accumulated_text="...",
        stream_type="reasoning",
    )
    assert start["state"] == "acknowledged"
    reasoning = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-B",
        operation="stream.delta",
        sequence=1,
        target_delivery_id="delivery-A",
        accumulated_text="thinking more",
        stream_type="reasoning",
    )
    assert reasoning["state"] == "acknowledged"
    mismatch = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-C",
        operation="stream.delta",
        sequence=2,
        target_delivery_id="delivery-A",
        accumulated_text="answer",
    )
    assert mismatch["state"] == "failed"
    assert mismatch["reason_code"] == "STREAM_TYPE_MISMATCH"
    assert [row["body"]["content_raw"] for row in server.api_rows()] == [
        "thinking more",
    ]


@pytest.mark.parametrize(
    (f"outcome", f"cleanup_status"),
    [
        (f"completed", 200),
        (f"failed", 200),
        (f"cancelled", 200),
        (f"completed", 500),
    ],
)
async def test_cleanup_closes_unfinished_stream(
    native_driver,
    caplog,
    outcome,
    cleanup_status,
):
    driver, peer, identity, server = native_driver
    driver_logger = type(driver).__module__
    caplog.set_level(logging.DEBUG, logger=driver_logger)
    driver._config["streaming_enabled"] = True
    handle = await open_route(
        peer,
        identity,
        "qq:c2c:user-A",
        message_id="original-msg",
    )
    await send_stream(
        peer,
        identity,
        handle,
        operation="stream.start",
        sequence=0,
        accumulated_text="...",
    )
    await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-B",
        operation="stream.delta",
        sequence=1,
        target_delivery_id="delivery-A",
        accumulated_text="first more",
    )
    closing_index = 1
    if outcome == "failed":
        server.reject_next_stream = 400
        rejected = await send_stream(
            peer,
            identity,
            handle,
            operation="stream.end",
            sequence=2,
            accumulated_text="first more final",
            delivery="delivery-C",
            target_delivery_id="delivery-A",
        )
        assert rejected["state"] == "failed"
        closing_index = 2
    finish = ResponseFinishParams.from_mapping(
        {**identity, "response_handle": handle, "outcome": outcome},
    )
    caplog.clear()
    if cleanup_status == 500:
        server.reject_next_stream = cleanup_status
    await peer.methods["channel.response.finish"](finish, None)
    cleanup_logs = [
        (record.levelno, record.message)
        for record in caplog.records
        if record.name == driver_logger
    ]
    if cleanup_status == 500:
        assert cleanup_logs == [
            (
                logging.WARNING,
                f"QQ stream cleanup not confirmed "
                f"reason=PLATFORM_RESULT_UNKNOWN side_effect_possible=True",
            ),
        ]
    else:
        assert cleanup_logs == [
            (
                logging.DEBUG,
                f"QQ stream closed by cleanup index={closing_index}",
            ),
        ]
    rows = server.api_rows()
    assert [row["body"]["index"] for row in rows] == list(
        range(closing_index + 1),
    )
    closing = rows[-1]["body"]
    assert closing == {
        "input_mode": "replace",
        "input_state": 10,
        "index": closing_index,
        "content_type": "markdown",
        "content_raw": "first more",
        "msg_id": "original-msg",
        "msg_seq": 1,
        "stream_msg_id": "sent",
    }
    snapshot = driver._routes.snapshot(handle)
    assert snapshot is None or all(
        dict(ref.attributes).get("final") == "true"
        for ref in snapshot.resource_refs
        if ref.kind == "qq.delivery"
    )


async def test_lost_end_slice_is_not_closed_twice(native_driver):
    driver, peer, identity, server = native_driver
    driver._config["streaming_enabled"] = True
    handle = await open_route(peer, identity, "qq:c2c:user-A")
    await send_stream(
        peer,
        identity,
        handle,
        operation="stream.start",
        sequence=0,
        accumulated_text="...",
    )
    await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-B",
        operation="stream.delta",
        sequence=1,
        target_delivery_id="delivery-A",
        accumulated_text="first",
    )
    server.drop_next = 1
    lost = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-C",
        operation="stream.end",
        sequence=2,
        target_delivery_id="delivery-A",
        accumulated_text="first final",
    )
    assert lost["state"] == "unknown"
    finish = ResponseFinishParams.from_mapping(
        {**identity, "response_handle": handle, "outcome": "completed"},
    )
    await peer.methods["channel.response.finish"](finish, None)
    # The end slice may already be applied on QQ, so cleanup records unknown
    # evidence instead of appending a second closing slice.
    assert [row["body"]["input_state"] for row in server.api_rows()] == [
        1,
        10,
    ]


async def test_cleanup_skips_already_ended_stream(native_driver):
    driver, peer, identity, server = native_driver
    driver._config["streaming_enabled"] = True
    handle = await open_route(peer, identity, "qq:c2c:user-A")
    await send_stream(
        peer,
        identity,
        handle,
        operation="stream.start",
        sequence=0,
        accumulated_text="first",
    )
    await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-B",
        operation="stream.end",
        sequence=1,
        target_delivery_id="delivery-A",
        accumulated_text="final answer",
    )
    finish = ResponseFinishParams.from_mapping(
        {**identity, "response_handle": handle, "outcome": "completed"},
    )
    await peer.methods["channel.response.finish"](finish, None)
    assert [row["body"]["input_state"] for row in server.api_rows()] == [
        1,
        10,
    ]


async def test_empty_stream_finishes_without_native_message(native_driver):
    driver, peer, identity, server = native_driver
    driver._config["streaming_enabled"] = True
    handle = await open_route(peer, identity, "qq:c2c:user-A")
    await send_stream(
        peer,
        identity,
        handle,
        operation="stream.start",
        sequence=0,
        accumulated_text="...",
    )
    ended = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-B",
        operation="stream.end",
        sequence=1,
        target_delivery_id="delivery-A",
        accumulated_text="",
    )
    assert ended["state"] == "acknowledged"
    late_delta = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-C",
        operation="stream.delta",
        sequence=2,
        target_delivery_id="delivery-A",
        accumulated_text="late text",
    )
    assert late_delta["state"] == "failed"
    assert late_delta["reason_code"] == "STREAM_SEQUENCE_STALE"
    assert server.api_rows() == []


async def test_cleanup_closes_each_unfinished_stream(native_driver):
    driver, peer, identity, server = native_driver
    driver._config["streaming_enabled"] = True
    handle = await open_route(peer, identity, "qq:c2c:user-A")
    await send_stream(
        peer,
        identity,
        handle,
        operation="stream.start",
        sequence=0,
        accumulated_text="...",
        stream_type="reasoning",
    )
    await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-B",
        operation="stream.delta",
        sequence=1,
        target_delivery_id="delivery-A",
        accumulated_text="thinking",
        stream_type="reasoning",
    )
    await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-C",
        operation="stream.start",
        sequence=0,
        accumulated_text="...",
    )
    await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-D",
        operation="stream.delta",
        sequence=1,
        target_delivery_id="delivery-C",
        accumulated_text="answer",
    )
    finish = ResponseFinishParams.from_mapping(
        {**identity, "response_handle": handle, "outcome": "cancelled"},
    )
    await peer.methods["channel.response.finish"](finish, None)
    rows = [row["body"] for row in server.api_rows()]
    # Each stream keeps its own message and closes with its own next index.
    assert [
        (row["msg_seq"], row["index"], row["input_state"]) for row in rows
    ] == [
        (1, 0, 1),
        (2, 0, 1),
        (1, 1, 10),
        (2, 1, 10),
    ]
    assert [row["content_raw"] for row in rows[2:]] == ["thinking", "answer"]


async def test_slice_without_recorded_stream_type_still_streams(native_driver):
    driver, peer, identity, server = native_driver
    driver._config["streaming_enabled"] = True
    handle = await open_route(peer, identity, "qq:c2c:user-A")
    await send_stream(
        peer,
        identity,
        handle,
        operation="stream.start",
        sequence=0,
        accumulated_text="first",
    )
    # Resources persisted before ``stream_type`` was recorded carry no kind,
    # so they must keep streaming instead of failing every later slice.
    ref = driver._delivery_resource(handle, "delivery-A")
    driver._routes.record_delivery(
        handle,
        [
            ResponseResourceRef.create(
                "qq.delivery",
                "delivery-A",
                {
                    key: value
                    for key, value in dict(ref.attributes).items()
                    if key != "stream_type"
                },
            ),
        ],
    )
    delta = await send_stream(
        peer,
        identity,
        handle,
        delivery="delivery-B",
        operation="stream.delta",
        sequence=1,
        target_delivery_id="delivery-A",
        accumulated_text="first more",
        stream_type="reasoning",
    )
    assert delta["state"] == "acknowledged"
    assert [row["body"]["index"] for row in server.api_rows()] == [0]


async def test_stopped_run_closes_qq_preview_without_a_model_final(
    native_driver,
    host_proxy,
    monkeypatch,
):
    from agentscope.event import EventType
    from qwenpaw.app.sessions.registry import SessionRegistry
    from qwenpaw.app.sessions.runtime import RunRequest
    from qwenpaw.runtime.envelope import Envelope
    from qwenpaw.schemas import AgentRequest

    _, peer, identity, server = native_driver
    handle = await open_route(peer, identity, message_id="stock")
    request = AgentRequest(session_id="one", user_id="alice")
    meta = {"response_handle": handle}
    preview, pending, release, cancelled = (asyncio.Event() for _ in range(4))
    original = host_proxy._send_operation

    async def send(target, meta, operation, **fields):
        text = fields.get("accumulated_text", "")
        if operation == "stream.delta":
            if text == "stock":
                result = await original(target, meta, operation, **fields)
                # Allow a second preview without depending on elapsed time.
                meta["_isolated_streams"]["message"]["last_preview_at"] = None
                preview.set()
                return result
            pending.set()
            await release.wait()
        return await original(target, meta, operation, **fields)

    monkeypatch.setattr(host_proxy, "_send_operation", send)
    host_proxy._STREAM_DELTA_MIN_INTERVAL_S = 0

    async def execute(_):
        yield 'data: {"object":"response","status":"in_progress"}\n\n'
        envelope = Envelope(session_id="one")
        async with host_proxy._native_reply_sender(
            request,
            handle,
            meta,
        ) as enqueue:
            try:
                for text in ("stock", " suffix"):
                    async for event in envelope.translate_event(
                        SimpleNamespace(
                            type=EventType.TEXT_BLOCK_DELTA,
                            block_id="one",
                            delta=text,
                        ),
                    ):
                        await enqueue(event)
                    await preview.wait()
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    registry = SessionRegistry()
    run = registry.start_if_idle(
        "one",
        RunRequest(request, execute, owner=object()),
    )
    try:
        async with asyncio.timeout(3):
            await pending.wait()
            assert registry.begin_stop("one", run.run_id) is run
            run.cancel("user")
            await cancelled.wait()
            assert registry.active_run("one") is run
            release.set()
            await run.wait()
    finally:
        release.set()
        run.cancel("test cleanup")
        await asyncio.wait_for(run.wait(), 3)
    assert run.outcome == "cancelled"
    assert [
        (row["body"]["content_raw"], row["body"]["input_state"])
        for row in server.api_rows()
    ] == [("stock", 1), ("stock", 10)]
    assert not meta["_isolated_streams"] and not host_proxy._stream_flush_tasks
