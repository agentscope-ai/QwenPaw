# -*- coding: utf-8 -*-
"""A2A 1.0 HTTP+JSON binding over authenticated background chat tasks."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool

from ...__version__ import __version__
from ...schemas import AgentRequest, Message, TextContent
from ...runtime.session_input import SessionInput
from ...utils.timeout import resolve_stream_task_timeout
from ...security.tool_guard.execution_level import ToolExecutionLevel
from .. import auth, task_artifacts, task_execution, task_runtime, task_store
from ..agent_context import get_agent_for_request
from ..visible_output import visible_message
from ..sessions.runtime import RunRequest, foreground_tool_cancellation
from ..sessions.delivery import workspace_accepts_input

router = APIRouter(tags=["a2a"])
_ENDPOINT = "/api/a2a"
_VERSION = "1.0"
_submissions: WeakValueDictionary[
    tuple[str, str],
    asyncio.Lock,
] = WeakValueDictionary()
_STATES = {
    task_store.STATE_RUNNING: "TASK_STATE_WORKING",
    task_store.STATE_COMPLETED: "TASK_STATE_COMPLETED",
    task_store.STATE_FAILED: "TASK_STATE_FAILED",
    task_store.STATE_TIMED_OUT: "TASK_STATE_FAILED",
    task_store.STATE_CANCELLED: "TASK_STATE_CANCELED",
}


@router.get("/.well-known/agent-card.json")
async def agent_card(request: Request):
    """Advertise the binding without exposing workspace or user data."""
    return {
        "name": "QwenPaw",
        "description": "Run text tasks in an isolated agent conversation.",
        "version": __version__,
        "supportedInterfaces": [
            {
                "url": str(request.base_url).rstrip("/") + _ENDPOINT,
                "protocolBinding": "HTTP+JSON",
                "protocolVersion": _VERSION,
            },
        ],
        "capabilities": {"streaming": True, "pushNotifications": False},
        "securitySchemes": {
            "bearer": {"httpAuthSecurityScheme": {"scheme": "bearer"}},
        },
        "securityRequirements": [{"schemes": {"bearer": {"list": []}}}],
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": "chat",
                "name": "Agent chat",
                "description": "Submit text, track the task and read its reply.",
                "tags": ["chat"],
            },
        ],
    }


class _Response(JSONResponse):
    media_type = "application/a2a+json"


class _ProtocolError(HTTPException):
    """An error code whose reason is safe to send to the remote agent."""


class _Route(APIRoute):
    """Use the protocol error envelope for binding and admission errors."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def dispatch(request):
            try:
                return await handle(request)
            except RequestValidationError:
                return _error(400, "INVALID_ARGUMENT")
            except _ProtocolError as exc:
                return _error(exc.status_code, exc.detail)
            except HTTPException as exc:
                return _error(exc.status_code, "TASK_UNAVAILABLE")

        return dispatch


def _error(code, reason):
    status = {
        401: "UNAUTHENTICATED",
        403: "PERMISSION_DENIED",
        404: "NOT_FOUND",
        409: "ALREADY_EXISTS",
        500: "INTERNAL",
        503: "UNAVAILABLE",
        504: "DEADLINE_EXCEEDED",
    }.get(code, "FAILED_PRECONDITION")
    if reason in ("CONTENT_TYPE_NOT_SUPPORTED", "INVALID_ARGUMENT"):
        status = "INVALID_ARGUMENT"
    return _Response(
        {
            "error": {
                "code": code,
                "status": status,
                "message": reason.replace("_", " ").capitalize(),
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                        "reason": reason,
                        "domain": "a2a-protocol.org",
                    },
                ],
            },
        },
        status_code=code,
        headers={"WWW-Authenticate": "Bearer"} if code == 401 else None,
    )


api = APIRouter(
    prefix=_ENDPOINT,
    route_class=_Route,
    default_response_class=_Response,
)


@dataclass(frozen=True)
class _Caller:
    workspace: Any
    identity: str

    @property
    def address(self):
        return {
            "caller_channel": "a2a",
            "caller_session_id": self.identity,
            "caller_user_id": self.identity,
            "caller_agent_id": self.workspace.agent_id,
        }

    def owns(self, record):
        return (
            record.get("source") == "external"
            and task_store.same_caller(record, self.address)
            and record.get("target_agent_id") == self.workspace.agent_id
        )

    async def read(self, task_id):
        record = await task_store.get_task(task_id)
        if not record or not self.owns(record):
            raise _ProtocolError(404, "TASK_NOT_FOUND")
        return record


def _credential(request: Request):
    # Host middleware can exempt loopback. A2A always needs an explicit
    # credential so two clients of the single-user host remain distinct.
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or not token
        or not auth.has_registered_users()
        or not auth.verify_token(token)
    ):
        raise _ProtocolError(401, "UNAUTHENTICATED")
    return token


async def _caller(request: Request):
    token = _credential(request)
    version = request.headers.get(
        "A2A-Version",
        request.query_params.get("A2A-Version"),
    )
    if version != _VERSION:
        raise _ProtocolError(400, "VERSION_NOT_SUPPORTED")
    workspace = await get_agent_for_request(request)
    key = hashlib.sha256(f"{workspace.agent_id}\0{token}".encode()).hexdigest()
    return _Caller(workspace, f"a2a:{key}")


def _timestamp(record):
    return record["finished_at"] or record["created_at"]


async def _reply(record):
    result = record["result"] or {}
    if record["artifacts"]:
        try:
            result = json.loads(
                await task_artifacts.read_artifact(
                    record["task_id"],
                    task_artifacts.RESULT_ARTIFACT_NAME,
                ),
            )
        except (ValueError, KeyError, OSError) as exc:
            raise _ProtocolError(500, "INVALID_AGENT_RESPONSE") from exc
    # Only the assistant's final message belongs on the public interface.
    for item in reversed(result.get("output") or []):
        if item.get("role") == "assistant" and item.get("type") == "message":
            return visible_message(Message.model_validate(item)).text_content
    return ""


async def _project(record, artifacts=True):
    state = record["state"]
    timestamp = datetime.fromtimestamp(_timestamp(record), timezone.utc)
    status = {
        "state": _STATES[state],
        "timestamp": timestamp.isoformat(timespec="milliseconds").replace(
            "+00:00",
            "Z",
        ),
    }
    task = {
        "id": record["task_id"],
        "contextId": record["target_session_id"],
        "status": status,
    }
    if state in (task_store.STATE_FAILED, task_store.STATE_TIMED_OUT):
        # Internal exceptions can contain local paths or provider data.
        status["message"] = {
            "messageId": f"{record['task_id']}-error",
            "contextId": record["target_session_id"],
            "taskId": record["task_id"],
            "role": "ROLE_AGENT",
            "parts": [{"text": f"Task {state.replace('_', ' ')}"}],
        }
    if artifacts and state == task_store.STATE_COMPLETED:
        text = await _reply(record)
        if text:
            task["artifacts"] = [
                {"artifactId": "reply", "parts": [{"text": text}]},
            ]
    return task


class _Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messageId: str = Field(min_length=1)
    role: Literal["ROLE_USER"]
    parts: list[dict] = Field(min_length=1)
    contextId: str | None = None
    taskId: str | None = None
    metadata: dict | None = None


class _Configuration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    returnImmediately: StrictBool = False
    acceptedOutputModes: list[str] | None = None
    historyLength: int | None = Field(None, ge=0)
    taskPushNotificationConfig: dict | None = None


class _Send(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: _Message
    configuration: _Configuration = Field(default_factory=_Configuration)
    metadata: dict | None = None


async def _submit(body, caller):
    message = body.message
    config = body.configuration
    if config.taskPushNotificationConfig is not None:
        raise _ProtocolError(400, "PUSH_NOTIFICATION_NOT_SUPPORTED")
    if message.taskId is not None:
        raise _ProtocolError(400, "UNSUPPORTED_OPERATION")
    modes = config.acceptedOutputModes
    if modes and not {"text/plain", "text/*", "*/*"}.intersection(modes):
        raise _ProtocolError(400, "CONTENT_TYPE_NOT_SUPPORTED")
    parts = []
    for part in message.parts:
        if (
            not isinstance(part.get("text"), str)
            or part.get("mediaType", "text/plain") != "text/plain"
            or {"raw", "url", "data"}.intersection(part)
        ):
            raise _ProtocolError(400, "CONTENT_TYPE_NOT_SUPPORTED")
        parts.append(part["text"])
    text = "\n".join(parts)
    if not text.strip() or not message.messageId.strip():
        raise _ProtocolError(400, "INVALID_ARGUMENT")
    # Do not forward client metadata, approval settings or reply addresses.
    digest = hashlib.sha256(
        json.dumps([message.contextId, parts]).encode(),
    ).hexdigest()
    key = hashlib.sha256(message.messageId.encode()).hexdigest()
    # Reserve only this message through admission, never during inference.
    async with _submissions.setdefault((caller.identity, key), asyncio.Lock()):
        chat = None
        if message.contextId is not None:
            chat = await caller.workspace.chat_manager.get_chat_by_identity(
                message.contextId,
                caller.identity,
                "a2a",
            )
            if not chat or chat.archived:
                raise _ProtocolError(404, "TASK_NOT_FOUND")

        record = await task_store.find_by_client_request(
            caller_session_id=caller.identity,
            client_request_id=key,
            caller=caller.address,
        )
        if not record:
            record = await _start(caller, chat, text, key, digest)
    if not caller.owns(record):
        raise _ProtocolError(404, "TASK_NOT_FOUND")
    if record["metadata"].get("digest") != digest:
        raise _ProtocolError(409, "MESSAGE_ID_CONFLICT")
    return record


async def _start(caller, chat, text, key, digest):
    workspace = caller.workspace
    if not await workspace_accepts_input(workspace):
        raise _ProtocolError(503, "TASK_UNAVAILABLE")
    if chat is None:
        chat = await workspace.chat_manager.get_or_create_chat(
            f"a2a:{uuid4().hex}",
            caller.identity,
            "a2a",
            name=text.strip()[:50],
        )
    session = chat.session_id
    task_id = f"task-{uuid4().hex[:12]}"
    payload = AgentRequest(
        session_id=session,
        user_id=caller.identity,
        channel="a2a",
        input=[
            Message(
                role="user",
                content=[
                    TextContent(
                        text=f"[External A2A agent requesting] {text}",
                    ),
                ],
            ),
        ],
        request_context={
            "root_agent_id": workspace.agent_id,
            "approval_level": ToolExecutionLevel.STRICT.value,
            "_background_task_id": task_id,
        },
    )
    work = RunRequest(
        payload,
        workspace.stream_query,
        workspace,
        "a2a",
        workspace.chat_manager.mark_chat_finished,
        envelope=SessionInput.from_request(chat.id, payload),
        replayable=False,
        cancel_tools=foreground_tool_cancellation(
            getattr(workspace, "app_services", None),
            workspace,
            session,
        ),
    )
    record = task_store.new_task_record(
        task_id=task_id,
        **caller.address,
        source="external",
        target_session_id=session,
        target_chat_id=chat.id,
        target_user_id=caller.identity,
        target_agent_id=workspace.agent_id,
        title=chat.name,
        client_request_id=key,
        metadata={"digest": digest},
        timeout_s=resolve_stream_task_timeout(None),
    )
    try:
        submission = await task_execution.submit(work, record)
    except task_execution.AdmissionRejected as exc:
        raise _ProtocolError(409, "TASK_UNAVAILABLE") from exc
    return await caller.read(submission["task_id"])


async def _wait_for_update(request, caller, record):
    """Wait on the existing runner. Disconnect never cancels the task."""
    running = task_runtime.get(record["task_id"])
    if running and running.asyncio_task:
        await asyncio.wait({running.asyncio_task}, timeout=15)
    else:
        # Another process may own the runner.
        await asyncio.sleep(1)
    if await request.is_disconnected():
        raise _ProtocolError(408, "CLIENT_DISCONNECTED")
    _credential(request)
    current = await caller.read(record["task_id"])
    if (
        current["state"] == task_store.STATE_RUNNING
        and time.time() > record["created_at"] + record["timeout_s"]
    ):
        # Never strand a blocking request if the terminal write failed.
        raise _ProtocolError(504, "DEADLINE_EXCEEDED")
    return current


async def _stream(request, caller, record):
    initial = await _project(record)

    async def events():
        yield f"data: {json.dumps({'task': initial})}\n\n"
        address = {"taskId": initial["id"], "contextId": initial["contextId"]}
        current = record
        try:
            while current["state"] == task_store.STATE_RUNNING:
                current = await _wait_for_update(request, caller, current)
                if current["state"] == task_store.STATE_RUNNING:
                    yield ": ping\n\n"
                    continue
                task = await _project(current)
                for artifact in task.get("artifacts", []):
                    update = {
                        **address,
                        "artifact": artifact,
                        "lastChunk": True,
                    }
                    yield f"data: {json.dumps({'artifactUpdate': update})}\n\n"
                status = {**address, "status": task["status"]}
                yield f"data: {json.dumps({'statusUpdate': status})}\n\n"
        except _ProtocolError as exc:
            if exc.status_code != 408:
                error = _error(exc.status_code, exc.detail)
                yield f"data: {error.body.decode()}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@api.post("/message:send")
async def send(body: _Send, request: Request, caller=Depends(_caller)):
    record = await _submit(body, caller)
    if not body.configuration.returnImmediately:
        while record["state"] == task_store.STATE_RUNNING:
            record = await _wait_for_update(request, caller, record)
    return {"task": await _project(record)}


@api.post("/message:stream")
async def send_stream(body: _Send, request: Request, caller=Depends(_caller)):
    record = await _submit(body, caller)
    return await _stream(request, caller, record)


@api.get("/tasks/{task_id}")
async def get_task(
    task_id: str,
    caller=Depends(_caller),
    historyLength: int | None = Query(None, ge=0),
):
    return await _project(await caller.read(task_id))


@api.post("/tasks/{task_id}:subscribe")
async def subscribe(task_id: str, request: Request, caller=Depends(_caller)):
    record = await caller.read(task_id)
    if record["state"] in task_store.TERMINAL_STATES:
        raise _ProtocolError(400, "UNSUPPORTED_OPERATION")
    return await _stream(request, caller, record)


@api.post("/tasks/{task_id}:cancel")
async def cancel(task_id: str, caller=Depends(_caller)):
    record = await caller.read(task_id)
    if record["state"] != task_store.STATE_RUNNING:
        raise _ProtocolError(400, "TASK_NOT_CANCELABLE")
    result = await task_execution.cancel(record)
    if not result["cancelled"]:
        raise _ProtocolError(400, "TASK_NOT_CANCELABLE")
    return await _project(await caller.read(task_id))


@api.get("/tasks")
async def list_tasks(
    caller=Depends(_caller),
    contextId: str | None = None,
    status: str | None = None,
    pageSize: int = Query(50, ge=1, le=100),
    pageToken: str = "",
    includeArtifacts: bool = False,
    statusTimestampAfter: AwareDatetime | None = None,
    historyLength: int | None = Query(None, ge=0),
):
    after = statusTimestampAfter.timestamp() if statusTimestampAfter else None

    def matches(item):
        return (
            caller.owns(item)
            and (not contextId or item["target_session_id"] == contextId)
            and (not status or _STATES[item["state"]] == status)
            and (after is None or _timestamp(item) >= after)
        )

    try:
        page, cursor, total = await task_store.counted_task_page(
            caller.identity,
            matches,
            pageSize,
            pageToken,
        )
    except ValueError as exc:
        raise _ProtocolError(400, "INVALID_ARGUMENT") from exc
    return {
        "tasks": [await _project(item, includeArtifacts) for item in page],
        "totalSize": total,
        "pageSize": pageSize,
        "nextPageToken": cursor or "",
    }


router.include_router(api)
