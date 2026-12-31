# -*- coding: utf-8 -*-
"""One worker-owned paho client, callback tasks and publish confirmations."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import uuid

import paho.mqtt.client as mqtt

logger = logging.getLogger(__name__)


class MQTTDeliveryError(Exception):
    def __init__(
        self,
        reason_code,
        *,
        side_effect_possible=False,
        retryable=False,
    ):
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.side_effect_possible = side_effect_possible
        self.retryable = retryable


class MQTTPlatform:
    def __init__(self, config, on_event, on_state):
        self.config, self.on_event, self.on_state = config, on_event, on_state
        self.client = None
        self._client_id = "mqtt-" + uuid.uuid4().hex
        self._last_mid = 0
        self._loop = None
        self._tasks = set()
        self._publishes = set()
        self._stopping = False
        self._epoch = 0
        self._ready = asyncio.Event()
        self._reconnect_pending = None
        self.connected = False

    def _owns(self, client, epoch=None):
        return (
            not self._stopping
            and client is self.client
            and (epoch is None or epoch == self._epoch)
        )

    def _schedule(self, factory, client, epoch):
        # Executed on paho's thread. Recheck ownership on the worker loop.
        if not self._stopping and self._loop is not None:
            self._loop.call_soon_threadsafe(
                self._spawn,
                factory,
                client,
                epoch,
            )

    def _spawn(self, factory, client, epoch):
        if not self._owns(client, epoch):
            if self._reconnect_pending == (client, epoch):
                self._reconnect_pending = None
            return
        if len(self._tasks) >= 500:
            logger.warning("MQTT event capacity exceeded")
            return
        task = asyncio.create_task(factory())
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task):
        self._tasks.discard(task)
        error = task.exception() if not task.cancelled() else None
        if error is not None:
            logger.warning(f"MQTT callback failed ({type(error).__name__})")

    @staticmethod
    def _is_auth_rejection(reason_code) -> bool:
        value = getattr(reason_code, f"value", reason_code)
        if value in (4, 5, 134, 135):
            return True
        text = str(reason_code).lower()
        return any(
            marker in text
            for marker in (
                f"not authorized",
                f"bad user name",
                f"bad username",
            )
        )

    def _on_connect(
        self,
        client,
        userdata,
        flags,
        reason_code,
        properties=None,
    ):
        if not self._owns(client):
            return
        if reason_code != 0:
            logger.error(f"MQTT connect failed: reason={reason_code}")
            self._auth_rejected = self._is_auth_rejection(reason_code)
            self._schedule(
                lambda: self._connection_failed(client, self._epoch),
                client,
                self._epoch,
            )
            return
        rc, _mid = client.subscribe(
            self.config["subscribe_topic"],
            qos=self.config.get("qos", 2),
        )
        if not self._owns(client):
            return
        if rc != mqtt.MQTT_ERR_SUCCESS:
            logger.error(f"MQTT subscribe failed: rc={rc}")
            self._schedule(
                lambda: self._connection_failed(client, self._epoch),
                client,
                self._epoch,
            )
            return
        self._epoch += 1
        epoch = self._epoch
        self.connected = True
        self._schedule(lambda: self._connected(client, epoch), client, epoch)

    async def _connection_failed(self, client, epoch):
        if not self._owns(client, epoch):
            return
        if getattr(self, f"_auth_rejected", False):
            await self.on_state(f"failed")
        else:
            await self.on_state(f"disconnected")
        if self._owns(client, epoch):
            self._ready.set()

    async def _connected(self, client, epoch):
        if not self._owns(client, epoch):
            return
        await self.on_state("connected")
        qos = self.config.get(f"qos", 2)
        logger.info(f"MQTT connected and subscribed: qos={qos}")
        if self._owns(client, epoch):
            self._ready.set()

    def _on_disconnect(
        self,
        client,
        userdata,
        flags,
        reason_code,
        properties=None,
    ):
        if not self._owns(client):
            return
        if (
            self._reconnect_pending is not None
            and self._reconnect_pending[0] is client
        ):
            return
        self.connected = False
        logger.warning(f"MQTT disconnected: reason={reason_code}")
        self._epoch += 1
        epoch = self._epoch
        if self._reconnect_pending is not None or not self._ready.is_set():
            # Release a failed replacement's connection wait; the one existing
            # reconnect owner will close it and retry without overlapping.
            self._schedule(
                lambda: self._connection_failed(client, epoch),
                client,
                epoch,
            )
            return
        self._reconnect_pending = (client, epoch)
        self._schedule(lambda: self._reconnect(client, epoch), client, epoch)

    async def _reconnect(self, client, epoch):
        token = (client, epoch)
        try:
            if client is None:
                await self._reconnect_loop(token)
                return
            if not self._owns(client, epoch):
                return
            await self.on_state("disconnected")
            if not self._owns(client, epoch):
                return
            # paho implicitly republishes unknown outbound messages. Replace
            # its object, retaining the worker identity and MID cursor.
            self._last_mid = client._last_mid
            rc = await asyncio.to_thread(client.loop_stop)
            if (
                rc != mqtt.MQTT_ERR_SUCCESS
                and getattr(client, "_thread", None) is not None
            ):
                raise RuntimeError("MQTT_LOOP_STOP_FAILED")
            if not self._owns(client, epoch):
                return
            self.client = None
            await self._reconnect_loop(token)
        except Exception:
            if not self._stopping:
                await self.on_state(f"failed")
            raise
        finally:
            if self._reconnect_pending == token:
                self._reconnect_pending = None

    async def _reconnect_loop(self, token):
        delay = 2.0
        while not self._stopping and self._reconnect_pending == token:
            jittered = max(
                0.0,
                min(delay * (1.0 + random.uniform(-0.15, 0.15)), 60.0),
            )
            logger.info(f"MQTT reconnecting in {jittered:.1f}s")
            await asyncio.sleep(jittered)
            if self._stopping or self.client is not None:
                return
            await self.on_state(f"connecting")
            try:
                await self._connect_once()
                return
            except asyncio.CancelledError:
                raise
            except ValueError as exc:
                if str(exc) == f"MQTT_AUTH_REJECTED":
                    await self._teardown_failed_client()
                    await self.on_state(f"failed")
                    return
                logger.warning(
                    f"MQTT reconnect failed ({type(exc).__name__})",
                )
            except Exception as exc:
                logger.warning(
                    f"MQTT reconnect failed ({type(exc).__name__})",
                )
            await self._teardown_failed_client()
            delay = min(delay * 2.0, 60.0)

    async def _teardown_failed_client(self):
        if self.client is None:
            return
        failed = self.client
        self._last_mid = getattr(failed, f"_last_mid", self._last_mid)
        try:
            failed.disconnect()
        except Exception:
            pass
        rc = await asyncio.to_thread(failed.loop_stop)
        if (
            rc != mqtt.MQTT_ERR_SUCCESS
            and getattr(failed, f"_thread", None) is not None
        ):
            raise RuntimeError(f"MQTT_LOOP_STOP_FAILED")
        if self.client is failed:
            self.client = None

    def _on_message(self, client, userdata, msg):
        if not self._owns(client) or not self.connected:
            return
        epoch = self._epoch
        try:
            payload = msg.payload.decode("utf-8").strip()
            data = {}
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                text = payload
            else:
                if not isinstance(data, dict):
                    return
                text = data.get("text", "")
            if not isinstance(text, str) or not text:
                return
            sender = data.get("redirect_client_id")
            if not sender:
                fields = msg.topic.split("/")
                if len(fields) < 2 or not fields[1]:
                    logger.warning(f"MQTT message has no client ID")
                sender = fields[1] if len(fields) >= 2 else "unknown-client"
            sender = str(sender or "unknown-client")
        except (UnicodeError, ValueError, TypeError) as exc:
            logger.warning(f"MQTT invalid message ({type(exc).__name__})")
            return
        value = {
            "sender": sender,
            "text": text,
            "topic": msg.topic,
            "payload": payload,
            "event_id": uuid.uuid4().hex,
        }

        async def receive():
            if not self._owns(client, epoch) or not self.connected:
                return
            logger.debug(f"MQTT received message: text_chars={len(text)}")
            await self.on_event(value)

        self._schedule(receive, client, epoch)

    def prepare_local(self):
        """Validate required MQTT configuration without opening sockets."""
        for key in ("host", "subscribe_topic", "publish_topic"):
            if not self.config.get(key):
                logger.error(f"MQTT required setting missing: {key}")
                raise ValueError(f"MQTT {key} is required")

    async def _connect_once(self):
        self._auth_rejected = False
        self._ready.clear()
        transport = self.config.get(f"transport")
        if transport in {None, f"", f"mqtt"}:
            transport = f"tcp"
        clean_session = self.config.get(f"clean_session", True)
        self.client = mqtt.Client(
            client_id=self._client_id,
            protocol=mqtt.MQTTv311,
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            transport=transport,
            clean_session=clean_session,
            reconnect_on_failure=False,
        )
        c = self.client
        c.enable_logger()
        # Keep packet IDs progressing across replacement clients, including
        # durable broker sessions. Never alias a still-unknown old publish.
        c._last_mid = self._last_mid
        if self.config.get("username") and self.config.get("password"):
            c.username_pw_set(
                self.config[f"username"],
                self.config[f"password"],
            )
        if self.config.get("tls_enabled"):
            c.tls_set(
                ca_certs=self.config.get("tls_ca_certs"),
                certfile=self.config.get("tls_certfile"),
                keyfile=self.config.get("tls_keyfile"),
            )
        c.on_connect, c.on_disconnect, c.on_message = (
            self._on_connect,
            self._on_disconnect,
            self._on_message,
        )
        tls = bool(self.config.get(f"tls_enabled"))
        logger.info(
            f"MQTT connecting: transport={transport} "
            f"tls={tls} clean_session={clean_session}",
        )
        try:
            await asyncio.to_thread(
                c.connect,
                self.config["host"],
                self.config.get("port") or 1883,
                60,
            )
        except Exception as exc:
            logger.warning(
                f"MQTT transport connection failed ({type(exc).__name__})",
            )
            raise
        if c.loop_start() != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError("MQTT_LOOP_START_FAILED")
        connack_timeout = float(self.config.get(f"connack_timeout") or 15.0)
        await asyncio.wait_for(self._ready.wait(), timeout=connack_timeout)
        if getattr(self, f"_auth_rejected", False):
            raise ValueError(f"MQTT_AUTH_REJECTED")
        if not self._owns(c) or not self.connected:
            raise RuntimeError("MQTT_CONNECT_FAILED")

    async def start(self):
        self.prepare_local()
        self._loop = asyncio.get_running_loop()
        try:
            await self._connect_once()
        except asyncio.CancelledError:
            raise
        except ValueError as exc:
            if str(exc) == f"MQTT_AUTH_REJECTED":
                await self._teardown_failed_client()
                await self.on_state(f"failed")
                return
            raise
        except Exception as exc:
            if self._stopping:
                return
            logger.warning(
                f"MQTT initial connect failed ({type(exc).__name__}); "
                f"scheduling recovery",
            )
            await self._teardown_failed_client()
            await self.on_state(f"disconnected")
            token = (None, self._epoch)
            self._reconnect_pending = token
            task = asyncio.create_task(self._reconnect(*token))
            self._tasks.add(task)
            task.add_done_callback(self._done)

    async def publish_parts(self, sender, parts):
        if not sender:
            logger.warning(f"MQTT outbound route has no client ID")
        current = asyncio.current_task()
        self._publishes.add(current)
        published = []
        try:
            for part in parts:
                kind = part["type"]
                if kind in {"text", "refusal"}:
                    text = part.get("text") or part.get("refusal") or ""
                elif kind == "audio":
                    text = "[Audio]"
                elif kind in {"image", "video", "file"}:
                    value = (
                        part.get(kind + "_url") or part.get("file_id") or ""
                    )
                    text = f"[{kind.title()}] {value}"
                else:
                    continue
                if not self.connected or self._stopping:
                    raise MQTTDeliveryError(
                        "NOT_CONNECTED",
                        side_effect_possible=bool(published),
                    )
                info = self.client.publish(
                    self.config["publish_topic"].format(client_id=sender),
                    text,
                    qos=self.config.get("qos", 2),
                )
                if info.rc != mqtt.MQTT_ERR_SUCCESS:
                    logger.warning(f"MQTT publish rejected: rc={info.rc}")
                    raise MQTTDeliveryError(
                        "MQTT_PUBLISH_REJECTED",
                        side_effect_possible=bool(published),
                        retryable=not published,
                    )
                try:
                    await asyncio.to_thread(info.wait_for_publish, 3.0)
                    confirmed = info.is_published()
                except Exception as exc:
                    logger.warning(
                        f"MQTT publish confirmation failed "
                        f"({type(exc).__name__})",
                    )
                    raise MQTTDeliveryError(
                        "MQTT_CONFIRMATION_UNKNOWN",
                        side_effect_possible=True,
                    ) from exc
                if not confirmed:
                    logger.warning(f"MQTT publish confirmation timed out")
                    raise MQTTDeliveryError(
                        "MQTT_CONFIRMATION_UNKNOWN",
                        side_effect_possible=True,
                    )
                published.append(str(info.mid))
                qos = self.config.get(f"qos", 2)
                logger.debug(f"MQTT publish acknowledged: qos={qos}")
            return {"message_id": ",".join(published)}
        finally:
            self._publishes.discard(current)

    async def stop(self):
        self._stopping = True
        logger.debug(f"MQTT stopping")
        self._epoch += 1
        # Fence callbacks before awaiting any external shutdown.
        for task in tuple(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        if self._publishes:
            await asyncio.gather(
                *tuple(self._publishes),
                return_exceptions=True,
            )
        if self.client is not None:
            c = self.client
            c.disconnect()
            rc = await asyncio.to_thread(c.loop_stop)
            if (
                rc != mqtt.MQTT_ERR_SUCCESS
                and getattr(c, "_thread", None) is not None
            ):
                raise RuntimeError("MQTT_LOOP_STOP_FAILED")
            thread = getattr(c, "_thread", None)
            if thread is not None and thread.is_alive():
                raise RuntimeError("MQTT_LOOP_STILL_RUNNING")
            self.client = None
        self.connected = False
        logger.info(f"MQTT stopped")
