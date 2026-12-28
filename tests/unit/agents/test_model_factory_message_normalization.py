# -*- coding: utf-8 -*-
"""Tests for model_factory message normalization integration."""

# pylint: disable=protected-access,redefined-outer-name,mixed-line-endings
import asyncio
import base64
import json
from io import BytesIO
import random
import threading
from types import SimpleNamespace

import httpx
import pytest
from agentscope.formatter import OpenAIChatFormatter, OpenAIResponseFormatter
from agentscope.message import (
    Base64Source,
    DataBlock,
    HintBlock,
    Msg,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultState,
    URLSource,
)

try:
    from agentscope.formatter import AnthropicChatFormatter
except ImportError:
    AnthropicChatFormatter = None

try:
    from agentscope.formatter import GeminiChatFormatter
except ImportError:
    GeminiChatFormatter = None

from PIL import Image, ImageDraw, ImageFont, ImageOps

from qwenpaw.agents import model_factory
from qwenpaw.constant import MEDIA_UNSUPPORTED_PLACEHOLDER
from qwenpaw.providers.capping_formatter import (
    _CappingAnthropicFormatter,
    _CappingDashScopeFormatter,
    _CappingGeminiFormatter,
    _CappingOpenAIFormatter,
)
from qwenpaw.utils.tool_call_extra import persist_tool_call_extras


def _data_block(media_type: str, url: str) -> DataBlock:
    return DataBlock(source=URLSource(url=url, media_type=media_type))


def _base64_data_block(media_type: str, content: bytes) -> DataBlock:
    return DataBlock(
        source=Base64Source(
            media_type=media_type,
            data=base64.b64encode(content).decode("ascii"),
        ),
    )


@pytest.mark.parametrize(
    "base_formatter",
    [
        _CappingOpenAIFormatter,
        OpenAIResponseFormatter,
        _CappingAnthropicFormatter,
        _CappingGeminiFormatter,
        _CappingDashScopeFormatter,
    ],
)
async def test_video_strip_runs_before_local_media_preparation(
    base_formatter,
    tmp_path,
    monkeypatch,
) -> None:
    """Video filtering must work across protocols without reading the file."""
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"video")
    messages = [
        Msg(
            name="user",
            role="user",
            content=[
                TextBlock(text="keep this"),
                _data_block("video/mp4", path.as_uri()),
            ],
        ),
    ]
    before = [msg.model_dump() for msg in messages]
    formatter = model_factory._create_file_block_support_formatter(
        base_formatter,
    )()
    first = await formatter.format(messages)
    assert model_factory._count_wire_video_blocks(first) == 1
    assert formatter._qwenpaw_last_wire_video_count == 1

    def unexpected_read(*_args, **_kwargs):
        pytest.fail("Filtered video must not be read or encoded")

    monkeypatch.setattr(model_factory, "_read_local_media", unexpected_read)
    formatter._qwenpaw_force_strip_video = True
    second = await formatter.format(messages)
    assert model_factory._count_wire_video_blocks(second) == 0
    assert formatter._qwenpaw_last_wire_video_count == 0
    assert "keep this" in json.dumps(second)
    assert [msg.model_dump() for msg in messages] == before


def _tall_text_png(lines: int = 60) -> bytes:
    """A 1100x4400 text screenshot: ~22 KiB thumbnail, ~196 KiB tiles."""
    image = Image.new("RGB", (1100, 4400), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    text = "The quick brown fox jumps over the lazy dog 0123456789"
    step = max(1, 4380 // lines)
    for index in range(lines):
        draw.text((20, 10 + index * step), text, fill="black", font=font)
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    image.close()
    return output.getvalue()


def _mask_png(mark: tuple[int, int]) -> bytes:
    """A 1-bit mask with a different tiny mark in each copy."""
    image = Image.new("1", (1024, 1024), 255)
    draw = ImageDraw.Draw(image)
    draw.rectangle(
        (mark[0], mark[1], mark[0] + 1, mark[1] + 1),
        fill=0,
    )
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    image.close()
    return output.getvalue()


def _png_bytes(size: tuple[int, int], *, compress_level: int = 6) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, color="red").save(
        output,
        format="PNG",
        compress_level=compress_level,
    )
    return output.getvalue()


def _grid_png(size: int = 1024, period: int = 23) -> bytes:
    """An RGB black/white grid that grows when LANCZOS adds gray edges."""
    image = Image.new("RGB", (size, size), color="white")
    draw = ImageDraw.Draw(image)
    for offset in range(0, size, period):
        draw.line([(offset, 0), (offset, size)], fill="black", width=2)
        draw.line([(0, offset), (size, offset)], fill="black", width=2)
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    image.close()
    return output.getvalue()


def _cell_blocks_png(cell: int = 48) -> bytes:
    """Color blocks: ~7.3 KiB at 1024, ~8.9 KiB at 64, ~3.1 KiB at 32."""
    image = Image.new("RGB", (1024, 1024))
    rng = random.Random(3)
    for y in range(0, 1024, cell):
        for x in range(0, 1024, cell):
            color = (
                rng.randrange(256),
                rng.randrange(256),
                rng.randrange(256),
            )
            image.paste(color, (x, y, x + cell, y + cell))
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    image.close()
    return output.getvalue()


def _dots_png(count: int = 803) -> bytes:
    """Sparse dots: 7.6 KiB at 1024, ~11 KiB at 512, ~7 KiB at 256."""
    image = Image.new("RGB", (1024, 1024), color="white")
    draw = ImageDraw.Draw(image)
    rng = random.Random(7)
    for _ in range(count):
        draw.point(
            (rng.randrange(1024), rng.randrange(1024)),
            fill="black",
        )
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    image.close()
    return output.getvalue()


def _aliasing_png(dots: int = 134) -> bytes:
    """A 7.6 KiB image whose every 1024/512/256/128 candidate grows.

    Randomly colored 64 px blocks compress well at full size, but LANCZOS
    turns their borders into gradients at every smaller side. The sparse dots
    make the original exactly the reviewer's 7,637 B while the 128 px copy is
    still about 13 KiB.
    """
    image = Image.new("RGB", (1024, 1024))
    rng = random.Random(3)
    for y in range(0, 1024, 64):
        for x in range(0, 1024, 64):
            color = (
                rng.randrange(256),
                rng.randrange(256),
                rng.randrange(256),
            )
            image.paste(color, (x, y, x + 64, y + 64))
    draw = ImageDraw.Draw(image)
    for _ in range(dots):
        draw.point(
            (rng.randrange(1024), rng.randrange(1024)),
            fill="black",
        )
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    image.close()
    return output.getvalue()


def _uncompressed_rgba_png(size: int = 512) -> bytes:
    """A large, poorly compressible RGBA PNG like the reviewer's fixture."""
    data = bytes((index * 37 + 11) & 0xFF for index in range(size * size * 4))
    image = Image.frombytes("RGBA", (size, size), data)
    output = BytesIO()
    image.save(output, format="PNG", compress_level=0)
    image.close()
    return output.getvalue()


def _wire_document_bytes(messages) -> list[bytes]:
    payloads = []

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        if node.get("type") == "file":
            file_data = (node.get("file") or {}).get("file_data") or ""
            _header, _, payload = file_data.partition(",")
            if payload:
                payloads.append(base64.b64decode(payload))
            return
        for name in ("content", "output"):
            walk(node.get(name))

    walk(messages)
    return payloads


def _wire_image_bytes(messages) -> list[bytes]:
    payloads = []

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        media_type, payload = model_factory._wire_image_payload(node)
        if media_type.startswith("image/") and payload:
            payloads.append(base64.b64decode(payload))
            return
        for name in ("content", "output"):
            walk(node.get(name))

    walk(messages)
    return payloads


def _wire_image_sizes(messages) -> list[tuple[int, int]]:
    sizes = []

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        media_type, payload = model_factory._wire_image_payload(node)
        if media_type.startswith("image/") and payload:
            raw = base64.b64decode(payload)
            with Image.open(BytesIO(raw)) as image:
                sizes.append(image.size)
            return
        for item in node.values():
            walk(item)

    walk(messages)
    return sizes


def _mock_remote_media(monkeypatch, content: bytes, *, headers=None):
    client_type = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=content, headers=headers),
    )
    monkeypatch.setattr(
        model_factory.httpx,
        "AsyncClient",
        lambda **kwargs: client_type(transport=transport, **kwargs),
    )


def _oriented_jpeg_bytes(
    size: tuple[int, int],
    orientation: int,
) -> bytes:
    output = BytesIO()
    exif = Image.Exif()
    exif[274] = orientation
    Image.new("RGB", size, color="red").save(
        output,
        format="JPEG",
        exif=exif,
    )
    return output.getvalue()


def test_anthropic_dedup_key_uses_immutable_base64_directly() -> None:
    block = _base64_data_block("image/png", b"immutable-content")

    key = model_factory._anthropic_media_dedup_key(block.source)

    assert key == ("base64", "image/png", block.source.data)
    assert key[2] is block.source.data


def _media_messages() -> list[Msg]:
    """Create a list of messages with media blocks for testing."""
    return [
        Msg(
            name="user",
            role="user",
            content=[
                _data_block("image/png", "file:///tmp/demo.png"),
            ],
        ),
        Msg(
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
                    output=[
                        {
                            "type": "data",
                            "source": {
                                "type": "url",
                                "url": "file:///tmp/demo.png",
                                "media_type": "image/png",
                            },
                        },
                    ],
                ),
            ],
        ),
    ]


async def _assert_request_time_stripped(formatter_class):
    original = _media_messages()
    (
        normalized,
        _is_anthropic,
        _is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        original,
        formatter_class,
        SimpleNamespace(),
        supports_multimodal=False,
    )

    assert normalized[0].content[0].type == "text"
    assert normalized[0].content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER

    assert original[0].content[0].type == "data"


async def test_openai_formatter_normalizes_on_copy():
    await _assert_request_time_stripped(OpenAIChatFormatter)


async def test_anthropic_formatter_normalizes_on_copy():
    if AnthropicChatFormatter is None:
        pytest.skip("AnthropicChatFormatter not available")

    await _assert_request_time_stripped(AnthropicChatFormatter)


async def test_gemini_formatter_normalizes_on_copy():
    if GeminiChatFormatter is None:
        pytest.skip("GeminiChatFormatter not available")

    await _assert_request_time_stripped(GeminiChatFormatter)


async def test_multimodal_support_preserves_media():
    original = _media_messages()
    (
        normalized,
        _is_anthropic,
        _is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        original,
        OpenAIChatFormatter,
        SimpleNamespace(),
    )

    assert normalized[0].content[0].type == "data"
    assert original[0].content[0].type == "data"


async def test_force_strip_media_flag_overrides_multimodal_support():
    original = _media_messages()
    formatter_instance = SimpleNamespace(_qwenpaw_force_strip_media=True)

    (
        normalized,
        _is_anthropic,
        _is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        original,
        OpenAIChatFormatter,
        formatter_instance,
    )

    assert normalized[0].content[0].type == "text"
    assert normalized[0].content[0].text == MEDIA_UNSUPPORTED_PLACEHOLDER


@pytest.mark.asyncio
async def test_anthropic_dedup_uses_complete_media_content() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    formatter = formatter_class()
    first = _base64_data_block("image/png", b"version-one")
    second = _base64_data_block("image/png", b"version-two")
    msg = Msg(name="user", role="user", content=[first, second])

    formatted = await formatter.format([msg])

    content = formatted[0]["content"]
    assert [item["type"] for item in content] == ["image", "image"]
    assert formatter._qwenpaw_last_wire_media_count == 2


@pytest.mark.asyncio
async def test_anthropic_dedup_omits_identical_media() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    formatter = formatter_class()
    first = _base64_data_block("image/png", b"same-version")
    second = _base64_data_block("image/png", b"same-version")
    msg = Msg(name="user", role="user", content=[first, second])

    formatted = await formatter.format([msg])

    content = formatted[0]["content"]
    assert [item["type"] for item in content] == ["image", "text"]
    assert "omitted" in content[1]["text"]
    assert formatter._qwenpaw_last_wire_media_count == 1


@pytest.mark.asyncio
async def test_memory_image_preview_fits_cap_without_modifying_original(
    monkeypatch,
):
    monkeypatch.delenv("QWENPAW_MAX_IMAGE_PIXELS", raising=False)
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(
        max_bytes=1024,
        resize_images_to_max_bytes=True,
    )
    original_bytes = _png_bytes((1000, 1000))
    original = _base64_data_block("image/png", original_bytes)
    message = Msg(name="user", role="user", content=[original])

    formatted = await formatter.format([message])

    image_url = formatted[0]["content"][0]["image_url"]["url"]
    preview_bytes = base64.b64decode(image_url.split(",", 1)[1])
    assert len(preview_bytes) <= formatter.max_bytes
    with Image.open(BytesIO(preview_bytes)) as preview:
        assert preview.width < 1000
    assert base64.b64decode(original.source.data) == original_bytes


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["url", "file"])
@pytest.mark.parametrize(
    "base_formatter",
    [
        _CappingOpenAIFormatter,
        _CappingAnthropicFormatter,
        _CappingGeminiFormatter,
        _CappingDashScopeFormatter,
    ],
)
async def test_memory_url_images_fit_inline_cap(
    monkeypatch,
    tmp_path,
    source,
    base_formatter,
):
    """Fit downloaded/local originals before capping, for every image API."""
    monkeypatch.delenv("QWENPAW_MAX_IMAGE_PIXELS", raising=False)
    original_bytes = _png_bytes((1000, 1000), compress_level=0)
    _mock_remote_media(monkeypatch, original_bytes)
    if source == "file":
        path = tmp_path / "large.png"
        path.write_bytes(original_bytes)
        url = path.as_uri()
    else:
        url = "https://example.com/large.png"
    formatter = model_factory._create_file_block_support_formatter(
        base_formatter,
    )(
        resize_images_to_max_bytes=True,
    )
    message = Msg(
        name="user",
        role="user",
        content=[_data_block("image/png", url)],
    )
    original = message.model_dump(mode="json")

    wire = await formatter.format([message])

    assert len(original_bytes) > formatter.max_bytes
    assert formatter._qwenpaw_last_wire_media_count == 1
    assert "omitted" not in json.dumps(wire)
    assert message.model_dump(mode="json") == original
    if source == "file":
        assert path.read_bytes() == original_bytes


@pytest.mark.asyncio
@pytest.mark.parametrize("too_large", [False, True])
async def test_memory_url_images_fail_explicitly_when_unusable(
    monkeypatch,
    too_large,
):
    """Animated images and inputs beyond the read bound cannot disappear."""
    output = BytesIO()
    Image.new("RGB", (32, 32), "red").save(
        output,
        format="GIF",
        save_all=True,
        append_images=[Image.new("RGB", (32, 32), "blue")],
    )
    raw = output.getvalue()
    headers = (
        {"content-length": str(model_factory.MAX_SNAPSHOT_IMAGE_BYTES + 1)}
        if too_large
        else {}
    )
    _mock_remote_media(monkeypatch, raw, headers=headers)
    formatter = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )(max_bytes=100, resize_images_to_max_bytes=True)
    message = Msg(
        name="user",
        role="user",
        content=[
            _data_block("image/gif", "https://example.com/animated.gif"),
        ],
    )
    with pytest.raises(
        ValueError,
        match="preparation limit" if too_large else "[Aa]nimated",
    ):
        await formatter.format([message])


@pytest.mark.asyncio
async def test_request_time_image_resize_preserves_original(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QWENPAW_MAX_IMAGE_PIXELS", "1250")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class()
    original = _base64_data_block("image/png", _png_bytes((100, 50)))
    msg = Msg(name="user", role="user", content=[original])

    formatted = await formatter.format([msg])

    image_url = formatted[0]["content"][0]["image_url"]["url"]
    resized_data = image_url.split(",", 1)[1]
    with Image.open(BytesIO(base64.b64decode(resized_data))) as resized:
        assert resized.size == (50, 25)
    with Image.open(
        BytesIO(base64.b64decode(original.source.data)),
    ) as untouched:
        assert untouched.size == (100, 50)


@pytest.mark.asyncio
async def test_request_time_image_resize_applies_exif_orientation(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QWENPAW_MAX_IMAGE_PIXELS", "2400")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class()
    original_bytes = _oriented_jpeg_bytes((120, 80), 6)
    original = _base64_data_block("image/jpeg", original_bytes)
    msg = Msg(name="user", role="user", content=[original])

    formatted = await formatter.format([msg])

    image_url = formatted[0]["content"][0]["image_url"]["url"]
    resized_data = image_url.split(",", 1)[1]
    with Image.open(BytesIO(base64.b64decode(resized_data))) as resized:
        assert {
            "display_size": ImageOps.exif_transpose(resized).size,
            "orientation": resized.getexif().get(274),
        } == {
            "display_size": (40, 60),
            "orientation": None,
        }
    with Image.open(
        BytesIO(base64.b64decode(original.source.data)),
    ) as untouched:
        assert {
            "display_size": ImageOps.exif_transpose(untouched).size,
            "orientation": untouched.getexif().get(274),
            "bytes": original.source.data,
        } == {
            "display_size": (80, 120),
            "orientation": 6,
            "bytes": base64.b64encode(original_bytes).decode("ascii"),
        }


@pytest.mark.asyncio
async def test_resize_failure_preserves_media_dedup_context(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QWENPAW_MAX_IMAGE_PIXELS", "invalid")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class()
    previous_context = {"existing-media"}
    outer_token = model_factory._FORMATTER_SEEN_MEDIA_KEYS.set(
        previous_context,
    )
    msg = Msg(
        name="user",
        role="user",
        content=[TextBlock(text="hello")],
    )

    try:
        with pytest.raises(
            ValueError,
            match="QWENPAW_MAX_IMAGE_PIXELS must be zero or a positive",
        ):
            await formatter.format([msg])

        assert model_factory._FORMATTER_SEEN_MEDIA_KEYS.get() is (
            previous_context
        )
    finally:
        model_factory._FORMATTER_SEEN_MEDIA_KEYS.reset(outer_token)


@pytest.mark.asyncio
async def test_formatter_resets_wire_media_count_before_failure(
    monkeypatch,
) -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    formatter = formatter_class()
    valid = Msg(
        name="user",
        role="user",
        content=[_base64_data_block("image/png", b"valid")],
    )
    await formatter.format([valid])
    assert formatter._qwenpaw_last_wire_media_count == 1

    async def fail_format(_self, _msgs):
        raise RuntimeError("formatter failed")

    monkeypatch.setattr(_CappingAnthropicFormatter, "format", fail_format)
    with pytest.raises(RuntimeError, match="formatter failed"):
        await formatter.format([valid])

    assert formatter._qwenpaw_last_wire_media_count == 0


@pytest.mark.asyncio
async def test_dashscope_audio_strip_flag_preserves_other_media() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingDashScopeFormatter,
    )
    formatter = formatter_class()
    audio_block = _base64_data_block("audio/mpeg", b"audio")
    msg = Msg(
        name="user",
        role="user",
        content=[
            TextBlock(text="Mixed media"),
            _base64_data_block("image/png", b"image"),
            audio_block,
            _base64_data_block("video/mp4", b"video"),
        ],
    )
    original = msg.model_dump(mode="json")

    first_request = await formatter.format([msg])

    assert [block["type"] for block in first_request[0]["content"]] == [
        "text",
        "image_url",
        "input_audio",
        "video_url",
    ]
    assert first_request[0]["content"][2] == {
        "type": "input_audio",
        "input_audio": {
            "data": (f"data:audio/mpeg;base64,{audio_block.source.data}"),
            "format": "mp3",
        },
    }
    assert formatter._qwenpaw_last_wire_media_count == 3
    assert formatter._qwenpaw_last_wire_audio_count == 1

    formatter._qwenpaw_force_strip_audio = True
    retry_request = await formatter.format([msg])

    assert [block["type"] for block in retry_request[0]["content"]] == [
        "text",
        "image_url",
        "video_url",
    ]
    assert formatter._qwenpaw_last_wire_media_count == 2
    assert formatter._qwenpaw_last_wire_audio_count == 0
    assert msg.model_dump(mode="json") == original


async def test_formatter_flags_returned_correctly():
    msgs = [
        Msg(name="user", role="user", content=[TextBlock(text="Hello")]),
    ]

    (
        _normalized,
        is_anthropic,
        is_gemini,
        is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        msgs,
        OpenAIChatFormatter,
        None,
    )

    assert is_anthropic is False
    assert is_gemini is False
    assert is_response is False


async def test_anthropic_flag_detected():
    if AnthropicChatFormatter is None:
        pytest.skip("AnthropicChatFormatter not available")

    msgs = [
        Msg(name="user", role="user", content=[TextBlock(text="Hello")]),
    ]

    (
        _normalized,
        is_anthropic,
        _is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        msgs,
        AnthropicChatFormatter,
        None,
    )

    assert is_anthropic is True


async def test_gemini_flag_detected():
    if GeminiChatFormatter is None:
        pytest.skip("GeminiChatFormatter not available")

    msgs = [
        Msg(name="user", role="user", content=[TextBlock(text="Hello")]),
    ]

    (
        _normalized,
        _is_anthropic,
        is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        msgs,
        GeminiChatFormatter,
        None,
    )

    assert is_gemini is True


async def test_original_messages_not_modified_by_formatter_prep():
    original = Msg(
        name="user",
        role="user",
        content=[
            TextBlock(text="Hello"),
            _data_block("image/png", "file:///tmp/test.png"),
        ],
    )
    original_dict = original.to_dict()

    (
        _normalized,
        _is_anthropic,
        _is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        [original],
        OpenAIChatFormatter,
        SimpleNamespace(_qwenpaw_force_strip_media=False),
    )

    assert original.to_dict() == original_dict
    assert original.content[1].type == "data"


@pytest.mark.asyncio
async def test_openai_formatter_aligns_reasoning_with_split_segments() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(relay_reasoning_content=True)
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ThinkingBlock(thinking="first reasoning"),
            ToolCallBlock(id="call_1", name="first", input="{}"),
            ToolCallBlock(id="call_2", name="second", input="{}"),
            ToolResultBlock(
                id="call_1",
                name="first",
                output=[TextBlock(text="first result")],
                state=ToolResultState.SUCCESS,
            ),
            ToolResultBlock(
                id="call_2",
                name="second",
                output=[TextBlock(text="second result")],
                state=ToolResultState.SUCCESS,
            ),
            ThinkingBlock(thinking="second reasoning"),
            TextBlock(text="done"),
        ],
    )

    formatted = await formatter.format([msg])

    assistant_messages = [
        item for item in formatted if item.get("role") == "assistant"
    ]
    assert [item.get("reasoning_content") for item in assistant_messages] == [
        "first reasoning",
        "second reasoning",
    ]


@pytest.mark.asyncio
async def test_openai_formatter_omits_thinking_without_mutation() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(relay_reasoning_content=True)
    old_thought = ThinkingBlock(thinking="old reasoning")
    new_thought = ThinkingBlock(thinking="new reasoning")
    formatter._qwenpaw_omit_thinking_ids = {old_thought.id}
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            old_thought,
            ToolCallBlock(id="call_1", name="first", input="{}"),
            ToolResultBlock(
                id="call_1",
                name="first",
                output=[TextBlock(text="result")],
                state=ToolResultState.SUCCESS,
            ),
            new_thought,
            TextBlock(text="done"),
        ],
    )

    formatted = await formatter.format([msg])

    assistant_messages = [
        item for item in formatted if item.get("role") == "assistant"
    ]
    assert "reasoning_content" not in assistant_messages[0]
    assert assistant_messages[1]["reasoning_content"] == "new reasoning"
    assert old_thought.thinking == "old reasoning"


@pytest.mark.parametrize(
    ("provider_id", "model_id"),
    [
        ("deepseek", None),
        ("openrouter", "deepseek/deepseek-reasoner"),
    ],
)
@pytest.mark.asyncio
async def test_deepseek_formatter_preserves_exact_reasoning(
    provider_id: str,
    model_id: str | None,
) -> None:
    """DeepSeek tool-call history must never use thinking omission."""
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id=provider_id,
        model_id=model_id,
    )
    formatter = formatter_class(relay_reasoning_content=True)
    thought = ThinkingBlock(thinking="must be replayed exactly")
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            thought,
            ToolCallBlock(id="call_1", name="tool", input="{}"),
            ToolResultBlock(
                id="call_1",
                name="tool",
                output=[TextBlock(text="result")],
                state=ToolResultState.SUCCESS,
            ),
            TextBlock(text="done"),
        ],
    )

    assert formatter.set_thinking_omit_ids({thought.id}) is False
    formatted = await formatter.format([msg])

    assistant_messages = [
        item for item in formatted if item.get("role") == "assistant"
    ]
    assert assistant_messages[0]["reasoning_content"] == (
        "must be replayed exactly"
    )
    assert formatter._qwenpaw_omit_thinking_ids == set()
    assert thought.thinking == "must be replayed exactly"


def _pdf_tool_result_message() -> Msg:
    return Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolCallBlock(id="call_pdf", name="send_file_to_user", input="{}"),
            ToolResultBlock(
                id="call_pdf",
                name="send_file_to_user",
                output=[
                    _base64_data_block(
                        "application/pdf",
                        b"%PDF-1.4 poisoned",
                    ),
                ],
                state=ToolResultState.SUCCESS,
            ),
            TextBlock(text="done"),
        ],
    )


def _user_pdf_message() -> Msg:
    return Msg(
        name="user",
        role="user",
        content=[
            _base64_data_block("application/pdf", b"%PDF-1.4 uploaded"),
            TextBlock(text="summarize this"),
        ],
    )


def _audio_tool_result_message() -> Msg:
    return Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolCallBlock(id="call_audio", name="transcribe", input="{}"),
            ToolResultBlock(
                id="call_audio",
                name="transcribe",
                output=[_base64_data_block("audio/mpeg", b"ID3 fake")],
                state=ToolResultState.SUCCESS,
            ),
            TextBlock(text="done"),
        ],
    )


@pytest.mark.parametrize(
    ("provider_id", "model_id"),
    [
        ("deepseek", None),
        ("openrouter", "deepseek/deepseek-chat"),
    ],
)
@pytest.mark.asyncio
async def test_deepseek_formatter_skips_user_pdf_blocks(
    provider_id: str,
    model_id: str | None,
) -> None:
    """DeepSeek accepts image parts only — user PDFs must not wire out.

    A ``file`` part is emitted with a nested ``{"file": {...}}`` object
    that DeepSeek's Chat Completions schema rejects with a hard 400, and
    the block stays in history, permanently poisoning the session
    (#8064). The text of the message must survive the skip.
    """
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id=provider_id,
        model_id=model_id,
    )
    formatted = await formatter_class().format([_user_pdf_message()])

    wire = json.dumps(formatted)
    assert '"type": "file"' not in wire
    assert "file_data" not in wire
    assert "file_id" not in wire
    assert "summarize this" in wire


@pytest.mark.asyncio
async def test_deepseek_formatter_degrades_tool_result_audio() -> None:
    """Tool-result audio must degrade to the textual fallback for DeepSeek.

    ``audio/*`` is in the OpenAI-chat default input_types, so the block
    would otherwise be promoted into an ``input_audio`` part that
    DeepSeek rejects (#8064).
    """
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id="deepseek",
    )
    formatted = await formatter_class().format([_audio_tool_result_message()])

    wire = json.dumps(formatted)
    assert "input_audio" not in wire
    # The result must not vanish: it degrades to the textual fallback.
    assert "audio file is returned" in wire


@pytest.mark.asyncio
async def test_deepseek_formatter_never_promotes_tool_result_pdfs() -> None:
    """Guard: tool-result PDFs must stay off the DeepSeek wire.

    The request normalizer already strips tool-result documents for the
    OpenAI-chat family; this locks the formatter-level capability gate so
    the two layers stay aligned (defense in depth for #8064).
    """
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id="deepseek",
    )
    formatted = await formatter_class().format([_pdf_tool_result_message()])

    wire = json.dumps(formatted)
    assert '"type": "file"' not in wire
    assert "file_data" not in wire
    assert "file_id" not in wire


@pytest.mark.asyncio
async def test_deepseek_formatter_still_promotes_images() -> None:
    """Only non-image media is degraded — images keep the promoted path."""
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id="deepseek",
    )
    formatter = formatter_class()
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolCallBlock(id="call_img", name="view_image", input="{}"),
            ToolResultBlock(
                id="call_img",
                name="view_image",
                output=[_base64_data_block("image/png", _png_bytes((4, 4)))],
                state=ToolResultState.SUCCESS,
            ),
            TextBlock(text="done"),
        ],
    )
    formatted = await formatter.format([msg])

    assert '"type": "image_url"' in json.dumps(formatted)


@pytest.mark.asyncio
async def test_openai_formatter_keeps_user_pdf_file_parts() -> None:
    """Providers without the DeepSeek restriction keep upstream PDF parts."""
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatted = await formatter_class().format([_user_pdf_message()])

    assert '"file_data"' in json.dumps(formatted)


@pytest.mark.asyncio
async def test_openai_formatter_still_promotes_tool_result_audio() -> None:
    """The DeepSeek audio degradation must not leak to other providers."""
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatted = await formatter_class().format([_audio_tool_result_message()])

    assert "input_audio" in json.dumps(formatted)


@pytest.mark.asyncio
async def test_required_reasoning_rejects_thinking_omission() -> None:
    """A learned exact-replay requirement overrides prior fold state."""
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(relay_reasoning_content=True)
    thought = ThinkingBlock(thinking="must remain available")

    assert formatter.set_thinking_omit_ids({thought.id}) is True
    formatter._qwenpaw_require_reasoning_content = True
    assert formatter.set_thinking_omit_ids({thought.id}) is False

    formatted = await formatter.format(
        [
            Msg(
                name="assistant",
                role="assistant",
                content=[thought, TextBlock(text="done")],
            ),
        ],
    )

    assert formatted[0]["reasoning_content"] == "must remain available"
    assert formatter._qwenpaw_omit_thinking_ids == set()


@pytest.mark.asyncio
async def test_anthropic_formatter_preserves_native_thinking() -> None:
    """Request-time elision must not alter signed Anthropic thinking."""
    if AnthropicChatFormatter is None:
        pytest.skip("AnthropicChatFormatter not available")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    formatter = formatter_class()
    thought = ThinkingBlock(
        thinking="native reasoning",
        signature="signature-abc",
    )
    formatter._qwenpaw_omit_thinking_ids = {thought.id}
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[thought, TextBlock(text="done")],
    )

    formatted = await formatter.format([msg])

    thinking = formatted[0]["content"][0]
    assert thinking == {
        "type": "thinking",
        "thinking": "native reasoning",
        "signature": "signature-abc",
    }


@pytest.mark.asyncio
async def test_openai_formatter_aligns_reasoning_across_hint() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(relay_reasoning_content=True)
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ThinkingBlock(thinking="first reasoning"),
            TextBlock(text="before hint"),
            HintBlock(hint="continue"),
            ThinkingBlock(thinking="second reasoning"),
            TextBlock(text="after hint"),
        ],
    )

    formatted = await formatter.format([msg])

    assistant_messages = [
        item for item in formatted if item.get("role") == "assistant"
    ]
    assert [item.get("reasoning_content") for item in assistant_messages] == [
        "first reasoning",
        "second reasoning",
    ]


@pytest.mark.asyncio
async def test_openai_formatter_does_not_carry_reasoning_forward() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(relay_reasoning_content=True)
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ThinkingBlock(thinking="tool reasoning"),
            ToolCallBlock(id="call_1", name="tool", input="{}"),
            ToolResultBlock(
                id="call_1",
                name="tool",
                output=[TextBlock(text="result")],
                state=ToolResultState.SUCCESS,
            ),
            TextBlock(text="done"),
        ],
    )

    formatted = await formatter.format([msg])

    assistant_messages = [
        item for item in formatted if item.get("role") == "assistant"
    ]
    assert assistant_messages[0]["reasoning_content"] == "tool reasoning"
    assert "reasoning_content" not in assistant_messages[1]


@pytest.mark.asyncio
async def test_required_reasoning_preserves_real_and_fills_missing() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(
        relay_reasoning_content=True,
    )
    formatter._qwenpaw_require_reasoning_content = True
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ThinkingBlock(thinking="tool reasoning"),
            ToolCallBlock(id="call_1", name="tool", input="{}"),
            ToolResultBlock(
                id="call_1",
                name="tool",
                output=[TextBlock(text="result")],
                state=ToolResultState.SUCCESS,
            ),
            TextBlock(text="done"),
        ],
    )

    formatted = await formatter.format([msg])

    assistant_messages = [
        item for item in formatted if item.get("role") == "assistant"
    ]
    assert [item.get("reasoning_content") for item in assistant_messages] == [
        "tool reasoning",
        " ",
    ]


@pytest.mark.asyncio
async def test_required_reasoning_overrides_disabled_relay() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(
        relay_reasoning_content=False,
    )
    formatter._qwenpaw_require_reasoning_content = True
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ThinkingBlock(thinking="private reasoning"),
            TextBlock(text="answer"),
        ],
    )

    formatted = await formatter.format([msg])

    assistant_messages = [
        item for item in formatted if item.get("role") == "assistant"
    ]
    assert assistant_messages[0]["reasoning_content"] == "private reasoning"


@pytest.mark.asyncio
async def test_required_reasoning_falls_back_when_alignment_mismatches(
    monkeypatch,
) -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(
        relay_reasoning_content=True,
    )
    formatter._qwenpaw_require_reasoning_content = True
    monkeypatch.setattr(
        model_factory,
        "_reasoning_by_assistant_segment",
        lambda _blocks, _formatter: ["real reasoning", "extra segment"],
    )
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ThinkingBlock(thinking="real reasoning"),
            TextBlock(text="answer"),
        ],
    )

    formatted = await formatter.format([msg])

    assistant_messages = [
        item for item in formatted if item.get("role") == "assistant"
    ]
    assert assistant_messages[0]["reasoning_content"] == " "


@pytest.mark.asyncio
async def test_openai_formatter_respects_disabled_reasoning_relay() -> None:
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(relay_reasoning_content=False)
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ThinkingBlock(thinking="private reasoning"),
            TextBlock(text="answer"),
        ],
    )

    formatted = await formatter.format([msg])

    assistant_messages = [
        item for item in formatted if item.get("role") == "assistant"
    ]
    assert assistant_messages
    assert all("reasoning_content" not in item for item in assistant_messages)


# -----------------------------------------------------------------------------
# target_family propagation tests
# -----------------------------------------------------------------------------


def _messages_with_extra_content() -> list[Msg]:
    """Create messages with tool_call blocks."""
    return [
        Msg(
            name="assistant",
            role="assistant",
            content=[
                ToolCallBlock(
                    type="tool_call",
                    id="call_ec",
                    name="search",
                    input=json.dumps({"q": "hello"}),
                ),
                ToolResultBlock(
                    type="tool_result",
                    id="call_ec",
                    name="search",
                    output="42",
                ),
            ],
        ),
    ]


@pytest.mark.asyncio
async def test_openai_formatter_relays_persisted_tool_call_extra() -> None:
    msg = _messages_with_extra_content()[0]
    persist_tool_call_extras(
        msg,
        {
            "call_ec": {
                "provider_id": "example",
                "extra_content": {"thought_signature": "signature-abc"},
            },
        },
    )
    # Exercise the session persistence boundary, not just the live Msg.
    restored = Msg.model_validate(msg.model_dump(mode="json"))
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id="example",
    )

    formatted = await formatter_class().format([restored])

    tool_call = formatted[0]["tool_calls"][0]
    assert tool_call["id"] == "call_ec"
    assert tool_call["extra_content"] == {
        "thought_signature": "signature-abc",
    }


@pytest.mark.asyncio
async def test_openai_formatter_does_not_relay_other_provider_extra() -> None:
    msg = _messages_with_extra_content()[0]
    persist_tool_call_extras(
        msg,
        {
            "call_ec": {
                "provider_id": "source-provider",
                "extra_content": {"thought_signature": "signature-abc"},
            },
        },
    )
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id="target-provider",
    )

    formatted = await formatter_class().format([msg])

    assert "extra_content" not in formatted[0]["tool_calls"][0]


@pytest.mark.asyncio
async def test_openai_formatter_isolates_reused_ids_between_requests() -> None:
    first = _messages_with_extra_content()[0]
    second = _messages_with_extra_content()[0]
    persist_tool_call_extras(
        first,
        {
            "call_ec": {
                "provider_id": "example",
                "extra_content": {"thought_signature": "signature-1"},
            },
        },
    )
    persist_tool_call_extras(
        second,
        {
            "call_ec": {
                "provider_id": "example",
                "extra_content": {"thought_signature": "signature-2"},
            },
        },
    )
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        provider_id="example",
    )

    formatter = formatter_class()
    formatted_first = await formatter.format([first])
    formatted_second = await formatter.format([second])

    first_call = formatted_first[0]["tool_calls"][0]
    second_call = formatted_second[0]["tool_calls"][0]
    relayed = [
        first_call["extra_content"]["thought_signature"],
        second_call["extra_content"]["thought_signature"],
    ]
    assert relayed == ["signature-1", "signature-2"]


async def test_openai_formatter_strips_extra_content():
    (
        normalized,
        _is_anthropic,
        _is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        _messages_with_extra_content(),
        OpenAIChatFormatter,
        SimpleNamespace(),
    )

    block = normalized[0].content[0]
    assert not hasattr(block, "extra_content") or not getattr(
        block,
        "extra_content",
        None,
    )


async def test_anthropic_formatter_strips_extra_content():
    if AnthropicChatFormatter is None:
        pytest.skip("AnthropicChatFormatter not available")

    (
        normalized,
        _is_anthropic,
        _is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        _messages_with_extra_content(),
        AnthropicChatFormatter,
        SimpleNamespace(),
    )

    block = normalized[0].content[0]
    assert not hasattr(block, "extra_content") or not getattr(
        block,
        "extra_content",
        None,
    )


async def test_gemini_formatter_preserves_extra_content():
    if GeminiChatFormatter is None:
        pytest.skip("GeminiChatFormatter not available")

    msgs = _messages_with_extra_content()
    (
        _normalized,
        _is_anthropic,
        _is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        msgs,
        GeminiChatFormatter,
        SimpleNamespace(),
    )
    # ToolCallBlock in 2.0 doesn't have extra_content field,
    # so this test verifies the block isn't corrupted.
    block = _normalized[0].content[0]
    assert block.type == "tool_call"


async def test_extra_content_original_preserved():
    msgs = _messages_with_extra_content()
    original_dict = msgs[0].to_dict()

    await model_factory._normalize_messages_for_formatter(
        msgs,
        OpenAIChatFormatter,
        SimpleNamespace(),
    )

    assert msgs[0].to_dict() == original_dict


# -----------------------------------------------------------------
# _fixup_media_list: normalize local file URIs for DataBlock
# -----------------------------------------------------------------


def test_datablock_windows_file_uri_preserved(
    monkeypatch,
) -> None:
    """Windows paths must remain local file URIs."""
    monkeypatch.setattr("os.path.exists", lambda p: True)

    block = _data_block("image/png", "file:///C:/Temp/x.png")
    items: list = [block]
    model_factory._fixup_media_list(items)

    assert items[0].source.url == "file://C:/Temp/x.png"


def test_datablock_unix_file_uri_preserved(
    monkeypatch,
) -> None:
    """Unix paths must remain local file URIs."""
    monkeypatch.setattr("os.path.exists", lambda p: True)

    block = _data_block("image/png", "file:///tmp/demo.png")
    items: list = [block]
    model_factory._fixup_media_list(items)

    assert items[0].source.url == "file:///tmp/demo.png"


def test_datablock_percent_encoded_uri_resolved(
    monkeypatch,
) -> None:
    """Percent-encoded paths must be decoded without losing the scheme."""
    monkeypatch.setattr("os.path.exists", lambda p: True)

    block = _data_block(
        "image/png",
        "file:///tmp/%E4%B8%AD%E6%96%87.png",
    )
    items: list = [block]
    model_factory._fixup_media_list(items)

    assert items[0].source.url == "file:///tmp/中文.png"


def test_datablock_unc_file_uri_preserved(
    monkeypatch,
) -> None:
    """UNC paths must remain local file URIs."""
    monkeypatch.setattr("os.path.exists", lambda p: True)

    block = _data_block(
        "image/png",
        "file://server/share/x.png",
    )
    items: list = [block]
    model_factory._fixup_media_list(items)

    assert items[0].source.url == "file:////server/share/x.png"


@pytest.mark.asyncio
async def test_openai_local_pdf_uses_file_uri_without_http_download(
    tmp_path,
    monkeypatch,
) -> None:
    """A local PDF must be read from disk instead of passed to requests."""
    pdf_path = tmp_path / "hello.pdf"
    pdf_bytes = b"%PDF-1.4\n%%EOF"
    pdf_path.write_bytes(pdf_bytes)

    def fail_http_download(*_args, **_kwargs):
        raise AssertionError("Local PDF must not use requests.get")

    monkeypatch.setattr(
        "agentscope.formatter._openai_formatter.requests.get",
        fail_http_download,
    )
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class()
    msg = Msg(
        name="user",
        role="user",
        content=[
            DataBlock(
                source=URLSource(
                    url=f"file://{pdf_path}",
                    media_type="application/pdf",
                ),
                name="hello.pdf",
            ),
        ],
    )

    formatted = await formatter.format([msg])

    encoded = base64.b64encode(pdf_bytes).decode("ascii")
    assert formatted == [
        {
            "role": "user",
            "content": [
                {
                    "type": "file",
                    "file": {
                        "filename": "hello.pdf",
                        "file_data": (
                            f"data:application/pdf;base64,{encoded}"
                        ),
                    },
                },
            ],
        },
    ]


@pytest.mark.asyncio
async def test_local_video_preparation_does_not_block_event_loop(
    tmp_path,
    monkeypatch,
) -> None:
    """Local media reads must run outside the formatter event loop."""
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"video")
    entered = threading.Event()
    release = threading.Event()
    original_reader = model_factory._read_local_media

    def blocking_reader(path: str, max_bytes: int = 0):
        entered.set()
        release.wait(timeout=2)
        return original_reader(path, max_bytes)

    monkeypatch.setattr(
        model_factory,
        "_read_local_media",
        blocking_reader,
    )
    user_msg = Msg(
        name="user",
        role="user",
        content=[
            _data_block("video/mp4", f"file://{video_path}"),
        ],
    )
    tool_msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolCallBlock(
                id="call_1",
                name="view_video",
                input="{}",
            ),
            ToolResultBlock(
                id="call_1",
                name="view_video",
                output=[
                    _data_block("video/mp4", f"file://{video_path}"),
                ],
                state=ToolResultState.SUCCESS,
            ),
        ],
    )
    preparation = asyncio.create_task(
        model_factory._prepare_media_sources(
            [user_msg, tool_msg],
            _CappingOpenAIFormatter,
            include_hint_videos=True,
        ),
    )
    await asyncio.wait_for(asyncio.to_thread(entered.wait), timeout=1)

    ticks = 0
    deadline = asyncio.get_running_loop().time() + 0.05
    while asyncio.get_running_loop().time() < deadline:
        ticks += 1
        await asyncio.sleep(0)

    release.set()
    await preparation

    assert ticks > 0
    assert user_msg.content[0].source.data == "dmlkZW8="


@pytest.mark.asyncio
async def test_remote_media_preparation_does_not_block_event_loop(
    monkeypatch,
) -> None:
    """Remote downloads are awaited before in-memory wire formatting."""
    entered = asyncio.Event()
    release = asyncio.Event()

    async def delayed_download(_url: str, _max_bytes: int):
        entered.set()
        await release.wait()
        return model_factory._LocalMediaRead(True, 5, "aW1hZ2U=")

    monkeypatch.setattr(
        model_factory,
        "_download_remote_media",
        delayed_download,
    )
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    formatter = formatter_class()
    formatting = asyncio.create_task(
        formatter.format(
            [
                Msg(
                    name="user",
                    role="user",
                    content=[
                        _data_block(
                            "image/png",
                            "https://example.com/image.png",
                        ),
                    ],
                ),
            ],
        ),
    )
    await asyncio.wait_for(entered.wait(), timeout=1)

    ticks = 0
    deadline = asyncio.get_running_loop().time() + 0.05
    while asyncio.get_running_loop().time() < deadline:
        ticks += 1
        await asyncio.sleep(0)

    release.set()
    formatted = await formatting

    assert ticks > 0
    assert formatted[0]["content"][0]["source"]["data"] == "aW1hZ2U="


@pytest.mark.asyncio
async def test_concurrent_media_preparation_is_request_local(
    monkeypatch,
) -> None:
    """Concurrent formatter calls keep downloaded media isolated."""

    async def fake_download(url: str, _max_bytes: int):
        await asyncio.sleep(0)
        encoded = "Zmlyc3Q=" if "first" in url else "c2Vjb25k"
        return model_factory._LocalMediaRead(True, 6, encoded)

    monkeypatch.setattr(
        model_factory,
        "_download_remote_media",
        fake_download,
    )
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    formatter = formatter_class()

    async def format_url(url: str):
        return await formatter.format(
            [
                Msg(
                    name="user",
                    role="user",
                    content=[_data_block("image/png", url)],
                ),
            ],
        )

    first, second = await asyncio.gather(
        format_url("https://example.com/first.png"),
        format_url("https://example.com/second.png"),
    )

    assert first[0]["content"][0]["source"]["data"] == "Zmlyc3Q="
    assert second[0]["content"][0]["source"]["data"] == "c2Vjb25k"


@pytest.mark.asyncio
async def test_remote_media_preparation_propagates_cancellation(
    monkeypatch,
) -> None:
    """Cancelling a formatter call also cancels its remote download."""
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def pending_download(_url: str, _max_bytes: int):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(
        model_factory,
        "_download_remote_media",
        pending_download,
    )
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    formatter = formatter_class()
    formatting = asyncio.create_task(
        formatter.format(
            [
                Msg(
                    name="user",
                    role="user",
                    content=[
                        _data_block(
                            "image/png",
                            "https://example.com/pending.png",
                        ),
                    ],
                ),
            ],
        ),
    )
    await asyncio.wait_for(entered.wait(), timeout=1)

    formatting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await formatting
    await asyncio.wait_for(cancelled.wait(), timeout=1)


@pytest.mark.asyncio
async def test_remote_media_download_rejects_reported_oversize(
    monkeypatch,
) -> None:
    """Reject oversized remote media before consuming its response body."""
    body_read = False

    class TrackingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal body_read
            body_read = True
            yield b"oversized"

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"content-length": "10"},
            stream=TrackingStream(),
            request=request,
        ),
    )
    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        model_factory.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(
            transport=transport,
            **kwargs,
        ),
    )

    prepared = await model_factory._download_remote_media(
        "https://example.com/image.png",
        5,
    )

    assert prepared == model_factory._LocalMediaRead(True, 10, None)
    assert not body_read


@pytest.mark.asyncio
async def test_remote_media_download_caps_chunked_response(
    monkeypatch,
) -> None:
    """Stop a remote download when streamed bytes cross the limit."""

    class ChunkedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"123"
            yield b"456"

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            stream=ChunkedStream(),
            request=request,
        ),
    )
    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        model_factory.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(
            transport=transport,
            **kwargs,
        ),
    )

    prepared = await model_factory._download_remote_media(
        "https://example.com/image.png",
        5,
    )

    assert prepared.exists
    assert prepared.size > 5
    assert prepared.encoded is None


@pytest.mark.asyncio
async def test_remote_media_oversize_becomes_placeholder(
    monkeypatch,
) -> None:
    """Replace oversized remote media before downstream formatting."""

    async def oversized_download(_url: str, max_bytes: int):
        return model_factory._LocalMediaRead(
            True,
            max_bytes + 1,
            None,
        )

    monkeypatch.setattr(
        model_factory,
        "_download_remote_media",
        oversized_download,
    )
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    formatter = formatter_class(max_bytes=5)

    formatted = await formatter.format(
        [
            Msg(
                name="user",
                role="user",
                content=[
                    _data_block(
                        "image/png",
                        "https://example.com/image.png",
                    ),
                ],
            ),
        ],
    )

    assert "remote media is 6 bytes" in formatted[0]["content"][0]["text"]


@pytest.mark.asyncio
async def test_formatter_base_call_does_not_block_event_loop() -> None:
    """Base formatter runs on the event loop after media preparation."""
    observed_loop = None

    class BlockingFormatter(OpenAIChatFormatter):
        """Formatter that records the loop used for wire formatting."""

        async def format(self, _msgs):
            nonlocal observed_loop
            observed_loop = asyncio.get_running_loop()
            return [{"role": "user", "content": "formatted"}]

    formatter_class = model_factory._create_file_block_support_formatter(
        BlockingFormatter,
    )
    formatter = formatter_class()
    loop = asyncio.get_running_loop()
    formatted = await formatter.format(
        [Msg(name="user", role="user", content=[TextBlock(text="hello")])],
    )
    assert observed_loop is loop
    assert formatted == [{"role": "user", "content": "formatted"}]


@pytest.mark.asyncio
async def test_openai_formatter_uses_prepared_local_video(
    tmp_path,
) -> None:
    """The formatter must consume local video data prepared off-thread."""
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"video")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class()
    msg = Msg(
        name="user",
        role="user",
        content=[
            _data_block("video/mp4", f"file://{video_path}"),
        ],
    )

    formatted = await formatter.format([msg])

    video_items = [
        item
        for message in formatted
        for item in message.get("content") or []
        if isinstance(item, dict) and item.get("type") == "video_url"
    ]
    assert len(video_items) == 1
    assert video_items[0]["video_url"]["url"].startswith(
        "data:video/mp4;base64,",
    )


@pytest.mark.asyncio
async def test_formatter_applies_custom_local_media_limit(
    tmp_path,
) -> None:
    """The async preparation stage honors formatter-specific media caps."""
    image_path = tmp_path / "large.png"
    image_path.write_bytes(b"image")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(max_bytes=4)
    msg = Msg(
        name="user",
        role="user",
        content=[
            _data_block("image/png", f"file://{image_path}"),
        ],
    )

    formatted = await formatter.format([msg])

    item = formatted[0]["content"][0]
    assert item["type"] == "text"
    assert "exceeds inline limit of 4 bytes" in item["text"]


@pytest.mark.asyncio
async def test_anthropic_hint_uses_prepared_local_video(
    tmp_path,
    monkeypatch,
) -> None:
    """Anthropic must preserve local videos nested in a HintBlock."""
    if AnthropicChatFormatter is None:
        pytest.skip("AnthropicChatFormatter not available")

    original_reader = model_factory._read_local_media
    worker_reads: list[str] = []

    def counted_reader(path: str, max_bytes: int = 0):
        worker_reads.append(path)
        return original_reader(path, max_bytes)

    monkeypatch.setattr(
        model_factory,
        "_read_local_media",
        counted_reader,
    )
    video_path = tmp_path / "hint-clip.mp4"
    video_path.write_bytes(b"video")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
    )
    formatter = formatter_class()
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            HintBlock(
                hint=[
                    _data_block("video/mp4", f"file://{video_path}"),
                ],
            ),
        ],
    )

    formatted = await formatter.format([msg])

    video_items = [
        item
        for message in formatted
        for item in message.get("content") or []
        if isinstance(item, dict) and item.get("type") == "video"
    ]
    assert len(video_items) == 1
    assert video_items[0]["source"]["type"] == "base64"
    assert video_items[0]["source"]["data"] == "dmlkZW8="
    assert len(worker_reads) == 1


@pytest.mark.asyncio
async def test_dashscope_hint_prepares_local_video_once(
    tmp_path,
    monkeypatch,
) -> None:
    """DashScope hint videos are prepared once before wire formatting."""

    original_reader = model_factory._read_local_media
    reads: list[str] = []

    def counted_reader(path: str, max_bytes: int = 0):
        reads.append(path)
        return original_reader(path, max_bytes)

    monkeypatch.setattr(
        model_factory,
        "_read_local_media",
        counted_reader,
    )
    video_path = tmp_path / "dashscope-hint-clip.mp4"
    video_path.write_bytes(b"video")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingDashScopeFormatter,
    )
    formatter = formatter_class()
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            HintBlock(
                hint=[
                    _data_block("video/mp4", f"file://{video_path}"),
                ],
            ),
        ],
    )

    formatted = await formatter.format([msg])

    video_item = formatted[0]["content"][0]
    assert video_item["type"] == "video_url"
    assert video_item["video_url"]["url"].startswith(
        "data:video/mp4;base64,",
    )
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_openai_hint_skips_local_video_preparation(
    tmp_path,
    monkeypatch,
) -> None:
    """OpenAI must not pre-read a HintBlock video it will discard."""

    def unexpected_reader(path: str):
        raise AssertionError(f"unexpected worker-thread read: {path}")

    monkeypatch.setattr(
        model_factory,
        "_read_local_media",
        unexpected_reader,
    )
    video_path = tmp_path / "openai-hint-clip.mp4"
    video_path.write_bytes(b"video")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class()
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            HintBlock(
                hint=[
                    _data_block("video/mp4", f"file://{video_path}"),
                ],
            ),
        ],
    )

    formatted = await formatter.format([msg])

    assert formatted == []


@pytest.mark.asyncio
async def test_openai_hint_prepares_supported_local_media(
    tmp_path,
    monkeypatch,
) -> None:
    """Supported OpenAI hint media is prepared exactly once."""
    original_reader = model_factory._read_local_media
    reads: list[str] = []

    def counted_reader(path: str, max_bytes: int = 0):
        reads.append(path)
        return original_reader(path, max_bytes)

    monkeypatch.setattr(
        model_factory,
        "_read_local_media",
        counted_reader,
    )
    image_path = tmp_path / "openai-hint.png"
    image_path.write_bytes(b"image")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class()
    msg = Msg(
        name="assistant",
        role="assistant",
        content=[
            HintBlock(
                hint=[
                    DataBlock(
                        source=URLSource(
                            url=image_path.as_uri(),
                            media_type="image/png",
                        ),
                    ),
                ],
            ),
        ],
    )

    formatted = await formatter.format([msg])

    image_item = formatted[0]["content"][0]
    assert image_item["type"] == "image_url"
    assert image_item["image_url"]["url"].startswith(
        "data:image/png;base64,",
    )
    assert len(reads) == 1


async def test_steered_image_obeys_the_same_limits_as_the_initial_image():
    raw = _png_bytes((600, 4000))
    block = _base64_data_block("image/png", raw)
    initial = Msg(name="user", role="user", content=[block])
    correction = Msg(
        name="assistant",
        role="assistant",
        content=[HintBlock(hint=[block])],
    )
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
    )
    formatter = formatter_class(max_image_side=1568)
    first = await formatter.format([initial])
    steered = await formatter.format([correction])

    images = [
        part["image_url"]["url"]
        for part in steered[0]["content"]
        if part["type"] == "image_url"
    ]
    assert images == [
        part["image_url"]["url"]
        for part in first[0]["content"]
        if part["type"] == "image_url"
    ]
    assert formatter._qwenpaw_last_wire_resizable_images == len(images) > 0
    for image in images:
        with Image.open(BytesIO(base64.b64decode(image.split(",")[1]))) as img:
            assert max(img.size) <= 1568
    assert base64.b64decode(correction.content[0].hint[0].source.data) == raw


@pytest.mark.asyncio
async def test_gemini_formatter_prepares_local_video_once(
    tmp_path,
    monkeypatch,
) -> None:
    """Gemini media is prepared before its in-memory formatter call."""
    if GeminiChatFormatter is None:
        pytest.skip("GeminiChatFormatter not available")

    original_reader = model_factory._read_local_media
    reads: list[str] = []

    def counted_reader(path: str, max_bytes: int = 0):
        reads.append(path)
        return original_reader(path, max_bytes)

    monkeypatch.setattr(
        model_factory,
        "_read_local_media",
        counted_reader,
    )
    video_path = tmp_path / "gemini-clip.mp4"
    video_path.write_bytes(b"video")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingGeminiFormatter,
    )
    formatter = formatter_class()
    msg = Msg(
        name="user",
        role="user",
        content=[
            _data_block("video/mp4", f"file://{video_path}"),
        ],
    )

    formatted = await formatter.format([msg])

    assert formatted[0]["parts"][0]["inline_data"]["data"] == "dmlkZW8="
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_openai_formatter_promotes_prepared_tool_video(
    tmp_path,
) -> None:
    """Tool-result video promotion must use prepared media data."""
    video_path = tmp_path / "tool-clip.mp4"
    video_path.write_bytes(b"video")
    msg = SimpleNamespace(
        content=[
            {
                "type": "tool_result",
                "id": "call_1",
                "name": "view_video",
                "output": [
                    {
                        "type": "video",
                        "source": {
                            "type": "url",
                            "url": f"file://{video_path}",
                            "media_type": "video/mp4",
                        },
                    },
                ],
            },
        ],
    )
    await model_factory._prepare_media_sources(
        [msg],
        _CappingOpenAIFormatter,
        include_hint_videos=True,
    )
    formatted = model_factory._promote_tool_result_videos(
        [msg],
        [
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "content": "tool output",
            },
        ],
    )

    video_items = [
        item
        for message in formatted
        for item in message.get("content") or []
        if isinstance(item, dict) and item.get("type") == "video_url"
    ]
    assert len(video_items) == 1
    assert video_items[0]["video_url"]["url"].startswith(
        "data:video/mp4;base64,",
    )


async def test_a_zero_total_budget_disables_the_budget_instead_of_tiling_nothing():
    """max_total_bytes=0 is "no cumulative budget", not "zero bytes".

    The formatter disables the budget with 0. Passing that 0 down made the
    tiling pass compare the first tile against a zero-byte budget, refuse the
    cut and fall back to one scaled copy, which is exactly the unreadable
    page the tiling exists to avoid.
    """
    formatter = _CappingOpenAIFormatter(
        max_image_side=1568,
        max_total_bytes=0,
    )
    raw = _png_bytes((600, 4000))
    msg = Msg(
        name="user",
        role="user",
        content=[_base64_data_block("image/png", raw)],
    )

    (
        normalized,
        _is_anthropic,
        _is_gemini,
        _is_response,
    ) = await model_factory._normalize_messages_for_formatter(
        [msg],
        _CappingOpenAIFormatter,
        formatter,
        supports_multimodal=True,
    )

    assert len(normalized[0].content) > 1
    assert formatter._qwenpaw_last_wire_resizable_images == len(
        normalized[0].content,
    )
    assert formatter._qwenpaw_last_wire_max_image_side <= 1568


async def test_a_tiled_request_stays_retryable_with_tighter_sides():
    """A refused tiled request must still be shrunk on the retry.

    The end-to-end behaviour behind #8629: when the provider refuses the
    image sizes, the recovery path tightens ``max_image_side`` and formats
    again. That only happens when the formatter recorded a resizable image;
    the tiling branch used to record none, so the retry never ran. This
    drives the same two formatting passes.
    """
    formatter = _CappingOpenAIFormatter(
        max_image_side=1568,
        max_total_bytes=0,
    )
    raw = _png_bytes((600, 4000))
    msg = Msg(
        name="user",
        role="user",
        content=[_base64_data_block("image/png", raw)],
    )

    (first, *_rest) = await model_factory._normalize_messages_for_formatter(
        [msg],
        _CappingOpenAIFormatter,
        formatter,
        supports_multimodal=True,
    )
    assert len(first[0].content) > 1
    assert formatter._qwenpaw_last_wire_resizable_images == len(
        first[0].content,
    )

    # What the recovery path does after a size refusal.
    formatter.max_image_side = 900
    (second, *_rest) = await model_factory._normalize_messages_for_formatter(
        [msg],
        _CappingOpenAIFormatter,
        formatter,
        supports_multimodal=True,
    )

    sides = []
    for block in second[0].content:
        data = base64.b64decode(block.source.data)
        with Image.open(BytesIO(data)) as image:
            sides.append(max(image.size))

    assert sides
    assert max(sides) <= 900


async def test_retry_after_dedup_uses_the_actual_wire_totals():
    """A retry budget must count deduplicated images, not normalizer output.

    Four identical 2048x2048 images fold into one on the Anthropic wire.
    Recording the pre-format totals made the retry budget look smaller than
    the refused request: lowering the side limit then turned the tall image
    into five tiles, so the retry carried more bytes and pixels than the
    request it replaced. Tiling is disabled for a retry and the final
    formatted payload must be smaller on both measures.
    """
    if AnthropicChatFormatter is None:
        pytest.skip("agentscope Anthropic formatter is unavailable")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
        "anthropic",
        "claude-opus-4-8",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=2048,
        max_total_bytes=0,
    )
    duplicate = _png_bytes((2048, 2048))
    tall = _png_bytes((1100, 4400))
    msg = Msg(
        name="user",
        role="user",
        content=[_base64_data_block("image/png", duplicate) for _ in range(4)]
        + [_base64_data_block("image/png", tall)],
    )

    first = await formatter.format([msg])
    first_bytes = formatter._qwenpaw_last_wire_total_image_bytes
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels
    assert first_bytes > 0
    assert first_pixels > 0
    assert model_factory._count_wire_media_blocks(first) == 2

    formatter.max_image_side = 1024
    formatter._qwenpaw_media_retry_total_bytes = first_bytes - 1
    formatter._qwenpaw_media_retry_total_pixels = first_pixels - 1

    second = await formatter.format([msg])

    assert model_factory._count_wire_media_blocks(second) == 2
    assert formatter._qwenpaw_last_wire_total_image_bytes < first_bytes
    assert formatter._qwenpaw_last_wire_total_image_pixels < first_pixels


async def test_identical_images_share_one_scaled_rendition():
    """Budget must be charged per original image, not per occurrence.

    Four identical 2048x2048 images and one tall image dedup to two wire
    images. If each occurrence consumes the remaining budget in order, the
    first copy shrinks to 256 while the later copies stay 1024, so their
    encodings differ and Anthropic no longer folds them. The same source
    must produce one rendition and one budget charge.
    """
    if AnthropicChatFormatter is None:
        pytest.skip("agentscope Anthropic formatter is unavailable")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
        "anthropic",
        "claude-opus-4-8",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=2048,
        max_total_bytes=0,
    )
    duplicate = _png_bytes((2048, 2048))
    tall = _png_bytes((1100, 4400))
    msg = Msg(
        name="user",
        role="user",
        content=[_base64_data_block("image/png", duplicate) for _ in range(4)]
        + [_base64_data_block("image/png", tall)],
    )

    await formatter.format([msg])
    first_bytes = formatter._qwenpaw_last_wire_total_image_bytes
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels

    formatter.max_image_side = 1024
    formatter._qwenpaw_media_retry_total_bytes = first_bytes - 1
    formatter._qwenpaw_media_retry_total_pixels = first_pixels - 1
    formatter._qwenpaw_media_retry_must_shrink = True

    second = await formatter.format([msg])

    assert model_factory._count_wire_media_blocks(second) == 2
    assert sorted(_wire_image_sizes(second)) == [
        (256, 1024),
        (1024, 1024),
    ]
    assert formatter._qwenpaw_last_wire_total_image_bytes < first_bytes
    assert formatter._qwenpaw_last_wire_total_image_pixels < first_pixels


@pytest.mark.parametrize(
    "base,provider,model",
    [
        (_CappingOpenAIFormatter, "openai", "gpt-5"),
        (_CappingAnthropicFormatter, "anthropic", "claude-opus-4-8"),
    ],
)
async def test_two_different_images_keep_both_after_retry(
    base,
    provider,
    model,
):
    """A second image must not make the whole request drop its media.

    The grid and the small icon are distinct sources, each with its own
    proportional share. Both can fit the retry budget; the final guard must
    not remove all media just because the pre-dedup total was larger. Run
    both providers because only Anthropic enables source-identity dedup.
    """
    if base is None:
        pytest.skip(f"agentscope {provider} formatter is unavailable")
    formatter_class = model_factory._create_file_block_support_formatter(
        base,
        provider,
        model,
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=2048,
        max_total_bytes=0,
    )
    msg = Msg(
        name="user",
        role="user",
        content=[
            _base64_data_block("image/png", _grid_png(period=16)),
            _base64_data_block("image/png", _png_bytes((64, 64))),
        ],
    )
    await formatter.format([msg])
    first_bytes = formatter._qwenpaw_last_wire_total_image_bytes
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels

    formatter.max_image_side = 512
    formatter._qwenpaw_media_retry_total_bytes = first_bytes - 1
    formatter._qwenpaw_media_retry_total_pixels = first_pixels - 1
    formatter._qwenpaw_media_retry_must_shrink = True

    second = await formatter.format([msg])

    assert model_factory._count_wire_media_blocks(second) == 2
    assert formatter._qwenpaw_last_wire_total_image_bytes < first_bytes
    assert formatter._qwenpaw_last_wire_total_image_pixels < first_pixels


async def test_a_second_image_can_borrow_released_budget():
    """A compressed large image must free room for a small one.

    Reviewer's Anthropic repro: A is 1024x1024, 7,637 B; B is a 512x512
    uncompressed RGBA PNG (about 1 MiB). At 512/1 MiB, B compresses to a few
    KiB and A fits in the freed space. Fixed per-image shares cannot borrow
    that space and used to delete both.
    """
    if _CappingAnthropicFormatter is None:
        pytest.skip("agentscope anthropic formatter is unavailable")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
        "anthropic",
        "claude-opus-4-8",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=1024,
        max_total_bytes=2 * 1024 * 1024,
    )
    msg = Msg(
        name="user",
        role="user",
        content=[
            _base64_data_block("image/png", _aliasing_png(134)),
            _base64_data_block(
                "image/png",
                _uncompressed_rgba_png(512),
            ),
        ],
    )
    await formatter.format([msg])
    first_bytes = formatter._qwenpaw_last_wire_total_image_bytes
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels

    formatter.max_image_side = 512
    formatter._qwenpaw_media_retry_total_bytes = 1024 * 1024 - 1
    # The retry must not grow the *pixels* it replaces; the reviewer's run
    # kept B at 512 px, so the whole-pixel cap is the refused total itself.
    formatter._qwenpaw_media_retry_total_pixels = first_pixels
    formatter._qwenpaw_media_retry_must_shrink = True

    second = await formatter.format([msg])

    assert model_factory._count_wire_media_blocks(second) == 2
    assert formatter._qwenpaw_last_wire_total_image_bytes < first_bytes
    assert formatter._qwenpaw_last_wire_total_image_pixels < first_pixels


@pytest.mark.parametrize("reverse", [False, True])
async def test_a_cumulative_budget_reshrinks_before_dropping_media(reverse):
    """A tight cumulative budget must not delete images before the retry.

    Reviewer repro: a 1024 grid and a 64 px icon, max_total_bytes=8192,
    tightened from 1024 to 512. At 512 the grid re-encodes larger; the
    formatter's cumulative budget used to delete it before the formatter-level
    re-shrink saw the payload. The retry must shrink the candidates first,
    in either input order, and keep both.
    """
    if _CappingAnthropicFormatter is None:
        pytest.skip("agentscope anthropic formatter is unavailable")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
        "anthropic",
        "claude-opus-4-8",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=1024,
        # Keep the first request comfortably under its cap on every zlib:
        # the fixture is ~7.7 KiB here, but compressed PNG bytes vary by
        # platform. The retry budget below is the 8 KiB under test.
        max_total_bytes=64 * 1024,
    )
    parts = [
        _base64_data_block("image/png", _dots_png(803)),
        _base64_data_block("image/png", _png_bytes((64, 64))),
    ]
    if reverse:
        parts.reverse()
    msg = Msg(name="user", role="user", content=parts)
    await formatter.format([msg])
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels

    formatter.max_image_side = 512
    formatter._qwenpaw_media_retry_total_bytes = 8192
    formatter._qwenpaw_media_retry_total_pixels = first_pixels
    formatter._qwenpaw_media_retry_must_shrink = True

    second = await formatter.format([msg])

    assert model_factory._count_wire_media_blocks(second) == 2
    assert formatter._qwenpaw_last_wire_total_image_bytes <= 8192
    assert formatter._qwenpaw_last_wire_total_image_pixels <= first_pixels


@pytest.mark.parametrize("reverse", [False, True])
async def test_a_retry_beyond_three_rounds_reaches_a_fitting_candidate(
    reverse,
):
    """A fixed three-round stop leaves a fit one side away.

    The cell blocks are ~7.3 KiB at 1024, ~8.9 KiB at 64, and ~3.1 KiB at
    32. With the 8,192 B budget and a 64 px icon, the first pass is under,
    but the retry only fits at 32. Stopping after three turns leaves the
    cumulative budget to drop an image that a fourth turn would save.
    """
    if _CappingAnthropicFormatter is None:
        pytest.skip("agentscope anthropic formatter is unavailable")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
        "anthropic",
        "claude-opus-4-8",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=1024,
        max_total_bytes=8192,
    )
    parts = [
        _base64_data_block("image/png", _cell_blocks_png(48)),
        _base64_data_block("image/png", _png_bytes((64, 64))),
    ]
    if reverse:
        parts.reverse()
    msg = Msg(name="user", role="user", content=parts)
    await formatter.format([msg])
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels

    formatter.max_image_side = 512
    formatter._qwenpaw_media_retry_total_bytes = 8192
    formatter._qwenpaw_media_retry_total_pixels = first_pixels
    formatter._qwenpaw_media_retry_must_shrink = True

    second = await formatter.format([msg])

    assert model_factory._count_wire_media_blocks(second) == 2
    assert formatter._qwenpaw_last_wire_total_image_bytes <= 8192
    assert formatter._qwenpaw_last_wire_total_image_pixels <= first_pixels


async def test_pdf_bytes_are_not_charged_to_the_image_retry_budget():
    """A PDF in the request must not shrink images against the image total.

    Reviewer repro: two distinct 1-bit masks plus a 16,734 B PDF, an 8 MiB
    cumulative budget, and 1,220 B of refused image bytes. The image retry
    fits at 512 px. Counting the PDF in that budget shrinks the masks until
    their marks vanish and dedup leaves one image.
    """
    if _CappingAnthropicFormatter is None:
        pytest.skip("agentscope anthropic formatter is unavailable")
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingAnthropicFormatter,
        "anthropic",
        "claude-opus-4-8",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=1024,
        max_total_bytes=8 * 1024 * 1024,
    )
    msg = Msg(
        name="user",
        role="user",
        content=[
            _base64_data_block("image/png", _mask_png((100, 100))),
            _base64_data_block("image/png", _mask_png((900, 900))),
            _base64_data_block("application/pdf", b"x" * 16734),
        ],
    )
    await formatter.format([msg])
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels

    formatter.max_image_side = 512
    formatter._qwenpaw_media_retry_total_bytes = 1220
    formatter._qwenpaw_media_retry_total_pixels = first_pixels
    formatter._qwenpaw_media_retry_must_shrink = True

    second = await formatter.format([msg])

    assert len(_wire_image_sizes(second)) == 2
    assert formatter._qwenpaw_last_wire_total_image_bytes <= 1220
    assert formatter._qwenpaw_last_wire_total_image_pixels <= first_pixels


async def test_pdfs_that_the_formatter_culls_do_not_drive_image_shrinking():
    """A non-image block destined for the cumulative cutoff must not shrink.

    Nine 999,354 B PDFs plus two distinct masks at the 8 MiB cumulative cap:
    the formatter drops the oldest PDF and keeps eight plus both images.
    Counting all nine PDFs in the shrink-stage cumulative check makes the
    loop run to side=1, erasing the marks and letting dedup merge the images.
    """
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        "openai",
        "gpt-5",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=1024,
        max_total_bytes=8 * 1024 * 1024,
    )
    msg = Msg(
        name="user",
        role="user",
        content=[
            _base64_data_block(
                "application/pdf",
                bytes([index]) * 999354,
            )
            for index in range(9)
        ]
        + [
            _base64_data_block("image/png", _mask_png((100, 100))),
            _base64_data_block("image/png", _mask_png((900, 900))),
        ],
    )
    await formatter.format([msg])
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels

    formatter.max_image_side = 512
    formatter._qwenpaw_media_retry_total_bytes = 1220
    formatter._qwenpaw_media_retry_total_pixels = first_pixels
    formatter._qwenpaw_media_retry_must_shrink = True

    second = await formatter.format([msg])

    images = _wire_image_bytes(second)
    assert len(images) == 2
    for raw in images:
        with Image.open(BytesIO(raw)) as image:
            assert image.convert("L").getextrema()[0] < 128
    documents = _wire_document_bytes(second)
    assert len(documents) == 8
    assert all(len(document) == 999354 for document in documents)
    assert _wire_image_sizes(second) == [(512, 512), (512, 512)]
    final_media_bytes = sum(len(document) for document in documents) + sum(
        len(raw) for raw in images
    )
    assert final_media_bytes <= 8 * 1024 * 1024
    assert formatter._qwenpaw_last_wire_total_image_bytes <= 1220
    assert formatter._qwenpaw_last_wire_total_image_pixels <= first_pixels


@pytest.mark.parametrize("reverse", [False, True])
async def test_initial_tiling_counts_non_image_media(reverse):
    """Initial tiling must reserve the PDFs that share the same request.

    No retry is active here, so ``max_total_bytes`` is the whole-media
    cumulative budget. A tall screenshot plus five 1,660,000 B PDFs fits as
    one 256x1024 image and five documents. If tiling ignores the PDFs it
    cuts five tiles, the cumulative budget culls the screenshot group or a
    PDF, and media is lost even though the fallback image fit.
    """
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        "openai",
        "gpt-5",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=1024,
        max_total_bytes=8 * 1024 * 1024,
    )
    parts = [
        _base64_data_block("image/png", _tall_text_png()),
    ] + [
        _base64_data_block(
            "application/pdf",
            bytes([index]) * 1660000,
        )
        for index in range(5)
    ]
    if reverse:
        parts.reverse()
    msg = Msg(name="user", role="user", content=parts)

    formatted = await formatter.format([msg])

    assert len(_wire_image_sizes(formatted)) == 1
    assert len(_wire_document_bytes(formatted)) == 5
    final_media_bytes = formatter._qwenpaw_last_wire_total_image_bytes + sum(
        len(document) for document in _wire_document_bytes(formatted)
    )
    assert final_media_bytes <= 8 * 1024 * 1024


async def test_a_retry_that_did_not_shrink_degrades_media():
    """A media rejection must not replay the identical wire payload.

    When no candidate is smaller, the retry totals equal the refused ones.
    The formatter must treat "must shrink" as strict and drop media rather
    than sending the same bytes again.
    """
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        "openai",
        "gpt-5",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=2048,
        max_total_bytes=0,
    )
    msg = Msg(
        name="user",
        role="user",
        content=[_base64_data_block("image/png", _png_bytes((64, 64)))],
    )
    await formatter.format([msg])
    first_bytes = formatter._qwenpaw_last_wire_total_image_bytes
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels

    formatter._qwenpaw_media_retry_total_bytes = first_bytes
    formatter._qwenpaw_media_retry_total_pixels = first_pixels
    formatter._qwenpaw_media_retry_must_shrink = True

    second = await formatter.format([msg])

    assert model_factory._count_wire_media_blocks(second) == 0
    assert formatter._qwenpaw_last_wire_total_image_bytes == 0
    assert formatter._qwenpaw_last_wire_total_image_pixels == 0


async def test_a_retry_budget_reaches_the_single_image_fallback():
    """An RGB PNG can grow when LANCZOS adds gray edge pixels.

    The first 1024x1024 grid is about 5.2 KB. Shrinking it to 512 px with a
    plain re-encode produced about 11 KB. The retry budget has to reach the
    single-image fallback so it keeps shrinking until the final payload fits.
    """
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        "openai",
        "gpt-5",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=2048,
        max_total_bytes=0,
    )
    msg = Msg(
        name="user",
        role="user",
        content=[_base64_data_block("image/png", _grid_png())],
    )

    first = await formatter.format([msg])
    first_bytes = formatter._qwenpaw_last_wire_total_image_bytes
    first_pixels = formatter._qwenpaw_last_wire_total_image_pixels
    assert first_bytes > 0
    assert model_factory._count_wire_media_blocks(first) == 1

    formatter.max_image_side = 512
    formatter._qwenpaw_media_retry_total_bytes = first_bytes - 1
    formatter._qwenpaw_media_retry_total_pixels = first_pixels - 1

    second = await formatter.format([msg])

    assert model_factory._count_wire_media_blocks(second) == 1
    assert formatter._qwenpaw_last_wire_total_image_bytes < first_bytes
    assert formatter._qwenpaw_last_wire_total_image_pixels < first_pixels


async def test_a_retry_budget_drops_media_when_no_candidate_fits():
    """The final wire is the last guard when every shrink candidate is over."""
    formatter_class = model_factory._create_file_block_support_formatter(
        _CappingOpenAIFormatter,
        "openai",
        "gpt-5",
        supports_multimodal=True,
    )
    formatter = formatter_class(
        max_image_side=2048,
        max_total_bytes=0,
    )
    msg = Msg(
        name="user",
        role="user",
        content=[_base64_data_block("image/png", _grid_png())],
    )
    await formatter.format([msg])

    formatter.max_image_side = 512
    formatter._qwenpaw_media_retry_total_bytes = 1
    formatter._qwenpaw_media_retry_total_pixels = 1

    second = await formatter.format([msg])

    assert model_factory._count_wire_media_blocks(second) == 0
    assert formatter._qwenpaw_last_wire_total_image_bytes == 0
    assert formatter._qwenpaw_last_wire_total_image_pixels == 0
