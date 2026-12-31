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
    TRANSCRIPT_RECORDING_READY_KEY,
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
    TURN_COMMIT_KEY,
)
from ...runtime.console_turn_state import REGENERATE_FROM, drop_handoff
from ...runtime.steer import RunInbox
from ...runtime.message_convert import ModelInput
from ...schemas import (
    AgentResponse,
    Message,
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


def submission_turn_id(context: dict, client_id: str | None) -> str | None:
    """Stable identity shared by HTTP admission and transcript recording."""
    for key in ("delivery_id", "turn_id"):
        if context.get(key):
            return f"{key}:{context[key]}"
    if client_id and not context.get(REGENERATE_FROM):
        return f"client:{client_id}"
    return None


def regeneration_target_ids(target: Any) -> dict:
    if isinstance(target, dict):
        return {
            "message_id": str(target.get("message_id") or "") or None,
            "client_message_id": str(target.get("client_message_id") or "")
            or None,
        }
    return {"client_message_id": str(target)}


class TranscriptRecorder:
    """Persist one request turn before acknowledging its completion."""

    def __init__(
        self,
        *,
        store: TranscriptStore | TranscriptCatalog | None,
        request: Any,
        legacy_messages: list[Message] | None = None,
        harness: str | None = None,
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
        self._harness = harness
        request_context = getattr(request, "request_context", None)
        if not isinstance(request_context, dict):
            request_context = {}
            request.request_context = request_context
        request_context[TRANSCRIPT_TURN_ID_CONTEXT_KEY] = self._turn_id
        request_context[TRANSCRIPT_RECORDING_READY_KEY] = False
        if store is not None:
            request_context[TURN_COMMIT_KEY] = {}
        self._ordinals: dict[str, int] = {}
        self._started = False
        self._finished = False
        self._degraded = False
        self.applied_context: set[str] = set()
        self._display_rows: set[str] = set()  # stored by record_row
        # Inputs of this turn whose row another turn already has.
        self._stored_elsewhere: set[str] = set()

    def _reserve_ordinal(self, message_id: str) -> int:
        """Keep the first position across retries and display-to-steer changes."""
        return self._ordinals.setdefault(message_id, len(self._ordinals))

    async def record_row(self, message: Message) -> None:
        """Reserve a stable position for a display row, even across edits.

        A row that was not stored raises, so that the caller can try again.
        The turn does not depend on the row and goes on recording.
        """
        if not self.ready and message.id not in self._ordinals:
            raise RuntimeError("transcript_unavailable")
        ordinal = self._reserve_ordinal(message.id)
        if not message.content:
            return
        await run_sync_io(
            self._store.upsert_message,
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            turn_id=self._turn_id,
            message=message,
            ordinal=ordinal,
        )
        self._display_rows.add(message.id)
        message.metadata = {
            **(message.metadata or {}),
            "qwenpaw_transcript_position": {
                "turn_id": self._turn_id,
                "ordinal": ordinal,
            },
        }

    @property
    def turn_id(self) -> str:
        return self._turn_id

    @property
    def ready(self) -> bool:
        return self._started and not self._degraded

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
        await run_sync_io(self._store.fail_turn, **identity, error=error)
        self._finished = True

    async def apply_steers(self, messages: list[Message]) -> None:
        """Assign transcript positions and commit the batch before publication."""
        if self._store is None or not self.ready:
            raise RuntimeError("transcript_unavailable")
        batch = []
        for message in messages:
            ordinal = self._reserve_ordinal(message.id)
            if (
                isinstance(message, ModelInput)
                and message.recorded
                and message.id not in self._display_rows
            ):
                # Reserve its live position before any later typed correction
                # in this batch. The persistent row stays in its original turn.
                self._stored_elsewhere.add(message.id)
                continue
            # A display row of this turn becomes the correction in its place.
            message.metadata = {
                **dict(message.metadata or {}),
                "qwenpaw_transcript_position": {
                    "turn_id": self._turn_id,
                    "ordinal": ordinal,
                },
            }
            # One Console retry key per submission, on its first message.
            input_id = (
                message.metadata.get("client_message_id")
                if self._channel == "console"
                else None
            )
            batch.append((message, ordinal, input_id))
        await run_sync_io(
            self._store.apply_steers,
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            turn_id=self._turn_id,
            messages=batch,
        )

    def _start_turn(self, **kwargs: Any) -> None:
        # The caller can be cancelled while SQLite commits on the I/O thread.
        # Only the recorder that actually created the turn may settle it.
        self._store.start_turn(**kwargs)
        self._started = True

    async def start(self) -> None:
        """Create the turn and persist its incoming display messages."""
        if self._store is None or self._started or self._degraded:
            return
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
        replacement = await self._replacement_position()
        if self._degraded:
            return
        await self._write(
            self._start_turn,
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            turn_id=self._turn_id,
            replaces_turn_id=replacement[0] if replacement else None,
            replaces_from_ordinal=replacement[1] if replacement else 0,
            **({"harness": self._harness} if self._harness else {}),
            **(
                {"claim_delivery": True}
                if self._harness and self._channel == "console"
                else {}
            ),
        )
        if self._degraded:
            return
        for message in getattr(self._request, "input", None) or []:
            if isinstance(message, ModelInput) and message.recorded:
                continue
            if isinstance(message, Message):
                await self._record_message(message)
        self._request.request_context[
            TRANSCRIPT_RECORDING_READY_KEY
        ] = not self._degraded

    @property
    def superseded(self) -> bool:
        inbox = RunInbox.for_request(self._request)
        return inbox is not None and inbox.superseded

    async def observe(self, value: Any) -> None:
        """Record normalized message snapshots and terminal responses."""
        replay_receipt.set(None)
        if not self._started or self._degraded:
            return
        if isinstance(value, Message):
            ordinal = self._reserve_ordinal(value.id)
            value.metadata = {
                **dict(value.metadata or {}),
                "qwenpaw_transcript_position": {
                    "turn_id": self._turn_id,
                    "ordinal": ordinal,
                    **({"harness": self._harness} if self._harness else {}),
                },
            }
            if value.id in self._stored_elsewhere:
                return  # only the live view needs its place in this turn
            replay_receipt.set(
                ReplayReceipt(
                    self._store,
                    self._session_id,
                    self._user_id,
                    self._channel,
                    self._turn_id,
                    value.id,
                    ordinal,
                    getattr(value, "sequence_number", 0) or 0,
                    False,
                ),
            )
            if value.content and value.status != RunStatus.InProgress:
                await self._record_message(value)
            return
        if not isinstance(value, AgentResponse):
            return
        terminal = _TERMINAL_STATUS.get(value.status)
        if terminal is not None:
            if terminal == "cancelled" and self.superseded:
                value.metadata = {
                    **(value.metadata or {}),
                    "cancel_reason": "send_now",
                }
            messages = []
            for message in value.output:
                if not message.content or message.id in self._stored_elsewhere:
                    continue
                messages.append((message, self._reserve_ordinal(message.id)))
            await self.finish(
                terminal,
                messages=messages,
                error=self._normalized_error(
                    getattr(value, "error", None),
                ),
                finished_at=value.completed_at,
            )
            if not self._degraded:
                identity = {"turn_id": self._turn_id}
                if self._harness:
                    identity["harness"] = self._harness
                # Empty failures have no message to carry the reply identity.
                if not value.output:
                    value.metadata = {**(value.metadata or {}), **identity}
                for message in value.output:
                    if message.id not in self._ordinals:
                        continue
                    message.metadata = {
                        **dict(message.metadata or {}),
                        "qwenpaw_transcript_position": {
                            **identity,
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
        if status == "cancelled" and self.superseded and not error:
            # Keep the cancellation code in the existing terminal detail.
            error = {"code": "send_now"}
        context = self._request.request_context
        pending = context.get(TURN_COMMIT_KEY, {})
        # A replacement that did not complete replaces nothing: the context
        # staged for it would take out the answer that is still shown. A
        # session that no user opened in the Console names no Harness, and
        # commits what it staged, as it always did.
        discarded = False
        if (
            self._harness
            and status != "completed"
            and context.get(REGENERATE_FROM)
        ):
            discarded = pending.pop("runtime", None) is not None
        elif status != "completed" and pending.get("handoff"):
            # The built-in agent is handed again what a turn that did not
            # complete was handed. The copy this turn staged is not saved,
            # by whichever path the turn staged its context.
            staged = (pending.get("runtime") or {}).get("state") or {}
            drop_handoff(staged.get("agent") or {}, pending["handoff"])
        runtime = pending.get("runtime")
        if runtime is not None and self.applied_context:
            runtime = {
                **runtime,
                "applied_context": tuple(self.applied_context),
            }
        await self._write(
            self._store.commit_turn,
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            turn_id=self._turn_id,
            status=status,
            error=error,
            finished_at=finished_at,
            messages=messages or [],
            runtime=runtime,
            usage=pending.get("usage"),
            keep_context_usage=discarded,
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
        ordinal = self._reserve_ordinal(message.id)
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

    async def _replacement_position(self) -> tuple[str, int] | None:
        if self._store is None:
            return None
        request_context = getattr(self._request, "request_context", None) or {}
        target = request_context.get(REGENERATE_FROM)
        if not target:
            return None
        # A session that no user opened in the Console names no Harness. Its
        # target is looked for among all its turns and may be missing, as it
        # always was. Only the built-in agent takes a turn up again from a
        # correction that was sent while the turn ran.
        position = await self._write(
            self._store.find_message_position,
            session_id=self._session_id,
            user_id=self._user_id,
            channel=self._channel,
            **regeneration_target_ids(target),
            latest_only=bool(self._harness),
            questions_only=self._harness not in (None, "qwenpaw"),
        )
        if not position and self._harness:
            raise ValueError(
                "The regeneration target is no longer the last turn",
            )
        return position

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
        regeneration_target = request_context.get(REGENERATE_FROM)
        client_id = None
        for message in getattr(request, "input", None) or []:
            metadata = getattr(message, "metadata", None) or {}
            client_id = metadata.get(QWENPAW_CLIENT_MESSAGE_ID_KEY)
            if client_id:
                break
        stable = submission_turn_id(request_context, client_id)
        if stable:
            return stable
        if regeneration_target:
            if isinstance(regeneration_target, dict):
                target_id = regeneration_target.get("message_id")
            else:
                target_id = regeneration_target
            return f"regenerate:{client_id or target_id or 'turn'}:{uuid.uuid4().hex}"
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
