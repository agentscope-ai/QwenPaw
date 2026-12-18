# -*- coding: utf-8 -*-
# flake8: noqa: E501
"""Render self-review loop: frame evidence → VLM review → advisory feedback.

The loop is an adviser, never a gate: it runs detached after a final
composition is published, writes its reports under the Project's
``runtime/render-review/`` directory and, on a revise verdict, hands the
structured findings to the next AI editing director specialist run as a
turn user message (admitted through the durable session boundary). After
``MAX_REVIEW_ROUNDS`` the chain closes and delivery proceeds regardless of
the verdict, with the reports retained beside the render.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping
from uuid import uuid4

from models.vlm_model import chat_completion, multimodal_media_part
from schemas.render_review import RenderReviewReport
from services.runtime_files.atomic_store import atomic_replace_path
from services.observability.tracing import trace_event
from services.render_review.frames import (
    RenderReviewError,
    extract_review_frames,
    probe_audio_profile,
)
from services.render_review.protocol import (
    MAX_REVIEW_ROUNDS,
    build_review_user_text,
    findings_feedback_payload,
    parse_review_report,
    review_system_prompt,
)
from services.runtime_files import (
    MessageChannel,
    MessageClassification,
    RequestAdmissionConflict,
    RuntimeSessionNotFound,
)
from services.runtime_files.locking import CrossProcessFileLock
from services.runtime_files.media_probe import probe_media
from utils.exceptions import ModelError
from utils.logger import setup_logger

if TYPE_CHECKING:
    from services.project_files.facade import CreatorFileServices

logger = setup_logger("creator.render_review")

_TRACE_COMPONENT = "render_review"
_VLM_ATTEMPTS = 2
_UNSAFE_REF_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
# Lease identity: claims are owned by one event loop of one process. A
# claim whose owner is gone (crashed process OR a shut-down loop whose
# cleanup callbacks never ran) is reclaimed immediately by the next
# schedule, independent of any asyncio cleanup having executed.
_PROCESS_TOKEN = uuid4().hex
_LOOP_TOKEN_ATTR = "_render_review_owner_token"
# A same-owner claim older than this is treated as hung and reclaimable.
_CLAIM_TTL_SECONDS = 30 * 60
# Bounded dedup history of already-reviewed artifact versions per chain file.
_REVIEWED_HISTORY_LIMIT = 50
# Audio source metadata that marks a narration/voiceover track. TTS assets
# record sourceKind=tts_generation; explicit role labels are honoured too.
_VOICEOVER_SOURCE_KINDS = frozenset({"tts_generation"})
_VOICEOVER_ROLES = frozenset({"voiceover", "narration", "dialogue"})


def _reports_root(services: "CreatorFileServices", project_id: str) -> Path:
    return (
        services.projects.project_root(project_id)
        / "runtime"
        / "render-review"
    )


def _chain_path(reports_root: Path, target_ref: str) -> Path:
    safe_ref = _UNSAFE_REF_CHARS.sub("-", target_ref).strip("-") or "target"
    return reports_root / f"chain-{safe_ref}.json"


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f"{path.name}.tmp-{uuid4().hex[:8]}")
    staging.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    atomic_replace_path(staging, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def _chain_lock(reports_root: Path, target_ref: str) -> CrossProcessFileLock:
    chain_path = _chain_path(reports_root, target_ref)
    chain_path.parent.mkdir(parents=True, exist_ok=True)
    return CrossProcessFileLock(
        chain_path.with_name(f"{chain_path.name}.lock"),
    )


def _owner_token() -> str:
    """Lease token for the current scheduling context.

    Bound to the running event loop (falling back to the bare process token
    in synchronous contexts): a claim written on a loop that has since shut
    down carries a token no future caller can present, so it is treated as
    abandoned even though the worker thread persisted it after every
    asyncio cleanup path was cancelled.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return _PROCESS_TOKEN
    token = getattr(loop, _LOOP_TOKEN_ATTR, None)
    if not isinstance(token, str):
        token = f"{_PROCESS_TOKEN}-{uuid4().hex[:8]}"
        setattr(loop, _LOOP_TOKEN_ATTR, token)
    return token


def _claim_is_live(claim: Mapping[str, Any], *, owner: str) -> bool:
    """Whether an existing claim still belongs to a live review.

    A claim leased by another owner token (crashed process or a dead event
    loop) is a leftover: the loop that wrote it cannot complete anymore, so
    the next schedule reclaims it immediately instead of waiting for the
    TTL.
    """
    if str(claim.get("owner") or "") != owner:
        return False
    raw = str(claim.get("claimed_at") or "")
    try:
        claimed_at = datetime.fromisoformat(raw)
    except ValueError:
        return False
    age = (datetime.now(UTC) - claimed_at).total_seconds()
    return 0 <= age < _CLAIM_TTL_SECONDS


def _admit_round(
    reports_root: Path,
    *,
    target_ref: str,
    video_id: str,
    owner: str | None = None,
) -> tuple[int, str] | None:
    """Atomically claim the next round, or return ``None`` when not due.

    The claim is persisted before any review work starts so concurrent
    schedules cannot double-book a round; a claim for an older video is
    superseded by the newer composition, and the superseded loop drops its
    findings at finalization. ``owner`` is the caller's lease token (this
    function runs in a worker thread, so the scheduling loop resolves it).
    """
    owner = owner or _owner_token()
    chain_path = _chain_path(reports_root, target_ref)
    with _chain_lock(reports_root, target_ref):
        state = _read_json(chain_path) or {}
        reviewed = [
            str(item) for item in state.get("reviewed_video_ids") or []
        ]
        if video_id in reviewed or video_id == str(
            state.get("last_video_id") or "",
        ):
            return None
        claim = state.get("claim") or {}
        if claim.get("video_id") == video_id and _claim_is_live(
            claim,
            owner=owner,
        ):
            # The same video is already being reviewed (replayed schedule).
            return None
        rounds_completed = int(state.get("rounds_completed") or 0)
        attempts_started = max(
            rounds_completed,
            int(state.get("attempts_started") or 0),
            # State written before the physical cap may have reset
            # rounds_completed when a closed chain reopened, but its reviewed
            # history is still proof of already-paid review attempts.
            len(reviewed),
        )
        if attempts_started >= MAX_REVIEW_ROUNDS:
            return None
        # The cap is physical and target-wide, not scoped to whichever
        # logical chain happens to be open. A pass, a superseding compose or
        # a stale finalization must never reset paid VLM/challenge attempts
        # back to round one. The stable chain id also keeps feedback request
        # identities monotonic across those transitions.
        chain_id = (
            str(state.get("chain_id") or "") or f"chain-{uuid4().hex[:12]}"
        )
        round_number = attempts_started + 1
        now = datetime.now(UTC).isoformat()
        state.update(
            {
                "chain_id": chain_id,
                "target_ref": target_ref,
                "rounds_completed": rounds_completed,
                "attempts_started": round_number,
                "status": "open",
                "reviewed_video_ids": reviewed,
                "claim": {
                    "video_id": video_id,
                    "round": round_number,
                    "owner": owner,
                    "claimed_at": now,
                },
                "updated_at": now,
            },
        )
        _write_json(chain_path, state)
    return round_number, chain_id


def _release_claim(
    reports_root: Path,
    *,
    target_ref: str,
    video_id: str,
    owner: str | None = None,
) -> None:
    """Best-effort claim release after a failed review round.

    Only the matching claim is cleared: a claim for a different video or a
    different owner belongs to another (possibly newer) review.
    """
    owner = owner or _owner_token()
    chain_path = _chain_path(reports_root, target_ref)
    try:
        with _chain_lock(reports_root, target_ref):
            state = _read_json(chain_path) or {}
            claim = state.get("claim") or {}
            if (
                claim.get("video_id") != video_id
                or str(claim.get("owner") or "") != owner
            ):
                return
            state["claim"] = None
            state["updated_at"] = datetime.now(UTC).isoformat()
            _write_json(chain_path, state)
    except Exception:
        logger.exception("failed to release render review claim")


def _selected_slot_version(
    services: "CreatorFileServices",
    project_id: str,
    *,
    video_id: str,
    slot_id: str | None,
) -> str | None:
    """Return the currently selected ArtifactVersion of the render slot."""
    snapshot = services.projects.read(project_id)
    slots = snapshot.project.assets.artifact_slots_by_id
    slot = None
    if slot_id:
        slot = slots.get(slot_id)
    if slot is None:
        slot = next(
            (item for item in slots.values() if video_id in item.version_ids),
            None,
        )
    return slot.selected_version_id if slot is not None else None


def _finalize_round(
    services: "CreatorFileServices",
    reports_root: Path,
    *,
    project_id: str,
    target_ref: str,
    chain_id: str,
    round_number: int,
    video_id: str,
    slot_id: str | None,
    report: RenderReviewReport,
    owner: str | None = None,
) -> tuple[str, bool]:
    """Re-validate freshness and admit feedback atomically.

    Returns ``(outcome, feedback_sent)`` where outcome is ``completed``,
    ``superseded`` (a newer composition claimed the chain while the VLM ran),
    ``stale`` (the reviewed video is no longer the selected artifact) or
    ``unverified`` (freshness could not be proven). The final selection
    check runs as an admission guard inside the session store's Project
    lifecycle boundary — the same boundary every composition commit takes —
    so the selected version cannot change between the check and the durable
    feedback write. Feedback is fail-closed: no proof of freshness means no
    mutation instruction. Non-``completed`` findings keep their report but
    never mutate the current timeline and never consume a chain round.
    """
    chain_path = _chain_path(reports_root, target_ref)
    owner = owner or _owner_token()
    with _chain_lock(reports_root, target_ref):
        state = _read_json(chain_path) or {}
        claim = state.get("claim") or {}
        now = datetime.now(UTC).isoformat()
        reviewed = [
            str(item) for item in state.get("reviewed_video_ids") or []
        ]
        if video_id not in reviewed:
            reviewed.append(video_id)
        reviewed = reviewed[-_REVIEWED_HISTORY_LIMIT:]
        if (
            claim.get("video_id") != video_id
            or str(claim.get("owner") or "") != owner
        ):
            state["reviewed_video_ids"] = reviewed
            state["updated_at"] = now
            _write_json(chain_path, state)
            return "superseded", False
        needs_feedback = (
            report.verdict == "revise" and round_number < MAX_REVIEW_ROUNDS
        )
        outcome = "completed"
        feedback_sent = False
        if needs_feedback:

            def _resolve_selected() -> str | None:
                # Fail closed: an unreadable Project or a missing slot is no
                # proof of freshness, so no mutation instruction goes out.
                try:
                    return _selected_slot_version(
                        services,
                        project_id,
                        video_id=video_id,
                        slot_id=slot_id,
                    )
                except Exception:
                    logger.exception(
                        "failed to resolve selected artifact version",
                    )
                    return None

            selected = _resolve_selected()
            if selected is None:
                outcome = "unverified"
            elif selected != video_id:
                outcome = "stale"
            else:
                try:
                    feedback_sent = _admit_feedback(
                        services,
                        project_id=project_id,
                        report=report,
                        target_ref=target_ref,
                        chain_id=chain_id,
                        freshness_guard=(
                            lambda: _resolve_selected() == video_id
                        ),
                    )
                except RequestAdmissionConflict:
                    # A concurrent compose switched the selected render
                    # between the pre-check and the durable write.
                    outcome = "stale"
        if outcome != "completed":
            state.update(
                {
                    "claim": None,
                    "reviewed_video_ids": reviewed,
                    "updated_at": now,
                },
            )
            _write_json(chain_path, state)
            return outcome, False
        keep_open = needs_feedback
        state.update(
            {
                "chain_id": chain_id,
                "target_ref": target_ref,
                "rounds_completed": round_number,
                "status": "open" if keep_open else "closed",
                "last_video_id": video_id,
                "last_verdict": report.verdict,
                "reviewed_video_ids": reviewed,
                "claim": None,
                "updated_at": now,
            },
        )
        _write_json(chain_path, state)
        return "completed", feedback_sent


def _is_voiceover_audio(project: Any, creation: Any) -> bool:
    """Whether an audio element is a narration track, by source authority.

    ``AudioCreation`` has no role semantics (BGM and SFX use the same
    shape), so narration is recognized from the referenced source version:
    TTS-generated assets carry ``metadata.sourceKind="tts_generation"`` and
    explicit role labels are honoured. Plain music beds never count.
    """
    version_id = str(getattr(creation, "source_asset_version_id", "") or "")
    if not version_id:
        return False
    sources = getattr(
        getattr(project, "assets", None),
        "source_versions_by_id",
        None,
    )
    source = (sources or {}).get(version_id)
    if source is None:
        return False
    metadata = getattr(source, "metadata", None) or {}
    if str(metadata.get("sourceKind") or "") in _VOICEOVER_SOURCE_KINDS:
        return True
    role = str(
        metadata.get("audioRole") or metadata.get("role") or "",
    ).casefold()
    return role in _VOICEOVER_ROLES


def _timeline_review_expectations(
    project: Any,
    timeline: Any,
    context: dict[str, Any],
) -> tuple[bool, bool, set[str], list[str]]:
    """Derive review expectations and live take ids from one timeline."""
    edit_plan = getattr(timeline, "edit_plan", None)
    if edit_plan is not None:
        # The contract row grades against the taste contract; ship it
        # verbatim (scene_ledger is assembly state, not contract).
        context["edit_plan"] = edit_plan.model_dump(
            mode="json",
            exclude={"scene_ledger"},
        )
    expects_voiceover = False
    expects_subtitles = False
    live_operation_versions: set[str] = set()
    planned_texts: list[str] = []
    sources = getattr(
        getattr(project, "assets", None),
        "source_versions_by_id",
        None,
    )
    for element in timeline.elements_by_id.values():
        if not getattr(element, "enabled", True):
            continue
        creation = getattr(element, "creation", None)
        kind = getattr(creation, "type", None)
        if kind == "audio" and _is_voiceover_audio(project, creation):
            expects_voiceover = True
        if kind == "overlay":
            text = str(getattr(creation, "text", "") or "").strip()
            expects_subtitles = expects_subtitles or bool(text)
            if text:
                # Every overlay string is burned into the frame, so it is
                # what the OCR check compares against.
                planned_texts.append(text)
        render_source = getattr(element, "render_source", None)
        version_id = str(getattr(render_source, "version_id", "") or "")
        if not version_id:
            continue
        version = (sources or {}).get(version_id)
        metadata = getattr(version, "metadata", None) or {}
        if str(metadata.get("sourceKind") or "") == "live_operation_take":
            live_operation_versions.add(version_id)
    return (
        expects_voiceover,
        expects_subtitles,
        live_operation_versions,
        planned_texts,
    )


_VIDEO_CREATION_TYPES = frozenset({"r2v", "t2v", "i2v", "s2v"})
_STRATEGY_FIELD_LIMIT = 600


def _generation_units(timeline: Any) -> list[dict[str, Any]]:
    """Enabled video elements in playback order, for the cut audit.

    Boundaries and labels are the only mechanical cross-check the reviewer
    has against the planner's own split justification: it can confirm an
    adjacent-frame content change at each boundary and spot an undeclared
    jump cut inside one unit.
    """

    ticks = int(getattr(timeline, "ticks_per_second", 0) or 1000)
    units: list[dict[str, Any]] = []
    for element in timeline.elements_by_id.values():
        if not getattr(element, "enabled", True):
            continue
        creation = getattr(element, "creation", None)
        kind = str(getattr(creation, "type", "") or "")
        if kind not in _VIDEO_CREATION_TYPES:
            continue
        span = getattr(element, "span", None)
        start = int(getattr(span, "start_tick", 0) or 0)
        duration = int(getattr(span, "duration_tick", 0) or 0)
        if duration <= 0:
            continue
        units.append(
            {
                "start_seconds": round(start / ticks, 2),
                "duration_seconds": round(duration / ticks, 2),
                "boundary_ms": round(start * 1000 / ticks),
                "label": str(getattr(element, "label", "") or "")[:60],
                "type": kind,
            },
        )
    units.sort(key=lambda item: item["start_seconds"])
    return units


def derive_plan_context(project: Any, target_ref: str) -> dict[str, Any]:
    """Derive the review plan context from authoritative Project data.

    ``expects_voiceover`` and ``expects_subtitles`` come from the actual
    timeline plan (narration-role audio elements / text overlays), never
    from annotations, so the live compose path and the eval harness share
    one context source. ``project_brief`` carries the user's stated goal so
    the reviewer can flag a delivery that silently dropped a requested
    narration track. ``strategy`` and ``generation_units`` ship so the
    rhythm row can cross-check the planner's declared split reasons against
    the real unit boundaries instead of trusting the audit sentence.
    """
    context: dict[str, Any] = {"timeline_ref": target_ref}
    settings = getattr(project, "settings", None)
    if settings is not None:
        context["content_type"] = getattr(settings, "content_type", None)
        context["target_duration_seconds"] = getattr(
            settings,
            "target_duration_seconds",
            None,
        )
        # Declared frame shape: the only authority the aspect check has.
        aspect_ratio = getattr(settings, "aspect_ratio", None)
        if aspect_ratio:
            context["aspect_ratio"] = aspect_ratio
    brief = str(getattr(project, "description", "") or "").strip()
    if brief:
        context["project_brief"] = brief[:300]
    strategy = getattr(project, "strategy", None)
    if strategy is not None:
        declared: dict[str, str] = {}
        for key in (
            "creative_brief",
            "creative_direction",
            "constraints",
            "success_criteria",
        ):
            value = str(getattr(strategy, key, "") or "").strip()
            if not value:
                continue
            if len(value) > _STRATEGY_FIELD_LIMIT:
                # Silent halving could turn "reasons declared" into "no
                # reasons" for the cut audit; mark the cut explicitly.
                value = value[:_STRATEGY_FIELD_LIMIT] + "…（原文已截断）"
            declared[key] = value
        if declared:
            context["strategy"] = declared
    timelines = getattr(getattr(project, "timelines", None), "items", None)
    timelines = timelines or {}
    # Canonical Timeline IDs already carry the ``timeline:`` prefix, so both
    # ``timeline:timeline:main`` and the bare ``timeline:main`` resolve
    # (mirrors local_execution._target_timeline).
    stripped = target_ref.partition(":")[2] or target_ref
    timeline = timelines.get(stripped) or timelines.get(target_ref)
    expectations: tuple[bool, bool, set[str], list[str]] = (
        False,
        False,
        set(),
        [],
    )
    if timeline is not None:
        planned = getattr(timeline, "planned_duration_seconds", None)
        if planned is not None and float(planned) > 0:
            # The current node's own plan outranks the project setting:
            # multi-episode and interactive timelines carry their own
            # target, and the count audit must use the same number the
            # planner of THIS timeline was given.
            context["target_duration_seconds"] = float(planned)
        expectations = _timeline_review_expectations(
            project,
            timeline,
            context,
        )
        units = _generation_units(timeline)
        if units:
            context["generation_units"] = units
    (
        expects_voiceover,
        expects_subtitles,
        live_operation_versions,
        planned_texts,
    ) = expectations
    context["expects_voiceover"] = expects_voiceover
    context["expects_subtitles"] = expects_subtitles
    if live_operation_versions:
        context["live_operation_tutorial"] = True
        context["live_operation_take_count"] = len(live_operation_versions)
    if planned_texts:
        context["planned_texts"] = planned_texts[:12]
    return context


def _plan_context(
    services: "CreatorFileServices",
    project_id: str,
    target_ref: str,
) -> dict[str, Any]:
    try:
        snapshot = services.projects.read(project_id)
    except Exception:
        return {"timeline_ref": target_ref}
    context = derive_plan_context(snapshot.project, target_ref)
    units = context.get("generation_units") or []
    if any(str(unit.get("type") or "") == "s2v" for unit in units):
        # S2V renders on its own model and audio driver; a plain video
        # model configured elsewhere must not leak its ceiling into this
        # timeline, and a mixed timeline has no single cap, so both skip
        # the count audit (the reason audit still runs).
        logger.info("render review skips cap audit for s2v units")
        return context
    try:
        # Cut-audit input: the same family ceiling the planner was given.
        # An unconfigured model only downgrades the audit to reason-only.
        # The explicit backend wins over model-name inference, mirroring
        # file_agent_runtime/prompts (e.g. a minimax_sglang deployment can
        # carry a model name the name-based table cannot classify).
        from models.config import get_video_backend, get_video_model_name
        from models.video_capabilities import (
            video_generation_max_duration_seconds,
        )

        cap = video_generation_max_duration_seconds(
            get_video_model_name(),
            str(get_video_backend() or ""),
        )
        if cap is not None:
            context["model_cap_seconds"] = cap
    except Exception:
        logger.info("render review model cap unavailable; reason-only audit")
    return context


async def review_render(  # pylint: disable=too-many-statements,too-many-branches
    services: "CreatorFileServices",
    *,
    project_id: str,
    video_path: Path,
    video_id: str,
    round_number: int = 1,
    plan_context: Mapping[str, Any] | None = None,
) -> RenderReviewReport:
    """Run one review round and persist the report beside the render."""
    reports_root = _reports_root(services, project_id)
    video_dir = reports_root / video_id
    context = dict(plan_context or {})

    async def _objective_facts() -> dict[str, Any] | None:
        try:
            # Tier-0 objective facts (APE-benchmark port): advisory hints
            # for the eight-row reasoning. Any failure only loses hints.
            from services.run_review.objective import collect_video_facts
            from services.run_review.objective.asr_bridge import (
                transcript_sentences,
            )
            from services.run_review.objective.media_io import (
                sample_gray_frames,
            )
            from services.run_review.objective.video_index import (
                build_video_index,
            )
            from services.run_review.operator_registry import (
                is_operator_enabled,
            )

            # The transcript only feeds the ASR-backed sync facts, so a
            # disabled av_sync operator must also skip the paid call
            # (same rule as the media tier).  Predecode the shared gray
            # ladder first: a single-shot render has no cut to align speech
            # against, so ASR would add cost and latency without producing a
            # measurable result.  The samples are passed through to the
            # objective collector to avoid decoding the video twice.
            transcript = None
            gray_samples = None
            if is_operator_enabled("av_sync"):
                try:
                    gray_samples = await asyncio.to_thread(
                        sample_gray_frames,
                        video_path,
                    )
                    if build_video_index(gray_samples).get("cut_count", 0) > 0:
                        transcript = await transcript_sentences(video_path)
                except Exception:  # noqa: BLE001 - collector stays fail-open
                    logger.exception(
                        "render cut precheck failed; falling back to ASR",
                    )
                    transcript = await transcript_sentences(video_path)
            return await asyncio.to_thread(
                collect_video_facts,
                video_path,
                expected_duration_seconds=context.get(
                    "target_duration_seconds",
                ),
                expected_aspect=context.get("aspect_ratio"),
                expected_texts=context.get("planned_texts"),
                transcript_sentences=transcript,
                predecoded_gray_samples=gray_samples,
            )
        except Exception:  # noqa: BLE001 - facts are advisory-only
            logger.exception("render objective facts collection failed")
            return None

    # Evidence gathering is four independent passes over the same file
    # (frame seeks, loudness scan, container probe, objective facts):
    # running them together turns their sum into their max. A failing
    # leg cancels the others so no paid ASR call outlives the round.
    # Internal unit boundaries ride into the sampler so every declared
    # split gets a frame on each side (the cut audit's evidence bar).
    boundaries = [
        float(unit["start_seconds"])
        for unit in (context.get("generation_units") or [])
        if float(unit.get("start_seconds") or 0.0) > 0.0
    ]
    tasks = [
        asyncio.ensure_future(item)
        for item in (
            asyncio.to_thread(
                extract_review_frames,
                video_path,
                output_dir=video_dir / f"frames-round-{round_number}",
                boundary_seconds=boundaries,
            ),
            asyncio.to_thread(probe_audio_profile, video_path),
            asyncio.to_thread(probe_media, str(video_path)),
            _objective_facts(),
        )
    ]
    try:
        frames, audio_profile, probe, objective_facts = await asyncio.gather(
            *tasks,
        )
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    # The challenge questions are written from the plan alone, so the
    # text model can draft them while the VLM reads the frames; only the
    # judging pass needs both.
    challenge_questions: "asyncio.Task[list[Any]] | None" = None
    try:
        from models.config import is_render_challenge_enabled

        if is_render_challenge_enabled():
            from services.render_review.challenge import (
                generate_challenge_questions,
            )

            challenge_questions = asyncio.ensure_future(
                generate_challenge_questions(context),
            )
    except Exception:  # noqa: BLE001 - challenge pass is advisory-only
        logger.exception("render challenge question drafting failed")
    user_text = build_review_user_text(
        frames=frames,
        audio_profile=audio_profile,
        video_duration_seconds=probe.duration_seconds,
        plan_context=context,
        objective_facts=objective_facts,
    )
    content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
    for frame in frames:
        content.append(
            multimodal_media_part(Path(frame.image_path).as_uri(), "image"),
        )
    video_ref = f"artifact-version:{video_id}"
    report: RenderReviewReport | None = None
    last_error: Exception | None = None
    try:
        for attempt in range(_VLM_ATTEMPTS):
            try:
                response_text = await chat_completion(
                    content,
                    system_prompt=review_system_prompt(),
                    temperature=0.2,
                )
            except ModelError as exc:
                # Transient provider/network failures get one more
                # attempt; the loop stays advisory either way.
                last_error = exc
                logger.warning(
                    "render review VLM call failed (attempt %d): %s",
                    attempt + 1,
                    exc,
                )
                await asyncio.sleep(2 * (attempt + 1))
                continue
            try:
                report = parse_review_report(
                    response_text,
                    video_ref=video_ref,
                    round_number=round_number,
                )
                break
            except ValueError as exc:
                last_error = exc
                logger.warning(
                    "render review response unparsable (attempt %d): %s",
                    attempt + 1,
                    exc,
                )
    finally:
        # Any exit without a report (parse failure, provider error,
        # cancellation) must not strand the drafting task — an orphan
        # keeps a paid text call in flight and warns at shutdown.
        if report is None and challenge_questions is not None:
            challenge_questions.cancel()
    if report is None:
        raise RenderReviewError(
            f"review response invalid after {_VLM_ATTEMPTS} attempts: {last_error}",
        )
    if objective_facts is not None:
        report = report.model_copy(
            update={"objective_facts": objective_facts},
        )
    try:
        # Near-miss challenge pass (tier-3): per-case defect hypotheses
        # drafted from the plan (already in flight above), judged on the
        # same evidence frames. A confirmed major CT forces revise; the
        # eight-row findings are always preserved alongside (gate caps,
        # it never erases the rest of the report).
        if challenge_questions is not None:
            from services.render_review.challenge import judge_challenges

            questions = await challenge_questions
            challenge_findings = await judge_challenges(
                questions,
                frames=frames,
            )
            if challenge_findings:
                has_ct_major = any(
                    item.verdict == "CT" and item.severity == "major"
                    for item in challenge_findings
                )
                report = report.model_copy(
                    update={
                        "challenge_findings": challenge_findings,
                        "verdict": (
                            "revise"
                            if has_ct_major or report.verdict == "revise"
                            else report.verdict
                        ),
                    },
                )
    except Exception:  # noqa: BLE001 - challenge pass is advisory-only
        logger.exception("render challenge pass failed")
    await asyncio.to_thread(
        _write_json,
        video_dir / f"round-{round_number}.json",
        report.model_dump(mode="json"),
    )
    trace_event(
        "render_review.report",
        component=_TRACE_COMPONENT,
        attributes={
            "videoRef": video_ref,
            "round": round_number,
            "verdict": report.verdict,
            "failedDimensions": [
                item.dimension.value for item in report.failed_findings()
            ],
            "frameCount": len(frames),
            "hasAudio": audio_profile.has_audio,
        },
        projectId=project_id,
    )
    return report


def _feedback_message_text(
    report: RenderReviewReport,
    *,
    target_ref: str,
) -> str:
    payload = findings_feedback_payload(report)
    return (
        f"【成片自我审阅反馈 · 第 {report.round}/{MAX_REVIEW_ROUNDS} 轮】\n"
        f"成片 {report.video_ref} 未通过自动自我审阅。这是系统建议，"
        "不是新的用户要求；先核对用户当前目标与已明确保留的产物。"
        "若用户明确要求保留现有媒体、停止效果返修或只完成交付，"
        "记录下列缺陷并继续用户要求的合成或交付，不得据此重新生成媒体。"
        "在用户仍允许修订的范围内，再按证据判断是否委派 "
        f"ai_editing_director 修订 {target_ref}；仅修复下列问题，"
        "不要扩大范围，修订完成后重新合成成片。\n\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )


def _admit_feedback(
    services: "CreatorFileServices",
    *,
    project_id: str,
    report: RenderReviewReport,
    target_ref: str,
    chain_id: str,
    freshness_guard: Any = None,
) -> bool:
    """Admit the findings as a durable turn message for the next editing run.

    ``freshness_guard`` re-runs inside the session store's Project lifecycle
    boundary; a ``False`` result aborts with ``RequestAdmissionConflict`` so
    a concurrent compose can never be mutated by findings for a superseded
    render.
    """
    try:
        session = services.sessions.get_project_session_snapshot(project_id)
    except RuntimeSessionNotFound:
        logger.info(
            "render review feedback skipped: project %s has no runtime session",
            project_id,
        )
        return False
    conversations = services.sessions.list_conversations(
        project_id,
        session.session_id,
    )
    default = next(
        (item for item in conversations if item.is_default),
        conversations[0] if conversations else None,
    )
    if default is None:
        return False
    request_id = f"render-review-{chain_id}-round-{report.round}"
    services.sessions.admit_user_request(
        project_id,
        session.session_id,
        default.conversation_id,
        request_id=request_id,
        client_message_id=request_id,
        content_parts=[
            {
                "type": "text",
                "text": _feedback_message_text(report, target_ref=target_ref),
            },
        ],
        source="render_review_feedback",
        channel=MessageChannel.RUNTIME,
        classification=MessageClassification.MUTATION_INSTRUCTION,
        metadata={"renderReview": findings_feedback_payload(report)},
        admission_guard=freshness_guard,
    )
    return True


def _settle_cancelled_admission(
    admission: "asyncio.Task[tuple[int, str] | None] | None",
    admitted: tuple[int, str] | None,
    reports_root: Path,
    *,
    target_ref: str,
    video_id: str,
    owner: str,
) -> None:
    """Release whatever claim a cancelled loop may have persisted.

    ``asyncio.to_thread`` keeps running after the awaiting task is
    cancelled, so the admission worker can write a claim while ``admitted``
    is still ``None`` in the coroutine. The release therefore follows the
    worker's real outcome: immediately when known, via a done-callback
    otherwise. This is best-effort promptness only — during event-loop
    shutdown even the shielded task gets cancelled and the callback never
    learns the worker's result; correctness is then carried by the
    per-loop lease: the dead loop's claim token can never be presented
    again, so the next schedule reclaims the claim immediately.
    """
    if admitted is not None:
        _release_claim(
            reports_root,
            target_ref=target_ref,
            video_id=video_id,
            owner=owner,
        )
        return
    if admission is None:
        return

    def _cleanup(done: "asyncio.Future[tuple[int, str] | None]") -> None:
        try:
            if (
                not done.cancelled()
                and done.exception() is None
                and done.result() is not None
            ):
                _release_claim(
                    reports_root,
                    target_ref=target_ref,
                    video_id=video_id,
                    owner=owner,
                )
        except Exception:
            logger.exception(
                "failed to settle cancelled render review claim",
            )

    if admission.done():
        _cleanup(admission)
    else:
        admission.add_done_callback(_cleanup)


async def run_review_loop(
    services: "CreatorFileServices",
    *,
    project_id: str,
    video_path: Path,
    video_id: str,
    target_ref: str,
    slot_id: str | None = None,
) -> RenderReviewReport | None:
    """Run one advisory review round for a freshly published final render."""
    reports_root = _reports_root(services, project_id)
    # The lease token is bound to this event loop: if shutdown cancels
    # every task (including the shielded admission) and the worker still
    # persists a claim afterwards, no future scheduling context can carry
    # this token, so the claim is reclaimed on the next schedule.
    owner = _owner_token()
    admitted: tuple[int, str] | None = None
    admission: "asyncio.Task[tuple[int, str] | None] | None" = None
    try:
        # Shielded so a cancellation delivered mid-admission cannot orphan
        # a claim the worker thread already persisted; the cancel handler
        # settles the claim from the worker's real outcome.
        admission = asyncio.ensure_future(
            asyncio.to_thread(
                _admit_round,
                reports_root,
                target_ref=target_ref,
                video_id=video_id,
                owner=owner,
            ),
        )
        admitted = await asyncio.shield(admission)
        if admitted is None:
            trace_event(
                "render_review.skipped",
                component=_TRACE_COMPONENT,
                attributes={
                    "videoRef": f"artifact-version:{video_id}",
                    "reason": "already_reviewed_or_chain_spent",
                },
                projectId=project_id,
            )
            return None
        round_number, chain_id = admitted
        plan_context = await asyncio.to_thread(
            _plan_context,
            services,
            project_id,
            target_ref,
        )
        report = await review_render(
            services,
            project_id=project_id,
            video_path=video_path,
            video_id=video_id,
            round_number=round_number,
            plan_context=plan_context,
        )
        outcome, feedback_sent = await asyncio.to_thread(
            _finalize_round,
            services,
            reports_root,
            project_id=project_id,
            target_ref=target_ref,
            chain_id=chain_id,
            round_number=round_number,
            video_id=video_id,
            slot_id=slot_id,
            report=report,
            owner=owner,
        )
        if feedback_sent:
            # Lazy import: the runtime registry pulls in the driver and
            # would create an import cycle at module load time.
            from services.file_agent_runtime.registry import (
                notify_creator_agent_runtime,
            )

            notify_creator_agent_runtime(project_id)
        trace_event(
            "render_review.round_completed",
            component=_TRACE_COMPONENT,
            attributes={
                "videoRef": report.video_ref,
                "round": round_number,
                "verdict": report.verdict,
                "outcome": outcome,
                "feedbackSent": feedback_sent,
            },
            projectId=project_id,
        )
        return report
    except asyncio.CancelledError:
        # Shutdown/cancellation must not leave a live-looking claim behind;
        # the per-loop lease covers process death and loop shutdown, this
        # covers ordinary task cancellation promptly.
        _settle_cancelled_admission(
            admission,
            admitted,
            reports_root,
            target_ref=target_ref,
            video_id=video_id,
            owner=owner,
        )
        raise
    except Exception as exc:
        # Advisory only: a review failure must never disturb delivery.
        logger.exception("render review loop failed for %s", video_id)
        if admitted is not None:
            await asyncio.to_thread(
                _release_claim,
                reports_root,
                target_ref=target_ref,
                video_id=video_id,
                owner=owner,
            )
        trace_event(
            "render_review.failed",
            component=_TRACE_COMPONENT,
            status="error",
            attributes={
                "videoRef": f"artifact-version:{video_id}",
                "errorType": type(exc).__name__,
                "error": str(exc)[:500],
            },
            projectId=project_id,
        )
        return None


def schedule_render_review(
    services: "CreatorFileServices",
    *,
    project_id: str,
    published_result: Mapping[str, Any],
) -> None:
    """Detach a review round for a successful COMPOSE_FINAL_VIDEO result.

    This is the single idempotent scheduling point: every successful
    convergence path (fresh render, idempotent replay, fingerprint reuse and
    crash recovery) may call it; the review-side round admission dedups
    already-reviewed and in-flight artifact versions.

    Only a render that requested review when its result was created is
    eligible. Replaying a completed or legacy result cannot opt it in.
    """
    try:
        from models.config import is_self_review_enabled

        if (
            published_result.get("selfReviewEnabled") is not True
            or not is_self_review_enabled()
        ):
            return
        if str(published_result.get("commandType") or "") != (
            "COMPOSE_FINAL_VIDEO"
        ):
            return
        indexed = published_result.get("indexedFile")
        artifact = published_result.get("artifactVersion")
        if not isinstance(indexed, Mapping) or not isinstance(
            artifact,
            Mapping,
        ):
            return
        relative_uri = str(indexed.get("relative_uri") or "")
        video_id = str(artifact.get("version_id") or "")
        slot_id = str(artifact.get("slot_id") or "") or None
        target_ref = str(published_result.get("targetRef") or "")
        if not relative_uri or not video_id or not target_ref:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            logger.warning(
                "render review scheduling skipped: no running event loop",
            )
            return
        video_path = services.projects.project_root(project_id) / relative_uri
        task = asyncio.create_task(
            run_review_loop(
                services,
                project_id=project_id,
                video_path=video_path,
                video_id=video_id,
                target_ref=target_ref,
                slot_id=slot_id,
            ),
        )

        def _log_outcome(done: asyncio.Task[Any]) -> None:
            if not done.cancelled() and done.exception() is not None:
                logger.error(
                    "render review task crashed: %s",
                    done.exception(),
                )

        task.add_done_callback(_log_outcome)
    except Exception:
        # Never let advisory scheduling break the compose result path.
        logger.exception(
            "failed to schedule render review for project %s",
            project_id,
        )


__all__ = [
    "derive_plan_context",
    "review_render",
    "run_review_loop",
    "schedule_render_review",
]
