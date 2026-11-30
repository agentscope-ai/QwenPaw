# -*- coding: utf-8 -*-
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from qwenpaw.personal_library.content_extractor import (
    DocumentExtractionError,
    SEARCHABLE_EXTENSIONS,
    extract_searchable_text,
)


def _zip_bytes(files: dict[str, str]) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _pdf_bytes(text: str) -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects.append(
        b"<< /Length "
        + str(len(stream)).encode("ascii")
        + b" >>\nstream\n"
        + stream
        + b"\nendstream"
    )
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, value in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(value)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(output)


@pytest.mark.parametrize("suffix", [".md", ".mdx", ".txt", ".csv", ".json", ".ndjson", ".yaml", ".adoc"])
def test_extracts_common_text_documents(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"资料{suffix}"
    path.write_text("威盾防水 W8 指标", encoding="utf-8")

    assert extract_searchable_text(path) == "威盾防水 W8 指标"


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-32", "gb18030"])
def test_reads_bounded_multibyte_text_without_whole_file_read(tmp_path, monkeypatch, encoding):
    path = tmp_path / "资料.txt"
    path.write_bytes("防水\r\n参数尾部".encode(encoding))

    def reject_whole_file(_path):
        raise AssertionError("raw file must not be read as a byte array")

    monkeypatch.setattr(Path, "read_bytes", reject_whole_file)
    assert extract_searchable_text(path, max_characters=6) == "防水\r\n参数"


def test_extracts_text_pdf(tmp_path: Path) -> None:
    path = tmp_path / "指标.pdf"
    path.write_bytes(_pdf_bytes("Waterproof pressure 0.3MPa 120 minutes"))

    content = extract_searchable_text(path)

    assert "0.3MPa" in content
    assert "120 minutes" in content
    assert extract_searchable_text(path, max_characters=11) == content[:11]


@pytest.mark.parametrize("extension", ["pptx", "pptm", "ppsx", "ppsm", "potx", "potm"])
def test_extracts_presentation_slides_in_order(tmp_path: Path, extension: str) -> None:
    path = tmp_path / f"方案.{extension}"
    path.write_bytes(
        _zip_bytes(
            {
                "ppt/slides/slide2.xml": '<p:sld xmlns:p="p" xmlns:a="a"><a:t>第二页：施工节点</a:t></p:sld>',
                "ppt/slides/slide1.xml": '<p:sld xmlns:p="p" xmlns:a="a"><a:t>第一页：W8系统</a:t><a:t>不透水</a:t></p:sld>',
                "ppt/notesSlides/notesSlide1.xml": '<p:notes xmlns:p="p" xmlns:a="a"><a:t> waterproof </a:t><a:t>pressure </a:t></p:notes>',
            }
        )
    )

    content = extract_searchable_text(path)

    assert content.index("第一页：W8系统") < content.index("第二页：施工节点")
    assert "不透水" in content
    assert content.endswith("[第 1 页备注]\nwaterproof pressure")


@pytest.mark.parametrize("extension", ["xlsx", "xlsm", "xltx", "xltm"])
def test_extracts_spreadsheet_cells(tmp_path: Path, extension: str) -> None:
    path = tmp_path / f"参数.{extension}"
    path.write_bytes(
        _zip_bytes(
            {
                "xl/sharedStrings.xml": (
                    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    "<si><t>不透水性</t></si><si><t>0.3MPa</t></si></sst>"
                ),
                "xl/worksheets/sheet1.xml": (
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c>'
                    '<c r="B1" t="s"><v>1</v></c><c r="C1"><v>120</v></c>'
                    "</row></sheetData></worksheet>"
                ),
            }
        )
    )

    content = extract_searchable_text(path)

    assert "不透水性\t0.3MPa\t120" in content


def test_extracts_tail_row_from_large_expanded_spreadsheet_xml(tmp_path: Path) -> None:
    path = tmp_path / "参数.xlsx"
    name = "xl/worksheets/sheet1.xml"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        with archive.open(name, mode="w") as sheet:
            sheet.write(b"<worksheet><sheetData>")
            row = b"<row><c><v>10</v>" + (b" " * 8_192) + b"</c></row>"
            for _ in range(4_200):
                sheet.write(row)
            sheet.write(b'<row><c t="inlineStr"><is><t>TAILROW31</t></is></c></row></sheetData></worksheet>')
        assert archive.getinfo(name).file_size > 32 * 1024 * 1024

    assert extract_searchable_text(path).endswith("TAILROW31")


@pytest.mark.parametrize("extension", ["docx", "docm", "dotx", "dotm"])
def test_extracts_word_without_reading_embedded_macros(tmp_path: Path, extension: str) -> None:
    path = tmp_path / f"文档.{extension}"
    path.write_bytes(
        _zip_bytes(
            {
                "word/document.xml": '<w:document xmlns:w="w"><w:p><w:t>施工标准</w:t></w:p></w:document>',
                "word/vbaProject.bin": "THIS_IS_NOT_DOCUMENT_TEXT",
            }
        )
    )

    assert extract_searchable_text(path) == "施工标准"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_rejects_office_xml_dtd(tmp_path: Path, encoding: str) -> None:
    path = tmp_path / "unsafe.docx"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        source = (" " * (64 * 1024 - 3)) + '<!DOCTYPE document [<!ENTITY value "DOCTYPE text">]>'
        archive.writestr(
            "word/document.xml",
            (source + "<document><p><t>&value;</t></p></document>").encode(encoding),
        )

    with pytest.raises(DocumentExtractionError, match="unsafe_document_xml"):
        extract_searchable_text(path)


def test_extracts_rtf_chinese_and_skips_non_body_destinations(tmp_path: Path) -> None:
    path = tmp_path / "资料.rtf"
    path.write_bytes(
        rb"{\rtf1\ansi\ansicpg936 {\fonttbl{\f0 hidden;}}"
        rb"\'ce\'c4\'b5\'b5\par \uc1\u20320?\u22909? "
        rb"{\object\bin4 {}{}}{\*\generator private;}{\field{\*\fldinst hidden URL}{\fldrslt W8}}"
        rb"\par \u-10179?\u-8704? report}"
    )

    content = extract_searchable_text(path)
    assert content == "文档\n你好 W8\n😀 report"
    assert extract_searchable_text(path, max_characters=10) == content[:10]


@pytest.mark.parametrize("extension", ["odt", "odp", "ods", "ott", "otp", "ots"])
def test_extracts_open_document_text(tmp_path: Path, extension: str) -> None:
    path = tmp_path / f"规范.{extension}"
    path.write_bytes(
        _zip_bytes(
            {
                "content.xml": (
                    '<office:document-content xmlns:office="urn:o" xmlns:text="urn:t">'
                    "<text:p>耐候性要求</text:p><text:p>企业标准</text:p>"
                    "</office:document-content>"
                )
            }
        )
    )

    assert "耐候性要求\n企业标准" in extract_searchable_text(path)


def test_declares_all_supported_enterprise_document_extensions() -> None:
    assert {
        "md",
        "txt",
        "pdf",
        "docx",
        "pptx",
        "xlsx",
        "odt",
        "odp",
        "ods",
    } <= SEARCHABLE_EXTENSIONS
