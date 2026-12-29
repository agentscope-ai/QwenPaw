# -*- coding: utf-8 -*-
# pylint: disable=protected-access,redefined-outer-name
"""Memory retrieval must stay inside the directories one agent owns."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

from agentscope.message import ToolResultState
import pytest

from qwenpaw.agents.memory import memory_scope
from qwenpaw.agents.memory.memory_scope import (
    MemoryScopeError,
    require_exclusive_memory_scope,
)
from qwenpaw.agents.memory.reme_light_memory_manager import (
    ReMeLightMemoryManager,
)
from qwenpaw.config.config import AgentProfileConfig, AgentProfileRef


class Agents:
    """Write agent workspaces to disk and serve them as the root config."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.profiles: dict[str, AgentProfileRef] = {}

    def add(self, agent_id, workspace=None, *, enabled=True, **memory) -> Path:
        path = Path(workspace or self.root / agent_id)
        path.mkdir(parents=True, exist_ok=True)
        if memory:
            self.write_config(path, **memory)
        self.profiles[agent_id] = AgentProfileRef(
            id=agent_id,
            workspace_dir=str(path),
            enabled=enabled,
        )
        return path

    @staticmethod
    def write_config(workspace: Path, **memory) -> None:
        (workspace / "agent.json").write_text(
            json.dumps({"running": {"reme_light_memory_config": memory}}),
            encoding="utf-8",
        )

    def check(self, agent_id) -> None:
        require_exclusive_memory_scope(
            agent_id,
            self.profiles[agent_id].workspace_dir,
        )

    def conflicts(self, agent_id) -> list[str]:
        with pytest.raises(MemoryScopeError) as caught:
            self.check(agent_id)
        return caught.value.agent_ids


@pytest.fixture
def agents(tmp_path, monkeypatch):
    registry = Agents(tmp_path)
    monkeypatch.setattr(
        memory_scope,
        "load_config",
        lambda: SimpleNamespace(
            agents=SimpleNamespace(profiles=registry.profiles),
        ),
    )
    return registry


def test_separate_workspaces_are_exclusive(agents):
    agents.add("a")
    agents.add("b")

    agents.check("a")
    agents.check("b")


@pytest.mark.parametrize("enabled", [True, False])
def test_shared_workspace_is_refused_for_both_agents(agents, enabled):
    shared = agents.add("a")
    agents.add("b", shared, enabled=enabled)

    assert agents.conflicts("a") == ["b"]
    assert agents.conflicts("b") == ["a"]


def test_workspace_nested_outside_memory_directories_is_exclusive(agents):
    """The legacy layout keeps workspaces/<id> below the default agent."""
    outer = agents.add("outer")
    agents.add("inner", outer / "workspaces" / "inner")

    agents.check("outer")
    agents.check("inner")


def test_workspace_nested_inside_a_memory_directory_is_refused(agents):
    outer = agents.add("outer")
    agents.add("inner", outer / "memory" / "inner")

    assert agents.conflicts("outer") == ["inner"]
    assert agents.conflicts("inner") == ["outer"]


@pytest.mark.parametrize(
    "field",
    ["metadata_dir", "daily_dir", "digest_dir", "session_dir"],
)
def test_configured_directory_in_another_agents_memory(agents, field):
    victim = agents.add("victim")
    agents.add("a", **{field: str(victim / "digest")})

    assert agents.conflicts("a") == ["victim"]
    assert agents.conflicts("victim") == ["a"]


def test_relative_traversal_is_resolved(agents):
    agents.add("victim")
    agents.add("a", daily_dir="../victim/memory")

    assert agents.conflicts("a") == ["victim"]


def test_empty_directory_uses_the_reme_default(agents):
    """An empty name must not be read as the whole workspace."""
    outer = agents.add("outer", daily_dir="")
    agents.add("inner", outer / "workspaces" / "inner")

    agents.check("outer")


def test_shared_resource_library_is_allowed(agents, tmp_path):
    library = str(tmp_path / "library")
    agents.add("a", resource_dir=library)
    agents.add("b", resource_dir=library)

    agents.check("a")


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlink rights")
def test_symlinked_workspace_is_refused(agents, tmp_path):
    target = agents.add("a")
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    agents.add("b", link)

    assert agents.conflicts("a") == ["b"]


def test_sharing_needs_consent_from_every_agent(agents, tmp_path):
    pool = str(tmp_path / "pool")
    agents.add("a", digest_dir=pool, allow_shared_memory=True)
    other = agents.add("b", digest_dir=pool)

    assert agents.conflicts("a") == ["b"]
    assert agents.conflicts("b") == ["a"]

    agents.write_config(other, digest_dir=pool, allow_shared_memory=True)
    agents.check("a")
    agents.check("b")


@pytest.mark.parametrize("content", ["{broken", "[]", '{"running": 3}'])
def test_unreadable_profile_is_assumed_to_use_defaults(agents, content):
    shared = agents.add("a")
    (shared / "agent.json").write_text(content, encoding="utf-8")
    agents.add("b", shared)

    assert agents.conflicts("a") == ["b"]


def test_check_does_not_write_to_other_workspaces(agents):
    agents.add("a")
    other = agents.add("b")

    agents.check("a")

    assert not list(other.iterdir())


def test_error_message_does_not_name_other_agents(agents):
    shared = agents.add("a")
    agents.add("secret-tenant", shared)

    with pytest.raises(MemoryScopeError) as caught:
        agents.check("a")
    assert "secret-tenant" not in str(caught.value)


@pytest.fixture
def started_manager(agents, monkeypatch):
    """Agent ``a`` sharing its workspace with ``b`` on a stubbed ReMe."""
    shared = agents.add("a")
    agents.add("b", shared)
    monkeypatch.setattr(
        ReMeLightMemoryManager,
        "_initialize_reme",
        lambda self: None,
    )
    manager = ReMeLightMemoryManager(working_dir=str(shared), agent_id="a")
    job = SimpleNamespace(
        description="",
        parameters={"type": "object", "additionalProperties": True},
        enable_serve=True,
    )
    names = ("graph_snapshot", "read", "auto_dream", "status")
    response = SimpleNamespace(
        success=True,
        answer="private note",
        metadata={},
    )
    manager._reme = SimpleNamespace(
        is_started=True,
        context=SimpleNamespace(jobs=dict.fromkeys(names, job)),
        run_job=AsyncMock(return_value=response),
    )
    for name, value in (
        ("_get_reranker_config", None),
        ("_append_reme_job_result_to_inbox", None),
        ("_update_qwenpaw_model", None),
        ("_prepare_auto_memory_job", "auto_memory"),
    ):
        monkeypatch.setattr(manager, name, AsyncMock(return_value=value))
    return manager


@pytest.mark.asyncio
async def test_search_reports_the_conflict_and_recovers(
    started_manager,
    agents,
):
    refused = await started_manager.memory_search("plans")

    assert refused.state == ToolResultState.ERROR
    assert "shares its memory directories" in refused.content[0].text
    started_manager._reme.run_job.assert_not_awaited()

    agents.add("b", agents.root / "b")
    allowed = await started_manager.memory_search("plans")
    assert allowed.state == ToolResultState.SUCCESS
    assert allowed.content[0].text == "private note"


@pytest.mark.asyncio
async def test_tag_listing_reports_the_conflict(started_manager):
    started_manager._run_action_impl = AsyncMock(
        side_effect=MemoryScopeError(["b"]),
    )

    result = await started_manager.memory_list_tags()

    assert result.state == ToolResultState.ERROR


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "kwargs"),
    [
        ("graph_snapshot", {}),
        ("read", {"path": "memory/x.md"}),
        ("auto_dream", {}),
        ("list_tag_files", {"tag": "x"}),
    ],
)
async def test_actions_reading_memory_are_refused(
    started_manager,
    action,
    kwargs,
):
    with pytest.raises(MemoryScopeError):
        await started_manager.run_action(action, **kwargs)
    started_manager._reme.run_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_status_and_auto_memory_keep_working(started_manager):
    assert (await started_manager.run_action("status")).success
    response = await started_manager._run_reme_job("auto_memory")

    assert response.success
    assert started_manager._reme.run_job.await_count == 2


@pytest.mark.asyncio
async def test_embedded_reme_does_not_return_another_agents_note(
    agents,
    monkeypatch,
):
    """Search a real index: the note is found only by its exclusive owner."""
    for name in ("load_agent_config", "load_config"):
        monkeypatch.setattr(
            f"{ReMeLightMemoryManager.__module__}.{name}",
            lambda *_: AgentProfileConfig(id="a", name="A"),
        )
    owner = agents.add("owner")
    note = owner / "memory" / "2026-12-01" / "salary.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Salary\n\nThe zanzibar figure.\n", encoding="utf-8")
    agents.add("intruder", owner)

    manager = ReMeLightMemoryManager(
        working_dir=str(owner),
        agent_id="intruder",
    )
    for name in ("_get_reranker_config", "_update_qwenpaw_model"):
        monkeypatch.setattr(manager, name, AsyncMock(return_value=None))
    await manager.start()
    try:
        assert (await manager.run_action("reindex", scope="bm25")).success
        refused = await manager.memory_search("zanzibar")
        # With the other profile gone the same index answers, so the refusal
        # above is what kept the note private.
        del agents.profiles["owner"]
        allowed = await manager.memory_search("zanzibar")
    finally:
        await manager.close()

    assert refused.state == ToolResultState.ERROR
    assert "zanzibar" not in refused.content[0].text
    assert allowed.state == ToolResultState.SUCCESS
    assert "zanzibar" in allowed.content[0].text
