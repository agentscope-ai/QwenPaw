# -*- coding: utf-8 -*-
"""Host authority for messages between a caller and its delegated task."""

from __future__ import annotations

import hashlib
from functools import partial
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .._session_request import is_review_request
from ..runtime.session_input import (
    ExternalNotice,
    InputSource,
    SessionInput,
    agent_request_text,
)
from ..schemas import AgentRequest, Message, TextContent
from . import task_store
from .chats.models import Address
from .chats.resolver import is_app_owned_chat
from .sessions.delivery import prepare_channel_run, workspace_accepts_input
from .outputs import admit_run, deliver_reference, follow_up_request
from .sessions.runtime import RunRequest


class ReturnRoute(BaseModel):
    """A live child reports only to the conversation that delegated it."""

    address: Address
    scope: str
    private_review: bool = False
    finished_at: float | None = None
    task_id: str = ""
    parent_id: str | None = None

    @classmethod
    def from_task(cls, record):
        return cls(
            scope=record["task_id"],
            private_review=task_store.from_private_review(record),
            task_id=record["task_id"],
            parent_id=record.get("parent_task_id"),
            finished_at=record.get("finished_at"),
            address=Address(
                workspace=record["caller_agent_id"],
                chat=record["caller_chat_id"],
                session=record["caller_session_id"],
                user=record["caller_user_id"],
                channel=record["caller_channel"],
            ),
        )


class TaskMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["steer", "inject", "follow_up", "revoke"]
    text: str = ""
    event_id: str = Field(min_length=1, max_length=128)
    require_running: bool = False

    @property
    def notice(self):
        return ExternalNotice(topic="agent", data=self.text)

    def envelope(self, address, payload, source):
        envelope = SessionInput.from_request(
            address.chat,
            payload,
            hashlib.sha256(self.text.encode()).hexdigest(),
        )
        envelope.source = source
        envelope.intent = self.action
        return envelope


def agent_source(task_id, agent_id, session_id, user_id):
    return InputSource(
        channel="agent",
        actor=agent_id,
        sender=agent_id,
        account=task_id,
        conversation=session_id,
        session_user=user_id,
    )


def _matches(workspace, chat, address):
    return bool(
        chat
        and not chat.archived
        and not is_app_owned_chat(chat)
        and Address.of(workspace, chat) == address,
    )


def _steer(workspace, address, source, body):
    run = workspace.sessions.active_run(address.chat)
    if (
        not run
        or run.stopping
        or run.request.owner is not workspace
        or not run.request.controller
        or run.request.controller.account != source.account
    ):
        raise ValueError("Stale task execution")
    message = Message(
        role="user",
        content=[
            TextContent(text=agent_request_text(source.actor, body.text)),
        ],
    )
    payload = AgentRequest(
        session_id=address.session,
        user_id=address.user,
        channel=address.channel,
        input=[message],
    )
    envelope = body.envelope(address, payload, source)
    envelope.expected_run_id = run.run_id
    return RunRequest(payload, None, workspace, "agent", envelope=envelope)


async def _follow_up(manager, workspace, address, source, body, record):
    """Preserve the child's tool scope and return address."""
    if address.channel != "console" or not await workspace_accepts_input(
        workspace,
    ):
        raise ValueError("Conversation unavailable")
    channel = await workspace.channel_manager.get_channel(address.channel)
    if not channel:
        raise ValueError("Conversation unavailable")
    payload = follow_up_request(
        address.session,
        address.user,
        address.channel,
        source,
        body.notice,
        origin="agent_message",
    )
    envelope = body.envelope(address, payload, source)
    work = prepare_channel_run(workspace, channel, envelope, payload)
    if record is None:
        return work
    if "continuation" not in record or task_store.from_private_review(record):
        raise ValueError("This task has no public continuation")
    parent = ReturnRoute.from_task(record)
    payload.root_session_id = parent.address.session
    payload.request_context.update(
        record["continuation"],
        root_agent_id=parent.address.workspace,
    )
    work.controller = agent_source(
        record["task_id"],
        parent.address.workspace,
        address.session,
        address.user,
    )
    work.trigger_path = tuple(record.get("trigger_path", ()))

    async def completed(answer):
        if not answer or not answer.text_content.strip():
            return
        reply = TaskMessage(
            action="inject",
            text=answer.text_content,
            event_id=envelope.input_id,
        )
        receipt = await _deliver(manager, parent, address.workspace, reply)
        if receipt.reason == "input_too_large":
            reply.text = task_store.summarize_result(
                {"output": [answer.model_dump(mode="json")]},
            )
            await _deliver(manager, parent, address.workspace, reply)

    work.stream = partial(channel.stream_one, on_completion=completed)
    return work


async def _deliver(manager, route, sender, body, record=None):
    address = route.address
    workspace = await manager.get_agent(address.workspace)
    source = agent_source(
        route.scope,
        sender,
        address.session,
        address.user,
    ).model_copy(update={"event_ids": (f"{body.action}:{body.event_id}",)})

    async def granted(chat):
        if not _matches(workspace, chat, address):
            return False
        if record:
            origin = ReturnRoute.from_task(record).address
            owner = await manager.get_agent(origin.workspace)
            if not _matches(
                owner,
                await owner.chat_manager.get_chat(origin.chat),
                origin,
            ):
                return False
        return not route.task_id or await task_store.can_delegate(
            route.task_id,
            route.parent_id,
            require_running=body.require_running,
        )

    if body.action == "inject":
        return await deliver_reference(
            workspace,
            address.chat,
            source,
            body.notice,
            granted,
        )
    if body.action == "steer":
        work = _steer(workspace, address, source, body)
    else:
        work = await _follow_up(
            manager,
            workspace,
            address,
            source,
            body,
            record,
        )
    return await admit_run(work, granted)


async def send_to_child(manager, record, body):
    route = ReturnRoute(
        scope=record["task_id"],
        task_id=record["task_id"],
        parent_id=record["parent_task_id"],
        address=Address(
            workspace=record["target_agent_id"],
            chat=record["target_chat_id"],
            session=record["target_session_id"],
            user=record["target_user_id"],
            channel="console",
        ),
    )
    return await _deliver(
        manager,
        route,
        record["caller_agent_id"],
        body,
        record,
    )


async def send_to_parent(manager, run, body):
    """A child can request a turn, but never takes control of the parent."""
    if body.action not in ("inject", "follow_up"):
        raise ValueError("Cannot control a parent")
    route = await _parent_route(run)
    if route.private_review:
        raise ValueError(
            "Private review messages cannot enter the conversation",
        )
    record = None
    if body.action == "follow_up" and route.parent_id:
        record = await task_store.get_task(route.parent_id)
        if not record:
            raise ValueError("Parent task unavailable")
    return await _deliver(
        manager,
        route,
        run.request.owner.agent_id,
        body,
        record,
    )


async def _parent_route(run):
    """Find the parent of a live call or delegated task."""
    work = run.request
    if work.caller:
        parent = work.caller()
        if not parent or parent.stopping or not parent.request.envelope:
            raise ValueError("The calling conversation has stopped")
        origin = parent.request
        payload = origin.payload
        if (
            origin.owner.sessions.active_run(origin.envelope.session_id)
            is not parent
        ):
            raise ValueError("The calling conversation has ended")
        return ReturnRoute(
            scope=run.run_id,
            parent_id=origin.controller.account if origin.controller else None,
            private_review=is_review_request(payload),
            address=Address(
                workspace=origin.owner.agent_id,
                chat=origin.envelope.session_id,
                session=payload.session_id,
                user=payload.user_id,
                channel=payload.channel,
            ),
        )
    if not work.controller:
        raise ValueError("No parent")
    record = await task_store.get_task(work.controller.account)
    if (
        not record
        or run.stopping
        or record["target_agent_id"] != work.owner.agent_id
        or record["target_chat_id"] != work.envelope.session_id
        or record["target_session_id"] != work.payload.session_id
        or record["target_user_id"] != work.payload.user_id
        or not record.get("caller_chat_id")
    ):
        raise ValueError("Inactive delegation")
    return ReturnRoute.from_task(record)
