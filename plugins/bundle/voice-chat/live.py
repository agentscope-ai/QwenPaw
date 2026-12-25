# -*- coding: utf-8 -*-
"""DashScope Qwen-Audio-Live.

Live listens, speaks and decides when to delegate. A delegation hands over
the transcript since the previous one, never a task that Live summarized.
"""

import logging
from typing import Any, Literal, NamedTuple

from agentscope import realtime as rt
from agentscope.credential import DashScopeCredential

from worker import (
    DelegationEvent,
    LiveErrorEvent,
    LiveModel,
    UserSpeechEvent,
    VoiceWorker,
    as_id,
    is_time,
    new_id,
)

logger = logging.getLogger(__name__)

_RECEIPTS = {
    "session.thinking.appended": "thinking",
    "session.commentary.appended": "commentary",
    "session.instruction.appended": "instruction",
    "session.instructions.appended": "instruction",
}
# What DashScope says it wrote for a delegation. The last one is its own
# timeout, not a result of the chat. Only these words are ever recorded.
_WRITTEN = ("thinking", "commentary", "instruction", "execution_error")


class SnapshotDelegationEvent(DelegationEvent):
    """A delegation, and where the latest user words it knows came from."""

    source: Literal["", "asr", "frontend"] = ""
    end_ms: int | float | None = None  # when that speech ended


class ReceiptEvent(rt.ModelEvent):
    """What the provider did with a feedback, without its content."""

    stage: Literal["received", "written"]
    channel: str = ""
    category: str = ""
    delegation_id: str = ""
    client_event_id: str = ""


class DashScopeLiveModel(LiveModel):
    class Parameters(LiveModel.Parameters):
        url: str = (
            "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
            "?model=qwen-audio-3.1-live"
        )

    type = "dashscope_live"
    started = "session.updated"
    websocket_options = {
        "open_timeout": 12,
        "close_timeout": 1,
        "max_size": 2**23,
    }
    unique_audio_ids = False

    def _url(self) -> str:
        return self.parameters.url

    def _start(self, instructions: str) -> dict:
        return {
            "type": "session.update",
            "session": {
                "model": self.model,
                "turn_detection": {"type": "duplex"},
                "delegation": {"type": "client"},
                "modalities": ["text", "audio"],
                "instructions": instructions,
            },
        }

    def _accept(self, data: dict) -> None:
        turn = (data.get("session") or {}).get("turn_detection")
        if turn and turn.get("type") != "duplex":
            raise RuntimeError("Model did not accept full duplex")

    async def _send(self, type: str, **fields: Any) -> None:
        # pylint: disable=redefined-builtin
        await super()._send(
            type,
            **{"event_id": new_id("event_"), **fields},
        )

    async def push_text(self, text: str, *, event_id: str = "") -> None:
        """Add a user message. It asks for no response."""
        await self._send(
            "session.item.create",
            event_id=event_id or new_id("event_"),
            item={
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": text}],
            },
        )

    async def send_delegation_result(
        self,
        delegation_id: str,
        content: str,
        *,
        event_id: str = "",
    ) -> None:
        if not delegation_id:
            raise ValueError("A delegation ID is required")
        await self.append(
            "commentary",
            content,
            event_id=event_id or new_id("event_"),
            delegation_id=delegation_id,
        )

    async def send_session_result(
        self,
        content: str,
        *,
        event_id: str = "",
    ) -> None:
        """Return a result without a delegation.

        DashScope refuses an empty ID, so the field is left out.
        """
        await self.append(
            "commentary",
            content,
            event_id=event_id or new_id("event_"),
        )

    async def send_progress(
        self,
        delegation_id: str,
        content: str,
        *,
        event_id: str = "",
    ) -> None:
        """In tests, a delegation that got an approval notice as commentary
        never spoke the result that followed it."""
        await self.append(
            "thinking",
            content,
            event_id=event_id or new_id("event_"),
            delegation_id=delegation_id,
        )

    async def send_instruction(
        self,
        delegation_id: str,
        content: str,
        *,
        event_id: str = "",
    ) -> None:
        await self.append(
            "instruction",
            content,
            event_id=event_id or new_id("event_"),
            delegation_id=delegation_id,
        )

    def _parse_other(self, data: dict) -> rt.ModelEvent | None:
        if data.get("type") != "session.delegation.created":
            return self._receipt(data)
        reply = as_id(data.get("delegation_id"))
        if not reply:
            return None
        source, end = self._snapshot(data)
        return SnapshotDelegationEvent(
            delegation_id=reply,
            event_id=as_id(data.get("event_id")),
            source=source,
            end_ms=end,
        )

    @staticmethod
    def _snapshot(event: dict) -> tuple[str, float | None]:
        """Where the latest user words came from, and when speech ended.

        This only tells whether they are from before a mute, how long to wait
        for a transcript, and which transcript it is, as both have the same
        end. Typed text has none to wait for. The words of the snapshot and
        of its summary are never used.
        """
        for part in reversed([event, *(event.get("supplements") or [])]):
            context = part.get("context") if isinstance(part, dict) else None
            rows = context.get("messages") if isinstance(context, dict) else ()
            for row in reversed(rows if isinstance(rows, list) else ()):
                if (
                    isinstance(row, dict)
                    and row.get("role") == "user"
                    and row.get("source") in ("asr", "frontend")
                ):
                    source, end = row["source"], row.get("audio_end_ms")
                    timed = source == "asr" and is_time(end)
                    return source, end if timed else None
        return "", None

    @staticmethod
    def _receipt(data: dict) -> ReceiptEvent | None:
        kind, inner = data.get("type"), data.get("event")
        inner = inner if isinstance(inner, dict) else {}
        fields = {
            "delegation_id": as_id(
                inner.get("delegation_id") or data.get("delegation_id"),
            ),
            "client_event_id": as_id(
                data.get("client_event_id") or inner.get("client_event_id"),
            ),
        }
        if kind in _RECEIPTS:
            return ReceiptEvent(
                stage="received",
                channel=_RECEIPTS[kind],
                **fields,
            )
        if (
            kind == "response.event"
            and inner.get("stage") == "feedback.written"
        ):
            written = inner.get("kind")
            return ReceiptEvent(
                stage="written",
                category=written if written in _WRITTEN else "",
                **fields,
            )
        return None


class _Pending(NamedTuple):
    """A delegation that arrived before the speech it was made from."""

    end: float
    reply: str
    event: str


class LiveWorker(VoiceWorker):
    def __init__(self) -> None:
        super().__init__()
        self._end: float = -1  # end of the latest user transcript
        self._latest = ""  # and its ID
        # Speech up to here is known to be from before the latest mute. It
        # never goes back. The time of the mute itself is not known.
        self._muted_end: float = -1
        self._pending: list[_Pending] = []

    def _build_model(self, params: dict) -> DashScopeLiveModel:
        name, url = params["model"], self.config.get("url")
        return DashScopeLiveModel(
            model=name,
            credential=DashScopeCredential(api_key=self._key),
            parameters=DashScopeLiveModel.Parameters(
                **({"url": url} if url else {}),
            ),
            model_card=rt.RealtimeModelCard(
                name=name,
                label=name,
                input_sample_rate=16000,
                output_sample_rate=24000,
            ),
        )

    async def _mute(self) -> None:
        # A delegation that waits names speech from before this point,
        # whose transcript may only come once the microphone is on again.
        self._before_mute(self._end, *(item.end for item in self._pending))
        self._drop_pending()
        await super()._mute()

    def _before_mute(self, *ends: float) -> None:
        self._muted_end = max(self._muted_end, *ends)

    async def stop(self) -> None:
        self._drop_pending()
        await super().stop()

    def _drop_pending(self) -> None:
        if self._pending:
            logger.warning(
                "voice: %d delegations not submitted, transcript never came",
                len(self._pending),
            )
            for item in self._pending:
                self._trace("handoff.retired", ref=item.reply)
                self._signal("delegation.dropped", event_id=item.event)
            self._pending.clear()

    def _delegate(self, event: SnapshotDelegationEvent) -> None:
        reply, end = event.delegation_id, event.end_ms
        self._trace("delegation.created", ref=reply)
        ident = event.event_id or new_id("event_")
        typed = event.source == "frontend"  # which a mute does not make old
        if self._muted and end is not None:
            self._before_mute(end)  # no audio is sent while muted
        if not typed and (
            self._muted or (end is not None and end <= self._muted_end)
        ):
            logger.info("voice: delegation from before the mute ignored")
            self._trace("handoff.retired", ref=reply)
            return
        self._announce(reply, ident)
        if end is not None and end > self._end:
            self._pending.append(_Pending(end, reply, ident))
            self._trace("handoff.pending", ref=reply)
        else:
            # Its speech is here. With nothing new it was already handed over.
            # An end before the newest speech does not prove a stale event:
            # nothing says that the snapshot has the speech that caused it.
            # As in Codex, the event then takes all there is, once.
            self._hand_over(
                reply,
                ident,
                repeated=typed or end is not None,
                source=self._source(end),
            )

    def _source(self, end: float | None) -> str:
        """The latest transcript, if it ends exactly where the snapshot does.

        An older snapshot may not have the speech that caused the event.
        """
        return self._latest if end == self._end else ""

    def _heard(self, event: UserSpeechEvent) -> None:
        ident = event.item_id or new_id("asr_")
        text, start, end = event.text, event.start_ms, event.end_ms
        newest = end is None or end > self._end
        if end is not None and end > self._end:
            self._end, self._latest = end, ident
        if self._muted:
            self._before_mute(self._end)
        if self._muted or (end is not None and end <= self._muted_end):
            # Said before the mute. The chat keeps it, but as a record only.
            # A transcript that ends later counts as new, also if it began
            # before the mute, as its text cannot be split.
            self._emit_final(ident, text, self._generation - 1)
            return
        ready = [item for item in self._pending if item.end <= self._end]
        self._pending = [item for item in self._pending if item not in ready]
        for item in list(ready):
            if end != item.end and not (
                start is not None and start <= item.end
            ):
                # Passing its time ends the wait, but only a transcript that
                # covers that time shows that its own words arrived. Other
                # speech must not stand in for them.
                self._hand_over(item.reply, item.event, missing=True)
                ready.remove(item)
        if text.strip():
            if newest:
                self._said("voice", end)
            self._transcript.finish("user", text, ident)
            self._emit_final(ident, text, self._generation)
        for item in ready:
            source = self._source(item.end)
            self._hand_over(
                item.reply,
                item.event,
                repeated=True,
                source=source,
            )
        self._emit_completed()

    def _failed(self, event: LiveErrorEvent) -> None:
        message = self._safe(event.message)
        closed = "delegation is closed" in message.lower()
        self._client.drop(
            ident=event.client_event_id,
            reply=event.delegation_id if closed else "",
        )
        self._trace(
            "provider.error",
            ref=event.delegation_id,
            receipt=event.client_event_id,
            delegation_closed=closed,
        )
        if closed:
            message = self._text(
                "本次语音回复已结束，请在聊天中查看结果。",
                "Voice reply ended. Check the chat for the result.",
            )
        self._emit("notice", message=message)

    def _on_other(self, event: rt.ModelEvent) -> None:
        """Note what the provider did with a feedback.

        That it was written names no answer, only its delegation.
        """
        if isinstance(event, ReceiptEvent):
            if event.stage == "received":
                self._client.accept(event.client_event_id)
            fields = {"channel": event.channel, "category": event.category}
            self._trace(
                "feedback." + event.stage,
                ref=event.delegation_id,
                receipt=event.client_event_id,
                **{name: value for name, value in fields.items() if value},
            )
