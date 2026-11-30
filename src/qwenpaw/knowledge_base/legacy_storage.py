# -*- coding: utf-8 -*-
"""从可信旧登记核对原件，必要时物化按所有者隔离的不可变对象。"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO
from uuid import UUID

from ..personal_library.models import PERSONAL_LIBRARY_SCOPE
from ..services.workspace_files import (
    InvalidWorkspacePath,
    resolve_workspace_path,
)
from ..utils.path_safety import is_link_or_junction
from ..workspaces.layout import ARTIFACTS_DIRECTORY, LEGACY_ARTIFACTS_DIRECTORY

_COPY_CHUNK_BYTES = 1024 * 1024


class UnsafeLibrarySource(ValueError):
    """旧记录或源路径超出可核验的个人资料范围。"""


class LibraryFingerprintMismatch(ValueError):
    """原件字节与可信登记有出入。"""


def _check_components(
    root: Path, parts: tuple[str, ...], *, create: bool = False
) -> Path:
    target = root
    for part in parts:
        target /= part
        if is_link_or_junction(target):
            raise UnsafeLibrarySource("library_path_link")
        if create:
            target.mkdir(exist_ok=True)
    return target


def _trusted_path(root: Path, relative_path: str) -> Path:
    parts = tuple(relative_path.split("/"))
    if (
        parts[0].casefold() == ".qwenpaw-index"
        or ":" in relative_path
        or "\\" in relative_path
        or "\x00" in relative_path
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise UnsafeLibrarySource("invalid_library_path")
    _check_components(root, parts)
    if (
        parts[0] == ARTIFACTS_DIRECTORY
        and not (root / ARTIFACTS_DIRECTORY).exists()
    ):
        _check_components(root, (LEGACY_ARTIFACTS_DIRECTORY, *parts[1:]))
    try:
        path = resolve_workspace_path(root, relative_path, portable=True)
    except InvalidWorkspacePath as exc:
        raise UnsafeLibrarySource("invalid_library_path") from exc
    # 旧版允许 artifacts 的兼容换名，再验证解析后的实际路径。
    safe = _check_components(root, path.relative_to(root).parts)
    if safe != path:
        raise UnsafeLibrarySource("invalid_library_path")
    return safe


def resolve_legacy_source(
    working_dir: Path,
    owner_user_id: UUID,
    legacy_agent_id: UUID,
    relative_path: str,
) -> Path:
    """只读定位。旧平铺目录和 Agent 目录都必须经过原件摘要校验。"""
    root = _check_components(
        working_dir, ("user_libraries", str(owner_user_id))
    )
    scoped = _check_components(root, (str(legacy_agent_id),))
    target = _trusted_path(scoped, relative_path)
    try:
        target.lstat()
    except FileNotFoundError:
        if legacy_agent_id == PERSONAL_LIBRARY_SCOPE:
            raise
        # 平铺时期的旧目录不能解释为另一个 Agent 的目录。
        try:
            UUID(relative_path.split("/", maxsplit=1)[0])
        except ValueError:
            return _trusted_path(root, relative_path)
        raise FileNotFoundError from None
    return target


def library_copies(working_dir: Path, owner: UUID, scope: UUID, relative: str) -> dict[str, Path]:
    """定位已登记知识的受控副本，不包含会话原件或任何来源工作区。"""
    root = _check_components(working_dir, ("user_libraries", str(owner)))
    scoped = _check_components(root, (str(scope),))
    paths = {"scoped": _trusted_path(scoped, relative)}
    if scope != PERSONAL_LIBRARY_SCOPE:
        try:
            UUID(relative.split("/", maxsplit=1)[0])
        except ValueError:
            paths["legacy"] = _trusted_path(root, relative)
    return paths


def _file_signature(info: os.stat_result) -> tuple[int, ...]:
    if not stat.S_ISREG(info.st_mode):
        raise UnsafeLibrarySource("library_source_not_regular")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def verify_bytes(
    source: Path,
    *,
    sha256: str,
    size: int,
    output: BinaryIO | None = None,
) -> None:
    """校验实际文件且限制读取至登记大小，支持校验时同步写入暂存。"""
    if is_link_or_junction(source):
        raise UnsafeLibrarySource("library_path_link")
    before = _file_signature(source.lstat())
    if before[2] != size:
        raise LibraryFingerprintMismatch("library_size_mismatch")
    digest = hashlib.sha256()
    total = 0
    with source.open("rb") as stream:
        if _file_signature(os.fstat(stream.fileno())) != before:
            raise LibraryFingerprintMismatch("library_source_changed")
        while chunk := stream.read(_COPY_CHUNK_BYTES):
            total += len(chunk)
            if total > size:
                raise LibraryFingerprintMismatch("library_source_changed")
            digest.update(chunk)
            if output is not None:
                output.write(chunk)
        after = _file_signature(os.fstat(stream.fileno()))
    if (
        before != after
        or before != _file_signature(source.lstat())
        or total != size
        or digest.hexdigest() != sha256
    ):
        raise LibraryFingerprintMismatch("library_digest_mismatch")


def _object_path(
    working_dir: Path,
    owner_user_id: UUID,
    sha256: str,
    size: int,
    *,
    create: bool,
) -> Path:
    if (
        len(sha256) != 64
        or not all(char in "0123456789abcdef" for char in sha256)
        or size < 0
    ):
        raise LibraryFingerprintMismatch("invalid_library_digest")
    root = _check_components(
        working_dir,
        (
            "user_libraries",
            ".knowledge_objects",
            str(owner_user_id),
            sha256[:2],
        ),
        create=create,
    )
    return root / f"{sha256}-{size}"


def resolve_object(
    working_dir: Path,
    owner_user_id: UUID,
    *,
    sha256: str,
    size: int,
) -> Path:
    """核对不可变对象，原件不可用时拒绝读成其他内容。"""
    target = _object_path(
        working_dir, owner_user_id, sha256, size, create=False
    )
    verify_bytes(target, sha256=sha256, size=size)
    return target


def remove_object(
    working_dir: Path,
    owner_user_id: UUID,
    *,
    sha256: str,
    size: int,
) -> bool:
    """在调用方持有所有者事务锁并确认无引用后，回收一个已核验的对象。"""
    target = _object_path(
        working_dir, owner_user_id, sha256, size, create=False
    )
    try:
        if is_link_or_junction(target):
            raise UnsafeLibrarySource("library_path_link")
        signature = _file_signature(target.lstat())
        verify_bytes(target, sha256=sha256, size=size)
        # 核验内容期间目录或文件被替换时，不沿替换后的路径删除。
        if (
            _object_path(
                working_dir, owner_user_id, sha256, size, create=False
            )
            != target
            or _file_signature(target.lstat()) != signature
        ):
            raise LibraryFingerprintMismatch("library_source_changed")
    except FileNotFoundError:
        return False
    target.unlink()
    return True


def publish_object(
    working_dir: Path,
    owner_user_id: UUID,
    source: Path,
    *,
    sha256: str,
    size: int,
) -> bool:
    """返回是否创建新对象。同一用户的完全一致内容复用物理文件。"""
    target = _object_path(
        working_dir, owner_user_id, sha256, size, create=True
    )
    try:
        verify_bytes(target, sha256=sha256, size=size)
    except FileNotFoundError:
        pass
    else:
        verify_bytes(source, sha256=sha256, size=size)
        return False

    with NamedTemporaryFile(
        prefix=".pending-", dir=target.parent, delete=False
    ) as staged:
        temporary = Path(staged.name)
        try:
            verify_bytes(source, sha256=sha256, size=size, output=staged)
            staged.flush()
            os.fsync(staged.fileno())
            staged.close()
            try:
                os.link(temporary, target)
            except FileExistsError:
                verify_bytes(target, sha256=sha256, size=size)
                return False
            return True
        finally:
            staged.close()
            temporary.unlink(missing_ok=True)
