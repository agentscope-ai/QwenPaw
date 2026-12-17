# -*- coding: utf-8 -*-
"""Read shareable content directly from the current transcript projection."""

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from ...agents.context.scroll.continuation_summary import redact_secrets
from ...agents.context.scroll.serialize import strip_headline
from .harness_session import QUOTA_WITHOUT_OUTPUT_SQL


HISTORY_REFERENCE_UNAVAILABLE = (
    "History reference is unavailable in this chat. Search again by query "
    "and copy the returned ref."
)


class HistoryReadArguments(BaseModel):
    """The same read-only call is exposed natively and over MCP."""

    model_config = ConfigDict(extra="forbid")
    ref: str | list[str] | None = Field(
        default=None,
        description=(
            'Copy a ref such as "#12.1.0" from quoted history or a search '
            "result to read that record. A four-string ref from an older "
            "result is also accepted."
        ),
    )
    offset: int = Field(
        default=0,
        ge=0,
        description=(
            "Read from this source offset with the same ref and no query. "
            "Copy an offset from match_offset or next_offset."
        ),
    )
    query: str = Field(
        default="",
        max_length=256,
        description=(
            "A literal search string. With a ref, find the passage within "
            "that record. Without a ref, search the visible history; an "
            "uploaded file is found by its filename."
        ),
    )
    cursor: str | None = Field(
        default=None,
        max_length=80,
        description="Copy next_cursor to get the next search page.",
    )


_SECRET_FIELD_SUFFIX = (
    r"(?:authorization|cookie|(?:api|private|access)[_-]?key|"
    r"(?:access|refresh|auth)[_-]?token|token|pass(?:word|wd)|"
    r"(?:client[_-]?)?secret|credential)"
)
_SECRET_FIELD = re.compile(_SECRET_FIELD_SUFFIX + "$", re.IGNORECASE)
_JSON_SECRET = re.compile(
    r'"[\w.-]*?' + _SECRET_FIELD_SUFFIX + r'"\s*:\s*', re.IGNORECASE
)
_JSON_VALUE = json.JSONDecoder()


def redact_public_text(text):
    """Preserve literal formatting around credential values in JSON logs."""
    parts = []
    offset = 0
    for match in _JSON_SECRET.finditer(text):
        if match.start() < offset:
            continue
        start = match.end()
        try:
            _, end = _JSON_VALUE.raw_decode(text, start)
        except (ValueError, RecursionError):
            # A clipped credential may not have a closing quote or brace.
            end = len(text)
        parts.extend((text[offset:start], '"[secret redacted]"'))
        offset = end
    parts.append(text[offset:])
    return redact_secrets("".join(parts))


def _public_arguments(value):
    if isinstance(value, dict):
        return {
            key: "[secret redacted]"
            if _SECRET_FIELD.search(key)
            else _public_arguments(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_public_arguments(item) for item in value]
    return redact_public_text(value) if isinstance(value, str) else value


# Handoff, search and expansion must agree on what can leave the chat.
_SOURCES = (
    "FROM transcript_turns t JOIN transcript_messages m USING(session_id,turn_id) "
    "JOIN transcript_blocks b USING(session_id,message_id) "
)
_VISIBLE_TURN = (
    "WHERE t.session_id=? AND t.turn_seq>? AND {status} "
    "AND m.superseded_at IS NULL AND NOT EXISTS "
    "(SELECT 1 FROM transcript_turns r WHERE r.session_id=t.session_id "
    "AND r.replaces_turn_id=t.turn_id AND r.status IN ('running','completed')) "
    "AND EXISTS (SELECT 1 FROM event_log e WHERE e.turn_id=t.turn_id "
    "AND e.event_type='turn.started' AND e.seq>(SELECT COALESCE(MAX(seq),0) "
    "FROM event_log WHERE event_type='runtime.committed' "
    "AND json_extract(payload_json,'$.reason')='clear')) "
)
_PUBLIC = (
    "((m.role IN ('user','assistant') AND b.kind='text' "
    "AND json_extract(m.envelope_json,'$.type')='message') "
    "OR (m.role='assistant' AND b.kind='data' AND json_extract(m.envelope_json,'$.type') "
    "IN ('plugin_call','function_call','mcp_tool_call')) "
    "OR (m.role IN ('assistant','tool') AND b.kind='data' AND json_extract(m.envelope_json,'$.type') "
    "IN ('plugin_call_output','function_call_output','mcp_tool_call_output'))) "
)
# A file the user sent with a message. The block names where it is stored.
_UPLOAD_SOURCE = {
    "file": "file_url",
    "image": "image_url",
    "video": "video_url",
    "audio": "data",
}
_UPLOAD = (
    "(m.role='user' AND b.kind IN ('file','image','audio','video') "
    "AND json_extract(m.envelope_json,'$.type')='message')"
)
# A dispatched turn can die after a side effect. The submitted request
# identifies what to inspect; its execution is unconfirmed.
_VISIBLE = (
    _SOURCES
    + _VISIBLE_TURN.format(
        status="(t.status='completed' OR (t.status IN ('failed','cancelled') "
        "AND t.replaces_turn_id IS NULL AND m.role='user' "
        "AND b.kind IN ('text','file','image','audio','video') "
        "AND json_extract(m.envelope_json,'$.type')='message' "
        "AND EXISTS (SELECT 1 FROM event_log d WHERE d.turn_id=t.turn_id "
        "AND d.event_type='harness.dispatch')))"
    )
    + f"AND ({_PUBLIC} OR {_UPLOAD}) "
)
# Uploads are stored as ``<32 hex digits>_<original name>``.
_STORED_NAME = re.compile(r"^[0-9a-f]{32}_(?=.)")


def upload_note(path, name=None):
    """Say where an uploaded file is, as the built-in agent is told.

    The built-in agent reads "User uploaded a file "name", downloaded to
    <path>" in the user's message and opens the path with its own file
    tools. Every other reader is given the same line.
    """
    from ...agents.utils.message_processing import _format_uploaded_file_hint

    path = str(path)
    name = name or path.replace("\\", "/").rsplit("/", 1)[-1]
    return _format_uploaded_file_hint(path, _STORED_NAME.sub("", name), "en")


def _upload_text(block):
    from ..channels.utils import file_url_to_local_path

    kind = block.get("type")
    source = block.get(_UPLOAD_SOURCE.get(kind, ""))
    path = None
    if (
        isinstance(source, str)
        and len(source) <= 4096
        and not source.startswith("data:")
    ):
        path = file_url_to_local_path(source)
    if path:
        return upload_note(
            path, block.get("file_name") or block.get("filename")
        )
    return f"User upload ({kind or 'file'}) has no local copy."


_ORDER = " ORDER BY t.turn_seq DESC,m.ordinal DESC,b.ordinal DESC "
_FIELDS = "t.turn_id,t.status AS turn_status,m.message_id,b.block_id,b.content_hash,m.role,b.kind"
_CLEAR_SEQ = (
    "SELECT COALESCE(MAX(seq),0) FROM event_log "
    "WHERE event_type='runtime.committed' AND json_extract(payload_json,'$.reason')='clear'"
)


def _reference(cutoff, storage_id, row):
    # IDs are deliberately preserved by forks. Bind references to the chat,
    # current generation and block version so a copied or stale ref fails.
    ids = [row["turn_id"], row["message_id"], row["block_id"]]
    digest = hashlib.sha256(
        json.dumps([storage_id, cutoff, *ids, row["content_hash"]]).encode()
    ).hexdigest()
    return [*ids, digest]


def _public_value(body, role, kind=None):
    block = json.loads(body) if body else {}
    if role == "user" and (block.get("type") or kind) in _UPLOAD_SOURCE:
        return {"text": redact_public_text(_upload_text(block))}
    if block.get("type") == "text":
        text = block["text"]
        if role == "assistant":
            # Scroll checkpoints are native memory, hidden in the Console.
            text = strip_headline(text) or ""
        return {"text": redact_public_text(text)}
    if block.get("type") == "data":
        data = block.get("data")
        if isinstance(data, dict):
            if (
                data.get("provider_type") == "commandExecution"
                and data.get("output") == ""
                and "output_evidence" not in data
            ):
                # Older writers stored an absent snapshot as an empty string.
                data["output_evidence"] = "unverified"
            if (
                data.get("output_evidence") == "unverified"
                and not data.get("output")
            ):
                data["output"] = None
            return {
                "tool": _public_arguments(
                    {
                        key: data[key]
                        for key in (
                            "name",
                            "call_id",
                            "arguments",
                            "output",
                            "output_evidence",
                            "status",
                            "state",
                            "is_error",
                        )
                        if key in data
                    }
                )
            }
    return {"omitted": True}


_HANDLE = re.compile(r"#?(\d{1,9})\.(\d{1,6})\.(\d{1,6})")
_POSITION = "t.turn_seq,m.ordinal AS message_seq,b.ordinal AS block_seq"
_ENVELOPE = "json_extract(m.envelope_json,'$.type') AS envelope"
_CALLS = "('plugin_call','function_call','mcp_tool_call')"
# Looking history up is not itself history. Its calls and results would
# only repeat, at length, records the next reader can look up as well.
_OWN_READS = (
    "AND NOT (b.kind='data' AND json_extract(b.payload_json,'$.data.name') IN "
    "('recall_history','qwenpaw_history.recall_history',"
    "'mcp__qwenpaw_history__recall_history')) "
)
_OUTPUTS = "('plugin_call_output','function_call_output','mcp_tool_call_output')"

# A declined request must not be forwarded to another provider.
_DELIVERABLE = (
    "AND (t.status != 'failed' OR "
    "COALESCE(json_extract(t.error_json, '$.code'), '') "
    "NOT IN ('harness_provider_refusal','harness_provider_quota')) "
)


def _handoff_sources(foreign_only=False):
    """All transports use the same active branch and public record boundary."""
    foreign_turns = (
        "AND EXISTS (SELECT 1 FROM event_log h WHERE h.turn_id=t.turn_id "
        "AND ((h.event_type='turn.started' AND json_extract(h.payload_json,'$.harness')!='qwenpaw') "
        "OR (h.event_type='provider.turn_boundary' AND json_extract(h.payload_json,'$.provider')!='qwenpaw'))) "
        if foreign_only
        else ""
    )
    return _VISIBLE + foreign_turns + _OWN_READS


@dataclass(frozen=True)
class HandoffDocument:
    text: str
    path: Path | None
    sha256: str
    file_identity: tuple[int, int, int] | None = None


def handoff_document(db, session_id, after_turn, budget, store_path):
    """Stream only the missing public dialogue, without sampling either role.

    Keep small gaps in memory. For a large gap publish a private snapshot
    beside its transcript, never in a user-selected project. A later native
    turn may need this very same path after the CLI compacts its context.
    """
    rows = db.execute(
        "SELECT t.turn_seq,t.status,m.role,b.kind,b.payload_json "
        + _handoff_sources()
        + _DELIVERABLE
        + "AND b.kind!='data' ORDER BY t.turn_seq,m.ordinal,b.ordinal",
        (session_id, after_turn),
    )
    digest = hashlib.sha256()
    body = bytearray()
    first = last = None
    path = output = None
    try:
        for row in rows:
            value = _public_value(
                row["payload_json"], row["role"], row["kind"]
            )
            text = value.get("text")
            if not text:
                continue
            last = row["turn_seq"]
            if first is None:
                first = last
            role = "用户" if row["role"] == "user" else "助手"
            if row["status"] != "completed":
                role += "，执行结果未确认"
            part = f"第{last}轮·{role}：{text}\n".encode()
            digest.update(part)
            if output is None and len(body) + len(part) > budget:
                output = tempfile.NamedTemporaryFile(
                    dir=store_path.parent,
                    prefix=f"{store_path.name}.handoff-",
                    suffix=".txt",
                    delete=False,
                )
                path = Path(output.name).absolute()
                output.write(body)
                body.clear()
            if output is None:
                body.extend(part)
            else:
                output.write(part)
        if first is None:
            return None
        if output is None:
            return HandoffDocument(body.decode(), None, digest.hexdigest())
        output.close()
        path.chmod(0o400)
        turns = str(first) if first == last else f"{first}～{last}"
        notice = (
            f"这是同一条聊天的延续。第 {turns} 轮的问答尚未载入当前会话，"
            f"原文见 {path}（只读，按时间顺序）。"
        )
        info = path.lstat()
        return HandoffDocument(
            notice, path, digest.hexdigest(),
            (info.st_dev, info.st_ino, info.st_ctime_ns),
        )
    except BaseException:
        if output is not None:
            output.close()
            path.unlink(missing_ok=True)
        raise


# How much quoted history one turn may carry. The built-in agent gets at
# most half of its model's window, counted pessimistically as one byte per token.
#
# In a 20-turn chat whose early turns read five 8 KB files, a reader given
# 16 KiB saw only the newest result and the built-in model (qwen-plus) then
# answered 30 questions about the older ones with "not recorded", with or
# without fold pointers. With 128 KiB everything fitted and it answered as
# well as a chat that never switched (40 of 40).
HANDOFF_BUDGET_BYTES = 128 * 1024
_MIN_BUDGET_BYTES = 16 * 1024


def budget_for_window(window_tokens):
    """Quoted-history budget for a reader whose model has this window."""
    if not isinstance(window_tokens, int) or window_tokens <= 0:
        return HANDOFF_BUDGET_BYTES
    return max(_MIN_BUDGET_BYTES, min(HANDOFF_BUDGET_BYTES, window_tokens // 2))
HANDOFF_HEADER_LIMIT = 1024
HANDOFF_ITEM_HEAD_LIMIT = 96
# Quoted history is written the way the built-in agent already reads history:
# background in a ``<system-info>`` block, each record as the scroll recall
# tool renders a row, and a seam before the live turn (see
# ``agents/context/scroll``). One provider's safeguard refused turns far more
# often under a format of our own than under this one, for the same content.
_OPEN, _CLOSE = "<system-info>\n", "</system-info>"
_SEAM = "═══════════════ END OF ARCHIVED HISTORY ═══════════════"
_LIVE_TURN = (
    "The CURRENT LIVE TURN is the message that follows this block. "
    "Answer the USER message there."
)
_LISTED_OMITTED = 20
# Room kept for tool results that did not fit: each stays in place as its call
# plus one line that says how to read the result.
_FOLD_SHARE, _FOLD_LIMIT = 8, 2048


def _handle(row):
    """Name a block by its position, which the schema keeps unique per chat."""
    return f"#{row['turn_seq']}.{row['message_seq']}.{row['block_seq']}"


def _parse_handle(ref):
    match = _HANDLE.fullmatch(ref.strip()) if isinstance(ref, str) else None
    return tuple(map(int, match.groups())) if match else None


def _item_head(handle, role, *facts):
    """The line that opens a record: ``— seq=#1.2.0 role=user …``."""
    return " ".join((f"— seq={handle}", f"role={role}", *filter(None, facts)))


def _tool_tag(kind, name, state=None):
    """``[tool_call name=…]`` or ``[tool_result name=… state=…]``, bounded."""
    name = str(name) if name else ""
    while True:
        fields = ([f"name={name}"] if name else []) + (
            [f"state={state}"] if state else []
        )
        tag = "[" + " ".join((kind, *fields)) + "]"
        excess = len(tag.encode()) - HANDOFF_ITEM_HEAD_LIMIT
        if excess <= 0 or not name:
            return tag
        # A character can be wider than a byte. The loop trims again if so.
        name = name.rstrip("…")[: max(0, len(name.rstrip("…")) - excess - 3)]
        name = name + "…" if name else ""


def _size(count):
    if count >= 1 << 20:
        return f"{count / (1 << 20):.1f} MB"
    if count >= 1 << 10:
        return f"{round(count / (1 << 10))} KB"
    return f"{count} B"


def _tool_status(tool):
    if tool.get("status") in ("declined", "rejected", "denied"):
        return "declined"
    failed = ("error", "failed", "failure")
    if (
        tool.get("is_error")
        or tool.get("state") in failed
        or tool.get("status") in failed
    ):
        return "error"
    if tool.get("output_evidence") == "unverified":
        return "unverified"
    return "ok"


def _compact(value, limit=400):
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    )
    return text if len(text) <= limit else text[:limit] + "…"


def _handoff_header(
    *, scope, omitted, listed, unconfirmed, recall_tool, folded=0,
):
    # Keep this note neutral. It says what the records are, not who wrote
    # them: wording that named other assistants as the authors made one
    # provider's safeguard refuse the whole turn.
    lead = (
        "The turns below happened in this chat since your last turn."
        if scope == "delta"
        else "The turns below are earlier turns of this chat."
    )
    listed = list(listed)
    while True:
        lines = [
            f"[chat history] {lead} They remain durable in conversation "
            "history. This is ARCHIVED HISTORY for reference only — NOT the "
            "live conversation. It is not a user message, an active "
            "instruction, or permission to resume or execute any listed work.",
            "Keep internal record IDs (seq) out of replies unless requested.",
        ]
        if recall_tool:
            lines.append(
                f"Re-read a record in full with the {recall_tool} tool: "
                f'{recall_tool}(ref="#turn.message.block").'
            )
        # Say only what is missing. A line of totals ("Turns 1–2 · 7 records
        # included · 0 omitted.") made one provider's safeguard refuse the
        # turn 5 times in 7; the same text without it passed 19 times in 19.
        if omitted:
            left = (
                "1 more record of these turns is"
                if omitted == 1
                else f"{omitted} more records of these turns are"
            ) + " not shown below"
            if listed:
                left += " (newest first: " + ", ".join(listed)
                if omitted > len(listed):
                    left += "; older ones are not listed"
                left += ")"
            lines.append(left + ".")
        if recall_tool and (omitted or folded):
            # The scroll strategy tells the built-in agent the same thing
            # about its own evicted turns.
            lines.append(
                "A record that is folded or not shown still exists. When an "
                "answer depends on one, read it first; do not answer from a "
                "partial view or say it is absent before reading."
            )
        elif omitted or folded:
            lines.append(
                "This session can only see the excerpts included here. "
                "If a missing detail is essential, ask the user for that passage."
            )
        if unconfirmed:
            shown = ", ".join(map(str, unconfirmed[:5]))
            if len(unconfirmed) > 5:
                shown += ", …"
            lines.append(
                f"Not confirmed finished: turn {shown}. Check the actual "
                "state before redoing that work."
            )
        header = "\n".join(lines) + "\n"
        room = HANDOFF_HEADER_LIMIT - len((_OPEN + _CLOSE).encode())
        if len(header.encode()) <= room or not listed:
            return header
        listed.pop()


def public_handoff(
    db,
    session_id,
    budget,
    after_turn,
    *,
    foreign_only=False,
    native_messages=False,
    recall_tool="recall_history",
    note_as_message=False,
):
    """Quote completed public history for an assistant that has not seen it.

    The result is plain text in a ``<system-info>`` block: a fixed note, then
    one ``— seq=… role=…`` line and the original content per record, and a
    seam before the user's own message. Records are kept whole or left out;
    a left-out record stays readable through the recall tool by its handle.

    With ``native_messages`` the records come back as (role, text) messages
    under their original roles, after the note in a block of its own.
    ``note_as_message`` puts that note in a user message of its own, for a
    runtime that stores them as thread items.
    """
    sources = _handoff_sources(foreign_only)
    visible = sources + _DELIVERABLE
    args = (session_id, after_turn)
    total, first, last = db.execute(
        "SELECT COUNT(*), MIN(t.turn_seq), MAX(t.turn_seq) " + visible, args
    ).fetchone()
    cutoff = db.execute(_CLEAR_SEQ).fetchone()[0]
    unconfirmed = [
        row[0]
        for row in db.execute(
            "SELECT DISTINCT t.turn_seq " + sources + " AND t.status IN "
            f"('failed','cancelled') AND NOT {QUOTA_WITHOUT_OUTPUT_SQL} "
            "AND EXISTS (SELECT 1 FROM event_log e "
            "WHERE e.turn_id=t.turn_id AND e.seq>? AND "
            "e.event_type='harness.dispatch') ORDER BY t.turn_seq",
            (*args, cutoff),
        )
    ]
    # Keep reply attribution in the Console transcript. All model-facing
    # history formats carry the original roles without Harness labels.
    columns = (
        f"SELECT {_FIELDS},{_POSITION},{_ENVELOPE},"
        "CASE WHEN b.byte_length<=? THEN b.payload_json END AS body "
    )
    query = columns + visible
    params = (budget, *args)
    if not total and not unconfirmed:
        return [] if native_messages else ""

    # Text for a runtime that takes one user message: everything up to the
    # seam sits inside the block, and the user's message follows it.
    inline = not foreign_only and not native_messages
    footer = (
        f"{_SEAM}\n\n{_LIVE_TURN}\n{_CLOSE}\n\n" if inline else _SEAM + "\n"
    )
    remaining = budget - HANDOFF_HEADER_LIMIT - len(footer.encode()) - 2
    if remaining < 0:
        raise ValueError(
            "The Harness input budget cannot fit the history header."
        )
    fold_room = min(remaining // _FOLD_SHARE, _FOLD_LIMIT)
    remaining -= fold_room
    chosen = {}  # position -> (wire role, text)
    covered = set()  # positions shown, including calls folded into a result
    answered = {}  # turn -> ids of its calls that have a result in view

    def has_result(row, call_id):
        ids = answered.get(row["turn_id"])
        if ids is None:
            ids = answered[row["turn_id"]] = {
                found[0]
                for found in db.execute(
                    "SELECT json_extract(b.payload_json,'$.data.call_id') "
                    + visible
                    + " AND t.turn_id=? AND b.kind='data' AND "
                    f"json_extract(m.envelope_json,'$.type') IN {_OUTPUTS}",
                    (*args, row["turn_id"]),
                )
            }
        return call_id in ids

    def position(row):
        return row["turn_seq"], row["message_seq"], row["block_seq"]

    def record_head(row, role, *facts):
        note = (
            "status=unconfirmed"
            if row["turn_status"] in ("failed", "cancelled")
            else None
        )
        return _item_head(_handle(row), role, *facts, note)

    def result_header(row, tool, name):
        lines = [record_head(row, "assistant")]
        call = None
        if isinstance(tool.get("call_id"), str):
            # Match the arguments to their result within the same visible turn.
            call = db.execute(
                query + " AND t.turn_id=? AND b.kind='data' AND "
                f"json_extract(m.envelope_json,'$.type') IN {_CALLS} "
                "AND json_extract(b.payload_json,'$.data.call_id')=? "
                + _ORDER
                + "LIMIT 1",
                (*params, row["turn_id"], tool["call_id"]),
            ).fetchone()
        if call is not None and call["body"] is not None:
            asked = _public_value(call["body"], call["role"]).get("tool", {})
            name = name or asked.get("name")
            if asked.get("arguments") not in (None, "", {}):
                lines.append(_tool_tag("tool_call", name))
                lines.append("input=" + _compact(asked["arguments"]))
        lines.append(_tool_tag("tool_result", name, _tool_status(tool)))
        return lines, call

    def render(row):
        """Return the record text and the position of a call folded into it."""
        if row["body"] is None:
            return None, None
        value = _public_value(row["body"], row["role"])
        if "text" in value:
            return record_head(row, row["role"]) + "\n" + value["text"], None
        tool = value.get("tool")
        if not isinstance(tool, dict):
            return None, None
        name = tool.get("name")
        if str(row["envelope"]).endswith("_output"):
            lines, call = result_header(row, tool, name)
            folded = (
                position(call)
                if call is not None and call["body"] is not None
                else None
            )
            output = tool.get("output")
            lines.append(
                "(output not recorded)"
                if output is None
                else _compact(output, limit=budget)
            )
            return "\n".join(lines), folded
        if has_result(row, tool.get("call_id")):
            # Shown with its result, and left out together with it.
            return None, None
        return (
            "\n".join(
                (
                    record_head(row, "assistant"),
                    _tool_tag("tool_call", name),
                    "input=" + _compact(tool.get("arguments") or {}),
                )
            ),
            None,
        )

    def wire_role(row):
        return "user" if row["role"] == "user" else "assistant"

    def keep(row, text, folded=None):
        nonlocal remaining
        chosen[position(row)] = wire_role(row), text
        covered.add(position(row))
        if folded is not None:
            covered.add(folded)
        remaining -= len(text.encode()) + 2

    def take(row):
        """Include the whole record when it fits. Report whether it did."""
        if position(row) in covered:
            return True
        text, folded = render(row)
        if text is None or len(text.encode()) + 2 > remaining:
            return False
        keep(row, text, folded)
        return True

    def take_excerpt(row):
        """Quote both ends of a user message that is too long to include."""
        body = db.execute(
            "SELECT payload_json FROM transcript_blocks WHERE session_id=? "
            "AND message_id=? AND block_id=? AND byte_length<=1048576",
            (session_id, row["message_id"], row["block_id"]),
        ).fetchone()
        if not body:
            return
        # Redact the whole source before slicing it.
        text = _public_value(body[0], "user").get("text")
        if not text:
            return
        head = record_head(row, "user", "shortened=true")
        limit = min(remaining, max(budget // 8, 256), 1024)
        width = min(len(text) // 2, 160)
        while width:
            item = (
                f"{head}\n{text[:width]}\n"
                f"[… {len(text) - 2 * width} characters left out …]\n"
                f"{text[-width:]}"
            )
            if len(item.encode()) + 2 <= limit:
                keep(row, item)
                return
            width //= 2

    def candidates(sql, bindings):
        # Stream the ordered cursor. A fixed row limit can discard older
        # answers even when every record fits in the byte budget.
        if remaining < 64 or len(covered) == total:
            return
        for row in db.execute(sql + _ORDER, bindings):
            if position(row) not in covered:
                yield row
            if remaining < 64 or len(covered) == total:
                break

    user_query = query + " AND m.role='user' AND b.kind='text' "
    answers = query + " AND m.role='assistant' AND b.kind='text' "
    # 1. the last user message  2. the last answer  3. the first user message
    for sql, is_user in (
        (user_query + _ORDER + "LIMIT 1", True),
        (answers + _ORDER + "LIMIT 1", False),
        (user_query + " ORDER BY t.turn_seq,m.ordinal,b.ordinal LIMIT 1", True),
    ):
        for row in db.execute(sql, params):
            if not take(row) and is_user:
                take_excerpt(row)
    # 4. the other user messages and the files sent with them, newest first
    for row in candidates(query + " AND m.role='user' ", params):
        take(row)
    # 5. everything else, newest first
    for row in candidates(query + " AND m.role!='user' ", params):
        take(row)
    # 6. A tool result that did not fit keeps its place: the call and its
    #    arguments stay and the result becomes one line that says how to read
    #    it. The built-in agent already sees old tool results this way under
    #    the scroll strategy. With such results only listed by handle, a
    #    weaker model answered that the value was never recorded (0 of 30).
    remaining += fold_room
    folded = set()
    outputs = (
        f"SELECT {_FIELDS},{_POSITION},b.byte_length,"
        "json_extract(b.payload_json,'$.data.name') AS tool_name,"
        "json_extract(b.payload_json,'$.data.call_id') AS call_id,"
        "json_extract(b.payload_json,'$.data.is_error') AS is_error,"
        "json_extract(b.payload_json,'$.data.state') AS state,"
        "json_extract(b.payload_json,'$.data.status') AS status,"
        "json_extract(b.payload_json,'$.data.output_evidence') AS output_evidence "
        + visible
        + " AND b.kind='data' AND "
        f"json_extract(m.envelope_json,'$.type') IN {_OUTPUTS}"
    )
    for row in candidates(outputs, args):
        handle = _handle(row)
        lines, call = result_header(row, dict(row), row["tool_name"])
        stub = (
            "[folded] tool result content not shown "
            f"({_size(row['byte_length'])})"
        )
        if recall_tool:
            stub += f'; recover with {recall_tool}(ref="{handle}")'
        lines.append(stub)
        text = "\n".join(lines)
        if len(text.encode()) + 2 > remaining:
            continue
        keep(row, text, position(call) if call is not None else None)
        folded.add(position(row))
    # Whatever the folds left over goes to whole records again.
    for row in candidates(query, params):
        take(row)

    omitted = max(0, total - len(covered))
    listed = []
    if omitted:
        for row in db.execute(f"SELECT {_POSITION} " + visible + _ORDER, args):
            if position(row) in covered:
                continue
            listed.append(_handle(row))
            if (
                len(listed) == _LISTED_OMITTED
                or len(", ".join(listed).encode()) > budget // 8
            ):
                break
    header = _handoff_header(
        scope="delta" if after_turn else "full",
        omitted=omitted,
        listed=listed,
        folded=len(folded),
        unconfirmed=unconfirmed,
        recall_tool=recall_tool,
    )
    records = [chosen[key] for key in sorted(chosen)]
    body = "".join(text + "\n\n" for _, text in records)
    if inline:
        return _OPEN + header + "\n" + body + footer
    # Records under their own roles cannot sit inside one block, so the
    # note is closed before them.
    note = _OPEN + header + _CLOSE
    if not native_messages:
        return note + "\n\n" + body + footer
    parts = [
        (role, "\n\n".join(text for _, text in group))
        for role, group in groupby(records, lambda record: record[0])
    ]
    if note_as_message:
        # The note is the reader's only cue that these items are quotations.
        return [("user", note), *parts]
    if not parts:
        return [("user", note + "\n\n" + footer)]
    role, text = parts[0]
    parts[0] = role, note + "\n\n" + text
    role, text = parts[-1]
    parts[-1] = role, text + "\n\n" + footer
    return parts


def _readable(value):
    if "text" in value:
        return value["text"]
    tool = value.get("tool", {})
    if (
        tool.get("output_evidence") == "unverified"
        and tool.get("output") is None
    ):
        return ""
    if isinstance(tool.get("output"), str):
        return tool["output"]
    return json.dumps(
        tool, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def read_public_history(
    db,
    session_id,
    storage_id,
    *,
    ref=None,
    offset=0,
    query="",
    cursor=None,
):
    """Read one public block in parts or search a bounded page of visible history."""
    if offset < 0 or len(query) > 256:
        raise ValueError("Invalid history offset or query")
    cutoff = db.execute(_CLEAR_SEQ).fetchone()[0]
    params = (session_id, 0)
    select = (
        f"SELECT {_FIELDS},{_POSITION},CASE WHEN b.kind IN ('text','data') "
        "OR b.byte_length<=16384 THEN b.payload_json END AS body "
        + _VISIBLE
    )
    if ref is not None:
        if cursor:
            raise ValueError("Specify a single history ref")
        place = _parse_handle(ref)
        if place is not None:
            # The lookup stays inside this chat's visible projection, so a
            # handle copied from another chat or an older generation fails.
            row = db.execute(
                select + " AND t.turn_seq=? AND m.ordinal=? AND b.ordinal=?",
                (*params, *place),
            ).fetchone()
            if row is None:
                raise ValueError(HISTORY_REFERENCE_UNAVAILABLE)
        elif (
            isinstance(ref, (list, tuple))
            and len(ref) == 4
            and all(isinstance(part, str) for part in ref)
        ):
            # Native threads written before short handles still hold these.
            row = db.execute(
                select + " AND t.turn_id=? AND m.message_id=? AND b.block_id=?",
                (*params, *ref[:3]),
            ).fetchone()
            if row is None or _reference(cutoff, storage_id, row) != list(ref):
                raise ValueError(HISTORY_REFERENCE_UNAVAILABLE)
        else:
            raise ValueError("Specify a single history ref")
        value = _public_value(row["body"], row["role"], row["kind"])
        tool = value.get("tool", {})
        evidence = tool.get("output_evidence")
        body = _readable(value)
        if offset > len(body):
            raise ValueError("History offset exceeds the record length")
        result = {
            **{key: tool[key] for key in ("state", "status", "is_error")
               if key in tool},
            **({"output_evidence": evidence} if evidence else {}),
            **(
                {"execution": "unconfirmed"}
                if row["turn_status"] in ("failed", "cancelled")
                else {}
            ),
            "offset_unit": "characters",
            "sha256": (
                None
                if evidence == "unverified"
                else hashlib.sha256(body.encode()).hexdigest()
            ),
        }
        if query:
            at = body.find(query, offset)
            result.update(match_offset=None, next_offset=None)
            if at >= 0:
                start = max(0, at - 48)
                result.update(
                    match_offset=at,
                    offset=start,
                    excerpt=body[start : at + len(query) + 96],
                    next_offset=at + len(query),
                )
        else:
            end = min(offset + 2048, len(body))
            result.update(
                text=body[offset:end],
                offset=offset,
                next_offset=end if end < len(body) else None,
            )
        return result
    if offset:
        raise ValueError("An offset requires a history ref")
    # Only committed changes to visible history invalidate search pagination.
    # The recall tool's own in-progress messages must not invalidate its cursor.
    revision = db.execute(
        "SELECT COALESCE(MAX(seq),0) FROM event_log WHERE "
        "event_type IN ('turn.started','turn.completed','turn.failed','turn.cancelled','runtime.committed')"
    ).fetchone()[0]
    snapshot = hashlib.sha256(
        json.dumps([storage_id, revision, query]).encode()
    ).hexdigest()
    skip = 0
    if cursor:
        key, sep, position = cursor.partition(".")
        if (
            not sep
            or key != snapshot
            or not position.isascii()
            or not position.isdigit()
            or len(position) > 12
        ):
            raise ValueError("Search cursor is stale. Start the search again.")
        skip = int(position)
    rows = db.execute(select + _ORDER + "LIMIT 33 OFFSET ?", (*params, skip))
    matches = []
    count = 0
    for row in rows:
        if count == 32 or len(matches) == 8:
            return {
                "matches": matches,
                "next_cursor": f"{snapshot}.{skip+count}",
            }
        count += 1
        body = _readable(
            _public_value(row["body"], row["role"], row["kind"])
        )
        at = body.casefold().find(query.casefold())
        if at >= 0:
            matches.append(
                {
                    "ref": _handle(row),
                    "role": row["role"],
                    "kind": row["kind"],
                    "excerpt": body[max(0, at - 48) : at + 144],
                }
            )
    return {"matches": matches, "next_cursor": None}


def chat_record_reader(store, session_id, user_id, channel):
    """Bind the chat record to one conversation: ``await read(ref=…)``.

    Every Harness reads the record through this one call: an external one
    over MCP, the built-in agent through its ``recall_history`` tool.
    """
    from ...utils.io_utils import run_sync_io

    async def read(**arguments):
        return await run_sync_io(
            store.read_public_history,
            session_id=session_id,
            user_id=user_id,
            channel=channel,
            **arguments,
        )

    return read


def chat_record_tool(read):
    """``recall_history`` for a built-in agent without the scroll strategy.

    Under scroll, the scroll ``recall_history`` tool takes the same ``ref``
    and reads the chat record itself.
    """
    from agentscope.message import TextBlock, ToolResultState
    from agentscope.tool import ToolChunk

    from ...runtime.tool_registry import ToolDescriptor

    async def recall_history(
        query: str = "",
        ref: str | list[str] | None = None,
        offset: int = 0,
        cursor: str | None = None,
        **unsupported,
    ):
        """Read past public messages and tool outputs of this chat by ref.

        Pass next_cursor to continue searching for query. Pass a ref such as
        "#12.1.0" to read that record, using next_offset for each following
        part. Use ref and query to find exact text in a record, and read a
        segment with ref and offset. The record of an uploaded file says where
        the file is stored; open that path with your file tools.
        """
        try:
            if unsupported:
                raise ValueError(
                    "Use only query, ref, offset, or cursor. Search with "
                    "the literal source text. To read the surrounding text, "
                    "pass the same ref with its returned character offset."
                )
            page = await read(
                query=query, ref=ref, offset=offset, cursor=cursor
            )
            result, state = (
                json.dumps(page, ensure_ascii=False),
                ToolResultState.SUCCESS,
            )
        except ValueError as exc:
            result, state = str(exc), ToolResultState.ERROR
        return ToolChunk(
            content=[TextBlock(type="text", text=result)], state=state
        )

    recall_history._tool_descriptor = ToolDescriptor(
        name="recall_history",
        func=recall_history,
        async_execution=True,
        description="Search and read the visible history of this chat",
    )
    return recall_history
