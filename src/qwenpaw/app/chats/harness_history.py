# -*- coding: utf-8 -*-
"""Read shareable content directly from the current transcript projection."""

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from typing import Literal

from agentscope.message import ToolCallState, ToolResultState

from ...agents.context.scroll.continuation_summary import redact_secrets
from ...agents.context.scroll.serialize import strip_headline
from ...runtime.backends.handoff import NOT_HANDED_OVER
from ...schemas import RunStatus
from .harness_redaction import without_secrets
from .harness_session import (
    CLEAR_SEQ,
    QUOTA_WITHOUT_OUTPUT_SQL,
    REPLACED_FROM,
    TURN_ORIGIN,
    delivery_key_sql,
)


HISTORY_REFERENCE_UNAVAILABLE = (
    "History reference is unavailable in this chat. Search again by query "
    "and copy the returned ref."
)


# How quoted history reaches its reader.
HandoffForm = Literal[
    # Text in front of the message sent to an external Harness.
    "inline",
    # Items added to the native thread of an external Harness.
    "items",
    # Messages for the built-in agent. It wrote its own turns, so it gets
    # only those of external Harnesses.
    "built_in",
]


# Handoff, search and expansion must agree on what can leave the chat.
# ``CROSS JOIN`` fixes the order: from a turn to its messages and their blocks,
# each by an index that also gives the order of the records. Left to choose,
# SQLite looks for one tool call of one turn among all the blocks of the chat.
_SOURCES = (
    "FROM transcript_turns t "
    "CROSS JOIN transcript_messages m USING(session_id,turn_id) "
    "CROSS JOIN transcript_blocks b USING(session_id,message_id) "
)
# The start of a turn. ``+`` keeps SQLite from the index by type, where it
# would walk the starts of all turns for each record. One key does not name a
# start: a turn that was recovered has another.
_START = (
    "FROM event_log e WHERE e.turn_id=t.turn_id "
    "AND +e.event_type='turn.started' "
)
_VISIBLE_TURN = (
    "WHERE t.session_id=? AND t.turn_seq>? AND {status} "
    # What was replaced and where the last clear is are the same for every
    # record. Finding either walks the chat, so a reader does that once, in
    # the same snapshot, and binds the results.
    "AND m.superseded_at IS NULL "
    "AND m.message_id NOT IN (SELECT value FROM json_each(?)) "
    f"AND EXISTS (SELECT 1 {_START} AND e.seq>?) "
)
# A replacement hides what it takes the place of, from its start on. Once it
# completes, the messages are marked as well. This lists those that are not.
_REPLACED_MESSAGES = (
    "SELECT json_group_array(m.message_id) FROM transcript_turns r "
    "CROSS JOIN transcript_messages m "
    "ON m.session_id=r.session_id AND m.turn_id=r.replaces_turn_id "
    "WHERE r.session_id=? AND r.replaces_turn_id IS NOT NULL "
    "AND r.status IN ('running','completed') "
    f"AND m.superseded_at IS NULL AND m.ordinal>={REPLACED_FROM}"
)
_CALLS = "('plugin_call','function_call','mcp_tool_call')"
_OUTPUTS = (
    "('plugin_call_output','function_call_output','mcp_tool_call_output')"
)
_PUBLIC = (
    "((m.role IN ('user','assistant') AND b.kind='text' "
    "AND json_extract(m.envelope_json,'$.type')='message') "
    "OR (m.role='assistant' AND b.kind='data' AND json_extract(m.envelope_json,'$.type') "
    f"IN {_CALLS}) "
    "OR (m.role IN ('assistant','tool') AND b.kind='data' AND json_extract(m.envelope_json,'$.type') "
    f"IN {_OUTPUTS})) "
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
        "AND EXISTS (SELECT 1 FROM event_log d WHERE d.idempotency_key="
        f"{delivery_key_sql('t.turn_id', 'dispatch')})))",
    )
    + f"AND ({_PUBLIC} OR {_UPLOAD}) "
)


def _visible_args(db, session_id, after_turn=0):
    """What the statements that end with ``_VISIBLE`` are bound to."""
    [replaced] = db.execute(_REPLACED_MESSAGES, (session_id,)).fetchone()
    [cleared] = db.execute(CLEAR_SEQ).fetchone()
    return session_id, after_turn, replaced, cleared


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
            path,
            block.get("file_name") or block.get("filename"),
        )
    return f"User upload ({kind or 'file'}) has no local copy."


_ORDER = " ORDER BY t.turn_seq DESC,m.ordinal DESC,b.ordinal DESC "
_FIELDS = (
    "t.turn_id,t.status AS turn_status,m.message_id,b.block_id,m.role,b.kind"
)


_TOOL_CONTENT = "name", "arguments", "output"
_TOOL_STATE = "state", "status", "is_error", "output_evidence"


def _public_name(name):
    """Return the name of a tool as every form of its record shows it."""
    return redact_secrets(str(name)) if name else name


def _public_value(body, role, kind=None, *, redact_text=redact_secrets):
    """Return a block as it may leave the chat, before anything is cut.

    Keep tool IDs and states intact for internal matching. Only the public
    status fields are included when a reader requests the record by ref.
    """
    block = json.loads(body) if body else {}
    if role == "user" and (block.get("type") or kind) in _UPLOAD_SOURCE:
        return {"text": redact_text(_upload_text(block))}
    if block.get("type") == "text":
        text = block["text"]
        if role == "assistant":
            # Scroll checkpoints are native memory, hidden in the Console.
            text = strip_headline(text)
        return {"text": redact_text(text or "")}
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
            if data.get("output_evidence") == "unverified" and not data.get(
                "output",
            ):
                data["output"] = None
            tool = {
                key: data[key]
                for key in ("call_id", *_TOOL_STATE)
                if key in data
            }
            if "name" in data:
                tool["name"] = _public_name(data["name"])
            for key in ("arguments", "output"):
                if key in data:
                    tool[key] = without_secrets(data[key])
            return {"tool": tool}
    return {"omitted": True}


_HANDLE = re.compile(r"#?(\d{1,9})\.(\d{1,6})\.(\d{1,6})")
_POSITION = "t.turn_seq,m.ordinal AS message_seq,b.ordinal AS block_seq"
_ENVELOPE = "json_extract(m.envelope_json,'$.type') AS envelope"
# Looking history up is not itself history. Its calls and results would
# only repeat, at length, records the next reader can look up as well.
_OWN_READS = (
    "AND NOT (b.kind='data' AND json_extract(b.payload_json,'$.data.name') IN "
    "('recall_history','qwenpaw_history.recall_history',"
    "'mcp__qwenpaw_history__recall_history')) "
)

# A declined request must not be forwarded to another provider.
_DECLINED = ",".join(f"'{code}'" for code in NOT_HANDED_OVER)
_DELIVERABLE = (
    "AND (t.status != 'failed' OR "
    "COALESCE(json_extract(t.error_json, '$.code'), '') "
    f"NOT IN ({_DECLINED})) "
)


_FOREIGN_TURNS = (
    f"AND EXISTS (SELECT 1 {_START} AND {TURN_ORIGIN}!='qwenpaw') "
)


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
        + _VISIBLE
        + _OWN_READS
        + _DELIVERABLE
        + "AND b.kind!='data' ORDER BY t.turn_seq,m.ordinal,b.ordinal",
        _visible_args(db, session_id, after_turn),
    )
    digest = hashlib.sha256()
    body = bytearray()
    first = last = None
    path = output = None
    try:
        for row in rows:
            value = _public_value(
                row["payload_json"],
                row["role"],
                row["kind"],
                # A document may persist on disk. Also protect credentials
                # in JSON pasted into the dialogue before hashing or writing.
                redact_text=without_secrets,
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
        notice = f"这是同一条聊天的延续。第 {turns} 轮的问答尚未载入当前会话，" f"原文见 {path}（只读，按时间顺序）。"
        info = path.lstat()
        return HandoffDocument(
            notice,
            path,
            digest.hexdigest(),
            (info.st_dev, info.st_ino, info.st_ctime_ns),
        )
    except BaseException:
        if output is not None:
            output.close()
            path.unlink(missing_ok=True)
        raise


# How much quoted history one turn may carry. The built-in agent gets at
# most half of its model's window, counted pessimistically as one byte per
# token. ``build_handoff`` keeps room for a reference under a smaller budget.
HANDOFF_BUDGET_BYTES = 128 * 1024


def budget_for_window(window_tokens):
    """Quoted-history budget for a reader whose model has this window."""
    if not isinstance(window_tokens, int) or window_tokens <= 0:
        return HANDOFF_BUDGET_BYTES
    return min(HANDOFF_BUDGET_BYTES, window_tokens // 2)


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


_TOOL_DECLINED = "declined", "rejected", "denied"
_TOOL_FAILED = "error", "failed", "failure"
_TOOL_STATUSES = (
    *ToolCallState,
    *ToolResultState,
    *RunStatus,
    *_TOOL_DECLINED,
    *_TOOL_FAILED,
    "ok",
    "inProgress",
)


def _public_tool_state(tool):
    """Only known status labels and flags may leave the chat as metadata."""
    result = {
        key: tool[key]
        for key in ("state", "status")
        if tool.get(key) in _TOOL_STATUSES
    }
    if isinstance(tool.get("is_error"), bool):
        result["is_error"] = tool["is_error"]
    if tool.get("output_evidence") in ("reported", "streamed", "unverified"):
        result["output_evidence"] = tool["output_evidence"]
    return result


def _tool_status(tool):
    if tool.get("status") in _TOOL_DECLINED:
        return "declined"
    if (
        tool.get("is_error")
        or tool.get("state") in _TOOL_FAILED
        or tool.get("status") in _TOOL_FAILED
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
    *,
    scope,
    omitted,
    listed,
    unconfirmed,
    recall_tool,
    folded=0,
    built_in=False,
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
                f'{recall_tool}(ref="#turn.message.block").',
            )
        if built_in:
            lines.append(
                "These quotes do not identify who acted. Verify via "
                "recall_history (include_harness) or say attribution is unknown.",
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
                "partial view or say it is absent before reading.",
            )
        elif omitted or folded:
            lines.append(
                "This session can only see the excerpts included here. "
                "If a missing detail is essential, ask the user for that passage.",
            )
        if unconfirmed:
            shown = ", ".join(map(str, unconfirmed[:5]))
            if len(unconfirmed) > 5:
                shown += ", …"
            lines.append(
                f"Not confirmed finished: turn {shown}. Check the actual "
                "state before redoing that work.",
            )
        header = "\n".join(lines) + "\n"
        room = HANDOFF_HEADER_LIMIT - len((_OPEN + _CLOSE).encode())
        if len(header.encode()) <= room or not listed:
            return header
        listed.pop()


def _write_handoff(form: HandoffForm, header, records, footer):
    """Join the note, the chosen (role, text) records and the closing lines."""
    if form == "inline":
        body = "".join(text + "\n\n" for _, text in records)
        return _OPEN + header + "\n" + body + footer
    # Records under their own roles cannot sit inside one block, so the
    # note is closed before them.
    note = _OPEN + header + _CLOSE
    parts = [
        (role, "\n\n".join(text for _, text in group))
        for role, group in groupby(records, lambda record: record[0])
    ]
    if form == "items":
        # The note is the reader's only cue that these items are quotations.
        return [("user", note), *parts]
    if not parts:
        return [("user", note + "\n\n" + footer)]
    role, text = parts[0]
    parts[0] = role, note + "\n\n" + text
    role, text = parts[-1]
    parts[-1] = role, text + "\n\n" + footer
    return parts


def public_handoff(
    db,
    session_id,
    budget,
    after_turn=0,
    *,
    form: HandoffForm,
    recall_tool="recall_history",
):
    """Quote completed public history for an assistant that has not seen it.

    A fixed note comes first, then one ``— seq=… role=…`` line and the
    original content per record. Records are kept whole or left out; a
    left-out record stays readable through the recall tool by its handle.

    ``inline`` is plain text in one ``<system-info>`` block, with a seam
    before the user's own message. The other forms are (role, text) messages
    under their original roles, after the note in a block of its own.
    """
    built_in = form == "built_in"
    # All transports use the same active branch and public record boundary.
    sources = _VISIBLE + (_FOREIGN_TURNS if built_in else "") + _OWN_READS
    visible = sources + _DELIVERABLE
    args = _visible_args(db, session_id, after_turn)
    total = db.execute("SELECT COUNT(*) " + visible, args).fetchone()[0]
    unconfirmed = [
        row[0]
        for row in db.execute(
            "SELECT DISTINCT t.turn_seq " + sources + " AND t.status IN "
            f"('failed','cancelled') AND NOT {QUOTA_WITHOUT_OUTPUT_SQL} "
            "ORDER BY t.turn_seq",
            args,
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
        return "" if form == "inline" else []

    # Everything up to the seam of an inline handoff sits inside the block,
    # and the user's message follows it.
    footer = (
        f"{_SEAM}\n\n{_LIVE_TURN}\n{_CLOSE}\n\n"
        if form == "inline"
        else _SEAM + "\n"
    )
    remaining = budget - HANDOFF_HEADER_LIMIT - len(footer.encode()) - 2
    if remaining < 0:
        raise ValueError(
            "The Harness input budget cannot fit the history header.",
        )
    fold_room = min(remaining // _FOLD_SHARE, _FOLD_LIMIT)
    remaining -= fold_room
    chosen = {}  # position -> (wire role, text)
    covered = set()  # positions shown, including calls folded into a result

    def position(row):
        return row["turn_seq"], row["message_seq"], row["block_seq"]

    @lru_cache(maxsize=1)
    def turn_tools(turn_id):
        # Each pass reads one turn at a time. Keep only the positions of
        # visible calls so their arguments can be read on demand.
        calls, answered = {}, set()
        for tool in db.execute(
            f"SELECT {_POSITION},{_ENVELOPE},"
            "json_extract(b.payload_json,'$.data.call_id') AS call_id "
            + visible
            + " AND t.turn_id=? AND b.kind='data' "
            "ORDER BY m.ordinal,b.ordinal",
            (*args, turn_id),
        ):
            call_id = tool["call_id"]
            if tool["envelope"].endswith("_output"):
                answered.add(call_id)
            elif isinstance(call_id, str):
                # If an ID was reused, the last visible call wins.
                calls[call_id] = position(tool)
        return calls, answered

    def matching_call(turn_id, call_id):
        if not isinstance(call_id, str):
            return None
        calls, _ = turn_tools(turn_id)
        place = calls.get(call_id)
        if place is None:
            return None
        # turn_tools checked visibility in this snapshot. Reapplying the
        # filter would rebuild the replacement list for every result.
        return db.execute(
            columns + _SOURCES + "WHERE t.session_id=? "
            "AND t.turn_seq=? AND m.ordinal=? AND b.ordinal=?",
            (budget, session_id, *place),
        ).fetchone()

    def record_head(row, role, *facts):
        """The line that opens a record: ``— seq=#1.2.0 role=user …``."""
        if row["turn_status"] in ("failed", "cancelled"):
            facts += ("status=unconfirmed",)
        return " ".join((f"— seq={_handle(row)}", f"role={role}", *facts))

    def result_header(row, tool):
        name = tool.get("name")
        lines = [record_head(row, "assistant")]
        call = matching_call(row["turn_id"], tool.get("call_id"))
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
        if str(row["envelope"]).endswith("_output"):
            lines, call = result_header(row, tool)
            folded = (
                position(call)
                if call is not None and call["body"] is not None
                else None
            )
            output = tool.get("output")
            lines.append(
                "(output not recorded)"
                if output is None
                else _compact(output, limit=budget),
            )
            return "\n".join(lines), folded
        _, answered = turn_tools(row["turn_id"])
        if tool.get("call_id") in answered:
            # Shown with its result, and left out together with it.
            return None, None
        return (
            "\n".join(
                (
                    record_head(row, "assistant"),
                    _tool_tag("tool_call", tool.get("name")),
                    "input=" + _compact(tool.get("arguments") or {}),
                ),
            ),
            None,
        )

    def keep(row, text, folded=None):
        nonlocal remaining
        role = "user" if row["role"] == "user" else "assistant"
        chosen[position(row)] = role, text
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
    for sql in (
        user_query + _ORDER + "LIMIT 1",
        answers + _ORDER + "LIMIT 1",
        user_query + " ORDER BY t.turn_seq,m.ordinal,b.ordinal LIMIT 1",
    ):
        for row in db.execute(sql, params):
            if not take(row) and row["role"] == "user":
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
    #    the scroll strategy.
    remaining += fold_room
    folded = set()
    keys = "name", "call_id", *_TOOL_STATE
    outputs = (
        f"SELECT {_FIELDS},{_POSITION},b.byte_length"
        + "".join(
            f",json_extract(b.payload_json,'$.data.{key}') AS {key}"
            for key in keys
        )
        + f" {visible} AND b.kind='data' AND "
        f"json_extract(m.envelope_json,'$.type') IN {_OUTPUTS}"
    )
    for row in candidates(outputs, args):
        handle = _handle(row)
        tool = dict(row, name=_public_name(row["name"]))
        lines, call = result_header(row, tool)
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
        built_in=built_in,
        omitted=omitted,
        listed=listed,
        folded=len(folded),
        unconfirmed=unconfirmed,
        recall_tool=recall_tool,
    )
    records = [chosen[key] for key in sorted(chosen)]
    return _write_handoff(form, header, records, footer)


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
        {key: tool[key] for key in _TOOL_CONTENT if key in tool},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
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
    include_harness=False,
):
    """Read one public block in parts or search a bounded page of visible history."""
    if offset < 0 or len(query) > 256:
        raise ValueError("Invalid history offset or query")
    params = _visible_args(db, session_id)
    # The turn's own facts are authoritative, as in the hand-off. Never infer
    # a speaker from quoted text, the current selection or the last binding.
    attribution = (
        f"(SELECT {TURN_ORIGIN} {_START} ORDER BY e.seq LIMIT 1) AS harness,"
        if include_harness
        else ""
    )

    def source(row):
        if include_harness and row["role"] != "user" and row["harness"]:
            return {"harness": row["harness"]}
        return {}

    select = (
        f"SELECT {_FIELDS},{_POSITION},{attribution}CASE WHEN b.kind IN ('text','data') "
        "OR b.byte_length<=16384 THEN b.payload_json END AS body " + _VISIBLE
    )
    if ref is not None:
        place = (
            _HANDLE.fullmatch(ref.strip()) if isinstance(ref, str) else None
        )
        if cursor or place is None:
            raise ValueError("Specify a single history ref")
        row = db.execute(
            select + " AND t.turn_seq=? AND m.ordinal=? AND b.ordinal=?",
            (*params, *map(int, place.groups())),
        ).fetchone()
        if row is None:
            raise ValueError(HISTORY_REFERENCE_UNAVAILABLE)
        value = _public_value(row["body"], row["role"], row["kind"])
        tool = value.get("tool", {})
        body = _readable(value)
        if offset > len(body):
            raise ValueError("History offset exceeds the record length")
        result = {
            **source(row),
            **_public_tool_state(tool),
            **(
                {"execution": "unconfirmed"}
                if row["turn_status"] in ("failed", "cancelled")
                else {}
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
        "event_type IN ('turn.started','turn.completed','turn.failed','turn.cancelled','runtime.committed')",
    ).fetchone()[0]
    snapshot = hashlib.sha256(
        json.dumps([storage_id, revision, query, include_harness]).encode(),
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
                "next_cursor": f"{snapshot}.{skip + count}",
            }
        count += 1
        body = _readable(
            _public_value(row["body"], row["role"], row["kind"]),
        )
        at = body.casefold().find(query.casefold())
        if at >= 0:
            matches.append(
                {
                    "ref": _handle(row),
                    **source(row),
                    "role": row["role"],
                    "kind": row["kind"],
                    "excerpt": body[max(0, at - 48) : at + 144],
                },
            )
    return {"matches": matches, "next_cursor": None}
