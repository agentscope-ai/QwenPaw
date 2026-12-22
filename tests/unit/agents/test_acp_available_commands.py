# -*- coding: utf-8 -*-
"""Tests for the ACP agent advertising its slash commands.

The ACP server sends an ``available_commands_update`` notification after a
session is created so clients (e.g. the paw TUI) can offer autocompletion.
"""

# pylint: disable=protected-access

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from acp.schema import (
    AllowedOutcome,
    Implementation,
    RequestPermissionResponse,
)

from qwenpaw.config.config import AgentProfileConfig
from qwenpaw.agents.acp.parameters import ACPRuntimeParameters
from qwenpaw.agents.acp.meta import ACP_APPROVAL_EXPIRES_AT_META_KEY
from qwenpaw.agents.acp.server import (
    _EnvelopeTracker,
    ACP_AGENT_META_KEY,
    ACP_ERROR_META_KEY,
    QwenPawACPAgent,
)


class _FakeConn:
    """Records ``session_update`` calls made by the agent."""

    def __init__(self) -> None:
        self.updates: list[tuple[str, object]] = []

    async def session_update(self, session_id: str, update: object) -> None:
        self.updates.append((session_id, update))


class _ApprovalConn(_FakeConn):
    """Records ACP permission requests and approves them."""

    def __init__(self, option_id: str = "allow_once") -> None:
        super().__init__()
        self.option_id = option_id
        self.permission_requests: list[dict[str, object]] = []

    async def request_permission(
        self,
        *,
        session_id: str,
        tool_call: object,
        options: list[object],
    ) -> RequestPermissionResponse:
        self.permission_requests.append(
            {
                "session_id": session_id,
                "tool_call": tool_call,
                "options": options,
            },
        )
        return RequestPermissionResponse(
            outcome=AllowedOutcome(
                outcome="selected",
                option_id=self.option_id,
            ),
        )


class _HangingApprovalConn(_FakeConn):
    """Records ACP permission requests and waits until cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.cancelled = False
        self.cancel_reason = ""
        self.permission_requests: list[dict[str, object]] = []

    async def request_permission(
        self,
        *,
        session_id: str,
        tool_call: object,
        options: list[object],
    ) -> RequestPermissionResponse:
        self.permission_requests.append(
            {
                "session_id": session_id,
                "tool_call": tool_call,
                "options": options,
            },
        )
        self.started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError as exc:
            self.cancelled = True
            self.cancel_reason = str(exc.args[0]) if exc.args else ""
            raise


async def _drain(conn: _FakeConn, *, timeout: float = 5.0) -> None:
    """Wait until at least one ``session_update`` has been recorded.

    Uses polling with an exponential-ish back-off instead of a fixed
    sleep so the test finishes quickly on fast machines and doesn't
    flake on slow CI runners.
    """
    elapsed = 0.0
    interval = 0.01
    while elapsed < timeout:
        if conn.updates:
            return
        await asyncio.sleep(interval)
        elapsed += interval
        interval = min(interval * 1.5, 0.2)
    raise TimeoutError(
        f"_advertise_commands did not fire within {timeout}s",
    )


def test_build_available_commands_set():
    agent = object.__new__(QwenPawACPAgent)
    agent._workspace = None
    commands = agent._build_available_commands(agent._workspace)
    names = {c.name for c in commands}

    # When workspace is None, no commands should be advertised.
    assert names == set()


async def test_registered_help_text_command_is_executed_and_advertised():
    """A CommandSpec with help_text is executable and auto-advertised.

    No secondary ``_ADVERTISED_*`` list is required — registering the
    command with ``help_text`` is enough for ACP autocomplete.
    """
    from types import SimpleNamespace

    from qwenpaw.runtime.slash_command_registry import (
        CommandSpec,
        SlashCommandRegistry,
    )

    registry = SlashCommandRegistry()
    executed: list[str] = []

    async def _handler(_ctx: object, args: str) -> None:
        executed.append(args)
        return None

    registry.register(
        CommandSpec(
            name="demo_cmd",
            handler=_handler,
            help_text="Demo command for ACP advertise regression",
        ),
    )

    # Executable via the shared registry.
    result = await registry.dispatch("/demo_cmd hello", ctx=None)
    assert result is None
    assert executed == ["hello"]

    # Auto-advertised through ACP without touching any advertise map.
    agent = object.__new__(QwenPawACPAgent)
    agent._workspace = SimpleNamespace(
        plugins=SimpleNamespace(slash_command_registry=registry),
    )
    commands = agent._build_available_commands(agent._workspace)
    by_name = {cmd.name: cmd.description for cmd in commands}
    assert by_name["demo_cmd"] == "Demo command for ACP advertise regression"


@pytest.fixture
async def mcp_host(tmp_path):
    from qwenpaw.plugins.testing import PluginTestHost

    async with PluginTestHost(tmp_path / "host") as host:
        await host.load(
            Path(__file__).resolve().parents[3] / "plugins/protocol/mcp",
        )
        yield host


async def test_new_session_advertises_commands(mcp_host):
    agent = QwenPawACPAgent(agent_id="default")
    conn = _FakeConn()
    agent.on_connect(conn)

    try:
        response = await agent.new_session(cwd="/tmp")
        await _drain(conn)

        assert (
            conn.updates
        ), "expected an available_commands_update notification"
        session_id, update = conn.updates[0]
        assert session_id == response.session_id
        assert update.session_update == "available_commands_update"

        # Commands are now dynamically queried from registry; verify structure
        # All advertised commands should have descriptions
        assert all(c.description for c in update.available_commands)
    finally:
        await agent._shutdown_workspace()


async def test_load_session_advertises_commands(mcp_host):
    agent = QwenPawACPAgent(agent_id="default")
    conn = _FakeConn()
    agent.on_connect(conn)

    try:
        await agent.load_session(cwd="/tmp", session_id="sess-123")
        await _drain(conn)

        assert conn.updates
        session_id, update = conn.updates[0]
        assert session_id == "sess-123"
        assert update.session_update == "available_commands_update"
    finally:
        await agent._shutdown_workspace()


async def test_new_session_reports_agent_id_in_meta(monkeypatch):
    agent = QwenPawACPAgent(agent_id="my-agent")
    agent._configuration = ACPRuntimeParameters.from_profile(
        AgentProfileConfig(id="my-agent", name="Test"),
    )
    monkeypatch.setattr(
        "qwenpaw.agents.acp.server.load_persisted_agent_config",
        lambda _agent_id: agent._configuration.profile,
    )
    monkeypatch.setattr(agent, "_require_mcp", AsyncMock())
    monkeypatch.setattr(agent, "_advertise_commands", AsyncMock())
    conn = _FakeConn()
    agent.on_connect(conn)

    response = await agent.new_session(cwd="/tmp")
    assert response.field_meta == {ACP_AGENT_META_KEY: "my-agent"}


async def test_prompt_passes_resolved_agent_id_to_runtime(monkeypatch):
    class _FakeWorkspace:
        def __init__(self) -> None:
            self.request = None

        async def stream_query(self, request):
            self.request = request
            if self.request is None:
                yield None

        async def for_session(self, session_id, parameters):
            return self

        def session_workspace(self, session_id):
            return self

    agent = QwenPawACPAgent(agent_id="my-agent")
    agent._configuration = ACPRuntimeParameters.from_profile(
        AgentProfileConfig(id="my-agent", name="Test"),
    )
    monkeypatch.setattr(
        "qwenpaw.agents.acp.server.load_persisted_agent_config",
        lambda _agent_id: agent._configuration.profile,
    )
    monkeypatch.setattr(agent, "_require_mcp", AsyncMock())
    monkeypatch.setattr(agent, "_advertise_commands", AsyncMock())
    conn = _FakeConn()
    workspace = _FakeWorkspace()
    agent.on_connect(conn)

    async def _fake_workspace():
        return workspace

    monkeypatch.setattr(agent, "_ensure_workspace", _fake_workspace)

    session = await agent.new_session(cwd="/tmp")
    await agent.prompt(
        [{"type": "text", "text": "hello"}],
        session_id=session.session_id,
    )

    assert getattr(workspace.request, "agent_id", None) == "my-agent"


async def test_prompt_returns_usage_for_all_model_calls_in_each_turn(
    monkeypatch,
    tmp_path,
):
    from types import SimpleNamespace

    from qwenpaw.app.agent_context import scoped_session_id
    from qwenpaw.token_usage import model_wrapper

    model = type(
        "FakeModel",
        (),
        {"__module__": "agentscope.model._openai_chat._model"},
    )()
    wrapper = model_wrapper.TokenRecordingModelWrapper("openai", model)
    monkeypatch.setattr(
        model_wrapper,
        "get_token_usage_manager",
        lambda: SimpleNamespace(enqueue=lambda _: None),
    )

    class _FakeWorkspace:
        async def stream_query(self, request):
            with scoped_session_id(request.session_id):
                for input_tokens, output_tokens in ((100, 20), (200, 40)):
                    wrapper._record_usage(
                        SimpleNamespace(
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                            cache_input_tokens=10,
                        ),
                    )
                    # Usage flushes must not consume the ACP turn total.
                    wrapper.pop_usage_for_session(request.session_id)
                    yield SimpleNamespace(object="content", text="chunk")

    agent = QwenPawACPAgent(agent_id="default")
    agent.on_connect(_FakeConn())
    monkeypatch.setattr(agent, "_require_mcp", AsyncMock())
    monkeypatch.setattr(
        agent,
        "_ensure_workspace",
        AsyncMock(return_value=_FakeWorkspace()),
    )

    monkeypatch.setattr(agent, "_advertise_commands", AsyncMock())
    session = await agent.new_session(cwd=str(tmp_path))
    for _ in range(2):
        response = await agent.prompt(
            [{"type": "text", "text": "hello"}],
            session_id=session.session_id,
        )
        assert response.usage is not None
        assert response.usage.input_tokens == 280
        assert response.usage.output_tokens == 60
        assert response.usage.cached_read_tokens == 20
        assert response.usage.total_tokens == 360


async def test_background_memory_usage_stays_out_of_other_acp_turn(
    monkeypatch,
    tmp_path,
):
    from types import SimpleNamespace

    from qwenpaw.agents.memory.dummy import NoopMemoryManager
    from qwenpaw.app.agent_context import scoped_session_id
    from qwenpaw.token_usage import model_wrapper

    memory = NoopMemoryManager(working_dir=str(tmp_path), agent_id="default")
    wrapper = model_wrapper.TokenRecordingModelWrapper(
        "test",
        SimpleNamespace(model="stub"),
    )
    events = []
    monkeypatch.setattr(
        model_wrapper,
        "get_token_usage_manager",
        lambda: SimpleNamespace(enqueue=events.append),
    )
    worker_submitted = asyncio.Event()
    background_done = asyncio.Event()

    def record(session_id, input_tokens, output_tokens):
        with scoped_session_id(session_id):
            wrapper._record_usage(
                SimpleNamespace(
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                ),
            )

    async def auto_memory(messages, *, session_id):
        if session_id == session_b:
            record(session_b, 70, 20)
            background_done.set()
        return ""

    class _FakeWorkspace:
        async def stream_query(self, request):
            if request.session_id == session_a:
                record(session_a, 7, 3)
                memory.submit_auto_memory([], session_id=session_a)
                worker_submitted.set()
            else:
                await worker_submitted.wait()
                memory.submit_auto_memory([], session_id=session_b)
            await background_done.wait()
            yield SimpleNamespace(object="content", text="done")

    monkeypatch.setattr(memory, "auto_memory", auto_memory)
    agent = QwenPawACPAgent(agent_id="default")
    agent.on_connect(_FakeConn())
    monkeypatch.setattr(agent, "_require_mcp", AsyncMock())
    monkeypatch.setattr(
        agent,
        "_ensure_workspace",
        AsyncMock(return_value=_FakeWorkspace()),
    )
    monkeypatch.setattr(agent, "_advertise_commands", AsyncMock())
    session_a = (await agent.new_session(cwd=str(tmp_path))).session_id
    session_b = (await agent.new_session(cwd=str(tmp_path))).session_id
    prompt = [{"type": "text", "text": "hello"}]
    try:
        response_a, response_b = await asyncio.wait_for(
            asyncio.gather(
                agent.prompt(prompt, session_id=session_a),
                agent.prompt(prompt, session_id=session_b),
            ),
            timeout=5,
        )
    finally:
        await memory.close()

    assert response_a.usage is not None
    assert response_a.usage.total_tokens == 10
    assert response_b.usage is None
    assert sum(e.prompt_tokens + e.completion_tokens for e in events) == 100


async def test_report_prompt_error_is_sent_to_client():
    from qwenpaw.exceptions import AppBaseException

    agent = QwenPawACPAgent(agent_id="default")
    conn = _FakeConn()
    agent.on_connect(conn)

    await agent._report_prompt_error(
        "sess-err",
        AppBaseException("Model configuration is invalid"),
    )

    assert conn.updates
    session_id, update = conn.updates[0]
    assert session_id == "sess-err"
    # Delivered as a visible assistant message chunk with the error text...
    assert update.session_update == "agent_message_chunk"
    assert update.content.text == "Error: Model configuration is invalid"
    # ...tagged via _meta so clients can render it as an error.
    assert update.field_meta == {ACP_ERROR_META_KEY: True}


async def test_report_prompt_error_hides_unexpected_exception_details():
    agent = QwenPawACPAgent(agent_id="default")
    conn = _FakeConn()
    agent.on_connect(conn)

    await agent._report_prompt_error(
        "sess-err",
        RuntimeError("boom: invalid api key secret-token"),
    )

    _, update = conn.updates[0]
    assert "invalid api key" not in update.content.text
    assert "secret-token" not in update.content.text
    assert update.content.text == (
        "Error: QwenPaw failed to process the request. "
        "Check server logs for details."
    )
    assert update.field_meta == {ACP_ERROR_META_KEY: True}


async def test_report_prompt_error_shows_details_for_local_diagnostics():
    agent = QwenPawACPAgent(agent_id="default", local_diagnostics=True)
    conn = _FakeConn()
    agent.on_connect(conn)

    await agent._report_prompt_error(
        "sess-err",
        RuntimeError("boom: invalid api key secret-token"),
    )

    _, update = conn.updates[0]
    assert update.content.text == "Error: boom: invalid api key secret-token"
    assert update.field_meta == {ACP_ERROR_META_KEY: True}


@pytest.mark.parametrize("hermesh", [False, True])
async def test_approval_bridge_resolves_pending_approval(monkeypatch, hermesh):
    from qwenpaw.app.approvals.service import ApprovalService
    from qwenpaw.security.tool_guard.approval import (
        ApprovalDecision,
        ApprovalScope,
    )
    from qwenpaw.security.tool_guard.models import (
        GuardFinding,
        GuardSeverity,
        GuardThreatCategory,
        ToolGuardResult,
    )

    approval_svc = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.service._approval_service",
        approval_svc,
    )

    agent = QwenPawACPAgent(agent_id="default")
    option = "allow_this_call" if hermesh else "allow_once"
    conn = _ApprovalConn(option)
    agent.on_connect(conn)
    if hermesh:
        await agent.initialize(
            1,
            client_info=Implementation(name="hermesh", version="2.0.0"),
        )

    result = ToolGuardResult(
        tool_name="execute_shell_command",
        params={"command": "ls"},
        findings=[
            GuardFinding(
                id="finding-1",
                rule_id="test",
                category=GuardThreatCategory.RESOURCE_ABUSE,
                severity=GuardSeverity.MEDIUM,
                title="Approval required",
                description="Shell command requires approval.",
                tool_name="execute_shell_command",
            ),
        ],
    )
    pending = await approval_svc.create_pending(
        session_id="sess-approval",
        root_session_id="sess-approval",
        owner_agent_id="default",
        user_id="acp_user",
        channel="console",
        agent_id="default",
        tool_name="execute_shell_command",
        result=result,
        extra={
            "tool_call": {
                "id": "tool-1",
                "name": "execute_shell_command",
                "input": {"command": "ls"},
            },
        },
    )

    bridge = asyncio.create_task(
        agent._bridge_approval_requests(
            "sess-approval",
            poll_interval=0.01,
        ),
    )
    try:
        decision = await asyncio.wait_for(pending.future, timeout=1.0)
    finally:
        await agent._stop_approval_bridge(bridge)

    assert decision == ApprovalDecision.APPROVED
    assert conn.permission_requests
    request = conn.permission_requests[0]
    tool_call = request["tool_call"]
    assert request["session_id"] == "sess-approval"
    assert tool_call.title == (
        "execute_shell_command requires approval (MEDIUM)"
    )
    assert tool_call.kind == "execute"
    assert tool_call.raw_input == {"command": "ls"}
    assert tool_call.field_meta == {
        ACP_APPROVAL_EXPIRES_AT_META_KEY: (
            pending.created_at + pending.timeout_seconds
        ),
    }
    assert {o.option_id: o.name for o in request["options"]} == {
        option: "Allow Once" if hermesh else "Allow Exact This Session",
        "deny": "Deny",
    }
    assert pending.scope is (
        ApprovalScope.ONCE if hermesh else ApprovalScope.EXACT
    )


async def test_approval_bridge_resolves_pattern_scope(monkeypatch):
    from qwenpaw.app.approvals.service import ApprovalService
    from qwenpaw.security.tool_guard.approval import (
        ApprovalDecision,
        ApprovalScope,
    )
    from qwenpaw.security.tool_guard.models import (
        GuardFinding,
        GuardSeverity,
        GuardThreatCategory,
        ToolGuardResult,
    )

    approval_svc = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.service._approval_service",
        approval_svc,
    )

    agent = QwenPawACPAgent(agent_id="default")
    conn = _ApprovalConn(option_id="allow_always")
    agent.on_connect(conn)

    result = ToolGuardResult(
        tool_name="execute_shell_command",
        params={"command": "git status"},
        findings=[
            GuardFinding(
                id="finding-1",
                rule_id="test",
                category=GuardThreatCategory.RESOURCE_ABUSE,
                severity=GuardSeverity.MEDIUM,
                title="Approval required",
                description="Shell command requires approval.",
                tool_name="execute_shell_command",
            ),
        ],
    )
    pending = await approval_svc.create_pending(
        session_id="sess-approval",
        root_session_id="sess-approval",
        owner_agent_id="default",
        user_id="acp_user",
        channel="console",
        agent_id="default",
        tool_name="execute_shell_command",
        result=result,
        extra={
            "tool_call": {
                "id": "tool-1",
                "name": "execute_shell_command",
                "input": {"command": "git status"},
            },
            "display": {
                "tool_name": "execute_shell_command",
                "tool_source": "No rule hit",
                "exact_target": "git status",
                "similar_target": "git *",
                "is_generalized": True,
            },
        },
    )

    await agent._request_approval_decision("sess-approval", pending)
    decision = await asyncio.wait_for(pending.future, timeout=1.0)

    assert decision == ApprovalDecision.APPROVED
    assert pending.scope is ApprovalScope.SIMILAR
    request = conn.permission_requests[0]
    assert {option.option_id for option in request["options"]} == {
        "allow_once",
        "allow_always",
        "deny",
    }
    kinds = {option.option_id: option.kind for option in request["options"]}
    assert kinds["allow_once"] == "allow_once"
    assert kinds["allow_always"] == "allow_always"
    names = {option.option_id: option.name for option in request["options"]}
    assert names["allow_once"] == "Allow Exact This Session"
    assert names["allow_always"] == "Allow Pattern This Session"
    assert request["tool_call"].raw_input == {
        "command": "git status",
        "approve_exact_target": "git status",
        "approve_pattern_target": "git *",
    }


@pytest.mark.parametrize(f"cancel_bridge", [False, True])
async def test_approval_bridge_expires_when_pending_times_out(
    monkeypatch,
    cancel_bridge,
):
    from qwenpaw.app.approvals.service import ApprovalService
    from qwenpaw.security.tool_guard.approval import ApprovalDecision
    from qwenpaw.security.tool_guard.models import (
        GuardFinding,
        GuardSeverity,
        GuardThreatCategory,
        ToolGuardResult,
    )

    approval_svc = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.service._approval_service",
        approval_svc,
    )

    agent = QwenPawACPAgent(agent_id="default")
    conn = _HangingApprovalConn()
    agent.on_connect(conn)

    result = ToolGuardResult(
        tool_name="execute_shell_command",
        params={"command": "rm -rf /tmp/nope"},
        findings=[
            GuardFinding(
                id="finding-1",
                rule_id="test",
                category=GuardThreatCategory.RESOURCE_ABUSE,
                severity=GuardSeverity.MEDIUM,
                title="Approval required",
                description="Shell command requires approval.",
                tool_name="execute_shell_command",
            ),
        ],
    )
    pending = await approval_svc.create_pending(
        session_id="sess-approval",
        root_session_id="sess-approval",
        owner_agent_id="default",
        user_id="acp_user",
        channel="console",
        agent_id="default",
        tool_name="execute_shell_command",
        result=result,
        extra={
            "tool_call": {
                "id": "tool-1",
                "name": "execute_shell_command",
                "input": {"command": "rm -rf /tmp/nope"},
            },
        },
    )

    task = asyncio.create_task(
        agent._request_approval_decision("sess-approval", pending),
    )
    await asyncio.wait_for(conn.started.wait(), timeout=1.0)

    if cancel_bridge:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1.0)
        assert conn.cancelled is True

    await approval_svc.resolve_request(
        pending.request_id,
        ApprovalDecision.TIMEOUT,
    )
    if cancel_bridge:
        return
    await asyncio.wait_for(task, timeout=1.0)

    assert conn.cancelled is True
    assert conn.cancel_reason == "timeout"
    assert pending.status == ApprovalDecision.TIMEOUT.value


async def test_approval_bridge_survives_wait_for_timeout(monkeypatch):
    """The service timeout must finish the bridge and cancel its prompt.

    The shared approval future resolves to TIMEOUT, so observers must finish
    normally and the per-turn approval polling loop must keep running.
    """
    from qwenpaw.app.approvals.service import ApprovalService
    from qwenpaw.security.tool_guard.approval import ApprovalDecision
    from qwenpaw.security.tool_guard.models import (
        GuardFinding,
        GuardSeverity,
        GuardThreatCategory,
        ToolGuardResult,
    )

    approval_svc = ApprovalService()
    monkeypatch.setattr(
        "qwenpaw.app.approvals.service._approval_service",
        approval_svc,
    )

    agent = QwenPawACPAgent(agent_id="default")
    conn = _HangingApprovalConn()
    agent.on_connect(conn)

    result = ToolGuardResult(
        tool_name="execute_shell_command",
        params={"command": "rm -rf /tmp/nope"},
        findings=[
            GuardFinding(
                id="finding-1",
                rule_id="test",
                category=GuardThreatCategory.RESOURCE_ABUSE,
                severity=GuardSeverity.MEDIUM,
                title="Approval required",
                description="Shell command requires approval.",
                tool_name="execute_shell_command",
            ),
        ],
    )
    pending = await approval_svc.create_pending(
        session_id="sess-approval",
        root_session_id="sess-approval",
        owner_agent_id="default",
        user_id="acp_user",
        channel="console",
        agent_id="default",
        tool_name="execute_shell_command",
        result=result,
        extra={
            "tool_call": {
                "id": "tool-1",
                "name": "execute_shell_command",
                "input": {"command": "rm -rf /tmp/nope"},
            },
        },
    )

    bridge = asyncio.create_task(
        agent._request_approval_decision("sess-approval", pending),
    )
    await asyncio.wait_for(conn.started.wait(), timeout=1.0)

    waiter = asyncio.create_task(
        approval_svc.wait_for_approval(pending.request_id, 0.05),
    )
    decision = await asyncio.wait_for(waiter, timeout=1.0)
    assert decision == ApprovalDecision.TIMEOUT

    # The bridge coroutine must finish normally, not die cancelled.
    await asyncio.wait_for(asyncio.shield(bridge), timeout=1.0)
    assert not bridge.cancelled()

    assert conn.cancelled is True
    assert conn.cancel_reason == "timeout"
    assert pending.status == ApprovalDecision.TIMEOUT.value


def test_acp_bootstrap_includes_runtime_slash_commands():
    from qwenpaw.app.app_services import AppServiceManager

    kwargs = QwenPawACPAgent._build_bootstrap_kwargs(AppServiceManager())
    command_names = {
        spec.name for spec in kwargs.get("builtin_command_specs", [])
    }

    # Verify that builtin commands are collected via the shared factory.
    # The exact set depends on what's registered in builtin_commands.py.
    assert len(command_names) > 0, "Expected at least some builtin commands"
    assert kwargs.get("builtin_hook_clses"), "Expected hook classes to be set"


def _text_event(text: str, *, delta: bool, msg_id: str = "msg-1"):
    from qwenpaw.schemas import TextContent

    event = TextContent(text=text, delta=delta, index=0)
    event.object = "content"
    event.msg_id = msg_id
    return event


def test_envelope_tracker_forwards_command_final_text():
    tracker = _EnvelopeTracker()

    [update] = tracker.process(
        _text_event("**Current Model**", delta=False),
    )

    assert update.session_update == "agent_message_chunk"
    assert update.content.text == "**Current Model**"


def test_envelope_tracker_does_not_duplicate_streamed_final_text():
    tracker = _EnvelopeTracker()

    [delta_update] = tracker.process(_text_event("hello", delta=True))
    final_updates = tracker.process(_text_event("hello", delta=False))

    assert delta_update.content.text == "hello"
    assert not final_updates


def test_envelope_tracker_forwards_tool_arguments_as_raw_input():
    from qwenpaw.schemas import (
        DataContent,
        FunctionCall,
        Message,
        MessageType,
        Role,
        RunStatus,
    )

    tracker = _EnvelopeTracker()
    message = Message(
        id="msg-tool",
        type=MessageType.PLUGIN_CALL,
        role=Role.ASSISTANT,
        status=RunStatus.Completed,
        content=[
            DataContent(
                data=FunctionCall(
                    call_id="t1",
                    name="execute_shell_command",
                    arguments='{"command": "pytest -q"}',
                ).model_dump(),
            ),
        ],
    )
    message.object = "message"

    [update] = tracker.process(message)

    assert update.session_update == "tool_call"
    assert update.tool_call_id == "t1"
    assert update.title == "execute_shell_command"
    assert update.raw_input == {"command": "pytest -q"}


def test_usage_meta_includes_model(monkeypatch):
    from qwenpaw.token_usage.model_wrapper import TokenRecordingModelWrapper

    monkeypatch.setattr(
        TokenRecordingModelWrapper,
        "pop_usage_for_session",
        classmethod(
            lambda cls, _session_id: {
                "model_name": "qwen-plus",
                "prompt_tokens": 12,
                "completion_tokens": 34,
                "total_tokens": 46,
            },
        ),
    )

    assert QwenPawACPAgent._pop_session_usage("sess-usage") == {
        "usage": {
            "inputTokens": 12,
            "outputTokens": 34,
            "totalTokens": 46,
            "model": "qwen-plus",
            # Absent in the recorded usage -> 0 (window unknown), which the TUI
            # treats as "hide the context bar".
            "contextSize": 0,
            # No compaction threshold recorded -> None (no marker).
            "compactRatio": None,
        },
    }


def test_usage_meta_includes_context_size(monkeypatch):
    from qwenpaw.token_usage.model_wrapper import TokenRecordingModelWrapper

    monkeypatch.setattr(
        TokenRecordingModelWrapper,
        "pop_usage_for_session",
        classmethod(
            lambda cls, _session_id: {
                "model_name": "qwen-plus",
                "prompt_tokens": 123_000,
                "completion_tokens": 34,
                "total_tokens": 123_034,
                "context_size": 1_000_000,
                "compact_threshold": 0.8,
            },
        ),
    )

    # The model context window and the compaction threshold flow through so the
    # TUI can render occupancy (inputTokens / contextSize) and mark the point
    # where context starts getting evicted.
    meta = QwenPawACPAgent._pop_session_usage("sess-usage")
    assert meta["usage"]["inputTokens"] == 123_000
    assert meta["usage"]["contextSize"] == 1_000_000
    assert meta["usage"]["compactRatio"] == 0.8


def _usage_updates(conn):
    return [
        u
        for _, u in conn.updates
        if getattr(u, "session_update", None) == "usage_update"
    ]


async def test_emit_usage_emits_usage_update_with_threshold(monkeypatch):
    from qwenpaw.token_usage.model_wrapper import TokenRecordingModelWrapper

    monkeypatch.setattr(
        TokenRecordingModelWrapper,
        "pop_usage_for_session",
        classmethod(
            lambda cls, _sid: {
                "model_name": "qwen-plus",
                "prompt_tokens": 123_000,
                "completion_tokens": 34,
                "total_tokens": 123_034,
                "context_size": 1_000_000,
                "compact_threshold": 0.8,
            },
        ),
    )
    agent = QwenPawACPAgent(agent_id="default")
    conn = _FakeConn()
    agent.on_connect(conn)

    await agent._emit_usage_if_available("sess-u")

    ups = _usage_updates(conn)
    assert len(ups) == 1
    assert ups[0].used == 123_000
    assert ups[0].size == 1_000_000
    assert ups[0].field_meta == {"compactRatio": 0.8}


async def test_emit_usage_clears_bar_when_window_unknown(monkeypatch):
    # used/size == 0 must STILL emit a usage_update so the TUI hides a stale
    # bar (e.g. after switching to a model with an unknown window) instead of
    # retaining the previous turn's values.
    from qwenpaw.token_usage.model_wrapper import TokenRecordingModelWrapper

    monkeypatch.setattr(
        TokenRecordingModelWrapper,
        "pop_usage_for_session",
        classmethod(
            lambda cls, _sid: {
                "model_name": "mystery",
                "prompt_tokens": 0,
                "completion_tokens": 5,
                "total_tokens": 5,
                "context_size": 0,
            },
        ),
    )
    agent = QwenPawACPAgent(agent_id="default")
    conn = _FakeConn()
    agent.on_connect(conn)

    await agent._emit_usage_if_available("sess-u")

    ups = _usage_updates(conn)
    assert len(ups) == 1
    assert ups[0].used == 0
    assert ups[0].size == 0
    assert ups[0].field_meta is None
