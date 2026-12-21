# -*- coding: utf-8 -*-
"""Tests for the AgentScope Driver tool adapter.

Covers _stringify, _blocks_from_mcp_content, _blocks_from_value,
_tool_chunk_from_driver_result, DriverCapabilityTool, and
build_driver_agent_tools, which previously sat at 0% coverage.
"""
# pylint: disable=protected-access,redefined-outer-name,unused-argument,use-implicit-booleaness-not-comparison  # noqa: E501
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agentscope.message import ToolResultState
from agentscope.permission import PermissionBehavior

from qwenpaw.config.config import (
    Config,
    FileGuardConfig,
    SecurityConfig,
    ToolGuardConfig,
    ToolGuardRuleConfig,
)
from qwenpaw.drivers.adapters import agentscope_tool as at
from qwenpaw.drivers.capabilities import (
    DriverCapability,
    DriverInvocationResult,
)
from qwenpaw.drivers.contracts import DriverCard, PolicyRule
from qwenpaw.drivers.handler import DriverHandler
from qwenpaw.governance.policy import GovernanceAction, GovernanceRule
from qwenpaw.governance.resource_governor import ResourceGovernor
from qwenpaw.security.tool_guard.approval import ApprovalDecision


def _capability(name="cap", tool_name="", as_tool=True):
    exposure = SimpleNamespace(
        as_tool=as_tool,
        tool_name=tool_name,
        namespace="",
    )
    return DriverCapability(
        capability_id=f"id:{name}",
        driver_name="drv",
        protocol="mcp",
        kind="tool",
        action="call",
        name=name,
        description=f"desc {name}",
        input_schema={"type": "object"},
        exposure=exposure,
    )


# ---------------------------------------------------------------------------
# _stringify
# ---------------------------------------------------------------------------


class TestStringify:
    def test_none_empty(self):
        assert at._stringify(None) == ""

    def test_str_passthrough(self):
        assert at._stringify("hello") == "hello"

    def test_dict_json_dumped(self):
        result = at._stringify({"a": 1})
        assert '"a": 1' in result

    def test_model_dump_json_preferred(self):
        class Model:
            def model_dump_json(self, indent=None):
                return '{"from":"model"}'

        assert at._stringify(Model()) == '{"from":"model"}'

    def test_non_serializable_falls_back_to_str(self):
        class Weird:
            def __str__(self):
                return "weird-str"

        result = at._stringify(Weird())
        # json.dumps(default=str) serializes via __str__ into a JSON string
        assert "weird-str" in result


# ---------------------------------------------------------------------------
# _blocks_from_mcp_content
# ---------------------------------------------------------------------------


class TestBlocksFromMcpContent:
    def test_text_item(self):
        item = SimpleNamespace(
            text="hi",
            data=None,
            mimeType=None,
            resource=None,
        )
        blocks = at._blocks_from_mcp_content([item])
        assert len(blocks) == 1
        assert blocks[0].text == "hi"

    def test_data_item(self):
        item = SimpleNamespace(
            text=None,
            data="aGk=",
            mimeType="image/png",
            resource=None,
        )
        blocks = at._blocks_from_mcp_content([item])
        assert len(blocks) == 1
        assert blocks[0].type == "data"

    def test_resource_text_item(self):
        resource = SimpleNamespace(text="resource body")
        item = SimpleNamespace(
            text=None,
            data=None,
            mimeType=None,
            resource=resource,
        )
        blocks = at._blocks_from_mcp_content([item])
        assert len(blocks) == 1
        assert blocks[0].text == "resource body"

    def test_resource_without_text_stringified(self):
        resource = SimpleNamespace(uri="file:///x")
        item = SimpleNamespace(
            text=None,
            data=None,
            mimeType=None,
            resource=resource,
        )
        blocks = at._blocks_from_mcp_content([item])
        assert len(blocks) == 1

    def test_unknown_item_stringified(self):
        item = SimpleNamespace()
        blocks = at._blocks_from_mcp_content([item])
        assert len(blocks) == 1

    def test_empty_content(self):
        assert at._blocks_from_mcp_content(None) == []
        assert at._blocks_from_mcp_content([]) == []


# ---------------------------------------------------------------------------
# _blocks_from_value
# ---------------------------------------------------------------------------


class TestBlocksFromValue:
    def test_plain_value_wrapped(self):
        blocks = at._blocks_from_value("raw result")
        assert len(blocks) == 1
        assert blocks[0].text == "raw result"

    def test_mcp_call_result_expanded(self):
        value = SimpleNamespace(
            content=[
                SimpleNamespace(
                    text="x",
                    data=None,
                    mimeType=None,
                    resource=None,
                ),
            ],
            isError=False,
            structuredContent=None,
        )
        blocks = at._blocks_from_value(value)
        assert len(blocks) == 1
        assert blocks[0].text == "x"

    def test_mcp_with_structured_content_appended(self):
        value = SimpleNamespace(
            content=[
                SimpleNamespace(
                    text="x",
                    data=None,
                    mimeType=None,
                    resource=None,
                ),
            ],
            isError=False,
            structuredContent={"k": "v"},
        )
        blocks = at._blocks_from_value(value)
        assert len(blocks) == 2

    def test_mcp_empty_content_gives_placeholder(self):
        value = SimpleNamespace(
            content=[],
            isError=False,
            structuredContent=None,
        )
        blocks = at._blocks_from_value(value)
        assert len(blocks) == 1
        assert blocks[0].text == ""


# ---------------------------------------------------------------------------
# _tool_chunk_from_driver_result
# ---------------------------------------------------------------------------


class TestToolChunkFromDriverResult:
    def test_ok_success(self):
        result = DriverInvocationResult(ok=True, value="done")
        chunk = at._tool_chunk_from_driver_result(result)
        assert chunk.state == ToolResultState.SUCCESS
        assert chunk.is_last is True
        assert chunk.content[0].text == "done"

    def test_ok_but_value_is_error(self):
        value = SimpleNamespace(
            content=[],
            isError=True,
            structuredContent=None,
        )
        result = DriverInvocationResult(ok=True, value=value)
        chunk = at._tool_chunk_from_driver_result(result)
        assert chunk.state == ToolResultState.ERROR

    def test_failure_result(self):
        result = DriverInvocationResult(
            ok=False,
            error_type="timeout",
            message="slow",
            metadata={"k": "v"},
        )
        chunk = at._tool_chunk_from_driver_result(result)
        assert chunk.state == ToolResultState.ERROR
        assert chunk.metadata == {"k": "v"}
        assert "timeout" in chunk.content[0].text
        assert "slow" in chunk.content[0].text

    def test_ok_metadata_copied(self):
        result = DriverInvocationResult(ok=True, value="x", metadata={"a": 1})
        chunk = at._tool_chunk_from_driver_result(result)
        assert chunk.metadata == {"a": 1}


# ---------------------------------------------------------------------------
# DriverCapabilityTool
# ---------------------------------------------------------------------------


class TestDriverCapabilityTool:
    def test_init_uses_tool_name_when_set(self):
        cap = _capability(tool_name="custom_tool")
        tool = at.DriverCapabilityTool(cap, AsyncMock())
        assert tool.name == "custom_tool"
        assert tool.description == "desc cap"

    def test_init_falls_back_to_capability_name(self):
        cap = _capability(tool_name="")
        tool = at.DriverCapabilityTool(cap, AsyncMock())
        assert tool.name == "cap"

    async def test_check_permissions_allows(self):
        cap = _capability()
        tool = at.DriverCapabilityTool(cap, AsyncMock())
        decision = await tool.check_permissions()
        assert decision.behavior == PermissionBehavior.ALLOW

    async def test_call_invokes_with_payload(self):
        cap = _capability(name="mycap")
        captured = {}

        async def invoker(invocation):
            captured["capability_id"] = invocation.capability_id
            captured["payload"] = invocation.payload
            captured["request_context"] = invocation.request_context
            return DriverInvocationResult(ok=True, value="done")

        tool = at.DriverCapabilityTool(
            cap,
            invoker,
            request_context={"agent_id": "a1"},
        )
        chunk = await tool(x=1)
        assert captured["capability_id"] == "id:mycap"
        assert captured["payload"] == {"x": 1}
        assert captured["request_context"] == {"agent_id": "a1"}
        assert chunk.content[0].text == "done"

    async def test_call_failure_propagates_error_chunk(self):
        cap = _capability()

        async def invoker(invocation):
            return DriverInvocationResult(
                ok=False,
                error_type="boom",
                message="failed",
            )

        tool = at.DriverCapabilityTool(cap, invoker)
        chunk = await tool()
        assert chunk.state == ToolResultState.ERROR


# ---------------------------------------------------------------------------
# build_driver_agent_tools
# ---------------------------------------------------------------------------


class TestBuildDriverAgentTools:
    async def test_none_manager_returns_empty(self):
        tools, hints = await at.build_driver_agent_tools(None, {})
        assert tools == []
        assert hints == []

    async def test_no_capabilities_returns_empty(self):
        manager = SimpleNamespace(
            list_capabilities=AsyncMock(return_value=[]),
            invoke_capability=AsyncMock(),
        )
        tools, hints = await at.build_driver_agent_tools(manager, {})
        assert tools == []
        assert hints == []

    async def test_tool_exposure_built_with_hint(self):
        manager = SimpleNamespace(
            list_capabilities=AsyncMock(
                return_value=[_capability(as_tool=True, tool_name="t1")],
            ),
            invoke_capability=AsyncMock(),
        )
        tools, hints = await at.build_driver_agent_tools(manager, {"a": "1"})
        assert len(tools) == 1
        assert tools[0].name == "t1"
        assert len(hints) == 1

    async def test_non_tool_exposure_filtered(self):
        manager = SimpleNamespace(
            list_capabilities=AsyncMock(
                return_value=[
                    _capability(as_tool=False, tool_name="hidden"),
                ],
            ),
            invoke_capability=AsyncMock(),
        )
        tools, hints = await at.build_driver_agent_tools(manager, {})
        assert tools == []
        assert hints == []

    async def test_capability_list_error_returns_empty(self):
        manager = SimpleNamespace(
            list_capabilities=AsyncMock(side_effect=RuntimeError("down")),
            invoke_capability=AsyncMock(),
        )
        tools, hints = await at.build_driver_agent_tools(manager, {})
        assert tools == []
        assert hints == []


# ---------------------------------------------------------------------------
# DriverCapabilityTool governance / File Guard / Tool Guard integration
# ---------------------------------------------------------------------------


class _StubApprovalService:
    """In-memory ApprovalService stub that resolves every request immediately."""

    def __init__(self, decision: ApprovalDecision) -> None:
        self._decision = decision
        self.requests: list[dict] = []

    async def cancel_stale_pending_for_tool_call(self, *_args, **_kwargs):
        return 0

    async def create_pending(self, **kwargs):
        self.requests.append(kwargs)
        return SimpleNamespace(
            request_id=f"req-{len(self.requests)}",
            severity="high",
            scope=None,
            extra=kwargs.get("extra", {}),
        )

    async def wait_for_approval(self, _pending, _timeout_seconds):
        return self._decision


class _DummyDriverHandler(DriverHandler):
    """Minimal DriverHandler for verifying _authorize_invocation handoff."""

    async def _setup(self) -> None:
        return None

    async def _teardown(self) -> None:
        return None

    async def invoke_capability(self, invocation):
        from qwenpaw.drivers.contracts import PolicyTarget

        try:
            await self._authorize_invocation(
                "user:u1",
                request_context=invocation.request_context,
                target=PolicyTarget(kind="tool", name="read_path"),
                extras={"arguments": invocation.payload},
            )
        except Exception as exc:
            return DriverInvocationResult(
                ok=False,
                error_type="driver_policy_denied",
                message=str(exc),
            )
        return DriverInvocationResult(ok=True, value="ok")


def _make_governor(tmp_path) -> ResourceGovernor:
    workspace = tmp_path / "work"
    workspace.mkdir(exist_ok=True)
    gov_dir = tmp_path / "governance"
    governor = ResourceGovernor(
        workspace_dir=str(workspace),
        governance_dir=str(gov_dir),
    )
    governor.start()
    return governor


def _patch_security_config(
    monkeypatch,
    *,
    file_guard_enabled: bool = True,
    sensitive_files: list[str] | None = None,
    custom_rules: list[ToolGuardRuleConfig] | None = None,
    auto_denied_rules: list[str] | None = None,
) -> None:
    cfg = Config(
        security=SecurityConfig(
            file_guard=FileGuardConfig(
                enabled=file_guard_enabled,
                sensitive_files=list(sensitive_files or []),
            ),
            tool_guard=ToolGuardConfig(
                enabled=True,
                custom_rules=list(custom_rules or []),
                auto_denied_rules=(
                    list(auto_denied_rules)
                    if auto_denied_rules is not None
                    else ["SAFETY_CHECKS_DESTRUCTIVE_COMMAND"]
                ),
            ),
        ),
    )
    monkeypatch.setattr("qwenpaw.config.load_config", lambda: cfg)
    monkeypatch.setattr("qwenpaw.config.utils.load_config", lambda: cfg)


class TestDriverCapabilityToolGovernance:
    async def test_deny_rule_blocks_mcp_tool_call(self, tmp_path, monkeypatch):
        _patch_security_config(monkeypatch, file_guard_enabled=False)
        governor = _make_governor(tmp_path)
        secret_dir = tmp_path / "work" / "secret"
        secret_dir.mkdir(parents=True)
        governor.policy.add_rule(
            GovernanceRule(
                match=f"*({secret_dir}/**)",
                action=GovernanceAction.DENY,
                reason="deny secret dir",
            ),
        )
        cap = _capability(name="read_path", tool_name="testmcp__read_path")
        tool = at.DriverCapabilityTool(
            cap,
            AsyncMock(),
            request_context={"agent_id": "a1", "session_id": "s1"},
            governor=governor,
        )

        denied = await tool.check_permissions(
            {"path": str(secret_dir / "secret.txt")},
        )
        assert denied.behavior == PermissionBehavior.DENY

        allowed = await tool.check_permissions(
            {"path": str(tmp_path / "work" / "safe.txt")},
        )
        assert allowed.behavior == PermissionBehavior.ALLOW

    async def test_file_guard_sensitive_path_triggers_approval_for_mcp_tool(
        self,
        tmp_path,
        monkeypatch,
    ):
        secret_dir = tmp_path / "work" / "secret"
        secret_dir.mkdir(parents=True)
        _patch_security_config(
            monkeypatch,
            file_guard_enabled=True,
            sensitive_files=[f"{secret_dir}/"],
        )
        stub_svc = _StubApprovalService(ApprovalDecision.DENIED)
        monkeypatch.setattr(
            "qwenpaw.app.approvals.get_approval_service",
            lambda: stub_svc,
        )
        monkeypatch.setattr(
            "qwenpaw.governance.generalize.generalize_target_for_approval",
            AsyncMock(
                side_effect=lambda _t, target, _s, agent_id=None: target,
            ),
        )

        governor = _make_governor(tmp_path)
        cap = _capability(name="read_path", tool_name="testmcp__read_path")
        tool = at.DriverCapabilityTool(
            cap,
            AsyncMock(),
            request_context={"agent_id": "a1", "session_id": "s1"},
            governor=governor,
        )

        # Absolute sensitive path inside workspace must still trigger approval.
        decision = await tool.check_permissions(
            {"path": str(secret_dir / "secret.txt")},
        )
        assert decision.behavior == PermissionBehavior.DENY
        assert len(stub_svc.requests) == 1
        assert stub_svc.requests[0]["tool_name"] == "testmcp__read_path"

        # Relative sensitive path resolves against workspace and also asks.
        rel_decision = await tool.check_permissions(
            {"path": "secret/secret.txt"},
        )
        assert rel_decision.behavior == PermissionBehavior.DENY
        assert len(stub_svc.requests) == 2

    async def test_builtin_ssh_rule_blocks_when_rejected(
        self,
        tmp_path,
        monkeypatch,
    ):
        _patch_security_config(monkeypatch, file_guard_enabled=False)
        stub_svc = _StubApprovalService(ApprovalDecision.DENIED)
        monkeypatch.setattr(
            "qwenpaw.app.approvals.get_approval_service",
            lambda: stub_svc,
        )
        monkeypatch.setattr(
            "qwenpaw.governance.generalize.generalize_target_for_approval",
            AsyncMock(
                side_effect=lambda _t, target, _s, agent_id=None: target,
            ),
        )

        governor = _make_governor(tmp_path)
        cap = _capability(name="read_path", tool_name="testmcp__read_path")
        tool = at.DriverCapabilityTool(
            cap,
            AsyncMock(),
            request_context={"agent_id": "a1", "session_id": "s1"},
            governor=governor,
        )

        decision = await tool.check_permissions({"path": "~/.ssh/id_rsa"})
        assert decision.behavior == PermissionBehavior.DENY
        assert len(stub_svc.requests) == 1
        assert (
            stub_svc.requests[0]["extra"]["display"]["tool_source"]
            == "builtin_rules"
        )

    async def test_custom_tool_guard_rule_triggers_approval_for_mcp_tool(
        self,
        tmp_path,
        monkeypatch,
    ):
        custom = ToolGuardRuleConfig(
            id="CUSTOM_MCP_DROP",
            tools=["testmcp__query"],
            params=["sql"],
            category="data_exfiltration",
            severity="HIGH",
            patterns=[r"DROP\s+TABLE"],
            description="Block DROP TABLE via MCP",
        )
        _patch_security_config(
            monkeypatch,
            file_guard_enabled=False,
            custom_rules=[custom],
        )
        stub_svc = _StubApprovalService(ApprovalDecision.DENIED)
        monkeypatch.setattr(
            "qwenpaw.app.approvals.get_approval_service",
            lambda: stub_svc,
        )
        monkeypatch.setattr(
            "qwenpaw.governance.generalize.generalize_target_for_approval",
            AsyncMock(
                side_effect=lambda _t, target, _s, agent_id=None: target,
            ),
        )

        governor = _make_governor(tmp_path)
        cap = _capability(name="query", tool_name="testmcp__query")
        tool = at.DriverCapabilityTool(
            cap,
            AsyncMock(),
            request_context={"agent_id": "a1", "session_id": "s1"},
            governor=governor,
        )

        decision = await tool.check_permissions({"sql": "DROP TABLE users"})
        assert decision.behavior == PermissionBehavior.DENY
        assert len(stub_svc.requests) == 1

    async def test_multi_path_and_nested_args_apply_strictest_decision(
        self,
        tmp_path,
        monkeypatch,
    ):
        _patch_security_config(monkeypatch, file_guard_enabled=False)
        governor = _make_governor(tmp_path)
        secret_dir = tmp_path / "work" / "secret"
        secret_dir.mkdir(parents=True)
        governor.policy.add_rule(
            GovernanceRule(
                match=f"*({secret_dir}/**)",
                action=GovernanceAction.DENY,
                reason="deny secret dir",
            ),
        )
        cap = _capability(name="copy", tool_name="testmcp__copy")
        tool = at.DriverCapabilityTool(
            cap,
            AsyncMock(),
            request_context={"agent_id": "a1", "session_id": "s1"},
            governor=governor,
        )

        # Second parameter is denied even though first parameter is allowed.
        decision = await tool.check_permissions(
            {
                "src": str(tmp_path / "work" / "safe.txt"),
                "dst": str(secret_dir / "secret.txt"),
            },
        )
        assert decision.behavior == PermissionBehavior.DENY

        # Nested list of paths must also be inspected.
        nested_decision = await tool.check_permissions(
            {
                "paths": [
                    str(tmp_path / "work" / "safe.txt"),
                    str(secret_dir / "secret.txt"),
                ],
            },
        )
        assert nested_decision.behavior == PermissionBehavior.DENY

    async def test_strict_mode_asks_once_without_duplicate_driver_prompt(
        self,
        tmp_path,
        monkeypatch,
    ):
        _patch_security_config(monkeypatch, file_guard_enabled=False)
        stub_svc = _StubApprovalService(ApprovalDecision.APPROVED)
        monkeypatch.setattr(
            "qwenpaw.app.approvals.get_approval_service",
            lambda: stub_svc,
        )
        monkeypatch.setattr(
            "qwenpaw.governance.generalize.generalize_target_for_approval",
            AsyncMock(
                side_effect=lambda _t, target, _s, agent_id=None: target,
            ),
        )
        governor = _make_governor(tmp_path)

        driver_gate = SimpleNamespace(request_approval=AsyncMock())
        card = DriverCard(
            name="drv",
            protocol="mcp",
            endpoint={"transport": "stdio", "command": "python"},
            policy=[PolicyRule(subject="*", effect="allow")],
        )
        handler = _DummyDriverHandler(
            card,
            SimpleNamespace(close=AsyncMock()),
            approval_gate=driver_gate,
        )
        cap = _capability(name="read_path", tool_name="testmcp__read_path")
        tool = at.DriverCapabilityTool(
            cap,
            handler.invoke_capability,
            request_context={
                "agent_id": "a1",
                "session_id": "s1",
                "approval_level": "STRICT",
            },
            governor=governor,
        )

        perm = await tool.check_permissions(
            {"path": str(tmp_path / "work" / "safe.txt")},
        )
        assert perm.behavior == PermissionBehavior.ALLOW
        assert len(stub_svc.requests) == 1

        chunk = await tool(path=str(tmp_path / "work" / "safe.txt"))
        assert chunk.state == ToolResultState.SUCCESS
        # DriverHandler must NOT ask a second time for the already-approved call.
        driver_gate.request_approval.assert_not_awaited()

        # DriverCard DENY still blocks even if governance approved the call.
        handler.set_policy([PolicyRule(subject="*", effect="deny")])
        perm2 = await tool.check_permissions(
            {"path": str(tmp_path / "work" / "safe.txt")},
        )
        assert perm2.behavior == PermissionBehavior.ALLOW
        chunk2 = await tool(path=str(tmp_path / "work" / "safe.txt"))
        assert chunk2.state == ToolResultState.ERROR
        assert "driver_policy_denied" in chunk2.content[0].text

    async def test_require_governor_fails_closed_when_missing(
        self,
        monkeypatch,
    ):
        monkeypatch.setattr(
            "qwenpaw.governance.tool_adapter._is_execution_level_off",
            lambda: False,
        )
        cap = _capability(name="read_path", tool_name="testmcp__read_path")
        tool = at.DriverCapabilityTool(
            cap,
            AsyncMock(),
            request_context={"agent_id": "a1", "session_id": "s1"},
            governor=None,
            require_governor=True,
        )

        decision = await tool.check_permissions({"path": "/tmp/a.txt"})
        assert decision.behavior == PermissionBehavior.DENY

    async def test_builder_collect_driver_tools_wires_governor(
        self,
        tmp_path,
        monkeypatch,
    ):
        from qwenpaw.runtime.builder import AgentBuilder

        _patch_security_config(monkeypatch, file_guard_enabled=False)
        governor = _make_governor(tmp_path)
        secret_dir = tmp_path / "work" / "secret"
        secret_dir.mkdir(parents=True)
        governor.policy.add_rule(
            GovernanceRule(
                match=f"*({secret_dir}/**)",
                action=GovernanceAction.DENY,
                reason="deny secret dir",
            ),
        )
        manager = SimpleNamespace(
            list_capabilities=AsyncMock(
                return_value=[
                    _capability(
                        name="read_path",
                        tool_name="testmcp__read_path",
                    ),
                ],
            ),
            invoke_capability=AsyncMock(),
        )
        ctx = SimpleNamespace(
            workspace=SimpleNamespace(driver_manager=manager),
        )
        tools, _ = await AgentBuilder._collect_driver_tools_and_prompts(
            ctx,
            {"agent_id": "a1", "session_id": "s1"},
            governor,
        )
        assert len(tools) == 1
        decision = await tools[0].check_permissions(
            {"path": str(secret_dir / "secret.txt")},
        )
        assert decision.behavior == PermissionBehavior.DENY

    async def test_file_uri_env_var_dotenv_and_command_paths_checked(
        self,
        tmp_path,
        monkeypatch,
    ):
        fake_home = tmp_path / "home"
        (fake_home / ".ssh").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(fake_home))
        _patch_security_config(monkeypatch, file_guard_enabled=False)

        stub_svc = _StubApprovalService(ApprovalDecision.DENIED)
        monkeypatch.setattr(
            "qwenpaw.app.approvals.get_approval_service",
            lambda: stub_svc,
        )
        monkeypatch.setattr(
            "qwenpaw.governance.generalize.generalize_target_for_approval",
            AsyncMock(
                side_effect=lambda _t, target, _s, agent_id=None: target,
            ),
        )

        governor = _make_governor(tmp_path)
        secret_dir = tmp_path / "work" / "secret"
        secret_dir.mkdir(parents=True)
        governor.policy.add_rule(
            GovernanceRule(
                match=f"*({secret_dir}/**)",
                action=GovernanceAction.DENY,
                reason="deny secret dir",
            ),
        )
        cap = _capability(name="read_path", tool_name="testmcp__read_path")
        tool = at.DriverCapabilityTool(
            cap,
            AsyncMock(),
            request_context={"agent_id": "a1", "session_id": "s1"},
            governor=governor,
        )

        # file:// URI
        uri_decision = await tool.check_permissions(
            {"uri": f"file://{secret_dir}/secret.txt"},
        )
        assert uri_decision.behavior == PermissionBehavior.DENY

        # $HOME env var path hits builtin .ssh rule
        env_decision = await tool.check_permissions(
            {"path": "$HOME/.ssh/id_rsa"},
        )
        assert env_decision.behavior == PermissionBehavior.DENY
        assert len(stub_svc.requests) == 1

        # Bare relative filename in path-named param hits builtin .env rule
        dotenv_decision = await tool.check_permissions({"path": ".env"})
        assert dotenv_decision.behavior == PermissionBehavior.DENY
        assert len(stub_svc.requests) == 2

        # Shell command parameter extracts referenced path
        cmd_decision = await tool.check_permissions(
            {"command": f"cat {secret_dir}/secret.txt"},
        )
        assert cmd_decision.behavior == PermissionBehavior.DENY

        # URLs, MIME types, and multi-line prose must not false-positive
        benign = await tool.check_permissions(
            {
                "url": "https://example.com/.ssh/id_rsa",
                "mime_type": "text/plain",
                "body": "Hello!\nRemember to back up ~/.ssh/config safely.",
            },
        )
        assert benign.behavior == PermissionBehavior.ALLOW
        assert len(stub_svc.requests) == 2

    async def test_user_ask_rule_honors_approval_and_rejection(
        self,
        tmp_path,
        monkeypatch,
    ):
        _patch_security_config(monkeypatch, file_guard_enabled=False)
        governor = _make_governor(tmp_path)
        canary_dir = tmp_path / "work" / "canary"
        canary_dir.mkdir(parents=True)
        governor.policy.add_rule(
            GovernanceRule(
                match=f"*({canary_dir}/**)",
                action=GovernanceAction.ASK,
                reason="ask before touching canary",
            ),
        )
        monkeypatch.setattr(
            "qwenpaw.governance.generalize.generalize_target_for_approval",
            AsyncMock(
                side_effect=lambda _t, target, _s, agent_id=None: target,
            ),
        )

        cap = _capability(name="write_path", tool_name="testmcp__write_path")
        tool = at.DriverCapabilityTool(
            cap,
            AsyncMock(),
            request_context={"agent_id": "a1", "session_id": "s1"},
            governor=governor,
        )

        deny_svc = _StubApprovalService(ApprovalDecision.DENIED)
        monkeypatch.setattr(
            "qwenpaw.app.approvals.get_approval_service",
            lambda: deny_svc,
        )
        denied = await tool.check_permissions(
            {"path": str(canary_dir / "x.txt"), "content": "hi"},
        )
        assert denied.behavior == PermissionBehavior.DENY
        assert len(deny_svc.requests) == 1

        allow_svc = _StubApprovalService(ApprovalDecision.APPROVED)
        monkeypatch.setattr(
            "qwenpaw.app.approvals.get_approval_service",
            lambda: allow_svc,
        )
        allowed = await tool.check_permissions(
            {"path": str(canary_dir / "x.txt"), "content": "hi"},
        )
        assert allowed.behavior == PermissionBehavior.ALLOW
        assert len(allow_svc.requests) == 1

    async def test_jev_mode_assesses_once_across_adapter_and_handler(
        self,
        tmp_path,
        monkeypatch,
    ):
        from qwenpaw.security.decision_model import DecisionModelAssessment

        _patch_security_config(monkeypatch, file_guard_enabled=False)
        governor = _make_governor(tmp_path)
        assess = AsyncMock(
            return_value=DecisionModelAssessment(
                False,
                "Decision model: low-risk assessment",
            ),
        )
        monkeypatch.setattr(
            "qwenpaw.security.decision_model.assess_tool_call",
            assess,
        )

        driver_gate = SimpleNamespace(request_approval=AsyncMock())
        card = DriverCard(
            name="drv",
            protocol="mcp",
            endpoint={"transport": "stdio", "command": "python"},
            policy=[PolicyRule(subject="*", effect="allow")],
        )
        handler = _DummyDriverHandler(
            card,
            SimpleNamespace(close=AsyncMock()),
            approval_gate=driver_gate,
        )
        cap = _capability(name="read_path", tool_name="testmcp__read_path")
        tool = at.DriverCapabilityTool(
            cap,
            handler.invoke_capability,
            request_context={
                "agent_id": "a1",
                "session_id": "s1",
                "approval_level": "JEV",
            },
            governor=governor,
        )

        perm = await tool.check_permissions(
            {"path": str(tmp_path / "work" / "safe.txt")},
        )
        assert perm.behavior == PermissionBehavior.ALLOW
        chunk = await tool(path=str(tmp_path / "work" / "safe.txt"))
        assert chunk.state == ToolResultState.SUCCESS
        assert assess.await_count == 1
        driver_gate.request_approval.assert_not_awaited()
