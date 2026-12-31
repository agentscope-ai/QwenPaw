# -*- coding: utf-8 -*-
"""
One conversion path for configured-model consumers and the author test host.
"""

# Host adapters access private ownership state behind the public SDK.
# pylint: disable=protected-access

from contextlib import aclosing
from copy import deepcopy
from collections.abc import Mapping
import math
from contextvars import ContextVar

from .errors import SDKError
from .providers import ModelChunk, ModelUsage
from .events import JSONData
from ._messages import to_host, _from_block, _take_previews

model_deadline = ContextVar("sdk_model_deadline", default=None)


def json_mapping(value: object) -> dict[str, JSONData]:
    def convert(item: object) -> JSONData:
        if item is None or isinstance(item, (str, bool, int)):
            return item
        if isinstance(item, float) and math.isfinite(item):
            return item
        if isinstance(item, (tuple, list)):
            return [convert(part) for part in item]
        if isinstance(item, Mapping) and all(
            isinstance(key, str) for key in item
        ):
            return {key: convert(part) for key, part in item.items()}
        raise SDKError(
            "Fields and model options must contain finite JSON values",
        )

    if not isinstance(value, Mapping):
        raise SDKError("Fields and model options must be mappings")
    if not all(isinstance(key, str) for key in value):
        raise SDKError("Fields and model options must contain string keys")
    return {key: convert(item) for key, item in value.items()}


def public_chunk(chunk, content):
    usage = chunk.usage
    metadata, previews, block_metadata = _take_previews(
        chunk.metadata,
        chunk.content,
    )
    return ModelChunk(
        tuple(
            _from_block(block, previews, block_metadata, str(index))
            for index, block in enumerate(content)
        ),
        chunk.is_last,
        (
            ModelUsage(
                usage.input_tokens,
                usage.output_tokens,
                usage.time,
                usage.cache_creation_input_tokens,
                usage.cache_input_tokens,
                deepcopy(usage.metadata or {}),
            )
            if usage
            else None
        ),
        str(chunk.finished_reason),
        chunk.id,
        metadata,
    )


def model_response(chunk):
    from agentscope.model import ChatResponse, ChatUsage
    from dataclasses import asdict
    from .messages import Message

    message = to_host(
        Message("assistant", chunk.content, metadata=chunk.metadata),
    )
    return ChatResponse(
        content=message.content,
        metadata=message.metadata,
        is_last=chunk.is_last,
        usage=ChatUsage(**asdict(chunk.usage)) if chunk.usage else None,
        finished_reason=chunk.finished_reason,
        **({"id": chunk.id} if chunk.id else {}),
    )


class ModelAccumulator:
    """
    Host delta merging, with the existing message codec for SDK block fields.
    """

    def __init__(self):
        from agentscope.model import ChatResponse

        self.response = ChatResponse(content=[], is_last=True)
        self.blocks, self.metadata, self.block_metadata, self.previews = (
            {},
            {},
            {},
            {},
        )

    def append(self, chunk, converted=None):
        from ._messages import _block_key, _merge_refs

        converted = model_response(chunk) if converted is None else converted
        for public, host in zip(chunk.content, converted.content):
            key = _block_key(host)
            _merge_refs(
                self.block_metadata,
                {key: public.metadata},
                "metadata",
            )
            _merge_refs(
                self.previews,
                {
                    key: (
                        public.attachment.preview_url
                        if public.attachment
                        else ""
                    ),
                },
                "preview URLs",
            )
            self.blocks[key] = public
        self.response.append_chat_response(converted)
        self.metadata.update(deepcopy(chunk.metadata))
        self.response.id = converted.id
        self.response.finished_reason = converted.finished_reason

    def finish(self):
        from ._messages import (
            _block_key,
            _with_previews,
            _preview_refs,
            _metadata_refs,
        )

        blocks = self.response.content
        public = [self.blocks[_block_key(block)] for block in blocks]
        self.response.metadata = _with_previews(
            self.metadata,
            _preview_refs(public, blocks),
            blocks,
            _metadata_refs(public, blocks),
        )
        return self.response


async def stream_model(
    model,
    workspace,
    session_id,
    messages,
    tools,
    tool_choice,
    options,
    *,
    workspace_id=None,
):
    from agentscope.tool import ToolChoice
    from ..agents.model_request import stream_responses
    from ._workspace import configured_workspace_id

    choice = None
    if tool_choice:
        choice = ToolChoice(
            mode=tool_choice.mode,
            tools=list(tool_choice.tools)
            if tool_choice.tools is not None
            else None,
        )
    async with aclosing(
        stream_responses(
            model,
            workspace,
            session_id,
            [to_host(message) for message in messages],
            tools,
            choice,
            options,
            workspace_id=workspace_id or configured_workspace_id(workspace),
        ),
    ) as stream:
        async for chunk in stream:
            yield public_chunk(chunk, () if chunk.is_last else chunk.content)
