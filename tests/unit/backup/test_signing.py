# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import zipfile

from qwenpaw.backup._utils.constants import META_FILE, PREFIX_CONFIG
from qwenpaw.backup._utils.signing import key as signing_key
from qwenpaw.backup._utils.signing.digest import (
    _assert_signed_fields_cover_model,
    verify_signature,
)
from qwenpaw.backup._utils.signing.resign import (
    replace_meta_with_local_signature,
)
from qwenpaw.backup.models import BackupMeta


def _reset_key_cache(monkeypatch, backup_dir):
    monkeypatch.setattr(signing_key, "BACKUP_DIR", backup_dir)
    monkeypatch.setattr(signing_key, "_cached_key", None)
    monkeypatch.setattr(signing_key, "_cached_mtime_ns", None)


def _write_backup(path, meta: BackupMeta) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(META_FILE, meta.model_dump_json())
        zf.writestr(
            PREFIX_CONFIG,
            json.dumps({"security": {"enabled": False}}),
        )
        zf.writestr("data/workspaces/a/agent.json", "{}")


def test_resign_writes_verifiable_local_signature(tmp_path, monkeypatch):
    _reset_key_cache(monkeypatch, tmp_path)
    src = tmp_path / "backup.zip"
    meta = BackupMeta(
        id="signed-test",
        name="Signed test",
        accepted_via_trust=False,
    )
    _write_backup(src, meta)

    signed_meta = replace_meta_with_local_signature(src, meta)

    assert signed_meta.signature
    with zipfile.ZipFile(src, "r") as zf:
        assert verify_signature(zf, signed_meta)
        tampered_meta = signed_meta.model_copy(update={"name": "tampered"})
        assert not verify_signature(zf, tampered_meta)


def test_signed_fields_cover_backup_meta_model():
    _assert_signed_fields_cover_model()


def test_previous_scope_signature_still_verifies(tmp_path, monkeypatch):
    _reset_key_cache(monkeypatch, tmp_path)
    (tmp_path / ".signing_key").write_text("00" * 32, encoding="ascii")
    archive = tmp_path / "legacy.zip"
    legacy_meta = {
        "id": "legacy-history",
        "name": "Legacy history backup",
        "description": "",
        "created_at": "2026-11-18T00:00:00Z",
        "version": "1",
        "scope": {
            "include_agents": True,
            "include_global_config": True,
            "include_secrets": False,
            "include_skill_pool": True,
        },
        "agent_count": 1,
        "qwenpaw_version": "2.3.0.post1",
        "system_info": {},
        # Calculated using the pre-change v1 signer and the fixed test key.
        "signature": "hmac-sha256-v1:"
        "a86d57fef3a243619de69ae7474cbf35fe6e61c9799efaa51d0f5ee26663aa78",
        "accepted_via_trust": False,
    }
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(META_FILE, json.dumps(legacy_meta))
        zf.writestr("data/workspaces/agent/sessions/one.json", "{}")

    with zipfile.ZipFile(archive) as zf:
        legacy = BackupMeta.model_validate_json(zf.read(META_FILE))
        assert legacy.scope.include_session_history is True
        assert verify_signature(zf, legacy)


def test_session_history_opt_out_is_part_of_signature(tmp_path, monkeypatch):
    _reset_key_cache(monkeypatch, tmp_path)
    archive = tmp_path / "backup.zip"
    meta = BackupMeta(name="No history")
    meta.scope.include_session_history = False
    _write_backup(archive, meta)
    replace_meta_with_local_signature(archive, meta)

    with zipfile.ZipFile(archive) as zf:
        signed = BackupMeta.model_validate_json(zf.read(META_FILE))
        assert signed.scope.include_session_history is False
        assert verify_signature(zf, signed)
        signed.scope.include_session_history = True
        assert not verify_signature(zf, signed)
