# -*- coding: utf-8 -*-
"""统一提取个人资料库文档中的可检索文本。"""

from __future__ import annotations

import codecs
import re
import zipfile
from collections.abc import Iterator
from io import StringIO
from pathlib import Path
from xml.etree import ElementTree


TEXT_EXTENSIONS = frozenset(
    {
        "md",
        "mdx",
        "markdown",
        "txt",
        "csv",
        "tsv",
        "json",
        "jsonl",
        "ndjson",
        "yaml",
        "yml",
        "toml",
        "xml",
        "html",
        "htm",
        "log",
        "rst",
        "ini",
        "cfg",
        "conf",
        "adoc",
        "asciidoc",
        "sql",
    }
)
_WORD_EXTENSIONS = frozenset({"docx", "docm", "dotx", "dotm"})
_PRESENTATION_EXTENSIONS = frozenset({"pptx", "pptm", "ppsx", "ppsm", "potx", "potm"})
_SPREADSHEET_EXTENSIONS = frozenset({"xlsx", "xlsm", "xltx", "xltm"})
OPEN_XML_EXTENSIONS = _WORD_EXTENSIONS | _PRESENTATION_EXTENSIONS | _SPREADSHEET_EXTENSIONS
OPEN_DOCUMENT_EXTENSIONS = frozenset({"odt", "odp", "ods", "ott", "otp", "ots"})
SEARCHABLE_EXTENSIONS = frozenset(
    {*TEXT_EXTENSIONS, *OPEN_XML_EXTENSIONS, *OPEN_DOCUMENT_EXTENSIONS, "pdf", "rtf"}
)

_MAX_XML_MEMBER_BYTES = 128 * 1024 * 1024
_MAX_XML_TOTAL_BYTES = 256 * 1024 * 1024
_MAX_XML_DEPTH = 256
_MAX_SHARED_STRINGS = 1_000_000
_MAX_SHARED_STRING_CHARS = 32_000_000
_MAX_RTF_BYTES = 32 * 1024 * 1024
_MAX_EXTRACTED_CHARS = 5_000_000


class DocumentExtractionError(ValueError):
    """文档存在但无法安全提取可检索文本。"""


def extract_searchable_text(
    path: Path,
    *,
    max_characters: int = _MAX_EXTRACTED_CHARS,
    filename: str | None = None,
) -> str:
    """按扩展名提取正文，原始资料文件不会被修改。"""
    if max_characters <= 0:
        raise ValueError("invalid_extraction_character_limit")
    extension = Path(filename or path.name).suffix.casefold().lstrip(".")
    if extension not in SEARCHABLE_EXTENSIONS:
        raise DocumentExtractionError("unsupported_library_document_type")
    try:
        if extension in TEXT_EXTENSIONS:
            return _extract_plain_text(path, max_characters)
        elif extension == "pdf":
            return _extract_pdf(path, max_characters)
        elif extension == "rtf":
            return _extract_rtf(path, max_characters)
        elif extension in _WORD_EXTENSIONS:
            return _extract_docx(path, max_characters)
        elif extension in _PRESENTATION_EXTENSIONS:
            return _extract_pptx(path, max_characters)
        elif extension in _SPREADSHEET_EXTENSIONS:
            return _extract_xlsx(path, max_characters)
        else:
            return _extract_open_document(path, max_characters)
    except DocumentExtractionError:
        raise
    except (OSError, zipfile.BadZipFile, ElementTree.ParseError, RuntimeError, ValueError) as exc:
        raise DocumentExtractionError("invalid_library_document") from exc


def _extract_plain_text(path: Path, limit: int) -> str:
    with path.open("rb") as source:
        prefix = source.read(4)
    if prefix.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        with path.open("r", encoding="utf-32", newline="") as source:
            return source.read(limit)
    if prefix.startswith((b"\xff\xfe", b"\xfe\xff")):
        with path.open("r", encoding="utf-16", newline="") as source:
            return source.read(limit)
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            with path.open("r", encoding=encoding, newline="") as source:
                return source.read(limit)
        except UnicodeDecodeError:
            continue
    with path.open("r", encoding="utf-8", errors="replace", newline="") as source:
        return source.read(limit)


class _BoundedText:
    def __init__(self, limit: int) -> None:
        self.remaining = limit
        self._output = StringIO()

    def add(self, text: str, separator: str = "") -> None:
        if not text or not self.remaining:
            return
        if self._output.tell() and separator:
            separator = separator[: self.remaining]
            self._output.write(separator)
            self.remaining -= len(separator)
        text = text[: self.remaining]
        self._output.write(text)
        self.remaining -= len(text)

    def content(self) -> str:
        return self._output.getvalue()


def _extract_pdf(path: Path, limit: int) -> str:
    try:
        from pypdf import PdfReader

        output = _BoundedText(limit)
        with path.open("rb") as source:
            reader = PdfReader(source)
            for index, page in enumerate(reader.pages, 1):
                text = (page.extract_text() or "").strip()
                if text:
                    output.add(f"[第 {index} 页]\n{text}", "\n\n")
                if not output.remaining:
                    break
        return output.content()
    except Exception as exc:  # pypdf may expose parser-specific exception types
        raise DocumentExtractionError("invalid_pdf_document") from exc


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def _node_text(root: ElementTree.Element, tag_name: str = "t") -> str:
    return "".join(
        node.text or "" for node in root.iter() if _local_name(node.tag) == tag_name
    )


def _natural_key(value: str) -> list[object]:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", value)]


class _OfficeXML:
    """逐段读取 Word、PowerPoint、Excel 和 OpenDocument 的受控 XML 成员。"""

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self.archive = archive
        self.total_bytes = 0

    def elements(
        self, name: str, tags: set[str],
    ) -> Iterator[ElementTree.Element]:
        try:
            info = self.archive.getinfo(name)
        except KeyError as exc:
            raise DocumentExtractionError("missing_document_content") from exc
        self.total_bytes += info.file_size
        if (
            info.file_size > _MAX_XML_MEMBER_BYTES
            or self.total_bytes > _MAX_XML_TOTAL_BYTES
        ):
            raise DocumentExtractionError("document_content_too_large")

        parser = ElementTree.XMLPullParser(events=("start", "end"))
        stack: list[ElementTree.Element] = []
        matched_level = 0
        tail = b""
        with self.archive.open(info) as source:
            while block := source.read(64 * 1024):
                # Office XML does not use DTDs. Match UTF-8/UTF-16 prologues,
                # also when a declaration is split across read boundaries.
                probe = tail + block.replace(b"\x00", b"")
                if b"<!DOCTYPE" in probe:
                    raise DocumentExtractionError("unsafe_document_xml")
                tail = probe[-8:]
                parser.feed(block)
                for event, element in parser.read_events():
                    if event == "start":
                        stack.append(element)
                        if len(stack) > _MAX_XML_DEPTH:
                            raise DocumentExtractionError("document_content_too_large")
                        if not matched_level and _local_name(element.tag) in tags:
                            matched_level = len(stack)
                        continue
                    if matched_level == len(stack):
                        yield element
                        matched_level = 0
                    stack.pop()
                    if not matched_level:
                        if stack:
                            stack[-1].remove(element)
                        element.clear()
            parser.close()


def _extract_docx(path: Path, limit: int) -> str:
    output = _BoundedText(limit)
    with zipfile.ZipFile(path) as archive:
        xml = _OfficeXML(archive)
        names = ["word/document.xml"]
        names.extend(
            sorted(
                (
                    name
                    for name in archive.namelist()
                    if re.fullmatch(
                        r"word/(?:header|footer)\d+\.xml|word/(?:footnotes|endnotes|comments)\.xml",
                        name,
                    )
                ),
                key=_natural_key,
            )
        )
        for name in names:
            separator = "\n\n"
            for paragraph in xml.elements(name, {"p"}):
                text = _node_text(paragraph).strip()
                if text:
                    output.add(text, separator)
                    separator = "\n"
                    if not output.remaining:
                        return output.content()
    return output.content()


def _extract_pptx(path: Path, limit: int) -> str:
    output = _BoundedText(limit)
    with zipfile.ZipFile(path) as archive:
        xml = _OfficeXML(archive)
        slide_names = sorted(
            (
                name
                for name in archive.namelist()
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
            ),
            key=_natural_key,
        )
        note_names = sorted(
            (
                name
                for name in archive.namelist()
                if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", name)
            ),
            key=_natural_key,
        )
        for index, name in enumerate(slide_names, 1):
            has_text = False
            for node in xml.elements(name, {"t"}):
                text = (node.text or "").strip()
                if not text:
                    continue
                if not has_text:
                    output.add(f"[第 {index} 页]\n", "\n\n")
                output.add(text, "\n" if has_text else "")
                has_text = True
                if not output.remaining:
                    return output.content()
        for index, name in enumerate(note_names, 1):
            note_limit = output.remaining
            note = _BoundedText(note_limit)
            for node in xml.elements(name, {"t"}):
                text = node.text or ""
                if note.remaining == note_limit:
                    text = text.lstrip()
                note.add(text)
                if not note.remaining:
                    break
            content = note.content()
            if note.remaining:
                content = content.rstrip()
            if content:
                output.add(f"[第 {index} 页备注]\n{content}", "\n\n")
            if not output.remaining:
                return output.content()
    return output.content()


def _extract_xlsx(path: Path, limit: int) -> str:
    output = _BoundedText(limit)
    with zipfile.ZipFile(path) as archive:
        xml = _OfficeXML(archive)
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared_chars = 0
            for item in xml.elements("xl/sharedStrings.xml", {"si"}):
                value = _node_text(item)
                shared_chars += len(value)
                if len(shared_strings) >= _MAX_SHARED_STRINGS or shared_chars > _MAX_SHARED_STRING_CHARS:
                    raise DocumentExtractionError("document_content_too_large")
                shared_strings.append(value.strip())

        sheet_names = sorted(
            (
                name
                for name in archive.namelist()
                if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)
            ),
            key=_natural_key,
        )
        for sheet_index, name in enumerate(sheet_names, 1):
            has_rows = False
            for row in xml.elements(name, {"row"}):
                row_text = _spreadsheet_row(row, shared_strings, output.remaining)
                if not row_text:
                    continue
                if not has_rows:
                    output.add(f"[工作表 {sheet_index}]\n", "\n\n")
                output.add(row_text, "\n" if has_rows else "")
                has_rows = True
                if not output.remaining:
                    return output.content()
    return output.content()


def _spreadsheet_row(
    row: ElementTree.Element,
    shared_strings: list[str],
    limit: int,
) -> str:
    output = _BoundedText(limit)
    has_cells = has_value = False
    for cell in row:
        if _local_name(cell.tag) != "c":
            continue
        if has_cells:
            output.add("\t")
        has_cells = True
        cell_type = cell.attrib.get("t", "")
        value_node = next((child for child in cell if _local_name(child.tag) == "v"), None)
        if cell_type == "inlineStr":
            value = _node_text(cell)
        elif value_node is None or value_node.text is None:
            value = ""
        elif cell_type == "s":
            try:
                index = int(value_node.text)
                value = shared_strings[index] if index >= 0 else value_node.text
            except (ValueError, IndexError):
                value = value_node.text
        elif cell_type == "b":
            value = "TRUE" if value_node.text == "1" else "FALSE"
        else:
            value = value_node.text
        value = value.strip()
        if value:
            has_value = True
            output.add(value)
        if has_value and not output.remaining:
            break
    return output.content() if has_value else ""


def _extract_open_document(path: Path, limit: int) -> str:
    output = _BoundedText(limit)
    with zipfile.ZipFile(path) as archive:
        for node in _OfficeXML(archive).elements("content.xml", {"p", "h"}):
            output.add("".join(node.itertext()).strip(), "\n")
            if not output.remaining:
                break
    return output.content()


_RTF_TOKEN = re.compile(
    rb"\\(?P<word>[A-Za-z]+)(?P<argument>-?[0-9]+)? ?"
    rb"|(?P<hex>(?:\\'[0-9a-fA-F]{2}){1,4096})"
    rb"|\\(?P<symbol>[^\r\n])"
    rb"|(?P<group>[{}])"
    rb"|(?P<text>[^\\{}\r\n]+)"
    rb"|[\r\n]+"
)
_RTF_IGNORED_DESTINATIONS = frozenset({
    b"fonttbl", b"colortbl", b"stylesheet", b"listtable", b"listoverridetable",
    b"info", b"pict", b"object", b"objdata", b"fldinst", b"filetbl", b"generator",
})
_RTF_CONTROL_TEXT = {
    b"par": "\n", b"line": "\n", b"row": "\n", b"cell": "\t", b"tab": "\t",
    b"emdash": "—", b"endash": "–", b"bullet": "•", b"lquote": "‘",
    b"rquote": "’", b"ldblquote": "“", b"rdblquote": "”",
}
_RTF_CONTROL_SYMBOLS = {b"\\": "\\", b"{": "{", b"}": "}", b"~": "\u00a0", b"_": "‑"}


def _extract_rtf(path: Path, limit: int) -> str:
    """提取 RTF 正文，跳过嵌入对象、图片、格式表和字段指令。"""
    with path.open("rb") as source:
        data = source.read(_MAX_RTF_BYTES + 1)
    if len(data) > _MAX_RTF_BYTES:
        raise DocumentExtractionError("document_content_too_large")
    if not data.lstrip().startswith(b"{\\rtf1"):
        raise DocumentExtractionError("invalid_rtf_document")

    output = _BoundedText(limit)
    state_stack: list[tuple[bool, str, int]] = []
    ignored, encoding, fallback_width = False, "cp1252", 1
    fallback = offset = 0
    high_surrogate: int | None = None

    def add_text(value: str) -> None:
        nonlocal high_surrogate
        if not value:
            return
        if high_surrogate is not None:
            output.add("\ufffd")
            high_surrogate = None
        output.add(value)

    while offset < len(data) and output.remaining:
        token = _RTF_TOKEN.match(data, offset)
        if token is None:
            raise DocumentExtractionError("invalid_rtf_document")
        offset = token.end()
        group = token["group"]
        if group == b"{":
            if len(state_stack) >= _MAX_XML_DEPTH:
                raise DocumentExtractionError("document_content_too_large")
            state_stack.append((ignored, encoding, fallback_width))
            fallback = 0
            continue
        if group == b"}":
            if not state_stack:
                raise DocumentExtractionError("invalid_rtf_document")
            ignored, encoding, fallback_width = state_stack.pop()
            fallback = 0
            if not state_stack:
                break
            continue
        if not state_stack:
            continue

        word = token["word"]
        symbol = token["symbol"]
        if word == b"bin":
            argument = token["argument"]
            if argument is None or len(argument) > 10:
                raise DocumentExtractionError("invalid_rtf_document")
            length = int(argument)
            if length < 0 or offset + length > len(data):
                raise DocumentExtractionError("invalid_rtf_document")
            offset += length
        if symbol == b"*" or word in _RTF_IGNORED_DESTINATIONS:
            ignored = True
        if ignored:
            continue

        raw = token["text"]
        if token["hex"]:
            raw = bytes.fromhex(token["hex"].replace(b"\\'", b"").decode("ascii"))
        if raw is not None:
            skipped = min(len(raw), fallback)
            fallback -= skipped
            decoded = raw[skipped: skipped + output.remaining * 4].decode(encoding, errors="replace")
            add_text(decoded)
        elif symbol in _RTF_CONTROL_SYMBOLS:
            if fallback:
                fallback -= 1
            else:
                add_text(_RTF_CONTROL_SYMBOLS[symbol])
        elif word in _RTF_CONTROL_TEXT:
            add_text(_RTF_CONTROL_TEXT[word])
        elif word in {b"ansi", b"mac", b"pc", b"pca"}:
            encoding = {b"ansi": "cp1252", b"mac": "mac_roman", b"pc": "cp437", b"pca": "cp850"}[word]
        elif word in {b"ansicpg", b"uc", b"u"}:
            argument = token["argument"]
            if argument is None or len(argument) > 10:
                raise DocumentExtractionError("invalid_rtf_document")
            number = int(argument)
            if word == b"ansicpg" and number > 0:
                try:
                    encoding = codecs.lookup(f"cp{number}").name
                except LookupError:
                    continue
            elif word == b"uc":
                fallback_width = max(0, min(32, number))
            elif word == b"u":
                unit = number & 0xFFFF
                if 0xD800 <= unit <= 0xDBFF:
                    if high_surrogate is not None:
                        output.add("\ufffd")
                    high_surrogate = unit
                elif 0xDC00 <= unit <= 0xDFFF and high_surrogate is not None:
                    output.add(chr(0x10000 + ((high_surrogate - 0xD800) << 10) + unit - 0xDC00))
                    high_surrogate = None
                else:
                    add_text("\ufffd" if 0xDC00 <= unit <= 0xDFFF else chr(unit))
                fallback = fallback_width

    if output.remaining and state_stack:
        raise DocumentExtractionError("invalid_rtf_document")
    if high_surrogate is not None:
        output.add("\ufffd")
    return output.content()
