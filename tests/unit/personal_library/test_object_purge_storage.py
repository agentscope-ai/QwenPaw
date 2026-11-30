"""不可变对象物理回收必须核验内容与路径，不影响其他目录。"""

import hashlib
from uuid import uuid4

import pytest

from qwenpaw.knowledge_base.legacy_storage import (
    LibraryFingerprintMismatch,
    UnsafeLibrarySource,
    _object_path,
    publish_object,
    remove_object,
)


def test_object_removal_is_idempotent_and_owner_scoped(tmp_path):
    owner, other = uuid4(), uuid4()
    payload = b"knowledge payload"
    digest = hashlib.sha256(payload).hexdigest()
    source = tmp_path / "source.md"
    source.write_bytes(payload)
    for user in (owner, other):
        publish_object(
            tmp_path, user, source, sha256=digest, size=len(payload)
        )
    assert remove_object(tmp_path, owner, sha256=digest, size=len(payload))
    assert not remove_object(tmp_path, owner, sha256=digest, size=len(payload))
    assert source.read_bytes() == payload
    assert (
        _object_path(
            tmp_path, other, digest, len(payload), create=False
        ).read_bytes()
        == payload
    )


def test_object_removal_refuses_unexpected_bytes(tmp_path):
    owner = uuid4()
    digest = hashlib.sha256(b"expected").hexdigest()
    target = _object_path(tmp_path, owner, digest, 8, create=True)
    target.write_bytes(b"modified")
    with pytest.raises(LibraryFingerprintMismatch):
        remove_object(tmp_path, owner, sha256=digest, size=8)
    assert target.read_bytes() == b"modified"


@pytest.mark.parametrize("linked_directory", [False, True])
def test_object_removal_refuses_links(tmp_path, linked_directory):
    owner = uuid4()
    payload = b"protected"
    digest = hashlib.sha256(payload).hexdigest()
    target = _object_path(tmp_path, owner, digest, len(payload), create=True)
    outside = tmp_path / "unrelated"
    outside.mkdir()
    protected = outside / target.name
    protected.write_bytes(payload)
    try:
        if linked_directory:
            target.parent.rmdir()
            target.parent.symlink_to(outside, target_is_directory=True)
        else:
            target.symlink_to(protected)
    except OSError:
        pytest.skip("当前 Windows 环境没有创建符号链接权限")
    with pytest.raises(UnsafeLibrarySource):
        remove_object(tmp_path, owner, sha256=digest, size=len(payload))
    assert protected.read_bytes() == payload
