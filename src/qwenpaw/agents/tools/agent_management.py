# -*- coding: utf-8 -*-
"""Tools and shared helpers for agent discovery and inter-agent chat."""

import asyncio
import json
import logging
import re
import time
from contextlib import contextmanager
from contextvars import Context
from typing import Any, Callable, Dict, Literal, Optional
from uuid import uuid4

import httpx
from agentscope.message import TextBlock
from agentscope.tool import ToolChunk
from agentscope.message import ToolResultState

from ...app.base_path import get_runtime_base_path
from ...config.config import load_agent_config
from ...config.utils import read_last_api_record
from ...constant import (
    QWENPAW_CLIENT_MESSAGE_ID_KEY,
    DEFAULT_SPAWN_FOREGROUND_TIMEOUT_SECONDS,
    DEFAULT_STREAM_TASK_TIMEOUT_SECONDS,
    MAX_TASK_WAIT_SECONDS,
    TASK_WAIT_HTTP_TIMEOUT_SECONDS,
)
from ...runtime.session_input import agent_request_text
from ...runtime.tool_registry import tool_descriptor
from ...tool_calls._context import CancelReason, ForegroundChat
from ...utils.runtime_api import (
    api_client,
    api_url_from_deployment,
    api_url_from_override,
    async_api_client,
    read_runtime_api,
)
from ...utils.timeout import (
    parse_positive_timeout_seconds as _parse_positive_timeout_seconds,
)

logger = logging.getLogger(__name__)

DEFAULT_AGENT_API_BASE_URL = "http://127.0.0.1:8088"
DEFAULT_AGENT_API_TIMEOUT = 30.0
AGENT_CHAT_STOP_TIMEOUT = 3.0
MAX_SPAWN_BATCH_SIZE = 10
MAX_SPAWN_BATCH_CONCURRENCY = 3


def resolve_agent_api_base_url(base_url: Optional[str] = None) -> str:
    """Discover the deployment root or return a trimmed explicit override.

    Priority:
    1. Explicit ``base_url`` argument
    2. Hub-managed runtime endpoint
    3. Last recorded API host, port and mount from config
    4. Built-in localhost fallback
    """
    if base_url:
        return base_url.rstrip("/")

    runtime = read_runtime_api()
    if runtime:
        host, port = runtime
        return f"http://{host}:{port}{get_runtime_base_path()}"

    record = read_last_api_record()
    if record is None:
        return f"{DEFAULT_AGENT_API_BASE_URL}{get_runtime_base_path()}"
    host = record.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    base_path = get_runtime_base_path(record.base_path)
    return f"http://{host}:{record.port}{base_path}"


def resolve_agent_api_endpoint(base_url: Optional[str] = None) -> str:
    """Resolve the API endpoint, not the root of the deployment."""
    if base_url:
        return api_url_from_override(base_url)
    return api_url_from_deployment(resolve_agent_api_base_url())


def _tool_text_response(text: str) -> ToolChunk:
    return ToolChunk(
        is_last=True,
        state=ToolResultState.SUCCESS,
        content=[TextBlock(type="text", text=text)],
    )


def _cooperative_cancel_response(tool_name: str) -> ToolChunk | None:
    """Return an ERROR result for a coordinator-owned single-tool cancel.

    A parent task cancellation, including a task-level timeout, means the
    whole agent turn is stopping and must keep propagating
    ``CancelledError``.  A cooperative cancellation
    raised by ``cancellable_wait`` has no pending task cancellation, so it is
    safe to expose it as a normal tool error and let the agent loop continue.
    """
    from ...tool_calls import (
        format_cancel_message,
        get_call_context,
    )

    ctx = get_call_context()
    current_task = asyncio.current_task()
    if (
        ctx is None
        or not ctx.cancel_event.is_set()
        or (current_task is not None and current_task.cancelling())
    ):
        return None

    if ctx.cancel_reason not in (
        CancelReason.USER,
        CancelReason.TIMEOUT,
        CancelReason.AGENT,
    ):
        return None
    reason = ctx.cancel_reason.value
    return ToolChunk(
        is_last=True,
        state=ToolResultState.ERROR,
        content=[
            TextBlock(
                type="text",
                text=format_cancel_message(tool_name, ctx.cancel_reason),
            ),
        ],
        metadata={"cancel_reason": reason},
    )


def _format_task_metadata(metadata: Any) -> str:
    """Expose short correlation IDs without replaying the stored payload."""
    if not isinstance(metadata, dict):
        return ""
    return " ".join(
        f"{key}={value}"
        for key, value in sorted(metadata.items())
        if (key == "id" or key.endswith("_id"))
        and isinstance(value, (str, int))
        and not isinstance(value, bool)
        and re.fullmatch(r"[^\s=\[\]]{1,128}", str(value))
    )


def normalize_id(id_to_normalize: Optional[str]) -> Optional[str]:
    """Trim surrounding whitespace and quotes from an ID."""
    if id_to_normalize is None:
        return None
    return id_to_normalize.strip().strip("\"'").strip()


def create_agent_api_client(
    base_url: Optional[str],
    default_timeout: float = DEFAULT_AGENT_API_TIMEOUT,
) -> httpx.Client:
    """Create an HTTP client targeting the local agent API."""
    normalized = resolve_agent_api_endpoint(base_url)
    return api_client(
        base_url=normalized,
        timeout=default_timeout,
    )


def generate_unique_session_id(from_agent: str, to_agent: str) -> str:
    """Generate a concurrency-safe session ID for inter-agent chat."""
    timestamp = int(time.time() * 1000)
    uuid_short = str(uuid4())[:8]
    return f"{from_agent}:to:{to_agent}:{timestamp}:{uuid_short}"


def resolve_calling_agent_id(from_agent: Optional[str] = None) -> str:
    """Resolve the calling agent ID.

    Priority:
    1. Explicit ``from_agent`` argument
    2. Current runtime agent context
    """
    if from_agent:
        return from_agent
    from ...app.agent_context import get_current_agent_id

    return get_current_agent_id()


def resolve_agent_session_id(
    from_agent: Optional[str],
    to_agent: str,
    session_id: Optional[str],
) -> str:
    """Resolve the effective session ID based on session reuse semantics."""
    caller_agent_id = resolve_calling_agent_id(from_agent)
    if not session_id:
        return generate_unique_session_id(caller_agent_id, to_agent)
    return session_id


def parse_agent_sse_line(line: str) -> Optional[Dict[str, Any]]:
    """Parse a single SSE line emitted by /console/chat."""
    stripped = line.strip()
    if stripped.startswith("data: "):
        try:
            return json.loads(stripped[6:])
        except json.JSONDecodeError:
            return None
    return None


def extract_agent_text_content(response_data: Dict[str, Any]) -> str:
    """Extract concatenated text blocks from an agent response payload."""
    try:
        output = response_data.get("output", [])
        if not output:
            return ""

        last_msg = output[-1]
        content = last_msg.get("content", [])

        text_parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text_parts.append(item.get("text", ""))

        return "\n".join(text_parts).strip()
    except (KeyError, IndexError, TypeError):
        return ""


def list_agents_data(
    base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch the configured agent list from the local API."""
    with create_agent_api_client(base_url) as client:
        response = client.get("/agents")
        response.raise_for_status()
        return response.json()


def extract_agent_ids(agent_list_data: Dict[str, Any]) -> set[str]:
    """Extract configured agent IDs from the /agents payload."""
    agents = agent_list_data.get("agents", [])
    if not isinstance(agents, list):
        return set()

    agent_ids = set()
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        agent_id = agent.get("id")
        if isinstance(agent_id, str) and agent_id:
            agent_ids.add(agent_id)
    return agent_ids


def agent_exists(
    to_agent: str,
    base_url: Optional[str] = None,
) -> bool:
    """Check whether the target agent exists in the configured agent list."""
    return to_agent in extract_agent_ids(list_agents_data(base_url))


def _delegation_limits(
    to_agent: str,
    allowed_tools: list[str] | None = None,
    skills: list[str] | None = None,
) -> dict[str, list[str]]:
    """Narrow the current run's limits only within its own workspace."""
    from ...app.sessions.runtime import current_tool_run

    run = current_tool_run()
    parent = {}
    if run and run.request.owner.agent_id == to_agent:
        parent = getattr(run.request.payload, "request_context", None) or {}

    limits = {}
    for key, requested in (
        ("subagent_allowed_tools", allowed_tools),
        ("subagent_skills", skills),
    ):
        inherited = parent.get(key)
        if isinstance(inherited, list):
            if requested is None:
                requested = inherited
            else:
                allowed = set(inherited)
                requested = [name for name in requested if name in allowed]
        if requested is not None:
            limits[key] = list(requested)
    return limits


def build_agent_chat_request(
    to_agent: str,
    text: str,
    session_id: Optional[str] = None,
    from_agent: Optional[str] = None,
    root_session_id: Optional[str] = None,
) -> tuple[str, Dict[str, Any], bool]:
    """Build the inter-agent chat payload and resolve the final session ID.

    Args:
        to_agent: Target agent ID
        text: Message text
        session_id: Optional session ID override
        from_agent: Calling agent ID (for identity prefix)
        root_session_id: Root session ID for cross-session approval routing

    Returns:
        Tuple of (final_session_id, request_payload, text_was_prefixed)
    """
    caller_agent_id = resolve_calling_agent_id(from_agent)
    final_session_id = resolve_agent_session_id(
        caller_agent_id,
        to_agent,
        session_id,
    )
    final_text = agent_request_text(caller_agent_id, text)
    request_payload: Dict[str, Any] = {
        "session_id": final_session_id,
        "user_id": caller_agent_id,
        "input": [
            {
                "role": "user",
                "content": [{"type": "text", "text": final_text}],
            },
        ],
        "request_context": {
            "root_agent_id": caller_agent_id,
            **_delegation_limits(to_agent),
        },
    }

    from ...app.agent_context import (
        is_current_in_background_task,
        is_current_subagent,
    )

    if is_current_subagent():
        # Preserve the caller's subagent identity across inter-agent
        # requests without opting the child into spawn-specific routing.
        request_payload["request_context"]["_caller_is_subagent"] = True
    if is_current_in_background_task():
        # Keep the background-task context across agent calls so downstream
        # submissions are not mistaken for top-level user submissions.
        request_payload["request_context"]["_caller_in_background_task"] = True

    # Add root_session_id as top-level field for approval routing
    if root_session_id:
        request_payload["root_session_id"] = root_session_id

    return final_session_id, request_payload, final_text != text


def _request_headers(
    to_agent: Optional[str],
) -> Dict[str, str]:
    """Build HTTP headers for agent chat requests.

    Args:
        to_agent: Target agent ID

    Returns:
        Dictionary of HTTP headers
    """
    headers = {}
    if to_agent:
        headers["X-Agent-Id"] = to_agent
    return headers


def _task_ownership_fields() -> Dict[str, Any]:
    """Caller identity and parent task for a nested submission.

    Reads the running turn's ContextVars instead of asking the model, so a
    tool can only attach to the task that is actually executing it. The
    user/channel pair is the owner identity of the chat in the current
    workspace; for a cross-agent call that owner is the calling agent.
    """
    from ...app.agent_context import (
        get_current_channel,
        get_current_session_id,
        get_current_task_id,
        get_current_user_id,
        peek_current_agent_id,
    )

    fields: Dict[str, Any] = {}
    session_id = get_current_session_id()
    if session_id:
        fields["caller_session_id"] = session_id
    agent_id = peek_current_agent_id()
    if agent_id:
        fields["caller_agent_id"] = agent_id
    user_id = get_current_user_id()
    if user_id:
        fields["caller_user_id"] = user_id
    channel = get_current_channel()
    if channel:
        fields["caller_channel"] = channel
    parent_task_id = get_current_task_id()
    if parent_task_id:
        fields["parent_task_id"] = parent_task_id
    return fields


@contextmanager
def _task_client(base_url):
    """Bind local tool requests to the host's direct caller identity."""
    from ...app import task_runtime
    from ...tool_calls import get_call_context

    with create_agent_api_client(base_url) as client:
        call = get_call_context()
        identity = _task_ownership_fields()
        # Standalone ACP sessions have no address in the HTTP host.
        if call is None or not identity.get("caller_channel"):
            yield client
            return
        with task_runtime.bind_caller(identity, call) as key:
            client.headers[task_runtime.CALLER_HEADER] = key
            yield client


def stream_agent_chat(
    base_url: Optional[str],
    request_payload: Dict[str, Any],
    to_agent: str,
    timeout: int,
    line_handler: Callable[[str], None] | None = None,
) -> list[str]:
    """Stream SSE lines from inter-agent chat."""
    lines: list[str] = []
    with create_agent_api_client(base_url, default_timeout=timeout) as client:
        with client.stream(
            "POST",
            "/console/chat",
            json=request_payload,
            headers=_request_headers(to_agent),
            timeout=timeout,
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if line:
                    lines.append(line)
                    if line_handler is not None:
                        line_handler(line)
    return lines


def collect_final_agent_chat_response(
    base_url: Optional[str],
    request_payload: Dict[str, Any],
    to_agent: str,
    timeout: int,
) -> Optional[Dict[str, Any]]:
    """Collect the last non-metadata SSE payload from inter-agent chat.

    Skips trailing ``turn_usage`` events so the caller receives
    the actual agent response instead of usage telemetry.
    """
    response_data: Optional[Dict[str, Any]] = None
    with create_agent_api_client(base_url) as client:
        with client.stream(
            "POST",
            "/console/chat",
            json=request_payload,
            headers=_request_headers(to_agent),
            timeout=timeout,
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if line:
                    parsed = parse_agent_sse_line(line)
                    if parsed and parsed.get("type") != "turn_usage":
                        response_data = parsed
    return response_data


async def collect_final_agent_chat_response_async(
    base_url: Optional[str],
    request_payload: Dict[str, Any],
    to_agent: str,
    timeout: float,
    delegation: ForegroundChat | None = None,
) -> Optional[Dict[str, Any]]:
    """Async SSE collect so coordinator cancel closes the HTTP stream.

    Unlike the sync ``to_thread`` path, cancelling this coroutine exits
    ``AsyncClient`` context managers and aborts the in-flight request.
    """
    normalized = resolve_agent_api_endpoint(base_url)
    response_data: Optional[Dict[str, Any]] = None
    async with async_api_client(
        base_url=normalized,
        timeout=httpx.Timeout(timeout),
    ) as client:
        async with client.stream(
            "POST",
            "/console/chat",
            json=request_payload,
            headers=_request_headers(to_agent),
        ) as response:
            response.raise_for_status()
            if delegation is not None:
                delegation.run_id = response.headers.get("X-QwenPaw-Run-Id")

            async for line in response.aiter_lines():
                if line:
                    parsed = parse_agent_sse_line(line)
                    if parsed and parsed.get("type") != "turn_usage":
                        response_data = parsed
    return response_data


async def stop_agent_chat_async(
    base_url: Optional[str],
    session_id: str,
    to_agent: str,
    timeout: float = AGENT_CHAT_STOP_TIMEOUT,
    cancel_reason: Optional[str] = None,
    initiator: Optional[str] = None,
    expected_run_id: str | None = None,
    expected_client_message_id: str | None = None,
) -> bool:
    """Stop an inter-agent chat running on the target agent.

    The console chat stream continues after its HTTP subscriber disconnects.
    Cancelling ``chat_with_agent`` must therefore call the target agent's
    explicit Stop endpoint instead of only closing the collection stream.

    ``initiator`` carries the caller session that gave up so the target's
    logs can attribute the stop (GH-8252).
    """
    normalized = resolve_agent_api_endpoint(base_url)
    async with async_api_client(
        base_url=normalized,
        timeout=httpx.Timeout(timeout),
    ) as client:
        params = {"chat_id": session_id}
        if expected_run_id is not None:
            params["expected_run_id"] = expected_run_id
        if expected_client_message_id is not None:
            params["expected_client_message_id"] = expected_client_message_id
        if cancel_reason:
            params["cancel_reason"] = cancel_reason
        if initiator:
            params["initiator"] = initiator
        response = await client.post(
            "/console/chat/stop",
            params=params,
            headers=_request_headers(to_agent),
        )
        response.raise_for_status()
        payload = response.json()
    return bool(payload.get("stopped")) if isinstance(payload, dict) else False


async def _stop_cancelled_agent_chat(
    session_id: str,
    to_agent: str,
    tool_name: str = "chat_with_agent",
    delegation: ForegroundChat | None = None,
) -> None:
    """Best-effort stop of a target chat after caller cancellation."""
    from ...tool_calls import get_call_context

    ctx = get_call_context()
    cancel_reason = (
        ctx.cancel_reason.value
        if ctx is not None and ctx.cancel_reason is not None
        else None
    )
    initiator = ctx.session_id if ctx is not None else None
    run_id = delegation.run_id if delegation else None
    client_id = None
    if delegation is not None and run_id is None:
        if delegation.claimed:
            # Local admission observes cancel_reason before replying.
            return
        client_id = delegation.client_message_id
    try:
        stopped = await asyncio.shield(
            stop_agent_chat_async(
                None,
                session_id,
                to_agent,
                cancel_reason=cancel_reason,
                initiator=initiator,
                expected_run_id=run_id,
                expected_client_message_id=client_id,
            ),
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(
            "Failed to stop target agent chat after cancellation: %s",
            exc,
            exc_info=True,
        )
        return
    if not stopped:
        logger.warning(
            "%s cancellation did not confirm target chat stop: %s",
            tool_name,
            session_id,
        )


def submit_agent_chat_task(
    base_url: Optional[str],
    request_payload: Dict[str, Any],
    to_agent: str,
    timeout: int,
    task_timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Submit an inter-agent chat task for background execution."""
    payload = dict(request_payload)
    if task_timeout is not None:
        payload["timeout"] = task_timeout
    with _task_client(base_url) as client:
        response = client.post(
            "/console/chat/task",
            json=payload,
            headers=_request_headers(to_agent),
            timeout=timeout,
        )
        if response.status_code == 409:
            try:
                detail = response.json().get("detail")
            except (AttributeError, ValueError):
                detail = None
            return {
                "error": detail or "A task is already running for this chat",
            }
        response.raise_for_status()
        return response.json()


def get_agent_chat_task_status(
    base_url: Optional[str],
    task_id: str,
    to_agent: Optional[str] = None,
    timeout: int = 10,
    caller_session_id: str | None = None,
) -> Dict[str, Any]:
    """Get the current status for a background inter-agent chat task."""
    with _task_client(base_url) as client:
        response = client.get(
            f"/console/chat/task/{task_id}",
            params={"caller_session_id": caller_session_id}
            if caller_session_id
            else {},
            headers=_request_headers(to_agent),
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()


def list_agent_chat_tasks(
    base_url: Optional[str],
    *,
    caller_session_id: str,
    state: Optional[str] = None,
    parent_task_id: Optional[str] = None,
    root_task_id: Optional[str] = None,
    limit: int = 50,
    cursor: Optional[str] = None,
    to_agent: Optional[str] = None,
    timeout: int = 10,
) -> Dict[str, Any]:
    """List background inter-agent tasks owned by one caller session."""
    params: Dict[str, Any] = {
        "caller_session_id": caller_session_id,
        "limit": limit,
    }
    for key, value in (
        ("state", state),
        ("parent_task_id", parent_task_id),
        ("root_task_id", root_task_id),
        ("cursor", cursor),
    ):
        if value:
            params[key] = value
    with _task_client(base_url) as client:
        response = client.get(
            "/console/chat/tasks",
            params=params,
            headers=_request_headers(to_agent),
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()


def wait_agent_chat_tasks(
    base_url: Optional[str],
    *,
    caller_session_id: str,
    task_ids: list[str],
    mode: str = "all",
    timeout: float = 30.0,
    to_agent: Optional[str] = None,
    request_timeout: float = TASK_WAIT_HTTP_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Wait for background tasks with one server-side long poll."""
    with _task_client(base_url) as client:
        response = client.post(
            "/console/chat/tasks/wait",
            json={
                "caller_session_id": caller_session_id,
                "task_ids": list(task_ids),
                "mode": mode,
                "timeout": timeout,
            },
            headers=_request_headers(to_agent),
            timeout=request_timeout,
        )
        response.raise_for_status()
        return response.json()


def cancel_agent_chat_task(
    base_url: Optional[str],
    *,
    task_id: str,
    caller_session_id: str,
    cascade: str = "request_cancel",
    to_agent: Optional[str] = None,
    timeout: int = 10,
) -> Dict[str, Any]:
    """Cancel a background task and, by default, its descendants."""
    with _task_client(base_url) as client:
        response = client.post(
            f"/console/chat/task/{task_id}/cancel",
            params={
                "caller_session_id": caller_session_id,
                "cascade": cascade,
            },
            headers=_request_headers(to_agent),
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()


def get_agent_chat_task_artifact(
    base_url: Optional[str],
    task_id: str,
    name: str,
    to_agent: Optional[str] = None,
    timeout: int = 10,
    caller_session_id: str | None = None,
) -> str:
    """Download one artifact of a background task as text."""
    with _task_client(base_url) as client:
        response = client.get(
            f"/console/chat/task/{task_id}/artifacts/{name}",
            params={"caller_session_id": caller_session_id}
            if caller_session_id
            else {},
            headers=_request_headers(to_agent),
            timeout=timeout,
        )
        response.raise_for_status()
        return response.text


def _load_task_artifact_result(
    task_id: str,
    status: Dict[str, Any],
    caller_session_id: str,
) -> Optional[Dict[str, Any]]:
    """Fetch the spilled full result for a finished task, if any."""
    for item in status.get("artifacts") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        try:
            payload = json.loads(
                get_agent_chat_task_artifact(
                    None,
                    task_id,
                    str(item["name"]),
                    caller_session_id=caller_session_id,
                ),
            )
        except (httpx.HTTPError, ValueError):
            logger.warning(
                "Failed to load task artifact %s for %s",
                item.get("name"),
                task_id,
                exc_info=True,
            )
            continue
        if isinstance(payload, dict):
            return payload
    return None


def format_agent_chat_text(
    response_data: Dict[str, Any],
    session_id: Optional[str] = None,
) -> str:
    """Format agent chat output as plain text for tool consumption."""
    text = extract_agent_text_content(response_data)
    parts: list[str] = []
    if session_id:
        parts.append(f"[SESSION: {session_id}]")
        parts.append("")
    parts.append(text or "(No text content in response)")
    return "\n".join(parts)


def format_background_submission_text(
    task_result: Dict[str, Any],
    session_id: str,
) -> str:
    """Format background submission result as plain text."""
    error = task_result.get("error")
    if error:
        return f"ERROR: {error}"

    task_id = task_result.get("task_id")
    if not task_id:
        return "ERROR: No task_id returned from server"

    lines = [
        f"[TASK_ID: {task_id}]",
        f"[SESSION: {session_id}]",
    ]
    timeout = task_result.get("timeout")
    if timeout is not None:
        lines.append(f"[TIMEOUT: {timeout}s]")
    return "\n".join(lines)


def _format_task_result(item: Dict[str, Any]) -> tuple[str, bool]:
    """Return text and whether it contains a result beyond task status."""
    result = item.get("result") or {}
    state = item.get("state") or result.get("status") or item.get("status")
    parts = [f"[TASK_ID: {item['task_id']}]", f"[STATE: {state}]"]
    if session_id := result.get("session_id"):
        parts.append(f"[SESSION: {session_id}]")
    if metadata := _format_task_metadata(item.get("metadata")):
        parts.append(metadata)
    text = extract_agent_text_content(result)
    error = result.get("error") or item.get("error")
    if error:
        text = error.get("message") if isinstance(error, dict) else error
    if text:
        return " ".join(parts) + "\n" + str(text), True
    if summary := item.get("result_summary"):
        parts.append(f"[SUMMARY: {summary}]")
    for artifact in item.get("artifacts") or []:
        parts.append(f"[ARTIFACT: {artifact['name']}]")
    return " ".join(parts), bool(summary)


def format_task_list_text(result: Dict[str, Any]) -> str:
    """Format one page of background tasks for tool consumption."""
    tasks = [
        item for item in result.get("tasks") or [] if isinstance(item, dict)
    ]
    lines = [f"[TASK_COUNT: {len(tasks)}]"]
    for item in tasks:
        parts = [
            f"[TASK_ID: {item.get('task_id')}]",
            f"[STATE: {item.get('state')}]",
        ]
        if item.get("title"):
            parts.append(f"[TITLE: {item.get('title')}]")
        if item.get("parent_task_id"):
            parts.append(f"[PARENT: {item.get('parent_task_id')}]")
        if item.get("result_summary"):
            parts.append(f"[SUMMARY: {item.get('result_summary')}]")
        if metadata := _format_task_metadata(item.get("metadata")):
            parts.append(metadata)
        lines.append(" ".join(parts))
    if result.get("next_cursor"):
        lines.append(f"[NEXT_CURSOR: {result['next_cursor']}]")
    return "\n".join(lines)


def format_cancel_text(result: Dict[str, Any]) -> str:
    """Format one cancel response for tool consumption."""
    lines = [
        f"[TASK_ID: {result.get('task_id')}]",
        f"[STATE: {result.get('state')}]",
        f"[CANCELLED: {'yes' if result.get('cancelled') else 'no'}]",
        f"[CASCADE: {result.get('cascade', 'request_cancel')}]",
    ]
    for item in result.get("descendants") or []:
        if isinstance(item, dict):
            lines.append(
                f"[DESCENDANT: {item.get('task_id')}] "
                f"[STATE: {item.get('state')}]",
            )
    return "\n".join(lines)


@tool_descriptor(
    async_execution=True,
    tool_type="internal",
    policy_name="ListAgents",
    ui_description="List configured agents from the local API",
    ui_icon="🤖",
)
async def list_agents() -> ToolChunk:
    """List configured agents and their IDs."""
    roster = await asyncio.to_thread(list_agents_data)
    lines = []
    for item in roster["agents"]:
        agent_id = item["id"]
        label = agent_id
        if not item.get("enabled", True) or not item.get(
            "available_in_chat",
            True,
        ):
            label += " [unavailable]"
        fields = [
            " ".join((item.get(key) or "").split())
            for key in ("name", "description")
        ]
        details = dict.fromkeys(
            value for value in fields if value and value != agent_id
        )
        lines.append(" — ".join([label, *details]))
    return _tool_text_response("\n".join(lines) or "(no agents)")


@tool_descriptor(
    async_execution=True,
    tool_type="internal",
    target_param="to_agent",
    policy_name="ChatWithAgent",
    ui_description=(
        "Send a message to another configured agent and wait for "
        "the response"
    ),
    ui_icon="💬",
)
async def chat_with_agent(
    to_agent: str,
    text: str,
    session_id: Optional[str] = None,
    timeout: int = 300,
) -> ToolChunk:
    """Ask a configured agent and return its reply and session ID.

    Args:
        to_agent: Agent ID.
        text: Message.
        session_id: Continue an existing conversation.
        timeout: Seconds before stopping the consultation.
    """
    normalized_to_agent = normalize_id(to_agent)
    normalized_session_id = normalize_id(session_id)
    if not normalized_to_agent:
        return _tool_text_response("ERROR: 'to_agent' is required for chat")
    if not text:
        return _tool_text_response("ERROR: 'text' is required for chat")

    target_exists = await asyncio.to_thread(
        agent_exists,
        normalized_to_agent,
        None,
    )
    if not target_exists:
        return _tool_text_response(
            f"Agent [{normalized_to_agent}] not exists",
        )

    # Get root_session_id from current context for cross-session approval
    from ...app.agent_context import (
        get_current_session_id,
        get_current_root_session_id,
    )

    caller_session_id = get_current_session_id() or ""
    caller_root_session = get_current_root_session_id()
    final_root_session = caller_root_session or caller_session_id

    final_session_id, request_payload, _ = build_agent_chat_request(
        normalized_to_agent,
        text,
        session_id=normalized_session_id,
        from_agent=None,
        root_session_id=final_root_session,
    )

    try:
        response_data = await _collect_foreground_agent_chat(
            request_payload,
            normalized_to_agent,
            final_session_id,
            timeout,
            tool_name="chat_with_agent",
        )
    except asyncio.CancelledError:
        cancel_response = _cooperative_cancel_response("chat_with_agent")
        if cancel_response is None:
            raise
        return cancel_response
    if not response_data:
        return _tool_text_response("(No response received)")

    return _tool_text_response(
        format_agent_chat_text(response_data, session_id=final_session_id),
    )


@tool_descriptor(
    async_execution=True,
    tool_type="internal",
    target_param="to_agent",
    policy_name="SubmitToAgent",
    ui_description="Submit a background task to another configured agent",
    ui_icon="📨",
)
async def submit_to_agent(
    to_agent: str,
    text: str,
    session_id: Optional[str] = None,
    task_timeout: float | int | str | None = None,
    metadata: Optional[Dict[str, Any]] = None,
    client_request_id: Optional[str] = None,
) -> ToolChunk:
    """Start a background task. Uncollected results normally wake this chat.

    Args:
        to_agent: Agent ID.
        text: Work to perform.
        session_id: Continue an existing conversation.
        task_timeout: Execution limit in seconds.
        metadata: Task labels (up to 16 KiB).
        client_request_id: Reuse this ID to retry without duplicating work.
    """
    normalized_to_agent = normalize_id(to_agent)
    normalized_session_id = normalize_id(session_id)
    if not normalized_to_agent:
        return _tool_text_response(
            "ERROR: 'to_agent' is required for submission",
        )
    if not text:
        return _tool_text_response(
            "ERROR: 'text' is required for submission",
        )

    parsed_timeout: Optional[int] = None
    if task_timeout is not None:
        try:
            parsed_timeout = _parse_positive_timeout_seconds(
                task_timeout,
                field_name="task_timeout",
            )
        except ValueError as exc:
            return _tool_text_response(f"ERROR: {exc}")
    if metadata is not None and not isinstance(metadata, dict):
        return _tool_text_response(
            "ERROR: 'metadata' must be a JSON object",
        )

    target_exists = await asyncio.to_thread(
        agent_exists,
        normalized_to_agent,
        None,
    )
    if not target_exists:
        return _tool_text_response(
            f"Agent [{normalized_to_agent}] not exists",
        )

    # Get root_session_id from current context for cross-session approval
    from ...app.agent_context import (
        get_current_session_id,
        get_current_root_session_id,
    )

    caller_session_id = get_current_session_id() or ""
    caller_root_session = get_current_root_session_id()
    final_root_session = caller_root_session or caller_session_id

    final_session_id, request_payload, _ = build_agent_chat_request(
        normalized_to_agent,
        text,
        session_id=normalized_session_id,
        from_agent=None,
        root_session_id=final_root_session,
    )
    request_payload.update(_task_ownership_fields())
    if metadata is not None:
        request_payload["metadata"] = metadata
    normalized_request_id = normalize_id(client_request_id)
    if normalized_request_id:
        request_payload["client_request_id"] = normalized_request_id

    result = await asyncio.to_thread(
        submit_agent_chat_task,
        None,
        request_payload,
        normalized_to_agent,
        int(DEFAULT_AGENT_API_TIMEOUT),
        parsed_timeout,
    )
    return _tool_text_response(
        format_background_submission_text(result, final_session_id),
    )


async def _finalize_background_fork(task_id: str, task_result: dict) -> None:
    """An explicit read can complete a fork before its watcher polls."""
    try:
        from ..fork_project import (
            finalize_fork_for_task,
            mark_fork_failed_for_task,
        )
        from ...config.context import get_current_workspace_dir

        ws = get_current_workspace_dir()
        if task_result.get("status") == "completed":
            await asyncio.to_thread(
                finalize_fork_for_task,
                task_id,
                workspace_dir=ws,
            )
        else:
            err = task_result.get("error") or {}
            reason = (
                err.get("message", "background task failed")
                if isinstance(err, dict)
                else "background task failed"
            )
            await asyncio.to_thread(
                mark_fork_failed_for_task,
                task_id,
                workspace_dir=ws,
                reason=str(reason),
            )
    except Exception:  # noqa: BLE001
        logger.warning(
            "Fork finalization on result retrieval failed for %s",
            task_id,
            exc_info=True,
        )


async def _read_task_result(task_id: str, caller_session_id: str) -> dict:
    item = await asyncio.to_thread(
        get_agent_chat_task_status,
        None,
        task_id,
        caller_session_id=caller_session_id,
    )
    if item.get("status") == "finished":
        if item.get("artifacts"):
            spilled = await asyncio.to_thread(
                _load_task_artifact_result,
                task_id,
                item,
                caller_session_id,
            )
            if spilled is not None:
                item["result"] = spilled
        if isinstance(item.get("result"), dict):
            await _finalize_background_fork(task_id, item["result"])
    return {**item, "task_id": task_id}


@tool_descriptor(
    async_execution=True,
    tool_type="internal",
    policy_name="GetAgentTasks",
    ui_description="List tasks or read their results",
    ui_icon="📋",
)
async def get_agent_tasks(
    task_ids: Optional[list[str]] = None,
    state: Optional[str] = None,
    parent_task_id: Optional[str] = None,
    limit: int = 20,
    cursor: Optional[str] = None,
) -> ToolChunk:
    """List tasks in this conversation or read results immediately.

    Args:
        task_ids: One ID for full text, several for summaries. Omit to list.
        state: running, completed, failed, cancelled or timed_out.
        parent_task_id: Only direct children of this task.
        limit: Page size (1–200).
        cursor: Continue from NEXT_CURSOR.
    """
    from ...app.agent_context import get_current_session_id

    if task_ids is not None:
        return await _task_results(task_ids, "all", 0)

    caller_session_id = get_current_session_id() or ""
    if not caller_session_id:
        return _tool_text_response(
            "ERROR: unable to resolve the caller session",
        )
    try:
        parsed_limit = int(limit)
    except (TypeError, ValueError):
        return _tool_text_response(
            "ERROR: 'limit' must be a number between 1 and 200",
        )
    if not 1 <= parsed_limit <= 200:
        return _tool_text_response("ERROR: 'limit' must be between 1 and 200")

    normalized_state = normalize_id(state) or None
    try:
        result = await asyncio.to_thread(
            list_agent_chat_tasks,
            None,
            caller_session_id=caller_session_id,
            state=normalized_state,
            parent_task_id=normalize_id(parent_task_id) or None,
            limit=parsed_limit,
            cursor=normalize_id(cursor) or None,
        )
    except httpx.HTTPStatusError as exc:
        return _tool_text_response(
            f"ERROR: list failed with HTTP {exc.response.status_code}",
        )
    except httpx.HTTPError as exc:
        return _tool_text_response(f"ERROR: list failed: {exc}")

    return _tool_text_response(format_task_list_text(result))


async def _wait_task_results(ids, session_id, mode, seconds, after=None):
    """Observe this run directly, or renew bounded polls for a remote host."""
    from ...app import task_runtime
    from ...app.sessions.runtime import current_tool_run, require_tool_run

    if current_tool_run() is not None:
        run = require_tool_run()
        owner = _task_ownership_fields()
        owner["caller_chat_id"] = run.request.envelope.session_id
        return await task_runtime.wait_for_tasks(
            ids,
            caller_session_id=session_id,
            caller=owner,
            mode=mode,
            timeout=seconds,
            inbox=run.inbox if seconds != 0 else None,
            after=after,
        )

    if ids is None or after is not None:
        raise ValueError(
            "Waiting for messages requires an active conversation",
        )
    deadline = None if seconds is None else time.monotonic() + seconds
    while True:
        window = MAX_TASK_WAIT_SECONDS
        if deadline is not None:
            window = min(window, max(0, deadline - time.monotonic()))
        result = await asyncio.to_thread(
            wait_agent_chat_tasks,
            None,
            caller_session_id=session_id,
            task_ids=ids,
            mode=mode,
            timeout=window,
        )
        if not result.get("timed_out") or (
            deadline is not None and time.monotonic() >= deadline
        ):
            return result


@tool_descriptor(
    async_execution=True,
    tool_type="internal",
    policy_name="WaitAgent",
    ui_description="Wait for agent messages or task completion",
    ui_icon="⏳",
)
async def wait_agent(
    task_ids: Optional[list[str]] = None,
    mode: Literal["any", "all"] = "all",
    timeout: Optional[int] = None,
) -> ToolChunk:
    """Wait for a peer message or task completion.

    Args:
        task_ids: If given, wait only for these tasks to finish.
        mode: Wait for all or any of the specified tasks.
        timeout: Optional seconds. Defaults to waiting until interrupted or ready.
    """
    if mode not in ("any", "all"):
        return _tool_text_response("ERROR: 'mode' must be any or all")
    if timeout is not None:
        try:
            timeout = _parse_positive_timeout_seconds(
                timeout,
                field_name="timeout",
            )
        except ValueError as exc:
            return _tool_text_response(f"ERROR: {exc}")
    return await _task_results(task_ids, mode, timeout)


async def _task_results(task_ids, mode, seconds, after=None):
    """A zero-second read and a wait share the same result delivery contract."""
    from ...app.agent_context import get_current_session_id
    from ...app.task_runtime import MAX_WAIT_TASKS, track_task_read
    from ...tool_calls import cancellable_wait

    caller = get_current_session_id()
    if not caller:
        return _tool_text_response(
            "ERROR: unable to resolve the caller session",
        )
    interrupted = None
    try:
        ids = _normalize_str_list(task_ids, "task_ids")
        if ids is not None:
            if not ids or any(not value.strip() for value in ids):
                raise ValueError(
                    "'task_ids' requires at least one non-empty ID",
                )
            ids = list(dict.fromkeys(value.strip() for value in ids))
            if len(ids) > MAX_WAIT_TASKS:
                raise ValueError(f"Expected at most {MAX_WAIT_TASKS} task IDs")

        if seconds == 0 and len(ids) == 1:
            tasks = [await _read_task_result(ids[0], caller)]
            timed_out = False
        else:
            pending = asyncio.create_task(
                _wait_task_results(ids, caller, mode, seconds, after),
            )
            try:
                result = await cancellable_wait(pending)
            finally:
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
            if result.get("activity") == "message":
                return _tool_text_response("Message received.")
            if result.get("activity") == "follow_up":
                return _tool_text_response("Agent follow-up queued.")
            tasks = result["tasks"]
            timed_out = seconds != 0 and result.get("timed_out")
            interrupted = result.get("interrupted")
    except (LookupError, PermissionError, ValueError) as exc:
        return _tool_text_response(f"ERROR: {exc}")
    except httpx.HTTPStatusError as exc:
        return _tool_text_response(
            f"ERROR: task lookup failed with HTTP {exc.response.status_code}",
        )
    except httpx.HTTPError as exc:
        return _tool_text_response(f"ERROR: task lookup failed: {exc}")

    lines, received = [], []
    for task in tasks:
        line, has_result = _format_task_result(task)
        lines.append(line)
        if has_result:
            received.append(task)
    if interrupted:
        lines.append(f"[WAIT_INTERRUPTED: {interrupted}]")
    elif timed_out:
        lines.append("[WAIT_TIMED_OUT: yes]")
    response = _tool_text_response("\n".join(lines))
    track_task_read(received)
    return response


@tool_descriptor(
    async_execution=True,
    tool_type="internal",
    policy_name="CancelAgentTask",
    ui_description="Cancel a background agent task",
    ui_icon="🛑",
)
async def cancel_agent_task(
    task_id: str,
    cascade: str = "request_cancel",
) -> ToolChunk:
    """Stop a background task.

    Args:
        task_id: Task to stop.
        cascade: request_cancel also stops descendants, terminate waits
            for them to exit, abandon leaves them running.
    """
    from ...app.agent_context import get_current_session_id

    normalized_task_id = normalize_id(task_id)
    if not normalized_task_id:
        return _tool_text_response("ERROR: 'task_id' is required to cancel")
    caller_session_id = get_current_session_id() or ""
    if not caller_session_id:
        return _tool_text_response(
            "ERROR: unable to resolve the caller session",
        )
    normalized_cascade = normalize_id(cascade) or "request_cancel"
    if normalized_cascade not in {"abandon", "request_cancel", "terminate"}:
        return _tool_text_response(
            "ERROR: 'cascade' must be abandon, request_cancel or terminate",
        )

    try:
        result = await asyncio.to_thread(
            cancel_agent_chat_task,
            None,
            task_id=normalized_task_id,
            caller_session_id=caller_session_id,
            cascade=normalized_cascade,
        )
    except httpx.HTTPStatusError as exc:
        return _tool_text_response(
            f"ERROR: cancel failed with HTTP {exc.response.status_code}",
        )
    except httpx.HTTPError as exc:
        return _tool_text_response(f"ERROR: cancel failed: {exc}")

    return _tool_text_response(format_cancel_text(result))


@tool_descriptor(
    async_execution=True,
    tool_type="internal",
    policy_name="SendMessage",
    ui_description="Send a message to another agent",
    ui_icon="💬",
)
async def send_message(
    target: str,
    message: str,
    mode: Literal["inject", "steer", "follow_up"] = "inject",
    wait: bool = False,
) -> ToolChunk:
    """Send a message to another agent.

    Args:
        target: Task ID or "parent".
        message: Message text.
        mode: inject adds context without waking, steer redirects a running
            child, follow_up requests a turn.
        wait: With steer or inject, wait for the running child's next message or completion.
    """
    if target != "parent" and not re.fullmatch(r"task-[a-f0-9]{12}", target):
        return _tool_text_response("ERROR: invalid target")
    if mode not in ("inject", "steer", "follow_up"):
        return _tool_text_response("ERROR: invalid message mode")

    def send(require_running):
        with _task_client(None) as client:
            response = client.post(
                f"/console/chat/task/{target}/input",
                json={
                    "action": mode,
                    "require_running": require_running,
                    "text": message,
                    "event_id": uuid4().hex,
                },
                timeout=DEFAULT_AGENT_API_TIMEOUT,
            )
            response.raise_for_status()
            return response.json()["disposition"]

    try:
        after = None
        if _coerce_bool(wait, field_name="wait"):
            from ...app.sessions.runtime import require_tool_run

            if target == "parent" or mode == "follow_up":
                raise ValueError(
                    "Wait requires steer or inject to a running child",
                )
            run = require_tool_run()
            if not run.inbox:
                raise ValueError("Waiting requires a live inbox")
            # Capture the caller's position before posting. A fast child can
            # reply before the HTTP acknowledgement reaches the sender.
            previous = run.inbox.agent_input(target)
            after = (previous.sequence or 0) if previous else 0
        disposition = await asyncio.to_thread(send, after is not None)
        if after is not None:
            return await _task_results([target], "all", None, after)
        return _tool_text_response(disposition)
    except ValueError as exc:
        return _tool_text_response(f"ERROR: {exc}")
    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        reason = (
            detail if isinstance(detail, str) else exc.response.reason_phrase
        )
        return _tool_text_response(
            f"ERROR: message rejected ({exc.response.status_code}): {reason}",
        )
    except httpx.HTTPError as exc:
        return _tool_text_response(f"ERROR: message failed: {exc}")


def _generate_subagent_session_id() -> str:
    """Generate a short session ID for a spawned subagent."""
    return f"sub-{str(uuid4())[:8]}"


def _json_safe_channel_meta(value: Any) -> Any:
    """Keep channel routing metadata safe to include in an HTTP payload."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        safe: dict[str, Any] = {}
        for key, raw_value in value.items():
            safe_value = _json_safe_channel_meta(raw_value)
            if safe_value is not None:
                safe[str(key)] = safe_value
        return safe
    if isinstance(value, (list, tuple)):
        safe_list = []
        for raw_value in value:
            safe_value = _json_safe_channel_meta(raw_value)
            if safe_value is not None:
                safe_list.append(safe_value)
        return safe_list
    return None


def _build_spawn_request_context(current_agent_id: str) -> dict[str, Any]:
    """Build approval routing metadata without changing child identity."""
    from ...app.agent_context import (
        get_current_approval_route,
        get_current_channel,
        get_current_root_session_id,
        get_current_session_id,
        get_current_user_id,
    )

    inherited = get_current_approval_route() or {}
    context: dict[str, Any] = {
        "root_session_id": (
            inherited.get("root_session_id")
            or get_current_root_session_id()
            or get_current_session_id()
            or ""
        ),
        "root_agent_id": current_agent_id,
        "root_run_id": inherited.get("root_run_id"),
        "parent_session_id": get_current_session_id() or "",
        "user_id": inherited.get("user_id") or get_current_user_id() or "",
        "channel": inherited.get("channel") or get_current_channel() or "",
        "_spawn_subagent": True,
    }
    safe_meta = _json_safe_channel_meta(inherited.get("channel_meta") or {})
    if isinstance(safe_meta, dict) and safe_meta:
        context["channel_meta"] = safe_meta
    if inherited.get("approval_level"):
        context["approval_level"] = inherited["approval_level"]

    # Subagents do not share the parent's chat, so the parent's resolved
    # project-dir list is handed down explicitly. Fork workers override
    # it (worktree wins the primary slot); everyone else uses it as the
    # session-slot snapshot (source "inherited").
    from ...config.context import get_current_project_dirs

    parent_dirs = get_current_project_dirs()
    if parent_dirs:
        context["inherited_project_dirs"] = [
            {"path": str(entry.path), "label": entry.label}
            for entry in parent_dirs
        ]
    return context


def _coerce_json_list(value: Any, field_name: str) -> Optional[list[Any]]:
    """Coerce a tool arg to ``list``; accept JSON-array strings from LLMs.

    Returns ``None`` when *value* is ``None``.  Raises ``ValueError`` for
    non-list values (after optional JSON decode of strings).
    """
    if value is None:
        return None
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(
                f"'{field_name}' must be a list or a JSON array string",
            )
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError(
                f"'{field_name}' must be a list or a JSON array string",
            ) from exc
        if not isinstance(parsed, list):
            raise ValueError(
                f"'{field_name}' JSON value must be an array, "
                f"got {type(parsed).__name__}",
            )
        return parsed
    raise ValueError(
        f"'{field_name}' must be a list or a JSON array string",
    )


def _normalize_str_list(
    value: Any,
    field_name: str,
) -> Optional[list[str]]:
    """Validate an optional list[str] tool argument.

    Accepts a real ``list[str]`` or a JSON array string (common LLM
    mis-serialization).  Returns ``None`` when *value* is ``None``.
    Raises ``ValueError`` when the value is not a list of strings
    (prevents ``list("abc")`` character-splitting on mistaken string
    inputs that are not JSON arrays).
    """
    if value is None:
        return None
    coerced = _coerce_json_list(value, field_name)
    assert coerced is not None
    if not all(isinstance(item, str) for item in coerced):
        raise ValueError(
            f"'{field_name}' must be a list of strings or null",
        )
    return list(coerced)


def _coerce_bool(
    value: Any,
    default: bool = False,
    *,
    field_name: str = "value",
) -> bool:
    """Parse a bool tool field; reject ambiguous truthiness.

    ``bool("false")`` / ``bool("null")`` are ``True`` in Python — only
    accept explicit bool / ``0|1`` / known true/false strings.  Anything
    else raises ``ValueError`` (no ``bool(value)`` fallthrough).
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off"):
            return False
    raise ValueError(
        f"'{field_name}' must be a boolean "
        f"(or 0/1 / true/false / yes/no / on/off)",
    )


def _foreground_wait_seconds(parsed_timeout: Optional[int]) -> int:
    """HTTP wait for spawn foreground; omit uses the spawn-only default."""
    if parsed_timeout is None:
        return int(DEFAULT_SPAWN_FOREGROUND_TIMEOUT_SECONDS)
    return parsed_timeout


def _foreground_http_timeout(wait_seconds: int) -> float:
    """Keep foreground HTTP alive while the Coordinator owns its deadline."""
    from ...tool_calls import (
        COORDINATOR_OWNED_EXEC_TIMEOUT_SECS,
        get_call_context,
    )

    if get_call_context() is not None:
        return float(COORDINATOR_OWNED_EXEC_TIMEOUT_SECS)
    return float(wait_seconds)


async def _collect_foreground_agent_chat(
    request_payload: Dict[str, Any],
    to_agent: str,
    session_id: str,
    wait_seconds: int,
    *,
    tool_name: str,
) -> Dict[str, Any]:
    """Collect a foreground agent chat with a shared cancel contract."""
    from ...tool_calls import cancellable_wait, get_call_context

    ctx = get_call_context()
    delegation = None
    if ctx is not None and ctx.run_id is not None:
        from ...app.sessions.runtime import tool_run

        owner = tool_run.get()
        parent = owner() if owner else None
        delegation = ForegroundChat(to_agent, session_id)
        if parent and parent.run_id == ctx.run_id:
            delegation.caller = owner
        ctx.foreground_chats[delegation.client_message_id] = delegation
        message = request_payload["input"][0]
        message.setdefault("metadata", {})[
            QWENPAW_CLIENT_MESSAGE_ID_KEY
        ] = delegation.client_message_id
    collecting = asyncio.create_task(
        collect_final_agent_chat_response_async(
            None,
            request_payload,
            to_agent,
            _foreground_http_timeout(wait_seconds),
            delegation=delegation,
        ),
    )
    try:
        return await cancellable_wait(
            collecting,
            fallback_secs=float(wait_seconds),
            as_kill_deadline=True,
        )
    except asyncio.CancelledError:
        if delegation is not None:
            delegation.cancel_reason = ctx.cancel_reason or CancelReason.USER
        if not collecting.done():
            collecting.cancel()
            await asyncio.gather(collecting, return_exceptions=True)
        await _stop_cancelled_agent_chat(
            session_id,
            to_agent,
            tool_name=tool_name,
            delegation=delegation,
        )
        raise
    finally:
        if delegation is not None:
            ctx.foreground_chats.pop(delegation.client_message_id, None)


def _watchdog_timeout_from_submit_result(task_result: Any) -> int:
    """Prefer the ``/chat/task`` echo; never invent a third default.

    Must use :data:`DEFAULT_STREAM_TASK_TIMEOUT_SECONDS` — the same
    symbol as ``resolve_stream_task_timeout``. Do not hardcode 3600.
    """
    raw = None
    if isinstance(task_result, dict):
        raw = task_result.get("timeout")
    if raw is not None:
        try:
            return _parse_positive_timeout_seconds(
                raw,
                field_name="timeout",
            )
        except ValueError:
            pass
    return int(DEFAULT_STREAM_TASK_TIMEOUT_SECONDS)


def _normalize_batch(
    value: Any,
) -> Optional[list[Dict[str, Any]]]:
    """Normalize ``batch`` to ``list[dict]`` or ``None``.

    Accepts a real list or a JSON array string.  Empty placeholders are
    treated as "field not supplied" so Responses-compatible models that
    emit ``""``, ``[]``, or ``"[]"`` can still use single-task mode.
    This compatibility rule stays batch-specific because empty values
    have security-relevant meanings for fields such as ``allowed_tools``.
    """
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    coerced = _coerce_json_list(value, "batch")
    if not coerced:
        return None
    return coerced  # type: ignore[return-value]


async def _build_subagent_request_context(
    current_agent_id: str,
    allowed_tools: Optional[list[str]] = None,
    skills: Optional[list[str]] = None,
    extra: Optional[dict] = None,
) -> dict[str, Any]:
    """Build request_context with approval routing + tool/skill filters."""
    rc = _build_spawn_request_context(current_agent_id)
    try:
        agent_config = await asyncio.to_thread(
            load_agent_config,
            current_agent_id,
        )
        subagent_model = agent_config.subagent_model
        if subagent_model is not None:
            rc["model_slot_override"] = subagent_model.model_dump()
    except Exception:  # pylint: disable=broad-exception-caught
        # Subagents must remain usable when an optional per-agent model
        # override cannot be loaded from a stale or synthetic test identity.
        pass
    if extra:
        rc.update(extra)
    rc.update(_delegation_limits(current_agent_id, allowed_tools, skills))
    return rc


@tool_descriptor(
    async_execution=True,
    tool_type="internal",
    policy_name="SpawnSubagent",
    ui_description="Spawn an ephemeral sub-task within the current workspace",
    ui_icon="🔀",
)
async def spawn_subagent(  # pylint: disable=too-many-return-statements
    task: str,
    fork: bool | str | int = False,
    background: bool | str | int = False,
    timeout: int | float | str | None = None,
    allowed_tools: Optional[list[str] | str] = None,
    skills: Optional[list[str] | str] = None,
    batch: Optional[list[Dict[str, Any]] | str] = None,
) -> ToolChunk:
    """Run a temporary worker in this workspace.

    Args:
        task: Task for a fresh conversation, or empty for batch.
        fork: Copy saved session state and isolate Git changes in a worktree.
        background: Return a task ID immediately.
        timeout: Seconds. Default 600 foreground, 3600 background.
        allowed_tools: Narrow inherited tools. [] excludes workspace tools.
        skills: Restrict workspace skills. [] excludes them.
        batch: Up to 10 background tasks. Each item takes task and optional
            fork, timeout, allowed_tools and skills.
    """
    try:
        batch = _normalize_batch(batch)
    except ValueError as exc:
        return _tool_text_response(f"ERROR: {exc}")

    if batch is not None:
        if task and task.strip():
            return _tool_text_response(
                "ERROR: 'task' and 'batch' are mutually exclusive. "
                "Pass task='' with 'batch' for multiple subagents.",
            )
        # Top-level fork/background/timeout/allowed_tools/skills are
        # ignored in batch mode — do not normalize/coerce them here or
        # LLM placeholder strings would block dispatch.
        return await _spawn_batch(batch)

    if not task or not task.strip():
        return _tool_text_response(
            "ERROR: 'task' is required for spawn_subagent "
            "(use task='' only with batch=...)",
        )

    try:
        allowed_tools = _normalize_str_list(
            allowed_tools,
            "allowed_tools",
        )
        skills = _normalize_str_list(skills, "skills")
        fork = _coerce_bool(fork, default=False, field_name="fork")
        background = _coerce_bool(
            background,
            default=False,
            field_name="background",
        )
        parsed_timeout: Optional[int] = None
        if timeout is not None:
            parsed_timeout = _parse_positive_timeout_seconds(
                timeout,
                field_name="timeout",
            )
    except ValueError as exc:
        return _tool_text_response(f"ERROR: {exc}")

    from ...app.agent_context import get_current_agent_id

    current_agent_id = get_current_agent_id()
    if not current_agent_id:
        return _tool_text_response(
            "ERROR: unable to resolve current agent ID",
        )

    subagent_session_id = _generate_subagent_session_id()

    if fork:
        return await _spawn_forked_subagent(
            task=task,
            current_agent_id=current_agent_id,
            subagent_session_id=subagent_session_id,
            background=background,
            timeout=parsed_timeout,
            allowed_tools=allowed_tools,
            skills=skills,
        )

    request_context = await _build_subagent_request_context(
        current_agent_id,
        allowed_tools=allowed_tools,
        skills=skills,
    )
    request_payload = {
        "session_id": subagent_session_id,
        "input": [
            {
                "role": "user",
                "content": [{"type": "text", "text": task}],
            },
        ],
        "request_context": request_context,
    }

    if background:
        result = await asyncio.to_thread(
            submit_agent_chat_task,
            None,
            {**request_payload, **_task_ownership_fields()},
            current_agent_id,
            int(DEFAULT_AGENT_API_TIMEOUT),
            parsed_timeout,
        )
        return _tool_text_response(
            format_background_submission_text(
                result,
                subagent_session_id,
            ),
        )

    response_data = await _collect_foreground_agent_chat(
        request_payload,
        current_agent_id,
        subagent_session_id,
        _foreground_wait_seconds(parsed_timeout),
        tool_name="spawn_subagent",
    )
    if not response_data:
        return _tool_text_response(
            "(No response received from subagent)",
        )

    return _tool_text_response(
        format_agent_chat_text(
            response_data,
            session_id=subagent_session_id,
        ),
    )


def _chunk_text(chunk: ToolChunk) -> str:
    """Extract plain text from a ToolChunk, if present."""
    if not chunk.content:
        return ""
    block = chunk.content[0]
    text = getattr(block, "text", None)
    return text if isinstance(text, str) else str(block)


async def _spawn_batch(
    specs: list[Dict[str, Any]],
) -> ToolChunk:
    """Dispatch multiple subagents in parallel as background tasks."""
    if not isinstance(specs, list) or not specs:
        return _tool_text_response(
            "ERROR: 'batch' must be a non-empty list",
        )
    if len(specs) > MAX_SPAWN_BATCH_SIZE:
        return _tool_text_response(
            f"ERROR: batch size {len(specs)} exceeds "
            f"maximum of {MAX_SPAWN_BATCH_SIZE}",
        )
    normalized: list[Dict[str, Any]] = []
    for i, spec in enumerate(specs):
        if (
            not isinstance(spec, dict)
            or not str(
                spec.get("task", ""),
            ).strip()
        ):
            return _tool_text_response(
                f"ERROR: batch[{i}] must be a dict with a "
                f"non-empty 'task' field",
            )
        try:
            normalized.append(
                {
                    **spec,
                    "allowed_tools": _normalize_str_list(
                        spec.get("allowed_tools"),
                        f"batch[{i}].allowed_tools",
                    ),
                    "skills": _normalize_str_list(
                        spec.get("skills"),
                        f"batch[{i}].skills",
                    ),
                    # Validate fork/timeout before any dispatch so a bad
                    # value cannot partially spawn siblings (gather).
                    "fork": _coerce_bool(
                        spec.get("fork"),
                        default=False,
                        field_name=f"batch[{i}].fork",
                    ),
                    "timeout": (
                        None
                        if spec.get("timeout") is None
                        else _parse_positive_timeout_seconds(
                            spec.get("timeout"),
                            field_name=f"batch[{i}].timeout",
                        )
                    ),
                },
            )
        except ValueError as exc:
            return _tool_text_response(f"ERROR: {exc}")

    from ...app.agent_context import get_current_agent_id

    current_agent_id = get_current_agent_id()
    if not current_agent_id:
        return _tool_text_response(
            "ERROR: unable to resolve current agent ID",
        )

    sem = asyncio.Semaphore(MAX_SPAWN_BATCH_CONCURRENCY)

    async def _dispatch_one(spec: Dict[str, Any]) -> str:
        session_id = _generate_subagent_session_id()
        task_text = spec["task"]
        spec_fork = bool(spec["fork"])
        spec_timeout = spec["timeout"]
        spec_allowed = spec.get("allowed_tools")
        spec_skills = spec.get("skills")

        async with sem:
            if spec_fork:
                chunk = await _spawn_forked_subagent(
                    task=task_text,
                    current_agent_id=current_agent_id,
                    subagent_session_id=session_id,
                    background=True,
                    timeout=spec_timeout,
                    allowed_tools=spec_allowed,
                    skills=spec_skills,
                )
                return _chunk_text(chunk)

            rc = await _build_subagent_request_context(
                current_agent_id,
                allowed_tools=spec_allowed,
                skills=spec_skills,
            )
            payload = {
                "session_id": session_id,
                "input": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": task_text},
                        ],
                    },
                ],
                "request_context": rc,
            }
            result = await asyncio.to_thread(
                submit_agent_chat_task,
                None,
                {**payload, **_task_ownership_fields()},
                current_agent_id,
                int(DEFAULT_AGENT_API_TIMEOUT),
                spec_timeout,
            )
            return format_background_submission_text(result, session_id)

    results = await asyncio.gather(
        *[_dispatch_one(s) for s in normalized],
        return_exceptions=True,
    )

    lines: list[str] = []
    for i, r in enumerate(results):
        prefix = f"[{i + 1}/{len(specs)}]"
        if isinstance(r, Exception):
            lines.append(f"{prefix} ERROR: {r}")
        else:
            lines.append(f"{prefix} {r}")

    return _tool_text_response("\n\n".join(lines))


async def _call_fork_api(
    agent_id: str,
    parent_session_id: str,
    user_id: Optional[str] = None,
    channel: Optional[str] = None,
    base_url: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Call POST /api/fork/agent to prepare fork session + worktree."""
    url = f"{resolve_agent_api_endpoint(base_url)}/fork/agent"
    payload = {
        "agent_id": agent_id,
        "parent_session_id": parent_session_id,
        "user_id": user_id,
        "channel": channel,
    }
    try:
        async with async_api_client(
            base_url=url,
            timeout=30.0,
        ) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            return resp.json()
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


async def _spawn_forked_subagent(
    task: str,
    current_agent_id: str,
    subagent_session_id: str,
    background: bool,
    timeout: Optional[int],
    allowed_tools: Optional[list[str]] = None,
    skills: Optional[list[str]] = None,
) -> ToolChunk:
    """Fork path: call /api/fork/agent then dispatch subagent."""
    # pylint: disable=too-many-branches,too-many-statements
    from ...app.agent_context import (
        get_current_session_id,
        get_current_user_id,
        get_current_channel,
        set_current_agent_id,
    )

    parent_session_id = get_current_session_id() or ""
    user_id = get_current_user_id() or ""
    channel = get_current_channel() or ""

    fork_result = await _call_fork_api(
        agent_id=current_agent_id,
        parent_session_id=parent_session_id,
        user_id=user_id,
        channel=channel,
    )
    if not fork_result or "error" in fork_result:
        err = (fork_result or {}).get("error", "unknown error")
        return _tool_text_response(
            f"ERROR: fork API failed: {err}",
        )

    fork_session_id = fork_result.get(
        "fork_session_id",
        subagent_session_id,
    )
    worktree_path = fork_result.get("worktree_path", "")
    worktree_branch = fork_result.get("worktree_branch", "")

    from ..fork_project import (
        FORK_WORKER_COMMIT_PROTOCOL,
        bind_fork_task,
        finalize_fork_worktree_or_fail,
        get_active_fork_scope,
        mark_fork_failed,
        register_fork,
    )
    from ...config.context import (
        get_current_workspace_dir,
        set_current_workspace_dir,
    )

    # Workers must commit; inject protocol even when the caller forgot.
    worker_task = task
    if worktree_path and FORK_WORKER_COMMIT_PROTOCOL not in task:
        worker_task = f"{FORK_WORKER_COMMIT_PROTOCOL}\n\n{task}"

    fork_extra: dict[str, Any] | None = None
    fork_scope_id = ""
    if worktree_path:
        # ``fork_project_dir`` is the spawn-level key; also set the ACP
        # project-directory meta key so AgentBuilder / ContextVars rebind
        # tools/cwd to the worktree.
        from ..acp.meta import ACP_PROJECT_DIR_META_KEY

        workspace_dir = get_current_workspace_dir()
        registered = await asyncio.to_thread(
            register_fork,
            worktree_path,
            worktree_branch,
            session_id=fork_session_id,
            workspace_dir=workspace_dir,
        )
        if not registered:
            return _tool_text_response(
                "ERROR: failed to register fork for merge verification "
                f"(branch={worktree_branch or '?'}). Aborting spawn so "
                "the merge gate cannot be bypassed.",
            )
        fork_scope_id = get_active_fork_scope(workspace_dir)
        fork_extra = {
            "fork_project_dir": worktree_path,
            ACP_PROJECT_DIR_META_KEY: worktree_path,
            "fork_worktree_branch": worktree_branch,
            "fork_scope_id": fork_scope_id,
        }
    request_context = await _build_subagent_request_context(
        current_agent_id,
        allowed_tools=allowed_tools,
        skills=skills,
        extra=fork_extra,
    )

    request_payload: dict = {
        "session_id": fork_session_id,
        "user_id": user_id,
        "channel": channel,
        "input": [
            {
                "role": "user",
                "content": [{"type": "text", "text": worker_task}],
            },
        ],
        "request_context": request_context,
    }

    if background:
        result = await asyncio.to_thread(
            submit_agent_chat_task,
            None,
            {**request_payload, **_task_ownership_fields()},
            current_agent_id,
            int(DEFAULT_AGENT_API_TIMEOUT),
            # Explicit budget as-is; omit None so /chat/task applies default.
            timeout,
        )
        task_id = result.get("task_id") if isinstance(result, dict) else None
        if worktree_path and task_id:
            await asyncio.to_thread(
                bind_fork_task,
                worktree_path,
                worktree_branch,
                str(task_id),
                expected_scope=fork_scope_id or None,
            )
            # Maintenance polls belong to the workspace. Inheriting the
            # caller's tool identity would acknowledge an unread result.
            context = Context()
            context.run(set_current_agent_id, current_agent_id)
            context.run(set_current_workspace_dir, workspace_dir)
            asyncio.create_task(
                _watch_background_fork_finalize(
                    str(task_id),
                    worktree_path,
                    worktree_branch,
                    timeout=_watchdog_timeout_from_submit_result(result),
                    expected_scope=fork_scope_id or None,
                ),
                context=context,
            )
        submission_text = format_background_submission_text(
            result,
            fork_session_id,
        )
        if worktree_path:
            submission_text += (
                f"\n\n[FORK_BRANCH: {worktree_branch}]"
                "\nWorktree cleanup is not automatic in "
                "background mode."
            )
        return _tool_text_response(submission_text)

    wait_seconds = _foreground_wait_seconds(timeout)

    try:
        response_data = await _collect_foreground_agent_chat(
            request_payload,
            current_agent_id,
            fork_session_id,
            wait_seconds,
            tool_name="spawn_subagent",
        )
    except asyncio.CancelledError:
        if worktree_path:
            try:
                await asyncio.to_thread(
                    mark_fork_failed,
                    worktree_path,
                    worktree_branch,
                    reason="Forked subagent cancelled",
                    expected_scope=fork_scope_id or None,
                )
            except Exception:  # pylint: disable=broad-except
                logger.warning(
                    "Failed to mark cancelled fork as failed: %s",
                    worktree_path,
                    exc_info=True,
                )
        raise

    # Only commit on a successful worker response (avoid half-baked commits).
    finalize_ok = False
    if worktree_path and response_data:
        finalize_ok = await asyncio.to_thread(
            finalize_fork_worktree_or_fail,
            worktree_path,
            worktree_branch,
            message=f"fork worker {worktree_branch or fork_session_id}",
            expected_scope=fork_scope_id or None,
        )
    elif worktree_path:
        await asyncio.to_thread(
            mark_fork_failed,
            worktree_path,
            worktree_branch,
            reason="No response from forked subagent",
            expected_scope=fork_scope_id or None,
        )

    # Do not auto-remove the worktree on the sync path: the controller
    # needs [FORK_BRANCH:] to merge, and cleanup would hide that signal.
    if not response_data:
        return _tool_text_response(
            "(No response received from forked subagent)",
        )

    result_text = format_agent_chat_text(
        response_data,
        session_id=fork_session_id,
    )

    # Only advertise [FORK_BRANCH:] when finalize succeeded; a failed
    # finalize is marked in the registry and must not look merge-ready.
    if worktree_path and finalize_ok:
        result_text += (
            f"\n\n[FORK_BRANCH: {worktree_branch}]"
            "\nForked worktree retained for merge; clean up after "
            "`git merge` succeeds."
        )
    elif worktree_path:
        result_text += (
            f"\n\n[FORK_FINALIZE_FAILED: {worktree_branch}]"
            "\nFork was marked failed; do not merge until re-run succeeds."
        )

    return _tool_text_response(result_text)


async def _watch_background_fork_finalize(
    task_id: str,
    worktree_path: str,
    worktree_branch: str,
    *,
    timeout: int,
    expected_scope: str | None = None,
) -> None:
    """Poll until the background task finishes or *timeout* elapses.

    ``timeout`` is the effective execution budget from the submit
    response (or ``DEFAULT_STREAM_TASK_TIMEOUT_SECONDS`` if the echo is
    missing). Console completion hook remains primary.
    """
    from ..fork_project import (
        finalize_fork_worktree_or_fail,
        mark_fork_failed,
    )

    deadline = time.time() + max(30, int(timeout) + 30)
    delay = 2.0
    while time.time() < deadline:
        await asyncio.sleep(delay)
        delay = min(delay * 1.5, 30.0)
        try:
            status = await asyncio.to_thread(
                get_agent_chat_task_status,
                None,
                task_id,
                to_agent=None,
                timeout=10,
            )
        except Exception:  # noqa: BLE001
            continue
        if status.get("status") != "finished":
            continue
        result = status.get("result") or {}
        if result.get("status") == "completed":
            await asyncio.to_thread(
                finalize_fork_worktree_or_fail,
                worktree_path,
                worktree_branch,
                message=f"fork worker {worktree_branch}",
                expected_scope=expected_scope,
            )
        else:
            err = result.get("error") or {}
            reason = (
                err.get("message", "background task failed")
                if isinstance(err, dict)
                else "background task failed"
            )
            await asyncio.to_thread(
                mark_fork_failed,
                worktree_path,
                worktree_branch,
                reason=str(reason),
                expected_scope=expected_scope,
            )
        return

    await asyncio.to_thread(
        mark_fork_failed,
        worktree_path,
        worktree_branch,
        reason="finalize watchdog timeout",
        expected_scope=expected_scope,
    )
