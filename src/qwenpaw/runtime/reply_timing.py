# -*- coding: utf-8 -*-
"""Server-side latency measurement for one agent reply.

The timer watches the AgentScope event stream that the runtime executor
already consumes, so it needs no extra instrumentation in the agent and it
never depends on the clock of a client.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from agentscope.event import EventType

# A turn can run a hundred iterations. The counters always cover the full
# turn; only the per-step list, which is persisted with it, is bounded.
MAX_TIMED_STEPS = 100


class ReplyTimer:
    """Measure one reply, its model calls, and its tool executions.

    A model call spans ``MODEL_CALL_START`` to ``MODEL_CALL_END``. For a
    streaming model the end event follows the last chunk, so the whole stream
    is counted. A tool spans ``TOOL_RESULT_START`` to ``TOOL_RESULT_END``.
    ``TOOL_CALL_START`` is not the start of a tool run: it fires while the
    model still streams the arguments, and that time belongs to the model.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._started_at = clock()
        self._finished_at: float | None = None
        self._steps: list[dict[str, Any]] = []
        self._model_calls = 0
        self._tool_calls = 0
        self._open_model: tuple[float, dict[str, Any]] | None = None
        self._open_tools: dict[str, tuple[float, dict[str, Any]]] = {}

    def observe(self, event: Any) -> None:
        """Account for one AgentScope event."""
        event_type = getattr(event, "type", None)
        if event_type == EventType.MODEL_CALL_START:
            # A retry can start a new call without an end event for the
            # failed one. The failed attempt still cost the user time.
            self._close_model()
            self._model_calls += 1
            self._open_model = self._open_step(
                "model",
                getattr(event, "model_name", ""),
            )
        elif event_type == EventType.MODEL_CALL_END:
            self._close_model()
        elif event_type == EventType.TOOL_RESULT_START:
            call_id = str(event.tool_call_id)
            if call_id not in self._open_tools:
                self._tool_calls += 1
                self._open_tools[call_id] = self._open_step(
                    "tool",
                    getattr(event, "tool_call_name", ""),
                )
        elif event_type == EventType.TOOL_RESULT_END:
            opened = self._open_tools.pop(str(event.tool_call_id), None)
            if opened is not None:
                self._close_step(opened)

    def finish(self) -> dict[str, Any]:
        """Stop the clock and return the JSON-safe timing of the reply."""
        if self._finished_at is None:
            # Steps left open by a cancelled or failed reply end with it.
            self._close_model()
            for opened in self._open_tools.values():
                self._close_step(opened)
            self._open_tools.clear()
            self._finished_at = self._clock()
        return {
            "total_ms": self._elapsed_ms(self._started_at, self._finished_at),
            "model_calls": self._model_calls,
            "tool_calls": self._tool_calls,
            "steps": [dict(step) for step in self._steps],
        }

    def _open_step(self, kind: str, name: Any) -> tuple[float, dict[str, Any]]:
        step = {"kind": kind, "name": str(name or ""), "duration_ms": 0}
        if len(self._steps) < MAX_TIMED_STEPS:
            self._steps.append(step)
        return self._clock(), step

    def _close_step(self, opened: tuple[float, dict[str, Any]]) -> None:
        started_at, step = opened
        step["duration_ms"] = self._elapsed_ms(started_at, self._clock())

    def _close_model(self) -> None:
        if self._open_model is not None:
            self._close_step(self._open_model)
            self._open_model = None

    @staticmethod
    def _elapsed_ms(started_at: float, finished_at: float) -> int:
        return max(0, round((finished_at - started_at) * 1000))


__all__ = ["MAX_TIMED_STEPS", "ReplyTimer"]
