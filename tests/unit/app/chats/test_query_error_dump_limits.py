# -*- coding: utf-8 -*-
# pylint: disable=protected-access,redefined-outer-name,unused-argument
"""Tests for the bounded content and retention of query error dumps."""

from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace

import pytest

from qwenpaw.app.chats import query_error_dump as dump_mod
from qwenpaw.hooks.error.error_hook import ErrorNormalizeHook
from qwenpaw.schemas import AgentRequest


@pytest.fixture(autouse=True)
def reset_dump_state(monkeypatch):
    """Keep every test independent from the ambient dump configuration."""
    monkeypatch.delenv("QWENPAW_QUERY_ERROR_DUMP_DIR", raising=False)


@pytest.fixture()
def dump_dir(monkeypatch, tmp_path):
    """Point the dump directory and tempfile fallback at a test directory."""
    target = tmp_path / "dumps"
    target.mkdir()
    monkeypatch.setenv("QWENPAW_QUERY_ERROR_DUMP_DIR", str(target))
    monkeypatch.setattr(dump_mod.tempfile, "gettempdir", lambda: str(target))
    return target


def _write_dump(message="boom", request=None, model_name=None):
    """Write one dump and return its path."""
    try:
        raise ValueError(message)
    except ValueError as caught:
        return dump_mod.write_query_error_dump(
            request,
            caught,
            model_name=model_name,
        )


def _make_dump(directory, name, size=10, age_seconds=0.0):
    """Create a fake dump on disk with a controllable mtime and size."""
    path = directory / f"qwenpaw_query_error_{name}.json"
    path.write_bytes(b"x" * size)
    if age_seconds:
        stamp = time.time() - age_seconds
        os.utime(path, (stamp, stamp))
    return path


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _dumps(directory):
    return list(directory.glob("qwenpaw_query_error_*.json"))


class TestConfiguredDirectory:
    def test_dump_lands_in_the_configured_directory(
        self,
        monkeypatch,
        tmp_path,
    ):
        target = tmp_path / "nested" / "dumps"
        monkeypatch.setenv("QWENPAW_QUERY_ERROR_DUMP_DIR", str(target))

        path = _write_dump()

        assert os.path.dirname(path) == str(target)

    def test_unusable_directory_falls_back_to_temp(
        self,
        monkeypatch,
        tmp_path,
    ):
        fallback = tmp_path / "fallback"
        fallback.mkdir()
        blocker = tmp_path / "blocked"
        blocker.write_text("not a directory", encoding="utf-8")

        monkeypatch.setenv("QWENPAW_QUERY_ERROR_DUMP_DIR", str(blocker / "x"))
        monkeypatch.setattr(
            dump_mod.tempfile,
            "gettempdir",
            lambda: str(fallback),
        )

        path = _write_dump()

        assert os.path.dirname(path) == str(fallback)


class TestRetention:
    def test_file_count_limit_keeps_the_newest(self, dump_dir):
        for index in range(dump_mod._MAX_FILES + 2):
            _make_dump(dump_dir, f"old{index}", age_seconds=1000 - index)

        newest = _write_dump()

        remaining = _dumps(dump_dir)
        assert len(remaining) == dump_mod._MAX_FILES
        assert newest in [str(path) for path in remaining]

    def test_total_size_limit_removes_oldest_first(
        self,
        dump_dir,
        monkeypatch,
    ):
        monkeypatch.setattr(dump_mod, "_MAX_TOTAL_BYTES", 1024**2)
        old = _make_dump(
            dump_dir,
            "old",
            size=700 * 1024,
            age_seconds=600,
        )
        recent = _make_dump(
            dump_dir,
            "recent",
            size=700 * 1024,
            age_seconds=60,
        )

        _write_dump()

        assert not old.exists()
        assert recent.exists()

    def test_unrelated_temp_files_are_never_removed(
        self,
        dump_dir,
        monkeypatch,
    ):
        monkeypatch.setattr(dump_mod, "_MAX_FILES", 1)
        unrelated = dump_dir / "someone_elses_file.json"
        unrelated.write_text("{}", encoding="utf-8")
        lookalike = dump_dir / "notes_qwenpaw_query_error_.json"
        lookalike.write_text("{}", encoding="utf-8")
        _make_dump(dump_dir, "old", age_seconds=90)

        _write_dump()

        assert unrelated.exists()
        assert lookalike.exists()

    def test_new_dump_counts_first_when_others_look_newer(
        self,
        dump_dir,
        monkeypatch,
    ):
        monkeypatch.setattr(dump_mod, "_MAX_FILES", 2)
        for name in ("skewed_a", "skewed_b"):
            _make_dump(dump_dir, name, age_seconds=-3600)

        newest = _write_dump()

        remaining = _dumps(dump_dir)
        assert len(remaining) == 2
        assert newest in [str(path) for path in remaining]


class TestEveryFailureGetsItsOwnDump:
    def test_users_sharing_a_session_get_their_own_dump(self, dump_dir):
        alice = SimpleNamespace(session_id="group-1", user_id="alice")
        bob = SimpleNamespace(session_id="group-1", user_id="bob")

        alice_path = _write_dump(request=alice)
        bob_path = _write_dump(request=bob)

        assert alice_path != bob_path
        assert len(_dumps(dump_dir)) == 2
        assert _read(alice_path)["request_info"]["user_id"] == "alice"
        assert _read(bob_path)["request_info"]["user_id"] == "bob"


class TestRecordContents:
    def _request(self, text="private message text"):
        return AgentRequest(
            session_id="cron:daily",
            user_id="cron",
            input=[
                {
                    "role": "user",
                    "type": "message",
                    "content": [{"type": "text", "text": text}],
                },
            ],
            channel="console",
            session_source="cron",
        )

    def test_message_content_is_left_out(self, dump_dir):
        path = _write_dump(request=self._request())

        payload = _read(path)
        assert "input" not in payload["request"]
        assert payload["request"]["session_source"] == "cron"
        assert payload["request_info"] == {
            "session_id": "cron:daily",
            "user_id": "cron",
            "channel": "console",
        }
        assert "truncated" not in payload
        with open(path, encoding="utf-8") as handle:
            assert "private message text" not in handle.read()

    def test_long_message_and_identifiers_are_clipped(self, dump_dir):
        huge = "界" * (1024**2)
        request = SimpleNamespace(session_id=huge, body=huge)

        path = _write_dump(message=huge, request=request, model_name=huge)

        payload = _read(path)
        assert os.path.getsize(path) < 64 * 1024
        assert payload["exception_type"] == "ValueError"
        message = payload["exception_message"].encode("utf-8")
        assert dump_mod._MESSAGE_BYTES - 3 < len(message)
        assert len(message) <= dump_mod._MESSAGE_BYTES
        # 256 bytes hold 85 three-byte characters; the split one is dropped.
        assert payload["request_info"]["session_id"] == huge[:85]
        assert payload["model_name"] == huge[:85]
        assert payload["request"]["_bytes"] > dump_mod._REQUEST_MAX_BYTES
        trace = payload["trace"].encode("utf-8")
        assert len(trace) <= dump_mod._TRACE_TAIL_BYTES
        assert payload["request"]["_omitted"]
        assert payload["truncated"] is True

    def test_long_traceback_keeps_its_tail(self, dump_dir, monkeypatch):
        monkeypatch.setattr(dump_mod, "_TRACE_TAIL_BYTES", 200)
        try:
            raise ValueError("deep failure")
        except ValueError as caught:
            saved = caught

        # Written after the except block: the trace comes from the
        # exception itself, not from the exception being handled.
        path = dump_mod.write_query_error_dump(None, saved)

        payload = _read(path)
        assert len(payload["trace"].encode("utf-8")) == 200
        assert payload["trace"].rstrip().endswith("ValueError: deep failure")
        assert payload["truncated"] is True


class TestErrorHook:
    def test_hook_writes_a_dump_without_reading_agent_state(self, dump_dir):
        calls = []

        class Agent:
            model = SimpleNamespace(model_name="qwen3.8-max")

            def state_dict(self):
                calls.append(True)
                return {"history": "x" * 1024}

        try:
            raise ConnectionError("Connection error.")
        except ConnectionError as caught:
            error = caught
        ctx = SimpleNamespace(
            error=error,
            agent=Agent(),
            request=SimpleNamespace(session_id="s", user_id="u"),
            extras={},
        )

        asyncio.run(ErrorNormalizeHook().run(ctx))

        assert calls == []
        paths = _dumps(dump_dir)
        assert len(paths) == 1
        assert f"[dump: {paths[0]}]" in ctx.extras["_error_text"]
        payload = _read(paths[0])
        assert payload["model_name"] == "qwen3.8-max"
        assert "agent_state" not in payload


class TestFailureHandling:
    def test_failed_write_leaves_no_partial_file(
        self,
        dump_dir,
        monkeypatch,
    ):
        def deny(*args, **kwargs):
            raise TypeError("not serializable")

        monkeypatch.setattr(dump_mod.json, "dump", deny)

        assert _write_dump() is None
        assert list(dump_dir.iterdir()) == []

    def test_prune_failure_does_not_lose_the_dump(
        self,
        dump_dir,
        monkeypatch,
    ):
        def explode(*args, **kwargs):
            raise RuntimeError("cannot scan")

        monkeypatch.setattr(dump_mod.os, "scandir", explode)

        path = _write_dump()

        assert os.path.isfile(path)
