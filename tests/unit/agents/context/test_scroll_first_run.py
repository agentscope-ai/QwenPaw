# -*- coding: utf-8 -*-
# pylint: disable=too-few-public-methods,protected-access
"""Scroll uses the conversation-owned database for durable recall."""

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import qwenpaw.agents.context as context_mod
import qwenpaw.agents.context.scroll.manager as scroll_manager_mod
from qwenpaw.agents.context import build_scroll_components
from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog
from qwenpaw.config.config import LightContextConfig, ScrollContextConfig


class _DummyModel:
    """A stand-in model; scroll only stores it, never calls it at wiring."""


def _agent_config(strategy: str = "scroll") -> SimpleNamespace:
    lcc = LightContextConfig(strategy=strategy)
    return SimpleNamespace(running=SimpleNamespace(light_context_config=lcc))


def _build(workspace: Path):
    _seed_conversation(workspace)
    return build_scroll_components(
        agent_config=_agent_config(),
        workspace_dir=str(workspace),
        model=_DummyModel(),
        session_id="s1",
        agent_id="ag1",
    )


def _seed_conversation(workspace: Path) -> Path:
    catalog = TranscriptCatalog(workspace)
    try:
        catalog.write_runtime_state(
            session_id="s1",
            user_id="",
            channel="",
            state={"agent": {}},
        )
        storage_id = catalog.storage_id_for(
            session_id="s1",
            user_id="",
            channel="",
        )
        return workspace / "transcripts" / f"{storage_id}.db"
    finally:
        catalog.close()


def test_context_generation_isolates_recall_rows(tmp_path: Path):
    _seed_conversation(tmp_path)
    components = build_scroll_components(
        agent_config=_agent_config(),
        workspace_dir=str(tmp_path),
        model=_DummyModel(),
        session_id="s1",
        context_generation=2,
        agent_id="ag1",
    )
    assert components is not None
    manager = components.context_manager
    assert manager._session_id == "s1\x1fcontext:2"
    assert manager._archive_session_id == "s1"
    manager._history.close()


def _notice_records(caplog) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "DEFAULT context strategy" in r.msg
    ]


def test_removed_eviction_headline_settings_are_ignored():
    config = LightContextConfig(
        strategy="scroll",
        scroll_config={
            "summarize_unheadlined_evictions": True,
            "summarize_eviction_timeout_seconds": 45,
        },
    )
    assert not hasattr(
        config.scroll_config,
        "summarize_unheadlined_evictions",
    )
    assert not hasattr(
        config.scroll_config,
        "summarize_eviction_timeout_seconds",
    )


@pytest.mark.parametrize("shared", [False, True])
def test_summary_timeout_config_reaches_manager(tmp_path: Path, shared):
    from qwenpaw.agents.context.scroll.history import HistoryStore

    config = _agent_config()
    config.running.light_context_config.scroll_config = ScrollContextConfig(
        summary_model={"provider_id": "local", "model": "compact"},
        summary_fallback_to_conversation=True,
        summary_timeout_seconds=600,
    )
    # Exercise the same JSON round-trip as persisted agent configuration.
    config.running.light_context_config = (
        LightContextConfig.model_validate_json(
            config.running.light_context_config.model_dump_json(),
        )
    )
    db_path = _seed_conversation(tmp_path)
    supplied = HistoryStore(db_path) if shared else None
    components = None
    try:
        components = build_scroll_components(
            agent_config=config,
            workspace_dir=str(tmp_path),
            model=_DummyModel(),
            session_id="s1",
            agent_id="ag1",
            history_store=supplied,
        )
        assert components is not None
        manager = components.context_manager
        assert manager._summary_timeout_seconds == 600
        assert manager._summary_model.model == "compact"
        assert manager._summary_fallback_to_conversation is True
    finally:
        if components is not None:
            components.context_manager.close()
        if supplied is not None:
            supplied.close()


@pytest.mark.parametrize(
    "slot",
    [{}, {"model": "m"}, {"provider_id": "p", "model": "  "}],
)
def test_incomplete_summary_slot_is_not_a_default(slot):
    with pytest.raises(ValidationError, match="summary_model"):
        ScrollContextConfig(summary_model=slot)


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_summary_timeout_rejects_unbounded_or_invalid_values(timeout):
    with pytest.raises(ValidationError):
        ScrollContextConfig(summary_timeout_seconds=timeout)


@pytest.mark.usefixtures("capture_qwenpaw_logs")
def test_first_run_uses_conversation_database(tmp_path: Path, caplog):
    db = tmp_path / "history.db"
    assert not db.exists()

    with caplog.at_level(logging.WARNING, logger="qwenpaw.agents.context"):
        components = _build(tmp_path)
    assert components is not None
    assert not db.exists()
    assert _notice_records(caplog) == []


def test_wiring_reuses_the_same_conversation_db(tmp_path: Path, caplog):
    first = _build(tmp_path)
    assert first is not None
    path = first.context_manager._history.path
    first.context_manager._history.close()

    caplog.clear()  # drop the first run's notice; only watch the second
    with caplog.at_level(logging.WARNING, logger="qwenpaw.agents.context"):
        _build(tmp_path)
    second = _build(tmp_path)
    assert second is not None
    assert second.context_manager._history.path == path
    second.context_manager._history.close()


def _size_records(caplog) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "history_retention_days" in r.msg
    ]


@pytest.mark.usefixtures("capture_qwenpaw_logs")
def test_large_existing_db_warns_about_retention(tmp_path: Path, caplog):
    first = _build(tmp_path)
    assert first is not None
    db = first.context_manager._history.path
    first.context_manager._history.close()
    assert db.exists()

    # Drop the warn threshold below the tiny db so the next build trips it,
    # and clear the process-level dedupe set so the test is order-independent.
    monkey = db.stat().st_size - 1
    context_mod._DB_SIZE_WARNED.discard(str(db))
    orig = context_mod._DB_SIZE_WARN_BYTES
    context_mod._DB_SIZE_WARN_BYTES = monkey
    try:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="qwenpaw.agents.context"):
            _build(tmp_path)
            records = _size_records(caplog)
            assert len(records) == 1
            assert "history_retention_days" in records[0].getMessage()
            # Deduped: a second build in the same process does not re-warn.
            caplog.clear()
            _build(tmp_path)
            assert _size_records(caplog) == []
    finally:
        context_mod._DB_SIZE_WARN_BYTES = orig
        context_mod._DB_SIZE_WARNED.discard(str(db))


def test_no_notice_when_strategy_is_native(tmp_path: Path, caplog):
    with caplog.at_level(logging.WARNING, logger="qwenpaw.agents.context"):
        components = build_scroll_components(
            agent_config=_agent_config("native"),
            workspace_dir=str(tmp_path),
            model=_DummyModel(),
            session_id="s1",
            agent_id="ag1",
        )
    # Native is unaffected: nothing wired, no db, no notice.
    assert components is None
    assert not (tmp_path / "history.db").exists()
    assert _notice_records(caplog) == []


@pytest.mark.parametrize("shared", [False, True])
def test_wiring_failure_closes_only_owned_history_store(
    tmp_path: Path,
    monkeypatch,
    shared,
):
    from qwenpaw.agents.context.scroll.history import HistoryStore
    from qwenpaw.agents.context.scroll import repl

    histories = []
    path = _seed_conversation(tmp_path)
    supplied = HistoryStore(path) if shared else None
    manager_class = scroll_manager_mod.ScrollContextManager

    def track_manager(**kwargs):
        histories.append(kwargs["history"])
        return manager_class(**kwargs)

    def fail_tool(**_kwargs):
        raise RuntimeError("wiring failed")

    monkeypatch.setattr(
        scroll_manager_mod,
        "ScrollContextManager",
        track_manager,
    )
    monkeypatch.setattr(repl, "make_recall_history_python", fail_tool)

    try:
        components = build_scroll_components(
            agent_config=_agent_config(),
            workspace_dir=tmp_path,
            model=_DummyModel(),
            session_id="s1",
            history_store=supplied,
        )
        assert components is None
        assert len(histories) == 1
        assert histories[0].closed is (not shared)
    finally:
        if supplied is not None:
            assert supplied.close() is True


def test_invalid_history_path_falls_back_without_writing_outside_workspace(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    lcc = LightContextConfig()
    lcc.scroll_config.db_filename = f"invalid\0.db"
    agent_config = SimpleNamespace(
        running=SimpleNamespace(light_context_config=lcc),
    )

    components = build_scroll_components(
        agent_config=agent_config,
        workspace_dir=str(workspace),
        model=_DummyModel(),
        session_id="s1",
        agent_id="ag1",
    )

    assert components is None
    assert not (tmp_path / "outside.db").exists()
