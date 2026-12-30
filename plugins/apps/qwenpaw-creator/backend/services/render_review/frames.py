# -*- coding: utf-8 -*-
# flake8: noqa: E501
"""Frame and audio evidence extraction for the render self-review loop.

Frames are sampled uniformly across the full duration (first and last frame
always included) and resized to the VLM video resolution budget via the
vendored ``image_budget.smart_resize``. The audio profile summarizes the
ffmpeg ebur128 momentary-loudness timeline into silence/active segments for
the voiceover and engineering dimensions.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

from schemas.render_review import AudioProfile, LoudnessSegment, ReviewFrame
from services.runtime_files.media_probe import probe_media
from services.runtime_files.runtime_dependencies import resolve_ffmpeg
from utils.logger import setup_logger
from vendor.media_toolkit.image_budget import (
    VIDEO_BUDGET_TOKENS,
    VIDEO_MIN_PIXELS,
    budget_to_pixels,
    smart_resize,
)

logger = setup_logger("creator.render_review.frames")

_FFMPEG_TIMEOUT_SECONDS = 120
# Momentary loudness below this is treated as silence for segmenting.
# -55 keeps quiet ambient beds (≈-50 LUFS) out of the silence class while
# still catching muted/dropped tracks (≤-70 LUFS).
_SILENCE_LUFS = -55.0
# ebur128 emits ~10 samples/second; merge runs shorter than this.
_MIN_SEGMENT_MS = 400
# The ebur128 momentary window (400ms) reads -120 LUFS until it fills up;
# drop that warm-up so clips never show a fake leading silence.
_EBUR128_WARMUP_SECONDS = 0.43

_EBUR128_LINE = re.compile(
    r"t:\s*(?P<t>[0-9.]+)\s+TARGET:\s*-?[0-9.]+ LUFS\s+M:\s*(?P<m>-?[0-9.]+|nan)",
)
_EBUR128_INTEGRATED = re.compile(r"I:\s*(-?[0-9.]+)\s*LUFS")


class RenderReviewError(RuntimeError):
    """Evidence extraction for the self-review loop failed."""


def _require_ffmpeg() -> str:
    path = resolve_ffmpeg()
    if not path:
        raise RenderReviewError("ffmpeg is not available for render review")
    return path


# Sampling reserves a pair of frames around every internal unit
# boundary: the split audit needs one frame on each side of the cut, and
# a uniform grid over a 60-120s render leaves gaps wider than the
# reviewer's 1.5s tolerance, so every boundary would pass for lack of
# evidence.
_BOUNDARY_PROBE_SECONDS = 0.5
_BOUNDARY_SIDE_TOLERANCE_SECONDS = 1.5


def _evenly_spaced_boundaries(
    boundaries: Sequence[float],
    count: int,
) -> list[float]:
    """``count`` boundaries spread across the timeline, ends included.

    Picking front-to-back would spend the whole budget on the first cuts
    and leave the back half of a dense cut pattern with no evidence at
    all, so the frames must span the film even when the budget cannot
    cover every boundary.
    """
    if count <= 0 or not boundaries:
        return []
    if count >= len(boundaries):
        return list(boundaries)
    if count == 1:
        return [boundaries[len(boundaries) // 2]]
    step = (len(boundaries) - 1) / (count - 1)
    return sorted({boundaries[round(index * step)] for index in range(count)})


def _fill_largest_gaps(stamps: list[float], target: int) -> None:
    """Spend remaining frames on the widest uncovered span, repeatedly."""
    while len(stamps) < target:
        ordered = sorted(stamps)
        gaps = sorted(
            (
                (ordered[index + 1] - ordered[index], index)
                for index in range(len(ordered) - 1)
            ),
            reverse=True,
        )
        for _span, index in gaps:
            midpoint = round((ordered[index] + ordered[index + 1]) / 2, 3)
            if all(abs(midpoint - kept) > 0.25 for kept in stamps):
                stamps.append(midpoint)
                break
        else:
            return


def _frame_timestamps(
    duration_seconds: float,
    max_frames: int,
    boundary_seconds: Sequence[float] | None = None,
) -> list[float]:
    """Timestamps for the review frames; first and last always sampled.

    Boundary pairs take the budget first (one probe per side at ±0.5s),
    but picked evenly across the timeline — a dense cut pattern must not
    starve the second half. The opening window keeps its extra probes
    (title cards and hooks live behind entrance animations), and any
    remaining budget goes to the widest uncovered gap so the VLM keeps a
    usable ladder of frames over the whole film. Boundaries the budget
    cannot cover are reported by ``_uncovered_boundaries``.
    """
    if duration_seconds <= 0:
        return [0.0]
    last = max(0.0, duration_seconds - 0.04)
    max_frames = max(2, int(max_frames))
    if last <= 0:
        return [0.0]
    # About one frame per second, capped by max_frames, at least two frames.
    target = max(2, min(max_frames, int(last) + 1))
    stamps: list[float] = [0.0, last]
    boundaries = sorted(
        {
            round(float(value), 3)
            for value in boundary_seconds or []
            if 0.0 < float(value) < last
        },
    )
    pair_budget = max(0, (target - len(stamps)) // 2)
    for boundary in _evenly_spaced_boundaries(boundaries, pair_budget):
        for probe in (
            boundary - _BOUNDARY_PROBE_SECONDS,
            boundary + _BOUNDARY_PROBE_SECONDS,
        ):
            probe = round(min(last, max(0.0, probe)), 3)
            if all(abs(probe - kept) > 0.2 for kept in stamps):
                stamps.append(probe)
    if duration_seconds > 6 and len(stamps) < target:
        for probe in (0.8, 1.8, 2.8):
            if len(stamps) >= target or probe >= last:
                break
            if all(abs(probe - kept) > 0.4 for kept in stamps):
                stamps.append(round(probe, 3))
    _fill_largest_gaps(stamps, target)
    return sorted(set(stamps))


def _uncovered_boundaries(
    boundary_seconds: Sequence[float] | None,
    timestamps: Sequence[float],
    tolerance: float = _BOUNDARY_SIDE_TOLERANCE_SECONDS,
) -> list[float]:
    """Boundaries without a frame on both sides inside ``tolerance``."""
    missing: list[float] = []
    for boundary in sorted({float(value) for value in boundary_seconds or []}):
        before = [stamp for stamp in timestamps if stamp <= boundary - 0.02]
        after = [stamp for stamp in timestamps if stamp >= boundary + 0.02]
        covered_before = bool(before) and boundary - before[-1] <= tolerance
        covered_after = bool(after) and after[0] - boundary <= tolerance
        if not (covered_before and covered_after):
            missing.append(boundary)
    return missing


def _run_frame_grab(
    ffmpeg: str,
    seek_args: list[str],
    video_path: Path,
    target_width: int,
    target_height: int,
    frame_path: Path,
) -> subprocess.CompletedProcess[str]:
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        *seek_args,
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-vf",
        # out_range=jpeg: newer ffmpeg mjpeg encoders reject
        # limited-range YUV; -strict unofficial keeps ffmpeg 8 tolerant
        # when the decoded range stays unspecified near EOF.
        f"scale={target_width}:{target_height}:out_range=jpeg",
        "-q:v",
        "3",
        "-strict",
        "unofficial",
        "-y",
        str(frame_path),
    ]
    return subprocess.run(
        command,
        # Detach stdin so ffmpeg is not suspended by SIGTTIN when it reads
        # the tty from a background process group.
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_FFMPEG_TIMEOUT_SECONDS,
        check=False,
    )


def extract_review_frames(
    video_path: Path,
    *,
    max_frames: int = 24,
    output_dir: Path | None = None,
    boundary_seconds: Sequence[float] | None = None,
) -> list[ReviewFrame]:
    """Extract evidence frames resized to the VLM video budget."""
    if not video_path.is_file():
        raise RenderReviewError(f"video not found: {video_path}")
    ffmpeg = _require_ffmpeg()
    if output_dir is None:
        output_dir = Path(tempfile.mkdtemp(prefix="render-review-frames-"))
    probe = probe_media(str(video_path))
    duration = probe.duration_seconds or 0.0
    height = probe.height or 720
    width = probe.width or 1280
    target_height, target_width = smart_resize(
        height,
        width,
        VIDEO_MIN_PIXELS,
        budget_to_pixels("normal", VIDEO_BUDGET_TOKENS),
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamps = _frame_timestamps(duration, max_frames, boundary_seconds)
    missing = _uncovered_boundaries(boundary_seconds, timestamps)
    if missing:
        logger.warning(
            "render review frames miss %d unit boundary(ies) (budget %d): %s",
            len(missing),
            max_frames,
            ", ".join(f"{value:.2f}s" for value in missing[:12]),
        )
    frames: list[ReviewFrame] = []
    for index, timestamp in enumerate(timestamps):
        timestamp_ms = int(round(timestamp * 1000))
        frame_path = output_dir / f"frame-{index:02d}-{timestamp_ms}ms.jpg"
        result = _run_frame_grab(
            ffmpeg,
            ["-ss", f"{timestamp:.3f}"],
            video_path,
            target_width,
            target_height,
            frame_path,
        )
        if result.returncode != 0 or not frame_path.is_file():
            # A fast seek can land past the final packet; grab the tail
            # frame relative to EOF instead of dropping the mandatory
            # last-frame evidence. A -0.5s window can still decode zero
            # frames when the final GOP is longer (ffmpeg exits 0 with an
            # empty output), so widen the window before giving up.
            for sseof_window in ("-0.5", "-2.0"):
                result = _run_frame_grab(
                    ffmpeg,
                    ["-sseof", sseof_window],
                    video_path,
                    target_width,
                    target_height,
                    frame_path,
                )
                if result.returncode == 0 and frame_path.is_file():
                    break
        if result.returncode != 0 or not frame_path.is_file():
            stderr = (result.stderr or "").strip()[:500]
            raise RenderReviewError(
                f"frame extraction failed at {timestamp:.3f}s: "
                + (
                    stderr
                    or (
                        f"ffmpeg exit={result.returncode} produced no "
                        "frame (empty tail GOP?)"
                    )
                ),
            )
        frames.append(
            ReviewFrame(
                timestamp_ms=timestamp_ms,
                image_path=str(frame_path),
            ),
        )
    logger.info(
        "render review frames extracted: video=%s frames=%d size=%dx%d",
        video_path.name,
        len(frames),
        target_width,
        target_height,
    )
    return frames


def _segment_loudness(
    samples: list[tuple[float, float]],
) -> list[LoudnessSegment]:
    """Merge ~100ms ebur128 momentary samples into silence/active segments."""
    segments: list[LoudnessSegment] = []
    run_start_ms: int | None = None
    run_values: list[float] = []
    run_silent = False
    previous_ms = 0

    def close_run(end_ms: int) -> None:
        if run_start_ms is None or end_ms <= run_start_ms:
            return
        mean = sum(run_values) / len(run_values) if run_values else -120.0
        segments.append(
            LoudnessSegment(
                start_ms=run_start_ms,
                end_ms=end_ms,
                mean_momentary_lufs=round(mean, 1),
                silent=run_silent,
            ),
        )

    for timestamp, momentary in samples:
        sample_ms = int(round(timestamp * 1000))
        silent = momentary < _SILENCE_LUFS
        if run_start_ms is None:
            run_start_ms = 0
            run_silent = silent
        elif silent != run_silent:
            close_run(previous_ms)
            run_start_ms = previous_ms
            run_values = []
            run_silent = silent
        run_values.append(momentary)
        previous_ms = sample_ms
    close_run(previous_ms)
    # Absorb blips shorter than the minimum segment into their neighbours.
    merged: list[LoudnessSegment] = []
    for segment in segments:
        duration_ms = segment.end_ms - segment.start_ms
        if (
            merged
            and duration_ms < _MIN_SEGMENT_MS
            and segment is not segments[-1]
        ):
            head = merged[-1]
            merged[-1] = head.model_copy(update={"end_ms": segment.end_ms})
            continue
        if merged and merged[-1].silent == segment.silent:
            head = merged[-1]
            merged[-1] = head.model_copy(update={"end_ms": segment.end_ms})
            continue
        merged.append(segment)
    return merged


def probe_audio_profile(video_path: Path) -> AudioProfile:
    """Summarize the audio track with ffmpeg ebur128 (empty when no audio)."""
    if not video_path.is_file():
        raise RenderReviewError(f"video not found: {video_path}")
    probe = probe_media(str(video_path))
    if not probe.has_audio:
        return AudioProfile(has_audio=False)
    ffmpeg = _require_ffmpeg()
    command = [
        ffmpeg,
        "-hide_banner",
        "-nostats",
        "-i",
        str(video_path),
        "-vn",
        "-af",
        "ebur128",
        "-f",
        "null",
        "-",
    ]
    result = subprocess.run(
        command,
        # Detach stdin so ffmpeg is not suspended by SIGTTIN when it reads
        # the tty from a background process group.
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_FFMPEG_TIMEOUT_SECONDS,
        check=False,
    )
    stderr = result.stderr or ""
    if result.returncode != 0:
        raise RenderReviewError(
            f"ebur128 probe failed: {stderr.strip()[:500]}",
        )
    samples: list[tuple[float, float]] = []
    for match in _EBUR128_LINE.finditer(stderr):
        timestamp = float(match.group("t"))
        if timestamp < _EBUR128_WARMUP_SECONDS:
            continue
        momentary_raw = match.group("m")
        momentary = -120.0 if momentary_raw == "nan" else float(momentary_raw)
        samples.append((timestamp, momentary))
    integrated: float | None = None
    summary_index = stderr.rfind("Summary:")
    if summary_index >= 0:
        integrated_match = _EBUR128_INTEGRATED.search(
            stderr[summary_index:],
        )
        if integrated_match is not None:
            integrated = float(integrated_match.group(1))
    return AudioProfile(
        has_audio=True,
        integrated_lufs=integrated,
        loudness_segments=_segment_loudness(samples),
    )


__all__ = [
    "RenderReviewError",
    "extract_review_frames",
    "probe_audio_profile",
]
