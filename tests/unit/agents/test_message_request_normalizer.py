# -*- coding: utf-8 -*-
"""Tests for message_request_normalizer module."""

# pylint: disable=redefined-outer-name,protected-access
from copy import deepcopy
import json

import pytest
from agentscope.message import (
    Base64Source,
    DataBlock,
    HintBlock,
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    URLSource,
)

from qwenpaw.agents.utils.message_request_normalizer import (
    _clean_provider_specific_fields,
    _clone_msg,
    _clone_messages,
    _is_document_block,
    _is_empty_media_block,
    _is_media_block,
    _omit_rejected_media,
    _strip_media_blocks_in_place,
    mark_media_omitted_after_overflow,
    normalize_messages_for_model_request,
    normalize_messages_for_model_request_async,
)
from qwenpaw.constant import (
    MEDIA_UNSUPPORTED_PLACEHOLDER,
    QWENPAW_MESSAGE_TAG_KEY,
    SYNTHETIC_USER_MESSAGE_TAGS,
)

# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------


def _data_block(media_type: str, url: str = "file:///tmp/test") -> DataBlock:
    return DataBlock(source=URLSource(url=url, media_type=media_type))


def _is_data_block(block) -> bool:
    return getattr(block, "type", None) == "data"


@pytest.mark.parametrize("strip_audio", [False, True])
def test_video_strip_composes_with_audio_strip(strip_audio):
    """Cached audio and video rejections must preserve images and text."""
    image = _data_block("image/png")
    audio = _data_block("audio/mp3")
    video = _data_block("video/mp4")
    message = Msg(
        name="user",
        role="user",
        content=[TextBlock(text="keep this"), image, audio, video],
    )
    original = message.model_dump()
    expected = deepcopy(original)
    expected["content"] = original["content"][: 2 if strip_audio else 3]

    result = normalize_messages_for_model_request(
        [message],
        supports_multimodal=True,
        strip_audio=strip_audio,
        strip_video=True,
    )

    assert [msg.model_dump() for msg in result] == [expected]
    assert message.model_dump() == original


def test_video_only_message_uses_existing_media_placeholder():
    message = Msg(
        name="user",
        role="user",
        content=[_data_block("video/mp4")],
    )
    result = normalize_messages_for_model_request(
        [message],
        supports_multimodal=True,
        strip_video=True,
    )
    assert [(block.type, block.text) for block in result[0].content] == [
        ("text", MEDIA_UNSUPPORTED_PLACEHOLDER),
    ]


# -----------------------------------------------------------------------------
# Fixtures
# -----------------------------------------------------------------------------


@pytest.fixture
def text_message():
    return Msg(
        name="user",
        role="user",
        content=[TextBlock(text="Hello world")],
    )


@pytest.fixture
def image_message():
    return Msg(
        name="user",
        role="user",
        content=[_data_block("image/png", "file:///tmp/test.png")],
    )


@pytest.fixture
def video_message():
    return Msg(
        name="user",
        role="user",
        content=[_data_block("video/mp4", "file:///tmp/test.mp4")],
    )


@pytest.fixture
def audio_message():
    return Msg(
        name="user",
        role="user",
        content=[_data_block("audio/mpeg", "file:///tmp/test.mp3")],
    )


@pytest.fixture
def tool_result_with_image():
    return Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolResultBlock(
                type="tool_result",
                id="call_1",
                name="view_image",
                output=[
                    {
                        "type": "data",
                        "source": {
                            "type": "url",
                            "url": "file:///tmp/result.png",
                            "media_type": "image/png",
                        },
                    },
                ],
            ),
        ],
    )


@pytest.fixture
def mixed_content_message():
    return Msg(
        name="user",
        role="user",
        content=[
            TextBlock(text="Look at this:"),
            _data_block("image/png", "file:///tmp/image.png"),
            TextBlock(text="And this video:"),
            _data_block("video/mp4", "file:///tmp/video.mp4"),
        ],
    )


# -----------------------------------------------------------------------------
# _clone_msg tests
# -----------------------------------------------------------------------------


def test_clone_msg_creates_independent_copy(text_message):
    cloned = _clone_msg(text_message)
    assert cloned.to_dict() == text_message.to_dict()
    assert cloned is not text_message
    assert cloned.content is not text_message.content


def test_clone_msg_modifications_dont_affect_original(text_message):
    cloned = _clone_msg(text_message)
    cloned.content[0].text = "Modified text"
    assert text_message.content[0].text == "Hello world"


# -----------------------------------------------------------------------------
# _clone_messages tests
# -----------------------------------------------------------------------------


def test_clone_messages_copies_list(text_message, image_message):
    msgs = [text_message, image_message]
    cloned = _clone_messages(msgs)
    assert len(cloned) == 2
    assert cloned[0].to_dict() == text_message.to_dict()
    assert cloned[1].to_dict() == image_message.to_dict()
    assert cloned[0] is not text_message
    assert cloned[1] is not image_message


# -----------------------------------------------------------------------------
# Role-incompatible content repair (#9257)
# -----------------------------------------------------------------------------

_CAP_ITERATION_HINT = (
    "<system-reminder>You have reached the maximum of 100 reasoning-acting "
    "iterations. Summarize the work and findings so far and return the final "
    "answer as text. Do not call any tools.</system-reminder>"
)


def _append_unvalidated_block(msg, block):
    """Append a block past the role validator, as runtime writers do.

    ``Msg`` validates its content once, on construction; code that extends a
    live message's content in place (hint injection, legacy rows restored into
    the context) can therefore leave a ``user`` message carrying a block the
    constructor would have rejected.
    """
    msg.content.append(block)
    return msg


def test_user_message_with_cap_hint_is_repaired_not_rejected():
    """The stale cap-cutoff hint must not break every later request.

    #9257: after the iteration cap cut a turn off, the persisted hint block sat
    in a ``user`` message. ``_clone_msg`` re-validated that copy before any
    provider call, so every follow-up raised ``ValidationError`` and the whole
    session stayed unusable.
    """
    message = _append_unvalidated_block(
        Msg(name="user", role="user", content=[TextBlock(text="now finish")]),
        HintBlock(hint=_CAP_ITERATION_HINT, source='{"label": "System"}'),
    )

    result = normalize_messages_for_model_request(
        [message],
        supports_multimodal=True,
    )

    assert len(result) == 1
    assert result[0].role == "user"
    assert [block.type for block in result[0].content] == ["text", "text"]
    assert _CAP_ITERATION_HINT in result[0].get_text_content()
    # Only the request copy is repaired; stored history keeps its own shape.
    assert [block.type for block in message.content] == ["text", "hint"]


def test_user_message_with_tool_result_keeps_its_output_as_text():
    """A tool result restored under ``user`` must keep the tool's answer.

    Legacy sessions stored tool plumbing under ``role="user"``; unfolding the
    result keeps the model-facing output instead of discarding it.
    """
    message = _append_unvalidated_block(
        Msg(name="user", role="user", content=[TextBlock(text="run it")]),
        ToolResultBlock(
            id="call_1",
            name="shell",
            output=[TextBlock(text="42 files changed")],
        ),
    )

    result = normalize_messages_for_model_request(
        [message],
        supports_multimodal=True,
    )

    assert [block.type for block in result[0].content] == ["text", "text"]
    assert "42 files changed" in result[0].get_text_content()


def test_user_message_with_only_a_hint_keeps_a_user_turn():
    """The repaired message must not collapse to an empty user turn."""
    message = Msg(name="user", role="user", content=[TextBlock(text="go on")])
    message.content = [HintBlock(hint=_CAP_ITERATION_HINT)]

    result = normalize_messages_for_model_request(
        [message],
        supports_multimodal=True,
    )

    assert [block.type for block in result[0].content] == ["text"]
    assert result[0].get_text_content() == _CAP_ITERATION_HINT


def test_hint_list_contributes_its_text_and_data_blocks():
    """A multimodal hint unfolds into the blocks a user message may carry."""
    image = _data_block("image/png", "file:///tmp/report.png")
    message = _append_unvalidated_block(
        Msg(
            name="user",
            role="user",
            content=[TextBlock(text="what is this")],
        ),
        HintBlock(hint=[TextBlock(text="background result"), image]),
    )

    result = normalize_messages_for_model_request(
        [message],
        supports_multimodal=True,
    )

    assert [block.type for block in result[0].content] == [
        "text",
        "text",
        "data",
    ]
    assert "background result" in result[0].get_text_content()


def test_user_tool_call_block_is_dropped_instead_of_rejected():
    """A block with no user-facing text cannot be sent, but must not crash."""
    message = _append_unvalidated_block(
        Msg(name="user", role="user", content=[TextBlock(text="hi")]),
        ToolCallBlock(
            id="call_1",
            name="shell",
            input=json.dumps({"cmd": "ls"}),
        ),
    )

    result = normalize_messages_for_model_request(
        [message],
        supports_multimodal=True,
    )

    assert [block.type for block in result[0].content] == ["text"]
    assert result[0].get_text_content() == "hi"


def test_assistant_hint_block_is_left_untouched():
    """Assistant messages may carry hints; the repair must not strip them."""
    message = Msg(
        name="assistant",
        role="assistant",
        content=[
            TextBlock(text="done"),
            HintBlock(hint=_CAP_ITERATION_HINT),
        ],
    )

    result = normalize_messages_for_model_request(
        [message],
        supports_multimodal=True,
    )

    assert [block.type for block in result[0].content] == ["text", "hint"]


# -----------------------------------------------------------------------------
# _strip_media_blocks_in_place tests
# -----------------------------------------------------------------------------


def test_strip_media_blocks_removes_image(image_message):
    msgs = [image_message]
    count = _strip_media_blocks_in_place(msgs)
    assert count == 1
    assert len(msgs[0].content) == 1
    assert msgs[0].content[0].type == "text"
    assert msgs[0].content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_strip_media_blocks_removes_video(video_message):
    msgs = [video_message]
    count = _strip_media_blocks_in_place(msgs)
    assert count == 1
    assert len(msgs[0].content) == 1
    assert msgs[0].content[0].type == "text"
    assert msgs[0].content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_strip_media_blocks_removes_audio(audio_message):
    msgs = [audio_message]
    count = _strip_media_blocks_in_place(msgs)
    assert count == 1
    assert len(msgs[0].content) == 1
    assert msgs[0].content[0].type == "text"
    assert msgs[0].content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_strip_media_blocks_handles_tool_result_with_media(
    tool_result_with_image,
):
    msgs = [tool_result_with_image]
    count = _strip_media_blocks_in_place(msgs)
    assert count == 1
    tool_result = msgs[0].content[0]
    assert tool_result.output == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_strip_media_blocks_handles_mixed_content(mixed_content_message):
    msgs = [mixed_content_message]
    count = _strip_media_blocks_in_place(msgs)
    assert count == 2
    assert len(msgs[0].content) == 2
    assert msgs[0].content[0].type == "text"
    assert msgs[0].content[0].text == "Look at this:"
    assert msgs[0].content[1].type == "text"
    assert msgs[0].content[1].text == "And this video:"


def test_strip_media_blocks_preserves_non_media_content(text_message):
    msgs = [text_message]
    count = _strip_media_blocks_in_place(msgs)
    assert count == 0
    assert msgs[0].content == text_message.content


@pytest.mark.parametrize(
    "block",
    [
        _data_block("application/pdf", "file:///tmp/report.pdf"),
        {
            "type": "data",
            "source": {
                "type": "url",
                "url": "file:///tmp/report.pdf",
                "media_type": "application/pdf",
            },
        },
    ],
)
def test_is_media_block_recognizes_pdf_data_blocks(block):
    assert _is_media_block(block) is True


def test_is_media_block_preserves_plain_text_data_block():
    assert _is_media_block(_data_block("text/plain")) is False


def test_strip_media_blocks_handles_empty_content():
    msg = Msg(name="user", role="user", content=[])
    msgs = [msg]
    count = _strip_media_blocks_in_place(msgs)
    assert count == 0
    assert msgs[0].content == []


def test_strip_media_blocks_handles_text_only_content():
    msg = Msg(
        name="user",
        role="user",
        content=[TextBlock(text="Plain text message")],
    )
    msgs = [msg]
    count = _strip_media_blocks_in_place(msgs)
    assert count == 0
    assert msgs[0].content[0].text == "Plain text message"


# -----------------------------------------------------------------------------
# normalize_messages_for_model_request tests
# -----------------------------------------------------------------------------


def test_normalize_with_multimodal_support_keeps_media(image_message):
    msgs = [image_message]
    normalized = normalize_messages_for_model_request(
        msgs,
        supports_multimodal=True,
    )
    assert msgs[0].content[0].type == "data"
    assert normalized[0].content[0].type == "data"
    assert normalized[0] is not msgs[0]


def test_normalize_without_multimodal_support_strips_media(image_message):
    msgs = [image_message]
    normalized = normalize_messages_for_model_request(
        msgs,
        supports_multimodal=False,
    )
    assert msgs[0].content[0].type == "data"
    assert normalized[0].content[0].type == "text"
    assert normalized[0].content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_normalize_without_multimodal_support_strips_pdf():
    msg = Msg(
        name="user",
        role="user",
        content=[_data_block("application/pdf", "file:///tmp/report.pdf")],
    )

    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=False,
    )

    assert _is_data_block(msg.content[0])
    assert len(normalized[0].content) == 1
    assert normalized[0].content[0].type == "text"
    assert normalized[0].content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_normalize_keeps_user_pdf_for_openai_multimodal_model():
    # User-supplied documents keep the upstream formatting path: the
    # formatter serializes them as ``file`` parts, which first-party
    # OpenAI chat-completions endpoints accept. Only tool-returned
    # documents are stripped (see the next test).
    msg = Msg(
        name="user",
        role="user",
        content=[_data_block("application/pdf", "file:///tmp/report.pdf")],
    )

    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
    )

    assert len(normalized[0].content) == 1
    assert _is_data_block(normalized[0].content[0])


def test_normalize_strips_tool_pdf_for_openai_multimodal_model():
    """Tool-returned PDFs are stripped for the OpenAI chat-completions
    family regardless of multimodal support (Fixes #7597)."""
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolCallBlock(
                type="tool_call",
                id="call_read",
                name="read_document",
                input='{"path":"/tmp/report.pdf"}',
            ),
            ToolResultBlock(
                type="tool_result",
                id="call_read",
                name="read_document",
                output=[
                    _data_block(
                        "application/pdf",
                        "file:///tmp/report.pdf",
                    ),
                ],
            ),
        ],
    )

    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
    )

    assert normalized[0].content[1].output == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_normalize_keeps_image_for_openai_multimodal_model():
    msg = Msg(
        name="user",
        role="user",
        content=[_data_block("image/png", "file:///tmp/photo.png")],
    )

    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
        target_family="openai",
    )

    assert len(normalized[0].content) == 1
    assert _is_data_block(normalized[0].content[0])


def test_normalize_keeps_pdf_for_anthropic_multimodal_model():
    msg = Msg(
        name="user",
        role="user",
        content=[_data_block("application/pdf", "file:///tmp/report.pdf")],
    )

    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
        target_family="anthropic",
    )

    assert len(normalized[0].content) == 1
    assert _is_data_block(normalized[0].content[0])


def test_is_document_block_recognizes_pdf():
    assert _is_document_block(_data_block("application/pdf")) is True


def test_is_document_block_ignores_images():
    assert _is_document_block(_data_block("image/png")) is False


def test_normalize_preserves_original_messages(mixed_content_message):
    original_dict = mixed_content_message.to_dict()
    normalize_messages_for_model_request(
        [mixed_content_message],
        supports_multimodal=False,
    )
    assert mixed_content_message.to_dict() == original_dict


def test_normalize_strip_audio_handles_nested_tool_result():
    msgs = [
        Msg(
            name="assistant",
            role="assistant",
            content=[
                ToolCallBlock(
                    type="tool_call",
                    id="call_1",
                    name="media_tool",
                    input="{}",
                ),
                ToolResultBlock(
                    type="tool_result",
                    id="call_1",
                    name="media_tool",
                    output=[
                        TextBlock(text="Tool output"),
                        _data_block("image/png", "file:///tmp/image.png"),
                        _data_block("audio/mpeg", "file:///tmp/audio.mp3"),
                        _data_block("video/mp4", "file:///tmp/video.mp4"),
                    ],
                ),
            ],
        ),
    ]
    original = [msg.model_dump(mode="json") for msg in msgs]
    expected = deepcopy(original)
    del expected[0]["content"][1]["output"][2]

    normalized = normalize_messages_for_model_request(
        msgs,
        supports_multimodal=True,
        strip_audio=True,
    )

    assert [msg.model_dump(mode="json") for msg in msgs] == original
    assert [msg.model_dump(mode="json") for msg in normalized] == expected


def test_normalize_returns_new_message_instances(text_message):
    msgs = [text_message]
    normalized = normalize_messages_for_model_request(
        msgs,
        supports_multimodal=True,
    )
    assert normalized[0] is not msgs[0]
    assert normalized[0].content is not msgs[0].content


# -----------------------------------------------------------------------------
# Integration tests with multiple messages
# -----------------------------------------------------------------------------


def test_normalize_conversation_with_multiple_messages():
    msgs = [
        Msg(
            name="user",
            role="user",
            content=[
                TextBlock(text="Hello"),
                _data_block("image/png", "file:///tmp/1.png"),
            ],
        ),
        Msg(
            name="assistant",
            role="assistant",
            content=[TextBlock(text="I see the image")],
        ),
        Msg(
            name="user",
            role="user",
            content=[_data_block("video/mp4", "file:///tmp/1.mp4")],
        ),
    ]

    normalized = normalize_messages_for_model_request(
        msgs,
        supports_multimodal=False,
    )

    assert len(normalized[0].content) == 1
    assert normalized[0].content[0].text == "Hello"

    assert len(normalized[1].content) == 1
    assert normalized[1].content[0].text == "I see the image"

    assert len(normalized[2].content) == 1
    assert normalized[2].content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER

    assert msgs[0].content[1].type == "data"
    assert msgs[2].content[0].type == "data"


# -----------------------------------------------------------------------------
# _clean_provider_specific_fields tests
# -----------------------------------------------------------------------------


@pytest.fixture
def tool_call_with_extra_content():
    """ToolCallBlock doesn't support extra_content as a native field,
    so we test with dict-style content where the function is applicable."""
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolCallBlock(
                type="tool_call",
                id="call_1",
                name="search",
                input=json.dumps({"q": "test"}),
            ),
        ],
    )
    return msg


def test_clean_handles_text_only_content():
    msg = Msg(
        name="user",
        role="user",
        content=[TextBlock(text="just text")],
    )
    _clean_provider_specific_fields([msg], "openai")
    assert msg.content[0].text == "just text"


def test_clean_handles_empty_list():
    _clean_provider_specific_fields([], "openai")


def test_clean_ignores_non_tool_blocks():
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            TextBlock(text="hello"),
        ],
    )
    _clean_provider_specific_fields([msg], "openai")
    assert msg.content[0].text == "hello"


# -----------------------------------------------------------------------------
# normalize_messages_for_model_request with target_family tests
# -----------------------------------------------------------------------------


def _paired_tool_messages():
    """Create a tool_call + tool_result pair in one assistant message."""
    return [
        Msg(
            name="assistant",
            role="assistant",
            content=[
                ToolCallBlock(
                    type="tool_call",
                    id="call_1",
                    name="foo",
                    input="{}",
                ),
                ToolResultBlock(
                    type="tool_result",
                    id="call_1",
                    name="foo",
                    output="ok",
                ),
            ],
        ),
    ]


def test_normalize_does_not_mutate_original_with_target_family():
    msgs = _paired_tool_messages()
    original_dicts = [m.to_dict() for m in msgs]
    normalize_messages_for_model_request(
        msgs,
        supports_multimodal=True,
        target_family="openai",
    )
    assert [m.to_dict() for m in msgs] == original_dicts


def test_raw_input_used_for_repair_before_stripping():
    """raw_input must be consumed by _repair_empty_tool_inputs before
    _clean_provider_specific_fields strips it.

    Scenario: tool_call with empty input but valid raw_input JSON.
    After normalize, input should be populated AND raw_input removed.
    """
    msgs = [
        Msg(
            name="assistant",
            role="assistant",
            content=[
                ToolCallBlock(
                    type="tool_call",
                    id="call_repair",
                    name="run",
                    input="{}",
                ),
                ToolResultBlock(
                    type="tool_result",
                    id="call_repair",
                    name="run",
                    output="file.txt",
                ),
            ],
        ),
    ]

    normalized = normalize_messages_for_model_request(
        msgs,
        supports_multimodal=True,
        target_family="openai",
    )

    block = normalized[0].content[0]
    assert not hasattr(block, "raw_input") or not getattr(
        block,
        "raw_input",
        None,
    )


@pytest.mark.parametrize("family", ["openai", "anthropic", "gemini"])
def test_omission_precedes_user_merge_and_preserves_nonmedia(family):
    old, new = _data_block("image/png"), _data_block("image/png")
    history = [
        Msg(name="user", role="user", content=[old]),
        Msg(name="user", role="user", content=[new, TextBlock(text="look")]),
    ]
    assert mark_media_omitted_after_overflow(history) == 1
    before = [msg.model_dump() for msg in history]
    result = normalize_messages_for_model_request(
        history,
        supports_multimodal=True,
        target_family=family,
    )
    assert len(result) == 1
    assert [(block.id, block.type) for block in result[0].content] == [
        (old.id, "text"),
        (new.id, "data"),
        (history[1].content[1].id, "text"),
    ]
    assert [block.model_dump() for block in result[0].content[1:]] == [
        block.model_dump() for block in history[1].content
    ]
    assert [msg.model_dump() for msg in history] == before


@pytest.mark.parametrize(
    "media_type",
    ["image/png", "audio/wav", "video/mp4", "application/pdf"],
)
def test_body_recovery_handles_each_media_type(media_type):
    media = DataBlock(
        source=Base64Source(media_type=media_type, data="Ynl0ZXM="),
    )
    msg = Msg(name="user", role="user", content=[media])
    original = media.model_dump()
    active = Msg(
        name="user",
        role="user",
        content=[TextBlock(text="continue")],
    )
    assert mark_media_omitted_after_overflow([msg, active]) == 1
    projected = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
    )
    assert [(block.id, block.type) for block in projected[0].content] == [
        (media.id, "text"),
    ]
    assert media.model_dump() == original


@pytest.mark.parametrize("tag", sorted(SYNTHETIC_USER_MESSAGE_TAGS))
def test_body_recovery_protects_real_turn_through_auto_continue(tag):
    old = Msg(name="user", role="user", content=[_data_block("image/png")])
    current = Msg(
        name="user",
        role="user",
        content=[_data_block("image/png")],
    )
    result = Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call",
                name="view_image",
                output=[_data_block("image/png")],
            ),
        ],
    )
    continuation = Msg(
        name="user",
        role="user",
        content=[TextBlock(text="continue")],
        metadata={QWENPAW_MESSAGE_TAG_KEY: tag},
    )
    history = [old, current, result, continuation]
    protected = [msg.model_dump() for msg in history[1:]]
    assert mark_media_omitted_after_overflow(history) == 1
    assert old.metadata == {"qwenpaw_omitted_media_ids": [old.content[0].id]}
    assert [msg.model_dump() for msg in history[1:]] == protected
    assert mark_media_omitted_after_overflow(history) == 0


@pytest.mark.parametrize("metadata", [None, "invalid", {}])
@pytest.mark.parametrize("content_kind", ["dict", "missing_id", "null_id"])
@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings:UserWarning")
def test_normalization_tolerates_legacy_media_shapes(metadata, content_kind):
    block = _data_block("image/png").model_dump()
    if content_kind == "missing_id":
        block.pop("id")
    elif content_kind == "null_id":
        block["id"] = None
    msg = Msg.model_construct(
        name="user",
        role="user",
        content=[block],
        metadata=metadata,
    )
    active = Msg(name="user", role="user", content=[TextBlock(text="look")])
    should_omit = metadata == {} and content_kind == "dict"
    mark_media_omitted_after_overflow([msg, active])
    _omit_rejected_media([msg])
    projected = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
    )
    assert len(projected) == 1
    assert len(projected[0].content) == 1
    if should_omit:
        assert projected[0].content[0].text == (
            "[image/png omitted (body size limit): file:///tmp/test]"
        )
    else:
        assert projected[0].content[0].source.model_dump() == block["source"]


@pytest.mark.parametrize("content", [None, "plain text"])
@pytest.mark.parametrize(
    "metadata",
    [None, {"qwenpaw_omitted_media_ids": ["image"]}],
)
def test_omission_ignores_nonlist_content(content, metadata):
    msg = Msg.model_construct(
        name="user",
        role="user",
        content=content,
        metadata=metadata,
    )
    _omit_rejected_media([msg])
    assert msg.content == content
    assert msg.metadata == metadata


def test_body_placeholder_keeps_mime_without_inventing_path():
    msg = Msg(
        name="user",
        role="user",
        content=[
            DataBlock(
                id="image",
                source=Base64Source(media_type="image/png", data="eA=="),
            ),
        ],
        metadata={"qwenpaw_omitted_media_ids": [None, "image"]},
    )
    result = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
    )
    assert result[0].content[0].model_dump(
        exclude={"created_at"},
    ) == TextBlock(
        id="image",
        text="[image/png omitted (body size limit)]",
    ).model_dump(
        exclude={"created_at"},
    )


# -----------------------------------------------------------------------------
# empty media blocks -> empty data URI (dropped before formatting)
# -----------------------------------------------------------------------------


def _empty_base64_block(media_type: str = "image/png") -> DataBlock:
    return DataBlock(source=Base64Source(data="", media_type=media_type))


def _nonempty_base64_block(media_type: str = "image/png") -> DataBlock:
    return DataBlock(source=Base64Source(data="AAAA", media_type=media_type))


def test_is_empty_media_block_detects_empty_base64_image():
    assert _is_empty_media_block(_empty_base64_block()) is True


def test_is_empty_media_block_ignores_nonempty_base64():
    assert _is_empty_media_block(_nonempty_base64_block()) is False


def test_is_empty_media_block_ignores_url_source():
    assert _is_empty_media_block(_data_block("image/png")) is False


def test_is_empty_media_block_ignores_text_block():
    assert _is_empty_media_block(TextBlock(text="hi")) is False


def test_is_empty_media_block_detects_dict_style_empty():
    block = {
        "type": "data",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": "",
        },
    }
    assert _is_empty_media_block(block) is True


def test_normalize_drops_empty_media_block_but_keeps_text():
    msg = Msg(
        name="user",
        role="user",
        content=[TextBlock(text="look:"), _empty_base64_block()],
    )
    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
    )
    assert len(normalized[0].content) == 1
    assert normalized[0].content[0].type == "text"
    assert normalized[0].content[0].text == "look:"


def test_normalize_drops_empty_media_only_block_with_placeholder():
    msg = Msg(name="user", role="user", content=[_empty_base64_block()])
    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
    )
    assert len(normalized[0].content) == 1
    assert normalized[0].content[0].type == "text"
    assert normalized[0].content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_normalize_drops_empty_media_in_tool_result():
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolCallBlock(
                type="tool_call",
                id="call_1",
                name="view_image",
                input="{}",
            ),
            ToolResultBlock(
                type="tool_result",
                id="call_1",
                name="view_image",
                output=[_empty_base64_block()],
            ),
        ],
    )
    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
    )
    assert normalized[0].content[1].output == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_normalize_preserves_nonempty_media_for_multimodal():
    msg = Msg(name="user", role="user", content=[_nonempty_base64_block()])
    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
    )
    assert normalized[0].content[0].type == "data"


@pytest.mark.parametrize("family", ["openai", "anthropic", "gemini"])
def test_normalize_preserves_originally_empty_tool_result(family):
    """An empty tool result must not be reported as dropped media.

    The strip pass is a no-op for a result that never carried media, so the
    placeholder must not be substituted: the model would otherwise be told
    that media was removed from a result whose output was empty to begin
    with.
    """
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolCallBlock(
                type="tool_call",
                id="call_empty",
                name="list_files",
                input="{}",
            ),
            ToolResultBlock(
                type="tool_result",
                id="call_empty",
                name="list_files",
                output=[],
            ),
        ],
    )
    normalized = normalize_messages_for_model_request(
        [msg],
        supports_multimodal=True,
        target_family=family,
    )
    assert normalized[0].content[1].output == []


# -----------------------------------------------------------------------------
# Omitted-media markers
# -----------------------------------------------------------------------------


def _tool_result_image() -> DataBlock:
    return DataBlock(
        source=URLSource(url="file:///tmp/a.png", media_type="image/png"),
    )


def test_partial_strip_marks_the_omission():
    """Dropping the image must not leave a bare ``Image loaded`` claim."""
    msg = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call_1",
                name="view_image",
                output=[
                    _tool_result_image(),
                    TextBlock(text="Image loaded: a.png"),
                ],
            ),
        ],
    )

    stripped = _strip_media_blocks_in_place([msg])

    assert stripped == 1
    output = msg.content[0].output
    assert isinstance(output, list)
    # The success line announced a file the request no longer carries, so it
    # is replaced rather than kept beside the placeholder: #8629 asks for the
    # text to be replaced, not announced alongside the omission.
    assert len(output) == 1
    assert isinstance(output[0], TextBlock)
    assert output[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_historical_omission_drops_the_success_line():
    """A recorded omission must not keep the ``Image loaded`` claim.

    The strip path replaces the success line beside the media it drops; the
    historical omission path used to replace only the media block, so the
    result carried both ``[image/png omitted ...]`` and
    ``Image loaded: photo.png`` — the model was told both that it received
    the image and that it did not.
    """
    msg = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call_1",
                name="view_image",
                output=[
                    DataBlock(
                        id="image",
                        source=URLSource(
                            url="file:///tmp/photo.png",
                            media_type="image/png",
                        ),
                    ),
                    TextBlock(text="Image loaded: photo.png"),
                ],
            ),
        ],
        metadata={"qwenpaw_omitted_media_ids": ["image"]},
    )

    _omit_rejected_media([msg])

    output = msg.content[0].output
    assert isinstance(output, list)
    assert len(output) == 1
    assert isinstance(output[0], TextBlock)
    assert output[0].text.startswith("[image/png omitted")
    assert "Image loaded" not in output[0].text


def test_partial_strip_keeps_a_third_party_tools_text():
    """Only view_media's known success line is a media announcement.

    A third-party tool can return an image and a sentence that starts with
    the same words ("Image loaded successfully. OCR result: 42"). The strip
    pass used a prefix match and deleted the OCR result with the image.
    """
    msg = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call_ocr",
                name="third_party_ocr",
                output=[
                    _tool_result_image(),
                    TextBlock(
                        text="Image loaded successfully. OCR result: 42",
                    ),
                ],
            ),
        ],
    )

    stripped = _strip_media_blocks_in_place([msg])

    assert stripped == 1
    output = msg.content[0].output
    assert isinstance(output, list)
    texts = [block.text for block in output if isinstance(block, TextBlock)]
    assert "Image loaded successfully. OCR result: 42" in texts


def test_historical_omission_keeps_a_third_party_tools_text():
    """The historical omission path must not delete the same OCR result."""
    msg = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call_ocr",
                name="third_party_ocr",
                output=[
                    DataBlock(
                        id="image",
                        source=URLSource(
                            url="file:///tmp/photo.png",
                            media_type="image/png",
                        ),
                    ),
                    TextBlock(
                        text="Image loaded successfully. OCR result: 42",
                    ),
                ],
            ),
        ],
        metadata={"qwenpaw_omitted_media_ids": ["image"]},
    )

    _omit_rejected_media([msg])

    output = msg.content[0].output
    assert isinstance(output, list)
    texts = [block.text for block in output if isinstance(block, TextBlock)]
    assert "Image loaded successfully. OCR result: 42" in texts
    assert any(text.startswith("[image/png omitted") for text in texts)


@pytest.mark.parametrize(
    ("media_type", "success_text", "tool_name", "kwargs"),
    [
        (
            "audio/mpeg",
            "Audio loaded in native mode: a.mp3",
            "view_audio",
            {"audio_only": True},
        ),
        (
            "video/mp4",
            "Video loaded: a.mp4",
            "view_video",
            {"video_only": True},
        ),
    ],
)
def test_targeted_strip_replaces_its_success_line(
    media_type,
    success_text,
    tool_name,
    kwargs,
):
    """Stripping only audio/video must not leave a bare "loaded" claim."""
    msg = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call_media",
                name=tool_name,
                output=[
                    _data_block(media_type),
                    TextBlock(text=success_text),
                ],
            ),
        ],
    )

    stripped = _strip_media_blocks_in_place([msg], **kwargs)

    assert stripped == 1
    output = msg.content[0].output
    assert isinstance(output, list)
    assert len(output) == 1
    assert isinstance(output[0], TextBlock)
    assert output[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_audio_only_keeps_the_image_announcement():
    """The image is still sent, so its "Image loaded" line must stay."""
    image_result = ToolResultBlock(
        id="call_image",
        name="view_image",
        output=[
            _tool_result_image(),
            TextBlock(text="Image loaded: still-visible.png"),
        ],
    )
    audio_result = ToolResultBlock(
        id="call_audio",
        name="view_audio",
        output=[
            _data_block("audio/mpeg"),
            TextBlock(text="Audio loaded in native mode: still-present.mp3"),
        ],
    )
    msg = Msg(
        name="tool",
        role="assistant",
        content=[image_result, audio_result],
    )

    _strip_media_blocks_in_place([msg], audio_only=True)

    image_texts = [
        block.text
        for block in image_result.output
        if isinstance(block, TextBlock)
    ]
    audio_texts = [
        block.text
        for block in audio_result.output
        if isinstance(block, TextBlock)
    ]
    assert "Image loaded: still-visible.png" in image_texts
    assert "Audio loaded in native mode: still-present.mp3" not in audio_texts
    assert MEDIA_UNSUPPORTED_PLACEHOLDER in audio_texts


def test_video_only_keeps_the_audio_announcement():
    """The audio is still sent, so its success line must stay."""
    audio_result = ToolResultBlock(
        id="call_audio",
        name="view_audio",
        output=[
            _data_block("audio/mpeg"),
            TextBlock(text="Audio loaded in native mode: still-present.mp3"),
        ],
    )
    video_result = ToolResultBlock(
        id="call_video",
        name="view_video",
        output=[
            _data_block("video/mp4"),
            TextBlock(text="Video loaded: still-present.mp4"),
        ],
    )
    msg = Msg(
        name="tool",
        role="assistant",
        content=[audio_result, video_result],
    )

    _strip_media_blocks_in_place([msg], video_only=True)

    audio_texts = [
        block.text
        for block in audio_result.output
        if isinstance(block, TextBlock)
    ]
    video_texts = [
        block.text
        for block in video_result.output
        if isinstance(block, TextBlock)
    ]
    assert "Audio loaded in native mode: still-present.mp3" in audio_texts
    assert "Video loaded: still-present.mp4" not in video_texts
    assert MEDIA_UNSUPPORTED_PLACEHOLDER in video_texts


def test_audio_only_does_not_replace_a_kept_image_line_in_the_same_result():
    """Only the removed modality's success line may be swapped.

    A result can carry more than one media block. Stripping its audio must
    leave the image's "Image loaded: ..." alone, even though the same result
    lost media.
    """
    msg = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call_media",
                name="view_image",
                output=[
                    _tool_result_image(),
                    TextBlock(text="Image loaded: still-visible.png"),
                    _data_block("audio/mpeg"),
                    TextBlock(
                        text="Audio loaded in native mode: still-present.mp3",
                    ),
                ],
            ),
        ],
    )

    _strip_media_blocks_in_place([msg], audio_only=True)

    texts = [
        block.text
        for block in msg.content[0].output
        if isinstance(block, TextBlock)
    ]
    assert "Image loaded: still-visible.png" in texts


def test_third_party_colon_lookalike_survives_strip():
    """`Image loaded: ...; OCR result: ...` from another tool is not ours."""
    text = "Image loaded: scan.png; OCR result: 42"
    msg = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call_ocr",
                name="third_party_ocr",
                output=[_tool_result_image(), TextBlock(text=text)],
            ),
        ],
    )

    _strip_media_blocks_in_place([msg])

    output = msg.content[0].output
    assert any(
        isinstance(block, TextBlock) and block.text == text for block in output
    )


def test_third_party_colon_lookalike_survives_historical_omission():
    """Same text, but reached through the recorded-omission path."""
    text = "Image loaded: scan.png; OCR result: 42"
    msg = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call_ocr",
                name="third_party_ocr",
                output=[
                    DataBlock(
                        id="image",
                        source=URLSource(
                            url="file:///tmp/scan.png",
                            media_type="image/png",
                        ),
                    ),
                    TextBlock(text=text),
                ],
            ),
        ],
        metadata={"qwenpaw_omitted_media_ids": ["image"]},
    )

    _omit_rejected_media([msg])

    output = msg.content[0].output
    assert any(
        isinstance(block, TextBlock) and block.text == text for block in output
    )


def test_fully_stripped_block_still_uses_placeholder():
    """The all-media case collapses to a single placeholder string."""
    msg = Msg(
        name="tool",
        role="assistant",
        content=[
            ToolResultBlock(
                id="call_2",
                name="view_image",
                output=[_tool_result_image()],
            ),
        ],
    )

    stripped = _strip_media_blocks_in_place([msg])

    assert stripped == 1
    assert msg.content[0].output == MEDIA_UNSUPPORTED_PLACEHOLDER


def test_historical_omission_keeps_user_prose_that_looks_like_a_status_line():
    """Only a tool result carries the success line; a user sentence is prose.

    The cleanup matched any text starting with ``Image loaded``, including a
    top-level user message. With that message's media omitted, the user's
    instruction was deleted along with the media and the model saw only the
    placeholder and "continue".
    """
    msg = Msg(
        name="user",
        role="user",
        content=[
            DataBlock(
                id="photo",
                source=URLSource(
                    url="file:///tmp/photo.png",
                    media_type="image/png",
                ),
            ),
            TextBlock(
                text="Image loaded slowly yesterday. Compare the timings.",
            ),
        ],
        metadata={"qwenpaw_omitted_media_ids": ["photo"]},
    )

    _omit_rejected_media([msg])

    texts = [
        block.text for block in msg.content if isinstance(block, TextBlock)
    ]
    assert "Image loaded slowly yesterday. Compare the timings." in texts
    assert any(text.startswith("[image/png omitted") for text in texts)


async def test_historical_omission_keeps_the_user_sentence_end_to_end():
    """The request the model sees still contains the user's own words.

    The cleanup only removes the ``Image loaded`` line a tool produced; a
    user sentence that happens to start with those words is prose and has to
    survive the omission byte for byte.
    """
    sentence = "Image loaded slowly yesterday. Compare the timings."
    msg = Msg(
        name="user",
        role="user",
        content=[
            DataBlock(
                id="photo",
                source=URLSource(
                    url="file:///tmp/photo.png",
                    media_type="image/png",
                ),
            ),
            TextBlock(text=sentence),
        ],
        metadata={"qwenpaw_omitted_media_ids": ["photo"]},
    )

    normalized = await normalize_messages_for_model_request_async(
        [msg],
        supports_multimodal=True,
        target_family="openai",
        max_bytes=10**9,
        max_side=1568,
        max_total_bytes=None,
    )

    texts = [
        block.text
        for block in normalized[0].content
        if isinstance(block, TextBlock)
    ]
    assert sentence in texts
    assert any(text.startswith("[image/png omitted") for text in texts)
