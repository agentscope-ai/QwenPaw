# -*- coding: utf-8 -*-
"""iLink login, native messages, media and polling lifecycle."""

import asyncio
import base64
import hashlib
import json
import ssl
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from qwenpaw.app.channels import qrcode_sessions
from qwenpaw.app.channels.isolated_proxy import (
    ChannelDeliveryError,
    IsolatedChannelProxy,
)
from qwenpaw.app.channels.management import (
    ChannelManagementService,
    ManagementError,
)
from qwenpaw.app.channels.manager import ChannelManager
from qwenpaw.app.channels.process_supervisor import ChannelCallUnknown
from qwenpaw.app.channels.wechat_auth_custody import reserve_wechat_auth
from qwenpaw.app.routers import config as config_router
from qwenpaw.channel_protocol.errors import RpcError, RpcTimeoutError
from qwenpaw.channel_protocol.models import (
    DeliveryState,
    OutboundResult,
    SendParams,
)
from qwenpaw.channel_protocol.targets import encode_reply_target
from qwenpaw.config.config import (
    AgentProfileConfig,
    AgentProfileRef,
    load_agent_config,
    save_agent_config,
)
from qwenpaw.config.utils import load_config, save_config
from qwenpaw.plugins.architecture import PluginManifest, PluginRecord
from qwenpaw.plugins.channel_adapter import (
    ChannelRuntimeSettings,
    describe_channel,
)
from qwenpaw.plugins.execution_backend import BackendBinding
from qwenpaw.plugins.ownership import RuntimeKey, RuntimeStopReceipt
from qwenpaw.schemas import ImageContent, TextContent
from tests.channel_support.driver import bind, module
from tests.channel_support.host import Host

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "failure,fail_chunk,recover,state,attempts",
    [
        (httpx.ConnectError, 1, True, "acknowledged", 3),
        (httpx.ConnectTimeout, 1, False, "failed", 3),
        (httpx.ConnectError, 2, False, "unknown", 4),
        (httpx.ReadTimeout, 2, False, "unknown", 2),
        (ssl.SSLCertVerificationError, 1, False, "failed", 1),
    ],
)
async def test_send_retries_only_unsent_connection_attempts(
    tmp_path,
    failure,
    fail_chunk,
    recover,
    state,
    attempts,
):
    client = module("wechat", "client").ILinkClient(
        "fake",
        "https://test.invalid",
    )
    bodies, accepted = [], []

    async def transport(request):
        body = json.loads(request.content)["msg"]
        bodies.append(body)
        chunk = body["item_list"][0]["text_item"]["text"]
        if chunk == ("first" if fail_chunk == 1 else "second"):
            if not recover or len(bodies) == 1:
                if failure is ssl.SSLCertVerificationError:
                    raise httpx.ConnectError(
                        "untrusted certificate",
                    ) from failure(1, "untrusted")
                raise failure("injected connection boundary", request=request)
        accepted.append(chunk)
        return httpx.Response(200, json={"message_id": "accepted"})

    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(transport),
    )
    driver = module("wechat").WeChatDriver()
    peer, identity = bind("wechat", driver, tmp_path)
    platform = module("wechat", "platform").WeChatPlatform(
        {"workspace_dir": str(tmp_path)},
        None,
        None,
    )
    platform._client = client
    driver._platform, driver._connected = platform, True
    opened = await peer.methods["channel.response.open"](
        {
            **identity.to_mapping(),
            "to_handle": "user",
            "meta": {"wechat_context_token": "context"},
        },
        None,
    )
    params = SendParams.from_mapping(
        {
            **identity.to_mapping(),
            "to_handle": opened["response_handle"],
            "delivery_id": "retry-test",
            "operation": "message.create",
            "content_parts": [
                {"type": "text", "text": "first"},
                {"type": "text", "text": "second"},
            ],
        },
    )
    try:
        result = await peer.methods["channel.send"](params, None)
        assert result["state"] == state
        assert len(bodies) == attempts
        assert accepted == (
            ["first", "second"]
            if recover
            else ["first"]
            if fail_chunk == 2
            else []
        )
        failed_bodies = [
            b
            for b in bodies
            if b["item_list"][0]["text_item"]["text"]
            == ("first" if fail_chunk == 1 else "second")
        ]
        assert all(body == failed_bodies[0] for body in failed_bodies)
        # Replaying the same delivery never sends either chunk again.
        assert await peer.methods["channel.send"](params, None) == result
        assert len(bodies) == attempts
    finally:
        await client.stop()


async def test_connection_retry_inherits_budget_and_propagates_cancellation():
    from qwenpaw.channel_protocol.outbound_budget import send_budget

    client = module("wechat", "client").ILinkClient(
        "fake",
        "https://test.invalid",
    )
    entered = asyncio.Event()
    attempts = []

    async def transport(request):
        if request.url.path.endswith("/getupdates"):
            await asyncio.sleep(0.02)
            return httpx.Response(200, json={"ret": 0})
        attempts.append(request)
        entered.set()
        raise httpx.ConnectError("offline", request=request)

    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(transport),
    )
    try:
        with send_budget(0.01):
            with pytest.raises(httpx.ConnectError):
                await client.send_text("user", "text", "context")
        assert len(attempts) == 1
        entered.clear()
        sending = asyncio.create_task(
            client.send_text("user", "text", "context"),
        )
        await entered.wait()
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending
        assert len(attempts) == 2
        # A long poll retains its own timeout even if launched from a context
        # carrying a short send deadline. Only sendmessage opts into retries.
        with send_budget(0.001):
            assert await client.getupdates() == {"ret": 0}
    finally:
        await client.stop()


def message(number, *, group="", text="hello"):
    return {
        "message_type": 1,
        "from_user_id": "user-A",
        "to_user_id": "bot",
        "context_token": f"context-{number}",
        "msg_id": str(number),
        "group_id": group,
        "item_list": [{"type": 1, "text_item": {"text": text}}],
    }


@pytest_asyncio.fixture
async def runtime(tmp_path, monkeypatch):
    requests, clients = [], []
    real_client = httpx.AsyncClient
    polling, qr_release = asyncio.Event(), asyncio.Event()
    upload, response_overrides = {}, {}

    async def transport(request):
        requests.append(request)
        path = request.url.path
        if path.endswith("/getupdates"):
            await polling.wait()
            value = {f"ret": 0, f"msgs": []}
        elif path.endswith("/get_bot_qrcode"):
            value = {
                "qrcode": "scan-code",
                "qrcode_img_content": "https://login.test/scan",
            }
        elif path.endswith("/get_qrcode_status"):
            await qr_release.wait()
            value = {
                "status": "confirmed",
                "bot_token": "fresh-token",
                "baseurl": "https://assigned.test",
            }
        elif path.endswith("/getuploadurl"):
            upload.update(json.loads(request.content))
            value = {"upload_full_url": "https://cdn.test/upload"}
        elif path == "/upload":
            return httpx.Response(
                200,
                headers={"x-encrypted-param": "uploaded-image"},
            )
        elif path == "/image":
            return httpx.Response(200, content=b"image-download")
        elif path.endswith("/getconfig"):
            value = {"typing_ticket": "ticket"}
        else:
            assert path.endswith(("/sendmessage", "/sendtyping")), path
            value = {"ret": 0}
        endpoint = path.rsplit(f"/", 1)[-1]
        return httpx.Response(
            200,
            json=response_overrides.get(endpoint, value),
        )

    def external_client(**kwargs):
        client = real_client(
            **kwargs,
            transport=httpx.MockTransport(transport),
            trust_env=False,
        )
        clients.append(client)
        return client

    monkeypatch.setattr(
        module("wechat", "client").httpx,
        "AsyncClient",
        external_client,
    )
    drivers = []

    async def start(*, token="existing-token", token_file="", workspace=None):
        driver = module("wechat").WeChatDriver()
        workspace = workspace or tmp_path
        peer, identity = bind("wechat", driver, workspace)
        drivers.append(driver)
        await driver.start(
            {
                "bot_token": token,
                "base_url": "https://ilink.test",
                "bot_token_file": str(token_file),
                "workspace_dir": str(workspace),
            },
        )
        return SimpleNamespace(
            driver=driver,
            peer=peer,
            identity=identity.to_mapping(),
        )

    yield SimpleNamespace(
        start=start,
        requests=requests,
        qr_release=qr_release,
        upload=upload,
        polling=polling,
        response_overrides=response_overrides,
    )
    qr_release.set()
    for driver in drivers:
        await driver.stop()
    assert all(client.is_closed for client in clients)


def sent(runtime):
    return [
        json.loads(r.content)["msg"]
        for r in runtime.requests
        if r.url.path.endswith("/sendmessage")
    ]


async def send(rt, handle, parts):
    return await rt.peer.methods["channel.send"](
        SendParams.from_mapping(
            {
                **rt.identity,
                "to_handle": handle,
                "delivery_id": "reply",
                "operation": "message.create",
                "content_parts": parts,
            },
        ),
        None,
    )


async def test_existing_login_connects_without_qr(runtime):
    rt = await runtime.start()
    assert rt.driver._connected
    assert rt.driver._platform._client.bot_token == "existing-token"
    assert not any("qrcode" in r.url.path for r in runtime.requests)


@pytest.mark.parametrize("shared_file", [False, True])
async def test_context_files_are_workspace_local(
    runtime,
    tmp_path,
    shared_file,
):
    token_file = tmp_path / f"shared-token"
    if shared_file:
        token_file.write_text(f"file-token", encoding=f"utf-8")
    for number in (1, 2):
        workspace = tmp_path / f"agent-{number}"
        configured_token = f"token-{number}"
        if shared_file and number == 2:
            configured_token = f""
        rt = await runtime.start(
            token=configured_token,
            token_file=token_file if shared_file else f"",
            workspace=workspace,
        )
        platform = rt.driver._platform
        assert platform._client.bot_token == (
            configured_token or f"file-token"
        )
        assert platform.context_token(f"user-A") == f""
        await platform._message(message(number))
        state_dir = workspace / f"wechat"
        context_file = state_dir / f"wechat_context_tokens.json"
        assert json.loads(context_file.read_text(encoding=f"utf-8")) == {
            f"user-A": f"context-{number}",
        }
        assert not (state_dir / f"wechat_bot_token").exists()
    if shared_file:
        assert token_file.read_text(encoding=f"utf-8") == f"file-token"


@pytest.mark.parametrize(f"rejected_status", [1, 2])
async def test_poll_and_typing_log_numeric_platform_codes(
    runtime,
    caplog,
    rejected_status,
):
    caplog.set_level(f"INFO")
    caplog.set_level(f"DEBUG", logger=module(f"wechat", f"client").__name__)
    runtime.response_overrides.update(
        getupdates={f"ret": -14, f"errcode": 401},
        getconfig={
            f"ret": 0,
            f"errcode": 0,
            f"typing_ticket": f"ticket-value",
        },
    )
    rejection = {f"ret": -2, f"errcode": 404}
    if rejected_status == 1:
        runtime.response_overrides[f"sendtyping"] = rejection
    rt = await runtime.start()
    platform = rt.driver._platform
    platform.start_typing(f"reply", f"user-A", f"context-value")
    runtime.polling.set()
    poll_error = f"getupdates failed: ret=-14 errcode=401"
    async with asyncio.timeout(3):
        if rejected_status == 1:
            await platform._typing_users[f"user-A"][f"task"]
        else:
            while f"sendtyping response: status=1" not in caplog.text:
                await asyncio.sleep(0.01)
            runtime.response_overrides[f"sendtyping"] = rejection
        await platform.finish_response(f"reply")
        while poll_error not in caplog.text:
            await asyncio.sleep(0.01)
    assert (
        f"getconfig response: ret=0 errcode=0 has_ticket=True" in caplog.text
    )
    assert f"status={rejected_status} ret=-2 errcode=404" in caplog.text
    assert f"user-A" not in platform._tickets
    assert f"ticket-value" not in caplog.text
    assert f"context-value" not in caplog.text


@pytest_asyncio.fixture
async def poll(runtime, monkeypatch):
    """Drive the real polling task one response at a time without delays."""
    responses, cursors = asyncio.Queue(), asyncio.Queue()
    sleep = asyncio.sleep

    async def getupdates(self, cursor):
        cursors.put_nowait(cursor)
        data = await responses.get()
        if isinstance(data, Exception):
            raise data
        return data

    async def record_sleep(delay):
        if asyncio.current_task() is task:
            control.delays.append(delay)
            if not control.real_sleep:
                return
        await sleep(delay)

    async def step(data):
        responses.put_nowait(data)
        async with asyncio.timeout(2):
            return await cursors.get()

    client = module(f"wechat", f"client").ILinkClient
    monkeypatch.setattr(client, f"getupdates", getupdates)
    rt = await runtime.start()
    task = rt.driver._platform._poll_task
    control = SimpleNamespace(
        rt=rt,
        step=step,
        delays=[],
        feed=responses.put,
        real_sleep=False,
    )
    monkeypatch.setattr(asyncio, f"sleep", record_sleep)
    async with asyncio.timeout(2):
        assert await cursors.get() == f""
    return control


async def test_poll_stale_session_disconnects_and_recovers(poll, caplog):
    caplog.set_level(f"INFO")
    rt = poll.rt
    platform = rt.driver._platform
    task = platform._poll_task
    await poll.step({f"ret": 0, f"get_updates_buf": f"saved"})
    error = {
        f"errcode": -14,
        f"errmsg": f"private-error",
        f"get_updates_buf": f"invalid",
        f"msgs": [message(1)],
    }
    assert await poll.step(error) == f"saved"
    assert rt.driver._connected and not rt.peer.batches
    await poll.step({f"ret": -14})
    assert not rt.driver._connected
    await poll.step({f"ret": 0, f"errcode": -14})
    assert poll.delays == [10, 3600, 3600]
    assert caplog.text.count(f"WeChat getupdates failed") == 3
    assert f"private-error" not in caplog.text
    assert f"re-scan the QR code" in caplog.text
    assert f"retrying in 3600s" in caplog.text
    await poll.step({f"errcode": 401})
    assert not rt.driver._connected
    await poll.step({f"ret": 0, f"msgs": [message(1)]})
    assert rt.driver._connected and len(rt.peer.batches) == 1
    assert platform._poll_task is task and not task.done()
    handle = rt.peer.batches[0][f"events"][0][f"response_handle"]
    result = await send(rt, handle, [{f"type": f"text", f"text": f"x"}])
    assert result[f"state"] == f"acknowledged"
    await poll.step({f"ret": 0})
    assert caplog.text.count(f"WeChat getupdates recovered") == 1
    assert [
        body[f"platform_state"]
        for name, body in rt.peer.notifications
        if name == f"shared.state"
    ] == [f"connecting", f"connected", f"disconnected", f"connected"]


async def test_malformed_poll_does_not_restore_session(poll, caplog):
    for _ in range(2):
        await poll.step({f"errcode": -14})
    for data in ([], {f"ret": f"private-code"}, {f"errcode": True}):
        await poll.step(data)
        assert not poll.rt.driver._connected
    assert poll.delays == [10, 3600, 5, 3, 6]
    assert f"private-code" not in caplog.text


async def test_poll_backoff_throttles_and_resets(poll, caplog):
    caplog.set_level(f"INFO")
    error = {f"errcode": 401, f"errmsg": f"private-error"}
    for _ in range(11):
        await poll.step(error)
    assert poll.delays == [3, 6, 12, 24, 48] + [90] * 6
    assert caplog.text.count(f"WeChat getupdates failed") == 2
    assert f"consecutive=10" in caplog.text
    assert f"private-error" not in caplog.text
    await poll.step({f"ret": 0})
    await poll.step({f"ret": 3})
    assert poll.delays[-2:] == [90, 3]
    assert poll.rt.driver._connected
    assert caplog.text.count(f"WeChat getupdates failed") == 3
    assert caplog.text.count(f"WeChat getupdates recovered") == 1


async def test_poll_negative_ret_backs_off_without_recovery(poll, caplog):
    caplog.set_level(f"INFO")
    await poll.step({f"errcode": -14})
    await poll.step({f"ret": -1, f"msgs": [message(1)]})
    await poll.step({f"ret": -1, f"errcode": 401})
    await poll.step({f"ret": -14})
    assert poll.delays == [10, 3, 6, 10]
    assert poll.rt.driver._connected and not poll.rt.peer.batches
    assert f"WeChat getupdates recovered" not in caplog.text


async def test_poll_preserves_cursor_until_nonempty_update(poll):
    await poll.step({f"get_updates_buf": f"saved"})
    for value in (f"", None, 42):
        assert await poll.step({f"get_updates_buf": value}) == f"saved"
    assert await poll.step({f"get_updates_buf": f"next"}) == f"next"


async def test_poll_negative_ret_preserves_cooldown(poll, caplog):
    caplog.set_level(f"INFO")
    for _ in range(2):
        await poll.step({f"errcode": -14})
    for messages in ([], [message(1)]):
        cursor = await poll.step(
            {f"ret": -1, f"msgs": messages, f"get_updates_buf": f"bad"},
        )
        assert cursor == f""
        assert not poll.rt.driver._connected
    assert poll.delays == [10, 3600, 3600, 3600]
    assert not poll.rt.peer.batches
    assert f"WeChat getupdates recovered" not in caplog.text
    await poll.step({f"ret": 0})
    assert poll.rt.driver._connected
    assert caplog.text.count(f"WeChat getupdates recovered") == 1


async def test_poll_only_consecutive_stale_tokens_disconnect(poll):
    stale = {f"errcode": -14}
    for other in (
        {f"errcode": 401},
        httpx.ReadTimeout(f"timeout"),
        {f"ret": 0},
    ):
        await poll.step(stale)
        await poll.step(other)
    await poll.step(stale)
    assert poll.delays == [10, 3, 10, 5, 10, 10]
    assert poll.rt.driver._connected


async def test_stale_session_stops_typing_and_blocks_sends(poll, runtime):
    rt = poll.rt
    platform = rt.driver._platform
    await platform._message(message(1))
    handle = rt.peer.batches[0][f"events"][0][f"response_handle"]
    typing = platform._typing_users[f"user-A"][f"task"]
    await poll.step({f"errcode": -14})
    assert not typing.done()
    poll.real_sleep = True
    async with asyncio.timeout(2):
        await poll.feed({f"errcode": -14})
        await asyncio.gather(typing, return_exceptions=True)
        assert typing.cancelled()
        assert poll.delays == [10, 3600]
        result = await send(rt, handle, [{f"type": f"text", f"text": f"x"}])
        assert result[f"reason_code"] == f"NOT_CONNECTED"
        assert not sent(runtime)
        task = platform._poll_task
        await rt.driver.stop()
        assert task.cancelled()


async def test_reconnect_starts_fresh_typing_before_old_reply_finishes(poll):
    platform = poll.rt.driver._platform
    platform.start_typing(f"old", f"user-A", f"context")
    await poll.step({f"ret": -14})
    assert platform._tickets
    await poll.step({f"ret": -14})
    assert not platform._tickets
    assert not platform._typing_users and not platform._typing
    await poll.step({f"ret": 0, f"msgs": [message(1)]})
    await platform.finish_response(f"old")
    assert not platform._typing_users[f"user-A"][f"task"].done()


@pytest.mark.parametrize(f"field", [f"ret", f"errcode"])
async def test_send_stale_session_logs_reauth_hint(runtime, caplog, field):
    runtime.response_overrides[f"sendmessage"] = {
        field: -14,
        f"errmsg": f"private-error",
    }
    rt = await runtime.start()
    await rt.driver._platform._message(message(1))
    handle = rt.peer.batches[0][f"events"][0][f"response_handle"]
    result = await send(rt, handle, [{f"type": f"text", f"text": f"x"}])
    assert result[f"reason_code"] == f"PLATFORM_SEND_FAILED"
    assert f"re-scan the QR code" in caplog.text
    assert f"private-error" not in caplog.text


@pytest.mark.parametrize(f"ticket", [f"", f"rejected-ticket"])
async def test_getconfig_rejection_is_a_warning(runtime, caplog, ticket):
    runtime.response_overrides[f"getconfig"] = {
        f"ret": -14,
        f"errcode": 401,
        f"errmsg": f"private-server-response",
        f"typing_ticket": ticket,
    }
    rt = await runtime.start()
    platform = rt.driver._platform
    platform.start_typing(f"reply", f"user-A", f"context-value")
    async with asyncio.timeout(3):
        await platform._typing_users[f"user-A"][f"task"]
    assert (
        f"WARNING",
        f"WeChat getconfig response: ret=-14 errcode=401 "
        f"has_ticket={bool(ticket)}",
    ) in [(record.levelname, record.getMessage()) for record in caplog.records]
    assert f"private-server-response" not in caplog.text
    assert f"rejected-ticket" not in caplog.text
    assert not platform._tickets
    assert not any(
        r.url.path.endswith(f"/sendtyping") for r in runtime.requests
    )


async def test_typing_rejection_stops_refresh_and_evicts_ticket(runtime):
    runtime.response_overrides[f"sendtyping"] = {f"errcode": -14}
    rt = await runtime.start()
    platform = rt.driver._platform
    for handle in (f"reply", f"next"):
        platform.start_typing(handle, f"user-A", f"context")
        async with asyncio.timeout(2):
            await platform._typing_users[f"user-A"][f"task"]
        assert f"user-A" not in platform._tickets
        assert rt.driver._connected
        await platform.finish_response(handle)
    paths = [r.url.path for r in runtime.requests]
    assert paths.count(f"/ilink/bot/getconfig") == 2
    assert paths.count(f"/ilink/bot/sendtyping") == 2


async def test_old_reply_does_not_cancel_new_typing(runtime, monkeypatch):
    rt = await runtime.start()
    platform = rt.driver._platform
    statuses = []
    started = asyncio.Event()

    async def sendtyping(user, ticket, status):
        statuses.append(status)
        if len(statuses) == 1:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                platform.start_typing(f"new", user, f"context")
        return {f"ret": 0}

    monkeypatch.setattr(platform._client, f"sendtyping", sendtyping)
    platform.start_typing(f"old", f"user-A", f"context")
    async with asyncio.timeout(2):
        await started.wait()
        await platform.finish_response(f"old")
    assert statuses == [1, 1]
    await platform.finish_response(f"new")
    assert statuses == [1, 1, 2]


@pytest.mark.parametrize(f"cancel", [False, True])
async def test_typing_stop_always_releases_handles(
    runtime,
    monkeypatch,
    caplog,
    cancel,
):
    rt = await runtime.start()
    platform = rt.driver._platform
    started = asyncio.Event()

    async def sendtyping(user, ticket, status):
        if status == 1:
            started.set()
            return {f"ret": 0}
        if cancel:
            raise asyncio.CancelledError
        raise httpx.ReadTimeout(f"private-error")

    monkeypatch.setattr(platform._client, f"sendtyping", sendtyping)
    for handle in (f"first", f"last"):
        platform.start_typing(handle, f"user-A", f"context")
    async with asyncio.timeout(2):
        await started.wait()
    await platform.finish_response(f"first")
    assert f"user-A" in platform._typing_users
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await platform.finish_response(f"last")
    else:
        await platform.finish_response(f"last")
        assert f"ReadTimeout" in caplog.text
        assert f"private-error" not in caplog.text
    assert not platform._typing and not platform._typing_users


async def test_first_scan_transitions_from_auth_required_to_connected(
    runtime,
    tmp_path,
    monkeypatch,
):
    old_token = tmp_path / f"old-root" / f"wechat_bot_token"
    old_token.parent.mkdir()
    old_token.write_text(f"old-token", encoding=f"utf-8")
    monkeypatch.setattr(
        module(f"wechat", f"platform"),
        f"WORKING_DIR",
        old_token.parent,
        raising=False,
    )
    starting = asyncio.create_task(runtime.start(token=""))
    async with asyncio.timeout(2):
        while not any(
            r.url.path.endswith("/get_qrcode_status") for r in runtime.requests
        ):
            await asyncio.sleep(0.005)
    assert not starting.done()
    runtime.qr_release.set()
    rt = await starting
    assert rt.driver._connected
    token_file = tmp_path / "wechat" / "wechat_bot_token"
    assert token_file.read_text() == "fresh-token"
    assert old_token.read_text(encoding=f"utf-8") == f"old-token"
    assert rt.driver._platform._client.base_url == "https://assigned.test"
    notices = [
        params
        for name, params in rt.peer.notifications
        if name == "channel.auth.required"
    ]
    assert notices[0]["scan_url"] == "https://login.test/scan"


async def test_missing_qr_logs_failure_without_response_body(runtime, caplog):
    runtime.response_overrides[f"get_bot_qrcode"] = {
        f"errmsg": f"private-qr-response",
    }
    with pytest.raises(ValueError, match=f"QRCODE_UNAVAILABLE"):
        await runtime.start(token=f"")
    assert f"WeChat QR login failed (ValueError)" in caplog.text
    assert f"private-qr-response" not in caplog.text


@pytest.mark.parametrize(
    "group,session,kind",
    [
        ("", "wechat:user-A", "dm"),
        ("group-A", "wechat:group:group-A", "group"),
    ],
)
async def test_native_dm_and_group_routes_send_with_context(
    runtime,
    group,
    session,
    kind,
):
    rt = await runtime.start()
    await rt.driver._platform._message(message(1, group=group))
    event = rt.peer.batches[0]["events"][0]
    assert event["sender_id"] == event["acl_sender_id"] == "user-A"
    assert event["metadata"]["session_id"] == session
    assert event["conversation"]["type"] == kind
    assert event["content_parts"] == [{"type": "text", "text": "hello"}]
    assert (
        await send(
            rt,
            event["response_handle"],
            [{"type": "text", "text": "answer"}],
        )
    )["state"] == "acknowledged"
    assert sent(runtime)[-1]["to_user_id"] == "user-A"
    assert sent(runtime)[-1]["context_token"] == "context-1"
    assert sent(runtime)[-1]["item_list"] == [
        {"type": 1, "text_item": {"text": "answer"}},
    ]


@pytest.mark.parametrize(f"outcome", [f"timeout", f"recovered", f"rejected"])
async def test_admission_log_identifies_retained_routes(
    runtime,
    monkeypatch,
    caplog,
    outcome,
):
    rt = await runtime.start()
    host_call = rt.peer.call
    timed_out = False

    async def call(method, params):
        nonlocal timed_out
        if method == f"event.batch":
            if outcome == f"rejected":
                return {
                    f"batch_id": params[f"batch_id"],
                    f"rejected_events": [
                        {
                            f"event_id": params[f"events"][0][f"event_id"],
                            f"reason_code": f"CAPABILITY_REQUIRED",
                            f"retryable": False,
                        },
                    ],
                }
            if outcome == f"timeout" or not timed_out:
                timed_out = True
                raise RpcTimeoutError(f"private-detail")
        return await host_call(method, params)

    monkeypatch.setattr(rt.peer, f"call", call)
    if outcome == f"timeout":
        for index in range(2):
            with pytest.raises(
                RuntimeError,
                match=f"HOST_ADMISSION_EXHAUSTED",
            ):
                await rt.driver._platform._message(
                    message(index, text=f"private-message-{index}"),
                )
    else:
        await rt.driver._platform._message(message(1))

    assert len(rt.peer.batches) == (1 if outcome == f"recovered" else 0)
    retained = [log for log in caplog.messages if f"route_retained=" in log]
    assert retained == (
        [f"wechat event.batch route_retained=true reason=HOST_ACK_UNKNOWN"]
        if outcome == f"timeout"
        else []
    )
    rows = rt.peer.state[rt.driver._state_key]
    assert [row[f"kind"] for row in rows] == {
        f"timeout": [f"active", f"active"],
        f"recovered": [f"active"],
        f"rejected": [],
    }[outcome]


@pytest.fixture
def route_proxy():
    root = Path(__file__).resolve().parents[3]
    source = root / f"plugins/channel/wechat"
    manifest = PluginManifest.from_dict(
        json.loads((source / f"plugin.json").read_text(encoding=f"utf-8")),
    )
    description = describe_channel(source, manifest)
    prepared = description.prepare_proxy_config({f"enabled": True})
    return description.create_proxy(
        None,
        prepared.config,
        python_executable=sys.executable,
        support_root=root / f"src",
        instance_id=f"wechat-log-test",
        generation=1,
        qwenpaw_version=f"test",
        prepared_config=prepared,
    )


@pytest.fixture
def tracked_proxy(route_proxy, tmp_path):
    from qwenpaw.app.channels.command_registry import CommandRegistry
    from qwenpaw.app.chats.manager import ChatManager
    from qwenpaw.app.chats.repo import JsonChatRepository
    from qwenpaw.app.sessions import SessionRegistry

    channel = route_proxy
    sessions = SessionRegistry()
    workspace = SimpleNamespace(
        agent_id="test",
        workspace_dir=tmp_path,
        chat_manager=ChatManager(
            repo=JsonChatRepository(tmp_path / "chats.json"),
        ),
        channel_manager=SimpleNamespace(
            get_channel=AsyncMock(return_value=channel),
        ),
        sessions=sessions,
        config=SimpleNamespace(backend="test"),
    )
    channel.set_workspace(workspace, CommandRegistry())
    return channel, workspace


@pytest.mark.parametrize(
    ("has_discard", "language", "failure"),
    [
        (True, "zh", "上个任务未能停止，这条消息尚未执行。"),
        (
            False,
            "en",
            "The previous task could not stop. This message was not started.",
        ),
    ],
)
async def test_failed_tool_cleanup_releases_each_send_now_route_once(
    tracked_proxy,
    monkeypatch,
    has_discard,
    language,
    failure,
):
    channel, workspace = tracked_proxy
    channel._language = language
    entered, cancel_started, finish_cancel = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )

    async def cancel(*args, **kwargs):
        cancel_started.set()
        await finish_cancel.wait()
        raise RuntimeError("Foreground resource still running")

    workspace.app_services = SimpleNamespace(
        tool_coordinator=SimpleNamespace(cancel_running_for_session=cancel),
    )
    executed = []

    async def stream(request):
        executed.append(request.channel_meta["response_handle"])
        entered.set()
        await finish_cancel.wait()
        yield 'data: {"object":"response","status":"completed"}\n\n'

    async def receive(body):
        return await channel.consume_one(
            {
                "session_id": "room",
                "user_id": "alice",
                "sender_id": "alice",
                "acl_sender_id": "alice",
                "content_parts": [TextContent(text=body)],
                "meta": {
                    "debounce_key": "room",
                    "response_handle": body,
                    "message_id": body,
                },
            },
        )

    send = AsyncMock()
    rpc = AsyncMock()
    if not has_discard:
        monkeypatch.setattr(channel, "discard_session_input", None)
    monkeypatch.setattr(channel, "send_content_parts", send)
    monkeypatch.setattr(channel.channel_process, "call", rpc)
    monkeypatch.setattr(channel, "stream_one", stream)
    try:
        await receive("A")
        await asyncio.wait_for(entered.wait(), 2)
        b = await receive("/sendnow B")
        await asyncio.wait_for(cancel_started.wait(), 2)
        c = await receive("/sendnow C")
    finally:
        finish_cancel.set()
        assert await workspace.sessions.wait_all_done(2)
    assert executed == ["A"]
    for receipt in (b, c):
        assert (receipt.status, receipt.reason) == (
            "failed",
            "previous_stop_failed",
        )
    assert [
        call.args[1]["response_handle"]
        for call in rpc.await_args_list
        if call.args[0] == "channel.response.finish"
    ] == (["/sendnow B", "/sendnow C"] if has_discard else [])
    expected_target = encode_reply_target(user_id="alice", session_id="room")
    for call, handle in zip(
        send.await_args_list,
        ["/sendnow B", "/sendnow C"],
        strict=True,
    ):
        target, parts, metadata = call.args
        assert target == expected_target
        assert metadata["response_handle"] == handle
        assert parts[0].text == failure


async def test_revoked_interrupt_is_denied_once_and_leaves_the_run_alive(
    tracked_proxy,
    monkeypatch,
):
    channel, workspace = tracked_proxy
    channel._ingress_open = True
    channel.access_control_dm = True
    entered, finish = asyncio.Event(), asyncio.Event()
    decision = "allow"
    channel._acl_cached_store = (
        workspace,
        SimpleNamespace(check_or_add_pending=lambda *a, **kw: decision),
    )

    async def stream(_):
        entered.set()
        await finish.wait()
        yield 'data: {"object":"response","status":"completed"}\n\n'

    def message(text):
        return {
            "sender_id": "alice",
            "acl_sender_id": "alice",
            "session_id": "room",
            "content_parts": [TextContent(text=text)],
            "meta": {"debounce_key": "room", "response_handle": text},
        }

    async def revoke(_):
        nonlocal decision
        decision = "blocked"

    send, rpc = AsyncMock(), AsyncMock()
    monkeypatch.setattr(channel, "stream_one", stream)
    monkeypatch.setattr(channel, "send_content_parts", send)
    monkeypatch.setattr(channel.channel_process, "call", rpc)
    try:
        first = await channel.consume_one(message("active"))
        await asyncio.wait_for(entered.wait(), 2)
        monkeypatch.setattr(workspace.chat_manager, "touch_chat", revoke)
        refused = await channel.consume_one(message("/sendnow new"))
        assert refused.reason == "access_denied"
        active = workspace.sessions.active_run(first.session_id)
        assert active.run_id == first.run_id and not active.stopping
    finally:
        finish.set()
        assert await workspace.sessions.wait_all_done(2)
    send.assert_awaited_once()
    assert send.await_args.args[2]["response_handle"] == "/sendnow new"
    assert [
        call.args[1]["response_handle"]
        for call in rpc.await_args_list
        if call.args[0] == "channel.response.finish"
    ] == ["/sendnow new"]


async def test_native_batch_retries_preserve_fresh_content_and_reply_routes(
    tracked_proxy,
    monkeypatch,
):
    from qwenpaw.app.channels.manager import _process_batch

    channel, workspace = tracked_proxy
    sessions = workspace.sessions
    release = asyncio.Event()
    executed = []

    async def stream(request):
        executed.append(
            (
                request.input[0].content,
                request.channel_meta["response_handle"],
            ),
        )
        await release.wait()
        yield 'data: {"object":"response","status":"completed"}\n\n'

    monkeypatch.setattr(channel, "stream_one", stream)
    errors = AsyncMock()
    monkeypatch.setattr(channel, "_on_consume_error", errors)
    rpc = AsyncMock()
    monkeypatch.setattr(channel.channel_process, "call", rpc)

    def native(message, handle, text, actor="alice", event_id=None):
        from qwenpaw.channel_protocol.models import InboundEvent

        content = (
            ImageContent(image_url="photo")
            if text is None
            else TextContent(text=text)
        )
        return channel._normalize_event(
            InboundEvent(
                event_id=event_id or message,
                channel_key=channel.channel,
                instance_id="worker",
                generation=1,
                conversation={"type": "group", "id": "room", "thread_id": ""},
                sender_id=actor,
                acl_sender_id=actor,
                sender_name=actor,
                content_parts=(content.model_dump(),),
                event_kind="message",
                metadata={
                    "debounce_key": "room",
                    "session_id": "room",
                    "user_id": "group",
                    "message_id": message,
                },
                response_handle=handle,
            ),
        )

    try:
        await _process_batch(channel, [native("A", "active", "original")])
        await _process_batch(
            channel,
            [
                native("A", "active", "retry on active route"),
                native("A", "orphan", "retry on new route"),
                native("B", "fresh", "/queue new input"),
                native("B", "fresh", "retry before admission"),
            ],
        )
        release.set()
        assert await sessions.wait_all_done(2)
        # An edit has a new event ID but the same platform message ID.
        edit = native("A", "edit", "updated", event_id="A-edit")
        await _process_batch(channel, [edit])
        assert await sessions.wait_all_done(2)
        # A media-only event waits for a caption across queue drains.
        await _process_batch(channel, [native("A", "orphan-image", None)])
        await _process_batch(channel, [native("C", "photo", None)])
        await _process_batch(channel, [native("C", "photo", None)])
        await _process_batch(channel, [native("C", "peer", "same ID", "bob")])
        await _process_batch(channel, [native("D", "caption", "describe it")])
    finally:
        release.set()
        assert await sessions.wait_all_done(2)
    errors.assert_not_awaited()
    assert executed == [
        ([TextContent(text="original")], "active"),
        ([TextContent(text="new input")], "fresh"),
        ([TextContent(text="updated")], "edit"),
        ([TextContent(text="same ID")], "peer"),
        (
            [ImageContent(image_url="photo"), TextContent(text="describe it")],
            "caption",
        ),
    ]
    assert [
        call.args[1]["response_handle"]
        for call in rpc.await_args_list
        if call.args[0] == "channel.response.finish"
    ] == ["orphan", "orphan-image"]


async def test_interrupt_joins_the_driver_even_without_run_notifications(
    route_proxy,
    monkeypatch,
):
    entered, release = asyncio.Event(), asyncio.Event()

    async def finish(*args, **kwargs):
        entered.set()
        await release.wait()

    monkeypatch.setattr(route_proxy.channel_process, "call", finish)

    async def send():
        async with route_proxy._response_scope({"response_handle": "old"}):
            pass

    async with asyncio.timeout(2):
        sender = asyncio.create_task(send())
        try:
            await entered.wait()
            sender.cancel()
            await asyncio.sleep(0)
            assert not sender.done()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await sender


async def test_no_text_backlog_logs_routes_across_sessions(
    route_proxy,
    caplog,
):
    for index in range(34):
        assert not route_proxy._debounce_payload(
            {
                f"meta": {
                    f"debounce_key": f"private-session-{index % 2}",
                    f"response_handle": f"private-route-{index}",
                },
                f"content_parts": [ImageContent(image_url=f"private-image")],
            },
        )
    assert [
        log for log in caplog.messages if f"NO_TEXT_DEBOUNCE_BACKLOG" in log
    ] == [f"wechat NO_TEXT_DEBOUNCE_BACKLOG: waiting_routes=32"]


@pytest.mark.parametrize(
    f"reason",
    [f"TEXT_MERGE_CAPACITY", f"PLATFORM_RESULT_UNKNOWN", None],
)
async def test_finish_log_distinguishes_failure_before_rpc(
    route_proxy,
    monkeypatch,
    caplog,
    reason,
):
    meta = {f"response_handle": f"private-handle"}
    rpc = AsyncMock(side_effect=RuntimeError(f"private-rpc-error"))
    monkeypatch.setattr(route_proxy.channel_process, f"call", rpc)
    if reason == f"TEXT_MERGE_CAPACITY":
        error = meta[f"_text_merge_error"] = ValueError(reason)
    elif reason == f"PLATFORM_RESULT_UNKNOWN":
        error = ChannelDeliveryError(
            OutboundResult(f"reply", DeliveryState.UNKNOWN, f"private-detail"),
        )
        monkeypatch.setattr(
            route_proxy,
            f"_flush_response_text",
            AsyncMock(side_effect=error),
        )
    else:
        error = rpc.side_effect

    with pytest.raises(type(error)) as raised:
        await route_proxy._finish_route(meta, f"failed")
    assert raised.value is error
    warnings = [
        log for log in caplog.messages if f"RESPONSE_FINISH_SKIPPED" in log
    ]
    if reason is None:
        rpc.assert_awaited_once()
        assert not warnings
    else:
        rpc.assert_not_awaited()
        assert warnings == [
            f"wechat RESPONSE_FINISH_SKIPPED: "
            f"stage=text_merge finish_sent=false reason={reason}",
        ]


@pytest.mark.parametrize(
    f"earlier_unknown,unknown",
    [(False, False), (False, True), (True, False), (True, True)],
)
async def test_finish_diagnostic_reports_unknown_rpc_result(
    route_proxy,
    monkeypatch,
    caplog,
    earlier_unknown,
    unknown,
):
    error = (
        ChannelCallUnknown(f"channel-1-2", f"channel.response.finish", 1)
        if unknown
        else RpcError(-32603, f"private-rpc-error")
    )
    method = f"channel.response.finish"
    earlier = ChannelCallUnknown(f"channel-1-1", method, 1)
    errors = [earlier, error] if earlier_unknown else [error]
    rpc = AsyncMock(side_effect=errors)
    monkeypatch.setattr(route_proxy.channel_process, f"call", rpc)
    handles = [f"private-attachment"] if earlier_unknown else []
    meta = {
        f"response_handle": f"private-handle",
        f"_merged_response_handles": handles,
    }
    async with route_proxy._response_scope(meta):
        pass

    attempted = [
        call.args[1][f"response_handle"] for call in rpc.await_args_list
    ]
    assert attempted == [*handles, f"private-handle"]
    diagnostic = (
        f"RESPONSE_FINISH_UNKNOWN" if unknown else f"RESPONSE_FINISH_FAILED"
    )
    assert (await route_proxy.health_check())[f"last_diagnostic"] == diagnostic
    expected = [
        f"Channel diagnostic: {diagnostic}"
        + (f" rpc_result=unknown request_id=channel-1-2" if unknown else f""),
    ]
    if earlier_unknown:
        expected.insert(
            0,
            f"Channel diagnostic: RESPONSE_FINISH_UNKNOWN rpc_result=unknown "
            f"request_id=channel-1-1",
        )
    warnings = [log for log in caplog.messages if f"RESPONSE_FINISH" in log]
    assert warnings == expected


async def test_outbound_image_encrypts_and_sends_native_media(
    runtime,
    tmp_path,
):
    rt = await runtime.start()
    await rt.driver._platform._message(message(2))
    event = rt.peer.batches[0]["events"][0]
    path = tmp_path / "picture.png"
    raw = b"\x89PNG\r\n\x1a\nimage-body"
    path.write_bytes(raw)
    result = await send(
        rt,
        event["response_handle"],
        [{"type": "image", "image_url": str(path)}],
    )
    assert result["state"] == "acknowledged"
    upload_request = next(
        r for r in runtime.requests if r.url.path == "/upload"
    )
    key = base64.b64encode(bytes.fromhex(runtime.upload["aeskey"])).decode()
    assert (
        module("wechat", "utils").aes_ecb_decrypt(upload_request.content, key)
        == raw
    )
    assert runtime.upload["rawfilemd5"] == hashlib.md5(raw).hexdigest()
    item = sent(runtime)[-1]["item_list"][0]
    assert item["type"] == 2
    assert (
        item["image_item"]["media"]["encrypt_query_param"] == "uploaded-image"
    )


async def test_stop_cancels_poll_and_closes_clients(runtime):
    rt = await runtime.start()
    platform = rt.driver._platform
    poll = platform._poll_task
    await rt.driver.stop()
    assert poll.done()
    assert platform._client is platform._poll_client is None
    assert rt.driver._platform is None and not rt.driver._connected


@pytest.fixture
async def wechat_host(tmp_path, monkeypatch):
    host = await Host.create(tmp_path, monkeypatch)
    source = Path(__file__).resolve().parents[3] / f"plugins/channel/wechat"
    manifest = PluginManifest.from_dict(
        json.loads((source / f"plugin.json").read_text(encoding=f"utf-8")),
    )
    binding = host.loader._channel_backend.describe(source, manifest)
    host.loader._loaded_plugins[f"wechat"] = PluginRecord(
        manifest=manifest,
        source_path=source,
        enabled=True,
        backend_binding=BackendBinding(host.loader._channel_backend, binding),
    )
    host.registry.register_channel_descriptor(
        f"wechat",
        binding.payload,
        runtime_settings=ChannelRuntimeSettings(
            python_executable=sys.executable,
            support_root=source.parents[2] / f"src",
            qwenpaw_version=f"test",
            selected_channels=frozenset({f"wechat"}),
        ),
    )
    try:
        yield host
    finally:
        await host.close()


@pytest.mark.parametrize(
    "entry",
    ["config", "env", "dynamic", "cancel", "start-failure"],
)
async def test_auth_admission_only_checks_held_credentials(
    wechat_host,
    tmp_path,
    monkeypatch,
    entry,
):
    root = load_config()
    directory = tmp_path / f"default"
    idle = tmp_path / f"idle"
    for name, workspace in ((f"default", directory), (f"idle", idle)):
        workspace.mkdir()
        root.agents.profiles[name] = AgentProfileRef(
            id=name,
            workspace_dir=str(workspace),
        )
    save_config(root)
    shared_path = str(tmp_path / f"shared-token")
    values = {
        f"enabled": True,
        f"bot_token": f"shared-account",
        f"bot_token_file": shared_path,
    }
    for name in (f"default", f"idle"):
        save_agent_config(
            name,
            AgentProfileConfig.model_validate(
                {
                    f"id": f"Default" if name == f"default" else name,
                    f"name": name,
                    f"channels": {
                        f"wechat": {**values, f"enabled": name != f"idle"},
                    },
                },
            ),
        )
    owners = wechat_host.registry.runtime_owners
    baseline = owners.leases()
    managers = []
    entered, release = asyncio.Event(), asyncio.Event()
    started = []

    async def process(request):
        if False:
            yield request

    async def start(channel, **_options):
        (claim,) = channel._wechat_auth_claims
        assert owners.resource(claim) == channel._runtime_lease
        started.append(channel)
        entered.set()
        await release.wait()
        if entry == f"start-failure":
            raise RuntimeError(f"TEST_START_FAILED")

    monkeypatch.setattr(IsolatedChannelProxy, f"start_prepare", start)
    config = load_agent_config(f"default")
    if entry == f"env":
        monkeypatch.setenv(f"WECHAT_CHANNEL_ENABLED", f"1")
        monkeypatch.setenv(f"WECHAT_BOT_TOKEN", values[f"bot_token"])
        monkeypatch.setenv(f"WECHAT_BOT_TOKEN_FILE", shared_path)
        first = ChannelManager.from_env(process, workspace_dir=directory)
    else:
        first = ChannelManager.from_config(
            process,
            config,
            workspace_dir=directory,
            defer_process_channels=entry != f"config",
        )
    managers.append(first)
    pending = None
    try:
        await first.start_all()
        if entry not in {f"config", f"env"}:
            pending = asyncio.create_task(first.start_one(f"wechat", config))
        else:
            pending = first._channel_targets[f"wechat"].task
        await asyncio.wait_for(entered.wait(), 5)
        if entry in {f"config", f"env"}:
            release.set()
            await pending
            assert first._find_channel(f"wechat") is started[0]
            return
        if entry == f"cancel":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert first._find_channel(f"wechat") is None
            assert owners.leases() == baseline
            return
        if entry == f"start-failure":
            release.set()
            with pytest.raises(RuntimeError, match=f"TEST_START_FAILED"):
                await pending
            assert first._find_channel(f"wechat") is None
            assert owners.leases() == baseline
            return

        competitor = tmp_path / f"competitor"
        competitor.mkdir()
        second = ChannelManager.from_config(
            process,
            config,
            workspace_dir=competitor,
            defer_process_channels=True,
        )
        managers.append(second)
        await second.start_all()
        with pytest.raises(ManagementError, match=f"ACCOUNT_IN_USE"):
            await second.start_one(f"wechat", config)
        assert len(started) == 1

        release.set()
        await pending
        distinct = config.model_copy(deep=True)
        distinct.channels.wechat.bot_token = f"different-account"
        second_handle = await second.start_one(f"wechat", distinct)
        assert second_handle.channel._launch_spec.config[
            f"bot_token_file"
        ] == (shared_path)
        assert len(started) == 2
        first_channel = started[0]

        async def incomplete_stop():
            raise RuntimeError(f"TEST_STOP_FAILED")

        with monkeypatch.context() as patch:
            patch.setattr(first_channel, f"stop", incomplete_stop)
            assert not (await first.stop_one(f"wechat")).stopped
        await second.stop_all()
        await second.start_all()
        with pytest.raises(ManagementError, match=f"ACCOUNT_IN_USE"):
            await second.start_one(f"wechat", config)
        await first.stop_all()
        await second.start_one(f"wechat", config)
        assert len(started) == 3
    finally:
        release.set()
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        for manager in managers:
            await manager.stop_all()
        assert owners.leases() == baseline


async def test_console_qr_checks_new_token_and_releases_before_reload(
    wechat_host,
    tmp_path,
    monkeypatch,
):
    workspace = tmp_path / f"default"
    workspace.mkdir()
    token_file = tmp_path / f"custom-token"
    token_file.write_text(f"old-file-token", encoding=f"utf-8")
    root = load_config()
    root.agents.profiles[f"default"] = AgentProfileRef(
        id=f"default",
        workspace_dir=str(workspace),
    )
    save_config(root)
    config = AgentProfileConfig.model_validate(
        {
            f"id": f"default",
            f"name": f"Default",
            f"channels": {
                f"wechat": {
                    f"enabled": False,
                    f"bot_token": f"occupied",
                    f"bot_token_file": str(token_file),
                    f"base_url": f"https://ilink.test",
                },
            },
        },
    )
    save_agent_config(f"default", config)
    owners = wechat_host.registry.runtime_owners
    baseline = owners.leases()
    owner = owners.reserve(
        f"wechat",
        RuntimeKey(f"channel", f"wechat", str(tmp_path / f"other")),
        tmp_path,
        instance_id=f"other",
    )
    occupied = reserve_wechat_auth(
        wechat_host.registry,
        owner=owner,
        config={
            f"bot_token": f"occupied",
            f"base_url": f"https://ilink.test:443",
        },
    )
    management = ChannelManagementService(wechat_host.loader)
    sessions = qrcode_sessions.ChannelQRCodeSessions(
        wechat_host.loader,
        management,
    )
    confirmed_token = f"occupied"
    description = wechat_host.registry.get_channel_catalog_entry(
        f"wechat",
    ).description_record

    async def execute(workspace_id, channel_key, operation, parameters, **kw):
        assert f"bot_token_file" not in parameters[f"config"]
        if operation == f"qrcode.fetch":
            payload = {
                f"scan_url": f"https://scan.test",
                f"continuation": f"scan-code",
            }
        else:
            assert operation == f"qrcode.poll"
            payload = {
                f"status": f"confirmed",
                f"credentials": {f"bot_token": confirmed_token},
            }
        return SimpleNamespace(
            plugin_id=f"wechat",
            workspace_id=workspace_id,
            channel_key=channel_key,
            source_revision=description.source_revision,
            outcome=f"ok",
            result=payload,
        )

    reloaded = []

    def reload_agent(_request, agent_id, **_kwargs):
        assert set(owners.leases()) == {*baseline, owner, *occupied}
        reloaded.append(agent_id)

    monkeypatch.setattr(management, f"execute", execute)
    monkeypatch.setattr(config_router, f"schedule_agent_reload", reload_agent)
    app = FastAPI()
    app.include_router(config_router.router, prefix=f"/api")
    app.state.plugin_loader = wechat_host.loader
    app.state.channel_qrcode_sessions = sessions
    config_url = f"/api/config/channels/wechat"
    qr_url = f"{config_url}/qrcode"
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=f"http://test",
            headers={f"X-Agent-Id": f"default"},
        ) as client:
            response = await client.get(qr_url)
            assert response.status_code == 200, response.text
            token = response.json()[f"poll_token"]
            response = await client.get(
                f"{qr_url}/status",
                params={f"token": token},
            )
            assert response.status_code == 409
            assert response.json() == {f"detail": f"ACCOUNT_IN_USE"}
            assert set(owners.leases()) == {*baseline, owner, *occupied}

            confirmed_token = f"new-token"
            response = await client.get(qr_url)
            assert response.status_code == 200, response.text
            token = response.json()[f"poll_token"]
            duplicate = await client.get(qr_url)
            assert duplicate.status_code == 409
            response = await client.get(
                f"{qr_url}/status",
                params={f"token": token},
            )
            assert response.status_code == 200, response.text
            wrong_origin = await client.put(
                config_url,
                headers={f"X-Channel-Auth-Session": token},
                json={
                    f"enabled": True,
                    f"bot_token": confirmed_token,
                    f"base_url": f"https://different.test",
                },
            )
            assert wrong_origin.status_code == 403
            response = await client.put(
                config_url,
                headers={f"X-Channel-Auth-Session": token},
                json={f"enabled": True, f"bot_token": confirmed_token},
            )
            assert response.status_code == 200, response.text
        saved = load_agent_config(f"default").channels.wechat
        assert saved.bot_token == confirmed_token
        assert saved.bot_token_file == str(token_file)
        assert saved.base_url == f"https://ilink.test"
        assert reloaded == [f"default"]
        assert token_file.read_text(encoding=f"utf-8") == f"old-file-token"
        assert not (workspace / f"wechat").exists()
    finally:
        await sessions.aclose()
        receipt = RuntimeStopReceipt(True, f"TEST_STOPPED")
        for claim in occupied:
            owners.release(claim, receipt)
        owners.release(owner, receipt)
        assert owners.leases() == baseline


@pytest.mark.parametrize("finish", [False, True], ids=["timer", "stop"])
async def test_delayed_markdown_rechecks_each_fragment_at_flush(
    route_proxy,
    monkeypatch,
    finish,
):
    from qwenpaw.app.channels.base import ReplyText, native_reply_text
    from qwenpaw.app.sessions.runtime import AgentRun, RunRequest, current_run
    from qwenpaw.channel_protocol.response_policy import ResponsePolicy

    run = AgentRun(RunRequest(None, None, owner=object()), None)
    handle = "original"
    meta = {
        "response_handle": handle,
        "_response_policy": (handle, ResponsePolicy(text_merge_delay_ms=1000)),
    }
    release = asyncio.Event()
    timer = route_proxy._text_timer

    async def delayed(handle, state, _delay):
        await release.wait()
        await timer(handle, state, 0)

    async def send(method, params, **_kwargs):
        if method == "channel.response.finish":
            assert params["outcome"] == "cancelled"
            return {}
        assert method == "channel.send"
        sent.append(params["content_parts"][0]["text"])
        return {"state": "acknowledged", "delivery_id": params["delivery_id"]}

    sent = []
    monkeypatch.setattr(route_proxy, "_wait_connected", AsyncMock())
    monkeypatch.setattr(route_proxy, "_text_timer", delayed)
    monkeypatch.setattr(route_proxy.channel_process, "call", send)
    try:
        async with asyncio.timeout(3):
            await route_proxy.send_content_parts(
                handle,
                [TextContent(text="quote tool completed")],
                meta,
            )
            token = native_reply_text.set(ReplyText(run, None))
            try:
                await route_proxy.send_content_parts(
                    handle,
                    [TextContent(text="unsent stock answer")],
                    meta,
                )
            finally:
                native_reply_text.reset(token)
            pending = route_proxy._text_merge[handle].timer
            assert pending is not None and not sent
            run.stopping = True
            if finish:
                token = current_run.set(run)
                try:
                    await route_proxy._finish_cycle(meta, "cancelled")
                finally:
                    current_run.reset(token)
            else:
                release.set()
                await pending
            assert sent == ["quote tool completed"]
    finally:
        release.set()
        await route_proxy._cancel_response_text(handle)
    assert not route_proxy._text_merge and not route_proxy._text_merge_bytes


async def test_interrupt_while_pinning_media_sends_only_attachment(
    route_proxy,
    monkeypatch,
):
    from qwenpaw.app.channels import isolated_proxy
    from qwenpaw.app.channels.base import ReplyText, native_reply_text
    from qwenpaw.app.sessions.runtime import AgentRun, RunRequest

    run = AgentRun(RunRequest(None, None, owner=object()), None)
    pinned, release = asyncio.Event(), asyncio.Event()
    pins = set()
    sent = []

    async def pin(_workspace, _parts, delivery_id, *, pending):
        if pending:
            pins.add(delivery_id)
            pinned.set()
            await release.wait()
        else:
            pins.remove(delivery_id)

    async def send(method, params):
        assert method == "channel.send"
        sent.append(params)
        return {"state": "unknown", "delivery_id": params["delivery_id"]}

    monkeypatch.setattr(isolated_proxy, "update_outbound_media", pin)
    monkeypatch.setattr(route_proxy.channel_process, "call", send)
    photo = {"type": "image", "image_url": "file:///stock.png"}
    parts = [{"type": "text", "text": "unsent stock answer"}, photo]
    meta = {"response_handle": "original"}
    token = native_reply_text.set(ReplyText(run, None))
    try:
        operation = asyncio.create_task(
            route_proxy._send_operation_immediate(
                "original",
                meta,
                "message.create",
                content_parts=parts,
            ),
        )
    finally:
        native_reply_text.reset(token)
    try:
        async with asyncio.timeout(3):
            await pinned.wait()
            run.stopping = True
            release.set()
            with pytest.raises(ChannelDeliveryError) as error:
                await operation
    finally:
        release.set()
        await asyncio.gather(operation, return_exceptions=True)
    assert error.value.side_effect_possible and meta["_reply_unknown"]
    assert len(sent) == 1 and sent[0]["content_parts"] == [photo]
    assert pins == {meta["_pending_delivery"]["delivery_id"]}
