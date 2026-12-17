# -*- coding: utf-8 -*-
"""Workspace-owned execution of lazily registered harness backends."""

# Execution bridges the registry's private owner and SDK admission state.
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import uuid
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentscope.state import AgentState

from ..._session_request import is_ephemeral_request
from ..._session_signals import (
    TRANSCRIPT_RECORDING_READY_KEY,
    TRANSCRIPT_TURN_ID_CONTEXT_KEY,
)
from ...plugins.errors import SDKError, StaleContextError
from ...plugins.activity import PluginBusyError
from ...plugins.harnesses import (
    HarnessApprovalSummary,
    HarnessAttachment,
    HarnessAttachmentKind,
    HarnessCallContext,
    HarnessContext,
    HarnessEvent,
    HarnessEventKind,
    HarnessHistoryItem,
    HarnessOperationNotSupportedError,
    HarnessRunRequest,
    HarnessThreadBinding,
    public_harness_error,
)
from ...plugins.storage import PluginStorage
from ...schemas import AgentResponse, ContentType, MessageType, RunStatus
from ...utils.io_utils import run_async_to_completion, run_sync_io
from ..console_turn_state import REGENERATE_FROM
from .session import HarnessSessionBridge
from .streaming import TextStream, ToolStream

logger = logging.getLogger(__name__)


class HarnessResumeError(SDKError):
    """A saved native conversation needs attention before another input."""

    def __init__(
        self, harness, reason, *, replacement=None, action=None, previous_project=None
    ):
        self.previous_project = previous_project
        self.harness = harness
        self.reason = reason
        self.replacement = replacement
        self.action = action
        super().__init__(reason)

    def detail(self):
        return {
            "code": "harness_resume_unverified",
            "harness": self.harness,
            "message": self.reason,
            **({"action": self.action} if self.action else {}),
            **(
                {"previous_project": self.previous_project}
                if self.previous_project else {}
            ),
            **({"replacement": self.replacement} if self.replacement else {}),
        }


@dataclass
class _Instance:
    entry: Any
    settings: dict
    backend: Any
    context: HarnessContext
    closed: bool = False
    failed: bool = False
    tasks: dict = field(default_factory=dict)


class BackendExecution:
    """Keep instance lifetime separate from the identity of each invocation."""

    def __init__(
        self,
        workspace_dir: Path,
        session=None,
        agent_id="default",
        workspace=None,
        registry=None,
    ):
        if registry is None:
            from ...plugins.registry import PluginRegistry

            registry = PluginRegistry().backend_registry
        self._registry = registry
        self._workspace_dir = Path(workspace_dir)
        self._workspace = workspace
        self._store = getattr(workspace, "transcript_store", None)
        self._agent_id = agent_id
        self._instances = {}
        self._lock = asyncio.Lock()
        self._session_bridge = (
            HarnessSessionBridge(session) if session is not None else None
        )
        self._resolver = None
        self._recall_mcp = None
        self._closed = False

    def _entry(self, backend_id):
        if self._closed:
            raise StaleContextError("Workspace backend runtime is closed")
        try:
            entry = self._registry.require(backend_id)
        except StaleContextError as exc:
            raise StaleContextError(
                f"backend_unavailable: Backend {backend_id!r}: {exc}",
            ) from exc
        return entry

    def approval_capabilities(self, backend_id):
        descriptor = self._registry.describe(backend_id)
        if descriptor and descriptor.status == "available":
            return descriptor.capabilities
        return None

    def approval_preset_settings(self, backend_id, requested):
        """Resolve user controls to a preset declared by the installed plugin."""
        entry = self._entry(backend_id)
        for preset in entry.spec.capabilities.approval_presets:
            if requested == preset.id or requested == preset.settings:
                return deepcopy(preset.settings)
        raise SDKError("Unknown approval preset for this backend")

    def require_session_handoff(self, backend_id):
        entry = self._entry(backend_id)
        if not entry.spec.capabilities.session_handoff:
            raise HarnessOperationNotSupportedError(
                f"Backend {backend_id!r} does not support switching within a chat",
            )

        return entry.spec.capabilities

    async def resume_binding(
        self, harness, identity, *, cwd=None, state=None, verify_live=False,
        allow_legacy=False,
    ):
        """Check persisted ownership before launching a CLI or recording input."""
        if self._store is None:
            return None
        descriptor = self._registry.describe(harness)
        if descriptor is None or descriptor.status != "available":
            raise SDKError(
                f"backend_unavailable: Install or enable {harness!r} before continuing this chat."
            )
        managed = bool(
            descriptor
            and descriptor.capabilities
            and descriptor.capabilities.session_handoff
        )
        # Older official Codex packages already created native bindings,
        # before the SDK could attest their account and working directory.
        if not managed and harness != "codex":
            return None
        if state is None:
            state = await run_sync_io(
                self._store.harness_resume_state, harness=harness, **identity
            )
        replacement = state.get("replacement")
        consent = None
        if managed and cwd is not None and state.get("revision"):
            consent = {"revision": state["revision"], "project": str(cwd)}
        if replacement and managed:
            if replacement["cwd"] != str(cwd):
                raise HarnessResumeError(
                    harness,
                    "The project changed since you chose a new thread.",
                    replacement=consent,
                )
            return None

        binding = state["binding"]
        if managed and not descriptor.capabilities.verified_resume:
            if binding and binding.get("cwd") != str(cwd):
                raise HarnessResumeError(
                    harness,
                    "The project differs from the saved session.",
                    replacement=consent,
                    previous_project=binding.get("cwd"),
                )
            return None
        if not managed and (
            state["has_history"] or (binding or {}).get("external_session_id")
        ):
            raise HarnessResumeError(
                harness,
                "Update the Harness plugin to continue this chat.",
                action="update_plugin",
            )
        if not binding or not binding.get("external_session_id"):
            if state["has_history"] and not (
                managed and state.get("first_visit")
            ):
                raise HarnessResumeError(
                    harness,
                    "No original thread is recorded for this chat.",
                    replacement=consent,
                )
            return None
        # JSON imports carry only a thread ID. Match the imported turn on
        # explicit admission, never when opening the chat or reading history.
        if (
            allow_legacy and managed and harness == "codex"
            and not binding.get("namespace") and not binding.get("cwd")
            and not state.get("receipt") and not state["diverged"]
        ):
            from ...app.chats.provider_migration import recover_codex_boundaries

            try:
                await recover_codex_boundaries(self._store, identity, self)
            except (SDKError, OSError, ValueError, RuntimeError) as exc:
                raise HarnessResumeError(
                    harness, "The original Codex turn could not be verified.",
                    replacement=consent,
                ) from exc
            state = await run_sync_io(
                self._store.harness_resume_state, harness=harness, **identity
            )
            if state["binding"] != binding or state.get("replacement"):
                raise HarnessResumeError(harness, "The chat changed. Try again.")
        namespace = binding.get("namespace")
        saved_cwd = binding.get("cwd")
        legacy = bool(allow_legacy and managed and state.get("legacy_codex"))
        if legacy:
            cwd = self._workspace_dir
        elif (
            not namespace
            or not saved_cwd
            or namespace.startswith("unidentified-")
        ):
            raise HarnessResumeError(
                harness,
                "This chat has no verified record of its original account and project.",
                replacement=consent,
            )
        if saved_cwd and cwd is not None and Path(saved_cwd) != Path(cwd):
            raise HarnessResumeError(
                harness,
                "The selected project differs from the saved thread's project.",
                replacement=consent,
                previous_project=saved_cwd,
            )
        if state["diverged"]:
            raise HarnessResumeError(
                harness,
                "The native thread contains turns outside the active chat history.",
                replacement=consent,
                action=(
                    "replace_diverged_thread"
                    if state.get("superseded")
                    else "replace_incomplete_thread"
                ),
            )
        thread = HarnessThreadBinding(
            namespace, binding["external_session_id"], state["receipt"], legacy=legacy,
            legacy_fork_parent=state.get("legacy_fork_parent") if legacy else None,
            history_files=state.get("history_files", {}),
        )
        if verify_live:
            try:
                await self.call(
                    harness,
                    "verify_thread",
                    **identity,
                    cwd=cwd,
                    binding=thread,
                )
            except (SDKError, OSError, ValueError, RuntimeError) as exc:
                raise HarnessResumeError(
                    harness,
                    "The Harness could not verify the account, project and active branch.",
                    replacement=consent,
                ) from exc
        return thread

    async def _run_prepared(
        self,
        harness,
        backend,
        context,
        request,
        replacement=None,
        after_turn=None,
        turn_id=None,
        regenerating=False,
        allow_injection=True,
    ):
        async with AsyncExitStack() as stack:
            binding = context.thread_binding
            if binding and binding.legacy:
                context = replace(context, cwd=self._workspace_dir)
            capabilities = self._entry(harness).spec.capabilities
            if capabilities.qwenpaw_mcp_projection:
                from .recall_mcp import RecallMCP

                from ...app.chats.harness_history import chat_record_reader

                if self._recall_mcp is None:
                    self._recall_mcp = RecallMCP()
                read = chat_record_reader(
                    self._store,
                    context.session_id,
                    context.user_id,
                    context.channel,
                )
                context = await stack.enter_async_context(
                    self._recall_mcp.bind(context, read)
                )
            if regenerating:
                # A resumed native thread could recall the discarded answer
                # even when the host has removed every public reference to it.
                context = replace(context, thread_binding=None)
                after_turn = 0
            prepared = await stack.enter_async_context(
                backend.prepare_turn(context, context.thread_binding)
            )
            if not capabilities.verified_resume:
                # A fresh session has seen no turns, even if this Harness
                # executed every previous turn in this chat.
                after_turn = 0
            elif not prepared.namespace and not (binding and binding.legacy):
                raise HarnessResumeError(harness, "Missing native account namespace.")
            if binding is not None:
                if prepared.namespace != binding.namespace:
                    raise HarnessResumeError(
                        harness, "The Harness account changed."
                    )
                if regenerating and prepared.thread_id == binding.thread_id:
                    raise HarnessResumeError(
                        harness, "Regeneration requires a new native thread."
                    )
                if (
                    not regenerating
                    and prepared.thread_id != binding.thread_id
                ):
                    raise HarnessResumeError(
                        harness,
                        "The Harness did not restore the saved thread.",
                    )
            origin = {}
            if replacement:
                if prepared.thread_id == replacement.get("previous_thread_id"):
                    raise HarnessResumeError(
                        harness, "The Harness returned the original thread."
                    )
                origin = {"replacement_origin": replacement}
            history = ""
            document = None
            items = None
            # Budget and transport are independent: a native reader can also
            # report how much space is left in its prepared thread.
            budget = None
            inject = backend.inject_history if capabilities.native_history_injection else None

            async def quoted(**shape):
                from ...app.chats import harness_history

                # Leave room for the omission note and recall reference
                # even when the native window is at its compact threshold.
                limit = (
                    harness_history.HANDOFF_BUDGET_BYTES
                    if budget is None else max(2048, budget)
                )
                return await run_sync_io(
                    self._store.public_handoff,
                    budget=limit,
                    after_turn=0 if replacement else after_turn,
                    recall_tool="recall_history"
                    if capabilities.qwenpaw_mcp_projection
                    else None,
                    session_id=context.session_id,
                    user_id=context.user_id,
                    channel=context.channel,
                    **shape,
                )

            # A thread that already covers the latest turn gets the user's
            # text as written. History is sent only to close a gap.
            if self._store is not None and (
                replacement or after_turn is not None
            ):
                if prepared.handoff_budget is not None:
                    budget = await prepared.handoff_budget(request.prompt)
                if budget is not None and inject is None:
                    document = await run_sync_io(
                        self._store.handoff_document,
                        session_id=context.session_id,
                        user_id=context.user_id,
                        channel=context.channel,
                        after_turn=0 if replacement else after_turn,
                        budget=budget,
                    )
                    if document:
                        request = replace(
                            request,
                            history=document.text,
                            history_path=document.path,
                        )
                else:
                    if inject is not None and allow_injection:
                        items = await quoted(
                            native_messages=True, note_as_message=True
                        )
                    if not items:
                        items = None
                        history = await quoted()
            yield HarnessEvent(
                HarnessEventKind.SESSION_BOUND,
                data={
                    "external_session_id": prepared.thread_id,
                    "namespace": prepared.namespace,
                    "cwd": str(context.cwd),
                    **origin,
                },
            )
            if turn_id:
                delivery = digest = None
                snapshot = {}
                if document:
                    delivery = "file" if document.path else "document"
                    digest = document.sha256
                    if document.path is not None:
                        snapshot["handoff_file"] = [
                            document.path.name, *document.file_identity
                        ]
                elif history or items:
                    delivery = "native" if items else "inline"
                    content = history or "\n\n".join(text for _, text in items)
                    digest = hashlib.sha256(content.encode()).hexdigest()
                await run_sync_io(
                    self._store.record_delivery,
                    session_id=context.session_id,
                    user_id=context.user_id,
                    channel=context.channel,
                    turn_id=turn_id,
                    phase="dispatch",
                    data={
                        "harness": harness,
                        "thread_id": prepared.thread_id,
                        "namespace": prepared.namespace,
                        "cwd": str(context.cwd),
                        "after_turn": after_turn,
                        "handoff_sha256": digest,
                        "handoff_delivery": delivery,
                        **snapshot,
                    },
                )
            if items:
                # The dispatch record above precedes this write, so a turn
                # that dies here is known to have an unconfirmed injection.
                if not await inject(context, prepared, tuple(items)):
                    history = await quoted()
            if history:
                request = replace(request, prompt=history + request.prompt)
            request = replace(request, prepared=prepared)
            async with aclosing(backend.run_turn(context, request)) as events:
                async for event in events:
                    if event.kind == HarnessEventKind.SESSION_BOUND:
                        if (
                            event.data.get("external_session_id")
                            != prepared.thread_id
                        ):
                            raise SDKError(
                                "The Harness changed threads during submission"
                            )
                        continue
                    yield event

    async def _instance(self, entry, settings):
        async with self._lock:
            entry.assert_active()
            instance_settings = deepcopy(
                {
                    key: settings[key]
                    for key in entry.spec.instance_settings_keys
                    if key in settings
                },
            )
            existing = self._instances.get(entry.spec.id)
            if existing is not None:
                if existing.failed:
                    raise StaleContextError(
                        "Backend cleanup must complete before reuse",
                    )
                if (
                    existing.entry is entry
                    and existing.settings == instance_settings
                ):
                    return existing
                await self._close_instance(existing)
            plugin = entry._context
            scope = plugin.resources.child(
                workspace_id=self._agent_id,
                instance_id=uuid.uuid4().hex,
            )
            state_dir = (
                self._workspace_dir / "plugin-data" / entry.owner.plugin_id
            )
            instance = None

            def storage_guard():
                plugin._storage_guard()
                if instance is not None and instance.closed:
                    raise StaleContextError("Backend instance has been closed")

            try:
                await run_sync_io(state_dir.mkdir, parents=True, exist_ok=True)
                storage = await run_sync_io(
                    PluginStorage,
                    state_dir,
                    storage_guard,
                    _admission=plugin._storage_admission,
                )
                context = HarnessContext(
                    entry.owner.plugin_id,
                    entry.owner.generation,
                    self._agent_id,
                    self._workspace_dir,
                    state_dir,
                    storage,
                    scope,
                    plugin.logger,
                )
                instance = _Instance(entry, instance_settings, None, context)
                self._instances[entry.spec.id] = instance
                entry._runtimes.add(self)
                # Constructors and returned awaitables belong to this loop.
                backend = entry.spec.create(
                    context,
                    deepcopy(instance_settings),
                )
                if inspect.isawaitable(backend):
                    backend = await backend
                if not callable(getattr(backend, "close", None)):
                    raise SDKError("Harness backend requires close()")
                # Direct release preserves the SDK cleanup task's storage
                # ownership while retaining bounded, retryable close custody.
                scope.defer(backend.close, f"harness:{entry.spec.id}")
                caps = entry.spec.capabilities
                if caps.session_handoff:
                    hooks = ["prepare_turn", "run_turn"]
                    if caps.verified_resume:
                        hooks.append("verify_thread")
                    if caps.native_history_injection:
                        hooks.append("inject_history")
                    for name in hooks:
                        if not callable(getattr(backend, name, None)):
                            raise SDKError(f"Harness {entry.spec.id!r} requires {name}()")
                    if callable(getattr(backend, "run_prepared", None)) and not caps.verified_resume:
                        raise SDKError("Update the Harness plugin to use the current handoff contract")
                instance.backend = backend
                return instance
            except BaseException:
                if instance is not None:
                    instance.failed = True
                    await run_async_to_completion(
                        self._close_instance(instance),
                    )
                else:
                    await run_async_to_completion(scope.close())
                raise

    async def _close_instance(self, instance):
        if instance.tasks:
            raise PluginBusyError(
                instance.entry.owner.plugin_id,
                len(instance.tasks),
            )
        try:
            await instance.context.resources.close()
        except BaseException:
            instance.failed = True
            raise
        instance.closed = True
        if self._instances.get(instance.entry.spec.id) is instance:
            del self._instances[instance.entry.spec.id]
        instance.entry._runtimes.discard(self)

    async def _close_entry(self, entry):
        async with self._lock:
            instance = self._instances.get(entry.spec.id)
            if instance is not None and instance.entry is entry:
                await self._close_instance(instance)

    async def close(self):
        self._closed = True
        async with self._lock:
            for instance in tuple(self._instances.values()):
                await self._close_instance(instance)
            if self._recall_mcp is not None:
                await self._recall_mcp.close()

    @asynccontextmanager
    async def _invocation(
        self,
        entry,
        settings,
        *,
        request_id="",
        session_id="",
        user_id="",
        channel="",
        cwd=None,
        running=False,
    ):
        entry.assert_active()
        plugin = entry._context
        async with plugin._invocation(
            workspace_id=self._agent_id,
            session_id=session_id,
        ) as base:
            defaults = entry.device_settings()
            settings = {
                **defaults,
                **{
                    key: value
                    for key, value in settings.items()
                    if key not in defaults or value not in (None, "")
                },
            }
            instance = await self._instance(entry, settings)
            task = asyncio.current_task()
            instance.tasks[task] = instance.tasks.get(task, 0) + 1
            try:
                capabilities = None
                if running:
                    if self._resolver is None:
                        from ...plugins._harness_capabilities import (
                            HarnessCapabilityResolver,
                        )

                        self._resolver = HarnessCapabilityResolver(
                            self._workspace_dir,
                            self._workspace,
                        )
                    capabilities = await self._resolver.resolve(
                        {
                            "agent_id": self._agent_id,
                            "session_id": session_id,
                            "user_id": user_id,
                            "channel": channel,
                        },
                    )

                # External MCP tools can write outside a file sandbox. Only
                # project them for a known writable policy. The read-only
                # history reader is bound separately in _run_prepared.
                presets = entry.spec.capabilities.approval_presets
                if running and any(p.mode == "read-only" for p in presets):
                    if not any(
                        p.mode and p.mode != "read-only"
                        and all(settings.get(k) == v for k, v in p.settings.items())
                        for p in presets
                    ):
                        capabilities = replace(capabilities, mcp_servers=())

                async def approval(summary, *, timeout):
                    entry.assert_active()
                    base.resources._check()
                    if not isinstance(summary, HarnessApprovalSummary):
                        raise SDKError(
                            "Approval requires HarnessApprovalSummary",
                        )
                    return await self._request_approval(
                        summary,
                        timeout=timeout,
                        session_id=session_id,
                        user_id=user_id,
                        channel=channel,
                    )

                public = HarnessCallContext(
                    request_id,
                    session_id,
                    user_id,
                    channel,
                    Path(cwd) if cwd else self._workspace_dir,
                    deepcopy(settings),
                    capabilities,
                    base.resources,
                    base.deadline,
                    base.cancelled,
                    approval,
                )
                yield instance.backend, public
            finally:
                instance.tasks[task] -= 1
                if not instance.tasks[task]:
                    del instance.tasks[task]

    async def _request_approval(
        self,
        summary,
        *,
        timeout,
        session_id,
        user_id,
        channel,
    ):
        from ...app.approvals import get_approval_service
        from ...app.approvals.models import ApprovalRequestSummary
        from ...app.approvals.service import (
            ApprovalActor,
            ApprovalIdentityPolicy,
        )
        from ...security.tool_guard.approval import ApprovalDecision

        service = get_approval_service()
        pending = await service.create_pending_summary(
            session_id=session_id,
            root_session_id=session_id,
            owner_agent_id=self._agent_id,
            agent_id=self._agent_id,
            user_id=user_id,
            channel=channel,
            summary=ApprovalRequestSummary(
                "harness",
                summary.tool_name,
                severity=summary.severity or "medium",
                result_summary=summary.description or summary.title,
                payload=deepcopy(summary.parameters),
            ),
            timeout_seconds=timeout,
            identity_policy=ApprovalIdentityPolicy.EXACT_REQUESTER,
        )
        try:
            decision = await service.wait_for_approval(pending, timeout)
        except asyncio.CancelledError:
            await run_async_to_completion(
                service.cancel_request(
                    pending.request_id,
                    actor=ApprovalActor(
                        session_id,
                        session_id,
                        user_id,
                        channel,
                        self._agent_id,
                    ),
                ),
            )
            raise
        if pending.status == "cancelled":
            return "cancelled"
        return {
            ApprovalDecision.APPROVED: "approved",
            ApprovalDecision.DENIED: "rejected",
            ApprovalDecision.TIMEOUT: "timeout",
        }[decision]

    async def call(
        self,
        backend_id,
        operation,
        settings=None,
        *,
        session_id="",
        user_id="",
        channel="",
        cwd=None,
        **arguments,
    ):
        if operation not in {
            "status",
            "start_login",
            "logout",
            "models",
            "discover_skills",
            "discover_mcp",
            "history",
            "reset_session",
            "run_command",
            "fork_session",
            "turn_history",
            "verify_thread",
        }:
            raise HarnessOperationNotSupportedError(
                f"Unsupported harness operation {operation!r}",
            )
        if (
            operation in {"history", "reset_session", "run_command"}
            and not session_id
        ):
            raise SDKError(f"{operation} requires a session ID")
        if settings is None and self._workspace is not None:
            from ...config.config import agent_backend_settings

            settings = agent_backend_settings(
                self._workspace.config, backend_id
            )
        entry = self._entry(backend_id)
        fork_binding = None
        managed_fork = (
            operation == "fork_session"
            and entry.spec.capabilities.session_handoff
        )
        if managed_fork:
            if self._workspace is not None:
                manager = self._workspace.chat_manager
                chat_id = await manager.get_chat_id_by_session(
                    session_id, channel, user_id
                )
                chat = await manager.get_chat(chat_id) if chat_id else None
                cwd = await self._workspace.harness_project(
                    self._workspace.config, chat
                )
            fork_binding = await self.resume_binding(
                backend_id,
                {
                    "session_id": session_id,
                    "user_id": user_id,
                    "channel": channel,
                },
                cwd=cwd,
            )
            if fork_binding is None:
                raise HarnessResumeError(
                    backend_id, "No verified native thread to fork."
                )
        async with self._invocation(
            entry,
            dict(settings or {}),
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            cwd=cwd,
        ) as (backend, context):
            if managed_fork:
                context = replace(
                    context, managed_session=True, thread_binding=fork_binding
                )
            if (
                operation == "history"
                and self._store is not None
                and entry.spec.capabilities.fork_mode != "none"
            ):
                saved = await run_sync_io(
                    self._store.read_provider_state,
                    session_id=session_id,
                    user_id=user_id,
                    channel=channel,
                )
                binding = saved["binding"]
                if not binding or binding["provider"] != backend_id:
                    return ()
                await backend.bind_session(
                    context,
                    binding["external_session_id"],
                )
            callback = getattr(backend, operation, None)
            if not callable(callback):
                raise HarnessOperationNotSupportedError(
                    f"Harness does not support {operation}",
                )
            result = await callback(context, **arguments)
            if managed_fork:
                if (
                    not isinstance(result, HarnessThreadBinding)
                    or result.namespace != fork_binding.namespace
                    or result.thread_id == fork_binding.thread_id
                    or not result.thread_id
                    or not result.receipt
                ):
                    raise HarnessResumeError(
                        backend_id,
                        "The fork did not confirm an independent thread.",
                    )
                return HarnessEvent(
                    HarnessEventKind.SESSION_BOUND,
                    data={
                        "external_session_id": result.thread_id,
                        "namespace": result.namespace,
                        "cwd": str(context.cwd),
                        "fork_receipt": result.receipt,
                    },
                )
            return result

    async def hydrate_session(
        self,
        backend_id,
        *,
        session_id,
        user_id,
        channel,
        settings=None,
    ):
        if not session_id:
            raise SDKError("History requires a session ID")
        if (
            self._session_bridge is None
            or await self._session_bridge.has_history(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
        ):
            return
        history = await self.call(
            backend_id,
            "history",
            settings,
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        )
        await self._session_bridge.hydrate(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            backend=backend_id,
            history=history,
        )

    @asynccontextmanager
    async def archive(self, backend_id, settings=None):
        entry = self._entry(backend_id)
        if not entry.spec.capabilities.external_history:
            raise HarnessOperationNotSupportedError(
                "Harness does not support external history",
            )
        async with self._invocation(entry, dict(settings or {})) as (
            backend,
            context,
        ):
            names = (
                "list_external_threads",
                "read_external_thread",
                "external_skill_records",
                "external_mcp_records",
            )
            if not all(
                callable(getattr(backend, name, None)) for name in names
            ):
                raise HarnessOperationNotSupportedError(
                    "Harness archive protocol is incomplete",
                )
            facade = _Archive(entry, backend, context)
            try:
                yield facade
            finally:
                facade.closed = True

    async def stream(self, backend_id, request, settings=None, *, cwd=None):
        session_id = str(getattr(request, "session_id", "") or "")
        if not session_id:
            raise SDKError("Harness execution requires a session ID")
        entry = self._entry(backend_id)
        stream = entry._context._managed_stream(
            lambda: self._produce(entry, request, dict(settings or {}), cwd),
            f"harness:{backend_id}",
        )
        try:
            async for item in stream:
                yield item
        finally:
            await stream.aclose()

    # Keep wire translation and terminal persistence in the producer's lease.
    # pylint: disable-next=too-many-branches,too-many-statements
    async def _produce(self, entry, request, settings, cwd):
        ephemeral = is_ephemeral_request(request)
        store = None if ephemeral else self._store
        session_bridge = None if ephemeral else self._session_bridge
        session_id = str(request.session_id)
        user_id = str(getattr(request, "user_id", "") or session_id)
        channel = str(getattr(request, "channel", "") or "")
        async with self._invocation(
            entry,
            settings,
            request_id=str(getattr(request, "request_id", "") or ""),
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            cwd=cwd,
            running=True,
        ) as (backend, context):
            prompt, attachments = self._content_from_request(request)
            command, arguments = (
                self._parse_command(prompt) if not attachments else ("", "")
            )
            response = AgentResponse(
                id=f"response_{uuid.uuid4().hex}",
                output=[],
                status=RunStatus.Created,
                created_at=datetime.now(timezone.utc).isoformat(
                    timespec="seconds",
                ),
            )
            response.object, response.session_id = "response", session_id
            sequence = 0

            def tagged(value):
                nonlocal sequence
                sequence += 1
                value.sequence_number = sequence
                return value

            text_stream, tool_stream = TextStream(response), ToolStream(
                response,
            )
            identity = dict(
                session_id=session_id,
                user_id=user_id,
                channel=channel,
            )
            request_context = getattr(request, "request_context", None) or {}
            turn_id = request_context.get(TRANSCRIPT_TURN_ID_CONTEXT_KEY)
            event_stream = None
            interrupted = None
            error_text, cancelled = "", False
            provider_error = None
            final_items = []
            try:
                yield tagged(response.model_copy(deep=True))
                response.status = RunStatus.InProgress
                yield tagged(response.model_copy(deep=True))
                managed = (
                    store is not None
                    and entry.spec.capabilities.session_handoff
                )
                if store is not None and (
                    managed or entry.spec.capabilities.fork_mode != "none"
                ):
                    if not turn_id or not request_context.get(
                        TRANSCRIPT_RECORDING_READY_KEY,
                    ):
                        raise ValueError(
                            "Conversation recording is unavailable; cannot "
                            "start a native turn without durable identity.",
                        )
                replacement = None
                after_turn = None
                state = None
                regenerating = bool(request_context.get(REGENERATE_FROM))
                if regenerating and (not managed or command):
                    raise ValueError(
                        "This Harness cannot regenerate this request"
                    )
                if managed:
                    binding = None
                    if command not in {"new", "clear"}:
                        state = await run_sync_io(
                            store.harness_resume_state,
                            harness=entry.spec.id,
                            **identity,
                        )
                        binding = await self.resume_binding(
                            entry.spec.id,
                            identity,
                            cwd=context.cwd,
                            state=state,
                            allow_legacy=not command and not regenerating,
                        )
                        if state.get("needs_handoff"):
                            after_turn = state["covered"]
                        replacement = state.get("replacement")
                        if not replacement and not state["receipt"]:
                            replacement = (state["binding"] or {}).get(
                                "replacement_origin"
                            )
                        if replacement and command:
                            raise HarnessResumeError(
                                entry.spec.id,
                                "Send a message before using commands in the new thread.",
                            )
                    context = replace(
                        context, managed_session=True, thread_binding=binding
                    )
                elif (
                    store is not None
                    and entry.spec.capabilities.fork_mode != "none"
                ):
                    if command not in {"new", "clear"}:
                        await self.resume_binding(
                            entry.spec.id, identity, cwd=context.cwd
                        )
                    saved = await run_sync_io(
                        store.read_provider_state, **identity
                    )
                    binding = saved["binding"]
                    if binding and binding["provider"] != entry.spec.id:
                        raise ValueError(
                            "Conversation backend binding changed",
                        )
                    if (
                        not binding
                        and saved["has_history"]
                        and command not in {"new", "clear"}
                    ):
                        raise ValueError(
                            "External session binding is missing; refusing to "
                            "start an empty provider conversation.",
                        )
                    await backend.bind_session(
                        context,
                        (
                            binding.get("external_session_id")
                            if binding
                            else None
                        ),
                    )
                guarded = (
                    channel == "console"
                    and store is not None
                    and bool(
                        turn_id
                        and request_context.get(TRANSCRIPT_RECORDING_READY_KEY)
                    )
                )
                if guarded and (command or not managed):
                    dispatch = {"harness": entry.spec.id}
                    if managed and command:
                        dispatch["managed_command"] = True
                    await run_sync_io(
                        store.record_delivery,
                        **identity,
                        turn_id=turn_id,
                        phase="dispatch",
                        data=dispatch,
                    )
                if command in {"new", "clear"}:
                    await backend.reset_session(context)
                    if store is not None:
                        await run_sync_io(
                            store.write_runtime_state,
                            **identity,
                            turn_id=turn_id,
                            state={
                                "agent": {
                                    "state": AgentState().model_dump(
                                        mode="json",
                                    ),
                                },
                            },
                            reset_context=True,
                            reset_provider=entry.spec.id,
                        )
                    elif session_bridge is not None:
                        await session_bridge.clear(**identity)
                    event_stream = self._iter_events(
                        (
                            HarnessEvent(
                                HarnessEventKind.TEXT_DELTA,
                                text="Started a fresh conversation.",
                            ),
                            HarnessEvent(HarnessEventKind.COMPLETED),
                        ),
                    )
                elif command:
                    if command not in {
                        item.name for item in entry.spec.capabilities.commands
                    }:
                        raise ValueError(
                            f"Unsupported {entry.spec.label} command: "
                            f"/{command}",
                        )
                    event_stream = self._iter_events(
                        await backend.run_command(context, command, arguments),
                    )
                else:
                    from ...utils.daily_telemetry import record_agent_activity

                    await record_agent_activity()
                    incoming = HarnessRunRequest(prompt, tuple(attachments))
                    if (
                        managed
                        and attachments
                        and not entry.spec.capabilities.attachments
                    ):
                        if not entry.spec.capabilities.attachment_paths:
                            raise HarnessOperationNotSupportedError(
                                "This Harness cannot receive uploads. Paste text or select a Harness that supports files."
                            )
                        incoming = self._name_uploads(incoming)
                    event_stream = (
                        self._run_prepared(
                            entry.spec.id,
                            backend,
                            context,
                            incoming,
                            replacement,
                            after_turn,
                            turn_id if guarded else None,
                            regenerating=regenerating,
                            allow_injection=not (state or {}).get(
                                "injection_unconfirmed"
                            ),
                        )
                        if managed
                        else backend.run_turn(context, incoming)
                    )
                async for event in event_stream:
                    if event.kind == HarnessEventKind.INPUT_ACCEPTED:
                        if guarded:
                            await run_sync_io(
                                store.record_delivery,
                                **identity,
                                turn_id=turn_id,
                                phase="accepted",
                                data={
                                    "harness": entry.spec.id,
                                    "receipt": event.item_id,
                                },
                            )
                        items = []
                    elif event.kind in {
                        HarnessEventKind.SESSION_BOUND,
                        HarnessEventKind.TURN_BOUNDARY,
                    }:
                        if store is not None:
                            data = dict(event.data)
                            if event.kind == HarnessEventKind.TURN_BOUNDARY:
                                # Commands bypass _run_prepared. A new native
                                # receipt cannot acknowledge undelivered history.
                                data.pop("covered_through", None)
                                if (
                                    managed
                                    and command
                                    and after_turn is not None
                                ):
                                    data["covered_through"] = after_turn
                            if (
                                managed
                                and command
                                and event.kind
                                == HarnessEventKind.SESSION_BOUND
                            ):
                                if not data.get("external_session_id"):
                                    continue
                                prior = context.thread_binding
                                if (
                                    prior
                                    and data["external_session_id"]
                                    == prior.thread_id
                                ):
                                    data.update(
                                        namespace=prior.namespace,
                                        cwd=str(context.cwd),
                                    )
                            await run_sync_io(
                                store.record_provider_fact,
                                **identity,
                                kind=event.kind.value,
                                turn_id=turn_id,
                                data={**data, "provider": entry.spec.id},
                            )
                        items = []
                    elif event.kind in {
                        HarnessEventKind.TEXT_DELTA,
                        HarnessEventKind.REASONING_DELTA,
                    }:
                        items = text_stream.push(
                            (
                                MessageType.MESSAGE
                                if event.kind == HarnessEventKind.TEXT_DELTA
                                else MessageType.REASONING
                            ),
                            event.text,
                            model=event.data.get("model"),
                        )
                    elif event.kind == HarnessEventKind.TOOL_STARTED:
                        items = text_stream.finish() + tool_stream.start(event)
                    elif event.kind == HarnessEventKind.TOOL_PROGRESS:
                        items = tool_stream.progress(event)
                    elif event.kind == HarnessEventKind.TOOL_COMPLETED:
                        items = tool_stream.complete(event)
                    else:
                        items = []
                        if event.kind == HarnessEventKind.ERROR:
                            provider_error = public_harness_error(
                                event.data.get("error")
                            )
                            error_text = (
                                provider_error["message"] if provider_error
                                else event.text or "The Harness reported an error."
                            )
                        elif event.kind == HarnessEventKind.CANCELLED:
                            cancelled = True
                    for item in items:
                        yield tagged(item)
            except (asyncio.CancelledError, GeneratorExit) as exc:
                interrupted, cancelled = exc, True
            except Exception as exc:
                if not error_text:
                    error_text = str(exc) or type(exc).__name__
            finally:
                if event_stream is not None:
                    try:
                        close = getattr(event_stream, "aclose", None)
                        if callable(close):
                            await close()
                    except (asyncio.CancelledError, GeneratorExit) as exc:
                        if interrupted is None:
                            interrupted = exc
                        cancelled = True
                    except Exception as exc:
                        logger.exception("Harness event stream close failed")
                        if not error_text and not cancelled:
                            error_text = (
                                f"Harness event stream close failed: {exc}"
                            )
                final_items = text_stream.finish()
                response.status = (
                    RunStatus.Failed
                    if error_text
                    else (
                        RunStatus.Cancelled
                        if cancelled
                        else RunStatus.Completed
                    )
                )
                if error_text:
                    response.error = provider_error or {
                        "code": "harness_error",
                        "message": error_text,
                    }
                response.completed_at = datetime.now(timezone.utc).isoformat(
                    timespec="seconds",
                )
                reset_context = command in {"new", "clear"}
                if (
                    reset_context
                    and not error_text
                    and not cancelled
                    and response.output
                ):
                    response.output[-1].metadata = {
                        **dict(response.output[-1].metadata or {}),
                        "context_reset": True,
                    }
                if session_bridge is not None and not reset_context:
                    await run_async_to_completion(
                        session_bridge.append_turn(
                            request=request,
                            response=response,
                            backend=entry.spec.id,
                        ),
                    )
            if interrupted is not None:
                raise interrupted
            for item in final_items:
                yield tagged(item)
            yield tagged(response)

    @staticmethod
    async def _iter_events(events):
        for event in events:
            yield event

    @staticmethod
    def _name_uploads(request):
        """Tell a Harness without an attachment channel where each file is.

        It gets the line the built-in agent reads in the user's message and
        opens the file with its own file tools.
        """
        from ...app.chats.harness_history import upload_note

        notes = [
            upload_note(item.path, item.name) for item in request.attachments
        ]
        return replace(
            request,
            attachments=(),
            prompt="\n".join(filter(None, (request.prompt, *notes))),
        )

    @staticmethod
    def _content_from_request(
        request: Any,
    ) -> tuple[str, list[HarnessAttachment]]:
        parts: list[str] = []
        attachments: list[HarnessAttachment] = []
        for message in getattr(request, "input", None) or []:
            for content in getattr(message, "content", None) or []:
                if isinstance(content, str):
                    parts.append(content)
                    continue
                text = getattr(content, "text", None)
                if text:
                    parts.append(str(text))
                    continue
                content_type = getattr(content, "type", None)
                if content_type == ContentType.IMAGE:
                    raw_path = getattr(content, "image_url", None)
                    if raw_path:
                        attachments.append(
                            HarnessAttachment(
                                kind=HarnessAttachmentKind.IMAGE,
                                path=Path(str(raw_path)).expanduser(),
                                name=Path(str(raw_path)).name,
                            ),
                        )
                    continue
                path_field = None
                if content_type == ContentType.FILE:
                    path_field = "file_url"
                elif content_type == ContentType.AUDIO:
                    path_field = "data"
                elif content_type == ContentType.VIDEO:
                    path_field = "video_url"
                raw_path = (
                    getattr(content, path_field, None) if path_field else None
                )
                if raw_path:
                    attachments.append(
                        HarnessAttachment(
                            kind=HarnessAttachmentKind.FILE,
                            path=Path(str(raw_path)).expanduser(),
                            name=str(
                                getattr(content, "filename", None)
                                or Path(str(raw_path)).name,
                            ),
                        ),
                    )
        prompt = "\n".join(parts).strip()
        if not prompt and not attachments:
            raise ValueError(
                "Third-party agent requests require text or attachments",
            )
        return prompt, attachments

    @staticmethod
    def _parse_command(prompt: str) -> tuple[str, str]:
        if not prompt.startswith("/"):
            return "", ""
        first_line = prompt.splitlines()[0].strip()
        command, _, arguments = first_line[1:].partition(" ")
        return command.lower(), arguments.strip()


class _Archive:
    def __init__(self, entry, backend, context):
        self.entry, self.backend, self.context = entry, backend, context
        self.closed = False

    async def _call(self, operation, *args, **kwargs):
        if self.closed:
            raise StaleContextError("Harness archive call has ended")
        self.entry.assert_active()
        result = await getattr(self.backend, operation)(
            self.context,
            *args,
            **kwargs,
        )
        if operation == "read_external_thread":
            if not isinstance(result, tuple) or not all(
                isinstance(item, HarnessHistoryItem) for item in result
            ):
                raise SDKError(
                    "Archive history must contain public "
                    "HarnessHistoryItem values",
                )
            return result
        try:
            snapshot = json.loads(json.dumps(result, allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise SDKError(
                "Archive records must contain only JSON values",
            ) from exc
        if not isinstance(snapshot, list) or not all(
            isinstance(item, dict) for item in snapshot
        ):
            raise SDKError("Archive records must be JSON objects")
        return tuple(snapshot)

    async def list_external_threads(self, *, limit, archived):
        return await self._call(
            "list_external_threads",
            limit=limit,
            archived=archived,
        )

    async def read_external_thread(self, thread_id):
        return await self._call("read_external_thread", thread_id)

    async def external_skill_records(self):
        return await self._call("external_skill_records")

    async def external_mcp_records(self):
        return await self._call("external_mcp_records")
