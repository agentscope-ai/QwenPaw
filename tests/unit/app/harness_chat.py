# -*- coding: utf-8 -*-
"""A stored chat whose turns were answered by different Harnesses."""

from functools import partial
from uuid import uuid4

from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.schemas import DataContent, Message, TextContent

CHAT = dict(session_id="chat", user_id="owner", channel="console")


def said(text, role="user", *uploads):
    content = [TextContent(text=text), *uploads]
    return Message(role=role, content=content).completed()


def called(name, arguments, call_id):
    data = {"name": name, "arguments": arguments, "call_id": call_id}
    return Message(
        role="assistant",
        type="plugin_call",
        content=[DataContent(data=data)],
    ).completed()


def returned(name, output, call_id, **status):
    data = {"name": name, "output": output, "call_id": call_id, **status}
    return Message(
        role="tool",
        type="plugin_call_output",
        content=[DataContent(data=data)],
    ).completed()


def fork(chat, turn=None, source=CHAT, name="copy"):
    """Copy a chat up to one of its turns, or whole, and say who the copy is."""
    copy = dict(CHAT, session_id=name)
    chats = {
        **{"source_" + key: value for key, value in source.items()},
        **{"target_" + key: value for key, value in copy.items()},
        "target_storage_id": uuid4().hex,
    }
    if turn is None:
        chat.catalog.clone_session(**chats)
        return copy
    chat.catalog.fork_at_turn(
        **chats,
        source_chat_id=source["session_id"],
        turn_id=turn,
        native_context=True,
    )
    return copy


class HarnessChat:
    """Write turns in short form. Any other call goes to this chat's record."""

    def __init__(self, path):
        self.catalog = TranscriptCatalog(path)

    def __getattr__(self, name):
        return partial(getattr(self.catalog, name), **CHAT)

    def resume(self, harness="codex"):
        return self.harness_resume_state(harness=harness)

    def begin(self, turn, harness, *messages, dispatch=None, **start):
        """Text is a question, then its answers. ``dispatch`` marks it sent."""
        self.start_turn(turn_id=turn, harness=harness, **start)
        for ordinal, message in enumerate(messages):
            if isinstance(message, str):
                message = said(message, "assistant" if ordinal else "user")
            self.upsert_message(turn_id=turn, ordinal=ordinal, message=message)
        if dispatch is not None:
            self.record_delivery(
                turn_id=turn,
                phase="dispatch",
                data={"harness": harness, **dispatch},
            )

    def native(self, turn, harness, kind, thread=None, **data):
        """Record what the plugin reported about its own thread."""
        data["provider"] = harness
        data["external_session_id"] = thread or harness + "-1"
        self.record_provider_fact(turn_id=turn, kind=kind, data=data)

    def bind(self, turn, harness, receipt, **data):
        """Record the native thread of a turn, and the receipt it ended with."""
        self.native(turn, harness, "session_bound", **data)
        data["boundary_id"] = receipt
        self.native(turn, harness, "turn_boundary", **data)

    def end(self, turn, status, **result):
        self.finish_turn(turn_id=turn, status=status, **result)

    def write(self, turn, harness, *messages, cwd=None, legacy=False, **start):
        """Record one completed turn."""
        self.begin(turn, None if legacy else harness, *messages, **start)
        if harness != "qwenpaw":
            place = {"namespace": "account", "cwd": str(cwd)} if cwd else {}
            self.bind(turn, harness, turn + "-done", **place)
        self.end(turn, "completed")
