# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from agentscope.credential import OpenAICredential
from agentscope.message import TextBlock, ThinkingBlock, ToolCallBlock
from agentscope.model._model_response import ChatResponse

from qwenpaw.providers.openai_chat_model_compat import (
    OpenAIChatModelCompat,
    _sanitize_tool_call,
)
from qwenpaw.providers.rate_limiter import get_rate_limiter
from qwenpaw.providers.retry_chat_model import RetryChatModel, RetryConfig
from qwenpaw.utils.tool_call_extra import collect_transient_tool_call_extras


class CompatHarnessOpenAIChatModel(OpenAIChatModelCompat):
    async def _call_api(self, *args: Any, **kwargs: Any) -> Any:
        stream = getattr(self, "_test_stream", None)
        if stream is not None:
            return self._parse_stream_response(datetime.now(), stream)
        return await super()._call_api(*args, **kwargs)

    async def parse_stream_for_test(
        self,
        start_datetime: datetime,
        stream: Any,
    ) -> list[Any]:
        responses = []
        async for response in self._parse_stream_response(
            start_datetime,
            stream,
        ):
            responses.append(response)
        return responses

    async def call_stream_for_test(
        self,
        stream: Any,
        wrapper: RetryChatModel | None = None,
    ) -> list[Any]:
        object.__setattr__(self, "_test_stream", stream)
        try:
            response = await (wrapper or self)(messages=[])
            return [chunk async for chunk in response]
        finally:
            object.__delattr__(self, "_test_stream")

    def relay_stream_for_test(self, response: Any) -> Any:
        """Expose the compatibility relay for lifecycle assertions."""
        return self._relay_stream_tool_call_extras(response)


class FakeAsyncStream:
    def __init__(self, items: list[Any]):
        self._items = items
        self._iter = None

    async def __aenter__(self) -> "FakeAsyncStream":
        self._iter = iter(self._items)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    def __aiter__(self) -> "FakeAsyncStream":
        return self

    async def __anext__(self) -> Any:
        assert self._iter is not None
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


def _make_chunk(
    tool_calls: list[Any] | None = None,
    *,
    content: str | None = None,
    reasoning_content: str | None = None,
) -> Any:
    delta = SimpleNamespace(
        reasoning_content=reasoning_content,
        content=content,
        tool_calls=tool_calls,
    )
    choice = SimpleNamespace(delta=delta, finish_reason=None)
    return SimpleNamespace(usage=None, choices=[choice])


async def test_stream_parser_skips_tool_call_without_function() -> None:
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    malformed_tool_call = SimpleNamespace(
        index=0,
        id="call_bad",
        function=None,
    )
    none_arguments_tool_call = SimpleNamespace(
        index=1,
        id="call_partial",
        function=SimpleNamespace(name="ping", arguments=None),
    )
    valid_tool_call = SimpleNamespace(
        index=0,
        id="call_ok",
        function=SimpleNamespace(name="ping", arguments='{"x":1}'),
    )

    stream = FakeAsyncStream(
        [
            _make_chunk([malformed_tool_call]),
            _make_chunk([none_arguments_tool_call]),
            _make_chunk([valid_tool_call]),
        ],
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        stream,
    )

    assert responses
    tool_blocks = [
        block
        for response in responses
        for block in response.content
        if getattr(block, "type", None) in ("tool_use", "tool_call")
    ]
    assert tool_blocks
    last = tool_blocks[-1]
    assert getattr(last, "name", None) == "ping"
    block_input = getattr(last, "input", None)
    if isinstance(block_input, str):
        block_input = json.loads(block_input)
    assert block_input == {"x": 1}


async def test_stream_parser_carries_extra_content_on_strict_block() -> None:
    """Gemini thought signatures survive strict ToolCallBlock parsing."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            id="qwenpaw-example",
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    tool_call = SimpleNamespace(
        index=0,
        id="call_sig",
        function=SimpleNamespace(name="ping", arguments='{"x":1}'),
        extra_content={"thought_signature": "signature-abc"},
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream([_make_chunk([tool_call])]),
    )

    tool_blocks = [
        block
        for response in responses
        for block in response.content
        if getattr(block, "type", None) in ("tool_use", "tool_call")
    ]
    assert tool_blocks
    assert not hasattr(tool_blocks[0], "extra_content")
    assert collect_transient_tool_call_extras(tool_blocks) == {
        "call_sig": {
            "provider_id": "example",
            "extra_content": {"thought_signature": "signature-abc"},
        },
    }


async def test_chat_model_call_emits_one_accumulated_final_response() -> None:
    """Pin AgentScope 2.0.6's public streaming completion contract."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    responses = await model.call_stream_for_test(
        FakeAsyncStream(
            [
                _make_chunk(content="hel"),
                _make_chunk(content="lo"),
            ],
        ),
    )

    finals = [response for response in responses if response.is_last]
    assert len(finals) == 1
    assert finals[0].content[0].text == "hello"


@pytest.mark.parametrize("repeat_tool_id", [True, False])
async def test_full_stream_preserves_extra_from_later_chunk(
    repeat_tool_id: bool,
) -> None:
    """The final AgentScope accumulator receives late thought signatures."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            id="qwenpaw-credential-name",
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        provider_id="configured-name",
        model="dummy",
        stream=True,
    )
    first = SimpleNamespace(
        index=0,
        id="call_sig",
        function=SimpleNamespace(name="ping", arguments='{"x":'),
    )
    second = SimpleNamespace(
        index=0,
        id="call_sig" if repeat_tool_id else None,
        function=SimpleNamespace(name=None, arguments="1}"),
        extra_content={"thought_signature": "signature-late"},
    )

    responses = await model.call_stream_for_test(
        FakeAsyncStream(
            [
                _make_chunk([first]),
                _make_chunk(content="Working."),
                _make_chunk([second]),
            ],
        ),
    )

    assert [
        block.input if isinstance(block, ToolCallBlock) else block.text
        for response in responses[:-1]
        for block in response.content
    ] == ['{"x":', "Working.", "1}"]
    final = responses[-1]
    assert final.is_last
    tool_block = next(
        block
        for block in final.content
        if getattr(block, "type", None) in ("tool_use", "tool_call")
    )
    assert tool_block.input == '{"x":1}'
    assert collect_transient_tool_call_extras([tool_block]) == {
        "call_sig": {
            "provider_id": "configured-name",
            "extra_content": {"thought_signature": "signature-late"},
        },
    }


async def test_stream_relay_closes_inner_generator_immediately() -> None:
    """Closing the public stream promptly releases the provider stream."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    inner_closed = False

    async def inner_stream():
        nonlocal inner_closed
        try:
            yield SimpleNamespace(content=[], is_last=False)
            yield SimpleNamespace(content=[], is_last=True)
        finally:
            inner_closed = True

    response = inner_stream()
    relay = model.relay_stream_for_test(response)
    await anext(relay)
    await relay.aclose()

    assert inner_closed


def test_sanitize_tool_call_normalizes_non_string_arguments() -> None:
    none_arguments_tool_call = SimpleNamespace(
        index=0,
        id="call_partial",
        function=SimpleNamespace(name="ping", arguments=None),
    )
    non_string_arguments_tool_call = SimpleNamespace(
        index=1,
        id="call_dict",
        function=SimpleNamespace(name="ping", arguments={"x": 2}),
    )
    missing_arguments_tool_call = SimpleNamespace(
        index=2,
        id="call_missing_args",
        function=SimpleNamespace(name="ping"),
    )
    missing_name_tool_call = SimpleNamespace(
        index=3,
        id="call_missing_name",
        function=SimpleNamespace(arguments={"x": 3}),
    )
    missing_name_and_arguments_tool_call = SimpleNamespace(
        index=4,
        id="call_missing_both",
        function=SimpleNamespace(),
    )

    sanitized_none_arguments = _sanitize_tool_call(none_arguments_tool_call)
    assert sanitized_none_arguments is not None
    assert sanitized_none_arguments.function.name == "ping"
    assert sanitized_none_arguments.function.arguments == ""

    sanitized_non_string_arguments = _sanitize_tool_call(
        non_string_arguments_tool_call,
    )
    assert sanitized_non_string_arguments is not None
    assert sanitized_non_string_arguments.function.name == "ping"
    assert isinstance(sanitized_non_string_arguments.function.arguments, str)
    assert json.loads(sanitized_non_string_arguments.function.arguments) == {
        "x": 2,
    }

    sanitized_missing_arguments = _sanitize_tool_call(
        missing_arguments_tool_call,
    )
    assert sanitized_missing_arguments is not None
    assert sanitized_missing_arguments.function.name == "ping"
    assert sanitized_missing_arguments.function.arguments == ""

    sanitized_missing_name = _sanitize_tool_call(missing_name_tool_call)
    assert sanitized_missing_name is not None
    assert sanitized_missing_name.function.name == ""
    assert isinstance(sanitized_missing_name.function.arguments, str)
    assert json.loads(sanitized_missing_name.function.arguments) == {"x": 3}

    sanitized_missing_name_and_arguments = _sanitize_tool_call(
        missing_name_and_arguments_tool_call,
    )
    assert sanitized_missing_name_and_arguments is not None
    assert sanitized_missing_name_and_arguments.function.name == ""
    assert sanitized_missing_name_and_arguments.function.arguments == ""


@pytest.mark.parametrize(
    ("use_reasoning", "id_prefix"),
    [
        (False, "text_call_"),
        (True, "think_call_"),
    ],
)
async def test_tagged_tool_calls_use_agentscope_blocks_once(
    use_reasoning: bool,
    id_prefix: str,
) -> None:
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    tagged = '<tool_call>{"name":"ping","arguments":{"x":1}}</tool_call>'
    if use_reasoning:
        tagged_chunk = _make_chunk(reasoning_content=tagged)
        following_chunk = _make_chunk(reasoning_content="done")
    else:
        tagged_chunk = _make_chunk(content=tagged)
        following_chunk = _make_chunk(content="done")

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream([tagged_chunk, following_chunk]),
    )

    tool_blocks = [
        block
        for response in responses
        for block in response.content
        if isinstance(block, ToolCallBlock)
    ]
    assert len(tool_blocks) == 1
    assert tool_blocks[0].id.startswith(id_prefix)
    assert tool_blocks[0].name == "ping"
    assert json.loads(tool_blocks[0].input) == {"x": 1}

    accumulated = ChatResponse(content=[], is_last=True)
    for response in responses:
        accumulated.append_chat_response(response)

    accumulated_tools = [
        block
        for block in accumulated.content
        if isinstance(block, ToolCallBlock)
    ]
    assert len(accumulated_tools) == 1
    assert json.loads(accumulated_tools[0].input) == {"x": 1}


async def test_multiple_tagged_tool_calls_have_unique_ids() -> None:
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    tagged = (
        '<tool_call>{"name":"first","arguments":{}}</tool_call>'
        '<tool_call>{"name":"second","arguments":{}}</tool_call>'
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream([_make_chunk(content=tagged)]),
    )

    tool_blocks = [
        block
        for response in responses
        for block in response.content
        if isinstance(block, ToolCallBlock)
    ]
    assert [block.name for block in tool_blocks] == ["first", "second"]
    assert len({block.id for block in tool_blocks}) == 2


async def test_tagged_tool_call_ids_differ_across_responses() -> None:
    """One reply may hold recovered calls from several model responses.

    agentscope appends every iteration to the same reply message, so ids
    that restart at ``text_call_0`` for each response would collide.
    """
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    tagged = '<tool_call>{"name":"search","arguments":{}}</tool_call>'

    ids = []
    for _ in range(2):
        responses = await model.parse_stream_for_test(
            datetime.now(),
            FakeAsyncStream([_make_chunk(content=tagged)]),
        )
        ids.extend(
            block.id
            for response in responses
            for block in response.content
            if isinstance(block, ToolCallBlock)
        )

    assert len(ids) == 2
    assert all(call_id.startswith("text_call_") for call_id in ids)
    assert ids[0] != ids[1]


_SPLIT_MARKUP = (
    '<tool_call>\n{"name": "web_search", "arguments": {"query": "x"}}\n'
    "</tool_call>"
)


_ORDERED_MARKUPS = (
    '<tool_call>\n{"name": "A", "arguments": {}}\n</tool_call>',
    '<tool_call>\n{"name": "B", "arguments": {}}\n</tool_call>',
    '<tool_call>\n{"name": "C", "arguments": {}}\n</tool_call>',
)


@pytest.fixture
async def stream_model():
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="test",
            base_url="https://example.invalid/v1",
        ),
        model="dummy",
        stream=True,
    )
    try:
        yield model
    finally:
        await model.client.close()


def _delivery(responses):
    blocks = [b for response in responses for b in response.content]
    return (
        "".join(b.text for b in blocks if isinstance(b, TextBlock)),
        "".join(b.thinking for b in blocks if isinstance(b, ThinkingBlock)),
        [
            (b.name, json.loads(b.input))
            for b in blocks
            if isinstance(b, ToolCallBlock)
        ],
    )


async def _stream(model, chunks):
    responses = await model.call_stream_for_test(FakeAsyncStream(chunks))
    final = responses[-1]
    assert final.is_last and not any(r.is_last for r in responses[:-1])
    assert {r.id for r in responses} == {final.id}
    assert _delivery(responses[:-1]) == _delivery([final])
    return final


def _xml(value, closing="</parameter></function>"):
    return f"<tool_call><function=w><parameter=x>{value}{closing}</tool_call>"


_A, _B, _C = _ORDERED_MARKUPS
_BAD = '<tool_call>{"name":"a","arguments":"broken"}</tool_call>'
_QUERY = {"query": "x"}
_LITERAL = "before </tool_call> " + _B + " after"
_FENCED = "```xml\n" + _A + "\n```"
_QUOTE = "> Example: " + _xml("sample") + "\n\n"
_INLINE_THEN_FENCE = f"```{_xml('inline')}```\n\n```\n{_A}\n```\n"
_QUOTED_FENCE = "```markdown\n> ```\n> " + _A + "\n> ```\n```\n"
_INDENTED_FENCE = (
    "    ```json\n    "
    + _SPLIT_MARKUP.replace("\n", "\n    ")
    + "\n    ```\n\n"
)
_LIST_EXAMPLE = "-     " + _xml("example") + "\n\n"
_UNFINISHED = "<tool_call>{}\n"
_BROKEN_EXAMPLE = "```json\n" + _UNFINISHED + "```\n"
_PATH_EXAMPLE = "Use `C:\\` then `" + _A + "` "
_CODE = 'const x = "<function=tool>";'
_EXAMPLE = "Example:\n~~~~xml\n" + _A + "\n~~~~\n"


@pytest.mark.parametrize(
    ("markup", "text", "calls"),
    [
        (_SPLIT_MARKUP, "", [("web_search", _QUERY)]),
        (
            "Checking. " + _SPLIT_MARKUP + "Success!",
            "Checking. ",
            [("web_search", _QUERY)],
        ),
        ("1 < 2 <", "1 < 2 <", []),
        ("Use <tool_call>", "Use <tool_call>", []),
        ("Use <tool_call> then " + _A, "Use <tool_call> then ", [("A", {})]),
        (_A + _BAD + _B, "", [("A", {}), ("B", {})]),
        (_BAD + "OK", "OK", []),
        ('<tool_call>{"name":"a","arguments":[]}</tool_call>OK', "OK", []),
        ('<tool_call>{"name":"a","arguments":""}</tool_call>OK', "OK", []),
        ('<tool_call>{"name":"a"}</tool_call>', "", [("a", {})]),
        ('<tool_call>{"name":42}</tool_call>' + _B, "", [("B", {})]),
        (_xml(_CODE), "", [("w", {"x": _CODE})]),
        (_xml("\n  "), "", [("w", {"x": ""})]),
        (_xml("1<parameter=y>2"), "", [("w", {"x": "1", "y": "2"})]),
        (_xml("abc</parameter>garbage", "</function>") + _B, "", [("B", {})]),
        (_xml("abc</parameter>") + _B, "", [("B", {})]),
        (_UNFINISHED + _EXAMPLE + _B, _UNFINISHED + _EXAMPLE, [("B", {})]),
        (
            '<tool_call>{"name":"a","arguments":{"x":"'
            + _xml("inner")
            + '"},}</tool_call>OK',
            "OK",
            [],
        ),
        ('<tool_call>{"name":"a","arguments":{"x":', "", []),
        ("<tool_call><function=w><parameter=x>partial", "", []),
        (
            _xml("1", "") + _xml("2"),
            "",
            [("w", {"x": "1"}), ("w", {"x": "2"})],
        ),
        (_xml("1", "") + _B, "", [("w", {"x": "1"}), ("B", {})]),
        (
            _xml('27" monitor') + _B,
            "",
            [("w", {"x": '27" monitor'}), ("B", {})],
        ),
        (_xml(_LITERAL), "", [("w", {"x": _LITERAL})]),
        (_xml(_LITERAL, "</parameter>"), "", [("w", {"x": _LITERAL})]),
        (_xml(_LITERAL).split("</function>")[0], "", []),
        ("`" + _BAD + "` then " + _B, "`" + _BAD + "` then ", [("B", {})]),
        (
            _xml("before " + _xml("inner") + " after"),
            "",
            [("w", {"x": "before " + _xml("inner") + " after"})],
        ),
        (_xml("\r\n    print(1)\r\n  "), "", [("w", {"x": "    print(1)"})]),
        (_EXAMPLE + _B, _EXAMPLE, [("B", {})]),
        ("`" + _A + "` " + _B, "`" + _A + "` ", [("B", {})]),
        (_PATH_EXAMPLE + _B, _PATH_EXAMPLE, [("B", {})]),
        (_QUOTE + _B, _QUOTE, [("B", {})]),
        (_INLINE_THEN_FENCE + _B, _INLINE_THEN_FENCE, [("B", {})]),
        (_QUOTED_FENCE + _B, _QUOTED_FENCE, [("B", {})]),
        (_INDENTED_FENCE + _B, _INDENTED_FENCE, [("B", {})]),
        (_LIST_EXAMPLE + _B, _LIST_EXAMPLE, [("B", {})]),
        (_BROKEN_EXAMPLE + _B, _BROKEN_EXAMPLE, [("B", {})]),
        ("    " + _A + "\n\n" + _B, "    " + _A + "\n\n", [("B", {})]),
        (
            'Use `code`. <tool_call>{"name":"w","arguments":{"x":"`"}}'
            "</tool_call> Example `" + _A + "`" + _B,
            "Use `code`. ",
            [("w", {"x": "`"}), ("B", {})],
        ),
    ],
)
async def test_recovery_matrix_is_invariant_to_chunk_boundaries(
    stream_model,
    markup,
    text,
    calls,
):
    """Check the exact text and arguments seen by both stream consumers."""
    for parts in ([markup], list(markup)):
        final = await _stream(
            stream_model,
            [_make_chunk(content=p) for p in parts],
        )
        assert _delivery([final]) == (text, "", calls)


async def test_delivery_is_invariant_to_chunk_boundaries(stream_model):
    """A closing quote or backtick can itself end a provider delta."""
    args = {"query": "x", "cmd": _LITERAL}
    body = json.dumps({"name": "web_search", "arguments": args})
    prefix = "Use `foo` "
    full = prefix + "<tool_call>" + body + "</tool_call>"
    for i in range(1, len(full)):
        final = await _stream(
            stream_model,
            [_make_chunk(content=full[:i]), _make_chunk(content=full[i:])],
        )
        assert _delivery([final]) == (prefix, "", [("web_search", args)])


@pytest.mark.parametrize("example", ["`" + _A + "`", _FENCED])
async def test_code_examples_do_not_hold_back_prose(stream_model, example):
    """The consumer must see the reply before the provider finishes."""
    delivered = []

    class CheckedStream(FakeAsyncStream):
        async def __anext__(self):
            try:
                return await super().__anext__()
            except StopAsyncIteration:
                assert _delivery(delivered) == (example + "\nDone.", "", [])
                raise

    stream = CheckedStream(
        [_make_chunk(content=s) for s in (example, "\nDone.")],
    )
    async for delta in stream_model._parse_stream_response(
        datetime.now(),
        stream,
    ):
        delivered.append(delta)
    assert _delivery(delivered) == (example + "\nDone.", "", [])


async def test_finalize_preserves_content_ownership_and_ids(stream_model):
    final = await _stream(
        stream_model,
        [
            _make_chunk(reasoning_content="why "),
            _make_chunk(reasoning_content=" x <"),
            _make_chunk(content="Answer."),
        ],
    )
    assert [
        b.thinking for b in final.content if isinstance(b, ThinkingBlock)
    ] == ["why  x <"]
    assert [b.text for b in final.content if isinstance(b, TextBlock)] == [
        "Answer.",
    ]


async def test_invalid_thinking_call_does_not_hide_the_reply(stream_model):
    final = await _stream(
        stream_model,
        [
            _make_chunk(reasoning_content="<tool_call>{}</tool_call>"),
            _make_chunk(content="Answer."),
        ],
    )
    assert _delivery([final]) == ("Answer.", "", [])


async def test_pending_text_survives_a_thinking_call(stream_model):
    final = await _stream(
        stream_model,
        [_make_chunk(content="1 <"), _make_chunk(reasoning_content=_A)],
    )
    assert _delivery([final]) == ("1 <", "", [("A", {})])


@pytest.mark.parametrize("first", [_A, _xml("1", "")])
@pytest.mark.parametrize("split", [False, True])
async def test_recovered_calls_keep_stream_order_and_source_prefixes(
    stream_model,
    first,
    split,
):
    """Vary both streams' chunks while preserving completion order."""
    chunks = []
    for field, value in [
        ("content", "1 < 2 " + first),
        ("reasoning_content", "why " + _B),
        ("content", _C + "simulated"),
    ]:
        for part in value if split else [value]:
            chunks.append(_make_chunk(**{field: part}))
    final = await _stream(stream_model, chunks)
    blocks = [b for b in final.content if isinstance(b, ToolCallBlock)]
    assert [b.name for b in blocks] == ["A" if first == _A else "w", "B", "C"]
    assert [b.id.split("_")[0] for b in blocks] == ["text", "think", "text"]
    assert len({b.id for b in blocks}) == 3
    assert _delivery([final])[:2] == ("1 < 2 ", "why ")


@pytest.mark.parametrize("position", [0, 1, 2])
async def test_native_call_keeps_prose_around_tagged_calls(
    stream_model,
    position,
):
    native = SimpleNamespace(
        index=0,
        id="native",
        function=SimpleNamespace(name="lookup", arguments="{}"),
    )
    chunks = [
        _make_chunk(content="Intro " + _A),
        _make_chunk(content="Working."),
    ]
    chunks.insert(position, _make_chunk([native]))
    final = await _stream(stream_model, chunks)
    assert _delivery([final]) == ("Intro Working.", "", [("lookup", {})])


async def test_buffered_tool_arguments_keep_stream_alive(
    stream_model,
    monkeypatch,
):
    """Buffered arguments release the slot and keep the stream alive."""

    monkeypatch.setattr("qwenpaw.providers.rate_limiter._limiters", {})

    class PacedStream(FakeAsyncStream):
        async def __anext__(self):
            chunk = await super().__anext__()
            # Only the first read should hold the slot, even before delivery.
            limiter = await get_rate_limiter(model.model_key)
            in_flight = limiter.stats()["current_in_flight"]
            assert in_flight == (1 if chunk is self._items[0] else 0)
            await asyncio.sleep(0.04)
            return chunk

    parts = [
        _SPLIT_MARKUP[i : i + 10] for i in range(0, len(_SPLIT_MARKUP), 10)
    ]
    stream = PacedStream([_make_chunk(content=p) for p in parts])
    model = RetryChatModel(
        stream_model,
        retry_config=RetryConfig(enabled=False),
        stream_first_content_timeout=0.2,
        stream_idle_timeout=0.2,
    )
    responses = await stream_model.call_stream_for_test(stream, model)
    expected = ("", "", [("web_search", _QUERY)])
    assert _delivery(responses[:-1]) == _delivery(responses[-1:]) == expected
