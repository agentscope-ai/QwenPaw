# -*- coding: utf-8 -*-
"""Regression tests for Windows PowerPoint COM guidance in PPTX skills."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from packaging.version import Version

SKILLS_ROOT = (
    Path(__file__).resolve().parents[4]
    / "src"
    / "qwenpaw"
    / "agents"
    / "skills"
)


def _windows_com_section(content: str) -> str:
    """Return the Windows COM section, including its heading."""
    match = re.search(
        (
            r"^### Windows[:：][^\r\n]*PowerPoint COM[^\r\n]*.*?"
            r"(?=^##(?!#)|^###(?!#)|\Z)"
        ),
        content,
        flags=re.MULTILINE | re.DOTALL,
    )
    if match is None:
        raise AssertionError("No Windows PowerPoint COM section was found")
    return match.group(0)


def _has_consecutive_finally(text: str) -> bool:
    """Detect two finally clauses attached to the same try block."""
    for match in re.finditer(r"\bfinally\s*\{", text):
        depth = 0
        for index in range(match.end() - 1, len(text)):
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
                if depth == 0:
                    if re.match(r"\s*finally\b", text[index + 1 :]):
                        return True
                    break
    return False


def _power_com_example(section: str) -> str:
    """Return the PowerShell block that creates the PowerPoint COM app."""
    for match in re.finditer(
        r"```powershell\r?\n(.*?)```",
        section,
        flags=re.DOTALL,
    ):
        block = match.group(1)
        if "New-Object -ComObject PowerPoint.Application" in block:
            return block

    raise AssertionError("No PowerPoint COM PowerShell example was found")


@pytest.mark.parametrize(
    ("language", "prohibition_phrase"),
    [("zh", "绝不调用"), ("en", "Never call")],
)
def test_pptx_skill_documents_safe_windows_com_export(
    language: str,
    prohibition_phrase: str,
) -> None:
    """Both PPTX variants prohibit process-wide PowerPoint cleanup."""
    skill_md = SKILLS_ROOT / f"pptx-{language}" / "SKILL.md"
    content = skill_md.read_text(encoding="utf-8")

    version_match = re.search(
        r'^\s*builtin_skill_version: "([^"]+)"',
        content,
        flags=re.MULTILINE,
    )
    assert version_match is not None
    assert Version(version_match.group(1)) > Version("2.0")

    section = _windows_com_section(content)
    assert "PowerPoint.Application" in section
    assert any(
        prohibition_phrase in line
        and "$app.Quit()" in line
        and "Stop-Process" in line
        and "taskkill" in line
        for line in section.splitlines()
    )

    example = _power_com_example(section)
    assert "$presentations = $app.Presentations" in example
    assert (
        "$pres = $presentations.Open($src, $true, $false, $false)" in example
    )
    assert '$pres.Export($out, "PNG", 1600, 900)' in example
    assert "$pres.Close()" in example
    assert "ReleaseComObject($pres)" in example
    assert "ReleaseComObject($presentations)" in example
    assert "ReleaseComObject($app)" in example
    assert "[GC]::Collect()" in example
    assert "[GC]::WaitForPendingFinalizers()" in example
    assert (
        'Join-Path $env:TEMP ("pptx-export-" '
        '+ [guid]::NewGuid().ToString("N"))' in example
    )
    assert "C:\\path\\to\\pptx-export" not in example
    assert "Get-ChildItem -LiteralPath $out -Filter *.PNG" in example
    assert not _has_consecutive_finally(example)

    for line in example.splitlines():
        if "Write-Error" in line:
            assert "-ErrorAction Continue" in line

    for block in re.findall(
        r"```powershell\r?\n(.*?)```",
        section,
        flags=re.DOTALL,
    ):
        assert "Quit" not in block
        assert "Stop-Process" not in block
        assert "taskkill" not in block


def test_consecutive_finally_detector_detects_newline_and_inline_forms() -> (
    None
):
    """The detector catches both spellings of an invalid double finally."""
    newline_form = "try {}\nfinally {}\nfinally {}"
    inline_form = "try { } finally { } finally { }"
    deeply_nested_form = """try {}
finally {
    if ($x) {
        try {} finally {}
    }
}
finally {}"""
    nested_form = """try {
    try {
        Do-Thing
    }
    finally {
        Cleanup
    }
}
finally {
    Cleanup-Outer
}"""

    assert _has_consecutive_finally(newline_form)
    assert _has_consecutive_finally(inline_form)
    assert _has_consecutive_finally(deeply_nested_form)
    assert not _has_consecutive_finally(nested_form)


@pytest.mark.parametrize("language", ["zh", "en"])
def test_pptx_skill_dependency_guidance_is_path_specific(
    language: str,
) -> None:
    """COM export is not blocked by dependencies used only by other paths."""
    skill_md = SKILLS_ROOT / f"pptx-{language}" / "SKILL.md"
    content = skill_md.read_text(encoding="utf-8")

    if language == "zh":
        assert "按任务和导出路径检查依赖，未使用的路径不检查" in content
        assert "走 LibreOffice/PDF 视觉 QA 路径" in content
        assert "走 Windows PowerPoint COM 视觉 QA 回退路径" in content
        assert "要求 LibreOffice 可用" in content
        assert "`pdftoppm` 在 `PATH` 中可调用" in content
        assert "`pdf2image` 经实际转换确认能调用 Poppler 后端" in content
        assert (
            "不要求 LibreOffice 或 `pdftoppm`，二者缺失不得阻断 COM 导出"
            in content
        )
    else:
        assert "Check dependencies by task and export path" in content
        assert "The LibreOffice/PDF visual-QA path" in content
        assert "The Windows PowerPoint COM visual-QA fallback" in content
        assert "requires that LibreOffice is available" in content
        assert "`pdftoppm` is callable through `PATH`" in content
        assert (
            "`pdf2image` has been confirmed to invoke its Poppler backend "
            "by an actual conversion"
        ) in content
        assert (
            "does not require LibreOffice or `pdftoppm`, and missing either "
            "must not block COM export"
        ) in content


def test_windows_com_heading_match_does_not_cross_headings() -> None:
    """The section matcher cannot start at an unrelated Windows heading."""
    content = (
        "### Windows: unrelated\n\nOther content.\n\n"
        "### Windows: Exporting with PowerPoint COM (when LibreOffice is unavailable)\n\n"
        "COM body.\n"
    )
    section = _windows_com_section(content)
    assert section.startswith(
        "### Windows: Exporting with PowerPoint COM (when LibreOffice is unavailable)"
    )
    assert "Other content." not in section


def test_windows_com_section_includes_fourth_level_headings() -> None:
    """A fourth-level heading does not end the COM section."""
    content = (
        "### Windows: Exporting with PowerPoint COM "
        "(when LibreOffice is unavailable)\n\n"
        "COM body.\n\n"
        "#### Cleanup details\n\n"
        "Nested cleanup guidance.\n\n"
        "## Next section\n"
    )
    section = _windows_com_section(content)
    assert "#### Cleanup details" in section
    assert "Nested cleanup guidance." in section
