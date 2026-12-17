# -*- coding: utf-8 -*-
"""In-memory write buffer with async producer-consumer for token usage.
"""

import asyncio
import copy
import logging
from pathlib import Path
from typing import NamedTuple, Optional

from .storage import load_data, save_data_sync

logger = logging.getLogger(__name__)

_DEFAULT_FLUSH_INTERVAL = 10  # seconds


class _UsageEvent(NamedTuple):
    """Immutable record placed on the queue by the producer."""

    provider_id: str
    model_name: str
    prompt_tokens: int
    completion_tokens: int
    date_str: str  # YYYY-MM-DD, pre-computed by producer
    now_iso: str  # ISO-8601 timestamp, pre-computed by producer
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_eligible_input_tokens: int = 0
    cache_observed: bool = False
    agent_id: str = ""


class TokenUsageBuffer:
    """Async producer-consumer buffer that periodically flushes to disk."""

    def __init__(
        self,
        path: Path,
        flush_interval: int = _DEFAULT_FLUSH_INTERVAL,
    ) -> None:
        self._path = path
        self._flush_interval = flush_interval

        # Format: { date: { colon key or unit-separator triple: {...} } }
        self._disk_cache: dict = {}
        self._cache_loaded = False
        self._seed_lock = asyncio.Lock()

        self._dirty: bool = False
        self._queue: asyncio.Queue = asyncio.Queue()
        self._consumer_task: Optional[asyncio.Task] = None
        self._flush_task: Optional[asyncio.Task] = None
        self._stop_requested = asyncio.Event()

    def start(self) -> None:
        """Start consumer and flush tasks (call once from async context)."""
        if self._consumer_task is not None:
            return
        self._stop_requested.clear()
        self._consumer_task = asyncio.create_task(
            self._consumer_loop(),
            name="token-usage-consumer",
        )
        self._flush_task = asyncio.create_task(
            self._flush_loop(),
            name="token-usage-flush",
        )

    async def stop(self) -> None:
        """Drain queue, stop tasks, perform final flush."""
        self._stop_requested.set()

        # A running disk write must finish before the final snapshot.
        if self._flush_task is not None:
            await asyncio.shield(self._flush_task)
            self._flush_task = None

        # Take ownership of the queue even if the consumer is waiting to
        # retry its initial read. Joining it in that state can hang shutdown.
        if self._consumer_task is not None:
            self._consumer_task.cancel()
            try:
                await self._consumer_task
            except asyncio.CancelledError:
                pass
            self._consumer_task = None

        if not self._queue.empty():
            # A failed read leaves every pending event in the queue for a
            # later stop or restart, and the existing file stays untouched.
            await self._seed_cache()
            while not self._queue.empty():
                self._consume_event(self._queue.get_nowait())

        # Final flush to disk.
        await self._flush_once(force=True)

    def enqueue(self, event: _UsageEvent) -> None:
        """Put an event on the queue. Synchronous — no ``await`` required."""
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning(
                "token_usage: queue full, dropping event for %s:%s",
                event.provider_id,
                event.model_name,
            )

    async def get_merged_data(self) -> dict:
        """Return a consistent view of all known token usage.

        Combines ``_disk_cache`` (fully processed events) with a snapshot
        of events currently sitting in the queue (not yet consumed).
        If the initial disk read fails, expose pending events and leave
        history loading retryable.
        """
        if not self._cache_loaded:
            await self._try_seed_cache()

        # Deep-copy the cache so the caller can freely iterate it while
        # the consumer continues mutating the original.
        result = copy.deepcopy(self._disk_cache)

        # Peek at pending queue items and fold them in.
        # pylint: disable=protected-access
        pending = list(self._queue._queue)  # type: ignore[attr-defined]
        for ev in pending:
            _apply_event(result, ev)

        return result

    async def _consumer_loop(self) -> None:
        """Drain events from the queue one by one, updating ``_disk_cache``."""
        while not await self._try_seed_cache():
            await asyncio.sleep(self._flush_interval)
        while True:
            self._consume_event(await self._queue.get())

    def _consume_event(self, event: _UsageEvent) -> None:
        try:
            _apply_event(self._disk_cache, event)
            self._dirty = True
        finally:
            self._queue.task_done()

    async def _flush_once(self, force: bool = False) -> None:
        """Write ``_disk_cache`` to disk if dirty."""
        if not self._cache_loaded:
            # The cache was never seeded, so no event can have reached
            # ``_disk_cache`` and it still holds the initial empty dict.
            # Writing it out would replace the stored history with ``{}``.
            return
        if not self._dirty and not force:
            return
        self._dirty = False

        snapshot = copy.deepcopy(self._disk_cache)
        ok = await asyncio.to_thread(save_data_sync, self._path, snapshot)
        if not ok:
            # Keep dirty so a later periodic flush retries the write.
            self._dirty = True
            return
        logger.debug("token_usage: flushed cache to disk")

    async def _flush_loop(self) -> None:
        """Periodically flush the cache to disk."""
        while not self._stop_requested.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_requested.wait(),
                    timeout=self._flush_interval,
                )
                return
            except asyncio.TimeoutError:
                pass
            try:
                await self._flush_once()
            except Exception:
                logger.exception("token_usage: error during periodic flush")

    async def _try_seed_cache(self) -> bool:
        try:
            await self._seed_cache()
        except OSError as exc:
            logger.warning("token_usage: history read failed: %s", exc)
            return False
        return True

    async def _seed_cache(self) -> None:
        """Load existing data from disk into ``_disk_cache`` (once)."""
        async with self._seed_lock:
            if self._cache_loaded:
                return
            self._disk_cache = await load_data(self._path)
            self._cache_loaded = True
            logger.debug("token_usage: cache seeded from disk")


def _apply_event(cache: dict, ev: _UsageEvent) -> None:
    """Accumulate a single usage event into *cache* in-place.

    Cache format: { "2026-04-23": { key: {...} } }.
    New events always use unit-separator keys
    (agent_id\\x1fprovider_id\\x1fmodel_name), including empty agent_id
    (\\x1fprovider\\x1fmodel), so they do not merge into legacy
    provider:model rows. Old colon keys are left as-is (no migration).
    """
    composite_key = "\x1f".join(
        (ev.agent_id or "", ev.provider_id, ev.model_name),
    )
    day_bucket = cache.setdefault(ev.date_str, {})
    entry = day_bucket.setdefault(
        composite_key,
        {
            "provider_id": ev.provider_id,
            "model_name": ev.model_name,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cache_eligible_input_tokens": 0,
            "cache_observed_calls": 0,
            "call_count": 0,
            "agent_id": ev.agent_id,
        },
    )
    entry["prompt_tokens"] += ev.prompt_tokens
    entry["completion_tokens"] += ev.completion_tokens
    entry["cache_read_tokens"] = entry.get("cache_read_tokens", 0)
    entry["cache_read_tokens"] += ev.cache_read_tokens
    entry["cache_write_tokens"] = entry.get("cache_write_tokens", 0)
    entry["cache_write_tokens"] += ev.cache_write_tokens
    entry["cache_eligible_input_tokens"] = entry.get(
        "cache_eligible_input_tokens",
        0,
    )
    entry["cache_eligible_input_tokens"] += ev.cache_eligible_input_tokens
    entry["cache_observed_calls"] = entry.get("cache_observed_calls", 0)
    entry["cache_observed_calls"] += int(ev.cache_observed)
    entry["call_count"] += 1


__all__ = ["TokenUsageBuffer", "_UsageEvent"]
