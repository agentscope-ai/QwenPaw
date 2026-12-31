# -*- coding: utf-8 -*-
"""Let any Harness read the record of its chat on demand.

The built-in agent has it as a tool, and an external Harness over MCP. What
may be read, and how, is decided where the record is kept, in
``app.chats.harness_history``. What a Harness is handed at the start of a
turn is in ``handoff``.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field

from ...utils.io_utils import run_sync_io


class HistoryReadArguments(BaseModel):
    """The same read-only call is exposed natively and over MCP."""

    model_config = ConfigDict(extra="forbid")
    ref: str | None = Field(
        default=None,
        description=(
            'Copy a ref such as "#12.1.0" from quoted history or a search '
            "result to read that record."
        ),
    )
    offset: int = Field(
        default=0,
        ge=0,
        description=(
            "Read from this source offset with the same ref and no query. "
            "Copy an offset from match_offset or next_offset."
        ),
    )
    query: str = Field(
        default="",
        max_length=256,
        description=(
            "A literal search string. With a ref, find the passage within "
            "that record. Without a ref, search the visible history; an "
            "uploaded file is found by its filename."
        ),
    )
    include_harness: bool = Field(
        default=False,
        description=(
            "When asked who answered or used a tool, include its recorded "
            "Harness. Missing attribution is unknown."
        ),
    )
    cursor: str | None = Field(
        default=None,
        max_length=80,
        description="Copy next_cursor to get the next search page.",
    )


def chat_record_reader(store, session_id, user_id, channel):
    """Bind the chat record to one conversation: ``await read(ref=…)``.

    Every Harness reads the record through this one call: an external one
    over MCP, the built-in agent through its ``recall_history`` tool.
    """

    async def read(**arguments):
        return await run_sync_io(
            store.read_public_history,
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            **arguments,
        )

    return read


def chat_record_tool(read):
    """``recall_history`` for a built-in agent without the scroll strategy.

    Under scroll, the scroll ``recall_history`` tool takes the same ``ref``
    and reads the chat record itself.
    """
    from agentscope.message import TextBlock, ToolResultState
    from agentscope.tool import ToolChunk

    from ..tool_registry import ToolDescriptor

    async def recall_history(**arguments):
        """Read past public messages and tool outputs of this chat by ref.

        Use include_harness=True to verify who answered or used a tool.
        Missing attribution is unknown. Pass next_cursor to continue searching for query. Pass a ref such as
        "#12.1.0" to read that record, using next_offset for each following
        part. Use ref and query to find exact text in a record, and read a
        segment with ref and offset. The record of an uploaded file says where
        the file is stored; open that path with your file tools.
        """
        try:
            if arguments.keys() - HistoryReadArguments.model_fields.keys():
                raise ValueError(
                    "Use only query, ref, offset, cursor, or include_harness. Search with "
                    "the literal source text. To read the surrounding text, "
                    "pass the same ref with its returned character offset.",
                )
            result = json.dumps(await read(**arguments), ensure_ascii=False)
            state = ToolResultState.SUCCESS
        except ValueError as exc:
            result, state = str(exc), ToolResultState.ERROR
        return ToolChunk(
            content=[TextBlock(type="text", text=result)],
            state=state,
        )

    recall_history._tool_descriptor = ToolDescriptor(
        name="recall_history",
        func=recall_history,
        async_execution=True,
        description="Read visible chat history. Use include_harness to verify who acted.",
    )
    return recall_history
