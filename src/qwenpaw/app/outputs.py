# -*- coding: utf-8 -*-
"""Delivery primitives shared by task and subscription outputs."""

from contextlib import aclosing

from ..constant import QWENPAW_MESSAGE_TAG_KEY, SESSION_NOTICE_SOURCE
from ..runtime.backends.session import session_harness
from ..runtime.session_input import SessionInput
from ..runtime.steer import notice_message
from ..schemas import AgentRequest
from .inbox_store import append_event
from .sessions.delivery import prepare_channel_run


def follow_up_request(
    session_id,
    user_id,
    channel,
    source,
    notice,
    origin="task_notification",
):
    """Start a turn with an external notice in the original chat."""
    request = AgentRequest(
        session_id=session_id,
        user_id=user_id,
        channel=channel,
        request_context={"source": origin},
    )
    request._notice = notice_message(source, notice)
    # Passive notices remain part of the turn that consumed them.
    request._notice.metadata = {QWENPAW_MESSAGE_TAG_KEY: SESSION_NOTICE_SOURCE}
    return request


async def deliver_reference(
    workspace,
    chat_id,
    source,
    notice,
    grant,
    on_settled=None,
):
    """Keep the grant attached until the inbox consumes the reference."""
    envelope = SessionInput.for_notice(chat_id, source, notice)
    return await workspace.deliver(
        envelope,
        context_grant=grant,
        on_settled=on_settled,
    )


async def admit_run(work, granted):
    """Admit a message while its destination and any task grant are live."""
    workspace = work.owner
    resolve = workspace.chat_manager.get_chat
    current = work.reauthorize

    async def allowed():
        if current and not await current():
            return False
        return await granted(await resolve(work.envelope.session_id))

    async def authorize():
        if not await allowed():
            return "authorization_changed"
        if work.payload._notice is not None:
            if (
                await session_harness(workspace, work.envelope.session_id)
                != "qwenpaw"
            ):
                return "unsupported_backend"
            work.steering = True
        return None

    work.reauthorize = allowed
    receipt, _ = await workspace.sessions.admit(
        work,
        resolve_chat=resolve,
        authorize=authorize,
    )
    return receipt


async def notify_chat(workspace, chat, text: str, kind: str, event_id: str):
    """Deliver a result once to the original conversation's Inbox."""
    await append_event(
        agent_id=workspace.agent_id,
        source_type="subscription" if kind != "review" else "task",
        source_id=chat.id,
        event_type=kind,
        event_id=event_id,
        status="success",
        title=chat.name or chat.id,
        body=text,
    )


def notification_grant(work, allowed, deliver):
    """Release a private task report only while the original grant is valid."""
    work.payload._publish_answer = allowed
    # The session finish callback marks the chat unread. Only a public
    # answer earns that signal, even when a private review succeeds.
    finished = work.finished
    work.finished = None

    async def completed(answer):
        if answer and answer.text_content.strip() and await allowed():
            work.finished = finished
            await deliver(answer.text_content)

    return completed


async def trigger(
    workspace,
    chat,
    delivery,
    granted,
    claim,
    deliver,
    on_settled,
):
    source, notice = delivery.reference()
    channel = await workspace.channel_manager.get_channel(chat.channel)
    if not channel:
        raise RuntimeError("Conversation channel unavailable")
    request = follow_up_request(
        chat.session_id,
        chat.user_id,
        chat.channel,
        source,
        notice,
        origin="subscription",
    )
    envelope = SessionInput.from_request(chat.id, request)
    envelope.source = source
    envelope.intent = "follow_up"

    async def completed(answer):
        if answer and answer.text_content.strip() and await work.reauthorize():
            await deliver(answer.text_content)

    async def stream(payload):
        # Consume before invoking the model. Replaying a started run after
        # a crash could repeat tools that have already changed the world.
        if not await claim() or not await work.reauthorize():
            return
        delivery.claimed = True
        async with aclosing(
            channel.stream_one(payload, on_completion=completed),
        ) as events:
            async for event in events:
                yield event

    work = prepare_channel_run(
        workspace,
        channel,
        envelope,
        request,
        stream,
    )
    work.on_settled = on_settled
    work.trigger_path = (*delivery.path, delivery.binding.id)
    return await admit_run(work, granted)
