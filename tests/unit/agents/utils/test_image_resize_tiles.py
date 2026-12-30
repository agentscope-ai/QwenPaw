# -*- coding: utf-8 -*-
"""Tiling of very tall screenshots.

A 2540x18410 page shrunk to a provider's 2576 px side limit keeps the whole
page and leaves 16 px text at about 2 px: the request passes and the model
answers as if it read the screenshot. Above a 3:1 vertical ratio the image is
cut into consecutive tiles instead, so each part is read at full resolution.
"""

import base64
from io import BytesIO
from unittest.mock import patch

from PIL import Image, ImageDraw

from agentscope.message import Base64Source, DataBlock, Msg

from qwenpaw.agents.utils.image_resize import (
    _rescale_block,
    downscale_image_bytes,
    downscale_oversized_images,
    tile_image_bytes,
)


def _png(width: int, height: int) -> bytes:
    """A PNG with horizontal rules, so a tile has something to show."""
    image = Image.new("RGB", (width, height), (255, 255, 255))
    for y in range(0, height, 40):
        for x in range(0, width, 4):
            image.putpixel((x, y), (0, 0, 0))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    image.close()
    return buffer.getvalue()


def _size_of(data: bytes) -> tuple[int, int]:
    with Image.open(BytesIO(data)) as image:
        return image.size


def test_tiles_a_tall_screenshot() -> None:
    raw = _png(600, 4000)

    tiles = tile_image_bytes(raw, "image/png", max_side=1568, max_bytes=0)

    assert tiles is not None
    # ceil(4000 / 1568) == 3 tiles, each as wide as the original.
    assert len(tiles) == 3
    for payload, media_type in tiles:
        assert media_type == "image/png"
        width, height = _size_of(payload)
        assert width == 600
        assert height <= 1568


def test_narrows_a_wide_page_before_applying_the_tile_cap() -> None:
    """2540x18410 needs 13 tiles raw and 8 after the width is reduced.

    The cap was checked before the width reduction, so this page fell back
    to one 216x1568 image even though narrowing preserves readability and
    fits the eight-tile cap.
    """
    raw = _png(2540, 18410)

    tiles = tile_image_bytes(raw, "image/png", max_side=1568, max_bytes=0)

    assert tiles is not None
    assert len(tiles) == 8
    for payload, media_type in tiles:
        assert media_type == "image/png"
        width, height = _size_of(payload)
        assert width == 1568
        assert height <= 1568


def test_does_not_tile_a_square_image() -> None:
    raw = _png(2000, 2000)

    assert (
        tile_image_bytes(raw, "image/png", max_side=1568, max_bytes=0) is None
    )


def test_does_not_tile_a_wide_image() -> None:
    """Only tall pages are tiled; a panorama is still readable when shrunk."""
    raw = _png(4000, 600)

    assert (
        tile_image_bytes(raw, "image/png", max_side=1568, max_bytes=0) is None
    )


def test_does_not_tile_when_the_short_side_stays_readable() -> None:
    """The same tall page is left alone when the side limit is generous."""
    raw = _png(600, 4000)

    assert tile_image_bytes(raw, "image/png", max_side=1568, max_bytes=0)
    # 600 * 5000 / 4000 == 750 px short side: still readable, no tiling.
    assert (
        tile_image_bytes(raw, "image/png", max_side=5000, max_bytes=0) is None
    )


def test_a_small_landscape_png_is_rejected_before_exif() -> None:
    """A shape that cannot become tall must not pay for an EXIF read.

    ``getexif`` on a PNG may force a full decode because its eXIf chunk can
    trail the image data. A 640x480 image is not a tiling candidate in either
    orientation, so the decision belongs before that call.
    """
    raw = _png(640, 480)

    with patch.object(
        Image.Image,
        "getexif",
        side_effect=AssertionError("EXIF must not be read"),
    ):
        assert (
            tile_image_bytes(raw, "image/png", max_side=512, max_bytes=0)
            is None
        )


def _one_bit_png(width: int, height: int) -> bytes:
    """A 1-bit PNG whose RGB conversion is larger than the indexed image."""
    image = Image.new("1", (width, height), 1)
    draw = ImageDraw.Draw(image)
    for y in range(0, height, 16):
        draw.line([(0, y), (width, y)], fill=0)
    buffer = BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    image.close()
    return buffer.getvalue()


def test_a_retry_budget_keeps_an_indexed_png_small() -> None:
    """The single-image fallback must obey the retry's total byte budget.

    A 1024x1024 1-bit PNG can be smaller than its RGB re-encode. Without
    preserving the indexed mode, shrinking the side to 512 produced 1,489 B
    for a request whose previous payload was 596 B.
    """
    raw = _one_bit_png(1024, 1024)
    budget = len(raw) - 1

    output, media_type = downscale_image_bytes(
        raw,
        "image/png",
        max_bytes=0,
        max_side=512,
        max_output_bytes=budget,
        max_output_pixels=512 * 512,
    )

    assert media_type == "image/png"
    assert len(output) <= budget
    width, height = _size_of(output)
    assert max(width, height) <= 512


def test_a_retry_pixel_budget_refuses_a_larger_tile_group() -> None:
    """A smaller side limit must not be spent on a larger tiled payload.

    The reviewed 1100x4400 screenshot becomes one 1.05 MP image at a 2048 px
    limit. Retrying at 1024 px would cut it into five tiles totalling 4.40 MP,
    so the retry is worse than the request the provider refused.
    """
    raw = _tall_page(1100, 4400)

    assert (
        tile_image_bytes(
            raw,
            "image/png",
            max_side=1024,
            max_bytes=0,
            max_total_pixels=1_048_575,
        )
        is None
    )


def test_too_many_tiles_falls_back_to_downscaling() -> None:
    raw = _png(300, 12000)

    assert (
        tile_image_bytes(raw, "image/png", max_side=1000, max_bytes=0) is None
    )


def test_animated_image_is_never_tiled() -> None:
    frames = []
    for colour in ((255, 0, 0), (0, 255, 0)):
        frame = Image.new("RGB", (600, 4000), colour)
        frames.append(frame)
    buffer = BytesIO()
    frames[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=100,
    )
    for frame in frames:
        frame.close()

    assert (
        tile_image_bytes(
            buffer.getvalue(),
            "image/gif",
            max_side=1568,
            max_bytes=0,
        )
        is None
    )


def test_one_tall_image_counts_as_one_but_becomes_several_blocks() -> None:
    raw = _png(600, 4000)
    msg = Msg(
        name="user",
        role="user",
        content=[
            DataBlock(
                source=Base64Source(
                    data=base64.b64encode(raw).decode("ascii"),
                    media_type="image/png",
                ),
            ),
            DataBlock(
                source=Base64Source(
                    data=base64.b64encode(_png(120, 120)).decode("ascii"),
                    media_type="image/png",
                ),
            ),
        ],
    )

    changed = downscale_oversized_images(
        [msg],
        max_side=1568,
        max_bytes=0,
    )

    # The tall screenshot is one source image even though it is now three.
    assert changed == 1
    assert len(msg.content) == 4
    for block in msg.content[:3]:
        assert isinstance(block, DataBlock)
        width, height = _size_of(base64.b64decode(block.source.data))
        assert width == 600
        assert height <= 1568
    # The small image is untouched and still last.
    assert _size_of(
        base64.b64decode(msg.content[3].source.data),
    ) == (120, 120)


def _tall_page(width: int, height: int, rule: int = 40) -> bytes:
    """A tall PNG with horizontal rules, drawn in bulk so it stays fast."""
    image = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    for y in range(0, height, rule):
        draw.line([(0, y), (width, y)], fill=(0, 0, 0))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    image.close()
    return buffer.getvalue()


def test_the_reviewed_screenshot_tiles_into_eight_pieces() -> None:
    """2540x18410 at a 2576 px limit needs 8 tiles, not a refusal.

    The old cap was 3 and the count ignored the overlap, so this exact image
    fell through to whole-image downscaling and came out at 355x2576 — body
    text at about 2 px.
    """
    raw = _tall_page(2540, 18410)

    tiles = tile_image_bytes(raw, "image/png", max_side=2576, max_bytes=0)

    assert tiles is not None
    assert len(tiles) == 8
    for payload, media_type in tiles:
        assert media_type == "image/png"
        width, height = _size_of(payload)
        assert width == 2540
        assert height <= 2576


def test_a_tile_group_over_the_request_budget_is_not_cut() -> None:
    """A group that cannot fit is refused whole, never cut and half-sent."""
    raw = _tall_page(600, 4000)

    assert (
        tile_image_bytes(
            raw,
            "image/png",
            max_side=1568,
            max_bytes=0,
            max_total_bytes=1024,
        )
        is None
    )


def test_two_tall_images_keep_each_group_whole() -> None:
    """Two tiled groups must each stay whole when the total is one byte over.

    The budget was measured once, before any replacement, so the second tall
    image was cut against the first image's original size rather than the
    tiles it became. Both groups passed the pre-check, the total went over,
    and the formatter dropped the first group's first tile — the page then
    arrived with two of three tiles.
    """
    first = _tall_page(600, 4000, rule=40)
    second = _tall_page(600, 4001, rule=41)
    tiles_a = tile_image_bytes(first, "image/png", max_side=1568, max_bytes=0)
    tiles_b = tile_image_bytes(second, "image/png", max_side=1568, max_bytes=0)
    assert tiles_a is not None
    assert tiles_b is not None
    total = sum(len(payload) for payload, _ in tiles_a) + sum(
        len(payload) for payload, _ in tiles_b
    )

    msg = Msg(
        name="user",
        role="user",
        content=[
            DataBlock(
                source=Base64Source(
                    data=base64.b64encode(first).decode("ascii"),
                    media_type="image/png",
                ),
            ),
            DataBlock(
                source=Base64Source(
                    data=base64.b64encode(second).decode("ascii"),
                    media_type="image/png",
                ),
            ),
        ],
    )

    downscale_oversized_images(
        [msg],
        max_side=1568,
        max_bytes=0,
        max_total_bytes=total - 1,
    )

    # Each page is either its full set of three tiles or one whole image.
    # A page arriving as two of three tiles is the bug this guards.
    widths = [
        _size_of(base64.b64decode(block.source.data))[0]
        for block in msg.content
    ]
    tiled = [width for width in widths if width == 600]
    singles = [width for width in widths if width != 600]
    assert len(tiled) % 3 == 0, f"a tile group lost a piece: {widths}"
    assert len(singles) in (0, 1)
    assert len(msg.content) == len(tiled) + len(singles)
    assert len(msg.content) == 4


def test_another_image_on_the_request_never_splits_the_group() -> None:
    """A later image must not cost the group its head.

    The budget used to be judged per image: eight tiles fit on their own, so
    they were cut; the next image then pushed the request over the budget and
    the formatter dropped the oldest tile, sending seven of eight. The group
    now has to fit the room left after the rest of the request.
    """
    raw = _tall_page(2540, 18410)
    tiles = tile_image_bytes(raw, "image/png", max_side=2576, max_bytes=0)
    assert tiles is not None
    group_bytes = sum(len(payload) for payload, _ in tiles)
    small = _png(120, 120)
    # The budget compares decoded payload bytes, not base64 characters.
    small_bytes = len(small)

    msg = Msg(
        name="user",
        role="user",
        content=[
            DataBlock(
                source=Base64Source(
                    data=base64.b64encode(raw).decode("ascii"),
                    media_type="image/png",
                ),
            ),
            DataBlock(
                source=Base64Source(
                    data=base64.b64encode(small).decode("ascii"),
                    media_type="image/png",
                ),
            ),
        ],
    )

    changed = downscale_oversized_images(
        [msg],
        max_side=2576,
        max_bytes=0,
        max_total_bytes=group_bytes + small_bytes - 1,
    )

    # The group is refused as a unit: one whole page plus the small image,
    # never seven of the eight tiles. Only the screenshot is changed.
    assert changed == 1
    assert len(msg.content) == 2
    width, height = _size_of(base64.b64decode(msg.content[0].source.data))
    assert (width, height) == (355, 2576)
    assert _size_of(base64.b64decode(msg.content[1].source.data)) == (
        120,
        120,
    )


def test_over_budget_group_falls_back_to_a_single_scaled_image() -> None:
    """The caller keeps one whole page instead of the second half of one."""
    raw = _tall_page(2540, 18410)
    msg = Msg(
        name="user",
        role="user",
        content=[
            DataBlock(
                source=Base64Source(
                    data=base64.b64encode(raw).decode("ascii"),
                    media_type="image/png",
                ),
            ),
        ],
    )

    changed = downscale_oversized_images(
        [msg],
        max_side=2576,
        max_bytes=0,
        max_total_bytes=1024,
    )

    assert changed == 1
    assert len(msg.content) == 1
    width, height = _size_of(base64.b64decode(msg.content[0].source.data))
    assert (width, height) == (355, 2576)


def test_every_tile_carries_its_own_block_id() -> None:
    """A tile is a block of its own, not a second copy of the source id.

    Every tile used to inherit the source block's id. A consumer that resolves
    blocks by id then pointed each of the tool result's text references at the
    first tile, so the three references read as one image.
    """
    raw = _png(600, 4000)
    source = DataBlock(
        id="source-block",
        source=Base64Source(
            data=base64.b64encode(raw).decode("ascii"),
            media_type="image/png",
        ),
    )
    msg = Msg(name="user", role="user", content=[source])

    downscale_oversized_images([msg], max_side=1568, max_bytes=0)

    ids = [block.id for block in msg.content]
    assert ids == [f"source-block:tile:{index}" for index in range(3)]
    assert len(set(ids)) == 3
    names = [block.name for block in msg.content]
    assert len(set(names)) == 3


def test_dict_tiles_also_derive_their_ids() -> None:
    """The same rule for a block that has not been parsed into a DataBlock."""
    raw = _png(600, 4000)
    block = {
        "type": "data",
        "id": "dict-block",
        "name": "page.png",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.b64encode(raw).decode("ascii"),
        },
    }

    tiles = _rescale_block(block, max_bytes=0, max_side=1568)

    assert tiles is not None
    assert [tile["id"] for tile in tiles] == [
        f"dict-block:tile:{index}" for index in range(3)
    ]


def test_every_tile_fits_the_side_limit_on_both_axes() -> None:
    """Cutting only the long side kept every tile as wide as the source.

    A 2000x9000 image at a 1568 px limit produced 2000x1568 tiles: the source
    itself was over the limit on its short side, so each tile was still over
    it. The existing 2540-wide case did not catch this because 2540 < 2576.
    """
    raw = _png(2000, 9000)

    tiles = tile_image_bytes(
        raw,
        "image/png",
        max_side=1568,
        max_bytes=10**9,
    )

    assert tiles is not None
    assert len(tiles) > 1
    for data, _media_type in tiles:
        width, height = _size_of(data)
        assert max(width, height) <= 1568, (width, height)


def test_tiles_report_the_sizes_that_reach_the_wire() -> None:
    """A tiled request must still look like it carried a shrinkable image.

    The tiling branch returned before the single-image pass wrote
    ``observed_sides``, so the formatter recorded zero resizable images and
    a provider that refused the sizes skipped the shrink retry entirely.
    """
    raw = _png(600, 4000)
    source = DataBlock(
        id="source-block",
        source=Base64Source(
            data=base64.b64encode(raw).decode("ascii"),
            media_type="image/png",
        ),
    )
    msg = Msg(name="user", role="user", content=[source])
    observed: list[int] = []

    downscale_oversized_images(
        [msg],
        max_side=1568,
        max_bytes=10**9,
        observed_sides=observed,
    )

    assert len(msg.content) > 1
    assert len(observed) == len(msg.content)
    assert all(side > 0 for side in observed)
    assert all(side <= 1568 for side in observed)


def test_a_retry_budget_keeps_the_whole_request_smaller() -> None:
    """The reviewed 1100x4400 retry must shrink, not multiply, the payload.

    At a 2048 px limit the source becomes one 512x2048 image (about 1.05 MP).
    A retry at 1024 px used to narrow and cut it into five tiles (about
    4.40 MP). The retry is bounded by the refused request's totals, so it
    falls back to the single-image path.
    """
    raw = _tall_page(1100, 4400)

    def make_message() -> Msg:
        return Msg(
            name="user",
            role="user",
            content=[
                DataBlock(
                    source=Base64Source(
                        data=base64.b64encode(raw).decode("ascii"),
                        media_type="image/png",
                    ),
                ),
            ],
        )

    def totals(message: Msg) -> tuple[int, int]:
        total_bytes = 0
        total_pixels = 0
        for block in message.content:
            data = base64.b64decode(block.source.data)
            total_bytes += len(data)
            with Image.open(BytesIO(data)) as image:
                total_pixels += image.width * image.height
        return total_bytes, total_pixels

    first = make_message()
    first_bytes: list[int] = []
    first_pixels: list[int] = []
    downscale_oversized_images(
        [first],
        max_side=2048,
        max_bytes=0,
        observed_bytes=first_bytes,
        observed_pixels=first_pixels,
    )
    assert len(first.content) == 1
    first_total_bytes = sum(first_bytes)
    first_total_pixels = sum(first_pixels)

    second = make_message()
    second_bytes: list[int] = []
    second_pixels: list[int] = []
    downscale_oversized_images(
        [second],
        max_side=1024,
        max_bytes=0,
        max_total_bytes=first_total_bytes - 1,
        max_total_pixels=first_total_pixels - 1,
        observed_bytes=second_bytes,
        observed_pixels=second_pixels,
    )

    assert len(second.content) == 1, "tiling would grow the refused payload"
    second_total_bytes, second_total_pixels = totals(second)
    assert second_total_bytes < first_total_bytes
    assert second_total_pixels < first_total_pixels


def _jpeg_with_orientation(size: tuple[int, int], orientation: int) -> bytes:
    """A JPEG carrying an EXIF orientation tag, as a phone camera writes."""
    image = Image.new("RGB", size, (255, 255, 255))
    for y in range(0, size[1], 40):
        for x in range(0, size[0], 4):
            image.putpixel((x, y), (0, 0, 0))
    exif = Image.Exif()
    exif[0x0112] = orientation
    buffer = BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    image.close()
    return buffer.getvalue()


def test_a_stored_tall_image_displayed_wide_is_not_tiled() -> None:
    """EXIF orientation swaps the axes; the model receives the rotated image.

    Stored 2000x9000 with orientation 6 displays as 9000x2000 — a landscape
    panorama. The decision used the stored shape, cut six tiles, and every
    tile was still 2000 px wide. It has to take the downscale path instead.
    """
    raw = _jpeg_with_orientation((2000, 9000), 6)

    tiles = tile_image_bytes(
        raw,
        "image/jpeg",
        max_side=1568,
        max_bytes=10**9,
    )

    assert tiles is None
    msg = Msg(
        name="user",
        role="user",
        content=[
            DataBlock(
                id="photo",
                source=Base64Source(
                    data=base64.b64encode(raw).decode("ascii"),
                    media_type="image/jpeg",
                ),
            ),
        ],
    )
    downscale_oversized_images(
        [msg],
        max_side=1568,
        max_bytes=10**9,
    )
    carried = base64.b64decode(msg.content[0].source.data)
    assert max(_size_of(carried)) <= 1568


def test_a_stored_wide_image_displayed_tall_is_tiled() -> None:
    """The opposite direction must still be cut, and every tile must fit.

    Stored 9000x2000 with orientation 6 displays as 2000x9000, which is the
    tiling case. Deciding on the stored shape refused it.
    """
    raw = _jpeg_with_orientation((9000, 2000), 6)

    tiles = tile_image_bytes(
        raw,
        "image/jpeg",
        max_side=1568,
        max_bytes=10**9,
    )

    assert tiles is not None
    assert len(tiles) >= 2
    for data, _media_type in tiles:
        width, height = _size_of(data)
        assert max(width, height) <= 1568, (width, height)
