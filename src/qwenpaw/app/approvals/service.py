# -*- coding: utf-8 -*-
"""Approval service for sensitive tool execution.

The ``ApprovalService`` is the single central store for pending and completed
approval records. Decisions can arrive from chat control commands, the
authenticated Console API, or ACP permission prompts; identity policy is
enforced here so every resolution surface shares the same boundary.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from ...constant import TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS
from ...security.tool_guard.approval import ApprovalDecision, ApprovalScope
from ...utils.io_utils import run_async_to_completion
from .models import ApprovalRequestSummary
from ...plugins._events import approval_changed as _sdk_approval_changed

if TYPE_CHECKING:
    from ...security.tool_guard.models import ToolGuardResult

logger = logging.getLogger(__name__)

_GC_MAX_AGE_SECONDS = 3600.0
_GC_MAX_COMPLETED = 500
_GC_PENDING_MAX_AGE_SECONDS = 1800.0
_GC_MAX_PENDING = 200


class ApprovalIdentityPolicy(str, Enum):
    """Identity boundary applied when an approval is resolved.

    ``AGENT`` preserves the established tool/subagent delegation model.
    ``EXACT_REQUESTER`` is for user-triggered side effects: the resolver must
    match every request identity field, unless it is explicitly an admin.
    """

    AGENT = "agent"
    EXACT_REQUESTER = "exact_requester"


@dataclass(frozen=True)
class ApprovalActor:
    """Identity of the caller attempting to resolve an approval."""

    session_id: str
    root_session_id: str
    user_id: str
    channel: str
    agent_id: str
    is_admin: bool = False


class ApprovalIdentityMismatchError(PermissionError):
    """Raised when a caller crosses an approval's identity boundary."""


# ------------------------------------------------------------------
# Data model
# ------------------------------------------------------------------


@dataclass
class PendingApproval:
    """In-memory record for one pending approval."""

    request_id: str
    session_id: str
    root_session_id: str  # Root session for cross-session approval routing
    owner_agent_id: str  # Conversation owner/root agent
    user_id: str
    channel: str
    agent_id: str  # Which agent is requesting approval
    tool_name: str
    created_at: float
    future: asyncio.Future[ApprovalDecision]
    timeout_seconds: float = 300.0  # Approval timeout in seconds
    status: str = "pending"
    resolved_at: float | None = None
    result_summary: str = ""
    findings_count: int = 0
    severity: str = "medium"  # For frontend display
    extra: dict[str, Any] = field(default_factory=dict)
    # Resolution authorization. Most existing tool approvals are agent-scoped;
    # direct user-triggered side effects can opt into exact requester matching.
    identity_policy: ApprovalIdentityPolicy = ApprovalIdentityPolicy.AGENT
    # How widely the approved call should be remembered (EXACT vs SIMILAR).
    # Set by ``resolve_request`` from the approve path; ``None`` means the
    # caller didn't choose (IM channels, CLI, non-governance paths) and is
    # treated as EXACT by the governance consumer. Only meaningful when the
    # decision is APPROVED.
    scope: ApprovalScope | None = None

    # Spawned agents run under their own user and channel. Only the
    # originating chat may withdraw their approvals as a group.
    root_actor: tuple[str, str] | None = None
    root_run_id: str | None = None

    @property
    def tool_call_key(self) -> tuple[str, ...] | None:
        call = self.extra.get("tool_call")
        if (
            not self.session_id
            or not isinstance(call, dict)
            or not call.get("id")
        ):
            return None
        return (
            self.owner_agent_id,
            self.root_session_id,
            self.agent_id,
            self.session_id,
            self.channel,
            self.user_id,
            call["id"],
        )


def _is_spawn_child_approval(pending: PendingApproval) -> bool:
    """Return whether this approval belongs to a same-agent spawned child."""
    return bool(
        pending.extra.get("_spawn_subagent")
        and pending.agent_id == pending.owner_agent_id
        and pending.session_id != pending.root_session_id
        and pending.root_session_id,
    )


# ------------------------------------------------------------------
# Service
# ------------------------------------------------------------------


class ApprovalService:
    """Global singleton approval service.

    Manages approval requests across sessions and agents and applies their
    identity policy atomically when any supported surface resolves them.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._pending: dict[str, PendingApproval] = {}
        self._channel_managers: dict[str, Any] = {}

    def set_channel_manager(
        self,
        channel_manager: Any,
        agent_id: str = "default",
    ) -> None:
        """Register an agent's channel manager for spawned-child routing."""
        self._channel_managers[agent_id] = channel_manager

    async def _notify_channel(
        self,
        pending: PendingApproval,
        channel_body: str,
    ) -> None:
        """Fire-and-forget: push approval notification to channel."""
        if not pending.channel or pending.channel == "console":
            return
        is_spawn_child = _is_spawn_child_approval(pending)
        try:
            channel_instance = (pending.extra or {}).get("_channel_instance")
            if is_spawn_child:
                channel_manager = self._channel_managers.get(pending.agent_id)
                if channel_manager is None:
                    return
                channel_instance = await channel_manager.get_channel(
                    pending.channel,
                )
            if channel_instance is None:
                return
            channel_meta = (pending.extra or {}).get("channel_meta")
            delivery_session_id = (
                pending.root_session_id
                if is_spawn_child
                else pending.session_id
            )
            await channel_instance.send_approval_notification(
                session_id=delivery_session_id,
                user_id=pending.user_id,
                request_id=pending.request_id,
                tool_name=pending.tool_name,
                severity=pending.severity,
                result_summary=channel_body,
                channel_meta=channel_meta,
            )
        except Exception:
            logger.warning(
                "Failed to push approval notification: request_id=%s",
                pending.request_id[:8],
                exc_info=True,
            )

    # ------------------------------------------------------------------
    # Core approval lifecycle
    # ------------------------------------------------------------------

    async def create_pending(
        self,
        *,
        session_id: str,
        root_session_id: str,
        owner_agent_id: str,
        user_id: str,
        channel: str,
        agent_id: str,
        tool_name: str,
        result: "ToolGuardResult",
        timeout_seconds: float = TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS,
        extra: dict[str, Any] | None = None,
        identity_policy: ApprovalIdentityPolicy = ApprovalIdentityPolicy.AGENT,
    ) -> PendingApproval:
        """Create a pending approval record and return it."""
        from ...security.tool_guard.approval import (
            format_channel_approval_body,
            format_findings_summary,
        )

        request_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()

        pending = PendingApproval(
            request_id=request_id,
            session_id=session_id,
            root_session_id=root_session_id,
            owner_agent_id=owner_agent_id,
            user_id=user_id,
            channel=channel,
            agent_id=agent_id,
            tool_name=tool_name,
            created_at=time.time(),
            future=loop.create_future(),
            timeout_seconds=timeout_seconds,
            result_summary=format_findings_summary(result),
            findings_count=result.findings_count,
            severity=result.max_severity.value,
            extra=dict(extra or {}),
            identity_policy=identity_policy,
        )

        await self._register(pending)

        logger.info(
            "Approval pending created: request_id=%s agent_id=%s tool=%s "
            "severity=%s session=%s root=%s",
            request_id[:8],
            agent_id,
            tool_name,
            pending.severity,
            session_id[:8],
            root_session_id[:8],
        )

        if (
            channel
            and channel != "console"
            and (
                (extra or {}).get("_channel_instance")
                or _is_spawn_child_approval(pending)
            )
        ):
            channel_body = format_channel_approval_body(result)
            asyncio.create_task(
                self._notify_channel(pending, channel_body),
                name=f"approval-notify-{request_id[:8]}",
            )

        return pending

    async def create_pending_summary(
        self,
        *,
        session_id: str,
        root_session_id: str,
        owner_agent_id: str,
        user_id: str,
        channel: str,
        agent_id: str,
        summary: ApprovalRequestSummary,
        timeout_seconds: float = TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS,
        extra: dict[str, Any] | None = None,
        identity_policy: ApprovalIdentityPolicy = ApprovalIdentityPolicy.AGENT,
    ) -> PendingApproval:
        """Create a pending approval from a generic summary."""
        request_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        merged_extra = {
            "source_type": summary.source_type,
            **summary.payload,
            **dict(extra or {}),
        }
        pending = PendingApproval(
            request_id=request_id,
            session_id=session_id,
            root_session_id=root_session_id,
            owner_agent_id=owner_agent_id,
            user_id=user_id,
            channel=channel,
            agent_id=agent_id,
            tool_name=summary.name,
            created_at=time.time(),
            future=loop.create_future(),
            timeout_seconds=timeout_seconds,
            result_summary=summary.result_summary,
            findings_count=summary.findings_count,
            severity=summary.severity,
            extra=merged_extra,
            identity_policy=identity_policy,
        )
        await self._register(pending)
        logger.info(
            "Generic approval pending created: request_id=%s agent_id=%s "
            "name=%s source=%s session=%s root=%s",
            request_id[:8],
            agent_id,
            summary.name,
            summary.source_type,
            session_id[:8],
            root_session_id[:8],
        )

        if (
            channel
            and channel != "console"
            and (
                (extra or {}).get("_channel_instance")
                or _is_spawn_child_approval(pending)
            )
        ):
            asyncio.create_task(
                self._notify_channel(pending, pending.result_summary),
                name=f"approval-notify-{request_id[:8]}",
            )

        return pending

    async def resolve_request(
        self,
        request_id: str,
        decision: ApprovalDecision,
        scope: ApprovalScope | None = None,
        *,
        actor: ApprovalActor | None = None,
    ) -> PendingApproval | None:
        """Resolve pending approval by setting Future result.

        Args:
            scope: how widely an APPROVED call should be remembered
                (ONCE, EXACT or SIMILAR). Stashed on ``pending.scope`` so the
                governance consumer can pick the rule target. ``None`` is
                treated as EXACT. Ignored for non-APPROVED decisions.
            actor: caller identity used by policies stricter than ``AGENT``.
                Exact-requester approvals reject missing or mismatched actors.
                Automatic timeout resolution is the only actor-free exception.

        Returns None if another resolver won or the request expired.
        Expired requests resolve to TIMEOUT even when an approval arrives.
        """
        async with self._lock:
            pending = self._pending.get(request_id)
            if pending is None:
                logger.warning(
                    "Approval request %s not found (already resolved?)",
                    request_id[:8],
                )
                return None

            if (
                pending.identity_policy
                == ApprovalIdentityPolicy.EXACT_REQUESTER
                and decision != ApprovalDecision.TIMEOUT
                and not self.actor_can_resolve(pending, actor)
            ):
                raise ApprovalIdentityMismatchError(
                    "approval caller does not match the original requester",
                )

            expired = (
                time.time() >= pending.created_at + pending.timeout_seconds
            )
            if expired:
                decision = ApprovalDecision.TIMEOUT
                scope = None

            self._pending.pop(request_id)
            pending.status = decision.value
            pending.resolved_at = time.time()
            pending.scope = scope

        # Set Future result outside lock
        if not pending.future.done():
            pending.future.set_result(decision)
        _sdk_approval_changed(pending)

        logger.info(
            "Approval request %s resolved: decision=%s scope=%s tool=%s",
            request_id[:8],
            decision.value,
            scope.value if scope else "exact(default)",
            pending.tool_name,
        )

        return None if expired else pending

    @staticmethod
    def actor_can_resolve(
        pending: PendingApproval,
        actor: ApprovalActor | None,
    ) -> bool:
        """Return whether ``actor`` may resolve ``pending``.

        Agent-scoped approvals retain their existing resolver behavior. Exact
        approvals require the original request identity unless an admin is
        represented explicitly.
        """
        if pending.identity_policy == ApprovalIdentityPolicy.AGENT:
            return actor is None or actor.agent_id == pending.agent_id
        if actor is None:
            return False
        if actor.is_admin:
            return True
        return (
            actor.agent_id == pending.agent_id
            and actor.user_id == pending.user_id
            and actor.channel == pending.channel
            and actor.session_id == pending.session_id
            and actor.root_session_id == pending.root_session_id
        )

    async def get_request(self, request_id: str) -> PendingApproval | None:
        """Get a pending request by id."""
        async with self._lock:
            return self._pending.get(request_id)

    async def get_pending_by_session(
        self,
        session_id: str,
    ) -> PendingApproval | None:
        """Return the next pending approval for *session_id* (FIFO).

        Pending approvals are consumed in creation order, so repeated
        ``/approve`` inputs walk the queue from oldest to newest.
        """
        async with self._lock:
            for pending in self._pending.values():
                if (
                    pending.session_id == session_id
                    and pending.status == "pending"
                ):
                    return pending
        return None

    async def get_all_pending_by_session(
        self,
        session_id: str,
    ) -> list[PendingApproval]:
        """Return all pending approvals for *session_id* (FIFO order)."""
        async with self._lock:
            return [
                p
                for p in self._pending.values()
                if p.session_id == session_id and p.status == "pending"
            ]

    async def list_pending_by_session(
        self,
        session_id: str,
        include_subagents: bool = True,  # pylint: disable=unused-argument
    ) -> list[PendingApproval]:
        """List all pending approvals for a session (FIFO order).

        Args:
            session_id: Session ID to filter
            include_subagents: If False, exclude sub-agent approvals (future)

        Returns:
            List of pending approvals sorted by creation time
        """
        async with self._lock:
            result = [
                p
                for p in self._pending.values()
                if p.session_id == session_id and p.status == "pending"
            ]
            return sorted(result, key=lambda p: p.created_at)

    async def get_pending_by_root_session(
        self,
        root_session_id: str,
    ) -> list[PendingApproval]:
        """Get all pending approvals for root session and its children.

        Args:
            root_session_id: Root session ID

        Returns:
            List of pending approvals sorted by creation time (FIFO)
        """
        async with self._lock:
            result = [
                p
                for p in self._pending.values()
                if p.root_session_id == root_session_id
                and p.status == "pending"
            ]
            return sorted(result, key=lambda p: p.created_at)

    async def get_all_pending_by_agent(
        self,
        agent_id: str,
    ) -> list[PendingApproval]:
        """Get all pending approvals for an agent (across all sessions).

        Used by /approval list --all command.

        Args:
            agent_id: Agent ID

        Returns:
            List of pending approvals sorted by creation time (FIFO)
        """
        async with self._lock:
            result = [
                p
                for p in self._pending.values()
                if p.agent_id == agent_id and p.status == "pending"
            ]
            return sorted(result, key=lambda p: p.created_at)

    async def wait_for_owned_approval(
        self,
        pending: PendingApproval,
    ) -> ApprovalDecision:
        """Withdraw this operation's prompt if its requester is cancelled.

        Only the creating operation owns the prompt. Observers may disconnect
        independently while waiting via wait_for_approval.
        """
        try:
            return await self.wait_for_approval(
                pending,
                pending.timeout_seconds,
            )
        except asyncio.CancelledError:
            await run_async_to_completion(
                self.cancel_request(
                    pending.request_id,
                    actor=ApprovalActor(
                        pending.session_id,
                        pending.root_session_id,
                        pending.user_id,
                        pending.channel,
                        pending.agent_id,
                    ),
                ),
            )
            raise

    async def wait_for_approval(
        self,
        request_id: str | PendingApproval,
        timeout_seconds: float,
    ) -> ApprovalDecision:
        """Block and wait for approval decision with timeout.

        Args:
            request_id: Request ID or the record returned when created.
            timeout_seconds: Maximum wait time in seconds

        Returns:
            ApprovalDecision (APPROVED/DENIED/TIMEOUT)

        Raises:
            ValueError: If request_id not found
        """
        if isinstance(request_id, PendingApproval):
            # Retain decisions resolved before the consumer starts waiting.
            pending = request_id
        else:
            async with self._lock:
                pending = self._pending.get(request_id)

        if pending is None:
            raise ValueError(f"Approval request {request_id} not found")

        try:
            decision = await asyncio.wait_for(
                asyncio.shield(pending.future),
                timeout=max(
                    0.0,
                    min(
                        timeout_seconds,
                        pending.created_at
                        + pending.timeout_seconds
                        - time.time(),
                    ),
                ),
            )
        except asyncio.TimeoutError:
            await self.resolve_request(
                pending.request_id,
                ApprovalDecision.TIMEOUT,
            )
            # A response may have won the race with this waiter's timeout.
            decision = pending.future.result()

        return decision

    async def _register(self, pending: PendingApproval) -> None:
        """Replace replayed approvals atomically within one task tree."""
        from ..agent_context import get_current_approval_route

        route = get_current_approval_route() or {}
        if route.get("root_session_id") == pending.root_session_id:
            pending.root_run_id = route.get("root_run_id")
            if _is_spawn_child_approval(pending):
                pending.root_actor = (
                    route.get("user_id") or "",
                    route.get("channel") or "",
                )
        key = pending.tool_call_key
        async with self._lock:
            if key is not None:
                stale = [
                    p
                    for p in self._pending.values()
                    if p.status == "pending" and p.tool_call_key == key
                ]
                for old in stale:
                    self._pending.pop(old.request_id)
                    if not old.future.done():
                        old.future.set_result(ApprovalDecision.TIMEOUT)
                    old.status = "superseded"
                    old.resolved_at = time.time()
                    _sdk_approval_changed(old)
            self._pending[pending.request_id] = pending
            self._gc_pending_locked()
            _sdk_approval_changed(pending)

    async def cancel_request(
        self,
        request_id: str,
        *,
        actor: ApprovalActor,
    ) -> bool:
        """Cancel one owned pending request without affecting sibling calls."""
        async with self._lock:
            pending = self._pending.get(request_id)
            if pending is None or pending.status != "pending":
                return False
            if not self.actor_can_resolve(pending, actor):
                raise ApprovalIdentityMismatchError(
                    "approval caller does not match the original requester",
                )
            self._pending.pop(request_id)
            if not pending.future.done():
                pending.future.set_result(ApprovalDecision.DENIED)
            pending.status = "cancelled"
            pending.resolved_at = time.time()
            _sdk_approval_changed(pending)
            return True

    async def cancel_all_pending_by_root_session(
        self,
        root_session_id: str,
    ) -> int:
        """Legacy entry point wrapped by installed desktop Pet plugins."""
        return await self.cancel_pending_for_owner(root_session_id, None)

    async def cancel_pending_for_owner(
        self,
        root_session_id: str,
        owner_agent_id: str | None,
        user_id: str | None = None,
        channel: str | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
    ) -> int:
        """A parent stops its tree. A child can only stop its own prompts."""

        def matches(p):
            if session_id and session_id != root_session_id:
                if p.session_id != session_id:
                    return False
                user, source = p.user_id, p.channel
            else:
                if run_id and p.root_run_id and run_id != p.root_run_id:
                    return False
                user, source = p.root_actor or (p.user_id, p.channel)
            return (user_id is None or user == user_id) and (
                channel is None or source == channel
            )

        now = time.time()
        cancelled = 0
        async with self._lock:
            to_cancel = [
                k
                for k, p in self._pending.items()
                if p.root_session_id == root_session_id
                and (
                    owner_agent_id is None
                    or p.owner_agent_id == owner_agent_id
                )
                and matches(p)
                and p.status == "pending"
            ]
            for k in to_cancel:
                pending = self._pending.pop(k)
                if not pending.future.done():
                    pending.future.set_result(ApprovalDecision.DENIED)
                pending.status = "cancelled"
                pending.resolved_at = now
                _sdk_approval_changed(pending)
                cancelled += 1
        if cancelled:
            logger.info(
                "Cancelled %d pending approval(s) for root session %s",
                cancelled,
                (
                    root_session_id[:8]
                    if len(root_session_id) >= 8
                    else root_session_id
                ),
            )
        return cancelled

    # ------------------------------------------------------------------
    # Garbage collection
    # ------------------------------------------------------------------

    def _gc_pending_locked(self) -> None:
        """Evict stale pending records whose futures were never resolved.

        Caller must hold ``_lock``.
        """
        now = time.time()
        expired = [
            k
            for k, v in self._pending.items()
            if now - v.created_at > _GC_PENDING_MAX_AGE_SECONDS
        ]
        for k in expired:
            pending = self._pending.pop(k)
            if not pending.future.done():
                pending.future.set_result(ApprovalDecision.TIMEOUT)
            pending.status = "timeout"
            pending.resolved_at = now
            _sdk_approval_changed(pending)

        overflow = len(self._pending) - _GC_MAX_PENDING
        if overflow <= 0:
            return
        ordered = sorted(
            self._pending.items(),
            key=lambda item: item[1].created_at,
        )
        for key, pending in ordered[:overflow]:
            del self._pending[key]
            if not pending.future.done():
                pending.future.set_result(ApprovalDecision.TIMEOUT)
            pending.status = "timeout"
            pending.resolved_at = now
            _sdk_approval_changed(pending)


# ------------------------------------------------------------------
# Singleton
# ------------------------------------------------------------------

_approval_service: ApprovalService | None = None


def get_approval_service() -> ApprovalService:
    """Return the process-wide approval service singleton."""
    global _approval_service
    if _approval_service is None:
        _approval_service = ApprovalService()
    return _approval_service
