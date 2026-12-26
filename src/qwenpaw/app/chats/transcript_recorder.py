# -*- coding: utf-8 -*-
"""Authoritative transcript recording for normalized chat envelopes."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING, Any

from ...utils.io_utils import run_sync_io
from ...constant import QWENPAW_CLIENT_MESSAGE_ID_KEY
from ..._session_signals import (
    RECORDED_INPUT_KEY,
    TRANSCRIPT_RECORDING_READY_KEY,
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
    TURN_COMMIT_KEY,
)
from ...runtime.console_turn_state import REGENERATE_FROM
from ...schemas import (
    AgentResponse,
    Message,
    MessageType,
    RunStatus,
)
from .transcript import TranscriptStore, TurnStatus
from ..replay_persistence import ReplayReceipt, replay_receipt

if TYPE_CHECKING:
    from .transcript_catalog import TranscriptCatalog

logger = logging.getLogger(__name__)

_TERMINAL_STATUS: dict[RunStatus, TurnStatus] = {
    RunStatus.Completed: "completed",
    RunStatus.Failed: "failed",
    RunStatus.Cancelled: "cancelled",
}


class TranscriptRecorder:
    """Persist one request turn before acknowledging its completion."""

    def __init__(
        self,
        *,
        store: TranscriptStore | TranscriptCatalog | None,
        request: Any,
        legacy_messages: list[Message] | None = None,
    ) -> None:
        self._store = store
        self._request = request
        self._session_id = str(
            getattr(request, "session_id", "") or uuid.uuid4().hex,
        )
        self._user_id = str(
            getattr(request, "user_id", "") or self._session_id,
        )
        self._channel = str(
            getattr(request, "channel", "") or "",
        )
        self._turn_id = self._resolve_turn_id(request)
        self._legacy_messages = legacy_messages or []
        request_context = getattr(request, "request_context", None)
        if not isinstance(request_context, dict):
            request_context = {}
            request.request_context = request_context
        request_context[TRANSCRIPT_TURN_ID_CONTEXT_KEY] = self._turn_id
        request_context[TRANSCRIPT_RECORDING_READY_KEY] = False
        if store is not None:
            request_context[TURN_COMMIT_KEY] = {}
        self._ordinals: dict[str, int] = {}
        self._next_ordinal = 0
        self._started = False
        self._finished = False
        self._degraded = False
        self._rows: set[str] = set()  # display rows, see record_row
        # Whether another turn has the input, and whether this one has any
        # message. A turn without one is not in the history.
        self._input_recorded = False
        self._stored = False
        # Tool calls of an unfinished response that may still be cut off.
        # None stores each call at once, which is the default.
        self._held_calls: list[Message] | None = None

    @property
    def turn_id(self) -> str:
        return self._turn_id

    @property
    def ready(self) -> bool:
        return self._started and not self._degraded and self._store is not None

    @property
    def finished(self) -> bool:
        return self._finished

    async def finish_failed(self, error: dict[str, Any]) -> None:
        """Try failure-only settlement even after a recording write failed."""
        if not self._started or self._finished or self._store is None:
            return
        identity = dict(
            session_id=self._session_id,
            turn_id=self._turn_id,
        )
        # Catalog routing needs the full identity; a store owns one session.
        if not isinstance(self._store, TranscriptStore):
            identity.update(user_id=self._user_id, channel=self._channel)
        for message, ordinal in self._failure_row():
            try:
                await run_sync_io(
                    self._store.upsert_message,
                    session_id=self._session_id,
                    user_id=self._user_id,
                    channel=self._channel,
                    turn_id=self._turn_id,
                    message=message,
                    ordinal=ordinal,
                )
            except Exception:  # pylint: disable=broad-except
                logger.warning("Failure row not stored", exc_info=True)
        await run_sync_io(self._store.fail_turn, **identity, error=error)
        self._finished = True

    def _failure_row(self) -> list[tuple[Message, int]]:
        """An empty assistant message for a failed turn that has no other.

        The history has only turns with a message. One whose input is in
        another turn, as after speech, would fail without showing anything.
        """
        if self._stored or not self._input_recorded:
            return []
        message = Message(
            id=f"msg_{self._turn_id}_failed",
            role="assistant",
        ).completed()
        return [(message, self._position(message))]

    async def steer_io(self, method: str, **kwargs: Any) -> Any:
        """Use strict writes and wait out database cancellation."""
        if not self.ready:
            raise RuntimeError("transcript_unavailable")
        return await run_sync_io(
            getattr(self._store, method),
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            turn_id=self._turn_id,
            **kwargs,
        )

    def hold_calls(self) -> None:
        """Store no tool call until the response with it is finished."""
        self._held_calls = []

    def holds_calls(self, message_ids: set[str]) -> bool:
        """Whether none of these finished calls went to the history."""
        return message_ids <= {m.id for m in self._held_calls or ()}

    def drop_calls(self) -> None:
        """Forget the held calls. Their response was cut off."""
        self._held_calls = None

    async def release_calls(self) -> None:
        """Store the held calls, and the next ones at once."""
        held, self._held_calls = self._held_calls, None
        for message in held or ():
            await self._record_message(message)

    def _position(self, message: Message) -> int:
        """Stamp a message with its position, and take one if it has none."""
        ordinal = self._ordinals.get(message.id)
        if ordinal is None:
            ordinal = self._ordinals[message.id] = self._next_ordinal
            self._next_ordinal += 1
        message.metadata = {
            **dict(message.metadata or {}),
            "qwenpaw_transcript_position": {
                "turn_id": self._turn_id,
                "ordinal": ordinal,
            },
        }
        return ordinal

    def has_row(self, message_id: str) -> bool:
        return message_id in self._rows

    async def record_row(self, message: Message) -> None:
        """Store a display row, which is no input of the run.

        One without content only takes its position. A failure is raised but
        never degrades the recording of the turn, and the position stays.
        """
        ordinal = self._position(message)
        self._rows.add(message.id)
        if message.content:
            await self.steer_io("record_rows", messages=[(message, ordinal)])
            self._stored = True

    async def apply_steers(self, messages: list, step_index: int) -> None:
        """Commit input text and its receipt atomically before publication."""
        batch = [(message, self._position(message)) for message in messages]
        await self.steer_io(
            "apply_steers",
            messages=batch,
            step_index=step_index,
        )
        self._stored = True

    async def start(self) -> None:
        """Create the turn and persist its incoming display messages."""
        if self._store is None or self._started or self._degraded:
            return
        self._started = True
        if self._legacy_messages:
            legacy_messages = self._legacy_messages
            self._legacy_messages = []
            await self._write(
                self._store.import_legacy_messages,
                session_id=self._session_id,
                user_id=self._user_id,
                channel=self._channel,
                messages=legacy_messages,
            )
            if self._degraded:
                return
        replaces_turn_id = await self._replacement_turn_id()
        if self._degraded:
            return
        await self._write(
            self._store.start_turn,
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            turn_id=self._turn_id,
            replaces_turn_id=replaces_turn_id,
        )
        if self._degraded:
            return
        recorded = self._request.request_context.get(RECORDED_INPUT_KEY)
        for message in getattr(self._request, "input", None) or []:
            if not isinstance(message, Message):
                continue
            if message.id == recorded:
                self._input_recorded = True
            else:
                await self._record_message(message)
        self._request.request_context[
            TRANSCRIPT_RECORDING_READY_KEY
        ] = not self._degraded

    async def observe(self, value: Any) -> None:
        """Record normalized message snapshots and terminal responses."""
        replay_receipt.set(None)
        if not self._started or self._degraded:
            return
        if isinstance(value, Message):
            self._position(value)
            replay_receipt.set(
                ReplayReceipt(
                    self._store,
                    self._session_id,
                    self._user_id,
                    self._channel,
                    self._turn_id,
                    value.id,
                    self._ordinals[value.id],
                    getattr(value, "sequence_number", 0) or 0,
                    value.id in self._rows,  # stored before publication
                ),
            )
            if value.id in self._rows:
                return
            if value.content and value.status != RunStatus.InProgress:
                if (
                    self._held_calls is not None
                    and value.type == MessageType.PLUGIN_CALL
                ):
                    self._held_calls.append(value)
                else:
                    await self._record_message(value)
            return
        if not isinstance(value, AgentResponse):
            return
        terminal = _TERMINAL_STATUS.get(value.status)
        if terminal is not None:
            messages = []
            for message in value.output:
                # Only record_row stores a display row. One that changed
                # while the turn was ending is newer there than it is here.
                if not message.content or (
                    message.id in self._rows
                    and (message.metadata or {}).get("display_only")
                ):
                    continue
                if message.id not in self._ordinals:
                    self._ordinals[message.id] = self._next_ordinal
                    self._next_ordinal += 1
                messages.append((message, self._ordinals[message.id]))
            await self.finish(
                terminal,
                messages=messages,
                error=self._normalized_error(
                    getattr(value, "error", None),
                ),
                finished_at=value.completed_at,
            )
            if not self._degraded:
                for message in value.output:
                    if message.id not in self._ordinals:
                        continue
                    message.metadata = {
                        **dict(message.metadata or {}),
                        "qwenpaw_transcript_position": {
                            "turn_id": self._turn_id,
                            "ordinal": self._ordinals[message.id],
                        },
                    }

    async def finish(
        self,
        status: TurnStatus,
        *,
        error: dict[str, Any] | None = None,
        finished_at: str | None = None,
        messages: list[tuple[Message, int]] | None = None,
    ) -> None:
        """Persist a terminal turn state idempotently."""
        if (
            not self._started
            or self._finished
            or self._store is None
            or self._degraded
        ):
            return
        messages = messages or []
        if status == "failed" and not messages:
            messages = self._failure_row()
        pending = self._request.request_context.get(TURN_COMMIT_KEY, {})
        await self._write(
            self._store.commit_turn,
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            turn_id=self._turn_id,
            status=status,
            error=error,
            finished_at=finished_at,
            messages=messages,
            runtime=pending.get("runtime"),
            usage=pending.get("usage"),
        )
        if not self._degraded:
            self._finished = True

    async def _record_message(
        self,
        message: Message,
        *,
        finished_at: str | None = None,
    ) -> None:
        if self._store is None or self._degraded:
            return
        ordinal = self._ordinals.get(message.id)
        if ordinal is None:
            ordinal = self._next_ordinal
            self._ordinals[message.id] = ordinal
            self._next_ordinal += 1
        await self._write(
            self._store.upsert_message,
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            turn_id=self._turn_id,
            message=message,
            ordinal=ordinal,
            finished_at=finished_at,
        )
        self._stored = True
        sequence = getattr(message, "sequence_number", None)
        if (
            not self._degraded
            and isinstance(sequence, int)
            and message.content
            and message.status in _TERMINAL_STATUS
        ):
            replay_receipt.set(
                ReplayReceipt(
                    self._store,
                    self._session_id,
                    self._user_id,
                    self._channel,
                    self._turn_id,
                    message.id,
                    ordinal,
                    sequence,
                ),
            )

    async def _replacement_turn_id(self) -> str | None:
        if self._store is None:
            return None
        request_context = getattr(self._request, "request_context", None) or {}
        target = request_context.get(REGENERATE_FROM)
        if not target:
            return None
        message_id = None
        client_message_id = None
        if isinstance(target, dict):
            message_id = str(target.get("message_id") or "") or None
            client_message_id = (
                str(target.get("client_message_id") or "") or None
            )
        else:
            client_message_id = str(target)
        return await self._write(
            self._store.find_turn_for_message,
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            message_id=message_id,
            client_message_id=client_message_id,
        )

    async def _write(self, method: Any, **kwargs: Any) -> Any:
        task = asyncio.create_task(asyncio.to_thread(method, **kwargs))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                await task
            except Exception:
                self._degraded = True
                logger.warning(
                    "Transcript recording degraded during cancellation for "
                    "session %s",
                    self._session_id,
                    exc_info=True,
                )
            raise
        except Exception:
            self._degraded = True
            logger.warning(
                "Transcript recording degraded for session %s",
                self._session_id,
                exc_info=True,
            )
            raise

    @staticmethod
    def _resolve_turn_id(request: Any) -> str:
        request_context = getattr(request, "request_context", None) or {}
        for key in ("delivery_id", "turn_id"):
            candidate = request_context.get(key)
            if candidate:
                return f"{key}:{candidate}"
        regeneration_target = request_context.get(REGENERATE_FROM)
        for message in getattr(request, "input", None) or []:
            metadata = getattr(message, "metadata", None) or {}
            client_id = metadata.get(QWENPAW_CLIENT_MESSAGE_ID_KEY)
            if client_id:
                if regeneration_target:
                    return f"regenerate:{client_id}:{uuid.uuid4().hex}"
                return f"client:{client_id}"
        if regeneration_target:
            if isinstance(regeneration_target, dict):
                target_id = regeneration_target.get("message_id")
            else:
                target_id = regeneration_target
            return f"regenerate:{target_id or 'turn'}:{uuid.uuid4().hex}"
        return f"turn:{uuid.uuid4().hex}"

    @staticmethod
    def _normalized_error(value: Any) -> dict[str, Any] | None:
        if not value:
            return None
        if isinstance(value, dict):
            return {
                "code": str(value.get("code") or "error"),
                "message": "",
            }
        return {"code": type(value).__name__, "message": ""}


__all__ = [
    "TRANSCRIPT_TURN_ID_CONTEXT_KEY",
    "TranscriptRecorder",
]
