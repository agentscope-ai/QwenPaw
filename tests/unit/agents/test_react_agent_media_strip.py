# -*- coding: utf-8 -*-
"""Tests for QwenPawAgent media classification, stripping, and retry.

Covers _is_media_block (dict/object/data-block detection) and
_strip_media_blocks_from_memory (top-level media removal, nested
tool_result output filtering, empty-content placeholder insertion), plus
request-only recovery from provider media-payload rejections.
"""

# pylint: disable=protected-access,redefined-outer-name,unused-argument
from __future__ import annotations

import base64
from io import BytesIO
import json
import os
from types import SimpleNamespace

import httpx
from openai import APIStatusError, AsyncOpenAI
from PIL import Image
import pytest
from agentscope.agent import Agent
from agentscope.event import TextBlockDeltaEvent
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import (
    Base64Source,
    DataBlock,
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultState,
    URLSource,
)
from agentscope.state import AgentState

from qwenpaw.agents import model_factory
from qwenpaw.agents.react_agent import QwenPawAgent
from qwenpaw.agents.tools import view_media
from qwenpaw.agents.tools.send_file import send_file_to_user
from qwenpaw.agents.utils.image_resize import downscale_image_bytes
from qwenpaw.agents.utils.message_request_normalizer import (
    _omit_rejected_media,
    mark_media_omitted_after_overflow,
)
from qwenpaw.constant import MEDIA_UNSUPPORTED_PLACEHOLDER
from qwenpaw.loop.gates import StopAction, StopHandlerResult
from qwenpaw.providers import model_capability_cache
from qwenpaw.providers.fallback_chat_model import (
    FallbackChatModel,
    install_fallback_notice_sink,
)
from qwenpaw.providers.model_capability_cache import get_capability_cache
from qwenpaw.providers.model_cooldown import (
    CooldownPolicy,
    clear_provider_cooldowns,
    is_on_cooldown,
    record_model_failure,
)

_DEEPSEEK_UNSUPPORTED_IMAGE_ERROR = (
    "Error code: 400 - {'error': {'message': 'Failed to deserialize the "
    "JSON body into the target type: messages[106].image[0]: You have "
    "uploaded an unsupported image. Please make sure your image is valid "
    "and has one of the following formats: webp, png, jpeg, and gif.'}}"
)

_MODEL_CAPABILITY_ERROR = (
    "Error code: 400 - {'error': {'message': 'This model does not support "
    "image input.'}}"
)


# Sanitized provider messages reported in #8298 and #8290.
_VIDEO_SCHEMA_ERROR = (
    "Failed to deserialize the JSON body into the target type: "
    "messages[443]: unknown variant `video_url`, "
    "expected one of `text`, `image_url`, `file`"
)
_VIDEO_ZERO_LIMIT = (
    "At most 0 video(s) may be provided in one prompt. (parameter=video)"
)
_VIDEO_ACCOUNT_REJECTION = (
    "Video input isn't available on this account yet. It opens up as your "
    "account builds history. Send text or images instead."
)


def _agent_with_context(context: list) -> QwenPawAgent:
    """Build a bare agent with only a state.context — no model needed."""
    agent = object.__new__(QwenPawAgent)
    agent.state = SimpleNamespace(context=context)
    return agent


def _msg_with(blocks: list) -> Msg:
    """Build a Msg whose content is assigned raw (bypassing block
    validation) so dict media blocks can be inspected by the strip logic."""
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[TextBlock(type="text", text="seed")],
    )
    msg.content = blocks
    return msg


def _reasoning_agent() -> QwenPawAgent:
    """Build the attributes read by the reasoning retry wrapper."""
    agent = object.__new__(QwenPawAgent)
    agent._context_manager = None
    agent._gate_pending_stop = None
    agent._request_context = {}
    agent.state = AgentState()
    agent.state.reply_id = "reply"
    agent.name = "agent"
    agent.model = SimpleNamespace(model_key=None)
    agent._model_rejects_media = lambda: False
    agent._uses_request_time_media_normalization = lambda: True

    async def stop_handlers(final_msg):
        return StopHandlerResult(
            action=StopAction.TERMINATE,
            final_message=final_msg,
        )

    agent._run_stop_handlers = stop_handlers
    return agent


def _media_data_block() -> DataBlock:
    """Build an inline image block accepted by AgentScope validation."""
    return DataBlock(
        source=Base64Source(
            media_type="image/png",
            data="aGVsbG8=",
        ),
    )


def _current_media_context() -> list[Msg]:
    return [
        Msg(
            name="user",
            role="user",
            content=[
                TextBlock(type="text", text="look"),
                _media_data_block(),
            ],
        ),
    ]


def _tool_media_context() -> list[Msg]:
    tool_result = ToolResultBlock(
        id="call-image",
        name="screenshot",
        state=ToolResultState.SUCCESS,
        output="seed",
    )
    tool_result.output = [_media_data_block()]
    return [
        Msg(
            name="agent",
            role="assistant",
            content=[
                TextBlock(type="text", text="calling screenshot"),
                tool_result,
            ],
        ),
    ]


def _historical_media_context() -> list[Msg]:
    return [
        *_current_media_context(),
        Msg(
            name="agent",
            role="assistant",
            content=[TextBlock(type="text", text="accepted")],
        ),
        Msg(
            name="user",
            role="user",
            content=[TextBlock(type="text", text="plain follow-up")],
        ),
    ]


def _dump_context(context: list[Msg]) -> list[dict]:
    """Return the complete stored context for mutation checks."""
    return [msg.model_dump(mode="json") for msg in context]


def _omitted_media_ids(context: list[Msg]) -> set[str]:
    """Return every media id the historical-omission pass recorded."""
    omitted: set[str] = set()
    for msg in context:
        metadata = getattr(msg, "metadata", None)
        if not isinstance(metadata, dict):
            continue
        ids = metadata.get("qwenpaw_omitted_media_ids")
        if isinstance(ids, list):
            omitted.update(str(item) for item in ids)
    return omitted


def _dump_without_omissions(context: list[Msg]) -> list[dict]:
    """Dump the context with omission markers removed for comparison."""
    dumped = _dump_context(context)
    for message in dumped:
        metadata = message.get("metadata")
        if isinstance(metadata, dict):
            metadata.pop("qwenpaw_omitted_media_ids", None)
            # The reason is part of the same marker: it only exists because a
            # block was omitted, so comparing "nothing else changed" has to
            # drop it alongside the ids.
            metadata.pop("qwenpaw_omitted_media_reason", None)
    return dumped


def _formatter(wire_media_count: int = 1) -> SimpleNamespace:
    """Build the formatter state used by media fallback tests."""
    return SimpleNamespace(
        _qwenpaw_last_wire_media_count=wire_media_count,
        _qwenpaw_last_wire_audio_count=0,
        # The images these tests send are base64 and can be re-encoded, so
        # tightening the limits can change the payload.
        _qwenpaw_last_wire_resizable_images=1,
        _qwenpaw_force_strip_media=False,
        _qwenpaw_force_strip_audio=False,
    )


# ---------------------------------------------------------------------------
# _is_media_block
# ---------------------------------------------------------------------------


class TestIsMediaBlock:
    def test_dict_image_is_media(self):
        agent = _agent_with_context([])
        assert agent._is_media_block({"type": "image"}) is True
        assert agent._is_media_block({"type": "audio"}) is True
        assert agent._is_media_block({"type": "video"}) is True
        assert agent._is_media_block({"type": "file"}) is True

    def test_dict_text_not_media(self):
        agent = _agent_with_context([])
        assert agent._is_media_block({"type": "text"}) is False

    def test_object_block_by_type(self):
        agent = _agent_with_context([])
        assert agent._is_media_block(SimpleNamespace(type="image")) is True
        assert agent._is_media_block(SimpleNamespace(type="text")) is False

    def test_data_block_image_mime_is_media(self):
        agent = _agent_with_context([])
        source = SimpleNamespace(media_type="image/png")
        assert (
            agent._is_media_block(
                SimpleNamespace(type="data", source=source),
            )
            is True
        )

    def test_data_block_non_media_mime_not_media(self):
        agent = _agent_with_context([])
        source = SimpleNamespace(media_type="application/json")
        assert (
            agent._is_media_block(
                SimpleNamespace(type="data", source=source),
            )
            is False
        )

    def test_data_block_without_source_not_media(self):
        agent = _agent_with_context([])
        assert (
            agent._is_media_block(
                SimpleNamespace(type="data", source=None),
            )
            is False
        )


# ---------------------------------------------------------------------------
# _strip_media_blocks_from_memory
# ---------------------------------------------------------------------------


class TestStripMediaBlocksFromMemory:
    def test_strips_top_level_media(self):
        msg = _msg_with(
            [
                TextBlock(type="text", text="keep"),
                {"type": "image", "source": {}},
            ],
        )
        agent = _agent_with_context([msg])
        removed = agent._strip_media_blocks_from_memory()
        assert removed == 1
        assert len(msg.content) == 1
        assert msg.content[0].text == "keep"

    def test_non_list_content_skipped(self):
        msg = _msg_with([])
        msg.content = "plain string"
        agent = _agent_with_context([msg])
        assert agent._strip_media_blocks_from_memory() == 0

    def test_empty_content_gets_placeholder(self):
        msg = _msg_with([{"type": "image", "source": {}}])
        agent = _agent_with_context([msg])
        removed = agent._strip_media_blocks_from_memory()
        assert removed == 1
        assert len(msg.content) == 1
        assert msg.content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER

    def test_no_media_returns_zero(self):
        msg = _msg_with([TextBlock(type="text", text="plain")])
        agent = _agent_with_context([msg])
        assert agent._strip_media_blocks_from_memory() == 0
        assert len(msg.content) == 1

    def test_nested_media_in_tool_result_stripped(self):
        tool_result = ToolResultBlock(
            id="t1",
            name="fetch",
            state=ToolResultState.SUCCESS,
            output="seed",
        )
        # Assign raw nested output (bypassing block validation) so a
        # dict media item can be inspected by the strip logic.
        tool_result.output = [
            TextBlock(type="text", text="kept"),
            {"type": "image", "source": {}},
        ]
        msg = _msg_with([tool_result])
        agent = _agent_with_context([msg])
        removed = agent._strip_media_blocks_from_memory()
        assert removed == 1
        # The media item is removed from the nested output, and an explicit
        # marker records the omission so the surviving "kept" text cannot be
        # read as "the media is still there".
        assert len(tool_result.output) == 2
        assert tool_result.output[0].text == "kept"
        assert tool_result.output[-1].text == MEDIA_UNSUPPORTED_PLACEHOLDER

    def test_an_image_loaded_announcement_is_replaced_not_kept(self):
        """The success line must not outlive the media it announces (#8629).

        ``view_image`` returns ``[image, "Image loaded: x.png"]``. Keeping that
        line after the image is stripped tells the model it saw a file the
        request does not carry.
        """
        tool_result = ToolResultBlock(
            id="t1",
            name="view_image",
            state=ToolResultState.SUCCESS,
            output="seed",
        )
        tool_result.output = [
            TextBlock(type="text", text="Image loaded: photo.png"),
            {"type": "image", "source": {"media_type": "image/png"}},
        ]
        msg = _msg_with([tool_result])
        agent = _agent_with_context([msg])

        removed = agent._strip_media_blocks_from_memory()

        assert removed == 1
        texts = [getattr(item, "text", None) for item in tool_result.output]
        assert "Image loaded: photo.png" not in texts, texts
        assert MEDIA_UNSUPPORTED_PLACEHOLDER in texts, texts

    def test_a_third_party_lookalike_survives_in_memory_strip(self):
        """The in-memory fallback must also key on the owning tool.

        A third-party OCR tool returns an image plus "Image loaded: scan.png;
        OCR result: 42". That text is not view_image's announcement, so the
        media may go but the result has to stay.
        """
        text = "Image loaded: scan.png; OCR result: 42"
        tool_result = ToolResultBlock(
            id="t1",
            name="third_party_ocr",
            state=ToolResultState.SUCCESS,
            output="seed",
        )
        tool_result.output = [
            TextBlock(type="text", text=text),
            {"type": "image", "source": {"media_type": "image/png"}},
        ]
        msg = _msg_with([tool_result])
        agent = _agent_with_context([msg])

        removed = agent._strip_media_blocks_from_memory()

        assert removed == 1
        texts = [getattr(item, "text", None) for item in tool_result.output]
        assert text in texts, texts

    def test_a_fallback_hint_is_not_mistaken_for_a_loaded_announcement(self):
        """The multimodal hint occupies the same slot but is not a success line.

        It says the model cannot receive the file, which is still true after
        the strip, so replacing it would drop the only explanation left.
        """
        tool_result = ToolResultBlock(
            id="t1",
            name="view_image",
            state=ToolResultState.SUCCESS,
            output="seed",
        )
        hint = "Multimodal input is not supported by this model."
        tool_result.output = [
            TextBlock(type="text", text=hint),
            {"type": "image", "source": {"media_type": "image/png"}},
        ]
        msg = _msg_with([tool_result])
        agent = _agent_with_context([msg])

        agent._strip_media_blocks_from_memory()

        texts = [getattr(item, "text", None) for item in tool_result.output]
        assert hint in texts, texts

    def test_the_placeholder_names_the_recorded_limit(self):
        """A dimension refusal must not be reported as a body-size limit.

        ``_media_placeholder`` used to hard-code "body size limit", which is
        wrong for the image-dimension and pixel refusals #8785 also routes
        here.
        """
        history = [
            Msg(
                name="user",
                role="user",
                content=[
                    TextBlock(type="text", text="look"),
                    _media_data_block(),
                ],
            ),
            Msg(name="user", role="user", content=[TextBlock(text="next")]),
        ]

        marked = mark_media_omitted_after_overflow(
            history,
            "provider media limit",
        )
        assert marked == 1

        _omit_rejected_media(history)

        text = history[0].content[-1].text
        assert "provider media limit" in text, text
        assert "body size limit" not in text, text

    def test_the_placeholder_keeps_the_body_size_wording_by_default(self):
        """Without a recorded reason the original wording stays unchanged."""
        history = [
            Msg(
                name="user",
                role="user",
                content=[
                    TextBlock(type="text", text="look"),
                    _media_data_block(),
                ],
            ),
            Msg(name="user", role="user", content=[TextBlock(text="next")]),
        ]

        assert mark_media_omitted_after_overflow(history) == 1
        _omit_rejected_media(history)

        text = history[0].content[-1].text
        assert "body size limit" in text, text

    def test_nested_all_media_replaced_with_placeholder(self):
        tool_result = ToolResultBlock(
            id="t1",
            name="fetch",
            state=ToolResultState.SUCCESS,
            output="seed",
        )
        tool_result.output = [{"type": "image", "source": {}}]
        msg = _msg_with([tool_result])
        agent = _agent_with_context([msg])
        removed = agent._strip_media_blocks_from_memory()
        assert removed == 1
        assert tool_result.output == MEDIA_UNSUPPORTED_PLACEHOLDER

    def test_nested_output_not_list_untouched(self):
        tool_result = ToolResultBlock(
            id="t1",
            name="fetch",
            state=ToolResultState.SUCCESS,
            output="plain string output",
        )
        msg = _msg_with([tool_result])
        agent = _agent_with_context([msg])
        removed = agent._strip_media_blocks_from_memory()
        assert removed == 0
        assert tool_result.output == "plain string output"

    def test_counts_across_messages(self):
        msg1 = _msg_with([{"type": "image", "source": {}}])
        msg2 = _msg_with(
            [
                TextBlock(type="text", text="ok"),
                {"type": "video", "source": {}},
            ],
        )
        agent = _agent_with_context([msg1, msg2])
        removed = agent._strip_media_blocks_from_memory()
        assert removed == 2


# ---------------------------------------------------------------------------
# request-only retry for media payload rejections
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_DEEPSEEK_UNSUPPORTED_IMAGE_ERROR, True),
        (
            "Error code: 400 - unsupported image format: application/x-tiff",
            True,
        ),
        ("Error code: 400 - invalid image data in messages[3].image[0]", True),
        ("Error code: 400 - failed to decode the audio payload", True),
        ("Error code: 400 - multiple image inputs are not supported", True),
        (
            "[400] At most 0 video(s) may be provided in one prompt. "
            "(parameter=video)",
            True,
        ),
        (
            "[400] [unsupported_request] Message content supports text "
            "content only. Images, audio and files are not enabled.",
            True,
        ),
        ("Error code: 400 - streaming is not enabled for this key", False),
        (_MODEL_CAPABILITY_ERROR, False),
        (
            "Error code: 400 - image is sensitive: invalid image content",
            False,
        ),
        ("Error code: 400 - resolution not supported", False),
        ("Error code: 400 - invalid request", False),
    ],
)
def test_media_payload_rejection_classifier(
    error: str,
    expected: bool,
) -> None:
    """Classify payload failures without matching capability errors."""
    assert (
        QwenPawAgent._is_media_payload_rejection_error(RuntimeError(error))
        is expected
    )


@pytest.mark.asyncio
async def test_payload_rejection_without_history_tightens_limits(
    monkeypatch,
) -> None:
    """With no historical block to omit, the retry uses smaller limits.

    Deleting the only image would remove what the user is asking about, so
    the request-scoped limits are halved for one retry and restored
    afterwards.
    """
    cache = get_capability_cache()
    cache.clear()
    agent = _reasoning_agent()
    agent.model = SimpleNamespace(model_key="deepseek:deepseek-v4-flash")
    agent.state.context = _current_media_context()
    agent.formatter = _formatter()
    agent.formatter.max_image_side = 8192
    agent.formatter.max_bytes = 2 * 1024 * 1024
    seen: dict[str, int] = {}
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(_DEEPSEEK_UNSUPPORTED_IMAGE_ERROR)
        seen["side"] = agent.formatter.max_image_side
        seen["bytes"] = agent.formatter.max_bytes
        yield Msg(
            name="agent",
            role="assistant",
            content=[TextBlock(type="text", text="recovered")],
        )

    monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)

    try:
        events = [event async for event in agent._reasoning()]

        assert calls == 2
        assert isinstance(events[-1], Msg)
        assert seen == {"side": 4096, "bytes": 1024 * 1024}
        # The tighter limits are borrowed for that one retry only.
        assert agent.formatter.max_image_side == 8192
        assert agent.formatter.max_bytes == 2 * 1024 * 1024
        assert agent.formatter._qwenpaw_force_strip_media is False
    finally:
        cache.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("context_factory", "expected_omitted"),
    [
        (_current_media_context, 0),
        (_tool_media_context, 0),
        (_historical_media_context, 1),
    ],
    ids=["current-media", "tool-media", "historical-media"],
)
async def test_payload_rejection_uses_request_only_retry(
    monkeypatch,
    context_factory,
    expected_omitted,
) -> None:
    """Strip the retry media and mark only historical copies as omitted.

    The active turn keeps its media — the user is asking about it — while
    historical blocks are marked once so later turns stop replaying the same
    rejection. Nothing else in the stored context changes.
    """
    cache = get_capability_cache()
    cache.clear()
    agent = _reasoning_agent()
    agent.model = SimpleNamespace(model_key="deepseek:deepseek-v4-flash")
    agent.state.context = context_factory()
    original_context = agent.state.context
    original_dump = _dump_without_omissions(original_context)
    agent.formatter = _formatter()
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(_DEEPSEEK_UNSUPPORTED_IMAGE_ERROR)
        # Only the historical copy is omitted; the active-turn block stays,
        # so a retry with history marked is not a media-free request.
        assert agent.formatter._qwenpaw_force_strip_media is (
            expected_omitted == 0
        )
        assert agent.formatter._qwenpaw_force_strip_audio is False
        assert agent.state.context is original_context
        assert len(_omitted_media_ids(agent.state.context)) == expected_omitted
        yield Msg(
            name="agent",
            role="assistant",
            content=[TextBlock(type="text", text="recovered")],
        )

    monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)

    try:
        events = [event async for event in agent._reasoning()]

        assert calls == 2
        assert isinstance(events[-1], Msg)
        assert agent.state.context is original_context
        assert len(_omitted_media_ids(agent.state.context)) == expected_omitted
        assert _dump_without_omissions(agent.state.context) == original_dump
        notice = (events[-1].metadata or {}).get("qwenpaw_media_omitted")
        if expected_omitted:
            # The reason has to reach the marker, not just the user notice:
            # it is what the placeholder names on every later turn. These are
            # two separate strings, so the notice assertion cannot cover it.
            recorded = [
                message.metadata.get("qwenpaw_omitted_media_reason")
                for message in agent.state.context
                if isinstance(getattr(message, "metadata"), dict)
            ]
            assert "provider media limit" in recorded, recorded
            assert notice == {
                "count": expected_omitted,
                "reason": "provider media limit",
            }
        else:
            assert notice is None
        assert (
            cache.get(
                "deepseek:deepseek-v4-flash",
                "rejects_media",
                False,
            )
            is False
        )
        assert agent.formatter._qwenpaw_force_strip_media is False
    finally:
        cache.clear()


@pytest.mark.asyncio
async def test_failed_payload_retry_preserves_context(monkeypatch) -> None:
    """A failed media-free retry must not corrupt persisted history."""
    agent = _reasoning_agent()
    agent.state.context = _current_media_context()
    original_context = agent.state.context
    original_dump = _dump_context(original_context)
    agent.formatter = _formatter()
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(_DEEPSEEK_UNSUPPORTED_IMAGE_ERROR)
        if tool_choice == "unreachable-test-sentinel":
            yield None
        raise RuntimeError("retry failed")

    monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)

    with pytest.raises(RuntimeError, match="retry failed"):
        async for _ in agent._reasoning():
            pass

    assert calls == 2
    assert agent.state.context is original_context
    assert _dump_context(agent.state.context) == original_dump
    assert agent.formatter._qwenpaw_force_strip_media is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wire_media_count", "has_formatter"),
    [(0, True), (1, False)],
    ids=["no-wire-media", "no-formatter"],
)
async def test_payload_rejection_without_safe_retry_raises(
    monkeypatch,
    wire_media_count: int,
    has_formatter: bool,
) -> None:
    """Do not retry when the request cannot be safely normalized."""
    agent = _reasoning_agent()
    agent.state.context = _current_media_context()
    original_dump = _dump_context(agent.state.context)
    agent._uses_request_time_media_normalization = lambda: has_formatter
    agent.formatter = _formatter(wire_media_count)
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if tool_choice == "unreachable-test-sentinel":
            yield None
        raise RuntimeError(_DEEPSEEK_UNSUPPORTED_IMAGE_ERROR)

    monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)

    with pytest.raises(RuntimeError, match="unsupported image"):
        async for _ in agent._reasoning():
            pass

    assert calls == 1
    assert _dump_context(agent.state.context) == original_dump


def _error(
    status: int,
    message: str,
    code: str | None = None,
) -> httpx.Response:
    error = {"message": message, "type": "invalid_request_error"}
    if code is not None:
        error["code"] = code
    return httpx.Response(status, json={"error": error})


def _video_account_rejection() -> httpx.Response:
    return httpx.Response(
        403,
        json={
            "error": {
                "message": _VIDEO_ACCOUNT_REJECTION,
                "type": "permission_error",
                "param": None,
                "code": "video_not_available",
            },
        },
    )


def _mimo_bad_request(
    status: int = 400,
    param: str = "",
) -> httpx.Response:
    return httpx.Response(
        status,
        json={
            "error": {
                "code": str(status),
                "message": "Invalid request parameters",
                "param": param,
                "type": "BadRequestError",
            },
        },
    )


def _parts(messages: list[dict]) -> list[dict]:
    return [
        part
        for message in messages
        if isinstance(message.get("content"), list)
        for part in message["content"]
    ]


@pytest.fixture
async def video_session(monkeypatch, tmp_path):
    """Use real file-tool output and wire formatting with a mocked server."""
    monkeypatch.setattr(
        "qwenpaw.config.context.get_current_workspace_dir",
        lambda: tmp_path / "workspace",
    )
    cache = get_capability_cache()
    cache.clear()
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"video")
    sent = await send_file_to_user(str(path))
    pixels = BytesIO()
    Image.new("RGB", (2, 2)).save(pixels, format="PNG")
    image_data = base64.b64encode(pixels.getvalue()).decode("ascii")
    image = DataBlock(
        source=Base64Source(media_type="image/png", data=image_data),
    )
    audio = DataBlock(
        source=Base64Source(media_type="audio/mp3", data="YXVkaW8="),
    )
    video = DataBlock(
        source=URLSource(url=path.as_uri(), media_type="video/mp4"),
    )
    agent = _reasoning_agent()
    agent.model = SimpleNamespace(
        model="test-video",
        model_key="test:video",
        formatter=OpenAIChatFormatter(),
        credential=SimpleNamespace(
            api_key="test-account-key",
            base_url="https://provider.test/v1",
            organization="test-org",
        ),
    )
    agent.formatter = model_factory._install_model_formatter(agent.model)
    agent.state.context = [
        Msg(name="user", role="user", content=[image, audio, video]),
        Msg(
            name="agent",
            role="assistant",
            content=[
                ToolCallBlock(
                    id="send-1",
                    name="send_file_to_user",
                    input=json.dumps({"file_path": str(path)}),
                ),
                ToolResultBlock(
                    id="send-1",
                    name="send_file_to_user",
                    output=sent.content,
                ),
            ],
        ),
        Msg(name="user", role="user", content=[TextBlock(text="continue")]),
    ]
    session = SimpleNamespace(
        agent=agent,
        cache=cache,
        errors=[],
        requests=[],
        other_media=[
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{image_data}"},
            },
            {
                "type": "input_audio",
                "input_audio": {"data": "YXVkaW8=", "format": "mp3"},
            },
        ],
    )

    def respond(request):
        session.requests.append(json.loads(request.content)["messages"])
        if session.errors:
            return session.errors.pop(0)
        return httpx.Response(
            200,
            json={
                "id": "reply",
                "object": "chat.completion",
                "created": 0,
                "model": "test-video",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "done"},
                        "finish_reason": "stop",
                    },
                ],
            },
        )

    async with AsyncOpenAI(
        api_key="test-key",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    ) as client:

        async def call_provider(self, messages, tools, tool_choice=None):
            return await client.chat.completions.create(
                model="test-video",
                messages=await self.formatter.format(messages),
            )

        async def prepare_model_input():
            return {"messages": agent.state.context, "tools": []}

        async def provider_reasoning(self, tool_choice=None):
            response = await self._call_model(
                tool_choice=tool_choice,
                **await self._prepare_model_input(),
            )
            text = response.choices[0].message.content
            yield TextBlockDeltaEvent(
                reply_id=self.state.reply_id,
                block_id="response-text",
                delta=text,
            )
            yield Msg(
                name="agent",
                role="assistant",
                content=[TextBlock(text=text)],
            )

        monkeypatch.setattr(agent, "_prepare_model_input", prepare_model_input)
        monkeypatch.setattr(Agent, "_call_model", call_provider)
        monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)
        try:
            yield session
        finally:
            cache.clear()


def _assert_recovery(session, video_counts, learned):
    snapshots = [
        {
            "videos": model_factory._count_wire_video_blocks(request),
            "other_media": [
                part
                for part in _parts(request)
                if part.get("type") in ("image_url", "input_audio")
            ],
        }
        for request in session.requests
    ]
    assert snapshots == [
        {"videos": count, "other_media": session.other_media}
        for count in video_counts
    ]
    assert {
        key: session.cache.get("test:video", key, False)
        for key in ("rejects_video", "rejects_audio", "rejects_media")
    } == {
        "rejects_video": learned,
        "rejects_audio": False,
        "rejects_media": False,
    }
    assert {
        kind: getattr(
            session.agent.formatter,
            f"_qwenpaw_force_strip_{kind}",
            False,
        )
        for kind in ("video", "audio", "media")
    } == {"video": False, "audio": False, "media": False}


@pytest.mark.parametrize("with_current_video", [False, True])
async def test_generic_400_with_historical_tool_video_recovers_each_turn(
    video_session,
    monkeypatch,
    tmp_path,
    with_current_video,
):
    session = video_session
    agent = session.agent
    monkeypatch.setattr(
        view_media,
        "_check_multimodal_support",
        lambda modality: True,
    )
    clip = tmp_path / "history.mp4"
    clip.write_bytes(b"video")
    video = await view_media.view_video(str(clip))
    archive = tmp_path / "attachment.zip"
    archive.write_bytes(b"zip")
    sent = await send_file_to_user(str(archive))
    # Windows can report this MIME type instead of application/zip.
    sent.content[0].source.media_type = "application/x-zip-compressed"

    agent.state.context = [
        Msg(name="user", role="user", content=[TextBlock(text="Inspect")]),
    ]
    agent.state.context.extend(
        Msg(
            name="agent",
            role="assistant",
            content=[
                ToolCallBlock(id=name, name=name, input="{}"),
                ToolResultBlock(id=name, name=name, output=result.content),
            ],
        )
        for name, result in [
            ("view_video", video),
            ("send_file_to_user", sent),
        ]
    )
    agent.state.context.append(
        Msg(name="agent", role="assistant", content=[TextBlock(text="OK")]),
    )

    for question, attach_video in (
        ("Continue", with_current_video),
        ("One more question", False),
    ):
        content = [TextBlock(text=question)]
        if attach_video:
            content.append(
                DataBlock(
                    source=URLSource(
                        url=(tmp_path / "clip.mp4").as_uri(),
                        media_type="video/mp4",
                    ),
                ),
            )
        agent.state.context.append(
            Msg(name="user", role="user", content=content),
        )
        before = _dump_context(agent.state.context)
        session.errors.append(_mimo_bad_request())
        events = [event async for event in agent._reasoning()]

        assert events[-1].content[0].text == "done"
        assert _dump_context(agent.state.context) == before

    video_count = 2 if with_current_video else 1
    assert [
        model_factory._count_wire_media_blocks(request)
        for request in session.requests
    ] == [video_count, 0, video_count, 0]
    for index, request in enumerate(session.requests):
        tool_results = {
            msg["tool_call_id"]: msg["content"]
            for msg in request
            if msg["role"] == "tool"
        }
        # Odd requests are the media-free retry. It replaces the success line
        # rather than keeping it: a surviving "Video loaded:" would tell the
        # model it received a file the request does not carry (#8629). The
        # request before the retry still carries the media, so its line stays.
        if index % 2 == 1:
            assert (
                "Video loaded: history.mp4" not in tool_results["view_video"]
            )
            assert MEDIA_UNSUPPORTED_PLACEHOLDER in tool_results["view_video"]
        else:
            assert "Video loaded: history.mp4" in tool_results["view_video"]
        assert "attachment.zip" in tool_results["send_file_to_user"]
        assert (
            f"File prepared for delivery." in tool_results["send_file_to_user"]
        )
    for key in ("rejects_video", "rejects_audio", "rejects_media"):
        assert not session.cache.get("test:video", key, False)
    assert not agent.formatter._qwenpaw_force_strip_media


async def test_generic_400_reports_omitted_current_attachments(video_session):
    session = video_session
    agent = session.agent
    agent.state.context = agent.state.context[:1]
    before = _dump_context(agent.state.context)
    session.errors.append(_mimo_bad_request())

    events = [event async for event in agent._reasoning()]

    assert [
        model_factory._count_wire_media_blocks(request)
        for request in session.requests
    ] == [3, 0]
    assert isinstance(events[0], TextBlockDeltaEvent)
    for event in (events[0], events[-1]):
        assert event.metadata.get("qwenpaw_media_omitted") == {
            "count": 3,
            "reason": "retry without media",
        }
    assert _dump_context(agent.state.context) == before


@pytest.mark.parametrize(
    ("status", "param"),
    [(422, ""), (400, "temperature")],
)
async def test_generic_error_with_media_but_wrong_status_or_named_parameter(
    video_session,
    status,
    param,
):
    session = video_session
    session.errors.append(_mimo_bad_request(status, param))
    with pytest.raises(APIStatusError, match="Invalid request parameters"):
        _ = [event async for event in session.agent._reasoning()]
    _assert_recovery(session, [2], learned=False)


@pytest.mark.parametrize(
    "tool_error",
    [
        {"code": "invalid_function_parameters"},
        {"details": {"path": "tools[0].function.parameters"}},
    ],
    ids=["error-code", "parameter-path"],
)
async def test_generic_400_with_tool_parameter_error_does_not_retry(
    video_session,
    tool_error,
):
    session = video_session
    before = _dump_context(session.agent.state.context)
    session.errors.append(
        httpx.Response(
            400,
            json={
                "error": {
                    "message": "Invalid request parameters",
                    "code": "400",
                    "param": "",
                    **tool_error,
                },
            },
        ),
    )

    with pytest.raises(APIStatusError, match="Invalid request parameters"):
        _ = [event async for event in session.agent._reasoning()]

    _assert_recovery(session, [2], learned=False)
    assert _dump_context(session.agent.state.context) == before


@pytest.mark.parametrize(
    ("message", "filter_field", "filter_value"),
    [
        ("Invalid request parameters", "code", "content_filter"),
        ("Invalid request parameters", "type", "content_filter"),
        (
            "The provided URL does not appear to be valid",
            "code",
            "content_filter",
        ),
        ("Invalid request parameters", "code", "DataInspectionFailed"),
        ("Invalid request parameters", "type", "data_inspection_failed"),
    ],
)
async def test_content_filter_does_not_retry_with_media(
    video_session,
    message,
    filter_field,
    filter_value,
):
    session = video_session
    session.errors.append(
        httpx.Response(
            400,
            json={
                "error": {
                    "message": message,
                    "param": "",
                    filter_field: filter_value,
                },
            },
        ),
    )
    with pytest.raises(APIStatusError, match=message):
        _ = [event async for event in session.agent._reasoning()]
    _assert_recovery(session, [2], learned=False)


async def test_generic_400_media_free_retry_is_attempted_only_once(
    video_session,
):
    session = video_session
    session.errors.extend([_mimo_bad_request(), _mimo_bad_request()])
    with pytest.raises(APIStatusError, match="Invalid request parameters"):
        _ = [event async for event in session.agent._reasoning()]
    assert [
        model_factory._count_wire_media_blocks(request)
        for request in session.requests
    ] == [4, 0]
    assert not session.agent.formatter._qwenpaw_force_strip_media


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (422, _VIDEO_SCHEMA_ERROR),
        (400, _VIDEO_ZERO_LIMIT),
    ],
    ids=["deepseek-schema", "zero-video-budget"],
)
async def test_video_rejection_recovers_and_next_turn_skips_video(
    video_session,
    status,
    message,
):
    session = video_session
    agent = session.agent
    before = [msg.model_dump() for msg in agent.state.context]
    session.errors.append(_error(status, message))
    first = [event async for event in agent._reasoning()]
    second = [event async for event in agent._reasoning()]

    assert [events[-1].content[0].text for events in (first, second)] == [
        "done",
        "done",
    ]
    _assert_recovery(session, [2, 0, 0], learned=True)
    assert [msg.model_dump() for msg in agent.state.context] == before


@pytest.mark.parametrize(
    "rejection",
    [
        _video_account_rejection(),
        _error(403, _VIDEO_ACCOUNT_REJECTION),
        _error(403, "Video input is not available. Send images instead."),
        _error(
            403,
            "This model does not support video. Send images instead.",
            "video_not_available",
        ),
    ],
    ids=["account-code", "account-text", "image-alternative", "video-only"],
)
async def test_video_account_rejection_recovers_and_next_turn_skips_video(
    video_session,
    caplog,
    rejection,
):
    session = video_session
    agent = session.agent
    before = [msg.model_dump() for msg in agent.state.context]
    session.errors.append(rejection)

    first = [event async for event in agent._reasoning()]
    second = [event async for event in agent._reasoning()]

    assert [events[-1].content[0].text for events in (first, second)] == [
        "done",
        "done",
    ]
    _assert_recovery(session, [2, 0, 0], learned=False)
    account_fingerprint = agent._video_account_scope_fingerprint(
        "test:video",
    )
    assert account_fingerprint is not None
    cached_fingerprint = session.cache.get(
        "test:video",
        "rejects_video_account",
    )
    assert cached_fingerprint == account_fingerprint
    assert "test-account-key" not in caplog.text
    assert [msg.model_dump() for msg in agent.state.context] == before


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("api_key", "different-account-key"),
        ("base_url", "https://other-provider.test/v1"),
        ("organization", "other-org"),
    ],
)
async def test_video_account_rejection_cache_isolated_by_credentials(
    video_session,
    field,
    value,
):
    session = video_session
    agent = session.agent
    session.errors.append(_video_account_rejection())

    _ = [event async for event in agent._reasoning()]
    setattr(agent.model.credential, field, value)
    _ = [event async for event in agent._reasoning()]

    video_counts = [
        model_factory._count_wire_video_blocks(request)
        for request in session.requests
    ]
    assert video_counts == [2, 0, 2]


async def test_video_account_rejection_skips_cache_for_dynamic_credentials(
    video_session,
):
    session = video_session
    agent = session.agent
    agent.model.credential.api_key = "oauth-per-request"
    session.errors.append(_video_account_rejection())

    _ = [event async for event in agent._reasoning()]
    _ = [event async for event in agent._reasoning()]

    video_counts = [
        model_factory._count_wire_video_blocks(request)
        for request in session.requests
    ]
    assert video_counts == [2, 0, 2]


async def test_video_account_rejection_cache_expires(
    video_session,
    monkeypatch,
):
    session = video_session
    now = [100.0]
    monkeypatch.setattr(
        model_capability_cache.time,
        "monotonic",
        lambda: now[0],
    )
    session.errors.append(_video_account_rejection())

    _ = [event async for event in session.agent._reasoning()]
    now[0] += 300
    _ = [event async for event in session.agent._reasoning()]

    video_counts = [
        model_factory._count_wire_video_blocks(request)
        for request in session.requests
    ]
    assert video_counts == [2, 0, 2]


@pytest.mark.parametrize("code", [None, "video_not_available"])
@pytest.mark.parametrize(
    ("message", "learn_global"),
    [
        ("This model does not support video or image input", False),
        ("This model does not support video or audio input", False),
        (
            "Video input is not available. "
            "This model does not support image or video input.",
            False,
        ),
        ("Video input is not available. This model is text-only.", True),
    ],
)
async def test_mixed_media_rejection_uses_media_free_retry(
    video_session,
    message,
    learn_global,
    code,
):
    session = video_session
    before = _dump_context(session.agent.state.context)
    session.errors.append(_error(400, message, code))
    events = [event async for event in session.agent._reasoning()]

    assert events[-1].content[0].text == "done"
    assert [
        [part["type"] for part in _parts(request) if part["type"] != "text"]
        for request in session.requests
    ] == [["image_url", "input_audio", "video_url", "video_url"], []]
    assert _dump_context(session.agent.state.context) == before
    assert session.cache.get("test:video", "rejects_video_account") is None
    assert {
        key: session.cache.get("test:video", key, False)
        for key in ("rejects_video", "rejects_audio", "rejects_media")
    } == {
        "rejects_video": False,
        "rejects_audio": False,
        "rejects_media": learn_global,
    }
    assert {
        kind: getattr(
            session.agent.formatter,
            f"_qwenpaw_force_strip_{kind}",
            False,
        )
        for kind in ("video", "audio", "media")
    } == {"video": False, "audio": False, "media": False}


async def test_positive_video_limit_does_not_disable_next_valid_input(
    video_session,
):
    session = video_session
    session.errors.append(
        _error(400, "At most 1 video(s) may be provided in one prompt."),
    )
    _ = [event async for event in session.agent._reasoning()]
    # Keep one video, removing the redundant file-delivery exchange.
    session.agent.state.context = session.agent.state.context[:1]
    _ = [event async for event in session.agent._reasoning()]
    _assert_recovery(session, [2, 0, 1], learned=False)


async def test_failed_video_retry_does_not_learn_or_mutate_history(
    video_session,
):
    session = video_session
    before = [msg.model_dump() for msg in session.agent.state.context]
    session.errors.extend(
        [_error(422, _VIDEO_SCHEMA_ERROR), _error(400, "invalid request")],
    )
    with pytest.raises(APIStatusError, match="invalid request"):
        _ = [event async for event in session.agent._reasoning()]
    _assert_recovery(session, [2, 0], learned=False)
    assert [msg.model_dump() for msg in session.agent.state.context] == before


@pytest.mark.parametrize(
    ("make_error", "match"),
    [
        (lambda: _error(422, _VIDEO_SCHEMA_ERROR), "unknown variant"),
        (_mimo_bad_request, "Invalid request parameters"),
    ],
)
async def test_media_fallback_without_wire_media_does_not_retry(
    video_session,
    make_error,
    match,
):
    session = video_session
    session.agent.state.context = [
        Msg(name="user", role="user", content=[TextBlock(text="hello")]),
    ]
    session.errors.append(make_error())
    with pytest.raises(APIStatusError, match=match):
        _ = [event async for event in session.agent._reasoning()]
    assert len(session.requests) == 1
    assert session.cache.get("test:video", "rejects_video", False) is False


async def test_cached_audio_and_video_flags_clear_after_unrelated_failure(
    video_session,
):
    session = video_session
    session.cache.learn("test:video", "rejects_video", True)
    session.cache.learn("test:video", "rejects_audio", True)
    session.errors.append(_error(401, "invalid API key"))
    with pytest.raises(APIStatusError, match="invalid API key"):
        _ = [event async for event in session.agent._reasoning()]
    assert len(session.requests) == 1
    assert [
        part
        for part in _parts(session.requests[0])
        if part.get("type") in ("image_url", "input_audio", "video_url")
    ] == session.other_media[:1]
    assert {
        kind: getattr(session.agent.formatter, f"_qwenpaw_force_strip_{kind}")
        for kind in ("video", "audio")
    } == {"video": False, "audio": False}


async def test_video_cache_expires_and_is_scoped_to_model(
    video_session,
    monkeypatch,
):
    session = video_session
    now = [100.0]
    monkeypatch.setattr(
        model_capability_cache.time,
        "monotonic",
        lambda: now[0],
    )
    monkeypatch.setattr(
        model_capability_cache,
        "CAPABILITY_CACHE_TTL_SECONDS",
        1800,
    )
    session.errors.append(_error(422, _VIDEO_SCHEMA_ERROR))
    _ = [event async for event in session.agent._reasoning()]
    session.agent.model.model_key = "test:other-video-model"
    _ = [event async for event in session.agent._reasoning()]
    session.agent.model.model_key = "test:video"
    now[0] += 1801
    _ = [event async for event in session.agent._reasoning()]
    _assert_recovery(session, [2, 0, 2, 2], learned=False)


@pytest.mark.parametrize(
    ("message", "retry", "learn"),
    [
        (_VIDEO_SCHEMA_ERROR, True, True),
        (_VIDEO_ZERO_LIMIT, True, True),
        ("unknown variant `input_video`", True, True),
        ("This model does not support video input", True, True),
        ("video input is not supported", True, True),
        (_VIDEO_ACCOUNT_REJECTION, True, False),
        ("At most 2 videos may be provided in one prompt", True, False),
        ("unknown variant `input_audio`, expected `video_url`", False, False),
        ("unknown variant `image_url`", False, False),
        ("invalid video URL", False, False),
        ("video content_safety rejection", False, False),
    ],
)
def test_video_classifier_distinguishes_capability_from_request_limits(
    message,
    retry,
    learn,
):
    error = RuntimeError(message)
    assert {
        "retry": QwenPawAgent._is_video_fallback_error(error),
        "learn": QwenPawAgent._is_video_capability_error(error),
    } == {"retry": retry, "learn": learn}


@pytest.mark.parametrize(
    "message",
    [
        "Send text or images instead.",
        "Video input is not available. This model does not support video.",
    ],
)
def test_video_classifier_uses_structured_account_rejection_code(message):
    error = SimpleNamespace(
        code="video_not_available",
        body={
            "message": message,
            "type": "permission_error",
            "param": None,
            "code": "video_not_available",
        },
    )

    assert QwenPawAgent._is_video_fallback_error(error) is True
    assert QwenPawAgent._is_video_account_rejection_error(error) is True
    assert QwenPawAgent._is_video_capability_error(error) is False


def test_account_video_cache_skips_models_with_fallbacks():
    agent = _reasoning_agent()
    agent.model = SimpleNamespace(
        model_key="test:video",
        credential=SimpleNamespace(api_key="test-account-key"),
        _models=[object(), object()],
    )

    assert agent._video_account_scope_fingerprint("test:video") is None


# ---------------------------------------------------------------------------
# Review follow-ups: retry and omission reporting
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_video_only_rejection_keeps_historical_images() -> None:
    """``At most 0 video(s)`` is about video; stored images must survive.

    Treating it as a generic media-payload rejection marked every media
    block as omitted, so a follow-up question about the image could no
    longer be answered.
    """
    agent: QwenPawAgent = object.__new__(QwenPawAgent)
    agent._last_wire_request_had_video = lambda: True
    agent._last_wire_request_had_media = lambda: True

    assert agent._is_video_only_media_rejection(
        RuntimeError(_VIDEO_ZERO_LIMIT),
    )
    # A schema that does not know `video_url` is a video-only refusal too.
    assert agent._is_video_only_media_rejection(
        RuntimeError(_VIDEO_SCHEMA_ERROR),
    )
    # An envelope that names only the image variant is not this case: the
    # video was not what the provider refused.
    assert not agent._is_video_only_media_rejection(
        RuntimeError("unknown variant `image_url`"),
    )
    # Neither is a request that carried no video at all.
    agent._last_wire_request_had_video = lambda: False
    assert not agent._is_video_only_media_rejection(
        RuntimeError(_VIDEO_ZERO_LIMIT),
    )


def test_tighten_never_raises_a_limit_toward_its_floor() -> None:
    """A limit already below its floor must not be raised to it.

    ``256 px / 64 KiB`` used to become ``512 px / 128 KiB``, which allows a
    larger image after the provider rejected the previous one.
    """
    agent: QwenPawAgent = object.__new__(QwenPawAgent)
    formatter = _formatter()
    formatter.max_image_side = 256
    formatter.max_bytes = 64 * 1024
    agent._get_active_formatter = lambda: formatter

    assert agent._tighten_media_limits() is None
    assert formatter.max_image_side == 256
    assert formatter.max_bytes == 64 * 1024
    assert (
        getattr(formatter, "_qwenpaw_media_limits_tightened", False) is False
    )


def test_tighten_starts_from_the_rejected_image_side() -> None:
    """A 2000 px image under an 8192 px cap must actually shrink.

    Halving the configured cap to 4096 px left the image untouched, so the
    retry resent byte-for-byte identical data.
    """
    agent: QwenPawAgent = object.__new__(QwenPawAgent)
    formatter = _formatter()
    formatter.max_image_side = 8192
    formatter.max_bytes = 2 * 1024 * 1024
    formatter._qwenpaw_last_wire_max_image_side = 2000
    agent._get_active_formatter = lambda: formatter

    saved = agent._tighten_media_limits()

    assert saved == (8192, 2 * 1024 * 1024)
    assert formatter.max_image_side == 1000
    assert formatter.max_bytes == 1024 * 1024


def test_tighten_skips_the_retry_when_only_the_bytes_change() -> None:
    """One limit can still tighten while the other stays put."""
    agent: QwenPawAgent = object.__new__(QwenPawAgent)
    formatter = _formatter()
    formatter.max_image_side = 256
    formatter.max_bytes = 8 * 1024 * 1024
    agent._get_active_formatter = lambda: formatter

    assert agent._tighten_media_limits() == (256, 8 * 1024 * 1024)
    assert formatter.max_image_side == 256
    assert formatter.max_bytes == 4 * 1024 * 1024


@pytest.mark.asyncio
async def test_a_reasoning_iteration_keeps_the_pending_omission_count(
    monkeypatch,
) -> None:
    """A tool call runs another iteration; the notice must survive it."""
    agent = _reasoning_agent()
    agent._media_omission_notice = {
        "count": 2,
        "reason": "provider media limit",
    }

    async def provider_reasoning(self, tool_choice=None):
        yield Msg(
            name="agent",
            role="assistant",
            content=[TextBlock(type="text", text="tool called")],
        )

    monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)

    _ = [event async for event in agent._reasoning()]

    assert agent._media_omission_notice == {
        "count": 2,
        "reason": "provider media limit",
    }


def test_every_wire_media_block_is_counted_even_when_unlabelled() -> None:
    """An HTTPS ``image_url`` has no MIME type, but it is still a block.

    Counting labels instead of blocks made two removed media blocks read as
    a single omission.
    """
    from qwenpaw.agents.model_factory import _describe_wire_media_blocks

    blocks = [
        {
            "type": "image_url",
            "image_url": {"url": "https://example.test/a.png"},
        },
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,aGVsbG8="},
        },
    ]

    labels = _describe_wire_media_blocks(blocks)

    assert len(labels) == 2
    assert labels[0].endswith("unknown")


@pytest.mark.asyncio
async def test_the_omission_notice_rides_an_event_consumers_receive():
    """``AgentExecutor`` never forwards the final ``Msg``.

    It drives ``reply_stream`` with the default ``yield_final_msg=False``, and
    the envelope returns nothing at all for ``REPLY_END``. A notice attached
    only to those never reaches Console or a channel, so it rides the same
    streamed events the model-fallback notice rides.
    """
    from qwenpaw.runtime.envelope import Envelope

    agent: QwenPawAgent = object.__new__(QwenPawAgent)
    agent._media_omission_notice = {
        "count": 2,
        "reason": "provider media limit",
    }

    event = TextBlockDeltaEvent(reply_id="r", block_id="b", delta="ok")
    agent._attach_media_omission_notice(event)

    assert event.metadata["qwenpaw_media_omitted"] == {
        "count": 2,
        "reason": "provider media limit",
    }

    # The envelope is what the executor hands to Console and channels.
    outputs = [obj async for obj in Envelope("s").translate_event(event)]
    assert any(
        "qwenpaw_media_omitted" in (getattr(obj, "metadata", None) or {})
        for obj in outputs
    )


# ---------------------------------------------------------------------------
# Review follow-ups, round 2
# ---------------------------------------------------------------------------


def test_an_image_url_does_not_spend_the_resize_retry() -> None:
    """A forwarded HTTPS image cannot shrink, so tightening must not retry.

    ``image_url`` is sent verbatim, so a smaller limit leaves the payload
    byte for byte identical — that is what produced three requests carrying
    the same URL before the turn failed.
    """
    agent: QwenPawAgent = object.__new__(QwenPawAgent)
    formatter = _formatter()
    formatter.max_image_side = 8192
    formatter.max_bytes = 2 * 1024 * 1024
    formatter._qwenpaw_last_wire_max_image_side = 0
    formatter._qwenpaw_last_wire_resizable_images = 0
    agent._get_active_formatter = lambda: formatter

    assert agent._tighten_media_limits() is None
    assert formatter.max_image_side == 8192


def test_audio_and_video_count_limits_are_modality_specific() -> None:
    """These refusals must not reach the generic media path.

    Generic recovery answers a refusal by marking media blocks as omitted,
    which drops the images the user is still asking about.
    """
    for message in (
        "At most 0 audio(s) may be provided in one prompt.",
        "Multiple videos: at most 1 video may be provided.",
        "unknown variant `video_url`",
    ):
        assert QwenPawAgent._is_modality_specific_media_rejection(
            RuntimeError(message),
        ), message

    # A refusal that names images or the payload is the generic path's job.
    for message in (
        "image dimensions exceed the maximum",
        "too many media items",
        "At most 3 images and 2 videos may be provided",
    ):
        assert not QwenPawAgent._is_modality_specific_media_rejection(
            RuntimeError(message),
        ), message


@pytest.mark.asyncio
async def test_the_completed_message_keeps_the_omission_notice():
    """Channels read the notice from the completed message, not the deltas.

    ``Envelope.finalize()`` builds that message from accumulated text, so it
    starts without any metadata. A notice that only rode the deltas reached
    Console consumers and nothing else.
    """
    from qwenpaw.runtime.envelope import Envelope

    notice = {"count": 2, "reason": "provider media limit"}
    envelope = Envelope("s")
    event = TextBlockDeltaEvent(reply_id="r", block_id="b", delta="ok")
    event.metadata["qwenpaw_media_omitted"] = notice

    _ = [obj async for obj in envelope.translate_event(event)]
    finalized = [obj async for obj in envelope.finalize()]

    completed = [
        obj for obj in finalized if getattr(obj, "object", "") == "message"
    ]
    assert completed, [
        getattr(obj, "object", type(obj).__name__) for obj in finalized
    ]
    assert completed[0].metadata["qwenpaw_media_omitted"] == notice


@pytest.mark.asyncio
async def test_a_successful_resize_does_not_report_an_omission(
    monkeypatch,
) -> None:
    """A smaller rendition removes nothing, so the notice must stay empty.

    The notice counts media that did not reach the model. A 2000 px image
    accepted at 1000 px did reach it, and reporting an omission there told
    the user their image was dropped when it was not.
    """
    cache = get_capability_cache()
    cache.clear()
    agent = _reasoning_agent()
    agent.model = SimpleNamespace(model_key="test:media")
    agent.state.context = _current_media_context()
    agent.formatter = _formatter()
    agent.formatter.max_image_side = 8192
    agent.formatter.max_bytes = 2 * 1024 * 1024
    agent.formatter._qwenpaw_last_wire_max_image_side = 2000
    agent._media_omission_notice = None
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("image size exceeds the maximum allowed pixels")
        yield Msg(
            name="agent",
            role="assistant",
            content=[TextBlock(type="text", text="recovered")],
        )

    monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)

    events = [event async for event in agent._reasoning()]

    assert calls == 2
    assert events[-1].content[0].text == "recovered"
    assert agent._media_omission_notice is None


def test_a_positive_audio_limit_routes_to_the_audio_handler() -> None:
    """``Multiple audio(s): at most 1`` is an audio count limit.

    The generic media path answers a refusal by marking media blocks as
    omitted, so with one image and two audio clips in history the image
    became unreachable on later turns.
    """
    for message in (
        "Multiple audio(s): at most 1 audio(s) may be provided.",
        "At most 2 audio(s) may be provided in one prompt.",
        "At most 0 audio(s) may be provided in one prompt.",
    ):
        assert QwenPawAgent._is_audio_count_limit_error(
            RuntimeError(message),
        ), message

    # A refusal about images is not this handler's job.
    assert not QwenPawAgent._is_audio_count_limit_error(
        RuntimeError("At most 1 image may be provided in one prompt."),
    )


def test_a_tool_schema_error_is_not_media_recovery() -> None:
    """A failing tool parameter must not mark media as omitted.

    ``code=invalid_function_parameters`` with
    ``param=tools[0].function.parameters`` names the tool schema. The
    classifier matched "image" in ``resize_image`` and "dimensions" in a
    field name, then dropped a valid historical image.
    """
    error = RuntimeError(
        "Error code: 400 - {'error': {'code': "
        "'invalid_function_parameters', 'message': 'Invalid schema for "
        "function resize_image: parameters must have dimensions', "
        "'param': 'tools[0].function.parameters'}}",
    )
    assert not QwenPawAgent._is_media_payload_rejection_error(error)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        "animated image is not supported",
        "At most 1 image(s) may be provided in one prompt.",
        "Multiple images: at most 1 image may be provided.",
    ],
)
async def test_media_shape_rejections_skip_the_resize_retry(
    monkeypatch,
    message,
) -> None:
    """Animation and image-count refusals cannot be fixed by resizing.

    The retry used to halve the limits and resend the same payload: an
    animated GIF went out three times unchanged, and a provider allowing
    one image received two images on all three attempts. These refusals
    belong to the bounded media-free fallback instead.
    """
    agent = _reasoning_agent()
    agent.model = SimpleNamespace(model_key="test:media")
    agent.state.context = _current_media_context()
    agent.formatter = _formatter()
    agent.formatter.max_image_side = 8192
    agent.formatter.max_bytes = 2 * 1024 * 1024
    agent.formatter._qwenpaw_last_wire_max_image_side = 2000
    agent._media_omission_notice = None
    seen: dict[str, object] = {}
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(message)
        seen["strip"] = agent.formatter._qwenpaw_force_strip_media
        seen["side"] = agent.formatter.max_image_side
        yield Msg(
            name="agent",
            role="assistant",
            content=[TextBlock(type="text", text="recovered")],
        )

    monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)

    events = [event async for event in agent._reasoning()]

    assert calls == 2
    assert events[-1].content[0].text == "recovered"
    assert seen["side"] == 8192, "the resize limits must not be tightened"
    assert seen["strip"] is True, "the media-free fallback must run"
    assert (
        getattr(
            agent.formatter,
            "_qwenpaw_media_limits_tightened",
            False,
        )
        is False
    )


@pytest.mark.asyncio
async def test_omitting_history_keeps_the_active_turn_image(
    monkeypatch,
) -> None:
    """Only the historical image is omitted; the current one still goes out.

    The outer retry stripped every media block once any historical block
    was omitted, so a turn with one historical and one current image
    retried with zero images, and the notice counted one loss while two
    left the request.
    """
    from agentscope.message import DataBlock, Base64Source

    agent = _reasoning_agent()
    agent.model = SimpleNamespace(model_key="test:media")
    agent.state.context = [
        Msg(
            name="user",
            role="user",
            content=[
                TextBlock(type="text", text="older"),
                DataBlock(
                    id="hist-image",
                    source=Base64Source(
                        media_type="image/png",
                        data="aGVsbG8=",
                    ),
                ),
            ],
        ),
        Msg(
            name="user",
            role="user",
            content=[
                TextBlock(type="text", text="current"),
                DataBlock(
                    id="active-image",
                    source=Base64Source(
                        media_type="image/png",
                        data="d29ybGQ=",
                    ),
                ),
            ],
        ),
    ]
    agent.formatter = _formatter(wire_media_count=2)
    agent._media_omission_notice = None
    seen: dict[str, object] = {}
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("image dimensions exceed the maximum")
        seen["strip"] = agent.formatter._qwenpaw_force_strip_media
        yield Msg(
            name="agent",
            role="assistant",
            content=[TextBlock(type="text", text="recovered")],
        )

    monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)

    events = [event async for event in agent._reasoning()]

    assert calls == 2
    assert events[-1].content[0].text == "recovered"
    assert seen["strip"] is False, "the active-turn image must stay"
    assert agent._media_omission_notice == {
        "count": 1,
        "reason": "provider media limit",
    }


@pytest.mark.asyncio
async def test_audio_count_limit_keeps_the_historical_image(
    monkeypatch,
) -> None:
    """An audio-count refusal must not mark the stored image as omitted.

    With one image and two audio clips in history, ``Multiple audio(s):
    at most 1`` used to reach the generic media path, which marked all
    three blocks as omitted. The image then could not be used on the retry
    or on any later turn. The audio-only strip must leave it alone.
    """
    agent = _reasoning_agent()
    agent.model = SimpleNamespace(model_key="test:media")
    agent.state.context = [
        Msg(
            name="user",
            role="user",
            content=[
                TextBlock(type="text", text="look and listen"),
                DataBlock(
                    id="hist-image",
                    source=Base64Source(
                        media_type="image/png",
                        data="aGVsbG8=",
                    ),
                ),
                DataBlock(
                    id="clip-1",
                    source=Base64Source(
                        media_type="audio/mpeg",
                        data="YXVkaW8=",
                    ),
                ),
                DataBlock(
                    id="clip-2",
                    source=Base64Source(
                        media_type="audio/mpeg",
                        data="YXVkaW8=",
                    ),
                ),
            ],
        ),
        Msg(name="user", role="user", content=[TextBlock(text="continue")]),
    ]
    agent.formatter = _formatter(wire_media_count=3)
    agent.formatter._qwenpaw_last_wire_audio_count = 2
    agent._media_omission_notice = None
    seen: dict[str, object] = {}
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(
                "Multiple audio(s): at most 1 audio(s) may be provided.",
            )
        seen["audio_strip"] = agent.formatter._qwenpaw_force_strip_audio
        seen["media_strip"] = agent.formatter._qwenpaw_force_strip_media
        seen["omitted"] = len(_omitted_media_ids(agent.state.context))
        yield Msg(
            name="agent",
            role="assistant",
            content=[TextBlock(type="text", text="recovered")],
        )

    monkeypatch.setattr(Agent, "_reasoning", provider_reasoning)

    events = [event async for event in agent._reasoning()]

    assert calls == 2
    assert events[-1].content[0].text == "recovered"
    assert seen["audio_strip"] is True, "audio must be stripped"
    assert seen["media_strip"] is False, "images must not be stripped"
    assert seen["omitted"] == 0, "no media block may be marked as omitted"
    assert agent._media_omission_notice is None


def test_a_later_call_reuses_the_accepted_rendition() -> None:
    """The second model call in a turn must not resend the original image.

    The limits are restored after the call that shrank them, so the next
    call would rebuild the request from the stored bytes at full size. With
    no second shrink allowed it then retried with no image at all; reusing
    the accepted rendition keeps the smaller image in place.
    """
    agent = _reasoning_agent()
    formatter = _formatter()
    formatter.max_image_side = 8192
    formatter.max_bytes = 2 * 1024 * 1024
    formatter._qwenpaw_last_wire_max_image_side = 2000
    formatter._qwenpaw_last_wire_resizable_images = 1
    agent.formatter = formatter

    saved = agent._tighten_media_limits()
    assert saved == (8192, 2 * 1024 * 1024)
    assert formatter.max_image_side == 1000

    # The provider accepted that rendition, so the recovery path promotes it
    # before the limits are restored. Without this step the test skipped the
    # real call order and asserted reuse of a target that was never accepted.
    agent._accept_media_rendition()

    agent._restore_media_limits(saved)
    assert formatter.max_image_side == 8192
    formatter._qwenpaw_last_wire_max_image_side = 2000

    reused = agent._tighten_media_limits()

    assert reused is not None, "the accepted rendition must be reused"
    assert formatter.max_image_side == 1000


def test_a_retry_records_the_totals_it_must_stay_below() -> None:
    """The retry cap comes from the refused request, not the configured cap.

    A smaller side limit can tile one image into several; the formatter has
    to know the previous request's whole-request bytes and pixels so tiling
    cannot make the retry larger.
    """
    agent, formatter = _tightening_agent()
    formatter._qwenpaw_last_wire_max_image_side = 2048
    formatter._qwenpaw_last_wire_resizable_images = 1
    formatter._qwenpaw_last_wire_total_image_bytes = 5702
    formatter._qwenpaw_last_wire_total_image_pixels = 1_048_576

    saved = agent._tighten_media_limits()

    assert saved is not None
    assert formatter._qwenpaw_media_retry_total_bytes == 5702
    assert formatter._qwenpaw_media_retry_total_pixels == 1_048_576
    agent._restore_media_limits(saved)
    assert formatter._qwenpaw_media_retry_total_bytes == 0
    assert formatter._qwenpaw_media_retry_total_pixels == 0


def test_media_retry_requires_an_actual_shrink() -> None:
    """Media rejection must require less than the refused payload."""
    agent, formatter = _tightening_agent()
    formatter._qwenpaw_last_wire_max_image_side = 2048
    formatter._qwenpaw_last_wire_resizable_images = 1
    formatter._qwenpaw_last_wire_total_image_bytes = 5702
    formatter._qwenpaw_last_wire_total_image_pixels = 1_048_576

    saved = agent._tighten_media_limits(enforce_payload_check=True)

    assert saved is not None
    assert formatter._qwenpaw_media_retry_must_shrink is True
    assert formatter._qwenpaw_media_retry_total_bytes == 5702
    assert formatter._qwenpaw_media_retry_total_pixels == 1_048_576
    agent._restore_media_limits(saved)
    assert formatter._qwenpaw_media_retry_must_shrink is False


def test_a_structured_tool_schema_error_is_not_media_recovery() -> None:
    """The failing parameter lives in the body, not in the message.

    An SDK error's text mentions the tool and its fields — ``resize_image``,
    ``dimensions`` — while its body names ``tools[0].function.parameters``.
    Checking only the text marked a valid historical image as omitted.
    """
    exc = RuntimeError(
        "Invalid schema for function resize_image: parameters must have "
        "dimensions",
    )
    exc.body = {
        "error": {
            "code": "invalid_function_parameters",
            "message": (
                "Invalid schema for function resize_image: parameters must "
                "have dimensions"
            ),
            "param": "tools[0].function.parameters",
        },
    }

    assert not QwenPawAgent._is_media_payload_rejection_error(exc)


@pytest.mark.asyncio
async def test_the_inner_recovery_does_not_resize_an_animation(
    monkeypatch,
) -> None:
    """A shape refusal goes straight to the media-free fallback.

    The inner recovery path shrank the limits first, so a 647-byte animated
    GIF was sent twice before being dropped, and a provider allowing one
    image received requests with 2, 2, then 0 images.
    """
    agent = _reasoning_agent()
    agent.state.context = _current_media_context()
    formatter = _formatter()
    formatter.max_image_side = 8192
    formatter.max_bytes = 2 * 1024 * 1024
    formatter._qwenpaw_last_wire_max_image_side = 2000
    formatter._qwenpaw_last_wire_resizable_images = 1
    agent.formatter = formatter
    seen: dict[str, object] = {}

    async def fake_prepare():
        return {"messages": [], "tools": []}

    monkeypatch.setattr(agent, "_prepare_model_input", fake_prepare)

    async def retry(*_args, **_kwargs):
        seen["strip"] = formatter._qwenpaw_force_strip_media
        seen["side"] = formatter.max_image_side
        return "retried"

    result = await agent._recover_model_overflow(
        RuntimeError("animated image is not supported"),
        None,
        retry=retry,
    )

    assert result == "retried"
    assert seen["strip"] is True, "media must be dropped, not resized"
    assert seen["side"] == 8192, "the resize step must not run"


# ---------------------------------------------------------------------------
# Resize-target lifetime (review: qbc2016, 2026-11-20)
# ---------------------------------------------------------------------------


def _tightening_agent() -> tuple[QwenPawAgent, SimpleNamespace]:
    """Build an agent whose formatter exposes the request-scoped limits."""
    agent = _agent_with_context([])
    formatter = _formatter()
    formatter.max_image_side = 8192
    formatter.max_bytes = 2 * 1024 * 1024
    agent.formatter = formatter
    return agent, formatter


def _png_bytes(width: int, height: int) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def _noise_png(width: int, height: int) -> bytes:
    """A PNG that barely compresses, so it trips a byte limit with few pixels."""
    image = Image.frombytes(
        "RGB",
        (width, height),
        os.urandom(width * height * 3),
    )
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _sent_side(width: int, limit: int) -> int:
    """The longest side an image carries after one real resize pass.

    The value comes out of ``downscale_image_bytes`` rather than being set by
    hand: the fix under test is exactly that the caller learns the size that
    was sent instead of the source dimensions.
    """
    observed: list[int] = []
    downscale_image_bytes(
        _png_bytes(width, width),
        "image/png",
        max_bytes=0,
        max_side=limit,
        observed_sides=observed,
    )
    assert observed, "the resize pass must report what it carried"
    return observed[0]


def test_the_observed_side_is_the_size_that_was_sent():
    """A shrink reports the outgoing width, not the source width."""
    assert _sent_side(2000, 1000) == 1000
    assert _sent_side(2000, 512) == 512
    # Inside the limit nothing is re-encoded, so source and sent size agree.
    assert _sent_side(300, 8192) == 300


def test_each_refusal_shrinks_below_the_image_that_was_sent():
    """2000 → 1000 → 512, never 2000 → 1000 → 1000."""
    agent, formatter = _tightening_agent()

    formatter._qwenpaw_last_wire_max_image_side = 2000
    assert agent._tighten_media_limits() == (8192, 2 * 1024 * 1024)
    assert formatter.max_image_side == 1000
    # The size stays a guess until a call completes.
    assert getattr(agent, "_media_rendition_target", None) is None
    agent._restore_media_limits((8192, 2 * 1024 * 1024))

    # What the refused request actually carried, produced by the real path.
    formatter._qwenpaw_last_wire_max_image_side = _sent_side(2000, 1000)
    assert agent._tighten_media_limits() == (8192, 2 * 1024 * 1024)
    assert formatter.max_image_side == 512
    agent._restore_media_limits((8192, 2 * 1024 * 1024))

    # At the floor the byte budget can still cut the payload, so the retry
    # stays available instead of dropping the image outright.
    formatter._qwenpaw_last_wire_max_image_side = _sent_side(2000, 512)
    saved = agent._tighten_media_limits()
    assert saved is not None
    assert formatter.max_bytes < 2 * 1024 * 1024
    agent._restore_media_limits(saved)


def test_a_byte_refusal_on_a_small_image_keeps_the_retry():
    """A 500 px PNG refused for its file size still retries, and keeps it."""
    agent, formatter = _tightening_agent()
    # The provider's per-image budget, not our default: 530 kB refuses the
    # ~750 kB file below even though its longest side is only 500 px.
    formatter.max_bytes = 530_000
    formatter._qwenpaw_last_wire_max_image_side = 500

    saved = agent._tighten_media_limits()
    assert saved == (8192, 530_000)
    assert formatter.max_bytes == 265_000
    agent._restore_media_limits(saved)

    # The lower budget really does produce fewer bytes for this file, so the
    # retry carries the image instead of dropping it.
    noisy = _noise_png(500, 500)
    assert len(noisy) > 530_000
    observed: list[int] = []
    out, _ = downscale_image_bytes(
        noisy,
        "image/png",
        max_bytes=265_000,
        max_side=8192,
        observed_sides=observed,
    )
    assert len(out) <= 265_000
    # PNG has no quality knob, so the byte budget is met by halving the side.
    assert max(observed) <= 500


def test_an_accepted_rendition_is_reused_in_the_same_turn():
    """A later call reuses the size the provider already accepted."""
    agent, formatter = _tightening_agent()
    formatter._qwenpaw_last_wire_max_image_side = 2000

    assert agent._tighten_media_limits() == (8192, 2 * 1024 * 1024)
    agent._accept_media_rendition()
    agent._restore_media_limits((8192, 2 * 1024 * 1024))

    assert agent._tighten_media_limits() == (8192, 2 * 1024 * 1024)
    assert formatter.max_image_side == 1000


def test_accepted_rendition_is_scoped_to_its_formatter() -> None:
    """A recovered primary must use its own budget for the same image."""
    agent, backup = _tightening_agent()
    backup.max_bytes = 8 * 1024 * 1024
    backup._qwenpaw_last_wire_max_image_side = 2000
    saved = agent._tighten_media_limits()
    assert backup.max_bytes == 4 * 1024 * 1024
    agent._accept_media_rendition()
    agent._restore_media_limits(saved)

    # The next call in this turn starts on the primary after cooldown.
    agent._media_tighten_history = None
    agent._media_rendition_source = None
    primary = _formatter()
    primary.max_image_side = 2000
    primary.max_bytes = 2 * 1024 * 1024
    primary._qwenpaw_last_wire_max_image_side = 2000
    agent.formatter = primary

    assert agent._tighten_media_limits() == (2000, 2 * 1024 * 1024)
    assert (primary.max_image_side, primary.max_bytes) == (1000, 1024 * 1024)


# ---------------------------------------------------------------------------
# Boundary coverage for the resize/report path
# ---------------------------------------------------------------------------


def _gif_bytes(size: int) -> bytes:
    buffer = BytesIO()
    first = Image.new("RGB", (size, size), "red")
    second = Image.new("RGB", (size, size), "blue")
    first.save(buffer, format="GIF", save_all=True, append_images=[second])
    return buffer.getvalue()


def test_every_image_reports_the_size_it_carries():
    """Multi-image requests report one size per image, not just the largest."""
    observed: list[int] = []
    for size in (300, 900, 1500, 2000):
        downscale_image_bytes(
            _png_bytes(size, size),
            "image/png",
            max_bytes=0,
            max_side=8192,
            observed_sides=observed,
        )
    assert observed == [300, 900, 1500, 2000]


def test_an_animation_reports_its_source_size():
    """Animations are passed through untouched, so their size is unchanged."""
    observed: list[int] = []
    out, mtype = downscale_image_bytes(
        _gif_bytes(400),
        "image/gif",
        max_bytes=0,
        max_side=100,
        observed_sides=observed,
    )
    assert mtype == "image/gif"
    assert observed == [400]


def test_undecodable_bytes_are_returned_untouched():
    """A payload that is not an image is not reported as a resizable one."""
    observed: list[int] = []
    out, _ = downscale_image_bytes(
        b"not an image",
        "image/png",
        max_bytes=0,
        max_side=100,
        observed_sides=observed,
    )
    assert out == b"not an image"
    assert observed == []


def test_an_oversized_image_is_clamped_to_the_limit():
    """A 9000 px image reports the clamped width, not the source width."""
    observed: list[int] = []
    downscale_image_bytes(
        _png_bytes(9000, 100),
        "image/png",
        max_bytes=0,
        max_side=8192,
        observed_sides=observed,
    )
    assert observed == [8192]


def test_the_side_never_climbs_back_after_reaching_the_floor():
    """Refusals keep shrinking; they never send a bigger image than before."""
    agent, formatter = _tightening_agent()
    formatter._qwenpaw_last_wire_max_image_side = 2000

    sequence: list[int] = []
    for _ in range(6):
        saved = agent._tighten_media_limits()
        if saved is None:
            break
        sent = formatter.max_image_side
        sequence.append(sent)
        agent._restore_media_limits(saved)
        formatter._qwenpaw_last_wire_max_image_side = sent

    assert sequence
    assert all(
        later <= earlier for earlier, later in zip(sequence, sequence[1:])
    ), sequence
    assert sequence[-1] == 512


def test_a_disabled_side_limit_still_cuts_bytes():
    """``max_image_side=0`` disables the side limit, not the byte budget."""
    agent, formatter = _tightening_agent()
    formatter.max_image_side = 0
    formatter._qwenpaw_last_wire_max_image_side = 0

    saved = agent._tighten_media_limits()
    assert saved == (0, 2 * 1024 * 1024)
    assert formatter.max_bytes == 1024 * 1024


def test_both_limits_at_their_floor_stop_the_retry():
    """Nothing left to tighten means the caller drops the media instead."""
    agent, formatter = _tightening_agent()
    formatter.max_image_side = 512
    formatter.max_bytes = 128 * 1024
    formatter._qwenpaw_last_wire_max_image_side = 512

    assert agent._tighten_media_limits() is None


def test_nothing_resizable_stops_the_retry():
    """A request with no resizable image has no reason to be retried."""
    agent, formatter = _tightening_agent()
    formatter._qwenpaw_last_wire_resizable_images = 0
    formatter._qwenpaw_last_wire_max_image_side = 2000

    assert agent._tighten_media_limits() is None


def test_accepting_twice_is_a_no_op():
    """A second acceptance must not resurrect the promoted target."""
    agent, formatter = _tightening_agent()
    formatter._qwenpaw_last_wire_max_image_side = 2000

    agent._tighten_media_limits()
    agent._accept_media_rendition()
    agent._accept_media_rendition()

    assert agent._media_rendition_target == (
        formatter,
        2000,
        (1000, 1024 * 1024),
    )
    assert agent._media_rendition_pending is None


class _StatusError(Exception):
    """Minimal HTTP error for cooldown fallback tests."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class _FallbackFormatterModel:
    """Minimal model exposing an independent formatter to FallbackChatModel."""

    def __init__(
        self,
        provider_id: str,
        model_id: str,
        formatter,
        behavior,
    ) -> None:
        self._provider_id = provider_id
        self.model = model_id
        self.model_key = f"{provider_id}:{model_id}"
        self.formatter = formatter
        self.stream = False
        self.context_size = 32_768
        self._behavior = behavior
        self.calls = 0

    async def __call__(self, *args, **kwargs):
        self.calls += 1
        result = self._behavior()
        if isinstance(result, Exception):
            raise result
        return result


@pytest.mark.asyncio
async def test_media_retry_clears_primary_strip_flag_after_cooldown_switch(
    monkeypatch,
) -> None:
    """Media retry cleanup must clear the original formatter after cooldown."""
    formatter_a = _formatter(wire_media_count=1)
    formatter_a._qwenpaw_last_wire_media_summary = [f"image.png"]
    formatter_b = _formatter(wire_media_count=0)
    primary = _FallbackFormatterModel(
        f"p",
        f"primary",
        formatter_a,
        lambda: _StatusError(503),
    )
    backup = _FallbackFormatterModel(
        f"p",
        f"backup",
        formatter_b,
        lambda: SimpleNamespace(
            content=[{f"type": f"text", f"text": f"backup-ok"}],
            metadata={},
        ),
    )
    fallback = FallbackChatModel(
        [primary, backup],
        cooldown=CooldownPolicy(enabled=True, base_seconds=60.0),
    )
    agent = _reasoning_agent()
    agent.model = fallback
    agent._media_omission_notice = None
    seen: dict[str, object] = {}
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(_DEEPSEEK_UNSUPPORTED_IMAGE_ERROR)
        seen[
            f"primary_strip_during_retry"
        ] = formatter_a._qwenpaw_force_strip_media
        await self.model(messages=[], tools=[])
        yield Msg(
            name=f"agent",
            role=f"assistant",
            content=[TextBlock(type=f"text", text=f"recovered")],
        )

    monkeypatch.setattr(Agent, f"_reasoning", provider_reasoning)

    events = [event async for event in agent._reasoning()]

    assert calls == 2
    assert events[-1].content[0].text == f"recovered"
    assert seen[f"primary_strip_during_retry"] is True
    assert is_on_cooldown(f"p:primary") is True
    assert fallback.formatter is formatter_b
    assert formatter_a._qwenpaw_force_strip_media is False
    assert getattr(formatter_b, f"_qwenpaw_force_strip_media", False) is False


@pytest.mark.asyncio
async def test_media_retry_restores_primary_limits_after_cooldown_switch(
    monkeypatch,
) -> None:
    """Tightened media limits must restore on the original formatter."""
    formatter_a = _formatter(wire_media_count=1)
    formatter_a.max_image_side = 2000
    formatter_a.max_bytes = 2 * 1024 * 1024
    formatter_a._qwenpaw_last_wire_resizable_images = 1
    formatter_a._qwenpaw_last_wire_max_image_side = 2000
    formatter_a._qwenpaw_last_wire_max_image_bytes = 2 * 1024 * 1024
    formatter_b = _formatter(wire_media_count=0)
    formatter_b.max_image_side = 4096
    formatter_b.max_bytes = 4 * 1024 * 1024
    primary = _FallbackFormatterModel(
        f"p",
        f"primary",
        formatter_a,
        lambda: _StatusError(503),
    )
    backup = _FallbackFormatterModel(
        f"p",
        f"backup",
        formatter_b,
        lambda: SimpleNamespace(
            content=[{f"type": f"text", f"text": f"backup-ok"}],
            metadata={},
        ),
    )
    fallback = FallbackChatModel(
        [primary, backup],
        cooldown=CooldownPolicy(enabled=True, base_seconds=60.0),
    )
    agent = _reasoning_agent()
    agent.model = fallback
    agent._media_omission_notice = None
    seen: dict[str, object] = {}
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(f"image dimensions exceed the maximum")
        seen[f"tightened_side"] = formatter_a.max_image_side
        await self.model(messages=[], tools=[])
        yield Msg(
            name=f"agent",
            role=f"assistant",
            content=[TextBlock(type=f"text", text=f"recovered")],
        )

    monkeypatch.setattr(Agent, f"_reasoning", provider_reasoning)

    events = [event async for event in agent._reasoning()]

    assert calls == 2
    assert events[-1].content[0].text == f"recovered"
    assert seen[f"tightened_side"] == 1000
    assert is_on_cooldown(f"p:primary") is True
    assert fallback.formatter is formatter_b
    assert (formatter_a.max_image_side, formatter_a.max_bytes) == (
        2000,
        2 * 1024 * 1024,
    )
    assert formatter_a._qwenpaw_media_limits_tightened is False
    assert (formatter_b.max_image_side, formatter_b.max_bytes) == (
        4096,
        4 * 1024 * 1024,
    )


@pytest.mark.asyncio
async def test_proactive_media_strip_clears_primary_after_cooldown_switch(
    monkeypatch,
) -> None:
    """Proactive strip enabled on primary must clear even if backup serves."""
    formatter_a = _formatter(wire_media_count=0)
    formatter_b = _formatter(wire_media_count=0)
    primary = _FallbackFormatterModel(
        f"p",
        f"primary",
        formatter_a,
        lambda: _StatusError(503),
    )
    backup = _FallbackFormatterModel(
        f"p",
        f"backup",
        formatter_b,
        lambda: SimpleNamespace(
            content=[{f"type": f"text", f"text": f"backup-ok"}],
            metadata={},
        ),
    )
    fallback = FallbackChatModel(
        [primary, backup],
        cooldown=CooldownPolicy(enabled=True, base_seconds=60.0),
    )
    agent = _reasoning_agent()
    agent.model = fallback
    agent._model_rejects_media = lambda: True

    async def provider_reasoning(self, tool_choice=None):
        assert formatter_a._qwenpaw_force_strip_media is True
        await self.model(messages=[], tools=[])
        yield Msg(
            name=f"agent",
            role=f"assistant",
            content=[TextBlock(type=f"text", text=f"backup-ok")],
        )

    monkeypatch.setattr(Agent, f"_reasoning", provider_reasoning)

    events = [event async for event in agent._reasoning()]

    assert events[-1].content[0].text == f"backup-ok"
    assert fallback.formatter is formatter_b
    assert formatter_a._qwenpaw_force_strip_media is False
    assert getattr(formatter_b, f"_qwenpaw_force_strip_media", False) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    f"policy",
    [
        CooldownPolicy(),
        CooldownPolicy(enabled=False),
        CooldownPolicy(base_seconds=0),
    ],
    ids=[f"active", f"disabled", f"zero"],
)
async def test_media_retry_does_not_cache_limits_after_fallback(
    monkeypatch,
    policy,
) -> None:
    """Fallback success must not cache backup limits onto primary's retries."""
    formatter_a = _formatter(wire_media_count=1)
    formatter_a.max_image_side = 2000
    formatter_a.max_bytes = 2 * 1024 * 1024
    formatter_a._qwenpaw_last_wire_resizable_images = 1
    formatter_a._qwenpaw_last_wire_max_image_side = 2000
    formatter_a._qwenpaw_last_wire_max_image_bytes = 2 * 1024 * 1024
    formatter_a._qwenpaw_last_wire_media_summary = [f"image.png"]
    formatter_b = _formatter(wire_media_count=1)
    formatter_b.max_image_side = 4096
    formatter_b.max_bytes = 4 * 1024 * 1024
    formatter_b._qwenpaw_last_wire_max_image_side = 2000
    formatter_b._qwenpaw_last_wire_media_summary = [f"image.png"]
    primary = _FallbackFormatterModel(
        f"p",
        f"primary",
        formatter_a,
        lambda: _StatusError(503),
    )
    backup = _FallbackFormatterModel(
        f"p",
        f"backup",
        formatter_b,
        lambda: SimpleNamespace(
            content=[{f"type": f"text", f"text": f"backup-ok"}],
            metadata={},
        ),
    )
    fallback = FallbackChatModel([primary, backup], cooldown=policy)
    agent = _reasoning_agent()
    agent.model = fallback
    agent._media_omission_notice = None
    calls = 0

    async def provider_reasoning(self, tool_choice=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(f"image dimensions exceed the maximum")
        await self.model(messages=[], tools=[])
        yield Msg(
            name=f"agent",
            role=f"assistant",
            content=[TextBlock(type=f"text", text=f"recovered")],
        )

    monkeypatch.setattr(Agent, f"_reasoning", provider_reasoning)

    events = [event async for event in agent._reasoning()]

    assert events[-1].content[0].text == f"recovered"
    assert backup.calls == 1
    assert getattr(agent, f"_media_rendition_target", None) is None
    assert getattr(agent, f"_media_rendition_pending", None) is None

    # After cooldown ends, primary keeps its original cap and never inherits
    # backup's larger 4096 / 4 MiB limits on a subsequent media rejection.
    clear_provider_cooldowns(f"p")
    assert fallback.formatter is formatter_a
    agent._media_tighten_history = None
    agent._media_rendition_source = None
    assert agent._tighten_media_limits() == (2000, 2 * 1024 * 1024)
    assert (formatter_a.max_image_side, formatter_a.max_bytes) == (
        1000,
        1024 * 1024,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(f"completed", [False, True])
async def test_media_retry_only_caches_a_completed_backup_stream(completed):
    """Only a completed stream proves the backup rendition was accepted."""
    formatter = _formatter()
    formatter.max_image_side = 2000
    formatter.max_bytes = 2 * 1024 * 1024
    formatter._qwenpaw_last_wire_max_image_side = 2000

    async def stream():
        clear_provider_cooldowns(f"p")
        yield SimpleNamespace(content=[], metadata={})

    primary = _FallbackFormatterModel(f"p", f"a", _formatter(), None)
    backup = _FallbackFormatterModel(f"p", f"b", formatter, stream)
    record_model_failure(f"p:a", ConnectionError(), CooldownPolicy())
    agent = _reasoning_agent()
    agent.model = FallbackChatModel([primary, backup])
    install_fallback_notice_sink()
    assert agent._tighten_media_limits() is not None
    response = await agent.model(messages=[], tools=[])
    if not completed:
        agent._accept_media_rendition()
        assert getattr(agent, f"_media_rendition_target", None) is None
    async for _ in response:
        pass
    assert agent.model.formatter is primary.formatter
    if completed:
        agent._accept_media_rendition()
        assert agent._media_rendition_target[0] is formatter


@pytest.mark.asyncio
@pytest.mark.parametrize(
    f"outcome",
    [f"success", f"closed", f"error", f"fallback"],
)
async def test_streaming_media_recovery_reuses_only_accepted_limits(outcome):
    """Only the original model's completed retry can skip a refused size."""
    agent = _reasoning_agent()
    agent.state.context = _current_media_context()
    agent.model_config = SimpleNamespace(fallback_model=None, max_retries=0)
    agent._model_call_middlewares = []
    formatter = _formatter()
    formatter.max_image_side = 2000
    formatter.max_bytes = 2 * 1024 * 1024
    sides = []

    async def prepare():
        return {f"messages": agent.state.context, f"tools": []}

    async def stream():
        yield SimpleNamespace(
            content=[{f"type": f"text", f"text": f"ok"}],
            metadata={},
        )
        if outcome == f"error":
            raise RuntimeError(f"interrupted")

    def request():
        sides.append(formatter.max_image_side)
        formatter._qwenpaw_last_wire_max_image_side = formatter.max_image_side
        if formatter.max_image_side > 512:
            return _StatusError(413)
        if outcome == f"fallback":
            return _StatusError(503)
        # The actual byte cap may differ from the initial retry estimate.
        formatter.max_bytes = 512 * 1024
        return stream()

    agent._prepare_model_input = prepare
    primary = _FallbackFormatterModel(f"p", f"a", formatter, request)
    backup = _FallbackFormatterModel(f"p", f"b", _formatter(), stream)
    agent.model = FallbackChatModel([primary, backup])
    install_fallback_notice_sink()
    response = await agent._call_model(agent.state.context, [])
    assert sides == [2000, 1000, 512]
    assert formatter.max_image_side == 2000
    await anext(response)
    assert getattr(agent, f"_media_rendition_target", None) is None
    if outcome == f"closed":
        await response.aclose()
    elif outcome == f"error":
        with pytest.raises(RuntimeError, match=f"interrupted"):
            await anext(response)
    else:
        with pytest.raises(StopAsyncIteration):
            await anext(response)

    assert agent._media_rendition_pending is None
    if outcome != f"success":
        assert getattr(agent, f"_media_rendition_target", None) is None
        return

    assert agent._media_rendition_target[2] == (512, 512 * 1024)
    sides.clear()
    response = await agent._call_model(agent.state.context, [])
    async for _ in response:
        pass
    assert sides == [2000, 512]
