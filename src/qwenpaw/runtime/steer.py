# -*- coding: utf-8 -*-
"""Request-bound steering at native agent reasoning boundaries."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from agentscope.event import ReplyEndEvent
from agentscope.message import Base64Source, DataBlock
from agentscope.middleware import MiddlewareBase
from agentscope.types import ReplyFinishedReason

from .._session_signals import TRANSCRIPT_TURN_ID_CONTEXT_KEY
from ..utils.io_utils import run_async_to_completion
from ..schemas import ImageContent, Message
from .session_input import InputReceipt, SessionInput, UserInput
from .message_convert import _request_input_to_msgs

current_steer: ContextVar[Any] = ContextVar("current_steer", default=None)


@dataclass
class SteerOutput:
    """A standard envelope already prepared at the input boundary."""

    output: Any
    type: str = "qwenpaw.steer"


@dataclass
class PendingSteer:
    message: Message
    client_id: str | None
    sequence: int
    admission: InputReceipt


async def _context_messages(messages):
    """Prepare model content and freeze matching images in the transcript."""
    converted = _request_input_to_msgs(messages)
    if len(converted) != len(messages) or any(
        len(msg.content) != len(display.content)
        for msg, display in zip(converted, messages)
    ):
        return None
    for msg, display in zip(converted, messages):
        msg.id = display.id
        if not any(isinstance(block, DataBlock) for block in msg.content):
            continue
        from ..agents.utils import process_file_and_media_blocks_in_message

        images = [
            (part, block.id)
            for part, block in zip(display.content, msg.content)
            if isinstance(part, ImageContent) and isinstance(block, DataBlock)
        ]
        await process_file_and_media_blocks_in_message(msg)
        sources = {
            block.id: block.source
            for block in msg.content
            if isinstance(block, DataBlock)
            and isinstance(block.source, Base64Source)
        }
        for part, block_id in images:
            if source := sources.get(block_id):
                part.image_url = (
                    f"data:{source.media_type};base64,{source.data}"
                )
    return converted


class SteerControl:
    """Hold a run's admitted inputs until the next reasoning boundary."""

    def __init__(self, recorder=None):
        self.recorder = recorder
        self.scope = ""
        self.lock = asyncio.Lock()
        self.agent = None
        self.envelope = None
        self.closed = False
        self.pending: list[PendingSteer] = []
        self.has_durable_offers = False
        self.recording_input_id: str | None = None

    @property
    def turn_id(self):
        return self.recorder.turn_id if self.recorder else None

    def offer(self, envelope: SessionInput, receipt: InputReceipt, run_id):
        """Hold an admitted user input until the executing agent claims it."""
        if self.closed:
            raise ValueError("run_closing")
        if (
            not isinstance(envelope.payload, UserInput)
            or not envelope.payload.messages
        ):
            raise ValueError("expected_user_messages")
        messages = envelope.payload.messages
        if any(
            message.role != "user" or not message.content
            for message in messages
        ):
            raise ValueError("unsupported_steering_content")
        for index, original in enumerate(messages):
            client_id = envelope.input_id if index == 0 else None
            metadata = {
                **(original.metadata or {}),
                "sender_id": envelope.source.sender,
                "channel": envelope.source.channel,
                "run_id": run_id,
                "input_id": receipt.input_id,
                "received_at": envelope.received_at.isoformat(),
            }
            message = original.model_copy(update={"metadata": metadata})
            self.pending.append(
                PendingSteer(
                    message,
                    client_id,
                    receipt.sequence or 0,
                    receipt,
                ),
            )

    def withdraw_offer(self, receipt):
        self.pending[:] = [
            entry for entry in self.pending if entry.admission is not receipt
        ]

    def release(self):
        self.closed = True
        for entry in self.pending:
            if entry.admission.status in ("pending", "claimed"):
                entry.admission.status = "unconsumed"
        self.pending.clear()

    def owns_request(self, request):
        context = getattr(request, "request_context", None) or {}
        return (
            self.turn_id is not None
            and context.get(TRANSCRIPT_TURN_ID_CONTEXT_KEY) == self.turn_id
        )

    @property
    def unavailable(self):
        if self.closed or self.agent is None or self.envelope is None:
            return "no_active_turn"
        if self.recorder is None or not self.recorder.ready:
            return "transcript_unavailable"
        if self.agent.state.reply_context.structured_schema is not None:
            return "structured_output"
        if self.agent.state.has_awaiting_tool_calls(self.agent.name):
            return "blocking_interaction"
        if self.agent.state.cur_iter >= self.agent.react_config.max_iters:
            return "iteration_limit"
        return None

    async def persist_offer(self, admission, content):
        """Record an exact-turn submission while the caller holds the claim lock."""
        entry = next(
            (entry for entry in self.pending if entry.admission is admission),
            None,
        )
        if entry is None:
            # Application can finish between the adapter's read and acquisition
            # of the claim lock. Return the same committed acknowledgement.
            receipts = await self.recorder.steer_io("list_steers")
            for receipt in receipts:
                if (
                    receipt["client_message_id"] == admission.input_id
                    and receipt["content"] == content
                ):
                    return receipt
            raise ValueError("idempotency_conflict")
        if (
            entry.message.content
            != Message(role="user", content=content).content
        ):
            raise ValueError("idempotency_conflict")
        receipt = await self.recorder.steer_io(
            "accept_steer",
            client_message_id=entry.client_id,
            user_message_id=entry.message.id,
            append_seq=entry.sequence,
            content=content,
        )
        if receipt["status"] == "accepted":
            self.has_durable_offers = True
            admission.guarantee = "durably_committed"
            if entry not in self.pending:
                return await self.recorder.steer_io(
                    "fail_steers",
                    client_message_id=entry.client_id,
                    reason=admission.status
                    if admission.status != "claimed"
                    else "rescheduled",
                )
        return receipt

    async def apply(self, agent):
        async with self.lock:
            if not self.pending or self.closed:
                return
            if self.unavailable:
                await self._close(self.unavailable)
                return
            batch = list(self.pending)
            for entry in batch:
                entry.admission.status = "claimed"
        # The consumer records this segment before allocating steer ordinals.
        # Never hold admission's lock while waiting for that consumer.
        async for obj in self.envelope.close_input_segment():
            yield SteerOutput(obj)
        messages = [
            self.envelope.prepare_steer(
                entry.message,
                entry.client_id,
                entry.sequence,
            )
            for entry in batch
        ]
        converted = await _context_messages(messages)
        async with self.lock:
            if self.closed:
                return
            reason = self.unavailable
            if reason or converted is None:
                await self._close(reason or "unsupported_content")
                return
            context = [*agent.state.context, *converted]

            async def commit():
                await self.recorder.apply_steers(
                    messages,
                    agent.state.cur_iter,
                    admitted_inputs={
                        entry.message.id: entry.message.content
                        for entry in batch
                    },
                )
                agent.state.context = context
                marker = agent.state.middle_context.get(
                    "qwenpaw_steer_boundary",
                )
                applied = (
                    marker["message_ids"]
                    if marker and marker["turn_id"] == self.turn_id
                    else []
                )
                agent.state.middle_context["qwenpaw_steer_boundary"] = {
                    "turn_id": self.turn_id,
                    "message_ids": [*applied, *(m.id for m in messages)],
                }
                for entry in batch:
                    entry.admission.status = "applied"
                del self.pending[: len(batch)]
                for message in messages:
                    self.envelope.append_steer(message)

            await run_async_to_completion(commit())
        for message in messages:
            yield SteerOutput(message)

    async def continue_reply(self, reason):
        async with self.lock:
            if (
                reason == ReplyFinishedReason.COMPLETED
                and self.pending
                and not self.unavailable
            ):
                return True
            await self._close(
                self.unavailable or str(reason),
            )
            return False

    async def _close(self, reason):
        self.closed = True
        if self.has_durable_offers:
            await self.recorder.steer_io("fail_steers", reason=reason)
            self.has_durable_offers = False
        self.release()

    async def close(self, reason="turn_finished"):
        async with self.lock:
            await self._close(reason)


class SteerMiddleware(MiddlewareBase):
    """Continue normal exits only when a pending input has budget."""

    def __init__(self, control):
        self.control = control

    async def on_reply(self, agent, input_kwargs, next_handler):
        self.control.agent = agent
        async for event in next_handler(**input_kwargs):
            if isinstance(event, ReplyEndEvent):
                if await self.control.continue_reply(event.finished_reason):
                    continue
            yield event

    async def on_reasoning(self, agent, input_kwargs, next_handler):
        async for event in self.control.apply(agent):
            yield event
        async for event in next_handler(**input_kwargs):
            yield event
