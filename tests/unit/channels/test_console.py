"""Console SSE serialization and stream failure delivery."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from qwenpaw.app.channels.renderer import ChannelDisplayConfig

from qwenpaw.app.channels.console.channel import ConsoleChannel


class _FakeDumpEvent:
    def __init__(self, payload):
        self._payload = payload
        for key, value in payload.items():
            setattr(self, key, value)

    def model_dump(self, mode="json"):
        del mode
        return self._payload

    def model_dump_json(self):
        return json.dumps(self._payload, ensure_ascii=True)


class TestConsoleChannelUnit:
    @pytest.fixture
    def mock_process(self):
        """Create mock process handler."""

        async def mock_handler(*_args, **_kwargs):
            event = MagicMock()
            event.object = "message"
            event.status = "completed"
            yield event

        return AsyncMock(side_effect=mock_handler)

    @pytest.fixture
    def channel(self, mock_process):
        """Create ConsoleChannel instance."""
        return ConsoleChannel(
            process=mock_process,
            enabled=True,
            bot_prefix="[BOT] ",
            display_config=ChannelDisplayConfig(
                show_tool_calls=True,
                show_tool_results=True,
            ),
        )

    def test_sse_cleanup_preserves_user_tool_and_metadata_text(self, channel):
        from qwenpaw.schemas import (
            AgentResponse,
            DataContent,
            Message,
            TextContent,
        )

        literal = "document content\n⟦ keep this literal line ⟧"
        user = Message(role="user", content=[TextContent(text=literal)])
        tool = Message(
            role="tool",
            type="plugin_call_output",
            content=[DataContent(data={"output": literal})],
        )
        answer = Message(
            role="assistant",
            content=[TextContent(text="answer\n⟦ index ⟧")],
            metadata={"original_document": literal},
        )
        event = AgentResponse(output=[user, tool, answer], object="response")
        original = event.model_dump(mode="json")
        result = json.loads(channel._serialize_event_for_sse(event, {}))

        assert result["output"][0] == original["output"][0]
        assert result["output"][1] == original["output"][1]
        assert (
            result["output"][2]["metadata"]
            == original["output"][2]["metadata"]
        )
        assert result["output"][2]["content"][0]["text"] == "answer"
        assert event.model_dump(mode="json") == original

    def test_sse_cleanup_preserves_streamed_tool_payload(self, channel):
        from qwenpaw.schemas import DataContent

        event = DataContent(
            data={"output": "file contents\n⟦ literal, not an index ⟧"},
            delta=True,
            msg_id="tool-message",
            index=0,
        )
        original = event.model_dump(mode="json")
        assert (
            json.loads(channel._serialize_event_for_sse(event, {})) == original
        )

    def test_sse_headline_strip_only_cleans_declared_answer_fields(self):
        """An unknown field is not an assistant text stream."""
        payload = {
            "object": "response",
            "delta": "<!-- ⟦ streamed headline should be hidden ⟧ -->",
            "output": [
                {
                    "role": "assistant",
                    "type": "message",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "visible\n"
                                "<!-- ⟦ completed headline hidden too ⟧ -->"
                            ),
                        },
                    ],
                },
            ],
        }

        data = ConsoleChannel._strip_event_headlines(
            _FakeDumpEvent(payload),
            "{}",
        )

        assert json.loads(data)["delta"] == payload["delta"]
        assert "completed headline" not in data
        assert "visible" in data

    def test_sse_headline_strip_tracks_split_delta_line(self):
        """Later headline chunks stay hidden without repeating the opener."""
        stream_states = {}
        chunks = (
            "visible\n⟦ model discovery |",
            " status: fixed; next: test",
            " | anchors: TC-1 ⟧",
        )
        rendered = []

        for text in chunks:
            payload = {
                "object": "content",
                "type": "text",
                "delta": True,
                "msg_id": "message-1",
                "index": 0,
                "text": text,
            }
            data = ConsoleChannel._strip_event_headlines(
                _FakeDumpEvent(payload),
                "{}",
                stream_states,
            )
            rendered.append(data)

        assert "visible" in rendered[0]
        assert all("model discovery" not in item for item in rendered)
        assert all("status: fixed" not in item for item in rendered)
        assert all("anchors: TC-1" not in item for item in rendered)
        assert (
            ConsoleChannel._flush_headline_stream_states(stream_states) == []
        )
        assert not stream_states

    def test_sse_serializer_hides_split_delta_line(self, channel):
        """The public SSE serializer carries suppression between deltas."""
        stream_states = {}
        chunks = (
            "visible\n⟦ model discovery |",
            " status: fixed; next: test",
            " | anchors: TC-1 ⟧",
        )

        rendered = []
        for text in chunks:
            event = _FakeDumpEvent(
                {
                    "object": "content",
                    "type": "text",
                    "delta": True,
                    "msg_id": "message-1",
                    "index": 0,
                    "text": text,
                },
            )
            rendered.append(
                channel._serialize_event_for_sse(
                    event,
                    stream_states,
                ),
            )

        assert "visible" in rendered[0]
        assert all("model discovery" not in item for item in rendered)
        assert all("status: fixed" not in item for item in rendered)
        assert all("anchors: TC-1" not in item for item in rendered)
        assert channel._flush_headline_stream_states(stream_states) == []
        assert not stream_states

    def test_sse_serializer_buffers_split_opening_marker(self, channel):
        stream_states = {}
        chunks = (
            "answer\n<!",
            "-- ⟦ hidden",
            " headline ⟧ -->",
        )
        visible = []

        for text in chunks:
            event = _FakeDumpEvent(
                {
                    "object": "content",
                    "type": "text",
                    "delta": True,
                    "msg_id": "message-1",
                    "index": 0,
                    "text": text,
                },
            )
            data = channel._serialize_event_for_sse(event, stream_states)
            visible.append(json.loads(data)["text"])

        assert "".join(visible) == "answer\n"
        assert channel._flush_headline_stream_states(stream_states) == []
        assert not stream_states

    def test_sse_serializer_preserves_inline_text_at_every_split(
        self,
        channel,
    ):
        from qwenpaw.schemas import TextContent

        text = "compare ⟦left⟧ and ⟦right⟧"
        partitions = [(text[:i], text[i:]) for i in range(1, len(text))]
        partitions.append(tuple(text))
        for chunks in partitions:
            stream_states = {}
            visible = []
            for chunk in chunks:
                event = TextContent(
                    text=chunk,
                    delta=True,
                    msg_id="answer",
                    index=0,
                )
                original = event.model_dump(mode="json")
                data = channel._serialize_event_for_sse(event, stream_states)
                visible.append(json.loads(data)["text"])
                assert event.model_dump(mode="json") == original
            assert "".join(visible) == text, chunks
            assert channel._flush_headline_stream_states(stream_states) == []
            assert not stream_states

    def test_sse_serializer_isolates_line_context_and_releases_it(
        self,
        channel,
    ):
        from qwenpaw.schemas import TextContent

        stream_states = {}
        chunks = [
            ("answer-a", 0, "compare ", "compare "),
            ("answer-b", 0, "⟦ hidden ⟧", ""),
            ("answer-a", 1, "⟦ hidden too ⟧", ""),
            ("answer-a", 0, "⟦left⟧ and ", "⟦left⟧ and "),
            ("answer-b", 0, " inline ⟦literal⟧", " inline ⟦literal⟧"),
            ("answer-a", 0, "⟦right⟧", "⟦right⟧"),
        ]
        for msg_id, index, text, expected in chunks:
            event = TextContent(
                text=text,
                delta=True,
                msg_id=msg_id,
                index=index,
            )
            data = channel._serialize_event_for_sse(event, stream_states)
            assert json.loads(data)["text"] == expected

        flushed = channel._flush_headline_stream_states(
            stream_states,
            msg_id="answer-b",
        )
        assert flushed == []
        assert set(stream_states) == {"answer-a:0", "answer-a:1"}
        flushed = channel._flush_headline_stream_states(
            stream_states,
            msg_id="answer-a",
        )
        assert flushed == []
        assert not stream_states

    @pytest.mark.parametrize("suffix", ("<", "<!", "<!--"))
    def test_sse_serializer_flushes_unconfirmed_marker_prefix(
        self,
        channel,
        suffix,
    ):
        stream_states = {}
        event = _FakeDumpEvent(
            {
                "object": "content",
                "type": "text",
                "delta": True,
                "msg_id": "message-1",
                "index": 0,
                "text": "ordinary comparison ends in " + suffix,
            },
        )

        data = channel._serialize_event_for_sse(event, stream_states)
        flushed = channel._flush_headline_stream_states(stream_states)

        assert json.loads(data)["text"] == "ordinary comparison ends in "
        assert [json.loads(item)["text"] for item in flushed] == [suffix]
        assert not stream_states

    def test_sse_serializer_discards_confirmed_headline_at_end(self, channel):
        stream_states = {}
        event = _FakeDumpEvent(
            {
                "object": "content",
                "type": "text",
                "delta": True,
                "msg_id": "message-1",
                "index": 0,
                "text": "answer\n<!-- ⟦ unfinished headline",
            },
        )

        data = channel._serialize_event_for_sse(event, stream_states)
        flushed = channel._flush_headline_stream_states(stream_states)

        assert json.loads(data)["text"] == "answer\n"
        assert flushed == []
        assert not stream_states

    @pytest.mark.asyncio
    async def test_stream_failure_before_response_is_visible_to_run_owner(
        self,
        channel,
    ):
        async def failing_process(_request):
            if False:
                yield
            raise RuntimeError("executor unavailable")

        channel._process = failing_process
        channel._on_response_cycle_end = AsyncMock()
        request = SimpleNamespace(
            session_id="chat", user_id="user", channel="console", input=[]
        )
        events = [event async for event in channel.stream_one(request)]
        assert len(events) == 1
        assert json.loads(events[0][6:]) == {"error": "executor unavailable"}
