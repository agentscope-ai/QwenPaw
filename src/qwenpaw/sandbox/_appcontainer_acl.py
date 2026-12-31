# -*- coding: utf-8 -*-
"""Handle-bound AppContainer ACL operations shared with standalone cleanup.

Keep this module stdlib-only. Loading the application in the cleanup script
would also register its shutdown handlers.
"""

import contextlib
import ctypes
import ctypes.wintypes
import json
import os
import re
import tempfile
from pathlib import Path


def _get_kernel32():
    return ctypes.WinDLL("kernel32.dll", use_last_error=True)


@contextlib.contextmanager
def _verified_acl_handle(path: str):
    """Bind both ACL operations to the validated object, even across renames."""
    kernel = _get_kernel32()
    kernel.CreateFileW.restype = ctypes.wintypes.HANDLE
    kernel.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    handle = ctypes.wintypes.HANDLE(
        kernel.CreateFileW(
            ctypes.c_wchar_p(path),
            0x60080,  # READ_CONTROL | WRITE_DAC | FILE_READ_ATTRIBUTES
            3,  # FILE_SHARE_READ | FILE_SHARE_WRITE, exclude delete
            None,
            3,  # OPEN_EXISTING
            0x02000000,  # FILE_FLAG_BACKUP_SEMANTICS for directories
            None,
        ),
    )
    if handle.value == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = kernel.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
        if not 0 < size < len(buf):
            raise OSError(f"Cannot verify ACL target {path}")
        actual = buf.value
        if actual.startswith("\\\\?\\UNC\\"):
            actual = "\\\\" + actual[8:]
        else:
            actual = actual.removeprefix("\\\\?\\")
        if Path(actual) != Path(path):
            raise OSError(f"ACL target changed: {path}")
        yield handle
    finally:
        kernel.CloseHandle(handle)


def matches_profile(name: str, sid: str) -> bool:
    """Validate an independently supplied name/SID pair, even after deletion."""
    if not isinstance(name, str) or not re.fullmatch(
        r"qwenpaw_[0-9a-f]{12}",
        name,
    ):
        return False
    advapi = ctypes.WinDLL("advapi32.dll", use_last_error=True)
    userenv = ctypes.WinDLL("userenv.dll", use_last_error=True)
    psid = ctypes.c_void_p()
    if userenv.DeriveAppContainerSidFromAppContainerName(
        ctypes.c_wchar_p(name),
        ctypes.byref(psid),
    ):
        return False
    try:
        text = ctypes.c_wchar_p()
        if not advapi.ConvertSidToStringSidW(psid, ctypes.byref(text)):
            return False
        try:
            return text.value == sid
        finally:
            ctypes.windll.kernel32.LocalFree(text)
    finally:
        advapi.FreeSid(psid)


def _file_id(handle) -> str:
    """FILE_ID_INFO contains a volume serial and a 128-bit file ID."""
    info = ctypes.create_string_buffer(24)
    if not _get_kernel32().GetFileInformationByHandleEx(
        handle,
        18,
        info,
        len(info),
    ) or not any(info.raw[8:]):
        raise OSError("Cannot identify ACL target")
    return info.raw.hex()


@contextlib.contextmanager
def open_targets(paths, expected=None):
    """Verify every object before mutating any, keeping all handles open."""
    with contextlib.ExitStack() as stack:
        handles = {}
        identities = {}
        for path in dict.fromkeys(paths):
            handle = stack.enter_context(_verified_acl_handle(path))
            handles[path] = handle
            identities[path] = _file_id(handle)
        if expected is not None and expected != identities:
            raise ValueError("AppContainer target identity changed")
        yield handles, identities


def _remove_explicit(handle, sid):
    """Remove only explicit allow/deny ACEs. Never reset a DACL."""
    api = ctypes.WinDLL("advapi32.dll", use_last_error=True)
    kernel = _get_kernel32()
    trustee = ctypes.c_void_p()
    sd = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    if not api.ConvertStringSidToSidW(
        ctypes.c_wchar_p(sid),
        ctypes.byref(trustee),
    ):
        raise OSError("Invalid AppContainer SID")
    try:
        # SE_FILE_OBJECT, DACL_SECURITY_INFORMATION
        if (
            api.GetSecurityInfo(
                handle,
                1,
                4,
                None,
                None,
                ctypes.byref(dacl),
                None,
                ctypes.byref(sd),
            )
            or not dacl.value
        ):
            raise OSError("Cannot read AppContainer DACL")
        info = (ctypes.c_uint32 * 3)()  # ACL_SIZE_INFORMATION
        if not api.GetAclInformation(dacl, info, ctypes.sizeof(info), 2):
            raise OSError("Cannot inspect AppContainer DACL")
        changed = False
        for index in reversed(range(info[0])):
            ptr = ctypes.c_void_p()
            if not api.GetAce(dacl, index, ctypes.byref(ptr)) or not ptr.value:
                raise OSError("Cannot inspect AppContainer ACE")
            kind, flags = ctypes.string_at(ptr, 2)
            if kind > 1 or flags & 0x10:  # inherited ACE
                continue
            candidate = ctypes.c_void_p(ptr.value + 8)
            if not api.IsValidSid(candidate):
                raise OSError("Invalid ACE trustee")
            if api.EqualSid(candidate, trustee):
                if not api.DeleteAce(dacl, index):
                    raise OSError("Cannot remove AppContainer ACE")
                changed = True
        if changed and api.SetSecurityInfo(
            handle,
            1,
            4,
            None,
            None,
            dacl,
            None,
        ):
            raise OSError("Cannot update AppContainer DACL")
    finally:
        if sd:
            kernel.LocalFree(sd)
        kernel.LocalFree(trustee)


@contextlib.contextmanager
def profile_lock(meta_file: Path, *, shared=False):
    """Nonblocking cross-process lock shared by runtime and cleanup script.

    Keep the lock file stable across atomic manifest replacement and profile
    deletion. A live user holds shared access. Mutations require exclusivity.
    """
    path = meta_file.with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        # Exercise the same exclusion rules in portable tests.
        import fcntl

        with path.open("a+b") as stream:
            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(stream, mode | fcntl.LOCK_NB)
            yield
        return

    kernel = _get_kernel32()
    kernel.CreateFileW.restype = ctypes.wintypes.HANDLE
    kernel.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    handle = ctypes.wintypes.HANDLE(
        kernel.CreateFileW(
            ctypes.c_wchar_p(str(path)),
            ctypes.wintypes.DWORD(0x80000000),  # GENERIC_READ
            1 if shared else 0,  # FILE_SHARE_READ or exclusive
            None,
            4,  # OPEN_ALWAYS
            0x80,  # FILE_ATTRIBUTE_NORMAL
            None,
        ),
    )
    if handle.value == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def save_record(meta, meta_file, *, create=False):
    """Publish one complete manifest, optionally requiring a new name."""
    with tempfile.NamedTemporaryFile(
        dir=meta_file.parent,
        delete=False,
    ) as tmp:
        tmp_path = Path(tmp.name)
    try:
        tmp_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        if create:
            meta_file.hardlink_to(tmp_path)
        else:
            tmp_path.replace(meta_file)
    finally:
        tmp_path.unlink(missing_ok=True)


def validate_record(meta, meta_file: Path):
    """Refuse path-only legacy records and malformed or substituted targets."""
    if not isinstance(meta, dict) or not isinstance(
        meta.get("acl_manifest"),
        dict,
    ):
        raise ValueError("Missing AppContainer manifest")
    manifest = meta["acl_manifest"]
    grants = manifest.get("grant_paths")
    denies = manifest.get("deny_paths")
    expected = manifest.get("file_ids")
    name, sid = meta.get("container_name"), meta.get("sid")
    if (
        name != meta_file.stem
        or not isinstance(sid, str)
        or type(meta.get("owner_pid")) is not int
        or meta["owner_pid"] <= 0
        or not isinstance(meta.get("acl_pending"), bool)
        or not isinstance(grants, list)
        or not grants
        or not isinstance(denies, list)
        or not isinstance(expected, dict)
        or grants[0] != meta.get("workspace_dir")
        or set(manifest) != {"grant_paths", "deny_paths", "file_ids"}
    ):
        raise ValueError("Invalid or legacy AppContainer metadata")
    paths = grants + denies
    if any(
        not isinstance(p, str)
        or not Path(p).is_absolute()
        or Path(p).parent == Path(p)
        for p in paths
    ) or set(paths) != set(expected):
        raise ValueError("Invalid AppContainer targets")
    if not all(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{48}", value)
        for value in expected.values()
    ):
        raise ValueError("Invalid AppContainer file IDs")
    if not matches_profile(name, sid):
        raise ValueError("AppContainer SID mismatch")
    return paths, expected


def cleanup(meta, meta_file: Path):
    """Remove grants under the caller's exclusive profile lock."""
    paths, expected = validate_record(meta, meta_file)
    with open_targets(paths, expected) as (handles, _):
        # Partial removal (especially of denies) must prevent future reuse.
        if not meta["acl_pending"]:
            save_record(dict(meta, acl_pending=True), meta_file)
        for handle in handles.values():
            _remove_explicit(handle, meta["sid"])
