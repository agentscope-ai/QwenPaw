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
import copy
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
        # A 1-bit or indexed PNG is already far smaller than its RGB
        # conversion. Converting unconditionally made a 596-byte 1-bit
        # screenshot grow to 1,489 bytes when a retry shrank its side, so a
        # smaller request could carry more bytes than the one it replaced.
        # Keep modes PNG can encode directly; convert only the rest.
        png_image = image
        if image.mode not in ("1", "L", "LA", "P", "RGB", "RGBA"):
            png_image = image.convert("RGBA" if has_alpha else "RGB")
        png_image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def downscale_image_bytes(
    image_bytes: bytes,
    media_type: str,
    *,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    max_side: int = MAX_IMAGE_SIDE,
    max_output_bytes: int | None = None,
    max_output_pixels: int | None = None,
    observed_sides: list[int] | None = None,
    observed_pixels: list[int] | None = None,
    observed_bytes: list[int] | None = None,
) -> tuple[bytes, str]:
    """Return request-sized bytes for one image.

    An image is re-encoded when *either* limit is exceeded — the longest
    side or the byte size — because providers reject on both independently
    and a small-pixel, high-byte PNG never trips the side check alone.

    ``max_side <= 0`` disables the side limit, matching the formatter field
    where 0 disables the cap; the byte limit still applies. Passing zero
    through to Pillow would reach ``thumbnail((0, 0))`` and raise
    ``ZeroDivisionError`` on an otherwise valid image.

    ``max_output_bytes`` and ``max_output_pixels`` are the room left for this
    image in the whole request. They are used on a retry so the single-image
    fallback cannot re-encode a tiny indexed PNG into a larger RGB one and
    send more data than the refused request.

    ``observed_sides`` collects the longest side of every image this call
    returns — the size the request will actually carry, not the source
    image's. A caller that has to pick a smaller rendition afterwards starts
    from the dimensions the provider really saw, so each round shrinks below
    the previous one instead of recomputing the same target from a source
    image that never changed. ``observed_pixels`` and ``observed_bytes``
    record the same emitted image's pixel count and raw payload size; a
    retry uses their sums as the previous request's budget, so a smaller
    side limit cannot silently turn one image into a larger tiled payload.

    Images inside both limits, animated images, and anything the encoder
    cannot handle are returned unchanged: this can only improve the odds of
    a successful request, never make the payload worse.
    """

    def _emit(data: bytes, mtype: str) -> tuple[bytes, str]:
        """Record the geometry and payload of what this request will carry.

        The dimensions are read back from the bytes returned, not from the
        source image. After a resize the caller has to learn the size that
        was actually sent; recording the original dimensions made every later
        tighten recompute the same target from a 2000 px source, so the retry
        carried 1000 px over and over. The total counts let a retry compare
        whole-request output instead of only one image's side.
        """
        if observed_bytes is not None:
            observed_bytes.append(len(data))
        if observed_sides is not None or observed_pixels is not None:
            try:
                with Image.open(BytesIO(data)) as out:
                    width, height = out.size
                    if observed_sides is not None:
                        observed_sides.append(max(width, height))
                    if observed_pixels is not None:
                        observed_pixels.append(width * height)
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
            width, height = opened.size
            within_bytes = max_bytes <= 0 or len(image_bytes) <= max_bytes
            within_total_bytes = (
                max_output_bytes is None
                or len(image_bytes) <= max_output_bytes
            )
            within_total_pixels = (
                max_output_pixels is None
                or width * height <= max_output_pixels
            )
            side_limited = max_side > 0
            within_side = not side_limited or max(width, height) <= max_side
            if (
                within_side
                and within_bytes
                and within_total_bytes
                and within_total_pixels
            ):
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
            best_data: bytes | None = None
            best_size = len(image_bytes)
            for _ in range(_MAX_REDUCTIONS):
                candidate_pixels = candidate.width * candidate.height
                for quality in quality_steps:
                    encoded = _encode(candidate, target, has_alpha, quality)
                    if not encoded:
                        continue
                    if best_data is None or len(encoded) < best_size:
                        best_data = encoded
                        best_size = len(encoded)
                    if 0 < max_bytes < len(encoded):
                        continue
                    if (
                        max_output_bytes is not None
                        and len(encoded) > max_output_bytes
                    ):
                        continue
                    if (
                        max_output_pixels is not None
                        and candidate_pixels > max_output_pixels
                    ):
                        continue
                    return _emit(encoded, target)
                candidate = candidate.resize(
                    (
                        max(1, candidate.width // 2),
                        max(1, candidate.height // 2),
                    ),
                    Image.Resampling.LANCZOS,
                )
            # No candidate met every cap. Returning the original replayed
            # more bytes than the retry was allowed to send; returning the
            # smallest candidate is at least a reduction, and a candidate
            # larger than the original is never an improvement.
            if best_data is not None and best_size < len(image_bytes):
                return _emit(best_data, target)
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


def tile_image_bytes(  # pylint: disable=too-many-return-statements,too-many-branches,too-many-statements
    image_bytes: bytes,
    media_type: str,
    *,
    max_side: int,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    max_total_bytes: int | None = None,
    max_total_pixels: int | None = None,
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
    ``max_total_pixels`` applies the same rule to the group's pixel count:
    a retry may lower the side limit and turn a refused single image into
    several tiles whose combined pixels are larger than the image the
    provider just rejected. That retry is worse, not smaller, and falls back
    to the single-image path.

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
            long_side, short_side = max(width, height), min(width, height)
            if short_side <= 0 or long_side <= 0:
                return None
            # Neither orientation can need a cut: the longest side fits, or
            # the stored shape is not tall enough to become a tall image when
            # EXIF swaps the axes. Return before reading EXIF so a small
            # landscape PNG is not fully decoded just to decide it needs no
            # tiling.
            if long_side <= max_side:
                return None
            if long_side <= short_side * _TILE_ASPECT_RATIO:
                return None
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
            will_narrow = max_side < width <= height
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
            total_pixels = 0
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
                    total_pixels += piece.width * piece.height
                    if (
                        max_total_pixels is not None
                        and total_pixels > max_total_pixels
                    ):
                        return None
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
    max_output_bytes: int | None = None,
    max_output_pixels: int | None = None,
    observed_sides: list[int] | None = None,
    observed_pixels: list[int] | None = None,
    observed_bytes: list[int] | None = None,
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
        max_output_bytes=max_output_bytes,
        max_output_pixels=max_output_pixels,
        observed_sides=observed_sides,
        observed_pixels=observed_pixels,
        observed_bytes=observed_bytes,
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
    max_total_pixels: int | None = None,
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
        max_total_pixels=max_total_pixels,
    )


def _record_tile_sides(
    tiles: list[tuple[bytes, str]],
    observed_sides: list[int] | None,
    observed_pixels: list[int] | None = None,
    observed_bytes: list[int] | None = None,
) -> None:
    """Record what each tile actually looks like on the wire.

    Without this the request looks like it carried no re-encodable image
    (the tiling branch returns before the single-image path runs), and a
    provider that rejects the sizes skips the shrink retry as pointless.
    The per-tile payload and pixel counts feed the same whole-request
    comparison as the single-image path.
    """
    if (
        observed_sides is None
        and observed_pixels is None
        and observed_bytes is None
    ):
        return
    for data, _media_type in tiles:
        if observed_bytes is not None:
            observed_bytes.append(len(data))
        if observed_sides is None and observed_pixels is None:
            continue
        try:
            with Image.open(BytesIO(data)) as image:
                width, height = image.size
                if observed_sides is not None:
                    observed_sides.append(max(width, height))
                if observed_pixels is not None:
                    observed_pixels.append(width * height)
        except (OSError, ValueError, UnidentifiedImageError):
            continue


def _rescale_block(  # pylint: disable=too-many-return-statements
    block: Any,
    *,
    max_bytes: int,
    max_side: int,
    max_total_bytes: int | None = None,
    max_total_pixels: int | None = None,
    retry_budget: bool = False,
    enforce_total_caps: bool = True,
    dedup_media: bool = False,
    observed_sides: list[int] | None = None,
    observed_pixels: list[int] | None = None,
    observed_bytes: list[int] | None = None,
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
        tiles = (
            None
            if retry_budget
            else _tile_source(
                data,
                media_type,
                max_bytes=max_bytes,
                max_side=max_side,
                max_total_bytes=max_total_bytes,
                max_total_pixels=max_total_pixels,
            )
        )
        if tiles is not None:
            _record_tile_sides(
                tiles,
                observed_sides,
                observed_pixels,
                observed_bytes,
            )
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
        # On a retry the group budget is the room left for this image. It is
        # conservative because the total was measured before provider dedup,
        # but the final formatted payload is verified after dedup and falls
        # back to dropping media if even these caps cannot be met.
        replaced = _rescale_source(
            data,
            media_type,
            max_bytes=max_bytes,
            max_side=max_side,
            max_output_bytes=(max_total_bytes if enforce_total_caps else None),
            max_output_pixels=(
                max_total_pixels if enforce_total_caps else None
            ),
            observed_sides=observed_sides,
            observed_pixels=observed_pixels,
            observed_bytes=observed_bytes,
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
        tiles = (
            None
            if retry_budget
            else _tile_source(
                data,
                media_type,
                max_bytes=max_bytes,
                max_side=max_side,
                max_total_bytes=max_total_bytes,
                max_total_pixels=max_total_pixels,
            )
        )
        if tiles is not None:
            _record_tile_sides(
                tiles,
                observed_sides,
                observed_pixels,
                observed_bytes,
            )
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
            max_output_bytes=(max_total_bytes if enforce_total_caps else None),
            max_output_pixels=(
                max_total_pixels if enforce_total_caps else None
            ),
            observed_sides=observed_sides,
            observed_pixels=observed_pixels,
            observed_bytes=observed_bytes,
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


def _block_media_identity(item: Any) -> tuple[str, str] | None:
    """Identity of one inline image, matching the provider's dedup key."""
    source = (
        item.get("source")
        if isinstance(item, dict)
        else getattr(item, "source", None)
    )
    data = (
        source.get("data")
        if isinstance(source, dict)
        else getattr(source, "data", None)
    )
    if not isinstance(data, str) or not data:
        return None
    media_type = (
        source.get("media_type")
        if isinstance(source, dict)
        else getattr(source, "media_type", "")
    ) or ""
    return (str(media_type), data)


def _unique_media_metrics(
    value: Any,
) -> dict[tuple[str, str], tuple[int, int]]:
    """Return unique inline image (bytes, pixels) keyed by source identity."""
    metrics: dict[tuple[str, str], tuple[int, int]] = {}
    seen: set[int] = set()

    def walk(node: Any) -> None:
        if node is None or isinstance(node, (str, bytes)):
            return
        node_id = id(node)
        if node_id in seen:
            return
        seen.add(node_id)
        if isinstance(node, list):
            for item in node:
                key = _block_media_identity(item)
                if (
                    key is not None
                    and _is_image_block(item)
                    and key not in metrics
                ):
                    metrics[key] = (
                        _block_media_size(item),
                        _block_media_pixels(item),
                    )
                walk(item)
            return
        if isinstance(node, dict):
            for name in ("content", "output"):
                walk(node.get(name))
            return
        for attribute in ("content", "output"):
            walk(getattr(node, attribute, None))

    walk(value)
    return metrics


def _media_shares(
    metrics: dict[tuple[str, str], tuple[int, int]],
    total_bytes: int | None,
    total_pixels: int | None,
) -> tuple[dict[tuple[str, str], int], dict[tuple[str, str], int]]:
    """Allocate a whole-request cap across unique source identities.

    Proportional to the source's own size keeps a large duplicate from
    consuming the room a different image needs, and does not depend on the
    order occurrences appear in the message.
    """
    byte_total = sum(item[0] for item in metrics.values())
    pixel_total = sum(item[1] for item in metrics.values())
    byte_shares: dict[tuple[str, str], int] = {}
    pixel_shares: dict[tuple[str, str], int] = {}
    if total_bytes is not None and byte_total > 0:
        for key, (own_bytes, _own_pixels) in metrics.items():
            byte_shares[key] = max(1, total_bytes * own_bytes // byte_total)
    if total_pixels is not None and pixel_total > 0:
        for key, (_own_bytes, own_pixels) in metrics.items():
            pixel_shares[key] = max(
                1,
                total_pixels * own_pixels // pixel_total,
            )
    return byte_shares, pixel_shares


def _is_image_block(item: Any) -> bool:
    """Whether one inline block carries an image."""
    source = (
        item.get("source")
        if isinstance(item, dict)
        else getattr(item, "source", None)
    )
    media_type = (
        source.get("media_type")
        if isinstance(source, dict)
        else getattr(source, "media_type", "")
    ) or ""
    return str(media_type).startswith("image/")


def _sum_media_sizes(
    value: Any,
    seen: set | None = None,
    *,
    image_only: bool = False,
) -> int:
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
            key = _block_media_identity(item)
            if seen is not None and key is not None:
                if key in seen:
                    continue
                seen.add(key)
            if not image_only or _is_image_block(item):
                total += _block_media_size(item)
            total += _sum_media_sizes(item, seen, image_only=image_only)
        return total
    if isinstance(value, dict):
        return sum(
            _sum_media_sizes(value.get(key), seen, image_only=image_only)
            for key in ("content", "output")
        )
    total = 0
    for attribute in ("content", "output"):
        nested = getattr(value, attribute, None)
        if isinstance(nested, list):
            total += _sum_media_sizes(
                nested,
                seen,
                image_only=image_only,
            )
    return total


def _replacement_media_bytes(blocks: list[Any]) -> int:
    """Media bytes one replacement block list will carry."""
    return sum(_block_media_size(block) for block in blocks)


def _block_media_pixels(item: Any) -> int:
    """Pixel count of one inline image block, or 0 when it has none.

    Only base64 sources are decoded: those are the blocks the tiling path can
    multiply. A remote URL is forwarded verbatim and cannot be cut here.
    """
    source = (
        item.get("source")
        if isinstance(item, dict)
        else getattr(item, "source", None)
    )
    data = (
        source.get("data")
        if isinstance(source, dict)
        else getattr(source, "data", None)
    )
    if not isinstance(data, str) or not data:
        return 0
    try:
        raw = base64.b64decode(data, validate=True)
        with Image.open(BytesIO(raw)) as image:
            width, height = image.size
    except (
        Image.DecompressionBombError,
        OSError,
        UnidentifiedImageError,
        ValueError,
    ):
        return 0
    return width * height


def _sum_media_pixels(value: Any, seen: set | None = None) -> int:
    """Pixel count of every inline image under *value*.

    Mirrors :func:`_sum_media_sizes` so the retry cap accounts for the whole
    request, not just the image that happened to be cut.
    """
    if isinstance(value, list):
        total = 0
        for item in value:
            key = _block_media_identity(item)
            if seen is not None and key is not None:
                if key in seen:
                    continue
                seen.add(key)
            total += _block_media_pixels(item)
            total += _sum_media_pixels(item, seen)
        return total
    if isinstance(value, dict):
        return sum(
            _sum_media_pixels(value.get(key), seen)
            for key in ("content", "output")
        )
    total = 0
    for attribute in ("content", "output"):
        nested = getattr(value, attribute, None)
        if isinstance(nested, list):
            total += _sum_media_pixels(nested, seen)
    return total


def _replacement_media_pixels(blocks: list[Any]) -> int:
    """Pixels one replacement block list will carry."""
    return sum(_block_media_pixels(block) for block in blocks)


def _rescale_value(
    value: Any,
    *,
    max_bytes: int,
    max_side: int,
    max_total_bytes: int | None = None,
    max_total_pixels: int | None = None,
    retry_budget: bool = False,
    enforce_total_caps: bool = True,
    dedup_media: bool = False,
    media_cache: dict[tuple[str, str], list[Any] | None] | None = None,
    byte_shares: dict[tuple[str, str], int] | None = None,
    pixel_shares: dict[tuple[str, str], int] | None = None,
    remaining: list[int] | None = None,
    pixel_remaining: list[int] | None = None,
    observed_sides: list[int] | None = None,
    observed_pixels: list[int] | None = None,
    observed_bytes: list[int] | None = None,
) -> int:
    """Recursively rescale base64 images in messages and tool results.

    Counts source images, not emitted blocks: one screenshot cut into three
    tiles is still one image on the request's ledger.

    ``remaining`` holds the media budget left after everything already
    rescaled, in a one-element list so recursive calls share it. It is
    updated on every replacement: a second tall image has to be cut against
    what the first one actually became, not against the source image it
    replaced. ``pixel_remaining`` is the same ledger for the retry's total
    pixel cap.
    """
    if isinstance(value, list):
        total = 0
        index = 0
        while index < len(value):
            item = value[index]
            key = (
                _block_media_identity(item)
                if dedup_media and media_cache is not None
                else None
            )
            if (
                key is not None
                and media_cache is not None
                and key in media_cache
            ):
                cached = media_cache[key]
                if cached is None:
                    index += 1
                    continue
                clone = copy.deepcopy(cached)
                value[index : index + 1] = clone
                total += 1
                index += len(clone)
                continue
            own = _block_media_size(item)
            own_pixels = (
                _block_media_pixels(item)
                if max_total_pixels is not None
                else 0
            )
            group_budget = max_total_bytes
            if (
                key is not None
                and byte_shares is not None
                and key in byte_shares
            ):
                group_budget = byte_shares[key]
            elif max_total_bytes is not None and remaining is not None:
                # Cut against the room this image has after the rest of the
                # request, including the tiles an earlier image became.
                group_budget = max(0, remaining[0] + own)
            group_pixel_budget = max_total_pixels
            if (
                key is not None
                and pixel_shares is not None
                and key in pixel_shares
            ):
                group_pixel_budget = pixel_shares[key]
            elif max_total_pixels is not None and pixel_remaining is not None:
                group_pixel_budget = max(0, pixel_remaining[0] + own_pixels)
            replacement = _rescale_block(
                item,
                max_bytes=max_bytes,
                max_side=max_side,
                max_total_bytes=group_budget,
                max_total_pixels=group_pixel_budget,
                retry_budget=retry_budget,
                enforce_total_caps=enforce_total_caps,
                observed_sides=observed_sides,
                observed_pixels=observed_pixels,
                observed_bytes=observed_bytes,
            )
            if replacement is None:
                if key is not None and media_cache is not None:
                    media_cache[key] = None
                total += _rescale_value(
                    item,
                    max_bytes=max_bytes,
                    max_side=max_side,
                    max_total_bytes=max_total_bytes,
                    max_total_pixels=max_total_pixels,
                    retry_budget=retry_budget,
                    enforce_total_caps=enforce_total_caps,
                    dedup_media=dedup_media,
                    media_cache=media_cache,
                    byte_shares=byte_shares,
                    pixel_shares=pixel_shares,
                    remaining=remaining,
                    pixel_remaining=pixel_remaining,
                    observed_sides=observed_sides,
                    observed_pixels=observed_pixels,
                    observed_bytes=observed_bytes,
                )
                index += 1
            else:
                if key is not None and media_cache is not None:
                    media_cache[key] = replacement
                if remaining is not None:
                    remaining[0] -= _replacement_media_bytes(replacement) - own
                if pixel_remaining is not None:
                    pixel_remaining[0] -= (
                        _replacement_media_pixels(replacement) - own_pixels
                    )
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
                max_total_pixels=max_total_pixels,
                retry_budget=retry_budget,
                enforce_total_caps=enforce_total_caps,
                dedup_media=dedup_media,
                media_cache=media_cache,
                byte_shares=byte_shares,
                pixel_shares=pixel_shares,
                remaining=remaining,
                pixel_remaining=pixel_remaining,
                observed_sides=observed_sides,
                observed_pixels=observed_pixels,
                observed_bytes=observed_bytes,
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
                max_total_pixels=max_total_pixels,
                retry_budget=retry_budget,
                enforce_total_caps=enforce_total_caps,
                dedup_media=dedup_media,
                media_cache=media_cache,
                byte_shares=byte_shares,
                pixel_shares=pixel_shares,
                remaining=remaining,
                pixel_remaining=pixel_remaining,
                observed_sides=observed_sides,
                observed_pixels=observed_pixels,
                observed_bytes=observed_bytes,
            )
    return total


def downscale_oversized_images(
    msgs: Any,
    *,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    max_side: int = MAX_IMAGE_SIDE,
    max_total_bytes: int | None = None,
    max_total_pixels: int | None = None,
    cumulative_total_bytes: int | None = None,
    retry_budget: bool = False,
    enforce_total_caps: bool = True,
    dedup_media: bool = False,
    observed_sides: list[int] | None = None,
    observed_pixels: list[int] | None = None,
    observed_bytes: list[int] | None = None,
) -> int:
    """Rescale oversized images on a request copy. Returns the count changed.

    The two limits are passed in rather than read from module constants so a
    provisioned formatter and this pass cannot disagree about what fits.
    ``max_total_bytes`` is the per-request media budget; a tiled image is only
    cut when all of its tiles fit inside it. ``max_total_pixels`` is the same
    whole-request cap in pixels, used by a retry that must not grow the
    payload it is replacing. ``retry_budget`` disables tiling on that retry:
    a smaller side can split one image into a larger group, while a
    single-image downscale reduces both measured quantities.
    ``dedup_media`` makes identical sources share one scaled rendition and
    one budget entry, matching the provider's dedup key; without it, earlier
    copies consume the budget and later copies are encoded at another size.

    ``observed_sides`` collects the longest side of every image inspected,
    including the ones that already fit, so a caller that has to choose a
    smaller rendition afterwards knows what the provider was looking at.
    ``observed_pixels`` and ``observed_bytes`` collect the matching geometry
    and payload totals for the whole request.
    """
    byte_seen = set() if dedup_media else None
    pixel_seen = set() if dedup_media else None
    remaining = None
    if max_total_bytes is not None:
        remaining = [
            max_total_bytes
            - _sum_media_sizes(
                msgs,
                seen=byte_seen,
                image_only=retry_budget,
            ),
        ]
    pixel_remaining = None
    if max_total_pixels is not None:
        pixel_remaining = [
            max_total_pixels - _sum_media_pixels(msgs, seen=pixel_seen),
        ]
    media_cache = {} if dedup_media else None
    unique_media = len(_unique_media_metrics(msgs)) if dedup_media else 0
    enforce_total_caps = retry_budget and (
        not dedup_media or unique_media <= 1
    )
    byte_shares = None
    pixel_shares = None
    if dedup_media and retry_budget:
        byte_shares, pixel_shares = _media_shares(
            _unique_media_metrics(msgs),
            max_total_bytes,
            max_total_pixels,
        )
    total = _rescale_value(
        msgs,
        max_bytes=max_bytes,
        max_side=max_side,
        max_total_bytes=max_total_bytes,
        max_total_pixels=max_total_pixels,
        retry_budget=retry_budget,
        enforce_total_caps=enforce_total_caps,
        dedup_media=dedup_media,
        media_cache=media_cache,
        byte_shares=byte_shares,
        pixel_shares=pixel_shares,
        remaining=remaining,
        pixel_remaining=pixel_remaining,
        observed_sides=observed_sides,
        observed_pixels=observed_pixels,
        observed_bytes=observed_bytes,
    )
    if not (retry_budget and dedup_media and unique_media > 1):
        return total
    if max_total_bytes is None and max_total_pixels is None:
        return total

    def _over_budget() -> bool:
        # The retry budget is measured in image bytes: the formatter's
        # refused totals exclude a PDF or other non-image block. The
        # cumulative request budget is also checked against the images that
        # survive it; a PDF the formatter will cull must not drive image
        # shrinking. Folding that PDF into either denominator shrinks two
        # distinct images until their marks disappear and dedup merges them.
        if (
            max_total_bytes is not None
            and _sum_media_sizes(
                msgs,
                seen=set(),
                image_only=True,
            )
            > max_total_bytes
        ):
            return True
        if (
            max_total_pixels is not None
            and _sum_media_pixels(msgs, seen=set()) > max_total_pixels
        ):
            return True
        return (
            cumulative_total_bytes is not None
            and _sum_media_sizes(msgs, seen=set(), image_only=True)
            > cumulative_total_bytes
        )

    # The formatter applies its cumulative budget after this pass and drops
    # images before the formatter-level re-shrink can see them. Shrink the
    # candidates here, before that deletion, using the whole budget rather
    # than a fixed per-image share. Re-running the pass from the already
    # scaled copy also lets one image use the room another image released.
    # Do not stop after a fixed number of rounds: a candidate can grow at
    # one side and fit at the next, so the boundary itself moves.
    side = max_side
    while _over_budget() and side > 1:
        side = max(1, side // 2)
        for observed in (
            observed_sides,
            observed_pixels,
            observed_bytes,
        ):
            if observed is not None:
                del observed[:]
        _rescale_value(
            msgs,
            max_bytes=max_bytes,
            max_side=side,
            max_total_bytes=None,
            max_total_pixels=None,
            retry_budget=True,
            enforce_total_caps=False,
            dedup_media=True,
            media_cache={},
            byte_shares=None,
            pixel_shares=None,
            remaining=None,
            pixel_remaining=None,
            observed_sides=observed_sides,
            observed_pixels=observed_pixels,
            observed_bytes=observed_bytes,
        )
    return total


async def downscale_oversized_images_async(
    msgs: Any,
    *,
    max_bytes: int = MAX_INLINE_MEDIA_BYTES,
    max_side: int = MAX_IMAGE_SIDE,
    max_total_bytes: int | None = None,
    max_total_pixels: int | None = None,
    cumulative_total_bytes: int | None = None,
    retry_budget: bool = False,
    enforce_total_caps: bool = True,
    dedup_media: bool = False,
    observed_sides: list[int] | None = None,
    observed_pixels: list[int] | None = None,
    observed_bytes: list[int] | None = None,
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
        max_total_pixels=max_total_pixels,
        cumulative_total_bytes=cumulative_total_bytes,
        retry_budget=retry_budget,
        dedup_media=dedup_media,
        observed_sides=observed_sides,
        observed_pixels=observed_pixels,
        observed_bytes=observed_bytes,
    )


__all__ = [
    "MAX_IMAGE_SIDE",
    "downscale_image_bytes",
    "downscale_oversized_images",
    "downscale_oversized_images_async",
]
