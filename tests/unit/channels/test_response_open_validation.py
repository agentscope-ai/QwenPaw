# -*- coding: utf-8 -*-
"""Only known local target failures get a typed reason across channel RPC."""

import asyncio
import socket
from types import SimpleNamespace

import pytest

from qwenpaw.plugins.execution.errors import RpcError
from qwenpaw.plugins.execution.framing import FramedTransport
from qwenpaw.plugins.execution.rpc import RpcPeer
from tests.channel_support.driver import bind, module


@pytest.mark.parametrize(
    "channel, driver_name, unknown_target, valid_target",
    [
        ("discord", "DiscordDriver", "", "discord:ch:123"),
        ("imessage", "IMessageDriver", "imessage:", "imessage:+15559990000"),
        (
            "mattermost",
            "MattermostDriver",
            "mattermost_dm:",
            "mattermost_dm:fixture",
        ),
        ("mqtt", "MQTTDriver", "mqtt:", "mqtt:fixture"),
        ("qq", "QQDriver", "unknown", "qq:c2c:fixture"),
        ("slack", "SlackDriver", "", "D123"),
        ("telegram", "TelegramDriver", "telegram:", "telegram:1234"),
        (
            "telegram",
            "TelegramDriver",
            "telegram:1234:invalid-topic",
            "telegram:1234:2",
        ),
        ("wechat", "WeChatDriver", "wechat:", "wechat:fixture"),
    ],
)
async def test_open_rejects_unknown_target_without_allocating_route(
    tmp_path,
    channel,
    driver_name,
    unknown_target,
    valid_target,
):
    driver = getattr(module(channel), driver_name)()
    host, identity = bind(channel, driver, tmp_path)
    # Only the platform is doubled; run the registered worker handler and
    # normal peer encode/decode over a private local socket pair.
    driver._platform = SimpleNamespace()
    driver._connected = True
    left, right = socket.socketpair()
    client = RpcPeer(
        FramedTransport(*(await asyncio.open_connection(sock=left))),
    )
    worker = RpcPeer(
        FramedTransport(*(await asyncio.open_connection(sock=right))),
    )
    worker.register_method(
        "channel.response.open",
        host.methods["channel.response.open"],
    )

    def open_route(handle):
        return client.call(
            "channel.response.open",
            {**identity.to_mapping(), "to_handle": handle, "meta": {}},
            timeout=2,
        )

    try:
        await worker.start()
        await client.start()
        with pytest.raises(RpcError) as unknown:
            await open_route(unknown_target)
        assert unknown.value.data["reason_code"] == "OUTBOUND_TARGET_UNKNOWN"
        assert not host.state

        success = await open_route(valid_target)
        assert success["response_handle"].startswith(f"{channel}:reply:")
        assert host.state

        driver._connected = False
        with pytest.raises(RpcError) as unavailable:
            await open_route(valid_target)
        assert unavailable.value.data == {"reason_code": "INTERNAL_ERROR"}
    finally:
        await asyncio.gather(client.aclose(), worker.aclose())
