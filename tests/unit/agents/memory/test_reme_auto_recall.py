# -*- coding: utf-8 -*-
"""ReMe-only automatic recall through the real turn cache."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.message import Msg, TextBlock

from qwenpaw.agents.memory import reme_light_memory_manager as reme
from qwenpaw.agents.memory.reme_config import _base_config
from qwenpaw.agents.middlewares import MemoryMiddleware
from qwenpaw.config.config import AutoMemorySearchConfig
from qwenpaw.constant import (
    EXTERNAL_USER_QUERY_MESSAGE_TAG,
    QWENPAW_MESSAGE_TAG_KEY,
)


@pytest.fixture
def manager(monkeypatch):
    instance = reme.ReMeLightMemoryManager.__new__(
        reme.ReMeLightMemoryManager,
    )
    instance.agent_id = "pilot"
    instance._get_reranker_config = AsyncMock(return_value=None)
    settings = {
        "enabled": True,
        "max_context_bytes": 1024,
        "skip_acknowledgements": True,
    }

    async def load(agent_id):
        assert agent_id == "pilot"
        config = AutoMemorySearchConfig(**settings)
        memory = SimpleNamespace(auto_memory_search_config=config)
        running = SimpleNamespace(reme_light_memory_config=memory)
        return SimpleNamespace(running=running)

    monkeypatch.setattr(reme, "load_agent_config_async", load)
    hits = [
        {
            "path": f"digest/{name}.md",
            "start_line": 5,
            "end_line": 6,
            "text": "地铁🚇" * 680,
        }
        for name in ("北站", "南站")
    ]
    response = SimpleNamespace(
        success=True,
        answer=reme.rebuild_search_answer_with_expansions(hits, {}),
        metadata={"results": hits},
    )
    instance._run_reme_job = AsyncMock(return_value=response)
    return instance, settings


def user(text):
    return Msg(
        name="user",
        role="user",
        content=[TextBlock(type="text", text=text)],
        metadata={QWENPAW_MESSAGE_TAG_KEY: EXTERNAL_USER_QUERY_MESSAGE_TAG},
    )


@pytest.mark.asyncio
async def test_recall_budget_and_cache_per_message(manager):
    memory, _ = manager
    middleware = MemoryMiddleware(memory_manager=memory)
    state = SimpleNamespace(
        context=[],
        summary=None,
        session_id="test",
        reply_id="r",
        middle_context={},
    )
    agent = SimpleNamespace(
        name="pilot",
        state=state,
        _context_manager=None,
        _request_context={"session_id": "test"},
    )
    observed = []

    async def record(messages, **_kwargs):
        observed.append(
            "".join(
                block.hint
                for msg in messages
                for block in msg.content
                if getattr(block, "hint", None)
            ),
        )

    for text, expected in (("可以", 0), ("地铁", 1), ("地铁", 2), ("OK!", 2)):
        state.context.append(user(text))
        for _ in range(2):
            await middleware.on_model_call(
                agent,
                {"messages": list(state.context)},
                record,
            )
            assert memory._run_reme_job.await_count == expected
        hint = observed[-1]
        assert hint == observed[-2]
        if text != "地铁":
            assert not hint
            continue
        assert "query: 地铁" in hint
        assert hint.endswith("context.)")
        assert len(hint.encode()) <= 1024
        assert "�" not in hint
        for source in ("北站", "南站"):
            assert f"digest/{source}.md:5-6" in hint
        assert hint.count("…") == 2


@pytest.mark.asyncio
async def test_opt_in_links_and_explicit_search(manager):
    memory, settings = manager
    jobs = _base_config()["jobs"]
    assert jobs["search"]["steps"][0]["expand_links"] is True
    assert jobs["auto_search"]["steps"][0]["expand_links"] is False
    assert jobs["auto_search"]["enable_serve"] is False
    response = memory._run_reme_job.return_value
    response.answer = "digest/北站.md:5-6\n地铁\n  → linked.md"
    await memory.auto_memory_search(user("可以换乘吗"))
    assert memory._run_reme_job.await_args.args == ("auto_search",)
    settings.update(expand_links=True, skip_acknowledgements=False)
    result = await memory.auto_memory_search(user("可以"))
    assert result["text"] == response.answer
    assert memory._run_reme_job.await_args.args == ("search",)
    settings.update(expand_links=False, skip_acknowledgements=True)
    explicit = await memory.memory_search(
        "可以",
        max_results=3,
        min_score=0.01,
        tags=["route"],
    )
    memory._run_reme_job.assert_awaited_with(
        "search",
        query="可以",
        limit=3,
        min_score=0.01,
        tags=["route"],
    )
    assert explicit.content[0].text == response.answer


@pytest.mark.asyncio
async def test_skip_when_wrapper_or_sources_cannot_fit(manager):
    memory, settings = manager
    settings["max_context_bytes"] = 100
    assert await memory.auto_memory_search(user("地铁")) is None
    memory._run_reme_job.assert_not_awaited()
    settings["max_context_bytes"] = 260
    assert await memory.auto_memory_search(user("地铁")) is None


@pytest.mark.asyncio
async def test_defaults_recall_even_short_queries(manager):
    memory, settings = manager
    settings.clear()
    settings["enabled"] = True
    result = await memory.auto_memory_search(user("可以"))
    assert "可以" in result["msg"][-1].content[0].hint
    assert memory._run_reme_job.await_args.args == ("auto_search",)


@pytest.mark.asyncio
async def test_bound_expanded_acknowledgement_and_preserve_manual(manager):
    memory, settings = manager
    settings.update(expand_links=True, skip_acknowledgements=False)
    response = memory._run_reme_job.return_value
    hits = response.metadata["results"]
    links = {
        hit["path"]: {
            "outlinks": [
                {
                    "path": f"digest/link-{i}.md",
                    "meta": {"description": "关联说明" * 140},
                    "anchors": [],
                }
                for i in range(8)
            ],
        }
        for hit in hits
    }
    expanded = reme.rebuild_search_answer_with_expansions(hits, links)
    response.answer = expanded
    response.metadata["link_expansion"] = links
    settings["max_context_bytes"] = 65536
    original = await memory.auto_memory_search(user("可以"))
    full = original["msg"][-1].content[0].hint
    assert 13000 < len(full) < 16000
    assert full.count("→") == 16
    settings["max_context_bytes"] = 1024
    capped = await memory.auto_memory_search(user("可以"))
    hint = capped["msg"][-1].content[0].hint
    assert len(hint.encode()) <= 1024
    assert "北站.md:5-6" in hint and "南站.md:5-6" in hint
    assert "关联说明" not in hint
    settings["skip_acknowledgements"] = True
    assert await memory.auto_memory_search(user("可以")) is None
    manual = await memory.memory_search("可以", max_results=2)
    assert manual.content[0].text == expanded
