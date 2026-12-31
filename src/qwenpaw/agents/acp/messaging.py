# -*- coding: utf-8 -*-
"""Connection-scoped inputs for a negotiated ACP session."""

from __future__ import annotations

import hashlib
import json
from uuid import uuid4

from acp import RequestError

from ...app.sessions.delivery import reserve_notice, workspace_accepts_input
from ...app.sessions.runtime import RunRequest
from ...runtime.session_input import (
    ExternalNotice,
    InputSource,
    SessionInput,
    UserInput,
)
from ...schemas import AgentRequest, Message, TextContent


class SessionMessaging:
    """Bind ACP controls to one registration without changing history keys."""

    def __init__(self, session_id: str, user_id: str):
        self.key = f"acp:{uuid4().hex}"
        self.source = InputSource(
            channel="acp",
            generation=self.key,
            actor=user_id,
            sender=user_id,
            conversation=session_id,
            session_user=user_id,
        )
        self.closed = False

    def close(self, workspace):
        self.closed = True
        if workspace is not None:
            workspace.sessions.discard_owned_notices(
                workspace,
                self.source.channel_principal,
            )

    def prompt(self, request: AgentRequest) -> SessionInput:
        return SessionInput(
            session_id=self.key,
            source=self.source,
            payload=UserInput(messages=tuple(request.input)),
        )

    async def deliver(self, workspace, params):
        """Return a live run identity or the host's admission receipt."""
        if not await workspace_accepts_input(workspace):
            raise RequestError.invalid_params(
                {"reason": "workspace_unavailable"},
            )
        if self.closed:
            raise RequestError.invalid_params({"reason": "session_closed"})
        if workspace.config.backend != "qwenpaw":
            raise RequestError.invalid_params(
                {"reason": "unsupported_backend"},
            )
        action = params.get("action")
        fields = {"action", "sessionId"}
        if action == "run" and params.keys() == fields:
            run = workspace.sessions.active_run(self.key)
            return {"runId": run.run_id if run else None}
        fields.update(("eventId", "text"))
        if action == "steer":
            fields.add("expectedRunId")
        if (
            action not in ("steer", "inject")
            or params.keys() != fields
            or any(
                not isinstance(v, str) or not v.strip()
                for v in params.values()
            )
        ):
            raise RequestError.invalid_params({"reason": "invalid_input"})

        async def authorized():
            active = workspace.sessions.active_run(self.key)
            return (
                not self.closed
                and active is not None
                and not active.stopping
                and active.request.owner is workspace
                and workspace.config.backend == "qwenpaw"
            )

        source = self.source.model_copy(
            update={"event_ids": (params["eventId"],)},
        )
        if action == "inject":
            envelope = SessionInput.for_notice(
                self.key,
                source,
                ExternalNotice(topic="acp", data=params["text"]),
            )
            work = RunRequest(
                None,
                None,
                workspace,
                envelope=envelope,
                reauthorize=authorized,
                reserve_input=reserve_notice,
            )
        else:
            message = Message(
                role="user",
                content=[TextContent(text=params["text"])],
            )
            request = AgentRequest(
                session_id=source.conversation,
                user_id=source.actor,
                channel=source.channel,
                input=[message],
            )
            body = json.dumps(params, sort_keys=True).encode()
            envelope = SessionInput.from_request(
                self.key,
                request,
                hashlib.sha256(body).hexdigest(),
            )
            envelope.source = source
            envelope.intent = "steer"
            envelope.expected_run_id = params["expectedRunId"]
            work = RunRequest(
                request,
                None,
                workspace,
                self.source.channel,
                envelope=envelope,
                reauthorize=authorized,
            )
        receipt, _ = await workspace.sessions.admit(work)
        return {
            "inputId": receipt.input_id,
            "runId": receipt.run_id,
            "status": receipt.status,
            "disposition": receipt.disposition,
            "reason": receipt.reason,
        }
