# -*- coding: utf-8 -*-
"""Manage plugin and system event subscriptions for existing conversations."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any
from contextlib import suppress
from dataclasses import dataclass

from ..config.utils import load_config
from ..plugins.events import EventSpec
from ..runtime.backends.session import session_harness
from ..runtime.session_input import MAX_NOTICE_BYTES
from ..utils.io_utils import run_sync_io
from . import outputs
from .chats.models import Address
from .chats.resolver import is_app_owned_chat
from .event_producers import Producers
from .sessions.delivery import workspace_accepts_input
from .subscription_store import (
    Binding,
    Delivery,
    SubscriptionSpec,
    SubscriptionStore,
    fingerprint,
)

logger = logging.getLogger(__name__)
_RECOVERY_INTERVAL = 5


@dataclass
class _Source:
    validator: Any
    description: str
    guard: Callable[[], None]
    contract: str
    mode: str
    parameters: Any = None
    watch: Callable | None = None
    validate: Callable[[dict], None] | None = None
    authorize: Callable[[Delivery], Awaitable[bool]] | None = None


def _check_refs(value):
    if isinstance(value, list):
        for child in value:
            _check_refs(child)
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("$ref", "$dynamicRef") and not str(child).startswith(
                "#",
            ):
                raise ValueError("Event schemas must be self-contained")
            _check_refs(child)


def _data(data, event_id):
    if (
        not isinstance(event_id, str)
        or not event_id.strip()
        or len(event_id) > 256
    ):
        raise ValueError("Expected an event ID of 1 to 256 characters")
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    try:
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("Expected JSON event data") from exc
    if len(raw.encode()) > MAX_NOTICE_BYTES:
        raise ValueError("Event data too large")
    return json.loads(raw)


def _eligible(chat):
    return (
        chat is not None and not chat.archived and not is_app_owned_chat(chat)
    )


def _validator(schema):
    from jsonschema import Draft202012Validator, SchemaError

    try:
        schema = json.loads(json.dumps(schema, allow_nan=False))
        _check_refs(schema)
        Draft202012Validator.check_schema(schema)
    except (SchemaError, TypeError) as exc:
        raise ValueError("Invalid event schema") from exc
    return Draft202012Validator(schema)


def _validate(validator, data):
    from referencing.exceptions import Unresolvable

    try:
        valid = validator.is_valid(data)
    except (Unresolvable, RecursionError) as exc:
        raise ValueError("Invalid event schema reference") from exc
    if not valid:
        raise ValueError("Event data does not match its declared schema")


class EventService:
    """Manage producers, subscriptions and session delivery."""

    def __init__(self, path):
        self.store = SubscriptionStore(path)
        self._manager = None
        self._sources = {}
        self.producers = Producers()
        self._locks = defaultdict(asyncio.Lock)
        self._retry = None
        self._wake = asyncio.Event()
        self._receipts = {}

    def start(self, manager):
        self._manager = manager
        if self.store.path.exists():
            self._schedule()

    def _schedule(self):
        self._wake.set()
        if self._manager and (not self._retry or self._retry.done()):
            self._retry = contextvars.Context().run(
                asyncio.create_task,
                self._recover(),
            )

    async def _recover(self):
        while self._manager:
            delay = _RECOVERY_INTERVAL
            try:
                self._wake.clear()
                pending = await self.flush()
                deadline, retired = await self.store.run(self.store.retire)
                # A reload may signal during either storage operation.
                if retired or self._wake.is_set():
                    continue
                if deadline is not None:
                    remaining = max(0, deadline - time.time())
                    delay = min(remaining, delay) if pending else remaining
                elif not pending:
                    break
            except Exception:
                logger.exception("Event recovery failed")
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=delay)

    async def close(self):
        if not self._manager:
            return
        self._manager = None
        if self._retry:
            self._retry.cancel()
            with suppress(asyncio.CancelledError):
                await self._retry
        await self.producers.release(lambda _: True)
        for workspace_id, lock in list(self._locks.items()):
            async with lock:
                await self._settle(workspace_id)
        for workspace, source, receipt in self._receipts.values():
            workspace.sessions.release_output(workspace, source, receipt)
        self._receipts.clear()
        self._locks.clear()

    def register(
        self,
        source: str,
        event: EventSpec,
        guard=lambda: None,
        watch=None,
        validate=None,
        authorize=None,
    ):
        """Bind an event to its producer and lifecycle hooks."""
        topic, schema = event.name, event.schema
        parameters_schema = event.parameters_schema
        spec = SubscriptionSpec(source=source, topic=topic, mode=event.mode)
        if spec.mode is None:
            raise ValueError("Expected an event delivery mode")
        key = (source, topic)
        if key in self._sources:
            raise ValueError("Duplicate event source")
        if parameters_schema is not None and not watch:
            raise ValueError("Producer parameters require a watch function")
        validator = _validator(schema)
        parameters = (
            _validator(parameters_schema)
            if parameters_schema is not None
            else None
        )
        entry = _Source(
            validator,
            event.description,
            guard,
            fingerprint([schema, parameters_schema] if watch else schema),
            spec.mode,
            parameters,
            watch,
            validate,
            authorize,
        )
        self._sources[key] = entry
        if self.store.path.exists():
            self._schedule()

        def unregister():
            if self._sources.get(key) is entry:
                del self._sources[key]

        return unregister

    def sources(self):
        return [
            {
                "source": name,
                "topic": topic,
                "description": entry.description,
                "schema": entry.validator.schema,
                "mode": entry.mode,
                **(
                    {"parameters_schema": entry.parameters.schema}
                    if entry.parameters
                    else {}
                ),
            }
            for (name, topic), entry in self._sources.items()
        ]

    async def subscribe(
        self,
        workspace,
        chat,
        spec: SubscriptionSpec,
        previous=None,
    ):
        if (
            not _eligible(chat)
            or chat.channel != "console"
            or chat.source != "chat"
            or await session_harness(workspace, chat.id) != "qwenpaw"
        ):
            raise ValueError("A native Console conversation is required")
        key = (spec.source, spec.topic)
        entry = self._sources.get(key)
        if not entry:
            raise ValueError("Unknown event source")
        entry.guard()
        if entry.parameters:
            _validate(entry.parameters, spec.parameters)
            if entry.validate:
                entry.validate(spec.parameters)
        elif spec.parameters:
            raise ValueError("This source accepts no parameters")
        if spec.target == "session" and spec.mode is None:
            spec = SubscriptionSpec(
                **spec.model_dump(exclude={"mode"}),
                mode=entry.mode,
            )
        binding = Binding(
            created=time.time(),
            address=Address.of(workspace, chat),
            spec=spec,
            contract=entry.contract,
        )
        rule = await self.store.run(self.store.add, binding, previous)
        if entry.watch and not previous:
            try:
                await self._refresh(workspace)
            except Exception:
                if rule["id"] == binding.id:
                    await self.store.run(
                        self.store.remove,
                        binding.address,
                        binding.id,
                    )
                raise
        if previous or spec.expires_at is not None:
            self._schedule()
        return rule

    async def update(self, workspace, chat, subscription_id, changes):
        """Edit delivery and lifetime without restarting the producer."""
        if not subscription_id or not changes:
            raise ValueError("Provide a subscription ID and changes")
        if changes.keys() & {"source", "topic", "parameters"}:
            raise ValueError("Subscribe separately to change the stream")
        bindings = await self.store.run(
            self.store.bindings,
            Address.of(workspace, chat),
        )
        for binding, _, _ in bindings:
            if binding.id == subscription_id:
                break
        else:
            raise ValueError("Subscription not found in this chat")
        fields = binding.spec.model_dump()
        if changes.get("target") == "inbox":
            fields["mode"] = None
        fields.update(changes)
        spec = SubscriptionSpec(**fields)
        return await self.subscribe(
            workspace,
            chat,
            spec,
            previous=binding,
        )

    async def list_subscriptions(self, workspace, chat):
        bindings = await self.store.run(
            self.store.bindings,
            Address.of(workspace, chat),
        )
        rules = []
        now = time.time()
        for binding, reserved, failed in bindings:
            spec = binding.spec
            status = "active"
            if spec.expired(now):
                status = "expired"
            elif not self.source_for(binding):
                status = "unavailable"
            elif failed:
                status = "failed"
            elif reserved:
                status = "pending"
            rules.append(binding.public(status))
        return rules

    async def unsubscribe(self, workspace, chat, subscription_id):
        removed = await self.store.run(
            self.store.remove,
            Address.of(workspace, chat),
            subscription_id,
        )
        if removed:
            await self._refresh(workspace)
        return removed

    def current(self, workspace):
        if not self._manager:
            return False
        agents = getattr(self._manager, "agents", None)
        return (
            not isinstance(agents, dict)
            or agents.get(workspace.agent_id) is workspace
        )

    def source_for(self, binding):
        entry = self._sources.get((binding.spec.source, binding.spec.topic))
        return entry if entry and entry.contract == binding.contract else None

    @staticmethod
    def accepts(workspace, chat, address):
        return (
            _eligible(chat)
            and chat.source == "chat"
            and Address.of(workspace, chat) == address
        )

    def workspace_ready(self):
        if self.store.path.exists():
            self._schedule()

    async def chats_changed(self, workspace_id, deleted):
        if self.store.path.exists():
            if deleted:
                await self.store.run(
                    self.store.remove_chats,
                    workspace_id,
                    set(deleted),
                )
            self._schedule()

    async def release_workspace(self, workspace):
        await self.producers.release(lambda p: p.workspace is workspace)

    async def agent_deleted(self, workspace_id):
        """Revoke durable grants before a replacement can use the same name."""
        if not self.store.path.exists():
            return
        await self.store.run(self.store.remove_agent, workspace_id)
        for owner, sender, receipt in self._receipts.values():
            if owner.agent_id == workspace_id:
                owner.sessions.release_output(owner, sender, receipt)
        self._schedule()

    async def release_source(self, guard):
        await self.producers.release(lambda p: p.entry.guard is guard)

    async def _refresh(self, workspace=None):
        sources = [key for key, entry in self._sources.items() if entry.watch]
        if not sources or not self._manager:
            return False
        if workspace is not None:
            await self.producers.reconcile(self, workspace, sources)
            return False
        ids = await self.store.run(self.store.watch_workspaces, sources)
        ids.update(self.producers.workspaces())
        if not ids:
            return False
        profiles = (await run_sync_io(load_config)).agents.profiles

        async def restore(key):
            profile = profiles.get(key)
            if not profile or not profile.enabled:
                await self.producers.release(
                    lambda p: p.workspace.agent_id == key,
                )
                return False
            try:
                owner = await self._manager.get_agent(key)
                await self.producers.reconcile(self, owner, sources)
            except Exception:
                logger.exception("Could not restore producers for %s", key)
                return True
            return False

        return any(await asyncio.gather(*(restore(key) for key in ids)))

    async def publish_from_watch(self, key, entry, data, event_id):
        workspace_id, source, topic, producer = key
        return await self._emit(
            workspace_id,
            source,
            topic,
            event_id,
            data,
            entry,
            producer=producer,
        )

    async def publish_system(
        self,
        workspace_id,
        name,
        topic,
        data,
        event_id,
        route=None,
        path=(),
    ):
        source = "system:" + name
        entry = self._sources.get((source, topic))
        if not entry or not self._manager or not self.store.path.exists():
            return None
        return await self._emit(
            workspace_id,
            source,
            topic,
            event_id,
            data,
            entry,
            route,
            path,
        )

    async def publish(
        self,
        plugin_id,
        topic,
        data,
        event_id,
        workspace_id,
        guard,
        path=(),
    ):
        source = "plugin:" + plugin_id
        entry = self._sources.get((source, topic))
        if not entry or entry.guard is not guard:
            raise ValueError("Unknown event source")
        profile = (await run_sync_io(load_config)).agents.profiles.get(
            workspace_id,
        )
        if not profile or not profile.enabled:
            raise ValueError("Unknown or disabled workspace")
        return await self._emit(
            workspace_id,
            source,
            topic,
            event_id,
            data,
            entry,
            path=path,
            producer=fingerprint({}) if entry.watch else None,
        )

    async def _emit(
        self,
        workspace_id,
        source,
        topic,
        event_id,
        data,
        entry,
        route=None,
        path=(),
        producer=None,
    ):
        if not self._manager:
            raise ValueError("Event service is unavailable")
        data = _data(data, event_id)
        if self._sources.get((source, topic)) is not entry:
            raise ValueError("Unknown event source")
        entry.guard()
        _validate(entry.validator, data)
        result = await self.store.run(
            self.store.publish,
            workspace_id,
            source,
            topic,
            event_id,
            data,
            entry.contract,
            route,
            path,
            producer,
        )
        if result["matched"]:
            # Admission must not inherit the publisher's execution identity.
            admission = contextvars.Context().run(
                asyncio.create_task,
                self._flush_workspace(workspace_id),
            )
            try:
                await asyncio.shield(admission)
            finally:
                self._schedule()
        return result

    def _input_settled(self, receipt):
        if receipt.reason not in ("workspace_released", "producer_released"):
            self._schedule()

    async def _settle(self, workspace_id):
        for key, (workspace, _, receipt) in list(self._receipts.items()):
            if (
                workspace.agent_id != workspace_id
                or receipt.awaiting_execution
            ):
                continue
            if receipt.reason not in (
                "producer_released",
                "workspace_released",
            ):
                await self.store.run(
                    self.store.finish,
                    key,
                    receipt.status,
                )
            del self._receipts[key]

    async def flush(self):
        """Recover outstanding deliveries in parallel across workspaces."""
        ids = await self.store.run(self.store.workspaces)
        ids.update(owner.agent_id for owner, _, _ in self._receipts.values())
        pending = await asyncio.gather(
            self._refresh(),
            *(self._flush_workspace(key) for key in ids),
        )
        return any(pending)

    async def _flush_workspace(self, workspace_id):
        async with self._locks[workspace_id]:
            await self._settle(workspace_id)
            admitted = {
                key
                for key, (owner, _, _) in self._receipts.items()
                if owner.agent_id == workspace_id
            }
            retained, waiting = await self.store.run(
                self.store.pending,
                workspace_id,
                admitted,
            )
            for key in self._receipts.keys() & (admitted - retained):
                workspace, source, receipt = self._receipts.pop(key)
                workspace.sessions.release_output(workspace, source, receipt)
            if not waiting:
                return bool(retained)
            profile = (await run_sync_io(load_config)).agents.profiles.get(
                workspace_id,
            )
            if not profile or not profile.enabled:
                return True
            for delivery in waiting:
                if not self._manager:
                    break
                try:
                    await self._deliver(delivery)
                except Exception:
                    logger.exception("Could not deliver event %s", delivery.id)
        return True

    async def _deliver(self, delivery):
        binding = delivery.binding
        spec = binding.spec
        address = binding.address
        workspace = await self._manager.get_agent(address.workspace)
        if not await workspace_accepts_input(workspace):
            return

        async def granted(chat):
            # The pending row owns the fact and its destination. Only live
            # resources (the chat and any delegated result) need rechecking.
            if (
                not self.current(workspace)
                or delivery.expired()
                or not self.accepts(workspace, chat, address)
            ):
                return False
            if authorize:
                return await authorize(delivery)
            return not delivery.task_id

        entry = self.source_for(binding)
        authorize = entry.authorize if entry else None
        chat = await workspace.chat_manager.get_chat(address.chat)
        if not await granted(chat):
            if self.current(workspace):
                await self.store.run(self.store.reject, delivery)
            return
        source, notice = delivery.reference()

        async def deliver_answer():
            await outputs.notify_chat(
                workspace,
                chat,
                delivery.answer,
                "event",
                delivery.id,
            )
            await self.store.run(self.store.finish, delivery.id)

        async def completed(text):
            # Save the authorized answer before writing Inbox. Recovery may
            # replay that write, never the tools that produced it.
            delivery.answer = text
            saved = await self.store.run(self.store.save_answer, delivery)
            if saved:
                await deliver_answer()

        if delivery.answer:
            await deliver_answer()
            return
        if spec.target == "inbox":
            await outputs.notify_chat(
                workspace,
                chat,
                f"{spec.source} · {spec.topic}",
                "match",
                delivery.id,
            )
            await self.store.run(self.store.finish, delivery.id)
            return
        # Keep accepted notices pending while an external Harness owns the chat.
        if await session_harness(workspace, chat.id) != "qwenpaw":
            return
        if spec.mode == "follow_up":
            # A started turn may already have used tools before a crash.
            if delivery.claimed:
                await self.store.run(self.store.finish, delivery.id, "failed")
                return
            receipt = await outputs.trigger(
                workspace,
                chat,
                delivery,
                granted,
                lambda: self.store.run(
                    self.store.claim_effect,
                    delivery.id,
                ),
                completed,
                self._input_settled,
            )
        else:
            receipt = await outputs.deliver_reference(
                workspace,
                chat.id,
                source,
                notice,
                granted,
                self._input_settled,
            )
        if receipt.disposition == "rejected":
            if receipt.reason in (
                "input_too_large",
                "unknown_session",
                "unsupported_backend",
            ):
                await self.store.run(
                    self.store.finish,
                    delivery.id,
                    "failed",
                )
            return
        self._receipts[delivery.id] = workspace, source, receipt
