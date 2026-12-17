# -*- coding: utf-8 -*-
"""Process-wide limits on live native inputs, independent of transport slots."""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, fields, is_dataclass
from time import monotonic_ns

from pydantic import BaseModel

from ..sessions.runtime import InputCharge

MAX_WAITING = 20
MAX_INPUT_BYTES = 8 * 1024 * 1024


def input_size(value):
    """Estimate retained input without encoding media or copying model dumps.

    Count shared content once per input. Include Python string storage (also
    for base64) and the fields of SDK wrappers, excluding private runtime state.
    A file reference charges its locator, not the file on disk.
    """
    size = 0
    seen = set()
    stack = [value]
    while stack:
        item = stack.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        size += sys.getsizeof(item)
        if size > MAX_INPUT_BYTES:
            break
        if isinstance(item, BaseModel):
            stack.extend((vars(item), item.model_extra))
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (tuple, list, set, frozenset)):
            stack.extend(item)
        elif is_dataclass(item) and not isinstance(item, type):
            stack.extend(getattr(item, f.name) for f in fields(item))
    return size


class InputBudget:
    """Charge before scheduling, including callbacks arriving from SDK threads."""

    def __init__(self, limit, max_bytes):
        self.limit = limit
        self.max_bytes = max_bytes
        self.count = self.used = 0
        self._lock = threading.Lock()

    def reserve(self, size):
        with self._lock:
            if self.count >= self.limit or self.used + size > self.max_bytes:
                return None
            self.count += 1
            self.used += size
        return InputCharge(size, self.release)

    def release(self, size):
        with self._lock:
            self.count -= 1
            self.used -= size


# Bound transport bursts separately from accepted work. A full backlog must
# leave room to process an incoming cancellation and return its response.
ingress = InputBudget(960, 64 * 1024 * 1024)
controls = InputBudget(128, 2 * 1024 * 1024)
admitted = InputBudget(2048, 64 * 1024 * 1024)


def reserve_channel_input(payload, waiting):
    """Apply native limits before accepting a new unit of work."""
    size = input_size(payload)
    if size > MAX_INPUT_BYTES:
        return None, "input_too_large"
    if (
        len(waiting) >= MAX_WAITING
        or size + sum(charge.size for charge in waiting) > MAX_INPUT_BYTES
    ):
        return None, "inbox_full"
    charge = admitted.reserve(size)
    if charge is None:
        return None, "capacity"
    batch = _current_batch.get()
    if batch and batch.owner is asyncio.current_task():
        charge.release_slot, batch.release_slot = batch.release_slot, None
    return charge, None


@dataclass
class _IncomingBatch:
    """One consumer owns the slot until admission or the end of its callback."""

    owner: asyncio.Task | None
    received_at: int | None
    release_slot: Callable[[], None] | None


_current_batch: ContextVar[_IncomingBatch | None] = ContextVar(
    "channel_ingress_batch",
    default=None,
)


def ingress_time():
    batch = _current_batch.get()
    if batch and batch.owner is asyncio.current_task():
        return batch.received_at
    return None


@contextmanager
def receiving_batch(received_at, release_slot):
    # Driver callbacks can spawn tasks. Only the receiving task may transfer
    # this batch, and its children must not keep the queue or its owner alive.
    batch = _IncomingBatch(asyncio.current_task(), received_at, release_slot)
    token = _current_batch.set(batch)
    try:
        yield
    finally:
        _current_batch.reset(token)
        batch.owner = None
        if batch.release_slot:
            batch.release_slot()
            batch.release_slot = None


@dataclass
class IngressItem:
    """Transport ownership from the producer callback until batch completion."""

    payload: object
    charge: InputCharge
    received_at: int = field(default_factory=monotonic_ns)

    @classmethod
    def reserve(cls, payload, control):
        size = input_size(payload)
        if size > MAX_INPUT_BYTES:
            raise ValueError("INPUT_TOO_LARGE")
        charge = (controls if control else ingress).reserve(size)
        if not charge:
            raise OverflowError("QUEUE_FULL")
        return cls(payload, charge)
