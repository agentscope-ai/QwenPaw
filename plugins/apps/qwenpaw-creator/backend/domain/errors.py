# -*- coding: utf-8 -*-
"""Typed domain failures mapped to structured HTTP errors by the API layer."""

from __future__ import annotations


class CreatorError(Exception):
    status_code = 400
    code = "CREATOR_ERROR"
    retryable = False

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(CreatorError):
    status_code = 404
    code = "NOT_FOUND"


class ConflictError(CreatorError):
    status_code = 409
    code = "CONFLICT"
    retryable = True


class ReviewPendingError(ConflictError):
    """Normal pause while a generated artifact awaits user review."""

    code = "WAITING_REVIEW"
    retryable = False


class PhaseConflictError(ConflictError):
    code = "PHASE_CONFLICT"


class CasConflictError(ConflictError):
    code = "CAS_CONFLICT"


class SourceAssetInUseError(ConflictError):
    """One source asset version is still referenced by timeline content.

    ``details["timelineReferences"]`` holds one structured record per
    reference (timeline/element names, ref kind, whether a force delete can
    detach it) so the caller can name the shot instead of parsing internal
    ids out of the English message.
    """

    code = "ASSET_IN_USE"
    retryable = False


class PermissionDeniedError(CreatorError):
    status_code = 403
    code = "PERMISSION_DENIED"


class ValidationError(CreatorError):
    status_code = 422
    code = "VALIDATION_ERROR"


class BadRequestError(CreatorError):
    status_code = 400
    code = "BAD_REQUEST"


class StorageIntegrityError(CreatorError):
    status_code = 503
    code = "STORAGE_INTEGRITY_ERROR"


class RuntimeBusyError(CreatorError):
    """A short Runtime transition could not acquire its coordination lock."""

    status_code = 503
    code = "RUNTIME_LOCK_TIMEOUT"
    retryable = True


class RuntimePreparingError(CreatorError):
    """The Runtime is still booting; the caller should retry, not hang.

    Startup recovery scans every Project before the first request can be
    answered honestly.  Blocking a request on that scan made the console sit on
    a dead socket for minutes, which reads as a broken plugin rather than a
    busy one.
    """

    status_code = 503
    code = "RUNTIME_PREPARING"
    retryable = True


class RuntimeRecoveryFailedError(CreatorError):
    """Boot-time Project/Review recovery failed; the runtime stays degraded.

    Unlike RUNTIME_PREPARING this is not retryable: the on-disk Projects could
    not be converged, so requests must fail loudly with the real cause instead
    of pretending the runtime is merely busy.  The plugin stays active so the
    deployment readiness probe (``/version``) keeps answering 200; only the
    business routes that need the recovered runtime report this.
    """

    status_code = 503
    code = "RUNTIME_RECOVERY_FAILED"
    retryable = False
