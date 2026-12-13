# -*- coding: utf-8 -*-
"""Unit tests for the image-edit tool plugin."""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[4]
PLUGIN_DIR = REPO_ROOT / "plugins" / "tool" / "image-edit"


@pytest.fixture(scope="module")
def module():
    spec = importlib.util.spec_from_file_location(
        "image_edit_plugin",
        PLUGIN_DIR / "main.py",
    )
    assert spec and spec.loader
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = loaded
    spec.loader.exec_module(loaded)
    return loaded


def _encode(image: Image.Image, fmt: str = "PNG", **options) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **options)
    return buffer.getvalue()


def _noise_image(width: int = 640, height: int = 480) -> Image.Image:
    image = Image.new("RGB", (width, height))
    pixels = image.load()
    for y in range(height):
        for x in range(width):
            pixels[x, y] = (
                (x * 7 + y * 3) % 256,
                (x * 3 + y * 11) % 256,
                (x ^ y) % 256,
            )
    return image


def test_info_reports_dimensions(module):
    image = module.load_image(_encode(Image.new("RGB", (40, 20))))
    info = module.inspect_image(image)

    assert info.as_dict() == {
        "width": 40,
        "height": 20,
        "mode": "RGB",
        "format": "PNG",
        "frames": 1,
    }


def test_resize_by_width_keeps_aspect(module):
    image = module.load_image(_encode(Image.new("RGB", (400, 200))))

    resized = module.resize_image(image, width=100)

    assert resized.size == (100, 50)


def test_resize_contain_fits_inside_the_box(module):
    image = module.load_image(_encode(Image.new("RGB", (400, 200))))

    resized = module.resize_image(image, width=100, height=100, fit="contain")

    assert resized.size == (100, 50)


def test_resize_cover_fills_and_crops_the_box(module):
    image = module.load_image(_encode(Image.new("RGB", (400, 200))))

    resized = module.resize_image(image, width=100, height=100, fit="cover")

    assert resized.size == (100, 100)


def test_resize_rejects_unknown_fit(module):
    image = Image.new("RGB", (10, 10))

    with pytest.raises(module.ImageEditError, match="fit must be one of"):
        module.resize_image(image, width=5, height=5, fit="stretch")


def test_crop_uses_the_requested_box(module):
    image = module.load_image(_encode(Image.new("RGB", (40, 20))))

    cropped = module.crop_image(image, (10, 5, 30, 15))

    assert cropped.size == (20, 10)


def test_crop_rejects_out_of_bounds_box(module):
    image = Image.new("RGB", (40, 20))

    with pytest.raises(module.ImageEditError, match="stay inside"):
        module.crop_image(image, (0, 0, 41, 20))


def test_rotate_quarter_turn_swaps_sides(module):
    image = Image.new("RGB", (40, 20))

    rotated = module.rotate_image(image, 90)

    assert rotated.size == (20, 40)


def test_rotate_45_degrees_expands_canvas(module):
    image = Image.new("RGB", (100, 100))

    rotated = module.rotate_image(image, 45)

    assert rotated.width > 100 and rotated.height > 100


def test_convert_rgba_to_jpeg_flattens_transparency(module):
    image = module.load_image(
        _encode(Image.new("RGBA", (20, 20), (255, 0, 0, 128))),
    )

    encoded = module.encode_image(image, "JPEG")

    reopened = Image.open(io.BytesIO(encoded))
    assert reopened.format == "JPEG"
    assert reopened.mode == "RGB"


def test_compress_honours_the_byte_budget(module):
    image = _noise_image()
    source = _encode(image, "JPEG", quality=95)

    compressed, encoded = module.compress_image(
        module.load_image(source),
        max_bytes=60_000,
    )

    assert len(encoded) <= 60_000
    assert len(encoded) < len(source)
    assert compressed.size == module.load_image(source).size


def test_compress_rejects_lossless_targets(module):
    with pytest.raises(module.ImageEditError, match="lossless"):
        module.compress_image(
            Image.new("RGB", (10, 10)),
            max_bytes=1000,
            image_format="PNG",
        )


def test_unsupported_suffix_is_rejected(module):
    with pytest.raises(
        module.ImageEditError,
        match="Unsupported image suffix",
    ):
        module.format_for_path("notes.txt")


def test_pixel_budget_guard_rejects_large_images(module, monkeypatch):
    monkeypatch.setattr(module, "MAX_PIXELS", 10)

    with pytest.raises(module.ImageEditError, match="too large"):
        module.load_image(_encode(Image.new("RGB", (40, 20))))


class _FakeMedia:
    def __init__(self):
        self.written = {}

    async def awrite(
        self,
        name,
        data,
        *,
        mime_type="application/octet-stream",
    ):
        from qwenpaw.plugins.messages import Attachment

        self.written[name] = (data, mime_type)
        return Attachment(
            url=f"media://{name}",
            mime_type=mime_type,
            name=name,
        )


class _FakeWorkspace:
    def __init__(self, root: Path):
        self.root = root

    async def resolve_path(self, path):
        return self.root / path


class _FakeResources:
    def __init__(self):
        self.calls = 0

    async def run_sync(self, function, *args, **kwargs):
        self.calls += 1
        return function(*args, **kwargs)


class _FakeLogger:
    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass


@pytest.mark.asyncio
async def test_edit_image_writes_media_and_returns_attachment(
    module,
    tmp_path,
):
    (tmp_path / "logo.png").write_bytes(
        _encode(Image.new("RGB", (40, 20), (0, 128, 255))),
    )
    media = _FakeMedia()
    context = SimpleNamespace(
        media=media,
        workspace_ops=_FakeWorkspace(tmp_path),
        logger=_FakeLogger(),
        resources=_FakeResources(),
    )

    result = await module.plugin.edit_image(
        context,
        {"operation": "resize", "path": "logo.png", "width": 10},
    )

    assert result.is_error is False
    assert (
        context.resources.calls >= 2
    ), "decode and pipeline must use run_sync"
    assert result.metadata["width"] == 10
    assert result.metadata["height"] == 5
    name = result.metadata["output"]
    assert name.startswith("logo-resize-")
    assert name.endswith(".png")
    data, mime_type = media.written[name]
    assert mime_type == "image/png"
    assert Image.open(io.BytesIO(data)).size == (10, 5)
    assert result.content[1].type == "image"
    assert result.content[1].attachment.name == name


@pytest.mark.asyncio
async def test_edit_image_reports_errors_as_tool_results(module, tmp_path):
    context = SimpleNamespace(
        media=_FakeMedia(),
        workspace_ops=_FakeWorkspace(tmp_path),
        logger=_FakeLogger(),
        resources=_FakeResources(),
    )

    result = await module.plugin.edit_image(
        context,
        {"operation": "resize", "path": "missing.png", "width": 10},
    )

    assert result.is_error is True
    assert "image_edit failed" in result.content[0].text


def test_manifest_matches_the_registered_tool(module):
    import json

    from qwenpaw.plugins.architecture import PluginManifest

    manifest = PluginManifest.model_validate_json(
        (PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"),
    )

    assert manifest.id == "image-edit"
    assert manifest.entry.backend == "main.py"
    assert "tools" in (manifest.sdk or {}).get("capabilities", ())
    assert json.loads((PLUGIN_DIR / "plugin.json").read_text("utf-8"))


def test_register_declares_a_valid_tool_schema(module):
    import jsonschema

    specs = []

    class _FakePluginContext:
        def register_tool(self, spec):
            specs.append(spec)

    module.plugin.register(_FakePluginContext())

    assert len(specs) == 1
    spec = specs[0]
    assert spec.name == "edit_image"
    assert spec.enabled is True
    assert spec.tool_type == "file"
    jsonschema.Draft202012Validator.check_schema(spec.input_schema)
    assert spec.input_schema["required"] == ["operation", "path"]
    assert "resize" in spec.input_schema["properties"]["operation"]["enum"]


@pytest.mark.asyncio
async def test_edit_image_honours_the_requested_format(module, tmp_path):
    (tmp_path / "logo.png").write_bytes(
        _encode(Image.new("RGB", (40, 20), (10, 20, 30))),
    )
    media = _FakeMedia()
    context = SimpleNamespace(
        media=media,
        workspace_ops=_FakeWorkspace(tmp_path),
        logger=_FakeLogger(),
        resources=_FakeResources(),
    )

    result = await module.plugin.edit_image(
        context,
        {
            "operation": "resize",
            "path": "logo.png",
            "width": 20,
            "format": "WEBP",
        },
    )

    assert result.is_error is False
    name = result.metadata["output"]
    assert name.startswith("logo-resize-")
    assert name.endswith(".webp")
    assert media.written[name][1] == "image/webp"


@pytest.mark.asyncio
async def test_edit_image_reports_multi_frame_sources(module, tmp_path):
    frames = [
        Image.new("RGB", (20, 20), (255, 0, 0)),
        Image.new("RGB", (20, 20), (0, 255, 0)),
    ]
    buffer = io.BytesIO()
    frames[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=100,
    )
    (tmp_path / "anim.gif").write_bytes(buffer.getvalue())
    context = SimpleNamespace(
        media=_FakeMedia(),
        workspace_ops=_FakeWorkspace(tmp_path),
        logger=_FakeLogger(),
        resources=_FakeResources(),
    )

    result = await module.plugin.edit_image(
        context,
        {"operation": "info", "path": "anim.gif"},
    )

    assert result.is_error is False
    assert result.metadata["frames"] == 2
    assert result.content[0].text.endswith("(2 frames)")


def _tool_context(tmp_path: Path, media: _FakeMedia) -> SimpleNamespace:
    return SimpleNamespace(
        media=media,
        workspace_ops=_FakeWorkspace(tmp_path),
        logger=_FakeLogger(),
        resources=_FakeResources(),
    )


@pytest.mark.asyncio
async def test_edit_image_converts_and_flattens_transparency(
    module,
    tmp_path,
):
    (tmp_path / "logo.png").write_bytes(
        _encode(Image.new("RGBA", (40, 20), (255, 0, 0, 128))),
    )
    media = _FakeMedia()

    result = await module.plugin.edit_image(
        _tool_context(tmp_path, media),
        {"operation": "convert", "path": "logo.png", "format": "JPEG"},
    )

    assert result.is_error is False
    name = result.metadata["output"]
    assert name.startswith("logo-convert-")
    assert name.endswith(".jpg")
    data, mime_type = media.written[name]
    assert mime_type == "image/jpeg"
    reopened = Image.open(io.BytesIO(data))
    assert reopened.format == "JPEG"
    assert reopened.mode == "RGB"
    assert result.content[1].type == "image"


@pytest.mark.asyncio
async def test_edit_image_compresses_within_budget(module, tmp_path):
    (tmp_path / "big.png").write_bytes(_encode(_noise_image(400, 300)))
    media = _FakeMedia()

    result = await module.plugin.edit_image(
        _tool_context(tmp_path, media),
        {"operation": "compress", "path": "big.png", "max_bytes": 40_000},
    )

    assert result.is_error is False
    name = result.metadata["output"]
    assert name.startswith("big-compress-")
    assert name.endswith(".jpg")
    data, mime_type = media.written[name]
    assert mime_type == "image/jpeg"
    assert len(data) <= 40_000
    assert result.metadata["bytes"] == len(data)


@pytest.mark.asyncio
async def test_edit_image_reports_an_impossible_budget(module, tmp_path):
    (tmp_path / "big.png").write_bytes(_encode(_noise_image(400, 300)))

    result = await module.plugin.edit_image(
        _tool_context(tmp_path, _FakeMedia()),
        {"operation": "compress", "path": "big.png", "max_bytes": 1},
    )

    assert result.is_error is True
    assert "Could not reach" in result.content[0].text


@pytest.mark.asyncio
async def test_info_returns_text_without_writing_media(module, tmp_path):
    (tmp_path / "logo.png").write_bytes(
        _encode(Image.new("RGB", (40, 20), (10, 20, 30))),
    )
    media = _FakeMedia()

    result = await module.plugin.edit_image(
        _tool_context(tmp_path, media),
        {"operation": "info", "path": "logo.png"},
    )

    assert result.is_error is False
    assert media.written == {}
    assert result.content[0].text == "info logo.png: 40x20 RGB PNG"


def test_resize_rejects_an_oversized_target(module):
    with pytest.raises(module.ImageEditError, match="too large"):
        module.resize_image(
            Image.new("RGB", (10, 10)),
            width=20_000,
            height=3_000,
        )


def test_resize_rejects_an_absurd_single_side(module):
    with pytest.raises(module.ImageEditError, match="too large"):
        module.resize_image(Image.new("RGB", (10, 10)), width=10**9)


def test_rotate_rejects_an_oversized_canvas(module):
    with pytest.raises(module.ImageEditError, match="too large"):
        module.rotate_image(Image.new("RGB", (20_000, 2_000)), 45)


def test_load_image_rejects_a_mismatched_suffix(module):
    tga = io.BytesIO()
    Image.new("RGB", (8, 8)).save(tga, format="TGA")

    with pytest.raises(module.ImageEditError, match="File content is TGA"):
        module.load_image(tga.getvalue(), "PNG")


def test_load_image_checks_size_before_decoding(module, monkeypatch):
    data = _encode(Image.new("RGB", (40, 20)))
    calls = []
    original = Image.Image.load

    def spy(self, *args, **kwargs):
        calls.append(self.size)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(module, "MAX_PIXELS", 10)
    monkeypatch.setattr(Image.Image, "load", spy)

    with pytest.raises(module.ImageEditError, match="too large"):
        module.load_image(data)

    assert calls == []


def test_read_source_rejects_an_oversized_file(module, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "MAX_INPUT_BYTES", 8)
    (tmp_path / "big.png").write_bytes(b"x" * 64)

    with pytest.raises(module.ImageEditError, match="input budget"):
        module.read_source(tmp_path / "big.png")


def test_read_source_reads_at_most_the_budget(module, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "MAX_INPUT_BYTES", 8)
    target = tmp_path / "sneaky.png"
    target.write_bytes(b"x" * 8)
    sizes: list[int] = []
    real_open = module.Path.open

    class _Handle:
        def __init__(self, handle):
            self._handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._handle.close()

        def read(self, size=-1):
            sizes.append(size)
            return self._handle.read(size)

    def fake_open(self, mode="r", *args, **kwargs):
        return _Handle(real_open(self, mode, *args, **kwargs))

    monkeypatch.setattr(module.Path, "open", fake_open)

    assert module.read_source(target) == b"x" * 8
    assert sizes == [9]


def test_read_source_rejects_a_non_regular_file(module, tmp_path):
    target = tmp_path / "logo.png"
    target.write_bytes(_encode(Image.new("RGB", (4, 4))))
    link = tmp_path / "link.png"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")

    with pytest.raises(module.ImageEditError, match="not a regular file"):
        module.read_source(link)


def test_convert_handles_cmyk_sources(module):
    cmyk = Image.new("CMYK", (10, 10), (0, 0, 0, 0))

    encoded = module.encode_image(cmyk, "PNG")

    reopened = Image.open(io.BytesIO(encoded))
    assert reopened.format == "PNG"
    assert reopened.mode in {"RGB", "RGBA"}


def test_convert_keeps_transparency_for_gif(module):
    rgba = Image.new("RGBA", (10, 10), (255, 0, 0, 0))
    rgba.putpixel((0, 0), (0, 255, 0, 255))

    encoded = module.encode_image(rgba, "GIF")

    reopened = Image.open(io.BytesIO(encoded))
    assert reopened.format == "GIF"
    assert reopened.mode == "P"
    assert "transparency" in reopened.info


def test_convert_flattens_palette_transparency_for_jpeg(module):
    indexed = Image.new("RGBA", (4, 4), (0, 0, 0, 0))
    indexed.putpixel((0, 0), (255, 0, 0, 255))
    palette = indexed.convert("P", palette=Image.Palette.ADAPTIVE)
    palette.info["transparency"] = 0

    encoded = module.encode_image(palette, "JPEG")

    reopened = Image.open(io.BytesIO(encoded)).convert("RGB")
    assert reopened.mode == "RGB"
    # the transparent area lands on white, not on the palette colour
    assert min(reopened.getpixel((3, 3))) > 200


def test_convert_flattens_alpha_for_bmp(module):
    rgba = Image.new("RGBA", (4, 4), (255, 0, 0, 0))

    encoded = module.encode_image(rgba, "BMP")

    reopened = Image.open(io.BytesIO(encoded)).convert("RGB")
    assert min(reopened.getpixel((2, 2))) > 200


def test_convert_keeps_palette_transparency_for_gif(module):
    palette = Image.new("P", (4, 4), 0)
    palette.putpalette([0, 0, 0, 255, 0, 0] + [0] * 762)
    palette.info["transparency"] = 0

    encoded = module.encode_image(palette, "GIF")

    reopened = Image.open(io.BytesIO(encoded))
    assert reopened.format == "GIF"
    assert "transparency" in reopened.info


def test_convert_handles_bilevel_and_cmyk_for_gif(module):
    bilevel = Image.new("1", (8, 8), 1)
    cmyk = Image.new("CMYK", (8, 8), (0, 0, 0, 0))
    ycbcr = Image.new("YCbCr", (8, 8), (0, 0, 0))

    for image in (bilevel, cmyk, ycbcr):
        encoded = module.encode_image(image, "GIF")
        assert Image.open(io.BytesIO(encoded)).format == "GIF"


def test_truncated_multiframe_source_reports_one_frame(module):
    frames = [
        Image.new("RGB", (8, 8), (255, 0, 0)),
        Image.new("RGB", (8, 8), (0, 255, 0)),
    ]
    buffer = io.BytesIO()
    frames[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
    )
    truncated = buffer.getvalue()[:-16]

    image, count = module.describe_source(truncated, "GIF")

    assert isinstance(image, Image.Image)
    assert count >= 1


def test_truncated_multipage_tiff_reports_one_frame(module):
    frames = [
        Image.new("RGB", (8, 8), (255, 0, 0)),
        Image.new("RGB", (8, 8), (0, 0, 255)),
    ]
    buffer = io.BytesIO()
    frames[0].save(
        buffer,
        format="TIFF",
        save_all=True,
        append_images=frames[1:],
    )
    truncated = buffer.getvalue()[:-24]

    image, count = module.describe_source(truncated, "TIFF")

    assert isinstance(image, Image.Image)
    assert count >= 1


def test_mpo_is_accepted_where_jpeg_is_declared(module):
    assert module.canonical_format("MPO") == "JPEG"
    assert module.canonical_format("jpeg") == "JPEG"


@pytest.mark.asyncio
async def test_schema_violating_argument_is_a_tool_error(module, tmp_path):
    (tmp_path / "logo.png").write_bytes(_encode(Image.new("RGB", (8, 8))))
    context = SimpleNamespace(
        media=_FakeMedia(),
        workspace_ops=_FakeWorkspace(tmp_path),
        logger=_FakeLogger(),
        resources=_FakeResources(),
    )

    result = await module.plugin.edit_image(
        context,
        {
            "operation": "resize",
            "path": "logo.png",
            "width": 4,
            "height": 4,
            "quality": [1, 2],
        },
    )

    assert result.is_error is True
    assert "image_edit failed" in result.content[0].text


def test_normalize_bit_depth_scales_instead_of_clipping(module):
    deep = Image.new("I;16", (3, 1))
    deep.putpixel((0, 0), 0)
    deep.putpixel((1, 0), 32_768)
    deep.putpixel((2, 0), 65_535)

    scaled = module.normalize_bit_depth(deep)

    assert scaled.mode == "L"
    values = [scaled.getpixel((x, 0)) for x in range(3)]
    assert values[0] == 0
    assert 120 <= values[1] <= 135
    assert values[2] == 255


def test_encode_uses_bit_depth_scaling_for_sixteen_bit_sources(module):
    deep = Image.new("I;16", (3, 1))
    deep.putpixel((0, 0), 0)
    deep.putpixel((1, 0), 32_768)
    deep.putpixel((2, 0), 65_535)

    encoded = module.encode_image(deep, "PNG")

    reopened = Image.open(io.BytesIO(encoded)).convert("L")
    values = [reopened.getpixel((x, 0)) for x in range(3)]
    assert values[0] == 0
    assert 120 <= values[1] <= 135
    assert values[2] == 255


def test_rotation_degrees_rejects_absurd_values(module):
    with pytest.raises(module.ImageEditError, match="finite"):
        module.rotation_degrees(10**400)
    with pytest.raises(module.ImageEditError, match="number"):
        module.rotation_degrees(True)
    with pytest.raises(module.ImageEditError, match="finite"):
        module.rotation_degrees(float("nan"))


@pytest.mark.asyncio
async def test_metadata_describes_the_attached_bytes(module, tmp_path):
    (tmp_path / "logo.png").write_bytes(
        _encode(Image.new("RGBA", (20, 10), (0, 0, 0, 0))),
    )
    media = _FakeMedia()

    result = await module.plugin.edit_image(
        _tool_context(tmp_path, media),
        {"operation": "convert", "path": "logo.png", "format": "JPEG"},
    )

    assert result.is_error is False
    assert result.metadata["format"] == "JPEG"
    assert result.metadata["mode"] == "RGB"
    assert (result.metadata["width"], result.metadata["height"]) == (20, 10)


@pytest.mark.asyncio
async def test_default_output_names_are_unique(module, tmp_path):
    (tmp_path / "logo.png").write_bytes(
        _encode(Image.new("RGB", (40, 20), (1, 2, 3))),
    )
    media = _FakeMedia()
    context = _tool_context(tmp_path, media)
    arguments = {"operation": "resize", "path": "logo.png", "width": 10}

    first = await module.plugin.edit_image(context, arguments)
    second = await module.plugin.edit_image(context, arguments)

    assert first.metadata["output"] != second.metadata["output"]
    assert len(media.written) == 2


@pytest.mark.asyncio
async def test_output_name_suffix_follows_the_real_format(
    module,
    tmp_path,
):
    (tmp_path / "logo.png").write_bytes(
        _encode(Image.new("RGB", (10, 10), (0, 0, 0))),
    )
    media = _FakeMedia()

    result = await module.plugin.edit_image(
        _tool_context(tmp_path, media),
        {
            "operation": "convert",
            "path": "logo.png",
            "format": "JPEG",
            "output_name": "photo.png",
        },
    )

    assert result.metadata["output"] == "photo.jpg"
    assert media.written["photo.jpg"][1] == "image/jpeg"


@pytest.mark.asyncio
async def test_info_applies_exif_orientation(module, tmp_path):
    image = Image.new("RGB", (40, 20), (200, 100, 50))
    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    (tmp_path / "photo.jpg").write_bytes(buffer.getvalue())

    result = await module.plugin.edit_image(
        _tool_context(tmp_path, _FakeMedia()),
        {"operation": "info", "path": "photo.jpg"},
    )

    assert result.is_error is False
    assert (result.metadata["width"], result.metadata["height"]) == (20, 40)

    stored = await module.plugin.edit_image(
        _tool_context(tmp_path, _FakeMedia()),
        {"operation": "info", "path": "photo.jpg", "auto_orient": False},
    )
    assert (stored.metadata["width"], stored.metadata["height"]) == (40, 20)


@pytest.mark.asyncio
async def test_symlink_loop_is_reported_as_a_tool_error(module, tmp_path):
    context = _tool_context(tmp_path, _FakeMedia())

    async def explode(path):
        raise RuntimeError("Symlink loop from 'loop.png'")

    context.workspace_ops = SimpleNamespace(resolve_path=explode)

    result = await module.plugin.edit_image(
        context,
        {"operation": "info", "path": "loop.png"},
    )

    assert result.is_error is True
    assert "Cannot resolve loop.png" in result.content[0].text
