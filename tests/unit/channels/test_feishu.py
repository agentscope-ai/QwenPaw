# -*- coding: utf-8 -*-
"""Feishu native parsing, response cards and SDK lifecycle."""

import asyncio
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS
import httpx
import pytest
import pytest_asyncio
from qwenpaw.channel_protocol.models import SendParams
from tests.channel_support.driver import bind, module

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
        self._conn = NS(close=self._disconnect)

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
async def native(tmp_path, monkeypatch):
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
    await driver.start(
        {
            "app_id": "app-test",
            "app_secret": "secret",
            "workspace_dir": str(tmp_path),
            "streaming_enabled": True,
            "require_mention": True,
        },
    )
    try:
        yield NS(
            driver=driver,
            peer=peer,
            identity=identity.to_mapping(),
            rows=rows,
        )
    finally:
        await driver.stop()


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


async def test_normal_thread_exit_finishes_socket_close_before_notification(
    native,
    monkeypatch,
):
    platform = native.driver._platform
    runner_loop = asyncio.get_running_loop()
    sdk_loop = platform._ws_loop
    closing = asyncio.Event()
    release = asyncio.Event()
    close_socket = platform._ws_client._disconnect

    async def slow_close():
        runner_loop.call_soon_threadsafe(closing.set)
        await release.wait()
        await close_socket()

    monkeypatch.setattr(platform._ws_client, "_disconnect", slow_close)
    sdk_loop.call_soon_threadsafe(sdk_loop.stop)
    try:
        await asyncio.wait_for(closing.wait(), timeout=3)
        assert not platform._disconnected.is_set()
    finally:
        sdk_loop.call_soon_threadsafe(release.set)
    await asyncio.wait_for(platform.wait_disconnected(), timeout=3)


async def test_reconnects_after_socket_cleanup_fails_on_thread_exit(
    native,
    monkeypatch,
):
    driver = native.driver
    platform = driver._platform
    old_thread = platform._ws_thread
    old_loop = platform._ws_loop
    socket_client = platform._ws_client
    original_disconnect = socket_client._disconnect
    disconnect_attempts = 0

    async def disconnect():
        nonlocal disconnect_attempts
        disconnect_attempts += 1
        if disconnect_attempts == 1:
            raise OSError("temporary socket close failure")
        await original_disconnect()

    reconnected = asyncio.Event()
    states = []
    original_set_state = driver._context.set_platform_state

    async def set_state(state):
        await original_set_state(state)
        states.append(state)
        if state == "connected":
            reconnected.set()

    monkeypatch.setattr(socket_client, "_disconnect", disconnect)
    monkeypatch.setattr(driver._context, "set_platform_state", set_state)

    # Stop the SDK loop without going through the receive loop's notification.
    old_loop.call_soon_threadsafe(old_loop.stop)
    await asyncio.wait_for(reconnected.wait(), timeout=8)

    assert disconnect_attempts >= 2
    assert old_loop.is_closed()
    assert not old_thread.is_alive()
    assert platform._ws_thread is not old_thread
    assert states == ["disconnected", "connecting", "connected"]


@pytest_asyncio.fixture
async def reconnect(monkeypatch):
    """Drive real supervisor/connect code through explicitly gated attempts."""
    driver_module = module("feishu")
    driver = driver_module.FeishuDriver()
    states, calls = [], []
    attempts = asyncio.Queue()
    outcomes = {"disconnect": [], "connect": []}
    connected = asyncio.Event()
    disconnected = asyncio.Event()
    disconnected.set()

    async def state(value):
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


@pytest.mark.asyncio
async def test_unexpected_supervisor_exit_is_reported():
    from unittest.mock import AsyncMock

    driver = module("feishu").FeishuDriver()
    driver._stopping = False
    driver._platform = NS(
        wait_disconnected=AsyncMock(side_effect=RuntimeError("socket wait")),
    )
    driver._context = NS(set_platform_state=AsyncMock())
    driver._diagnostic = AsyncMock()

    await driver._supervise()

    driver._diagnostic.assert_awaited_once_with("SUPERVISOR_EXITED")
    driver._context.set_platform_state.assert_awaited_once_with("failed")


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["disconnected", "SUPERVISOR_EXITED"])
async def test_host_recovers_only_the_current_unhealthy_feishu_worker(
    monkeypatch,
    reason,
):
    from unittest.mock import AsyncMock, Mock
    from qwenpaw.app.channels import manager as channel_manager
    from qwenpaw.app.channels.isolated_proxy import IsolatedChannelProxy

    owner = Mock(spec=IsolatedChannelProxy)
    owner.channel = "feishu"
    owner._last_diagnostic = None if reason == "disconnected" else reason
    owner.channel_process = Mock()
    owner.channel_process.health_snapshot.return_value = {
        "state": "ready",
        "platform_state": "disconnected",
    }
    manager = channel_manager.ChannelManager([owner])
    manager._workspace_config = object()
    manager._started_channels.add(id(owner))

    async def replace(*_args, **_kwargs):
        manager.channels.clear()

    manager.replace_channel = AsyncMock(side_effect=replace)
    monkeypatch.setattr(channel_manager, "_FEISHU_WATCH_INTERVAL", 0)
    monkeypatch.setattr(
        channel_manager,
        "_FEISHU_OUTAGE_TIMEOUT",
        0 if reason == "disconnected" else 120,
    )

    await asyncio.wait_for(manager._watch_feishu(), timeout=1)

    manager.replace_channel.assert_awaited_once_with(
        "feishu",
        manager._workspace_config,
        recover_reaped=True,
        unhealthy_owner=owner,
    )
    # A fresh connection or an explicit stop invalidates the pending restart.
    manager.channels.append(owner)
    manager._stop_one_unlocked = AsyncMock()
    owner._last_diagnostic = None
    owner.channel_process.health_snapshot.return_value[
        "platform_state"
    ] = "connected"
    await channel_manager.ChannelManager.replace_channel(
        manager,
        "feishu",
        unhealthy_owner=owner,
    )
    manager._paused_channels.add("feishu")
    owner.channel_process.health_snapshot.return_value[
        "platform_state"
    ] = "disconnected"
    await channel_manager.ChannelManager.replace_channel(
        manager,
        "feishu",
        unhealthy_owner=owner,
    )
    manager._stop_one_unlocked.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_channel_health_explains_agent_scope():
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from qwenpaw.app.routers.config import get_channel_health

    manager = NS(get_channel_health=AsyncMock(side_effect=KeyError("feishu")))
    with pytest.raises(HTTPException) as error:
        await get_channel_health("feishu", channel_manager=manager)
    assert error.value.status_code == 404
    assert "X-Agent-Id" in error.value.detail
