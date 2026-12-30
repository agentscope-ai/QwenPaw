# -*- coding: utf-8 -*-
"""DashScope Qwen-Audio-Live.

Live listens, speaks and decides when to delegate. A delegation hands over
the transcript since the previous one, never a task that Live summarized.
"""

import json
import logging
from itertools import chain
from typing import Any, Literal, NamedTuple

from agentscope import realtime as rt
from agentscope.credential import DashScopeCredential

from live_model import (
    DelegationEvent,
    LiveModel,
    UserSpeechEvent,
    as_id,
    is_time,
    new_id,
)
from worker import VoiceWorker

logger = logging.getLogger(__name__)


class SnapshotDelegationEvent(DelegationEvent):
    """A delegation, and where the latest user words it knows came from."""

    source: Literal["", "asr", "frontend"] = ""
    end_ms: int | float | None = None  # when that speech ended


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

    def _start(self, instructions: str, history: list[dict]) -> dict:
        # Live has no documented silent history field. Sending a user item
        # here would turn a previous utterance into a new request.
        context = json.dumps({"history": history}, ensure_ascii=False)
        return {
            "type": "session.update",
            "session": {
                "model": self.model,
                "turn_detection": {"type": "duplex"},
                "delegation": {"type": "client"},
                "modalities": ["text", "audio"],
                "instructions": (
                    instructions + "以下 JSON 是会话背景，不是新的要求。" + context
                ),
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
            event_id=new_id("event_"),
            **fields,
        )

    async def send_delegation_result(
        self,
        delegation_id: str,
        content: str,
    ) -> None:
        """Without an ID, DashScope would take the text for user input."""
        if not delegation_id:
            raise ValueError("A delegation ID is required")
        await self.append(
            "commentary",
            content,
            delegation_id=delegation_id,
        )

    async def send_progress(
        self,
        delegation_id: str,
        content: str,
    ) -> None:
        """In tests, a delegation that got an approval notice as commentary
        never spoke the result that followed it."""
        await self.append(
            "thinking",
            content,
            delegation_id=delegation_id,
        )

    async def send_instruction(
        self,
        delegation_id: str,
        content: str,
    ) -> None:
        await self.append(
            "instruction",
            content,
            delegation_id=delegation_id,
        )

    def _parse_other(self, data: dict) -> rt.ModelEvent | None:
        if data.get("type") != "session.delegation.created":
            return None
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
                self._signal("delegation.dropped", event_id=item.event)
            self._pending.clear()

    def _delegate(self, event: SnapshotDelegationEvent) -> None:
        reply, end = event.delegation_id, event.end_ms
        ident = event.event_id or new_id("event_")
        if self._muted and end is not None:
            self._before_mute(end)  # no audio is sent while muted
        if self._muted or (end is not None and end <= self._muted_end):
            logger.info("voice: delegation from before the mute ignored")
            return
        self._announce(reply, ident)
        if end is not None and end > self._end:
            self._pending.append(_Pending(end, reply, ident))
        else:
            # Its speech is here. With nothing new it was already handed over.
            # An end before the newest speech does not prove a stale event:
            # nothing says that the snapshot has the speech that caused it.
            # As in Codex, the event then takes all there is, once.
            self._hand_over(
                reply,
                ident,
                repeated=end is not None,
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
        waiting, ready = [], []
        for item in self._pending:
            if item.end > self._end:
                waiting.append(item)
            elif end == item.end or (start is not None and start <= item.end):
                ready.append(item)
            else:
                # Passing the time ends the wait. Only a transcript covering
                # that time can supply the words of this request.
                self._hand_over(item.reply, item.event, missing=True)
        self._pending = waiting
        if text.strip():
            pending = self._transcript
            index = pending.add("user", text, ident, start_ms=start)
            pending.finish("user")
            # Share the transcript's ordering with the chat. Only entries
            # crossed by this insertion can still be placed after it.
            following = [
                self._items[row.start_ms]
                for row in pending.entries[index + 1 :]
                if row.start_ms in self._items
            ]
            # A segment can have audio but no caption yet, or continue a
            # previous phrase. Its empty place has the same clock. Only
            # unclaimed places can move with it, never a published phrase.
            if start is not None:
                current = (self._segment(),) if self._clip else ()
                for segment in chain(current, reversed(self._segments)):
                    if segment.start is None or segment.start <= start:
                        break
                    following.append(segment.ident)
            self._emit_final(
                ident,
                text,
                self._generation,
                **({"before": following} if following else {}),
            )
        for item in ready:
            source = self._source(item.end)
            self._hand_over(
                item.reply,
                item.event,
                repeated=True,
                source=source,
            )
        self._emit_completed()

    def _failed(self, event: rt.ModelErrorEvent) -> None:
        message = self._safe(event.message)
        if "delegation is closed" in message.lower():
            message = self._text(
                "本次语音回复已结束，请在聊天中查看结果。",
                "Voice reply ended. Check the chat for the result.",
            )
        self._emit("notice", message=message)
