# -*- coding: utf-8 -*-
"""Share each demand-driven event producer among identical workspace requests."""

import asyncio
import contextvars
import logging
import time
from collections import defaultdict
from dataclasses import dataclass

from .subscription_store import fingerprint

logger = logging.getLogger(__name__)


@dataclass
class _Producer:
    workspace: object
    entry: object
    close: object = None
    publishing: int = 0
    recheck: bool = False


class Producers:
    """Own exact registrations, including those from a retiring workspace."""

    def __init__(self):
        self._active = {}
        self._locks = defaultdict(asyncio.Lock)

    def workspaces(self):
        return {key[0] for key in self._active}

    async def release(self, matches):
        for key, producer in list(self._active.items()):
            if matches(producer) and self._active.get(key) is producer:
                await self._stop(key)

    async def _stop(self, key):
        # Invalidate the publishing capability before awaiting cancellation.
        producer = self._active.pop(key)
        try:
            await producer.close()
        except Exception:
            logger.exception("Failed to stop producer %s", key[:3])

    async def reconcile(self, service, workspace, sources):
        # Serialize the snapshot with replacement. An older read must never
        # remove a newly acknowledged timer from the same workspace.
        workspace_id = workspace.agent_id
        async with self._locks[workspace_id]:
            bindings = await service.store.run(
                service.store.producers,
                workspace_id,
                sources,
            )
            wanted = {}
            for binding in bindings:
                spec = binding.spec
                key = (
                    workspace_id,
                    spec.source,
                    spec.topic,
                    fingerprint(spec.parameters),
                )
                if key in wanted or not service.source_for(binding):
                    continue
                chat = await workspace.chat_manager.get_chat(
                    binding.address.chat,
                )
                if service.accepts(workspace, chat, binding.address):
                    wanted[key] = binding

            if not service.current(workspace):
                return
            for key, producer in list(self._active.items()):
                if (
                    key[0] == workspace_id
                    and (
                        producer.workspace is not workspace
                        or key not in wanted
                        or service.source_for(wanted[key])
                        is not producer.entry
                    )
                    and self._active.get(key) is producer
                ):
                    if producer.publishing and producer.workspace is workspace:
                        # Let a final publish return its receipt before
                        # cancelling the task that produced it.
                        producer.recheck = True
                    else:
                        await self._stop(key)
            for key, binding in wanted.items():
                entry = service.source_for(binding)
                if (
                    not entry
                    or not entry.watch
                    or key in self._active
                    or binding.spec.expired(time.time())
                    or not service.current(workspace)
                ):
                    continue
                entry.guard()
                self._start(
                    service,
                    workspace,
                    key,
                    entry,
                    binding.spec.parameters,
                )

    def _start(self, service, workspace, key, entry, parameters):
        producer = _Producer(workspace, entry)

        async def emit(data, event_id):
            if self._active.get(key) is not producer or not service.current(
                workspace,
            ):
                raise ValueError("Expired event producer")
            producer.publishing += 1
            try:
                return await service.publish_from_watch(
                    key,
                    entry,
                    data,
                    event_id,
                )
            finally:
                producer.publishing -= 1
                if producer.recheck and not producer.publishing:
                    producer.recheck = False
                    service.workspace_ready()

        producer.close = contextvars.Context().run(
            entry.watch,
            workspace,
            parameters,
            emit,
        )
        self._active[key] = producer
