# -*- coding: utf-8 -*-
"""Continuity and terminal semantics against the plugin's optional SDK."""

import asyncio
from importlib import import_module
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

sdk = pytest.importorskip("claude_agent_sdk")
adapter = import_module("plugins.harness.claude-agent.adapter")


def test_native_permission_modes_on_new_and_resumed_sessions(tmp_path):
    register = Mock()
    import_module("plugins.harness.claude-agent.main").plugin.register(
        SimpleNamespace(register_harness=register),
    )
    presets = register.call_args.args[0].capabilities.approval_presets
    backend = adapter.ClaudeAgentBackend()
    for mode, native in (
        ("ask", "default"),
        ("workspace-ask", "acceptEdits"),
        ("auto", "auto"),
        ("full-access", "bypassPermissions"),
        ("read-only", "default"),
    ):
        preset = next(p for p in presets if p.mode == mode)
        ctx = SimpleNamespace(
            cwd=tmp_path,
            runtime_capabilities=None,
            settings=preset.settings,
        )
        for resume in (False, True):
            options = backend._options(
                ctx,
                "claude",
                thread="thread",
                resume=resume,
            )
            assert options.permission_mode == native
            assert ("Write" in options.tools) == (mode != "read-only")
            assert ("Bash" in options.tools) == (mode != "read-only")
            assert (options.can_use_tool is None) == (mode == "full-access")
            assert options.hooks["PreToolUse"]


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
        cwd=tmp_path,
        settings={"model": "large", "reasoning_effort": "low"},
    )
    manager = AsyncMock()
    client = manager.__aenter__.return_value
    client.get_server_info.return_value = {"models": rows}
    control = AsyncMock(
        return_value={"applied": {"model": "b", "effort": "max"}},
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
            ctx,
            "/custom/claude",
            thread="session",
            resume=resume,
        )
        assert options.cli_path == "/custom/claude"
        assert (options.model, options.effort) == ("large", "max")
        assert options.system_prompt == {
            "type": "preset",
            "preset": "claude_code",
        }
        assert (
            options.max_buffer_size >= 1_178_241
        )  # Observed screenshot event
    del ctx.settings["reasoning_effort"]
    assert (
        backend._options(ctx, "/custom/claude", thread="session").effort
        is None
    )


async def test_runtime_discovery_is_shared_by_status_and_turns(
    tmp_path,
    monkeypatch,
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
        assert (status.runtime_path, status.runtime_source) == (
            str(path),
            source,
        )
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
        (
            b'{"loggedIn":true,"authMethod":"api_key"}',
            True,
            {"type": "apiKey"},
            False,
        ),
        (b'{"loggedIn":false}', False, None, False),
        (b"invalid output", False, None, True),
    ],
)
async def test_status_uses_cli_when_sdk_omits_identity(
    monkeypatch,
    output,
    authenticated,
    account,
    unknown,
):
    backend = adapter.ClaudeAgentBackend()
    backend.binary = "/test/claude"
    monkeypatch.setattr(
        backend,
        "_info",
        AsyncMock(return_value={"models": []}),
    )
    process = SimpleNamespace(
        returncode=0,
        communicate=AsyncMock(return_value=(output, None)),
    )
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(adapter.asyncio, "create_subprocess_exec", spawn)
    result = await backend.status(None)
    assert spawn.await_args.args == (
        backend.binary,
        "auth",
        "status",
        "--json",
    )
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
                mcp_servers=(spec,),
            ),
            request_approval=AsyncMock(return_value="approved"),
        )
        return adapter.ClaudeToolPolicy(ctx)

    async def decision(policy, tool):
        result = await policy.before(
            {"tool_name": "mcp__project__" + tool},
            None,
            None,
        )
        return result["hookSpecificOutput"]["permissionDecision"]

    first = current(server)
    assert "fixture-secret" not in str(first.config)
    assert list(first.environment.values()) == ["fixture-secret"]
    assert await decision(first, "read") == "allow"
    assert await decision(first, "comment") == "allow"
    first.context.request_approval.assert_awaited_once()
    updated = current(
        replace(server, tools=("new",), tool_policies={"new": "allow"}),
    )
    assert await decision(updated, "comment") == "deny"
    assert await decision(updated, "new") == "allow"
    empty = current(replace(server, tools=()))
    assert empty.config == {} and empty.environment == {}
    assert await decision(empty, "read") == "deny"


@pytest.mark.parametrize("interrupt", ["ok", "disconnected", "stalled"])
async def test_stop_before_first_reply_interrupts_cli(interrupt, monkeypatch):
    receiving = asyncio.Event()

    async def receive():
        receiving.set()
        await asyncio.Event().wait()
        yield  # pragma: no cover

    async def stop():
        if interrupt == "disconnected":
            raise RuntimeError("CLI already exited")
        if interrupt == "stalled":
            await asyncio.Event().wait()

    monkeypatch.setattr(adapter, "_INTERRUPT_TIMEOUT", 0.05)
    client = SimpleNamespace(
        query=AsyncMock(),
        receive_response=receive,
        interrupt=AsyncMock(side_effect=stop),
    )
    prepared = adapter.HarnessPreparedTurn("owner", "thread", client)
    receipts = []
    monkeypatch.setattr(adapter, "uuid4", lambda: "original")
    stream = adapter.ClaudeAgentBackend().run_turn(
        None,
        adapter.HarnessRunRequest(
            "Review",
            prepared=prepared,
            on_interrupt=receipts.append,
        ),
    )
    task = asyncio.create_task(anext(stream))
    await asyncio.wait_for(receiving.wait(), 1)
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=1)
    assert task in done
    with pytest.raises(asyncio.CancelledError):
        task.result()
    client.interrupt.assert_awaited_once_with()
    assert receipts == (["original"] if interrupt == "ok" else [])


@pytest.mark.parametrize("terminal", [False, True])
async def test_close_at_yield_interrupts_only_a_live_turn(
    terminal,
    monkeypatch,
):
    monkeypatch.setattr(adapter, "uuid4", lambda: "mine")

    async def receive():
        yield sdk.SystemMessage("init", {"session_id": "thread"})
        if terminal:
            yield sdk.ResultMessage(
                subtype="success",
                duration_ms=1,
                duration_api_ms=1,
                is_error=False,
                num_turns=1,
                session_id="thread",
                user_message_uuid="mine",
            )
        else:
            yield sdk.UserMessage(content="Review", uuid="mine")
            yield sdk.AssistantMessage(
                [sdk.TextBlock("partial")],
                model="model",
            )

    client = SimpleNamespace(
        query=AsyncMock(),
        receive_response=receive,
        interrupt=AsyncMock(),
    )
    prepared = adapter.HarnessPreparedTurn("owner", "thread", client)
    stream = adapter.ClaudeAgentBackend().run_turn(
        None,
        adapter.HarnessRunRequest("Review", prepared=prepared),
    )
    assert (await anext(stream)).kind == adapter.Kind.INPUT_ACCEPTED
    if not terminal:
        assert (await anext(stream)).kind == adapter.Kind.TEXT_DELTA
    await stream.aclose()
    assert client.interrupt.await_count == (0 if terminal else 1)


@pytest.mark.parametrize(
    "subtype,receipt,completed",
    [
        ("success", "mine", True),
        ("future-result", "mine", False),
        ("success", "other", False),
    ],
)
async def test_final_result_must_confirm_current_input(
    subtype,
    receipt,
    completed,
    monkeypatch,
):
    monkeypatch.setattr(adapter, "uuid4", lambda: "mine")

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
        None,
        adapter.HarnessRunRequest("Review", prepared=prepared),
    )
    events = []
    if completed:
        events = [event.kind async for event in stream]
        assert events == [
            adapter.Kind.INPUT_ACCEPTED,
            adapter.Kind.TURN_BOUNDARY,
            adapter.Kind.COMPLETED,
        ]
    else:
        with pytest.raises(adapter.SDKError):
            async for event in stream:
                events.append(event.kind)
        assert adapter.Kind.COMPLETED not in events
        assert (adapter.Kind.INPUT_ACCEPTED in events) == (receipt == "mine")


@pytest.mark.parametrize(
    "assistant_error,receipt,terminal_error,recovered,expected",
    [
        ("rate_limit", "mine", True, False, True),
        ("rate_limit", None, True, False, True),
        ("rate_limit", "other", True, False, False),
        ("rate_limit", "mine", True, True, False),
        ("invalid_request", "mine", True, False, True),
        ("invalid_request", None, True, False, True),
        ("invalid_request", "other", True, False, False),
        (None, "mine", True, False, False),
        ("invalid_request", "mine", False, False, False),
        ("invalid_request", "mine", True, True, False),
    ],
)
async def test_only_confirmed_provider_failure_carries_diagnostics(
    assistant_error,
    receipt,
    terminal_error,
    recovered,
    expected,
    monkeypatch,
):
    monkeypatch.setattr(adapter, "uuid4", lambda: "mine")
    notice = (
        "API Error: Model safeguards flagged this message.\n"
        "Details: `[reasoning_extraction]`\nRequest ID: req_0123456789"
    )

    if assistant_error == "rate_limit":
        notice = (
            "You've hit your 5-hour limit · resets 8:30pm (Asia/Singapore)"
        )

    class Session:
        async def query(self, messages):
            assert [m["uuid"] async for m in messages] == ["mine"]

        async def receive_response(self):
            yield sdk.SystemMessage("init", {"session_id": "thread"})
            yield sdk.UserMessage(content="question", uuid="mine")
            yield sdk.AssistantMessage(
                [sdk.TextBlock(notice)],
                model="<synthetic>" if assistant_error else "model",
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
        adapter.HarnessRunRequest(
            "Review",
            prepared=adapter.HarnessPreparedTurn("owner", "thread", Session()),
        ),
    )
    events = [e async for e in stream]
    assert [
        e.item_id for e in events if e.kind == adapter.Kind.INPUT_ACCEPTED
    ] == ["mine"]
    replies = [
        (event.text, event.data["model"])
        for event in events
        if event.kind == adapter.Kind.TEXT_DELTA
    ]
    # Quoting the same notice in a normal answer must not trigger a refusal.
    expected_replies = [] if assistant_error else [(notice, "model")]
    if recovered:
        expected_replies.append(("reply after retry", "model"))
    assert replies == expected_replies
    assert events[-1].kind == (
        adapter.Kind.ERROR if terminal_error else adapter.Kind.COMPLETED
    )
    if expected and assistant_error == "rate_limit":
        assert events[-1].data["error"] == {
            "code": "harness_provider_quota",
            "reset_at": "8:30pm (Asia/Singapore)",
        }
    elif expected:
        assert events[-1].data["error"] == {
            "code": "harness_provider_refusal",
            "reason": "reasoning_extraction",
            "request_id": "req_0123456789",
        }
    else:
        assert "error" not in events[-1].data


@pytest.mark.parametrize("suffix", ["", " for tool use"])
async def test_interrupted_resume_requires_exact_input_and_leaf(
    tmp_path,
    monkeypatch,
    suffix,
):
    info = SimpleNamespace(session_id="thread", cwd=str(tmp_path))
    monkeypatch.setattr(adapter, "get_session_info", lambda *a, **kw: info)
    marker = [
        {"type": "text", "text": f"[Request interrupted by user{suffix}]"},
    ]
    rows = [
        sdk.SessionMessage("user", "input", "thread", {"content": "write"}),
        sdk.SessionMessage("user", "stop", "thread", {"content": marker}),
    ]
    monkeypatch.setattr(adapter, "get_session_messages", lambda *a, **kw: rows)
    ctx = SimpleNamespace(cwd=tmp_path)
    binding = SimpleNamespace(
        thread_id="thread",
        receipt="input",
        interrupted=True,
    )
    verify = adapter.ClaudeAgentBackend()._verify_transcript
    assert await verify(ctx, binding) == ("input", True)
    binding.interrupted = False
    with pytest.raises(adapter.SDKError):
        await verify(ctx, binding)
    binding.interrupted = True
    binding.receipt = "different"
    with pytest.raises(adapter.SDKError):
        await verify(ctx, binding)
    binding.receipt = "input"
    rows.append(
        sdk.SessionMessage("user", "other", "thread", {"content": "new"}),
    )
    with pytest.raises(adapter.SDKError):
        await verify(ctx, binding)
    del rows[1:]
    with pytest.raises(adapter.SDKError):
        await verify(ctx, binding)


def test_transcript_only_confirms_own_branch_and_worktree(
    tmp_path,
    monkeypatch,
):
    binding = SimpleNamespace(thread_id="mine")
    info = SimpleNamespace(session_id="mine", cwd=str(tmp_path))
    monkeypatch.setattr(
        adapter,
        "get_session_info",
        lambda *_args, **_kwargs: info,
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
        adapter,
        "get_session_messages",
        lambda *_args, **_kwargs: turns,
    )
    assert adapter._transcript(binding, tmp_path) == ("first", True)
    turns.append(row("user", "second", {"content": "Continue"}))
    assert adapter._transcript(binding, tmp_path) == ("second", False)
    binding.receipt = "command-receipt"
    command = (
        "<command-name>/compact</command-name> "
        "<command-message>compact</command-message> "
        "<command-args></command-args>"
    )
    stdout = "<local-command-stdout>Compacted </local-command-stdout>"
    turns.extend(
        [
            row("user", "command-receipt", {"content": command}),
            row("user", "stdout", {"content": stdout}),
        ],
    )
    assert adapter._transcript(binding, tmp_path) == ("command-receipt", True)
    turns.append(row("user", "unrelated", {"content": stdout}))
    assert adapter._transcript(binding, tmp_path) == ("unrelated", False)
    info.cwd = str(tmp_path / "another")
    assert adapter._transcript(binding, tmp_path) is None


async def test_document_budget_accounts_for_resumed_usage_and_current_request():
    usage = dict(
        maxTokens=200000,
        totalTokens=130000,
        isAutoCompactEnabled=True,
        autoCompactThreshold=160000,
    )
    client = SimpleNamespace(get_context_usage=AsyncMock(return_value=usage))
    # One byte per token previously spilled this 3,000-row list to disk.
    usage["totalTokens"] = 38000
    assert await adapter._history_budget(client, "继续") > 141162
    usage["totalTokens"] = 130000
    budget = await adapter._history_budget(client, "继续")
    assert 0 < budget < 60000
    assert await adapter._history_budget(client, "x" * budget) < budget
    usage["totalTokens"] = 160000
    assert await adapter._history_budget(client, "continue") == 0
    client.get_context_usage.side_effect = sdk.CLIConnectionError(
        "unsupported",
    )
    assert 0 < await adapter._history_budget(client, "question") <= 128 * 1024


async def test_write_approval_shows_path_and_bounded_preview(tmp_path):
    approve = AsyncMock(return_value="rejected")
    policy = adapter.ClaudeToolPolicy(
        SimpleNamespace(
            cwd=tmp_path,
            runtime_capabilities=None,
            request_approval=approve,
        ),
    )
    target = tmp_path / "promo.md"
    args = {"file_path": target.name, "content": "咖啡" * 1500 + "tail"}
    result = await policy.can_use_tool("Write", args, None)
    assert isinstance(result, sdk.PermissionResultDeny)
    summary = approve.await_args.args[0]
    assert summary.parameters == {"target": str(target)}
    assert "Create file" in summary.description
    assert "咖啡" in summary.description and "tail" not in summary.description
    assert not target.exists()
    approve.return_value = "timeout"
    expired = await policy.can_use_tool("Write", args, None)
    assert isinstance(expired, sdk.PermissionResultDeny)
    assert "timed out" in expired.message and "timed out" not in result.message
    target.write_text("old")
    await policy.can_use_tool("Write", args, None)
    assert "Overwrite file" in approve.await_args.args[0].description
    await policy.can_use_tool(
        "Edit",
        dict(file_path=str(target), old_string="old", new_string="new"),
        None,
    )
    assert "− old" in approve.await_args.args[0].description
    assert "+ new" in approve.await_args.args[0].description
    assert target.read_text() == "old"


async def test_chat_snapshot_grants_no_other_access(tmp_path):
    approve = AsyncMock(return_value="denied")
    policy = adapter.ClaudeToolPolicy(
        SimpleNamespace(runtime_capabilities=None, request_approval=approve),
    )
    path = tmp_path / "history.txt"
    path.write_text("dialogue")
    policy.bind_history(path)
    for name, args in [
        ("Read", {"file_path": str(path)}),
        ("Grep", {"path": str(path)}),
    ]:
        assert isinstance(
            await policy.can_use_tool(name, args, None),
            sdk.PermissionResultAllow,
        )
    approve.assert_not_awaited()
    for name, path_arg in [
        ("Edit", path),
        ("Grep", tmp_path),
        ("Glob", tmp_path),
        ("Read", tmp_path / "other.txt"),
    ]:
        key = "path" if name in {"Grep", "Glob"} else "file_path"
        args = {key: str(path_arg)}
        decision = await policy.before(
            {"tool_name": name, "tool_input": args},
            None,
            None,
        )
        assert decision["hookSpecificOutput"]["permissionDecision"] == "deny"
        result = await policy.can_use_tool(name, args, None)
        assert isinstance(result, sdk.PermissionResultDeny)
    approve.assert_not_awaited()
    project = {"path": str(tmp_path.parent / "project")}
    assert (
        await policy.before(
            {"tool_name": "Grep", "tool_input": project},
            None,
            None,
        )
        == {}
    )
    await policy.can_use_tool("Grep", project, None)
    approve.assert_awaited_once()
    info = path.lstat()
    grants = {str(path): (info.st_dev, info.st_ino, info.st_ctime_ns)}
    resumed = adapter.ClaudeToolPolicy(policy.context, history_files=grants)
    other = tmp_path / "new.txt"
    other.write_text("another handoff")
    resumed.bind_history(other)
    assert resumed.reads_history("Read", {"file_path": str(other)})
    assert resumed.reads_history("Grep", {"path": str(path)})
    assert not resumed.reads_history("Edit", {"file_path": str(path)})
    replacement = tmp_path / "replacement"
    replacement.write_text("not chat history")
    replacement.replace(path)
    assert not resumed.reads_history("Read", {"file_path": str(path)})
    path.rename(tmp_path / "original")
    path.symlink_to(tmp_path / "original")
    assert not policy.reads_history("Read", {"file_path": str(path)})


async def test_compaction_checks_the_actual_terminal_reply(
    monkeypatch,
    tmp_path,
):
    class Session:
        async def query(self, messages):
            [sent] = [frame async for frame in messages]
            self.receipt = sent["uuid"]
            history, current = sent["message"]["content"]
            assert (
                history["type"] == "document"
                and history["source"]["data"] == "original"
            )
            assert current == {"type": "text", "text": "continue"}

        async def receive_response(self):
            yield sdk.SystemMessage("init", {"session_id": "thread"})
            yield sdk.UserMessage(content="continue", uuid=self.receipt)
            yield sdk.SystemMessage(
                "compact_boundary",
                {"session_id": "thread"},
            )
            yield sdk.AssistantMessage(
                [sdk.TextBlock("answer")],
                model="x",
                uuid="last",
            )
            yield sdk.ResultMessage(
                subtype="success",
                session_id="thread",
                user_message_uuid=self.receipt,
                duration_ms=1,
                duration_api_ms=1,
                is_error=False,
                num_turns=1,
                stop_reason="end_turn",
            )

    backend = adapter.ClaudeAgentBackend()
    request = adapter.HarnessRunRequest(
        "continue",
        history="original",
        prepared=adapter.HarnessPreparedTurn("owner", "thread", Session()),
    )
    events = [event async for event in backend.run_turn(None, request)]
    boundary = next(e for e in events if e.kind == adapter.Kind.TURN_BOUNDARY)
    assert boundary.data["boundary_id"] == "reply:last"
    info = SimpleNamespace(session_id="thread", cwd=str(tmp_path))
    monkeypatch.setattr(adapter, "get_session_info", lambda *a, **kw: info)

    def row(role, uid, stop=None):
        return SimpleNamespace(
            session_id="thread",
            type=role,
            parent_tool_use_id=None,
            uuid=uid,
            message={"content": "text", "stop_reason": stop},
        )

    rows = [row("user", "summary"), row("assistant", "last", "end_turn")]
    monkeypatch.setattr(adapter, "get_session_messages", lambda *a, **kw: rows)
    binding = SimpleNamespace(
        thread_id="thread",
        receipt="reply:last",
        namespace="me",
    )
    context = SimpleNamespace(cwd=tmp_path)
    assert await backend._verify_transcript(context, binding) == (
        "reply:last",
        True,
    )
    rows[-1].message["stop_reason"] = "tool_use"
    with pytest.raises(adapter.SDKError):
        await backend._verify_transcript(context, binding)
    rows[-1].message["stop_reason"] = "end_turn"
    rows.append(row("user", "next"))
    with pytest.raises(adapter.SDKError):
        await backend._verify_transcript(context, binding)
    rows.append(row("assistant", "different", "end_turn"))
    with pytest.raises(adapter.SDKError):
        await backend._verify_transcript(context, binding)


async def test_resume_uses_the_submission_client_to_recheck_the_account(
    tmp_path,
    monkeypatch,
):
    backend = adapter.ClaudeAgentBackend("/custom/claude")
    ctx = SimpleNamespace(cwd=tmp_path, settings={}, runtime_capabilities=None)
    info = {"account": {"email": "user@example.org"}}
    binding = SimpleNamespace(
        thread_id="original",
        receipt="turn",
        history_files={},
        namespace=adapter._namespace(info),
    )
    transcript = Mock(return_value=("turn", True))
    monkeypatch.setattr(adapter, "_transcript", transcript)
    manager = AsyncMock()
    client = manager.__aenter__.return_value
    client.get_server_info.return_value = info
    factory = Mock(return_value=manager)
    monkeypatch.setattr(adapter, "ClaudeSDKClient", factory)
    await backend.verify_thread(ctx, binding=binding)
    factory.assert_called_once()
    factory.reset_mock()
    async with backend.prepare_turn(ctx, binding) as prepared:
        assert (
            prepared.handle is client
            and prepared.namespace == binding.namespace
        )
    assert [c.kwargs["options"].resume for c in factory.call_args_list] == [
        None,
        "original",
    ]
    # Merely opening a transcript can append CLI metadata, even before query.
    other = {"account": {"email": "new@example.org"}}
    factory.reset_mock()
    client.get_server_info.return_value = other
    with pytest.raises(adapter.SDKError, match="account"):
        async with backend.prepare_turn(ctx, binding):
            pytest.fail("account changed before opening the original thread")
    factory.assert_called_once()
    assert factory.call_args.kwargs["options"].resume is None

    client.get_server_info.side_effect = [info, other]
    with pytest.raises(adapter.SDKError, match="account changed"):
        async with backend.prepare_turn(ctx, binding):
            pytest.fail("account changed while opening the original thread")
    client.query.assert_not_awaited()

    factory.reset_mock()
    transcript.return_value = ("different", True)
    with pytest.raises(adapter.SDKError, match="branch"):
        async with backend.prepare_turn(ctx, binding):
            pytest.fail("a different branch was opened")
    factory.assert_not_called()
