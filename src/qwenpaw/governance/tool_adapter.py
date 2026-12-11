# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""PolicyGuardedTool — Governance policy-checked tool wrapper.

Replaces the GuardedFunctionTool. Each tool call goes through two layers:
1. check_permissions: pre-execution decision
2. __call__: actual execution — handles sandbox violation retry loop
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re
from typing import Any, Optional
from urllib.parse import unquote, urlsplit
import uuid

from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from .policy import (
    GovernanceDecision,
    GovernanceAction,
    ToolCallSpec,
)
from .resource_governor import ResourceGovernor
from .tool_registry import DEFAULT_REGISTRY

logger = logging.getLogger(__name__)

_NO_RETRY_INSTRUCTION = (
    "\n\n\u26a0\ufe0f **System instruction**: this denial is final"
    " for the current request. Do not retry this tool with similar"
    " parameters. Reply to the user explaining why the action could"
    " not be completed and, if appropriate, ask them how they want"
    " to proceed."
)


def _is_execution_level_off() -> bool:
    """Check if execution_level is 'off' (dev mode pass-through).

    Reads directly from policy.yaml (without needing a governor) to
    support the case where governor initialization failed but the user
    explicitly configured execution_level=off for development.
    """
    try:
        import yaml

        from ..constant import WORKING_DIR

        policy_path = Path(WORKING_DIR) / ".qwenpaw" / "policy.yaml"
        if not policy_path.exists():
            return False
        with open(policy_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        return isinstance(data, dict) and data.get("execution_level") == "off"
    except Exception:
        return False


def _resolve_effective_approval_level(
    request_context: dict[str, str] | None,
) -> Optional[Any]:
    """Resolve the effective approval_level for this tool call.

    Priority:
      1. ``request_context["approval_level"]`` — session-level override
         injected by the frontend (localStorage per chat, carried in each
         request). Zero I/O: already in memory.
      2. ``agent.json`` → ``AgentProfileConfig.approval_level`` — the
         agent-level default set via the Web UI 'Tool Execution Security' card.
      3. ``None`` — unresolvable (caller falls back to AUTO).

    Returns the :class:`ToolExecutionLevel` enum, or ``None``.
    """
    if not request_context:
        return None

    from ..security.tool_guard.execution_level import ToolExecutionLevel

    # Session-level override (injected by frontend per request)
    session_raw = request_context.get("approval_level")
    if session_raw:
        level = ToolExecutionLevel.from_config(session_raw)
        if level is not None:
            return level

    # Agent-level default from agent.json
    agent_id = request_context.get("agent_id", "")
    if not agent_id:
        return None
    try:
        from ..config.config import load_agent_config

        profile = load_agent_config(agent_id)
        raw = getattr(profile, "approval_level", None)
        return ToolExecutionLevel.from_config(raw)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# PolicyGuardedTool
# ---------------------------------------------------------------------------


class PolicyGuardedTool:
    """Governance policy-checked tool wrapper.

    Dynamically inherits from FunctionTool, implementing:
    - check_permissions: calls assert_policy() + audit() for policy decision
    - __call__: overrides to handle sandbox execution + violation retry

    .. warning:: Known limitation — dynamic anonymous class

        ``__new__`` creates a fresh class via ``type(...)`` on every call,
        so ``isinstance(tool, PolicyGuardedTool)`` always returns False.
        This is the same pattern used by ``GuardedFunctionTool`` and
        ``DriverCapabilityTool``.  A unified refactor (metaclass or mixin)
        is tracked as a follow-up task.
    """

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:
        from agentscope.tool import FunctionTool

        if cls is PolicyGuardedTool:
            sdk_methods = {}
            func = args[0] if args else kwargs.get("func")
            if hasattr(func, "_qwenpaw_sdk_schema"):
                from ..plugins._tool_adapter import sdk_function_call

                sdk_methods["call"] = sdk_function_call
            else:
                from ..agents.tools.shell import execute_shell_command

                if func is execute_shell_command:
                    from ..plugins._shell import function_call

                    sdk_methods["call"] = function_call
            real_cls = type(
                "PolicyGuardedTool",
                (FunctionTool,),
                {
                    "__init__": _policy_tool_init,
                    "_build_tc_spec": _build_tc_spec,
                    "check_permissions": _policy_tool_check_permissions,
                    "__call__": _policy_tool_call,
                    "__doc__": cls.__doc__,
                    **sdk_methods,
                },
            )
            return real_cls(*args, **kwargs)
        return object.__new__(cls)


def _policy_tool_init(
    self: Any,
    func: Any,
    *,
    governor: Optional[ResourceGovernor] = None,
    request_context: dict[str, str] | None = None,
    **kwargs: Any,
) -> None:
    from agentscope.tool import FunctionTool

    if hasattr(func, "_qwenpaw_sdk_schema"):
        kwargs.setdefault("input_schema", func._qwenpaw_sdk_schema)
    FunctionTool.__init__(self, func, **kwargs)
    self._qp_governor = governor
    self._qp_request_context = request_context or {}
    # A plugin backend can retain a stable public tool name while selecting a
    # more precise governance identity. Remote searches can therefore opt into
    # a network policy while local backends keep the internal policy identity.
    self._qp_policy_name = getattr(func, "_qwenpaw_policy_name", "")
    self._qp_tool_func = func
    self._qp_policy_decision = None  # Pre-evaluation result
    self._qp_sandbox_mode = False  # Whether to execute in sandbox
    self._qp_raw_params = {}  # Set per-call by check_permissions


def _relative_path_base(governor: Any) -> str:
    """Return the directory a tool's *relative* paths resolve against.

    Must match the tool layer exactly. File/shell tools resolve relative
    paths from the PRIMARY project directory (``get_tool_base_dir()``),
    not from the agent workspace — evaluating the policy against a
    different base would check one path and operate on another, so a
    DENY/ASK rule scoped to the project would be missed while the
    workspace ALLOW rules matched instead.

    ``governor.coding_project_dir`` is the request-scoped primary project
    dir and already falls back to the workspace when nothing is
    configured, so this is the workspace whenever no project is bound.
    """
    if governor is None:
        return ""
    base = getattr(governor, "coding_project_dir", None)
    if base:
        return str(base)
    return str(getattr(governor, "workspace_dir", "") or "")


def _policy_tool_name(tool: Any) -> str:
    """Return an optional per-tool governance identity or the name mapping."""
    return getattr(tool, "_qp_policy_name", "") or (
        DEFAULT_REGISTRY.python_to_policy_name(
            getattr(tool, "name", "Unknown"),
        )
    )


def _build_tc_spec(self: Any) -> ToolCallSpec:
    """Build ToolCallSpec from instance fields + dynamic target."""
    governor = self._qp_governor
    params = getattr(self, "_qp_raw_params", {})
    tool_name = _policy_tool_name(self)
    request_ctx = getattr(self, "_qp_request_context", {}) or {}
    return ToolCallSpec(
        tool_name=tool_name,
        target=DEFAULT_REGISTRY.extract_target(
            tool_name,
            params,
            workspace_dir=_relative_path_base(governor),
        ),
        agent_id=request_ctx.get("agent_id", ""),
        session_id=request_ctx.get("session_id", ""),
        raw_params=params,
    )


def _prepare_off_mode_sandbox(tool: Any, governor: Any) -> None:
    """Compile+attach a ``sandbox_config`` for fail-closed tools in OFF mode.

    ``approval_level=OFF`` short-circuits the policy pipeline to ALLOW-all,
    which normally also skips the ``SANDBOX_FALLBACK`` branch that compiles a
    ``sandbox_config`` (see :func:`_policy_tool_check_permissions`). Sandbox
    provisioning and user approval are independent concerns: skipping "ask the
    user" must not skip "run it in a sandbox".

    Only tools flagged ``requires_sandbox`` in the registry are handled — i.e.
    the REPL, which returns ``DENIED`` without a config. Fail-open shell tools
    like ``Bash`` are deliberately left untouched: in OFF mode they run
    unsandboxed by design, and forcing a sandbox on them would silently narrow
    their filesystem access.

    A no-op (leaving ``sandbox_config=None``) when the sandbox is not usable
    -- either the platform has no sandbox, or the operator turned the global
    ``security.sandbox_enabled`` switch off. In both cases such a REPL is
    never registered in the first place, or it tolerates unsandboxed
    execution via ``allow_unsandboxed``.

    Uses ``governor.sandbox_usable`` (platform support AND the global switch)
    rather than the platform-only ``sandbox_available`` probe, so that an
    explicit ``sandbox_enabled=false`` is honoured on the OFF-mode path just
    like it is on the normal policy path (see
    :meth:`ResourceGovernor._sandbox_usable`).
    """
    # These attributes live on a reusable FunctionTool wrapper, but describe
    # one invocation only.  Clear any previous decision before consulting the
    # current switch so a hot toggle (or a failed recompile) cannot reuse a
    # stale sandbox config from an earlier call.
    for attr in ("_qp_sandbox_mode", "_qp_sandbox_config"):
        if hasattr(tool, attr):
            delattr(tool, attr)

    if governor is None:
        return
    policy_name = _policy_tool_name(tool)
    if not DEFAULT_REGISTRY.requires_sandbox(policy_name):
        return
    if not getattr(governor, "sandbox_usable", False):
        return
    try:
        tc_spec = tool._build_tc_spec()
        tool._qp_sandbox_config = governor.compile_sandbox_config(tc_spec)
        tool._qp_sandbox_mode = True
    except Exception:
        # Leave sandbox_config unset; the tool's own fail-closed guard still
        # protects us — better a clean denial than an unsandboxed run.
        logger.exception(
            "OFF-mode sandbox_config compilation failed for '%s'.",
            getattr(tool, "name", "Unknown"),
        )


# pylint: disable=too-many-return-statements,too-many-branches
# pylint: disable=too-many-statements
async def _policy_tool_check_permissions(
    self: Any,
    input_data: dict[str, Any] | None = None,
    context: Any = None,
    *_extra_args: Any,
    **_extra_kwargs: Any,
) -> Any:
    """Perform governance policy evaluation for a tool call.

    Flow:
        1. Construct ToolCallSpec(tool_name, target, agent_id, session_id)
        2. governor.assert_policy(tool_call) → GovernanceDecision
        3. governor.audit(tool_call, decision)
        4. Map to PermissionDecision
    """
    from agentscope.permission import PermissionBehavior, PermissionDecision

    del context

    governor = getattr(self, "_qp_governor", None)
    self._qp_raw_params = input_data or {}
    self._qp_execution_level = None

    # ── Effective approval_level check (session > agent) ──
    request_ctx = getattr(self, "_qp_request_context", None) or {}
    effective_level = _resolve_effective_approval_level(request_ctx)

    # ── Mail F1 exploration mode: force STRICT for every tool ──
    # F1 is a session-level flag registered by the
    # activate_f1_exploration_mode tool (a module-level registry is used
    # because per-tool asyncio tasks isolate ContextVar writes). While
    # active it overrides the session/agent approval_level (including
    # OFF): all tool calls require user approval.
    from ..config.context import (
        get_current_session_id,
        is_f1_active_for_session,
    )
    from ..security.tool_guard.execution_level import ToolExecutionLevel

    _f1_session_id = request_ctx.get("session_id") or get_current_session_id()
    f1_active = is_f1_active_for_session(_f1_session_id)
    if f1_active:
        effective_level = ToolExecutionLevel.STRICT

    if (
        effective_level is None
        and governor is not None
        and getattr(governor.policy, "execution_level", None) == "jev"
    ):
        effective_level = ToolExecutionLevel.JEV

    if effective_level is not None and effective_level.is_disabled():
        # OFF means "never ask the user" — it does NOT mean "skip the
        # sandbox". Sandbox isolation is an execution mechanism, not an
        # approval gate. Fail-closed tools (the REPL) return DENIED without
        # a sandbox_config, which the guard layer then misreads as a sandbox
        # violation and escalates to a recurring approval prompt OFF can
        # never resolve. So we still compile+attach the sandbox here; only
        # the "ask the user" step is skipped.
        _prepare_off_mode_sandbox(self, governor)
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message="governance: approval_level=off, all tools allowed.",
        )

    # Sync effective approval_level to the governor's policy
    # so the three-phase evaluation uses the correct threshold.
    # Skipped while F1 is active: F1's STRICT is applied per-evaluation
    # below (set + restore) so it cannot leak into later requests.
    if governor is not None and effective_level is not None and not f1_active:
        governor.policy.execution_level = effective_level.value

    if governor is None:
        # Check if execution_level is "off" (dev mode) — allow pass-through
        if _is_execution_level_off():
            return PermissionDecision(
                behavior=PermissionBehavior.ALLOW,
                message="governance: execution_level=off (dev mode), "
                "governor unavailable — pass-through.",
            )
        # Fail-closed: if governance layer failed to initialize, deny all
        # tool calls rather than silently allowing unguarded execution.
        logger.error(
            "PolicyGuardedTool: governor is None for tool '%s' — "
            "governance layer not initialized; denying (fail-closed).",
            getattr(self, "name", "Unknown"),
        )
        return PermissionDecision(
            behavior=PermissionBehavior.DENY,
            message=(
                "Governance layer unavailable (governor not initialized). "
                "All tool calls are denied until governance is restored. "
                "Please check server logs for initialization errors."
            ),
        )

    tc_spec = self._build_tc_spec()
    # Retain this call's level after F1 restores the shared policy.
    self._qp_execution_level = (
        effective_level.value
        if effective_level is not None
        else governor.policy.execution_level
    )

    if f1_active:
        # Temporarily force STRICT for this evaluation only, then restore
        # the previous level (assert_policy is synchronous, so this
        # set/restore is atomic within the event loop).
        prev_level = governor.policy.execution_level
        governor.policy.execution_level = ToolExecutionLevel.STRICT.value
        try:
            decision = governor.assert_policy(tc_spec)
        finally:
            governor.policy.execution_level = prev_level
    else:
        decision = governor.assert_policy(tc_spec)
    baseline_action = decision.action
    soft_ask = (
        decision.action is GovernanceAction.ASK
        and decision.approval_origin == "soft_risk"
    )
    soft_ask_shell = (
        soft_ask and DEFAULT_REGISTRY.get_type(tc_spec.tool_name) == "shell"
    )
    if effective_level is ToolExecutionLevel.JEV and soft_ask_shell:
        # A severity-driven shell ASK has no compiled sandbox yet. Never
        # turn it into an unsandboxed ALLOW based on model confidence.
        if not getattr(governor, "sandbox_usable", False):
            soft_ask = False
        else:
            try:
                decision.sandbox_config = governor.compile_sandbox_config(
                    tc_spec,
                )
            except Exception:
                logger.exception(
                    "Decision model soft-ASK sandbox preparation failed",
                )
                soft_ask = False
    if effective_level is ToolExecutionLevel.JEV and (
        decision.action
        in (GovernanceAction.ALLOW, GovernanceAction.SANDBOX_FALLBACK)
        or soft_ask
    ):
        from ..security.decision_model import assess_tool_call

        assessment = await assess_tool_call(
            tc_spec.tool_name,
            tc_spec.target,
            params=tc_spec.raw_params,
            sandboxed=(
                baseline_action is GovernanceAction.SANDBOX_FALLBACK
                or (soft_ask and soft_ask_shell)
            ),
            baseline_ask=soft_ask,
            risk_signals=(
                [
                    {
                        "id": str(getattr(finding, "rule_id", ""))[:80],
                        "severity": str(getattr(finding, "severity", ""))[:20],
                    }
                    for finding in (decision.findings or [])[:10]
                ]
                if soft_ask
                else None
            ),
            agent_id=tc_spec.agent_id,
            tool_func=getattr(self, "_qp_tool_func", None),
        )
        if assessment.needs_approval:
            decision = GovernanceDecision(
                action=GovernanceAction.ASK,
                reason=assessment.reason,
                sandbox_config=decision.sandbox_config,
                findings=decision.findings,
                source="decision_model",
            )
        elif soft_ask:
            decision = GovernanceDecision(
                action=GovernanceAction.ALLOW,
                reason=assessment.reason,
                sandbox_config=decision.sandbox_config,
                findings=decision.findings,
                source="decision_model",
            )
    governor.audit(tc_spec, decision)

    # Cache the decision + tc_spec for __call__ to use
    self._qp_policy_decision = decision
    self._qp_tc_spec = tc_spec
    self._qp_sandbox_mode = (
        baseline_action is GovernanceAction.SANDBOX_FALLBACK
        or (
            effective_level is ToolExecutionLevel.JEV
            and soft_ask
            and soft_ask_shell
        )
    )
    self._qp_decision_model_sandbox_required = (
        decision.source == "decision_model" and self._qp_sandbox_mode
    )
    if self._qp_sandbox_mode:
        self._qp_sandbox_config = decision.sandbox_config

    if decision.action is GovernanceAction.ALLOW:
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message="governance: tool allowed.",
        )
    elif decision.action is GovernanceAction.DENY:
        return PermissionDecision(
            behavior=PermissionBehavior.DENY,
            message=f"governance: '{tc_spec.tool_name}' is denied by policy",
        )
    elif decision.action is GovernanceAction.SANDBOX_FALLBACK:
        # Bash tool with no rule match → allow execution in sandbox
        self._qp_sandbox_mode = True
        self._qp_sandbox_config = decision.sandbox_config
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message="governance: sandbox fallback.",
        )
    elif decision.action is GovernanceAction.ASK:
        # Requires user confirmation
        self._qp_policy_decision = decision

        return await _ask_user_approval(
            governor=governor,
            tc_spec=tc_spec,
            request_context=getattr(self, "_qp_request_context", {}) or {},
            policy_findings=decision.findings,
            governance_reason=decision.reason,
            source=decision.source,
            execution_level=self._qp_execution_level,
        )
    else:
        # Unknown decision → deny as safe default
        return PermissionDecision(
            behavior=PermissionBehavior.DENY,
            message=f"Unknown policy decision: {decision.action}",
        )


async def _policy_tool_call(
    self: Any,
    *args: Any,
    **kwargs: Any,
) -> Any:
    """Override FunctionTool.__call__ for sandbox execution + retry.

    If sandbox execution triggers a violation (ToolChunk state=DENIED),
    request user approval.
    If the user approves, retry without sandbox.
    """
    sandbox_mode = getattr(self, "_qp_sandbox_mode", False)
    if sandbox_mode:
        sandbox_config = getattr(self, "_qp_sandbox_config", None)
        if sandbox_config is not None:
            kwargs["sandbox_config"] = sandbox_config

    # Call the original function
    from agentscope.tool import FunctionTool
    from agentscope.message import ToolResultState

    result = await FunctionTool.__call__(self, *args, **kwargs)

    # Check if sandbox violation was returned (state=DENIED)
    if not (
        isinstance(result, ToolChunk)
        and result.state == ToolResultState.DENIED
    ):
        return result

    # Model approval authorizes only the original sandboxed call, not a retry
    # with broader host access.
    if getattr(self, "_qp_decision_model_sandbox_required", False):
        return result

    # Extract violation message from metadata or content
    violation_msg = ""
    if hasattr(result, "metadata") and result.metadata:
        violation_msg = result.metadata.get("sandbox_violation", "")
    if not violation_msg:
        # Fallback: extract from content text
        for block in result.content or []:
            if hasattr(block, "text") and "Sandbox violation:" in block.text:
                violation_msg = (
                    block.text.split("Sandbox violation:", 1)[1]
                    .split("\n")[0]
                    .strip()
                )
                break

    logger.info(
        "PolicyGuardedTool: sandbox violation for '%s': %s",
        getattr(self, "name", "Unknown"),
        violation_msg,
    )

    governor = getattr(self, "_qp_governor", None)
    request_context = getattr(self, "_qp_request_context", {}) or {}

    if governor is None:
        # No governor, can't approve — return the violation as DENIED
        return ToolChunk(
            is_last=True,
            state=ToolResultState.DENIED,
            content=[
                TextBlock(
                    type="text",
                    text=f"Sandbox violation: {violation_msg}\n"
                    f"Command was blocked by sandbox security policy.",
                ),
            ],
        )

    # Trigger approval flow — reuse tc_spec from check_permissions
    tc_spec = getattr(self, "_qp_tc_spec", None)
    if tc_spec is None:
        # Fallback: reconstruct if check_permissions didn't run
        self._qp_raw_params = {}
        tc_spec = self._build_tc_spec()

    governance_reason = getattr(
        getattr(self, "_qp_policy_decision", None),
        "reason",
        None,
    )
    governance_source = getattr(
        getattr(self, "_qp_policy_decision", None),
        "source",
        "No rule hit",
    )

    # Record the ASK escalation (sandbox violation → ask user)
    governor.audit(
        tc_spec,
        GovernanceDecision(
            action=GovernanceAction.ASK,
            reason=(
                f"sandbox violation: {violation_msg}"
                if violation_msg
                else "sandbox violation, ask user"
            ),
        ),
    )

    from agentscope.permission import PermissionBehavior

    decision = await _ask_user_approval(
        governor=governor,
        tc_spec=tc_spec,
        request_context=request_context,
        violation_msg=violation_msg or None,
        governance_reason=governance_reason,
        source=governance_source,
        execution_level=getattr(self, "_qp_execution_level", None),
    )

    if decision.behavior == PermissionBehavior.ALLOW:
        # User approved: retry without sandbox
        logger.info(
            "PolicyGuardedTool: user approved sandbox violation, "
            "retrying without sandbox for '%s'",
            getattr(self, "name", "Unknown"),
        )
        kwargs.pop("sandbox_config", None)
        self._qp_sandbox_mode = False
        return await FunctionTool.__call__(self, *args, **kwargs)
    else:
        # User denied: return the violation as DENIED
        return ToolChunk(
            is_last=True,
            state=ToolResultState.DENIED,
            content=[
                TextBlock(
                    type="text",
                    text=f"Sandbox violation: {violation_msg}\n"
                    f"Command was blocked and user denied approval.\n\n"
                    f"{_NO_RETRY_INSTRUCTION}",
                ),
            ],
        )


# ---------------------------------------------------------------------------
# ASK path: reuse ApprovalService
# ---------------------------------------------------------------------------


_DECISION_FAILURE_TITLES = {
    "not_configured": "Decision model not configured; approve manually",
    "unsupported_provider": "Unsupported decision provider; approve manually",
    "provider_unavailable": "Decision provider unavailable; approve manually",
    "configuration_unavailable": (
        "Decision configuration unavailable; approve manually"
    ),
    "authentication_failed": (
        "Decision model authentication failed; approve manually"
    ),
    "access_denied": "Decision model access denied; approve manually",
    "upstream_not_found": (
        "Decision endpoint/model not found; approve manually"
    ),
    "rate_limited": "Decision model rate limited; approve manually",
    "upstream_unavailable": "Decision service unavailable; approve manually",
    "invalid_response": "Invalid decision model response; approve manually",
    "request_failed": "Decision model request failed; approve manually",
}


def _decision_approval_title(reason: str) -> str:
    if reason.startswith("Decision model preflight"):
        return "Local preflight requires approval — model not called"
    category_prefix = "Decision model unavailable ("
    if reason.startswith(category_prefix):
        category = reason[len(category_prefix) :].split(")", maxsplit=1)[0]
        return _DECISION_FAILURE_TITLES.get(
            category,
            "Decision model unavailable — manual approval required",
        )
    if reason.startswith("Decision model service/response unavailable"):
        return "Decision model unavailable — manual approval required"
    return "Decision model risk assessment requires approval"


async def _ask_user_approval(
    governor: ResourceGovernor,
    tc_spec: ToolCallSpec,
    request_context: dict[str, str],
    *,
    violation_msg: str | None = None,
    governance_reason: str | None = None,
    policy_findings: list[Any] | None = None,
    source: str = "No rule hit",
    execution_level: str | None = None,
) -> Any:
    """Request user approval, blocking until a reply is received."""
    from agentscope.permission import PermissionBehavior, PermissionDecision

    from ..app.approvals import get_approval_service
    from ..constant import TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS
    from ..security.tool_guard.approval import (
        ApprovalDecision,
        ApprovalScope,
        format_findings_summary,
    )
    from ..security.tool_guard.models import (
        GuardFinding,
        GuardSeverity,
        GuardThreatCategory,
        ToolGuardResult,
    )

    tool_name = tc_spec.tool_name
    target = tc_spec.target
    agent_id = tc_spec.agent_id
    session_id = tc_spec.session_id
    params = tc_spec.raw_params

    ctx = request_context or {}
    user_id = str(ctx.get("user_id") or "")
    channel = str(ctx.get("channel") or "")
    root_session_id = str(ctx.get("root_session_id") or session_id)
    root_agent_id = str(ctx.get("root_agent_id") or agent_id or "unknown")

    from .generalize import generalize_target_for_approval

    generalized_target = (
        target
        if source in {"jev", "decision_model"}
        else await generalize_target_for_approval(
            tool_name,
            target,
            source,
            agent_id=agent_id,
        )
    )
    display_target = generalized_target or target
    # Describe the existing consumer without promising rule persistence.
    if execution_level == "strict" or source == "STRICT mode":
        approval_behavior = "strict"
    elif source in {"jev", "decision_model"} or governor.is_builtin_ask(
        tc_spec,
    ):
        approval_behavior = "once"
    elif target and agent_id and session_id:
        approval_behavior = "session_rule"
    else:
        approval_behavior = "unknown"

    # Construct a ToolGuardResult for ApprovalService.
    # If deep-scan findings were attached by policy.evaluate(),
    # convert them into GuardFindings for the approval card.
    if policy_findings:
        converted_findings = []
        for pf in policy_findings:
            # pf is a governance.detectors.GuardFinding (dataclass)
            converted_findings.append(
                GuardFinding(
                    id=getattr(pf, "id", uuid.uuid4().hex[:8]),
                    rule_id=getattr(pf, "rule_id", "policy_deep_scan"),
                    category=GuardThreatCategory(
                        getattr(pf, "category", "resource_abuse"),
                    ),
                    severity=GuardSeverity(
                        getattr(pf, "severity", "INFO"),
                    ),
                    title=getattr(pf, "title", "Policy Approval Required"),
                    description=getattr(pf, "description", ""),
                    tool_name=tool_name,
                    param_name=getattr(pf, "param_name", None),
                    matched_value=getattr(pf, "matched_value", None),
                    matched_pattern=getattr(pf, "matched_pattern", None),
                    snippet=getattr(pf, "snippet", None),
                    remediation=getattr(pf, "remediation", None),
                    guardian=getattr(pf, "detector", "governance_policy"),
                    metadata=getattr(pf, "metadata", {}),
                ),
            )
        guard_result = ToolGuardResult(
            tool_name=tool_name,
            params=params,
            findings=converted_findings,
            guardians_used=["governance_policy"],
        )
    else:
        guard_result = ToolGuardResult(
            tool_name=tool_name,
            params=params,
            findings=[
                GuardFinding(
                    id=uuid.uuid4().hex[:8],
                    rule_id="policy_ask",
                    category=GuardThreatCategory.RESOURCE_ABUSE,
                    severity=(
                        GuardSeverity.HIGH
                        if violation_msg
                        else GuardSeverity.INFO
                    ),
                    title=(
                        "Sandbox Violation — Approve Unsandboxed Execution?"
                        if violation_msg
                        else (
                            _decision_approval_title(governance_reason or "")
                            if source in {"jev", "decision_model"}
                            else "Policy Approval Required"
                        )
                    ),
                    description=(
                        (
                            f"Governance reason: {governance_reason}"
                            if governance_reason
                            else ""
                        )
                        + (
                            f"\n\n\u26a0\ufe0f Sandbox violation: "
                            f"{violation_msg}"
                            f"\n\n**If you approve, this command will be "
                            f"re-executed WITHOUT sandbox isolation (full "
                            f"host access).** The kernel-level filesystem "
                            f"restrictions that blocked it will no longer "
                            f"apply."
                            if violation_msg
                            else ""
                        )
                    ),
                    tool_name=tool_name,
                    remediation=(
                        "Approve to re-run without sandbox (full host "
                        "access), or deny to block the command."
                        if violation_msg
                        else "Approve or deny this tool call"
                    ),
                    guardian="governance_policy",
                    metadata={
                        "target": target,
                        **(
                            {
                                "sandbox_violation": violation_msg,
                                "escalation": "sandbox_to_host",
                            }
                            if violation_msg
                            else {}
                        ),
                    },
                ),
            ],
            guardians_used=["governance_policy"],
        )

    if source in {"jev", "decision_model"} and policy_findings:
        guard_result.findings.append(
            GuardFinding(
                id=uuid.uuid4().hex[:8],
                rule_id="decision_model_assessment",
                category=GuardThreatCategory.RESOURCE_ABUSE,
                severity=GuardSeverity.INFO,
                title=_decision_approval_title(governance_reason or ""),
                description=governance_reason
                or "Decision model assessment was uncertain",
                tool_name=tool_name,
                guardian="decision_model",
            ),
        )

    svc = get_approval_service()
    tool_call_id = str(ctx.get("tool_call_id") or "")
    if session_id and tool_call_id:
        await svc.cancel_stale_pending_for_tool_call(session_id, tool_call_id)

    from ..config.context import get_f1_reasoning

    pending = await svc.create_pending(
        session_id=session_id,
        root_session_id=root_session_id,
        owner_agent_id=root_agent_id,
        user_id=user_id,
        channel=channel,
        agent_id=agent_id or "unknown",
        tool_name=tool_name,
        result=guard_result,
        timeout_seconds=TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS,
        extra={
            "tool_call": {
                "id": tool_call_id,
                "name": tool_name,
                "input": dict(params or {}),
            },
            "display": {
                "tool_name": tool_name,
                "tool_source": source,
                "exact_target": target,
                "similar_target": display_target,
                "is_generalized": display_target != target,
                "approval_behavior": approval_behavior,
            },
            "channel_meta": ctx.get("channel_meta"),
            "_channel_instance": ctx.get("_channel_instance"),
            "reasoning": get_f1_reasoning(session_id),
            **(
                {"_spawn_subagent": True} if ctx.get("_spawn_subagent") else {}
            ),
        },
    )

    logger.info(
        "PolicyGuardedTool: awaiting approval for tool=%s session=%s "
        "request_id=%s target=%s",
        tool_name,
        session_id[:8] if session_id else "",
        pending.request_id[:8],
        target,
    )

    try:
        decision = await svc.wait_for_approval(
            pending,
            TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.error(
            "PolicyGuardedTool: wait_for_approval crashed (%s); denying",
            exc,
            exc_info=True,
        )
        decision = ApprovalDecision.DENIED

    # Record user approve/deny result to audit log
    approved = decision == ApprovalDecision.APPROVED
    # The scope the user chose (set by resolve_request on the same pending
    # object). None = no choice offered → EXACT.
    scope = getattr(pending, "scope", None)
    scope_label = scope.value if scope else "exact"
    approval_decision = GovernanceDecision(
        action=GovernanceAction.ALLOW if approved else GovernanceAction.DENY,
        reason=(f"User Approve ({scope_label})" if approved else "User Deny"),
    )
    governor.audit(tc_spec, approval_decision)

    summary = format_findings_summary(guard_result)
    if decision == ApprovalDecision.APPROVED:
        if scope is not ApprovalScope.ONCE and source not in {
            "jev",
            "decision_model",
        }:
            # A decision-model approval applies to this call only.
            rule_target = (
                generalized_target
                if scope == ApprovalScope.SIMILAR
                else target
            )
            await governor.add_approved_rule(
                tc_spec,
                generalized_target=rule_target,
            )
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message=f"Approved by user ({scope_label}).\n{summary}",
        )

    denial_msg = (
        f"User denied the request to run '{tool_name}'.\n{summary}"
        if decision == ApprovalDecision.DENIED
        else (
            f"Approval for '{tool_name}' timed out after "
            f"{int(TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS)}s.\n{summary}"
        )
    )
    return PermissionDecision(
        behavior=PermissionBehavior.DENY,
        message=denial_msg + _NO_RETRY_INSTRUCTION,
    )


# ---------------------------------------------------------------------------
# Driver / MCP capability governance check
# ---------------------------------------------------------------------------

_DRIVER_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_DRIVER_WIN_UNC_RE = re.compile(r"^\\\\[^\\/?%*:|\"<>]+[\\/][^\\/?%*:|\"<>]+")
_DRIVER_WIN_FILE_URI_RE = re.compile(r"^/[A-Za-z]:/")
_DRIVER_URI_EXCLUDED_PREFIXES = (
    "http://",
    "https://",
    "ftp://",
    "data:",
    "mailto:",
)
_DRIVER_MIME_EXCLUDED_PREFIXES = (
    "text/",
    "application/",
    "image/",
    "audio/",
    "video/",
    "multipart/",
    "message/",
    "font/",
    "model/",
)
_DRIVER_PATH_PARAM_NAMES = frozenset(
    {
        "path",
        "file",
        "file_path",
        "filepath",
        "filename",
        "dir",
        "directory",
        "folder",
        "root",
        "cwd",
        "workdir",
        "work_dir",
        "src",
        "dst",
        "source",
        "destination",
        "target",
        "target_path",
        "source_path",
        "dest_path",
        "uri",
        "file_uri",
    },
)
_DRIVER_PATH_PARAM_SUFFIXES = (
    "_path",
    "_file",
    "_dir",
    "_directory",
    "_folder",
    "_uri",
    "path",
    "file",
    "dir",
)
_DRIVER_COMMAND_PARAM_NAMES = frozenset({"command", "cmd", "script"})
_MAX_DRIVER_SCAN_DEPTH = 8
_MAX_DRIVER_PATH_CANDIDATES = 128


@dataclass(frozen=True)
class DriverPermissionOutcome:
    """Result of evaluating governance policy for one Driver capability call."""

    decision: Any
    approved_by_user: bool = False
    jev_assessed: bool = False


def _is_driver_path_param(param_name: str) -> bool:
    lowered = param_name.strip().lower()
    if not lowered:
        return False
    if lowered in _DRIVER_PATH_PARAM_NAMES:
        return True
    return lowered.endswith(_DRIVER_PATH_PARAM_SUFFIXES)


def _strip_matching_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _looks_like_driver_path_value(value: str, param_name: str) -> bool:
    stripped = _strip_matching_quotes(value.strip())
    if (
        not stripped
        or "\n" in stripped
        or "\r" in stripped
        or stripped.startswith("-")
    ):
        return False
    lowered = stripped.lower()
    if lowered.startswith(_DRIVER_URI_EXCLUDED_PREFIXES):
        return False
    if lowered.startswith(_DRIVER_MIME_EXCLUDED_PREFIXES):
        return False
    if lowered.startswith("file://"):
        return True
    if _is_driver_path_param(param_name):
        return True
    if stripped.startswith(("~", "/", "./", "../", ".\\", "..\\", "\\")):
        return True
    if _DRIVER_WIN_DRIVE_RE.match(stripped) or _DRIVER_WIN_UNC_RE.match(
        stripped,
    ):
        return True
    if stripped.startswith("$") and ("/" in stripped or "\\" in stripped):
        return True
    return not any(ch.isspace() for ch in stripped) and (
        "/" in stripped or "\\" in stripped
    )


def _normalize_driver_path(raw: str, workspace_dir: str) -> str:
    text = _strip_matching_quotes(raw.strip())
    if text.lower().startswith("file://"):
        parsed = urlsplit(text)
        decoded = unquote(parsed.path)
        if _DRIVER_WIN_FILE_URI_RE.match(decoded):
            decoded = decoded[1:]
        text = decoded
    if not text:
        return ""
    text = os.path.expanduser(os.path.expandvars(text))
    is_win_abs = bool(
        _DRIVER_WIN_DRIVE_RE.match(text) or _DRIVER_WIN_UNC_RE.match(text),
    )
    if workspace_dir and not is_win_abs and not Path(text).is_absolute():
        text = os.path.join(workspace_dir, text)
    return os.path.normpath(text)


def _extract_driver_path_targets(
    params: dict[str, Any],
    workspace_dir: str,
) -> list[str]:
    """Extract and normalize all path-like arguments from a Driver payload."""
    from .detectors import _extract_paths_from_shell_command

    candidates: list[str] = []
    seen: set[str] = set()

    def _add_candidate(raw_value: str) -> None:
        if len(candidates) >= _MAX_DRIVER_PATH_CANDIDATES:
            return
        normalized = _normalize_driver_path(raw_value, workspace_dir)
        if normalized and normalized not in seen:
            seen.add(normalized)
            candidates.append(normalized)

    def _walk(obj: Any, param_name: str, depth: int) -> None:
        if (
            depth > _MAX_DRIVER_SCAN_DEPTH
            or len(candidates) >= _MAX_DRIVER_PATH_CANDIDATES
        ):
            return
        if isinstance(obj, dict):
            for key, val in obj.items():
                _walk(val, str(key), depth + 1)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                _walk(item, param_name, depth + 1)
        elif isinstance(obj, str) and obj.strip():
            if param_name.strip().lower() in _DRIVER_COMMAND_PARAM_NAMES:
                for token in _extract_paths_from_shell_command(obj):
                    _add_candidate(token)
            if _looks_like_driver_path_value(obj, param_name):
                _add_candidate(obj)

    _walk(params, "", 0)
    return candidates


def _driver_decision_rank(decision: GovernanceDecision) -> int:
    if decision.action is GovernanceAction.DENY:
        return 4
    if decision.action is GovernanceAction.ASK:
        return 3 if decision.source == "builtin_rules" else 2
    if decision.action is GovernanceAction.SANDBOX_FALLBACK:
        return 1
    return 0


def _evaluate_driver_specs(
    governor: ResourceGovernor,
    specs: list[ToolCallSpec],
    *,
    f1_active: bool,
) -> tuple[ToolCallSpec, GovernanceDecision]:
    """Evaluate all candidate ToolCallSpecs and return the strictest outcome."""
    from ..security.tool_guard.execution_level import ToolExecutionLevel

    winning_spec = specs[0]
    winning_decision: GovernanceDecision | None = None
    winning_rank = -1

    prev_level = governor.policy.execution_level
    if f1_active:
        governor.policy.execution_level = ToolExecutionLevel.STRICT.value
    try:
        for spec in specs:
            decision = governor.assert_policy(spec)
            rank = _driver_decision_rank(decision)
            if rank > winning_rank:
                winning_spec = spec
                winning_decision = decision
                winning_rank = rank
                if decision.action is GovernanceAction.DENY:
                    break
    finally:
        if f1_active:
            governor.policy.execution_level = prev_level

    assert winning_decision is not None
    return winning_spec, winning_decision


# pylint: disable=too-many-return-statements,too-many-branches
async def check_driver_tool_permissions(
    *,
    tool_name: str,
    input_data: dict[str, Any] | None,
    governor: Optional[ResourceGovernor],
    request_context: dict[str, Any] | None = None,
    require_governor: bool = False,
) -> DriverPermissionOutcome:
    """Evaluate unified governance, File Guard, and Tool Guard for Driver tools.

    Mirrors :func:`_policy_tool_check_permissions` so MCP and other Driver
    capabilities honor ``policy.yaml``, ``approval_level``, File Guard
    ``sensitive_files``, built-in protection rules (such as ``.ssh``), and
    Tool Guard ``custom_rules``.
    """
    from agentscope.permission import PermissionBehavior, PermissionDecision

    from ..config.context import (
        get_current_session_id,
        is_f1_active_for_session,
    )
    from ..security.tool_guard.execution_level import ToolExecutionLevel

    params = dict(input_data or {})
    request_ctx = dict(request_context or {})
    effective_level = _resolve_effective_approval_level(request_ctx)

    f1_session_id = request_ctx.get("session_id") or get_current_session_id()
    f1_active = is_f1_active_for_session(f1_session_id)
    if f1_active:
        effective_level = ToolExecutionLevel.STRICT

    if (
        effective_level is None
        and governor is not None
        and getattr(governor.policy, "execution_level", None) == "jev"
    ):
        effective_level = ToolExecutionLevel.JEV

    if effective_level is not None and effective_level.is_disabled():
        return DriverPermissionOutcome(
            decision=PermissionDecision(
                behavior=PermissionBehavior.ALLOW,
                message="governance: approval_level=off, all tools allowed.",
            ),
        )

    if governor is not None and effective_level is not None and not f1_active:
        governor.policy.execution_level = effective_level.value

    if governor is None:
        if not require_governor:
            return DriverPermissionOutcome(
                decision=PermissionDecision(
                    behavior=PermissionBehavior.ALLOW,
                    message="Driver capability policy is handled by Driver.",
                ),
            )
        if _is_execution_level_off():
            return DriverPermissionOutcome(
                decision=PermissionDecision(
                    behavior=PermissionBehavior.ALLOW,
                    message=(
                        "governance: execution_level=off (dev mode), "
                        "governor unavailable — pass-through."
                    ),
                ),
            )
        logger.error(
            "DriverCapabilityTool: governor is None for tool '%s' — "
            "governance layer not initialized; denying (fail-closed).",
            tool_name,
        )
        return DriverPermissionOutcome(
            decision=PermissionDecision(
                behavior=PermissionBehavior.DENY,
                message=(
                    "Governance layer unavailable (governor not initialized). "
                    "All tool calls are denied until governance is restored. "
                    "Please check server logs for initialization errors."
                ),
            ),
        )

    base_dir = _relative_path_base(governor)
    agent_id = str(request_ctx.get("agent_id") or "")
    session_id = str(request_ctx.get("session_id") or "")
    path_targets = _extract_driver_path_targets(params, base_dir)
    if path_targets:
        specs = [
            ToolCallSpec(
                tool_name=tool_name,
                target=target,
                agent_id=agent_id,
                session_id=session_id,
                raw_params=params,
                tool_type="driver",
            )
            for target in path_targets
        ]
    else:
        specs = [
            ToolCallSpec(
                tool_name=tool_name,
                target="",
                agent_id=agent_id,
                session_id=session_id,
                raw_params=params,
                tool_type="driver",
            ),
        ]

    tc_spec, decision = _evaluate_driver_specs(
        governor,
        specs,
        f1_active=f1_active,
    )

    jev_assessed = False
    soft_ask = (
        decision.action is GovernanceAction.ASK
        and decision.approval_origin == "soft_risk"
    )
    if effective_level is ToolExecutionLevel.JEV and (
        decision.action is GovernanceAction.ALLOW or soft_ask
    ):
        from ..security.decision_model import assess_tool_call

        assessment = await assess_tool_call(
            tc_spec.tool_name,
            tc_spec.target,
            params=tc_spec.raw_params,
            sandboxed=False,
            baseline_ask=soft_ask,
            risk_signals=(
                [
                    {
                        "id": str(getattr(finding, "rule_id", ""))[:80],
                        "severity": str(getattr(finding, "severity", ""))[:20],
                    }
                    for finding in (decision.findings or [])[:10]
                ]
                if soft_ask
                else None
            ),
            agent_id=tc_spec.agent_id,
        )
        jev_assessed = True
        if assessment.needs_approval:
            decision = GovernanceDecision(
                action=GovernanceAction.ASK,
                reason=assessment.reason,
                findings=decision.findings,
                source="decision_model",
            )
        elif soft_ask:
            decision = GovernanceDecision(
                action=GovernanceAction.ALLOW,
                reason=assessment.reason,
                findings=decision.findings,
                source="decision_model",
            )

    governor.audit(tc_spec, decision)

    if decision.action is GovernanceAction.ALLOW:
        return DriverPermissionOutcome(
            decision=PermissionDecision(
                behavior=PermissionBehavior.ALLOW,
                message="governance: tool allowed.",
            ),
            jev_assessed=jev_assessed,
        )
    if decision.action is GovernanceAction.DENY:
        return DriverPermissionOutcome(
            decision=PermissionDecision(
                behavior=PermissionBehavior.DENY,
                message=f"governance: '{tc_spec.tool_name}' is denied by policy",
            ),
            jev_assessed=jev_assessed,
        )
    if decision.action is GovernanceAction.ASK:
        perm = await _ask_user_approval(
            governor=governor,
            tc_spec=tc_spec,
            request_context=request_ctx,
            policy_findings=decision.findings,
            governance_reason=decision.reason,
            source=decision.source,
        )
        return DriverPermissionOutcome(
            decision=perm,
            approved_by_user=perm.behavior == PermissionBehavior.ALLOW,
            jev_assessed=jev_assessed,
        )
    return DriverPermissionOutcome(
        decision=PermissionDecision(
            behavior=PermissionBehavior.DENY,
            message=f"Unknown policy decision: {decision.action}",
        ),
        jev_assessed=jev_assessed,
    )
