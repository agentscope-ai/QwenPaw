# -*- coding: utf-8 -*-
"""MQTT subscriptions, native payloads and confirmed delivery."""

import json
from types import SimpleNamespace as NS

import pytest
from tests.channel_support.driver import bind, module
from qwenpaw.channel_protocol import shared_response_driver
from qwenpaw.channel_protocol.response_lifecycle import ResponseStateError
from qwenpaw.channel_protocol.response_receipts import receipt_key
from tests.channel_support.protocol import eventually, finish, open_route, send


class Client:
    def __init__(self, **options):
        self.options, self.subscriptions, self.published = options, [], []
        self._last_mid, self.closed, self.confirmed = 0, False, True
        self.waits = []

    def reconnect_delay_set(self, **kwargs):
        pass

    def enable_logger(self):
        self.sdk_logger_enabled = True

    def connect(self, host, port, keepalive):
        self.connection = host, port, keepalive

    def loop_start(self):
        self.on_connect(self, None, {}, 0)
        return 0

    def subscribe(self, topic, qos):
        self.subscriptions.append((topic, qos))
        return 0, 1

    def publish(self, topic, text, qos):
        self.published.append((topic, text, qos))
        self._last_mid += 1
        return NS(
            rc=0,
            mid=self._last_mid,
            wait_for_publish=lambda timeout: self.waits.append(timeout),
            is_published=lambda: self.confirmed,
        )

    def disconnect(self):
        self.closed = True

    def loop_stop(self):
        return 0


@pytest.fixture
async def mqtt(tmp_path, monkeypatch):
    native = module("mqtt", "platform")
    monkeypatch.setattr(native.mqtt, "Client", Client)
    driver = module("mqtt").MQTTDriver()
    peer, identity = bind("mqtt", driver, tmp_path)
    await driver.start(
        dict(
            host="broker.invalid",
            subscribe_topic="request/+/text",
            publish_topic="reply/{client_id}",
            qos=2,
        ),
    )
    yield driver, peer, identity, driver._platform.client
    await driver.stop()


async def inbound(value, payload, topic="request/device-A/text"):
    driver, peer, _, client = value
    client.on_message(client, None, NS(payload=payload, topic=topic))
    await eventually(lambda: bool(peer.batches))
    return peer.batches[-1]["events"][0]


async def test_start_subscribes_with_configured_qos(mqtt):
    driver, _, _, client = mqtt
    assert client.connection == ("broker.invalid", 1883, 60)
    assert client.subscriptions == [("request/+/text", 2)]
    assert client.sdk_logger_enabled
    assert driver._connected and not client.options["reconnect_on_failure"]


@pytest.mark.parametrize(
    "payload,sender,text",
    [
        (b"hello", "device-A", "hello"),
        (
            b'{"text":"structured","redirect_client_id":"device-B"}',
            "device-B",
            "structured",
        ),
    ],
)
async def test_payload_and_topic_resolve_native_reply_destination(
    mqtt,
    payload,
    sender,
    text,
):
    driver, peer, identity, client = mqtt
    event = await inbound(mqtt, payload)
    assert event["sender_id"] == event["acl_sender_id"] == sender
    assert event["conversation"] == {
        "id": sender,
        "type": "dm",
        "thread_id": None,
    }
    assert event["content_parts"] == [{"type": "text", "text": text}]
    assert event["metadata"]["topic"] == "request/device-A/text"
    assert (await send(peer, identity, event["response_handle"]))[
        "state"
    ] == "acknowledged"
    assert client.published == [("reply/" + sender, "native answer", 2)]
    assert client.waits == [3.0]


async def test_publish_confirmation_unknown_is_not_replayed(
    mqtt,
    tmp_path,
    monkeypatch,
    caplog,
):
    driver, peer, identity, client = mqtt
    event = await inbound(mqtt, b"hello")
    client.confirmed = False
    first = await send(peer, identity, event["response_handle"])
    assert first["state"] == "unknown"
    assert first["reason_code"] == "MQTT_CONFIRMATION_UNKNOWN"
    assert await send(peer, identity, event["response_handle"]) == first
    assert client.published == [("reply/device-A", "native answer", 2)]

    # A single slot makes capacity recovery observable without a stress loop.
    monkeypatch.setattr(shared_response_driver, "_MAX_ROUTES", 1)
    now = 0.0
    monkeypatch.setattr(shared_response_driver, f"monotonic", lambda: now)
    handle = event["response_handle"]
    config = dict(driver._config)
    for archived in (False, True):
        await driver.stop()
        checkpoint = json.loads(json.dumps(peer.state))
        driver = module("mqtt").MQTTDriver()
        peer, identity = bind("mqtt", driver, tmp_path)
        peer.state = checkpoint
        try:
            await driver.start(config)
            client = driver._platform.client
            assert await send(peer, identity, handle) == first
            assert client.published == []
            assert len(driver._routes.snapshots()) == (0 if archived else 1)
            if not archived:
                for now in (0.0, 59.0):
                    with pytest.raises(ResponseStateError) as error:
                        await open_route(peer, identity, f"device-B")
                    assert error.value.reason_code == f"RESPONSE_SCOPE_LIMIT"
                assert [
                    log
                    for log in caplog.messages
                    if f"RESPONSE_SCOPE_LIMIT" in log
                ] == [
                    f"mqtt RESPONSE_SCOPE_LIMIT: routes=1 limit=1 "
                    f"active=1 unknown_attempt=1 no_attempt=0",
                ]
                assert (await finish(peer, identity, handle))[
                    "state"
                ] == "closed"
                assert driver._routes.snapshots() == ()
                assert peer.state[driver._state_key] == []
                evidence = peer.receipts.get(
                    receipt_key(driver._state_key, handle),
                )
                assert evidence["cleanup_state"] == "complete"
                assert evidence["route_refs"] == []
                assert evidence["resource_refs"][0]["attributes"]["state"] == (
                    "unknown"
                )
            else:
                replacement = await open_route(peer, identity, "device-B")
                assert replacement != handle
                assert (await send(peer, identity, replacement))["state"] == (
                    "acknowledged"
                )
                assert client.published == [
                    ("reply/device-B", "native answer", 2),
                ]
                assert await send(peer, identity, handle) == first
                assert len(client.published) == 1
        finally:
            await driver.stop()


async def test_stale_active_route_is_reclaimed_when_capacity_is_full(
    mqtt,
    monkeypatch,
):
    driver, peer, identity, _ = mqtt
    monkeypatch.setattr(shared_response_driver, "_MAX_ROUTES", 1)
    monkeypatch.setattr(
        shared_response_driver,
        "RESPONSE_ROUTE_STALE_TTL_MS",
        1_000,
    )
    driver._routes.max_entries = 1
    old_handle = await open_route(peer, identity, "device-A")
    opened_at_ms = driver._routes.snapshot(old_handle).opened_at_ms
    driver._routes._clock_ms = lambda: opened_at_ms + 1_000

    new_handle = await open_route(peer, identity, "device-B")

    assert new_handle != old_handle
    assert driver._routes.snapshot(old_handle) is None
    assert (
        driver._routes.snapshot(new_handle).opened_at_ms
        == opened_at_ms + 1_000
    )
    assert peer.state[driver._state_key] == [
        driver._routes.snapshot(new_handle).to_mapping(),
    ]


async def test_fresh_active_route_is_preserved_when_capacity_is_full(
    mqtt,
    monkeypatch,
):
    driver, peer, identity, _ = mqtt
    monkeypatch.setattr(shared_response_driver, "_MAX_ROUTES", 1)
    monkeypatch.setattr(
        shared_response_driver,
        "RESPONSE_ROUTE_STALE_TTL_MS",
        1_000,
    )
    driver._routes.max_entries = 1
    old_handle = await open_route(peer, identity, "device-A")
    opened_at_ms = driver._routes.snapshot(old_handle).opened_at_ms
    driver._routes._clock_ms = lambda: opened_at_ms + 999

    with pytest.raises(ResponseStateError) as error:
        await open_route(peer, identity, "device-B")

    assert error.value.reason_code == "RESPONSE_SCOPE_LIMIT"
    assert driver._routes.snapshot(old_handle).opened_at_ms == opened_at_ms


async def test_locked_stale_active_route_is_preserved(mqtt, monkeypatch):
    driver, peer, identity, _ = mqtt
    monkeypatch.setattr(shared_response_driver, "_MAX_ROUTES", 1)
    monkeypatch.setattr(
        shared_response_driver,
        "RESPONSE_ROUTE_STALE_TTL_MS",
        1_000,
    )
    driver._routes.max_entries = 1
    old_handle = await open_route(peer, identity, "device-A")
    opened_at_ms = driver._routes.snapshot(old_handle).opened_at_ms
    driver._routes._clock_ms = lambda: opened_at_ms + 1_000
    lock = driver._lock(old_handle)
    await lock.acquire()
    try:
        with pytest.raises(ResponseStateError) as error:
            await open_route(peer, identity, "device-B")
    finally:
        lock.release()

    assert error.value.reason_code == "RESPONSE_SCOPE_LIMIT"
    assert driver._routes.snapshot(old_handle) is not None


async def test_malformed_payload_is_filtered_before_valid_barrier(
    mqtt,
    caplog,
):
    caplog.set_level(f"DEBUG", logger=f"qwenpaw_channel_mqtt.platform")
    driver, peer, _, client = mqtt
    for payload in (b"[]", b"\xff", b'{"text":12}', b'{"text":""}'):
        client.on_message(
            client,
            None,
            NS(payload=payload, topic="request/device-A/text"),
        )
    event = await inbound(mqtt, b"barrier")
    assert len(peer.batches) == 1
    assert event["content_parts"] == [{"type": "text", "text": "barrier"}]
    assert f"MQTT invalid message (UnicodeDecodeError)" in caplog.text
    assert f"MQTT received message: text_chars=7" in caplog.text
    assert f"barrier" not in caplog.text


async def test_stop_disconnects_and_is_idempotent_without_connection(
    mqtt,
    tmp_path,
):
    driver, _, _, client = mqtt
    platform = driver._platform
    await driver.stop()
    assert client.closed and platform.client is None and not platform.connected
    await driver.stop()
    fresh = module("mqtt").MQTTDriver()
    bind("mqtt", fresh, tmp_path)
    await fresh.stop()
    await fresh.stop()
