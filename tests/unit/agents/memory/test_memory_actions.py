# -*- coding: utf-8 -*-
# pylint: disable=protected-access
"""Tests for optional memory actions exposed by ReMe."""

from contextlib import asynccontextmanager
import asyncio
import shlex
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from reme.config import parse_kwargs

from qwenpaw.agents.memory.reme_light_memory_manager import (
    MemoryReindexConflictError,
    ReMeLightMemoryManager,
    _validate_reme_action_kwargs,
)
from qwenpaw.agents.memory.reme_tags import TagIndexUnavailableError


def _job(*, parameters=None, enable_serve=True):
    return SimpleNamespace(
        description="test action",
        parameters=parameters or {"type": "object", "properties": {}},
        enable_serve=enable_serve,
    )


def _manager_with_jobs(jobs):
    manager = object.__new__(ReMeLightMemoryManager)
    manager.agent_id = "default"
    manager.working_dir = "unused-workspace"
    manager._reme = SimpleNamespace(
        is_started=True,
        context=SimpleNamespace(jobs=jobs),
    )

    @asynccontextmanager
    async def lease():
        yield

    manager._reme_job_lease = lease
    manager._run_reme_job = AsyncMock(
        return_value=SimpleNamespace(success=True, answer="ok", metadata={}),
    )
    return manager


@pytest.mark.asyncio
async def test_list_actions_only_exposes_servable_jobs() -> None:
    manager = _manager_with_jobs(
        {"status": _job(), "background": _job(enable_serve=False)},
    )

    actions = await manager.list_actions()

    assert set(actions) == {"status", "undo_reindex", "list_tag_files"}
    assert actions["status"]["description"] == "test action"


@pytest.fixture
def list_tags_manager():
    manager = _manager_with_jobs(
        {
            "list_tags": _job(
                parameters={
                    "type": "object",
                    "properties": {
                        "page": {"type": "integer"},
                        "page_size": {"type": "integer"},
                    },
                },
            ),
        },
    )
    index = SimpleNamespace(is_healthy=True)
    manager._reme.context.components = {
        "file_store": {
            "default": SimpleNamespace(require_tag_index=lambda: index),
        },
    }
    return manager, index


@pytest.mark.asyncio
async def test_list_tags_raises_the_tag_index_error_before_the_job(
    list_tags_manager,
):
    """The list entry point must fail like the file entry point.

    ReMe 0.4.2.0 raises a plain RuntimeError from its tag index, so mocking
    TagIndexUnavailableError at the route hid the fact that /memory/tags never
    produced it.  Check the real manager path.
    """
    manager, index = list_tags_manager
    index.is_healthy = False

    with pytest.raises(TagIndexUnavailableError):
        await manager.run_action("list_tags", page=1, page_size=50)
    manager._run_reme_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_tags_maps_a_late_unhealthy_index_to_the_tag_error(
    list_tags_manager,
):
    manager, index = list_tags_manager

    async def fail_job(*args, **kwargs):
        del args, kwargs
        index.is_healthy = False
        raise RuntimeError("tag index is unavailable")

    manager._run_reme_job = AsyncMock(side_effect=fail_job)

    with pytest.raises(TagIndexUnavailableError):
        await manager.run_action("list_tags", page=1, page_size=50)


@pytest.mark.asyncio
async def test_list_tags_maps_a_failed_job_response_when_index_is_unhealthy(
    list_tags_manager,
):
    manager, index = list_tags_manager

    async def fail_job(*args, **kwargs):
        del args, kwargs
        index.is_healthy = False
        return SimpleNamespace(
            success=False,
            answer="RuntimeError: tag index is unavailable",
            metadata={},
        )

    manager._run_reme_job = AsyncMock(side_effect=fail_job)

    with pytest.raises(TagIndexUnavailableError):
        await manager.run_action("list_tags", page=1, page_size=50)


@pytest.mark.asyncio
async def test_list_tags_keeps_an_unrelated_failed_job_response(
    list_tags_manager,
):
    manager, _ = list_tags_manager
    failed = SimpleNamespace(success=False, answer="disk full", metadata={})
    manager._run_reme_job = AsyncMock(return_value=failed)

    result = await manager.run_action("list_tags", page=1, page_size=50)

    assert result is failed


@pytest.mark.asyncio
async def test_tag_file_action_validates_pagination_before_reading_index():
    manager = _manager_with_jobs({})
    for kwargs in [
        {"tag": "赵六", "page": 0},
        {"tag": "赵六", "page_size": 101},
        {"tag": ""},
    ]:
        with pytest.raises(ValueError):
            await manager.run_action("list_tag_files", **kwargs)
    manager._run_reme_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_run_action_validates_arguments_before_execution() -> None:
    manager = _manager_with_jobs(
        {
            "search": _job(
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer", "enum": [1, 2]},
                    },
                    "required": ["query"],
                },
            ),
        },
    )

    with pytest.raises(ValueError, match="'query' is a required property"):
        await manager.run_action("search")
    with pytest.raises(ValueError, match="Additional properties"):
        await manager.run_action("search", query="x", extra=True)
    with pytest.raises(ValueError, match="is not of type 'integer'"):
        await manager.run_action("search", query="x", limit="2")
    with pytest.raises(ValueError, match="is not one of"):
        await manager.run_action("search", query="x", limit=3)

    manager._run_reme_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_run_action_honors_nested_json_schema_constraints() -> None:
    manager = _manager_with_jobs(
        {
            "traverse": _job(
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "oneOf": [
                                {"type": "string", "pattern": r"^memory/"},
                                {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "minItems": 1,
                                },
                            ],
                        },
                        "depth": {"type": "integer", "minimum": 0},
                    },
                },
            ),
        },
    )

    with pytest.raises(ValueError, match="should be non-empty"):
        await manager.run_action("traverse", path=[])
    with pytest.raises(ValueError, match="less than the minimum"):
        await manager.run_action("traverse", path="memory/day.md", depth=-1)

    await manager.run_action(
        "traverse",
        path=["memory/day.md"],
        depth=1,
    )
    manager._run_reme_job.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_action_marks_llm_jobs_and_rejects_hidden_jobs() -> None:
    manager = _manager_with_jobs(
        {
            "auto_dream": _job(
                parameters={
                    "type": "object",
                    "properties": {"hint": {"type": "string"}},
                },
            ),
            "hidden": _job(enable_serve=False),
        },
    )

    await manager.run_action("auto_dream", hint="recent topics")

    manager._run_reme_job.assert_awaited_once_with(
        "auto_dream",
        needs_llm=True,
        raise_on_error=True,
        lifecycle_locked=True,
        hint="recent topics",
    )
    with pytest.raises(ValueError, match="Unknown or unavailable"):
        await manager.run_action("hidden")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["write", "daily_write"])
async def test_run_action_forwards_note_name_without_job_name_collision(
    action,
) -> None:
    manager = _manager_with_jobs(
        {
            action: _job(
                parameters={
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
            ),
        },
    )
    manager._run_reme_job = MethodType(
        ReMeLightMemoryManager._run_reme_job,
        manager,
    )
    response = SimpleNamespace(success=True, answer="saved", metadata={})
    manager._reme.run_job = AsyncMock(return_value=response)
    manager._append_reme_job_result_to_inbox = AsyncMock(return_value=False)

    result = await manager.run_action(action, name="Project facts")

    assert result is response
    manager._reme.run_job.assert_awaited_once_with(
        action,
        name="Project facts",
    )


@pytest.mark.asyncio
async def test_auto_dream_preserves_unavailable_job_result():
    """An unavailable digest job returns without running a follow-up job."""
    manager = _manager_with_jobs({"auto_dream": _job()})
    manager._run_reme_job.return_value = None
    assert await manager.run_action("auto_dream") is None
    manager._run_reme_job.assert_awaited_once_with(
        "auto_dream",
        needs_llm=True,
        raise_on_error=True,
        lifecycle_locked=True,
    )


@pytest.mark.parametrize(
    ("key", "value_type", "invalid", "example"),
    [
        ("tags", "array", "[赵六]", "tags='[\"tag\"]'"),
        ("filter", "object", "{kind:decision}", 'filter=\'{"key":"value"}\''),
    ],
)
def test_invalid_json_arguments_explain_and_validate_correct_quoting(
    key,
    value_type,
    invalid,
    example,
):
    schema = {
        "properties": {key: {"type": value_type}},
        "required": [key],
    }
    with pytest.raises(ValueError) as exc_info:
        _validate_reme_action_kwargs("search", schema, {key: invalid})
    assert example in str(exc_info.value)
    corrected = parse_kwargs(*shlex.split(example))
    _validate_reme_action_kwargs("search", schema, corrected)


@pytest.mark.asyncio
async def test_run_action_routes_host_managed_embedding_actions() -> None:
    manager = _manager_with_jobs(
        {
            "reindex": _job(
                parameters={
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["all", "bm25", "embedding"],
                        },
                    },
                },
            ),
        },
    )
    embedding = SimpleNamespace(
        rebuild_index=AsyncMock(
            return_value=SimpleNamespace(success=True, answer="rebuilt"),
        ),
        undo_reindex=AsyncMock(return_value={"model_name": "indexed"}),
    )
    manager._embedding_service = lambda: embedding

    rebuilt = await manager.run_action("reindex", scope="embedding")
    restored = await manager.run_action("undo_reindex")

    assert rebuilt.answer == "rebuilt"
    assert restored.success is True
    assert restored.answer == {"model_name": "indexed"}
    embedding.rebuild_index.assert_awaited_once_with("embedding")
    embedding.undo_reindex.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_host_maintenance_conflict_does_not_wait_for_lease() -> None:
    manager = _manager_with_jobs(
        {
            "reindex": _job(
                parameters={
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["all", "bm25", "embedding", "tag"],
                        },
                    },
                },
            ),
        },
    )
    lease_entered = asyncio.Event()
    release_lease = asyncio.Event()
    lease_calls = 0

    @asynccontextmanager
    async def lease():
        nonlocal lease_calls
        lease_calls += 1
        if lease_calls == 1:
            lease_entered.set()
            await release_lease.wait()
        yield

    manager._reme_job_lease = lease
    embedding = SimpleNamespace(
        rebuild_index=AsyncMock(
            return_value=SimpleNamespace(success=True, answer="rebuilt"),
        ),
        undo_reindex=AsyncMock(return_value={"model_name": "indexed"}),
    )
    manager._embedding_service = lambda: embedding

    first = asyncio.create_task(manager.run_action("reindex", scope="all"))
    await lease_entered.wait()
    with pytest.raises(MemoryReindexConflictError):
        await asyncio.wait_for(
            manager.run_action("reindex", scope="tag"),
            timeout=0.05,
        )

    release_lease.set()
    completed = await first
    assert completed.answer == "rebuilt"
    embedding.rebuild_index.assert_awaited_once_with("all")


@pytest.mark.asyncio
async def test_host_maintenance_rejects_concurrent_reindex_and_undo() -> None:
    manager = _manager_with_jobs(
        {
            "reindex": _job(
                parameters={
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["all", "bm25", "embedding", "tag"],
                        },
                    },
                },
            ),
        },
    )
    started = asyncio.Event()
    release = asyncio.Event()

    async def rebuild(scope):
        started.set()
        await release.wait()
        return SimpleNamespace(success=True, answer=scope)

    embedding = SimpleNamespace(
        rebuild_index=AsyncMock(side_effect=rebuild),
        undo_reindex=AsyncMock(return_value={"model_name": "indexed"}),
    )
    manager._embedding_service = lambda: embedding

    first = asyncio.create_task(manager.run_action("reindex", scope="tag"))
    await started.wait()

    with pytest.raises(MemoryReindexConflictError):
        await asyncio.wait_for(
            manager.run_action("reindex", scope="embedding"),
            timeout=0.05,
        )
    with pytest.raises(MemoryReindexConflictError):
        await asyncio.wait_for(
            manager.run_action("undo_reindex"),
            timeout=0.05,
        )
    assert manager.is_reindexing is True
    embedding.rebuild_index.assert_awaited_once_with("tag")
    embedding.undo_reindex.assert_not_awaited()

    release.set()
    completed = await first
    assert completed.answer == "tag"
    assert manager.is_reindexing is False

    restored = await manager.run_action("undo_reindex")
    assert restored.success is True
    embedding.undo_reindex.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_reindex_guard_rejects_active_state() -> None:
    manager = _manager_with_jobs({})
    manager._reindex_active = True

    with pytest.raises(MemoryReindexConflictError) as exc_info:
        async with manager._reindex_maintenance_guard():
            pass

    assert str(exc_info.value) == (
        "Memory index maintenance is already running"
    )
    assert manager._reindex_active is True


@pytest.mark.asyncio
async def test_reindex_guard_releases_active_on_exit() -> None:
    manager = _manager_with_jobs({})
    manager._reindex_active = False

    async with manager._reindex_maintenance_guard():
        assert manager._reindex_active is True

    assert manager._reindex_active is False


@pytest.mark.asyncio
async def test_host_maintenance_releases_guard_after_cancellation() -> None:
    manager = _manager_with_jobs(
        {
            "reindex": _job(
                parameters={
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["all", "bm25", "embedding", "tag"],
                        },
                    },
                },
            ),
        },
    )
    started = asyncio.Event()
    release = asyncio.Event()

    async def rebuild(scope):
        started.set()
        await release.wait()
        return SimpleNamespace(success=True, answer=scope)

    embedding = SimpleNamespace(
        rebuild_index=AsyncMock(side_effect=rebuild),
        undo_reindex=AsyncMock(return_value={"model_name": "indexed"}),
    )
    manager._embedding_service = lambda: embedding

    first = asyncio.create_task(manager.run_action("reindex", scope="tag"))
    await started.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert manager.is_reindexing is False

    embedding.rebuild_index = AsyncMock(
        return_value=SimpleNamespace(success=True, answer="retried"),
    )
    retried = await manager.run_action("reindex", scope="tag")
    assert retried.answer == "retried"
