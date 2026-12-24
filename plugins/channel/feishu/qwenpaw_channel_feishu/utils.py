# -*- coding: utf-8 -*-
"""Feishu channel helpers (session id, sender display, markdown, table)."""

from collections.abc import Iterator
from itertools import groupby
import json
import re
from typing import Any, Dict, List, Optional

from qwenpaw.app.channels.utils import split_text

from .constants import FEISHU_CONTENT_MAX_BYTES, FEISHU_SESSION_ID_SUFFIX_LEN


def short_session_id_from_full_id(full_id: str) -> str:
    """Use last N chars of full_id (chat_id or open_id) as session_id."""
    n = FEISHU_SESSION_ID_SUFFIX_LEN
    return full_id[-n:] if len(full_id) >= n else full_id


def sender_display_string(
    nickname: Optional[str],
    sender_id: str,
) -> str:
    """Build sender display as nickname#last4(sender_id), like DingTalk."""
    nick = (nickname or "").strip() if isinstance(nickname, str) else ""
    sid = (sender_id or "").strip()
    suffix = sid[-4:] if len(sid) >= 4 else (sid or "????")
    return f"{(nick or 'unknown')}#{suffix}"


def extract_json_key(content: Optional[str], *keys: str) -> Optional[str]:
    """Parse JSON content and return first present key."""
    if not content:
        return None
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    for k in keys:
        v = data.get(k) or data.get(k.replace("_", "").lower())
        if v:
            return str(v).strip()
    return None


# Magic bytes mapping for common file formats
_MAGIC_BYTES_MAP = [
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF8", "gif"),
    (b"%PDF", "pdf"),
    (b"PK\x03\x04", "zip"),  # Also docx, xlsx, pptx
    (b"ID3", "mp3"),
    (b"\xff\xfb", "mp3"),
    (b"\xff\xfa", "mp3"),
    (b"OggS", "ogg"),
    (b"fLaC", "flac"),
    (b"\x1aE\xdf\xa3", "webm"),
]


def detect_file_ext(data: bytes, default: str = "bin") -> str:
    """Detect file extension from magic bytes."""
    if not data:
        return default
    # Check simple magic bytes
    for magic, ext in _MAGIC_BYTES_MAP:
        if data.startswith(magic):
            return ext
    # Special cases needing offset checks
    if data[:4] == b"RIFF" and len(data) > 12 and data[8:12] == b"WEBP":
        return "webp"
    if len(data) > 8 and data[4:8] == b"ftyp":
        return "mp4"
    # JPEG: starts with FFD8FF
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    return default


# ---- shared element text extraction ----

# Tags whose "text" (or "content") field should be collected.
_TEXT_TAGS = frozenset(
    {
        "text",
        "code_block",
        "md",
        "plain_text",
        "lark_md",
        "markdown",
        "button",
    },
)

# Keys that may contain nested child elements.
_CHILD_KEYS = ("elements", "columns", "body", "content", "actions")


def _collect_select_parts(item: dict, parts: list[str]) -> None:
    """Extract text from select/overflow/date_picker elements."""
    placeholder = item.get("placeholder")
    if isinstance(placeholder, str) and placeholder.strip():
        parts.append(placeholder.strip())
    options = item.get("options")
    if isinstance(options, list):
        for opt in options:
            if isinstance(opt, str) and opt.strip():
                parts.append(opt.strip())
            elif isinstance(opt, dict):
                opt_text = opt.get("text") or opt.get("value") or ""
                if isinstance(opt_text, str) and opt_text.strip():
                    parts.append(opt_text.strip())


def _collect_table_parts(item: dict, parts: list[str]) -> None:
    """Extract text from a native table component."""
    columns = item.get("columns") or []
    col_names = [c.get("name", "") for c in columns if isinstance(c, dict)]
    headers = [
        c.get("display_name", "") for c in columns if isinstance(c, dict)
    ]
    if headers:
        parts.append(" | ".join(headers))
    rows = item.get("rows") or []
    for row in rows:
        if isinstance(row, dict):
            cells = [str(row.get(n, "")) for n in col_names]
            parts.append(" | ".join(cells))


def _collect_link_parts(item: dict, parts: list[str]) -> None:
    """Extract text from an anchor (a) element."""
    text = item.get("text", "")
    href = item.get("href", "")
    if href:
        parts.append(f"[{text}]({href})" if text else href)
    elif text:
        parts.append(text.strip())


def _collect_plain_text(item: dict, parts: list[str]) -> None:
    """Extract text/content from a tag in _TEXT_TAGS."""
    text = item.get("text") or item.get("content") or ""
    if isinstance(text, dict):
        text = text.get("content") or text.get("text") or ""
    if isinstance(text, str) and text.strip():
        parts.append(text.strip())


def _collect_text_parts(item: Any, parts: list[str]) -> None:
    """Recursively visit a Feishu element tree and collect text.

    Handles:
    * ``list`` -- iterate and recurse.
    * ``dict`` with ``tag`` -- extract text/link/at based on tag type,
      then recurse into child keys (*elements*, *columns*, *body*,
      *content*).
    * Everything else is silently ignored.
    """
    if isinstance(item, list):
        for sub in item:
            _collect_text_parts(sub, parts)
        return
    if not isinstance(item, dict):
        return

    tag = item.get("tag", "")

    if tag in _TEXT_TAGS:
        _collect_plain_text(item, parts)
    elif tag == "a":
        _collect_link_parts(item, parts)
    elif tag == "at":
        user_name = item.get("user_name") or item.get("user_id")
        if isinstance(user_name, str) and user_name.strip():
            parts.append(f"@{user_name.strip()}")
    elif tag in (
        "select_static",
        "select_person",
        "overflow",
        "date_picker",
        "picker_time",
        "picker_datetime",
    ):
        _collect_select_parts(item, parts)
    elif tag == "table":
        _collect_table_parts(item, parts)

    # Recurse into nested structures (column_set, column, div, ...)
    for child_key in _CHILD_KEYS:
        children = item.get(child_key)
        if isinstance(children, list):
            _collect_text_parts(children, parts)


def _extract_structured_text(
    content: Optional[str],
    blocks_key: str = "content",
) -> Optional[str]:
    """Shared parser for post / interactive card content.

    *blocks_key* is the top-level JSON key that holds the element tree
    (``"content"`` for post messages, ``"elements"`` for interactive cards).
    """
    if not content:
        return None
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    parts: list[str] = []

    title = data.get("title")
    header = data.get("header")
    if isinstance(header, dict):
        title_obj = header.get("title")
        if isinstance(title_obj, dict):
            title = title_obj.get("content") or title
        elif isinstance(title_obj, str):
            title = title_obj or title
    if isinstance(title, str) and title.strip():
        parts.append(title.strip())

    blocks = data.get(blocks_key) or []
    # CardKit v2 cards nest elements under "body" (body.elements),
    # fall back to body-nested key when top-level is empty.
    if not blocks:
        body = data.get("body")
        if isinstance(body, dict):
            blocks = body.get(blocks_key) or []
    if isinstance(blocks, list):
        _collect_text_parts(blocks, parts)

    return " ".join(parts) if parts else None


def extract_post_text(content: Optional[str]) -> Optional[str]:
    """Extract plain text from Feishu post message content."""
    return _extract_structured_text(content, blocks_key="content")


def extract_interactive_text(content: Optional[str]) -> Optional[str]:
    """Extract text from a Feishu interactive card.

    Delegates to the shared ``_extract_structured_text`` with
    ``blocks_key="elements"``.
    """
    return _extract_structured_text(content, blocks_key="elements")


def _iter_post_items(content: Optional[str]) -> Iterator[dict[str, Any]]:
    if not content:
        return
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return
    if not isinstance(data, dict):
        return
    content_blocks = data.get("content")
    if not isinstance(content_blocks, list):
        return
    for block in content_blocks:
        if not isinstance(block, list):
            continue
        for item in block:
            if isinstance(item, dict):
                yield item


def _extract_post_keys(
    content: Optional[str],
    tag: str,
    key_name: str,
) -> list[str]:
    """Extract key_name values from items matching tag in post content."""
    keys: list[str] = []
    for item in _iter_post_items(content):
        if item.get("tag") == tag:
            key = item.get(key_name)
            if isinstance(key, str) and key.strip():
                keys.append(key.strip())
    return keys


_MENTION_ALL_TOKEN = re.compile(r"@_all(?![A-Za-z0-9_])")


def has_broadcast_mention(message_type: str, content: str) -> bool:
    """Detect Feishu broadcast mentions encoded in text or post content."""
    if message_type == "text":
        text = extract_json_key(content, "text") or ""
        return bool(
            _MENTION_ALL_TOKEN.search(text) or '<at user_id="all">' in text,
        )
    if message_type == "post":
        for item in _iter_post_items(content):
            tag = item.get("tag")
            if tag == "at":
                user_id = item.get("user_id")
                if isinstance(user_id, str) and user_id.strip() in {
                    "all",
                    "@_all",
                }:
                    return True
            elif tag == "text":
                text = item.get("text")
                if isinstance(text, str) and _MENTION_ALL_TOKEN.search(text):
                    return True
    return False


def extract_post_image_keys(content: Optional[str]) -> list[str]:
    """Extract image_key list from Feishu post message content."""
    return _extract_post_keys(content, "img", "image_key")


def extract_post_media_file_keys(content: Optional[str]) -> list[str]:
    """Extract file_key list from ``tag=media`` blocks in post content."""
    return _extract_post_keys(content, "media", "file_key")


def _parse_md_table(table_lines: List[str]) -> Optional[Dict[str, Any]]:
    """Parse GFM table lines into a Feishu native table component dict."""
    # Filter out empty lines kept in block
    lines = [ln for ln in table_lines if ln.strip()]
    if len(lines) < 2:
        return None
    # Row 0: header, Row 1: separator (---|---), Row 2+: data rows
    sep_idx = None
    for i, ln in enumerate(lines):
        # Separator row: only contains |, -, :, spaces
        if re.match(r"^\s*\|[\s\-\:\|]+\|\s*$", ln):
            sep_idx = i
            break
    if sep_idx is None or sep_idx == 0:
        return None

    def split_row(line: str) -> List[str]:
        # Strip leading/trailing | and split
        stripped = line.strip()
        if stripped.startswith("|"):
            stripped = stripped[1:]
        if stripped.endswith("|"):
            stripped = stripped[:-1]
        return [c.strip() for c in stripped.split("|")]

    headers = split_row(lines[0])
    if not headers:
        return None
    # Build column keys (safe ASCII slugs)
    col_keys = [f"col{i}" for i in range(len(headers))]

    # Parse alignment from separator line (e.g., |:---|:--:|---:|)
    def parse_alignment(sep_line: str) -> List[str]:
        cells = split_row(sep_line)
        alignments = []
        for cell in cells:
            stripped = cell.strip()
            if stripped.startswith(":") and stripped.endswith(":"):
                alignments.append("center")
            elif stripped.endswith(":"):
                alignments.append("right")
            else:
                alignments.append("left")
        return alignments

    alignments = (
        parse_alignment(lines[sep_idx])
        if sep_idx is not None
        else ["left"] * len(headers)
    )

    # Build column definitions with auto width and parsed alignment.
    columns = [
        {
            "name": col_keys[i],
            "display_name": headers[i],
            "width": "auto",
            "horizontal_align": (
                alignments[i] if i < len(alignments) else "left"
            ),
        }
        for i in range(len(headers))
    ]
    rows = []
    for line in lines[sep_idx + 1 :]:
        cells = split_row(line)
        row: Dict[str, Any] = {}
        for i, key in enumerate(col_keys):
            cell_text = cells[i] if i < len(cells) else ""
            # Strip Markdown emphasis; table cells are plain strings.
            cell_text = re.sub(r"[*_]{1,2}(.+?)[*_]{1,2}", r"\1", cell_text)
            row[key] = cell_text
        rows.append(row)
    if not rows:
        return None
    return {
        "tag": "table",
        "page_size": min(max(len(rows), 10), 50),
        "columns": columns,
        "rows": rows,
    }


_LINE_ENDING = re.compile(rf"(\r\n?|\n)")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_LIST_ITEM_RE = re.compile(rf"^ {{0,3}}(?:[-+*]|\d{{1,9}}[.)]) {{1,4}}")
_INLINE_FENCE_RE = re.compile(
    rf"(?<![\\`~])(`{{3,}}|~{{3,}})(?![`~])[ \t]*[\w.+#-]*[ \t]*$",
)
_CODE_SPAN_RE = re.compile(rf"(?<![\\`])(`+)(?!`).*?(?<!`)\1(?!`)")
_TABLE_ROW_RE = re.compile(r"^\s*\|")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$")

_MarkdownLine = tuple[str, str, bool]


def _next_fence(line: str, fence: str) -> str:
    """Return the fence that is open after *line* ("" outside code)."""
    match = _FENCE_RE.match(line)
    if not match:
        return fence
    run, rest = match.group(1), match.group(2)
    if fence:
        closes = (
            run[0] == fence[0] and len(run) >= len(fence) and not rest.strip()
        )
        return "" if closes else fence
    if run[0] == "`" and "`" in rest:
        return ""
    return run


def _attached_fence(line: str) -> re.Match[str] | None:
    """Find a code fence appended to a label or bot prefix."""
    match = _INLINE_FENCE_RE.search(line)
    if match is None:
        return None
    prefix = line[: match.start()]
    has_label = prefix.rstrip().endswith((f":", f"：", f"]"))
    if not prefix.strip() or not (has_label or prefix.endswith(f"  ")):
        return None
    spans = _CODE_SPAN_RE.finditer(line)
    if any(span.end() == match.end(1) for span in spans):
        return None
    return match


def _has_attached_closer(lines: list[str], marker: str, indent: int) -> bool:
    """Find a closer before leaving the list or starting another block."""
    margin = f" " * indent
    for line in lines:
        if indent and line.strip() and not line.startswith(margin):
            break
        content = line[indent:]
        if not _next_fence(content, marker):
            return True
        if _next_fence(content, f"").startswith(marker):
            break
    return False


def _scan_markdown(text: str) -> list[_MarkdownLine]:
    """Protect fences and quotes and split supported attached openers."""
    parts = _LINE_ENDING.split(text)
    lines = parts[::2]
    endings = [*parts[1::2], f""]
    result: list[_MarkdownLine] = []
    fence = f""
    indent = 0
    for index, (line, ending) in enumerate(zip(lines, endings)):
        if indent and line.strip() and not line.startswith(f" " * indent):
            fence, indent = f"", 0
        syntax = line[indent:]
        if not fence and syntax.lstrip().startswith(f">"):
            result.append((line, ending, True))
            continue

        item = _LIST_ITEM_RE.match(syntax) if not fence else None
        item_indent = item.end() if item else 0
        content = syntax[item_indent:]
        next_fence = _next_fence(content, fence)
        if not (fence or next_fence):
            attached = _attached_fence(content)
            if attached and _has_attached_closer(
                lines[index + 1 :],
                attached[1],
                item_indent,
            ):
                offset = item_indent + attached.start()
                result.append((line[:offset], ending, False))
                line = f" " * item_indent + line[offset:]
                next_fence = attached[1]
        if next_fence and item:
            indent = item_indent
        result.append((line, ending, bool(fence or next_fence)))
        fence = next_fence
        if not fence:
            indent = 0
    return result


def normalize_feishu_md(text: str) -> str:
    """Normalize attached fences for the final streaming card."""
    lines = _scan_markdown(text)
    return f"".join(f"{line}{ending}" for line, ending, _ in lines)


def _render_markdown(lines: list[_MarkdownLine], *, card: bool = False) -> str:
    """Trim outer whitespace without stripping code lines."""
    start, end = 0, len(lines)
    while start < end and not (lines[start][2] or lines[start][0].strip()):
        start += 1
    while start < end and not (lines[end - 1][2] or lines[end - 1][0].strip()):
        end -= 1
    if start == end:
        return f""

    parts = []
    for line, ending, protected in lines[start:end]:
        if card and not protected:
            line = _HEADING_RE.sub(rf"**\1**", line)
        parts.append(f"{line}{ending}")
    content = f"".join(parts).removesuffix(lines[end - 1][1])
    if not lines[start][2]:
        content = content.lstrip()
    if not lines[end - 1][2]:
        content = content.rstrip()
    return content


_MAX_TABLES_PER_CARD = 5


def _is_table_row(line: _MarkdownLine) -> bool:
    return not line[2] and bool(_TABLE_ROW_RE.match(line[0]))


def _card_elements(lines: list[_MarkdownLine]) -> List[Dict[str, Any]]:
    """Interleave Markdown with the existing Feishu table components."""
    elements: List[Dict[str, Any]] = []
    for is_table, group in groupby(lines, _is_table_row):
        block = list(group)
        if is_table:
            table = _parse_md_table([line for line, _, _ in block])
            if table:
                elements.append(table)
                continue
        content = _render_markdown(block, card=True)
        if content:
            elements.append({f"tag": f"markdown", f"content": content})
    return elements


def _build_elements(text: str) -> List[Dict[str, Any]]:
    """Build card elements with a Markdown fallback for empty content."""
    elements = _card_elements(_scan_markdown(text))
    return elements or [{f"tag": f"markdown", f"content": text}]


def _split_elements(
    elements: List[Dict[str, Any]],
) -> List[List[Dict[str, Any]]]:
    """Split elements into chunks, each with at most _MAX_TABLES_PER_CARD."""
    chunks: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    # Non-table elements buffered until we know which chunk they belong to.
    pending: List[Dict[str, Any]] = []
    table_count = 0
    for elem in elements:
        if elem.get("tag") == "table":
            if table_count >= _MAX_TABLES_PER_CARD:
                # Flush current chunk; pending text belongs to next chunk.
                chunks.append(current)
                current = list(pending)
                table_count = 0
            else:
                current.extend(pending)
            pending = []
            current.append(elem)
            table_count += 1
        else:
            pending.append(elem)
    # Remaining pending text follows the last table chunk.
    current.extend(pending)
    if current:
        chunks.append(current)
    return chunks


def build_interactive_content(text: str) -> str:
    """Build an interactive card JSON with mixed markdown + native table."""
    elements = _build_elements(text)
    card = {"elements": elements}
    return json.dumps(card, ensure_ascii=False)


def _card_chunks(elements: List[Dict[str, Any]]) -> list[str]:
    return [
        json.dumps({f"elements": chunk}, ensure_ascii=False)
        for chunk in _split_elements(elements)
    ]


def build_interactive_content_chunks(text: str) -> list[str]:
    """Build card JSON chunks from Markdown, with or without tables."""
    return _card_chunks(_build_elements(text))


def prepare_feishu_text(
    text: str,
    *,
    allow_table_card: bool,
) -> tuple[str, list[str]]:
    """Prepare a rich-text post or card chunks from the same parsed source."""
    lines = _scan_markdown(text)
    if allow_table_card and any(_is_table_row(line) for line in lines):
        elements = _card_elements(lines)
        if any(element[f"tag"] == f"table" for element in elements):
            return f"", _card_chunks(elements)
    return _render_markdown(lines), []


_MIN_SPLIT_LEN = 500


def _content_bytes(content: str) -> int:
    """Measure content as the escaped JSON string sent to Feishu."""
    return len(json.dumps(content, ensure_ascii=False).encode("utf-8"))


def prepare_feishu_messages(
    text: str,
    *,
    allow_table_card: bool,
) -> list[tuple[str, str]]:
    """Render text as (message type, content) pairs within the size limit."""
    max_len = len(text)
    while True:
        messages = []
        for piece in split_text(text, max_len=max_len):
            body, cards = prepare_feishu_text(
                piece,
                allow_table_card=allow_table_card,
            )
            if cards:
                messages.extend(("interactive", card) for card in cards)
                continue
            post = {"zh_cn": {"content": [[{"tag": "md", "text": body}]]}}
            messages.append(("post", json.dumps(post, ensure_ascii=False)))
        if max_len <= _MIN_SPLIT_LEN or all(
            _content_bytes(content) <= FEISHU_CONTENT_MAX_BYTES
            for _, content in messages
        ):
            return messages
        max_len = max(max_len // 2, _MIN_SPLIT_LEN)
