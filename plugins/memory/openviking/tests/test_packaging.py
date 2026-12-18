# -*- coding: utf-8 -*-
"""Release artifact identity and historical download preservation."""

import hashlib
import json
import shutil
import zipfile
from copy import deepcopy
from pathlib import Path

import pytest

from scripts.pack.generate_plugin_metadata import discover_and_pack
from scripts.pack.merge_plugin_index import merge_indexes


@pytest.mark.parametrize(
    ("plugin_name", "version", "minimum_host", "previous_versions"),
    [
        (
            "openviking",
            "1.0.2",
            "2.3.0b3",
            [("1.0.0", "2.2.1b1"), ("1.0.1", "2.3.0b3")],
        ),
        ("powercontext", "1.0.1", "2.2.1b1", [("1.0.0", "2.2.1b1")]),
    ],
)
def test_release_package_keeps_previous_download_entries(
    tmp_path,
    plugin_name,
    version,
    minimum_host,
    previous_versions,
):
    plugin_root = Path(__file__).parents[2] / plugin_name
    plugin_id = f"memory-{plugin_name}"
    plugins_root = tmp_path / "plugins"
    source = plugins_root / "memory" / plugin_name
    shutil.copytree(
        plugin_root,
        source,
        ignore=shutil.ignore_patterns("__pycache__", "node_modules", "dist"),
    )
    frontend_entry = source / "frontend" / "dist" / "index.js"
    frontend_entry.parent.mkdir(parents=True)
    frontend_entry.write_text("export default {};\n", encoding="utf-8")
    dist_root = tmp_path / "dist"
    cdn_prefix = "https://example.invalid/files/plugins"

    index, failed = discover_and_pack(
        plugins_root,
        dist_root,
        cdn_prefix,
        only=[plugin_id],
    )

    assert not failed
    new_id = f"{plugin_id}-{version}"
    assert set(index["files"]) == {new_id}
    new_entry = index["files"][new_id]
    archive = dist_root / "memory" / plugin_id / f"{new_id}.zip"
    assert new_entry["filename"] == archive.name
    assert new_entry["url"] == f"{cdn_prefix}/memory/{plugin_id}/{new_id}.zip"
    assert new_entry["version"] == version
    assert new_entry["qwenpaw_version"]["min"] == minimum_host
    assert (
        new_entry["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    )
    with zipfile.ZipFile(archive) as package:
        manifest = json.loads(package.read(f"{plugin_id}/plugin.json"))
        assert manifest["version"] == version
        assert manifest["qwenpaw_version"]["min"] == minimum_host
        assert f"{plugin_id}/frontend/dist/index.js" in package.namelist()
        assert not any(
            name.startswith(f"{plugin_id}/tests/")
            for name in package.namelist()
        )
        if plugin_name == "openviking":
            assert (
                "packaging"
                in package.read(f"{plugin_id}/requirements.txt")
                .decode()
                .splitlines()
            )

    old_entries = {}
    old_ids = []
    for previous_version, previous_minimum in previous_versions:
        old_id = f"{plugin_id}-{previous_version}"
        old_ids.insert(0, old_id)
        old_entries[old_id] = {
            "id": old_id,
            "plugin_id": plugin_id,
            "version": previous_version,
            "filename": f"{old_id}.zip",
            "url": f"{cdn_prefix}/memory/{plugin_id}/{old_id}.zip",
            "sha256": "0" * 64,
            "qwenpaw_version": {"min": previous_minimum},
        }
    historical_index = {
        "files": old_entries,
        "platforms": {"memory": {"versions": old_ids}},
    }
    expected_history = deepcopy(historical_index)
    expected_new_entry = deepcopy(new_entry)

    merged = merge_indexes(index, historical_index)

    assert set(merged["files"]) == {*old_ids, new_id}
    assert merged["files"][new_id] == expected_new_entry
    assert historical_index == expected_history
    for old_id in old_ids:
        assert merged["files"][old_id] == expected_history["files"][old_id]
        assert new_entry["url"] != merged["files"][old_id]["url"]
    assert merged["platforms"]["memory"]["versions"] == [new_id, *old_ids]
