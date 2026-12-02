# -*- coding: utf-8 -*-
"""Resolve trusted inputs to the existing chat and capture its execution route."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...exceptions import ConfigurationException
from ...runtime.session_input import (
    ExternalNotice,
    InputReceipt,
    UserInput,
    WaiterSignal,
)
from ...schemas import AgentRequest
from .runtime import RunRequest

if TYPE_CHECKING:
    from ..chats.models import ChatSpec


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


async def workspace_accepts_input(workspace) -> bool:
    wait_ready = getattr(workspace, "_wait_execution_ready", None)
    if wait_ready is not None:
        try:
            await wait_ready()
        except (ConfigurationException, RuntimeError):
            return False
    return True


def prepare_channel_run(workspace, channel, envelope, request, stream=None):
    """Bind a delivery to the current workspace and channel."""
    console = channel.channel == "console"
    identity = getattr(channel, "_identity", None)
    generation = identity() if identity else None

    async def reauthorize():
        current = await workspace.channel_manager.get_channel(channel.channel)
        if current is not channel or (identity and identity() != generation):
            return False
        if not console and await channel._access_control_gate(request):
            return False
        return True

    discard = getattr(channel, "discard_session_input", None)

    async def release(status):
        if channel.session_source() == (
            envelope.source.account,
            envelope.source.generation,
        ):
            await discard(request, status)

    return RunRequest(
        request,
        stream
        or (
            channel.stream_one if console else channel._stream_session_response
        ),
        workspace,
        channel.channel,
        workspace.chat_manager.mark_chat_finished,
        envelope=envelope,
        steering=getattr(workspace.config, "backend", "qwenpaw") == "qwenpaw",
        reauthorize=reauthorize,
        discard=release if discard else None,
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
    if await workspace.chat_manager.get_chat(envelope.session_id) is None:
        return InputReceipt.for_input(envelope, "unknown_session"), None
    work = prepare_channel_run(workspace, channel, envelope, request, stream)
    return await workspace.sessions.admit(
        work,
        subscribe=subscribe,
        start_only=start_only,
    )


async def deliver(workspace, envelope, native_request=None):
    """Host IPC for an authenticated producer addressing an existing ChatSpec."""
    chat = await workspace.chat_manager.get_chat(envelope.session_id)
    if chat is None:
        return InputReceipt.for_input(envelope, "unknown_session")
    source = envelope.source
    if isinstance(envelope.payload, WaiterSignal):
        return InputReceipt.for_input(envelope, "unsupported_waiter")
    if isinstance(envelope.payload, ExternalNotice):
        if not await workspace_accepts_input(workspace):
            return InputReceipt.for_input(envelope, "workspace_unavailable")
        policy = workspace.sessions.notice_policy
        active = workspace.sessions.active_run(chat.id)
        view = SessionView(chat, active.run_id if active else None)
        directive = policy(envelope, view) if policy else None
        if directive == "record_context":
            return await workspace.sessions.record_context(
                chat,
                envelope,
                workspace.chat_manager,
            )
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

        async def still_authorized():
            current = await workspace.chat_manager.get_chat(chat.id)
            policy = workspace.sessions.notice_policy
            return (
                current is not None
                and policy is not None
                and policy(envelope, SessionView(current, None)) == directive
            )

        # The policy mandate executes through the workspace. Its producer
        # holds no platform reply route and does not need a channel instance.
        work = RunRequest(
            request,
            workspace.stream_query,
            workspace,
            finished=workspace.chat_manager.mark_chat_finished,
            envelope=envelope,
            reauthorize=still_authorized,
        )
        receipt, _ = await workspace.sessions.admit(
            work,
            start_only=directive.start_only,
        )
        return receipt
    if (
        source.channel != chat.channel
        or source.conversation != chat.session_id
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
            if await channel._access_control_gate(request):
                return InputReceipt.for_input(envelope, "unauthorized_source")
            current = await workspace.channel_manager.get_channel(chat.channel)
            if current is not channel or channel.session_source() != (
                source.account,
                source.generation,
            ):
                return InputReceipt.for_input(envelope, "stale_generation")
    receipt, _ = await receive_channel(workspace, channel, envelope, request)
    return receipt
