# -*- coding: utf-8 -*-
"""Unit tests for qwenpaw.app.channels.renderer + streaming chunk splitting.

Covers:
- RenderStyle configuration & MessageRenderer.message_to_parts
- parts_to_text merging (text + media fallback)
- Streaming chunk splitting behavior (historical issue:
  multi-segment streaming merged → fixed via content_index split in
  BaseChannel._on_stream_content_delta).
"""

from __future__ import annotations

# pylint: disable=protected-access,redefined-outer-name,unused-argument,use-implicit-booleaness-not-comparison,unused-import  # noqa: E501

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from qwenpaw.app.channels.renderer import (
    MessageRenderer,
    RenderStyle,
    ChannelDisplayConfig,
    _fmt_code_block,
    _fmt_tool_call,
    _fmt_tool_output_label,
)
from qwenpaw.app.visible_output import VisibleOutput, visible_message
from qwenpaw.schemas import (
    AgentRequest,
    AudioContent,
    Event,
    ContentType,
    DataContent,
    FileContent,
    ImageContent,
    Message,
    MessageType,
    RefusalContent,
    RunStatus,
    TextContent,
    VideoContent,
)

# ---------------------------------------------------------------------------
# Style helpers
# ---------------------------------------------------------------------------


class TestRenderStyle:
    def test_defaults(self):
        s = RenderStyle()
        assert s.supports_markdown
        assert s.supports_code_fence
        assert s.use_emoji
        assert s.display_config.show_tool_details
        assert s.display_config.show_thinking
        assert s.display_config.show_tool_calls
        assert s.display_config.show_tool_results
        assert s.display_config.tool_call_max_length == 200
        assert s.display_config.tool_result_max_length == 500

    def test_custom(self):
        s = RenderStyle(use_emoji=False, supports_markdown=False)
        assert not s.use_emoji
        assert not s.supports_markdown

    @pytest.mark.parametrize(
        ("config", "expected"),
        [
            (
                {
                    "show_tool_calls": "false",
                    "show_tool_results": "true",
                    "tool_call_max_length": "0",
                    "tool_result_max_length": "invalid",
                },
                (False, True, 0, 500),
            ),
            (
                {
                    "show_tool_calls": "invalid",
                    "show_tool_results": None,
                    "tool_call_max_length": -1,
                    "tool_result_max_length": True,
                },
                (True, True, 0, 500),
            ),
        ],
    )
    def test_display_config_from_config_sanitizes_values(
        self,
        config,
        expected,
    ):
        display = ChannelDisplayConfig.from_config(config)
        assert (
            display.show_tool_calls,
            display.show_tool_results,
            display.tool_call_max_length,
            display.tool_result_max_length,
        ) == expected


class TestFormatHelpers:
    def test_fmt_tool_call_emoji_markdown(self):
        s = RenderStyle()
        out = _fmt_tool_call("ls", "-la", s)
        assert "🔧" in out
        assert "**ls**" in out
        assert "```" in out

    def test_fmt_tool_call_no_emoji(self):
        s = RenderStyle(use_emoji=False)
        out = _fmt_tool_call("ls", "-la", s)
        assert "🔧" not in out
        assert "**ls**" in out

    def test_fmt_tool_call_no_markdown(self):
        s = RenderStyle(use_emoji=False, supports_markdown=False)
        out = _fmt_tool_call("ls", "-la", s)
        assert out.startswith("ls\n")

    def test_fmt_tool_call_plain(self):
        s = RenderStyle(
            use_emoji=False,
            supports_markdown=False,
            supports_code_fence=False,
        )
        out = _fmt_tool_call("ls", "-la", s)
        assert out == "ls: -la"

    def test_fmt_tool_output_label_emoji(self):
        s = RenderStyle()
        assert _fmt_tool_output_label("grep", s).startswith("✅ **grep**:")

    def test_fmt_tool_output_label_markdown_only(self):
        s = RenderStyle(use_emoji=False)
        assert _fmt_tool_output_label("grep", s) == "**grep**:"

    def test_fmt_tool_output_label_plain(self):
        s = RenderStyle(use_emoji=False, supports_markdown=False)
        assert _fmt_tool_output_label("grep", s) == "grep:"

    def test_fmt_code_block_with_fence(self):
        s = RenderStyle()
        assert "```" in _fmt_code_block("x", s)

    def test_fmt_code_block_no_fence(self):
        s = RenderStyle(supports_code_fence=False)
        assert "```" not in _fmt_code_block("x", s)


# ---------------------------------------------------------------------------
# MessageRenderer.message_to_parts
# ---------------------------------------------------------------------------


def _mk_message(
    content: list,
    msg_type: MessageType = MessageType.MESSAGE,
) -> Message:
    msg = Message(
        type=msg_type,
        role="assistant",
        content=content,
        status=RunStatus.Completed,
    )
    msg.object = "message"
    return msg


class TestMessageToParts:
    def test_text_content(self):
        r = MessageRenderer()
        msg = _mk_message([TextContent(text="hello")])
        parts = r.message_to_parts(msg)
        assert len(parts) == 1
        assert parts[0].text == "hello"

    def test_refusal_content(self):
        r = MessageRenderer()
        msg = _mk_message(
            [TextContent(text="x"), RefusalContent(refusal="no")],
        )
        parts = r.message_to_parts(msg)
        refusals = [
            p for p in parts if getattr(p, "type", None) == ContentType.REFUSAL
        ]
        assert len(refusals) == 1
        assert refusals[0].refusal == "no"

    def test_headline_only_does_not_send_a_placeholder(self):
        renderer = MessageRenderer()
        for text in ("⟦ internal ⟧", ""):
            message = _mk_message([TextContent(text=text)])
            assert renderer.message_to_parts(visible_message(message)) == []
            if text:
                message.role = "user"
                assert (
                    renderer.message_to_parts(visible_message(message))[0].text
                    == text
                )

    def test_empty_content_with_msg_type_returns_placeholder(self):
        r = MessageRenderer()
        msg = _mk_message([])
        parts = r.message_to_parts(msg)
        assert len(parts) == 1
        assert parts[0].text.startswith("[Message type:")

    def test_image_content_passthrough(self):
        r = MessageRenderer()
        msg = _mk_message([ImageContent(image_url="http://x/a.png")])
        parts = r.message_to_parts(msg)
        assert any(
            getattr(p, "type", None) == ContentType.IMAGE for p in parts
        )

    def test_video_content_passthrough(self):
        r = MessageRenderer()
        msg = _mk_message([VideoContent(video_url="http://x/v.mp4")])
        parts = r.message_to_parts(msg)
        assert any(
            getattr(p, "type", None) == ContentType.VIDEO for p in parts
        )

    def test_audio_content_passthrough(self):
        r = MessageRenderer()
        msg = _mk_message([AudioContent(data="http://x/a.mp3")])
        parts = r.message_to_parts(msg)
        assert any(
            getattr(p, "type", None) == ContentType.AUDIO for p in parts
        )

    def test_file_content_passthrough(self):
        r = MessageRenderer()
        msg = _mk_message([FileContent(file_url="http://x/f.txt")])
        parts = r.message_to_parts(msg)
        assert any(getattr(p, "type", None) == ContentType.FILE for p in parts)

    def test_hidden_thinking_drops_reasoning(self):
        r = MessageRenderer(
            RenderStyle(
                display_config=ChannelDisplayConfig(show_thinking=False),
            ),
        )
        msg = _mk_message([TextContent(text="r")], MessageType.REASONING)
        assert r.message_to_parts(msg) == []

    def test_hidden_thinking_keeps_regular_message(self):
        r = MessageRenderer(
            RenderStyle(
                display_config=ChannelDisplayConfig(show_thinking=False),
            ),
        )
        msg = _mk_message([TextContent(text="hi")], MessageType.MESSAGE)
        parts = r.message_to_parts(msg)
        assert len(parts) == 1

    def test_function_call_can_be_hidden(self):
        r = MessageRenderer(
            RenderStyle(
                display_config=ChannelDisplayConfig(show_tool_calls=False),
            ),
        )
        msg = _mk_message([], MessageType.FUNCTION_CALL)
        assert r.message_to_parts(msg) == []

    def test_tool_call_zero_length_is_unlimited(self):
        r = MessageRenderer(
            RenderStyle(
                display_config=ChannelDisplayConfig(tool_call_max_length=0),
            ),
        )
        args = "x" * 300
        msg = _mk_message(
            [DataContent(data={"name": "tool", "arguments": args})],
            MessageType.PLUGIN_CALL,
        )
        assert args in r.message_to_parts(msg)[0].text

    def test_no_details_uses_placeholder_before_length(self):
        r = MessageRenderer(
            RenderStyle(
                display_config=ChannelDisplayConfig(
                    show_tool_details=False,
                    show_tool_calls=True,
                    tool_call_max_length=0,
                ),
            ),
        )
        msg = _mk_message(
            [DataContent(data={"name": "tool", "arguments": "secret"})],
            MessageType.PLUGIN_CALL,
        )
        text = r.message_to_parts(msg)[0].text
        assert "..." in text
        assert "secret" not in text

    def test_hidden_tool_result_keeps_media(self):
        r = MessageRenderer(
            RenderStyle(
                display_config=ChannelDisplayConfig(show_tool_results=False),
            ),
        )
        msg = _mk_message(
            [
                DataContent(
                    data={
                        "name": "download",
                        "output": [
                            {"type": "text", "text": "hidden"},
                            {
                                "type": "image",
                                "source": {
                                    "type": "url",
                                    "url": "https://example.com/image.png",
                                },
                            },
                        ],
                    },
                ),
            ],
            MessageType.PLUGIN_CALL_OUTPUT,
        )
        parts = r.message_to_parts(msg)
        assert not any(
            getattr(part, "type", None) == ContentType.TEXT for part in parts
        )
        assert any(
            getattr(part, "type", None) == ContentType.IMAGE for part in parts
        )

    def test_hidden_tool_result_drops_internal_tool_media(self):
        """Internal tools (display_to_user=False) withhold media when the
        tool result is hidden."""
        r = MessageRenderer(
            RenderStyle(
                display_config=ChannelDisplayConfig(show_tool_results=False),
                internal_tools=frozenset({"view_image"}),
            ),
        )
        msg = _mk_message(
            [
                DataContent(
                    data={
                        "name": "view_image",
                        "output": [
                            {"type": "text", "text": "hidden"},
                            {
                                "type": "image",
                                "source": {
                                    "type": "url",
                                    "url": "https://example.com/image.png",
                                },
                            },
                        ],
                    },
                ),
            ],
            MessageType.PLUGIN_CALL_OUTPUT,
        )
        assert r.message_to_parts(msg) == []

    def test_no_details_result_uses_placeholder_and_keeps_media(self):
        r = MessageRenderer(
            RenderStyle(
                display_config=ChannelDisplayConfig(
                    show_tool_details=False,
                    show_tool_calls=False,
                    show_tool_results=True,
                    tool_result_max_length=0,
                ),
            ),
        )
        msg = _mk_message(
            [
                DataContent(
                    data={
                        "name": "download",
                        "output": [
                            {"type": "text", "text": "secret"},
                            {
                                "type": "image",
                                "source": {
                                    "type": "url",
                                    "url": "https://example.com/image.png",
                                },
                            },
                        ],
                    },
                ),
            ],
            MessageType.PLUGIN_CALL_OUTPUT,
        )

        parts = r.message_to_parts(msg)
        text = "\n".join(
            getattr(part, "text", "")
            for part in parts
            if getattr(part, "type", None) == ContentType.TEXT
        )
        assert "..." in text
        assert "secret" not in text
        assert any(
            getattr(part, "type", None) == ContentType.IMAGE for part in parts
        )

    def test_hidden_tool_data_in_generic_message_has_no_placeholder(self):
        r = MessageRenderer(
            RenderStyle(
                display_config=ChannelDisplayConfig(show_tool_calls=False),
            ),
        )
        msg = _mk_message(
            [DataContent(data={"name": "tool", "arguments": "secret"})],
            MessageType.MESSAGE,
        )
        assert r.message_to_parts(msg) == []


# ---------------------------------------------------------------------------
# parts_to_text
# ---------------------------------------------------------------------------


class TestPartsToText:
    def test_text_only(self):
        r = MessageRenderer()
        out = r.parts_to_text([TextContent(text="a"), TextContent(text="b")])
        assert "a" in out and "b" in out

    def test_prefix_prepended(self):
        r = MessageRenderer()
        out = r.parts_to_text([TextContent(text="body")], prefix="Bot:")
        assert out.startswith("Bot:")

    def test_image_fallback_annotation(self):
        r = MessageRenderer()
        out = r.parts_to_text(
            [TextContent(text="see"), ImageContent(image_url="u.png")],
        )
        assert "[Image: u.png]" in out

    def test_video_fallback_annotation(self):
        r = MessageRenderer()
        out = r.parts_to_text([VideoContent(video_url="v.mp4")])
        assert "[Video: v.mp4]" in out

    def test_file_fallback_annotation(self):
        r = MessageRenderer()
        out = r.parts_to_text([FileContent(file_url="f.txt")])
        assert "[File: f.txt]" in out

    def test_audio_fallback_annotation(self):
        r = MessageRenderer()
        out = r.parts_to_text([AudioContent(data="x")])
        assert "[Audio]" in out

    def test_refusal_emitted_as_text(self):
        r = MessageRenderer()
        out = r.parts_to_text([RefusalContent(refusal="blocked")])
        assert "blocked" in out


# ---------------------------------------------------------------------------
# Streaming chunk splitting (historical: multi-segment streaming merged)
# ---------------------------------------------------------------------------


@pytest.fixture
def streaming_channel():
    from qwenpaw.app.channels.base import BaseChannel

    class SpyChannel(BaseChannel):
        channel = "test"

        def __init__(self):
            super().__init__(process=MagicMock())
            self.start_calls: list[tuple[str, str]] = []
            self.end_calls: list[tuple[str, str]] = []
            self.delta_calls: list[tuple[str, str]] = []

        async def on_streaming_start(
            self,
            request,
            to_handle,
            event,
            send_meta,
            stream_type,
            accumulated_text: str = "",
        ):
            self.start_calls.append((stream_type, accumulated_text))

        async def on_streaming_end(
            self,
            request,
            to_handle,
            event,
            send_meta,
            stream_type,
            accumulated_text: str = "",
        ):
            self.end_calls.append((stream_type, accumulated_text))

        async def on_streaming_delta(
            self,
            request,
            to_handle,
            event,
            send_meta,
            stream_type,
            accumulated_text: str = "",
        ):
            self.delta_calls.append((stream_type, accumulated_text))

    return SpyChannel()


class TestStreamingChunkSplitting:
    @pytest.mark.asyncio
    async def test_single_segment_accumulates(
        self,
        streaming_channel,
        monkeypatch,
    ):
        # Only subsequent previews depend on elapsed time.
        monkeypatch.setattr(
            "qwenpaw.app.channels.base.time",
            SimpleNamespace(monotonic=lambda: 0.0),
        )
        streaming_channel._STREAM_DELTA_MIN_INTERVAL_S = 1.0
        req = SimpleNamespace(
            user_id="u",
            session_id="console:u",
            channel="console",
        )
        send_meta: dict = {}
        msg_id_to_stream_type = {"m1": "message"}
        buffers = {"message": ""}

        for text in ("hello", " world"):
            await streaming_channel._on_stream_content_delta(
                req,
                "u",
                SimpleNamespace(delta=True, msg_id="m1", index=0, text=text),
                send_meta,
                msg_id_to_stream_type,
                buffers,
            )
            await asyncio.gather(*streaming_channel._stream_flush_tasks)

        assert streaming_channel.delta_calls == [("message", "hello")]
        # No split yet — single segment
        assert streaming_channel.end_calls == []
        assert buffers["message"] == "hello world"

    @pytest.mark.asyncio
    async def test_content_index_change_triggers_split(
        self,
        streaming_channel,
    ):
        """Historical bug: multi-segment streaming merged into one box.

        Fix: when content_index changes mid-stream, finalize the current
        segment via on_streaming_end(accumulated_old) and start a fresh
        segment via on_streaming_start(accumulated='').
        """
        req = SimpleNamespace(
            user_id="u",
            session_id="console:u",
            channel="console",
        )
        send_meta: dict = {}
        msg_id_to_stream_type = {"m1": "message"}
        buffers = {"message": ""}

        output = VisibleOutput()
        for index, text in [
            (0, "hello"),
            (0, " world\n⟦ checkpoint ⟧"),
            (1, "second"),
        ]:
            delta = TextContent(
                delta=True,
                msg_id="m1",
                index=index,
                text=text,
            )
            for event in output.events(delta):
                await streaming_channel._on_stream_content_delta(
                    req,
                    "u",
                    event,
                    send_meta,
                    msg_id_to_stream_type,
                    buffers,
                )

        # First segment finalized with its accumulated text
        assert ("message", "hello world\n") in streaming_channel.end_calls
        # New segment started with empty accumulated text
        assert ("message", "") in streaming_channel.start_calls
        # Buffer reset and now holds only the second segment's text
        assert buffers["message"] == "second"

    @pytest.mark.asyncio
    async def test_hidden_thinking_skips_reasoning_delta(
        self,
        streaming_channel,
    ):
        streaming_channel._display_config.show_thinking = False
        req = SimpleNamespace(
            user_id="u",
            session_id="console:u",
            channel="console",
        )
        send_meta: dict = {}
        msg_id_to_stream_type = {"m1": "reasoning"}
        buffers = {"reasoning": ""}

        # First call seeds the buffer entry for "reasoning"
        consumed = await streaming_channel._on_stream_content_delta(
            req,
            "u",
            SimpleNamespace(delta=True, msg_id="m1", index=0, text="skip me"),
            send_meta,
            msg_id_to_stream_type,
            buffers,
        )
        # Reasoning is filtered: should not accumulate, returns True
        assert consumed is True
        # No flush fired because filter short-circuits before flush
        assert streaming_channel.delta_calls == []
        # Buffer untouched (still empty)
        assert buffers["reasoning"] == ""

    @pytest.mark.asyncio
    async def test_non_delta_event_returns_false(
        self,
        streaming_channel,
    ):
        req = SimpleNamespace(
            user_id="u",
            session_id="console:u",
            channel="console",
        )
        send_meta: dict = {}
        msg_id_to_stream_type = {"m1": "message"}
        buffers = {"message": ""}

        consumed = await streaming_channel._on_stream_content_delta(
            req,
            "u",
            SimpleNamespace(delta=False, msg_id="m1", index=0, text="hi"),
            send_meta,
            msg_id_to_stream_type,
            buffers,
        )
        assert consumed is False
        assert buffers["message"] == ""

    @pytest.mark.asyncio
    async def test_unknown_msg_id_returns_false(
        self,
        streaming_channel,
    ):
        req = SimpleNamespace(
            user_id="u",
            session_id="console:u",
            channel="console",
        )
        send_meta: dict = {}
        msg_id_to_stream_type = {"m1": "message"}
        buffers = {"message": ""}

        consumed = await streaming_channel._on_stream_content_delta(
            req,
            "u",
            SimpleNamespace(delta=True, msg_id="unknown", index=0, text="x"),
            send_meta,
            msg_id_to_stream_type,
            buffers,
        )
        assert consumed is False

    @pytest.mark.asyncio
    async def test_index_change_then_back_does_not_spuriously_split(
        self,
        streaming_channel,
    ):
        """Going back to previous index after a split must not fire an empty
        segment-end. Regression guard for the historical merge issue."""
        req = SimpleNamespace(
            user_id="u",
            session_id="console:u",
            channel="console",
        )
        send_meta: dict = {}
        msg_id_to_stream_type = {"m1": "message"}
        buffers = {"message": ""}

        # First segment, index 0
        await streaming_channel._on_stream_content_delta(
            req,
            "u",
            SimpleNamespace(delta=True, msg_id="m1", index=0, text="a"),
            send_meta,
            msg_id_to_stream_type,
            buffers,
        )
        # Move to index 1 → triggers split
        await streaming_channel._on_stream_content_delta(
            req,
            "u",
            SimpleNamespace(delta=True, msg_id="m1", index=1, text="b"),
            send_meta,
            msg_id_to_stream_type,
            buffers,
        )
        ends_after_first_split = len(streaming_channel.end_calls)

        # Now index 0 again with EMPTY buffer would be a "new" segment;
        # since buffer is non-empty ("b"), it would split again. Confirm
        # split fires only when buffer is non-empty.
        # Move to index 0 → should split again (buffer "b" non-empty)
        await streaming_channel._on_stream_content_delta(
            req,
            "u",
            SimpleNamespace(delta=True, msg_id="m1", index=0, text="c"),
            send_meta,
            msg_id_to_stream_type,
            buffers,
        )
        assert len(streaming_channel.end_calls) == ends_after_first_split + 1
        assert buffers["message"] == "c"


# ---------------------------------------------------------------------------
# CJK emphasis normalization (channel outbound Markdown)
# ---------------------------------------------------------------------------


class TestCjkEmphasisNormalization:
    def test_markdown_channel_repairs_cjk_emphasis(self):
        r = MessageRenderer(RenderStyle(supports_markdown=True))
        msg = _mk_message(
            [TextContent(text="**没有改动任何设置。**所有内容")],
        )
        parts = r.message_to_parts(msg)
        assert parts[0].text == "**没有改动任何设置**。所有内容"

    def test_plain_channel_leaves_text_untouched(self):
        r = MessageRenderer(
            RenderStyle(supports_markdown=False, supports_code_fence=False),
        )
        source = "**没有改动任何设置。**所有内容"
        msg = _mk_message([TextContent(text=source)])
        assert r.message_to_parts(msg)[0].text == source

    def test_code_fence_is_preserved(self):
        r = MessageRenderer()
        source = "```\n**代码。**后\n```"
        msg = _mk_message([TextContent(text=source)])
        assert r.message_to_parts(msg)[0].text == source


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True], ids=["markdown", "card"])
async def test_steered_reply_can_finish_generating_while_native_send_waits(
    streaming_channel,
    monkeypatch,
    card,
):
    from agentscope.event import EventType
    from qwenpaw.runtime.envelope import Envelope

    channel = streaming_channel
    monkeypatch.setattr(channel, "streaming_enabled", card)
    entered, released = asyncio.Event(), asyncio.Event()
    generated = asyncio.Event()
    sent = []
    envelope = Envelope(session_id="one")

    async def execute(_):
        yield Message(
            id="quote-tool",
            role="assistant",
            type=MessageType.PLUGIN_CALL_OUTPUT,
            object="message",
            status=RunStatus.Completed,
            content=[TextContent(text="quote fetched")],
        )
        await entered.wait()
        # This distinct answer finished naturally before steering.
        for status in (RunStatus.InProgress, RunStatus.Completed):
            yield Message(
                id="complete",
                role="assistant",
                object="message",
                status=status,
                content=[
                    TextContent(text="prior answer"),
                    ImageContent(image_url="https://example.test/prior.png"),
                ],
            )
        yield Message(
            id="standalone",
            role="assistant",
            object="message",
            status=RunStatus.Completed,
            content=[TextContent(text="completed without a preview")],
        )
        for block, text in (
            ("stock", "old stock answer"),
            ("lunch", "revised candidate"),
            ("meal", "dinner"),
        ):
            for kind in (EventType.TEXT_BLOCK_DELTA, EventType.TEXT_BLOCK_END):
                async for event in envelope.translate_event(
                    SimpleNamespace(type=kind, block_id=block, delta=text),
                ):
                    yield event
            if block == "stock":
                for kind in (
                    EventType.DATA_BLOCK_START,
                    EventType.DATA_BLOCK_DELTA,
                    EventType.DATA_BLOCK_END,
                ):
                    async for event in envelope.translate_event(
                        SimpleNamespace(
                            type=kind,
                            block_id="image",
                            media_type="image/png",
                            data="YQ==",
                        ),
                    ):
                        yield event
            if block != "meal":
                boundary = [
                    event async for event in envelope.close_input_segment()
                ]
                correction = Message(
                    id=f"change-{block}",
                    role="user",
                    object="message",
                    content=[TextContent(text="change")],
                ).completed()
                envelope.publish_input_boundary(block, boundary)
                envelope.publish_steer(block, correction)
                async for event in envelope.translate_event(
                    SimpleNamespace(type=EventType.HINT_BLOCK, block_id=block),
                ):
                    yield event
        async for event in envelope.finalize():
            yield event
        generated.set()

    async def send(_req, _target, event, _meta):
        for part in event.content:
            value = (
                part.image_url if isinstance(part, ImageContent) else part.text
            )
            sent.append(("send", event.id, value))
        if event.id == "quote-tool":
            entered.set()
            await released.wait()

    def stream_hook(phase):
        async def record(_req, _target, event, _meta, _kind, accumulated_text):
            sent.append(
                (
                    phase,
                    getattr(event, "msg_id", None) or event.id,
                    accumulated_text,
                ),
            )

        return record

    channel._process = execute
    monkeypatch.setattr(channel, "on_event_message_completed", send)
    for phase in ("start", "delta", "end"):
        monkeypatch.setattr(
            channel,
            f"on_streaming_{phase}",
            stream_hook(phase),
        )
    monkeypatch.setattr(
        channel,
        "_commit_turn_usage",
        AsyncMock(return_value=[]),
    )
    request = AgentRequest(session_id="one", user_id="alice")

    async def read():
        return [frame async for frame in channel.stream_one(request)]

    reader = asyncio.create_task(read())
    try:
        async with asyncio.timeout(3):
            await generated.wait()
            assert sent == [("send", "quote-tool", "quote fetched")]
            released.set()
            frames = await reader
    finally:
        released.set()
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)

    assert any(
        "old stock answer" in frame and "steering" in frame for frame in frames
    )
    old, _, _, _, fresh = envelope._response.output
    media = ("send", old.id, "data:image/png;base64,YQ==")
    expected = [("send", "quote-tool", "quote fetched")]
    if card:
        expected.extend(
            [
                ("start", "complete", ""),
                ("end", "complete", "prior answer"),
                ("send", "complete", "https://example.test/prior.png"),
                ("send", "standalone", "completed without a preview"),
                media,
                ("start", fresh.id, ""),
                ("delta", fresh.id, "dinner"),
                ("end", fresh.id, "dinner"),
            ],
        )
    else:
        expected.extend(
            [
                ("send", "complete", "prior answer"),
                ("send", "complete", "https://example.test/prior.png"),
                ("send", "standalone", "completed without a preview"),
                media,
                ("send", fresh.id, "dinner"),
            ],
        )
    assert sent == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hook",
    ["on_event_response", "_on_process_completed"],
)
async def test_native_reply_failure_preserves_completed_run(
    streaming_channel,
    monkeypatch,
    hook,
):
    from qwenpaw.app.sessions.registry import SessionRegistry
    from qwenpaw.app.sessions.runtime import RunRequest, current_run
    from qwenpaw.exceptions import ReplyDeliveryError
    from qwenpaw.plugins.execution.errors import RpcError

    async def execute(_):
        terminal = Event(object="response", status=RunStatus.Completed)
        current_run.get().observe_response(terminal)
        yield terminal

    channel = streaming_channel
    failure = RpcError(-32000, "Platform unavailable")
    monkeypatch.setattr(channel, "_process", execute)
    monkeypatch.setattr(channel, hook, AsyncMock(side_effect=failure))
    notify = AsyncMock()
    monkeypatch.setattr(channel, "_on_consume_error", notify)
    request = AgentRequest(session_id="one", user_id="alice")
    run = SessionRegistry().start_if_idle(
        "one",
        RunRequest(request, channel.stream_one, owner=object()),
    )
    await asyncio.wait_for(run.wait(), 3)
    assert run.outcome == "completed"
    assert isinstance(run.error, ReplyDeliveryError)
    assert run.error.__cause__ is failure
    notify.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "queue_full",
    [False, True],
    ids=["completed", "full"],
)
async def test_stop_during_delivery_keeps_completed_facts_and_attachment(
    streaming_channel,
    monkeypatch,
    queue_full,
):
    from qwenpaw.app.channels import base
    from qwenpaw.app.sessions.registry import SessionRegistry
    from qwenpaw.app.sessions.runtime import RunRequest, current_run

    channel = streaming_channel
    monkeypatch.setattr(channel, "streaming_enabled", False)
    if queue_full:
        monkeypatch.setattr(base, "DEFAULT_SUBSCRIBER_QUEUE_MAX", 1)
    entered, generated, release = (asyncio.Event() for _ in range(3))
    sent = []

    async def process(_):
        yield _mk_message([TextContent(text="already sending")])
        await entered.wait()
        yield _mk_message(
            [TextContent(text="quote fetched")],
            MessageType.PLUGIN_CALL_OUTPUT,
        )
        if queue_full:
            generated.set()
        yield _mk_message(
            [
                TextContent(text="unsent stock tip"),
                FileContent(file_url="file:///quote.csv"),
            ],
        )
        completed = Event(object="response", status=RunStatus.Completed)
        current_run.get().observe_response(completed)
        yield completed
        generated.set()

    async def send(_request, _target, event, _meta):
        for part in event.content:
            sent.append(
                part.file_url if isinstance(part, FileContent) else part.text,
            )
        if sent == ["already sending"]:
            entered.set()
            await release.wait()

    channel._process = process
    monkeypatch.setattr(channel, "on_event_message_completed", send)
    request = AgentRequest(session_id="one", user_id="alice")
    registry = SessionRegistry()
    run = registry.start_if_idle(
        "one",
        RunRequest(request, channel.stream_one, owner=object()),
    )
    try:
        async with asyncio.timeout(3):
            await generated.wait()
            assert registry.begin_stop("one", run.run_id) is run
            run.cancel("user")
            assert registry.active_run("one") is run
            release.set()
            await run.wait()
    finally:
        release.set()
        run.cancel("test cleanup")
        await asyncio.wait_for(run.wait(), 3)
    assert run.outcome == ("cancelled" if queue_full else "completed")
    assert sent == ["already sending", "quote fetched", "file:///quote.csv"]
