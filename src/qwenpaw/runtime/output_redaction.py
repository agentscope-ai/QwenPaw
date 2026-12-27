# -*- coding: utf-8 -*-
"""Apply credential masking before publishing or recording a chat event."""

from __future__ import annotations

from typing import Any

from ..schemas import (
    AgentResponse,
    DataContent,
    Message,
    RefusalContent,
    Role,
    RunStatus,
    TextContent,
)
from ..security.secret_redaction import (
    SecretTextStream,
    redact_text,
    redact_tool_value,
)


class OutputRedactor:
    """Redact the published chat events for one turn."""

    def __init__(self, *, retain_text_tail: bool = False) -> None:
        self._retain_text_tail = retain_text_tail
        self._streams: dict[
            tuple[str | None, int | None],
            SecretTextStream,
        ] = {}

    def redact(self, event: Any) -> Any:
        if isinstance(event, Message):
            return self._message(event)
        if isinstance(event, AgentResponse):
            updates: dict[str, Any] = {
                "output": [self._message(message) for message in event.output],
            }
            error = getattr(event, "error", None)
            if isinstance(error, dict) and isinstance(
                error.get("message"),
                str,
            ):
                updates["error"] = {
                    **error,
                    "message": redact_text(error["message"]),
                }
            return event.model_copy(update=updates)
        return self._content(event, streaming=True)

    def _message(self, message: Message) -> Message:
        if message.role == Role.USER or not message.content:
            return message
        return message.model_copy(
            update={
                "content": [self._content(part) for part in message.content],
            },
        )

    def _content(self, part: Any, *, streaming: bool = False) -> Any:
        if isinstance(part, TextContent):
            if streaming:
                text = self._redact_text_delta(part, part.text)
            else:
                text = redact_text(part.text)
            output = part.model_copy(update={"text": text})
            if self._retain_text_tail and streaming and part.delta:
                stream = self._streams[(part.msg_id, part.index)]
                output._redacted_tail = stream.pending_text()
            return output
        if isinstance(part, RefusalContent):
            refusal = (
                self._redact_text_delta(part, part.refusal)
                if streaming
                else redact_text(part.refusal)
            )
            return part.model_copy(update={"refusal": refusal})
        if isinstance(part, DataContent) and isinstance(part.data, dict):
            data = dict(part.data)
            arguments = data.get("arguments")
            if isinstance(arguments, str) and streaming and part.delta:
                data["arguments"] = self._redact_text_delta(part, arguments)
            elif "arguments" in data:
                if streaming:
                    self._streams.pop((part.msg_id, part.index), None)
                data["arguments"] = redact_tool_value(arguments)
            if "output" in data:
                data["output"] = redact_tool_value(
                    data["output"],
                    partial=part.status == RunStatus.InProgress,
                )
            return part.model_copy(update={"data": data})
        return part

    def _redact_text_delta(
        self,
        part: TextContent | DataContent | RefusalContent,
        text: str,
    ) -> str:
        key = (part.msg_id, part.index)
        if not part.delta:
            self._streams.pop(key, None)
            return redact_text(text)
        stream = self._streams.get(key)
        if stream is None:
            stream = self._streams[key] = SecretTextStream()
        return stream.push(text)
