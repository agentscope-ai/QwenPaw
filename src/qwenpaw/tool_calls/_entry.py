# -*- coding: utf-8 -*-
"""Single-owner state for one in-flight tool call."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import uuid4

from ._context import ToolCallContext
from ._stream import ToolStream


ToolCallKey = tuple[str, str, str | None, str]


class ToolCallStatus(StrEnum):
    RUNNING = "running"
    OFFLOADED = "offloaded"
    COMPLETED = "completed"


@dataclass
class ToolCallEntry:
    """Single owner of one tool call's runtime state."""

    ctx: ToolCallContext
    stream: ToolStream
    final_response: Any
    status: ToolCallStatus = ToolCallStatus.RUNNING
    background_task: asyncio.Task[None] | None = None
    end_state: str | None = None
    force_cancelled: bool = False
    pending_hint: Any = None
    instance_id: str = field(default_factory=lambda: uuid4().hex)
    completed_at: float | None = None

    @property
    def key(self) -> ToolCallKey:
        ctx = self.ctx
        return ctx.agent_id, ctx.session_id, ctx.run_id, ctx.tool_call_id

    def in_scope(
        self,
        agent_id: str | None,
        session_id: str | None,
    ) -> bool:
        return (agent_id is None or self.ctx.agent_id == agent_id) and (
            session_id is None or self.ctx.session_id == session_id
        )
