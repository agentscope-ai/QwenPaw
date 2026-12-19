# -*- coding: utf-8 -*-
"""Nullable OpenAI-compatible usage must not break model completion events."""

# pylint: disable=protected-access

from datetime import datetime
from types import SimpleNamespace

from agentscope.credential import OpenAICredential
from agentscope.event import ModelCallEndEvent
import pytest

from qwenpaw.providers.openai_chat_model_compat import OpenAIChatModelCompat


class FakeAsyncStream:
    def __init__(self, chunks):
        self._chunks = iter(chunks)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._chunks)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


@pytest.fixture
async def model():
    instance = OpenAIChatModelCompat(
        model="example-model",
        credential=OpenAICredential(api_key="test-key"),
    )
    try:
        yield instance
    finally:
        await instance.client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize(
    ("input_tokens", "output_tokens"),
    [(None, None), (None, 7), (13, None), (0, 0), (13, 7)],
)
async def test_nullable_usage_can_finalize_model_call(
    model,
    streaming,
    input_tokens,
    output_tokens,
):
    wire_usage = SimpleNamespace(
        prompt_tokens=input_tokens,
        completion_tokens=output_tokens,
        prompt_tokens_details=SimpleNamespace(cached_tokens=3),
        cache_write_tokens=5,
    )
    message = SimpleNamespace(content="answer", tool_calls=[])
    if streaming:
        wire_response = FakeAsyncStream(
            [
                SimpleNamespace(
                    id="response-one",
                    choices=[
                        SimpleNamespace(delta=message, finish_reason="stop"),
                    ],
                    usage=wire_usage,
                ),
            ],
        )
        responses = [
            response
            async for response in model._parse_stream_response(
                datetime.now(),
                wire_response,
            )
        ]
        response = responses[-1]
    else:
        response = model._parse_completion_response(
            datetime.now(),
            SimpleNamespace(
                id="response-one",
                choices=[
                    SimpleNamespace(message=message, finish_reason="stop"),
                ],
                usage=wire_usage,
            ),
        )

    usage = response.usage
    assert usage is not None
    # Exercise the consumer that rejected nullable counters in issue #9077.
    event = ModelCallEndEvent(
        reply_id="reply-one",
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_input_tokens=usage.cache_input_tokens,
        cache_creation_input_tokens=usage.cache_creation_input_tokens,
        finished_reason="completed",
    )
    assert event.input_tokens == (0 if input_tokens is None else input_tokens)
    assert event.output_tokens == (
        0 if output_tokens is None else output_tokens
    )
    assert event.cache_input_tokens == 3
    assert event.cache_creation_input_tokens == 5
    assert response.content[0].text == "answer"


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_absent_usage_remains_absent(model, streaming):
    message = SimpleNamespace(content="answer", tool_calls=[])
    if streaming:
        wire_response = FakeAsyncStream(
            [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(delta=message, finish_reason="stop"),
                    ],
                    usage=None,
                ),
            ],
        )
        responses = [
            response
            async for response in model._parse_stream_response(
                datetime.now(),
                wire_response,
            )
        ]
        response = responses[-1]
    else:
        response = model._parse_completion_response(
            datetime.now(),
            SimpleNamespace(
                choices=[
                    SimpleNamespace(message=message, finish_reason="stop"),
                ],
                usage=None,
            ),
        )

    assert response.usage is None
    assert response.content[0].text == "answer"
