# -*- coding: utf-8 -*-
"""The in-process contract between timed input and routing."""

import asyncio
from dataclasses import dataclass, field, replace
from typing import Protocol


@dataclass(frozen=True)
class Frame:
    seq: int
    captured_ms: int
    display_id: int
    bounds: tuple[int, int, int, int]
    width: int
    height: int
    jpeg: bytes = field(repr=False)
    change: str = "unknown"


@dataclass(frozen=True)
class Patch:
    base_rev: int
    replace_from: int
    suffix: str


@dataclass(frozen=True)
class Speech:
    text: str = field(default="", repr=False)
    stable_end: int = 0
    source: str = "manual"
    rev: int = 0
    patch: Patch | None = field(default=None, repr=False)
    through_ms: int | None = None
    received_ms: int | None = None
    pending: bool = False
    speaking: bool = False
    error: str | None = None


@dataclass(frozen=True)
class Progress:
    task_version: int = 0
    executed: tuple = ()
    in_flight: tuple = ()
    active_app: str | None = None
    last_result: dict | None = None
    active_alias: str | None = None


@dataclass(frozen=True)
class Part:
    kind: str
    content: Speech | bytes = field(repr=False)


@dataclass(frozen=True)
class RouteInput:
    session_id: str
    tick: int
    period_ms: int
    due_ms: int
    submitted_ms: int
    speech: Speech
    previous: Frame | None
    current: Frame | None
    change: str
    capture_error: str | None
    progress: Progress

    def parts(self) -> tuple[Part, ...]:
        return (Part("context", self.speech),) + tuple(
            Part(kind, frame.jpeg)
            for kind, frame in (
                ("previous", self.previous),
                ("current", self.current),
            )
            if frame is not None
        )


class RouterIngress(Protocol):
    def submit(self, packet: RouteInput) -> None:
        """Accept one packet without blocking the scheduler."""


class LatestInput:
    """Wake one consumer and keep only the latest unconsumed packet."""

    def __init__(self):
        self._latest: RouteInput | None = None
        self._available = asyncio.Event()
        self.overwritten = 0

    def submit(self, packet: RouteInput) -> None:
        self.overwritten += self._latest is not None
        self._latest = packet
        self._available.set()

    def peek(self) -> RouteInput | None:
        return self._latest

    async def receive(self) -> RouteInput:
        await self._available.wait()
        self._available.clear()
        packet, self._latest = self._latest, None
        return packet


class Scheduler:
    def __init__(
        self,
        session_id: str,
        period_s: float,
        ingress: RouterIngress,
    ):
        self._session_id = session_id
        self._period_ms = round(period_s * 1000)
        self._ingress = ingress
        self._frames: dict[int, Frame] = {}
        self._last_tick = -1
        self._previous = None
        self._speech = Speech()
        self._packet: RouteInput | None = None

    def accept_frame(self, frame: Frame) -> None:
        if frame.seq > self._last_tick:
            self._frames[frame.seq] = frame

    def publish(
        self,
        tick: int,
        now_ms: int,
        speech: Speech,
        progress: Progress = Progress(),
    ) -> RouteInput | None:
        current = self._frames.pop(tick, None)
        self._frames = {
            seq: frame for seq, frame in self._frames.items() if seq > tick
        }
        previous = self._previous if self._last_tick == tick - 1 else None
        self._previous, self._last_tick = current, tick
        self._packet = RouteInput(
            session_id=self._session_id,
            tick=tick,
            period_ms=self._period_ms,
            due_ms=tick * self._period_ms,
            submitted_ms=now_ms,
            speech=speech,
            previous=previous,
            current=current,
            change=current.change if previous and current else "unknown",
            capture_error=None if current else "capture_timeout",
            progress=progress,
        )
        return self.submit(speech, progress) if tick else None

    def submit(self, speech: Speech, progress: Progress) -> RouteInput:
        """Use the last frame pair immediately at a speech boundary."""
        assert self._packet is not None
        old = self._speech
        patch = None
        if speech.text != old.text:
            prefix = 0
            for left, right in zip(old.text, speech.text):
                if left != right:
                    break
                prefix += 1
            patch = Patch(old.rev, prefix, speech.text[prefix:])
        self._speech = replace(
            speech,
            rev=old.rev + bool(patch or speech.stable_end != old.stable_end),
            patch=patch,
        )
        packet = replace(self._packet, speech=self._speech, progress=progress)
        if not speech.pending:
            self._ingress.submit(packet)
        return packet
