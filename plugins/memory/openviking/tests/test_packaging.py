# -*- coding: utf-8 -*-
"""Release artifact identity and historical download preservation."""

import hashlib
import json
import shutil
import zipfile
from copy import deepcopy
from pathlib import Path

from scripts.pack.generate_plugin_metadata import discover_and_pack
from scripts.pack.merge_plugin_index import merge_indexes


def test_release_package_keeps_previous_download_entry(tmp_path):
    plugin_root = Path(__file__).parents[1]
    plugins_root = tmp_path / "plugins"
    source = plugins_root / "memory" / "openviking"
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
        only=["memory-openviking"],
    )

    assert not failed
    new_id = "memory-openviking-1.0.1"
    old_id = "memory-openviking-1.0.0"
    assert set(index["files"]) == {new_id}
    new_entry = index["files"][new_id]
    archive = dist_root / "memory" / "memory-openviking" / f"{new_id}.zip"
    assert new_entry["filename"] == archive.name
    assert (
        new_entry["url"]
        == f"{cdn_prefix}/memory/memory-openviking/{new_id}.zip"
    )
    assert new_entry["version"] == "1.0.1"
    assert new_entry["qwenpaw_version"]["min"] == "2.3.0b3"
    assert (
        new_entry["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    )
    with zipfile.ZipFile(archive) as package:
        manifest = json.loads(package.read("memory-openviking/plugin.json"))
        assert manifest["version"] == "1.0.1"
        assert manifest["qwenpaw_version"]["min"] == "2.3.0b3"
        assert "memory-openviking/frontend/dist/index.js" in package.namelist()
        assert (
            "memory-openviking/tests/test_plugin.py" not in package.namelist()
        )
        assert (
            "packaging"
            in package.read("memory-openviking/requirements.txt")
            .decode()
            .splitlines()
        )

    old_entry = {
        "id": old_id,
        "plugin_id": "memory-openviking",
        "version": "1.0.0",
        "filename": f"{old_id}.zip",
        "url": f"{cdn_prefix}/memory/memory-openviking/{old_id}.zip",
        "sha256": "0" * 64,
        "qwenpaw_version": {"min": "2.2.1b1"},
    }
    historical_index = {
        "files": {old_id: old_entry},
        "platforms": {"memory": {"versions": [old_id]}},
    }
    expected_old_entry = deepcopy(old_entry)
    expected_new_entry = deepcopy(new_entry)

    merged = merge_indexes(index, historical_index)

    assert set(merged["files"]) == {old_id, new_id}
    assert merged["files"][old_id] == expected_old_entry
    assert merged["files"][new_id] == expected_new_entry
    assert historical_index["files"][old_id] == expected_old_entry
    assert new_entry["url"] != old_entry["url"]
    assert merged["platforms"]["memory"]["versions"] == [new_id, old_id]
