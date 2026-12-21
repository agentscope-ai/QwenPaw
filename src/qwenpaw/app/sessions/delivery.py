# -*- coding: utf-8 -*-
"""Bind authenticated producers to existing chats and submit host-owned work.

This integration boundary resolves workspace and adapter capabilities. The
session scheduler only needs the resulting request and admission policy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...exceptions import ConfigurationException
from ...runtime.session_input import (
    MAX_NOTICE_BYTES,
    ExternalNotice,
    InputReceipt,
    UserInput,
    authored_messages,
)
from ...schemas import AgentRequest
from ..channels.input_capacity import reserve_channel_input
from .runtime import InputBudget, RunRequest, foreground_tool_cancellation

if TYPE_CHECKING:
    from ..chats.models import ChatSpec


# Count the full source and addressing envelope as well as the event data.
# Idle sessions share a process limit independent of native user traffic.
MAX_WAITING_NOTICES = 64
MAX_SESSION_NOTICE_BYTES = 64 * 1024
notice_budget = InputBudget(4096, 8 * 1024 * 1024)


def reserve_notice(envelope, waiting):
    size = len(envelope.model_dump_json(exclude_none=True).encode())
    if size > MAX_NOTICE_BYTES:
        return None, "input_too_large"
    if (
        len(waiting) >= MAX_WAITING_NOTICES
        or size + sum(item.size for item in waiting) > MAX_SESSION_NOTICE_BYTES
    ):
        return None, "inbox_full"
    charge = notice_budget.reserve(size)
    return charge, None if charge else "capacity"


@dataclass(frozen=True)
class SessionView:
    """Address and execution state available to a trusted notice policy."""

    chat: ChatSpec
    active_run_id: str | None


@dataclass(frozen=True)
class StartWork:
    """An explicit mandate supplied by policy, scoped to one session."""

    input: UserInput
    start_only: bool = False

    def authorization(self):
        """Snapshot the policy decision, excluding generated message IDs."""
        return self.start_only, authored_messages(self.input.messages)


async def workspace_accepts_input(workspace) -> bool:
    wait_ready = getattr(workspace, "wait_execution_ready", None)
    if wait_ready is not None:
        try:
            await wait_ready()
        except (ConfigurationException, RuntimeError):
            return False
    return True


async def _channel_is_current(workspace, channel, envelope):
    current = await workspace.channel_manager.get_channel(channel.channel)
    return current is channel and (
        channel.channel == "console"
        or channel.session_source()
        == (envelope.source.account, envelope.source.generation)
    )


async def _channel_admission_error(workspace, channel, envelope, request):
    if not await _channel_is_current(workspace, channel, envelope):
        return "stale_generation"
    if channel.channel != "console":
        if await channel.deny_unauthorized_input(request):
            return "access_denied"
        if not await _channel_is_current(workspace, channel, envelope):
            return "stale_generation"
    return None


def prepare_channel_run(workspace, channel, envelope, request, stream=None):
    """Bind a delivery to the current workspace and channel."""
    console = channel.channel == "console"
    discard = getattr(channel, "discard_session_input", None)

    async def reauthorize():
        nonlocal discard
        reason = await _channel_admission_error(
            workspace,
            channel,
            envelope,
            request,
        )
        if reason == "access_denied":
            # The access gate owns the denial reply on this route.
            discard = None
        return reason is None

    async def release(status, receipt):
        original_source = (envelope.source.account, envelope.source.generation)
        if channel.session_source() != original_source:
            return
        reason = None
        if receipt and receipt.reason == "previous_stop_failed":
            reason = receipt.reason
        elif (
            receipt
            and envelope.intent == "steer"
            and receipt.reason
            not in (
                "authorization_changed",
                "authorization_unavailable",
            )
            and receipt.status in ("unconsumed", "failed")
        ):
            reason = "steer_not_applied"
        try:
            if reason and await reauthorize():
                await channel.report_session_input_failure(request, reason)
        finally:
            if discard and channel.session_source() == original_source:
                retained = (
                    item
                    for item in workspace.sessions.active_payloads(
                        envelope.session_id,
                    )
                    if item is not request
                )
                await discard(request, status, retained)

    return RunRequest(
        request,
        stream or channel.stream_one,
        workspace,
        channel.channel,
        workspace.chat_manager.mark_chat_finished,
        envelope=envelope,
        steering=getattr(workspace.config, "backend", "qwenpaw") == "qwenpaw",
        reauthorize=reauthorize,
        discard=release if not console else None,
        reserve_input=(
            reserve_channel_input
            if not console
            and envelope.source.account
            and envelope.intent != "stop"
            else None
        ),
        cancel_tools=foreground_tool_cancellation(
            getattr(workspace, "app_services", None),
            workspace,
            request.session_id,
        ),
    )


async def receive_channel(
    workspace,
    channel,
    envelope,
    request,
    stream=None,
    start_only=False,
    subscribe=False,
):
    """Preserve the admitted adapter's request, native reply handle and generation."""
    if not await workspace_accepts_input(workspace):
        return InputReceipt.for_input(envelope, "workspace_unavailable"), None

    async def authorize():
        return await _channel_admission_error(
            workspace,
            channel,
            envelope,
            request,
        )

    work = prepare_channel_run(workspace, channel, envelope, request, stream)
    return await workspace.sessions.admit(
        work,
        subscribe=subscribe,
        start_only=start_only,
        preempt_notification=(
            channel.channel == "console"
            and (subscribe or not start_only)
            and envelope.intent in ("auto", "follow_up")
            and not envelope.expected_run_id
        ),
        resolve_chat=workspace.chat_manager.get_chat,
        authorize=authorize if channel.channel != "console" else None,
        numbered=(
            channel.channel != "console"
            and bool(envelope.source.account)
            and envelope.intent in ("follow_up", "interrupt")
        ),
    )


async def control_channel_queue(
    workspace,
    channel,
    envelope,
    request,
    control,
):
    """Recheck authority on the command's native route before touching work."""
    if not await workspace_accepts_input(workspace):
        return InputReceipt.for_input(envelope, "workspace_unavailable"), ()

    async def authorize():
        chat = await workspace.chat_manager.get_chat(envelope.session_id)
        source = envelope.source
        if chat is None or (chat.channel, chat.session_id, chat.user_id) != (
            channel.channel,
            source.conversation,
            source.session_user,
        ):
            return "unknown_session"
        return await _channel_admission_error(
            workspace,
            channel,
            envelope,
            request,
        )

    caller = RunRequest(
        request,
        None,
        workspace,
        channel.channel,
        envelope=envelope,
    )
    return await workspace.sessions.control_numbered_inputs(
        caller,
        *control,
        authorize,
    )


async def deliver(
    workspace,
    envelope,
    native_request=None,
    context_grant=None,
):
    """Host IPC for an authenticated producer addressing an existing ChatSpec."""
    if isinstance(envelope.payload, ExternalNotice):
        # Keep the event and destination immutable across policy and storage I/O.
        envelope = envelope.model_copy(deep=True)
        if not await workspace_accepts_input(workspace):
            return InputReceipt.for_input(envelope, "workspace_unavailable")
    chat, reason = await workspace.sessions.resolve_destination(
        envelope.session_id,
        workspace.chat_manager.get_chat,
    )
    if reason:
        return InputReceipt.for_input(envelope, reason)
    source = envelope.source
    if isinstance(envelope.payload, ExternalNotice):

        def decide(view):
            policy = workspace.sessions.notice_policy
            if context_grant is None:
                return policy(envelope, view) if policy else None
            # A producer-specific grant permits only non-waking context.
            # Installed workspace policy can veto it, never upgrade it to work.
            if not context_grant(view.chat):
                return None
            if policy is None or policy(envelope, view) == "inject_context":
                return "inject_context"
            return None

        active = workspace.sessions.active_run(chat.id)
        view = SessionView(chat, active.run_id if active else None)
        directive = decide(view)
        if directive == "record_context":
            return await workspace.sessions.record_context(
                chat,
                envelope,
                workspace.chat_manager,
            )
        chat_id = chat.id
        address = chat.channel, chat.session_id, chat.user_id

        async def renewed_directive(run_id=None):
            current = await workspace.chat_manager.get_chat(chat_id)
            if (
                current is None
                or (current.channel, current.session_id, current.user_id)
                != address
            ):
                return None
            return decide(SessionView(current, run_id))

        if directive in ("inject", "inject_context"):
            if directive == "inject_context" and envelope.intent == "steer":
                return InputReceipt.for_input(envelope, "run_control_denied")
            if getattr(workspace.config, "backend", "qwenpaw") != "qwenpaw":
                return InputReceipt.for_input(envelope, "unsupported_backend")
            # A thread-local grant must never become chat-wide saved history.
            if directive == "inject_context" and (
                envelope.route.fields or envelope.route.requires_live_request
            ):
                return InputReceipt.for_input(envelope, "scoped_context")

            async def authorize_notice():
                run = workspace.sessions.active_run(chat_id)
                return (
                    run is not None
                    and await workspace_accepts_input(workspace)
                    and await renewed_directive(run.run_id) == directive
                    and not run.stopping
                    and workspace.sessions.active_run(chat_id) is run
                )

            work = RunRequest(
                None,
                None,
                workspace,
                envelope=envelope,
                reauthorize=authorize_notice,
                save_notice=directive == "inject_context",
                reserve_input=reserve_notice,
            )
            receipt, _ = await workspace.sessions.admit(work)
            return receipt
        if not isinstance(directive, StartWork):
            return InputReceipt.for_input(envelope, "unauthorized_source")
        # Only the host's installed policy supplies a mandate to start work.
        # The notice itself is never interpreted as a human instruction.
        messages = [
            message.model_copy(
                update={
                    "metadata": {
                        **(message.metadata or {}),
                        "session_input_origin": source.model_dump(mode="json"),
                        "input_id": envelope.input_id,
                        "correlation_id": envelope.correlation_id,
                        "causation_id": envelope.causation_id,
                    },
                },
            )
            for message in directive.input.messages
        ]
        request = AgentRequest(
            channel=chat.channel,
            session_id=chat.session_id,
            user_id=chat.user_id,
            input=messages,
            acl_sender_id=source.actor,
        )

        authorization = directive.authorization()

        async def still_authorized():
            renewed = await renewed_directive()
            return (
                isinstance(renewed, StartWork)
                and renewed.authorization() == authorization
            )

        # The policy mandate executes through the workspace. Its producer
        # holds no platform reply route and does not need a channel instance.
        work = RunRequest(
            request,
            workspace.stream_query,
            workspace,
            finished=workspace.chat_manager.mark_chat_finished,
            envelope=envelope,
            steering=getattr(workspace.config, "backend", "qwenpaw")
            == "qwenpaw",
            reauthorize=still_authorized,
            cancel_tools=foreground_tool_cancellation(
                getattr(workspace, "app_services", None),
                workspace,
                request.session_id,
            ),
        )
        receipt, _ = await workspace.sessions.admit(
            work,
            start_only=directive.start_only,
        )
        return receipt
    # An explicit native Stop may address another chat owned by its sender.
    # Keep the request's original conversation and reply handle for the ACL.
    targeted_native_stop = (
        chat.channel != "console"
        and envelope.intent == "stop"
        and envelope.expected_run_id is not None
        and native_request is not None
        and bool(source.session_user)
    )
    if (
        source.channel != chat.channel
        or (
            source.conversation != chat.session_id and not targeted_native_stop
        )
        or (
            source.session_user
            if source.session_user is not None
            else source.actor
        )
        != chat.user_id
    ):
        return InputReceipt.for_input(envelope, "unauthorized_source")
    if chat.channel == "console" and (
        source.actor != chat.user_id or source.actor != source.sender
    ):
        return InputReceipt.for_input(envelope, "unauthorized_source")
    messages = envelope.payload.messages
    channel = await workspace.channel_manager.get_channel(chat.channel)
    if channel is None:
        return InputReceipt.for_input(envelope, "channel_unavailable")
    native = chat.channel != "console"
    if native and channel.session_source() != (
        source.account,
        source.generation,
    ):
        return InputReceipt.for_input(envelope, "stale_generation")
    request = native_request
    if request is None:
        if native and envelope.route.requires_live_request:
            return InputReceipt.for_input(envelope, "native_route_unavailable")
        channel_meta = (
            {
                **envelope.route.fields,
                "_sdk_sender_id": source.sender,
                "_sdk_acl_sender_id": source.actor,
                "_sdk_message_ids": source.event_ids,
            }
            if native
            else {}
        )
        request = AgentRequest(
            channel=chat.channel,
            session_id=chat.session_id,
            user_id=chat.user_id,
            input=list(messages),
            acl_sender_id=source.actor,
            channel_meta=channel_meta,
        )
        if native:
            request._channel_command_parsed = True
    receipt, _ = await receive_channel(workspace, channel, envelope, request)
    return receipt
