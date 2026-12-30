# -*- coding: utf-8 -*-
"""Workspace-owned execution of lazily registered harness backends."""

# Execution bridges the registry's private owner and SDK admission state.
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import uuid
from collections.abc import Iterable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, TYPE_CHECKING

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
from ...services.project_directory import dir_stat, normalize_project_dir
from ...utils.io_utils import run_async_to_completion, run_sync_io
from ..console_turn_state import REGENERATE_FROM
from .handoff import PROVIDER_QUOTA, PROVIDER_REFUSAL, build_handoff
from .history_reader import chat_record_reader
from .session import HarnessSessionBridge, own_console_chat
from .streaming import TextStream, ToolStream

if TYPE_CHECKING:
    from ...app.chats.harness_session import HarnessResumeState

logger = logging.getLogger(__name__)

# What a Harness may say about a failed turn, and the code the chat stores.
_FAILURE_CODES = {
    "provider_refusal": PROVIDER_REFUSAL,
    "provider_quota": PROVIDER_QUOTA,
}

# Plugins supply mode at runtime. A typo or a new mode must not grant tools.
_WRITABLE_MODES = ("ask", "workspace-ask", "auto", "workspace", "full-access")


class HarnessResumeError(SDKError):
    """A saved native conversation needs attention before another input."""

    def __init__(
        self,
        harness,
        reason,
        *,
        replacement=None,
        action=None,
        previous_project=None,
    ):
        super().__init__(reason)
        self.replacement = replacement
        self._detail = {
            "code": "harness_resume_unverified",
            "harness": harness,
            "message": reason,
            "action": action,
            "previous_project": previous_project,
            "replacement": replacement,
        }

    def detail(self):
        return {key: value for key, value in self._detail.items() if value}


@dataclass
class _Instance:
    entry: Any
    settings: dict
    backend: Any
    context: HarnessContext
    closed: bool = False
    failed: bool = False
    tasks: dict = field(default_factory=dict)


def _command_fact(kind, data, prior, *, account, cwd, after_turn):
    """What the chat records of a fact that a command reported, or None.

    A command bypasses ``_run_prepared``, which attests the facts of a turn.
    ``prior`` is the thread that the chat had, and ``account`` the one that
    this command has bound since.
    """
    if kind == HarnessEventKind.TURN_BOUNDARY:
        # It moves the end of the thread, and acknowledges no history that
        # the thread has yet to be handed.
        if after_turn is not None:
            data = {**data, "covered_through": after_turn}
        # It ran as its thread's account, which a thread from before accounts
        # were recorded does not have.
        ran_as = account or (prior and prior.namespace)
        return {**data, "namespace": ran_as} if ran_as else data
    thread = data.get("external_session_id")
    if not thread:
        return None
    if prior is None:
        # It opened the chat's first thread. The Harness names its account.
        return {**data, "cwd": str(cwd)}
    if thread != prior.thread_id:
        return data
    if prior.legacy:
        # A thread from before attested bindings stays as recorded. The
        # command tells nothing new about its account.
        return None
    return {**data, "namespace": prior.namespace, "cwd": str(cwd)}


async def _same_project(one, other):
    """Whether two paths lead to one directory, such as one through a link.

    Paths that are spelled alike do. Any others need the filesystem to say
    so: two names that only look alike are no proof, nor is a mount that
    numbers none of its directories.
    """
    # Windows Path equality folds case even on case-sensitive directories.
    if str(one) == str(other):
        return True

    def compare():
        is_dir, first = dir_stat(Path(one))
        other_dir, second = dir_stat(Path(other))
        return is_dir and other_dir and first is not None and first == second

    return await run_sync_io(compare)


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
            if entry.spec.create is None:
                raise SDKError("Select a configured Harness instance")
        except StaleContextError as exc:
            raise StaleContextError(
                f"backend_unavailable: Backend {backend_id!r}: {exc}",
            ) from exc
        return entry

    def approval_capabilities(self, backend_id):
        if backend_id == "qwenpaw":
            return None
        descriptor = self._registry.describe(backend_id)
        if descriptor and descriptor.status == "available":
            return descriptor.capabilities
        return None

    def require_available(self, backend_id):
        """Refuse a Harness that cannot run now.

        One that can may still be unable to join a chat that has turns of
        another. require_session_handoff refuses that one as well.
        """
        self._entry(backend_id)

    def require_session_handoff(self, backend_id):
        entry = self._entry(backend_id)
        if not entry.spec.capabilities.session_handoff:
            raise HarnessOperationNotSupportedError(
                f"Backend {backend_id!r} does not support switching within a chat",
            )

        return entry.spec.capabilities

    async def _chat(self, session_id, user_id, channel):
        """The chat of a session, where the host keeps chats."""
        manager = getattr(self._workspace, "chat_manager", None)
        chat_id = manager and await manager.get_chat_id_by_session(
            session_id,
            channel,
            user_id,
        )
        return await manager.get_chat(chat_id) if chat_id else None

    async def own_chat(self, session_id, user_id, channel):
        """Whether a session is a chat that a user opened in the Console."""
        return channel == "console" and own_console_chat(
            await self._chat(session_id, user_id, channel),
        )

    async def _resume_state(self, harness, identity):
        return await run_sync_io(
            self._store.harness_resume_state,
            harness=harness,
            **identity,
        )

    async def _record_delivery(self, identity, turn_id, phase, **data):
        await run_sync_io(
            self._store.record_delivery,
            **identity,
            turn_id=turn_id,
            phase=phase,
            data=data,
        )

    async def resume_binding(
        self,
        harness,
        identity,
        *,
        cwd=None,
        state: HarnessResumeState | None = None,
        verify_live=False,
        allow_legacy=False,
    ):
        """Check persisted ownership before launching a CLI or recording input.

        Only a chat a user opened in the Console can ask what to do with a
        thread that fails this. Any other continues its saved thread as it
        always did.
        """
        if self._store is None or not await self.own_chat(**identity):
            return None
        descriptor = self._registry.describe(harness)
        if descriptor is None or descriptor.status != "available":
            raise SDKError(
                f"backend_unavailable: Install or enable {harness!r} before continuing this chat.",
            )
        managed = bool(
            descriptor.capabilities
            and descriptor.capabilities.session_handoff,
        )
        # Older official Codex packages already created native bindings,
        # before the SDK could attest their account and working directory.
        if not managed and harness != "codex":
            return None
        if state is None:
            state = await self._resume_state(harness, identity)
        consent = None
        if managed and cwd is not None and state.revision:
            consent = {"revision": state.revision, "project": str(cwd)}
        refuse = partial(HarnessResumeError, harness, replacement=consent)
        if state.replacement and managed:
            if state.replacement["cwd"] != str(cwd):
                raise refuse(
                    "The project changed since you chose a new thread.",
                )
            return None

        binding = state.binding or {}
        thread_id = binding.get("external_session_id")
        if managed and not descriptor.capabilities.verified_resume:
            if binding and binding.get("cwd") != str(cwd):
                raise refuse(
                    "The project differs from the saved session.",
                    previous_project=binding.get("cwd"),
                )
            return None
        if not managed and (state.has_history or thread_id):
            raise refuse(
                "Update the Harness plugin to continue this chat.",
                action="update_plugin",
            )
        if not thread_id:
            if state.has_history and not (managed and state.first_visit):
                raise refuse("No original thread is recorded for this chat.")
            return None
        # JSON imports carry only a thread ID. Match the imported turn on
        # explicit admission, never when opening the chat or reading history.
        if (
            allow_legacy
            and managed
            and harness == "codex"
            and not binding.get("namespace")
            and not binding.get("cwd")
            and not state.receipt
            and not state.diverged
        ):
            from ...app.chats.provider_migration import (
                recover_codex_boundaries,
            )

            try:
                await recover_codex_boundaries(self._store, identity, self)
            except (SDKError, OSError, ValueError, RuntimeError) as exc:
                raise refuse(
                    "The original Codex turn could not be verified.",
                ) from exc
            state = await self._resume_state(harness, identity)
            if state.binding != binding or state.replacement:
                raise refuse("The chat changed. Try again.", replacement=None)
        namespace = binding.get("namespace")
        saved_cwd = binding.get("cwd")
        legacy = bool(allow_legacy and managed and state.legacy_codex)
        if legacy:
            # Such a thread lives in the workspace, where Codex always ran.
            # A chat whose project is another directory asks to leave it,
            # also when the Agent's default made it so. The workspace is
            # the same directory however its path is spelled, and is named
            # to the user as a project's path is.
            saved_cwd = self._workspace_dir
        elif not namespace or not saved_cwd:
            raise refuse(
                "This chat has no verified record of its original account and project.",
            )
        if cwd is not None and not await _same_project(saved_cwd, cwd):
            if legacy:
                home = await run_sync_io(normalize_project_dir, saved_cwd)
                saved_cwd = str(home)
            raise refuse(
                "The selected project differs from the saved thread's project.",
                previous_project=saved_cwd,
            )
        if state.diverged:
            raise refuse(
                "The native thread contains turns outside the active chat history.",
                action=(
                    "replace_diverged_thread"
                    if state.superseded
                    else "replace_incomplete_thread"
                ),
            )
        thread = HarnessThreadBinding(
            namespace,
            thread_id,
            state.receipt,
            legacy=legacy,
            legacy_fork_parent=state.legacy_fork_parent if legacy else None,
            history_files=state.history_files,
            interrupted=state.interrupted,
            failed=state.failed,
            account=state.account,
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
                raise refuse(
                    "The Harness could not verify the account, project and "
                    "active branch. If you switched accounts, switch back "
                    "to the original profile and try again.",
                ) from exc
        return thread

    async def _run_prepared(
        self,
        harness,
        backend,
        context,
        request,
        *,
        state: HarnessResumeState,
        turn_id=None,
        regenerating=False,
    ):
        async with AsyncExitStack() as stack:
            refuse = partial(HarnessResumeError, harness)
            identity = dict(
                session_id=context.session_id,
                user_id=context.user_id,
                channel=context.channel,
            )
            binding = context.thread_binding
            after_turn = state.handoff_after
            capabilities = self._entry(harness).spec.capabilities
            if capabilities.qwenpaw_mcp_projection:
                from .recall_mcp import RecallMCP

                if self._recall_mcp is None:
                    self._recall_mcp = RecallMCP()
                read = chat_record_reader(self._store, **identity)
                context = await stack.enter_async_context(
                    self._recall_mcp.bind(context, read),
                )
            if regenerating:
                # A resumed native thread could recall the discarded answer
                # even when the host has removed every public reference to it.
                context = replace(context, thread_binding=None)
                after_turn = 0
            prepared = await stack.enter_async_context(
                backend.prepare_turn(context, context.thread_binding),
            )
            if not capabilities.verified_resume:
                # A fresh session has seen no turns, even if this Harness
                # executed every previous turn in this chat.
                after_turn = 0
            elif not prepared.namespace and not (binding and binding.legacy):
                raise refuse("Missing native account namespace.")
            # The account of this turn is known also on a thread whose own
            # is not recorded.
            ran_as = prepared.account or prepared.namespace
            if binding is not None:
                # A regenerated legacy chat moves to a new, attested thread.
                # It is still handed to no other account than the known one.
                if (
                    prepared.namespace != binding.namespace
                    and not (regenerating and binding.legacy)
                ) or (binding.account and binding.account != ran_as):
                    raise refuse(
                        "The Harness account changed. Switch back to the "
                        "account that ran this chat's thread.",
                    )
                resumed = prepared.thread_id == binding.thread_id
                if regenerating and resumed:
                    raise refuse("Regeneration requires a new native thread.")
                if not regenerating and not resumed:
                    raise refuse(
                        "The Harness did not restore the saved thread.",
                    )
            origin = {}
            thread_origin = state.thread_origin
            if thread_origin:
                previous = thread_origin.get("previous_thread_id")
                if prepared.thread_id == previous:
                    raise refuse("The Harness returned the original thread.")
                origin = {"replacement_origin": thread_origin}
                after_turn = 0
            native = (
                capabilities.handoff_transport == "native"
                and not state.injection_unconfirmed
            )
            budget = None
            if (
                self._store is not None
                and after_turn is not None
                and prepared.handoff_budget is not None
            ):
                budget = await prepared.handoff_budget(request.prompt)

            async def render(form):
                return await run_sync_io(
                    build_handoff,
                    self._store,
                    identity,
                    form=form,
                    after_turn=after_turn,
                    budget=budget,
                    recall_tool="recall_history"
                    if capabilities.qwenpaw_mcp_projection
                    else None,
                )

            form = "items" if native else "inline"
            if capabilities.handoff_transport == "document":
                form = "document"
            handoff = await render(form)
            yield HarnessEvent(
                HarnessEventKind.SESSION_BOUND,
                data={
                    "external_session_id": prepared.thread_id,
                    "namespace": prepared.namespace,
                    "cwd": str(context.cwd),
                    **origin,
                },
            )

            async def record(phase, delivery):
                if turn_id:
                    await self._record_delivery(
                        identity,
                        turn_id,
                        phase,
                        harness=harness,
                        thread_id=prepared.thread_id,
                        namespace=prepared.namespace,
                        account=ran_as,
                        cwd=str(context.cwd),
                        after_turn=after_turn,
                        **delivery.dispatch_facts(),
                    )

            await record("dispatch", handoff)
            if handoff.messages:
                accepted = await backend.inject_history(
                    context,
                    prepared,
                    handoff.messages,
                )
                # A missing acknowledgement may mean the write already happened.
                if accepted is False:
                    handoff = await render("inline")
                    await record("fallback", handoff)
                elif accepted is not True:
                    raise SDKError("inject_history must return True or False")
            doc = handoff.document
            request = replace(
                request,
                prepared=prepared,
                prompt=handoff.prefix + request.prompt,
                history=doc.text if doc else "",
                history_path=doc.path if doc else None,
            )
            # A fork is made by the account that the turn ran under.
            async with aclosing(backend.run_turn(context, request)) as events:
                async for event in events:
                    if event.kind == HarnessEventKind.SESSION_BOUND:
                        if (
                            event.data.get("external_session_id")
                            != prepared.thread_id
                        ):
                            raise SDKError(
                                "The Harness changed threads during submission",
                            )
                        continue
                    if event.kind == HarnessEventKind.TURN_BOUNDARY and ran_as:
                        event = replace(
                            event,
                            data={**event.data, "namespace": ran_as},
                        )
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
                    if caps.handoff_transport == "native":
                        hooks.append("inject_history")
                    for name in hooks:
                        if not callable(getattr(backend, name, None)):
                            raise SDKError(
                                f"Harness {entry.spec.id!r} requires {name}()",
                            )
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
        device_preview=False,
    ):
        entry.assert_active()
        plugin = entry._context
        async with plugin._invocation(
            workspace_id=self._agent_id,
            session_id=session_id,
        ) as base:
            defaults = entry.device_settings()
            if device_preview:
                # Read the draft as saving it would: an empty field is removed.
                settings = {
                    key: value
                    for key, value in {**defaults, **settings}.items()
                    if value not in (None, "")
                }
            else:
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

                # External MCP tools can write outside a file sandbox. A
                # chat that a user opened in the Console gets them only for
                # a known writable policy. Any other session gets them as it
                # always did, and so does a plugin from before presets had a
                # mode. One that can join a chat has to declare the mode: a
                # preset without one is not known to be writable. The
                # read-only history reader is bound separately in
                # _run_prepared.
                declared = entry.spec.capabilities
                presets = declared.approval_presets
                if (
                    running
                    and presets
                    and (
                        declared.session_handoff
                        or any(p.mode for p in presets)
                    )
                    and await self.own_chat(session_id, user_id, channel)
                ):
                    chosen = {
                        key: settings[key]
                        for key in {k for p in presets for k in p.settings}
                        if settings.get(key) not in (None, "")
                    }
                    # Agent settings saved before a preset gained a key leave
                    # that key unset. They may then mean several presets, and
                    # every one of them must be writable.
                    meant = [p for p in presets if p.settings == chosen] or [
                        p
                        for p in presets
                        if chosen
                        and all(
                            key in p.settings and p.settings[key] == value
                            for key, value in chosen.items()
                        )
                    ]
                    if not meant or any(
                        p.mode not in _WRITABLE_MODES for p in meant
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
        from ...app.approvals.service import ApprovalIdentityPolicy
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
        decision = await service.wait_for_owned_approval(pending)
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
        device_preview=False,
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
                self._workspace.config,
                backend_id,
            )
        entry = self._entry(backend_id)
        managed_fork = (
            operation == "fork_session"
            and entry.spec.capabilities.session_handoff
            and await self.own_chat(session_id, user_id, channel)
        )
        if managed_fork:
            # The copy inherits the chat's project, and so runs there.
            cwd = await self._workspace.harness_project(
                self._workspace.config,
                await self._chat(session_id, user_id, channel),
            )
            boundary = arguments["boundary"]
            # A turn from before accounts were recorded names none. Its
            # thread may be known by another turn. That is not who made this
            # one, so it limits the fork and is not recorded.
            account = boundary.get("namespace") or await run_sync_io(
                self._store.harness_thread_account,
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                harness=backend_id,
                thread_id=boundary["external_session_id"],
            )
            if account:
                arguments["boundary"] = {**boundary, "namespace": account}
        async with self._invocation(
            entry,
            dict(settings or {}),
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            cwd=cwd,
            device_preview=device_preview,
        ) as (backend, context):
            if managed_fork:
                context = replace(context, managed_session=True)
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
                # The turn is forked from the thread recorded for it, as it
                # always was. Only the copy is confirmed: the account that
                # made it, and the turn that it ends with.
                if (
                    not isinstance(result, HarnessThreadBinding)
                    or not result.namespace
                    or (account and result.namespace != account)
                    or not result.thread_id
                    or result.thread_id == boundary["external_session_id"]
                    or result.receipt != boundary["boundary_id"]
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
        # A managed producer is cancelled during cleanup for many reasons.
        # Only the consumer has the original stop reason.
        receipts = []
        stream = entry._context._managed_stream(
            lambda: self._produce(
                entry,
                request,
                dict(settings or {}),
                cwd,
                on_interrupt=receipts.append,
            ),
            f"harness:{backend_id}",
        )
        try:
            async for item in stream:
                yield item
        except asyncio.CancelledError as exc:
            from ...tool_calls import CancelReason, cancellation_reason

            if (
                len(receipts) == 1
                and cancellation_reason(exc) == CancelReason.USER
            ):
                await self._record_delivery(
                    dict(
                        session_id=session_id,
                        user_id=str(request.user_id or session_id),
                        channel=request.channel,
                    ),
                    request.request_context[TRANSCRIPT_TURN_ID_CONTEXT_KEY],
                    "interrupted",
                    harness=backend_id,
                    receipt=receipts[0],
                )
            raise
        finally:
            await stream.aclose()

    # Keep wire translation and terminal persistence in the producer's lease.
    # pylint: disable-next=too-many-branches,too-many-statements
    async def _produce(
        self,
        entry,
        request,
        settings,
        cwd,
        *,
        on_interrupt=None,
    ):
        ephemeral = is_ephemeral_request(request)
        store = None if ephemeral else self._store
        session_bridge = None if ephemeral else self._session_bridge
        session_id = str(request.session_id)
        user_id = str(getattr(request, "user_id", "") or session_id)
        channel = str(getattr(request, "channel", "") or "")
        identity = dict(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        )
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
            request_context = getattr(request, "request_context", None) or {}
            turn_id = request_context.get(TRANSCRIPT_TURN_ID_CONTEXT_KEY)
            event_stream = None
            interrupted = None
            error_text, cancelled = "", False
            error_code = "harness_error"
            provider_error = None
            final_items = []
            # A regenerated turn that was saved before questions kept their
            # ids. It is taken out of the context when this one is saved.
            legacy_turn = None
            regenerating = False
            try:
                yield tagged(response.model_copy(deep=True))
                response.status = RunStatus.InProgress
                yield tagged(response.model_copy(deep=True))
                own = await self.own_chat(**identity)
                # Any other session sends such a request as a new turn, as
                # it always did.
                regenerating = own and bool(
                    request_context.get(REGENERATE_FROM),
                )
                managed = (
                    store is not None
                    and entry.spec.capabilities.session_handoff
                    and own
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
                state = None
                account = None
                if regenerating and (not managed or command):
                    raise ValueError(
                        "This Harness cannot regenerate this request",
                    )
                if (
                    regenerating
                    and session_bridge is not None
                    and (
                        legacy_turn := await session_bridge.prepare_rewind(
                            request,
                            store.replaced_append,
                            turn_id=turn_id,
                            **identity,
                        )
                    )
                    is None
                ):
                    # The replaced turn is in the saved context, where it
                    # cannot be found and so would stay next to the new one.
                    raise ValueError(
                        "The regeneration target is no longer the last turn",
                    )
                if managed:
                    binding = None
                    if command not in {"new", "clear"}:
                        state = await self._resume_state(
                            entry.spec.id,
                            identity,
                        )
                        binding = await self.resume_binding(
                            entry.spec.id,
                            identity,
                            cwd=context.cwd,
                            state=state,
                            allow_legacy=True,
                        )
                        if state.thread_origin and command:
                            raise HarnessResumeError(
                                entry.spec.id,
                                "Send a message before using commands in the new thread.",
                            )
                    context = replace(
                        context,
                        managed_session=True,
                        thread_binding=binding,
                    )
                    # A thread from before per-chat projects runs under the
                    # workspace's own path, as it always did. Regeneration
                    # opens a new one, under the path of the chat's project.
                    if binding and binding.legacy and not regenerating:
                        context = replace(context, cwd=self._workspace_dir)
                elif (
                    store is not None
                    and entry.spec.capabilities.fork_mode != "none"
                ):
                    if command not in {"new", "clear"}:
                        await self.resume_binding(
                            entry.spec.id,
                            identity,
                            cwd=context.cwd,
                        )
                    saved = await run_sync_io(
                        store.read_provider_state,
                        **identity,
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
                    own
                    and store is not None
                    and turn_id
                    and request_context.get(TRANSCRIPT_RECORDING_READY_KEY)
                )
                # Only this mark tells a command apart from a turn that a
                # thread answered.
                if guarded and (command or not managed):
                    await self._record_delivery(
                        identity,
                        turn_id,
                        "dispatch",
                        harness=entry.spec.id,
                        **({"managed_command": True} if managed else {}),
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
                    incoming = HarnessRunRequest(
                        prompt,
                        tuple(attachments),
                        on_interrupt=on_interrupt
                        if managed and not regenerating
                        else None,
                    )
                    if (
                        managed
                        and attachments
                        and not entry.spec.capabilities.attachments
                    ):
                        if not entry.spec.capabilities.attachment_paths:
                            raise HarnessOperationNotSupportedError(
                                "This Harness cannot receive uploads. "
                                "Paste text or select a Harness that supports files.",
                            )
                        incoming = self._name_uploads(incoming)
                    event_stream = (
                        self._run_prepared(
                            entry.spec.id,
                            backend,
                            context,
                            incoming,
                            state=state,
                            turn_id=turn_id,
                            regenerating=regenerating,
                        )
                        if managed
                        else backend.run_turn(context, incoming)
                    )
                async for event in event_stream:
                    if event.kind == HarnessEventKind.INPUT_ACCEPTED:
                        if guarded:
                            await self._record_delivery(
                                identity,
                                turn_id,
                                "accepted",
                                harness=entry.spec.id,
                                receipt=event.item_id,
                            )
                        items = []
                    elif event.kind in {
                        HarnessEventKind.SESSION_BOUND,
                        HarnessEventKind.TURN_BOUNDARY,
                    }:
                        if store is not None:
                            data = dict(event.data)
                            # Only the host knows which turns it handed over.
                            data.pop("covered_through", None)
                            prior = context.thread_binding
                            if managed and command:
                                data = _command_fact(
                                    event.kind,
                                    data,
                                    prior,
                                    account=account,
                                    cwd=context.cwd,
                                    after_turn=(
                                        state.handoff_after if state else None
                                    ),
                                )
                                if data is None:
                                    continue
                            if (
                                managed
                                and event.kind
                                == HarnessEventKind.SESSION_BOUND
                            ):
                                account = data.get("namespace")
                                if (
                                    prior is not None
                                    and data.get("external_session_id")
                                    == prior.thread_id
                                ):
                                    # A forked thread is known by the receipt
                                    # it inherited until it has a boundary of
                                    # its own. Binding it again keeps that.
                                    receipt = state.binding.get("fork_receipt")
                                    if receipt:
                                        data["fork_receipt"] = receipt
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
                                event.data.get("error"),
                            )
                            error_text = (
                                provider_error["message"]
                                if provider_error
                                else event.text
                                or "The Harness reported an error."
                            )
                            error_code = _FAILURE_CODES.get(
                                str(event.data.get("failure")),
                                error_code,
                            )
                            if managed and event.data.get("receipt"):
                                # The native turn is over. Its thread can
                                # be continued after it.
                                await self._record_delivery(
                                    identity,
                                    turn_id,
                                    "failed",
                                    harness=entry.spec.id,
                                    receipt=event.data["receipt"],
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
                        "code": error_code,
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
                # A regeneration that was refused before its turn was found
                # sent nothing, and keeps the saved context.
                refused = regenerating and legacy_turn is None
                if (
                    session_bridge is not None
                    and not reset_context
                    and not refused
                ):
                    await run_async_to_completion(
                        session_bridge.append_turn(
                            request=request,
                            response=response,
                            backend=entry.spec.id,
                            legacy=legacy_turn,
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

    @classmethod
    def _content_from_request(
        cls,
        request: Any,
    ) -> tuple[str, list[HarnessAttachment]]:
        return cls._content_from_blocks(
            content
            for message in getattr(request, "input", None) or []
            for content in getattr(message, "content", None) or []
        )

    @staticmethod
    def _content_from_blocks(
        blocks: Iterable[Any],
    ) -> tuple[str, list[HarnessAttachment]]:
        parts: list[str] = []
        attachments: list[HarnessAttachment] = []
        for content in blocks:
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

    @classmethod
    def leaves_thread(cls, blocks: Iterable[Any]) -> bool:
        """Whether a message is /new or /clear, which need no saved thread.

        ``blocks`` is its whole content. One with an attachment is a message
        to the Harness, whatever its text.
        """
        try:
            prompt, attachments = cls._content_from_blocks(blocks)
        except ValueError:
            # An empty request is refused where it is run.
            return False
        command = "" if attachments else cls._parse_command(prompt)[0]
        return command in {"new", "clear"}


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
