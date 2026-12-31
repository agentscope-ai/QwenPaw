# -*- coding: utf-8 -*-
"""Project recorded model output for live readers, history and replay."""

from collections.abc import Iterator

from ..agents.context.scroll.serialize import (
    HeadlineDeltaState,
    flush_headline_delta,
    has_headline_marker,
    strip_headline,
    strip_headline_delta,
)
from ..schemas import (
    AgentResponse,
    Message,
    Role,
    RunStatus,
    TextContent,
    TextSegment,
)


def visible_text(text: str, role: str | None) -> str:
    """Project one complete raw text block without touching other authors."""
    return (strip_headline(text) or "") if role == Role.ASSISTANT else text


def _visible_part(part: TextContent) -> TextContent:
    text = visible_text(part.text, Role.ASSISTANT)
    if text == part.text:
        return part
    return part.model_copy(update={"text": text})


def visible_message(message: Message) -> Message:
    """Keep block positions and live segment identity without editing history."""
    if message.role != Role.ASSISTANT:
        return message
    content = [
        _visible_part(part) if isinstance(part, TextContent) else part
        for part in message.content
    ]
    # An in-progress envelope may acquire more blocks after it is published.
    if message.status == RunStatus.InProgress or any(
        new is not old for new, old in zip(content, message.content)
    ):
        return message.model_copy(update={"content": content})
    return message


def visible_replay_message(payload: str) -> str:
    """Avoid decoding large tool results in the usual marker-free case."""
    if not has_headline_marker(payload):
        return payload
    message = Message.model_validate_json(payload)
    visible = visible_message(message)
    return payload if visible is message else visible.model_dump_json()


def error_summary(value: object) -> dict[str, str] | None:
    """Retain the failure code without exception text or diagnostic paths."""
    if not value:
        return None
    if isinstance(value, dict):
        return {"code": str(value.get("code") or "error"), "message": ""}
    return {"code": type(value).__name__, "message": ""}


async def review_output(stream, publish):
    """Keep private review steps out of the live stream and transcript."""
    async for event in stream:
        if isinstance(event, AgentResponse):
            update: dict[str, object] = {"output": []}
            if error := getattr(event, "error", None):
                update["error"] = error_summary(error)
            elif event.status == RunStatus.Completed and await publish():
                answer = event.final_answer
                if answer and visible_message(answer).text_content.strip():
                    update["output"] = [answer]
                    yield answer
                else:
                    update["status"] = RunStatus.Failed
                    update["error"] = {"code": "missing_answer", "message": ""}
            yield event.model_copy(update=update)


class VisibleOutput:
    """One execution's public events, with independent partial text blocks."""

    def __init__(self) -> None:
        self._blocks: dict[
            tuple[str, int],
            tuple[HeadlineDeltaState, TextSegment | None],
        ] = {}

    def _flush(self, key: tuple[str, int]) -> Iterator[TextContent]:
        block = self._blocks.pop(key, None)
        if block is None:
            return
        state, segment = block
        if text := flush_headline_delta(state):
            msg_id, index = key
            tail = TextContent(
                msg_id=msg_id,
                index=index,
                delta=True,
                text=text,
            )
            tail._segment = segment
            yield tail

    def events(self, event: object) -> Iterator[object]:
        if isinstance(event, TextContent):
            key = (event.msg_id or "", event.index or 0)
            if not event.delta:
                # A final block closes before its enclosing message.
                yield from self._flush(key)
                yield _visible_part(event)
                return
            block = self._blocks.get(key)
            text, state = strip_headline_delta(
                event.text,
                state=block[0] if block else None,
            )
            self._blocks[key] = state, event._segment
            if text != event.text:
                event = event.model_copy(update={"text": text})
            yield event
        elif isinstance(event, Message):
            if event.status != RunStatus.InProgress:
                for key in list(self._blocks):
                    if key[0] == event.id:
                        yield from self._flush(key)
            yield visible_message(event)
        elif isinstance(event, AgentResponse):
            if event.status != RunStatus.InProgress:
                for key in list(self._blocks):
                    yield from self._flush(key)
            output = [visible_message(message) for message in event.output]
            yield event.model_copy(update={"output": output})
        else:
            yield event
