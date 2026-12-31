# -*- coding: utf-8 -*-
"""Own fresh AgentScope transports only for isolated model requests."""

import asyncio
import inspect
import logging
from contextlib import AsyncExitStack
from contextvars import ContextVar
from functools import wraps

from ...utils.io_utils import run_sync_io

logger = logging.getLogger(__name__)
_pending_stream_cleanup_tasks: set[asyncio.Future] = set()


def track_stream_cleanup(task: asyncio.Future, description: str) -> None:
    """Retain deferred cleanup work and report eventual failures."""
    _pending_stream_cleanup_tasks.add(task)

    def on_done(completed):
        _pending_stream_cleanup_tasks.discard(completed)
        if not completed.cancelled() and (exc := completed.exception()):
            logger.warning(f"Deferred {description} failed: {exc}")

    task.add_done_callback(on_done)


def request_scoped(factory):
    """Declare that this factory returns a fresh model with its own client."""
    factory.request_scoped = True
    return factory


def track_response(call):
    """Register provider streams before AgentScope wraps them for iteration."""

    @wraps(call)
    async def invoke(self, *args, **kwargs):
        response = await call(self, *args, **kwargs)
        streams = getattr(self, "request_streams", None)
        if streams is not None and hasattr(response, "aclose"):
            streams.append(response)
        return response

    return invoke


class ModelLease:
    """Release a request's streams and clients after any deferred cleanup."""

    def __init__(self):
        self.streams = []
        self.clients = []
        self.cleanup_groups = []

    def create(self, provider, model_id):
        factory = provider.get_chat_model_instance
        if getattr(provider, "owns_request_transport", False):
            # Plugin providers own their invocation and transport lifetime.
            return factory(model_id)
        if not getattr(inspect.unwrap(factory), "request_scoped", False):
            raise ValueError(
                "This configured provider factory has no supported "
                "request ownership adapter",
            )
        model = factory(model_id)
        client = model.client
        if not any(client is item for item in self.clients):
            self.clients.append(client)
        # A provider may copy its model to select a per-request endpoint.
        # Copies share the stream list and retain their own bound methods.
        model.request_streams = self.streams
        return model

    async def close(self):
        while pending := {
            task
            for group in self.cleanup_groups
            for task in group
            if not task.done()
        }:
            await asyncio.wait(pending)
        # Close streams before clients. A failed close must not skip another
        # transport, and SDK scope retries should revisit only failed closes.
        async with AsyncExitStack() as cleanup:
            for client in self.clients:
                cleanup.push_async_callback(self._close_client, client)
            for stream in self.streams:
                cleanup.push_async_callback(self._close_stream, stream)

    async def _close_stream(self, stream):
        await stream.aclose()
        self.streams.remove(stream)

    async def _close_client(self, client):
        try:
            aio = getattr(client, "aio", None)
            if aio is not None and callable(getattr(aio, "aclose", None)):
                await aio.aclose()
        finally:
            closer = getattr(client, "aclose", None) or getattr(
                client,
                "close",
                None,
            )
            if closer is None:
                raise ValueError(
                    "The configured model client cannot be closed",
                )
            if inspect.iscoroutinefunction(closer):
                await closer()
            else:
                result = await run_sync_io(closer)
                if inspect.isawaitable(result):
                    await result
        self.clients.remove(client)


current_model_lease: ContextVar[ModelLease | None] = ContextVar(
    "current_model_lease",
    default=None,
)
