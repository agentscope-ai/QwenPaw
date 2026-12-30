# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=too-many-boolean-expressions,too-many-branches
# pylint: disable=too-many-return-statements,too-many-statements
"""Idempotent startup recovery for Project commit journals.

Recovery never rewrites ``project.json``.  It may only complete Runtime facts
when the transaction snapshots, journal and current Project prove one unique
outcome.  Ambiguous or corrupt input is reported and left in place so the
poller's last-good Project snapshot remains untouched.
"""

from __future__ import annotations

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
import logging
from pathlib import Path
import secrets
import stat
import time
from typing import Any, TypeVar

from domain.enums import TransactionStatus
from .transaction_index import (
    INDEX_VERSION,
    TERMINAL_JOURNAL_STATES,
    TransactionJournalIndex,
    _index_store,
    _read_stored_index,
)
from services.runtime_files.atomic_store import (
    AtomicJsonRecordStore,
    RecordSnapshot,
)
from services.runtime_files.errors import (
    CorruptRecordError,
    RecordNotFoundError,
)
from services.runtime_files.locking import CrossProcessFileLock
from services.runtime_files.path_safety import is_link_stat, is_link_path
from services.runtime_files.models import (
    ChangeOrigin,
    ChangeRoundRecord,
    ProjectChange,
    ReviewOperation,
    ReviewOperationDecision,
    ReviewPolicy,
    ReviewRecord,
    ReviewStatus,
    RuntimeChangeSet,
    RuntimeProjectState,
    SyncStatus,
)

from .commit import (
    DIFF_SEMANTICS_MIGRATED,
    CommitJournalState,
    ProjectCommitError,
    ProjectCommitJournal,
    _candidate_hash,
    _review_operation_id,
    _runtime_change,
    _runtime_path_segment,
    _update_manual_edit_buffer,
    _validate_same_round,
    is_protected_pointer,
)
from .json_pointer import JsonChange, diff_json, pointers_overlap
from .models import CURRENT_PROJECT_SCHEMA_VERSION, Project
from .serialization import (
    load_project_document,
    project_document_etag,
)
from .store import ProjectSnapshot, ProjectStore

logger = logging.getLogger("qwenpaw.creator.project_files.recovery")

# Boot re-audits every terminal transaction by re-deriving business diffs and
# ETags over frozen snapshots: 455 entries cost 236 seconds on one imported
# Project, every single boot, for results no branch consumes.  The ledger
# records an audit's outcome against a fingerprint of the bytes it audited, so
# the next boot pays a stat per file instead of a deepcopy per megabyte.  Any
# byte that moves changes the fingerprint and forces a real audit again.
AUDIT_LEDGER_FILE_NAME = ".recovery-audit-ledger.json"
_AUDIT_LEDGER_ENV = "CREATOR_RECOVERY_AUDIT_LEDGER"
_DISABLED_VALUES = frozenset({"0", "false", "no", "off"})
_FINGERPRINT_FILES = (
    "journal.json",
    "base.json",
    "candidate.json",
    "final.json",
    "latest.json",
    "round.json",
    "changeset.json",
)


def audit_ledger_enabled() -> bool:
    """Whether boot may reuse a previous audit of unchanged frozen bytes."""

    raw = os.environ.get(_AUDIT_LEDGER_ENV, "").strip()
    return raw.casefold() not in _DISABLED_VALUES


_LIGHT_TERMINAL_ENV = "CREATOR_RECOVERY_LIGHT_TERMINAL"


def light_terminal_audit_enabled() -> bool:
    """Whether a terminal entry may be decided without reading its snapshots."""

    raw = os.environ.get(_LIGHT_TERMINAL_ENV, "").strip()
    return raw.casefold() not in _DISABLED_VALUES


def _audit_fingerprint(
    transaction_root: Path,
    runtime_root: Path | None = None,
    entry_stats: Mapping[str, os.stat_result] | None = None,
) -> dict[str, Any]:
    """Size and mtime of every file the audit's conclusion depends on.

    Stats only: reading the journal costs a cross-process lock per entry, and
    hashing 30 MB of snapshots would cost the seconds this ledger exists to
    save.  Corruption that preserves both size and mtime is beyond what any
    boot-time audit claims to catch.

    ``runtime_root`` extends the fingerprint past the transaction directory
    to the files the light-audit path reads but the transaction directory
    does not own: ``state.json``, the aggregate ChangeRound at
    ``change-rounds/{round_id}/round.json``, and the live ``project.json``
    whose ETag the audit cross-checks against the Runtime state. Missing
    those from the fingerprint cached an ALREADY_FINALIZED outcome even
    after a crash deleted the Runtime fact it was derived from -- or after
    project.json moved on its own -- and every later boot hit the cache
    instead of running the repair branch that would have republished them
    (review #243 r4548690109). Callers that still pass only
    ``transaction_root`` -- the fingerprint helper's old shape -- keep
    working byte-for-byte, they just do not see the new coverage.
    """

    files = {}
    for name in _FINGERPRINT_FILES:
        if entry_stats is not None:
            # One readdir already cached every child's stat; a missing name
            # here means the file truly does not exist, so skip the lstat.
            info = entry_stats.get(name)
            if info is None:
                files[name] = None
                continue
        else:
            try:
                info = (transaction_root / name).lstat()
            except OSError:
                files[name] = None
                continue
        files[name] = [info.st_size, info.st_mtime_ns]
    if runtime_root is not None:
        for label, path in _audit_runtime_dependencies(
            transaction_root,
            runtime_root,
        ).items():
            try:
                info = path.lstat()
            except OSError:
                files[label] = None
                continue
            files[label] = [info.st_size, info.st_mtime_ns]
    if "review" in files:
        # Older audit ledgers could classify a published pending review as
        # finalized solely because its snapshots were from another schema.
        return {"files": files, "review_audit_version": 2}
    return {"files": files}


def _normalize_fingerprint(value: Any) -> dict[str, Any] | None:
    """Accept both the legacy flat fingerprint and the nested current shape.

    Early ledgers stored the per-file map at the top level of ``fingerprint``
    (``{"base.json": [...], ..., "review_audit_version": 2}``); the current
    writer nests it under ``files``.  A bare ``!=`` between the two shapes can
    never match, so every legacy entry missed the cache and re-ran the full
    snapshot audit on every boot.  Wrapping the flat shape makes old entries
    hit again without touching the fingerprint semantics.
    """

    if not isinstance(value, dict):
        return None
    if "files" in value:
        files = value.get("files")
    else:
        files = {
            key: item
            for key, item in value.items()
            if key != "review_audit_version"
        }
    if not isinstance(files, dict):
        return None
    return {
        "files": files,
        "review_audit_version": value.get("review_audit_version"),
    }


def _fingerprints_match(stored: Any, current: Mapping[str, Any]) -> bool:
    left = _normalize_fingerprint(stored)
    right = _normalize_fingerprint(dict(current))
    return left is not None and right is not None and left == right


def _scan_entry_stats(
    transaction_root: Path,
) -> dict[str, os.stat_result] | None:
    """One readdir for every child's cached stat, instead of one lstat each.

    Network storage charges a round trip per metadata call; a single scandir
    returns the whole directory with cached stats, turning seven per-entry
    lstat calls into one readdir.  Returns ``None`` when the directory cannot
    be listed so callers fall back to per-file lstat rather than mistaking a
    failed scan for an empty directory.
    """

    try:
        with os.scandir(transaction_root) as scanner:
            return {
                entry.name: entry.stat(follow_symlinks=False)
                for entry in scanner
            }
    except OSError:
        return None


def _audit_runtime_dependencies(
    transaction_root: Path,
    runtime_root: Path,
) -> dict[str, Path]:
    """Files outside the transaction directory that decide the outcome.

    The aggregate round's path is derived from the transaction's own
    ``round.json``; if that file is missing or unreadable the light-audit
    path already refuses to trust it, so the fingerprint simply omits the
    aggregate entry and the transaction-side fingerprint is what decides.
    """

    deps = {
        "runtime-state": runtime_root / "state.json",
        # The light audit cross-checks the live Project's ETag against the
        # Runtime state, so the verdict also depends on project.json. A commit
        # rewrites it together with state.json, so fingerprinting it adds no
        # extra invalidation in normal operation; it only catches a
        # project.json that moved or corrupted on its own, which would
        # otherwise replay a stale ALREADY_FINALIZED on every hot boot.
        "project-document": runtime_root.parent / "project.json",
    }
    try:
        raw = json.loads(
            (transaction_root / "round.json").read_text(encoding="utf-8"),
        )
    except (OSError, ValueError):
        return deps
    if not isinstance(raw, dict):
        return deps
    round_id = raw.get("round_id")
    if isinstance(round_id, str) and round_id:
        try:
            _runtime_path_segment(round_id)
        except ProjectCommitError:
            # A tampered round.json must not smuggle a traversal segment
            # into the dependency paths; omit the aggregate entries the
            # same way an unreadable round.json does.
            return deps
        label = "aggregate-round"
        if raw.get("status") == TransactionStatus.ACTIVE.value:
            # Pre-fix caches could call a frozen ACTIVE round finalized.
            label = "active-aggregate-round"
        deps[label] = runtime_root / "change-rounds" / round_id / "round.json"
        if raw.get("review_policy") == ReviewPolicy.REQUIRE_REVIEW.value:
            deps["review"] = (
                runtime_root / "reviews" / f"review-{round_id}" / "review.json"
            )
    return deps


class RecoveryAction(StrEnum):
    ABORTED_UNPUBLISHED = "aborted_unpublished"
    FINALIZED_RUNTIME = "finalized_runtime"
    REPAIRED_FINALIZED_RUNTIME = "repaired_finalized_runtime"
    ALREADY_FINALIZED = "already_finalized"
    SKIPPED_ABORTED = "skipped_aborted"
    INTEGRITY_ERROR = "integrity_error"


# Only terminal, repair-free verdicts may be replayed from the ledger.  A
# non-terminal or repair action found in the file is tampering or an old
# writer's bug; trusting it could skip the deep audit's repair branches.
_CACHEABLE_ACTIONS = frozenset(
    {
        RecoveryAction.ALREADY_FINALIZED,
        RecoveryAction.SKIPPED_ABORTED,
    },
)


@dataclass(frozen=True, slots=True)
class TransactionRecoveryOutcome:
    transaction_id: str
    action: RecoveryAction
    state_before: CommitJournalState | None
    state_after: CommitJournalState | None
    detail: str | None = None

    @property
    def integrity_error(self) -> bool:
        return self.action is RecoveryAction.INTEGRITY_ERROR


@dataclass(frozen=True, slots=True)
class ProjectRecoveryReport:
    project_id: str
    outcomes: tuple[TransactionRecoveryOutcome, ...]

    @property
    def integrity_errors(self) -> tuple[TransactionRecoveryOutcome, ...]:
        return tuple(item for item in self.outcomes if item.integrity_error)

    @property
    def ok(self) -> bool:
        return not self.integrity_errors

    def raise_for_integrity(self) -> None:
        if self.integrity_errors:
            raise ProjectRecoveryIntegrityError(self)


@dataclass(frozen=True, slots=True)
class CreatorRecoveryReport:
    projects: tuple[ProjectRecoveryReport, ...]

    @property
    def integrity_errors(self) -> tuple[TransactionRecoveryOutcome, ...]:
        return tuple(
            outcome
            for project in self.projects
            for outcome in project.integrity_errors
        )

    @property
    def ok(self) -> bool:
        return not self.integrity_errors


class ProjectRecoveryIntegrityError(RuntimeError):
    def __init__(self, report: ProjectRecoveryReport) -> None:
        self.report = report
        details = "; ".join(
            f"{item.transaction_id}: {item.detail or 'integrity error'}"
            for item in report.integrity_errors
        )
        super().__init__(f"Project commit recovery failed: {details}")


class _IntegrityProblem(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class _RecoveryInputs:
    journal: ProjectCommitJournal
    journal_checksum: str
    journal_store: AtomicJsonRecordStore[ProjectCommitJournal]
    transaction_root: Path
    base_data: dict[str, Any]
    base_project: Project
    candidate_data: dict[str, Any]
    latest_data: dict[str, Any] | None
    latest_project: Project | None
    final_data: dict[str, Any] | None
    final_project: Project | None
    round_record: ChangeRoundRecord
    round_checksum: str
    round_store: AtomicJsonRecordStore[ChangeRoundRecord]
    aggregate_round_checksum: str
    aggregate_round_store: AtomicJsonRecordStore[ChangeRoundRecord]


@dataclass(frozen=True, slots=True)
class _ExistingReviewUpdate:
    store: AtomicJsonRecordStore[ReviewRecord]
    checksum: str
    value: ReviewRecord
    pending: bool


@dataclass(frozen=True, slots=True)
class _NewReviewPlan:
    store: AtomicJsonRecordStore[ReviewRecord]
    existing: RecordSnapshot[ReviewRecord] | None
    value: ReviewRecord


T = TypeVar("T")


def _recovery_concurrency(candidate_count: int) -> int:
    """Resolve the recovery pool size: env override, else a small default.

    Kept deliberately conservative; raise CREATOR_RECOVERY_CONCURRENCY only
    after validating on the target (often network) storage.
    """

    raw = os.environ.get("CREATOR_RECOVERY_CONCURRENCY", "").strip()
    workers = 4
    if raw:
        try:
            parsed = int(raw)
            if parsed >= 1:
                workers = parsed
        except ValueError:
            pass
    return max(1, min(workers, candidate_count))


# Public alias: review recovery shares the same budget instead of importing
# the private helper across modules.
recovery_concurrency = _recovery_concurrency


class ProjectCommitRecoveryCoordinator:
    """Scan and reconcile commit journals below one Project Runtime."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        lock_timeout_seconds: float = 10.0,
    ) -> None:
        self.store = store
        self.lock_timeout_seconds = lock_timeout_seconds
        # One ledger read per pass per Project: re-parsing a thousand-entry
        # ledger for every entry turned the fast path quadratic (42 s).
        self._ledger_tables: dict[str, dict[str, Any]] = {}
        self._ledger_dirty: set[str] = set()
        # Recovery never rewrites project.json, yet the full audit re-read and
        # re-validated the live document once per transaction entry: hundreds
        # of identical 8 MB parses per Project per boot.
        self._current_cache: dict[str, ProjectSnapshot] = {}
        # Projects deferred by progressive recovery: never scanned by a boot,
        # converged on first open instead.
        self._unrecovered: set[str] = set()

    def recover_project(
        self,
        project_id: str,
        *,
        _lifecycle_lock_held: bool = False,
    ) -> ProjectRecoveryReport:
        # A live snapshot may be reused within one pass, never across passes.
        # This coordinator is long-lived, so a generation cached by the startup
        # audit let a later HTTP compensation read judge an already-published
        # PREPARED transaction as unpublished and mark it ABORTED, leaving the
        # runtime behind. Clearing on entry and exit keeps the cache scoped to
        # exactly the call that holds the lock.
        self._current_cache.pop(project_id, None)
        try:
            if _lifecycle_lock_held:
                return self._recover_project_lifecycle_locked(project_id)
            with self.store.lifecycle_lock(project_id):
                return self._recover_project_lifecycle_locked(project_id)
        finally:
            self._current_cache.pop(project_id, None)
            self._unrecovered.discard(project_id)

    def _recover_project_lifecycle_locked(
        self,
        project_id: str,
    ) -> ProjectRecoveryReport:
        # Resolve through ProjectStore so project_id/path containment and the
        # current authority file are validated before touching Runtime facts.
        self.store.read(project_id)
        runtime_root = self.store.project_root(project_id) / "runtime"
        transactions_root = runtime_root / "transactions"
        if not transactions_root.exists():
            return ProjectRecoveryReport(project_id=project_id, outcomes=())
        if is_link_path(transactions_root) or not transactions_root.is_dir():
            outcome = TransactionRecoveryOutcome(
                transaction_id="<transactions-root>",
                action=RecoveryAction.INTEGRITY_ERROR,
                state_before=None,
                state_after=None,
                detail="runtime/transactions must be a real directory",
            )
            return ProjectRecoveryReport(
                project_id=project_id,
                outcomes=(outcome,),
            )

        with (
            CrossProcessFileLock(
                runtime_root / "locks" / "project-commit-order.lock",
                timeout_seconds=self.lock_timeout_seconds,
            ),
            CrossProcessFileLock(
                runtime_root / "locks" / "project-recovery.lock",
                timeout_seconds=self.lock_timeout_seconds,
            ),
            CrossProcessFileLock(
                runtime_root / "locks" / "project-write.lock",
                timeout_seconds=self.lock_timeout_seconds,
            ),
        ):
            with os.scandir(transactions_root) as scanner:
                entries = sorted(
                    (
                        (
                            entry.name,
                            entry.stat(follow_symlinks=False),
                            Path(entry.path),
                        )
                        for entry in scanner
                        if not entry.name.startswith(".") and entry.is_dir()
                    ),
                    key=lambda item: item[0],
                )
            # The journal index records which transactions are still
            # non-terminal; terminal states never regress, so when the index
            # agrees with the fresh listing we only recover the handful in
            # ``pending`` instead of light-auditing every journal.
            stored = _read_stored_index(transactions_root)
            names = {name for name, _st, _p in entries}
            index_trusted = (
                stored is not None
                and stored.directory_count == len(entries)
                and set(stored.pending) <= names
            )
            pending_set = set(stored.pending) if index_trusted else names
            selected = [e for e in entries if e[0] in pending_set]
            outcomes = tuple(
                self._recover_entry(
                    project_id,
                    runtime_root,
                    path,
                    entry_stat=entry_stat,
                )
                for _name, entry_stat, path in selected
            )
            # Refresh the index with whatever is still non-terminal after this
            # pass; anything absent from ``pending`` is trusted terminal next
            # boot.  Writing it here also seeds legacy data roots that never
            # had an index, so they stop paying the full scan after one pass.
            still_pending = tuple(
                sorted(
                    name
                    for (name, _st, _p), outcome in zip(selected, outcomes)
                    if outcome.state_after is None
                    or outcome.state_after.value not in TERMINAL_JOURNAL_STATES
                ),
            )
            try:
                _index_store(transactions_root).write(
                    TransactionJournalIndex(
                        version=INDEX_VERSION,
                        directory_count=len(entries),
                        pending=still_pending,
                    ),
                )
            except Exception:  # noqa: BLE001 - a lost cache only costs a scan
                logger.warning(
                    "could not refresh transaction journal index for %s",
                    project_id,
                    exc_info=True,
                )
            self._flush_audit_ledger(runtime_root)
        return ProjectRecoveryReport(project_id=project_id, outcomes=outcomes)

    def unrecovered_projects(self) -> frozenset[str]:
        """Projects deferred by progressive recovery, converged on first open."""

        return frozenset(self._unrecovered)

    def mark_recovered(self, project_id: str) -> None:
        self._unrecovered.discard(project_id)

    def _has_journal_index(self, project_id: str) -> bool:
        root = self.store.project_root(project_id) / "runtime" / "transactions"
        return _index_store(root).path.exists()

    def recover_all(self) -> CreatorRecoveryReport:
        """Recover every discoverable Project without one bad Project halting boot."""

        started = time.monotonic()
        project_ids = list(self.store.discover_project_ids())
        total = len(project_ids)
        # Lock-free pre-screen: a Project with no commit journal has nothing to
        # converge, so skip it instead of paying a lifecycle_lock plus three
        # CrossProcessFileLock acquisitions (very slow on network storage).
        # Anything ambiguous still falls through to full recovery.
        candidates: list[str] = []
        skipped = 0
        for project_id in project_ids:
            if not self._has_recoverable_transactions(project_id):
                skipped += 1
                continue
            if not self._has_journal_index(project_id):
                # Progressive recovery: a Project no boot has ever scanned
                # defers its full scan to the first open, so adding many
                # Projects never delays readiness again.
                self._unrecovered.add(project_id)
                skipped += 1
                continue
            candidates.append(project_id)
        logger.info(
            "startup recovery: %d project(s), %d to recover, %d skipped "
            "(no journal)",
            total,
            len(candidates),
            skipped,
        )
        if not candidates:
            logger.info(
                "recovery complete: nothing to recover, %.1fs elapsed",
                time.monotonic() - started,
            )
            return CreatorRecoveryReport(projects=())

        # Per-Project recovery is independent: it locks only its own Project and
        # touches coordinator state keyed strictly by project_id / runtime_root
        # (_current_cache, _ledger_tables, _ledger_dirty), so distinct Projects
        # never contend.  A small pool cuts wall-clock on slow storage.
        workers = _recovery_concurrency(len(candidates))
        progress_every = 1
        reports: list[ProjectRecoveryReport] = []
        with ThreadPoolExecutor(
            max_workers=workers,
            thread_name_prefix="creator-recovery",
        ) as pool:
            # pool.map preserves input order, so the report stays deterministic.
            for done, report in enumerate(
                pool.map(self._recover_one, candidates),
                start=1,
            ):
                reports.append(report)
                if done % progress_every == 0 or done == len(candidates):
                    logger.info(
                        "startup recovery progress: %d/%d recovered, %.1fs elapsed",
                        done,
                        len(candidates),
                        time.monotonic() - started,
                    )
        result = CreatorRecoveryReport(projects=tuple(reports))
        logger.info(
            "recovery complete: %d scanned, %d recovered, %d skipped (no "
            "journal), %d integrity errors, %.1fs elapsed",
            total,
            len(reports),
            skipped,
            len(result.integrity_errors),
            time.monotonic() - started,
        )
        return result

    def _recover_one(self, project_id: str) -> ProjectRecoveryReport:
        """Recover a single Project, folding errors into an integrity report.

        Never raises, so it is safe inside the thread pool: one bad Project must
        not halt boot, preserving the sequential contract.
        """

        try:
            return self.recover_project(project_id)
        except Exception as exc:
            logger.error(
                "recovery failed for project %s: %s: %s",
                project_id,
                type(exc).__name__,
                exc,
            )
            return ProjectRecoveryReport(
                project_id=project_id,
                outcomes=(
                    TransactionRecoveryOutcome(
                        transaction_id="<project>",
                        action=RecoveryAction.INTEGRITY_ERROR,
                        state_before=None,
                        state_after=None,
                        detail=f"{type(exc).__name__}: {exc}",
                    ),
                ),
            )

    def _has_recoverable_transactions(self, project_id: str) -> bool:
        """Lock-free hint: might this Project have a commit journal to recover?

        ``project_root`` is pure path math and ``runtime/transactions`` only
        exists after a Project has staged a commit, so an absent or empty
        directory proves there is nothing to converge.  This deliberately
        over-returns ``True`` on any doubt (unreadable directory, unexpected
        error) so the authoritative locked recovery still runs; it can only
        ever skip a provably-empty Project.
        """

        try:
            transactions = (
                self.store.project_root(project_id)
                / "runtime"
                / "transactions"
            )
            if not transactions.is_dir():
                return False
            return any(
                not entry.name.startswith(".")
                for entry in transactions.iterdir()
            )
        except OSError:
            return True

    def _audit_ledger_store(
        self,
        runtime_root: Path,
    ) -> AtomicJsonRecordStore[dict[str, Any]]:
        return AtomicJsonRecordStore(
            runtime_root / AUDIT_LEDGER_FILE_NAME,
            None,
        )

    def _ledger_hit(
        self,
        runtime_root: Path,
        transaction_root: Path,
        entry_stats: Mapping[str, os.stat_result] | None = None,
    ) -> TransactionRecoveryOutcome | None:
        """The cached outcome for these exact bytes, if a boot audited them."""

        stored = self._ledger_table(runtime_root)
        entry = stored.get(transaction_root.name)
        if not isinstance(entry, dict):
            return None
        if not _fingerprints_match(
            entry.get("fingerprint"),
            _audit_fingerprint(
                transaction_root,
                runtime_root,
                entry_stats,
            ),
        ):
            return None
        for action in RecoveryAction:
            if action not in _CACHEABLE_ACTIONS:
                continue
            if action.value != entry.get("action"):
                continue
            try:
                state_before = (
                    CommitJournalState(entry["state_before"])
                    if entry.get("state_before")
                    else None
                )
                state_after = (
                    CommitJournalState(entry["state_after"])
                    if entry.get("state_after")
                    else None
                )
            except ValueError:
                # Valid JSON carrying an unknown journal-state enum is a stale
                # or forged entry, not a verdict. Treat it as a miss so the
                # caller runs a real audit; letting the ValueError escape
                # would fail-close the whole Project as an integrity error,
                # the very false alarm the corrupt-file path avoids.
                return None
            return TransactionRecoveryOutcome(
                transaction_id=str(entry.get("transaction_id", "")),
                action=action,
                state_before=state_before,
                state_after=state_after,
                detail="terminal transaction (audit ledger hit)",
            )
        return None

    def _ledger_record(
        self,
        runtime_root: Path,
        transaction_root: Path,
        outcome: TransactionRecoveryOutcome,
    ) -> TransactionRecoveryOutcome:
        """Remember an outcome against the bytes it was derived from."""

        stored = self._ledger_table(runtime_root)
        stored[transaction_root.name] = {
            "fingerprint": _audit_fingerprint(transaction_root, runtime_root),
            "action": outcome.action.value,
            "transaction_id": outcome.transaction_id,
            "state_before": (
                outcome.state_before.value if outcome.state_before else None
            ),
            "state_after": (
                outcome.state_after.value if outcome.state_after else None
            ),
        }
        self._ledger_dirty.add(str(runtime_root))
        return outcome

    def _ledger_table(self, runtime_root: Path) -> dict[str, Any]:
        key = str(runtime_root)
        stored = self._ledger_tables.get(key)
        if stored is None:
            try:
                loaded = self._audit_ledger_store(runtime_root).read_or_none()
            except (OSError, CorruptRecordError):
                # The ledger is a cache: unreadable or corrupt bytes cost a
                # full re-audit, never a false integrity verdict, and the
                # next flush overwrites the damaged file.
                loaded = None
            stored = loaded if isinstance(loaded, dict) else {}
            self._ledger_tables[key] = stored
        return stored

    def _flush_audit_ledger(self, runtime_root: Path) -> None:
        key = str(runtime_root)
        if key not in self._ledger_dirty:
            return
        self._ledger_dirty.discard(key)
        store = self._audit_ledger_store(runtime_root)
        try:
            store.write(self._ledger_table(runtime_root))
        except OSError:
            logger.warning(
                "recovery audit ledger cannot be written: %s",
                store.path,
            )

    def _current_snapshot(self, project_id: str) -> ProjectSnapshot:
        """The live Project, read once per pass per Project."""

        cached = self._current_cache.get(project_id)
        if cached is None:
            cached = self.store.read(project_id)
            self._current_cache[project_id] = cached
        return cached

    def _audit_terminal_inputs(
        self,
        project_id: str,
        runtime_root: Path,
        transaction_root: Path,
        journal: ProjectCommitJournal,
    ) -> TransactionRecoveryOutcome | None:
        """Decide a terminal entry from its small Runtime facts alone.

        A terminal transaction publishes nothing, and whether it still needs
        a repair is provable from journal + Round + ChangeSet + state, all
        small files.  The frozen Project snapshots therefore stay unread on
        the common path: reading them cost a deepcopy, a migration and an
        ETag derivation per entry per boot.  Anything this cannot prove
        returns ``None`` and the caller runs the full audit, so the only
        signals lost are log-only alarms about snapshot bytes a terminal
        entry no longer acts on.
        """

        if journal.state is CommitJournalState.ABORTED:
            return TransactionRecoveryOutcome(
                transaction_id=journal.transaction_id,
                action=RecoveryAction.SKIPPED_ABORTED,
                state_before=journal.state,
                state_after=journal.state,
            )
        if journal.state is not CommitJournalState.RUNTIME_FINALIZED:
            # PROJECT_REPLACED still promotes its journal and republishes
            # Runtime facts; PREPARED is live.  Both keep the full audit.
            return None
        if not journal.final_etag:
            raise _IntegrityProblem(
                "RUNTIME_FINALIZED journal has no final_etag",
            )
        transaction_round = _read_optional_snapshot(
            AtomicJsonRecordStore(
                transaction_root / "round.json",
                ChangeRoundRecord,
            ),
        )
        aggregate_round = _read_optional_snapshot(
            AtomicJsonRecordStore(
                runtime_root
                / "change-rounds"
                / journal.round_id
                / "round.json",
                ChangeRoundRecord,
            ),
        )
        if aggregate_round is None or transaction_round is None:
            # A missing aggregate is either an integrity error or the narrow
            # PREPARED recreate window; both belong to the full audit.
            return None
        round_record = transaction_round.value
        if (
            round_record.round_id != journal.round_id
            or round_record.project_id != project_id
        ):
            raise _IntegrityProblem(
                "ChangeRound identity does not match journal",
            )
        try:
            _validate_same_round(aggregate_round.value, round_record)
        except Exception as exc:
            raise _IntegrityProblem(
                "aggregate ChangeRound provenance conflicts with transaction",
            ) from exc
        changeset = AtomicJsonRecordStore(
            transaction_root / "changeset.json",
            RuntimeChangeSet,
        ).read_or_none()
        state = AtomicJsonRecordStore(
            self.store.project_root(project_id) / "runtime" / "state.json",
            RuntimeProjectState,
        ).read_or_none()
        if changeset is None or state is None:
            return None
        _validate_changeset_provenance(changeset, round_record, journal)
        expected_round_status = _terminal_round_status(
            round_record,
            has_changes=bool(changeset.changes),
        )
        if (
            round_record.review_policy is ReviewPolicy.REQUIRE_REVIEW
            and round_record.status is TransactionStatus.COMMITTED
            and state.active_round_id != round_record.round_id
            and state.accepted_generation >= changeset.final_generation
        ):
            expected_round_status = TransactionStatus.COMMITTED
        if round_record.status is not expected_round_status:
            return None
        if state.project_id != journal.project_id:
            raise _IntegrityProblem(
                "RuntimeProjectState belongs to another Project",
            )
        if state.last_project_generation < changeset.final_generation:
            return None
        if (
            state.last_project_generation == changeset.final_generation
            and state.last_project_etag != changeset.final_etag
        ):
            raise _IntegrityProblem(
                "RuntimeProjectState final ETag conflicts with ChangeSet",
            )
        current = self._current_snapshot(project_id)
        if (
            current.generation == state.last_project_generation
            and current.etag != state.last_project_etag
        ):
            raise _IntegrityProblem(
                "RuntimeProjectState conflicts with current Project",
            )
        if (
            round_record.review_policy is ReviewPolicy.REQUIRE_REVIEW
            and changeset.changes
            and round_record.status is TransactionStatus.PENDING_REVIEW
        ):
            # Proving the Review consistent needs the recovered business
            # changes, i.e. the snapshots this path exists to leave unread.
            return None
        return TransactionRecoveryOutcome(
            transaction_id=journal.transaction_id,
            action=RecoveryAction.ALREADY_FINALIZED,
            state_before=journal.state,
            state_after=journal.state,
        )

    def _recover_entry(
        self,
        project_id: str,
        runtime_root: Path,
        transaction_root: Path,
        *,
        entry_stat: os.stat_result | None = None,
    ) -> TransactionRecoveryOutcome:
        transaction_id = transaction_root.name
        state_before: CommitJournalState | None = None
        inputs = None
        try:
            if entry_stat is None:
                entry_stat = transaction_root.lstat()
            if is_link_stat(entry_stat) or not stat.S_ISDIR(
                entry_stat.st_mode,
            ):
                raise _IntegrityProblem(
                    "transaction entry must be a real directory",
                )
            # One readdir caches every child stat so the fingerprint (and the
            # ledger probe built on it) costs no per-file lstat round trips.
            entry_stats = _scan_entry_stats(transaction_root)
            if audit_ledger_enabled():
                cached = self._ledger_hit(
                    runtime_root,
                    transaction_root,
                    entry_stats,
                )
                if cached is not None:
                    return cached
            journal_path = transaction_root / "journal.json"
            try:
                journal_stat = journal_path.lstat()
            except FileNotFoundError as exc:
                raise _IntegrityProblem(
                    "transaction directory has no journal.json",
                ) from exc
            if is_link_stat(journal_stat) or not stat.S_ISREG(
                journal_stat.st_mode,
            ):
                raise _IntegrityProblem(
                    "journal.json must be a regular non-symlink file",
                )

            # Terminal transactions publish nothing anymore: their frozen
            # snapshots were written by whatever model revision was live at
            # the time (an older schema_version, or the same version before
            # a field was added), so re-deriving their ETags with today's
            # field set can only produce false integrity alarms that
            # fail-close the whole Project. Skip the byte-level audit for
            # them; live (PREPARED) transactions still go through the full
            # audit below.
            probe_store = AtomicJsonRecordStore(
                transaction_root / "journal.json",
                ProjectCommitJournal,
            )
            probe_snapshot = probe_store.read_snapshot()
            probe_journal = probe_snapshot.value
            if light_terminal_audit_enabled():
                light = self._audit_terminal_inputs(
                    project_id,
                    runtime_root,
                    transaction_root,
                    probe_journal,
                )
                if light is not None:
                    return self._ledger_record(
                        runtime_root,
                        transaction_root,
                        light,
                    )
            if probe_journal.state in (
                CommitJournalState.ABORTED,
                CommitJournalState.PROJECT_REPLACED,
                CommitJournalState.RUNTIME_FINALIZED,
            ):
                probe_base = AtomicJsonRecordStore(
                    transaction_root / "base.json",
                ).read_or_none()
                skip_terminal = isinstance(probe_base, Mapping) and (
                    probe_base.get("schema_version")
                    != CURRENT_PROJECT_SCHEMA_VERSION
                )
                if isinstance(probe_base, Mapping) and not skip_terminal:
                    # Same schema version, but the model may have gained
                    # fields since this snapshot froze (mid-version field
                    # evolution): re-deriving the ETag then drifts. The
                    # transaction publishes nothing anymore, so an ETag
                    # drift alone must not fail-close the whole Project.
                    try:
                        probe_data = copy.deepcopy(dict(probe_base))
                        probe_project = load_project_document(probe_data)
                        skip_terminal = (
                            project_document_etag(
                                probe_data,
                                project=probe_project,
                            )
                            != probe_journal.base_etag
                        )
                    except Exception:  # noqa: BLE001 - unreadable snapshot
                        skip_terminal = True
                incomplete_policy = (
                    self._incomplete_frozen_round_policy(
                        transaction_root,
                        runtime_root,
                        probe_journal,
                    )
                    if skip_terminal
                    else None
                )
                if incomplete_policy is ReviewPolicy.REQUIRE_REVIEW:
                    # A durable review boundary still needs an actionable
                    # decision. Propagate a failed proof as an integrity
                    # outcome, leaving the journal and the evidence in place.
                    inputs = self._load_inputs(
                        project_id,
                        runtime_root,
                        transaction_root,
                    )
                elif (
                    skip_terminal
                    and (
                        probe_journal.state
                        is CommitJournalState.PROJECT_REPLACED
                        or incomplete_policy is not None
                    )
                    and isinstance(probe_base, Mapping)
                    and isinstance(probe_base.get("schema_version"), int)
                    and 0
                    < probe_base["schema_version"]
                    < CURRENT_PROJECT_SCHEMA_VERSION
                ):
                    # The first migration and an original historical writer
                    # can both leave a fully provable publication behind.
                    inputs = self._verified_frozen_publication(
                        project_id,
                        runtime_root,
                        transaction_root,
                    )
                if skip_terminal and inputs is None:
                    state_after = probe_journal.state
                    if (
                        probe_journal.state
                        is CommitJournalState.PROJECT_REPLACED
                    ):
                        # Advance the journal so the commit-time pending-
                        # publication guard stops demanding recovery for a
                        # transaction that already published under the old
                        # schema; its Runtime metadata was completed then.
                        promoted = probe_journal.model_copy(
                            update={
                                "state": (
                                    CommitJournalState.RUNTIME_FINALIZED
                                ),
                                "updated_at": _now(),
                            },
                        )
                        probe_store.compare_and_swap(
                            expected_checksum=probe_snapshot.checksum,
                            value=promoted,
                        )
                        state_after = CommitJournalState.RUNTIME_FINALIZED
                    return self._ledger_record(
                        runtime_root,
                        transaction_root,
                        TransactionRecoveryOutcome(
                            transaction_id=probe_journal.transaction_id,
                            action=(
                                RecoveryAction.SKIPPED_ABORTED
                                if probe_journal.state
                                is CommitJournalState.ABORTED
                                else RecoveryAction.ALREADY_FINALIZED
                            ),
                            state_before=probe_journal.state,
                            state_after=state_after,
                            detail=(
                                "terminal transaction "
                                "(frozen-model snapshots)"
                            ),
                        ),
                    )

            inputs = inputs or self._load_inputs(
                project_id,
                runtime_root,
                transaction_root,
            )
            transaction_id = inputs.journal.transaction_id
            state_before = inputs.journal.state
            if state_before is CommitJournalState.ABORTED:
                return self._ledger_record(
                    runtime_root,
                    transaction_root,
                    TransactionRecoveryOutcome(
                        transaction_id=transaction_id,
                        action=RecoveryAction.SKIPPED_ABORTED,
                        state_before=state_before,
                        state_after=state_before,
                    ),
                )

            current = self._current_snapshot(project_id)
            if state_before is CommitJournalState.PREPARED:
                if inputs.journal.final_etag is None:
                    return self._abort_unpublished(inputs)
                publish_base_etag = (
                    inputs.journal.publish_base_etag
                    or inputs.journal.base_etag
                )
                if current.etag == publish_base_etag:
                    if inputs.journal.final_etag == publish_base_etag:
                        if (
                            inputs.latest_project is None
                            or inputs.final_project is None
                            or inputs.latest_project != inputs.final_project
                        ):
                            raise _IntegrityProblem(
                                "prepared no-change transaction lacks identical snapshots",
                            )
                        self._finalize_runtime(
                            inputs,
                            current,
                            changes=(),
                            no_change=True,
                        )
                        return TransactionRecoveryOutcome(
                            transaction_id=transaction_id,
                            action=RecoveryAction.FINALIZED_RUNTIME,
                            state_before=state_before,
                            state_after=CommitJournalState.RUNTIME_FINALIZED,
                        )
                    return self._abort_unpublished(inputs)
                self._prove_current_is_published(inputs, current)
                promoted = inputs.journal.model_copy(
                    update={
                        "state": CommitJournalState.PROJECT_REPLACED,
                        "final_etag": current.etag,
                        "updated_at": _now(),
                    },
                )
                promoted_snapshot = inputs.journal_store.compare_and_swap(
                    expected_checksum=inputs.journal_checksum,
                    value=promoted,
                )
                inputs = _replace_journal(inputs, promoted_snapshot)

            if inputs.journal.state is CommitJournalState.PROJECT_REPLACED:
                if not inputs.journal.final_etag:
                    raise _IntegrityProblem(
                        "PROJECT_REPLACED journal has no final_etag",
                    )
                if current.etag != inputs.journal.final_etag:
                    raise _IntegrityProblem(
                        "current Project ETag does not match the published transaction; "
                        "recovery will not overwrite a newer or unrelated Project",
                    )
                changes = self._prove_current_is_published(inputs, current)
                self._finalize_runtime(
                    inputs,
                    current,
                    changes=changes,
                    no_change=False,
                )
                return TransactionRecoveryOutcome(
                    transaction_id=transaction_id,
                    action=RecoveryAction.FINALIZED_RUNTIME,
                    state_before=state_before,
                    state_after=CommitJournalState.RUNTIME_FINALIZED,
                )

            if inputs.journal.state is CommitJournalState.RUNTIME_FINALIZED:
                if self._runtime_metadata_complete(inputs, current):
                    return self._ledger_record(
                        runtime_root,
                        transaction_root,
                        TransactionRecoveryOutcome(
                            transaction_id=transaction_id,
                            action=RecoveryAction.ALREADY_FINALIZED,
                            state_before=state_before,
                            state_after=state_before,
                        ),
                    )
                if (
                    not inputs.journal.final_etag
                    or current.etag != inputs.journal.final_etag
                ):
                    raise _IntegrityProblem(
                        "finalized Runtime metadata is incomplete and current Project "
                        "no longer matches final_etag",
                    )
                if inputs.round_record.status is TransactionStatus.NO_CHANGE:
                    self._finalize_runtime(
                        inputs,
                        current,
                        changes=(),
                        no_change=True,
                    )
                else:
                    changes = self._prove_current_is_published(inputs, current)
                    self._finalize_runtime(
                        inputs,
                        current,
                        changes=changes,
                        no_change=False,
                    )
                return TransactionRecoveryOutcome(
                    transaction_id=transaction_id,
                    action=RecoveryAction.REPAIRED_FINALIZED_RUNTIME,
                    state_before=state_before,
                    state_after=state_before,
                )

            raise _IntegrityProblem(
                f"unsupported journal state: {inputs.journal.state}",
            )
        except Exception as exc:
            return TransactionRecoveryOutcome(
                transaction_id=transaction_id,
                action=RecoveryAction.INTEGRITY_ERROR,
                state_before=state_before,
                state_after=state_before,
                detail=f"{type(exc).__name__}: {exc}",
            )

    @staticmethod
    def _incomplete_frozen_round_policy(
        transaction_root: Path,
        runtime_root: Path,
        journal: ProjectCommitJournal,
    ) -> ReviewPolicy | None:
        if (
            journal.state is CommitJournalState.ABORTED
            or journal.round_id is None
        ):
            return None
        round_id = _runtime_path_segment(journal.round_id)
        transaction_round = AtomicJsonRecordStore(
            transaction_root / "round.json",
            ChangeRoundRecord,
        ).read_or_none()
        aggregate = AtomicJsonRecordStore(
            runtime_root / "change-rounds" / round_id / "round.json",
            ChangeRoundRecord,
        ).read_or_none()
        record = aggregate or transaction_round
        if record is None:
            return None
        if (
            record.round_id != round_id
            or record.project_id != journal.project_id
        ):
            raise _IntegrityProblem(
                "Frozen review Round identity conflicts with journal",
            )
        if transaction_round is not None and aggregate is not None:
            _validate_same_round(aggregate, transaction_round)
        if record.status is TransactionStatus.ACTIVE:
            return record.review_policy
        if record.status is TransactionStatus.PENDING_REVIEW:
            review = (
                runtime_root / "reviews" / f"review-{round_id}" / "review.json"
            )
            if (
                journal.state is CommitJournalState.PROJECT_REPLACED
                or not review.is_file()
                or not (runtime_root / "state.json").is_file()
            ):
                return record.review_policy
        return None

    def _verified_frozen_publication(
        self,
        project_id: str,
        runtime_root: Path,
        transaction_root: Path,
    ) -> _RecoveryInputs | None:
        """Verify publication from frozen snapshots and the live Project authority."""
        try:
            inputs = self._load_inputs(
                project_id,
                runtime_root,
                transaction_root,
            )
            if inputs.final_data is None:
                return None
            self._prove_current_is_published(
                inputs,
                self._current_snapshot(project_id),
            )
        except (
            Exception
        ):  # Unverifiable frozen history keeps its original handling.
            return None
        return inputs

    def _load_inputs(
        self,
        project_id: str,
        runtime_root: Path,
        transaction_root: Path,
    ) -> _RecoveryInputs:
        journal_store = AtomicJsonRecordStore(
            transaction_root / "journal.json",
            ProjectCommitJournal,
        )
        journal_snapshot = journal_store.read_snapshot()
        journal = journal_snapshot.value
        if transaction_root.name != journal.transaction_id:
            raise _IntegrityProblem(
                "journal transaction_id does not match its directory",
            )
        if journal.project_id != project_id:
            raise _IntegrityProblem(
                "journal project_id does not match its Project",
            )
        if (
            journal.round_id is None
            or journal.advance_accepted_baseline is None
        ):
            raise _IntegrityProblem(
                "legacy journal lacks explicit round_id/accepted-baseline semantics",
            )

        base_value = AtomicJsonRecordStore(
            transaction_root / "base.json",
        ).read()
        candidate_value = AtomicJsonRecordStore(
            transaction_root / "candidate.json",
        ).read()
        if not isinstance(base_value, Mapping) or not isinstance(
            candidate_value,
            Mapping,
        ):
            raise _IntegrityProblem(
                "base.json and candidate.json must be JSON objects",
            )
        base_data = copy.deepcopy(dict(base_value))
        candidate_data = copy.deepcopy(dict(candidate_value))
        base_project = load_project_document(base_data)
        if base_project.project_id != project_id:
            raise _IntegrityProblem(
                "base Project identity does not match journal",
            )
        if (
            project_document_etag(base_data, project=base_project)
            != journal.base_etag
        ):
            raise _IntegrityProblem(
                "base.json does not match journal base_etag",
            )
        if _candidate_hash(candidate_data) != journal.candidate_etag:
            raise _IntegrityProblem(
                "candidate.json does not match journal candidate_etag",
            )

        latest_data: dict[str, Any] | None = None
        latest_project: Project | None = None
        final_data: dict[str, Any] | None = None
        final_project: Project | None = None
        latest_value = AtomicJsonRecordStore(
            transaction_root / "latest.json",
        ).read_or_none()
        final_value = AtomicJsonRecordStore(
            transaction_root / "final.json",
        ).read_or_none()
        # latest.json/final.json are written before one atomic journal update
        # records both publish ETags.  If the process dies in that narrow
        # window, PREPARED + no final_etag proves project.json was never
        # published by this transaction.  Ignore either complete dangling
        # snapshot here so recovery can safely abort instead of turning a
        # recoverable crash into a permanent integrity error.
        unpublished_partial_snapshots = (
            journal.state is CommitJournalState.PREPARED
            and journal.final_etag is None
        )
        if not unpublished_partial_snapshots and (
            (latest_value is None) != (final_value is None)
        ):
            raise _IntegrityProblem(
                "latest.json and final.json must be present together",
            )
        if (
            not unpublished_partial_snapshots
            and latest_value is not None
            and final_value is not None
        ):
            if not isinstance(latest_value, Mapping) or not isinstance(
                final_value,
                Mapping,
            ):
                raise _IntegrityProblem(
                    "latest.json and final.json must be JSON objects",
                )
            latest_data = copy.deepcopy(dict(latest_value))
            final_data = copy.deepcopy(dict(final_value))
            latest_project = load_project_document(latest_data)
            final_project = load_project_document(final_data)
            if (
                latest_project.project_id != project_id
                or final_project.project_id != project_id
            ):
                raise _IntegrityProblem(
                    "publish snapshots belong to another Project",
                )
            if journal.publish_base_etag is None:
                raise _IntegrityProblem(
                    "publish snapshots require publish_base_etag",
                )
            if (
                project_document_etag(latest_data, project=latest_project)
                != journal.publish_base_etag
            ):
                raise _IntegrityProblem(
                    "latest.json does not match publish_base_etag",
                )
            if journal.final_etag is None:
                raise _IntegrityProblem("final.json requires final_etag")
            if (
                project_document_etag(final_data, project=final_project)
                != journal.final_etag
            ):
                raise _IntegrityProblem("final.json does not match final_etag")
            if final_project.generation == latest_project.generation:
                if (
                    final_data != latest_data
                    or journal.final_etag != journal.publish_base_etag
                ):
                    raise _IntegrityProblem(
                        "same-generation final snapshot must be an exact no-change result",
                    )
            elif final_project.generation != latest_project.generation + 1:
                raise _IntegrityProblem(
                    "prepared final generation must equal or follow latest generation",
                )

        # touched_pointers were recorded against the representation the
        # committing boundary diffed, tagged by journal.diff_semantics.  A
        # current (MIGRATED) journal normalized base.json to the model_dump --
        # the same representation candidate.json is built from -- so system
        # normalization (defaulted fields, timestamp canonicalisation) is not
        # mistaken for a user edit.  A legacy (SOURCE) journal diffed the raw
        # base.json verbatim; replaying it against the migrated model_dump
        # would surface a load-time repair (e.g. muting an older overlapping
        # narration) as a phantom edit and brick an otherwise valid
        # transaction.  See _diff_base_document / commit._snapshot_document.
        requested = diff_json(
            _diff_base_document(
                journal.diff_semantics,
                base_data,
                base_project,
                candidate_data,
                journal.touched_pointers,
            ),
            candidate_data,
        )
        protected = sorted(
            change.pointer
            for change in requested
            if is_protected_pointer(change.pointer)
        )
        if protected:
            raise _IntegrityProblem(
                f"candidate snapshot modifies protected pointers: {protected}",
            )
        if [
            change.pointer for change in requested
        ] != journal.touched_pointers:
            raise _IntegrityProblem(
                "journal touched_pointers do not match its snapshots",
            )

        aggregate_round_store = AtomicJsonRecordStore(
            runtime_root / "change-rounds" / journal.round_id / "round.json",
            ChangeRoundRecord,
        )
        transaction_round_store = AtomicJsonRecordStore(
            transaction_root / "round.json",
            ChangeRoundRecord,
        )
        transaction_round_snapshot = _read_optional_snapshot(
            transaction_round_store,
        )
        if transaction_round_snapshot is None:
            # Compatibility for journals created before transaction-scoped
            # Round facts were introduced.
            aggregate_round_snapshot = aggregate_round_store.read_snapshot()
            round_store = aggregate_round_store
            round_snapshot = aggregate_round_snapshot
        else:
            round_store = transaction_round_store
            round_snapshot = transaction_round_snapshot
        round_record = round_snapshot.value
        if (
            round_record.round_id != journal.round_id
            or round_record.project_id != project_id
        ):
            raise _IntegrityProblem(
                "ChangeRound identity does not match journal",
            )
        aggregate_round_snapshot = _read_optional_snapshot(
            aggregate_round_store,
        )
        if aggregate_round_snapshot is None:
            # The public transaction directory is renamed into place before
            # its aggregate projection is created.  This one narrow crash
            # window is unambiguous: the initial journal and transaction Round
            # are complete, Project publication has not been prepared, and
            # startup can recreate the ACTIVE projection before aborting it.
            if not (
                transaction_round_snapshot is not None
                and journal.state is CommitJournalState.PREPARED
                and journal.final_etag is None
                and round_record.status is TransactionStatus.ACTIVE
            ):
                raise _IntegrityProblem("aggregate ChangeRound is missing")
            created_aggregate = aggregate_round_store.try_create(round_record)
            aggregate_round_snapshot = (
                created_aggregate
                if created_aggregate is not None
                else aggregate_round_store.read_snapshot()
            )
        try:
            _validate_same_round(aggregate_round_snapshot.value, round_record)
        except Exception as exc:
            raise _IntegrityProblem(
                "aggregate ChangeRound provenance conflicts with transaction",
            ) from exc
        return _RecoveryInputs(
            journal=journal,
            journal_checksum=journal_snapshot.checksum,
            journal_store=journal_store,
            transaction_root=transaction_root,
            base_data=base_data,
            base_project=base_project,
            candidate_data=candidate_data,
            latest_data=latest_data,
            latest_project=latest_project,
            final_data=final_data,
            final_project=final_project,
            round_record=round_record,
            round_checksum=round_snapshot.checksum,
            round_store=round_store,
            aggregate_round_checksum=aggregate_round_snapshot.checksum,
            aggregate_round_store=aggregate_round_store,
        )

    def _abort_unpublished(
        self,
        inputs: _RecoveryInputs,
    ) -> TransactionRecoveryOutcome:
        if inputs.round_record.status not in {
            TransactionStatus.ACTIVE,
            TransactionStatus.NO_CHANGE,
            TransactionStatus.ABORTED,
        }:
            raise _IntegrityProblem(
                "unpublished transaction has an incompatible terminal ChangeRound",
            )
        if inputs.round_record.status is not TransactionStatus.ABORTED:
            aborted_round = inputs.round_record.model_copy(
                update={
                    "status": TransactionStatus.ABORTED,
                    "updated_at": _now(),
                },
            )
            inputs.round_store.compare_and_swap(
                expected_checksum=inputs.round_checksum,
                value=aborted_round,
            )
            if inputs.aggregate_round_store.path != inputs.round_store.path:
                aggregate = inputs.aggregate_round_store.read_snapshot()
                if aggregate.value.status is TransactionStatus.ACTIVE:
                    inputs.aggregate_round_store.compare_and_swap(
                        expected_checksum=aggregate.checksum,
                        value=aborted_round.model_copy(
                            update={"created_at": aggregate.value.created_at},
                        ),
                    )
        aborted = inputs.journal.model_copy(
            update={
                "state": CommitJournalState.ABORTED,
                "updated_at": _now(),
                "error": "recovery: Project was not published",
            },
        )
        inputs.journal_store.compare_and_swap(
            expected_checksum=inputs.journal_checksum,
            value=aborted,
        )
        return TransactionRecoveryOutcome(
            transaction_id=inputs.journal.transaction_id,
            action=RecoveryAction.ABORTED_UNPUBLISHED,
            state_before=CommitJournalState.PREPARED,
            state_after=CommitJournalState.ABORTED,
        )

    def _prove_current_is_published(
        self,
        inputs: _RecoveryInputs,
        current: ProjectSnapshot,
    ) -> tuple[JsonChange, ...]:
        if (
            inputs.latest_data is not None
            and inputs.latest_project is not None
            and inputs.final_data is not None
            and inputs.final_project is not None
        ):
            if current.etag != inputs.journal.final_etag:
                raise _IntegrityProblem(
                    "current Project does not match prepared final_etag",
                )
            if current.project != inputs.final_project:
                raise _IntegrityProblem(
                    "current Project differs from prepared final.json",
                )
            # Recompute against the representation the journal recorded
            # (journal.diff_semantics) so this matches the ChangeSet commit
            # persisted from its own base/candidate documents; see
            # _diff_latest_document and _business_changes.
            changes = _business_changes(
                _diff_latest_document(
                    inputs.journal.diff_semantics,
                    inputs.latest_data,
                    inputs.latest_project,
                    inputs.final_data,
                ),
                inputs.final_data,
            )
            if not changes:
                raise _IntegrityProblem(
                    "prepared Project publication has no business changes",
                )
            return changes
        if current.generation != inputs.base_project.generation + 1:
            raise _IntegrityProblem(
                "published Project generation is not adjacent to base; "
                "pre-publish latest cannot be reconstructed safely",
            )
        candidate_changes = _business_changes(
            _diff_base_document(
                inputs.journal.diff_semantics,
                inputs.base_data,
                inputs.base_project,
                inputs.candidate_data,
                inputs.journal.touched_pointers,
            ),
            inputs.candidate_data,
        )
        # ``current`` is always freshly loaded and normalized, and
        # base_project.model_dump() is the matching normalized base, so this
        # side is representation-independent: each pair is internally
        # consistent and a load-time repair cancels out.  Only the raw
        # candidate side above must follow the journal's recorded semantics.
        current_changes = _business_changes(
            inputs.base_project.model_dump(mode="json"),
            current.project.model_dump(mode="json"),
        )
        if _change_signatures(candidate_changes) != _change_signatures(
            current_changes,
        ):
            raise _IntegrityProblem(
                "current Project is not the exact base/candidate business result",
            )
        if not current_changes:
            raise _IntegrityProblem(
                "PROJECT_REPLACED transaction has no business changes",
            )
        return current_changes

    def _runtime_metadata_complete(
        self,
        inputs: _RecoveryInputs,
        current: ProjectSnapshot,
    ) -> bool:
        if not inputs.journal.final_etag:
            raise _IntegrityProblem(
                "RUNTIME_FINALIZED journal has no final_etag",
            )
        changeset_store = self._changeset_store(inputs)
        changeset = changeset_store.read_or_none()
        state = self._state_store(inputs).read_or_none()
        if changeset is None or state is None:
            return False
        _validate_changeset_identity(changeset, inputs)
        expected_changes = (
            []
            if inputs.round_record.status is TransactionStatus.NO_CHANGE
            else [
                _runtime_change(change)
                for change in _prepared_business_changes(inputs)
            ]
        )
        if not _same_project_changes(changeset.changes, expected_changes):
            raise _IntegrityProblem(
                "ChangeSet operations conflict with transaction snapshots",
            )
        expected_round_status = _terminal_round_status(
            inputs.round_record,
            has_changes=bool(changeset.changes),
        )
        if (
            inputs.round_record.review_policy is ReviewPolicy.REQUIRE_REVIEW
            and inputs.round_record.status is TransactionStatus.COMMITTED
            and state.active_round_id != inputs.round_record.round_id
            and state.accepted_generation >= changeset.final_generation
        ):
            # A later transaction in the same Review Round may restore every
            # touched value to the accepted baseline.  The net Review then
            # disappears and the resolving transaction is directly committed.
            expected_round_status = TransactionStatus.COMMITTED
        if inputs.round_record.status is not expected_round_status:
            return False
        if state.project_id != inputs.journal.project_id:
            raise _IntegrityProblem(
                "RuntimeProjectState belongs to another Project",
            )
        if state.last_project_generation < changeset.final_generation:
            return False
        if (
            state.last_project_generation == changeset.final_generation
            and state.last_project_etag != changeset.final_etag
        ):
            raise _IntegrityProblem(
                "RuntimeProjectState final ETag conflicts with ChangeSet",
            )
        if (
            current.generation == state.last_project_generation
            and current.etag != state.last_project_etag
        ):
            raise _IntegrityProblem(
                "RuntimeProjectState conflicts with current Project",
            )
        if (
            inputs.round_record.review_policy is ReviewPolicy.REQUIRE_REVIEW
            and changeset.changes
            and inputs.round_record.status is TransactionStatus.PENDING_REVIEW
        ):
            review = self._new_review_store(inputs).read_or_none()
            if review is None:
                if (
                    state.active_round_id == inputs.round_record.round_id
                    or state.accepted_generation < changeset.final_generation
                ):
                    return False
                return True
            _validate_existing_new_review(
                review,
                inputs,
                changeset.changes,
                minimum_candidate_generation=changeset.final_generation,
            )
        return True

    def _finalize_runtime(
        self,
        inputs: _RecoveryInputs,
        current: ProjectSnapshot,
        *,
        changes: tuple[JsonChange, ...],
        no_change: bool,
    ) -> None:
        runtime_changes = [_runtime_change(change) for change in changes]
        if no_change:
            changeset = RuntimeChangeSet(
                round_id=inputs.round_record.round_id,
                project_id=inputs.journal.project_id,
                origin=inputs.round_record.origin,
                review_policy=inputs.round_record.review_policy,
                caused_by_request_id=inputs.round_record.caused_by_request_id,
                caused_by_message_seq=inputs.round_record.caused_by_message_seq,
                base_generation=current.generation,
                final_generation=current.generation,
                base_etag=current.etag,
                final_etag=current.etag,
                changes=[],
            )
        else:
            publish_base_project = inputs.latest_project or inputs.base_project
            publish_base_etag = (
                inputs.journal.publish_base_etag or inputs.journal.base_etag
            )
            changeset = RuntimeChangeSet(
                round_id=inputs.round_record.round_id,
                project_id=inputs.journal.project_id,
                origin=inputs.round_record.origin,
                review_policy=inputs.round_record.review_policy,
                caused_by_request_id=inputs.round_record.caused_by_request_id,
                caused_by_message_seq=inputs.round_record.caused_by_message_seq,
                base_generation=publish_base_project.generation,
                final_generation=current.generation,
                base_etag=publish_base_etag,
                final_etag=current.etag,
                changes=runtime_changes,
            )

        changeset_store = self._changeset_store(inputs)
        existing_changeset = _read_optional_snapshot(changeset_store)
        if existing_changeset is not None:
            if not _same_changeset(existing_changeset.value, changeset):
                raise _IntegrityProblem(
                    "existing ChangeSet conflicts with recovery result",
                )

        state_store = self._state_store(inputs)
        existing_state = _read_optional_snapshot(state_store)
        new_review_plan: _NewReviewPlan | None = None
        existing_review_update: _ExistingReviewUpdate | None = None
        active_round_id: str | None = None
        accepted = False

        if (
            inputs.round_record.review_policy is ReviewPolicy.REQUIRE_REVIEW
            and not no_change
        ):
            if (
                existing_state is not None
                and existing_state.value.active_round_id is not None
                and existing_state.value.active_round_id
                != inputs.round_record.round_id
            ):
                active_review = AtomicJsonRecordStore(
                    self.store.project_root(inputs.journal.project_id)
                    / "runtime"
                    / "reviews"
                    / f"review-{existing_state.value.active_round_id}"
                    / "review.json",
                    ReviewRecord,
                ).read_or_none()
                if (
                    active_review is not None
                    and active_review.status is ReviewStatus.PENDING
                ):
                    raise _IntegrityProblem(
                        "another Review is still pending for this Project",
                    )
            new_review_plan = self._prepare_new_review(
                inputs,
                current,
                runtime_changes,
            )
            if new_review_plan.value.status is ReviewStatus.PENDING:
                active_round_id = inputs.round_record.round_id
            else:
                accepted = True
        else:
            existing_review_update = self._prepare_existing_review_update(
                inputs,
                current,
                runtime_changes,
                existing_state.value if existing_state is not None else None,
            )
            if existing_review_update is not None:
                if existing_review_update.pending:
                    active_round_id = existing_review_update.value.round_id
                else:
                    accepted = True
            elif inputs.journal.advance_accepted_baseline:
                accepted = True
            elif existing_state is None:
                raise _IntegrityProblem(
                    "cannot preserve accepted baseline without RuntimeProjectState",
                )
            else:
                active_round_id = existing_state.value.active_round_id

        state = _build_runtime_state(
            inputs=inputs,
            current=current,
            existing=(
                existing_state.value if existing_state is not None else None
            ),
            accepted=accepted,
            active_round_id=active_round_id,
        )
        terminal_status = (
            TransactionStatus.NO_CHANGE
            if no_change
            else (
                TransactionStatus.PENDING_REVIEW
                if new_review_plan is not None
                and new_review_plan.value.status is ReviewStatus.PENDING
                else TransactionStatus.COMMITTED
            )
        )
        if inputs.round_record.status not in {
            TransactionStatus.ACTIVE,
            terminal_status,
        }:
            raise _IntegrityProblem(
                f"ChangeRound status cannot be recovered: {inputs.round_record.status}",
            )

        # All existing records are read and checked before the first write.
        if existing_changeset is None:
            created = changeset_store.try_create(changeset)
            if created is None:
                concurrent = changeset_store.read()
                if not _same_changeset(concurrent, changeset):
                    raise _IntegrityProblem(
                        "concurrent ChangeSet conflicts with recovery",
                    )
        aggregate_changeset_store = self._aggregate_changeset_store(inputs)
        if aggregate_changeset_store.path != changeset_store.path:
            aggregate_changeset = aggregate_changeset_store.read_or_none()
            if aggregate_changeset is None:
                aggregate_changeset_store.create(changeset)
            elif (
                not no_change
                and aggregate_changeset.final_generation
                < changeset.final_generation
            ):
                aggregate_changeset_store.write(changeset)
        if new_review_plan is not None and new_review_plan.existing is None:
            created = new_review_plan.store.try_create(new_review_plan.value)
            if created is None:
                concurrent = new_review_plan.store.read()
                _validate_existing_new_review(
                    concurrent,
                    inputs,
                    runtime_changes,
                    expected_candidate_etag=current.etag,
                    minimum_candidate_generation=current.generation,
                )
        if existing_review_update is not None:
            existing_review_update.store.compare_and_swap(
                expected_checksum=existing_review_update.checksum,
                value=existing_review_update.value,
            )
        if inputs.round_record.status is not terminal_status:
            inputs.round_store.compare_and_swap(
                expected_checksum=inputs.round_checksum,
                value=inputs.round_record.model_copy(
                    update={"status": terminal_status, "updated_at": _now()},
                ),
            )
        if inputs.aggregate_round_store.path != inputs.round_store.path:
            aggregate_round = inputs.aggregate_round_store.read_snapshot()
            should_update_aggregate = (
                not no_change
                or aggregate_round.value.status
                in {
                    TransactionStatus.ACTIVE,
                    TransactionStatus.ABORTED,
                }
            )
            if should_update_aggregate:
                inputs.aggregate_round_store.compare_and_swap(
                    expected_checksum=aggregate_round.checksum,
                    value=inputs.round_record.model_copy(
                        update={
                            "status": terminal_status,
                            "created_at": aggregate_round.value.created_at,
                            "updated_at": _now(),
                        },
                    ),
                )
        _update_manual_edit_buffer(self.store, changeset)
        if existing_state is None:
            created = state_store.try_create(state)
            if created is None:
                raise _IntegrityProblem(
                    "RuntimeProjectState appeared during recovery",
                )
        else:
            state_store.compare_and_swap(
                expected_checksum=existing_state.checksum,
                value=state,
            )

        if inputs.journal.state in {
            CommitJournalState.PREPARED,
            CommitJournalState.PROJECT_REPLACED,
        }:
            inputs.journal_store.compare_and_swap(
                expected_checksum=inputs.journal_checksum,
                value=inputs.journal.model_copy(
                    update={
                        "state": CommitJournalState.RUNTIME_FINALIZED,
                        "updated_at": _now(),
                    },
                ),
            )

    def _prepare_new_review(
        self,
        inputs: _RecoveryInputs,
        current: ProjectSnapshot,
        changes: list[ProjectChange],
    ) -> _NewReviewPlan:
        boundary = inputs.round_record.review_boundary
        if boundary is None or not changes:
            raise _IntegrityProblem(
                "review-required recovery lacks boundary or changes",
            )
        store = self._new_review_store(inputs)
        existing = _read_optional_snapshot(store)
        if existing is not None:
            _validate_existing_new_review(
                existing.value,
                inputs,
                changes,
                expected_candidate_etag=current.etag,
                minimum_candidate_generation=current.generation,
            )
            return _NewReviewPlan(
                store=store,
                existing=existing,
                value=existing.value,
            )
        operations = [
            ReviewOperation(
                **change.model_dump(mode="python"),
                operation_id=_review_operation_id(
                    inputs.round_record.round_id,
                    change,
                ),
            )
            for change in changes
        ]
        review = ReviewRecord(
            review_id=f"review-{inputs.round_record.round_id}",
            round_id=inputs.round_record.round_id,
            request_id=boundary.request_id,
            request_message_seq=boundary.request_message_seq,
            interrupted_run_id=boundary.interrupted_run_id,
            baseline_generation=boundary.accepted_generation,
            baseline_etag=boundary.accepted_etag,
            candidate_generation=current.generation,
            candidate_etag=current.etag,
            decision_token=secrets.token_urlsafe(24),
            operations=operations,
        )
        return _NewReviewPlan(store=store, existing=None, value=review)

    def _prepare_existing_review_update(
        self,
        inputs: _RecoveryInputs,
        current: ProjectSnapshot,
        changes: list[ProjectChange],
        state: RuntimeProjectState | None,
    ) -> _ExistingReviewUpdate | None:
        if state is None or not state.active_round_id:
            return None
        store = AtomicJsonRecordStore(
            self.store.project_root(inputs.journal.project_id)
            / "runtime"
            / "reviews"
            / f"review-{state.active_round_id}"
            / "review.json",
            ReviewRecord,
        )
        snapshot = _read_optional_snapshot(store)
        if snapshot is None:
            raise _IntegrityProblem("active Runtime review is missing")
        review = snapshot.value
        if review.status in {ReviewStatus.RESOLVED, ReviewStatus.SUPERSEDED}:
            if any(
                operation.decision is ReviewOperationDecision.PENDING
                for operation in review.operations
            ):
                raise _IntegrityProblem(
                    "resolved active Runtime review still has pending operations",
                )
            if (
                review.candidate_generation != current.generation
                or review.candidate_etag != current.etag
            ):
                raise _IntegrityProblem(
                    "resolved active Runtime review does not match current Project",
                )
            # Crash window: Review reconciliation was durable but state.json
            # still points at it. Treat the durable resolved Review as proof
            # and let the caller clear active_round_id/advance the baseline.
            return _ExistingReviewUpdate(
                store=store,
                checksum=snapshot.checksum,
                value=review,
                pending=False,
            )
        if review.status is not ReviewStatus.PENDING:
            raise _IntegrityProblem(
                "active Runtime review has an invalid status",
            )
        touched = [
            change.json_pointer for change in changes if change.json_pointer
        ]
        operations: list[ReviewOperation] = []
        for operation in review.operations:
            if (
                inputs.round_record.origin is ChangeOrigin.FRONTEND_EDIT
                and operation.decision is ReviewOperationDecision.PENDING
                and operation.json_pointer is not None
                and any(
                    pointers_overlap(operation.json_pointer, pointer)
                    for pointer in touched
                )
            ):
                operation = operation.model_copy(
                    update={
                        "decision": ReviewOperationDecision.SUPERSEDED_BY_USER_EDIT,
                    },
                )
            operations.append(operation)
        pending = any(
            operation.decision is ReviewOperationDecision.PENDING
            for operation in operations
        )
        updated = ReviewRecord.model_validate(
            review.model_copy(
                update={
                    "candidate_generation": current.generation,
                    "candidate_etag": current.etag,
                    "decision_token": secrets.token_urlsafe(24),
                    "status": (
                        ReviewStatus.PENDING
                        if pending
                        else ReviewStatus.RESOLVED
                    ),
                    "operations": operations,
                    "updated_at": _now(),
                },
            ).model_dump(mode="python"),
        )
        return _ExistingReviewUpdate(
            store=store,
            checksum=snapshot.checksum,
            value=updated,
            pending=pending,
        )

    def _changeset_store(
        self,
        inputs: _RecoveryInputs,
    ) -> AtomicJsonRecordStore[RuntimeChangeSet]:
        transaction_store = AtomicJsonRecordStore(
            inputs.transaction_root / "changeset.json",
            RuntimeChangeSet,
        )
        if transaction_store.path.exists():
            return transaction_store
        # Legacy fallback.  New recovery always creates transaction-scoped
        # evidence before touching the mutable Round-level projection.
        if not (inputs.transaction_root / "round.json").exists():
            return AtomicJsonRecordStore(
                self.store.project_root(inputs.journal.project_id)
                / "runtime"
                / "change-rounds"
                / inputs.round_record.round_id
                / "changeset.json",
                RuntimeChangeSet,
            )
        return transaction_store

    def _aggregate_changeset_store(
        self,
        inputs: _RecoveryInputs,
    ) -> AtomicJsonRecordStore[RuntimeChangeSet]:
        return AtomicJsonRecordStore(
            self.store.project_root(inputs.journal.project_id)
            / "runtime"
            / "change-rounds"
            / inputs.round_record.round_id
            / "changeset.json",
            RuntimeChangeSet,
        )

    def _state_store(
        self,
        inputs: _RecoveryInputs,
    ) -> AtomicJsonRecordStore[RuntimeProjectState]:
        return AtomicJsonRecordStore(
            self.store.project_root(inputs.journal.project_id)
            / "runtime"
            / "state.json",
            RuntimeProjectState,
        )

    def _new_review_store(
        self,
        inputs: _RecoveryInputs,
    ) -> AtomicJsonRecordStore[ReviewRecord]:
        return AtomicJsonRecordStore(
            self.store.project_root(inputs.journal.project_id)
            / "runtime"
            / "reviews"
            / f"review-{inputs.round_record.round_id}"
            / "review.json",
            ReviewRecord,
        )


def _replace_journal(
    inputs: _RecoveryInputs,
    snapshot: RecordSnapshot[ProjectCommitJournal],
) -> _RecoveryInputs:
    return _RecoveryInputs(
        journal=snapshot.value,
        journal_checksum=snapshot.checksum,
        journal_store=inputs.journal_store,
        transaction_root=inputs.transaction_root,
        base_data=inputs.base_data,
        base_project=inputs.base_project,
        candidate_data=inputs.candidate_data,
        latest_data=inputs.latest_data,
        latest_project=inputs.latest_project,
        final_data=inputs.final_data,
        final_project=inputs.final_project,
        round_record=inputs.round_record,
        round_checksum=inputs.round_checksum,
        round_store=inputs.round_store,
        aggregate_round_checksum=inputs.aggregate_round_checksum,
        aggregate_round_store=inputs.aggregate_round_store,
    )


def _writer_document(
    project: Project,
    writer: dict[str, Any],
    touched_pointers: list[str],
) -> dict[str, Any]:
    """Reproduce the model dump of the writer that prepared these snapshots.

    The final snapshot is the writer's canonical model dump. A candidate
    predating publication has the same shape except for explicitly requested
    removals. Only fields introduced by the other edition differ here.
    """
    document = project.model_dump(mode="json")
    for field, empty in (
        ("narrative_edges", []),
        ("interactive_presentation", None),
    ):
        if field not in writer and f"/{field}" not in touched_pointers:
            document.pop(field, None)
        elif field not in document:
            # A linear reader accepts only the interactive writer's empty
            # presentation. Its validated source supplies the original shape.
            document[field] = writer.get(field, empty)
    if (
        "name_source" not in writer
        and "/name_source" not in touched_pointers
        and "interactive_presentation" not in writer
    ):
        # The linear writer preceding both provenance and native audio did
        # not serialize these fields, even inside whole-element change values.
        document.pop("name_source", None)
        for timeline in document["timelines"]["items"].values():
            for element in timeline["elements_by_id"].values():
                creation = element["creation"]
                if creation["type"] in {"r2v", "t2v", "i2v"}:
                    creation.pop("generate_audio", None)
    return document


def _diff_base_document(
    diff_semantics: int,
    base_data: dict[str, Any],
    base_project: Project,
    writer: dict[str, Any],
    touched_pointers: list[str],
) -> dict[str, Any]:
    """Base document to diff, matching the journal's recorded semantics.

    A ``DIFF_SEMANTICS_MIGRATED`` journal recorded ``touched_pointers`` and
    business changes against the migrated ``model_dump`` (the representation
    ``candidate.json`` is built from), so recovery replays that.  A legacy
    ``DIFF_SEMANTICS_SOURCE`` journal -- including any persisted before the
    field existed, which default to source -- diffed the raw ``base.json``
    verbatim; replaying it against the ``model_dump`` would resurface a
    load-time repair (e.g. muting an older overlapping narration) as a phantom
    edit and brick an otherwise valid transaction.  See
    ``commit._snapshot_document``.
    """

    if diff_semantics >= DIFF_SEMANTICS_MIGRATED:
        version = writer.get("schema_version")
        if (
            isinstance(version, int)
            and version == base_data.get("schema_version")
            and version < CURRENT_PROJECT_SCHEMA_VERSION
        ):
            # The historical before/after pair has one writer schema. Verify
            # its own pointers and value hashes without inserting v10 defaults.
            return base_data
        return _writer_document(base_project, writer, touched_pointers)
    return base_data


def _diff_latest_document(
    diff_semantics: int,
    latest_data: dict[str, Any] | None,
    latest_project: Project | None,
    writer: dict[str, Any],
) -> dict[str, Any] | None:
    """Pre-publish latest document to diff; see :func:`_diff_base_document`.

    ``None`` when the transaction never prepared a ``latest.json`` snapshot.
    """

    if latest_project is None or latest_data is None:
        return None
    return _diff_base_document(
        diff_semantics,
        latest_data,
        latest_project,
        writer,
        [],
    )


def _business_changes(before: Any, after: Any) -> tuple[JsonChange, ...]:
    """Non-protected changes between two documents of one representation.

    Both sides must be the SAME representation, selected by the journal's
    ``diff_semantics`` via :func:`_diff_base_document` /
    :func:`_diff_latest_document`.  For a ``DIFF_SEMANTICS_MIGRATED`` journal
    that is the normalized ``model_dump`` on both sides, so system
    normalization (defaulted fields, timestamp canonicalisation) and load-time
    repairs never surface as phantom user edits.  For a legacy
    ``DIFF_SEMANTICS_SOURCE`` journal it is the raw persisted source on both
    sides, so recovery replays exactly what the committing boundary recorded.
    Mixing the two -- a migrated base against a raw candidate -- is what
    diverges from the ChangeSet ``commit`` persisted and bricks recovery.
    """

    return tuple(
        change
        for change in diff_json(before, after)
        if not is_protected_pointer(change.pointer)
    )


def _prepared_business_changes(
    inputs: _RecoveryInputs,
) -> tuple[JsonChange, ...]:
    if inputs.latest_project is not None and inputs.final_data is not None:
        return _business_changes(
            _diff_latest_document(
                inputs.journal.diff_semantics,
                inputs.latest_data,
                inputs.latest_project,
                inputs.final_data,
            ),
            inputs.final_data,
        )
    return _business_changes(
        _diff_base_document(
            inputs.journal.diff_semantics,
            inputs.base_data,
            inputs.base_project,
            inputs.candidate_data,
            inputs.journal.touched_pointers,
        ),
        inputs.candidate_data,
    )


def _change_signatures(
    changes: tuple[JsonChange, ...],
) -> tuple[tuple[str, str, str, str], ...]:
    return tuple(
        (change.kind, change.pointer, change.before_hash, change.after_hash)
        for change in changes
    )


def _same_changeset(left: RuntimeChangeSet, right: RuntimeChangeSet) -> bool:
    left_data = left.model_dump(mode="json", exclude={"created_at"})
    right_data = right.model_dump(mode="json", exclude={"created_at"})
    return left_data == right_data


def _validate_changeset_provenance(
    changeset: RuntimeChangeSet,
    round_record: ChangeRoundRecord,
    journal: ProjectCommitJournal,
) -> None:
    """The ChangeSet's own fields against the journal and Round, no snapshots."""

    if (
        changeset.round_id != round_record.round_id
        or changeset.project_id != journal.project_id
        or changeset.origin is not round_record.origin
        or changeset.review_policy is not round_record.review_policy
        or changeset.caused_by_request_id != round_record.caused_by_request_id
        or changeset.caused_by_message_seq
        != round_record.caused_by_message_seq
        or changeset.final_etag != journal.final_etag
    ):
        raise _IntegrityProblem(
            "ChangeSet identity/provenance conflicts with journal",
        )
    if not changeset.changes and changeset.base_etag != changeset.final_etag:
        raise _IntegrityProblem("no-change ChangeSet must use one ETag")


def _validate_changeset_identity(
    changeset: RuntimeChangeSet,
    inputs: _RecoveryInputs,
) -> None:
    _validate_changeset_provenance(
        changeset,
        inputs.round_record,
        inputs.journal,
    )
    if changeset.changes:
        # A stale but field-disjoint candidate may have been merged onto a
        # newer pre-publish Project.  The journal's base_etag is the caller's
        # base, while ChangeSet.base_etag correctly records that newer latest.
        if changeset.base_generation < inputs.base_project.generation:
            raise _IntegrityProblem(
                "ChangeSet base generation precedes journal base",
            )
        if (
            inputs.journal.publish_base_etag is not None
            and changeset.base_etag != inputs.journal.publish_base_etag
        ):
            raise _IntegrityProblem(
                "ChangeSet base ETag conflicts with prepared publication",
            )


def _same_project_changes(
    left: list[ProjectChange],
    right: list[ProjectChange],
) -> bool:
    return [item.model_dump(mode="json") for item in left] == [
        item.model_dump(mode="json") for item in right
    ]


def _terminal_round_status(
    round_record: ChangeRoundRecord,
    *,
    has_changes: bool,
) -> TransactionStatus:
    if not has_changes:
        return TransactionStatus.NO_CHANGE
    if round_record.review_policy is ReviewPolicy.REQUIRE_REVIEW:
        return TransactionStatus.PENDING_REVIEW
    return TransactionStatus.COMMITTED


def _validate_existing_new_review(
    review: ReviewRecord,
    inputs: _RecoveryInputs,
    changes: list[ProjectChange],
    *,
    expected_candidate_etag: str | None = None,
    minimum_candidate_generation: int | None = None,
) -> None:
    boundary = inputs.round_record.review_boundary
    if boundary is None:
        raise _IntegrityProblem("review-required round has no ReviewBoundary")
    if (
        review.review_id != f"review-{inputs.round_record.round_id}"
        or review.round_id != inputs.round_record.round_id
        or review.request_id != boundary.request_id
        or review.request_message_seq != boundary.request_message_seq
        or review.interrupted_run_id != boundary.interrupted_run_id
        or review.baseline_generation != boundary.accepted_generation
        or review.baseline_etag != boundary.accepted_etag
    ):
        raise _IntegrityProblem(
            "Review identity/baseline conflicts with journal",
        )
    if (
        expected_candidate_etag is not None
        and review.candidate_etag != expected_candidate_etag
    ):
        raise _IntegrityProblem(
            "Review candidate ETag conflicts with recovered Project",
        )
    if minimum_candidate_generation is not None:
        if review.candidate_generation < minimum_candidate_generation:
            raise _IntegrityProblem(
                "Review candidate generation precedes its ChangeSet",
            )
        if (
            review.candidate_generation == minimum_candidate_generation
            and review.candidate_etag != inputs.journal.final_etag
        ):
            raise _IntegrityProblem(
                "Review candidate ETag conflicts at final generation",
            )
    # One logical Review Round may contain several immutable transactions.
    # The Review is their net projection, so it may legitimately contain
    # operations from earlier transactions and preserve an earlier before hash.
    # At the exact transaction generation, however, every touched locator must
    # be represented with that transaction's resulting after hash.
    if (
        minimum_candidate_generation is not None
        and review.candidate_generation == minimum_candidate_generation
    ):
        actual_by_locator = {
            (
                operation.json_pointer,
                operation.file_id,
                operation.target_ref,
            ): operation
            for operation in review.operations
        }
        if len(actual_by_locator) != len(review.operations):
            raise _IntegrityProblem(
                "Review contains duplicate operation locators",
            )
        for change in changes:
            locator = (change.json_pointer, change.file_id, change.target_ref)
            operation = actual_by_locator.get(locator)
            if operation is None or operation.after_hash != change.after_hash:
                raise _IntegrityProblem(
                    "Review operations conflict with recovered ChangeSet",
                )


def _build_runtime_state(
    *,
    inputs: _RecoveryInputs,
    current: ProjectSnapshot,
    existing: RuntimeProjectState | None,
    accepted: bool,
    active_round_id: str | None,
) -> RuntimeProjectState:
    if (
        existing is not None
        and existing.last_project_generation > current.generation
    ):
        raise _IntegrityProblem(
            "RuntimeProjectState is ahead of current Project",
        )
    boundary = inputs.round_record.review_boundary
    if accepted:
        accepted_generation = current.generation
        accepted_etag = current.etag
    elif boundary is not None:
        accepted_generation = boundary.accepted_generation
        accepted_etag = boundary.accepted_etag
    elif existing is not None:
        accepted_generation = existing.accepted_generation
        accepted_etag = existing.accepted_etag
    else:
        raise _IntegrityProblem(
            "accepted Project baseline cannot be reconstructed",
        )
    return RuntimeProjectState(
        project_id=inputs.journal.project_id,
        active_session_id=existing.active_session_id if existing else None,
        active_goal_id=existing.active_goal_id if existing else None,
        active_round_id=active_round_id,
        last_project_generation=current.generation,
        last_project_etag=current.etag,
        accepted_generation=accepted_generation,
        accepted_etag=accepted_etag,
        sync_status=SyncStatus.HEALTHY,
    )


def _read_optional_snapshot(
    store: AtomicJsonRecordStore[T],
) -> RecordSnapshot[T] | None:
    try:
        return store.read_snapshot()
    except RecordNotFoundError:
        return None


def _now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "CreatorRecoveryReport",
    "ProjectCommitRecoveryCoordinator",
    "ProjectRecoveryIntegrityError",
    "ProjectRecoveryReport",
    "RecoveryAction",
    "TransactionRecoveryOutcome",
]
