# -*- coding: utf-8 -*-
"""Locate visual targets in the current authorized window."""

import base64
import io
import re
import shutil
import subprocess
from copy import copy

from PIL import Image, ImageChops, ImageFilter, ImageStat

from .transcript import quantity

TESSERACT = shutil.which("tesseract") or shutil.which(
    "tesseract",
    path="/opt/homebrew/bin:/usr/local/bin",
)
EDGE_MARKS = re.compile(r"^(?:(?:[^\w\s]|_)+ )+|(?: (?:[^\w\s]|_)+)+$")


def repeat_limit(text):
    """The model cannot enable repetition or supply its own upper bound."""
    if not re.search(r"点击|点按|\bclick\b", text, re.I) or re.search(
        r"不要|不用|别点|停止|取消|\b(?:not|never|stop|don't)\b",
        text,
        re.I,
    ):
        return 0
    if not re.search(
        r"连续|依次|逐个|反复|successive|in succession|one by one",
        text,
        re.I,
    ):
        return 0
    if not re.search(r"移动|变化|出现|不同位置|moving|appear|relocate", text, re.I):
        return 0
    count, _ = quantity(
        text,
        r"[个次]|(?:times|successive|targets|objects|items)\b",
    )
    return count if count < 100 else 0


def _image(view, mode="L"):
    with Image.open(io.BytesIO(base64.b64decode(view["jpeg"]))) as image:
        return image.convert(mode)


def _region(jpeg, bounds, mode="L"):
    image = _image({"jpeg": jpeg}, mode)
    x, y, x2, y2 = bounds
    return image.crop(
        (
            round(x * image.width),
            round(y * image.height),
            round(x2 * image.width),
            round(y2 * image.height),
        ),
    )


def region_signature(jpeg, bounds, mode="L"):
    return _region(jpeg, bounds, mode).resize((48, 32))


def changed_region(before, after, min_pixels=16):
    bins = ImageChops.difference(before, after).histogram()
    return sum(bins[24:]) >= min_pixels


def region_sequence(frames, bounds):
    if len(frames) < 3:
        return None
    crops = [
        _region(frames[index][1], bounds, "RGB")
        for index in (0, len(frames) // 2, len(frames) - 1)
    ]
    if min(crops[0].size) < 4 or any(
        crop.size != crops[0].size for crop in crops
    ):
        return None
    signatures = [crop.convert("L").resize((48, 32)) for crop in crops]
    if not all(map(changed_region, signatures, signatures[1:])):
        return None
    for crop in crops:
        crop.thumbnail((320, 180))
    width, height = crops[0].size
    sequence = Image.new("RGB", (3 * width + 8, height), "white")
    for index, crop in enumerate(crops):
        sequence.paste(crop, (index * (width + 4), 0))
    with io.BytesIO() as out:
        sequence.save(out, format="JPEG", quality=80)
        return base64.b64encode(out.getvalue()).decode("ascii")


def region_has_color(jpeg, bounds, color):
    image = region_signature(jpeg, bounds, "RGB")
    red, green, blue = (
        channel.point(lambda value: 255 if abs(value - expected) <= 28 else 0)
        for channel, expected in zip(image.split(), color)
    )
    matching = ImageChops.darker(ImageChops.darker(red, green), blue)
    return matching.histogram()[255] * 4 >= image.width * image.height


def region_has_text(jpeg, bounds, label):
    with io.BytesIO() as out:
        _region(jpeg, bounds).save(out, format="PNG")
        pixels = out.getvalue()
    try:
        result = subprocess.run(
            [TESSERACT, "stdin", "stdout", "--psm", "7", "-l", "eng"],
            input=pixels,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=0.3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    actual = result.stdout.decode("utf-8", errors="replace").casefold().split()
    actual = " ".join(actual)
    expected = " ".join(label.casefold().split())
    return result.returncode == 0 and expected in (
        actual,
        EDGE_MARKS.sub("", actual),
    )


def relative_region(view, bounds):
    return tuple(
        coordinate / view[key]
        for coordinate, key in zip(
            bounds,
            ("width", "height", "width", "height"),
        )
    )


def region_changed(old, new, bounds):
    """Measure visual change within the region the planner selected."""
    if (old["width"], old["height"]) != (new["width"], new["height"]):
        return True
    region = relative_region(old, bounds)
    return changed_region(
        region_signature(old["jpeg"], region),
        region_signature(new["jpeg"], region),
    )


def drag_endpoints_unchanged(old, new, args):
    width, height = old["width"], old["height"]
    points = args.get("points") or [
        (args["x"], args["y"]),
        (args["x2"], args["y2"]),
    ]
    radius = max(8, min(width, height) // 32)
    return not any(
        region_changed(
            old,
            new,
            (
                max(0, x - radius),
                max(0, y - radius),
                min(width, x + radius),
                min(height, y + radius),
            ),
        )
        for x, y in (points[0], points[-1])
    )


def local_change(old, new, origin):
    """Bound both the last step and the drift since the plan's first frame."""
    if not all(v.get("jpeg") for v in (old, new, origin)):
        return False
    size = (128, 80)
    a, b = (_image(v).resize(size) for v in (old, new))
    delta = ImageChops.difference(a, b)
    if origin is not old:
        start = _image(origin).resize(size)
        delta = ImageChops.lighter(delta, ImageChops.difference(start, b))
    mask = delta.point(lambda p: 255 if p > 24 else 0)
    bounds = mask.getbbox()
    if not bounds:
        return False
    left, top, right, bottom = bounds
    area = a.width * a.height
    return (
        top >= a.height // 10
        and (right - left) * (bottom - top) <= area // 4
        and mask.histogram()[255] <= area // 10
    )


def _grid_span(profile, index):
    """Locate a one-based interval between evenly spaced grid lines."""
    lines = [
        i
        for i in range(2, len(profile) - 2)
        if profile[i - 1] >= profile[i] < profile[i + 1]
        and min(profile[i - 2], profile[i + 2]) - profile[i] > 10
    ]
    size = max(4, index + 1)
    for start in range(len(lines) - size + 1):
        run = lines[start : start + size]
        a, b = run[:2]
        step = b - a
        if step >= 8 and all(
            abs(y - x - step) <= 1 for x, y in zip(run, run[1:])
        ):
            return run[index - 1], run[index]
    return None


def grid_point(view, cell, *, initial=None):
    """Find an empty cell in a regular grid below its mirrored editor."""
    if not view.get("jpeg") or not view.get("coordinate_available", True):
        return None
    image = _image(view)
    w, h = image.size
    top = sum(cell.editor_rect[1::2])
    if (w, h) != (view["width"], view["height"]) or not 0 < top < h:
        return None
    grid = image.crop((0, top, w, h))
    cols = grid.resize((w, 1), Image.Resampling.BOX).tobytes()
    rows = grid.resize((1, grid.height), Image.Resampling.BOX).tobytes()
    x = _grid_span(cols, cell.column)
    y = _grid_span(rows, int(cell.row))
    if not x or not y:
        return None
    # Exclude the selection border and its corner handle.
    area = grid.crop((x[0] + 3, y[0] + 3, x[1] - 2, y[1] - 2))
    point = sum(x) // 2, top + sum(y) // 2
    low, high = area.getextrema()
    if high - low <= 40:
        return point
    # Text can overflow from the cell just entered on the left. Only use
    # clear space in a cell that was visibly empty at the same position.
    if initial and grid_point(initial, cell) == point:
        w, h = area.size
        low, high = area.crop((w // 2, 0, w, h)).getextrema()
        if high - low <= 40:
            return point[0] + w // 4, point[1]
    return None


class Tracker:
    """Only accept a unique translation of the original textured patch."""

    radius = 24
    max_error = 14

    @classmethod
    def visible_point(cls, old, view, x, y):
        """Keep a fresh edge proposal inside a visibly changed region."""
        r = cls.radius
        w, h = view["width"], view["height"]
        a, b = min(max(r, x), w - r), min(max(r, y), h - r)
        distance = max(abs(a - x), abs(b - y))
        if (
            not 0 < distance <= r // 2
            or view.get("surface")
            or view.get("change")
            or any(
                old.get(k) != view.get(k)
                for k in ("app", "title", "width", "height")
            )
        ):
            return None
        image = _image(view)
        if cls._patch(image, a, b) is None:
            return None
        delta = ImageChops.difference(_image(old), image)
        if delta.getpixel((x, y)) <= 32:
            return None
        # Prefer a full template. A clipped target allows one click only,
        # strictly inside the changed pixels and away from static borders.
        for i in range(distance, -1, -1):
            u = x + round((a - x) * i / distance)
            v = y + round((b - y) * i / distance)
            box = min(x, u - 3), min(y, v - 3), max(x, u + 4), max(y, v + 4)
            if delta.crop(box).getextrema()[0] > 32:
                return {"x": u, "y": v}
        return None

    def __init__(self, view, x, y):
        self.view = view
        self.point = x, y
        self.patch = self._patch(_image(view), x, y)

    @classmethod
    def _patch(cls, image, x, y):
        r = cls.radius
        if r <= x <= image.width - r and r <= y <= image.height - r:
            patch = image.crop((x - r, y - r, x + r, y + r))
            # A small textured center can be surrounded by a flat margin.
            inset = r // 2
            if (
                ImageStat.Stat(patch).stddev[0] >= 20
                or ImageStat.Stat(
                    patch.crop((inset, inset, 2 * r - inset, 2 * r - inset)),
                ).stddev[0]
                >= 20
            ):
                return patch
        return None

    def _difference(self, image, x, y):
        patch = self._patch(image, x, y)
        if patch is None:
            return float("inf")
        return ImageStat.Stat(ImageChops.difference(self.patch, patch)).mean[0]

    def locate_start(self, first, settled):
        """A large preview may shrink when the activity starts."""
        point = self.locate(settled)
        if point or self.patch is None or first.get("change"):
            return point
        x, y = self.point
        r = self.radius * 2
        old = _image(self.view)
        if not (r <= x <= old.width - r and r <= y <= old.height - r):
            return None
        current = _image(settled)
        if self._difference(current, x, y) <= self.max_error:
            return None
        small = copy(self)
        small.patch = old.crop((x - r, y - r, x + r, y + r)).resize(
            self.patch.size,
        )
        point = small.locate(first)
        if not point:
            return None
        # Require a newly appeared match in both frames, then lock its size.
        pos = small.point
        if small._difference(old, *pos) <= self.max_error or not small.locate(
            settled,
            recheck=True,
        ):
            return None
        self.view, self.point = settled, pos
        self.patch = self._patch(current, *pos)
        return point

    def locate(self, view, *, recheck=False):
        if self.patch is None or view.get("surface") or view.get("change"):
            return None
        if any(
            self.view.get(k) != view.get(k)
            for k in ("app", "title", "width", "height")
        ):
            return None
        image = _image(view)
        # Intersect sparse sample matches in C, then compare the entire patch.
        r = self.radius
        w, h = image.width - 2 * r + 1, image.height - 2 * r + 1
        left = top = 0
        mask = Image.new("L", (w, h), 255)
        # Smooth isolated JPEG and sampling noise only for the coarse search.
        blur = ImageFilter.BoxBlur(1)
        smooth, template = image.filter(blur), self.patch.filter(blur)
        # Refine broad matches on low-contrast backgrounds before scoring.
        for tolerance in (34, 22):
            for i in range(4, 2 * r, 8):
                for j in range(4, 2 * r, 8):
                    sample = template.getpixel((i, j))
                    x, y = left + i, top + j
                    band = smooth.crop((x, y, x + mask.width, y + mask.height))
                    mask = ImageChops.darker(
                        mask,
                        band.point(
                            lambda p: 255
                            if abs(p - sample) < tolerance
                            else 0,
                        ),
                    )
                # Shrink the search without losing any surviving candidate.
                box = mask.getbbox()
                if not box:
                    return None
                left += box[0]
                top += box[1]
                mask = mask.crop(box)
            if max(mask.size) <= 2 * r and mask.histogram()[255] <= 128:
                break
        else:
            return None
        # Sparse samples can also hit nearby edges. Score actual matches,
        # never the midpoint between them.
        matches = []
        for index, hit in enumerate(mask.tobytes()):
            if not hit:
                continue
            dy, dx = divmod(index, mask.width)
            x, y = left + dx + r, top + dy + r
            if (score := self._difference(image, x, y)) <= self.max_error:
                matches.append((score, x, y))
        if not matches:
            return None
        score, x, y = min(matches)
        if any(max(abs(x - a), abs(y - b)) > r // 2 for _, a, b in matches):
            return None
        distance = max(abs(x - self.point[0]), abs(y - self.point[1]))
        if recheck:
            # The best match can jitter slightly. Require a fresh match at
            # the exact original point and never redirect a rejected click.
            if (
                distance > 2
                or self._difference(image, *self.point) > self.max_error
            ):
                return None
            return {"x": self.point[0], "y": self.point[1]}
        # Overlapping positions need evidence of motion in both frames.
        # The old location must lose the pattern and the new one gain it.
        if distance < r and (
            distance <= r // 2
            or score > self.max_error / 2
            or self._difference(image, *self.point) <= self.max_error
            or self._difference(_image(self.view), x, y) <= self.max_error
        ):
            return None
        self.view = view
        self.point = x, y
        return {"x": x, "y": y}
