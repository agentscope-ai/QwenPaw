# -*- coding: utf-8 -*-
"""Downscale oversized images on request copies.

History and memory keep the original bytes; only the copy that is about to be
sent to a provider is rescaled, so the user can still ask for the original
media later. Two properties matter more than shrinking:

* animation is never touched — Pillow would silently keep only the first frame;
* the source format is kept when it can carry transparency, because converting
  a transparent WebP to PNG can grow the payload past the byte limit.
"""

from __future__ import annotations

import base64
import math
from io import BytesIO
from typing import Any

from agentscope.message import Base64Source, DataBlock
from PIL import Image, ImageOps, UnidentifiedImageError

from ...providers.capping_formatter import (
    MAX_IMAGE_SIDE,
    MAX_INLINE_MEDIA_BYTES,
    inline_media_size,
)
from ...utils.io_utils import run_sync_io

_RESCALABLE_MEDIA_TYPES = frozenset(
    {"image/jpeg", "image/png", "image/webp"},
)
_QUALITY_STEPS = (85, 70, 55)
_MAX_REDUCTIONS = 3

# A screenshot of a long page is often taller than it is wide by an order of
# magnitude. Shrinking it to a provider's side limit keeps the whole page but
# makes the text unreadable, so above this ratio the image is cut into
# consecutive tiles instead. Each tile is then read at full resolution.
_TILE_ASPECT_RATIO = 3.0
# The short side after scaling, in pixels. Below this, 16 px body text lands
# under roughly 8 px and vision models stop reading it reliably.
_TILE_MIN_SHORT_SIDE = 480
# Beyond this many tiles the payload cost outweighs the benefit. The
# per-request budget is the real gate: a group that does not fit is dropped
# as a whole before it is cut, so this only rejects a pathological source.
_TILE_MAX_COUNT = 8
# Consecutive tiles overlap by this fraction of a tile's length, so a line of
# text is never cut in half without one tile showing it whole.
_TILE_OVERLAP_RATIO = 0.05
# EXIF orientation (tag 0x0112). Values 5-8 transpose the displayed image, so
# the stored width and height describe a different shape than the one the
# model sees. Tiling has to decide and cut against the displayed shape.
_EXIF_ORIENTATION = 0x0112
_SWAPPED_ORIENTATIONS = (5, 6, 7, 8)


def _encode(
    image: Image.Image,
    media_type: str,
    has_alpha: bool,
    quality: int | None,
) -> bytes:
    """Encode *image* in *media_type*, keeping transparency when present."""
    output = BytesIO()
    if media_type == "image/jpeg":
        image.convert("RGB").save(
            output,
            format="JPEG",
            quality=quality,
            progressive=True,
        )
    elif media_type == "image/webp":
        image.convert("RGBA" if has_alpha else "RGB").save(
            output,
            format="WEBP",
            quality=quality,
            method=4,
        )
    else:
        image.convert("RGBA" if has_alpha else "RGB").save(
            output,
            format="PNG",
            optimize=True,
        )
    return output.getvalue()


def downscale_image_bytes(
    image_bytes: bytes,
    media_type: str,
    *,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    max_side: int = MAX_IMAGE_SIDE,
    observed_sides: list[int] | None = None,
) -> tuple[bytes, str]:
    """Return request-sized bytes for one image.

    An image is re-encoded when *either* limit is exceeded — the longest
    side or the byte size — because providers reject on both independently
    and a small-pixel, high-byte PNG never trips the side check alone.

    ``max_side <= 0`` disables the side limit, matching the formatter field
    where 0 disables the cap; the byte limit still applies. Passing zero
    through to Pillow would reach ``thumbnail((0, 0))`` and raise
    ``ZeroDivisionError`` on an otherwise valid image.

    ``observed_sides`` collects the longest side of every image this call
    returns — the size the request will actually carry, not the source
    image's. A caller that has to pick a smaller rendition afterwards starts
    from the dimensions the provider really saw, so each round shrinks below
    the previous one instead of recomputing the same target from a source
    image that never changed.

    Images inside both limits, animated images, and anything the encoder
    cannot handle are returned unchanged: this can only improve the odds of
    a successful request, never make the payload worse.
    """

    def _emit(data: bytes, mtype: str) -> tuple[bytes, str]:
        """Record the longest side of what this request will carry.

        The width is read back from the bytes returned, not from the source
        image. After a resize the caller has to learn the size that was
        actually sent; recording the original dimensions made every later
        tighten recompute the same target from a 2000 px source, so the retry
        carried 1000 px over and over.
        """
        if observed_sides is not None:
            try:
                with Image.open(BytesIO(data)) as out:
                    observed_sides.append(max(out.size))
            except (
                Image.DecompressionBombError,
                OSError,
                UnidentifiedImageError,
                ValueError,
            ):
                pass
        return data, mtype

    try:
        with Image.open(BytesIO(image_bytes)) as opened:
            if getattr(opened, "n_frames", 1) > 1:
                return _emit(image_bytes, media_type)
            # Both limits decide, not just the long side: a 2000x2000 PNG is
            # well inside the pixel limit and still several megabytes, and
            # the provider rejects it on bytes. Judging the side alone left
            # such images untouched and the request over its inline budget.
            # ``max_bytes <= 0`` means "no byte limit", matching the
            # formatter field where 0 disables the cap.
            within_bytes = max_bytes <= 0 or len(image_bytes) <= max_bytes
            side_limited = max_side > 0
            within_side = not side_limited or max(opened.size) <= max_side
            if within_side and within_bytes:
                return _emit(image_bytes, media_type)
            opened.load()
            oriented = ImageOps.exif_transpose(opened) or opened
            has_alpha = (
                "A" in oriented.getbands() or "transparency" in oriented.info
            )
            target = (
                media_type
                if media_type in _RESCALABLE_MEDIA_TYPES
                else "image/png"
            )
            # A no-op when the side is already inside the limit, which is
            # the byte-only case this branch now also serves.
            if side_limited:
                oriented.thumbnail(
                    (max_side, max_side),
                    Image.Resampling.LANCZOS,
                )
            candidate = oriented
            # PNG has no quality knob, so every quality step would emit the
            # same bytes and pay another full deflate for it. Only reducing
            # the side shrinks a PNG.
            quality_steps: tuple[int | None, ...] = (
                (None,) if target == "image/png" else _QUALITY_STEPS
            )
            for _ in range(_MAX_REDUCTIONS):
                for quality in quality_steps:
                    encoded = _encode(candidate, target, has_alpha, quality)
                    if encoded and (
                        max_bytes <= 0 or len(encoded) <= max_bytes
                    ):
                        return _emit(encoded, target)
                candidate = candidate.resize(
                    (
                        max(1, candidate.width // 2),
                        max(1, candidate.height // 2),
                    ),
                    Image.Resampling.LANCZOS,
                )
    except (
        Image.DecompressionBombError,
        OSError,
        UnidentifiedImageError,
        ValueError,
    ):
        # Do not call ``_emit`` here: it re-opens the same bytes, so a
        # ``DecompressionBombError`` (or any failure that survives the first
        # ``Image.open``) raises a second time and escapes. Returning the
        # original payload untouched also means no dimensions are recorded,
        # which is correct — this call never inspected the image.
        return image_bytes, media_type
    return _emit(image_bytes, media_type)


def _encode_within_budget(
    image: Image.Image,
    media_type: str,
    has_alpha: bool,
    max_bytes: int,
) -> bytes | None:
    """Encode *image* under *max_bytes*, halving it at most ``_MAX_REDUCTIONS``.

    Returns the encoded image bytes, matching :func:`_encode`.
    """
    quality_steps: tuple[int | None, ...] = (
        (None,) if media_type == "image/png" else _QUALITY_STEPS
    )
    candidate = image
    for _ in range(_MAX_REDUCTIONS):
        for quality in quality_steps:
            encoded = _encode(candidate, media_type, has_alpha, quality)
            if encoded and (max_bytes <= 0 or len(encoded) <= max_bytes):
                return encoded
        if candidate.size == (1, 1):
            return None
        candidate = candidate.resize(
            (
                max(1, candidate.width // 2),
                max(1, candidate.height // 2),
            ),
            Image.Resampling.LANCZOS,
        )
    return None


def tile_image_bytes(
    image_bytes: bytes,
    media_type: str,
    *,
    max_side: int,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    max_total_bytes: int | None = None,
) -> list[tuple[bytes, str]] | None:
    """Cut a very tall image into consecutive tiles, or return ``None``.

    Shrinking a 2540x18410 screenshot to a 2576 px long edge keeps every
    pixel of the page and leaves the text at about 2 px — the request passes
    and the model answers as if it read something. Above a 3:1 aspect ratio,
    when the scaled short side would fall below :data:`_TILE_MIN_SHORT_SIDE`,
    the image is cut along its long side instead. Each tile stands on its own
    and is read at the provider's full resolution.

    ``max_total_bytes`` is the budget the whole group has to fit in. Tiles
    are only emitted when every one of them fits; a group that would exceed
    it is refused here, so the caller falls back to the single-image path.
    Cutting first and letting the per-request budget drop the oldest tiles
    later would send the second half of the page and silently lose the first.

    ``None`` means "not a tiling case", and the caller falls back to the
    ordinary downscale. Any failure to decide or encode also returns ``None``:
    this pass can only improve the odds of being understood, never make the
    request worse.
    """
    if max_side <= 0:
        return None
    created: Image.Image | None = None
    try:
        with Image.open(BytesIO(image_bytes)) as opened:
            if getattr(opened, "n_frames", 1) > 1:
                return None
            width, height = opened.size
            # EXIF orientation decides which side is displayed as height: a
            # JPEG stored 2000x9000 with orientation 6 shows as 9000x2000.
            # Deciding on the stored size tiled a landscape panorama and left
            # tiles 2000 px wide, while the model received the rotated image.
            if (
                opened.getexif().get(_EXIF_ORIENTATION)
                in _SWAPPED_ORIENTATIONS
            ):
                width, height = height, width
            long_side, short_side = max(width, height), min(width, height)
            if short_side <= 0 or long_side <= 0:
                return None
            # Only very tall images are tiled. A wide panorama shrunk to the
            # side limit is still legible at a glance, and cutting it would
            # change the message shape for no gain.
            if height <= width * _TILE_ASPECT_RATIO:
                return None
            if short_side * (max_side / long_side) >= _TILE_MIN_SHORT_SIDE:
                return None
            # Consecutive tiles overlap, so the step is shorter than a tile.
            # Counting with the raw side would understate the number of cuts:
            # 900x7700 at a 2576 px limit looks like 3 tiles and actually
            # produces 4.
            overlap = max(1, int(max_side * _TILE_OVERLAP_RATIO))
            step = max_side - overlap
            if step <= 0:
                return None
            count = (
                1 + math.ceil((long_side - max_side) / step)
                if long_side > max_side
                else 1
            )
            # Narrowing a vertical image to the side limit shortens it too, so
            # the raw count can exceed the cap while the post-narrowing count
            # fits: 2540x18410 at 1568 looks like 13 tiles before the width is
            # reduced and 8 after. Reject only when narrowing cannot help.
            will_narrow = height >= width and width > max_side
            if count < 2 or (count > _TILE_MAX_COUNT and not will_narrow):
                return None

            opened.load()
            oriented = ImageOps.exif_transpose(opened)
            if oriented is None:
                oriented = opened.copy()
            created = oriented
            width, height = oriented.size
            long_side, short_side = max(width, height), min(width, height)
            # The pixels win over the tag. If the two disagree — a tag that
            # does not match the stored frame — the decision is re-made on
            # what will actually be cut instead of on the tag's claim.
            if height <= width * _TILE_ASPECT_RATIO:
                return None
            if short_side * (max_side / long_side) >= _TILE_MIN_SHORT_SIDE:
                return None
            overlap = max(1, int(max_side * _TILE_OVERLAP_RATIO))
            step = max_side - overlap
            count = (
                1 + math.ceil((long_side - max_side) / step)
                if long_side > max_side
                else 1
            )
            vertical = height >= width
            will_narrow = vertical and width > max_side
            if (
                step <= 0
                or count < 2
                or (count > _TILE_MAX_COUNT and not will_narrow)
            ):
                return None
            if vertical and width > max_side:
                # Cutting only the long side leaves every tile as wide as the
                # source, which can exceed the provider's side limit on its
                # own: a 2000x9000 image at 1568 produced 2000x1568 tiles.
                # Narrow the source to the limit first, then cut.
                scaled = oriented.resize(
                    (max_side, max(1, round(height * max_side / width))),
                    Image.LANCZOS,
                )
                oriented.close()
                created = scaled
                oriented = scaled
                width, height = oriented.size
                long_side, short_side = max(width, height), min(width, height)
                # Narrowing removed height, so the number of cuts changes and
                # has to be re-checked against the tile cap.
                overlap = max(1, int(max_side * _TILE_OVERLAP_RATIO))
                step = max_side - overlap
                count = (
                    1 + math.ceil((long_side - max_side) / step)
                    if long_side > max_side
                    else 1
                )
                if step <= 0 or count < 2 or count > _TILE_MAX_COUNT:
                    return None
            target = (
                media_type
                if media_type in _RESCALABLE_MEDIA_TYPES
                else "image/png"
            )
            has_alpha = (
                "A" in oriented.getbands() or "transparency" in oriented.info
            )
            tiles: list[tuple[bytes, str]] = []
            total_bytes = 0
            start = 0
            while start < long_side:
                end = min(long_side, start + max_side)
                box = (
                    (0, start, width, end)
                    if vertical
                    else (start, 0, end, height)
                )
                piece = oriented.crop(box)
                try:
                    encoded = _encode_within_budget(
                        piece,
                        target,
                        has_alpha,
                        max_bytes,
                    )
                finally:
                    piece.close()
                if encoded is None:
                    return None
                total_bytes += len(encoded)
                if (
                    max_total_bytes is not None
                    and total_bytes > max_total_bytes
                ):
                    return None
                tiles.append((encoded, target))
                if end >= long_side:
                    break
                start = max(0, end - overlap)
            return tiles
    except (
        Image.DecompressionBombError,
        OSError,
        UnidentifiedImageError,
        ValueError,
    ):
        return None
    finally:
        if created is not None:
            created.close()


def _rescale_source(
    source_data: str,
    media_type: str,
    *,
    max_bytes: int,
    max_side: int,
    observed_sides: list[int] | None = None,
) -> tuple[str, str] | None:
    """Rescale one base64 payload.

    Returns ``(data, media_type)``, or ``None`` meaning "leave it alone".
    The media type belongs to the result because re-encoding can change the
    format: a static GIF is outside :data:`_RESCALABLE_MEDIA_TYPES`, so it is
    written out as PNG. Returning only the bytes would leave the block
    declaring ``image/gif`` for a PNG payload, and the provider would reject
    the request for a second time — for a MIME mismatch instead of a size
    overrun.
    """
    if not source_data or not media_type.startswith("image/"):
        return None
    try:
        raw = base64.b64decode(source_data, validate=True)
    except (ValueError, TypeError):
        return None
    scaled, scaled_type = downscale_image_bytes(
        raw,
        media_type,
        max_bytes=max_bytes,
        max_side=max_side,
        observed_sides=observed_sides,
    )
    if scaled == raw and scaled_type == media_type:
        return None
    return base64.b64encode(scaled).decode("ascii"), scaled_type


def _tile_source(
    data: str,
    media_type: str,
    *,
    max_bytes: int,
    max_side: int,
    max_total_bytes: int | None = None,
) -> list[tuple[bytes, str]] | None:
    """Decode one base64 payload and tile it, or return ``None``."""
    if not data or not media_type.startswith("image/"):
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, TypeError):
        return None
    return tile_image_bytes(
        raw,
        media_type,
        max_side=max_side,
        max_bytes=max_bytes,
        max_total_bytes=max_total_bytes,
    )


def _encoded_long_side(data: bytes) -> int | None:
    """Longest side of an encoded image, read from its header."""
    try:
        with Image.open(BytesIO(data)) as image:
            return max(image.size)
    except (OSError, ValueError, UnidentifiedImageError):
        return None


def _record_tile_sides(
    tiles: list[tuple[bytes, str]],
    observed_sides: list[int] | None,
) -> None:
    """Record what each tile actually looks like on the wire.

    Without this the request looks like it carried no re-encodable image
    (the tiling branch returns before the single-image path runs), and a
    provider that rejects the sizes skips the shrink retry as pointless.
    """
    if observed_sides is None:
        return
    for data, _media_type in tiles:
        side = _encoded_long_side(data)
        if side is not None:
            observed_sides.append(side)


def _rescale_block(
    block: Any,
    *,
    max_bytes: int,
    max_side: int,
    max_total_bytes: int | None = None,
    observed_sides: list[int] | None = None,
) -> list[Any] | None:
    """Rescale one base64 image block.

    Returns the replacement blocks, or ``None`` when nothing changed. A tall
    image produces several blocks instead of one, so the caller splices the
    returned list in place rather than assigning a single value.
    """
    if isinstance(block, dict):
        if block.get("type") not in ("data", "image"):
            return None
        source = block.get("source")
        if not isinstance(source, dict) or source.get("type") != "base64":
            return None
        data = str(source.get("data") or "")
        media_type = str(source.get("media_type") or "")
        tiles = _tile_source(
            data,
            media_type,
            max_bytes=max_bytes,
            max_side=max_side,
            max_total_bytes=max_total_bytes,
        )
        if tiles is not None:
            _record_tile_sides(tiles, observed_sides)
            group = f"qwenpaw-tile:{id(block)}"
            base_id = block.get("id")
            return [
                {
                    **block,
                    # A block id identifies one block. Every tile inherits the
                    # source's id if it is left alone, and a consumer that
                    # resolves blocks by id then points every reference at the
                    # first tile. Derive a stable id per piece instead.
                    **({"id": f"{base_id}:tile:{index}"} if base_id else {}),
                    "name": f"{group}:{index}",
                    "source": {
                        **source,
                        "data": base64.b64encode(tile).decode("ascii"),
                        "media_type": tile_type,
                    },
                }
                for index, (tile, tile_type) in enumerate(tiles)
            ]
        replaced = _rescale_source(
            data,
            media_type,
            max_bytes=max_bytes,
            max_side=max_side,
            observed_sides=observed_sides,
        )
        if replaced is None:
            return None
        source["data"], source["media_type"] = replaced
        return [block]

    if isinstance(block, DataBlock):
        source = block.source
        if not isinstance(source, Base64Source):
            return None
        data = str(source.data or "")
        media_type = str(source.media_type or "")
        tiles = _tile_source(
            data,
            media_type,
            max_bytes=max_bytes,
            max_side=max_side,
            max_total_bytes=max_total_bytes,
        )
        if tiles is not None:
            _record_tile_sides(tiles, observed_sides)
            group = f"qwenpaw-tile:{id(block)}"
            base_id = getattr(block, "id", None)
            return [
                block.model_copy(
                    update={
                        # Same reason as the dict branch: a shared id makes
                        # every reference resolve to the first tile.
                        **(
                            {"id": f"{base_id}:tile:{index}"}
                            if base_id
                            else {}
                        ),
                        "name": f"{group}:{index}",
                        "source": Base64Source(
                            data=base64.b64encode(tile).decode("ascii"),
                            media_type=tile_type,
                        ),
                    },
                )
                for index, (tile, tile_type) in enumerate(tiles)
            ]
        replaced = _rescale_source(
            data,
            media_type,
            max_bytes=max_bytes,
            max_side=max_side,
            observed_sides=observed_sides,
        )
        if replaced is None:
            return None
        data, new_media_type = replaced
        block.source = Base64Source(data=data, media_type=new_media_type)
        return [block]
    return None


def _block_media_size(item: Any) -> int:
    """Inline-media bytes of one block, or 0 when it carries none."""
    source = (
        item.get("source")
        if isinstance(item, dict)
        else getattr(item, "source", None)
    )
    size = inline_media_size(source)
    return size if size is not None else 0


def _sum_media_sizes(value: Any) -> int:
    """Inline-media bytes anywhere under *value*.

    Used to reserve what the rest of the request already spends, so a tiled
    group is cut against the room left for it rather than the whole budget.
    Measuring only this image would let another image arrive afterwards and
    push the group over the budget, where the formatter drops its oldest
    tiles and sends the remainder.
    """
    if isinstance(value, list):
        total = 0
        for item in value:
            total += _block_media_size(item)
            total += _sum_media_sizes(item)
        return total
    if isinstance(value, dict):
        return sum(
            _sum_media_sizes(value.get(key)) for key in ("content", "output")
        )
    total = 0
    for attribute in ("content", "output"):
        nested = getattr(value, attribute, None)
        if isinstance(nested, list):
            total += _sum_media_sizes(nested)
    return total


def _replacement_media_bytes(blocks: list[Any]) -> int:
    """Media bytes one replacement block list will carry."""
    return sum(_block_media_size(block) for block in blocks)


def _rescale_value(
    value: Any,
    *,
    max_bytes: int,
    max_side: int,
    max_total_bytes: int | None = None,
    remaining: list[int] | None = None,
    observed_sides: list[int] | None = None,
) -> int:
    """Recursively rescale base64 images in messages and tool results.

    Counts source images, not emitted blocks: one screenshot cut into three
    tiles is still one image on the request's ledger.

    ``remaining`` holds the media budget left after everything already
    rescaled, in a one-element list so recursive calls share it. It is
    updated on every replacement: a second tall image has to be cut against
    what the first one actually became, not against the source image it
    replaced.
    """
    if isinstance(value, list):
        total = 0
        index = 0
        while index < len(value):
            item = value[index]
            own = _block_media_size(item)
            group_budget = max_total_bytes
            if max_total_bytes is not None and remaining is not None:
                # Cut against the room this image has after the rest of the
                # request, including the tiles an earlier image became.
                group_budget = max(0, remaining[0] + own)
            replacement = _rescale_block(
                item,
                max_bytes=max_bytes,
                max_side=max_side,
                max_total_bytes=group_budget,
                observed_sides=observed_sides,
            )
            if replacement is None:
                total += _rescale_value(
                    item,
                    max_bytes=max_bytes,
                    max_side=max_side,
                    max_total_bytes=max_total_bytes,
                    remaining=remaining,
                    observed_sides=observed_sides,
                )
                index += 1
            else:
                if remaining is not None:
                    remaining[0] -= _replacement_media_bytes(replacement) - own
                value[index : index + 1] = replacement
                total += 1
                index += len(replacement)
        return total

    if isinstance(value, dict):
        return sum(
            _rescale_value(
                value.get(key),
                max_bytes=max_bytes,
                max_side=max_side,
                max_total_bytes=max_total_bytes,
                remaining=remaining,
                observed_sides=observed_sides,
            )
            for key in ("content", "output")
        )

    total = 0
    for attribute in ("content", "output"):
        nested = getattr(value, attribute, None)
        if isinstance(nested, list):
            total += _rescale_value(
                nested,
                max_bytes=max_bytes,
                max_side=max_side,
                max_total_bytes=max_total_bytes,
                remaining=remaining,
                observed_sides=observed_sides,
            )
    return total


def downscale_oversized_images(
    msgs: Any,
    *,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    max_side: int = MAX_IMAGE_SIDE,
    max_total_bytes: int | None = None,
    observed_sides: list[int] | None = None,
) -> int:
    """Rescale oversized images on a request copy. Returns the count changed.

    The two limits are passed in rather than read from module constants so a
    provisioned formatter and this pass cannot disagree about what fits.
    ``max_total_bytes`` is the per-request media budget; a tiled image is only
    cut when all of its tiles fit inside it.

    ``observed_sides`` collects the longest side of every image inspected,
    including the ones that already fit, so a caller that has to choose a
    smaller rendition afterwards knows what the provider was looking at.
    """
    remaining = None
    if max_total_bytes is not None:
        remaining = [max_total_bytes - _sum_media_sizes(msgs)]
    return _rescale_value(
        msgs,
        max_bytes=max_bytes,
        max_side=max_side,
        max_total_bytes=max_total_bytes,
        remaining=remaining,
        observed_sides=observed_sides,
    )


async def downscale_oversized_images_async(
    msgs: Any,
    *,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    max_side: int = MAX_IMAGE_SIDE,
    max_total_bytes: int | None = None,
    observed_sides: list[int] | None = None,
) -> int:
    """Rescale a request copy without blocking the event loop.

    Decoding, resizing and re-encoding a single 13 MB PNG takes about a
    second, which is long enough to stall every other request served by the
    same loop. The work therefore runs in a worker thread, after the caller
    has already dropped the media this request will not send.
    """
    return await run_sync_io(
        downscale_oversized_images,
        msgs,
        max_bytes=max_bytes,
        max_side=max_side,
        max_total_bytes=max_total_bytes,
        observed_sides=observed_sides,
    )


__all__ = [
    "MAX_IMAGE_SIDE",
    "downscale_image_bytes",
    "downscale_oversized_images",
    "downscale_oversized_images_async",
]
