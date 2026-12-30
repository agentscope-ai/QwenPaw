# -*- coding: utf-8 -*-
# pylint: disable=protected-access,use-implicit-booleaness-not-comparison
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone

import pytest

from services.project_files import (
    Project,
    ProjectAlreadyExists,
    ProjectConflict,
    ProjectIntegrityError,
    ProjectNotFound,
    ProjectStore,
    UnsafeProjectPath,
)
from services.project_files import store as store_module
from services.project_files.poller import ProjectPoller

pytestmark = pytest.mark.unit


def _project(project_id: str, name: str = "Project") -> Project:
    return Project.new(
        project_id=project_id,
        name=name,
        now=datetime(2026, 7, 15, 8, 0, tzinfo=timezone.utc),
    )


def _next(project: Project, *, name: str = "Updated") -> Project:
    raw = project.model_dump(mode="python")
    raw["generation"] = project.generation + 1
    raw["updated_at"] = project.updated_at + timedelta(seconds=1)
    raw["name"] = name
    return Project.model_validate(raw)


def test_create_read_list_replace_and_delete(tmp_path):
    store = ProjectStore(tmp_path.resolve())
    created = store.create(_project("project-b", "B"))
    store.create(_project("project-a", "A"))

    assert created.generation == 0
    assert created.etag.startswith("sha256:")
    assert store.project_path("project-b").is_file()
    assert (store.project_root("project-b") / "assets").is_dir()
    assert (
        store.project_root("project-b") / "observability" / "logs"
    ).is_dir()
    assert (
        store.project_root("project-b") / "observability" / "traces"
    ).is_dir()
    assert (store.project_root("project-b") / "runtime" / "temp").is_dir()
    assert store.read("project-b") == created
    assert [item.project_id for item in store.list()] == [
        "project-a",
        "project-b",
    ]

    replacement = _next(created.project)
    updated = store.replace(
        "project-b",
        replacement,
        expected_etag=created.etag,
    )
    assert updated.generation == 1
    assert updated.project.name == "Updated"
    assert updated.etag != created.etag

    store.delete("project-b", expected_etag=updated.etag)
    with pytest.raises(ProjectNotFound):
        store.read("project-b")
    assert [item.project_id for item in store.list()] == ["project-a"]


def test_listing_serves_from_summary_cache_without_reading(
    tmp_path,
    monkeypatch,
) -> None:
    """A warm listing must not read, migrate or validate any document.

    ``list()`` used to load every Project to build one card each -- measured
    34 MB and 0.7 s across eight Projects, on every home-page load and every
    return from a Project. The summary record is keyed on ``project.json``'s
    ``(mtime_ns, size)``, so a real commit still forces the full read.
    """

    store = ProjectStore(tmp_path.resolve())
    store.create(_project("project-a", "A"))

    reads: list[str] = []
    real_read = store.read

    def spy_read(project_id):
        reads.append(project_id)
        return real_read(project_id)

    monkeypatch.setattr(store, "read", spy_read)

    first = store.list()
    assert reads == ["project-a"]  # cold: the document has to be read

    reads.clear()
    assert store.list() == first  # warm: served from the record
    assert reads == []

    snapshot = real_read("project-a")
    store.replace(
        "project-a",
        _next(snapshot.project, name="Renamed"),
        expected_etag=snapshot.etag,
    )
    reads.clear()
    third = store.list()
    assert reads == ["project-a"]  # the moved document missed the cache
    assert third[0].name == "Renamed"


def test_a_damaged_summary_record_is_only_a_cache_miss(tmp_path) -> None:
    store = ProjectStore(tmp_path.resolve())
    store.create(_project("project-a", "A"))
    store.list()

    record = store.project_root("project-a") / "runtime" / "summary.json"
    record.write_text("{not json", encoding="utf-8")

    assert store.list()[0].name == "A"


def test_a_well_formed_summary_with_a_typed_field_still_degrades_to_a_miss(
    tmp_path,
) -> None:
    """JSON that parses but carries a non-string field must not 500 the list.

    Review #243 blocking #3 / #255 remaining item: ``_cached_summary`` used
    to hand ``raw["name"]`` straight to a ``ProjectSummary`` dataclass whose
    annotations are compile-time only, so a ``42`` under a valid
    ``sourceStamp`` sailed through and blew up later in
    ``list(sort_by="name")`` on ``s.name.lower()`` -- which the surrounding
    ``except (KeyError, TypeError, ValueError)`` does not catch (the crash
    happens after the return). The listing must treat that record as a miss
    exactly like malformed JSON, not as an authority.
    """

    store = ProjectStore(tmp_path.resolve())
    store.create(_project("project-a", "A"))
    store.list()

    record = store.project_root("project-a") / "runtime" / "summary.json"
    payload = json.loads(record.read_text(encoding="utf-8"))
    payload["name"] = 42
    record.write_text(json.dumps(payload), encoding="utf-8")

    # Previously this raised AttributeError on ``s.name.lower()``.
    assert store.list(sort_by="name")[0].name == "A"

    # Optional fields accept None but reject any other non-string, so a
    # corrupt coverVersionId cannot leak into HomePage's image lookup.
    payload = json.loads(record.read_text(encoding="utf-8"))
    payload["name"] = "A"
    payload["coverVersionId"] = 3.14
    record.write_text(json.dumps(payload), encoding="utf-8")
    assert store.list()[0].cover_version_id is None


def test_a_cached_naive_timestamp_degrades_to_a_miss(tmp_path) -> None:
    """A UTC-persisted Project must never hand list() a naive datetime.

    Follow-up on review #243 / #255: ``datetime.fromisoformat`` happily
    parses ``"2026-11-12T10:00:00"`` (no offset) into a naive datetime.
    Sorting that against a sibling's aware datetime blows up in
    ``list()``'s compare step, outside this method's try/except -- so
    one damaged cache row could 500 the whole listing. The check now
    rejects a cached timestamp without tzinfo, and the test uses two
    Projects (one valid, one damaged) to reproduce the mixed-type sort
    the reviewer measured.
    """

    store = ProjectStore(tmp_path.resolve())
    store.create(_project("project-a", "A"))
    store.create(_project("project-b", "B"))
    store.list()  # warm both summaries

    damaged = store.project_root("project-a") / "runtime" / "summary.json"
    payload = json.loads(damaged.read_text(encoding="utf-8"))
    payload["updatedAt"] = "2026-11-12T10:00:00"  # naive but valid string
    damaged.write_text(json.dumps(payload), encoding="utf-8")

    # Would previously raise TypeError: can't compare offset-naive and
    # offset-aware datetimes.
    names = sorted(item.name for item in store.list())
    assert names == ["A", "B"]

    # Same for createdAt when sorting by creation time.
    payload["updatedAt"] = "2026-07-15T08:00:01+00:00"  # restore aware value
    payload["createdAt"] = "2026-11-12T10:00:00"
    damaged.write_text(json.dumps(payload), encoding="utf-8")
    created_order = store.list(sort_by="created_at")
    assert {item.name for item in created_order} == {"A", "B"}


def test_summary_cache_can_be_switched_off(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CREATOR_LIST_SUMMARY_CACHE", "0")
    store = ProjectStore(tmp_path.resolve())
    store.create(_project("project-a", "A"))

    reads: list[str] = []
    real_read = store.read

    def spy_read(project_id):
        reads.append(project_id)
        return real_read(project_id)

    monkeypatch.setattr(store, "read", spy_read)

    store.list()
    store.list()
    assert reads == ["project-a", "project-a"]


def test_summary_cache_refuses_to_stamp_an_old_snapshot_with_a_new_document(
    tmp_path,
    monkeypatch,
) -> None:
    """A commit landing between read and cache must not freeze the old card.

    Regression for review #243 P2 (also the sole blocker on #255): the
    previous ``_cache_summary`` re-statted ``project.json`` *after* the
    snapshot had been read, so a legitimate commit that slipped into that
    window paired the old summary with the new fingerprint. Every later
    ``list()`` matched the fingerprint and served the stale card until the
    next write happened to invalidate it -- not the transient skew list()
    is allowed elsewhere, but a permanent misread of a legal change.
    """

    store = ProjectStore(tmp_path.resolve())
    store.create(_project("project-a", "Old"))

    real_cover = store_module._cover_reference
    racing = [False]

    def cover_then_commit(project):
        # ``_cover_reference`` is what list() calls between read() and
        # building the summary, so firing the commit here reproduces the
        # exact race window the review named without needing a real thread.
        if not racing[0]:
            racing[0] = True
            snapshot = store.read("project-a")
            store.replace(
                "project-a",
                _next(snapshot.project, name="New"),
                expected_etag=snapshot.etag,
            )
        return real_cover(project)

    monkeypatch.setattr(store_module, "_cover_reference", cover_then_commit)

    first = store.list()
    # list() reports the snapshot it actually read; that skew is allowed.
    assert first[0].name == "Old"

    # What must not happen is caching that stale snapshot under the new
    # document's fingerprint. The fix skips the write when the live stamp
    # no longer matches the one taken before read.
    second = store.list()
    assert second[0].name == "New"

    # A third listing is warm again from the corrected summary, so the
    # refusal was one turn and not a permanent bypass.
    reads: list[str] = []
    real_read = store.read

    def spy_read(project_id):
        reads.append(project_id)
        return real_read(project_id)

    monkeypatch.setattr(store, "read", spy_read)
    third = store.list()
    assert third[0].name == "New"
    assert reads == []


def test_delete_returns_after_atomic_hide_without_waiting_for_tree_cleanup(
    tmp_path,
    monkeypatch,
) -> None:
    store = ProjectStore(tmp_path.resolve())
    store.create(_project("project-fast-delete", "Delete"))
    cleanup_started = threading.Event()
    release_cleanup = threading.Event()
    real_rmtree = store_module.shutil.rmtree

    def blocking_cleanup(path, *args, **kwargs):
        cleanup_started.set()
        release_cleanup.wait(timeout=5)
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(store_module.shutil, "rmtree", blocking_cleanup)
    store.delete("project-fast-delete")

    assert cleanup_started.wait(timeout=1)
    assert not store.project_root("project-fast-delete").exists()
    release_cleanup.set()


def test_create_is_exclusive_and_does_not_overwrite(tmp_path):
    store = ProjectStore(tmp_path.resolve())
    first = store.create(_project("project-1", "First"))

    with pytest.raises(ProjectAlreadyExists):
        store.create(_project("project-1", "Second"))

    assert store.read("project-1") == first


def test_create_failure_never_exposes_a_partial_project(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path.resolve())
    original = store._atomic_write

    def fail_after_staging(project_root, payload):
        original(project_root, payload)
        raise OSError("injected staging failure")

    monkeypatch.setattr(store, "_atomic_write", fail_after_staging)
    with pytest.raises(OSError, match="injected staging failure"):
        store.create(_project("project-1"))

    assert not store.project_root("project-1").exists()
    assert list((tmp_path / ".staging").iterdir()) == []


def test_replace_and_delete_enforce_etag_and_generation(tmp_path):
    store = ProjectStore(tmp_path.resolve())
    current = store.create(_project("project-1"))
    next_project = _next(current.project)

    with pytest.raises(ProjectConflict, match="ETag"):
        store.replace(
            "project-1",
            next_project,
            expected_etag="sha256:" + "0" * 64,
        )
    with pytest.raises(ProjectConflict, match="generation"):
        store.replace(
            "project-1",
            current.project.model_copy(update={"name": "bad"}),
            expected_etag=current.etag,
        )
    with pytest.raises(ProjectConflict, match="ETag"):
        store.delete("project-1", expected_etag="sha256:" + "0" * 64)

    assert store.read("project-1") == current


@pytest.mark.parametrize(
    "project_id",
    [
        "../escape",
        "nested/project",
        "..",
        "has:colon",
    ],
)
def test_project_ids_cannot_escape_the_fixed_root(tmp_path, project_id):
    store = ProjectStore(tmp_path.resolve())

    with pytest.raises(UnsafeProjectPath):
        store.project_path(project_id)


def test_read_rejects_project_directory_links(tmp_path, directory_link):
    store = ProjectStore((tmp_path / "store").resolve())
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "project.json").write_text("{}", encoding="utf-8")
    directory_link(outside, store.root / "project-link")

    with pytest.raises(UnsafeProjectPath):
        store.read("project-link")


def test_read_rejects_project_file_symlinks(tmp_path, file_symlink):
    store = ProjectStore((tmp_path / "store").resolve())
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    store.create(_project("project-real"))
    target = store.project_path("project-real")
    target.unlink()
    file_symlink(outside, target)
    with pytest.raises(ProjectIntegrityError, match="non-symlink"):
        store.read("project-real")


def test_read_rejects_indexed_asset_symlink_escape(tmp_path, directory_link):
    store = ProjectStore((tmp_path / "store").resolve())
    project = store.create(_project("project-1")).project
    project_root = store.project_root("project-1")
    outside = tmp_path / "outside"
    outside.mkdir()
    directory_link(outside, project_root / "assets" / "escape")

    raw = project.model_dump(mode="json")
    raw["generation"] = 1
    raw["updated_at"] = "2026-07-15T08:00:01Z"
    raw["assets"]["files_by_id"] = {
        "file-1": {
            "file_id": "file-1",
            "kind": "other",
            "relative_uri": "assets/escape/payload.bin",
            "sha256": "a" * 64,
            "size_bytes": 1,
            "media_type": "application/octet-stream",
            "created_at": "2026-07-15T08:00:00Z",
        },
    }
    candidate = Project.model_validate(raw)

    with pytest.raises(UnsafeProjectPath, match="escapes"):
        store.replace(
            "project-1",
            candidate,
            expected_etag=store.read("project-1").etag,
        )


def test_atomic_replace_failure_preserves_old_project_and_cleans_temp(
    tmp_path,
    monkeypatch,
):
    store = ProjectStore(tmp_path.resolve())
    current = store.create(_project("project-1", "Before"))
    replacement = _next(current.project, name="After")
    real_replace = store_module.os.replace

    def fail_project_publish(source, destination):
        if str(destination).endswith("project.json"):
            raise OSError("simulated publish failure")
        return real_replace(source, destination)

    monkeypatch.setattr(store_module.os, "replace", fail_project_publish)
    with pytest.raises(OSError, match="simulated"):
        store.replace("project-1", replacement, expected_etag=current.etag)

    assert store.read("project-1") == current
    assert (
        list((store.project_root("project-1") / "runtime" / "temp").iterdir())
        == []
    )


def test_oversized_project_is_rejected_before_publication(tmp_path):
    store = ProjectStore(tmp_path.resolve(), max_project_json_bytes=256)

    with pytest.raises(ProjectIntegrityError, match="move large content"):
        store.create(_project("project-big", "x" * 512))
    assert not store.project_root("project-big").exists()


def test_corrupt_or_duplicate_key_project_is_not_silently_listed(tmp_path):
    store = ProjectStore(tmp_path.resolve())
    store.create(_project("project-1"))
    path = store.project_path("project-1")
    payload = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(
        '{"schema_version":1,"schema_version":1,"project_id":"project-1"}',
        encoding="utf-8",
    )

    with pytest.raises(ProjectIntegrityError):
        store.read("project-1")
    assert store.list() == []
    assert store.discover_project_ids() == ("project-1",)

    # Keep the variable used to make this test's intentional corruption clear.
    assert payload["project_id"] == "project-1"


def test_discovery_ignores_internal_incomplete_and_symlink_directories(
    tmp_path,
    directory_link,
):
    store = ProjectStore((tmp_path / "store").resolve())
    store.create(_project("project-b"))
    store.create(_project("project-a"))
    (store.root / "incomplete").mkdir()
    (store.root / ".staging" / "partial").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "project.json").write_text("{}", encoding="utf-8")
    directory_link(outside, store.root / "project-link")

    assert store.discover_project_ids() == ("project-a", "project-b")


def test_startup_gc_sweeps_legacy_locks_but_spares_project_assets(tmp_path):
    """The sweep must never reach a Project's asset tree.

    Users legitimately upload files named ``poetry.lock`` / ``Cargo.lock``
    as Project assets; only the directories the retired flock
    implementation used may be swept.
    """

    from services.project_files.facade import _startup_disk_gc

    root = tmp_path / "data"
    project = root / "project-1"
    (project / "assets" / "sub").mkdir(parents=True)
    (project / "runtime" / "locks").mkdir(parents=True)
    (root / ".locks").mkdir()
    assets = [
        project / "assets" / "poetry.lock",
        project / "assets" / "Cargo.lock",
        project / "assets" / "sub" / "yarn.lock",
    ]
    legacy = [
        root / ".locks" / "project-1.lock",
        root / ".locks" / "project-1.lock.gate",
        project / "runtime" / "locks" / "session-runtime.lock",
    ]
    # A stray flock-era lock directly under a Project's runtime/ (outside the
    # retired locks/ directories) is deliberately left alone: recursing the
    # whole runtime tree to catch it walked tens of thousands of journal and
    # snapshot files per Project on network storage and stalled boot recovery
    # for minutes.  The in-process lock never reads it, so it is harmless dead
    # weight the sweep is not supposed to reach.
    stray_outside_locks = project / "runtime" / ".session.json.lock"
    for path in (*assets, *legacy, stray_outside_locks):
        path.write_text("x", encoding="utf-8")

    _startup_disk_gc(root)

    assert all(path.exists() for path in assets)
    assert not any(path.exists() for path in legacy)
    assert stray_outside_locks.exists()


def test_detach_clears_intelligence_pointer_when_selected_version_deleted(
    tmp_path,
):
    """Regression for deep-CR finding on commit c939b4c39.

    Deleting a source version that owns an intelligence version must clear the
    source's `current_intelligence_version_id` in the SAME batch the intel
    version is removed. If the pointer is left dangling, the write path
    re-validates the graph and raises instead of completing (a 500 on the
    "delete an analysed source asset" path).
    """
    from services.project_files.models import (
        IndexedFile,
        ProjectSource,
        SourceAssetVersion,
        SourceIntelligenceVersion,
    )

    now = datetime(2026, 7, 15, 8, 0, tzinfo=timezone.utc)

    def _file(file_id: str, kind: str) -> IndexedFile:
        return IndexedFile(
            file_id=file_id,
            kind=kind,
            relative_uri=f"assets/{file_id}.bin",
            sha256="0" * 64,
            size_bytes=1,
            media_type="application/octet-stream",
            created_at=now,
        )

    checksum = "1" * 64
    v1 = SourceAssetVersion(
        version_id="v1",
        logical_asset_id="L1",
        name="a",
        file_id="F1",
        checksum=checksum,
        media_kind="image",
        media_type="image/png",
        created_at=now,
    )
    v2 = SourceAssetVersion(
        version_id="v2",
        logical_asset_id="L1",
        name="a2",
        file_id="F2",
        checksum="2" * 64,
        media_kind="image",
        media_type="image/png",
        created_at=now,
    )
    iv1 = SourceIntelligenceVersion(
        intelligence_version_id="iv1",
        source_asset_version_id="v1",
        file_id="F3",
        source_checksum=checksum,
        created_at=now,
    )
    s1 = ProjectSource(
        source_id="s1",
        display_name="S",
        logical_asset_id="L1",
        selected_asset_version_id="v1",
        current_intelligence_version_id="iv1",
    )

    project = _project("project-detach")
    assets = project.assets.model_copy(
        update={
            "files_by_id": {
                "F1": _file("F1", "source_original"),
                "F2": _file("F2", "source_original"),
                "F3": _file("F3", "source_intelligence"),
            },
            "source_versions_by_id": {"v1": v1, "v2": v2},
            "intelligence_versions_by_id": {"iv1": iv1},
        },
    )
    sources = project.sources.model_copy(
        update={
            "sources": project.sources.sources.model_copy(
                update={"items": {"s1": s1}, "order": ["s1"]},
            ),
        },
    )
    project = project.model_copy(update={"assets": assets, "sources": sources})

    detached = ProjectStore(tmp_path.resolve())._detach_source_version_refs(
        project,
        "v1",
    )

    survivor = detached.sources.sources.items["s1"]
    # Re-pointed to the surviving sibling version...
    assert survivor.selected_asset_version_id == "v2"
    # ...and the pointer into the removed intelligence version is cleared
    # (the old code left this as "iv1", dangling at write time).
    assert survivor.current_intelligence_version_id is None
    assert "iv1" not in detached.assets.intelligence_versions_by_id


def _publish_asset_index(
    store: ProjectStore,
    project_id: str,
    uris: list[str],
) -> None:
    """Publish one Project whose asset index points at *uris*.

    Both write and read run :meth:`ProjectStore._validate_asset_paths`, so this
    is the shape the containment rule has to accept or refuse.
    """

    current = store.read(project_id)
    raw = current.project.model_dump(mode="json")
    raw["generation"] = current.project.generation + 1
    raw["updated_at"] = "2026-07-15T08:00:01Z"
    raw["assets"]["files_by_id"] = {
        f"file-{index}": {
            "file_id": f"file-{index}",
            "kind": "other",
            "relative_uri": uri,
            "sha256": "a" * 64,
            "size_bytes": 1,
            "media_type": "application/octet-stream",
            "created_at": "2026-07-15T08:00:00Z",
        }
        for index, uri in enumerate(uris)
    }
    store.replace(
        project_id,
        Project.model_validate(raw),
        expected_etag=current.etag,
    )


def test_asset_rule_accepts_everything_the_resolve_rule_accepted(tmp_path):
    store = ProjectStore((tmp_path / "store").resolve())
    store.create(_project("project-ok"))
    project_root = store.project_root("project-ok")
    artifacts = project_root / "assets" / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "real.bin").write_bytes(b"x")

    _publish_asset_index(
        store,
        "project-ok",
        [
            "assets/artifacts/real.bin",
            "assets/artifacts/missing.bin",
            "assets/uploads/note.txt",
        ],
    )

    assert store.read("project-ok").project.generation == 1


def test_asset_rule_still_refuses_a_leaf_link_that_leaves_assets(
    tmp_path,
    file_symlink,
):
    store = ProjectStore((tmp_path / "store").resolve())
    store.create(_project("project-leaf"))
    project_root = store.project_root("project-leaf")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"y")
    link = project_root / "assets" / "leak.bin"
    file_symlink(outside, link)

    with pytest.raises(UnsafeProjectPath, match="escapes"):
        _publish_asset_index(store, "project-leaf", ["assets/leak.bin"])


def test_asset_rule_accepts_a_leaf_link_that_stays_inside_assets(
    tmp_path,
    file_symlink,
):
    store = ProjectStore((tmp_path / "store").resolve())
    store.create(_project("project-inner"))
    project_root = store.project_root("project-inner")
    artifacts = project_root / "assets" / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    target = artifacts / "real.bin"
    target.write_bytes(b"x")
    file_symlink(target, project_root / "assets" / "alias.bin")

    _publish_asset_index(store, "project-inner", ["assets/alias.bin"])

    assert store.read("project-inner").project.generation == 1


def test_asset_rule_refuses_a_directory_link_above_the_leaf(
    tmp_path,
    directory_link,
):
    """The per-parent resolve must catch a redirect that is not the leaf.

    ``assets/uploads`` pointing outside the Project is exactly what the old
    per-file ``resolve()`` refused, so caching resolved parents may not soften
    it.
    """

    store = ProjectStore((tmp_path / "store").resolve())
    store.create(_project("project-dirlink"))
    project_root = store.project_root("project-dirlink")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "real.bin").write_bytes(b"y")
    directory_link(outside, project_root / "assets" / "uploads")

    with pytest.raises(UnsafeProjectPath, match="escapes"):
        _publish_asset_index(
            store,
            "project-dirlink",
            ["assets/uploads/real.bin"],
        )


@pytest.mark.parametrize(
    ("relative_uri", "expected"),
    (
        ("assets/artifacts/file.bin", ("assets", "artifacts", "file.bin")),
        (
            "assets/sub/../artifacts/file.bin",
            ("assets", "artifacts", "file.bin"),
        ),
        ("assets/./file.bin", ("assets", "file.bin")),
        ("assets", ("assets",)),
        ("x/../assets/file.bin", ("assets", "file.bin")),
    ),
)
def test_lexical_asset_parts_accepts_uris_that_return_inside(
    relative_uri,
    expected,
):
    assert store_module._lexical_asset_parts(relative_uri) == expected


@pytest.mark.parametrize(
    "relative_uri",
    ("", "/etc/passwd", "../outside", "assets/../../escape", "media/file.bin"),
)
def test_lexical_asset_parts_refuses_every_form_of_escape(relative_uri):
    with pytest.raises(UnsafeProjectPath, match="escapes"):
        store_module._lexical_asset_parts(relative_uri)


def test_poller_keeps_last_good_when_external_write_is_invalid(
    tmp_path,
) -> None:
    store = ProjectStore(tmp_path.resolve())
    created = store.create(Project.new(project_id="project-1", name="Good"))
    poller = ProjectPoller(store)
    healthy = poller.open("project-1")
    assert healthy.snapshot == created
    assert healthy.sync_status == "healthy"

    target = store.project_path("project-1")
    target.write_text("{invalid", encoding="utf-8")
    os.utime(target, None)
    invalid = poller.poll_once("project-1", force=True)

    assert invalid.sync_status == "invalid"
    assert invalid.snapshot == created
    assert invalid.last_error


def test_note_commit_cannot_roll_cache_back_to_an_older_snapshot(
    tmp_path,
) -> None:
    store = ProjectStore(tmp_path.resolve())
    first = store.create(Project.new(project_id="project-1", name="Initial"))
    poller = ProjectPoller(store)
    poller.open("project-1")
    raw = first.project.model_dump(mode="python")
    raw.update(
        generation=1,
        name="New",
        updated_at=first.project.updated_at + timedelta(seconds=1),
    )
    second = store.replace(
        "project-1",
        Project.model_validate(raw),
        expected_etag=first.etag,
    )

    poller.note_commit(second)
    replay = poller.note_commit(first)

    assert replay.snapshot == second
    assert poller.poll_once("project-1").snapshot == second


def test_poller_evicts_last_good_snapshot_after_project_deletion(
    tmp_path,
) -> None:
    store = ProjectStore(tmp_path.resolve())
    store.create(Project.new(project_id="project-1", name="Good"))
    poller = ProjectPoller(store)
    assert poller.open("project-1").snapshot is not None

    store.delete("project-1")

    with pytest.raises(ProjectNotFound):
        poller.poll_once("project-1", force=True)
    assert poller.cached("project-1") is None
