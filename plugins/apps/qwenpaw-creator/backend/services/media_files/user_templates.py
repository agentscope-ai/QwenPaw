# -*- coding: utf-8 -*-
"""User-created video templates persisted to the data root.

Unlike the built-in ``VideoTemplate`` presets in ``video_templates.py``,
user templates are extracted from an existing project's timeline and
stored as individual JSON files under ``$CREATOR_DATA_ROOT/user-templates/``.
"""
from __future__ import annotations

import json
import re
import statistics
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from services.storage_root import require_creator_data_root

_USER_TEMPLATE_DIR_NAME = "user-templates"
_USER_TEMPLATE_PREFIX = "user:"
# Template ids are turned into file names; anything outside this shape (or
# a tail containing "..") could walk out of the template directory and read
# arbitrary JSON through load_user_template (public PoC: id="../../x").
_TEMPLATE_ID_RE = re.compile(r"^(?:user|builtin):[A-Za-z0-9_.-]{1,64}$")
# Built-in replica templates ship inside the plugin (templates/<slug>/),
# unlike plain style presets they carry a ReplicaRecipe plus their own
# source/subject/person assets. Relative refs resolve against the slug dir.
_BUILTIN_TEMPLATE_DIR_NAME = "templates"

_CONCEPT_CAPTIONS_RE = re.compile(r"字幕蓝图:\s*([^\|]+)")
_CONCEPT_OPENING_RE = re.compile(r"片头字幕:\s*(\S+)")
_CONCEPT_CLOSING_RE = re.compile(r"片尾字幕:\s*(\S+)")
_SIG_TRANSITION_RE = re.compile(
    r"默认转场:\s*(\S+?)\s*\(([\d.]+)s\)",
)

# Rhythm thresholds. A cut averaging under two seconds per shot reads as
# fast, and shots per minute is what makes a body feel dense; both are
# measured from the finished timeline rather than asked of the author.
_ENERGY_HIGH_UNDER_SECONDS = 2.0
_ENERGY_MID_UNDER_SECONDS = 4.5
_DENSITY_LOW_UNDER_PER_MINUTE = 6.0
_DENSITY_MID_UNDER_PER_MINUTE = 14.0
_BEAT_TEXT_LIMIT = 80


def _read_creator_version() -> str:
    # Templates are stamped with the Creator plugin version so that, within the
    # same version, the schema is stable and loads/edits directly with no
    # migration; only version-less (older) files go through legacy migration.
    try:
        manifest = Path(__file__).resolve().parents[3] / "plugin.json"
        return str(json.loads(manifest.read_text())["version"])
    except Exception:
        return "2.0.8"


CREATOR_TEMPLATE_VERSION = _read_creator_version()


class TemplateProvenance(BaseModel):
    """Where a replicated template came from, kept for attribution.

    A template saved from the user's own film leaves this empty. A
    template derived from an external reference video records its source,
    so a structure can always be traced back to the author it was read
    from instead of being presented as original work.
    """

    source_url: str = ""
    source_platform: str = ""
    source_title: str = ""
    source_author: str = ""
    captured_at: str = ""
    note: str = ""


class ReplicaTarget(BaseModel):
    """One targeted person crop mapped to a subject reference ordinal."""

    person_ref: str = ""
    subject_index: int = 0


class ReplicaRecipe(BaseModel):
    """How to re-create a reference video, consumed by the replica service.

    ``subject_swap`` keeps the plot/camera/original audio and replaces the
    subject (edit + ffmpeg remux). ``narrative_rewrite`` keeps the character
    identity but drives a new plot via reference-to-video (audio regenerated).
    """

    mode: Literal["subject_swap", "narrative_rewrite"] = "subject_swap"
    source_url: str = ""
    source_platform: str = ""
    subject_references: list[str] = Field(default_factory=list)
    edit_model: str = "wan3.0-video"
    # 0 = auto: use the edit model's max input seconds to minimise cuts.
    segment_seconds: float = 0.0
    audio_policy: Literal["remux_origin", "regenerate"] = "remux_origin"
    narrative_prompt: str = ""
    # Base edit instruction carried by the template (save-as seeds it from
    # the instruction actually sent); empty = count-aware default suffix.
    edit_prompt: str = ""
    # Targeted persons (self-contained crop paths) -> subject ordinals.
    targets: list[ReplicaTarget] = Field(default_factory=list)
    # Scene image path replacing the MV background; empty keeps original.
    background_ref: str = ""


class UserVideoTemplate(BaseModel):
    template_id: str
    name: str
    description: str = ""
    content_type: str = ""
    scenario: Literal["short_drama", "video_edit", "general"] = "general"
    opening_caption_blueprint: str = ""
    closing_caption_blueprint: str = ""
    default_transition_kind: str = "fade"
    transition_blend_seconds: float = 0.4
    caption_blueprint_order: list[str] = Field(default_factory=list)
    color_grade: str = ""
    energy: Literal["low", "mid", "high"] = "mid"
    density: Literal["low", "mid", "high"] = "mid"
    decoration: Literal["low", "mid", "high"] = "mid"
    design_floor_opening: str = ""
    design_floor_transitions: str = ""
    design_floor_body: str = ""
    design_floor_ending: str = ""
    preview_description: str = ""
    icon_emoji: str = "\u2728"
    # Measured structure. ``edit_plan`` only carries taste for projects
    # started from a template, so a free-form film would otherwise
    # extract as an entirely empty preset while its cut stays on disk.
    shot_count: int = 0
    shot_durations_seconds: list[float] = Field(default_factory=list)
    avg_shot_seconds: float = 0.0
    median_shot_seconds: float = 0.0
    total_duration_seconds: float = 0.0
    narrative_beats: list[str] = Field(default_factory=list)
    overlay_layers: int = 0
    pacing: str = ""
    aspect_ratio: str = ""
    resolution: str = ""
    platform: str = ""
    subtitle_policy: str = ""
    derivation: list[str] = Field(default_factory=list)
    provenance: TemplateProvenance = Field(default_factory=TemplateProvenance)
    replica: ReplicaRecipe | None = None
    version: str = CREATOR_TEMPLATE_VERSION


def _template_dir() -> Path:
    root = require_creator_data_root()
    directory = root / _USER_TEMPLATE_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _is_safe_template_id(template_id: str) -> bool:
    if not _TEMPLATE_ID_RE.fullmatch(template_id or ""):
        return False
    tail = template_id.split(":", 1)[1]
    return ".." not in tail and not tail.startswith(".")


def _template_path(template_id: str) -> Path:
    if not _is_safe_template_id(template_id):
        raise ValueError(f"非法模板 id: {template_id!r}")
    safe_name = template_id.replace(":", "_")
    return _template_dir() / f"{safe_name}.json"


def _generate_id() -> str:
    return f"{_USER_TEMPLATE_PREFIX}{uuid.uuid4().hex[:8]}"


def new_template_id() -> str:
    """Mint a user template id before anything is written to disk.

    A replication candidate needs a stable id to preview and edit under
    while it is still unsaved.
    """
    return _generate_id()


def _parse_concept(concept: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "opening_caption_blueprint": "",
        "closing_caption_blueprint": "",
        "caption_blueprint_order": [],
    }
    captions_match = _CONCEPT_CAPTIONS_RE.search(concept)
    if captions_match:
        raw = captions_match.group(1).strip()
        result["caption_blueprint_order"] = [
            s.strip() for s in raw.split(",") if s.strip()
        ]
    opening_match = _CONCEPT_OPENING_RE.search(concept)
    if opening_match:
        result["opening_caption_blueprint"] = opening_match.group(1).strip()
    closing_match = _CONCEPT_CLOSING_RE.search(concept)
    if closing_match:
        result["closing_caption_blueprint"] = closing_match.group(1).strip()
    return result


def _parse_signature(signature: str) -> dict[str, Any]:
    match = _SIG_TRANSITION_RE.search(signature)
    if match:
        return {
            "default_transition_kind": match.group(1),
            "transition_blend_seconds": float(match.group(2)),
        }
    return {
        "default_transition_kind": "fade",
        "transition_blend_seconds": 0.4,
    }


def _rounded(value: float) -> float:
    return round(float(value), 2)


def _elements_of(timeline: dict[str, Any]) -> list[dict[str, Any]]:
    """Read the timeline's elements in either the map or the list shape."""
    raw = timeline.get("elements_by_id")
    if raw is None:
        raw = timeline.get("elements")
    if isinstance(raw, dict):
        return [item for item in raw.values() if isinstance(item, dict)]
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    return []


def _beat_from(creation: dict[str, Any]) -> str:
    """Take the ``叙事作用`` sentence a shot narrative opens with."""
    for line in str(creation.get("narrative") or "").splitlines():
        text = line.strip()
        if not text.startswith("叙事作用"):
            continue
        text = text.split("：", 1)[-1].strip()
        return text.split("。")[0][:_BEAT_TEXT_LIMIT]
    intent = str(creation.get("intent") or "").strip()
    return intent.split("。")[0][:_BEAT_TEXT_LIMIT] if intent else ""


def _derive_rhythm(
    timeline: dict[str, Any],
    planned_duration: Any = None,
) -> dict[str, Any]:
    """Measure the cut that was actually made: order, lengths, layers."""
    ticks = timeline.get("ticks_per_second") or 0
    rows: list[tuple[float, float, int, str]] = []
    for element in _elements_of(timeline):
        span = element.get("span") or {}
        try:
            start = float(span.get("start_tick") or 0) / float(ticks)
            duration = float(span.get("duration_tick") or 0) / float(ticks)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        try:
            depth = int(float(element.get("z_index") or 0))
        except (TypeError, ValueError):
            depth = 0
        creation = element.get("creation")
        rows.append(
            (
                start,
                duration,
                depth,
                _beat_from(creation if isinstance(creation, dict) else {}),
            ),
        )
    rows.sort(key=lambda row: row[0])
    durations = [_rounded(row[1]) for row in rows if row[1] > 0]
    total = _rounded(sum(durations)) or _rounded(planned_duration or 0.0)
    return {
        "shot_count": len(durations),
        "shot_durations_seconds": durations,
        "avg_shot_seconds": (
            _rounded(sum(durations) / len(durations)) if durations else 0.0
        ),
        "median_shot_seconds": (
            _rounded(statistics.median(durations)) if durations else 0.0
        ),
        "total_duration_seconds": total,
        "narrative_beats": [row[3] for row in rows if row[3]],
        "overlay_layers": sum(1 for row in rows if row[2] > 0),
    }


def _derive_dials(rhythm: dict[str, Any]) -> dict[str, str]:
    """Guess the taste dials from a measured rhythm."""
    shots = int(rhythm.get("shot_count") or 0)
    avg = float(rhythm.get("avg_shot_seconds") or 0.0)
    total = float(rhythm.get("total_duration_seconds") or 0.0)
    if not shots or avg <= 0:
        return {}
    if avg < _ENERGY_HIGH_UNDER_SECONDS:
        energy = "high"
    elif avg < _ENERGY_MID_UNDER_SECONDS:
        energy = "mid"
    else:
        energy = "low"
    per_minute = (shots / total * 60.0) if total > 0 else 0.0
    if 0 < per_minute <= _DENSITY_LOW_UNDER_PER_MINUTE:
        density = "low"
    elif per_minute <= _DENSITY_MID_UNDER_PER_MINUTE:
        density = "mid"
    else:
        density = "high"
    ratio = int(rhythm.get("overlay_layers") or 0) / shots
    if ratio < 0.2:
        decoration = "low"
    elif ratio < 0.6:
        decoration = "mid"
    else:
        decoration = "high"
    return {"energy": energy, "density": density, "decoration": decoration}


def dials_from_rhythm(
    shot_durations: list[float],
    overlay_layers: int = 0,
) -> dict[str, str]:
    """Public mapping from a measured shot sequence to the taste dials.

    Shared by project extraction and reference-video replication so both
    read the same thresholds.
    """
    durations = [_rounded(value) for value in shot_durations if value > 0]
    if not durations:
        return {}
    total = _rounded(sum(durations))
    return _derive_dials(
        {
            "shot_count": len(durations),
            "avg_shot_seconds": _rounded(sum(durations) / len(durations)),
            "median_shot_seconds": _rounded(statistics.median(durations)),
            "total_duration_seconds": total,
            "overlay_layers": int(overlay_layers),
        },
    )


def _pacing_note(
    shot_count: int,
    durations: list[float],
    total: float,
    avg: float,
    median: float,
) -> str:
    """Render the measured rhythm as the director-facing ``pacing`` line."""
    if not shot_count:
        return ""
    listed = ", ".join(f"{value:g}s" for value in list(durations)[:8])
    more = "…" if shot_count > 8 else ""
    return (
        f"实测节奏：{shot_count} 镜 / {total:g}s，"
        f"平均 {avg:g}s，中位 {median:g}s；"
        f"镜长序列 [{listed}]{more}"
    )


def extract_template_from_project(
    project_data: dict[str, Any],
    *,
    name: str,
    description: str = "",
    icon_emoji: str = "\u2728",
    timeline_id: str | None = None,
    provenance: TemplateProvenance | None = None,
) -> UserVideoTemplate:
    """Extract a user template from a project.

    ``edit_plan`` carries taste only for projects started from a template,
    so a free-form film would extract as an empty preset even though its
    cut is fully recorded on disk. The rhythm below is therefore measured
    from the timeline elements, and the taste dials fall back to that
    measurement when nothing was written down.
    """
    timelines = project_data.get("timelines", {})
    items = timelines.get("items", {})
    order = timelines.get("order", [])
    tid = timeline_id or (order[0] if order else None)
    timeline = items.get(tid) if tid else None
    if not isinstance(timeline, dict):
        timeline = {}

    edit_plan = timeline.get("edit_plan") or {}
    if not isinstance(edit_plan, dict):
        edit_plan = {}
    dials = edit_plan.get("dials") or {}
    design_floor = edit_plan.get("design_floor") or {}
    concept = edit_plan.get("concept", "")
    signature = edit_plan.get("signature_device", "")

    concept_fields = _parse_concept(concept)
    sig_fields = _parse_signature(signature)

    settings = project_data.get("settings", {}) or {}
    scenario = project_data.get("scenario", "general")
    if scenario not in ("short_drama", "video_edit", "general"):
        scenario = "general"

    color_grade = str(timeline.get("color_grade") or "")
    rhythm = _derive_rhythm(timeline, settings.get("target_duration_seconds"))
    measured = _derive_dials(rhythm)

    derivation: list[str] = []
    if not edit_plan:
        derivation.append("edit_plan:absent")
    energy = str(dials.get("energy") or "") or measured.get("energy", "mid")
    density = str(dials.get("density") or "") or measured.get(
        "density",
        "mid",
    )
    decoration = str(dials.get("decoration") or "") or measured.get(
        "decoration",
        "mid",
    )
    if dials:
        derivation.append("dials:edit_plan")
    elif measured:
        derivation.append("dials:measured_from_elements")
    if rhythm["shot_count"]:
        derivation.append(f"rhythm:{rhythm['shot_count']} shots measured")
    else:
        derivation.append("rhythm:no measurable shots")

    pacing = _pacing_note(
        int(rhythm["shot_count"]),
        list(rhythm["shot_durations_seconds"]),
        float(rhythm["total_duration_seconds"]),
        float(rhythm["avg_shot_seconds"]),
        float(rhythm["median_shot_seconds"]),
    )
    if pacing:
        derivation.append("pacing:measured")

    preview = description or pacing

    return UserVideoTemplate(
        template_id=_generate_id(),
        name=name,
        description=description,
        content_type=str(settings.get("content_type") or ""),
        scenario=scenario,
        opening_caption_blueprint=concept_fields["opening_caption_blueprint"],
        closing_caption_blueprint=concept_fields["closing_caption_blueprint"],
        default_transition_kind=sig_fields["default_transition_kind"],
        transition_blend_seconds=sig_fields["transition_blend_seconds"],
        caption_blueprint_order=concept_fields["caption_blueprint_order"],
        color_grade=color_grade,
        energy=energy,
        density=density,
        decoration=decoration,
        design_floor_opening=str(design_floor.get("opening") or ""),
        design_floor_transitions=str(design_floor.get("transitions") or ""),
        design_floor_body=str(design_floor.get("body") or ""),
        design_floor_ending=str(design_floor.get("ending") or ""),
        preview_description=preview,
        icon_emoji=icon_emoji,
        shot_count=int(rhythm["shot_count"]),
        shot_durations_seconds=list(rhythm["shot_durations_seconds"]),
        avg_shot_seconds=float(rhythm["avg_shot_seconds"]),
        median_shot_seconds=float(rhythm["median_shot_seconds"]),
        total_duration_seconds=float(rhythm["total_duration_seconds"]),
        narrative_beats=list(rhythm["narrative_beats"]),
        overlay_layers=int(rhythm["overlay_layers"]),
        pacing=pacing,
        aspect_ratio=str(settings.get("aspect_ratio", "") or ""),
        resolution=str(settings.get("resolution", "") or ""),
        platform=str(settings.get("platform", "") or ""),
        subtitle_policy=str(settings.get("subtitle_policy", "") or ""),
        derivation=derivation,
        provenance=provenance or TemplateProvenance(),
    )


def save_user_template(template: UserVideoTemplate) -> UserVideoTemplate:
    if not _is_safe_template_id(template.template_id):
        raise ValueError(f"非法模板 id: {template.template_id!r}")
    path = _template_path(template.template_id)
    path.write_text(
        template.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return template


def load_user_template(template_id: str) -> UserVideoTemplate | None:
    if not _is_safe_template_id(template_id):
        return None
    path = _template_path(template_id)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return UserVideoTemplate.model_validate(data)


def _builtin_templates_dir() -> Path:
    # backend/services/media_files -> plugins/apps/qwenpaw-creator
    return Path(__file__).resolve().parents[3] / _BUILTIN_TEMPLATE_DIR_NAME


def _abs_ref(value: str, base: Path) -> str:
    """Resolve a template-local reference against its own directory."""
    if not value:
        return value
    path = Path(value).expanduser()
    return str(path if path.is_absolute() else (base / path).resolve())


def _load_builtin_template_file(path: Path) -> UserVideoTemplate | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("replica"):
        return None
    base = path.parent
    replica = data["replica"]
    replica["source_url"] = _abs_ref(
        str(replica.get("source_url") or ""),
        base,
    )
    replica["subject_references"] = [
        _abs_ref(str(item), base)
        for item in replica.get("subject_references") or []
    ]
    replica["targets"] = [
        {
            **target,
            "person_ref": _abs_ref(str(target.get("person_ref") or ""), base),
        }
        for target in replica.get("targets") or []
        if isinstance(target, dict)
    ]
    replica["background_ref"] = _abs_ref(
        str(replica.get("background_ref") or ""),
        base,
    )
    try:
        return UserVideoTemplate.model_validate(data)
    except ValueError:
        return None


def list_builtin_replica_templates() -> list[UserVideoTemplate]:
    """Replica templates shipped inside the plugin (templates/<slug>/)."""
    directory = _builtin_templates_dir()
    if not directory.is_dir():
        return []
    templates: list[UserVideoTemplate] = []
    for path in sorted(directory.glob("*/template.json")):
        template = _load_builtin_template_file(path)
        if template is not None:
            templates.append(template)
    return templates


def load_builtin_replica_template(
    template_id: str,
) -> UserVideoTemplate | None:
    for template in list_builtin_replica_templates():
        if template.template_id == template_id:
            return template
    return None


def resolve_template(template_id: str) -> UserVideoTemplate | None:
    """User template first, then the plugin's built-in replica templates."""
    return load_user_template(template_id) or load_builtin_replica_template(
        template_id,
    )


def list_user_templates() -> list[UserVideoTemplate]:
    directory = _template_dir()
    templates: list[UserVideoTemplate] = []
    for path in sorted(directory.glob("user_*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            templates.append(UserVideoTemplate.model_validate(data))
        except (json.JSONDecodeError, ValueError):
            continue
    return templates


def delete_user_template(template_id: str) -> bool:
    if not _is_safe_template_id(template_id):
        return False
    path = _template_path(template_id)
    if not path.is_file():
        return False
    path.unlink()
    return True


def template_to_apply_dict(
    template: UserVideoTemplate,
) -> dict[str, Any]:
    """Convert a user template to the shape used by apply logic."""
    caption_names = ", ".join(template.caption_blueprint_order)
    concept_parts: list[str] = []
    if caption_names:
        concept_parts.append(f"字幕蓝图: {caption_names}")
    if template.opening_caption_blueprint:
        concept_parts.append(
            f"片头字幕: {template.opening_caption_blueprint}",
        )
    if template.closing_caption_blueprint:
        concept_parts.append(
            f"片尾字幕: {template.closing_caption_blueprint}",
        )

    return {
        "concept": " | ".join(concept_parts),
        "signature_device": (
            f"默认转场: {template.default_transition_kind}"
            f" ({template.transition_blend_seconds}s)"
        ),
        "color_grade": template.color_grade,
        "content_type": template.content_type,
        "energy": template.energy,
        "density": template.density,
        "decoration": template.decoration,
        # The editing director reads ``pacing`` as the rhythm skeleton, so a
        # measured shot sequence carries through instead of being lost.
        "pacing": template.pacing,
        "design_floor": {
            "opening": template.design_floor_opening,
            "transitions": template.design_floor_transitions,
            "body": template.design_floor_body,
            "ending": template.design_floor_ending,
        },
    }
