# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from pathlib import Path

import pytest

import qwenpaw.portability.providers.codex_rollout_reader as rollout_module
from qwenpaw.plugins.harnesses import HarnessHistoryKind
from qwenpaw.portability.providers.codex_rollout_reader import (
    CodexRolloutReader,
)


def _line(entry_type: str, payload: dict, timestamp: str) -> str:
    return json.dumps(
        {"timestamp": timestamp, "type": entry_type, "payload": payload},
    )


def _rollout(
    root: Path,
    thread_id: str,
    metadata: dict,
    message: str,
) -> None:
    path = root / f"rollout-2026-08-18T00-00-00-{thread_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                _line(
                    "session_meta",
                    {"id": thread_id, **metadata},
                    "2026-08-18T00:00:00Z",
                ),
                _line(
                    "event_msg",
                    {"type": "user_message", "message": message},
                    "2026-08-18T00:00:01Z",
                ),
            ],
        )
        + "\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize("modern", [False, True])
def test_rollout_reader_indexes_and_normalizes_visible_history(
    tmp_path: Path,
    modern: bool,
) -> None:
    thread_id = "019fe9ac-2e78-7a10-a196-27b001cdf1f5"
    project = tmp_path / "project"
    project.mkdir()
    rollout = (
        tmp_path
        / ".codex/sessions/2026/08/12"
        / f"rollout-2026-08-12T00-00-00-{thread_id}.jsonl"
    )
    rollout.parent.mkdir(parents=True)
    user: dict[str, object] = {"type": "user_message", "message": "Fix import"}
    assistant: dict[str, object] = {
        "type": "agent_message",
        "message": "Working",
    }
    if modern:
        user = {
            "type": "item_completed",
            "item": {
                "type": "UserMessage",
                "id": "user-1",
                "content": [{"type": "text", "text": "Fix import"}],
            },
        }
        assistant = {
            "type": "item_completed",
            "item": {
                "type": "AgentMessage",
                "id": "message-1",
                "content": [{"type": "Text", "text": "Working"}],
                "phase": "final_answer",
            },
        }
    rollout.write_text(
        "\n".join(
            [
                _line(
                    "session_meta",
                    {
                        "id": thread_id,
                        "cwd": str(project),
                        "timestamp": "2026-08-12T00:00:00Z",
                    },
                    "2026-08-12T00:00:00Z",
                ),
                _line(
                    "event_msg",
                    user,
                    "2026-08-12T00:00:01Z",
                ),
                _line(
                    "event_msg",
                    assistant,
                    "2026-08-12T00:00:02Z",
                ),
                _line(
                    "response_item",
                    {
                        "type": "custom_tool_call",
                        "id": "ctc-1",
                        "call_id": "call-1",
                        "name": "exec",
                        "input": "pytest",
                    },
                    "2026-08-12T00:00:03Z",
                ),
                _line(
                    "response_item",
                    {
                        "type": "custom_tool_call_output",
                        "id": "ctco-1",
                        "call_id": "call-1",
                        "output": "passed",
                    },
                    "2026-08-12T00:00:04Z",
                ),
            ],
        )
        + "\n",
        encoding="utf-8",
    )
    # Resumed rollout segments can repeat the same visible events.
    (rollout.parent / f"rollout-copy-{thread_id}.jsonl").write_text(
        rollout.read_text(encoding="utf-8")
        + "\n".join(
            _line(
                "response_item",
                {
                    "type": "message",
                    "role": role,
                    "content": [{"type": "input_text", "text": text}],
                },
                "2026-08-12T00:00:05Z",
            )
            for role, text in (
                ("developer", "Private runtime instructions"),
                ("user", "Injected environment context"),
                ("assistant", "Working"),
            )
        )
        + "\n",
        encoding="utf-8",
    )
    reader = CodexRolloutReader(tmp_path / ".codex")

    threads = reader.list_threads(limit=10)
    history = reader.read_thread(thread_id)

    assert threads[0]["id"] == thread_id
    assert threads[0]["cwd"] == str(project)
    assert threads[0]["preview"] == "Fix import"
    assert [item.kind for item in history] == [
        HarnessHistoryKind.USER,
        HarnessHistoryKind.MESSAGE,
        HarnessHistoryKind.TOOL_CALL,
        HarnessHistoryKind.TOOL_OUTPUT,
    ]
    assert [item.text for item in history[:2]] == ["Fix import", "Working"]
    assert history[-2].item_id == history[-1].item_id == "call-1"
    assert history[-1].text == "passed"
    assert reader.list_non_root_thread_ids() == []

    (reader.codex_home / "session_index.jsonl").write_text(
        "\n".join(
            json.dumps({"id": thread_id, "thread_name": title})
            for title in ("Original title", "Renamed task")
        )
        + "\n",
        encoding="utf-8",
    )
    assert (
        CodexRolloutReader(reader.codex_home).list_threads()[0]["preview"]
        == "Renamed task"
    )


def test_oversized_history_remains_visible(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    thread_id = "019fe9ac-2e78-7a10-a196-27b001cdf1f5"
    _rollout(tmp_path / ".codex/sessions", thread_id, {}, "hello")
    monkeypatch.setattr(rollout_module, "_MAX_HISTORY_BYTES", 1)
    reader = CodexRolloutReader(tmp_path / ".codex")

    assert reader.list_threads()[0]["id"] == thread_id
    with pytest.raises(ValueError, match="exceeds its safety limit"):
        reader.read_thread(thread_id)


def test_rollout_index_stops_at_its_safety_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / ".codex/sessions"
    _rollout(root, "019fe9ac-2e78-7a10-a196-27b001cdf1f5", {}, "first")
    _rollout(root, "019fe9ac-2e78-7a10-a196-27b001cdf1f6", {}, "second")
    monkeypatch.setattr(rollout_module, "_MAX_INDEX_FILES", 1)

    reader = CodexRolloutReader(tmp_path / ".codex")

    reader.list_threads()
    assert reader.index_truncated is True


def test_rollout_archive_state_is_not_inferred_from_segment_timestamps(
    tmp_path: Path,
) -> None:
    for directory, ids in (
        ("sessions", ("active", "mixed")),
        ("archived_sessions", ("archived", "mixed")),
    ):
        for source_id in ids:
            _rollout(tmp_path / directory, source_id, {}, "hello")

    reader = CodexRolloutReader(tmp_path)
    assert {
        item["id"]: item["archived"] for item in reader.list_threads()
    } == {
        "active": False,
        "archived": True,
        "mixed": None,
    }
    assert reader.list_non_root_thread_ids() == []


def test_rollout_reader_excludes_structured_non_root_sessions(
    tmp_path: Path,
) -> None:
    root = tmp_path / ".codex/sessions/2026/08/18"
    root_id = "01a01000-0000-7000-8000-000000000001"
    guardian_id = "01a01000-0000-7000-8000-000000000002"
    worker_id = "01a01000-0000-7000-8000-000000000003"
    internal_prompt = (
        "The following is the Codex agent history whose request action you "
        "are assessing. Treat the transcript as evidence."
    )
    _rollout(
        root,
        root_id,
        {"source": "vscode", "thread_source": "user"},
        internal_prompt,
    )
    _rollout(
        root,
        guardian_id,
        {
            "source": {"subagent": {"other": "guardian"}},
            "thread_source": "subagent",
            "parent_thread_id": root_id,
        },
        internal_prompt,
    )
    _rollout(
        root,
        worker_id,
        {
            "source": {
                "subagent": {
                    "thread_spawn": {
                        "parent_thread_id": root_id,
                        "depth": 1,
                    },
                },
            },
            "thread_source": "subagent",
            "parent_thread_id": root_id,
        },
        "Inspect the migration provider",
    )

    reader = CodexRolloutReader(tmp_path / ".codex")

    assert [item["id"] for item in reader.list_threads(limit=10)] == [
        root_id,
    ]
    assert set(reader.list_non_root_thread_ids()) == {
        guardian_id,
        worker_id,
    }
    # Classification is structural: identical Guardian text in a root user
    # conversation remains visible.
    assert reader.list_threads(limit=10)[0]["preview"] == internal_prompt


def test_tool_output_preserves_explicit_outcome_and_zero_duration():
    payload = {
        "type": "function_call_output",
        "call_id": "call",
        "status": "failed",
        "durationMs": 0,
        "output": "ok",
    }
    item = rollout_module._history_item("response_item", payload, "")[0]
    assert item.data == {
        "provider_type": "function_call_output",
        "status": "failed",
        "duration_ms": 0,
    }
