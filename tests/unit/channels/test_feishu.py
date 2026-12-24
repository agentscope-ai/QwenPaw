# -*- coding: utf-8 -*-
"""Feishu native parsing, response cards and SDK lifecycle."""

import asyncio
import io
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import httpx
import pytest
import pytest_asyncio
from qwenpaw.app.channels.isolated_proxy import IsolatedChannelProxy
from qwenpaw.app.channels.process_supervisor import LaunchSpec
from qwenpaw.channel_protocol.models import (
    ReactionParams,
    ResponseFinishParams,
    SendParams,
)
from qwenpaw.channel_protocol.shared import SharedChannelDescriptor
from qwenpaw.schemas import (
    AgentResponse,
    FileContent,
    Message,
    MessageType,
    Role,
    RunStatus,
    TextContent,
)
from tests.channel_support.driver import ROOT, bind, module

pytestmark = pytest.mark.asyncio


def namespace(value):
    if isinstance(value, dict):
        return NS(**{k: namespace(v) for k, v in value.items()})
    if isinstance(value, list):
        return [namespace(v) for v in value]
    return value


def ok(**values):
    return NS(success=lambda: True, data=NS(**values), code=0, msg="")


class WebSocket:
    def __init__(self, *args, **kwargs):
        self._conn = None

    async def _connect(self):
        lost = asyncio.Event()
        self.lose_connection = lost.set

        async def recv():
            await lost.wait()
            raise ConnectionError(f"WebSocket closed by peer")

        self._conn = NS(close=self._disconnect, recv=recv)
        asyncio.create_task(self._receive_message_loop())

    async def _ping_loop(self):
        await asyncio.Event().wait()

    async def _disconnect(self):
        self._conn = None


class Api:
    def __init__(self, kind, rows):
        self.kind, self.rows = kind, rows

    async def acreate(self, request):
        body = request.request_body
        row = {
            "kind": self.kind,
            "receive_id_type": getattr(request, "receive_id_type", None),
            "receive_id": getattr(body, "receive_id", None),
            "msg_type": getattr(body, "msg_type", None),
            "content": getattr(body, "content", None),
            "data": getattr(body, "data", None),
        }
        if self.kind == "image":
            row["bytes"] = body.image.read()
        elif self.kind == "file":
            row["file_name"] = body.file_name
            row["file_type"] = body.file_type
            row["bytes"] = body.file.read()
        self.rows.append(row)
        return ok(
            message_id="sent",
            image_key="img-uploaded",
            file_key="file-uploaded",
            card_id="card-A",
        )

    async def areply(self, request):
        self.rows.append(
            {
                "kind": "reply",
                "message_id": request.message_id,
                "msg_type": request.request_body.msg_type,
                "content": request.request_body.content,
            },
        )
        return ok(message_id="reply")

    async def aget(self, request):
        return NS(success=lambda: True, file=io.BytesIO(b"inbound-image"))

    async def acontent(self, request):
        self.rows.append(
            {
                "kind": "update",
                "card_id": request.card_id,
                "content": request.request_body.content,
            },
        )
        return ok()

    async def asettings(self, request):
        self.rows.append(
            {
                "kind": "settings",
                "card_id": request.card_id,
                "settings": request.request_body.settings,
            },
        )
        return ok()


@pytest_asyncio.fixture
async def native_transport(tmp_path, monkeypatch):
    if not isinstance(
        getattr(sys.modules.get("lark_oapi"), "__file__", None),
        str,
    ):
        monkeypatch.delitem(sys.modules, "lark_oapi", raising=False)
    platform_module = module("feishu", "platform")
    rows = []
    client = NS(
        _config=NS(),
        im=NS(
            v1=NS(
                **{
                    name: Api(kind, rows)
                    for name, kind in [
                        ("message", "create"),
                        ("image", "image"),
                        ("file", "file"),
                        ("message_resource", "download"),
                        ("message_reaction", "reaction"),
                    ]
                },
            ),
        ),
        cardkit=NS(
            v1=NS(card=Api("card", rows), card_element=Api("update", rows)),
        ),
    )

    class Builder:
        def __getattr__(self, name):
            return lambda *args: self

        def build(self):
            return client

    monkeypatch.setattr(platform_module.lark.Client, "builder", Builder)
    monkeypatch.setattr(
        platform_module.TokenManager,
        "get_self_tenant_token",
        staticmethod(lambda _: "token"),
    )
    monkeypatch.setattr(platform_module.lark_ws, "Client", WebSocket)
    real_http = httpx.AsyncClient

    def http_client(**kwargs):
        return real_http(
            **kwargs,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={"code": 0, "bot": {"open_id": "ou_bot"}},
                ),
            ),
        )

    monkeypatch.setattr(platform_module.httpx, "AsyncClient", http_client)
    driver = module("feishu").FeishuDriver()
    peer, identity = bind("feishu", driver, tmp_path)
    try:
        yield NS(
            driver=driver,
            peer=peer,
            identity=identity.to_mapping(),
            rows=rows,
            config={
                f"app_id": f"app-test",
                f"app_secret": f"secret",
                f"workspace_dir": str(tmp_path),
                f"streaming_enabled": True,
                f"require_mention": True,
            },
        )
    finally:
        await driver.stop()


@pytest_asyncio.fixture
async def native(native_transport, request):
    await native_transport.driver.start(
        {**native_transport.config, **getattr(request, "param", {})},
    )
    return native_transport


def message(
    mid,
    *,
    sender="ou_alice",
    group=False,
    mentioned=False,
    thread="",
    kind="text",
    content=None,
    **header,
):
    return {
        "header": {"event_id": mid, **header},
        "event": {
            "sender": {"sender_id": {"open_id": sender}, "name": "Alice"},
            "message": {
                "message_id": mid,
                "chat_id": "oc_room",
                "chat_type": "group" if group else "p2p",
                "thread_id": thread,
                "message_type": kind,
                "content": json.dumps(
                    content
                    or {"text": "@_user_1 hello" if mentioned else "hello"},
                ),
                "mentions": (
                    [{"id": {"open_id": "ou_bot"}, "key": "@_user_1"}]
                    if mentioned
                    else []
                ),
            },
        },
    }


async def ingress(rt, value):
    await rt.driver._platform._dispatch_native_message(
        namespace(value),
        rt.driver._message,
    )
    return rt.peer.batches[-1]["events"][0] if rt.peer.batches else None


async def send(rt, handle, parts=None, **fields):
    params = SendParams.from_mapping(
        {
            **rt.identity,
            "to_handle": handle,
            "delivery_id": "delivery",
            "operation": "message.create",
            **(
                {"content_parts": parts or []}
                if not fields.get("operation", "").startswith("stream.")
                else {}
            ),
            **fields,
        },
    )
    return await rt.peer.methods["channel.send"](params, None)


@pytest.mark.parametrize("group", [False, True])
async def test_dm_and_group_mention_keep_sender_and_reply_target(
    native,
    group,
):
    rt = native
    if group:
        await ingress(rt, message("ignored", group=True))
        assert not rt.peer.batches
    event = await ingress(
        rt,
        message("accepted", group=group, mentioned=group),
    )
    assert event["acl_sender_id"] == "ou_alice"
    assert event["conversation"]["type"] == ("group" if group else "dm")
    assert event["content_parts"] == [{"type": "text", "text": "hello"}]
    assert (
        await send(
            rt,
            event["response_handle"],
            [{"type": "text", "text": "answer"}],
        )
    )["state"] == "acknowledged"
    row = next(r for r in rt.rows if r["kind"] == "create")
    assert row["receive_id"] == ("oc_room" if group else "ou_alice")
    assert "answer" in row["content"]


@pytest.mark.parametrize(
    ("message_type", "content", "mentions"),
    [
        ("text", {"text": '<at user_id="all">所有人</at> hello'}, []),
        (
            "text",
            {"text": "@_user_2 hello"},
            [{"key": "@_user_2", "id": {"user_id": "all"}}],
        ),
        (
            "post",
            {"content": [[{"tag": "at", "user_id": "all"}]]},
            [],
        ),
    ],
)
@pytest.mark.parametrize(
    "native",
    [{"ignore_mention_all": True, "require_mention": False}],
    indirect=True,
)
async def test_group_broadcast_only_drops_supported_encodings(
    native,
    message_type,
    content,
    mentions,
):
    event = message(
        "broadcast",
        group=True,
        kind=message_type,
        content=content,
    )
    event["event"]["message"]["mentions"].extend(mentions)
    assert await ingress(native, event) is None


@pytest.mark.parametrize(
    ("native", "broadcast", "direct", "accepted"),
    [
        (
            {"ignore_mention_all": True, "require_mention": False},
            True,
            False,
            False,
        ),
        (
            {"ignore_mention_all": True, "require_mention": False},
            False,
            True,
            True,
        ),
        (
            {"ignore_mention_all": True, "require_mention": False},
            True,
            True,
            True,
        ),
        (
            {"ignore_mention_all": True, "require_mention": False},
            False,
            False,
            True,
        ),
        (
            {"ignore_mention_all": True, "require_mention": True},
            True,
            False,
            False,
        ),
        (
            {"ignore_mention_all": True, "require_mention": True},
            False,
            True,
            True,
        ),
        (
            {"ignore_mention_all": True, "require_mention": True},
            True,
            True,
            True,
        ),
        (
            {"ignore_mention_all": True, "require_mention": True},
            False,
            False,
            False,
        ),
    ],
    indirect=["native"],
)
async def test_group_mention_policy_runs_before_downloading_attachments(
    native,
    monkeypatch,
    broadcast,
    direct,
    accepted,
):
    platform = native.driver._platform
    download = AsyncMock(wraps=platform._download_resource)
    monkeypatch.setattr(platform, "_download_resource", download)
    event = await ingress(
        native,
        message(
            "post",
            group=True,
            mentioned=direct,
            kind="post",
            content={
                "content": [
                    [
                        {"tag": "at", "user_id": "all"}
                        if broadcast
                        else {"tag": "text", "text": "hello"},
                        {"tag": "img", "image_key": "img_1"},
                    ],
                ],
            },
        ),
    )
    if accepted:
        assert event["metadata"]["bot_mentioned"] is direct
        download.assert_awaited_once()
    else:
        assert event is None
        download.assert_not_called()


@pytest.mark.parametrize(
    "native",
    [{"ignore_mention_all": True, "require_mention": False}],
    indirect=True,
)
@pytest.mark.parametrize("message_type", ["text", "post"])
@pytest.mark.parametrize(
    ("text", "blocked"),
    [("FYI@_all", True), ("@_all大家好", True), ("@_allow", False)],
)
async def test_group_broadcast_token_uses_ascii_trailing_boundary(
    native,
    message_type,
    text,
    blocked,
):
    content = (
        {"text": text}
        if message_type == "text"
        else {"content": [[{"tag": "text", "text": text}]]}
    )
    event = await ingress(
        native,
        message("token", group=True, kind=message_type, content=content),
    )
    assert (event is None) is blocked


@pytest.mark.parametrize(
    "native",
    [{}, {"ignore_mention_all": False}],
    indirect=True,
)
@pytest.mark.parametrize("text", ["@_all hello", "literal @_allow"])
async def test_group_mention_all_keeps_legacy_host_flag_when_switch_is_off(
    native,
    text,
):
    event = await ingress(
        native,
        message("broadcast", group=True, content={"text": text}),
    )
    assert event["metadata"]["bot_mentioned"] is True


@pytest.mark.parametrize(
    "native",
    [{"ignore_mention_all": True, "require_mention": True}],
    indirect=True,
)
async def test_direct_mention_followed_by_literal_broadcast_token(native):
    event = await ingress(
        native,
        message(
            "literal",
            group=True,
            mentioned=True,
            content={"text": "@_user_1 @_all"},
        ),
    )
    assert event["metadata"]["bot_mentioned"] is True
    assert event["content_parts"] == [{"type": "text", "text": "@_all"}]


@pytest.mark.parametrize(
    (f"name", f"latitude", f"longitude"),
    [
        (f"示例公园", f"31.2304", f"121.4737"),
        (f"Greenwich", f"51.48", f"0"),
        (f"Equator", f"0", f"36.8"),
    ],
)
async def test_location_message_is_parsed(native, name, latitude, longitude):
    event = await ingress(
        native,
        message(
            f"location",
            kind=f"location",
            content={
                f"name": name,
                f"latitude": latitude,
                f"longitude": longitude,
            },
        ),
    )
    assert event[f"content_parts"] == [
        {
            f"type": f"text",
            f"text": f"[location] {name} ({latitude},{longitude})",
        },
    ]


async def test_image_download_and_upload_preserve_bytes(native, tmp_path):
    rt = native
    event = await ingress(
        rt,
        message("image", kind="image", content={"image_key": "native-image"}),
    )
    part = next(p for p in event["content_parts"] if p["type"] == "image")
    assert (
        Path(part["image_url"].replace("file://", "")).read_bytes()
        == b"inbound-image"
    )
    path = tmp_path / "image.png"
    path.write_bytes(b"outbound-image")
    assert (
        await send(
            rt,
            event["response_handle"],
            [{"type": "image", "image_url": str(path)}],
        )
    )["state"] == "acknowledged"
    assert (
        next(r for r in rt.rows if r["kind"] == "image")["bytes"]
        == b"outbound-image"
    )
    assert any(
        r["msg_type"] == "image"
        and json.loads(r["content"])["image_key"] == "img-uploaded"
        for r in rt.rows
        if "msg_type" in r
    )


async def test_file_upload_decodes_percent_encoded_locator_name(
    native,
    tmp_path,
):
    rt = native
    event = await ingress(rt, message("file"))
    path = tmp_path / "附件-主要工作工时对标测算情况.docx"
    path.write_bytes(b"outbound-file")
    locator = path.as_uri()
    assert "%E9%99%84" in locator
    assert (
        await send(
            rt,
            event["response_handle"],
            [{"type": "file", "file_url": locator}],
        )
    )["state"] == "acknowledged"
    row = next(item for item in rt.rows if item["kind"] == "file")
    assert row["file_name"] == "附件-主要工作工时对标测算情况.docx"
    assert row["file_type"] == "doc"
    assert row["bytes"] == b"outbound-file"


async def test_file_upload_decodes_https_locator_name(native):
    rt = native
    event = await ingress(rt, message("https"))
    assert (
        await send(
            rt,
            event["response_handle"],
            [
                {
                    "type": "file",
                    "file_url": "https://example.com/a/%E9%99%84%E4%BB%B6"
                    ".docx?token=1",
                },
            ],
        )
    )["state"] == "acknowledged"
    row = next(item for item in rt.rows if item["kind"] == "file")
    assert row["file_name"] == "附件.docx"


async def test_upload_file_name_keeps_windows_basename(native):
    platform = module("feishu", "platform")
    name = platform.LarkOapiPlatform._upload_file_name(
        {"file_url": "D:\\dir\\附件.docx"},
        "D:\\dir\\附件.docx",
    )
    assert name == "附件.docx"


async def test_file_upload_prefers_explicit_filename(native, tmp_path):
    rt = native
    event = await ingress(rt, message("rename"))
    path = tmp_path / "原文.docx"
    path.write_bytes(b"outbound-file")
    assert (
        await send(
            rt,
            event["response_handle"],
            [
                {
                    "type": "file",
                    "file_url": path.as_uri(),
                    "filename": "改名后.docx",
                },
            ],
        )
    )["state"] == "acknowledged"
    row = next(item for item in rt.rows if item["kind"] == "file")
    assert row["file_name"] == "改名后.docx"


async def test_thread_reply_rejection_logs_only_diagnostic_fields(
    native,
    monkeypatch,
    caplog,
):
    event = await ingress(native, message(f"reply-source", thread=f"topic"))
    api = native.driver._platform._client.im.v1.message

    async def reject(_request):
        return NS(success=lambda: False, code=230001, msg=f"private-response")

    monkeypatch.setattr(api, f"areply", reject)
    result = await send(
        native,
        event[f"response_handle"],
        [{f"type": f"text", f"text": f"private-message"}],
    )
    assert result[f"reason_code"] == f"MESSAGE_REJECTED"
    assert f"send rejected: thread=True code=230001" in caplog.text
    assert f"private-response" not in caplog.text
    assert f"private-message" not in caplog.text


async def test_stream_finalizes_same_card(native):
    rt = native
    event = await ingress(rt, message("stream"))
    handle = event["response_handle"]
    final = f"> {FENCE}python\n> x = 1\n> {FENCE}"
    assert (
        await send(
            rt,
            handle,
            operation="stream.start",
            stream_type="message",
            sequence=0,
            accumulated_text="first",
        )
    )["state"] == "acknowledged"
    params = SendParams.from_mapping(
        {
            **rt.identity,
            "to_handle": handle,
            "delivery_id": "end",
            "target_delivery_id": "delivery",
            "operation": "stream.end",
            "stream_type": "message",
            "sequence": 1,
            f"accumulated_text": final,
        },
    )
    assert (await rt.peer.methods["channel.send"](params, None))[
        "state"
    ] == "acknowledged"
    assert [r["card_id"] for r in rt.rows if r["kind"] == "update"] == [
        "card-A",
    ]
    assert [r["content"] for r in rt.rows if r["kind"] == "update"][
        -1
    ] == final
    assert "first" in next(r["data"] for r in rt.rows if r["kind"] == "card")
    settings = next(r["settings"] for r in rt.rows if r["kind"] == "settings")
    assert json.loads(settings)["config"]["streaming_mode"] is False
    assert len([r for r in rt.rows if r["kind"] == "create"]) == 1


async def test_legitimate_approval_action_maps_authenticated_actor(
    native,
    caplog,
):
    caplog.set_level(f"INFO", logger=f"qwenpaw_channel_feishu")
    rt = native
    event = await ingress(rt, message("approval", group=True, mentioned=True))
    assert (
        await send(
            rt,
            event["response_handle"],
            [{"type": "text", "text": "Allow?"}],
            approval={
                "request_id": "rid-A",
                "tool_name": "shell",
                "severity": "high",
            },
        )
    )["state"] == "acknowledged"
    card = json.loads(
        next(r for r in rt.rows if r["kind"] == "create")["content"],
    )
    action = card["elements"][-1]["actions"][0]["value"]
    payload = namespace(
        {
            "header": {"event_id": "click"},
            "event": {
                "operator": {"open_id": "ou_alice"},
                "action": {"value": {}},
            },
        },
    )
    payload.event.action.value = action
    rt.driver._platform._on_card_sync(payload, rt.driver._card)
    async with asyncio.timeout(2):
        while len(rt.peer.batches) < 2:
            await asyncio.sleep(0.005)
    click = rt.peer.batches[-1]["events"][0]
    assert click["acl_sender_id"] == "ou_alice"
    assert click["content_parts"] == [
        {"type": "text", "text": "/approval approve rid-A"},
    ]
    assert f"Feishu approval card accepted by platform" in caplog.text
    assert f"Feishu approval callback: accepted=True" in caplog.text
    assert f"rid-A" not in caplog.text


async def test_stop_joins_sdk_thread_and_closes_http(native):
    platform = native.driver._platform
    thread, client = platform._ws_thread, platform._http_client
    await native.driver.stop()
    assert not thread.is_alive() and client.is_closed
    assert native.driver._platform is None


async def test_start_retries_handshake_after_joining_previous_thread(
    native_transport,
    monkeypatch,
):
    threads = []
    connect = WebSocket._connect

    async def fail_once(client):
        threads.append(threading.current_thread())
        if len(threads) == 1:
            raise OSError(f"temporary handshake failure")
        assert not threads[0].is_alive()
        await connect(client)

    monkeypatch.setattr(WebSocket, f"_connect", fail_once)
    rt = native_transport
    await asyncio.wait_for(rt.driver.start(rt.config), timeout=4)

    assert len(threads) == 2
    assert rt.driver._platform._ws_thread is threads[1]
    assert [
        params[f"platform_state"]
        for method, params in rt.peer.notifications
        if method == f"shared.state"
    ] == [f"connecting", f"connecting", f"connected"]


async def test_handshake_timeout_stops_sdk_dial_during_backoff(
    native_transport,
    monkeypatch,
):
    runner = asyncio.get_running_loop()
    dial_cancelled = asyncio.Event()
    reading = threading.Event()
    connect = WebSocket._connect

    async def stalled_connect(socket):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Simulate a handshake completing as the stop request arrives.
            await connect(socket)

            async def read():
                reading.set()
                await asyncio.Event().wait()

            socket._conn.recv = read
            runner.call_soon_threadsafe(dial_cancelled.set)

    monkeypatch.setattr(WebSocket, f"_connect", stalled_connect)
    monkeypatch.setattr(
        module(f"feishu", f"platform"),
        f"_WS_CONNECT_TIMEOUT",
        0.2,
    )
    monkeypatch.setattr(
        module(f"feishu"),
        f"FEISHU_WS_INITIAL_RETRY_DELAY",
        60,
    )
    rt = native_transport
    start = asyncio.create_task(rt.driver.start(rt.config))
    try:
        await asyncio.wait_for(dial_cancelled.wait(), timeout=3)
        platform = rt.driver._platform
        await asyncio.to_thread(platform._ws_thread.join, 2)
        assert not platform._ws_thread.is_alive()
        assert platform._closed and not reading.is_set() and not start.done()
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)


async def test_failed_connected_publish_stops_socket_before_reading(
    native_transport,
    monkeypatch,
):
    runner = asyncio.get_running_loop()
    publishing = asyncio.Event()
    fail_publish = asyncio.Event()
    reading = threading.Event()
    connect = WebSocket._connect
    rt = native_transport
    report = rt.driver._context.set_platform_state

    async def track_reads(socket):
        await connect(socket)

        async def read():
            reading.set()
            await asyncio.Event().wait()

        socket._conn.recv = read

    async def publish(state):
        if state == f"connected":
            publishing.set()
            await fail_publish.wait()
            raise OSError(f"connected notification failed")
        await report(state)

    monkeypatch.setattr(WebSocket, f"_connect", track_reads)
    monkeypatch.setattr(rt.driver._context, f"set_platform_state", publish)
    monkeypatch.setattr(
        module(f"feishu"),
        f"FEISHU_WS_INITIAL_RETRY_DELAY",
        60,
    )
    start = runner.create_task(rt.driver.start(rt.config))
    try:
        await asyncio.wait_for(publishing.wait(), timeout=3)
        platform = rt.driver._platform
        assert rt.driver._require_connected() is platform
        sdk_tick = asyncio.run_coroutine_threadsafe(
            asyncio.sleep(0),
            platform._ws_loop,
        )
        await asyncio.wait_for(asyncio.wrap_future(sdk_tick), timeout=3)
        assert not reading.is_set()

        fail_publish.set()
        await asyncio.to_thread(platform._ws_thread.join, 2)
        assert not platform._ws_thread.is_alive()
        assert not reading.is_set()
        assert not rt.driver._connected and not start.done()
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)


async def test_cancel_start_joins_the_connecting_sdk_thread(
    native_transport,
    monkeypatch,
):
    started = asyncio.Event()
    runner = asyncio.get_running_loop()

    async def stalled_connect(_client):
        runner.call_soon_threadsafe(started.set)
        await asyncio.Event().wait()

    monkeypatch.setattr(WebSocket, f"_connect", stalled_connect)
    rt = native_transport
    start = asyncio.create_task(rt.driver.start(rt.config))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        platform = rt.driver._platform
        thread, client = platform._ws_thread, platform._http_client
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)

    await asyncio.wait_for(rt.driver.stop(), timeout=3)
    assert start.cancelled()
    assert not thread.is_alive() and client.is_closed
    assert [
        params[f"platform_state"]
        for method, params in rt.peer.notifications
        if method == f"shared.state"
    ] == [f"connecting", f"disconnected"]


async def test_cancel_start_before_the_sdk_loop_runs(
    native_transport,
    monkeypatch,
):
    constructing = asyncio.Event()
    release = threading.Event()
    dialed = threading.Event()
    runner = asyncio.get_running_loop()

    class PendingSocket(WebSocket):
        def __init__(self, *args, **kwargs):
            runner.call_soon_threadsafe(constructing.set)
            release.wait(timeout=5)
            super().__init__(*args, **kwargs)

        async def _connect(self):
            dialed.set()
            await asyncio.Event().wait()

    sdk = module(f"feishu", f"platform").lark_ws
    monkeypatch.setattr(sdk, f"Client", PendingSocket)
    rt = native_transport
    start = asyncio.create_task(rt.driver.start(rt.config))
    try:
        await asyncio.wait_for(constructing.wait(), timeout=3)
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)

    stop = asyncio.create_task(rt.driver.stop())
    try:
        await asyncio.sleep(0)
    finally:
        release.set()
    await asyncio.wait_for(stop, timeout=3)
    assert not dialed.is_set()


@pytest.mark.parametrize(f"unexpected_loop_exit", [False, True])
async def test_reconnect_joins_previous_sdk_thread(
    native,
    monkeypatch,
    unexpected_loop_exit,
):
    platform = native.driver._platform
    thread = platform._ws_thread
    loop = platform._ws_loop
    disconnected = platform._disconnected
    close = platform._ws_client._disconnect
    connect = WebSocket._connect
    notification_offset = len(native.peer.notifications)
    attempts = 0

    async def close_socket():
        nonlocal attempts
        attempts += 1
        if unexpected_loop_exit and attempts == 1:
            raise OSError(f"temporary socket close failure")
        await close()

    async def connect_after_cleanup(client):
        assert loop.is_closed()
        assert not thread.is_alive()
        await connect(client)

    socket = platform._ws_client
    monkeypatch.setattr(socket, f"_disconnect", close_socket)
    monkeypatch.setattr(WebSocket, f"_connect", connect_after_cleanup)
    if not unexpected_loop_exit:
        monkeypatch.setattr(
            module(f"feishu"),
            f"FEISHU_WS_INITIAL_RETRY_DELAY",
            0,
        )
    lose_connection = (
        loop.stop if unexpected_loop_exit else socket.lose_connection
    )
    loop.call_soon_threadsafe(lose_connection)
    await asyncio.wait_for(disconnected.wait(), timeout=3)
    async with asyncio.timeout(4):
        while platform._ws_thread is thread or not native.driver._connected:
            await asyncio.sleep(0.01)

    assert attempts == 1 + unexpected_loop_exit
    assert loop.is_closed()
    assert not thread.is_alive()
    assert not platform._disconnected.is_set()
    assert [
        params[f"platform_state"]
        for method, params in native.peer.notifications[notification_offset:]
        if method == f"shared.state"
    ] == [f"disconnected", f"connecting", f"connected"]


async def test_stop_reports_two_failed_closes_without_waiting_for_join(
    native,
    monkeypatch,
):
    platform = native.driver._platform
    thread = platform._ws_thread
    socket = platform._ws_client
    close = socket._disconnect
    attempts = 0

    async def fail_twice():
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise OSError(f"socket close failed")
        await close()

    monkeypatch.setattr(socket, f"_disconnect", fail_twice)
    with pytest.raises(
        RuntimeError,
        match=f"Feishu SDK disconnect failed",
    ) as failure:
        await asyncio.wait_for(native.driver.stop(), timeout=3)
    assert isinstance(failure.value.__cause__, OSError)
    assert attempts == 2 and thread.is_alive()

    await asyncio.wait_for(native.driver.stop(), timeout=3)
    assert attempts == 3 and not thread.is_alive()


@pytest.mark.parametrize(f"interrupt_cleanup", [False, True])
async def test_stop_waits_for_inflight_close_and_retries_failure(
    native,
    monkeypatch,
    interrupt_cleanup,
):
    platform = native.driver._platform
    thread, loop = platform._ws_thread, platform._ws_loop
    socket = platform._ws_client
    close = socket._disconnect
    request_stop = platform._request_ws_stop
    runner = asyncio.get_running_loop()
    closing = asyncio.Event()
    stopped = asyncio.Event()
    release = None
    attempts = 0

    async def fail_inflight_close():
        nonlocal attempts, release
        attempts += 1
        if attempts == 1:
            release = asyncio.Event()
            runner.call_soon_threadsafe(closing.set)
            await release.wait()
            raise OSError(f"first close failed")
        await close()

    def observe_stop():
        request_stop()
        runner.call_soon_threadsafe(stopped.set)

    monkeypatch.setattr(socket, f"_disconnect", fail_inflight_close)
    monkeypatch.setattr(platform, f"_request_ws_stop", observe_stop)
    loop.call_soon_threadsafe(socket.lose_connection)
    await asyncio.wait_for(closing.wait(), timeout=3)
    stop = asyncio.create_task(native.driver.stop())
    try:
        await asyncio.wait_for(stopped.wait(), timeout=3)
        if interrupt_cleanup:
            loop.call_soon_threadsafe(loop.stop)
    finally:
        loop.call_soon_threadsafe(release.set)
    await asyncio.wait_for(stop, timeout=3)

    assert attempts == 2 and not thread.is_alive()
    assert loop.is_closed() and native.driver._platform is None


async def test_stop_allows_thread_teardown_after_slow_close_retry(
    native,
    monkeypatch,
):
    platform = native.driver._platform
    thread, loop = platform._ws_thread, platform._ws_loop
    socket = platform._ws_client
    close = socket._disconnect
    platform_module = module(f"feishu", f"platform")
    monkeypatch.setattr(platform_module, f"_WS_DISCONNECT_TIMEOUT", 0.2)
    monkeypatch.setattr(platform_module, f"_WS_THREAD_JOIN_TIMEOUT", 0.2)
    started = asyncio.Event()
    runner = asyncio.get_running_loop()
    sdk_tasks = []
    attempts = 0

    async def slow_close():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await asyncio.Event().wait()
        await asyncio.sleep(0.13)
        await close()

    async def sdk_task():
        runner.call_soon_threadsafe(started.set)
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.13)

    def start_sdk_task():
        sdk_tasks.append(loop.create_task(sdk_task()))

    monkeypatch.setattr(socket, f"_disconnect", slow_close)
    loop.call_soon_threadsafe(start_sdk_task)
    await asyncio.wait_for(started.wait(), timeout=3)

    await asyncio.wait_for(native.driver.stop(), timeout=3)

    assert attempts == 2 and not thread.is_alive()
    assert sdk_tasks[0].cancelled()
    assert loop.is_closed() and native.driver._platform is None


@pytest_asyncio.fixture
async def reconnect(monkeypatch, request):
    """Drive real supervisor/connect code through explicitly gated attempts."""
    driver_module = module("feishu")
    driver = driver_module.FeishuDriver()
    states, calls = [], []
    attempts = asyncio.Queue()
    outcomes = {"disconnect": [], "connect": []}
    connected = asyncio.Event()
    disconnected = asyncio.Event()
    disconnected.set()
    notification_failure = getattr(request, f"param", None)

    async def state(value):
        nonlocal notification_failure
        if value == notification_failure:
            notification_failure = None
            raise OSError(f"temporary state notification failure")
        states.append(value)
        if value == "connected":
            connected.set()

    async def wait_disconnected():
        await disconnected.wait()
        disconnected.clear()

    async def operation(name):
        calls.append(name)
        if outcomes[name]:
            error = outcomes[name].pop(0)
            if error is not None:
                raise error

    async def disconnect():
        await operation("disconnect")

    async def connect(*callbacks):
        await operation("connect")

    async def sleep(delay):
        gate = asyncio.Event()
        await attempts.put((delay, gate))
        await gate.wait()

    async def close():
        calls.append("close")

    # Replace only this module's asyncio reference; event-loop scheduling and
    # pytest's own asyncio remain real. No wall-clock backoff sleeps are used.
    driver._context = NS(set_platform_state=state)
    driver._platform = NS(
        wait_disconnected=wait_disconnected,
        disconnect=disconnect,
        connect=connect,
        close=close,
        start_receiving=lambda: None,
        request_disconnect=lambda: None,
    )
    # _connect() and stop() need the real asyncio primitives.
    monkeypatch.setattr(
        driver_module,
        "asyncio",
        NS(sleep=sleep, Event=asyncio.Event, gather=asyncio.gather),
    )
    driver._stopping = False
    driver._connected = True
    driver._supervisor = asyncio.create_task(driver._supervise())

    async def next_attempt():
        return await asyncio.wait_for(attempts.get(), timeout=1)

    try:
        yield NS(
            driver=driver,
            states=states,
            calls=calls,
            outcomes=outcomes,
            next_attempt=next_attempt,
            connected=connected,
        )
    finally:
        await driver.stop()


async def test_supervisor_retries_initial_cleanup_failure(reconnect):
    rt = reconnect
    rt.outcomes["disconnect"] = [RuntimeError("cleanup timeout"), None]
    delay, gate = await rt.next_attempt()
    assert delay == 1.0
    gate.set()
    delay, gate = await rt.next_attempt()
    assert delay == 2.0
    assert rt.calls == ["disconnect"]
    assert not rt.driver._supervisor.done()
    gate.set()
    # A successful reconnect returns the supervisor to wait_disconnected().
    await asyncio.wait_for(rt.connected.wait(), timeout=1)
    assert rt.calls == ["disconnect", "disconnect", "connect"]
    assert rt.states[-1] == "connected"
    assert "failed" not in rt.states


async def test_supervisor_retries_connect_and_cleanup_failure(reconnect):
    rt = reconnect
    rt.outcomes["disconnect"] = [None, RuntimeError("cleanup timeout"), None]
    rt.outcomes["connect"] = [RuntimeError("connect failed"), None]
    _, gate = await rt.next_attempt()
    gate.set()
    delay, gate = await rt.next_attempt()
    assert delay == 2.0
    assert rt.calls == ["disconnect", "connect"]
    gate.set()
    delay, gate = await rt.next_attempt()
    assert delay == 4.0
    assert rt.calls == ["disconnect", "connect", "disconnect"]
    assert not rt.driver._supervisor.done()
    gate.set()
    await asyncio.wait_for(rt.connected.wait(), timeout=1)
    assert rt.calls == [
        "disconnect",
        "connect",
        "disconnect",
        "disconnect",
        "connect",
    ]
    assert rt.states[-1] == "connected"
    assert "failed" not in rt.states


@pytest.mark.parametrize(f"reconnect", [f"disconnected"], indirect=True)
async def test_reconnects_if_reporting_connection_loss_fails(reconnect):
    rt = reconnect
    _, gate = await rt.next_attempt()
    gate.set()

    await asyncio.wait_for(rt.connected.wait(), timeout=1)
    assert rt.calls == [f"disconnect", f"connect"]
    assert rt.states == [f"connecting", f"connected"]


async def test_supervisor_stop_cancels_persistent_cleanup_retry(reconnect):
    rt = reconnect
    rt.outcomes["disconnect"] = [RuntimeError("cleanup stuck")] * 8
    for expected_delay in (1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0):
        delay, gate = await rt.next_attempt()
        assert delay == expected_delay
        assert "connect" not in rt.calls
        gate.set()
    await rt.next_attempt()
    task = rt.driver._supervisor
    async with asyncio.timeout(1):
        await rt.driver.stop()
    assert task.cancelled()
    assert rt.driver._supervisor is None
    assert rt.calls == ["disconnect"] * 7 + ["close"]
    assert rt.states[-1] == "disconnected"


async def test_extract_json_key_ignores_non_object_json():
    feishu_utils = module("feishu", "utils")
    for raw in ("[1, 2]", '"text"', "42", "true", "null"):
        assert feishu_utils.extract_json_key(raw, "text", "title") is None
    assert (
        feishu_utils.extract_json_key('{"text": "hello"}', "text") == "hello"
    )


FENCE = "`" * 3


async def test_table_card_keeps_table_example_in_code_block():
    feishu_utils = module("feishu", "utils")
    text = "\n".join(
        [
            "Example:",
            FENCE + "markdown",
            "| Name | Age |",
            "| --- | --- |",
            "| Bob | 3 |",
            FENCE,
            "",
            "| Real | Table |",
            "| --- | --- |",
            "| a | b |",
        ],
    )

    elements = feishu_utils._build_elements(text)

    assert [element["tag"] for element in elements] == ["markdown", "table"]
    code = elements[0]["content"]
    assert code.startswith("Example:\n" + FENCE + "markdown\n| Name | Age |")
    assert code.endswith("| Bob | 3 |\n" + FENCE)
    assert elements[1]["rows"] == [{"col0": "a", "col1": "b"}]


async def test_table_card_keeps_code_comments_and_pipes_verbatim():
    feishu_utils = module("feishu", "utils")
    code = "\n".join(
        [
            FENCE + "bash",
            "# count errors",
            "cat app.log",
            "  | grep ERROR",
            FENCE,
        ],
    )
    text = "| a | b |\n| - | - |\n| 1 | 2 |\n\n## Run\n" + code

    elements = feishu_utils._build_elements(text)

    assert [element["tag"] for element in elements] == ["table", "markdown"]
    assert elements[1]["content"] == "**Run**\n" + code


@pytest.mark.parametrize(
    ("text", "msg_type"),
    [
        (
            "Run:\n" + FENCE + "\ncat app.log\n  | grep ERROR\n" + FENCE,
            "post",
        ),
        ("| a | b |\n| - | - |\n| 1 | 2 |", "interactive"),
    ],
)
async def test_send_text_uses_table_card_only_for_tables_outside_code(
    native,
    text,
    msg_type,
):
    event = await ingress(native, message("table-check"))
    result = await send(
        native,
        event["response_handle"],
        [{"type": "text", "text": text}],
    )
    assert result["state"] == "acknowledged"
    row = next(r for r in native.rows if r["kind"] == "create")
    assert row["msg_type"] == msg_type
    if msg_type == "post":
        post = json.loads(row["content"])
        assert post["zh_cn"]["content"][0][0]["text"] == text


@pytest.mark.parametrize(f"include_table", [False, True])
@pytest.mark.parametrize(
    (f"opener", f"closer"),
    [(FENCE, FENCE), (f"~~~~", f"~~~~~")],
)
async def test_send_text_preserves_indented_fences(
    native,
    include_table,
    opener,
    closer,
):
    code = (
        f"  {opener}bash\n"
        f"  # count errors\n"
        f"  cat app.log\n"
        f"    | grep ERROR\n"
        f"  {closer}"
    )
    table = f"| a | b |\n| --- | --- |\n| 1 | 2 |"
    text = f"{code}\n\n{table}" if include_table else code
    event = await ingress(native, message(f"indented-fence"))
    result = await send(
        native,
        event[f"response_handle"],
        [{f"type": f"text", f"text": text}],
    )

    assert result[f"state"] == f"acknowledged"
    row = next(row for row in native.rows if row[f"kind"] == f"create")
    payload = json.loads(row[f"content"])
    if include_table:
        assert row[f"msg_type"] == f"interactive"
        markdown, native_table = payload[f"elements"]
        assert markdown == {f"tag": f"markdown", f"content": code}
        assert native_table[f"tag"] == f"table"
    else:
        assert row[f"msg_type"] == f"post"
        assert payload[f"zh_cn"][f"content"][0][0][f"text"] == code


async def test_normalize_feishu_md_leaves_fenced_code_unchanged():
    feishu_utils = module("feishu", "utils")
    long_fence = "\n".join(
        [
            "`" * 4 + "markdown",
            FENCE + "python",
            'print("a' + FENCE + 'b")',
            FENCE,
            "`" * 4,
        ],
    )

    assert feishu_utils.normalize_feishu_md(long_fence) == long_fence
    inline = "Code:" + FENCE + "\nx = 1\n" + FENCE
    assert feishu_utils.normalize_feishu_md(inline) == (
        "Code:\n" + FENCE + "\nx = 1\n" + FENCE
    )
    inline_code = f"Use {FENCE}literal{FENCE} here."
    assert feishu_utils.normalize_feishu_md(inline_code) == inline_code


@pytest.mark.parametrize(
    (f"source", f"expected"),
    [
        (f"\n\n  hello  \n\n", f"hello"),
        (f"| xxx", f"| xxx"),
        (
            f"  Run:{FENCE}bash\n  x = 1\n  {FENCE}",
            f"Run:\n{FENCE}bash\n  x = 1\n  {FENCE}",
        ),
        (
            f"Start:\\{FENCE}bash\ntext\n{FENCE}",
            f"Start:\\{FENCE}bash\ntext\n{FENCE}",
        ),
        (
            f"Close fences with {FENCE} at end.",
            f"Close fences with {FENCE} at end.",
        ),
        (
            f"- {FENCE}bash\n  | command\n  {FENCE}",
            f"- {FENCE}bash\n  | command\n  {FENCE}",
        ),
        (
            f"> {FENCE}bash\n> | command\n> {FENCE}\n\n"
            f"Next:{FENCE}py\nx\n{FENCE}",
            f"> {FENCE}bash\n> | command\n> {FENCE}\n\n"
            f"Next:\n{FENCE}py\nx\n{FENCE}",
        ),
        (
            f"  {FENCE}bash\n  | command  \n\n",
            f"  {FENCE}bash\n  | command  \n\n",
        ),
        (
            f"[Bot]  {FENCE}bash\n| command\n{FENCE}",
            f"[Bot]  \n{FENCE}bash\n| command\n{FENCE}",
        ),
        (
            f"Use {FENCE}foo{FENCE} then:{FENCE}python\nx = 1\n{FENCE}",
            f"Use {FENCE}foo{FENCE} then:\n{FENCE}python\nx = 1\n{FENCE}",
        ),
    ],
)
async def test_send_post_prepares_markdown(native, source, expected):
    event = await ingress(native, message(f"markdown-post"))
    result = await send(
        native,
        event[f"response_handle"],
        [{f"type": f"text", f"text": source}],
    )
    assert result[f"state"] == f"acknowledged"
    row = next(row for row in native.rows if row[f"kind"] == f"create")
    assert row[f"msg_type"] == f"post"
    post = json.loads(row[f"content"])
    assert post[f"zh_cn"][f"content"][0][0][f"text"] == expected


async def test_send_card_formats_crlf_heading_and_preserves_code(native):
    block = f"{FENCE}bash\r\n# keep\r\n| command\r\n{FENCE}"
    table = f"| a | b |\r\n| --- | --- |\r\n| 1 | 2 |"
    text = f"## Run:{block}\r\n\r\n{table}"
    event = await ingress(native, message(f"crlf-table"))
    result = await send(
        native,
        event[f"response_handle"],
        [{f"type": f"text", f"text": text}],
    )
    assert result[f"state"] == f"acknowledged"
    row = next(row for row in native.rows if row[f"kind"] == f"create")
    assert row[f"msg_type"] == f"interactive"
    payload = json.loads(row[f"content"])
    markdown, native_table = payload[f"elements"]
    assert markdown[f"content"] == f"**Run:**\r\n{block}"
    assert native_table[f"rows"] == [{f"col0": f"1", f"col1": f"2"}]


@pytest.mark.parametrize(
    (f"source", f"expected"),
    [
        (
            f"- Run:{FENCE}bash\n  # keep\n  | pipe\n  {FENCE}",
            f"- Run:\n  {FENCE}bash\n  # keep\n  | pipe\n  {FENCE}",
        ),
        (
            f"[Bot]  ~~~markdown\n| a | b |\n| --- | --- |\n| x | y |\n~~~",
            f"[Bot]  \n~~~markdown\n| a | b |\n| --- | --- |\n| x | y |\n~~~",
        ),
        (
            f"Long:{FENCE}`markdown\n{FENCE}python\nx = 1\n{FENCE}\n{FENCE}`",
            f"Long:\n{FENCE}`markdown\n"
            f"{FENCE}python\nx = 1\n{FENCE}\n{FENCE}`",
        ),
    ],
)
async def test_attached_fence_preserves_following_table(source, expected):
    utils = module(f"feishu", f"utils")
    table = f"| a | b |\n| --- | --- |\n| 1 | 2 |"
    _, cards = utils.prepare_feishu_text(
        f"{source}\n\n{table}",
        allow_table_card=True,
    )
    [card] = cards
    markdown, native_table = json.loads(card)[f"elements"]
    assert markdown[f"content"] == expected
    assert native_table[f"rows"] == [{f"col0": f"1", f"col1": f"2"}]


async def test_attached_fence_does_not_borrow_closer_from_later_block():
    utils = module(f"feishu", f"utils")
    introduction = f"Start a block with: {FENCE}"
    table = f"| a | b |\n| --- | --- |\n| 1 | 2 |"
    block = f"{FENCE}python\nx = 1\n{FENCE}"
    source = f"{introduction}\n\n{table}\n\n{block}"

    assert utils.normalize_feishu_md(source) == source
    _, cards = utils.prepare_feishu_text(source, allow_table_card=True)
    [card] = cards
    first, native_table, last = json.loads(card)[f"elements"]
    assert first[f"content"] == introduction
    assert native_table[f"tag"] == f"table"
    assert last[f"content"] == block


async def test_build_interactive_content_chunks_accepts_plain_markdown():
    utils = module(f"feishu", f"utils")
    text = f"Plain Markdown"
    assert utils.build_interactive_content_chunks(text) == [
        utils.build_interactive_content(text),
    ]


def merge_turn(*events):
    """Return a runtime process that emits completed messages in order."""

    async def process(_request):
        for index, content in enumerate(events):
            item = Message(
                id=f"m{index}",
                type=MessageType.MESSAGE,
                role=Role.ASSISTANT,
                content=[content],
                status=RunStatus.Completed,
            )
            item.object = f"message"
            yield item
        response = AgentResponse(
            id=f"response",
            session_id=f"session",
            status=RunStatus.Completed,
            output=[],
        )
        response.object = f"response"
        yield response

    return process


def host_proxy(rt, monkeypatch, process=None):
    """Connect the real host proxy to the real Feishu driver."""
    code_root = ROOT / "plugins" / "channel" / "feishu"
    descriptor_path = code_root / "channel.json"
    descriptor = SharedChannelDescriptor.load(descriptor_path)
    proxy = IsolatedChannelProxy(
        process,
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
            config={
                "bot_prefix": rt.driver._config.get("bot_prefix", ""),
            },
            **rt.identity,
        ),
    )
    proxy.enabled = True
    models = {
        "channel.reaction": ReactionParams,
        "channel.send": SendParams,
        "channel.response.finish": ResponseFinishParams,
    }

    async def call(method, params, **_kwargs):
        model = models.get(method)
        if model is not None:
            params = model.from_mapping(params)
        return await rt.peer.methods[method](params, None)

    monkeypatch.setattr(proxy.channel_process, "call", call)
    monkeypatch.setattr(
        proxy.channel_process,
        "health_snapshot",
        lambda: {
            "state": "ready",
            "platform_state": "connected",
            **rt.identity,
        },
    )
    monkeypatch.setattr(proxy, "_commit_turn_usage", AsyncMock())
    return proxy


async def run_turn(proxy, event):
    payload = {
        "sender_id": "ou_alice",
        "session_id": event["metadata"]["session_id"],
        "content_parts": [TextContent(text="hi")],
        "meta": {"response_handle": event["response_handle"]},
    }
    async for _ in proxy._stream_with_tracker(payload):
        pass


def created(rt):
    return [row for row in rt.rows if row["kind"] in {"create", "reply"}]


@pytest.mark.parametrize(
    ("native", "expected"),
    [
        ({"streaming_enabled": False}, None),
        (
            {"streaming_enabled": False, "message_merge_delay_ms": 500},
            None,
        ),
        ({"streaming_enabled": False, "message_merge_enabled": True}, 0),
        (
            {
                "streaming_enabled": False,
                "message_merge_enabled": True,
                "message_merge_delay_ms": None,
            },
            0,
        ),
        (
            {
                "streaming_enabled": False,
                "message_merge_enabled": True,
                "message_merge_delay_ms": 500,
            },
            500,
        ),
        ({"streaming_enabled": True, "message_merge_enabled": True}, None),
    ],
    indirect=["native"],
)
async def test_text_merge_policy_follows_config(native, expected):
    event = await ingress(native, message("policy"))
    policy = native.driver.response_policy(event["response_handle"])
    assert policy.text_merge_delay_ms == expected
    assert policy.text_merge_flush_before_media is (expected is None)
    assert policy.completion_reaction


@pytest.mark.parametrize(
    ("native", "count"),
    [
        ({"streaming_enabled": False}, 3),
        ({"streaming_enabled": False, "message_merge_enabled": True}, 1),
    ],
    indirect=["native"],
)
async def test_text_merge_sends_one_message_per_turn(
    native,
    monkeypatch,
    count,
):
    event = await ingress(native, message("turn"))
    texts = ["Checking the logs.", "Found the error.", "It is fixed."]
    process = merge_turn(*(TextContent(text=text) for text in texts))
    await run_turn(host_proxy(native, monkeypatch, process), event)
    rows = created(native)
    assert len(rows) == count
    sent = "".join(row["content"] for row in rows)
    positions = [sent.index(text) for text in texts]
    assert positions == sorted(positions)
    # "Typing" on arrival, then "DONE" on the delivered reply.
    assert [row["kind"] for row in native.rows].count("reaction") == 2


@pytest.mark.parametrize(
    "native",
    [{"streaming_enabled": True, "message_merge_enabled": True}],
    indirect=True,
)
async def test_text_merge_covers_threads_that_cannot_stream(
    native,
    monkeypatch,
):
    event = await ingress(native, message("threaded", thread="omt_topic"))
    process = merge_turn(TextContent(text="one"), TextContent(text="two"))
    await run_turn(host_proxy(native, monkeypatch, process), event)
    (row,) = created(native)
    assert "one" in row["content"] and "two" in row["content"]


@pytest.mark.parametrize(
    "native",
    [{"streaming_enabled": False, "message_merge_enabled": True}],
    indirect=True,
)
async def test_text_merge_sends_media_without_waiting_for_text(
    native,
    monkeypatch,
    tmp_path,
):
    report = tmp_path / "report.txt"
    report.write_text("data", encoding="utf-8")
    event = await ingress(native, message("media"))
    process = merge_turn(
        TextContent(text="before"),
        FileContent(file_url=report.as_uri()),
        TextContent(text="after"),
    )
    await run_turn(host_proxy(native, monkeypatch, process), event)
    media, text = created(native)
    assert media["msg_type"] == "file"
    assert "before" in text["content"] and "after" in text["content"]


@pytest.mark.parametrize(
    "native",
    [{"streaming_enabled": False, "message_merge_enabled": True}],
    indirect=True,
)
async def test_text_merge_does_not_hold_back_approval_cards(
    native,
    monkeypatch,
):
    event = await ingress(native, message("approval"))
    handle = event["response_handle"]
    meta = {"response_handle": handle}
    proxy = host_proxy(native, monkeypatch)

    async def create(text, **fields):
        await proxy._send_operation(
            handle,
            meta,
            "message.create",
            content_parts=[{"type": "text", "text": text}],
            **fields,
        )

    await create("I need permission.")
    assert not created(native)
    await create(
        "Run the command?",
        approval={
            "request_id": "request",
            "tool_name": "shell",
            "severity": "high",
        },
    )
    assert [row["msg_type"] for row in created(native)] == [
        "post",
        "interactive",
    ]


@pytest.mark.parametrize(
    "native",
    [
        {
            "streaming_enabled": False,
            "message_merge_enabled": True,
            "message_merge_delay_ms": 20,
        },
    ],
    indirect=True,
)
async def test_text_merge_delay_sends_before_the_turn_ends(
    native,
    monkeypatch,
):
    event = await ingress(native, message("window"))
    handle = event["response_handle"]
    meta = {"response_handle": handle}
    proxy = host_proxy(native, monkeypatch)
    for text in ("one", "two"):
        await proxy._send_operation(
            handle,
            meta,
            "message.create",
            content_parts=[{"type": "text", "text": text}],
        )
    async with asyncio.timeout(5):
        while not created(native):
            await asyncio.sleep(0.01)
    (row,) = created(native)
    assert "one" in row["content"] and "two" in row["content"]


@pytest.mark.parametrize("thread", ["", "omt_topic"])
@pytest.mark.parametrize(
    "native",
    [{"streaming_enabled": False, "message_merge_enabled": True}],
    indirect=True,
)
async def test_text_merge_splits_replies_above_the_feishu_limit(
    native,
    monkeypatch,
    thread,
):
    """Feishu rejects posts and cards above 30 KB with error 230025."""
    event = await ingress(native, message("long", thread=thread))
    steps = [
        f"step-{index:03d} " + "\u65e5\u5fd7" * 200 for index in range(60)
    ]
    code = "\n".join(f"line_{index} = {index}" for index in range(2000))
    texts = [
        *steps,
        f"{FENCE}python\n{code}\n{FENCE}",
        "| a | b |\n| - | - |\n" + "| 1 | 2 |\n" * 2000,
        "Final answer.",
    ]
    process = merge_turn(*(TextContent(text=text) for text in texts))
    await run_turn(host_proxy(native, monkeypatch, process), event)
    rows = created(native)
    sent = "".join(row["content"] for row in rows)
    for row in rows:
        body = json.dumps({"content": row["content"]}, ensure_ascii=False)
        assert len(body.encode("utf-8")) < 30 * 1000
    for index in range(60):
        assert sent.count(f"step-{index:03d} ") == 1
    for index in range(2000):
        assert f"line_{index} = {index}\\n" in sent
    assert "Final answer." in rows[-1]["content"]


@pytest.mark.parametrize(
    "native",
    [
        {
            "streaming_enabled": False,
            "message_merge_enabled": True,
            "bot_prefix": "[BOT]",
        },
    ],
    indirect=True,
)
async def test_text_merge_adds_the_bot_prefix_once(native, monkeypatch):
    event = await ingress(native, message("prefix"))
    process = merge_turn(TextContent(text="one"), TextContent(text="two"))
    await run_turn(host_proxy(native, monkeypatch, process), event)
    (row,) = created(native)
    assert row["content"].count("[BOT]") == 1
