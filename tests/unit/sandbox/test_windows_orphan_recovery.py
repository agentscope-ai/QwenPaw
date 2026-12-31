# -*- coding: utf-8 -*-
"""Standalone recovery uses the runtime's verified handles, never raw paths."""

import ctypes
import json
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def recovery(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[3] / "scripts"),
    )
    import cleanup_windows_sandbox as script

    helper = script._acl_helper()
    monkeypatch.setattr(script, "_acl_helper", lambda: helper)
    monkeypatch.setattr(
        script,
        "_delete_appcontainer_profile",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(helper, "matches_profile", lambda name, sid: True)
    monkeypatch.setattr(helper, "_remove_explicit", MagicMock())
    return script


@pytest.mark.parametrize("data", [b"{", b"[]", b"{}", b'{"sid":"fixture"}'])
def test_invalid_record_preserved(recovery, tmp_path, data):
    meta = tmp_path / "qwenpaw_123456abcdef.json"
    meta.write_bytes(data)
    recovery._cleanup_single_container(meta)
    assert meta.read_bytes() == data
    recovery._delete_appcontainer_profile.assert_not_called()


@pytest.mark.parametrize(
    "variant",
    ["legacy", "missing", "junction", "replacement", "valid"],
)
def test_standalone_identity_check(recovery, tmp_path, monkeypatch, variant):
    helper = recovery._acl_helper()
    meta = tmp_path / "qwenpaw_123456abcdef.json"
    paths = [str(tmp_path / "a"), str(tmp_path / "b")]
    handles = {path: object() for path in paths}
    ids = {path: "a" * 48 for path in paths}
    manifest = {"grant_paths": paths, "deny_paths": [], "file_ids": ids}
    if variant == "legacy":
        del manifest["file_ids"]
    data = {
        "container_name": meta.stem,
        "workspace_dir": paths[0],
        "sid": "fixture",
        "owner_pid": 123,
        "acl_pending": True,
        "acl_manifest": manifest,
    }
    original = json.dumps(data).encode()
    meta.write_bytes(original)

    def open_handle(path):
        if path == paths[1]:
            if variant == "missing":
                raise FileNotFoundError(path)
            if variant == "junction":
                raise OSError("target changed")
        return nullcontext(handles[path])

    def identify(handle):
        if handle is handles[paths[1]] and variant == "replacement":
            return "b" * 48
        return "a" * 48

    monkeypatch.setattr(helper, "_verified_acl_handle", open_handle)
    monkeypatch.setattr(helper, "_file_id", identify)
    recovery._cleanup_single_container(meta)
    if variant == "valid":
        assert not meta.exists()
        for handle in handles.values():
            helper._remove_explicit.assert_any_call(handle, "fixture")
    else:
        assert meta.read_bytes() == original
        helper._remove_explicit.assert_not_called()
        recovery._delete_appcontainer_profile.assert_not_called()


def test_orphan_mode_is_read_only(recovery, tmp_path, monkeypatch):
    audit = MagicMock()
    monkeypatch.setattr(recovery, "_list_orphans", audit)
    recovery._orphan_recovery(tmp_path, ["--list-orphans"])
    audit.assert_called_once_with(tmp_path)
    with pytest.raises(SystemExit):
        recovery._orphan_recovery(tmp_path, ["--list-orphans", "--apply"])
    recovery._acl_helper()._remove_explicit.assert_not_called()


def test_cleanup_uses_same_handle_and_skips_inherited(monkeypatch):
    from qwenpaw.sandbox import _appcontainer_acl as helper

    api = MagicMock()
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: api, raising=False)
    handle = object()
    entries = [
        ctypes.create_string_buffer(bytes([0, flags]), 32) for flags in (3, 19)
    ]

    def read(*args):
        assert args[0] is handle
        args[5]._obj.value = 1
        return 0

    def info(_acl, data, *_args):
        data[0] = len(entries)
        return True

    def ace(_acl, index, ptr):
        ptr._obj.value = ctypes.addressof(entries[index])
        return True

    api.GetSecurityInfo.side_effect = read
    api.GetAclInformation.side_effect = info
    api.GetAce.side_effect = ace
    api.SetSecurityInfo.return_value = 0
    helper._remove_explicit(handle, "fixture")
    api.DeleteAce.assert_called_once()
    assert api.DeleteAce.call_args.args[1] == 0
    assert api.SetSecurityInfo.call_args.args[0] is handle
    api.SetNamedSecurityInfoW.assert_not_called()


def test_file_identity_includes_volume_and_full_id(monkeypatch):
    from qwenpaw.sandbox import _appcontainer_acl as helper

    kernel = MagicMock()
    handle = object()
    identity = bytes(range(24))

    def read(target, kind, buf, size):
        assert target is handle
        assert (kind, size) == (18, 24)
        buf.raw = identity
        return True

    monkeypatch.setattr(helper, "_get_kernel32", lambda: kernel)
    kernel.GetFileInformationByHandleEx.side_effect = read
    assert helper._file_id(handle) == identity.hex()
    kernel.GetFileInformationByHandleEx.side_effect = None
    kernel.GetFileInformationByHandleEx.return_value = False
    with pytest.raises(OSError):
        helper._file_id(handle)


def test_standalone_respects_runtime_lease(recovery, tmp_path, monkeypatch):
    from qwenpaw.sandbox import _appcontainer_acl as runtime

    meta = tmp_path / "qwenpaw_123456abcdef.json"
    meta.write_bytes(b'{"container_name":"qwenpaw_123456abcdef"}')
    cleanup = MagicMock()
    monkeypatch.setattr(recovery._acl_helper(), "cleanup", cleanup)
    with runtime.profile_lock(meta, shared=True):
        recovery._cleanup_single_container(meta)
        cleanup.assert_not_called()
        assert meta.is_file()
    recovery._cleanup_single_container(meta)
    cleanup.assert_called_once()
    assert not meta.exists()


def test_profile_lock_cross_process(tmp_path):
    import subprocess
    import sys
    from qwenpaw.sandbox import _appcontainer_acl as runtime

    meta = tmp_path / "qwenpaw_123456abcdef.json"
    probe = """
import runpy, sys
from pathlib import Path
lock = runpy.run_path(sys.argv[1])["profile_lock"]
with lock(Path(sys.argv[2]), shared=True):
    pass
try:
    with lock(Path(sys.argv[2])):
        raise AssertionError("exclusive lock admitted alongside a reader")
except OSError:
    pass
"""
    with runtime.profile_lock(meta, shared=True):
        subprocess.run(
            [sys.executable, "-I", "-c", probe, runtime.__file__, str(meta)],
            check=True,
            timeout=15,
        )
    with runtime.profile_lock(meta):
        with pytest.raises(OSError):
            with runtime.profile_lock(meta, shared=True):
                pytest.fail("reader admitted alongside a writer")
