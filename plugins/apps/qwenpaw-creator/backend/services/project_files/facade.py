# -*- coding: utf-8 -*-
"""Async application facade for the synchronous filesystem primitives."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import threading
import time
from typing import Any, Iterator, Mapping

from services.runtime_files.atomic_store import atomic_replace_path
from services.runtime_files.field_blocks import FieldBlockStore
from services.runtime_files import (
    MessageChannel,
    MessageClassification,
    RuntimeGoalNotFound,
    RuntimeSessionNotFound,
)
from services.runtime_files.session_store import ProjectRuntimeSessionStore

from .commit import ProjectCommitBoundary, ProjectCommitResult
from .jq_transform import JqProjectTransformer
from .poller import ProjectPoller, ProjectSnapshotCacheEntry
from .recovery import (
    CreatorRecoveryReport,
    ProjectCommitRecoveryCoordinator,
    ProjectRecoveryReport,
)
from .review import (
    CreatorReviewRecoveryReport,
    ProjectReviewService,
    ReviewDecisionItem,
    ReviewDecisionJournalState,
    ReviewRejectionAction,
    ReviewRejectionFeedback,
    render_rejection_feedback_message,
)
from .store import ProjectSnapshot, ProjectStore
from utils.logger import setup_logger

logger = setup_logger("facade")

# Export zips are per-request scratch; anything this old is an orphan from a
# crashed download.
_EXPORT_GC_AGE_SECONDS = 24 * 3600.0


def _log_safe(value: object) -> str:
    """Neutralise CR/LF so user-provided values cannot forge log lines."""
    return str(value).replace("\r", "\\r").replace("\n", "\\n")


def _remove_tree(entry: Path) -> bool:
    """Delete one directory tree, reporting whether it actually went away."""

    failures: list[BaseException] = []

    def _record(_func, _path, exc_info) -> None:
        failures.append(exc_info[1])

    # onexc requires 3.12+; runtime still supports 3.11.
    # pylint: disable-next=deprecated-argument
    shutil.rmtree(entry, onerror=_record)
    if failures:
        logger.warning(
            "startup GC could not fully remove %s: %s",
            entry,
            failures[-1],
        )
        return False
    return True


def _remove_file(entry: Path) -> bool:
    try:
        entry.unlink(missing_ok=True)
        return True
    except OSError as error:
        logger.warning("startup GC could not remove %s: %s", entry, error)
        return False


def _startup_disk_gc(root: Path) -> None:
    """Remove crash leftovers that no runtime path ever cleans up.

    Deletion tombstones (``.deleted-*``) and orphaned staging trees
    (``.staging/*``) can hold gigabytes after a kill -9; export zips are
    per-request scratch.  Single-process deployment means nothing can be
    using them at startup.
    """

    started = time.monotonic()
    logger.info("startup GC: scanning %s for crash leftovers", root)
    for entry in list(root.glob(".deleted-*")):
        if _remove_tree(entry):
            logger.info("startup GC removed deletion tombstone: %s", entry)
    staging_root = root / ".staging"
    if staging_root.is_dir():
        for entry in list(staging_root.iterdir()):
            removed = (
                _remove_tree(entry) if entry.is_dir() else _remove_file(entry)
            )
            if removed:
                logger.info("startup GC removed staging orphan: %s", entry)
    exports_root = root / "exports"
    if exports_root.is_dir():
        cutoff = time.time() - _EXPORT_GC_AGE_SECONDS
        for entry in list(exports_root.glob("*.zip")):
            try:
                stale = entry.stat().st_mtime < cutoff
            except OSError:
                continue
            if stale and _remove_file(entry):
                logger.info("startup GC removed stale export: %s", entry)
    _sweep_legacy_lock_artifacts(root)
    logger.info(
        "startup GC complete: %.1fs elapsed",
        time.monotonic() - started,
    )


def _legacy_lock_scopes(root: Path) -> list[tuple[Path, bool]]:
    """Directories the flock implementation used, as ``(path, recursive)``.

    Project asset trees are deliberately excluded: a user may legitimately
    upload files named ``poetry.lock`` or ``Cargo.lock`` as Project assets,
    and a startup sweep must never delete them.
    """

    scopes: list[tuple[Path, bool]] = [
        (root, False),
        (root / "config", False),
        (root / ".locks", True),
    ]
    try:
        children = list(root.iterdir())
    except OSError:
        children = []
    for child in children:
        if child.is_dir() and not child.name.startswith("."):
            # Only the locks subdirectory ever held flock-era coordination
            # files.  Recursing the whole runtime tree walked tens of
            # thousands of small journal/snapshot files per Project on network
            # storage, which stalled boot recovery for minutes before it even
            # started; a stray legacy lock outside locks/ is harmless dead
            # weight the new lock implementation never reads.
            scopes.append((child / "runtime" / "locks", True))
    return scopes


def _sweep_legacy_lock_artifacts(root: Path) -> None:
    """Delete flock-era coordination files.

    The in-process lock implementation never reads or writes lock files, so
    every leftover under the old lock directories is dead weight.
    """

    removed = 0
    for scope, recursive in _legacy_lock_scopes(root):
        if not scope.is_dir():
            continue
        walk = scope.rglob if recursive else scope.glob
        for pattern in ("*.lock", "*.lock.gate"):
            for entry in list(walk(pattern)):
                if (entry.is_file() or entry.is_symlink()) and _remove_file(
                    entry,
                ):
                    removed += 1
        for entry in list(walk("*.lock.readers")):
            if entry.is_dir() and _remove_tree(entry):
                removed += 1
    for locks_dir in (root / ".locks", *root.glob("*/runtime/locks")):
        try:
            if locks_dir.is_dir() and not any(locks_dir.iterdir()):
                locks_dir.rmdir()
        except OSError:
            pass
    if removed:
        logger.info(
            "startup GC removed %d legacy lock artifact(s)",
            removed,
        )


def _warn_on_second_backend(root: Path) -> bool:
    """Advisory (zero-lock) detection of a second backend on this data root.

    Two processes running Agents against one data root is unsupported: it
    double-spends reviews and renders.  A pid marker is only a hint — stale
    after a crash if the pid was reused — so this warns loudly instead of
    blocking.  Returns whether a live peer was observed, which the caller
    uses to hold back destructive startup cleanup.
    """

    marker = root / "runtime-owner.json"
    try:
        previous = json.loads(marker.read_text(encoding="utf-8"))
        pid = int(previous.get("pid") or 0)
    except (OSError, ValueError, TypeError):
        pid = 0
    peer_alive = False
    if pid and pid != os.getpid():
        try:
            os.kill(pid, 0)
        except (OSError, SystemError):
            pass
        else:
            peer_alive = True
            logger.error(
                "another QwenPaw Creator backend (pid=%d) appears to be "
                "using data root %s; running two backends against one data "
                "root is unsupported and can double-spend generation and "
                "review calls",
                pid,
                root,
            )
    try:
        payload = json.dumps(
            {"pid": os.getpid(), "startedAtEpoch": time.time()},
        )
        temporary = marker.with_name(f".{marker.name}.{os.getpid()}.tmp")
        temporary.write_text(payload, encoding="utf-8")
        atomic_replace_path(temporary, marker)
    except OSError:
        logger.warning("failed to write runtime owner marker", exc_info=True)
    return peer_alive


@dataclass(slots=True)
class CreatorFileServices:
    root: Path
    projects: ProjectStore
    commits: ProjectCommitBoundary
    poller: ProjectPoller
    reviews: ProjectReviewService
    sessions: ProjectRuntimeSessionStore
    jq: JqProjectTransformer
    recovery: ProjectCommitRecoveryCoordinator
    startup_recovery: CreatorRecoveryReport
    startup_review_recovery: CreatorReviewRecoveryReport

    @classmethod
    def create(cls, root: Path) -> CreatorFileServices:
        projects = ProjectStore(root)
        if _warn_on_second_backend(projects.root):
            # A live peer may own the very artifacts this sweep deletes: an
            # in-flight staging tree, a streaming export, or (for an older
            # build) lock files it is still using.  Leave the data root alone
            # and let the warning drive the fix.
            logger.warning(
                "skipping startup disk cleanup while another backend "
                "appears to share this data root",
            )
        else:
            _startup_disk_gc(projects.root)
        recovery = ProjectCommitRecoveryCoordinator(projects)
        startup_recovery = recovery.recover_all()
        reviews = ProjectReviewService(projects)
        # Review decisions may depend on a compensating Project transaction.
        # Project journals therefore converge first, followed by Review facts.
        startup_review_recovery = reviews.recover_all()
        services = cls(
            root=root,
            projects=projects,
            commits=ProjectCommitBoundary(projects),
            poller=ProjectPoller(projects),
            reviews=reviews,
            sessions=ProjectRuntimeSessionStore(root),
            jq=JqProjectTransformer(),
            recovery=recovery,
            startup_recovery=startup_recovery,
            startup_review_recovery=startup_review_recovery,
        )
        # Review follow-up replay moved off the boot path: it scanned every
        # FINALIZED decision journal of every Project (~minutes) although the
        # messages only matter once someone opens the Project.  The session
        # route now replays a single Project on first visit instead.
        return services

    def recover_project(
        self,
        project_id: str,
        *,
        _lifecycle_lock_held: bool = False,
    ) -> ProjectRecoveryReport:
        return self.recovery.recover_project(
            project_id,
            _lifecycle_lock_held=_lifecycle_lock_held,
        )

    def recover_all(self) -> CreatorRecoveryReport:
        return self.recovery.recover_all()

    def ensure_project_recovered(self, project_id: str) -> None:
        """Converge one deferred Project on first open (progressive recovery).

        Boot skips Projects no earlier boot ever scanned so readiness no
        longer scales with Project count; the first open pays that Project's
        one-time convergence (commit journal, reviews, terminal-run align)
        synchronously so the response always sees converged state.
        """

        if project_id not in self.recovery.unrecovered_projects():
            return
        self.recover_project(project_id)
        self.reviews.recover_one(project_id)
        from services.runtime_files.reconciliation import (
            reconcile_terminal_task_runs,
        )

        reconcile_terminal_task_runs(self.root, [project_id])
        self.recovery.mark_recovered(project_id)

    def blocks(self, project_id: str) -> FieldBlockStore:
        return FieldBlockStore(
            self.projects.project_root(project_id)
            / "runtime"
            / "locks"
            / "fields",
        )

    async def snapshot(
        self,
        project_id: str,
        *,
        force: bool = False,
    ) -> ProjectSnapshotCacheEntry:
        return await asyncio.to_thread(
            self.poller.poll_once,
            project_id,
            force=force,
        )

    async def commit_candidate(
        self,
        *,
        base: ProjectSnapshot,
        candidate: Mapping[str, Any],
        **metadata: Any,
    ) -> ProjectCommitResult:
        result = await asyncio.to_thread(
            self.commits.commit,
            base=base,
            candidate=candidate,
            **metadata,
        )
        await asyncio.to_thread(self.poller.note_commit, result.snapshot)
        return result

    async def apply_jq(
        self,
        *,
        project_id: str,
        program: str,
        string_args: Mapping[str, str] | None = None,
        json_args: Mapping[str, Any] | None = None,
        **metadata: Any,
    ) -> ProjectCommitResult:
        # No Project lock is held during jq/model execution.  The later commit
        # merges touched values against the then-current authority.
        base = await asyncio.to_thread(self.projects.read, project_id)
        candidate = await asyncio.to_thread(
            self.jq.transform,
            base.project.model_dump(mode="json"),
            program,
            string_args=string_args,
            json_args=json_args,
        )
        return await self.commit_candidate(
            base=base,
            candidate=candidate,
            **metadata,
        )

    async def active_review(self, project_id: str):
        return await asyncio.to_thread(self.reviews.active, project_id)

    async def active_reviews(
        self,
        project_id: str,
        *,
        _lifecycle_lock_held: bool = False,
    ) -> list:
        return await asyncio.to_thread(
            self.reviews.all_pending,
            project_id,
            _lifecycle_lock_held=_lifecycle_lock_held,
        )

    async def decide_review(
        self,
        *,
        project_id: str,
        review_id: str,
        decision_token: str,
        decisions: list[ReviewDecisionItem],
        rejection_feedback: ReviewRejectionFeedback | None = None,
        decision_id: str | None = None,
        _lifecycle_lock_held: bool = False,
    ):
        result = await asyncio.to_thread(
            self.reviews.decide,
            project_id=project_id,
            review_id=review_id,
            decision_token=decision_token,
            decisions=decisions,
            rejection_feedback=rejection_feedback,
            decision_id=decision_id,
            _lifecycle_lock_held=_lifecycle_lock_held,
        )
        current = await asyncio.to_thread(self.projects.read, project_id)
        await asyncio.to_thread(self.poller.note_commit, current)
        return result

    async def publish_review_followup(
        self,
        *,
        project_id: str,
        review_id: str,
        decision_id: str,
    ) -> ReviewRejectionAction | None:
        """Append one idempotent Runtime continuation for a Review decision."""

        auto_continued = await self._auto_continue_storyboard_videos(
            project_id=project_id,
            review_id=review_id,
            decision_id=decision_id,
        )
        return await asyncio.to_thread(
            self._publish_review_followup,
            project_id=project_id,
            review_id=review_id,
            decision_id=decision_id,
            auto_continued=auto_continued,
        )

    async def _auto_continue_storyboard_videos(
        self,
        *,
        project_id: str,
        review_id: str,
        decision_id: str,
    ) -> list[str]:
        """Start video generation for approved storyboards, when safe.

        The Runtime never auto-resumed a paused specialist: after approval
        the mainline had to re-delegate, and models routinely skipped that
        step while claiming the video was already running. Only fires when
        execution authorization is allow_all — otherwise dispatching here
        would bypass the cost-approval gate — and only for approved
        storyboard artifacts whose element has no main output yet. Failures
        never block the follow-up message; the mainline instruction remains
        the fallback.
        """

        from models.config import (
            EXECUTION_AUTHORIZATION_ALLOW_ALL,
            get_execution_authorization_mode,
        )

        if (
            get_execution_authorization_mode()
            != EXECUTION_AUTHORIZATION_ALLOW_ALL
        ):
            return []
        try:
            journal = await asyncio.to_thread(
                self.reviews.get_decision_journal,
                project_id,
                review_id,
                decision_id,
            )
        except Exception:
            return []
        if (
            journal.state is not ReviewDecisionJournalState.FINALIZED
            or journal.rejection_feedback is not None
            or not all(item.decision == "ACCEPT" for item in journal.decisions)
        ):
            return []
        targets = self._accepted_artifact_targets(journal)
        if not targets:
            return []
        snapshot = await asyncio.to_thread(self.projects.read, project_id)
        project = snapshot.project
        continued: list[str] = []
        from services.media_files.r2v_execution import (
            execute_file_r2v_command,
        )
        from services.file_agent_runtime import (
            manual_regeneration_hold as hold,
        )

        for item in targets:
            target_ref = str(item.get("target_ref") or "")
            version_id = str(item.get("artifact_version_id") or "")
            if not target_ref.startswith("element:"):
                continue
            artifact = project.assets.artifact_versions_by_id.get(version_id)
            if artifact is None or artifact.kind != "r2v_storyboard_image":
                continue
            element_id = target_ref.removeprefix("element:")
            element = None
            for timeline in project.timelines.items.values():
                element = timeline.elements_by_id.get(element_id)
                if element is not None:
                    break
            if element is None or "main" in element.outputs:
                continue
            digest = sha256(
                f"{project_id}\0{review_id}\0{decision_id}\0"
                f"{target_ref}".encode("utf-8"),
            ).hexdigest()
            try:
                with hold.automatic_node(
                    self.root,
                    project_id,
                    f"video:{element_id}",
                ):
                    await asyncio.to_thread(
                        hold.check_automatic,
                        self.root,
                        project_id,
                    )
                    await execute_file_r2v_command(
                        self,
                        project_id=project_id,
                        target_ref=target_ref,
                        arguments={},
                        idempotency_key=f"review-auto-continue-{digest}",
                    )
            except hold.ManualHoldConflict:
                continue
            except Exception:
                logger.exception(
                    "auto-continue video failed for %s in Project %s",
                    _log_safe(target_ref),
                    _log_safe(project_id),
                )
                continue
            continued.append(target_ref)
        return continued

    async def publish_review_rejection_feedback(
        self,
        *,
        project_id: str,
        review_id: str,
        decision_id: str,
    ) -> ReviewRejectionAction | None:
        """Backward-compatible alias for Review follow-up publication."""

        return await self.publish_review_followup(
            project_id=project_id,
            review_id=review_id,
            decision_id=decision_id,
        )

    def recover_review_followup_messages(
        self,
        project_id: str | None = None,
    ) -> None:
        """Replay the review follow-up outbox after a failure or crash.

        A failure can happen after the Review journal is finalized but
        before its Session message is appended (crash, or a follow-up
        publication error that the decision route degrades to a deferred
        follow-up). Every FINALIZED journal that was expected to publish a
        follow-up is replayable, not just rejection feedback: the
        deterministic client message ID makes replay safe even when the
        first append actually succeeded.

        A journal finalized while another Review was still pending carries
        ``followup_expected=False``: that decision deliberately published no
        ACCEPT resume, and replaying it after the last pending Review clears
        would queue a second, non-idempotent resume for the same round. The
        publication entry applies that recorded decision, so replay never
        has to re-derive it from the live pending set.
        """

        project_ids = (
            [project_id]
            if project_id is not None
            else self.projects.discover_project_ids()
        )
        for scoped_project_id in project_ids:
            try:
                journals = self.reviews.finalized_followup_journals(
                    scoped_project_id,
                )
            except Exception:
                logger.exception(
                    "failed to discover review followups for Project %s",
                    scoped_project_id,
                )
                continue
            for journal in journals:
                try:
                    self._publish_review_followup(
                        project_id=scoped_project_id,
                        review_id=journal.review_id,
                        decision_id=journal.decision_id,
                        # Reuse the outbox already read for this pass so a
                        # project with many legacy journals does not re-scan
                        # every journal once per replayed decision.
                        journals=journals,
                    )
                except Exception:
                    logger.exception(
                        "failed to recover review followup %s "
                        "for Project %s",
                        journal.decision_id,
                        scoped_project_id,
                    )

    def _followup_conversation_id(
        self,
        project_id: str,
        session: Any,
        journal: Any,
    ) -> str | None:
        """Locate the Conversation a review follow-up message belongs to.

        Prefers the Conversation of the originating request, then the
        active Goal's Conversation, then the default Conversation.
        """

        messages = self.sessions.list_messages(
            project_id,
            session.session_id,
            after_seq=0,
            limit=None,
        )
        originating = next(
            (
                item
                for item in messages
                if item.message_seq
                == journal.review_before.request_message_seq
            ),
            None,
        )
        if originating is not None:
            return originating.conversation_id
        if session.active_goal_id is not None:
            try:
                goal = self.sessions.get_goal(
                    project_id,
                    session.active_goal_id,
                )
                return goal.conversation_id
            except RuntimeGoalNotFound:
                pass
        conversations = self.sessions.list_conversations(
            project_id,
            session.session_id,
        )
        default = next(
            (item for item in conversations if item.is_default),
            conversations[0] if conversations else None,
        )
        return default.conversation_id if default is not None else None

    # pylint: disable-next=too-many-return-statements
    def _followup_message_text(
        self,
        project_id: str,
        journal: Any,
        *,
        auto_continued: list[str] | None = None,
        journals: list[Any] | None = None,
    ) -> str | None:
        """Render the follow-up text, or ``None`` when none is warranted."""

        if journal.state is not ReviewDecisionJournalState.FINALIZED:
            return None
        if journal.rejection_feedback is not None:
            return render_rejection_feedback_message(journal)
        accepted_targets = self._accepted_artifact_targets(journal)
        if not all(
            item.decision == "ACCEPT" for item in journal.decisions
        ) or (
            not accepted_targets
            and journal.review_before.interrupted_run_id is not None
        ):
            # Interrupted text changes already have a mainline-resume
            # message queued behind the review; do not duplicate it.
            return None
        # Only the decision recorded as owning the round's follow-up may
        # publish. Re-deriving this from the live pending set would make a
        # retried or replayed earlier decision eligible again once the
        # round cleared, queueing a duplicate resume under a distinct
        # decision id.
        if not self._followup_expected(project_id, journal, journals=journals):
            return None
        # A batch can expose several media Reviews at once. Queue exactly
        # one continuation, after the last pending Review resolves, so a
        # multi-image approval does not fan out into duplicate Agent runs.
        if self.reviews.active(project_id) is not None:
            return None
        if not accepted_targets:
            return (
                "【系统自动消息 · 审阅已通过】\n"
                "用户已保留本轮创作修改。请回顾原始请求和最近的反馈，"
                "从因审阅而暂停的下一步继续，不要重复改写已保留内容。"
                "如果原始请求已经完成，请简短确认；如果还需要生成媒体，"
                "请继续提交生成请求并遵守现有的生成授权与产物审阅要求，"
                "不要把保留创作修改当作付费生成的授权。"
            )
        return self._render_review_approval_message(
            accepted_targets,
            auto_continued=auto_continued or [],
        )

    def _followup_expected(
        self,
        project_id: str,
        journal: Any,
        *,
        journals: list[Any] | None = None,
    ) -> bool:
        """Whether this finalized decision owns the round's follow-up.

        The pending-Review gate that governs an ACCEPT resume is only
        knowable at finalize time, so it is persisted on the journal.
        Normal publication, idempotent retries and crash recovery all run
        through this check instead of re-reading the live pending set.
        """

        if journal.rejection_feedback is not None:
            return True
        if journal.followup_expected is not None:
            return bool(journal.followup_expected)
        return self._legacy_followup_expected(
            project_id,
            journal,
            journals=journals,
        )

    def _legacy_followup_expected(
        self,
        project_id: str,
        journal: Any,
        *,
        journals: list[Any] | None = None,
    ) -> bool:
        """Infer the recorded gate for a journal written before the field.

        Such a journal carries no decision of its own, so read the durable
        outbox: the resume belongs to the decision finalized last in the
        same Review round, and every earlier ACCEPT journal there
        deliberately published none.
        """

        try:
            if journals is None:
                journals = self.reviews.finalized_followup_journals(
                    project_id,
                )
        except Exception:
            logger.exception(
                "failed to read review followup journals for Project %s",
                _log_safe(project_id),
            )
            return False
        round_id = journal.review_before.round_id
        same_round = [
            item
            for item in journals
            if item.review_before.round_id == round_id
        ]
        if not same_round:
            return False
        owner = max(
            same_round,
            key=lambda item: (
                item.updated_at,
                item.review_id,
                item.decision_id,
            ),
        )
        return owner.decision_id == journal.decision_id

    def _publish_review_followup(
        self,
        *,
        project_id: str,
        review_id: str,
        decision_id: str,
        auto_continued: list[str] | None = None,
        journals: list[Any] | None = None,
    ) -> ReviewRejectionAction | None:
        """Synchronous implementation shared by HTTP and startup recovery."""

        journal = self.reviews.get_decision_journal(
            project_id,
            review_id,
            decision_id,
        )
        feedback = journal.rejection_feedback
        text = self._followup_message_text(
            project_id,
            journal,
            auto_continued=auto_continued,
            journals=journals,
        )
        if text is None:
            return None
        try:
            session = self.sessions.get_project_session_snapshot(project_id)
        except RuntimeSessionNotFound:
            # Unit-created/legacy Projects may have Reviews but no Runtime
            # Session. The feedback remains durable in the decision journal.
            return feedback.action if feedback is not None else None

        conversation_id = self._followup_conversation_id(
            project_id,
            session,
            journal,
        )
        if conversation_id is None:
            return feedback.action if feedback is not None else None

        digest = sha256(
            f"{project_id}\0{review_id}\0{decision_id}".encode("utf-8"),
        ).hexdigest()
        client_message_id = (
            f"review-feedback-{digest}"
            if feedback is not None
            else f"review-approval-resume-{digest}"
        )
        metadata = {
            "reviewId": review_id,
            "decisionId": decision_id,
            "targets": (
                [
                    item.model_dump(mode="json")
                    for item in journal.rejection_targets
                ]
                if feedback is not None
                else self._accepted_artifact_targets(journal)
            ),
        }
        if feedback is not None:
            serialized_feedback = feedback.model_dump(
                mode="json",
                by_alias=True,
            )
            # Adding the unified field must not change the retry payload of
            # legacy decisions. Session admission compares the entire payload
            # for a stable client_message_id during crash recovery.
            if serialized_feedback.get("feedbackNote") is None:
                serialized_feedback.pop("feedbackNote", None)
            metadata["rejectionFeedback"] = serialized_feedback
        else:
            metadata["reviewResolution"] = "ACCEPTED"
        if feedback is None or (
            feedback.action is ReviewRejectionAction.UNDO_AND_REGENERATE
        ):
            # A regenerate decision is a new, target-scoped user mutation.
            # Admit it through the same durable boundary as AgentDock input so
            # an older in-memory run cannot keep working from the pre-reject
            # snapshot or regenerate without seeing the user's feedback.
            self.sessions.admit_user_request(
                project_id,
                session.session_id,
                conversation_id,
                request_id=client_message_id,
                client_message_id=client_message_id,
                content_parts=[{"type": "text", "text": text}],
                source=(
                    "review_rejection_feedback"
                    if feedback is not None
                    else "review_approval_resume"
                ),
                channel=MessageChannel.AGENTDOCK,
                classification=MessageClassification.REVIEW_REVISE,
                metadata=metadata,
            )
        else:
            # UNDO_ONLY is durable context, not executable work.
            self.sessions.append_message(
                project_id,
                session.session_id,
                conversation_id,
                role="system",
                content_parts=[{"type": "text", "text": text}],
                message_id=f"message-review-feedback-{digest}",
                client_message_id=client_message_id,
                source="review_rejection_feedback",
                channel=MessageChannel.RUNTIME,
                classification=MessageClassification.REVIEW_COMMENT,
                metadata=metadata,
            )
        return feedback.action if feedback is not None else None

    @staticmethod
    def _accepted_artifact_targets(journal) -> list[dict[str, str]]:
        accepted = {
            item.operation_id
            for item in journal.decisions
            if item.decision == "ACCEPT"
        }
        targets: dict[str, dict[str, str]] = {}
        for operation in journal.review_before.operations:
            if operation.operation_id not in accepted:
                continue
            if not (operation.json_pointer or "").startswith(
                "/assets/artifact_versions_by_id/",
            ):
                continue
            after = operation.after
            if not isinstance(after, Mapping):
                continue
            metadata = after.get("metadata")
            metadata = metadata if isinstance(metadata, Mapping) else {}
            version_id = str(after.get("version_id") or "").strip()
            target_ref = str(
                metadata.get("targetRef")
                or after.get("owner_ref")
                or operation.target_ref
                or "",
            ).strip()
            if not version_id or not target_ref:
                continue
            targets.setdefault(
                target_ref,
                {
                    "target_ref": target_ref,
                    "artifact_version_id": version_id,
                    "label": str(after.get("name") or target_ref).strip(),
                },
            )
        return list(targets.values())

    @staticmethod
    def _render_review_approval_message(
        targets: list[dict[str, str]],
        *,
        auto_continued: list[str] | None = None,
    ) -> str:
        lines = [
            "【系统自动消息 · 审阅已通过】",
            (
                "用户已通过以下产物。请从原任务的下一个未完成步骤自动继续；"
                "不要重新生成已通过产物，也不要要求用户输入 continue。"
            ),
            (
                "若通过的是分镜图，核对该 Element 的视频制作状态："
                "要求执行授权且视频尚未开始时，用 request_workgraph_execution "
                "请求该 Element 的 video 阶段；允许自动执行时由调度器继续。"
                "此前已返回阻塞的请求不会自行恢复，需要在条件满足后重新请求。"
                "不要用重新委派 Director 代替媒体调度，已在运行的任务不重复请求。"
            ),
            "已通过产物：",
        ]
        lines.extend(
            f"- {item['label']}（{item['target_ref']} · "
            f"{item['artifact_version_id']}）"
            for item in targets
        )
        if auto_continued:
            lines.append(
                "以下 Element 的视频已由 Runtime 自动开始生成，"
                "请勿重复请求这些 Element，继续其他未完成步骤即可：",
            )
            lines.extend(f"- {target}" for target in auto_continued)
        return "\n".join(lines)


_registry_lock = threading.RLock()
_registry: dict[Path, CreatorFileServices] = {}


def creator_file_services(root: Path) -> CreatorFileServices:
    resolved = root.expanduser().resolve()
    with _registry_lock:
        services = _registry.get(resolved)
        if services is None:
            services = CreatorFileServices.create(resolved)
            _registry[resolved] = services
        return services


@contextmanager
def preparing_file_services(root: Path) -> Iterator[None]:
    """Discard this root's registration if startup recovery is interrupted."""
    try:
        yield
    except BaseException:
        with _registry_lock:
            services = _registry.pop(root.expanduser().resolve(), None)
            if services is not None:
                services.poller.stop()
        raise


# The first create() runs startup recovery, which scans every Project and holds
# the registry lock for minutes on a large tree.  Requests that arrive in that
# window must be told to retry instead of queueing behind the same lock.
_runtime_preparing = False


def mark_runtime_preparing(preparing: bool) -> None:
    """Publish whether the boot-time recovery is still running."""

    global _runtime_preparing
    _runtime_preparing = preparing


def runtime_is_preparing() -> bool:
    return _runtime_preparing


# Set when the deferred boot-time recovery fails.  The plugin stays active so
# the readiness probe keeps answering 200; business routes read this to fail
# loudly instead of serving a half-converged runtime.
_recovery_error: BaseException | None = None


def mark_recovery_failed(exc: BaseException | None) -> None:
    """Publish whether deferred boot recovery failed; ``None`` clears it."""

    global _recovery_error
    _recovery_error = exc


def recovery_failure() -> BaseException | None:
    return _recovery_error


@contextmanager
def preparing_file_services(root: Path) -> Iterator[None]:
    """Discard this root's registration if startup recovery is interrupted."""
    try:
        yield
    except BaseException:
        with _registry_lock:
            services = _registry.pop(root.expanduser().resolve(), None)
            if services is not None:
                services.poller.stop()
        raise


def clear_creator_file_service_registry() -> None:
    """Test/process-shutdown hook; durable state remains on disk."""

    with _registry_lock:
        for services in _registry.values():
            services.poller.stop()
        _registry.clear()


__all__ = [
    "CreatorFileServices",
    "clear_creator_file_service_registry",
    "creator_file_services",
]
