# -*- coding: utf-8 -*-
"""Short-lived observations from one granted window and task version."""

import asyncio
from collections import deque
from time import monotonic

KEEP_SECONDS = 4


class WindowFrames:
    def __init__(self):
        self._scope = None
        self._samples = deque(maxlen=28)
        self._last_read = 0.0
        self.changed = asyncio.Event()

    def append(self, scope, at, jpeg):
        if scope != self._scope:
            self._scope = scope
            self._samples.clear()
        self._last_read = at
        self._samples.append((at, jpeg))
        while self._samples[0][0] < at - KEEP_SECONDS:
            self._samples.popleft()
        self.changed.set()

    def fresh(self, scope):
        return scope == self._scope and monotonic() - self._last_read < 0.55

    def after(self, scope, at):
        if scope == self._scope:
            at = max(at, monotonic() - KEEP_SECONDS)
            return [(time, jpeg) for time, jpeg in self._samples if time > at]
        return []

    def around(self, scope, at):
        if scope != self._scope:
            return []
        before = next(
            (s for s in reversed(self._samples) if 0 <= at - s[0] <= 0.5),
            None,
        )
        after = next((s for s in self._samples if 0 < s[0] - at <= 0.5), None)
        if before and after and before[1] == after[1]:
            after = None
        return [
            (round((sample[0] - at) * 1000), sample[1])
            for sample in (before, after)
            if sample is not None
        ]
