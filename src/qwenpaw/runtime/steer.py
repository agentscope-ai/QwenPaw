# -*- coding: utf-8 -*-
"""Request-bound steering at native agent reasoning boundaries."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from fnmatch import fnmatch
from typing import Awaitable, Callable

from agentscope.event import HintBlockEvent
from agentscope.message import (
    AssistantMsg,
    Base64Source,
    DataBlock,
    HintBlock,
    TextBlock,
    URLSource,
)

from .._session_signals import TRANSCRIPT_TURN_ID_CONTEXT_KEY
from ..constant import SESSION_NOTICE_SOURCE, STEERING_HISTORY
from ..schemas import ImageContent, Message
from ..utils.io_utils import run_async_to_completion
from .session_input import (
    ExternalNotice,
    InputReceipt,
    InputSource,
    SessionInput,
    UserInput,
)
from .message_convert import _request_input_to_msgs
from .steering_history import (
    authored_corrections,
    correction_record,
    restore_authored_correction,
)

logger = logging.getLogger(__name__)


def notice_message(
    source: InputSource,
    notice: ExternalNotice,
) -> AssistantMsg:
    """Render the same external facts for passive and waking deliveries."""
    text = notice.render(source)
    return AssistantMsg(
        name="external",
        content=[
            HintBlock(source=SESSION_NOTICE_SOURCE, hint=text),
        ],
    )


async def _authorization_error(authorize):
    """Recheck a revocable grant before consuming the input."""
    if authorize is None:
        return None
    try:
        return None if await authorize() else "authorization_changed"
    except Exception:
        logger.exception("Could not authorize run input")
        return "authorization_unavailable"


@dataclass
class PendingInput:
    messages: list[Message]
    receipt: InputReceipt
    on_settled: Callable[[], None] | None
    authorize: Callable[[], Awaitable[bool]] | None = None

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

    def project(self, messages, envelope):
        """Pair each SDK hint with the user message rendered at that position."""
        for index, (original, msg) in enumerate(
            zip(self.messages, messages, strict=True),
        ):
            hint = HintBlock(
                id=f"{self.receipt.input_id}:{index}",
                hint=msg.content,
                source="steering",
            )
            record = correction_record(original)
            display = original
            if frozen := msg.metadata.get("frozen_image_blocks"):
                record["frozen_image_blocks"] = frozen
                display = restore_authored_correction(
                    record,
                    hint.model_dump(mode="json")["hint"],
                )
            display = envelope.prepare_steer(
                display,
                self.receipt.input_id if index == 0 else None,
            )
            yield hint, record, display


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
        if not msg.content or any(
            not isinstance(block, (TextBlock, DataBlock))
            for block in msg.content
        ):
            raise ValueError("unsupported_steering_content")
    return converted


@dataclass
class ModelNotice:
    """A context message awaiting authorization at a natural reasoning step."""

    message: AssistantMsg
    receipt: InputReceipt
    authorize: Callable[[], Awaitable[bool]]
    size: int


def _no_agent_input(task_id: str | None) -> InputReceipt | None:
    return None


def _no_follow_up() -> bool:
    return False


class RunInbox:
    """Own a run's authored inputs and notice offers."""

    def __init__(self, recorder=None):
        self.recorder = recorder
        self.starting_selection = False
        self.superseded = False
        self.agent_input: Callable[
            [str | None],
            InputReceipt | None,
        ] = _no_agent_input
        self.has_follow_up: Callable[[], bool] = _no_follow_up
        self._commit_lock = asyncio.Lock()
        self.agent = None
        self.envelope = None
        self.closed = False
        self._steer_available = asyncio.Event()
        self.pending: dict[str, PendingInput] = {}
        self._notices: dict[int, ModelNotice] = {}

    @property
    def turn_id(self):
        return self.recorder.turn_id if self.recorder else None

    def offer(
        self,
        envelope: SessionInput,
        receipt: InputReceipt,
        run_id,
        on_settled=None,
        authorize=None,
    ):
        """Hold an admitted user input until a reasoning step claims it."""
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
        if receipt.input_id in self.pending:
            raise ValueError("input_id_conflict")
        self.pending[receipt.input_id] = PendingInput(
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
            authorize,
        )
        self._steer_available.set()

    async def wait_for_steer(self):
        """Wake a foreground wait without claiming the next input batch."""
        while not self.pending:
            self._steer_available.clear()
            await self._steer_available.wait()

    def offer_notice(self, envelope, receipt, run_id, authorize):
        """Offer reference data for the next authorized reasoning step."""
        message = notice_message(envelope.source, envelope.payload)
        self._notices[id(receipt)] = ModelNotice(
            message,
            receipt,
            authorize,
            len(message.content[0].hint.encode()),
        )
        receipt.run_id = run_id

    async def apply_context(self):
        """Enter reasoning with the original user input in the SDK context."""
        self.starting_selection = False
        if not self._notices or not self._can_apply_input():
            return False
        # Allow at most 8 KiB of new data per step. For small models reserve
        # most of the window for the existing conversation, tools and answer.
        limit = min(8192, self.agent.model.context_size // 4)
        remaining = limit
        for key, notice in tuple(self._notices.items()):
            if key not in self._notices:
                continue
            reason = await _authorization_error(notice.authorize)
            if self.closed:
                break
            if key not in self._notices:
                continue
            if reason:
                del self._notices[key]
                notice.receipt.status = "failed"
                notice.receipt.reason = reason
                continue
            if notice.size > limit:
                notice.receipt.status = "failed"
                notice.receipt.reason = "context_limit"
                del self._notices[key]
                continue
            if notice.size > remaining:
                break
            self.agent.state.context.append(notice.message)
            notice.receipt.status = "applied"
            del self._notices[key]
            remaining -= notice.size
        return remaining < limit

    def withdraw_offer(self, receipt):
        self._notices.pop(id(receipt), None)
        entry = self.pending.get(receipt.input_id)
        if entry and entry.receipt is receipt:
            del self.pending[receipt.input_id]

    def release(self):
        self.closed = True
        for entry in self.pending.values():
            if entry.receipt.status == "claimed":
                entry.receipt.status = "pending"
        self.pending.clear()
        self._notices.clear()
        self.agent_input = _no_agent_input
        self.has_follow_up = _no_follow_up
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

    def _can_apply_input(self, at_text_exit=False):
        """Only enter a normal reasoning step with a writable transcript."""
        return (
            not self.closed
            and self.agent is not None
            and self.envelope is not None
            and self.recorder is not None
            and self.recorder.ready
            and self.agent.state.reply_context.structured_schema is None
            and not self.agent.state.has_awaiting_tool_calls(self.agent.name)
            and self.agent.state.cur_iter + int(at_text_exit)
            < self.agent.react_config.max_iters
        )

    async def consume_steer(
        self,
        at_text_exit: bool = False,
    ) -> list[HintBlockEvent]:
        """Claim one batch. At text exit a correction needs a normal step left."""
        async with self._commit_lock:
            if self.closed or not self.pending:
                return []
            if not self._can_apply_input(at_text_exit):
                self.release()
                return []
            batch = list(self.pending.items())
            for _, entry in batch:
                entry.receipt.status = "claimed"

        authorized = await self._prepare_steers(batch)
        if not authorized:
            return []
        async with self._commit_lock:
            if self.closed:
                return []
            # Once the transaction starts, stop must wait for the transcript,
            # context and receipt to agree before taking a snapshot.
            return await run_async_to_completion(self._commit(authorized))

    async def _prepare_steers(self, batch):
        """Read attachments outside the lock and recheck the whole batch."""
        prepared = []
        for item_id, entry in batch:
            # Check before opening attachments. A slow read can outlive the
            # grant of any input in this batch, including earlier text.
            if any(
                part.type != "text"
                for m in entry.messages
                for part in m.content
            ):
                reason = await _authorization_error(entry.authorize)
                if self.closed:
                    return []
                if reason:
                    self._reject_input(item_id, reason)
                    continue
            try:
                messages = await _context_messages(entry.messages, self.agent)
            except (ValueError, OSError):
                self._reject_input(item_id, "unsupported_content")
            else:
                prepared.append((entry, messages))
        authorized = []
        for entry, messages in prepared:
            reason = await _authorization_error(entry.authorize)
            if self.closed:
                return []
            if reason:
                self._reject_input(entry.receipt.input_id, reason)
            else:
                authorized.append((entry, messages))
        return authorized

    async def _commit(self, batch):
        """Prepare both projections before committing the authored transcript."""
        state = self.agent.state
        prefix = [obj async for obj in self.envelope.close_input_segment()]
        projections = [
            projection
            for entry, messages in batch
            for projection in entry.project(messages, self.envelope)
        ]
        events = [
            HintBlockEvent(
                reply_id=state.reply_id,
                block_id=hint.id,
                source=hint.source,
                hint=hint.hint,
            )
            for hint, _, _ in projections
        ]
        await self.recorder.apply_steers(
            [display for _, _, display in projections],
        )
        # Publish synchronously after storage succeeds. A failed write leaves
        # no correction in model context.
        state.append_context(
            self.agent.name,
            [hint for hint, _, _ in projections],
        )
        assistant = state.context[-1]
        if prefix:
            self.envelope.publish_input_boundary(events[0].block_id, prefix)
        authored = dict(authored_corrections(assistant.metadata))
        for hint, record, display in projections:
            record["metadata"] = display.metadata
            authored[hint.id] = record
            self.envelope.publish_steer(hint.id, display)
        assistant.metadata = {
            **(assistant.metadata or {}),
            STEERING_HISTORY: authored,
        }
        for entry, _ in batch:
            del self.pending[entry.receipt.input_id]
            entry.settle("applied")
        return events

    def _reject_input(self, input_id, error):
        entry = self.pending.pop(input_id, None)
        if entry is not None:
            entry.settle("failed", error)

    async def close(self):
        """Wait for any in-flight transcript commit before releasing inputs."""
        async with self._commit_lock:
            self.release()
