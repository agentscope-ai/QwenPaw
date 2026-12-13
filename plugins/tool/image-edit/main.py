# -*- coding: utf-8 -*-
"""Workspace image editing: resize, crop, rotate, convert and compress.

The tool resolves inputs through :class:`WorkspaceService`, so it can only
touch files the session is allowed to read, and it stores results in the
plugin media store so the model receives the edited image as an attachment
instead of a bare path.  Decoding, transformations and encoding run off the
event loop, and every image is size-checked before its pixels are decoded.
"""

from __future__ import annotations

import io
import math
import stat
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from qwenpaw.plugins import PluginContext
from qwenpaw.plugins.errors import SDKError
from qwenpaw.plugins.messages import ContentBlock
from qwenpaw.plugins.tools import ToolContext, ToolResult, ToolSpec

# Refuse images larger than this many pixels (decompression bombs).
MAX_PIXELS = 40_000_000

# Refuse a single side longer than this many pixels.
MAX_DIMENSION = 20_000

# Refuse source files larger than this many bytes before reading them.
MAX_INPUT_BYTES = 50 * 1024 * 1024

SUPPORTED_FORMATS = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".webp": "WEBP",
    ".bmp": "BMP",
    ".gif": "GIF",
    ".tif": "TIFF",
    ".tiff": "TIFF",
}

MIME_BY_FORMAT = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "BMP": "image/bmp",
    "GIF": "image/gif",
    "TIFF": "image/tiff",
}

LOSSLESS_FORMATS = {"PNG", "BMP", "GIF", "TIFF"}

OPERATIONS = (
    "info",
    "resize",
    "crop",
    "rotate",
    "convert",
    "compress",
)

GEOMETRIC_OPERATIONS = ("resize", "crop", "rotate")

FIT_MODES = ("exact", "contain", "cover")

SUFFIX_BY_FORMAT = {
    "JPEG": "jpg",
    "PNG": "png",
    "WEBP": "webp",
    "BMP": "bmp",
    "GIF": "gif",
    "TIFF": "tiff",
}

ALPHA_MODES = {"RGBA", "LA", "PA", "La", "RGBa"}

# Pillow reports MPO (multi-picture JPEG) for stereo/phone burst files that
# every consumer treats as plain JPEG.
FORMAT_ALIASES = {"MPO": "JPEG"}


class ImageEditError(ValueError):
    """Raised when a request is invalid or the image cannot be processed."""


@dataclass(frozen=True)
class ImageInfo:
    """Basic metadata about a decoded or encoded image."""

    width: int
    height: int
    mode: str
    format: str
    frames: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "mode": self.mode,
            "format": self.format,
            "frames": self.frames,
        }


@dataclass(frozen=True)
class PipelineResult:
    """Outcome of the CPU-bound part of an edit."""

    encoded: bytes
    info: ImageInfo
    details: dict[str, Any] = field(default_factory=dict)


def format_for_path(path: str | Path) -> str:
    """Return the Pillow format name for a supported file suffix."""
    suffix = Path(path).suffix.lower()
    if suffix not in SUPPORTED_FORMATS:
        supported = ", ".join(sorted(SUPPORTED_FORMATS))
        raise ImageEditError(
            f"Unsupported image suffix {suffix!r}; expected one of "
            f"{supported}",
        )
    return SUPPORTED_FORMATS[suffix]


def read_source(path: Path) -> bytes:
    """Read an image file with a size cap, rejecting non-regular files."""
    try:
        stats = path.lstat()
    except OSError as exc:
        raise ImageEditError(f"Cannot stat {path.name}: {exc}") from exc
    if not stat.S_ISREG(stats.st_mode):
        raise ImageEditError(f"{path.name} is not a regular file")
    if stats.st_size > MAX_INPUT_BYTES:
        raise ImageEditError(
            f"{path.name} is {stats.st_size} bytes, above the "
            f"{MAX_INPUT_BYTES}-byte input budget",
        )
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_INPUT_BYTES + 1)
    except OSError as exc:
        raise ImageEditError(f"Cannot read {path.name}: {exc}") from exc
    if len(data) > MAX_INPUT_BYTES:
        raise ImageEditError(
            f"{path.name} grew above the {MAX_INPUT_BYTES}-byte "
            "input budget while it was read",
        )
    return data


def _check_dimensions(width: int, height: int, label: str) -> None:
    """Reject sizes outside the pixel and side budgets."""
    if width > MAX_DIMENSION or height > MAX_DIMENSION:
        raise ImageEditError(
            f"{label} is too large: {width}x{height} exceeds "
            f"{MAX_DIMENSION}px per side",
        )
    if width * height > MAX_PIXELS:
        raise ImageEditError(
            f"{label} is too large: {width}x{height} exceeds "
            f"{MAX_PIXELS} pixels",
        )


def canonical_format(detected: str) -> str:
    """Map Pillow format names onto the suffix vocabulary we accept."""
    # MPO is a multi-picture JPEG: the first frame decodes as JPEG.
    return FORMAT_ALIASES.get(detected.upper(), detected.upper())


def load_image(
    data: bytes,
    expected_format: str | None = None,
) -> Image.Image:
    """Decode image bytes, checking size and format before decoding.

    Pillow only parses the header (and therefore ``size``) in ``Image.open``;
    the pixel decode happens in ``load``.  Checking the budget in between is
    what keeps a decompression bomb from allocating hundreds of megabytes
    before it is rejected.
    """
    try:
        image = Image.open(io.BytesIO(data))
    except Image.DecompressionBombError as exc:
        raise ImageEditError(f"Image exceeds Pillow's safety limit: {exc}")
    except Image.UnidentifiedImageError as exc:
        raise ImageEditError("File is not a recognised image") from exc
    except OSError as exc:
        raise ImageEditError(f"Could not decode image: {exc}") from exc

    detected = canonical_format(image.format or "")
    if expected_format and detected and detected != expected_format:
        raise ImageEditError(
            f"File content is {detected}, not the {expected_format} "
            "declared by its suffix",
        )
    _check_dimensions(image.width, image.height, "source image")
    try:
        image.load()
    except (Image.DecompressionBombError, OSError) as exc:
        raise ImageEditError(f"Could not decode image: {exc}") from exc
    return image


def describe_source(
    data: bytes,
    expected_format: str | None = None,
) -> tuple[Image.Image, int]:
    """Decode the image and read its frame count in one worker call."""
    image = load_image(data, expected_format)
    return image, frame_count(image)


def frame_count(image: Image.Image) -> int:
    """Read the frame count, tolerating truncated multi-frame files."""
    try:
        return int(getattr(image, "n_frames", 1))
    except Exception:  # pylint: disable=broad-except
        # Pillow raises IndexError/struct.error on truncated GIF and TIFF.
        return 1


def inspect_image(
    image: Image.Image,
    fallback_format: str | None = None,
) -> ImageInfo:
    """Describe a decoded image.

    Operations such as ``exif_transpose`` return a copy without the
    ``format`` attribute, so callers may pass the format they know.
    """
    detected = image.format or fallback_format or "unknown"
    return ImageInfo(
        width=image.width,
        height=image.height,
        mode=image.mode,
        format=detected.upper(),
        frames=frame_count(image),
    )


def _describe_encoded(encoded: bytes) -> ImageInfo:
    """Describe the bytes that will actually be attached."""
    with Image.open(io.BytesIO(encoded)) as probe:
        return ImageInfo(
            width=probe.width,
            height=probe.height,
            mode=probe.mode,
            format=(probe.format or "unknown").upper(),
            frames=frame_count(probe),
        )


def resize_image(
    image: Image.Image,
    *,
    width: int | None = None,
    height: int | None = None,
    fit: str = "exact",
) -> Image.Image:
    """Resize by width, height, or a bounding box.

    ``fit="exact"`` uses both sides when given (or scales by aspect for a
    single side), ``"contain"`` fits inside the box and returns the largest
    image that still fits (so it may be smaller than the box), and
    ``"cover"`` fills the box and centre-crops the overflow.
    """
    if width is None and height is None:
        raise ImageEditError("resize needs width and/or height")
    if width is not None:
        if width <= 0:
            raise ImageEditError("width must be positive")
        _check_dimensions(width, 1, "resize target")
    if height is not None:
        if height <= 0:
            raise ImageEditError("height must be positive")
        _check_dimensions(1, height, "resize target")
    if fit not in FIT_MODES:
        raise ImageEditError(
            f"fit must be one of {', '.join(FIT_MODES)}, got {fit!r}",
        )

    source_width, source_height = image.size
    target_width = width
    target_height = height
    if target_width is None:
        assert target_height is not None
        target_width = max(
            1,
            round(source_width * target_height / source_height),
        )
    if target_height is None:
        target_height = max(
            1,
            round(source_height * target_width / source_width),
        )
    _check_dimensions(target_width, target_height, "resize target")

    if fit == "exact":
        return image.resize(
            (target_width, target_height),
            Image.Resampling.LANCZOS,
        )

    scale = (
        min(target_width / source_width, target_height / source_height)
        if fit == "contain"
        else max(
            target_width / source_width,
            target_height / source_height,
        )
    )
    scaled = (
        max(1, round(source_width * scale)),
        max(1, round(source_height * scale)),
    )
    _check_dimensions(scaled[0], scaled[1], "resize target")
    resized = image.resize(scaled, Image.Resampling.LANCZOS)
    if fit == "contain":
        return resized

    left = (resized.width - target_width) // 2
    top = (resized.height - target_height) // 2
    return resized.crop(
        (left, top, left + target_width, top + target_height),
    )


def crop_image(
    image: Image.Image,
    box: tuple[int, int, int, int],
) -> Image.Image:
    """Crop a ``(left, top, right, bottom)`` box within the image."""
    if len(box) != 4:
        raise ImageEditError("crop needs a 4-item box")
    left, top, right, bottom = (int(value) for value in box)
    if right <= left or bottom <= top:
        raise ImageEditError("crop box must have a positive area")
    if left < 0 or top < 0 or right > image.width or bottom > image.height:
        raise ImageEditError(
            "crop box must stay inside "
            f"0..{image.width} x 0..{image.height}",
        )
    return image.crop((left, top, right, bottom))


def rotated_size(
    size: tuple[int, int],
    degrees: float,
) -> tuple[int, int]:
    """Bounding box of a rotated image (Pillow's ``expand`` geometry)."""
    angle = math.radians(degrees % 360)
    cos = abs(math.cos(angle))
    sin = abs(math.sin(angle))
    width, height = size
    return (
        math.ceil(width * cos + height * sin),
        math.ceil(width * sin + height * cos),
    )


def rotate_image(
    image: Image.Image,
    degrees: float = 0,
    *,
    mirror: bool = False,
) -> Image.Image:
    """Rotate clockwise; multiples of 90 are a pure pixel transpose.

    For arbitrary angles the expanded canvas is measured before rotating,
    so an oversized result is rejected before Pillow allocates it.
    """
    rotated = image
    if degrees:
        normalized = degrees % 360
        right_angles: dict[int, Image.Transpose | None] = {
            0: None,
            90: Image.Transpose.ROTATE_270,
            180: Image.Transpose.ROTATE_180,
            270: Image.Transpose.ROTATE_90,
        }
        if float(normalized).is_integer() and int(normalized) in right_angles:
            transpose = right_angles[int(normalized)]
            if transpose is not None:
                rotated = image.transpose(transpose)
        else:
            width, height = rotated_size(image.size, degrees)
            _check_dimensions(width, height, "rotated image")
            rotated = image.rotate(
                -degrees,
                resample=Image.Resampling.BICUBIC,
                expand=True,
            )
    if mirror:
        rotated = rotated.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return rotated


def _flatten_on_white(image: Image.Image) -> Image.Image:
    """Composite transparent pixels over a white background."""
    rgba = image.convert("RGBA")
    background = Image.new("RGB", rgba.size, (255, 255, 255))
    background.paste(rgba, mask=rgba.split()[-1])
    return background


def normalize_bit_depth(image: Image.Image) -> Image.Image:
    """Map 16-bit and float images into 8-bit without clipping low values.

    `convert("L")` saturates instead of scaling, which turns every 16-bit
    pixel above 255 white; these paths scale by the source range instead.
    """
    mode = image.mode
    if mode.startswith("I;16"):
        # Pillow applies a linear point transform for I mode; clipping to
        # 8 bit happens in the L conversion.
        scaled = image.convert("I").point(lambda value: value * 255.0 / 65535)
        return scaled.convert("L")
    if mode == "I":
        # 32-bit integers carry no known range, so clip instead of scale.
        return image.convert("L")
    if mode == "F":
        # Floats are assumed to be 0..1.
        return image.point(lambda value: value * 255.0).convert("L")
    return image


def prepare_for_format(
    image: Image.Image,
    image_format: str,
) -> Image.Image:
    """Normalise colour modes so the target encoder can store the image."""
    if image.mode in {"La", "RGBa"}:
        # Associated-alpha variants cannot be converted by Pillow directly.
        image = image.convert("LA" if image.mode == "La" else "RGBA")
    if image_format != "TIFF":
        image = normalize_bit_depth(image)

    if image_format == "JPEG":
        if image.mode in ALPHA_MODES or (
            image.mode == "P" and "transparency" in image.info
        ):
            return _flatten_on_white(image)
        if image.mode not in {"RGB", "L"}:
            return image.convert("RGB")
        return image
    if image_format == "WEBP":
        if image.mode in {"RGB", "RGBA"}:
            return image
        if image.mode in ALPHA_MODES or image.mode == "P":
            return image.convert("RGBA")
        return image.convert("RGB")
    if image_format == "PNG":
        if image.mode in {"RGB", "RGBA", "L", "LA", "P"}:
            return image
        if image.mode in ALPHA_MODES:
            return image.convert("RGBA")
        return image.convert("RGB")
    if image_format == "BMP":
        if image.mode in ALPHA_MODES or (
            image.mode == "P" and "transparency" in image.info
        ):
            return _flatten_on_white(image)
        if image.mode in {"RGB", "L", "P"}:
            return image
        return image.convert("RGB")
    if (
        image_format == "TIFF"
        and image.mode == "P"
        and ("transparency" in image.info)
    ):
        return image.convert("RGBA")
    if image_format == "GIF":
        if image.mode == "P" and "transparency" in image.info:
            # A palette image with a tRNS table would lose it on save.
            image = image.convert("RGBA")
        if image.mode in {"P", "L"}:
            return image
        if image.mode in ALPHA_MODES:
            rgba = image.convert("RGBA")
            palette = rgba.convert(
                "P",
                palette=Image.Palette.ADAPTIVE,
                colors=255,
            )
            transparent = rgba.split()[3].point(
                lambda value: 255 if value < 128 else 0,
            )
            palette.paste(255, mask=transparent)
            palette.info["transparency"] = 255
            return palette
        return image.convert("RGB").convert(
            "P",
            palette=Image.Palette.ADAPTIVE,
        )
    return image


def encode_image(
    image: Image.Image,
    image_format: str,
    *,
    quality: int = 85,
) -> bytes:
    """Encode an image to bytes, honouring the format's lossy knob."""
    prepared = prepare_for_format(image, image_format)
    buffer = io.BytesIO()
    options: dict[str, Any] = {"format": image_format}
    if image_format in {"JPEG", "WEBP"}:
        options["quality"] = max(1, min(100, int(quality)))
    if image_format in {"JPEG", "PNG", "WEBP"}:
        options["optimize"] = True
    prepared.save(buffer, **options)
    return buffer.getvalue()


def compress_image(
    image: Image.Image,
    *,
    max_bytes: int,
    image_format: str = "JPEG",
    start_quality: int = 90,
    min_quality: int = 25,
    min_side: int = 64,
    max_iterations: int = 40,
) -> tuple[Image.Image, bytes]:
    """Shrink an image below ``max_bytes`` by lowering quality then size.

    Returns the image that was actually encoded together with its bytes, so
    callers can report the real dimensions of a downscaled result.
    """
    if max_bytes <= 0:
        raise ImageEditError("max_bytes must be positive")
    if image_format in LOSSLESS_FORMATS:
        raise ImageEditError(
            f"{image_format} is lossless; compress to JPEG or WEBP",
        )

    current = image
    quality = max(min_quality, min(100, int(start_quality)))
    for _ in range(max_iterations):
        encoded = encode_image(current, image_format, quality=quality)
        if len(encoded) <= max_bytes:
            return current, encoded
        if quality > min_quality:
            quality = max(min_quality, quality - 5)
            continue
        if current.width <= min_side and current.height <= min_side:
            return current, encoded
        scale = max(0.1, (max_bytes / len(encoded)) ** 0.5)
        size = (
            max(1, int(current.width * scale)),
            max(1, int(current.height * scale)),
        )
        if size == current.size:
            size = (
                max(1, current.width // 2),
                max(1, current.height // 2),
            )
        current = current.resize(size, Image.Resampling.LANCZOS)
    return current, encode_image(current, image_format, quality=quality)


def rotation_degrees(value: Any) -> float:
    """Validate a rotation angle so absurd inputs stay inside the tool."""
    if isinstance(value, bool):
        raise ImageEditError("degrees must be a number")
    try:
        degrees = float(value)
    except (TypeError, OverflowError, ValueError) as exc:
        raise ImageEditError("degrees must be a finite number") from exc
    if not math.isfinite(degrees):
        raise ImageEditError("degrees must be a finite number")
    return degrees


def _apply(
    image: Image.Image,
    arguments: dict[str, Any],
) -> tuple[Image.Image, dict[str, Any]]:
    """Apply a geometric operation and return the image plus details."""
    operation = arguments["operation"]
    details: dict[str, Any] = {}
    if operation == "resize":
        return (
            resize_image(
                image,
                width=arguments.get("width"),
                height=arguments.get("height"),
                fit=arguments.get("fit", "exact"),
            ),
            details,
        )
    if operation == "crop":
        box = arguments.get("box")
        if not box:
            raise ImageEditError("crop needs a box [left, top, right, bottom]")
        return crop_image(image, tuple(box)), details
    if operation == "rotate":
        degrees = rotation_degrees(arguments.get("degrees", 90))
        mirror = bool(arguments.get("mirror", False))
        details.update(degrees=degrees, mirror=mirror)
        return rotate_image(image, degrees, mirror=mirror), details
    raise ImageEditError(f"Unsupported operation {operation!r}")


def run_pipeline(
    image: Image.Image,
    arguments: dict[str, Any],
    *,
    image_format: str,
    quality: int,
    max_bytes: int,
    auto_orient: bool,
) -> PipelineResult:
    """Run the CPU-bound edit, decode and encode work in one place."""
    operation = arguments["operation"]
    current = image
    if auto_orient:
        current = ImageOps.exif_transpose(current) or current
    details: dict[str, Any] = {}
    if operation in GEOMETRIC_OPERATIONS:
        current, details = _apply(current, arguments)
    _check_dimensions(current.width, current.height, "result image")
    if operation == "compress":
        current, encoded = compress_image(
            current,
            max_bytes=max_bytes,
            image_format=image_format,
            start_quality=quality,
        )
    else:
        encoded = encode_image(current, image_format, quality=quality)
    return PipelineResult(encoded, _describe_encoded(encoded), details)


def _output_name(
    source: Path,
    operation: str,
    image_format: str,
    requested: str | None,
) -> str:
    suffix = SUFFIX_BY_FORMAT[image_format]
    if requested:
        stem = Path(requested).stem or "image"
        return f"{stem}.{suffix}"
    token = uuid.uuid4().hex[:8]
    return f"{source.stem}-{operation}-{token}.{suffix}"


class Plugin:
    """Image editing tool registered with the public plugin SDK."""

    async def edit_image(
        self,
        context: ToolContext,
        arguments: dict[str, Any],
    ) -> ToolResult:
        operation = arguments.get("operation", "info")
        source_ref = arguments.get("path")
        try:
            if not source_ref:
                raise ImageEditError("path is required")
            if operation not in OPERATIONS:
                raise ImageEditError(
                    f"operation must be one of {', '.join(OPERATIONS)}",
                )
            try:
                source = await context.workspace_ops.resolve_path(
                    source_ref,
                )
            except RuntimeError as exc:
                raise ImageEditError(
                    f"Cannot resolve {source_ref}: {exc}",
                ) from exc
            source_format = format_for_path(source)
            data = await context.resources.run_sync(read_source, source)
            image, source_frames = await context.resources.run_sync(
                describe_source,
                data,
                source_format,
            )
            details: dict[str, Any] = {
                "source": str(source),
                "source_bytes": len(data),
                "source_frames": source_frames,
            }
            auto_orient = bool(arguments.get("auto_orient", True))

            if operation == "info":
                if auto_orient:
                    oriented = await context.resources.run_sync(
                        ImageOps.exif_transpose,
                        image,
                    )
                    image = oriented or image
                info = inspect_image(image, source_format)
                details.update(info.as_dict())
                details["frames"] = source_frames
                summary = (
                    f"info {source.name}: {info.width}x{info.height} "
                    f"{info.mode} {info.format}"
                )
                if source_frames > 1:
                    summary += f" ({source_frames} frames)"
                return ToolResult(
                    content=(ContentBlock(text=summary),),
                    metadata=details,
                )

            requested_format = arguments.get("format")
            if requested_format:
                image_format = str(requested_format).upper()
            elif operation == "compress":
                image_format = "JPEG"
            else:
                image_format = source_format
            if image_format not in MIME_BY_FORMAT:
                raise ImageEditError(
                    f"Unsupported target format {image_format!r}",
                )

            quality = int(arguments.get("quality", 85))
            max_bytes = int(arguments.get("max_bytes", 200_000))
            result = await context.resources.run_sync(
                run_pipeline,
                image,
                arguments,
                image_format=image_format,
                quality=quality,
                max_bytes=max_bytes,
                auto_orient=auto_orient,
            )
            details.update(result.details)
            encoded = result.encoded
            info = result.info

            if operation == "compress" and len(encoded) > max_bytes:
                raise ImageEditError(
                    f"Could not reach {max_bytes} bytes; the smallest "
                    f"{image_format} result was {len(encoded)} bytes. "
                    "Raise max_bytes or downscale the image first.",
                )

            name = _output_name(
                source,
                operation,
                image_format,
                arguments.get("output_name"),
            )
            attachment = await context.media.awrite(
                name,
                encoded,
                mime_type=MIME_BY_FORMAT[image_format],
            )
            details.update(info.as_dict())
            details.update(bytes=len(encoded), output=name)
            context.logger.info(
                "image_edit completed",
                fields={
                    "operation": operation,
                    "bytes": len(encoded),
                    "dimensions": f"{info.width}x{info.height}",
                },
            )
            summary = (
                f"{operation} {source.name}: {info.width}x{info.height} "
                f"{image_format}, {len(encoded)} bytes -> {name}"
            )
            if source_frames > 1:
                summary += f" (first of {source_frames} frames)"
            return ToolResult(
                content=(
                    ContentBlock(text=summary),
                    ContentBlock(type="image", attachment=attachment),
                ),
                metadata=details,
            )
        except (
            ImageEditError,
            Image.DecompressionBombError,
            SDKError,
            OSError,
            TypeError,
            ValueError,
        ) as exc:
            message = str(exc) if str(exc) else exc.__class__.__name__
            context.logger.warning(
                "image_edit failed",
                fields={"operation": operation, "error": message},
            )
            return ToolResult(
                content=(ContentBlock(text=f"image_edit failed: {message}"),),
                is_error=True,
            )

    def register(self, context: PluginContext) -> None:
        context.register_tool(
            ToolSpec(
                name="edit_image",
                description=(
                    "Edit a workspace image offline: resize, crop, rotate, "
                    "convert formats, compress to a byte budget, or inspect "
                    "dimensions. Returns the edited image as an attachment."
                ),
                handler=self.edit_image,
                input_schema={
                    "type": "object",
                    "properties": {
                        "operation": {
                            "type": "string",
                            "enum": list(OPERATIONS),
                            "description": "Operation to apply.",
                        },
                        "path": {
                            "type": "string",
                            "description": ("Workspace-relative image path."),
                        },
                        "width": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": MAX_DIMENSION,
                        },
                        "height": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": MAX_DIMENSION,
                        },
                        "fit": {
                            "type": "string",
                            "enum": list(FIT_MODES),
                            "description": (
                                "exact stretches to the given size, "
                                "contain fits inside the box without "
                                "padding, cover fills the box and "
                                "centre-crops."
                            ),
                        },
                        "box": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "minItems": 4,
                            "maxItems": 4,
                            "description": (
                                "Crop box [left, top, right, bottom]."
                            ),
                        },
                        "degrees": {
                            "type": "number",
                            "description": ("Clockwise rotation in degrees."),
                        },
                        "mirror": {
                            "type": "boolean",
                            "description": "Mirror horizontally.",
                        },
                        "format": {
                            "type": "string",
                            "enum": sorted(MIME_BY_FORMAT),
                            "description": (
                                "Target format; defaults to the source "
                                "format and to JPEG for compress."
                            ),
                        },
                        "quality": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": (
                                "Starting lossy quality for JPEG/WEBP."
                            ),
                        },
                        "max_bytes": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "Byte budget for compress.",
                        },
                        "auto_orient": {
                            "type": "boolean",
                            "description": (
                                "Apply EXIF orientation before editing."
                            ),
                        },
                        "output_name": {
                            "type": "string",
                            "description": (
                                "Media name for the result; its suffix is "
                                "replaced with the real format's suffix."
                            ),
                        },
                    },
                    "required": ["operation", "path"],
                    "additionalProperties": False,
                },
                enabled=True,
                tool_type="file",
                target_param="path",
                icon="🖼",
                timeout=120,
            ),
        )


plugin = Plugin()
