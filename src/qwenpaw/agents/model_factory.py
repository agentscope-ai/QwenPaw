# -*- coding: utf-8 -*-
"""Factory for creating chat and decision models.

This module creates configured provider models and chat formatters.

Example:
    >>> from qwenpaw.agents.model_factory import create_model_and_formatter
    >>> model, formatter = create_model_and_formatter()
"""

import asyncio
import base64
from collections import defaultdict, deque
from io import BytesIO
import hashlib
import logging
import os
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import List, Sequence, Tuple, Type, Any, Union, Optional
from urllib.parse import urlparse

import httpx
from PIL import Image, UnidentifiedImageError
from agentscope.formatter import (
    DashScopeChatFormatter,
    FormatterBase,
    OpenAIChatFormatter,
)
from agentscope.message import Base64Source, Msg, TextBlock
from agentscope.model import ChatModelBase

try:
    from agentscope.formatter import AnthropicChatFormatter
except ImportError:
    AnthropicChatFormatter = None

try:
    from agentscope.formatter import GeminiChatFormatter
except ImportError:
    GeminiChatFormatter = None

from agentscope.formatter import OpenAIResponseFormatter

from .utils.message_request_normalizer import (
    normalize_messages_for_model_request_async,
)
from .utils.image_freezing import MAX_SNAPSHOT_IMAGE_BYTES
from ..exceptions import ProviderError, ModelFormatterError
from ..providers import ProviderManager
from ..providers.capability_baseline import get_provider_max_image_side
from ..providers.provider import ModelInfo, agent_thinking_level
from ..providers.hub_managed import (
    PROVIDER_ID,
    HubModelUnavailableError,
    hub_mode,
    managed_provider,
    managed_slot,
)
from ..providers.model_selection import (
    global_default_model_slot,
    is_complete_model_slot,
    resolve_disabled_provider_fallback,
    resolve_model_slot_override,
    select_primary_model,
)
from ..providers.capping_formatter import (
    CappingFormatterMixin,
    MAX_IMAGE_SIDE,
    MAX_INLINE_MEDIA_BYTES,
    MAX_TOTAL_INLINE_MEDIA_BYTES,
    SEEN_MEDIA_KEYS as _FORMATTER_SEEN_MEDIA_KEYS,
    inline_media_size as _inline_media_size,
    media_dedup_key as _anthropic_media_dedup_key,
)
from ..providers.typesafe_provider import (
    TypeSafeEvaluationError,
    resolve_decision_model,
)
from ..utils.tool_call_extra import tool_call_extras_for_provider
from ..providers.retry_chat_model import (
    RetryChatModel,
    RetryConfig,
    RateLimitConfig,
)
from ..token_usage import TokenRecordingModelWrapper
from ..utils.io_utils import run_sync_io
from ..utils.image_resize import (
    get_max_image_pixels,
    resize_base64_image,
)
from ..utils.logging import sanitize_log_value
from ..utils.media_paths import (
    media_basename,
    file_url_to_path as _file_url_to_path,
    local_media_path as _local_media_path,
)

# Only SDK single-request consumers opt into construction-time ownership.
# Normal agent construction retains its existing provider lifecycle.
_model_creation_observer = ContextVar("model_creation_observer", default=None)


def _create_provider_model(provider, model_id, *, explicit=False):
    if explicit:
        provider.validate_chat_model_override(model_id)
    provider.validate_chat_model(model_id)
    observer = _model_creation_observer.get()
    if observer is not None:
        observer.before_create(provider)
    model = provider.get_chat_model_instance(model_id)
    if observer is not None:
        observer.capture(model)
    return model


# TODO(AgentScope compatibility): This is a temporary workaround for
# AgentScope releases that emit random promoted-media identifiers. Remove it
# once QwenPaw's minimum AgentScope version provides stable, request-unique
# identifiers; QwenPaw should then preserve the upstream identifiers.
_PROMOTED_TOOL_MEDIA_LABEL = re.compile(r"^-\s+([^\s]+)\s+\(")


def _stabilize_promoted_tool_result_media_identifiers(
    text: str,
    promoted: Sequence[Any],
) -> tuple[str, Sequence[Any]]:
    """Replace formatter-generated media labels with stable identifiers."""
    rewritten = list(promoted)
    for index, item in enumerate(rewritten[:-1]):
        if not isinstance(item, TextBlock):
            continue
        match = _PROMOTED_TOOL_MEDIA_LABEL.match(item.text)
        source = getattr(rewritten[index + 1], "source", None)
        if match is None or source is None:
            continue
        old = match.group(1)
        media_type = str(getattr(source, "media_type", "") or "")
        value = str(
            getattr(source, "url", None)
            or getattr(source, "data", None)
            or getattr(source, "path", None)
            or "",
        )
        digest = hashlib.sha256(
            f"{index}\0{media_type}\0{value}".encode("utf-8"),
        ).hexdigest()[:12]
        stable = f"qwenpaw-media-{digest}"
        text = text.replace(f"[{old}]", f"[{stable}]")
        rewritten[index] = TextBlock(text=item.text.replace(old, stable))
    return text, rewritten


logger = logging.getLogger(__name__)

_SUPPORTED_IMAGE_EXTENSIONS: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


@dataclass(frozen=True)
class _LocalMediaRead:
    """Result of reading one local media file in a worker thread."""

    exists: bool
    size: int
    encoded: str | None
    # False when only "larger than the limit" is known (bounded remote
    # download aborted mid-stream), so messages must not quote `size`.
    size_known: bool = True


# The per-request media dedup scope lives with the formatter media policy
# in ``providers.capping_formatter`` (imported above as
# ``_FORMATTER_SEEN_MEDIA_KEYS``) so the per-request inline-media budget
# can reset it between its measuring and enforcing passes.


def _read_local_media(
    path: str,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
) -> _LocalMediaRead:
    """Inspect and, when allowed, encode a local file synchronously."""
    try:
        size = os.path.getsize(path)
        if not os.path.isfile(path):
            return _LocalMediaRead(False, 0, None)
    except OSError:
        return _LocalMediaRead(False, 0, None)

    if 0 < max_bytes < size:
        return _LocalMediaRead(True, size, None)

    try:
        with open(path, "rb") as handle:
            encoded = base64.b64encode(handle.read()).decode("utf-8")
    except OSError:
        return _LocalMediaRead(False, 0, None)
    return _LocalMediaRead(True, size, encoded)


@dataclass(frozen=True)
class _MediaReference:
    """One mutable message-list slot containing a URL-backed media block."""

    items: list
    index: int
    block: Any
    source: Any
    kind: str


def _media_source_value(source: Any, key: str, default: Any = None) -> Any:
    """Read one media source field from a dict or Pydantic model."""
    if isinstance(source, dict):
        return source.get(key, default)
    return getattr(source, key, default)


# PDF attachments reach the formatters as ``DataBlock`` blocks whose
# ``media_type`` is ``application/pdf``.  They are not one of the
# ``_MEDIA_BLOCK_TYPES`` block types, but they carry media payload like
# images and audio, so the asynchronous preparation stage reads them
# too: a local PDF that stays a ``URLSource`` cannot be measured by the
# per-request inline-media budget, and the base formatter would read it
# from disk — blocking the event loop — while formatting.
_PDF_MEDIA_TYPE = "application/pdf"


def _media_kind(block: Any) -> str | None:
    """Return the logical media kind represented by a content block."""
    block_type = (
        block.get("type")
        if isinstance(block, dict)
        else getattr(block, "type", None)
    )
    if block_type in _MEDIA_BLOCK_TYPES:
        return block_type
    if block_type != "data":
        return None
    source = (
        block.get("source")
        if isinstance(block, dict)
        else getattr(block, "source", None)
    )
    media_type = str(_media_source_value(source, "media_type", "") or "")
    if media_type == _PDF_MEDIA_TYPE:
        # A PDF attachment is media payload too: the asynchronous
        # preparation stage has to read it, otherwise it stays a
        # ``URLSource`` the per-request inline-media budget cannot
        # measure and the base formatter reads from disk inline.
        return "file"
    kind = media_type.split("/", 1)[0]
    return kind if kind in _MEDIA_BLOCK_TYPES else None


def _collect_media_references(
    items: list,
    references: list[_MediaReference],
    *,
    include_hint_videos: bool = False,
    inside_hint: bool = False,
) -> None:
    """Collect URL-backed media from messages and nested result blocks."""
    for index, block in enumerate(items):
        kind = _media_kind(block)
        source = (
            block.get("source")
            if isinstance(block, dict)
            else getattr(block, "source", None)
        )
        source_type = _media_source_value(source, "type")
        url = str(_media_source_value(source, "url", "") or "")
        if kind is None or source_type != "url" or not url:
            is_url_source = False
        else:
            is_url_source = (
                kind != "video" or not inside_hint or include_hint_videos
            )
        if is_url_source:
            assert kind is not None
            references.append(
                _MediaReference(items, index, block, source, kind),
            )

        block_type = (
            block.get("type")
            if isinstance(block, dict)
            else getattr(block, "type", None)
        )
        nested = None
        if block_type == "tool_result":
            nested = (
                block.get("output")
                if isinstance(block, dict)
                else getattr(block, "output", None)
            )
        elif block_type == "hint":
            nested = (
                block.get("hint")
                if isinstance(block, dict)
                else getattr(block, "hint", None)
            )
        if isinstance(nested, list):
            _collect_media_references(
                nested,
                references,
                include_hint_videos=include_hint_videos,
                inside_hint=block_type == "hint",
            )


def _remote_media_requires_download(
    kind: str,
    base_formatter_class: Type[FormatterBase],
) -> bool:
    """Whether the upstream formatter would synchronously download a URL."""
    if AnthropicChatFormatter is not None and issubclass(
        base_formatter_class,
        AnthropicChatFormatter,
    ):
        # A PDF attachment is not downloaded for Anthropic: the wrapper
        # narrows its input types to image and video, so the formatter
        # drops the block before it would download anything.
        return kind == "image"
    if GeminiChatFormatter is not None and issubclass(
        base_formatter_class,
        GeminiChatFormatter,
    ):
        return True
    if issubclass(base_formatter_class, DashScopeChatFormatter):
        return False
    # The OpenAI chat / Responses formatters inline a PDF attachment as a
    # data URL, so they download it while formatting as well.
    return kind in ("audio", "file") and issubclass(
        base_formatter_class,
        (OpenAIChatFormatter, OpenAIResponseFormatter),
    )


async def _download_remote_media(
    url: str,
    max_bytes: int,
) -> _LocalMediaRead:
    """Download bounded remote media without blocking the event loop.

    Failures resolve to a placeholder result instead of raising: a dead
    media URL in history is a content problem, not a model failure.
    Letting the error propagate would be misclassified by the model
    error policy (404 -> model_not_found) and burn the whole fallback
    chain on every turn, so this mirrors ``_read_local_media``, which
    degrades unreadable files the same way.
    """
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=30.0,
        ) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                content_length = response.headers.get("content-length")
                try:
                    reported_size = int(content_length or "")
                except ValueError:
                    reported_size = 0
                if 0 < max_bytes < reported_size:
                    return _LocalMediaRead(True, reported_size, None)

                content = bytearray()
                async for chunk in response.aiter_bytes(
                    chunk_size=64 * 1024,
                ):
                    if 0 < max_bytes:
                        remaining = max_bytes - len(content)
                        if len(chunk) > remaining:
                            return _LocalMediaRead(
                                True,
                                max_bytes + 1,
                                None,
                                size_known=False,
                            )
                    content.extend(chunk)
    except (httpx.HTTPError, OSError) as exc:
        logger.warning(
            "Remote media download failed for %s: %s",
            sanitize_log_value(url),
            exc,
        )
        return _LocalMediaRead(False, 0, None)

    data = bytes(content)
    encoded = await run_sync_io(_encode_media_bytes, data)
    return _LocalMediaRead(True, len(data), encoded)


def _encode_media_bytes(data: bytes) -> str:
    """Encode downloaded media away from the application event loop."""
    return base64.b64encode(data).decode("utf-8")


def _prepared_media_type(
    reference: _MediaReference,
    url: str,
    base_formatter_class: Type[FormatterBase],
) -> str:
    """Return the media type expected by the downstream formatter."""
    media_type = str(
        _media_source_value(reference.source, "media_type", "") or "",
    )
    if reference.kind != "audio" or issubclass(
        base_formatter_class,
        DashScopeChatFormatter,
    ):
        return media_type
    extension = urlparse(url).path.rsplit(".", 1)[-1].lower()
    if extension in ("mp3", "wav"):
        return f"audio/{extension}"
    return media_type


def _replace_media_reference(
    reference: _MediaReference,
    prepared: _LocalMediaRead,
    url: str,
    base_formatter_class: Type[FormatterBase],
    *,
    local: bool,
    max_bytes: int,
) -> None:
    """Commit prepared media data into a copied request message."""
    if not prepared.exists:
        detail = "file deleted from disk" if local else "download failed"
        reference.items[reference.index] = TextBlock(
            type="text",
            text=f"[{reference.kind.title()} unavailable - {detail}]",
        )
        return
    if 0 < max_bytes < prepared.size:
        source = "local file" if local else "remote media"
        if prepared.size_known:
            detail = (
                f"is {prepared.size} bytes, exceeds inline limit of "
                f"{max_bytes} bytes"
            )
        else:
            detail = f"exceeds inline limit of {max_bytes} bytes"
        reference.items[reference.index] = TextBlock(
            type="text",
            text=(
                f"[{reference.kind} omitted from model context: {source} "
                f"{detail}]"
            ),
        )
        return
    if prepared.encoded is None:
        return

    media_type = _prepared_media_type(
        reference,
        url,
        base_formatter_class,
    )
    if isinstance(reference.block, dict):
        reference.block["source"] = {
            "type": "base64",
            "data": prepared.encoded,
            "media_type": media_type,
        }
    else:
        reference.block.source = Base64Source(
            data=prepared.encoded,
            media_type=media_type,
        )


async def _prepare_media_sources(
    msgs: list,
    base_formatter_class: Type[FormatterBase],
    *,
    include_hint_videos: bool = False,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    resize_images_to_max_bytes: bool = False,
) -> None:
    """Prepare media so downstream formatting performs no blocking I/O."""
    references: list[_MediaReference] = []
    for msg in msgs:
        content = getattr(msg, "content", None)
        if isinstance(content, list):
            _collect_media_references(
                content,
                references,
                include_hint_videos=include_hint_videos,
            )

    pending: dict[tuple[str, str, int], asyncio.Task[_LocalMediaRead]] = {}
    prepared_keys: list[tuple[str, str, int] | None] = []
    for reference in references:
        url = str(_media_source_value(reference.source, "url", "") or "")
        local_path = _local_media_path(url)
        resize_image = (
            resize_images_to_max_bytes
            and reference.kind == "image"
            and max_bytes > 0
        )
        # Image inputs may be larger than their request-local preview. Keep
        # reads bounded, then let resizing enforce the inline limit.
        read_limit = (
            max(max_bytes, MAX_SNAPSHOT_IMAGE_BYTES)
            if resize_image
            else max_bytes
        )
        key: tuple[str, str, int] | None = None
        if local_path is not None:
            key = (
                "local",
                os.path.normcase(os.path.normpath(local_path)),
                read_limit,
            )
            if key not in pending:
                pending[key] = asyncio.create_task(
                    run_sync_io(
                        _read_local_media,
                        local_path,
                        read_limit,
                    ),
                )
            prepared_keys.append(key)
            continue

        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and (
            resize_image
            or _remote_media_requires_download(
                reference.kind,
                base_formatter_class,
            )
        ):
            key = ("remote", url, read_limit)
            if key not in pending:
                pending[key] = asyncio.create_task(
                    _download_remote_media(url, read_limit),
                )
            prepared_keys.append(key)
            continue
        prepared_keys.append(None)

    if pending:
        # Preparation tasks resolve failures to placeholder results, so
        # none should raise; return_exceptions keeps one unexpected
        # error from abandoning the sibling downloads mid-flight.
        await asyncio.gather(*pending.values(), return_exceptions=True)

    for reference, key in zip(references, prepared_keys):
        if key is None:
            continue
        url = str(_media_source_value(reference.source, "url", "") or "")
        prepared = _prepared_task_result(pending[key])
        if (
            resize_images_to_max_bytes
            and reference.kind == "image"
            and 0 < key[2] < prepared.size
        ):
            raise ValueError(
                f"Image exceeds the {key[2]}-byte preparation limit.",
            )
        _replace_media_reference(
            reference,
            prepared,
            url,
            base_formatter_class,
            local=key[0] == "local",
            max_bytes=key[2],
        )


def _resize_base64_images(
    items: list,
    max_pixels: int,
    max_bytes: int = 0,
) -> int:
    """Resize base64 images in a copied request message tree.

    Resize failures intentionally propagate so unsupported or corrupt
    images are never sent unchanged as an implicit fallback.
    """
    resized_count = 0
    for block in items:
        kind = _media_kind(block)
        source = (
            block.get("source")
            if isinstance(block, dict)
            else getattr(block, "source", None)
        )
        source_type = _media_source_value(source, "type")
        data = _media_source_value(source, "data", "")
        if kind == "image" and source_type == "base64" and data:
            resized_data, changed = resize_base64_image(
                str(data),
                max_pixels,
                max_bytes=max_bytes,
            )
            if changed:
                if isinstance(source, dict):
                    source["data"] = resized_data
                else:
                    source.data = resized_data
                resized_count += 1

        block_type = (
            block.get("type")
            if isinstance(block, dict)
            else getattr(block, "type", None)
        )
        nested = None
        if block_type == "tool_result":
            nested = (
                block.get("output")
                if isinstance(block, dict)
                else getattr(block, "output", None)
            )
        elif block_type == "hint":
            nested = (
                block.get("hint")
                if isinstance(block, dict)
                else getattr(block, "hint", None)
            )
        if isinstance(nested, list):
            resized_count += _resize_base64_images(
                nested,
                max_pixels,
                max_bytes,
            )
    return resized_count


async def _resize_request_images(msgs: list, max_bytes: int = 0) -> int:
    """Resize oversized images in request copies when explicitly enabled."""
    max_pixels = get_max_image_pixels()
    if max_pixels <= 0 and max_bytes <= 0:
        return 0
    return await run_sync_io(
        _resize_base64_images_in_messages,
        msgs,
        max_pixels,
        max_bytes,
    )


def _resize_base64_images_in_messages(
    msgs: list,
    max_pixels: int,
    max_bytes: int = 0,
) -> int:
    """Synchronously resize images across copied request messages."""
    resized_count = 0
    for msg in msgs:
        content = getattr(msg, "content", None)
        if isinstance(content, list):
            resized_count += _resize_base64_images(
                content,
                max_pixels,
                max_bytes,
            )
    return resized_count


def _prepared_task_result(
    task: "asyncio.Task[_LocalMediaRead]",
) -> _LocalMediaRead:
    """Return the task's media result, degrading failures to missing."""
    if task.cancelled() or task.exception() is not None:
        return _LocalMediaRead(False, 0, None)
    return task.result()


async def _normalize_messages_for_formatter(
    msgs: list,
    base_formatter_class: Type[FormatterBase],
    formatter_instance: FormatterBase | None = None,
    *,
    supports_multimodal: bool = True,
) -> tuple[list, bool, bool, bool]:
    """Return normalized messages and formatter-family flags.

    The returned booleans are
    ``(is_anthropic_formatter, is_gemini_formatter,
    is_response_formatter)``.
    All formatters receive a copied, normalized message list so
    request-time repair does not mutate stored history.
    """
    is_anthropic_formatter = AnthropicChatFormatter is not None and (
        issubclass(base_formatter_class, AnthropicChatFormatter)
    )
    is_gemini_formatter = GeminiChatFormatter is not None and (
        issubclass(base_formatter_class, GeminiChatFormatter)
    )
    is_response_formatter = issubclass(
        base_formatter_class,
        OpenAIResponseFormatter,
    )
    if getattr(formatter_instance, "_qwenpaw_force_strip_media", False):
        supports_multimodal = False
    strip_audio = bool(
        getattr(formatter_instance, "_qwenpaw_force_strip_audio", False),
    )
    strip_video = bool(
        getattr(formatter_instance, "_qwenpaw_force_strip_video", False),
    )

    if is_anthropic_formatter:
        target_family = "anthropic"
    elif is_gemini_formatter:
        target_family = "gemini"
    else:
        target_family = "openai"

    # The formatter owns the media limits for this model. Passing them down
    # keeps the downscale pass from shrinking to a different budget than the
    # one the formatter enforces a moment later.
    max_bytes = int(
        getattr(formatter_instance, "max_bytes", MAX_INLINE_MEDIA_BYTES),
    )
    max_image_side = int(
        getattr(formatter_instance, "max_image_side", MAX_IMAGE_SIDE),
    )
    # A tall screenshot is only cut into tiles when the whole group fits the
    # per-request media budget. Without passing it here the tiling pass would
    # produce tiles the formatter then drops from the front, sending the
    # second half of the page and losing the first.
    configured_total = int(
        getattr(
            formatter_instance,
            "max_total_bytes",
            MAX_TOTAL_INLINE_MEDIA_BYTES,
        ),
    )
    # The formatter disables the budget with 0 and checks ``<= 0`` itself.
    # Passing that 0 down made the tiling pass read it as a literal zero-byte
    # budget — the first tile never fit, tiling was refused, and the image
    # fell back to one scaled copy, losing the readability it was cut for.
    cumulative_total_bytes = configured_total if configured_total > 0 else None
    max_total_bytes = cumulative_total_bytes
    # After a refusal the recovery path tightens the formatter's limits. The
    # retry must carry less media than the refused request. Its totals are
    # measured after dedup in ``format()``, and tiling is disabled while a
    # retry budget is active: a smaller side can split one image into a
    # larger group, while a single-image downscale reduces the measured
    # quantities.
    retry_total_bytes = getattr(
        formatter_instance,
        "_qwenpaw_media_retry_total_bytes",
        0,
    )
    if (
        isinstance(retry_total_bytes, int)
        and not isinstance(retry_total_bytes, bool)
        and retry_total_bytes > 0
    ):
        max_total_bytes = (
            retry_total_bytes
            if max_total_bytes is None
            else min(max_total_bytes, retry_total_bytes)
        )
    retry_total_pixels = getattr(
        formatter_instance,
        "_qwenpaw_media_retry_total_pixels",
        0,
    )
    if not (
        isinstance(retry_total_pixels, int)
        and not isinstance(retry_total_pixels, bool)
        and retry_total_pixels > 0
    ):
        retry_total_pixels = None
    retry_budget = (
        isinstance(retry_total_bytes, int)
        and not isinstance(retry_total_bytes, bool)
        and retry_total_bytes > 0
    ) or retry_total_pixels is not None
    observed_sides: list[int] = []
    normalized_msgs = await normalize_messages_for_model_request_async(
        msgs,
        supports_multimodal=supports_multimodal,
        target_family=target_family,
        strip_audio=strip_audio,
        strip_video=strip_video,
        max_bytes=max_bytes,
        max_side=max_image_side,
        max_total_bytes=max_total_bytes,
        max_total_pixels=retry_total_pixels,
        cumulative_total_bytes=cumulative_total_bytes,
        retry_budget=retry_budget,
        dedup_media=is_anthropic_formatter,
        observed_sides=observed_sides,
    )
    # Remember the largest image this request actually carried. A rejection
    # then shrinks below that dimension instead of halving a configured limit
    # the image never approached, which used to resend identical bytes. The
    # count is separate: zero means no image could be re-encoded at all (an
    # HTTPS ``image_url`` is forwarded as-is), so tightening cannot change
    # the payload and the retry must not be spent on it.
    try:
        # pylint: disable=protected-access
        formatter_instance._qwenpaw_last_wire_max_image_side = (
            max(observed_sides) if observed_sides else 0
        )
        formatter_instance._qwenpaw_last_wire_resizable_images = len(
            observed_sides,
        )
    except (AttributeError, TypeError):
        pass

    return (
        normalized_msgs,
        is_anthropic_formatter,
        is_gemini_formatter,
        is_response_formatter,
    )


# The media dedup key itself lives with the formatter media policy in
# ``providers.capping_formatter`` (imported above as
# ``_anthropic_media_dedup_key``) so the per-request inline-media budget
# and the dedup scope agree on which occurrences carry the same payload.


def _carries_media_payload(formatted: Any) -> bool:
    """Whether a formatted Anthropic block carries a media payload.

    A block that carries media reached the wire; a text placeholder did
    not.  Only media that reached the wire may suppress a later copy of
    the same source.
    """
    return isinstance(formatted, dict) and isinstance(
        formatted.get("source"),
        dict,
    )


def _qwenpaw_cap_media(
    formatter: Any,
    source: Any,
    kind: str,
) -> dict[str, Any] | None:
    """Apply the formatter's media caps to *source*, if it has any.

    The capping formatters expose ``_cap_media``; formatters without it
    (a plain agentscope formatter) have no caps to apply.
    """
    cap = getattr(formatter, "_cap_media", None)
    if cap is None:
        return None
    return cap(source, kind)


_WIRE_MEDIA_BLOCK_TYPES = frozenset(
    {
        "audio",
        "image",
        "image_url",
        "input_audio",
        "input_image",
        "input_video",
        "video",
        "video_url",
    },
)
_WIRE_MEDIA_CONTAINER_KEYS = frozenset({"file_data", "inline_data"})
_WIRE_AUDIO_BLOCK_TYPES = frozenset({"audio", "input_audio"})


def _split_data_url(url: str) -> tuple[str, str]:
    """Return ``(media_type, payload)`` from a ``data:`` URL, else empties."""
    if not url.startswith("data:"):
        return "", ""
    header, _, payload = url.partition(",")
    return header[len("data:") :].split(";", 1)[0], payload


def _wire_media_label(block: dict, index: int) -> str | None:
    """Describe one wire media block so a rejection can name it.

    Providers spell the same payload three ways (Anthropic ``source``,
    OpenAI ``image_url``, Gemini ``inline_data``/``file_data``), so the
    label looks in all of them and reports what it can see: position,
    media type and decoded size. Nothing here decodes the image.
    """
    media_type = ""
    payload = ""

    source = block.get("source")
    if isinstance(source, dict):
        media_type = str(source.get("media_type") or "")
        payload = str(source.get("data") or "")

    if not media_type:
        inline = block.get("inline_data") or block.get("file_data")
        if isinstance(inline, dict):
            media_type = str(inline.get("mime_type") or "")
            payload = str(inline.get("data") or "")

    if not media_type:
        image_url = block.get("image_url")
        if isinstance(image_url, str):
            media_type, payload = _split_data_url(image_url)
        elif isinstance(image_url, dict):
            media_type, payload = _split_data_url(
                str(image_url.get("url") or ""),
            )

    if not media_type:
        media_type = str(
            block.get("mime_type") or block.get("media_type") or "",
        )
    if not media_type:
        return None

    size = len(payload) * 3 // 4 if payload else 0
    return f"#{index} {media_type} {size / 1048576:.1f} MiB"


def _describe_wire_media_blocks(value: Any) -> list[str]:
    """Label each media block in wire order so a rejection can name it.

    Keeps the same traversal and container rules as
    :func:`_count_wire_media_blocks`, so the labels and the count always
    refer to the same blocks.
    """
    collected: list[dict] = []

    def _walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                _walk(item)
            return
        if not isinstance(node, dict):
            return
        if node.get("type") in _WIRE_MEDIA_BLOCK_TYPES:
            collected.append(node)
            return
        if any(key in node for key in _WIRE_MEDIA_CONTAINER_KEYS):
            collected.append(node)
            return
        for item in node.values():
            _walk(item)

    _walk(value)

    labels: list[str] = []
    for block in collected:
        # Every block gets a label, even when its form carries no MIME type
        # or size (an HTTPS ``image_url``, for instance). The omission notice
        # counts removed blocks from this list, and a skipped label made two
        # removed blocks — one labelled, one not — read as a single omission.
        labels.append(
            _wire_media_label(block, len(labels) + 1)
            or f"#{len(labels) + 1} unknown",
        )
    return labels


def _max_wire_image_bytes(value: Any) -> int:
    """Largest encoded image payload on the wire, in bytes.

    A tightened limit only changes the request when it actually re-encodes
    the image. Dropping a 2 MiB budget to 1 MiB cannot change a 120-byte
    PNG, so the retry would resend the same payload and be refused again.
    The recovery compares the new budget against this number instead of
    against the previous limit.
    """
    largest = 0

    def _payload(block: dict) -> tuple[str, str]:
        media_type = ""
        payload = ""
        source = block.get("source")
        if isinstance(source, dict):
            media_type = str(source.get("media_type") or "")
            payload = str(source.get("data") or "")
        if not media_type:
            inline = block.get("inline_data") or block.get("file_data")
            if isinstance(inline, dict):
                media_type = str(inline.get("mime_type") or "")
                payload = str(inline.get("data") or "")
        if not media_type:
            image_url = block.get("image_url")
            if isinstance(image_url, str):
                media_type, payload = _split_data_url(image_url)
            elif isinstance(image_url, dict):
                media_type, payload = _split_data_url(
                    str(image_url.get("url") or ""),
                )
        return media_type, payload

    def _walk(node: Any) -> None:
        nonlocal largest
        if isinstance(node, list):
            for item in node:
                _walk(item)
            return
        if not isinstance(node, dict):
            return
        if node.get("type") in _WIRE_MEDIA_BLOCK_TYPES:
            media_type, payload = _payload(node)
            if media_type.startswith("image/") and payload:
                largest = max(largest, len(payload) * 3 // 4)
            return
        if any(key in node for key in _WIRE_MEDIA_CONTAINER_KEYS):
            media_type, payload = _payload(node)
            if media_type.startswith("image/") and payload:
                largest = max(largest, len(payload) * 3 // 4)
        for item in node.values():
            _walk(item)

    _walk(value)
    return largest


def _wire_image_payload(block: dict) -> tuple[str, str]:
    """Return ``(media_type, payload)`` for one formatted media block."""
    media_type = ""
    payload = ""
    source = block.get("source")
    if isinstance(source, dict):
        media_type = str(source.get("media_type") or "")
        payload = str(source.get("data") or "")
    if not media_type:
        inline = block.get("inline_data") or block.get("file_data")
        if isinstance(inline, dict):
            media_type = str(inline.get("mime_type") or "")
            payload = str(inline.get("data") or "")
    if not media_type:
        image_url = block.get("image_url")
        if isinstance(image_url, str):
            media_type, payload = _split_data_url(image_url)
        elif isinstance(image_url, dict):
            media_type, payload = _split_data_url(
                str(image_url.get("url") or ""),
            )
    return media_type, payload


def _wire_image_totals(value: Any) -> tuple[int, int]:
    """Return ``(bytes, pixels)`` of the images actually on the wire.

    Runs on the final formatted payload, after dedup and the per-request
    media budget have removed blocks. Recording the pre-format totals made a
    retry budget look smaller than the request the provider refused: four
    identical images collapse to one, but their pre-dedup bytes still
    counted against the retry.
    """
    total_bytes = 0
    total_pixels = 0

    def _add(block: dict) -> None:
        nonlocal total_bytes, total_pixels
        media_type, payload = _wire_image_payload(block)
        if not media_type.startswith("image/") or not payload:
            return
        try:
            raw = base64.b64decode(payload, validate=True)
        except (ValueError, TypeError):
            return
        total_bytes += len(raw)
        try:
            with Image.open(BytesIO(raw)) as image:
                total_pixels += image.width * image.height
        except (
            Image.DecompressionBombError,
            OSError,
            UnidentifiedImageError,
            ValueError,
        ):
            pass

    def _walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                _walk(item)
            return
        if not isinstance(node, dict):
            return
        if node.get("type") in _WIRE_MEDIA_BLOCK_TYPES:
            _add(node)
            return
        if any(key in node for key in _WIRE_MEDIA_CONTAINER_KEYS):
            _add(node)
            return
        for item in node.values():
            _walk(item)

    _walk(value)
    return total_bytes, total_pixels


def _count_wire_media_blocks(value: Any) -> int:
    """Count provider-formatted media blocks in a nested payload."""
    if isinstance(value, list):
        return sum(_count_wire_media_blocks(item) for item in value)
    if not isinstance(value, dict):
        return 0

    if value.get("type") in _WIRE_MEDIA_BLOCK_TYPES:
        return 1
    if any(key in value for key in _WIRE_MEDIA_CONTAINER_KEYS):
        return 1
    return sum(_count_wire_media_blocks(item) for item in value.values())


def _count_wire_audio_blocks(value: Any) -> int:
    """Count provider-formatted audio blocks in a nested payload."""
    if isinstance(value, list):
        return sum(_count_wire_audio_blocks(item) for item in value)
    if not isinstance(value, dict):
        return 0

    if value.get("type") in _WIRE_AUDIO_BLOCK_TYPES:
        return 1
    media_type = value.get("mime_type") or value.get("media_type")
    if isinstance(media_type, str) and media_type.startswith("audio/"):
        return 1
    return sum(_count_wire_audio_blocks(item) for item in value.values())


def _count_wire_video_blocks(value: Any) -> int:
    """Count video parts actually emitted by any supported formatter."""
    if isinstance(value, list):
        return sum(_count_wire_video_blocks(item) for item in value)
    if not isinstance(value, dict):
        return 0

    if value.get("type") in ("video", "video_url", "input_video"):
        return 1
    media_type = value.get("mime_type") or value.get("media_type")
    if isinstance(media_type, str) and media_type.startswith("video/"):
        return 1
    return sum(_count_wire_video_blocks(item) for item in value.values())


# Marker carried by a video block that the formatter wrapper accounts
# against the per-request media budget.  The block keeps its media type,
# so the formatter still recognises it as video, while the marker lets
# the wrapper find the substitution entry again after formatting.
_VIDEO_SUBSTITUTION_PREFIX = "__QWENPAW_VID_"


def _video_substitution_marker(block: Any) -> str | None:
    """Return the substitution marker carried by *block*, if any."""
    name = getattr(block, "name", None)
    if isinstance(name, str) and name.startswith(
        _VIDEO_SUBSTITUTION_PREFIX,
    ):
        return name
    return None


def _video_oversize_placeholder(
    size: int,
    *,
    response_api: bool = False,
    max_inline_media_bytes: int = MAX_INLINE_MEDIA_BYTES,
) -> dict:
    """Text placeholder substituted for a video that exceeds
    the inline cap.

    Mirrors the wording used by ``capping_formatter``'s
    ``CappingFormatterMixin._placeholder_text`` so
    oversized-video messages are consistent across every
    provider path.  Tool-result videos inline through these
    helpers bypass the capping formatters (which only see
    ``_format_*_source``), so the cap is enforced here
    instead.

    When *response_api* is True the block uses
    ``input_text`` instead of ``text``, matching the
    Responses API content-type convention.
    """
    txt_type = "input_text" if response_api else "text"
    return {
        "type": txt_type,
        "text": (
            "[video omitted from model context: "
            f"local file is {size} bytes, exceeds "
            f"inline limit of {max_inline_media_bytes}"
            " bytes]"
        ),
    }


def _format_anthropic_video_data_block(
    block: Any,
    *,
    max_inline_media_bytes: int = MAX_INLINE_MEDIA_BYTES,
) -> dict | None:
    """Format a 2.0 ``DataBlock`` of video media for Anthropic-compatible APIs.

    agentscope's stock Anthropic formatter drops every non-image
    ``DataBlock``; this helper keeps video support so third-party
    Anthropic-compatible providers that DO accept video keep working.

    Returns the wire dict, or ``None`` if the source is unusable
    (missing file, unsupported extension, exotic scheme).
    """
    # pylint: disable=too-many-branches,too-many-return-statements
    source = getattr(block, "source", None)
    if source is None:
        return None

    media_type = getattr(source, "media_type", None) or ""

    # Base64Source — pass data straight through (after the size cap).
    data_attr = getattr(source, "data", None)
    if data_attr is not None:
        # Measure through the shared ``inline_media_size`` helper so the
        # base64 padding is excluded here exactly like the capping
        # formatters size every inline payload: a video that is exactly
        # at the cap is not rejected for the padding characters of its
        # encoding (#8034 review).
        size = _inline_media_size(source) or 0
        if 0 < max_inline_media_bytes < size:
            return _video_oversize_placeholder(
                size,
                max_inline_media_bytes=max_inline_media_bytes,
            )
        return {
            "type": "video",
            "source": {
                "type": "base64",
                "media_type": media_type,
                "data": data_attr,
            },
        }

    url_str = str(getattr(source, "url", "") or "")
    if not url_str:
        return None

    raw_url = _file_url_to_path(url_str)
    local_path = _local_media_path(url_str)
    if local_path is not None:
        logger.warning(
            "Local video reached Anthropic formatter without preparation: "
            "%s",
            local_path,
        )
        return None

    parsed_url = urlparse(raw_url)
    if parsed_url.scheme in ("http", "https"):
        return {
            "type": "video",
            "source": {"type": "url", "url": url_str},
        }

    return None


# pylint: disable=too-many-branches
def _format_openai_video_block(
    video_block: dict,
    response_api: bool = False,
    max_inline_media_bytes: int = MAX_INLINE_MEDIA_BYTES,
) -> dict:
    """Format a video block for OpenAI-compatible API.

    Local files are converted to base64 data URLs; web URLs are
    passed through directly.

    When ``response_api`` is True the output uses the
    ``input_video`` content type adopted by Volcengine Ark
    and other providers that extend the OpenAI Responses API
    with native video support.  Official OpenAI and DashScope
    Responses APIs do **not** support video; callers should
    fall back gracefully (the react-agent already retries
    without media on 400 errors).

    Args:
        video_block: The video block to format.
        response_api: When True, emit the Responses API
            ``input_video`` shape instead of the Chat
            Completions ``video_url`` shape.

    Returns:
        Wire-format dict for the provider.

    Raises:
        ModelFormatterError:
            If the source type or video format is not supported.
    """
    source = video_block["source"]
    if source["type"] == "base64":
        media_type = source["media_type"]
        # Measure through the shared ``inline_media_size`` helper so the
        # base64 padding is excluded here exactly like the capping
        # formatters size every inline payload: a video that is exactly
        # at the cap is not rejected for the padding characters of its
        # encoding (#8034 review).
        size = (
            _inline_media_size(
                Base64Source(
                    type="base64",
                    media_type=media_type,
                    data=source.get("data") or "",
                ),
            )
            or 0
        )
        if 0 < max_inline_media_bytes < size:
            return _video_oversize_placeholder(
                size,
                response_api=response_api,
                max_inline_media_bytes=max_inline_media_bytes,
            )
        url = f"data:{media_type};base64,{source['data']}"
    elif source["type"] == "url":
        raw_url = _file_url_to_path(source["url"])
        local_path = _local_media_path(source["url"])
        parsed = urlparse(raw_url)
        if local_path is None and parsed.scheme not in ("", "file"):
            url = source["url"]
        else:
            raise ModelFormatterError(
                message=(
                    f"Local video was not prepared: {source['url']}. "
                    "It should be a readable local file or a web URL."
                ),
            )
    else:
        raise ModelFormatterError(
            message=f"Unsupported video source type: {source['type']}",
        )

    if response_api:
        return {"type": "input_video", "video_url": url}
    return {
        "type": "video_url",
        "video_url": {"url": url},
    }


def _replace_video_placeholders(
    messages: list[dict],
    video_subs: dict[str, dict],
    *,
    response_api: bool = False,
    max_inline_media_bytes: int = MAX_INLINE_MEDIA_BYTES,
) -> None:
    """Replace video placeholder text blocks with formatted
    video blocks in OpenAI-formatted messages.

    Only ``user``, ``tool``, and ``system`` messages are
    processed; ``assistant`` messages keep placeholders
    as-is because ``input_video`` / ``video_url`` blocks
    are not valid in assistant content for most providers.
    """
    _TEXT_TYPES = ("text", "input_text")
    _REPLACEABLE_ROLES = ("user", "tool", "system")
    for fmt_msg in messages:
        if fmt_msg.get("role") not in _REPLACEABLE_ROLES:
            continue
        content = fmt_msg.get("content")
        if not isinstance(content, list):
            continue
        new_content = []
        for item in content:
            if (
                isinstance(item, dict)
                and item.get("type") in _TEXT_TYPES
                and item.get("text") in video_subs
            ):
                new_content.append(
                    _format_openai_video_block(
                        video_subs[item["text"]],
                        response_api=response_api,
                        max_inline_media_bytes=max_inline_media_bytes,
                    ),
                )
            else:
                new_content.append(item)
        fmt_msg["content"] = new_content


def _media_source_key(block: dict) -> str | None:
    """Extract a normalised path/URL from a media block for deduplication.

    Returns ``None`` for base64 sources (nothing to compare) or if no
    usable source URL is present.
    """
    source = block.get("source", {})
    if source.get("type") == "base64":
        return None
    url = source.get("url", "")
    if not url:
        return None
    raw = _file_url_to_path(url)
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    return url


def _block_to_dict(block: Any) -> dict:
    """Coerce a Pydantic block or dict to a plain dict for formatting."""
    if isinstance(block, dict):
        return block
    if hasattr(block, "model_dump"):
        return block.model_dump()
    return dict(block) if hasattr(block, "__iter__") else {"type": "unknown"}


# Tools whose tool-result media is a *delivery* artefact, not model input.
# The channel renders the block and sends the file; the model only needs to
# know what was delivered, so the bytes are replaced with a reference.
_DELIVERY_ONLY_TOOL_RESULTS = frozenset({"send_file_to_user"})

_MEDIA_PREFIXES = ("image/", "video/", "audio/")


def _delivery_only_tool_results() -> frozenset[str]:
    """Delivery-only tools, extendable via env for custom tools."""
    extra = os.environ.get("QWENPAW_DELIVERY_ONLY_TOOL_RESULTS", "")
    return _DELIVERY_ONLY_TOOL_RESULTS | {
        name.strip() for name in extra.split(",") if name.strip()
    }


def _media_elision_disabled() -> bool:
    """Kill switch for the turn-scoped media rule."""
    return os.environ.get(
        "QWENPAW_DISABLE_MEDIA_ELISION",
        "",
    ).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _msg_role(msg: Any) -> str:
    role = (
        msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", "")
    )
    return str(role or "")


def _msg_content(msg: Any) -> Any:
    if isinstance(msg, dict):
        return msg.get("content")
    return getattr(msg, "content", None)


def _is_final_assistant_turn(msg: Any) -> bool:
    """True for an assistant message that closes a turn.

    A turn closes when the assistant answers with text and asks for no more
    tools.  Media that appears *before* such a message has already been
    consumed: the model turned the pixels into text, so replaying the bytes
    buys nothing.
    """
    if _msg_role(msg) != "assistant":
        return False
    content = _msg_content(msg)
    if not isinstance(content, list) or not content:
        return False
    has_text = False
    for block in content:
        btype = _block_to_dict(block).get("type")
        if btype in ("tool_use", "tool_call"):
            return False
        if (
            btype == "text"
            and str(
                _block_to_dict(block).get("text") or "",
            ).strip()
        ):
            has_text = True
    return has_text


def _media_slot(block: Any) -> tuple[str, str, int, str] | None:
    """Return ``(media_type, name, bytes, path)`` for a media block."""
    bd = _block_to_dict(block)
    source = bd.get("source")
    if not isinstance(source, dict):
        return None
    media_type = str(source.get("media_type") or "")
    if not media_type.startswith(_MEDIA_PREFIXES):
        return None
    name = str(bd.get("name") or "")
    if source.get("type") == "base64":
        size = len(str(source.get("data") or "")) * 3 // 4
        return media_type, name, size, ""
    url = str(source.get("url") or "")
    path = _file_url_to_path(url) if url else ""
    size = 0
    if path and os.path.isfile(path):
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
    return media_type, name, size, path


def _media_reference_text(
    media_type: str,
    name: str,
    size: int,
    path: str,
) -> str:
    """Text stand-in that keeps the media addressable but off the wire."""
    kind = media_type.split("/", 1)[0] or "media"
    label = name or os.path.basename(path) or kind
    megabytes = size / 1048576.0 if size else 0.0
    where = path or "(in-memory; no file path recorded)"
    hint = (
        f"call view_{kind} again if another look is needed"
        if path
        else "ask for it to be resent if another look is needed"
    )
    return (
        f"[{kind} not re-sent to the model: {label} ({media_type}, "
        f"{megabytes:.2f} MB) at {where} — {hint}]"
    )


def _media_reference_block(block: Any, slot: tuple[str, str, int, str]) -> Any:
    text = _media_reference_text(*slot)
    if isinstance(block, dict):
        return {"type": "text", "text": text}
    return TextBlock(type="text", text=text)


def _elide_consumed_media(msgs: list) -> int:
    """Replace media the model no longer needs with path references.

    Two rules, applied to the request copy only (stored history is untouched):

    * media from a delivery tool is never model input, regardless of age;
    * media that precedes the last completed assistant turn has already been
      consumed, so only the *current* turn's media stays inline.

    Deterministic for a given history, and the rule only moves forward, so it
    keeps prefix-cache churn to the turned-over boundary instead of rewriting
    the conversation every request.
    """
    if not msgs or _media_elision_disabled():
        return 0
    delivery_tools = _delivery_only_tool_results()

    last_final = -1
    for index, msg in enumerate(msgs):
        if _is_final_assistant_turn(msg):
            last_final = index
    last_index = len(msgs) - 1

    def _historical(index: int) -> bool:
        """A turn is history once it completed and something followed it."""
        if last_final < 0 or index > last_final:
            return False
        return index < last_index

    replaced = 0
    for msg_index, msg in enumerate(msgs):
        content = _msg_content(msg)
        if not isinstance(content, list):
            continue
        for block_index, block in enumerate(list(content)):
            bd = _block_to_dict(block)
            if bd.get("type") == "tool_result":
                tool_name = str(bd.get("name") or "")
                output = (
                    block.get("output")
                    if isinstance(block, dict)
                    else getattr(block, "output", None)
                )
                if not isinstance(output, list):
                    continue
                for item_index, item in enumerate(list(output)):
                    slot = _media_slot(item)
                    if slot is None:
                        continue
                    if tool_name in delivery_tools or _historical(msg_index):
                        output[item_index] = _media_reference_block(item, slot)
                        replaced += 1
                continue
            slot = _media_slot(block)
            if slot is None:
                continue
            # Only the current turn's media stays inline; once a turn has
            # completed and the conversation moved on, the pixels are already
            # consumed.
            if _historical(msg_index):
                content[block_index] = _media_reference_block(block, slot)
                replaced += 1
    return replaced


def _substitute_video_blocks(
    msgs: list,
    *,
    mark: bool = False,
) -> dict[str, dict]:
    """Replace video blocks in msgs with text placeholders.

    Returns a mapping from placeholder text to the original
    video block so they can be restored later.  Handles both
    dict blocks (1.x) and Pydantic DataBlock objects (2.0).

    With *mark* set, a Pydantic video block is not replaced but
    *marked*: its ``name`` becomes the placeholder text and the block
    itself stays in the message.  The formatter then still sees the
    video as a media block, so the per-request media budget can
    account for it at its own position in the wire order instead of
    having it slip in behind the budget's back.  The formatter renders
    a marked block as the placeholder text, and the placeholder is
    resolved to the real video wire dict afterwards, exactly as for a
    replaced block.

    Assistant messages are skipped because video blocks are
    not valid in assistant content for most providers.
    """
    video_subs: dict[str, dict] = {}
    for msg in msgs:
        if getattr(msg, "role", "") == "assistant":
            continue
        if not isinstance(msg.content, list):
            continue
        for i, blk in enumerate(msg.content):
            btype = (
                blk.get("type")
                if isinstance(blk, dict)
                else getattr(blk, "type", None)
            )
            is_video = False
            if btype == "video":
                is_video = True
            elif btype == "data":
                mt = (
                    getattr(
                        getattr(blk, "source", None),
                        "media_type",
                        "",
                    )
                    or ""
                )
                is_video = mt.startswith("video/")

            if is_video:
                ph = f"{_VIDEO_SUBSTITUTION_PREFIX}{id(blk)}__"
                video_subs[ph] = (
                    blk if isinstance(blk, dict) else blk.model_dump()
                )
                if mark and not isinstance(blk, dict):
                    # Keep the media block so the formatter's media hook
                    # can account the video against the media budget.
                    msg.content[i] = blk.model_copy(update={"name": ph})
                else:
                    msg.content[i] = TextBlock(type="text", text=ph)
    return video_subs


def _restore_video_blocks(
    msgs: list,
    video_subs: dict[str, dict],
) -> None:
    """Restore original video blocks in msgs after formatting."""
    for msg in msgs:
        if not isinstance(msg.content, list):
            continue
        for i, blk in enumerate(msg.content):
            btype = (
                blk.get("type")
                if isinstance(blk, dict)
                else getattr(blk, "type", None)
            )
            text = (
                blk.get("text")
                if isinstance(blk, dict)
                else getattr(blk, "text", None)
            )
            if btype == "text" and text in video_subs:
                msg.content[i] = video_subs[text]


def _promote_tool_result_videos(
    msgs: list,
    messages: list[dict],
    *,
    response_api: bool = False,
    max_inline_media_bytes: int = MAX_INLINE_MEDIA_BYTES,
) -> list[dict]:
    """Inject promoted video user messages after tool result messages.

    Mirrors the image promotion that agentscope's formatter does
    for ``promote_tool_result_images``, but for video blocks.
    Handles both dict and Pydantic block objects.
    """
    promotions: dict[str, tuple[str, list]] = {}
    for msg in msgs:
        for block in msg.content or []:
            bd = _block_to_dict(block)
            if bd.get("type") != "tool_result":
                continue
            output = bd.get("output")
            if not isinstance(output, list):
                continue
            videos = [
                (
                    (item if isinstance(item, dict) else _block_to_dict(item))
                    .get("source", {})
                    .get("url", ""),
                    item if isinstance(item, dict) else _block_to_dict(item),
                )
                for item in output
                if (
                    (
                        item
                        if isinstance(item, dict)
                        else _block_to_dict(item)
                    ).get("type")
                    in ("video", "data")
                    and (
                        (
                            item
                            if isinstance(item, dict)
                            else _block_to_dict(item)
                        )
                        .get("source", {})
                        .get("media_type", "")
                        .startswith("video/")
                        or (
                            item
                            if isinstance(item, dict)
                            else _block_to_dict(item)
                        ).get("type")
                        == "video"
                    )
                )
            ]
            if videos:
                bd_id = bd.get("id")
                if isinstance(bd_id, str):
                    promotions[bd_id] = (
                        bd.get("name", ""),
                        videos,
                    )

    if not promotions:
        return messages

    new_messages: list[dict] = []
    for fmt_msg in messages:
        new_messages.append(fmt_msg)
        # OpenAI chat format: tool results carry `tool_call_id`. Responses API:
        # only the `function_call_output` item is the tool result — the
        # assistant `function_call` item also has `call_id` but must NOT be
        # treated as a result (would duplicate the promoted video).
        if fmt_msg.get("type") == "function_call":
            continue
        tcid = fmt_msg.get("tool_call_id") or fmt_msg.get("call_id")
        if not isinstance(tcid, str) or tcid not in promotions:
            continue
        tool_name, videos = promotions[tcid]
        txt_type = "input_text" if response_api else "text"
        promoted: list[dict] = [
            {
                "type": txt_type,
                "text": "<system-info>The following are "
                "the video contents from the tool "
                f"result of '{tool_name}':",
            },
        ]
        for url, vid_block in videos:
            promoted.append(
                {
                    "type": txt_type,
                    "text": f"\n- The video from '{url}': ",
                },
            )
            promoted.append(
                _format_openai_video_block(
                    vid_block,
                    response_api=response_api,
                    max_inline_media_bytes=max_inline_media_bytes,
                ),
            )
        promoted.append(
            {
                "type": txt_type,
                "text": "</system-info>",
            },
        )
        new_messages.append(
            {"role": "user", "content": promoted},
        )
    return new_messages


def _reorder_tool_and_promoted_messages(
    messages: list[dict],
) -> list[dict]:
    """Move promoted user messages after all tool results in a sequence.

    When ``promote_tool_result_images`` is True the upstream formatter
    inserts a ``role=user`` message after each ``role=tool`` message to
    carry the promoted image.  The OpenAI / Anthropic APIs require all
    tool-result messages to appear contiguously after the assistant
    message.  This helper collects the interleaved user messages and
    appends them after the last tool message in each sequence.
    """
    result: list[dict] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            result.append(msg)
            i += 1
            tool_msgs: list[dict] = []
            promoted_msgs: list[dict] = []
            while i < len(messages) and messages[i].get("role") in (
                "tool",
                "user",
            ):
                if messages[i]["role"] == "tool":
                    tool_msgs.append(messages[i])
                else:
                    promoted_msgs.append(messages[i])
                i += 1
            result.extend(tool_msgs)
            result.extend(promoted_msgs)
        else:
            result.append(msg)
            i += 1
    return result


# Mapping of non-standard MIME subtypes to their correct forms.
_MIME_FIXES: dict[str, str] = {
    "image/jpg": "image/jpeg",
}


def _fix_image_mime_types(messages: list[dict]) -> None:
    """Fix non-standard MIME types in base64 data URLs in-place.

    agentscope derives MIME from the file extension literally
    (e.g. ``.jpg`` → ``image/jpg``), but ``image/jpg`` is not a
    valid IANA MIME type — the correct form is ``image/jpeg``.
    Some APIs (Bedrock via litellm) reject the non-standard form.

    Handles both Chat Completions format (``image_url`` is a dict
    with a ``url`` key) and Responses API format (``image_url`` is
    a plain string URL).
    """
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            raw = block.get("image_url")
            if raw is None:
                continue
            if isinstance(raw, dict):
                url = raw.get("url", "")
            elif isinstance(raw, str):
                url = raw
            else:
                continue
            for wrong, right in _MIME_FIXES.items():
                if url.startswith(f"data:{wrong};"):
                    fixed = url.replace(f"data:{wrong};", f"data:{right};", 1)
                    if isinstance(raw, dict):
                        raw["url"] = fixed
                    else:
                        block["image_url"] = fixed


_MEDIA_BLOCK_TYPES = ("image", "audio", "video")

# Block types that the base OpenAI / Gemini formatter processes into
# ``content_blocks`` or ``tool_calls``, guaranteeing the assistant
# message survives formatting.
_SURVIVOR_BLOCK_TYPES = frozenset({"text", "tool_use", "tool_call"})

# Block types that do not contribute content to an assistant wire message.
# Thinking and file blocks are skipped, while a hint becomes a separate user
# message. A source segment consisting entirely of these (plus any
# ``DataBlock`` with unsupported media) emits no assistant message. Used by
# ``_is_block_dropped_by_formatter`` to predict assistant-message survival.
#
# ``file`` is kept for completeness but is effectively dead code:
# ``_fixup_media_list`` converts file blocks to ``TextBlock`` before
# the prediction runs.
_ALWAYS_DROPPED_TYPES = frozenset({"thinking", "file", "hint"})


def _is_block_dropped_by_formatter(
    block: Any,
    formatter: "FormatterBase",
) -> bool:
    """Predict whether *block* is absent from assistant wire content.

    The base ``OpenAIChatFormatter.format()`` only adds a block to
    ``content_blocks`` (text, DataBlock with supported media) or
    ``tool_calls`` (ToolCallBlock). ThinkingBlock, unknown types, and
    unsupported DataBlock values are skipped. HintBlock is emitted as a
    separate user message, so it does not keep an assistant segment alive.

    This function returns ``True`` when a block is predicted to be
    absent from assistant content, enabling ``aligned_reasoning`` to predict
    message drops and stay in sync with the formatted output.  #5858
    """
    btype = (
        block.get("type")
        if isinstance(block, dict)
        else getattr(block, "type", None)
    )

    if btype in _SURVIVOR_BLOCK_TYPES:
        return False

    if btype in _ALWAYS_DROPPED_TYPES:
        return True

    if btype == "data":
        source = getattr(block, "source", None)
        media_type = (
            (getattr(source, "media_type", "") or "") if source else ""
        )
        supported = getattr(formatter, "supported_input_media_types", [])
        if not supported:
            return True
        from fnmatch import fnmatch

        return not any(fnmatch(media_type, pat) for pat in supported)

    # tool_result produces a separate ``role="tool"`` message but causes
    # a flush of current content — it does NOT contribute to assistant
    # ``content_blocks`` itself.  Treat it the same as a dropped block
    # for assistant-survival prediction (the assistant message is
    # preserved only if it has other survivor blocks).
    if btype == "tool_result":
        return True

    # Unknown block type — the base formatter logs a warning and skips.
    return True


def _effective_thinking_omit_ids(formatter: "FormatterBase") -> set[str]:
    """Share active reasoning omissions between wire relay and counting."""
    if getattr(formatter, "_qwenpaw_require_reasoning_content", False) or not (
        getattr(formatter, "relay_reasoning_content", True)
    ):
        return set()
    return {
        str(item)
        for item in getattr(formatter, "_qwenpaw_omit_thinking_ids", set())
    }


def _reasoning_by_assistant_segment(
    blocks: list[Any],
    formatter: "FormatterBase",
) -> list[str | None]:
    """Align thinking content with emitted assistant wire messages.

    OpenAI-family formatters flush the current assistant message before each
    tool result or hint. AgentScope can keep several reasoning/tool cycles in
    one assistant ``Msg``, so each resulting wire segment must receive only
    the thinking blocks that belong to that segment.
    """

    def _get(block: Any, key: str, default: Any = None) -> Any:
        if isinstance(block, dict):
            return block.get(key, default)
        return getattr(block, key, default)

    aligned: list[str | None] = []
    reasoning_parts: list[str] = []
    segment_survives = False
    omitted_ids = _effective_thinking_omit_ids(formatter)

    for block in blocks:
        block_type = _get(block, "type")
        if block_type == "thinking":
            block_id = _get(block, "id")
            if block_id is not None and str(block_id) in omitted_ids:
                continue
            thinking = _get(block, "thinking", "")
            if thinking:
                reasoning_parts.append(thinking)
            continue

        if block_type in ("tool_result", "hint"):
            if segment_survives:
                aligned.append("\n".join(reasoning_parts) or None)
            reasoning_parts = []
            segment_survives = False
            continue

        if not _is_block_dropped_by_formatter(block, formatter):
            segment_survives = True

    if segment_survives:
        aligned.append("\n".join(reasoning_parts) or None)

    return aligned


def _local_path_to_file_url(path: str) -> str:
    """Build an unescaped file URL compatible with upstream formatters."""
    normalized_path = path.replace("\\", "/")
    return f"file://{normalized_path}"


# pylint: disable=too-many-branches
def _fixup_media_list(items: list) -> None:
    """Normalize media blocks in a list in-place.

    - Normalizes local source URLs while preserving typed ``file://`` URIs.
    - Replaces media blocks whose local file no longer exists with
      a text placeholder so the downstream formatter won't throw.
    - Converts ``file`` blocks to text placeholders — neither the
      OpenAI nor the Anthropic top-level formatters accept them and
      the upstream OpenAI path silently drops the whole message when
      nothing else survives.
    - Handles both dict blocks (1.x) and Pydantic block objects (2.0).
    - Recurses into ``tool_result`` output lists.
    """
    for i, block in enumerate(items):
        btype = (
            block.get("type")
            if isinstance(block, dict)
            else getattr(block, "type", None)
        )

        if btype in _MEDIA_BLOCK_TYPES:
            # Dict block (1.x format)
            if isinstance(block, dict):
                source = block.get("source")
                if not (
                    isinstance(source, dict)
                    and source.get("type") == "url"
                    and isinstance(source.get("url"), str)
                ):
                    continue
                if source["url"].startswith("file://"):
                    source["url"] = _file_url_to_path(source["url"])
                url = source["url"]
            else:
                continue  # Pydantic media blocks handled by 2.0 formatter

            if not url.startswith(
                ("http://", "https://", "data:"),
            ) and not os.path.exists(url):
                logger.warning(
                    "Media file no longer exists, "
                    "replacing with placeholder: %s",
                    url,
                )
                items[i] = TextBlock(
                    type="text",
                    text=(
                        f"[{btype.title()} unavailable"
                        f" — file deleted from disk]"
                    ),
                )
        elif btype == "data":
            # 2.0 DataBlock — decode percent-encoded file:// URLs and
            # check if local file still exists. Keep the file scheme so
            # formatters do not mistake the local path for a remote URL.
            source = getattr(block, "source", None)
            url_str = str(getattr(source, "url", "")) if source else ""
            if url_str.startswith("file://"):
                local_path = _file_url_to_path(url_str)
                if not os.path.exists(local_path):
                    mt = getattr(source, "media_type", "") or ""
                    media_name = mt.split("/")[0] or "media"
                    logger.warning(
                        "Media file no longer exists, "
                        "replacing with placeholder: %s",
                        local_path,
                    )
                    items[i] = TextBlock(
                        type="text",
                        text=(
                            f"[{media_name.title()} unavailable"
                            f" — file deleted from disk]"
                        ),
                    )
                elif source is not None:
                    source.url = _local_path_to_file_url(local_path)
        elif btype == "file":
            if isinstance(block, dict):
                source = block.get("source") or {}
                file_url = (
                    source.get("url", "") if isinstance(source, dict) else ""
                )
                fname_hint = block.get("filename") or block.get("name")
            else:
                source = getattr(block, "source", None)
                file_url = str(getattr(source, "url", "")) if source else ""
                fname_hint = getattr(block, "filename", None) or getattr(
                    block,
                    "name",
                    None,
                )
            readable_path = (
                _file_url_to_path(file_url)
                if isinstance(file_url, str) and file_url.startswith("file://")
                else file_url
            )
            filename = (
                fname_hint
                # Accept both separators, including Windows session paths
                # processed on a different host platform.
                or (media_basename(readable_path) if readable_path else "")
                or "file"
            )
            items[i] = TextBlock(
                type="text",
                text=(
                    f"File '{filename}' is available at: {readable_path}"
                    if readable_path
                    else f"File '{filename}'"
                ),
            )
        elif btype == "tool_result":
            output = (
                block.get("output")
                if isinstance(block, dict)
                else getattr(block, "output", None)
            )
            if isinstance(output, list):
                _fixup_media_list(output)


_EXACT_REASONING_REPLAY_PROVIDER_IDS = frozenset({"deepseek"})


def _requires_exact_reasoning_replay(
    provider_id: str | None,
    model_id: str | None,
) -> bool:
    """Return the provider/model-level reasoning replay capability.

    Formatter inheritance is insufficient here because many providers share
    the OpenAI chat formatter while enforcing different tool-call protocols.
    The model-name check also covers routed DeepSeek models served through an
    aggregator such as OpenRouter.
    """
    normalized_provider_id = (provider_id or "").strip().lower()
    normalized_model_id = (model_id or "").strip().lower()
    return (
        normalized_provider_id in _EXACT_REASONING_REPLAY_PROVIDER_IDS
        or "deepseek" in normalized_model_id
    )


# pylint: disable-next=too-many-statements
def _create_file_block_support_formatter(
    base_formatter_class: Type[FormatterBase],
    provider_id: str | None = None,
    model_id: str | None = None,
    *,
    supports_multimodal: bool = True,
) -> Type[FormatterBase]:
    """Create a formatter class with file block support.

    This factory function extends any Formatter class to support file blocks
    in tool results, which are not natively supported by AgentScope.

    Args:
        base_formatter_class: Base formatter class to extend.
        provider_id: Provider owning the formatter. Provider-specific
            tool-call metadata is relayed only when this matches the
            provider that originally emitted it.
        model_id: Model served by the provider. This is used together with
            ``provider_id`` for request-protocol capabilities that cannot be
            inferred from the shared formatter base class.
        supports_multimodal: Resolved capability of the selected model.
            Unknown capability preserves media for provider-side handling.

    Returns:
        Enhanced formatter class with file block support
    """

    supports_reasoning_content_relay = not (
        (
            AnthropicChatFormatter is not None
            and issubclass(base_formatter_class, AnthropicChatFormatter)
        )
        or issubclass(base_formatter_class, OpenAIResponseFormatter)
    )
    requires_exact_reasoning_replay = _requires_exact_reasoning_replay(
        provider_id,
        model_id,
    )
    supports_thinking_omission = (
        supports_reasoning_content_relay
        # Only this relay owns OpenAI-chat reasoning end to end. Native
        # formatters (e.g. Gemini and DashScope) can emit thinking themselves,
        # so omitting relay text would not remove their original wire blocks.
        # TODO: Custom OpenAI formatter subclasses may emit thinking outside
        # this relay, letting counting omit content still sent on the wire.
        # Revisit this inheritance check when supporting custom formatters;
        # their omission behavior is not validated here.
        and issubclass(base_formatter_class, OpenAIChatFormatter)
        and not requires_exact_reasoning_replay
    )

    # The Responses API names its text parts ``input_text``; the chat
    # formats use ``text``.  A video block rendered as a substitution
    # placeholder has to use the format's own text type.
    _video_placeholder_text_type = (
        "input_text"
        if issubclass(base_formatter_class, OpenAIResponseFormatter)
        else "text"
    )

    # Whether the base formatter exposes a media hook the wrapper can
    # intercept video in.  Only then may a video block be *marked*
    # instead of replaced: a replaced block never reaches a media hook,
    # so the per-request media budget would not see the video.
    _has_media_data_block_hook = hasattr(
        base_formatter_class,
        "_format_openai_data_block",
    ) or hasattr(base_formatter_class, "_format_dashscope_data_block")

    class FileBlockSupportFormatter(base_formatter_class):
        """Formatter with file block support for tool results."""

        def __init__(self, **kwargs):
            # Expand the Anthropic formatter's supported_input_media_types
            # to include video — third-party Anthropic-compatible
            # providers can accept video even though Anthropic's own API
            # cannot.  Without this, ``_format_anthropic_data_block``
            # short-circuits and our override below never runs.
            if AnthropicChatFormatter is not None and issubclass(
                base_formatter_class,
                AnthropicChatFormatter,
            ):
                # Direct assignment (not setdefault): kwargs comes from
                # model_dump() and may carry the base class's narrower
                # input_types; we must override to include "video/*".
                kwargs["input_types"] = [
                    "text/plain",
                    "image/*",
                    "video/*",
                ]
            super().__init__(**kwargs)

        def set_thinking_omit_ids(self, block_ids: set[str]) -> bool:
            """Set request-time reasoning omissions when wire-compatible.

            Anthropic thinking blocks are signed and must remain intact during
            tool use. Responses formatters own their reasoning representation
            as well. DeepSeek requires the exact reasoning content to be
            replayed throughout a tool-call chain. A formatter that learned
            the same requirement from a provider error must also reject this
            extension. Unsupported formatters clear stale omission state.
            """
            can_omit = supports_thinking_omission and not getattr(
                self,
                "_qwenpaw_require_reasoning_content",
                False,
            )
            accepted_ids = (
                {str(item) for item in block_ids} if can_omit else set()
            )
            setattr(self, "_qwenpaw_omit_thinking_ids", accepted_ids)
            return can_omit

        def _prepare_messages_for_token_counting(
            self,
            messages: list[Msg],
        ) -> list[Msg]:
            """Project accepted omissions without changing replayable input.

            The default counter reads Msg blocks rather than formatter output.
            Give it a shallow view; provider fallbacks must still receive the
            original reasoning if their protocol requires exact replay.
            """
            if not supports_thinking_omission:
                return messages
            omitted_ids = _effective_thinking_omit_ids(self)
            if not omitted_ids:
                return messages
            projected = list(messages)
            for index, msg in enumerate(messages):
                content = [
                    block
                    for block in msg.content
                    if not (
                        block.type == "thinking" and block.id in omitted_ids
                    )
                ]
                if len(content) != len(msg.content):
                    projected[index] = msg.model_copy(
                        update={"content": content},
                    )
            return projected

        def _format_anthropic_data_block(self, block):
            """Route video ``DataBlock``s to our local helper; defer
            everything else to the upstream Anthropic formatter.

            Also dedups the same media within one ``format()`` call:
            the second appearance of a given source becomes a short
            text placeholder instead of another base64 copy.

            Only media that actually reaches the wire is remembered as
            seen.  Media the per-request inline-media budget dropped is
            *not* part of the request, so a later copy of the same
            source has to stay eligible — otherwise the newest copy of
            a repeated image would be folded as "already shown above"
            while the copy that was dropped is nowhere in the request.

            Only the Anthropic base invokes this method — it lives on
            our subclass as dead code for OpenAI / Gemini bases.
            """
            source = getattr(block, "source", None)
            media_type = getattr(source, "media_type", "") or ""

            seen = _FORMATTER_SEEN_MEDIA_KEYS.get()
            if seen is None:
                seen = set()
                _FORMATTER_SEEN_MEDIA_KEYS.set(seen)
            key = _anthropic_media_dedup_key(source) if source else None
            if key is not None and key in seen:
                # The media is already inlined into this request, so this
                # copy is redundant.  Keep the request's occurrence
                # accounting aligned: the folded copy still takes a slot
                # in the wire order the budget measured, but — folded —
                # it sends no payload bytes and costs the budget nothing.
                account = getattr(self, "_account_media_occurrence", None)
                if account is not None:
                    account(source, key)
                main_type = media_type.split("/")[0] or "media"
                return {
                    "type": "text",
                    "text": (
                        f"[{main_type.title()} omitted — "
                        f"already shown above]"
                    ),
                }

            if media_type.startswith("video/"):
                # Video never reaches the formatter's ``_format_source``
                # hook, so the per-request media budget would not see it
                # at all.  Account it here — at the block's own position
                # in the wire order — so a request carrying video is
                # bounded like any other media.
                capped = _qwenpaw_cap_media(self, source, "video")
                if capped is not None:
                    return capped
                formatted = _format_anthropic_video_data_block(
                    block,
                    max_inline_media_bytes=(
                        getattr(self, "max_bytes", MAX_INLINE_MEDIA_BYTES)
                    ),
                )
            else:
                formatted = super()._format_anthropic_data_block(block)
            if key is not None and _carries_media_payload(formatted):
                seen.add(key)
            return formatted

        def _qwenpaw_video_block(self, block):
            """Render a marked video block as its substitution placeholder.

            Video is substituted into the request around the formatter's
            ``format()`` call, so it would otherwise never reach the
            media hooks the per-request media budget watches.  A marked
            video block is therefore rendered here — at the block's own
            position in the wire order — so the budget can account for
            it like any other media.

            Returns the placeholder text for a video the budget keeps,
            or a text placeholder for a video the budget drops.
            """
            marker = _video_substitution_marker(block)
            if marker is None:
                return None
            source = getattr(block, "source", None)
            capped = _qwenpaw_cap_media(self, source, "video")
            if capped is not None:
                return capped
            return {
                "type": _video_placeholder_text_type,
                "text": marker,
            }

        def _format_openai_data_block(self, block):
            """Account marked video blocks before the OpenAI formatter
            rejects them.

            The OpenAI chat format has no native video input; the video
            wire dict is substituted into the request after formatting.
            Rendering the marked block here keeps it visible to the
            per-request media budget.

            Only a base that defines this hook calls it — on the other
            bases it lives on our subclass as dead code.
            """
            video = self._qwenpaw_video_block(block)
            if video is not None:
                return video
            return super()._format_openai_data_block(block)

        def _format_dashscope_data_block(self, block):
            """Account marked video blocks before the DashScope formatter
            handles them.

            Only the DashScope base invokes this method — it lives on our
            subclass as dead code for the OpenAI / Anthropic / Gemini
            bases.
            """
            video = self._qwenpaw_video_block(block)
            if video is not None:
                return video
            return super()._format_dashscope_data_block(block)

        # pylint: disable=too-many-branches, too-many-statements
        async def format(self, msgs):
            """Override ``format`` (2.0 API) to inject normalization,
            reasoning_content relay, and provider-specific fixups.
            """

            # A formatter failure must not leave media evidence from a
            # previous request behind for the capability fallback layer.
            self._qwenpaw_last_wire_media_count = 0
            self._qwenpaw_last_wire_audio_count = 0
            self._qwenpaw_last_wire_video_count = 0
            self._qwenpaw_last_wire_total_image_bytes = 0
            self._qwenpaw_last_wire_total_image_pixels = 0

            def _battr(block, key, default=None):
                """Get attribute from dict or Pydantic block."""
                if isinstance(block, dict):
                    return block.get(key, default)
                return getattr(block, key, default)

            (
                normalized_msgs,
                is_anthropic_formatter,
                _is_gemini_formatter,
                _is_response_formatter,
            ) = await _normalize_messages_for_formatter(
                msgs,
                base_formatter_class,
                self,
                supports_multimodal=supports_multimodal,
            )

            # Media the model no longer needs is replaced with a path
            # reference before any file is read or encoded: delivery-only
            # tool results always, plus anything from a completed turn.
            if not _media_elision_disabled():
                elided = _elide_consumed_media(normalized_msgs)
                if elided:
                    logger.debug(
                        "media elision: replaced %d block(s) with references",
                        elided,
                    )

            has_reasoning = False
            # Tool-call IDs are required to be unique within one assistant
            # response. A deque still preserves FIFO order when historical
            # messages from separate turns happen to reuse the same ID.
            extra_contents: dict[str, deque[Any]] = defaultdict(deque)
            for msg in normalized_msgs:
                if msg.role != "assistant":
                    continue
                persisted_extras = tool_call_extras_for_provider(
                    msg,
                    provider_id,
                )
                for block in msg.content or []:
                    if _battr(block, "type") == "thinking":
                        thinking = _battr(block, "thinking", "")
                        if thinking:
                            has_reasoning = True
                for block in msg.content or []:
                    btype = _battr(block, "type")
                    if btype in ("tool_use", "tool_call"):
                        ec = _battr(block, "extra_content")
                        if ec is None:
                            ec = persisted_extras.get(
                                _battr(block, "id", ""),
                            )
                        if ec is not None:
                            bid = _battr(block, "id", "")
                            extra_contents[bid].append(ec)

            # Convert file:// URLs to paths for all media blocks,
            # and replace deleted local files with text placeholders.
            fixup_tasks = [
                run_sync_io(_fixup_media_list, msg.content)
                for msg in normalized_msgs
                if isinstance(msg.content, list)
            ]
            if fixup_tasks:
                await asyncio.gather(*fixup_tasks)

            include_hint_videos = (
                is_anthropic_formatter
                or _is_gemini_formatter
                or issubclass(
                    base_formatter_class,
                    DashScopeChatFormatter,
                )
            )
            await _prepare_media_sources(
                normalized_msgs,
                base_formatter_class,
                include_hint_videos=include_hint_videos,
                max_bytes=getattr(
                    self,
                    "max_bytes",
                    MAX_INLINE_MEDIA_BYTES,
                ),
                resize_images_to_max_bytes=getattr(
                    self,
                    "resize_images_to_max_bytes",
                    False,
                ),
            )
            await _resize_request_images(
                normalized_msgs,
                max_bytes=(
                    self.max_bytes
                    if getattr(self, "resize_images_to_max_bytes", False)
                    else 0
                ),
            )

            # Per-wire-request dedup scope — second occurrence of the
            # same media source becomes a text placeholder. Set this only
            # after request preparation succeeds so preparation failures
            # cannot leak context state.
            seen_media_token = _FORMATTER_SEEN_MEDIA_KEYS.set(set())
            try:
                # OpenAI-family formatters reject video blocks; substitute
                # them with text placeholders before formatting and restore
                # the wire dicts afterwards.  Anthropic and Gemini skip
                # this dance — Anthropic now handles video via our
                # ``_format_anthropic_data_block`` override, Gemini accepts
                # video natively.
                _needs_video = not _is_gemini_formatter and not (
                    is_anthropic_formatter
                )
                video_subs: dict[str, dict] = {}
                if _needs_video:
                    video_subs = _substitute_video_blocks(
                        normalized_msgs,
                        mark=_has_media_data_block_hook,
                    )

                messages = await super().format(normalized_msgs)

                if video_subs:
                    _replace_video_placeholders(
                        messages,
                        video_subs,
                        response_api=_is_response_formatter,
                        max_inline_media_bytes=(
                            getattr(self, "max_bytes", MAX_INLINE_MEDIA_BYTES)
                        ),
                    )
                    _restore_video_blocks(normalized_msgs, video_subs)

                if _needs_video and getattr(
                    self,
                    "promote_tool_result_images",
                    False,
                ):
                    messages = _promote_tool_result_videos(
                        normalized_msgs,
                        messages,
                        response_api=_is_response_formatter,
                        max_inline_media_bytes=(
                            getattr(self, "max_bytes", MAX_INLINE_MEDIA_BYTES)
                        ),
                    )
            finally:
                _FORMATTER_SEEN_MEDIA_KEYS.reset(seen_media_token)

            messages = _reorder_tool_and_promoted_messages(messages)
            _fix_image_mime_types(messages)

            # ``extra_content`` is an OpenAI-chat wire extension. Persisted
            # values entered ``extra_contents`` only when ``provider_id``
            # matched their origin, so other compatible providers never see
            # the field merely because they share this formatter family.
            if extra_contents and issubclass(
                base_formatter_class,
                OpenAIChatFormatter,
            ):
                for message in messages:
                    for tc in message.get("tool_calls", []):
                        queued = extra_contents.get(tc.get("id"))
                        if queued:
                            ec = queued.popleft()
                            tc["extra_content"] = ec

            relay_reasoning = getattr(
                self,
                "relay_reasoning_content",
                True,
            )
            require_reasoning = getattr(
                self,
                "_qwenpaw_require_reasoning_content",
                False,
            )
            should_inject_reasoning = has_reasoning or require_reasoning
            formatter_supports_reasoning = supports_reasoning_content_relay
            should_relay_reasoning = relay_reasoning or require_reasoning
            if (
                should_inject_reasoning
                and formatter_supports_reasoning
                and should_relay_reasoning
            ):
                aligned_reasoning = []
                for m in (
                    msg for msg in normalized_msgs if msg.role == "assistant"
                ):
                    blocks = (
                        list(m.content) if isinstance(m.content, list) else []
                    )
                    aligned_reasoning.extend(
                        _reasoning_by_assistant_segment(blocks, self),
                    )

                out_assistant = [
                    m for m in messages if m.get("role") == "assistant"
                ]

                if len(aligned_reasoning) != len(out_assistant):
                    logger.warning(
                        "Assistant message count mismatch after formatting "
                        "(%d expected survivors, %d actual). "
                        "%s reasoning_content injection for this turn. "
                        "A block type may be dropped by the base formatter "
                        "without being handled by "
                        "_is_block_dropped_by_formatter, "
                        "or a new split pattern needs to be predicted.",
                        len(aligned_reasoning),
                        len(out_assistant),
                        (
                            "Falling back to placeholder"
                            if require_reasoning
                            else "Skipping"
                        ),
                    )
                    if logger.isEnabledFor(logging.DEBUG):
                        for _i, m in enumerate(
                            msg
                            for msg in normalized_msgs
                            if msg.role == "assistant"
                        ):
                            types = (
                                [_battr(b, "type") for b in m.content]
                                if isinstance(m.content, list)
                                else []
                            )
                            logger.debug(
                                "  src assistant[%d] blocks=%s",
                                _i,
                                types,
                            )
                    if require_reasoning:
                        # Positional reasoning is unsafe when source and wire
                        # counts differ.  A provider that already rejected the
                        # request still needs the field, so use placeholders
                        # without mutating the original AgentScope messages.
                        for out_msg in out_assistant:
                            out_msg.setdefault("reasoning_content", " ")
                else:
                    for i, out_msg in enumerate(out_assistant):
                        if aligned_reasoning[i] and (
                            relay_reasoning or require_reasoning
                        ):
                            out_msg["reasoning_content"] = aligned_reasoning[i]
                        elif require_reasoning:
                            out_msg.setdefault("reasoning_content", " ")

            wire_messages = _strip_top_level_message_name(messages)
            self._qwenpaw_last_wire_media_count = _count_wire_media_blocks(
                wire_messages,
            )
            # Largest encoded image on this wire payload. The media recovery
            # uses it to notice that a smaller budget cannot change the
            # image, which would make the retry byte-for-byte identical.
            self._qwenpaw_last_wire_max_image_bytes = _max_wire_image_bytes(
                wire_messages,
            )
            # Same traversal as the count, so a rejection can name the blocks
            # it is about to strip instead of only saying "some media".
            self._qwenpaw_last_wire_media_summary = (
                _describe_wire_media_blocks(wire_messages)
            )
            self._qwenpaw_last_wire_audio_count = _count_wire_audio_blocks(
                wire_messages,
            )
            self._qwenpaw_last_wire_video_count = _count_wire_video_blocks(
                wire_messages,
            )
            # Dedup and the per-request media budget have already removed
            # blocks, so these are the totals the provider will actually
            # receive. A retry budget must use them, not the pre-format
            # normalization totals (four identical images become one).
            total_image_bytes, total_image_pixels = _wire_image_totals(
                wire_messages,
            )
            self._qwenpaw_last_wire_total_image_bytes = total_image_bytes
            self._qwenpaw_last_wire_total_image_pixels = total_image_pixels
            retry_bytes = getattr(
                self,
                "_qwenpaw_media_retry_total_bytes",
                0,
            )
            retry_pixels = getattr(
                self,
                "_qwenpaw_media_retry_total_pixels",
                0,
            )
            must_shrink = bool(
                getattr(self, "_qwenpaw_media_retry_must_shrink", False),
            )
            over_bytes = (
                isinstance(retry_bytes, int)
                and not isinstance(retry_bytes, bool)
                and retry_bytes > 0
                and (
                    total_image_bytes > retry_bytes
                    or (must_shrink and total_image_bytes >= retry_bytes)
                )
            )
            over_pixels = (
                isinstance(retry_pixels, int)
                and not isinstance(retry_pixels, bool)
                and retry_pixels > 0
                and (
                    total_image_pixels > retry_pixels
                    or (must_shrink and total_image_pixels >= retry_pixels)
                )
            )
            if over_bytes or over_pixels:
                # The final wire is the only place that knows the truth after
                # dedup and budget drops. Before deleting media, retry with a
                # smaller side so space released by another image can be
                # reused; a fixed per-image share cannot borrow it.
                attempts = getattr(
                    self,
                    "_qwenpaw_media_retry_reshrink_attempts",
                    0,
                )
                side = getattr(self, "max_image_side", 0)
                if attempts < 2 and isinstance(side, int) and side > 1:
                    logger.warning(
                        "Retry media payload is still over budget (bytes %d "
                        "vs %d, pixels %d vs %d); retrying at side=%d.",
                        total_image_bytes,
                        retry_bytes if isinstance(retry_bytes, int) else 0,
                        total_image_pixels,
                        retry_pixels if isinstance(retry_pixels, int) else 0,
                        max(1, side // 2),
                    )
                    previous_side = side
                    self._qwenpaw_media_retry_reshrink_attempts = attempts + 1
                    self.max_image_side = max(1, side // 2)
                    try:
                        return await self.format(msgs)
                    finally:
                        self.max_image_side = previous_side
                        self._qwenpaw_media_retry_reshrink_attempts = attempts
                logger.warning(
                    "Retry media payload did not shrink below the refused "
                    "request (bytes %d vs %d, pixels %d vs %d); dropping "
                    "media for this attempt.",
                    total_image_bytes,
                    retry_bytes if isinstance(retry_bytes, int) else 0,
                    total_image_pixels,
                    retry_pixels if isinstance(retry_pixels, int) else 0,
                )
                previous_strip = getattr(
                    self,
                    "_qwenpaw_force_strip_media",
                    False,
                )
                self._qwenpaw_force_strip_media = True
                try:
                    return await self.format(msgs)
                finally:
                    self._qwenpaw_force_strip_media = previous_strip
            return wire_messages

        def convert_tool_result_to_string(
            self,
            output: Union[str, List[dict]],
        ) -> tuple[str, Sequence[Tuple[str, dict]]]:
            """Extend parent class to support file blocks."""
            if isinstance(output, str):
                return output, []

            try:
                text, promoted = super().convert_tool_result_to_string(output)
                return _stabilize_promoted_tool_result_media_identifiers(
                    text,
                    promoted,
                )
            except ValueError as exc:
                if "Unsupported block type: file" not in str(exc):
                    raise ModelFormatterError(
                        message=str(exc),
                    ) from exc

                textual_output = []
                multimodal_data = []

                for block in output:
                    if not isinstance(block, dict) or "type" not in block:
                        raise ModelFormatterError(
                            message=(
                                f"Invalid block: {block}, "
                                "expected a dict with 'type' key"
                            ),
                        ) from exc

                    if block["type"] == "file":
                        file_path = block.get("path", "") or block.get(
                            "url",
                            "",
                        )
                        file_name = block.get("name", file_path)

                        textual_output.append(
                            f"The returned file '{file_name}' "
                            f"can be found at: {file_path}",
                        )
                        multimodal_data.append((file_path, block))
                    else:
                        text, data = super().convert_tool_result_to_string(
                            [block],
                        )
                        textual_output.append(text)
                        multimodal_data.extend(data)

                if len(textual_output) == 0:
                    return "", multimodal_data
                elif len(textual_output) == 1:
                    return textual_output[0], multimodal_data
                else:
                    return (
                        "\n".join("- " + _ for _ in textual_output),
                        multimodal_data,
                    )

    FileBlockSupportFormatter.__name__ = (
        f"FileBlockSupport{base_formatter_class.__name__}"
    )
    return FileBlockSupportFormatter


def _strip_top_level_message_name(
    messages: list[dict],
) -> list[dict]:
    """Strip top-level `name` from OpenAI chat-style messages.

    Some strict OpenAI-compatible backends reject `messages[*].name`
    (especially for assistant/tool roles) and may return 500/400 on
    follow-up turns. Responses API also uses top-level non-message items
    such as ``{"type": "function_call", "name": ...}``, where ``name`` is
    required; those must be left unchanged.
    """
    for message in messages:
        if "role" in message:
            message.pop("name", None)
    return messages


def _bind_provider_id_to_model(
    model: ChatModelBase,
    provider_id: str,
) -> str:
    """Bind the provider identity resolved by ``ProviderManager``."""
    bind_provider_id = getattr(model, "bind_qwenpaw_provider_id", None)
    if callable(bind_provider_id):
        bind_provider_id(provider_id)
    return provider_id


def _resolved_provider_id(provider: Any, configured_provider_id: str) -> str:
    """Return the canonical ID exposed by a resolved provider instance."""
    return str(getattr(provider, "id", "") or configured_provider_id)


def _ensure_model_context_size(
    model: Any,
    provider: Any,
    model_id: str,
) -> None:
    """Restore missing or defaulted windows from provider resolution."""
    current = getattr(model, "context_size", None)
    if isinstance(current, (int, float)) and current > 0 and current != 32768:
        return
    try:
        resolved = provider.get_context_size(model_id)
        needs_restore = not (isinstance(current, (int, float)) and current > 0)
        defaulted_context = current == 32768 and resolved != 32768
        if (
            isinstance(resolved, int)
            and resolved > 0
            and (needs_restore or defaulted_context)
        ):
            setattr(model, "context_size", resolved)
            logger.warning(
                "Model %s:%s context_size=%r; restored %s "
                "from Provider configuration",
                getattr(provider, "id", "unknown"),
                model_id,
                current,
                resolved,
            )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning(
            "Unable to restore context_size for model %s:%s: %s",
            getattr(provider, "id", "unknown"),
            model_id,
            exc,
        )


@dataclass
class _AgentModelSettings:
    """Model routing settings loaded for one agent."""

    model_slot: Any = None
    explicit_model_slot: bool = False
    retry_config: RetryConfig | None = None
    rate_limit_config: RateLimitConfig | None = None
    fallback_slots: list[Any] = field(default_factory=list)
    fallback_enabled: bool = False
    fallback_free_only: bool = False
    thinking_level: Any = "inherit"
    thinking_budget: int | None = None
    compact_threshold: Optional[float] = None


def _load_agent_model_settings(
    agent_id: str | None,
    agent_config: Any = None,
) -> _AgentModelSettings:
    """Load agent model settings while tolerating legacy config objects."""
    settings = _AgentModelSettings()

    try:
        if agent_config is None:
            from ..config.config import load_agent_config

            if not agent_id:
                return settings
            agent_config = load_agent_config(agent_id)
        settings.model_slot = agent_config.active_model
        source_getter = getattr(agent_config, f"active_model_source", None)
        model_source = source_getter() if callable(source_getter) else None
        settings.explicit_model_slot = model_source in {
            f"request",
            f"session",
        }
        settings.thinking_level = getattr(
            agent_config,
            "thinking_level",
            "inherit",
        )
        settings.thinking_budget = getattr(
            agent_config,
            f"thinking_budget",
            None,
        )
        settings.fallback_slots = list(
            getattr(agent_config, "fallback_models", []),
        )
        fallback_policy = getattr(agent_config, "fallback_policy", None)
        if fallback_policy is not None:
            settings.fallback_enabled = fallback_policy.enabled
            settings.fallback_free_only = (
                fallback_policy.target_scope == "free_only"
            )
        running = agent_config.running
        settings.retry_config = RetryConfig(
            enabled=running.llm_retry_enabled,
            max_retries=running.llm_max_retries,
            backoff_base=running.llm_backoff_base,
            backoff_cap=running.llm_backoff_cap,
        )
        settings.rate_limit_config = RateLimitConfig(
            max_concurrent=running.llm_max_concurrent,
            max_qpm=running.llm_max_qpm,
            pause_seconds=running.llm_rate_limit_pause,
            jitter_range=running.llm_rate_limit_jitter,
            acquire_timeout=running.llm_acquire_timeout,
        )
        compact_config = running.light_context_config.context_compact_config
        if getattr(compact_config, "enabled", False):
            settings.compact_threshold = compact_config.compact_threshold_ratio
    except Exception:
        pass
    return settings


def _apply_model_fallbacks(
    wrapped_model: ChatModelBase,
    *,
    provider_id: str,
    fallback_slots: list[Any],
    fallback_enabled: bool,
    fallback_free_only: bool,
    thinking_level: str,
    thinking_budget: int | None = None,
    compact_threshold: Optional[float],
    retry_config: RetryConfig | None,
    rate_limit_config: RateLimitConfig | None,
    has_model_override: bool,
    require_image_support: bool = False,
    resize_images_to_max_bytes: bool = False,
) -> ChatModelBase:
    """Build an ordered fallback chain around the primary model."""
    if not fallback_enabled or has_model_override or not fallback_slots:
        return wrapped_model

    from ..providers.fallback_chat_model import FallbackChatModel

    fallback_models: list[ChatModelBase] = [wrapped_model]
    primary_model_name = getattr(wrapped_model, "model", "")
    seen_slots = {(provider_id, primary_model_name)}
    manager = ProviderManager.get_instance()
    for fallback_slot in fallback_slots:
        fallback_provider = manager.get_provider(fallback_slot.provider_id)
        if fallback_provider is None or not fallback_provider.enabled:
            continue
        fallback_provider_id = _resolved_provider_id(
            fallback_provider,
            fallback_slot.provider_id,
        )
        fallback_key = (fallback_provider_id, fallback_slot.model)
        if fallback_key in seen_slots:
            continue
        # A broken fallback slot (stale provider config, deleted chat
        # model class, ...) must never keep a healthy primary model
        # from being built: skip the slot instead of propagating.
        try:
            fallback_info = fallback_provider.get_model_info(
                fallback_slot.model,
            )
            if fallback_info is None:
                continue
            fallback_info = fallback_provider.resolve_model_info(
                fallback_slot.model,
            )
            if (
                require_image_support
                and fallback_info.supports_image is not True
            ):
                continue
            if fallback_free_only and not fallback_info.is_free:
                continue
            with agent_thinking_level(thinking_level, thinking_budget):
                fallback_model = _create_provider_model(
                    fallback_provider,
                    fallback_slot.model,
                )
            fallback_provider_id = _bind_provider_id_to_model(
                fallback_model,
                fallback_provider_id,
            )
            _ensure_model_context_size(
                fallback_model,
                fallback_provider,
                fallback_slot.model,
            )
            fallback_formatter = _install_model_formatter(
                fallback_model,
                provider_id=fallback_provider_id,
                model_info=fallback_info,
            )
            if resize_images_to_max_bytes and isinstance(
                fallback_formatter,
                CappingFormatterMixin,
            ):
                fallback_formatter.resize_images_to_max_bytes = True
        except Exception:
            logger.warning(
                "Skipping fallback model slot %s:%s "
                "(failed to instantiate)",
                fallback_provider_id,
                fallback_slot.model,
                exc_info=True,
            )
            continue
        if hasattr(fallback_model, "max_retries"):
            fallback_model.max_retries = 0
        recorded_model = TokenRecordingModelWrapper(
            fallback_provider_id,
            fallback_model,
            compact_threshold=compact_threshold,
        )
        fallback_models.append(
            RetryChatModel(
                recorded_model,
                retry_config=retry_config,
                rate_limit_config=rate_limit_config,
            ),
        )
        seen_slots.add(fallback_key)

    if len(fallback_models) > 1:
        return FallbackChatModel(fallback_models)
    return wrapped_model


def _create_hub_model_and_formatter(
    settings,
    model_slot,
    *,
    explicit,
    catalog=None,
):
    """Share agent settings without adding retries or personal fallbacks."""
    selected, catalog = managed_slot(
        model_slot,
        explicit=explicit,
        catalog=catalog,
    )
    if selected is None:
        raise ProviderError(message="No organization model available")
    provider = managed_provider(catalog)

    with agent_thinking_level(
        settings.thinking_level,
        settings.thinking_budget,
    ):
        model = _create_provider_model(
            provider,
            selected.model,
            explicit=explicit,
        )
    _ensure_model_context_size(model, provider, selected.model)
    model_info = provider.resolve_model_info(selected.model)
    formatter = _install_model_formatter(
        model,
        provider_id=PROVIDER_ID,
        model_info=model_info,
    )
    wrapped = TokenRecordingModelWrapper(
        PROVIDER_ID,
        model,
        compact_threshold=settings.compact_threshold,
    )
    info = provider.get_model_info(selected.model)
    wrapped.display_name = info.name if info else None
    wrapped.resolved_model_info = info or model_info
    return wrapped, formatter


def _log_disabled_provider_fallback(
    agent_label: str,
    disabled_slot: Any,
    fallback_slot: Any,
) -> None:
    """Log when a disabled run-config provider falls back to global default."""
    disabled_provider = sanitize_log_value(disabled_slot.provider_id)
    logger.warning(
        f"Agent '%s' run-config model '%s/%s' points at disabled provider "
        f"'%s'; falling back to the global default model '%s/%s'.",
        sanitize_log_value(agent_label),
        disabled_provider,
        sanitize_log_value(disabled_slot.model),
        disabled_provider,
        sanitize_log_value(fallback_slot.provider_id),
        sanitize_log_value(fallback_slot.model),
    )


def _validate_hub_fallback_slot(
    fallback_slot: Any,
    fallback_provider: Any,
    *,
    is_hub: bool,
) -> tuple[Any, Any]:
    """Validate a Hub fallback slot once before logging or building it."""
    if (
        fallback_slot is None
        or fallback_provider is not None
        or not is_hub
        or fallback_slot.provider_id != PROVIDER_ID
    ):
        return fallback_slot, None
    try:
        return managed_slot(fallback_slot, explicit=False)
    except HubModelUnavailableError:
        return None, None


def _resolve_effective_model_slot(
    *,
    request_slot: Any,
    agent_slot: Any,
    agent_label: str,
    is_hub: bool,
    allow_disabled_fallback: bool = True,
) -> tuple[Any, Any, Any]:
    """Resolve the effective model slot and provider before builder dispatch.

    Returns ``(model_slot, None, catalog)`` when Hub-managed routing should
    use ``_create_hub_model_and_formatter``, or ``(model_slot, provider, None)``
    for an enabled personal provider.
    """
    explicit = request_slot is not None
    from_global = False
    model_slot = request_slot or agent_slot

    if is_hub and model_slot and model_slot.provider_id == PROVIDER_ID:
        return model_slot, None, None

    manager = ProviderManager.get_instance()
    if model_slot is None:
        model_slot = global_default_model_slot(manager, is_hub=is_hub)
        from_global = True
        if is_hub and model_slot and model_slot.provider_id == PROVIDER_ID:
            return model_slot, None, None

    if not is_complete_model_slot(model_slot):
        raise ProviderError(message=f"No active model configured")

    provider = manager.get_provider(model_slot.provider_id)
    if provider is None:
        raise ProviderError(
            message=f"Provider '{model_slot.provider_id}' not found.",
        )
    if provider.enabled:
        return model_slot, provider, None

    # Fix #8579: an agent's persisted run-config model may point at a
    # provider disabled after selection. Fall back to the global default
    # instead of failing every request, while keeping explicit per-request
    # and saved session model selections strict.
    if explicit or not allow_disabled_fallback:
        raise ProviderError(
            message=(
                f"Provider '{model_slot.provider_id}' is disabled; "
                f"choose another model for agent '{agent_label}'"
            ),
        )

    fallback_slot, fallback_provider = (
        (None, None)
        if from_global
        else resolve_disabled_provider_fallback(
            manager,
            is_hub=is_hub,
            hub_provider_id=PROVIDER_ID,
        )
    )
    fallback_slot, hub_catalog = _validate_hub_fallback_slot(
        fallback_slot,
        fallback_provider,
        is_hub=is_hub,
    )
    if fallback_slot is None:
        raise ProviderError(
            message=(
                f"Provider '{model_slot.provider_id}' is disabled and no "
                f"enabled global default model is available; reselect a "
                f"model for agent '{agent_label}'"
            ),
        )

    _log_disabled_provider_fallback(agent_label, model_slot, fallback_slot)
    return fallback_slot, fallback_provider, hub_catalog


def create_model_and_formatter(
    agent_id: Optional[str] = None,
    model_slot_override: Any = None,
    agent_config: Any = None,
    *,
    require_image_support: bool = False,
    resize_images_to_max_bytes: bool = False,
) -> Tuple[ChatModelBase, FormatterBase]:
    """Factory method to create model and formatter instances.

    This method handles both local and remote models, selecting the
    appropriate chat model class and formatter based on configuration.

    Args:
        agent_id: Optional agent ID to load agent-specific model config.
            If None, tries to get from context, then falls back to global.
        model_slot_override: Optional per-request model override. When
            provided, it takes precedence over the agent's persisted
            ``active_model`` and must refer to an available configured chat
            model. Accepts a ``ModelSlotConfig``, a dict matching
            its schema, or a string of the form ``"<provider_id>:<model>"``.
            The model name itself may contain ``:`` (e.g. version tags);
            only the first ``:`` is treated as the separator.
        agent_config: Optional config already loaded by an async caller.
            Synchronous callers may omit it to preserve legacy loading.
        require_image_support: Keep only confirmed image-capable fallbacks
            when the primary supports images, for image-memory jobs.
        resize_images_to_max_bytes: Fit images to each candidate's inline cap.
    Returns:
        Tuple of (model_instance, formatter_instance)

    Example:
        >>> model, formatter = create_model_and_formatter()
    """
    from ..app.agent_context import get_current_agent_id

    # Determine agent_id (parameter > context > None)
    if agent_id is None:
        try:
            agent_id = get_current_agent_id()
        except Exception:
            pass

    settings = _load_agent_model_settings(agent_id, agent_config)
    request_override = resolve_model_slot_override(model_slot_override)
    request_slot = select_primary_model(None, request_model=request_override)
    explicit = request_slot is not None
    is_hub = hub_mode()
    model_slot, provider, hub_catalog = _resolve_effective_model_slot(
        request_slot=request_slot,
        agent_slot=settings.model_slot,
        agent_label=agent_id or f"default",
        is_hub=is_hub,
        allow_disabled_fallback=not settings.explicit_model_slot,
    )

    if provider is None:
        model, formatter = _create_hub_model_and_formatter(
            settings,
            model_slot,
            explicit=explicit,
            catalog=hub_catalog,
        )
        if resize_images_to_max_bytes and isinstance(
            formatter,
            CappingFormatterMixin,
        ):
            formatter.resize_images_to_max_bytes = True
        return model, formatter

    with agent_thinking_level(
        settings.thinking_level,
        settings.thinking_budget,
    ):
        model = _create_provider_model(
            provider,
            model_slot.model,
            explicit=explicit,
        )
    provider_id = _resolved_provider_id(provider, model_slot.provider_id)
    selected_model_id = model_slot.model

    provider_id = _bind_provider_id_to_model(model, provider_id)
    _ensure_model_context_size(model, provider, selected_model_id)

    # Create the formatter based on the model's native one.  In 2.0 every
    # ``ChatModelBase`` carries its own ``self.formatter`` (set by its
    # ``__init__``), so we just wrap that one with file-block support
    # instead of class-resolving via a brittle map.
    model_info = provider.resolve_model_info(selected_model_id)
    formatter = _install_model_formatter(
        model,
        provider_id=provider_id,
        model_info=model_info,
    )
    if resize_images_to_max_bytes and isinstance(
        formatter,
        CappingFormatterMixin,
    ):
        formatter.resize_images_to_max_bytes = True

    # agentscope 2.0 ChatModelBase has its own retry loop
    # (model/_base.py:162: ``for attempt in range(self.max_retries + 1)``)
    # that catches all Exception, retries non-retryable 4xx, and has no
    # back-off / Retry-After awareness. RetryChatModel (below) is strictly
    # more capable, so collapse the inner loop to a single attempt to avoid
    # 4x4 nested retries on transient errors.
    if hasattr(model, "max_retries"):
        model.max_retries = 0

    # Wrap with retry logic for transient LLM API errors
    wrapped_model = TokenRecordingModelWrapper(
        provider_id,
        model,
        compact_threshold=settings.compact_threshold,
    )
    wrapped_model = RetryChatModel(
        wrapped_model,
        retry_config=settings.retry_config,
        rate_limit_config=settings.rate_limit_config,
    )

    wrapped_model = _apply_model_fallbacks(
        wrapped_model,
        provider_id=provider_id,
        fallback_slots=settings.fallback_slots,
        fallback_enabled=settings.fallback_enabled,
        fallback_free_only=settings.fallback_free_only,
        thinking_level=settings.thinking_level,
        thinking_budget=settings.thinking_budget,
        compact_threshold=settings.compact_threshold,
        retry_config=settings.retry_config,
        rate_limit_config=settings.rate_limit_config,
        has_model_override=explicit,
        require_image_support=(
            require_image_support
            and model_info is not None
            and model_info.supports_image is True
        ),
        resize_images_to_max_bytes=resize_images_to_max_bytes,
    )

    info = provider.get_model_info(selected_model_id)
    wrapped_model.display_name = info.name if info else None
    wrapped_model.resolved_model_info = info or model_info
    return wrapped_model, formatter


def _decision_model_settings(agent_config):
    """Resolve and validate the agent or global decision model slot."""
    try:
        provider, model = resolve_decision_model(agent_config.decision_model)
    except TypeSafeEvaluationError as exc:
        raise ProviderError(message=str(exc)) from exc
    provider.validate_model_selection(model, "decision")
    return provider, model


async def create_decision_model_async(agent_config):
    """Build a host-owned decision model from the configured provider."""
    provider, model = await run_sync_io(_decision_model_settings, agent_config)
    return await provider.as_decision_model_async(model)


async def create_model_and_formatter_async(
    agent_id: Optional[str] = None,
    model_slot_override: Any = None,
    agent_config: Any = None,
    *,
    require_image_support: bool = False,
    resize_images_to_max_bytes: bool = False,
) -> Tuple[ChatModelBase, FormatterBase]:
    """Build a model and formatter without blocking the event loop."""
    return await run_sync_io(
        create_model_and_formatter,
        agent_id=agent_id,
        model_slot_override=model_slot_override,
        agent_config=agent_config,
        require_image_support=require_image_support,
        resize_images_to_max_bytes=resize_images_to_max_bytes,
    )


def _create_formatter_instance(
    model: ChatModelBase,
    provider_id: str | None = None,
    *,
    supports_multimodal: bool = True,
) -> FormatterBase:
    """Wrap the model's native formatter with file-block support.

    agentscope 2.0 attaches each model's default formatter at construction
    time (``AnthropicChatModel.__init__`` defaults to
    ``AnthropicChatFormatter()``, etc.), exposed as ``model.formatter``.
    Reading from the instance lets runtime-built compat subclasses
    (``_AnthropicChatModelCompat._Compat(AnthropicChatModel)``) resolve to
    the correct formatter without having to register every subclass in a
    class→formatter map.

    Returns:
        Formatter instance with file-block support (same wire format as
        the model's native one, plus qwenpaw extensions for media
        promotion and file blocks).
    """
    base_formatter = getattr(model, "formatter", None)
    if not isinstance(base_formatter, FormatterBase):
        # All agentscope 2.0 ChatModelBase subclasses default to a real
        # ``FormatterBase`` instance in ``__init__``; arriving here means a
        # subclass returned ``None`` or a wrong type from its constructor.
        # Failing early is better than silently wrapping a non-formatter
        # (which becomes a confusing TypeError deep in ``format()`` later).
        raise TypeError(
            f"Model {type(model).__name__!r} has no usable "
            f"``self.formatter`` (got "
            f"{type(base_formatter).__name__}); cannot derive request "
            f"formatter. agentscope 2.0 models should default to their "
            f"native formatter in __init__.",
        )
    base_formatter_class = type(base_formatter)
    formatter_class = _create_file_block_support_formatter(
        base_formatter_class,
        provider_id=provider_id,
        model_id=str(getattr(model, "model", "") or ""),
        supports_multimodal=supports_multimodal,
    )
    # Carry over all Pydantic field values (max_bytes,
    # relay_reasoning_content, etc.) from the provider-constructed
    # formatter so they are not silently reset to defaults.
    kwargs: dict[str, Any] = base_formatter.model_dump()
    # The capability catalog knows what each provider accepts for one image.
    # Apply it only when the provider did not set the field itself: an
    # explicit configuration always outranks the catalog, and field identity
    # (not the value) is what distinguishes the two — a provider that chose
    # 8192 on purpose must not be overridden just because 8192 is also the
    # default.
    catalog_side = get_provider_max_image_side(
        provider_id,
        str(getattr(model, "model", "") or ""),
    )
    if (
        catalog_side
        and hasattr(base_formatter, "max_image_side")
        and "max_image_side"
        not in getattr(base_formatter, "model_fields_set", set())
    ):
        kwargs["max_image_side"] = catalog_side
    # OpenAI / Gemini wire formats can't carry image bytes inside tool
    # results — promote them into a follow-up user message instead.
    # Anthropic format keeps images in tool_result natively, so no
    # promotion needed.
    _promote_types = (
        OpenAIChatFormatter,
        GeminiChatFormatter,
        OpenAIResponseFormatter,
    )
    is_promote_type = isinstance(base_formatter, _promote_types)
    if is_promote_type:
        kwargs["promote_tool_result_images"] = True
    formatter = formatter_class(**kwargs)
    if is_promote_type:
        # ``promote_tool_result_images`` is not a Pydantic field of the
        # agentscope formatter, so ``extra="ignore"`` silently drops it
        # from constructor kwargs (AgentScope 2.0.6 no longer accepts it).
        # Set it on the constructed instance directly so the promotion
        # gate inside ``FileBlockSupportFormatter.format`` stays effective.
        object.__setattr__(formatter, "promote_tool_result_images", True)
    return formatter


def _install_model_formatter(
    model: ChatModelBase,
    provider_id: str | None = None,
    *,
    model_info: ModelInfo | None = None,
) -> FormatterBase:
    """Install and return the QwenPaw formatter for one model."""
    formatter = _create_formatter_instance(
        model,
        provider_id=provider_id,
        supports_multimodal=(
            model_info is None
            or bool(model_info.supports_image or model_info.supports_video)
            or model_info.supports_multimodal is not False
        ),
    )
    object.__setattr__(
        formatter,
        "qwenpaw_supports_image",
        model_info is not None and model_info.supports_image is True,
    )
    model.formatter = formatter
    return formatter


__all__ = [
    "create_decision_model_async",
    "create_model_and_formatter",
    "create_model_and_formatter_async",
]
