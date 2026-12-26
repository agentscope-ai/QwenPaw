# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=too-many-branches,too-many-statements
"""Filesystem Runtime Review decisions over real Project JSON values."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
import logging
from pathlib import Path
import secrets
import time
from typing import Any, Literal, Mapping
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.runtime_files.atomic_store import AtomicJsonRecordStore

from .recovery import recovery_concurrency
from services.runtime_files.jsonl_store import DurableJsonlStore
from services.runtime_files.locking import CrossProcessFileLock
from services.runtime_files.models import (
    ReviewOperationDecision,
    ReviewRecord,
    ReviewStatus,
    RuntimeProjectState,
)
from services.runtime_files.errors import RuntimeFileValidationError
from services.runtime_files.path_safety import (
    hashed_runtime_segment,
    is_link_path,
    require_safe_runtime_segment,
)

from .commit import (
    CommitJournalState,
    ProjectCommitBoundary,
    ProjectCommitJournal,
)
from .json_pointer import (
    MISSING,
    JsonChange,
    apply_changes,
    diff_json,
    hash_json_value,
    value_at,
)
from .store import ProjectSnapshot, ProjectStore
from .models import Project
from .serialization import project_etag
from .review_bookkeeping import is_human_review_change

logger = logging.getLogger("qwenpaw.creator.project_files.review")

ReviewDecisionValue = Literal["ACCEPT", "REJECT"]


def _collection_order(order, items, fallback) -> list[str]:
    ordered = list(dict.fromkeys(key for key in order if key in items))
    missing = [key for key in fallback if key in items and key not in ordered]
    for key in missing:
        successors = fallback[fallback.index(key) + 1 :]
        following = next(
            (item for item in successors if item in ordered),
            None,
        )
        if following is None:
            ordered.append(key)
        else:
            ordered.insert(ordered.index(following), key)
    ordered.extend(key for key in items if key not in ordered)
    return ordered


_FIELD_LABELS = {
    "name": "名称",
    "title": "标题",
    "description": "描述",
    "creative_brief": "创作总纲",
    "creative_direction": "创作方向",
    "prompt": "提示词",
    "camera": "运镜",
    "framing": "景别",
    "duration_seconds": "时长",
    "narration": "旁白",
    "dialogue": "台词",
}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _nonempty_string(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _pointer_label(pointer: str | None) -> str | None:
    if not pointer:
        return None
    token = pointer.rstrip("/").rsplit("/", 1)[-1]
    token = token.replace("~1", "/").replace("~0", "~")
    return _FIELD_LABELS.get(token, token or None)


class ReviewDecisionError(RuntimeError):
    pass


class ReviewNotFound(ReviewDecisionError):
    pass


class ReviewDecisionConflict(ReviewDecisionError):
    pass


def _mapping_at(document: Any, *path: str) -> Mapping[str, Any]:
    current: Any = document
    for key in path:
        if not isinstance(current, Mapping):
            return {}
        current = current.get(key)
    return current if isinstance(current, Mapping) else {}


def _collection_items(document: Any, *path: str) -> list[dict[str, Any]]:
    """Members of one ``EntityCollection`` below ``path``."""
    return [
        item
        for item in _mapping_at(document, *path, "items").values()
        if isinstance(item, dict)
    ]


def _without_ids(value: Any, removed: set[str]) -> list[Any] | None:
    """Pruned copy of one id list, or ``None`` when no id was removed."""
    if not isinstance(value, list):
        return None
    kept = [
        item
        for item in value
        if not (isinstance(item, str) and item in removed)
    ]
    return kept if len(kept) != len(value) else None


def _removed_artifact_version_ids(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
) -> set[str]:
    """Artifact versions a rejection rollback removes from the Project."""
    before_ids = set(_mapping_at(before, "assets", "artifact_versions_by_id"))
    after_ids = set(_mapping_at(after, "assets", "artifact_versions_by_id"))
    return before_ids - after_ids


@dataclass(frozen=True)
class _RollbackDamage:
    """Bindings a rejection cannot prune without destroying accepted work."""

    emptied_slots: set[str]
    payload_lost_elements: list[str]


def _keeps_overlay_payload(creation: Mapping[str, Any]) -> bool:
    """Whether an Overlay Element still has text or a prompt to draw."""
    return bool(
        str(creation.get("text") or "").strip()
        or str(creation.get("prompt") or "").strip(),
    )


def _prune_artifact_references(
    document: dict[str, Any],
    removed: set[str],
) -> _RollbackDamage:
    """Drop soft references to artifact versions a rejection deletes.

    A later commit may reference an artifact version the still-pending
    round created; rejecting that round deletes the version, and a leftover
    reference fails Project validation, which used to lock the Review
    forever (issue #8592).  Visual variants, cast lineups and artifact slots
    merely *point* at an artifact, so dropping the id is the cleanup a human
    would do by hand.  Timeline render sources are deliberately absent here:
    deleting an Element is destruction, so those are reported instead by
    :func:`_assert_rollback_references_survive`.

    The timeline inventory mirrors ``ProjectStore._detach_element_references``
    (i2v first frame, s2v portrait/audio, overlay references); keep both in
    sync.  An overlay whose only payload is the rejected artifact keeps its
    reference, because a text-free Overlay fails Project validation.

    Returns what the rollback would leave broken; pre-existing empty slots
    are ignored so an unrelated legacy slot cannot block a decision.
    """
    emptied_slots: set[str] = set()
    payload_lost_elements: list[str] = []
    for entity in _collection_items(document, "visual", "entities"):
        if entity.get("selected_artifact_version_id") in removed:
            entity["selected_artifact_version_id"] = None
        for variant in _collection_items(entity, "variants"):
            for field in (
                "reference_artifact_version_ids",
                "generated_artifact_version_ids",
            ):
                pruned = _without_ids(variant.get(field), removed)
                if pruned is not None:
                    variant[field] = pruned
            if variant.get("selected_artifact_version_id") in removed:
                variant["selected_artifact_version_id"] = None
    for lineup in _collection_items(document, "visual", "cast_lineups"):
        for field in (
            "reference_artifact_version_ids",
            "generated_artifact_version_ids",
        ):
            pruned = _without_ids(lineup.get(field), removed)
            if pruned is not None:
                lineup[field] = pruned
        if lineup.get("selected_artifact_version_id") in removed:
            lineup["selected_artifact_version_id"] = None
    for slot_id, slot in _mapping_at(
        document,
        "assets",
        "artifact_slots_by_id",
    ).items():
        if not isinstance(slot, dict):
            continue
        pruned = _without_ids(slot.get("version_ids"), removed)
        if pruned is not None:
            slot["version_ids"] = pruned
            if not pruned:
                emptied_slots.add(str(slot_id))
        if slot.get("selected_version_id") in removed:
            slot["selected_version_id"] = None
    for timeline in _collection_items(document, "timelines"):
        if str(timeline.get("timeline_id") or "").startswith("snapshot:"):
            # Frozen snapshots validate against the assets of their moment.
            continue
        for element_id, element in _mapping_at(
            timeline,
            "elements_by_id",
        ).items():
            creation = (
                element.get("creation") if isinstance(element, dict) else None
            )
            if not isinstance(creation, dict):
                continue
            for field in (
                "storyboard_reference_version_ids",
                "video_reference_version_ids",
            ):
                pruned = _without_ids(creation.get(field), removed)
                if pruned is not None:
                    creation[field] = pruned
            # The i2v first frame and the s2v portrait/audio inputs are
            # exact ArtifactVersion references (migrations fill them from
            # the storyboard slot), so a single value is pruned like a list.
            for field in (
                "first_frame_version_id",
                "last_frame_version_id",
                "portrait_version_id",
                "audio_version_id",
            ):
                if creation.get(field) in removed:
                    creation[field] = None
            pruned = _without_ids(
                creation.get("reference_version_ids"),
                removed,
            )
            if pruned is not None:
                if pruned or _keeps_overlay_payload(creation):
                    creation["reference_version_ids"] = pruned
                else:
                    payload_lost_elements.append(str(element_id))
    return _RollbackDamage(emptied_slots, payload_lost_elements)


def _assert_rollback_references_survive(
    document: Mapping[str, Any],
    removed: set[str],
    damage: _RollbackDamage,
) -> None:
    """Refuse a rollback whose remaining references are structural.

    These bindings cannot be pruned without destroying accepted work, so
    the decision fails with the element/slot the user has to resolve first
    instead of an opaque validation 422.
    """
    slots = _mapping_at(document, "assets", "artifact_slots_by_id")
    if damage.emptied_slots:
        raise ReviewDecisionConflict(
            "无法回滚：产物槽 "
            f"{sorted(damage.emptied_slots)[0]} 会变成空槽。"
            "请接受这一轮变更，或先删除该产物",
        )
    if damage.payload_lost_elements:
        lost_element = sorted(damage.payload_lost_elements)[0]
        raise ReviewDecisionConflict(
            f"无法回滚：时间线叠加元素 {lost_element} 的唯一素材是被拒绝的产物。"
            "请先为该元素补充文字或提示词，或改为接受这一轮变更",
        )
    for timeline in _collection_items(document, "timelines"):
        if str(timeline.get("timeline_id") or "").startswith("snapshot:"):
            continue
        elements = _mapping_at(timeline, "elements_by_id")
        for element_id, element in elements.items():
            if not isinstance(element, dict):
                continue
            render_source = element.get("render_source")
            if not isinstance(render_source, Mapping):
                continue
            if (
                render_source.get("type") == "artifact_version"
                and render_source.get("version_id") in removed
            ):
                raise ReviewDecisionConflict(
                    f"无法回滚：时间线元素 {element_id} 仍在渲染被拒绝的"
                    "产物。请先移除或替换该元素，再拒绝这一轮变更",
                )
            if render_source.get("type") != "element_output":
                continue
            output_element = elements.get(render_source.get("element_id"))
            output = _mapping_at(output_element, "outputs").get(
                render_source.get("output_name"),
            )
            slot_id = (
                _mapping_at(output).get("slot_id")
                if isinstance(output, Mapping)
                else None
            )
            slot = slots.get(slot_id) if isinstance(slot_id, str) else None
            if isinstance(slot, Mapping) and not slot.get(
                "selected_version_id",
            ):
                # The current document is valid, so an Element output
                # without a selected version can only be this rollback
                # pruning that selection away.
                raise ReviewDecisionConflict(
                    f"无法回滚：时间线元素 {element_id} 渲染的输出槽 "
                    f"{slot_id} 将没有选中的产物。"
                    "请先为该槽选择其它产物，或移除这个元素",
                )


def _first_model_error(error: Exception) -> str:
    """The first human-readable pydantic message, or the error text."""
    errors = getattr(error, "errors", None)
    first: Any = None
    if callable(errors):
        try:
            first = errors()[0]
        except (IndexError, KeyError, TypeError):
            first = None
    if isinstance(first, Mapping):
        message = first.get("msg")
        if isinstance(message, str) and message:
            return message
    return str(error)


class ReviewDecisionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str = Field(min_length=1)
    decision: ReviewDecisionValue


class ReviewRejectionAction(StrEnum):
    """User intent after rejecting one or more Review operations."""

    UNDO_ONLY = "UNDO_ONLY"
    UNDO_AND_REGENERATE = "UNDO_AND_REGENERATE"


class ReviewRejectionFeedback(BaseModel):
    """Structured user feedback attached to one rejection decision."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    action: ReviewRejectionAction
    feedback_note: str | None = Field(
        default=None,
        alias="feedbackNote",
        max_length=2000,
    )
    # Legacy fields remain readable so existing decision journals and older
    # portal clients continue to replay deterministically.
    problem_note: str | None = Field(
        default=None,
        alias="problemNote",
        max_length=2000,
    )
    regeneration_instruction: str | None = Field(
        default=None,
        alias="regenerationInstruction",
        max_length=2000,
    )

    @model_validator(mode="after")
    def normalize_notes(self) -> ReviewRejectionFeedback:
        for field_name in (
            "feedback_note",
            "problem_note",
            "regeneration_instruction",
        ):
            value = getattr(self, field_name)
            normalized = value.strip() if value is not None else None
            object.__setattr__(self, field_name, normalized or None)
        return self


class ReviewRejectionTarget(BaseModel):
    """One logical user-facing target covered by rejected JSON operations."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    target_ref: str | None = None
    variant_id: str | None = None
    artifact_version_id: str | None = None
    json_pointers: list[str] = Field(default_factory=list)


class ReviewDecisionEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision_id: str
    review_id: str
    decision_token: str
    decisions: list[ReviewDecisionItem]
    rejection_feedback: ReviewRejectionFeedback | None = None
    rejection_targets: list[ReviewRejectionTarget] = Field(
        default_factory=list,
    )
    resulting_generation: int
    resulting_etag: str
    created_at: datetime


class ReviewDecisionJournalState(StrEnum):
    """Durable phases of one idempotent Review decision."""

    PREPARED = "PREPARED"
    PROJECT_APPLIED = "PROJECT_APPLIED"
    FINALIZED = "FINALIZED"
    ABORTED = "ABORTED"


class ReviewDecisionRecoveryAction(StrEnum):
    """Outcome of startup reconciliation for one decision journal."""

    FINALIZED = "finalized"
    ALREADY_FINALIZED = "already_finalized"
    ABORTED = "aborted"
    INTEGRITY_ERROR = "integrity_error"


@dataclass(frozen=True, slots=True)
class ReviewDecisionRecoveryOutcome:
    project_id: str
    review_id: str
    decision_id: str
    action: ReviewDecisionRecoveryAction
    state_before: ReviewDecisionJournalState | None
    state_after: ReviewDecisionJournalState | None
    detail: str | None = None

    @property
    def integrity_error(self) -> bool:
        return self.action is ReviewDecisionRecoveryAction.INTEGRITY_ERROR


@dataclass(frozen=True, slots=True)
class ProjectReviewRecoveryReport:
    project_id: str
    outcomes: tuple[ReviewDecisionRecoveryOutcome, ...]

    @property
    def integrity_errors(self) -> tuple[ReviewDecisionRecoveryOutcome, ...]:
        return tuple(item for item in self.outcomes if item.integrity_error)

    @property
    def ok(self) -> bool:
        return not self.integrity_errors


@dataclass(frozen=True, slots=True)
class CreatorReviewRecoveryReport:
    projects: tuple[ProjectReviewRecoveryReport, ...]

    @property
    def integrity_errors(self) -> tuple[ReviewDecisionRecoveryOutcome, ...]:
        return tuple(
            outcome
            for project in self.projects
            for outcome in project.integrity_errors
        )

    @property
    def ok(self) -> bool:
        return not self.integrity_errors


class ReviewDecisionJournal(BaseModel):
    """Write-ahead record for a Review decision.

    The opaque ``decision_id`` is data only.  Its directory is always a
    length-prefixed hash, so a client-controlled identifier can never become a
    filesystem path segment.
    """

    model_config = ConfigDict(extra="forbid")

    decision_id: str = Field(min_length=1, max_length=192)
    project_id: str = Field(min_length=1)
    review_id: str = Field(min_length=1)
    decision_token: str = Field(min_length=1)
    decisions: list[ReviewDecisionItem] = Field(min_length=1)
    rejection_feedback: ReviewRejectionFeedback | None = None
    rejection_targets: list[ReviewRejectionTarget] = Field(
        default_factory=list,
    )
    runtime_feedback_message: str | None = None
    state: ReviewDecisionJournalState
    review_before: ReviewRecord
    project_before_generation: int = Field(ge=0)
    project_before_etag: str = Field(min_length=1)
    compensation_required: bool
    compensation_transaction_id: str | None = None
    compensation_round_id: str | None = None
    resulting_generation: int | None = Field(default=None, ge=0)
    resulting_etag: str | None = None
    final_review: ReviewRecord | None = None
    event: ReviewDecisionEvent | None = None
    # Whether this decision is the one expected to publish the round's
    # follow-up message.  Persisted at finalize because the pending-Review
    # gate that governs an ACCEPT resume is only knowable at that instant;
    # replaying every FINALIZED journal after the last pending Review clears
    # would otherwise queue a second resume for an earlier decision in the
    # same round (distinct decision ids defeat message-id idempotency).
    # ``None`` marks a journal written before this field existed: its
    # follow-up ownership is inferred from the round's finalized journals,
    # so an upgrade never replays an earlier decision's suppressed resume.
    followup_expected: bool | None = None
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_phase(self) -> ReviewDecisionJournal:
        has_rejection = any(
            item.decision == "REJECT" for item in self.decisions
        )
        if self.rejection_feedback is not None and not has_rejection:
            raise ValueError(
                "rejection feedback requires at least one rejected operation",
            )
        if self.rejection_targets and not has_rejection:
            raise ValueError(
                "rejection targets require at least one rejected operation",
            )
        if self.runtime_feedback_message is not None and (
            self.rejection_feedback is None
            or not self.runtime_feedback_message.strip()
        ):
            raise ValueError(
                "a Runtime feedback message requires rejection feedback",
            )
        if self.compensation_required and (
            self.compensation_transaction_id is None
            or self.compensation_round_id is None
        ):
            raise ValueError(
                "a compensating decision needs stable Runtime IDs",
            )
        if not self.compensation_required and (
            self.compensation_transaction_id is not None
            or self.compensation_round_id is not None
        ):
            raise ValueError(
                "an accept-only decision cannot have compensation IDs",
            )
        if self.state in {
            ReviewDecisionJournalState.PROJECT_APPLIED,
            ReviewDecisionJournalState.FINALIZED,
        } and (
            self.resulting_generation is None
            or self.resulting_etag is None
            or self.final_review is None
            or self.event is None
        ):
            raise ValueError(
                "an applied Review decision needs its durable result",
            )
        return self


def render_rejection_feedback_message(
    journal: ReviewDecisionJournal,
) -> str | None:
    """Render the durable decision facts into one deterministic Agent input."""

    if journal.runtime_feedback_message is not None:
        return journal.runtime_feedback_message
    feedback = journal.rejection_feedback
    if feedback is None:
        return None
    return _render_rejection_feedback(feedback, journal.rejection_targets)


def _render_rejection_feedback(
    feedback: ReviewRejectionFeedback,
    targets: list[ReviewRejectionTarget],
) -> str:
    target_lines: list[str] = []
    for target in targets:
        identifiers = [
            value
            for value in (
                target.target_ref,
                f"variant:{target.variant_id}" if target.variant_id else None,
                target.artifact_version_id,
            )
            if value
        ]
        if not identifiers:
            identifiers = target.json_pointers
        suffix = f"（{' · '.join(identifiers)}）" if identifiers else ""
        target_lines.append(f"- {target.label}{suffix}")
    if not target_lines:
        target_lines.append("- 本次审阅中被撤销的修改")

    if feedback.action is ReviewRejectionAction.UNDO_AND_REGENERATE:
        lines = [
            "【系统自动消息 · 用户审阅反馈】",
            "用户已撤销以下产出，并明确要求重新生成。请先回应用户反馈，再据此调整后续计划。"
            "优先重做以下目标，不要恢复被撤销的版本；用户明确要求的关联调整也应落实，"
            "其余已接受的目标不要重复生成。",
            "目标：",
            *target_lines,
        ]
    else:
        lines = [
            "【系统记录 · 用户审阅反馈】",
            "用户已移除以下产出，但没有要求重做。不要自行重新生成这些目标；" + "只有用户后续明确提出时才能重做。",
            "目标：",
            *target_lines,
        ]
    if feedback.feedback_note:
        lines.extend(("用户反馈与调整要求：", feedback.feedback_note))
    if feedback.problem_note:
        lines.extend(("用户指出的问题：", feedback.problem_note))
    if feedback.regeneration_instruction:
        lines.extend(
            ("用户给出的重做要求：", feedback.regeneration_instruction),
        )
    return "\n".join(lines)


class ProjectReviewService:
    def __init__(self, store: ProjectStore) -> None:
        self.store = store
        self.commits = ProjectCommitBoundary(store)

    def active(
        self,
        project_id: str,
        *,
        _lifecycle_lock_held: bool = False,
    ) -> ReviewRecord | None:
        all_pending = self.all_pending(
            project_id,
            _lifecycle_lock_held=_lifecycle_lock_held,
        )
        return all_pending[0] if all_pending else None

    def all_pending(
        self,
        project_id: str,
        *,
        _lifecycle_lock_held: bool = False,
    ) -> list[ReviewRecord]:
        """Read pending creative decisions without acquiring write locks."""
        del _lifecycle_lock_held  # Retained for existing read callers.
        return [
            review
            for review in self._pending_records(project_id)
            if any(
                operation.decision is ReviewOperationDecision.PENDING
                and is_human_review_change(operation)
                for operation in review.operations
            )
        ]

    def _pending_records(self, project_id: str) -> list[ReviewRecord]:
        runtime_root = self.store.project_root(project_id) / "runtime"
        reviews_root = runtime_root / "reviews"
        if not reviews_root.is_dir():
            return []
        candidates: list[ReviewRecord] = []
        for child in reviews_root.iterdir():
            if is_link_path(child) or not child.is_dir():
                continue
            review = AtomicJsonRecordStore(
                child / "review.json",
                ReviewRecord,
            ).read_or_none()
            if review is not None and review.status is ReviewStatus.PENDING:
                candidates.append(review)
        return sorted(candidates, key=lambda item: item.created_at)

    def retire_internal_operations(
        self,
        project_id: str,
        *,
        _lifecycle_lock_held: bool = False,
    ) -> None:
        """Explicit recovery mutation; ordinary review reads stay lock-free."""
        for review in self._pending_records(project_id):
            self._settle_internal_operations(
                project_id,
                review,
                _lifecycle_lock_held=_lifecycle_lock_held,
            )

    def _settle_internal_operations(
        self,
        project_id: str,
        review: ReviewRecord,
        *,
        _lifecycle_lock_held: bool,
    ) -> ReviewRecord:
        """Retire internal and obsolete decisions without changing Project.

        Reuse the durable decision journal, token rotation and recovery path.
        The system decision identity makes this distinct from a user's Keep;
        no facade follow-up or media continuation is invoked. Mixed Reviews
        retain every real content/artifact decision and their accepted baseline.
        """
        if not any(
            operation.decision is ReviewOperationDecision.PENDING
            and not is_human_review_change(operation)
            for operation in review.operations
        ):
            return review
        runtime_root = self.store.project_root(project_id) / "runtime"
        lifecycle = (
            nullcontext()
            if _lifecycle_lock_held
            else self.store.lifecycle_lock(project_id)
        )
        with lifecycle:
            self.store.read(project_id)
            with (
                CrossProcessFileLock(
                    runtime_root / "locks" / "project-commit-order.lock",
                    timeout_seconds=10.0,
                ),
                CrossProcessFileLock(
                    runtime_root
                    / "locks"
                    / f"{review.review_id}.decision.lock",
                    timeout_seconds=10.0,
                ),
            ):
                current = self.get(project_id, review.review_id)
                if current.status is not ReviewStatus.PENDING:
                    return current
                # Later history entries may have changed the list again.
                # ACCEPT only retires this recorded operation; it never
                # restores its old value or approves a later content edit.
                decisions = [
                    ReviewDecisionItem(
                        operation_id=operation.operation_id,
                        decision="ACCEPT",
                    )
                    for operation in current.operations
                    if operation.decision is ReviewOperationDecision.PENDING
                    and not is_human_review_change(operation)
                ]
                if not decisions:
                    return current
                decisions.sort(key=lambda item: item.operation_id)
                decision_id = hashed_runtime_segment(
                    "system-version-bookkeeping",
                    current.review_id,
                    current.decision_token,
                    *(item.operation_id for item in decisions),
                )
                # An unfinished user decision owns this Review until normal
                # recovery completes it. Never overtake that durable intent.
                try:
                    self._assert_no_other_active_decision(
                        project_id=project_id,
                        runtime_root=runtime_root,
                        review_id=current.review_id,
                        decision_id=decision_id,
                    )
                except ReviewDecisionConflict:
                    return current
                return self._decide_locked(
                    project_id=project_id,
                    runtime_root=runtime_root,
                    review_id=current.review_id,
                    decision_token=current.decision_token,
                    decisions=decisions,
                    rejection_feedback=None,
                    decision_id=decision_id,
                )

    def get(self, project_id: str, review_id: str) -> ReviewRecord:
        review = self._review_store(project_id, review_id).read_or_none()
        if review is None:
            raise ReviewNotFound(f"Review not found: {review_id}")
        return review

    def get_decision_journal(
        self,
        project_id: str,
        review_id: str,
        decision_id: str,
    ) -> ReviewDecisionJournal:
        """Read one decision journal without trusting opaque client IDs."""

        self.store.read(project_id)
        try:
            safe_review_id = require_safe_runtime_segment(
                review_id,
                label="Review id",
            )
        except RuntimeFileValidationError as exc:
            raise ReviewDecisionError(str(exc)) from exc
        if (
            not isinstance(decision_id, str)
            or not decision_id
            or decision_id != decision_id.strip()
            or len(decision_id) > 192
        ):
            raise ReviewDecisionError(
                "decision id must contain 1 to 192 characters",
            )
        runtime_root = self.store.project_root(project_id) / "runtime"
        journal = self._decision_journal_store(
            runtime_root=runtime_root,
            review_id=safe_review_id,
            decision_id=decision_id,
        ).read_or_none()
        if journal is None:
            raise ReviewDecisionError(
                f"Review decision journal not found: {decision_id}",
            )
        if (
            journal.project_id != project_id
            or journal.review_id != safe_review_id
            or journal.decision_id != decision_id
        ):
            raise ReviewDecisionConflict(
                "Review decision journal identity is inconsistent",
            )
        return journal

    def finalized_followup_journals(
        self,
        project_id: str,
    ) -> list[ReviewDecisionJournal]:
        """Return every finalized decision eligible for follow-up replay.

        A decision that committed but whose follow-up publication failed
        (or was interrupted by a crash) must stay replayable from the
        journal outbox; deterministic client message IDs make the replay
        idempotent at Session admission.
        """

        self.store.read(project_id)
        journals, _integrity_outcomes = self._discover_decision_journals(
            project_id,
        )
        return sorted(
            (
                journal
                for _store, journal in journals
                if journal.state is ReviewDecisionJournalState.FINALIZED
            ),
            key=lambda item: (
                item.created_at,
                item.review_id,
                item.decision_id,
            ),
        )

    def recover_project(
        self,
        project_id: str,
        *,
        _lifecycle_lock_held: bool = False,
    ) -> ProjectReviewRecoveryReport:
        """Resume every durable Review decision for one Project.

        Project commit recovery must run before this method.  A decision may
        point at a compensating Project transaction, and that transaction must
        have reached a provable terminal Runtime state before the Review fact
        can be finalized.
        """

        lifecycle_lock = (
            nullcontext()
            if _lifecycle_lock_held
            else self.store.lifecycle_lock(project_id)
        )
        with lifecycle_lock:
            self.store.read(project_id)
            journals, outcomes = self._discover_decision_journals(project_id)
            for journal_store, journal in sorted(
                journals,
                key=lambda item: (
                    item[1].created_at,
                    item[1].review_id,
                    item[1].decision_id,
                ),
            ):
                state_before = journal.state
                if self._retire_aborted_decision(
                    runtime_root=self.store.project_root(project_id)
                    / "runtime",
                    journal_store=journal_store,
                    journal=journal,
                ):
                    outcomes.append(
                        ReviewDecisionRecoveryOutcome(
                            project_id=project_id,
                            review_id=journal.review_id,
                            decision_id=journal.decision_id,
                            action=ReviewDecisionRecoveryAction.ABORTED,
                            state_before=state_before,
                            state_after=ReviewDecisionJournalState.ABORTED,
                        ),
                    )
                    continue
                if state_before is ReviewDecisionJournalState.FINALIZED:
                    outcomes.append(
                        ReviewDecisionRecoveryOutcome(
                            project_id=project_id,
                            review_id=journal.review_id,
                            decision_id=journal.decision_id,
                            action=ReviewDecisionRecoveryAction.ALREADY_FINALIZED,
                            state_before=state_before,
                            state_after=state_before,
                        ),
                    )
                    continue
                try:
                    self.decide(
                        project_id=project_id,
                        review_id=journal.review_id,
                        decision_token=journal.decision_token,
                        decisions=journal.decisions,
                        rejection_feedback=journal.rejection_feedback,
                        decision_id=journal.decision_id,
                        _lifecycle_lock_held=True,
                    )
                    recovered = journal_store.read()
                    if (
                        recovered.state
                        is not ReviewDecisionJournalState.FINALIZED
                    ):
                        raise ReviewDecisionConflict(
                            "Review decision recovery did not reach FINALIZED",
                        )
                    outcomes.append(
                        ReviewDecisionRecoveryOutcome(
                            project_id=project_id,
                            review_id=journal.review_id,
                            decision_id=journal.decision_id,
                            action=ReviewDecisionRecoveryAction.FINALIZED,
                            state_before=state_before,
                            state_after=recovered.state,
                        ),
                    )
                except Exception as exc:
                    current = journal_store.read_or_none()
                    outcomes.append(
                        ReviewDecisionRecoveryOutcome(
                            project_id=project_id,
                            review_id=journal.review_id,
                            decision_id=journal.decision_id,
                            action=ReviewDecisionRecoveryAction.INTEGRITY_ERROR,
                            state_before=state_before,
                            state_after=(
                                current.state if current is not None else None
                            ),
                            detail=f"{type(exc).__name__}: {exc}",
                        ),
                    )
            self.retire_internal_operations(
                project_id,
                _lifecycle_lock_held=True,
            )
        return ProjectReviewRecoveryReport(
            project_id=project_id,
            outcomes=tuple(outcomes),
        )

    def recover_all(self) -> CreatorReviewRecoveryReport:
        """
        Recover all discoverable Projects without one failure halting boot.
        """

        started = time.monotonic()
        project_ids = list(self.store.discover_project_ids())
        total = len(project_ids)
        progress_every = 1
        logger.info("startup review recovery: scanning %d project(s)", total)
        reports: list[ProjectReviewRecoveryReport] = []
        # Per-Project review recovery is independent (each holds only its own
        # lifecycle lock), so overlap them on a small pool: NAS round trips
        # dominate and serial recovery waited on one Project at a time.
        with ThreadPoolExecutor(
            max_workers=recovery_concurrency(total),
            thread_name_prefix="creator-review-recovery",
        ) as pool:
            for done, report in enumerate(
                pool.map(self._recover_one, project_ids),
                start=1,
            ):
                reports.append(report)
                if done % progress_every == 0 or done == total:
                    logger.info(
                        "startup review recovery progress: %d/%d project(s), "
                        "%.1fs elapsed",
                        done,
                        total,
                        time.monotonic() - started,
                    )
        logger.info(
            "review recovery complete: %d projects scanned, %.1fs elapsed",
            total,
            time.monotonic() - started,
        )
        return CreatorReviewRecoveryReport(projects=tuple(reports))

    def recover_one(self, project_id: str) -> ProjectReviewRecoveryReport:
        """Public per-Project entry for progressive (on-open) recovery."""

        return self._recover_one(project_id)

    def _recover_one(self, project_id: str) -> ProjectReviewRecoveryReport:
        """Recover one Project's reviews, folding errors into an integrity report.

        Never raises so it is safe inside the thread pool: one bad Project must
        not halt boot, preserving the sequential contract.
        """

        try:
            return self.recover_project(project_id)
        except Exception as exc:
            return ProjectReviewRecoveryReport(
                project_id=project_id,
                outcomes=(
                    ReviewDecisionRecoveryOutcome(
                        project_id=project_id,
                        review_id="<project>",
                        decision_id="<project>",
                        action=ReviewDecisionRecoveryAction.INTEGRITY_ERROR,
                        state_before=None,
                        state_after=None,
                        detail=f"{type(exc).__name__}: {exc}",
                    ),
                ),
            )

    def _discover_decision_journals(
        self,
        project_id: str,
    ) -> tuple[
        list[
            tuple[
                AtomicJsonRecordStore[ReviewDecisionJournal],
                ReviewDecisionJournal,
            ]
        ],
        list[ReviewDecisionRecoveryOutcome],
    ]:
        runtime_root = self.store.project_root(project_id) / "runtime"
        reviews_root = runtime_root / "reviews"
        journals: list[
            tuple[
                AtomicJsonRecordStore[ReviewDecisionJournal],
                ReviewDecisionJournal,
            ]
        ] = []
        outcomes: list[ReviewDecisionRecoveryOutcome] = []
        if not reviews_root.exists() and not is_link_path(reviews_root):
            return journals, outcomes
        if is_link_path(reviews_root) or not reviews_root.is_dir():
            outcomes.append(
                self._review_recovery_integrity_error(
                    project_id=project_id,
                    review_id="<reviews-root>",
                    decision_id="<reviews-root>",
                    detail="runtime/reviews must be a real directory",
                ),
            )
            return journals, outcomes

        # Collect every decision directory first (cheap serial stats), then read
        # the journals concurrently: each read is a network round trip on NAS
        # storage and the reads are independent, so overlapping them cuts
        # wall-clock without changing which journals are discovered.
        pending_reads: list[tuple[str, Path]] = []
        for review_root in sorted(
            reviews_root.iterdir(),
            key=lambda item: item.name,
        ):
            if review_root.name.startswith("."):
                continue
            if is_link_path(review_root) or not review_root.is_dir():
                outcomes.append(
                    self._review_recovery_integrity_error(
                        project_id=project_id,
                        review_id=review_root.name,
                        decision_id="<review-root>",
                        detail="Review Runtime entry must be a real directory",
                    ),
                )
                continue
            transactions_root = review_root / "decision-transactions"
            if not transactions_root.exists() and not is_link_path(
                transactions_root,
            ):
                continue
            if (
                is_link_path(transactions_root)
                or not transactions_root.is_dir()
            ):
                outcomes.append(
                    self._review_recovery_integrity_error(
                        project_id=project_id,
                        review_id=review_root.name,
                        decision_id="<decision-transactions>",
                        detail="decision-transactions must be a real directory",
                    ),
                )
                continue
            for decision_root in sorted(
                transactions_root.iterdir(),
                key=lambda item: item.name,
            ):
                if decision_root.name.startswith("."):
                    continue
                pending_reads.append((review_root.name, decision_root))
        # Serial on purpose: this runs inside the outer per-Project recovery
        # pool, and a nested pool would multiply the storage fan-out (4x4) on
        # network disks.  The outer pool already overlaps Projects.
        for review_id, decision_root in pending_reads:
            pair, outcome = self._read_one_decision(
                project_id,
                review_id,
                decision_root,
            )
            if pair is not None:
                journals.append(pair)
            if outcome is not None:
                outcomes.append(outcome)
        return journals, outcomes

    def _read_one_decision(
        self,
        project_id: str,
        review_id: str,
        decision_root: Path,
    ) -> tuple[
        tuple[
            AtomicJsonRecordStore[ReviewDecisionJournal],
            ReviewDecisionJournal,
        ]
        | None,
        ReviewDecisionRecoveryOutcome | None,
    ]:
        """Read and validate one decision journal; errors fold into an outcome.

        Never raises so it is safe inside the recovery thread pool.
        """

        if is_link_path(decision_root) or not decision_root.is_dir():
            return None, self._review_recovery_integrity_error(
                project_id=project_id,
                review_id=review_id,
                decision_id=decision_root.name,
                detail="decision transaction must be a real directory",
            )
        journal_store = AtomicJsonRecordStore(
            decision_root / "journal.json",
            ReviewDecisionJournal,
        )
        try:
            journal = journal_store.read()
            if journal.project_id != project_id:
                raise ReviewDecisionConflict(
                    "decision journal Project identity is inconsistent",
                )
            if journal.review_id != review_id:
                raise ReviewDecisionConflict(
                    "decision journal Review identity is inconsistent",
                )
            expected_key = hashed_runtime_segment(
                "decision",
                journal.decision_id,
            )
            if decision_root.name != expected_key:
                raise ReviewDecisionConflict(
                    "decision journal path does not match its identity",
                )
            return (journal_store, journal), None
        except Exception as exc:
            return None, self._review_recovery_integrity_error(
                project_id=project_id,
                review_id=review_id,
                decision_id=decision_root.name,
                detail=f"{type(exc).__name__}: {exc}",
            )

    @staticmethod
    def _review_recovery_integrity_error(
        *,
        project_id: str,
        review_id: str,
        decision_id: str,
        detail: str,
    ) -> ReviewDecisionRecoveryOutcome:
        return ReviewDecisionRecoveryOutcome(
            project_id=project_id,
            review_id=review_id,
            decision_id=decision_id,
            action=ReviewDecisionRecoveryAction.INTEGRITY_ERROR,
            state_before=None,
            state_after=None,
            detail=detail,
        )

    def decide(
        self,
        *,
        project_id: str,
        review_id: str,
        decision_token: str,
        decisions: list[ReviewDecisionItem],
        rejection_feedback: ReviewRejectionFeedback | None = None,
        decision_id: str | None = None,
        _lifecycle_lock_held: bool = False,
    ) -> ReviewRecord:
        # Establish the Project authority before deriving any Runtime path.  A
        # missing Project must not be materialized accidentally by lock/store
        # helpers creating parent directories.
        self.store.read(project_id)
        if not decisions:
            raise ReviewDecisionError(
                "at least one Review decision is required",
            )
        if len({item.operation_id for item in decisions}) != len(decisions):
            raise ReviewDecisionError(
                "an operation can be decided only once per request",
            )
        canonical_decisions = sorted(
            (ReviewDecisionItem.model_validate(item) for item in decisions),
            key=lambda item: item.operation_id,
        )
        normalized_feedback = (
            ReviewRejectionFeedback.model_validate(rejection_feedback)
            if rejection_feedback is not None
            else None
        )
        if normalized_feedback is not None and not any(
            item.decision == "REJECT" for item in canonical_decisions
        ):
            raise ReviewDecisionError(
                "rejection feedback requires at least one rejected operation",
            )
        try:
            review_id = require_safe_runtime_segment(
                review_id,
                label="Review id",
            )
        except RuntimeFileValidationError as exc:
            raise ReviewDecisionError(str(exc)) from exc
        runtime_root = self.store.project_root(project_id) / "runtime"
        decision_id = decision_id or f"review-decision-{uuid4().hex}"
        if (
            not isinstance(decision_id, str)
            or not decision_id
            or decision_id != decision_id.strip()
            or len(decision_id) > 192
        ):
            raise ReviewDecisionError(
                "decision id must contain 1 to 192 characters",
            )
        order_lock = CrossProcessFileLock(
            runtime_root / "locks" / "project-commit-order.lock",
            timeout_seconds=10.0,
        )
        decision_lock = CrossProcessFileLock(
            runtime_root / "locks" / f"{review_id}.decision.lock",
            timeout_seconds=10.0,
        )
        # Review decisions and ordinary Project commits both mutate the active
        # Review/accepted baseline.  Serializing them by the same generation
        # order lock prevents an accept-only decision from racing a frontend
        # commit and overwriting its superseded-operation result.
        lifecycle_lock = (
            nullcontext()
            if _lifecycle_lock_held
            else self.store.lifecycle_lock(project_id)
        )
        with lifecycle_lock:
            # The initial authority check can race delete.  Revalidate after
            # lifecycle admission and before any Project-local lock path is
            # opened/created.
            self.store.read(project_id)
            with order_lock, decision_lock:
                return self._decide_locked(
                    project_id=project_id,
                    review_id=review_id,
                    decision_token=decision_token,
                    decisions=canonical_decisions,
                    rejection_feedback=normalized_feedback,
                    decision_id=decision_id,
                    runtime_root=runtime_root,
                )

    def _decide_locked(
        self,
        *,
        project_id: str,
        review_id: str,
        decision_token: str,
        decisions: list[ReviewDecisionItem],
        rejection_feedback: ReviewRejectionFeedback | None,
        decision_id: str,
        runtime_root: Path,
    ) -> ReviewRecord:
        store = self._review_store(project_id, review_id)
        journal_store = self._decision_journal_store(
            runtime_root=runtime_root,
            review_id=review_id,
            decision_id=decision_id,
        )
        journal = journal_store.read_or_none()
        if journal is not None:
            self._validate_idempotent_request(
                journal=journal,
                project_id=project_id,
                review_id=review_id,
                decision_token=decision_token,
                decisions=decisions,
                rejection_feedback=rejection_feedback,
            )
            if self._retire_aborted_decision(
                runtime_root=runtime_root,
                journal_store=journal_store,
                journal=journal,
            ):
                raise ReviewDecisionConflict(
                    "Review decision was aborted before applying changes; submit a new decision",
                )
            if journal.state is ReviewDecisionJournalState.FINALIZED:
                if (
                    journal.final_review is None
                ):  # pragma: no cover - model invariant
                    raise ReviewDecisionConflict(
                        "finalized decision has no Review result",
                    )
                return journal.final_review
            self._assert_no_other_active_decision(
                project_id=project_id,
                runtime_root=runtime_root,
                review_id=review_id,
                decision_id=decision_id,
            )
        else:
            # The Review-level decision lock covers this scan and the journal
            # create below.  Two concurrent callers therefore cannot both
            # observe an empty active set and publish different PREPARED
            # journals for the same Review/token.
            self._assert_no_other_active_decision(
                project_id=project_id,
                runtime_root=runtime_root,
                review_id=review_id,
                decision_id=decision_id,
            )
            review = store.read_or_none()
            if review is None:
                raise ReviewNotFound(f"Review not found: {review_id}")
            if review.status is not ReviewStatus.PENDING:
                raise ReviewDecisionConflict("Review is already resolved")
            if not secrets.compare_digest(
                review.decision_token,
                decision_token,
            ):
                raise ReviewDecisionConflict("Review decision token is stale")
            requested = {item.operation_id: item for item in decisions}
            known = {item.operation_id: item for item in review.operations}
            unknown = sorted(set(requested) - set(known))
            if unknown:
                raise ReviewDecisionError(
                    f"unknown Review operations: {unknown}",
                )
            already = sorted(
                operation_id
                for operation_id in requested
                if known[operation_id].decision
                is not ReviewOperationDecision.PENDING
            )
            if already:
                raise ReviewDecisionConflict(
                    f"Review operations already resolved: {already}",
                )

            current = self.store.read(project_id)
            rejection_changes = self._rejection_changes(
                review=review,
                decisions=decisions,
                snapshot=current,
            )
            compensation_required = bool(rejection_changes)
            if compensation_required:
                # Reject invalid partial rollbacks before publishing a durable
                # decision. A failed schema check must not lock this Review.
                try:
                    Project.model_validate(
                        apply_changes(
                            current.project.model_dump(mode="json"),
                            rejection_changes,
                        ),
                        context={"reject_retired_authoring_fields": True},
                    )
                except ValueError as exc:
                    # A bare pydantic error reaches the UI as a 422 with
                    # empty details; name the unresolved reference instead.
                    raise ReviewDecisionError(
                        "无法回滚这一轮变更："
                        f"{_first_model_error(exc)}。"
                        "请改为一并接受这一轮，或先清理相关引用后再拒绝",
                    ) from exc
            timestamp = datetime.now(UTC)
            rejection_targets = self._rejection_targets(
                review=review,
                decisions=decisions,
            )
            journal = ReviewDecisionJournal(
                decision_id=decision_id,
                project_id=project_id,
                review_id=review_id,
                decision_token=decision_token,
                decisions=decisions,
                rejection_feedback=rejection_feedback,
                rejection_targets=rejection_targets,
                runtime_feedback_message=(
                    _render_rejection_feedback(
                        rejection_feedback,
                        rejection_targets,
                    )
                    if rejection_feedback is not None
                    else None
                ),
                state=ReviewDecisionJournalState.PREPARED,
                review_before=review,
                project_before_generation=current.generation,
                project_before_etag=current.etag,
                compensation_required=compensation_required,
                compensation_transaction_id=(
                    hashed_runtime_segment(
                        "review-transaction",
                        review_id,
                        decision_id,
                    )
                    if compensation_required
                    else None
                ),
                compensation_round_id=(
                    hashed_runtime_segment(
                        "review-decision",
                        review.round_id,
                        decision_id,
                    )
                    if compensation_required
                    else None
                ),
                created_at=timestamp,
                updated_at=timestamp,
            )
            journal_store.create(journal)

        return self._resume_decision(
            project_id=project_id,
            runtime_root=runtime_root,
            review_store=store,
            journal_store=journal_store,
            journal=journal,
        )

    def _assert_no_other_active_decision(
        self,
        *,
        project_id: str,
        runtime_root: Path,
        review_id: str,
        decision_id: str,
    ) -> None:
        transactions_root = (
            runtime_root / "reviews" / review_id / "decision-transactions"
        )
        if not transactions_root.exists() and not is_link_path(
            transactions_root,
        ):
            return
        if is_link_path(transactions_root) or not transactions_root.is_dir():
            raise ReviewDecisionConflict(
                "Review decision transaction store is not a real directory",
            )
        requested_key = hashed_runtime_segment("decision", decision_id)
        for decision_root in sorted(
            transactions_root.iterdir(),
            key=lambda item: item.name,
        ):
            if decision_root.name.startswith("."):
                continue
            if decision_root.name == requested_key:
                continue
            if is_link_path(decision_root) or not decision_root.is_dir():
                raise ReviewDecisionConflict(
                    "Review decision transaction entry is not a real directory",
                )
            try:
                other_store = AtomicJsonRecordStore(
                    decision_root / "journal.json",
                    ReviewDecisionJournal,
                )
                journal = other_store.read_or_none()
            except Exception as exc:
                raise ReviewDecisionConflict(
                    "Review decision journal set is inconsistent",
                ) from exc
            if journal is None:
                # ``atomic_create_bytes`` creates the decision directory
                # before it stages the journal, so an unpublished attempt
                # (e.g. a staging failure) leaves an empty ``decision-*``
                # directory behind.  It holds no decision, and the Review
                # decision lock rules out a concurrent writer mid-publish
                # here, so it must not block every later attempt (#8163).
                logger.warning(
                    "ignoring decision directory without a journal: %s",
                    decision_root,
                )
                continue
            if (
                journal.project_id != project_id
                or journal.review_id != review_id
            ):
                raise ReviewDecisionConflict(
                    "Review decision journal identity is inconsistent",
                )
            expected_key = hashed_runtime_segment(
                "decision",
                journal.decision_id,
            )
            if decision_root.name != expected_key:
                raise ReviewDecisionConflict(
                    "Review decision journal path does not match its identity",
                )
            if self._retire_aborted_decision(
                runtime_root=runtime_root,
                journal_store=other_store,
                journal=journal,
            ):
                continue
            if journal.state is not ReviewDecisionJournalState.FINALIZED:
                raise ReviewDecisionConflict(
                    "Review already has an active decision journal: "
                    f"{journal.decision_id}",
                )

    @staticmethod
    def _retire_aborted_decision(
        *,
        runtime_root,
        journal_store,
        journal,
    ) -> bool:
        """Only a proven aborted compensation releases a failed decision."""
        if journal.state is ReviewDecisionJournalState.ABORTED:
            return True
        if (
            journal.state is not ReviewDecisionJournalState.PREPARED
            or not journal.compensation_required
        ):
            return False
        commit = AtomicJsonRecordStore(
            runtime_root
            / "transactions"
            / journal.compensation_transaction_id
            / "journal.json",
            ProjectCommitJournal,
        ).read_or_none()
        if commit is None or commit.state is not CommitJournalState.ABORTED:
            return False
        if (
            commit.project_id != journal.project_id
            or commit.transaction_id != journal.compensation_transaction_id
            or commit.round_id != journal.compensation_round_id
        ):
            raise ReviewDecisionConflict(
                "aborted compensation identity is inconsistent",
            )
        journal_store.write(
            journal.model_copy(
                update={
                    "state": ReviewDecisionJournalState.ABORTED,
                    "updated_at": datetime.now(UTC),
                },
            ),
        )
        return True

    def _resume_decision(
        self,
        *,
        project_id: str,
        runtime_root,
        review_store: AtomicJsonRecordStore[ReviewRecord],
        journal_store: AtomicJsonRecordStore[ReviewDecisionJournal],
        journal: ReviewDecisionJournal,
    ) -> ReviewRecord:
        if journal.state is ReviewDecisionJournalState.PREPARED:
            resulting: ProjectSnapshot
            if journal.compensation_required:
                resulting = self._completed_compensation_snapshot(
                    runtime_root=runtime_root,
                    journal=journal,
                )
                if resulting is None:
                    current = self.store.read(project_id)
                    if (
                        current.generation != journal.project_before_generation
                        or current.etag != journal.project_before_etag
                    ):
                        raise ReviewDecisionConflict(
                            "Project changed before the compensating decision could run",
                        )
                    rejection_changes = self._rejection_changes(
                        review=journal.review_before,
                        decisions=journal.decisions,
                        snapshot=current,
                    )
                    candidate = apply_changes(
                        current.project.model_dump(mode="json"),
                        rejection_changes,
                    )
                    result = self.commits.commit(
                        base=current,
                        candidate=candidate,
                        origin="runtime_task",
                        review_policy="auto_fix",
                        caused_by_request_id=journal.review_before.request_id,
                        caused_by_message_seq=journal.review_before.request_message_seq,
                        round_id=journal.compensation_round_id,
                        transaction_id=journal.compensation_transaction_id,
                        advance_accepted_baseline=False,
                        # The decision flow itself rewrites this Review; the
                        # compensating commit must not rebase or re-token it.
                        reconcile_exclude_round_id=journal.review_before.round_id,
                        _order_lock_held=True,
                        _lifecycle_lock_held=True,
                    )
                    resulting = result.snapshot
            else:
                resulting = self.store.read(project_id)
                if resulting.generation < journal.project_before_generation:
                    raise ReviewDecisionConflict(
                        "Project generation moved behind the prepared Review decision",
                    )
                if (
                    resulting.generation == journal.project_before_generation
                    and resulting.etag != journal.project_before_etag
                ):
                    raise ReviewDecisionConflict(
                        "Project ETag conflicts with the prepared Review decision",
                    )

            head = self._current_at_or_after(project_id, resulting)
            current_review = review_store.read_or_none()
            if current_review is None:
                raise ReviewNotFound(f"Review not found: {journal.review_id}")
            final_review = self._build_final_review(
                current=current_review,
                journal=journal,
                head=head,
            )
            timestamp = datetime.now(UTC)
            event = ReviewDecisionEvent(
                decision_id=journal.decision_id,
                review_id=journal.review_id,
                decision_token=journal.decision_token,
                decisions=journal.decisions,
                rejection_feedback=journal.rejection_feedback,
                rejection_targets=journal.rejection_targets,
                resulting_generation=resulting.generation,
                resulting_etag=resulting.etag,
                created_at=timestamp,
            )
            journal = ReviewDecisionJournal.model_validate(
                journal.model_copy(
                    update={
                        "state": ReviewDecisionJournalState.PROJECT_APPLIED,
                        "resulting_generation": resulting.generation,
                        "resulting_etag": resulting.etag,
                        "final_review": final_review,
                        "event": event,
                        "updated_at": timestamp,
                    },
                ).model_dump(mode="python"),
            )
            self._persist_project_applied(journal_store, journal)

        return self._finalize_decision(
            project_id=project_id,
            runtime_root=runtime_root,
            review_store=review_store,
            journal_store=journal_store,
            journal=journal,
        )

    def _finalize_decision(
        self,
        *,
        project_id: str,
        runtime_root,
        review_store: AtomicJsonRecordStore[ReviewRecord],
        journal_store: AtomicJsonRecordStore[ReviewDecisionJournal],
        journal: ReviewDecisionJournal,
    ) -> ReviewRecord:
        if (
            journal.state is not ReviewDecisionJournalState.PROJECT_APPLIED
            or journal.final_review is None
            or journal.event is None
            or journal.resulting_generation is None
            or journal.resulting_etag is None
        ):
            raise ReviewDecisionConflict(
                "Review decision journal is not finalizable",
            )

        current_review = review_store.read_or_none()
        if current_review is None:
            raise ReviewNotFound(f"Review not found: {journal.review_id}")
        resulting = self.store.read(project_id)
        if resulting.generation < journal.resulting_generation or (
            resulting.generation == journal.resulting_generation
            and resulting.etag != journal.resulting_etag
        ):
            raise ReviewDecisionConflict(
                "Project authority conflicts with the applied Review decision",
            )
        if current_review != journal.final_review:
            try:
                self._assert_review_can_finalize(
                    current=current_review,
                    final=journal.final_review,
                    decisions=journal.decisions,
                )
            except ReviewDecisionConflict:
                # A frontend write after the compensating Project commit is
                # authoritative.  Rebase only the Review fact onto the current
                # head; _build_final_review preserves a requested operation
                # already marked SUPERSEDED_BY_USER_EDIT and rejects any other
                # incompatible resolution.  The Project file is never touched.
                rebased = self._build_final_review(
                    current=current_review,
                    journal=journal,
                    head=resulting,
                )
                journal = ReviewDecisionJournal.model_validate(
                    journal.model_copy(
                        update={
                            "final_review": rebased,
                            "updated_at": datetime.now(UTC),
                        },
                    ).model_dump(mode="python"),
                )
                journal_store.write(journal)
            self._write_review(review_store, journal.final_review)

        self._append_decision_event_once(
            runtime_root=runtime_root,
            review_id=journal.review_id,
            event=journal.event,
        )
        self._update_state(
            project_id,
            resulting,
            resolved=journal.final_review.status is ReviewStatus.RESOLVED,
            resolved_round_id=journal.final_review.round_id,
        )
        # A rejection feedback message is published regardless of other
        # pending Reviews; an ACCEPT resume only belongs to the decision
        # that clears the last pending Review of the round.
        followup_expected = (
            journal.rejection_feedback is not None
            or self.active(project_id) is None
        )
        finalized = ReviewDecisionJournal.model_validate(
            journal.model_copy(
                update={
                    "state": ReviewDecisionJournalState.FINALIZED,
                    "followup_expected": followup_expected,
                    "updated_at": datetime.now(UTC),
                },
            ).model_dump(mode="python"),
        )
        journal_store.write(finalized)
        return journal.final_review

    @staticmethod
    def _validate_idempotent_request(
        *,
        journal: ReviewDecisionJournal,
        project_id: str,
        review_id: str,
        decision_token: str,
        decisions: list[ReviewDecisionItem],
        rejection_feedback: ReviewRejectionFeedback | None,
    ) -> None:
        if (
            journal.project_id != project_id
            or journal.review_id != review_id
            or not secrets.compare_digest(
                journal.decision_token,
                decision_token,
            )
            or journal.decisions != decisions
            or journal.rejection_feedback != rejection_feedback
        ):
            raise ReviewDecisionConflict(
                "decision id was already used with a different Review request",
            )

    @staticmethod
    def _rejection_targets(
        *,
        review: ReviewRecord,
        decisions: list[ReviewDecisionItem],
    ) -> list[ReviewRejectionTarget]:
        """Collapse low-level rejected operations into logical user targets."""

        rejected = {
            item.operation_id
            for item in decisions
            if item.decision == "REJECT"
        }
        grouped: dict[str, dict[str, Any]] = {}
        for operation in review.operations:
            if operation.operation_id not in rejected:
                continue
            locator = _mapping(operation.ui_locator)
            after = _mapping(operation.after)
            metadata = _mapping(after.get("metadata"))
            artifact_version_id = _nonempty_string(
                locator.get("artifactVersionId"),
            ) or _nonempty_string(after.get("version_id"))
            target_ref = (
                _nonempty_string(metadata.get("targetRef"))
                or _nonempty_string(after.get("owner_ref"))
                or _nonempty_string(operation.target_ref)
            )
            variant_id = _nonempty_string(metadata.get("variantId"))
            element_id = _nonempty_string(locator.get("elementId"))
            asset_id = _nonempty_string(locator.get("assetId"))
            pointer = operation.json_pointer

            if artifact_version_id:
                key = f"artifact-version:{artifact_version_id}"
            elif target_ref:
                key = f"target:{target_ref}|variant:{variant_id or ''}"
            elif element_id:
                key = f"element:{element_id}|variant:{variant_id or ''}"
            elif asset_id:
                key = f"asset:{asset_id}|variant:{variant_id or ''}"
            else:
                key = f"operation:{pointer or operation.operation_id}"

            version_name = _nonempty_string(after.get("name"))
            field_label = _pointer_label(pointer)
            if version_name:
                label = version_name
                label_priority = 3
            elif element_id:
                label = f"内容 {element_id}"
                if field_label:
                    label += f" · {field_label}"
                label_priority = 2
            elif asset_id:
                label = f"资产 {asset_id}"
                if field_label:
                    label += f" · {field_label}"
                label_priority = 2
            elif target_ref:
                label = target_ref
                label_priority = 1
            else:
                label = field_label or pointer or operation.operation_id
                label_priority = 0

            current = grouped.get(key)
            if current is None:
                current = {
                    "key": key,
                    "label": label,
                    "label_priority": label_priority,
                    "target_ref": target_ref,
                    "variant_id": variant_id,
                    "artifact_version_id": artifact_version_id,
                    "json_pointers": [],
                }
                grouped[key] = current
            else:
                if label_priority > current["label_priority"]:
                    current["label"] = label
                    current["label_priority"] = label_priority
                current["target_ref"] = current["target_ref"] or target_ref
                current["variant_id"] = current["variant_id"] or variant_id
                current["artifact_version_id"] = (
                    current["artifact_version_id"] or artifact_version_id
                )
            if pointer and pointer not in current["json_pointers"]:
                current["json_pointers"].append(pointer)

        return [
            ReviewRejectionTarget.model_validate(
                {
                    key: value
                    for key, value in item.items()
                    if key != "label_priority"
                },
            )
            for item in grouped.values()
        ]

    @staticmethod
    def _rejection_changes(
        *,
        review: ReviewRecord,
        decisions: list[ReviewDecisionItem],
        snapshot: ProjectSnapshot,
    ) -> list[JsonChange]:
        requested = {item.operation_id: item for item in decisions}
        known = {item.operation_id: item for item in review.operations}
        unknown = sorted(set(requested) - set(known))
        if unknown:
            raise ReviewDecisionError(f"unknown Review operations: {unknown}")
        current_data = snapshot.project.model_dump(mode="json")
        changes: list[JsonChange] = []
        for operation_id, item in requested.items():
            operation = known[operation_id]
            if operation.json_pointer is None:
                raise ReviewDecisionError(
                    "file-only Review operations are not implemented",
                )
            if item.decision != "REJECT":
                # Keep accepts the live document as-is; only a rejection must
                # prove the candidate value it is about to restore over.
                continue
            value = value_at(current_data, operation.json_pointer)
            if hash_json_value(value) != operation.after_hash:
                collection = value_at(
                    current_data,
                    operation.json_pointer.rsplit("/", 1)[0],
                )
                if not (
                    operation.kind.value == "reorder"
                    and isinstance(collection, dict)
                    and isinstance(collection.get("items"), dict)
                    and _collection_order(
                        operation.after,
                        collection["items"],
                        value,
                    )
                    == value
                ):
                    raise ReviewDecisionConflict(
                        f"Review candidate changed at {operation.json_pointer}",
                    )
            if operation.kind.value == "create":
                restored = MISSING
                kind = "delete"
            elif operation.kind.value == "delete":
                restored = operation.before
                kind = "create"
            else:
                restored = operation.before
                kind = (
                    "reorder"
                    if operation.kind.value == "reorder"
                    else "update"
                )
            changes.append(
                JsonChange(
                    kind=kind,
                    pointer=operation.json_pointer,
                    before=value,
                    after=restored,
                ),
            )
        candidate = apply_changes(current_data, changes)
        # Collection membership and its order are one structural invariant.
        # A per-item rejection keeps the order of all surviving siblings;
        # restoring a deleted item uses its previous neighbour when possible.
        for operation in review.operations:
            pointer = operation.json_pointer or ""
            if not pointer.endswith("/order"):
                continue
            collection = value_at(candidate, pointer.rsplit("/", 1)[0])
            if not isinstance(collection, dict) or not isinstance(
                collection.get("items"),
                dict,
            ):
                continue
            collection["order"] = _collection_order(
                collection["order"],
                collection["items"],
                operation.before,
            )
        # Rejecting an artifact-producing round deletes its versions.  A
        # later commit may already reference one of them; leaving that
        # reference behind invalidates the rollback and locks the Review
        # forever (issue #8592).  Prune soft references and report the
        # structural bindings the user has to resolve first.
        removed_versions = _removed_artifact_version_ids(
            current_data,
            candidate,
        )
        if removed_versions:
            damage = _prune_artifact_references(
                candidate,
                removed_versions,
            )
            _assert_rollback_references_survive(
                candidate,
                removed_versions,
                damage,
            )
        return list(diff_json(current_data, candidate))

    def _completed_compensation_snapshot(
        self,
        *,
        runtime_root: Path,
        journal: ReviewDecisionJournal,
    ) -> ProjectSnapshot | None:
        transaction_id = journal.compensation_transaction_id
        round_id = journal.compensation_round_id
        if (
            transaction_id is None or round_id is None
        ):  # pragma: no cover - invariant
            raise ReviewDecisionConflict(
                "compensating decision has no Runtime identity",
            )
        transaction_root = runtime_root / "transactions" / transaction_id
        commit_journal = AtomicJsonRecordStore(
            transaction_root / "journal.json",
            ProjectCommitJournal,
        ).read_or_none()
        if commit_journal is None:
            return None
        if (
            commit_journal.transaction_id != transaction_id
            or commit_journal.project_id != journal.project_id
            or commit_journal.round_id != round_id
        ):
            raise ReviewDecisionConflict(
                "compensating Project transaction identity is inconsistent",
            )
        if commit_journal.state is not CommitJournalState.RUNTIME_FINALIZED:
            if commit_journal.state is CommitJournalState.ABORTED:
                raise ReviewDecisionConflict(
                    "compensating Project transaction was aborted",
                )
            raise ReviewDecisionConflict(
                "compensating Project transaction requires Runtime recovery",
            )
        if commit_journal.final_etag is None:
            raise ReviewDecisionConflict(
                "finalized compensating transaction has no final ETag",
            )
        final_project = AtomicJsonRecordStore(
            transaction_root / "final.json",
            Project,
        ).read_or_none()
        if final_project is None:
            current = self.store.read(journal.project_id)
            if current.etag != commit_journal.final_etag:
                raise ReviewDecisionConflict(
                    "compensating transaction has no verifiable final snapshot",
                )
            return current
        final_etag = project_etag(final_project)
        if (
            final_project.project_id != journal.project_id
            or final_etag != commit_journal.final_etag
        ):
            raise ReviewDecisionConflict(
                "compensating transaction final snapshot is inconsistent",
            )
        return ProjectSnapshot(
            project=final_project,
            etag=final_etag,
            generation=final_project.generation,
        )

    def _current_at_or_after(
        self,
        project_id: str,
        applied: ProjectSnapshot,
    ) -> ProjectSnapshot:
        current = self.store.read(project_id)
        if current.generation < applied.generation or (
            current.generation == applied.generation
            and current.etag != applied.etag
        ):
            raise ReviewDecisionConflict(
                "Project authority conflicts with the compensating decision",
            )
        return current

    @staticmethod
    def _build_final_review(
        *,
        current: ReviewRecord,
        journal: ReviewDecisionJournal,
        head: ProjectSnapshot,
    ) -> ReviewRecord:
        before = journal.review_before
        if (
            current.review_id != before.review_id
            or current.round_id != before.round_id
            or current.request_id != before.request_id
            or current.request_message_seq != before.request_message_seq
        ):
            raise ReviewDecisionConflict(
                "Review identity changed after decision prepare",
            )
        requested = {item.operation_id: item for item in journal.decisions}
        before_operations = {
            operation.operation_id: operation
            for operation in before.operations
        }
        current_operations = {
            operation.operation_id: operation
            for operation in current.operations
        }
        if set(before_operations) != set(current_operations):
            raise ReviewDecisionConflict(
                "Review operation set changed after decision prepare",
            )

        updated_operations = []
        for operation in current.operations:
            original = before_operations[operation.operation_id]
            for field_name in (
                "kind",
                "json_pointer",
                "file_id",
                "target_ref",
                "before_hash",
                "after_hash",
            ):
                if getattr(operation, field_name) != getattr(
                    original,
                    field_name,
                ):
                    raise ReviewDecisionConflict(
                        f"Review operation changed after decision prepare: "
                        f"{operation.operation_id}",
                    )
            item = requested.get(operation.operation_id)
            if item is None:
                updated_operations.append(operation)
                continue
            desired = (
                ReviewOperationDecision.ACCEPTED
                if item.decision == "ACCEPT"
                else ReviewOperationDecision.REJECTED
            )
            if operation.decision not in {
                ReviewOperationDecision.PENDING,
                desired,
                ReviewOperationDecision.SUPERSEDED_BY_USER_EDIT,
            }:
                raise ReviewDecisionConflict(
                    f"Review operation was resolved concurrently: "
                    f"{operation.operation_id}",
                )
            if (
                operation.decision
                is ReviewOperationDecision.SUPERSEDED_BY_USER_EDIT
            ):
                updated_operations.append(operation)
                continue
            updated_operations.append(
                operation.model_copy(update={"decision": desired}),
            )

        pending = any(
            operation.decision is ReviewOperationDecision.PENDING
            for operation in updated_operations
        )
        updated = current.model_copy(
            update={
                "candidate_generation": head.generation,
                "candidate_etag": head.etag,
                "decision_token": secrets.token_urlsafe(24),
                "status": (
                    ReviewStatus.PENDING if pending else ReviewStatus.RESOLVED
                ),
                "operations": updated_operations,
                "updated_at": datetime.now(UTC),
            },
        )
        return ReviewRecord.model_validate(updated.model_dump(mode="python"))

    @staticmethod
    def _assert_review_can_finalize(
        *,
        current: ReviewRecord,
        final: ReviewRecord,
        decisions: list[ReviewDecisionItem],
    ) -> None:
        if (
            current.review_id != final.review_id
            or current.round_id != final.round_id
            or current.request_id != final.request_id
            or current.request_message_seq != final.request_message_seq
            or current.candidate_generation > final.candidate_generation
        ):
            raise ReviewDecisionConflict(
                "Review changed after the decision result was journaled",
            )
        requested = {item.operation_id: item for item in decisions}
        current_by_id = {
            operation.operation_id: operation
            for operation in current.operations
        }
        final_by_id = {
            operation.operation_id: operation for operation in final.operations
        }
        if set(current_by_id) != set(final_by_id):
            raise ReviewDecisionConflict(
                "Review operation set changed after the decision result was journaled",
            )
        for operation_id, current_operation in current_by_id.items():
            final_operation = final_by_id[operation_id]
            if (
                current_operation.model_copy(
                    update={"decision": final_operation.decision},
                )
                != final_operation
            ):
                raise ReviewDecisionConflict(
                    f"Review operation changed after decision result: {operation_id}",
                )
            item = requested.get(operation_id)
            if (
                item is None
                and current_operation.decision != final_operation.decision
            ):
                raise ReviewDecisionConflict(
                    f"Unrequested Review operation changed: {operation_id}",
                )
            if item is not None and current_operation.decision not in {
                ReviewOperationDecision.PENDING,
                final_operation.decision,
            }:
                raise ReviewDecisionConflict(
                    f"Review operation was resolved concurrently: {operation_id}",
                )

    @staticmethod
    def _persist_project_applied(
        store: AtomicJsonRecordStore[ReviewDecisionJournal],
        journal: ReviewDecisionJournal,
    ) -> None:
        store.write(journal)

    @staticmethod
    def _write_review(
        store: AtomicJsonRecordStore[ReviewRecord],
        review: ReviewRecord,
    ) -> None:
        store.write(review)

    @staticmethod
    def _append_decision_event_once(
        *,
        runtime_root: Path,
        review_id: str,
        event: ReviewDecisionEvent,
    ) -> None:
        store = DurableJsonlStore(
            runtime_root / "reviews" / review_id / "decisions.jsonl",
            ReviewDecisionEvent,
        )
        for existing in store.read_records():
            if existing.decision_id != event.decision_id:
                continue
            if existing != event:
                raise ReviewDecisionConflict(
                    "decision event conflicts with its durable journal",
                )
            return
        store.append(event)

    @staticmethod
    def _decision_journal_store(
        *,
        runtime_root: Path,
        review_id: str,
        decision_id: str,
    ) -> AtomicJsonRecordStore[ReviewDecisionJournal]:
        decision_key = hashed_runtime_segment("decision", decision_id)
        return AtomicJsonRecordStore(
            runtime_root
            / "reviews"
            / review_id
            / "decision-transactions"
            / decision_key
            / "journal.json",
            ReviewDecisionJournal,
        )

    def _review_store(
        self,
        project_id: str,
        review_id: str,
    ) -> AtomicJsonRecordStore[ReviewRecord]:
        try:
            review_id = require_safe_runtime_segment(
                review_id,
                label="Review id",
            )
        except RuntimeFileValidationError as exc:
            raise ReviewDecisionError(str(exc)) from exc
        return AtomicJsonRecordStore(
            self.store.project_root(project_id)
            / "runtime"
            / "reviews"
            / review_id
            / "review.json",
            ReviewRecord,
        )

    def _update_state(
        self,
        project_id: str,
        snapshot: ProjectSnapshot,
        *,
        resolved: bool,
        resolved_round_id: str | None = None,
    ) -> None:
        runtime_root = self.store.project_root(project_id) / "runtime"
        state_store = AtomicJsonRecordStore(
            runtime_root / "state.json",
            RuntimeProjectState,
        )
        state = state_store.read()
        # Multiple reviews may be pending at once (media/runtime tasks plus
        # AgentDock interventions).  Resolving one must neither drop the
        # pointer
        # to another still-pending review nor advance the accepted baseline
        # past
        # changes the user has not yet reviewed.
        other_pending = self._other_pending_round_id(
            project_id,
            exclude_round_id=resolved_round_id,
        )
        if not resolved:
            next_active_round_id = state.active_round_id
        elif state.active_round_id in {None, resolved_round_id}:
            next_active_round_id = other_pending
        else:
            next_active_round_id = state.active_round_id
        advance_baseline = resolved and other_pending is None
        state_store.write(
            state.model_copy(
                update={
                    "active_round_id": next_active_round_id,
                    "last_project_generation": snapshot.generation,
                    "last_project_etag": snapshot.etag,
                    "accepted_generation": (
                        snapshot.generation
                        if advance_baseline
                        else state.accepted_generation
                    ),
                    "accepted_etag": (
                        snapshot.etag
                        if advance_baseline
                        else state.accepted_etag
                    ),
                    "updated_at": datetime.now(UTC),
                },
            ),
        )

    def _other_pending_round_id(
        self,
        project_id: str,
        *,
        exclude_round_id: str | None,
    ) -> str | None:
        """Return the round id of another still-pending review, if any.

        Used to keep ``active_round_id`` pointed at a live review after a
        sibling review resolves.  The most recently updated pending review is
        preferred so the frontend surfaces the freshest work first.
        """

        reviews_root = (
            self.store.project_root(project_id) / "runtime" / "reviews"
        )
        if not reviews_root.is_dir():
            return None
        candidates: list[ReviewRecord] = []
        for child in reviews_root.iterdir():
            if is_link_path(child) or not child.is_dir():
                continue
            review = AtomicJsonRecordStore(
                child / "review.json",
                ReviewRecord,
            ).read_or_none()
            if (
                review is not None
                and review.status is ReviewStatus.PENDING
                and review.round_id != exclude_round_id
            ):
                candidates.append(review)
        if not candidates:
            return None
        return max(candidates, key=lambda item: item.updated_at).round_id


__all__ = [
    "CreatorReviewRecoveryReport",
    "ProjectReviewRecoveryReport",
    "ProjectReviewService",
    "ReviewDecisionConflict",
    "ReviewDecisionError",
    "ReviewDecisionEvent",
    "ReviewDecisionItem",
    "ReviewDecisionRecoveryAction",
    "ReviewDecisionRecoveryOutcome",
    "ReviewRejectionAction",
    "ReviewRejectionFeedback",
    "ReviewRejectionTarget",
    "ReviewNotFound",
    "render_rejection_feedback_message",
]
