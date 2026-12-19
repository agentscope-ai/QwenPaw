# -*- coding: utf-8 -*-
"""Unit tests for the reranker history service fingerprint."""

import json
import secrets
from pathlib import Path

import pytest

from qwenpaw.agents.memory import reranker_history as module
from qwenpaw.agents.memory.reranker_history import service_fingerprint
from qwenpaw.config.config import RerankerConfig

# Generated per run: the fingerprint tests only need a value that must never
# appear in the digest or on disk, so nothing credential-like is committed.
_TEST_API_KEY = f"probe-{secrets.token_hex(12)}"


def _config(**overrides) -> RerankerConfig:
    values = {
        "enabled": True,
        "api_key": _TEST_API_KEY,
        "base_url": "https://api.example.com/v1/",
        "model_name": "test-reranker",
        "timeout": 10.0,
    }
    values.update(overrides)
    return RerankerConfig(**values)


def test_fingerprint_is_an_opaque_digest() -> None:
    fingerprint = service_fingerprint(_config())

    assert fingerprint.startswith("sha256:")
    assert len(fingerprint) == len("sha256:") + 64
    # The credential and host must not be recoverable from the key.
    assert _TEST_API_KEY not in fingerprint
    assert "api.example.com" not in fingerprint


def test_fingerprint_normalizes_trailing_slash() -> None:
    assert service_fingerprint(_config()) == service_fingerprint(
        _config(base_url="https://api.example.com/v1"),
    )


def test_fingerprint_changes_when_service_fields_change() -> None:
    baseline = service_fingerprint(_config())

    assert service_fingerprint(_config(api_key="other")) != baseline
    assert service_fingerprint(_config(model_name="other")) != baseline
    assert service_fingerprint(_config(timeout=5.0)) != baseline


def test_fingerprint_preserves_fractional_timeout() -> None:
    """A fractional timeout must not be truncated, so history stays reachable
    after a refresh and different timeouts stay different services."""
    assert service_fingerprint(_config(timeout=1.5)) != service_fingerprint(
        _config(timeout=1),
    )
    assert service_fingerprint(_config(timeout=1.5)) != service_fingerprint(
        _config(timeout=2),
    )
    assert service_fingerprint(_config(timeout=1.50)) == service_fingerprint(
        _config(timeout=1.5),
    )


# Fingerprint contract pin: the canonical array for this fixture must keep
# producing this digest. The console no longer hashes (history lookup is
# server-side), so this guards the backend's own normalization from drift.
GOLDEN_DIGEST = (
    "sha256:141b3dd720b233ef5706bf153260cca3ba2c82084715fd868518b9882c05a7cf"
)


def test_fingerprint_matches_golden_digest() -> None:
    assert (
        service_fingerprint(
            RerankerConfig(
                enabled=True,
                base_url="https://fixture.example/v1",
                api_key="",
                model_name="fixture-model",
                timeout=10.0,
            ),
        )
        == GOLDEN_DIGEST
    )


def test_fingerprint_ignores_form_only_fields() -> None:
    baseline = service_fingerprint(_config())

    assert service_fingerprint(_config(candidate_multiplier=5)) == baseline


def test_canonical_timeout_contract() -> None:
    assert module._canonical_timeout(10) == "10"
    assert module._canonical_timeout(10.0) == "10"
    assert module._canonical_timeout(1.5) == "1.5"
    assert module._canonical_timeout("1.5") == "1.5"
    assert module._canonical_timeout(None) == "0"
    assert module._canonical_timeout(float("nan")) == "0"


def _point_history_at(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "reranker_history.json"
    monkeypatch.setattr(module, "_history_path", lambda: path)
    return path


def test_load_drops_legacy_plaintext_keys(tmp_path, monkeypatch) -> None:
    """Legacy keys embedded the API key; reading must purge them so the
    credential does not survive on disk."""
    path = _point_history_at(tmp_path, monkeypatch)
    legacy_key = json.dumps(
        ["https://api.example.com/v1", _TEST_API_KEY, "m", 10],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    current_key = service_fingerprint(_config())
    path.write_text(
        json.dumps(
            {
                legacy_key: [{"ts": 1, "latency_ms": 1, "precision": 1.0}],
                current_key: [{"ts": 2, "latency_ms": 2, "precision": 0.5}],
            },
        ),
        encoding="utf-8",
    )

    history = module.get_history(current_key)

    assert [record.ts for record in history] == [2]
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert list(persisted) == [current_key]
    assert _TEST_API_KEY not in path.read_text(encoding="utf-8")


def test_load_drops_malformed_series(tmp_path, monkeypatch) -> None:
    path = _point_history_at(tmp_path, monkeypatch)
    current_key = service_fingerprint(_config())
    path.write_text(
        json.dumps(
            {
                current_key: "not-a-list",
                "sha256:" + "b" * 64: [{"ts": 1}],
            },
        ),
        encoding="utf-8",
    )

    assert module.get_history(current_key) == []
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert list(persisted) == ["sha256:" + "b" * 64]


def test_read_failure_preserves_the_original_history_file(
    tmp_path,
    monkeypatch,
) -> None:
    path = _point_history_at(tmp_path, monkeypatch)
    original = b'{"broken": \xff}'
    path.write_bytes(original)

    with pytest.raises(UnicodeDecodeError):
        module.get_history(service_fingerprint(_config()))

    assert path.read_bytes() == original


def test_invalid_json_is_not_treated_as_empty_history(
    tmp_path,
    monkeypatch,
) -> None:
    path = _point_history_at(tmp_path, monkeypatch)
    original = b"{not-json"
    path.write_bytes(original)

    with pytest.raises(json.JSONDecodeError):
        module.get_history(service_fingerprint(_config()))

    assert path.read_bytes() == original


def test_get_history_skips_malformed_records(tmp_path, monkeypatch) -> None:
    """A null or non-numeric entry keeps the rest of the series usable."""
    path = _point_history_at(tmp_path, monkeypatch)
    fingerprint = service_fingerprint(_config())
    path.write_text(
        json.dumps(
            {
                fingerprint: [
                    None,
                    {"ts": 1, "precision": 0.5},
                    {"ts": "not-a-number"},
                    {"ts": 2, "latency_ms": "not-an-int"},
                    {"ts": 3, "precision": "bad"},
                    "garbage",
                ],
            },
        ),
        encoding="utf-8",
    )

    history = module.get_history(fingerprint)

    assert [record.ts for record in history] == [1]


def test_append_record_filters_existing_malformed_entries(
    tmp_path,
    monkeypatch,
) -> None:
    """Appending to a series containing null or invalid entries must sanitize
    them through the same validation path as get_history."""
    path = _point_history_at(tmp_path, monkeypatch)
    fingerprint = service_fingerprint(_config())
    path.write_text(
        json.dumps(
            {
                fingerprint: [
                    None,
                    {"ts": 1, "precision": 0.5},
                    {"ts": "bad"},
                    {"ts": 2, "latency_ms": "bad"},
                ],
            },
        ),
        encoding="utf-8",
    )

    returned = module.append_record(
        fingerprint,
        module.make_record(
            latency_ms=15,
            precision=1.0,
            correct_count=5,
            total=5,
        ),
    )

    assert len(returned) == 2
    assert returned[0].ts == 1
    assert returned[1].precision == 1.0
    persisted = json.loads(path.read_text(encoding="utf-8"))[fingerprint]
    assert len(persisted) == 2
    assert all(isinstance(item, dict) for item in persisted)


def test_append_record_rejects_invalid_record(tmp_path, monkeypatch) -> None:
    _point_history_at(tmp_path, monkeypatch)
    fingerprint = service_fingerprint(_config())

    with pytest.raises(ValueError, match="Invalid reranker history record"):
        module.append_record(fingerprint, {"ts": "not-a-number"})


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "garbage",
        {"ts": True},
        {"ts": float("nan")},
        {"ts": float("inf")},
        {"ts": 1, "latency_ms": True},
        {"ts": 1, "latency_ms": -1},
        {"ts": 1, "latency_ms": "5"},
        {"ts": 1, "precision": True},
        {"ts": 1, "precision": float("nan")},
        {"ts": 1, "precision": float("inf")},
        {"ts": 1, "precision": -0.1},
        {"ts": 1, "precision": 1.1},
        {"ts": 1, "correct_count": -1},
        {"ts": 1, "correct_count": "2"},
        {"ts": 1, "total": -1},
        {"ts": 1, "total": None},
    ],
)
def test_parse_history_record_rejects_malformed_shapes(raw) -> None:
    assert module.parse_history_record(raw) is None


def test_get_history_returns_empty_for_non_positive_limit(
    tmp_path,
    monkeypatch,
) -> None:
    _point_history_at(tmp_path, monkeypatch)
    fingerprint = service_fingerprint(_config())
    module.append_record(fingerprint, {"ts": 1})

    assert module.get_history(fingerprint, limit=0) == []
    assert module.get_history(fingerprint, limit=-5) == []


def test_write_creates_missing_parent_directory(tmp_path, monkeypatch) -> None:
    nested = tmp_path / "nested" / "dir" / "reranker_history.json"
    monkeypatch.setattr(module, "_history_path", lambda: nested)
    fingerprint = service_fingerprint(_config())

    returned = module.append_record(fingerprint, {"ts": 1})

    assert len(returned) == 1
    assert nested.exists()


def test_append_and_history_roundtrip(tmp_path, monkeypatch) -> None:
    _point_history_at(tmp_path, monkeypatch)
    fingerprint = service_fingerprint(_config())

    module.append_record(
        fingerprint,
        module.make_record(
            latency_ms=12,
            precision=1.0,
            correct_count=5,
            total=5,
        ),
    )

    history = module.get_history(fingerprint)
    assert len(history) == 1
    assert history[0].precision == 1.0
    assert history[0].correct_count == 5
    assert history[0].total == 5
    assert history[0].ts > 0


def test_history_is_capped(tmp_path, monkeypatch) -> None:
    _point_history_at(tmp_path, monkeypatch)
    fingerprint = service_fingerprint(_config())

    for _ in range(module._MAX_ENTRIES + 5):
        module.append_record(fingerprint, {"ts": 1})

    assert (
        len(module.get_history(fingerprint, limit=10_000))
        == module._MAX_ENTRIES
    )


@pytest.mark.parametrize(
    "key",
    ["not-a-digest", "sha256:short", "sha256:" + "z" * 64],
)
def test_is_current_key_rejects_other_shapes(key) -> None:
    assert module._is_current_key(key) is False
