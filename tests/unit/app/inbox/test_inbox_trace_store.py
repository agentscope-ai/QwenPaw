# -*- coding: utf-8 -*-
# pylint: disable=redefined-outer-name,protected-access,unused-argument
# pylint: disable=use-implicit-booleaness-not-comparison
"""Inbox execution details persisted by trace ID."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from qwenpaw.app import inbox_trace_store as trace_store


@pytest.fixture
def trace_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect module-level _TRACE_DIR to a tmp directory."""
    target = tmp_path / "inbox_traces"
    monkeypatch.setattr(trace_store, "_TRACE_DIR", target)
    return target


# ---------------------------------------------------------------------------
# create_trace
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_trace_writes_initial_payload(trace_dir: Path):
    await trace_store.create_trace("run-1", meta={"agent": "a"})
    path = trace_dir / "run-1.json"
    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["run_id"] == "run-1"
    assert data["status"] == "running"
    assert data["completed_at"] is None
    assert data["meta"] == {"agent": "a"}
    assert data["events"] == []
    assert isinstance(data["created_at"], float)


@pytest.mark.asyncio
async def test_create_trace_default_meta_is_empty_dict(trace_dir: Path):
    await trace_store.create_trace("run-2")
    data = json.loads((trace_dir / "run-2.json").read_text(encoding="utf-8"))
    assert data["meta"] == {}


# ---------------------------------------------------------------------------
# finalize_trace
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_finalize_trace_sets_status_and_completed_at(trace_dir: Path):
    await trace_store.create_trace("run-1")
    before = time.time()
    await trace_store.finalize_trace("run-1", status="success")
    data = json.loads((trace_dir / "run-1.json").read_text(encoding="utf-8"))
    assert data["status"] == "success"
    assert isinstance(data["completed_at"], float)
    assert data["completed_at"] >= before


@pytest.mark.asyncio
async def test_finalize_trace_records_error_message(trace_dir: Path):
    await trace_store.create_trace("run-1")
    await trace_store.finalize_trace("run-1", status="error", error="boom")
    data = json.loads((trace_dir / "run-1.json").read_text(encoding="utf-8"))
    assert data["status"] == "error"
    assert data["error"] == "boom"


@pytest.mark.asyncio
async def test_finalize_trace_without_error_keeps_field_absent(
    trace_dir: Path,
):
    await trace_store.create_trace("run-1")
    await trace_store.finalize_trace("run-1", status="success")
    data = json.loads((trace_dir / "run-1.json").read_text(encoding="utf-8"))
    assert "error" not in data


# ---------------------------------------------------------------------------
# get_trace
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_trace_returns_none_when_missing(trace_dir: Path):
    assert await trace_store.get_trace("ghost") is None


@pytest.mark.asyncio
async def test_trace_id_cannot_address_a_file_outside_store(trace_dir: Path):
    trace_dir.mkdir()
    neighbor = trace_dir.parent / "other.json"
    neighbor.write_text("{}", encoding="utf-8")
    assert await trace_store.get_trace("../other") is None
    assert not await trace_store.delete_trace("../other")
    assert neighbor.exists()


@pytest.mark.asyncio
async def test_get_trace_returns_payload(trace_dir: Path):
    await trace_store.create_trace("run-1", meta={"k": "v"})
    out = await trace_store.get_trace("run-1")
    assert out is not None
    assert out["run_id"] == "run-1"
    assert out["meta"] == {"k": "v"}


@pytest.mark.asyncio
async def test_get_trace_on_invalid_json_raises(trace_dir: Path):
    # _read_trace raises ValueError for non-dict JSON. get_trace forwards
    # that — callers must not silently swallow corrupted trace files.
    trace_dir.mkdir(parents=True, exist_ok=True)
    (trace_dir / "run-bad.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid trace file"):
        await trace_store.get_trace("run-bad")


# ---------------------------------------------------------------------------
# delete_trace
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_trace_returns_false_for_empty_id(trace_dir: Path):
    assert await trace_store.delete_trace("") is False


@pytest.mark.asyncio
async def test_delete_trace_returns_false_when_missing(trace_dir: Path):
    assert await trace_store.delete_trace("ghost") is False


@pytest.mark.asyncio
async def test_delete_trace_removes_file_and_returns_true(trace_dir: Path):
    await trace_store.create_trace("run-1")
    path = trace_dir / "run-1.json"
    assert path.exists()
    assert await trace_store.delete_trace("run-1") is True
    assert not path.exists()


@pytest.mark.asyncio
async def test_delete_trace_idempotent(trace_dir: Path):
    await trace_store.create_trace("run-1")
    assert await trace_store.delete_trace("run-1") is True
    assert await trace_store.delete_trace("run-1") is False


@pytest.mark.asyncio
async def test_legacy_trace_projects_assistant_text_only(trace_dir: Path):
    body = "☁️ 多云\n🌡️ 气温 23℃\n💧 湿度 78%"
    title = "⟦ 杭州天气查询｜完成 ⟧"
    original = f"{body}\n\n{title}"
    tool = {"type": "tool_result", "output": [{"type": "text", "text": title}]}
    entries = [
        {"role": "assistant", "content": original},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": f"<!-- {title} -->"},
                {"type": "text", "text": original},
                tool,
            ],
        },
        {"role": "user", "content": [{"type": "text", "text": title}]},
    ]
    path = trace_dir / "old.json"
    trace_dir.mkdir()
    raw = json.dumps({"events": [{"event": e} for e in entries]})
    path.write_text(raw, encoding="utf-8")
    trace = await trace_store.get_trace("old")
    plain, blocks, user = [e["event"] for e in trace["events"]]
    assert plain["content"] == body
    assert [b["text"] for b in blocks["content"][:2]] == ["", body]
    assert blocks["content"][2] == tool
    assert user == entries[2]
    assert path.read_text(encoding="utf-8") == raw
