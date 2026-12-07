# -*- coding: utf-8 -*-
"""Request-bound steering at native agent reasoning boundaries."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from fnmatch import fnmatch
from typing import Callable

from agentscope.message import (
    Base64Source,
    DataBlock,
    HintBlock,
    TextBlock,
    URLSource,
)
from agentscope.middleware import SteeringInput, SteeringSource

from .._session_signals import TRANSCRIPT_TURN_ID_CONTEXT_KEY
from ..constant import STEERING_HISTORY
from ..schemas import ImageContent, Message
from .session_input import InputReceipt, SessionInput, UserInput
from .message_convert import _request_input_to_msgs
from .steering_history import authored_corrections, restore_authored_correction

logger = logging.getLogger(__name__)


@dataclass
class PendingSteer:
    messages: list[Message]
    receipt: InputReceipt
    on_settled: Callable[[], None] | None

    def settle(self, status, reason=None):
        self.receipt.status = status
        self.receipt.reason = reason
        if self.on_settled:
            try:
                self.on_settled()
            except Exception:
                # A notification failure cannot roll back committed SDK input.
                logger.exception(
                    "Failed to release channel backlog for input %s",
                    self.receipt.input_id,
                )

    def project(self, item, hints, envelope):
        """Pair each SDK hint with the user message rendered at that position."""
        for index, (original, msg, hint) in enumerate(
            zip(self.messages, item.messages, hints, strict=True),
        ):
            record = original.model_dump(mode="json", exclude_none=True)
            display = original
            if frozen := msg.metadata.get("frozen_image_blocks"):
                record["frozen_image_blocks"] = frozen
                display = restore_authored_correction(
                    record,
                    hint.model_dump(mode="json")["hint"],
                )
            display = envelope.prepare_steer(
                display,
                item.id if index == 0 else None,
                self.receipt.sequence or 0,
            )
            yield hint.id, record, display


async def _prepare_media(msg, display, supported_types):
    """Freeze local images and retain links to remote files the model cannot encode."""
    from ..agents.utils import process_file_and_media_blocks_in_message

    images = {
        block.id: str(index)
        for index, (part, block) in enumerate(
            zip(display.content, msg.content),
        )
        if isinstance(part, ImageContent) and isinstance(block, DataBlock)
    }
    await process_file_and_media_blocks_in_message(msg)
    frozen = {}
    for index, block in enumerate(msg.content):
        if not isinstance(block, DataBlock):
            continue
        source = block.source
        if isinstance(source, Base64Source) and block.id in images:
            frozen[images[block.id]] = block.id
        elif (
            isinstance(source, URLSource)
            and str(source.url).startswith(("https://", "http://"))
            and not any(
                fnmatch(source.media_type, pattern)
                for pattern in supported_types
            )
        ):
            label = block.name or source.media_type
            msg.content[index] = TextBlock(
                text=f"Attached file ({label}): {source.url}",
            )
    return frozen


async def _context_messages(messages, agent):
    converted = _request_input_to_msgs(messages)
    if len(converted) != len(messages) or any(
        len(msg.content) != len(display.content)
        for msg, display in zip(converted, messages)
    ):
        raise ValueError("unsupported_steering_content")
    for msg, display in zip(converted, messages):
        msg.id = display.id
        msg.metadata = {}
        if any(isinstance(block, DataBlock) for block in msg.content):
            msg.metadata["frozen_image_blocks"] = await _prepare_media(
                msg,
                display,
                agent.model.formatter.supported_input_media_types,
            )
    return converted


class RunInbox(SteeringSource):
    """Own a run's editable inputs and commit the SDK's acknowledgements."""

    def __init__(self, recorder=None):
        self.recorder = recorder
        self.scope = ""
        self.lock = asyncio.Lock()
        self.agent = None
        self.envelope = None
        self.closed = False
        self._last_read_step = None
        self.pending: dict[str, PendingSteer] = {}
        self.has_durable_offers = False
        self.recording_input_id: str | None = None

    @property
    def turn_id(self):
        return self.recorder.turn_id if self.recorder else None

    def offer(
        self,
        envelope: SessionInput,
        receipt: InputReceipt,
        run_id,
        on_settled=None,
    ):
        """Hold an admitted user input until the SDK claims it."""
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
        provenance = {
            "sender_id": envelope.source.sender,
            "channel": envelope.source.channel,
            "run_id": run_id,
            "input_id": receipt.input_id,
            "received_at": envelope.received_at.isoformat(),
        }
        self.pending[receipt.input_id] = PendingSteer(
            [
                msg.model_copy(
                    update={
                        "metadata": {**(msg.metadata or {}), **provenance},
                    },
                )
                for msg in messages
            ],
            receipt,
            on_settled,
        )

    def withdraw_offer(self, receipt):
        self.pending.pop(receipt.input_id, None)

    def release(self):
        self.closed = True
        for entry in self.pending.values():
            if entry.receipt.status == "claimed":
                entry.receipt.status = "pending"
        self.pending.clear()
        self.agent = None
        self.envelope = None

    @classmethod
    def for_request(cls, request):
        """Return the inbox attached by the host to this recorded invocation."""
        inbox = getattr(request, "_run_inbox", None)
        if isinstance(inbox, cls) and inbox.turn_id is not None:
            context = getattr(request, "request_context", None) or {}
            if context.get(TRANSCRIPT_TURN_ID_CONTEXT_KEY) == inbox.turn_id:
                return inbox
        return None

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
        entry = self.pending.get(admission.input_id)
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
            entry.messages[0].content
            != Message(role="user", content=content).content
        ):
            raise ValueError("idempotency_conflict")
        receipt = await self.recorder.steer_io(
            "accept_steer",
            client_message_id=admission.input_id,
            user_message_id=entry.messages[0].id,
            append_seq=admission.sequence or 0,
            content=content,
        )
        if receipt["status"] == "accepted":
            self.has_durable_offers = True
            admission.guarantee = "durably_committed"
            if admission.input_id not in self.pending:
                return await self.recorder.steer_io(
                    "fail_steers",
                    client_message_id=admission.input_id,
                    reason=admission.status
                    if admission.status != "claimed"
                    else "rescheduled",
                )
        return receipt

    async def read(self, session_id, reply_id):
        """Claim the current batch before attachment I/O allows another offer."""
        async with self.lock:
            if self.closed or self.agent is None:
                return []
            step = (reply_id, self.agent.state.cur_iter)
            finishing_step = self._last_read_step == step
            self._last_read_step = step
            if not self.pending:
                return []
            reason = self.unavailable
            # A second read in one step follows its final text. Continuing then
            # needs another normal iteration; the SDK reserves one finalization call.
            if (
                finishing_step
                and self.agent.state.cur_iter + 1
                >= self.agent.react_config.max_iters
            ):
                reason = "iteration_limit"
            if reason:
                await self._close(reason)
                return []
            batch = list(self.pending.values())
            for entry in batch:
                entry.receipt.status = "claimed"
        inputs = []
        for entry in batch:
            item_id = entry.receipt.input_id
            try:
                messages = await _context_messages(entry.messages, self.agent)
            except (ValueError, OSError):
                await self._reject_input(item_id, "unsupported_content")
            else:
                inputs.append(SteeringInput(item_id, messages))
        return inputs if not self.closed else []

    async def acknowledge(self, session_id, reply_id, inputs):
        """Commit the authored transcript once the SDK has appended the hints."""
        async with self.lock:
            entries = [self.pending[item.id] for item in inputs]
            assistant = self.agent.state.context[-1]
            count = sum(len(item.messages) for item in inputs)
            hints = assistant.content[-count:]
            if len(hints) != count or not all(
                isinstance(hint, HintBlock) for hint in hints
            ):
                raise RuntimeError(
                    "Missing AgentScope steering hints at acknowledgement",
                )

            prefix = [obj async for obj in self.envelope.close_input_segment()]
            projections = []
            offset = 0
            for entry, item in zip(entries, inputs):
                end = offset + len(item.messages)
                projections.extend(
                    entry.project(item, hints[offset:end], self.envelope),
                )
                offset = end
            await self.recorder.apply_steers(
                [display for _, _, display in projections],
                self.agent.state.cur_iter,
                admitted_inputs={
                    m.id: m.content
                    for entry in entries
                    for m in entry.messages
                },
            )
            authored = dict(authored_corrections(assistant.metadata))
            for hint_id, record, display in projections:
                record["metadata"] = display.metadata
                authored[hint_id] = record
                self.envelope.publish_steer(hint_id, display, prefix)
                prefix = []
            assistant.metadata = {
                **(assistant.metadata or {}),
                STEERING_HISTORY: authored,
            }
            for entry in entries:
                del self.pending[entry.receipt.input_id]
                entry.settle("applied")

    async def reject(self, session_id, reply_id, item, error):
        await self._reject_input(item.id, error)

    async def _reject_input(self, input_id, error):
        async with self.lock:
            entry = self.pending.get(input_id)
            if entry is None:
                return
            if entry.receipt.guarantee == "durably_committed":
                await self.recorder.steer_io(
                    "fail_steers",
                    client_message_id=input_id,
                    reason=error,
                )
            del self.pending[input_id]
            entry.settle("failed", error)

    async def finish_reply(self, session_id, reply_id):
        if not self.closed:
            await self.close(self.unavailable or "turn_finished")

    async def _close(self, reason):
        self.closed = True
        if self.has_durable_offers:
            await self.recorder.steer_io("fail_steers", reason=reason)
            self.has_durable_offers = False
        self.release()

    async def close(self, reason="turn_finished"):
        async with self.lock:
            await self._close(reason)
