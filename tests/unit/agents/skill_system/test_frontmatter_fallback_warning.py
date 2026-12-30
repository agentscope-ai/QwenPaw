# -*- coding: utf-8 -*-
"""Broken skill frontmatter must warn instead of failing silently
(#9401 item 21)."""

import logging

from qwenpaw.agents.skill_system.store import (
    read_skill_content_and_metadata_from_dir,
)


def _write_skill(directory, body: str):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(body, encoding="utf-8")
    return directory


def test_broken_frontmatter_falls_back_and_warns(tmp_path, caplog):
    skill_dir = _write_skill(
        tmp_path / "broken-skill",
        "---\nname: [unclosed\n  bad yaml: :\n---\nBody line.\n",
    )

    with caplog.at_level(logging.WARNING):
        result = read_skill_content_and_metadata_from_dir(
            "broken-skill",
            skill_dir,
            source="test",
        )

    assert result is not None
    content, metadata = result
    assert "Body line." in content
    # Fallback metadata keeps the skill usable, with the directory name.
    assert metadata["name"] == "broken-skill"
    assert metadata["description"] == ""
    warnings = [
        record
        for record in caplog.records
        if "invalid SKILL.md frontmatter" in record.getMessage()
    ]
    assert warnings, "the frontmatter parse failure must be logged"
    assert "broken-skill" in warnings[0].getMessage()


def test_valid_frontmatter_does_not_warn(tmp_path, caplog):
    skill_dir = _write_skill(
        tmp_path / "good-skill",
        "---\nname: good-skill\ndescription: Works fine.\n---\nBody.\n",
    )

    with caplog.at_level(logging.WARNING):
        result = read_skill_content_and_metadata_from_dir(
            "good-skill",
            skill_dir,
            source="test",
        )

    assert result is not None
    _, metadata = result
    assert metadata["description"] == "Works fine."
    assert not [
        record
        for record in caplog.records
        if "invalid SKILL.md frontmatter" in record.getMessage()
    ]


def test_missing_body_metadata_still_reads(tmp_path):
    """A SKILL.md without any frontmatter is not a parse failure."""
    skill_dir = _write_skill(tmp_path / "plain-skill", "Just text.\n")

    result = read_skill_content_and_metadata_from_dir(
        "plain-skill",
        skill_dir,
        source="test",
    )

    assert result is not None
    _, metadata = result
    assert metadata["name"] == "plain-skill"
