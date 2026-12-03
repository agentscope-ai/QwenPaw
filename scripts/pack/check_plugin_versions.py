#!/usr/bin/env python3
"""Verify plugin source versions and immutable release artifacts."""

from __future__ import annotations

import argparse
from email.parser import BytesParser
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile
import zipfile

from packaging.version import Version

from generate_plugin_metadata import (
    ARCHIVE_KINDS,
    KIND_DIRS,
    _format_size,
    _normalize_pack_exclude,
    _selected,
    content_digest,
    plugin_content_digest,
)


def _source_plugins(root):
    plugins_root = root / "plugins"
    if not plugins_root.is_dir():
        raise ValueError(f"Plugin source directory not found: {plugins_root}")
    plugins = {}
    for kind in KIND_DIRS:
        for path in sorted((plugins_root / kind).glob("*/plugin.json")):
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("expected a JSON object")
                if manifest.get("publish") is False:
                    continue
                plugin_id = manifest.get("id")
                if not isinstance(plugin_id, str) or not plugin_id.strip():
                    raise ValueError("missing plugin ID")
                if not _selected(
                    None,
                    ("qwenpaw-creator", "qwenpaw-data"),
                    plugin_id,
                    path.parent.name,
                ):
                    continue
                raw_version = manifest.get("version")
                if not isinstance(raw_version, str):
                    raise ValueError("missing plugin version")
                version = Version(raw_version)
            except (OSError, ValueError) as exc:
                raise ValueError(
                    f"Invalid plugin manifest {path}: {exc}"
                ) from exc
            key = (ARCHIVE_KINDS.get(kind, kind), plugin_id)
            if key in plugins:
                raise ValueError(f"Duplicate plugin ID {plugin_id} in {path}")
            plugins[key] = (path.parent, manifest, version)
    return plugins


def _source_digest(path, manifest):
    entry = manifest.get("entry")
    if (
        isinstance(entry, dict)
        and entry.get("frontend")
        and (path / "frontend/package.json").is_file()
    ):
        manifest = {
            **manifest,
            "pack_exclude": [
                relative
                for relative in _normalize_pack_exclude(manifest)
                if relative.split("/", 1)[0] != "frontend"
            ] + [
                "frontend/test",
                "frontend/tests",
                "frontend/__tests__",
                "frontend/vitest.config.ts",
            ],
        }
    return plugin_content_digest(path, manifest)


def compare_release_sources(base_root: Path, candidate_root: Path) -> None:
    """Check source version bumps without building plugins or contacting OSS."""
    baseline = _source_plugins(base_root)
    if not baseline:
        raise ValueError(
            f"No published plugin sources in baseline: {base_root}"
        )
    candidate = _source_plugins(candidate_root)
    conflicts = []
    for key in sorted(baseline.keys() & candidate.keys()):
        old_path, old_manifest, old_version = baseline[key]
        new_path, new_manifest, new_version = candidate[key]
        if new_version < old_version:
            reason = "version decreased"
        elif new_version == old_version and _source_digest(
            old_path, old_manifest
        ) != _source_digest(new_path, new_manifest):
            reason = "content changed without a bump"
        else:
            continue
        kind, plugin_id = key
        conflicts.append(
            f"{kind}/{plugin_id} ({old_version} -> {new_version}): {reason}"
        )
    if conflicts:
        raise ValueError("\n".join(conflicts))


def _packing(root):
    return runpy.run_path(
        str(root / "scripts/pack/generate_plugin_metadata.py")
    )


def _archive_identity(payload, kind):
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        manifests = [
            name
            for name in archive.namelist()
            if len(name.split("/")) == 2 and name.endswith("/plugin.json")
        ]
        if len(manifests) != 1:
            raise ValueError("Plugin archive must contain one root manifest")
        manifest = json.loads(archive.read(manifests[0]))
        plugin_id = manifest["id"]
        if (
            not isinstance(plugin_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", plugin_id)
            or plugin_id in {".", ".."}
        ):
            raise ValueError("Invalid release plugin ID")
        prefix = plugin_id + "/"
        entries = []
        for item in archive.infolist():
            if not item.filename.startswith(
                prefix
            ) or ".." in item.filename.split("/"):
                raise ValueError(f"{plugin_id}: invalid archive path")
            if not item.is_dir():
                entries.append(
                    (item.filename[len(prefix) :], archive.read(item))
                )
        if len({name for name, _ in entries}) != len(entries):
            raise ValueError(f"{plugin_id}: duplicate archive entry")
        record = {
            "schema_version": 1,
            "kind": kind,
            "plugin_id": plugin_id,
            "version": str(Version(manifest["version"])),
            "content_sha256": content_digest(entries),
        }
        return record


def _mcp_wheel_payload(wheel):
    """Use the same identity for the market ZIP and the inert wheel resource."""
    prefix = "qwenpaw/plugins/bundled/optional/mcp/"
    files = [
        name
        for name in wheel.namelist()
        if name.startswith(prefix) and not name.endswith("/")
    ]
    if not files:
        return None
    manifest = json.loads(wheel.read(prefix + "plugin.json"))
    if manifest.get("id") != "qwenpaw-mcp":
        raise ValueError("Invalid optional MCP wheel identity")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in files:
            archive.writestr(
                "qwenpaw-mcp/" + name[len(prefix) :], wheel.read(name)
            )
    return buffer.getvalue()


def _release_candidates(root, project_root):
    candidates = []
    legacy_host = False

    def add(payload, kind, path=None):
        candidates.append((_archive_identity(payload, kind), payload, path))

    if root.is_dir():
        for path in sorted(root.rglob("*.zip")):
            kind = path.parent.parent.name
            if kind in KIND_DIRS:
                add(path.read_bytes(), kind, path)
        for path in sorted(root.rglob("*.whl")):
            with zipfile.ZipFile(path) as wheel:
                mcp = _mcp_wheel_payload(wheel)
                if mcp is not None:
                    add(mcp, "protocol")
                index_name = "qwenpaw/official_channels/index.json"
                if index_name not in wheel.namelist():
                    metadata_names = [
                        name
                        for name in wheel.namelist()
                        if name.endswith(".dist-info/METADATA")
                    ]
                    if len(metadata_names) == 1:
                        metadata = BytesParser().parsebytes(
                            wheel.read(metadata_names[0])
                        )
                        if metadata.get("Name", "").lower() == "qwenpaw":
                            if (
                                Version(metadata["Version"])
                                >= Version("2.3.0b1")
                                or "qwenpaw/plugins/official_channel_catalog.py"
                                in wheel.namelist()
                            ):
                                raise ValueError(
                                    "Bundled channel index missing"
                                )
                            legacy_host = True
                    continue
                index = json.loads(wheel.read(index_name))
                for row in index["plugins"]:
                    payload = wheel.read(
                        "qwenpaw/official_channels/" + row["filename"]
                    )
                    if hashlib.sha256(payload).hexdigest() != row["sha256"]:
                        raise ValueError("Bundled archive integrity mismatch")
                    add(payload, "channel")
    if project_root is not None:
        packing = _packing(project_root)
        version = runpy.run_path(
            str(project_root / "src/qwenpaw/__version__.py")
        )["__version__"]
        if "build_official_channel_bundle" not in packing:
            if Version(version) >= Version("2.3.0b1"):
                raise ValueError("Bundled channel index builder missing")
            return candidates, True
        with tempfile.TemporaryDirectory(
            prefix="qwenpaw-release-channels-"
        ) as temporary:
            destination = Path(temporary)
            packing["build_official_channel_bundle"](
                project_root,
                destination,
                host_version=version,
            )
            for path in destination.glob("*.zip"):
                add(path.read_bytes(), "channel")
    return candidates, legacy_host


def check_release(
    artifacts_root: Path,
    store,
    *,
    project_root=None,
    identity_prefix="metadata/plugins/release-identities",
    publish=False,
    dry_run=False,
    baseline=None,
):
    """Preflight all identities, reserve them, then publish immutable ZIPs."""
    candidates, legacy_host = _release_candidates(artifacts_root, project_root)
    if not candidates:
        if legacy_host:
            print("Legacy QwenPaw host has no bundled channel plugins")
            return
        raise ValueError("No plugin release artifacts found")
    if callable(store):
        store = store()
    if baseline is not None and any(
        row[0]["kind"] == "channel" for row in candidates
    ):
        candidates = [
            (record, None, None) for record in baseline["plugins"]
        ] + candidates
    history = {}
    if publish and store is not None:
        raw = store.read("metadata/plugins/index.json")
        history = json.loads(raw) if raw is not None else {}
        if not isinstance(history, dict):
            raise ValueError("Invalid published plugin index")
    identities = {}
    public = []
    for record, payload, path in candidates:
        identity = "/".join(
            (record["kind"], record["plugin_id"], record["version"])
        )
        key = identity_prefix.rstrip("/") + "/" + identity + ".json"
        previous = identities.setdefault(key, record)
        if previous != record:
            raise ValueError(
                f"{identity}: conflicting content in release artifacts"
            )
        existing = store.read(key) if store else None
        if existing is not None and json.loads(existing) != record:
            raise ValueError(
                f"{identity}: immutable version has different content"
            )
        if path is not None:
            object_key = f"files/plugins/{record['kind']}/{record['plugin_id']}/{path.name}"
            old_zip = store.read(object_key) if store else None
            if (
                old_zip is not None
                and _archive_identity(old_zip, record["kind"]) != record
            ):
                raise ValueError(
                    f"{identity}: existing artifact has different content"
                )
            public.append((path, object_key, record, old_zip or payload))
    if dry_run:
        print(
            f"Verified {len(identities)} plugin release identities (dry run)"
        )
        return
    if store is None:
        raise ValueError("Release identity store is required")
    for key, record in identities.items():
        payload = json.dumps(
            record, sort_keys=True, separators=(",", ":")
        ).encode()
        try:
            actual = store.create(key, payload)
        except Exception as exc:
            raise RuntimeError(f"Could not reserve {key}: {exc}") from exc
        if json.loads(actual) != record:
            raise ValueError(
                f"{record['plugin_id']}: concurrent version content conflict"
            )
    if publish:
        indexes = []
        for path in artifacts_root.rglob("index.json"):
            index = json.loads(path.read_text())
            if index.get("product") == "plugins":
                indexes.append((path, index))
        for path, key, record, payload in public:
            actual = store.create(key, payload, public=True)
            if _archive_identity(actual, record["kind"]) != record:
                raise ValueError(
                    f"{record['plugin_id']}: concurrent artifact content conflict"
                )
            # Preserve the real published ZIP's integrity metadata on retries.
            path.write_bytes(actual)
            for _, index in indexes:
                entry = index.get("files", {}).get(path.stem)
                if entry is not None:
                    entry.update(
                        sha256=hashlib.sha256(actual).hexdigest(),
                        size_bytes=len(actual),
                        size=_format_size(len(actual)),
                    )
        for path, index in indexes:
            path.write_text(
                json.dumps(index, indent=2) + "\n", encoding="utf-8"
            )
        (artifacts_root / ".published-index.json").write_text(
            json.dumps(history, indent=2) + "\n",
            encoding="utf-8",
        )
    print(f"Verified {len(identities)} immutable plugin release identities")


class OSSStore:
    """CI-only adapter. Missing keys are distinct from authorization failures."""

    def __init__(self, bucket_name):
        import oss2

        self.oss = oss2
        endpoint = os.environ["OSS_ENDPOINT"]
        if not endpoint.startswith(("https://", "http://")):
            endpoint = "https://" + endpoint
        self.bucket = oss2.Bucket(
            oss2.Auth(
                os.environ["OSS_ACCESS_KEY_ID"],
                os.environ["OSS_ACCESS_KEY_SECRET"],
            ),
            endpoint,
            bucket_name,
        )
        self._versioned = self.bucket.get_bucket_versioning().status in {
            "Enabled",
            "Suspended",
        }

    def read(self, key):
        try:
            return self.bucket.get_object(key).read()
        except self.oss.exceptions.NoSuchKey:
            return None

    def create(self, key, data, *, public=False):
        headers = {}
        if public:
            headers.update(
                {
                    "x-oss-object-acl": "public-read",
                    "Cache-Control": "public, max-age=31536000, immutable",
                }
            )
        if self._versioned:
            # OSS ignores forbid-overwrite on versioned buckets. This fallback
            # relies on publishers sharing the plugins-release concurrency group.
            existing = self.read(key)
            if existing is not None:
                return existing
        else:
            headers["x-oss-forbid-overwrite"] = "true"
        try:
            self.bucket.put_object(key, data, headers=headers)
            return data
        except self.oss.exceptions.ServerError as exc:
            if exc.code != "FileAlreadyExists":
                raise
            existing = self.read(key)
            if existing is None:
                raise ValueError(
                    f"Concurrent object disappeared: {key}"
                ) from exc
            return existing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    compare = commands.add_parser("compare-release")
    compare.add_argument("--base-root", type=Path, required=True)
    compare.add_argument("--candidate-root", type=Path, required=True)
    release = commands.add_parser("release")
    release.add_argument("--artifacts-root", type=Path, required=True)
    release.add_argument("--project-root", type=Path)
    release.add_argument(
        "--identity-prefix", default="metadata/plugins/release-identities"
    )
    release.add_argument("--bucket")
    mode = release.add_mutually_exclusive_group()
    mode.add_argument("--publish", action="store_true")
    mode.add_argument("--check-only", action="store_true")
    release.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.command == "compare-release":
        try:
            compare_release_sources(args.base_root, args.candidate_root)
        except (OSError, ValueError) as exc:
            print(f"::error::{exc}", file=sys.stderr)
            return 1
        return 0
    bucket = args.bucket
    if bucket is None:
        bucket = os.environ.get("OSS_BUCKET", "qwenpaw-download")
    access_key_id = os.environ.get("OSS_ACCESS_KEY_ID")
    offline = args.dry_run and not access_key_id
    if args.check_only:
        access_key_secret = os.environ.get("OSS_ACCESS_KEY_SECRET")
        offline = offline and not access_key_secret
        if not offline and not (
            access_key_id
            and access_key_secret
            and os.environ.get("OSS_ENDPOINT")
        ):
            release.error("OSS credentials are required for preflight")
        if offline:
            print(
                "Read-only plugin preflight (offline; OSS history not checked)"
            )
        else:
            print("Read-only plugin preflight against OSS")
    try:
        check_release(
            args.artifacts_root,
            None if offline else lambda: OSSStore(bucket),
            project_root=args.project_root,
            identity_prefix=args.identity_prefix,
            publish=args.publish,
            dry_run=args.dry_run or args.check_only,
            baseline=json.loads(
                Path(__file__)
                .with_name("channel_release_baseline.json")
                .read_text()
            ),
        )
    except (
        Exception
    ) as exc:  # CLI failures must never become successful releases.
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
