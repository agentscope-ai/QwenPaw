# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from datetime import datetime
from itertools import zip_longest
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

    async def call_stream_for_test(self, stream: Any) -> list[Any]:
        object.__setattr__(self, "_test_stream", stream)
        try:
            response = await self(messages=[])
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
        FakeAsyncStream([_make_chunk([first]), _make_chunk([second])]),
    )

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


async def test_invalid_block_does_not_consume_its_neighbours() -> None:
    """Boundary detection is structural: an invalid block ends at its own
    close tag, so its neighbours still recover independently (#9052)."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    stream_body = (
        '<tool_call>{"name":"first","arguments":{}}</tool_call>'
        "<tool_call>{}</tool_call>"
        '<tool_call>{"name":"third","arguments":{}}</tool_call>'
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream([_make_chunk(content=stream_body)]),
    )

    tool_blocks = [
        block
        for response in responses
        for block in response.content
        if isinstance(block, ToolCallBlock)
    ]
    assert [block.name for block in tool_blocks] == ["first", "third"]
    assert len({block.id for block in tool_blocks}) == 2


async def test_quoted_tool_call_example_in_arguments_is_not_executed() -> None:
    """A ``</tool_call>`` quoted inside a JSON string never ends the block,
    so an example inside the arguments cannot execute as a tool call."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    tool_args = {
        "content": (
            'example: <tool_call>{"name": "inner", "arguments": {"x": 1}}'
            "</tool_call> done"
        ),
    }
    body = json.dumps({"name": "write_note", "arguments": tool_args})

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream(
            [_make_chunk(content=f"<tool_call>{body}</tool_call>")],
        ),
    )

    tool_blocks = [
        block
        for response in responses
        for block in response.content
        if isinstance(block, ToolCallBlock)
    ]
    assert len(tool_blocks) == 1
    assert tool_blocks[0].name == "write_note"
    arguments = json.loads(tool_blocks[0].input)
    assert '<tool_call>{"name": "inner"' in arguments["content"]
    assert arguments["content"].endswith("done")


async def test_finalize_preserves_content_ownership_and_ids() -> None:
    """A held thinking tail stays thinking and appends to its own block;
    synthetic chunks keep the original response id (#9052 review)."""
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
                _make_chunk(reasoning_content="why x <"),
                _make_chunk(content="Answer."),
            ],
        ),
    )

    # Synthetic finalize chunks reuse the original response id.
    assert responses
    assert len({getattr(response, "id", None) for response in responses}) == 1

    # The stream ends with the base SDK's accumulated response; its id
    # is adopted from the last non-last chunk, so a synthetic chunk with
    # a fresh id would have replaced the original one.
    finals = [response for response in responses if response.is_last]
    assert len(finals) == 1
    final = finals[0]
    assert final.id == responses[0].id

    thinking_blocks = [
        block for block in final.content if isinstance(block, ThinkingBlock)
    ]
    text_blocks = [
        block for block in final.content if isinstance(block, TextBlock)
    ]
    # The held "<" is appended to the original thinking block by id —
    # never merged into the user-visible text reply.
    assert [block.thinking for block in thinking_blocks] == ["why x <"]
    assert [block.text for block in text_blocks] == ["Answer."]


# ---------------------------------------------------------------------------
# Split-delta recovery (issue #9004): a <tool_call> block straddling
# streaming deltas must be recovered, never streamed as reply text.
# ---------------------------------------------------------------------------

_SPLIT_MARKUP = (
    '<tool_call>\n{"name": "web_search", "arguments": {"query": "x"}}\n'
    "</tool_call>"
)


def _recovered_names(responses: list[Any]) -> list[str]:
    return [
        block.name
        for response in responses
        for block in response.content
        if isinstance(block, ToolCallBlock)
    ]


def _leaked_texts(responses: list[Any]) -> list[str]:
    leaked = []
    for response in responses:
        for block in response.content:
            text = getattr(block, "text", None)
            if isinstance(block, ToolCallBlock) or not text:
                continue
            leaked.append(text)
    return leaked


async def test_tool_call_only_split_across_deltas_is_recovered() -> None:
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream(
            [
                _make_chunk(content=part)
                for part in (
                    "<tool_call>\n",
                    '{"name": "web_search",',
                    ' "arguments": {"query": "x"}}',
                    "\n</tool_call>",
                )
            ],
        ),
    )

    assert _recovered_names(responses) == ["web_search"]
    for leaked in _leaked_texts(responses):
        assert "<tool_call" not in leaked
        assert '"name": "web_search"' not in leaked


async def test_text_then_split_tool_call_keeps_text_and_recovers() -> None:
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream(
            [
                _make_chunk(content=part)
                for part in (
                    "Let me check.\n<tool_call>\n",
                    '{"name": "web_search",',
                    ' "arguments": {"query": "x"}}',
                    "\n</tool_call>",
                )
            ],
        ),
    )

    assert _recovered_names(responses) == ["web_search"]
    texts = [
        text
        for leaked in _leaked_texts(responses)
        for text in [leaked]
        if text.strip()
    ]
    # Raw delivery keeps the trailing newline before the opening tag;
    # chunk invariance is asserted by the partition test below.
    assert texts == ["Let me check.\n"]


async def test_tool_call_split_single_char_deltas_never_leaks() -> None:
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream([_make_chunk(content=ch) for ch in _SPLIT_MARKUP]),
    )

    assert _recovered_names(responses) == ["web_search"]
    assert _leaked_texts(responses) == []


# ---------------------------------------------------------------------------
# #9052 review follow-up: finalize semantics, literal close tags inside
# bodies, validation isolation, ordering, post-call suppression, and
# chunk invariance.
# ---------------------------------------------------------------------------

_ORDERED_MARKUPS = (
    '<tool_call>\n{"name": "A", "arguments": {}}\n</tool_call>',
    '<tool_call>\n{"name": "B", "arguments": {}}\n</tool_call>',
    '<tool_call>\n{"name": "C", "arguments": {}}\n</tool_call>',
)


async def test_finalize_delivers_trailing_partial_text() -> None:
    """A reply legitimately ending with ``<`` must not lose it."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream([_make_chunk(content="x <")]),
    )

    # Streaming delivers the finalize text as its own delta; the user
    # sees the full "x <" across the two deltas.
    assert "".join(_leaked_texts(responses)) == "x <"
    assert _recovered_names(responses) == []


async def test_thinking_whitespace_survives_delta_boundaries() -> None:
    """Per-delta text must not be stripped at chunk edges."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream(
            [
                _make_chunk(reasoning_content="I "),
                _make_chunk(reasoning_content="think"),
                _make_chunk(reasoning_content=" so"),
            ],
        ),
    )

    thinking = "".join(
        getattr(block, "thinking", "") or ""
        for response in responses
        for block in response.content
        if getattr(block, "type", None) == "thinking"
    )
    assert thinking == "I think so"


async def test_literal_close_tag_inside_arguments_stays_in_body() -> None:
    """A ``</tool_call>`` inside a JSON string is body content, not the
    end of the block."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    command = "echo '</tool_call>'"
    markup = (
        '<tool_call>\n{"name": "run_cmd", "arguments": '
        '{"command": ' + json.dumps(command) + "}}\n</tool_call>"
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream([_make_chunk(content=markup)]),
    )

    blocks = [
        block
        for response in responses
        for block in response.content
        if isinstance(block, ToolCallBlock)
    ]
    assert [block.name for block in blocks] == ["run_cmd"]
    assert json.loads(blocks[0].input)["command"] == command
    for leaked in _leaked_texts(responses):
        assert "arguments" not in leaked


async def test_invalid_body_dropped_without_losing_neighbors() -> None:
    """Each candidate validates independently: one bad body must not
    prevent a valid neighbour from being delivered."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream(
            [
                _make_chunk(content=_ORDERED_MARKUPS[0]),
                _make_chunk(
                    content='<tool_call>\n{"name": 42, "arguments": {}}\n'
                    "</tool_call>",
                ),
            ],
        ),
    )

    assert _recovered_names(responses)[0] == "A"


async def test_recovered_calls_keep_content_order_and_source_prefixes() -> None:
    """Candidates commit in content order — reasoning-phase calls first,
    then reply-phase calls, each in stream order — which is invariant to
    chunk boundaries; per-source id prefixes are preserved."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream(
            [
                _make_chunk(content=_ORDERED_MARKUPS[0]),
                _make_chunk(reasoning_content=_ORDERED_MARKUPS[1]),
                _make_chunk(content=_ORDERED_MARKUPS[2]),
            ],
        ),
    )

    blocks = [
        block
        for response in responses
        for block in response.content
        if isinstance(block, ToolCallBlock)
    ]
    assert [block.name for block in blocks] == ["B", "A", "C"]
    assert [block.id for block in blocks] == [
        "think_call_0",
        "text_call_0",
        "text_call_1",
    ]


async def test_post_tool_text_is_suppressed() -> None:
    """Text after a recovered call stays suppressed, matching the
    pre-existing text_after semantics."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    markup = _ORDERED_MARKUPS[0].replace('"A"', '"web_search"')

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream(
            [
                _make_chunk(content="Let me check.\n"),
                _make_chunk(content=markup),
                _make_chunk(content="The lookup succeeded."),
            ],
        ),
    )

    texts = "".join(_leaked_texts(responses))
    assert "The lookup succeeded." not in texts
    assert "Let me check." in texts
    assert _recovered_names(responses) == ["web_search"]


async def _aggregate(markup_stream: str, partitions: list[list[str]]):
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    results = []
    for parts in partitions:
        responses = await model.parse_stream_for_test(
            datetime.now(),
            FakeAsyncStream([_make_chunk(content=part) for part in parts]),
        )
        text = "".join(_leaked_texts(responses)).strip()
        tools = [
            (block.name, json.loads(block.input))
            for response in responses
            for block in response.content
            if isinstance(block, ToolCallBlock)
        ]
        results.append((text, tools))
    return results


async def test_delivery_is_invariant_to_chunk_boundaries() -> None:
    """The aggregated delivery is identical for every partition of the
    same reply (Leirunlin's chunk-invariance property, #9052 review)."""
    tool_args = {"query": "x", "cmd": "</tool_call> echo"}
    markup = (
        "<tool_call>\n"
        + json.dumps({"name": "web_search", "arguments": tool_args})
        + "\n</tool_call>"
    )
    full = "Let me check.\n" + markup + "\nThe lookup succeeded."
    parts = list(full)
    partitions = [list(parts)]
    partitions.extend(
        ["".join(parts[:i]), "".join(parts[i:])] for i in range(1, len(parts))
    )
    partitions.append([full[:13], full[13:40], full[40:]])

    results = await _aggregate(full, partitions)
    assert all(result == results[0] for result in results), results
    text, tools = results[0]
    assert text == "Let me check."
    assert tools == [("web_search", tool_args)]


def _char_split(content: str) -> list[str]:
    return list(content)


async def test_xml_parameter_with_quote_keeps_boundary() -> None:
    """XML parameter values are not JSON: a ``"`` inside a value must not
    corrupt the close-tag boundary, and following calls still recover."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    markup = (
        "<tool_call>\n<function=write>\n"
        '<parameter=query>27" monitor</parameter>\n'
        "</function>\n</tool_call>\n"
        '<tool_call>{"name":"after","arguments":{}}</tool_call>'
    )

    for parts in ([markup], _char_split(markup)):
        responses = await model.parse_stream_for_test(
            datetime.now(),
            FakeAsyncStream([_make_chunk(content=part) for part in parts]),
        )
        blocks = [
            block
            for response in responses
            for block in response.content
            if isinstance(block, ToolCallBlock)
        ]
        assert [block.name for block in blocks] == ["write", "after"], parts
        assert json.loads(blocks[0].input) == {"query": '27" monitor'}


async def test_literal_close_tag_inside_xml_parameter_is_value() -> None:
    """A ``</tool_call>`` inside an XML parameter value belongs to the
    value when the value closes explicitly (#9052 review)."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    markup = (
        "<tool_call>\n<function=w>\n"
        "<parameter=content>see </tool_call> tag</parameter>\n"
        "</function>\n</tool_call>"
    )

    for parts in ([markup], _char_split(markup)):
        responses = await model.parse_stream_for_test(
            datetime.now(),
            FakeAsyncStream([_make_chunk(content=part) for part in parts]),
        )
        blocks = [
            block
            for response in responses
            for block in response.content
            if isinstance(block, ToolCallBlock)
        ]
        assert [block.name for block in blocks] == ["w"], parts
        assert json.loads(blocks[0].input) == {
            "content": "see </tool_call> tag",
        }


async def test_invalid_call_does_not_suppress_the_reply() -> None:
    """Only validated calls affect text visibility: an invalid block in
    thinking must not hide the reply around it (#9052 review)."""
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
                _make_chunk(
                    reasoning_content='<tool_call>{"name": 42}</tool_call>',
                ),
                _make_chunk(content="Answer."),
            ],
        ),
    )

    assert _recovered_names(responses) == []
    finals = [response for response in responses if response.is_last]
    assert len(finals) == 1
    text_blocks = [
        block for block in finals[0].content if isinstance(block, TextBlock)
    ]
    assert [block.text for block in text_blocks] == ["Answer."]


async def test_text_held_before_a_thinking_call_is_still_delivered() -> None:
    """A buffered fragment keeps its original position: the held ``<`` of
    ``1 <`` precedes the thinking call and survives finalization."""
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
                _make_chunk(content="1 <"),
                _make_chunk(
                    reasoning_content=(
                        '<tool_call>{"name":"check","arguments":{}}'
                        "</tool_call>"
                    ),
                ),
            ],
        ),
    )

    # The dedicated recovery chunk carries the call once; the SDK's
    # accumulated final chunk carries it again by contract, so scope the
    # name assertion to the non-last chunks.
    recovered = _recovered_names(
        [response for response in responses if not response.is_last],
    )
    assert recovered == ["check"]
    finals = [response for response in responses if response.is_last]
    assert len(finals) == 1
    text_blocks = [
        block for block in finals[0].content if isinstance(block, TextBlock)
    ]
    assert [block.text for block in text_blocks] == ["1 <"]
    final_calls = [
        block
        for block in finals[0].content
        if isinstance(block, ToolCallBlock)
    ]
    assert [block.name for block in final_calls] == ["check"]


async def test_prose_mentioning_the_tag_is_literal() -> None:
    """Ordinary prose that merely mentions ``<tool_call>`` neither
    executes nor swallows a subsequent real call (#9052 review)."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream(
            [
                _make_chunk(
                    content="Start with <tool_call> and supply the name. ",
                ),
                _make_chunk(
                    content=(
                        '<tool_call>{"name":"real","arguments":{}}'
                        "</tool_call>"
                    ),
                ),
            ],
        ),
    )

    assert _recovered_names(responses) == ["real"]
    leaked = "".join(_leaked_texts(responses))
    assert "Start with <tool_call> and supply the name." in leaked


async def test_fenced_markdown_example_is_not_executed() -> None:
    """A tool-call example inside a Markdown code fence stays literal."""
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    markup = (
        "Example:\n"
        "```xml\n"
        '<tool_call>{"name":"fenced","arguments":{}}</tool_call>\n'
        "```\n"
        "Done"
    )

    responses = await model.parse_stream_for_test(
        datetime.now(),
        FakeAsyncStream([_make_chunk(content=markup)]),
    )

    assert _recovered_names(responses) == []
    leaked = "".join(_leaked_texts(responses))
    assert '<tool_call>{"name":"fenced","arguments":{}}</tool_call>' in leaked
    assert leaked.endswith("Done")


_ROUND4_SCENARIOS = {
    "json-valid": (
        '<tool_call>{"name":"a","arguments":{"x":1}}</tool_call>',
        ["a"],
    ),
    "json-malformed-args-string": (
        '<tool_call>{"name":"a","arguments":"{\\"x\\":1"}</tool_call>',
        [],
    ),
    "json-non-object-args": (
        '<tool_call>{"name":"a","arguments":42}</tool_call>',
        [],
    ),
    "json-incomplete": (
        '<tool_call>{"name":"a","arguments":{"x":',
        [],
    ),
    "json-consecutive": (
        '<tool_call>{"name":"a","arguments":{}}</tool_call>'
        '<tool_call>{"name":"b","arguments":{}}</tool_call>',
        ["a", "b"],
    ),
    "xml-strict": (
        "<tool_call><function=w>\n"
        "<parameter=x>1</parameter>\n"
        "</function></tool_call>",
        ["w"],
    ),
    "xml-shorthand-consecutive": (
        "<tool_call><function=a><parameter=x>1</tool_call>"
        "<tool_call><function=b><parameter=y>2</parameter></function>"
        "</tool_call>",
        ["a", "b"],
    ),
    "xml-literal-close-in-value": (
        "<tool_call><function=w>\n"
        "<parameter=content>see </tool_call> tag</parameter>\n"
        "</function></tool_call>",
        ["w"],
    ),
    "xml-incomplete": (
        "<tool_call><function=a><parameter=x>1",
        [],
    ),
    "prose-mentions-tag": (
        "Start with <tool_call> and supply the name.",
        [],
    ),
    "inline-code-example": (
        'run `<tool_call>{"name":"x","arguments":{}}</tool_call>` here',
        [],
    ),
    "fenced-example": (
        "Example:\n"
        "```xml\n"
        '<tool_call>{"name":"f","arguments":{}}</tool_call>\n'
        "```\n"
        "Done",
        [],
    ),
}


@pytest.mark.parametrize("scenario", sorted(_ROUND4_SCENARIOS))
async def test_recovery_matrix_is_invariant_to_chunk_boundaries(
    scenario: str,
) -> None:
    """The round-4 verification matrix (#9052 review): valid, malformed,
    incomplete and consecutive JSON/XML calls, Markdown examples and
    literal tags in ordinary text — the same delivery for every chunk
    partition, and the expected calls for each scenario."""
    markup, expected = _ROUND4_SCENARIOS[scenario]
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    mid = len(markup) // 2
    partitions = (
        [markup],
        list(markup),
        [markup[:mid], markup[mid:]],
    )
    results = []
    for parts in partitions:
        responses = await model.parse_stream_for_test(
            datetime.now(),
            FakeAsyncStream([_make_chunk(content=part) for part in parts]),
        )
        results.append(
            (
                _recovered_names(responses),
                "".join(_leaked_texts(responses)),
            ),
        )
    base = results[0]
    assert all(result == base for result in results), (scenario, results)
    assert base[0] == expected, (scenario, base)


async def test_two_stream_delivery_is_invariant_to_chunk_boundaries() -> None:
    """Interleaved text and thinking streams deliver the same visibility
    and the same call set for every chunk boundary (#9052 review):
    visibility is per stream, and calls commit in content order."""
    text_content = (
        '1 < then <tool_call>{"name":"t","arguments":{}}</tool_call> tail'
    )
    think_content = (
        'why <tool_call>{"name":"k","arguments":{}}</tool_call> post'
    )
    model = CompatHarnessOpenAIChatModel(
        credential=OpenAICredential(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        ),
        model="dummy",
        stream=True,
    )
    results = []
    for width in (0, 7):
        if width == 0:
            tparts = [text_content]
            kparts = [think_content]
        else:
            tparts = [
                text_content[i : i + width]
                for i in range(0, len(text_content), width)
            ]
            kparts = [
                think_content[i : i + width]
                for i in range(0, len(think_content), width)
            ]
        chunks = [
            _make_chunk(content=tpart, reasoning_content=kpart)
            for tpart, kpart in zip_longest(tparts, kparts, fillvalue="")
        ]
        responses = await model.call_stream_for_test(FakeAsyncStream(chunks))
        finals = [response for response in responses if response.is_last]
        assert len(finals) == 1
        final = finals[0]
        think_texts = "".join(
            block.thinking
            for block in final.content
            if isinstance(block, ThinkingBlock)
        )
        text_texts = "".join(
            block.text
            for block in final.content
            if isinstance(block, TextBlock)
        )
        calls = [
            (block.name, block.id)
            for block in final.content
            if isinstance(block, ToolCallBlock)
        ]
        results.append((think_texts, text_texts, calls))
    base = results[0]
    assert all(result == base for result in results), results
    assert base == (
        "why ",
        "1 < then ",
        [("k", "think_call_0"), ("t", "text_call_0")],
    )
