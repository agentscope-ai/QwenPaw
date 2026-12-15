"""Continuity and terminal semantics against the plugin's optional SDK."""

from importlib import import_module
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

sdk = pytest.importorskip("claude_agent_sdk")
adapter = import_module("plugins.harness.claude-agent.adapter")


async def test_catalog_uses_resolved_identity_and_per_model_effort(
    monkeypatch,
    tmp_path,
):
    backend = adapter.ClaudeAgentBackend("/custom/claude")
    rows = [
        {"value": "small", "displayName": "Small", "resolvedModel": "a"},
        {"value": "default", "resolvedModel": "b", "displayName": "Default"},
        {
            "value": "large",
            "resolvedModel": "b",
            "displayName": "Large",
            "supportsEffort": True,
            "supportedEffortLevels": ["low", "max"],
        },
    ]
    ctx = SimpleNamespace(
        cwd=tmp_path, settings={"model": "large", "reasoning_effort": "low"}
    )
    manager = AsyncMock()
    client = manager.__aenter__.return_value
    client.get_server_info.return_value = {"models": rows}
    control = AsyncMock(
        return_value={"applied": {"model": "b", "effort": "max"}}
    )
    client._query = SimpleNamespace(_send_control_request=control)
    factory = Mock(return_value=manager)
    monkeypatch.setattr(adapter, "ClaudeSDKClient", factory)
    small, default, large = await backend.models(ctx)
    assert factory.call_args.kwargs["options"].cli_path == "/custom/claude"
    assert factory.call_args.kwargs["options"].model == "large"
    assert factory.call_args.kwargs["options"].effort is None
    assert (
        default.default_reasoning_effort
        == large.default_reasoning_effort
        == "max"
    )
    assert small.default_reasoning_effort is None
    assert default.is_default and default.id == "default"
    assert (
        default.alias_for == large.id and default.name == large.name == "Large"
    )
    assert (
        default.reasoning_efforts == large.reasoning_efforts == ("low", "max")
    )
    assert not small.reasoning_efforts
    rows[1]["resolvedModel"] = "custom-model"
    control.side_effect = RuntimeError("unknown get_settings command")
    _, largest, large = await backend.models(ctx)
    assert largest.alias_for is None and largest.name == "custom-model"
    assert (
        large.default_reasoning_effort is None
        and large.reasoning_efforts == ("low", "max")
    )


def test_effort_is_passed_to_new_and_resumed_cli_sessions(tmp_path):
    backend = adapter.ClaudeAgentBackend()
    ctx = SimpleNamespace(
        settings={"model": "large", "reasoning_effort": "max"},
        cwd=tmp_path,
        runtime_capabilities=None,
    )
    for resume in (False, True):
        options = backend._options(
            ctx, "/custom/claude", thread="session", resume=resume
        )
        assert options.cli_path == "/custom/claude"
        assert (options.model, options.effort) == ("large", "max")
        assert options.max_buffer_size >= 1_178_241  # Observed screenshot event
    del ctx.settings["reasoning_effort"]
    assert backend._options(ctx, "/custom/claude", thread="session").effort is None


async def test_runtime_discovery_is_shared_by_status_and_turns(
    tmp_path, monkeypatch
):
    name = "claude.exe" if adapter.os.name == "nt" else "claude"
    local, standalone, bundled = (
        tmp_path / root / name for root in ("bin", "install", "_bundled")
    )
    for executable in (local, standalone, bundled):
        executable.parent.mkdir()
        executable.touch(mode=0o755)
    monkeypatch.setenv("PATH", str(local.parent))
    monkeypatch.setattr(adapter, "_install_dirs", lambda: [standalone.parent])
    monkeypatch.setattr(adapter, "files", lambda package: tmp_path)
    backend = adapter.ClaudeAgentBackend()
    ctx = SimpleNamespace(cwd=tmp_path, settings={}, runtime_capabilities=None)
    manager = AsyncMock()
    client = manager.__aenter__.return_value
    client.get_server_info.return_value = {"models": []}
    factory = Mock(return_value=manager)
    monkeypatch.setattr(adapter, "ClaudeSDKClient", factory)
    login = AsyncMock(return_value={"loggedIn": True})
    monkeypatch.setattr(backend, "_login_status", login)

    async def check(path, source):
        status = await backend.status(ctx)
        assert (status.runtime_path, status.runtime_source) == (str(path), source)
        assert factory.call_args.kwargs["options"].cli_path == str(path)
        login.assert_awaited_with(str(path))
        async with backend.prepare_turn(ctx, None):
            assert factory.call_args.kwargs["options"].cli_path == str(path)

    await check(local, "path")
    local.unlink()
    await check(standalone, "standalone")
    standalone.unlink()
    await check(bundled, "bundled")
    bundled.unlink()
    assert not (await backend.status(ctx)).installed


async def test_status_reports_configured_path_and_only_public_identity(
    monkeypatch,
):
    backend = adapter.ClaudeAgentBackend("/custom/claude")
    info = {"account": {"email": "user@example.org", "token": "fixture"}}
    probe = AsyncMock(return_value=info)
    monkeypatch.setattr(backend, "_info", probe)
    status = await backend.status(None)
    assert status.account == {"email": "user@example.org"}
    assert status.authenticated
    assert (status.runtime_source, status.runtime_path) == (
        "configured",
        backend.binary,
    )
    probe.assert_awaited_once_with(None, backend.binary)
    probe.side_effect = sdk.CLINotFoundError("missing")
    status = await backend.status(None)
    assert not status.installed and not status.authenticated


@pytest.mark.parametrize(
    ("output", "authenticated", "account", "unknown"),
    [
        (b'{"loggedIn":true,"authMethod":"claude.ai"}', True, None, False),
        (b'{"loggedIn":true,"authMethod":"api_key"}', True, {"type": "apiKey"}, False),
        (b'{"loggedIn":false}', False, None, False),
        (b"invalid output", False, None, True),
    ],
)
async def test_status_uses_cli_when_sdk_omits_identity(
    monkeypatch, output, authenticated, account, unknown
):
    backend = adapter.ClaudeAgentBackend()
    backend.binary = "/test/claude"
    monkeypatch.setattr(backend, "_info", AsyncMock(return_value={"models": []}))
    process = SimpleNamespace(
        returncode=0, communicate=AsyncMock(return_value=(output, None))
    )
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(adapter.asyncio, "create_subprocess_exec", spawn)
    result = await backend.status(None)
    assert spawn.await_args.args == (backend.binary, "auth", "status", "--json")
    assert result.authenticated is authenticated
    assert result.requires_authentication
    assert result.account == account
    assert bool(result.error) is unknown


async def test_new_turn_uses_current_catalog_and_scoped_credentials():
    from qwenpaw.plugins.harnesses import (
        HarnessMCPServerDefinition,
        HarnessRuntimeCapabilities,
    )

    server = HarnessMCPServerDefinition(
        "project",
        "Project",
        "streamable_http",
        url="http://localhost/mcp",
        headers={"Authorization": "fixture-secret"},
        tools=("read", "comment"),
        default_policy="deny",
        tool_policies={"read": "allow", "comment": "ask"},
    )

    def current(spec):
        ctx = SimpleNamespace(
            runtime_capabilities=HarnessRuntimeCapabilities(
                mcp_servers=(spec,)
            ),
            request_approval=AsyncMock(return_value="approved"),
        )
        return adapter.ClaudeToolPolicy(ctx)

    async def decision(policy, tool):
        result = await policy.before(
            {"tool_name": "mcp__project__" + tool}, None, None
        )
        return result["hookSpecificOutput"]["permissionDecision"]

    first = current(server)
    assert "fixture-secret" not in str(first.config)
    assert list(first.environment.values()) == ["fixture-secret"]
    assert await decision(first, "read") == "allow"
    assert await decision(first, "comment") == "allow"
    first.context.request_approval.assert_awaited_once()
    updated = current(
        replace(server, tools=("new",), tool_policies={"new": "allow"})
    )
    assert await decision(updated, "comment") == "deny"
    assert await decision(updated, "new") == "allow"
    empty = current(replace(server, tools=()))
    assert empty.config == {} and empty.environment == {}
    assert await decision(empty, "read") == "deny"


@pytest.mark.parametrize(
    "subtype,receipt,completed",
    [
        ("success", "mine", True),
        ("future-result", "mine", False),
        ("success", "other", False),
    ],
)
async def test_final_result_must_confirm_current_input(
    subtype, receipt, completed
):
    class Session:
        async def query(self, messages):
            sent = [frame async for frame in messages]
            assert (
                sent[0]["uuid"] == "mine"
                and sent[0]["session_id"] == "bound-thread"
            )

        async def receive_response(self):
            yield sdk.SystemMessage("init", {"session_id": "bound-thread"})
            yield sdk.ResultMessage(
                subtype=subtype,
                duration_ms=1,
                duration_api_ms=1,
                is_error=False,
                num_turns=1,
                session_id="bound-thread",
                user_message_uuid=receipt,
            )

    backend = adapter.ClaudeAgentBackend()
    prepared = adapter.HarnessPreparedTurn("owner", "bound-thread", Session())
    stream = backend.run_turn(
        None, adapter.HarnessRunRequest("Review", (), "mine", prepared=prepared)
    )
    events = []
    if completed:
        events = [event.kind async for event in stream]
        assert events == [adapter.Kind.INPUT_ACCEPTED, adapter.Kind.TURN_BOUNDARY, adapter.Kind.COMPLETED]
    else:
        with pytest.raises(adapter.SDKError):
            async for event in stream:
                events.append(event.kind)
        assert adapter.Kind.COMPLETED not in events
        assert (adapter.Kind.INPUT_ACCEPTED in events) == (receipt == "mine")


@pytest.mark.parametrize(
    "assistant_error,receipt,terminal_error,recovered,expected",
    [
        ("invalid_request", "mine", True, False, True),
        ("invalid_request", None, True, False, True),
        ("invalid_request", "other", True, False, False),
        (None, "mine", True, False, False),
        ("invalid_request", "mine", False, False, False),
        ("invalid_request", "mine", True, True, False),
    ],
)
async def test_only_confirmed_provider_failure_carries_diagnostics(
    assistant_error, receipt, terminal_error, recovered, expected
):
    notice = (
        "API Error: Model safeguards flagged this message.\n"
        "Details: `[reasoning_extraction]`\nRequest ID: req_0123456789"
    )

    class Session:
        async def query(self, messages):
            assert [m["uuid"] async for m in messages] == ["mine"]

        async def receive_response(self):
            yield sdk.SystemMessage("init", {"session_id": "thread"})
            yield sdk.UserMessage(content="question", uuid="mine")
            yield sdk.AssistantMessage(
                [sdk.TextBlock(notice)],
                model="model",
                session_id="thread",
                error=assistant_error,
                user_message_uuid=receipt,
            )
            if recovered:
                yield sdk.AssistantMessage(
                    [sdk.TextBlock("reply after retry")],
                    model="model",
                    session_id="thread",
                    user_message_uuid="mine",
                )
            yield sdk.ResultMessage(
                subtype="success",
                duration_ms=1,
                duration_api_ms=1,
                is_error=terminal_error,
                num_turns=1,
                session_id="thread",
                user_message_uuid="mine",
            )

    stream = adapter.ClaudeAgentBackend().run_turn(
        None,
        adapter.HarnessRunRequest("Review", (), "mine",
            prepared=adapter.HarnessPreparedTurn("owner", "thread", Session())),
    )
    events = [e async for e in stream]
    assert [
        e.item_id for e in events if e.kind == adapter.Kind.INPUT_ACCEPTED
    ] == ["mine"]
    assert events[-1].kind == (
        adapter.Kind.ERROR if terminal_error else adapter.Kind.COMPLETED
    )
    if expected:
        assert events[-1].data["error"] == {
            "code": "harness_provider_refusal",
            "reason": "reasoning_extraction",
            "request_id": "req_0123456789",
        }
    else:
        assert "error" not in events[-1].data


def test_transcript_only_confirms_own_branch_and_worktree(
    tmp_path, monkeypatch
):
    binding = SimpleNamespace(thread_id="mine")
    info = SimpleNamespace(session_id="mine", cwd=str(tmp_path))
    monkeypatch.setattr(
        adapter, "get_session_info", lambda *_args, **_kwargs: info
    )

    def row(role, uuid, body, *, parent=None, thread="mine"):
        return SimpleNamespace(
            session_id=thread,
            parent_tool_use_id=parent,
            type=role,
            message=body,
            uuid=uuid,
        )

    turns = [
        row("user", "first", {"content": "Do this"}),
        row("assistant", "answer", {"stop_reason": "end_turn"}),
        row("user", "child", {"content": "child"}, parent="tool"),
        row("user", "foreign", {"content": "other"}, thread="other"),
    ]
    monkeypatch.setattr(
        adapter, "get_session_messages", lambda *_args, **_kwargs: turns
    )
    assert adapter._transcript(binding, tmp_path) == ("first", True)
    turns.append(row("user", "second", {"content": "Continue"}))
    assert adapter._transcript(binding, tmp_path) == ("second", False)
    binding.receipt = "command-receipt"
    command = "<command-name>/compact</command-name> <command-message>compact</command-message> <command-args></command-args>"
    stdout = "<local-command-stdout>Compacted </local-command-stdout>"
    turns.extend(
        [
            row("user", "command-receipt", {"content": command}),
            row("user", "stdout", {"content": stdout}),
        ]
    )
    assert adapter._transcript(binding, tmp_path) == ("command-receipt", True)
    turns.append(row("user", "unrelated", {"content": stdout}))
    assert adapter._transcript(binding, tmp_path) == ("unrelated", False)
    info.cwd = str(tmp_path / "another")
    assert adapter._transcript(binding, tmp_path) is None
