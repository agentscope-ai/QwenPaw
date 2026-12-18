# -*- coding: utf-8 -*-
"""In-process registry of background tasks that own an asyncio task.

The persistent store in :mod:`qwenpaw.app.task_store` is the source of
truth for state; this registry only remembers which ``asyncio.Task`` is
running inside this process so cancellation can reach it. Entries are
registered when a task starts and removed when its runner exits, so a
task_id present here is guaranteed to have a live runner.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Optional


@dataclass
class RunningTask:
    """One background task owned by this process."""

    task_id: str
    asyncio_task: Optional[asyncio.Task[Any]] = None
    caller_session_id: Optional[str] = None
    target_session_id: Optional[str] = None
    target_chat_id: Optional[str] = None
    target_agent_id: Optional[str] = None
    parent_task_id: Optional[str] = None
    cancel_reason: Optional[str] = None


_REGISTRY: dict[str, RunningTask] = {}


def register(entry: RunningTask) -> None:
    _REGISTRY[entry.task_id] = entry


def unregister(task_id: str) -> None:
    _REGISTRY.pop(task_id, None)


def get(task_id: str) -> Optional[RunningTask]:
    return _REGISTRY.get(task_id)


def snapshot() -> dict[str, RunningTask]:
    """Return a shallow copy so callers can iterate while tasks finish."""
    return dict(_REGISTRY)


def clear() -> None:
    """Drop every entry; used on shutdown and by tests."""
    _REGISTRY.clear()
