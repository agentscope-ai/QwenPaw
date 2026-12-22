# -*- coding: utf-8 -*-
# pylint: disable=protected-access,unnecessary-lambda,unused-argument,use-implicit-booleaness-not-comparison  # noqa: E501
"""Unit tests for agents/acp/service.py process & registry helpers.

Coverage-driven backfill (batch 4, coverage-first per the 2026-08-24
instruction: upstream PRs are only considered after backend_unit coverage
rises by at least 5 percentage points). Target: the ACP service registry
and process-tree helpers, which previously had zero unit-test coverage.
"""

from __future__ import annotations

import os
import sys

import pytest

import qwenpaw.agents.acp.service as acp_service
from qwenpaw.agents.acp.core import ACPConfigurationError
from qwenpaw.config.config import ACPConfig


@pytest.mark.asyncio
async def test_acp_turn_requires_mcp_before_opening_a_runner(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.app.mcp.feature_gate import MCPUnavailableError

    monkeypatch.setattr(
        "qwenpaw.app.mcp.feature_gate.is_mcp_ready",
        lambda *args, **kwargs: False,
    )
    service = acp_service.ACPService(config=ACPConfig())
    with pytest.raises(MCPUnavailableError):
        await service.run_turn(
            chat_id="test",
            agent="not-installed",
            prompt_blocks=[],
            cwd=str(tmp_path),
            on_message=None,
        )
    assert service._sessions == {}


@pytest.fixture(autouse=True)
def _clean_registry():
    acp_service._acp_services.clear()
    yield
    acp_service._acp_services.clear()


# ---------------------------------------------------------------------------
# _kill_process_tree
# ---------------------------------------------------------------------------


class TestKillProcessTree:
    def test_no_such_process_is_noop(self, monkeypatch):
        import psutil

        def missing(pid):
            raise psutil.NoSuchProcess(pid)

        monkeypatch.setattr(psutil, "Process", missing)
        acp_service._kill_process_tree(12345)  # must not raise

    def test_kills_children_then_parent(self, monkeypatch):
        import psutil

        killed = []

        class _FakeProc:
            def __init__(self, pid):
                self.pid = pid

            def children(self, recursive=False):
                return [_FakeProc(2), _FakeProc(3)]

            def kill(self):
                killed.append(self.pid)

        monkeypatch.setattr(psutil, "Process", lambda pid: _FakeProc(pid))
        acp_service._kill_process_tree(1)
        assert killed == [2, 3, 1]

    def test_child_kill_errors_swallowed(self, monkeypatch):
        import psutil

        class _Child:
            def kill(self):
                raise psutil.NoSuchProcess(2)

        class _Parent:
            def __init__(self, pid):
                self.pid = pid

            def children(self, recursive=False):
                return [_Child()]

            def kill(self):
                pass

        monkeypatch.setattr(psutil, "Process", lambda pid: _Parent(pid))
        acp_service._kill_process_tree(1)  # must not raise

    def test_parent_kill_errors_swallowed(self, monkeypatch):
        import psutil

        class _Parent:
            def __init__(self, pid):
                self.pid = pid

            def children(self, recursive=False):
                return []

            def kill(self):
                raise psutil.NoSuchProcess(self.pid)

        monkeypatch.setattr(psutil, "Process", lambda pid: _Parent(pid))
        acp_service._kill_process_tree(1)  # must not raise


# ---------------------------------------------------------------------------
# _resolve_process_command
# ---------------------------------------------------------------------------


class TestResolveProcessCommand:
    @staticmethod
    def _host_exe(name: str) -> str:
        # shutil.which on Windows only matches PATHEXT extensions.
        return f"{name}.exe" if sys.platform == "win32" else name

    def test_found_on_path(self, tmp_path):
        exe = tmp_path / self._host_exe("mytool")
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
        result = acp_service._resolve_process_command(
            "mytool",
            {"PATH": str(tmp_path)},
        )
        assert os.path.normcase(result) == os.path.normcase(str(exe))

    def test_case_insensitive_path_key(self, tmp_path):
        exe = tmp_path / self._host_exe("mytool")
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
        result = acp_service._resolve_process_command(
            "mytool",
            {"Path": str(tmp_path)},
        )
        assert os.path.normcase(result) == os.path.normcase(str(exe))

    def test_not_found_returns_original(self, tmp_path):
        result = acp_service._resolve_process_command(
            "definitely-not-a-real-tool",
            {"PATH": str(tmp_path)},
        )
        assert result == "definitely-not-a-real-tool"

    def test_no_path_key(self, monkeypatch):
        monkeypatch.setattr(
            acp_service.shutil,
            "which",
            lambda c, path=None: None,
        )
        assert acp_service._resolve_process_command("x", {}) == "x"


# ---------------------------------------------------------------------------
# service registry
# ---------------------------------------------------------------------------


class TestServiceRegistry:
    def test_get_none_when_missing(self):
        assert acp_service.get_acp_service("ghost") is None

    def test_get_none_for_none_id(self):
        assert acp_service.get_acp_service(None) is None

    def test_init_and_get(self):
        service = acp_service.init_acp_service("a1", ACPConfig())
        assert acp_service.get_acp_service("a1") is service

    def test_init_replaces_previous(self):
        first = acp_service.init_acp_service("a1", ACPConfig())
        second = acp_service.init_acp_service("a1", ACPConfig())
        assert second is not first
        assert acp_service.get_acp_service("a1") is second

    def test_close_removes(self):
        acp_service.init_acp_service("a1", ACPConfig())
        acp_service.close_acp_service("a1")
        assert acp_service.get_acp_service("a1") is None

    def test_close_unknown_is_noop(self):
        acp_service.close_acp_service("ghost")  # must not raise

    def test_shutdown_clears_registry(self):
        acp_service.init_acp_service("a1", ACPConfig())
        acp_service.init_acp_service("a2", ACPConfig())
        acp_service._shutdown_acp_services()
        assert acp_service._acp_services == {}

    def test_shutdown_empty_registry_ok(self):
        acp_service._shutdown_acp_services()  # must not raise


# ---------------------------------------------------------------------------
# _prompt_blocks_to_models
# ---------------------------------------------------------------------------


class TestPromptBlocksToModels:
    def test_text_blocks_converted(self):
        from qwenpaw.agents.acp.service import ACPService

        models = ACPService._prompt_blocks_to_models(
            [{"type": "text", "text": "hello"}],
        )
        assert len(models) == 1

    def test_non_text_block_rejected(self):
        from qwenpaw.agents.acp.service import ACPService

        with pytest.raises(ACPConfigurationError):
            ACPService._prompt_blocks_to_models([{"type": "image"}])

    def test_empty_list(self):
        from qwenpaw.agents.acp.service import ACPService

        assert ACPService._prompt_blocks_to_models([]) == []


class TestConversationDataclass:
    def test_fields(self):
        import asyncio

        conv = acp_service._Conversation(
            chat_id="c1",
            agent="a1",
            acp_session_id="s1",
            cwd="/tmp",
            conn=None,
            process=None,
            client=None,
            exit_stack=None,
            turn_lock=asyncio.Lock(),
        )
        assert conv.chat_id == "c1"
        assert conv.prompt_task is None
        assert conv.model_id is None


# ---------------------------------------------------------------------------
# _resolve_session_model & _open_conversation model selection
# ---------------------------------------------------------------------------


class TestResolveSessionModel:
    @staticmethod
    def _models(current: str, *available: str):
        from acp.schema import ModelInfo, SessionModelState

        return SessionModelState(
            current_model_id=current,
            available_models=[
                ModelInfo(model_id=mid, name=mid) for mid in available
            ],
        )

    def test_no_model_configured_uses_advertised_current_model(self):
        models = self._models("default-m", "default-m", "pro-m")
        result = acp_service._resolve_session_model(
            "antigravity",
            "",
            models,
        )
        assert result == "default-m"

    def test_no_model_and_no_advertised_models_returns_none(self):
        result = acp_service._resolve_session_model(
            "antigravity",
            "",
            None,
        )
        assert result is None

    def test_requested_model_present_in_available_list_is_accepted(self):
        models = self._models("default-m", "default-m", "pro-m")
        result = acp_service._resolve_session_model(
            "antigravity",
            "pro-m",
            models,
        )
        assert result == "pro-m"

    def test_requested_model_absent_raises_with_available_ids(self):
        from qwenpaw.agents.acp.core import ACPSessionError

        models = self._models("default-m", "default-m", "pro-m")
        with pytest.raises(ACPSessionError) as excinfo:
            acp_service._resolve_session_model(
                "antigravity",
                "unknown-m",
                models,
            )
        msg = str(excinfo.value)
        assert "unknown-m" in msg
        assert "default-m" in msg
        assert "pro-m" in msg

    def test_requested_model_with_no_advertised_models_is_accepted(self):
        result = acp_service._resolve_session_model(
            "antigravity",
            "custom-m",
            None,
        )
        assert result == "custom-m"


class TestOpenConversationModelSelection:
    @pytest.mark.asyncio
    async def test_wraps_set_session_model_error_with_runner_and_model(
        self,
        tmp_path,
        monkeypatch,
    ):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from qwenpaw.agents.acp.core import ACPSessionError
        from qwenpaw.config.config import ACPAgentConfig

        monkeypatch.setattr(
            "qwenpaw.app.mcp.feature_gate.require_mcp_ready",
            lambda *args, **kwargs: None,
        )

        class _FakeConn:
            async def initialize(self, **kwargs):
                return SimpleNamespace(
                    protocol_version=acp_service.PROTOCOL_VERSION,
                )

            async def new_session(self, **kwargs):
                return SimpleNamespace(session_id="s-1", models=None)

            async def set_session_model(self, **kwargs):
                raise RuntimeError("unsupported model")

        @asynccontextmanager
        async def _fake_spawn(*args, **kwargs):
            yield _FakeConn(), SimpleNamespace(pid=999, returncode=None)

        monkeypatch.setattr(acp_service, "spawn_agent_process", _fake_spawn)
        cfg = ACPAgentConfig(
            enabled=True,
            command="agy",
            args=["acp"],
            model="gemini-4-carbon-high",
        )
        service = acp_service.ACPService(
            config=ACPConfig(agents={"antigravity": cfg}),
        )
        with pytest.raises(ACPSessionError) as excinfo:
            await service._open_conversation(
                chat_id="chat-1",
                agent="antigravity",
                cwd=str(tmp_path),
                agent_config=cfg,
            )
        msg = str(excinfo.value)
        assert "antigravity" in msg
        assert "gemini-4-carbon-high" in msg
