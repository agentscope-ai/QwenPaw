# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Unit tests for deterministic rule generalization and thinking downgrade."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.message import TextBlock
from agentscope.model import ChatResponse

from qwenpaw.agents import model_factory
from qwenpaw.agents.context.scroll.manager import ScrollContextManager
from qwenpaw.governance import generalize as g
from qwenpaw.governance import tool_adapter
from qwenpaw.governance.policy import ToolCallSpec
from qwenpaw.providers.model_info import ModelInfo
from qwenpaw.providers.openai_chat_model_compat import OpenAIChatModelCompat
from qwenpaw.providers.openai_provider import OpenAIProvider
from qwenpaw.security.tool_guard.approval import ApprovalDecision


@pytest.mark.asyncio
async def test_generalize_never_calls_model_factory(monkeypatch):
    """Rule generalization must be 100% deterministic with zero LLM calls."""

    def _boom(*args, **kwargs):
        raise AssertionError(f"LLM factory must never be called")

    monkeypatch.setattr(
        model_factory,
        f"create_model_and_formatter_async",
        _boom,
    )
    monkeypatch.setattr(
        model_factory,
        f"create_model_and_formatter",
        _boom,
    )

    assert (
        await g.generalize_rule_match(f"Bash", f"git diff src/app.py")
        == f"Bash(git diff *)"
    )
    assert (
        await g.generalize_rule_match(f"Read", f"/ws/src/app.py")
        == f"Read(/ws/src/**)"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"command", f"expected"),
    [
        # Multi-subcommand CLIs must NEVER drop subcommands (no `git *`).
        (f"git status", f"Bash(git status)"),
        (f"git status -s", f"Bash(git status *)"),
        (f"git diff src/a.py", f"Bash(git diff *)"),
        (f"git --version", f"Bash(git --version)"),
        (f"git -C /repo status", f"Bash(git -C /repo status)"),
        (f"npm run build", f"Bash(npm run build)"),
        (f"npm run build --watch", f"Bash(npm run build *)"),
        (f"docker compose up", f"Bash(docker compose up)"),
        (f"docker compose up -d", f"Bash(docker compose up *)"),
        # Single-command safe tools keep command prefix with trailing args.
        (f"pytest tests/test_a.py", f"Bash(pytest *)"),
        (f"ls -la /tmp", f"Bash(ls *)"),
        (f"ls", f"Bash(ls)"),
        # Command wrappers must stay exact (never `timeout *` or `command *`).
        (
            f"timeout 30 git diff src/a.py",
            f"Bash(timeout 30 git diff src/a.py)",
        ),
        (f"command git status", f"Bash(command git status)"),
        (f"time git diff x", f"Bash(time git diff x)"),
        (f"nohup pytest tests/a.py", f"Bash(nohup pytest tests/a.py)"),
        (f"nice -n 5 ls -la", f"Bash(nice -n 5 ls -la)"),
        # Destructive, privilege, interpreter, network, or compound stay exact.
        (f"rm -rf /tmp/foo", f"Bash(rm -rf /tmp/foo)"),
        (f"su - root", f"Bash(su - root)"),
        (f"sudo apt update", f"Bash(sudo apt update)"),
        (f"doas id", f"Bash(doas id)"),
        (f"python3 script.py", f"Bash(python3 script.py)"),
        (f"bash run.sh", f"Bash(bash run.sh)"),
        (f"curl https://example.com", f"Bash(curl https://example.com)"),
        (f"cd /app && pytest", f"Bash(cd /app && pytest)"),
        (f"git diff a.py | cat", f"Bash(git diff a.py | cat)"),
        (f"echo hi > out.txt", f"Bash(echo hi > out.txt)"),
        (
            f"git diff a.py\nrm -rf /tmp/x",
            f"Bash(git diff a.py\nrm -rf /tmp/x)",
        ),
        (f"echo $(whoami)", f"Bash(echo $(whoami))"),
    ],
)
async def test_shell_generalization_rules(command: str, expected: str):
    result = await g.generalize_rule_match(f"Bash", command)
    assert result == expected


@pytest.mark.asyncio
async def test_git_diff_rule_does_not_match_git_push():
    match_str = await g.generalize_rule_match(f"Bash", f"git diff src/a.py")
    assert match_str == f"Bash(git diff *)"
    assert g._pattern_matches_target(f"git diff *", f"git diff b.py", f"shell")
    assert not g._pattern_matches_target(
        f"git diff *",
        f"git push --force",
        f"shell",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"target", f"expected"),
    [
        (f"/ws/src/a.py", f"Read(/ws/src/**)"),
        (f"out/result.txt", f"Read(out/**)"),
        (f"/rootfile.txt", f"Read(/rootfile.txt)"),
        (f"plain.txt", f"Read(plain.txt)"),
        (f"C:\\ws\\src\\a.py", f"Read(C:\\ws\\src\\**)"),
        (f"C:\\a.py", f"Read(C:\\a.py)"),
    ],
)
async def test_file_generalization_rules(target: str, expected: str):
    assert await g.generalize_rule_match(f"Read", target) == expected


@pytest.mark.asyncio
async def test_non_generalizable_tool_and_builtin_source_stay_exact():
    assert (
        await g.generalize_rule_match(f"WebFetch", f"https://example.com/a")
        == f"WebFetch(https://example.com/a)"
    )
    assert (
        await g.generalize_target_for_approval(
            f"Bash",
            f"git diff a.py",
            f"builtin_rules",
        )
        == f"git diff a.py"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (f"request_context", f"execution_level", f"source", f"should_call"),
    [
        ({f"channel": f"console"}, None, f"No rule hit", True),
        ({f"channel": f""}, None, f"No rule hit", True),
        ({f"channel": f"dingtalk"}, None, f"No rule hit", False),
        (
            {f"channel": f"", f"approval_supports_similar": False},
            None,
            f"No rule hit",
            False,
        ),
        ({f"channel": f"console"}, f"strict", f"No rule hit", False),
        ({f"channel": f"console"}, None, f"decision_model", False),
    ],
)
async def test_tool_adapter_skips_generalization_when_similar_unused(
    monkeypatch,
    request_context,
    execution_level,
    source,
    should_call,
):
    gen_mock = AsyncMock(return_value=f"git diff *")
    monkeypatch.setattr(g, f"generalize_target_for_approval", gen_mock)

    pending = SimpleNamespace(request_id=f"req-12345678", scope=None)
    fake_svc = SimpleNamespace(
        cancel_stale_pending_for_tool_call=AsyncMock(),
        create_pending=AsyncMock(return_value=pending),
        wait_for_approval=AsyncMock(return_value=ApprovalDecision.DENIED),
    )
    monkeypatch.setattr(
        f"qwenpaw.app.approvals.get_approval_service",
        lambda: fake_svc,
    )

    governor = SimpleNamespace(
        is_builtin_ask=lambda _spec: False,
        audit=lambda _spec, _dec: None,
    )
    spec = ToolCallSpec(
        tool_name=f"Bash",
        target=f"git diff a.py",
        agent_id=f"agent-1",
        session_id=f"sess-1",
    )

    await tool_adapter._ask_user_approval(
        governor,
        spec,
        request_context,
        source=source,
        execution_level=execution_level,
    )

    if should_call:
        gen_mock.assert_awaited_once()
    else:
        gen_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_glm_53_disable_thinking_downgrades_in_scroll_summary(
    monkeypatch,
):
    """GLM-5.3 (supports_off=False) must downgrade reasoning_effort to low."""
    provider = OpenAIProvider(
        id=f"runtime-openai",
        name=f"Runtime OpenAI",
        base_url=f"https://example.invalid/v1",
        api_key=f"test-key",
        models=[
            ModelInfo(
                id=f"glm-5.3",
                name=f"glm-5.3",
                generate_kwargs={f"reasoning_effort": f"max"},
            ),
        ],
        is_custom=True,
    )
    disable_kwargs = provider.get_disable_thinking_kwargs(f"glm-5.3")
    assert disable_kwargs.get(f"reasoning_effort") == f"low"

    model = provider.get_chat_model_instance(f"glm-5.3")
    captured = {}

    async def fake_super_call_api(
        self,
        model_name,
        messages,
        tools=None,
        tool_choice=None,
        **kwargs,
    ):
        del self, model_name, messages, tools, tool_choice
        captured.update(kwargs)

        async def _chunks():
            yield ChatResponse(
                content=[TextBlock(type=f"text", text=f"compact summary")],
                is_last=True,
            )

        return _chunks()

    monkeypatch.setattr(
        OpenAIChatModelCompat.__mro__[2],
        f"_call_api",
        fake_super_call_api,
    )

    manager = ScrollContextManager.__new__(ScrollContextManager)
    summary = await manager._generate_plain_summary(
        SimpleNamespace(model=model),
        f"Summarize this session.",
        max_tokens=256,
        language=f"en",
    )

    assert summary == f"compact summary"
    assert captured.get(f"reasoning_effort") == f"low"
    assert f"disable_thinking" not in captured


def test_consume_disable_thinking_preserves_unknown_model_kwargs():
    """Unknown models with empty disable kwargs must not strip user kwargs."""
    compat = OpenAIChatModelCompat.__new__(OpenAIChatModelCompat)
    compat._disable_thinking_kwargs = {}
    call_kwargs = {
        f"disable_thinking": True,
        f"reasoning_effort": f"high",
    }

    compat._consume_disable_thinking(call_kwargs)

    assert f"disable_thinking" not in call_kwargs
    assert call_kwargs[f"reasoning_effort"] == f"high"
