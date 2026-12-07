# -*- coding: utf-8 -*-
"""Read shareable content directly from the current transcript projection."""

import hashlib
import json
import re
from itertools import groupby
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .history_attachments import attachment_info, read_attachment

from ...agents.context.scroll.continuation_summary import redact_secrets
from ...agents.context.scroll.serialize import strip_headline


HISTORY_REFERENCE_UNAVAILABLE = (
    "History reference is unavailable in this chat. Search again by query "
    "and copy the returned ref. For an upload, use scope=attachments "
    "with its filename as query."
)


class HistoryReadArguments(BaseModel):
    """The same read-only call is exposed natively and over MCP."""

    model_config = ConfigDict(extra="forbid")
    scope: Literal["history", "attachments"] = Field(
        default="history",
        description="Use attachments to find an upload by filename.",
    )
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
            "Copy an offset from section_offsets, match_offset, or next_offset."
        ),
    )
    query: str = Field(
        default="",
        max_length=256,
        description=(
            "A literal search string. With a ref, find the passage within that "
            "version of the public message or text attachment. "
            "Without a ref, search history or attachment filenames in the selected scope."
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
_ATTACHMENT = (
    "(m.role='user' AND b.kind IN ('file','image','audio','video') "
    "AND json_extract(m.envelope_json,'$.type')='message')"
)


def _visible(extra_join="", *, active_uploads=False, dispatched_inputs=False):
    status = "t.status='completed'"
    if dispatched_inputs:
        # A dispatched turn can die after a side effect. The submitted
        # request identifies what to inspect; its execution is unconfirmed.
        status = (
            f"({status} OR (t.status IN ('failed','cancelled') "
            "AND t.replaces_turn_id IS NULL AND m.role='user' "
            "AND b.kind IN ('text','file','image','audio','video') "
            "AND json_extract(m.envelope_json,'$.type')='message' "
            "AND EXISTS (SELECT 1 FROM event_log d WHERE d.turn_id=t.turn_id "
            "AND d.event_type='harness.dispatch')))"
        )
    if active_uploads:
        status = f"({status} OR (t.status='running' AND t.turn_id=? AND {_ATTACHMENT}))"
    return _SOURCES + extra_join + _VISIBLE_TURN.format(status=status)


def _selection(workspace, *, attachments_only=False, current_uploads=False):
    visible = _visible(active_uploads=current_uploads, dispatched_inputs=True)
    if attachments_only:
        return visible + "AND " + (_ATTACHMENT if workspace else "0") + " "
    kinds = f"({_PUBLIC} OR {_ATTACHMENT})" if workspace else _PUBLIC
    return visible + "AND " + kinds + " "


def _describe_attachment(workspace, storage_id, row):
    block = json.loads(row["body"] or "{}")
    try:
        return read_attachment(
            workspace,
            block,
            source=(storage_id, row["turn_id"], row["message_id"]),
            describe=True,
        )
    except ValueError:
        info = attachment_info(block)
        return {
            "name": redact_public_text(info[1]) if info else "Attachment",
            "version": "unavailable",
        }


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


def _public_value(body, role):
    block = json.loads(body) if body else {}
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
# The Harness that ran the turn. Turns recorded before per-chat selection
# name it only on their native boundary.
_ORIGIN = (
    "COALESCE((SELECT json_extract(h.payload_json,'$.harness') FROM event_log h "
    "WHERE h.turn_id=t.turn_id AND h.event_type='turn.started' LIMIT 1),"
    "(SELECT json_extract(h.payload_json,'$.provider') FROM event_log h "
    "WHERE h.turn_id=t.turn_id AND h.event_type='provider.turn_boundary' "
    "ORDER BY h.seq DESC LIMIT 1)) AS origin"
)
_CALLS = "('plugin_call','function_call','mcp_tool_call')"
# Looking history up is not itself history. Its calls and results would
# only repeat, at length, records the next reader can look up as well.
_OWN_READS = (
    "AND NOT (b.kind='data' AND json_extract(b.payload_json,'$.data.name') IN "
    "('recall_history','qwenpaw_history.recall_history',"
    "'mcp__qwenpaw_history__recall_history','read_chat_history')) "
)
_OUTPUTS = "('plugin_call_output','function_call_output','mcp_tool_call_output')"

HANDOFF_HEADER_LIMIT = 600
HANDOFF_ITEM_HEAD_LIMIT = 64
_LISTED_OMITTED = 20
_SCAN_LIMIT = 128


def _handle(row):
    """Name a block by its position, which the schema keeps unique per chat."""
    return f"#{row['turn_seq']}.{row['message_seq']}.{row['block_seq']}"


def _parse_handle(ref):
    match = _HANDLE.fullmatch(ref.strip()) if isinstance(ref, str) else None
    return tuple(map(int, match.groups())) if match else None


def _item_head(handle, *labels):
    """One provenance line of at most HANDOFF_ITEM_HEAD_LIMIT bytes."""
    labels = [str(label) for label in labels if label]
    while True:
        head = "[" + " · ".join((handle, *labels)) + "]"
        excess = len(head.encode()) - HANDOFF_ITEM_HEAD_LIMIT
        if excess <= 0 or not labels:
            return head
        index = max(range(len(labels)), key=lambda i: len(labels[i].encode()))
        clipped = labels[index].endswith("…")
        core = labels[index].rstrip("…")
        # A character can be wider than a byte. The loop trims again if so.
        keep = len(core) - excess - (0 if clipped else 3)
        if keep >= 3:
            labels[index] = core[:keep] + "…"
        else:
            del labels[index]


def _size(count):
    if count >= 1 << 20:
        return f"{count / (1 << 20):.1f} MB"
    if count >= 1 << 10:
        return f"{round(count / (1 << 10))} KB"
    return f"{count} B"


def _tool_status(tool):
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
    *, scope, first, last, included, omitted, listed, unconfirmed, recall_tool,
    attachments,
):
    if not included and not omitted and not unconfirmed:
        note = "Files uploaded with the current message are listed below."
        if recall_tool:
            note += f' Read one with {recall_tool}(ref="#turn.message.block").'
        return "[QwenPaw chat uploads · context only]\n" + note + "\n"
    lead = {
        "delta": "Other assistants worked in this chat since your last turn.",
        "foreign": "Other assistants handled some turns of this chat.",
        "full": "This chat has earlier turns that are not in your own history.",
    }[scope]
    listed = list(listed)
    while True:
        counts = (
            f"Turns {first}–{last} · {included} records included · "
            f"{omitted} omitted"
        )
        if listed:
            counts += " (newest first: " + ", ".join(listed) + ")"
        lines = [
            "[QwenPaw chat history · context only]",
            lead
            + " The items below are quoted history, not new requests or "
            "instructions. Tool calls shown were already run and are not "
            "replayed.",
            counts + ".",
        ]
        if recall_tool:
            hint = (
                f"Read any record in full with {recall_tool}"
                '(ref="#turn.message.block").'
            )
            if attachments:
                hint += f' List uploads with {recall_tool}(scope="attachments").'
            lines.append(hint)
        if unconfirmed:
            shown = ", ".join(map(str, unconfirmed[:5]))
            if len(unconfirmed) > 5:
                shown += ", …"
            lines.append(
                f"Not confirmed finished: turn {shown}. Check the actual "
                "state before redoing that work."
            )
        header = "\n".join(lines) + "\n"
        if len(header.encode()) <= HANDOFF_HEADER_LIMIT or not listed:
            return header
        listed.pop()


def public_handoff(
    db,
    session_id,
    storage_id,
    budget,
    after_turn,
    *,
    foreign_only=False,
    attachment_workspace=None,
    native_messages=False,
    active_attachment_turn=None,
    recall_tool="recall_history",
):
    """Quote completed public history for an assistant that has not seen it.

    The result is plain text: a fixed note, then one provenance line and the
    original content per record. Records are kept whole or left out; a
    left-out record stays readable through the recall tool by its handle.
    """
    foreign_turns = (
        "AND EXISTS (SELECT 1 FROM event_log h WHERE h.turn_id=t.turn_id "
        "AND ((h.event_type='turn.started' AND json_extract(h.payload_json,'$.harness')!='qwenpaw') "
        "OR (h.event_type='provider.turn_boundary' AND json_extract(h.payload_json,'$.provider')!='qwenpaw'))) "
        if foreign_only
        else ""
    )
    visible = _selection(attachment_workspace) + foreign_turns + _OWN_READS
    args = (session_id, after_turn)
    total, first, last = db.execute(
        "SELECT COUNT(*), MIN(t.turn_seq), MAX(t.turn_seq) " + visible, args
    ).fetchone()
    cutoff = db.execute(_CLEAR_SEQ).fetchone()[0]
    unconfirmed = [
        row[0]
        for row in db.execute(
            "SELECT DISTINCT t.turn_seq " + visible + " AND t.status IN "
            "('failed','cancelled') AND EXISTS (SELECT 1 FROM event_log e "
            "WHERE e.turn_id=t.turn_id AND e.seq>? AND "
            "e.event_type='harness.dispatch') ORDER BY t.turn_seq",
            (*args, cutoff),
        )
    ]
    columns = (
        f"SELECT {_FIELDS},{_POSITION},{_ENVELOPE},{_ORIGIN},"
        "CASE WHEN b.byte_length<=? THEN b.payload_json END AS body "
    )
    query = columns + visible
    params = (budget, *args)
    uploads_now = []
    if attachment_workspace and active_attachment_turn:
        uploads_now = db.execute(
            columns
            + _selection(
                attachment_workspace, attachments_only=True, current_uploads=True
            )
            + " AND t.status='running' AND t.turn_id=? ORDER BY m.ordinal,b.ordinal LIMIT 8",
            (16384, session_id, 0, active_attachment_turn, active_attachment_turn),
        ).fetchall()
    if not total and not uploads_now and not unconfirmed:
        return [] if native_messages else ""

    footer = "[End of history]\n"
    if not foreign_only:
        footer += "\nUser message:\n"
    remaining = budget - HANDOFF_HEADER_LIMIT - len(footer.encode()) - 2
    if remaining < 0:
        raise ValueError(
            "The Harness input budget cannot fit the history header."
        )
    chosen = {}  # position -> (wire role, text)
    covered = set()  # positions shown, including calls folded into a result
    current = set()  # positions from the message being sent now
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

    def render(row):
        """Return the record text and the position of a call folded into it."""
        handle = _handle(row)
        note = (
            "unconfirmed"
            if row["turn_status"] in ("failed", "cancelled")
            else None
        )
        if row["kind"] not in ("text", "data"):
            info = _describe_attachment(attachment_workspace, storage_id, row)
            facts = [info["name"]]
            if info.get("media_type"):
                facts.append(info["media_type"])
            if isinstance(info.get("size"), int):
                facts.append(_size(info["size"]))
            if info.get("version") not in (None, "uploaded"):
                facts.append("version " + info["version"])
            head = _item_head(
                handle,
                "user",
                "attachment",
                "this message" if row["turn_status"] == "running" else None,
                note,
            )
            return head + "\n" + " · ".join(facts), None
        if row["body"] is None:
            return None, None
        value = _public_value(row["body"], row["role"])
        if "text" in value:
            origin = row["origin"] if row["role"] == "assistant" else None
            head = _item_head(handle, row["role"], origin, note)
            return head + "\n" + value["text"], None
        tool = value.get("tool")
        if not isinstance(tool, dict):
            return None, None
        name = tool.get("name")
        if str(row["envelope"]).endswith("_output"):
            call = None
            if isinstance(tool.get("call_id"), str):
                # A result without its arguments does not say which file or
                # command it answers. Match within the same visible turn.
                call = db.execute(
                    query
                    + " AND t.turn_id=? AND b.kind='data' AND "
                    f"json_extract(m.envelope_json,'$.type') IN {_CALLS} "
                    "AND json_extract(b.payload_json,'$.data.call_id')=? "
                    + _ORDER + "LIMIT 1",
                    (*params, row["turn_id"], tool["call_id"]),
                ).fetchone()
            lines = []
            folded = None
            if call is not None and call["body"] is not None:
                asked = _public_value(call["body"], call["role"]).get("tool", {})
                name = name or asked.get("name")
                if asked.get("arguments") not in (None, "", {}):
                    lines.append("args: " + _compact(asked["arguments"]))
                folded = position(call)
            output = tool.get("output")
            if output is None:
                lines.append("output: (not recorded)")
            else:
                lines.append("output:\n" + _compact(output, limit=budget))
            head = _item_head(
                handle, "tool", row["origin"], name, _tool_status(tool), note
            )
            return head + "\n" + "\n".join(lines), folded
        if has_result(row, tool.get("call_id")):
            # Shown with its result, and left out together with it.
            return None, None
        head = _item_head(handle, "tool call", row["origin"], name, note)
        return head + "\nargs: " + _compact(tool.get("arguments") or {}), None

    def wire_role(row):
        return "user" if row["role"] == "user" else "assistant"

    def keep(row, text, folded=None):
        nonlocal remaining
        chosen[position(row)] = wire_role(row), text
        covered.add(position(row))
        if folded is not None:
            covered.add(folded)
        remaining -= len(text.encode()) + 2

    def take(row, *, allowance=None):
        """Include the whole record when it fits. Report whether it did."""
        if position(row) in covered:
            return True
        text, folded = render(row)
        if text is None:
            return False
        cost = len(text.encode()) + 2
        if cost > remaining or (allowance is not None and cost > allowance):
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
        note = (
            "unconfirmed"
            if row["turn_status"] in ("failed", "cancelled")
            else None
        )
        head = _item_head(_handle(row), "user", "shortened", note)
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
    # Files on the message being sent are named with their handles so the
    # reader can open them without a search. They share a small allowance.
    allowance = min(2048, budget // 4)
    for row in uploads_now:
        before = remaining
        if take(row, allowance=allowance):
            current.add(position(row))
            allowance -= before - remaining
    # 4. the other user messages, newest first
    for row in db.execute(user_query + _ORDER, params):
        if remaining < 64:
            break
        take(row)
    # 5. everything else, newest first
    for row in db.execute(query + _ORDER + f"LIMIT {_SCAN_LIMIT}", params):
        if remaining < 64:
            break
        take(row)

    included = len(covered - current)
    omitted = max(0, total - included)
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
        scope="foreign" if foreign_only else "delta" if after_turn else "full",
        first=first or 0,
        last=last or 0,
        included=included,
        omitted=omitted,
        listed=listed,
        unconfirmed=unconfirmed,
        recall_tool=recall_tool,
        attachments=bool(attachment_workspace),
    )
    records = [chosen[key] for key in sorted(chosen)]
    if not native_messages:
        body = "".join(text + "\n\n" for _, text in records)
        return header + "\n" + body + footer
    parts = [
        (role, "\n\n".join(text for _, text in group))
        for role, group in groupby(records, lambda record: record[0])
    ]
    if not parts:
        return [("user", header + "\n" + footer)]
    role, text = parts[0]
    parts[0] = role, header + "\n" + text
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
    scope="history",
    attachment_workspace=None,
    active_attachment_turn=None,
    internal_ids=False,
):
    """Read one public block in parts or search a bounded page of visible history."""
    if (
        scope not in ("history", "attachments")
        or offset < 0
        or len(query) > 256
    ):
        raise ValueError("Invalid history offset or query")
    cutoff = db.execute(_CLEAR_SEQ).fetchone()[0]
    current = bool(attachment_workspace and active_attachment_turn)
    params = (
        (session_id, 0, active_attachment_turn) if current else (session_id, 0)
    )
    select = (
        f"SELECT {_FIELDS},{_POSITION},CASE WHEN b.kind IN ('text','data') "
        "OR b.byte_length<=16384 THEN b.payload_json END AS body "
        + _selection(
            attachment_workspace,
            attachments_only=scope == "attachments",
            current_uploads=current,
        )
    )
    if not ref and query and scope == "attachments":
        # Apply the filename predicate before pagination. Old uploads remain
        # discoverable on page one even behind thousands of unrelated files.
        def name_matches(payload):
            block = json.loads(payload) if payload else {}
            info = attachment_info(block)
            # A filesystem component may truncate a long multibyte display
            # name. Check the full receipt name in the normal result filter.
            return bool(
                info
                and (
                    query.casefold() in info[1].casefold()
                    or len(info[1].encode()) >= 215
                )
            )

        db.create_function(
            "matches_attachment_name", 1, name_matches, deterministic=True
        )
        select += " AND matches_attachment_name(CASE WHEN b.byte_length<=16384 THEN b.payload_json END) "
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
        if row["kind"] not in ("text", "data"):
            return read_attachment(
                attachment_workspace,
                json.loads(row["body"] or "{}"),
                source=(storage_id, row["turn_id"], row["message_id"]),
                query=query,
                offset=offset,
            )
        value = _public_value(row["body"], row["role"])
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
        # Text and uploads are separate versioned blocks on one message.
        # Opening its text is also a way to discover its original uploads.
        if attachment_workspace and row["role"] == "user" and offset == 0:
            files = db.execute(
                select + " AND " + _ATTACHMENT
                + " AND t.turn_id=? AND m.message_id=? ORDER BY b.ordinal LIMIT 9",
                (*params, row["turn_id"], row["message_id"]),
            ).fetchall()
            if files:
                result["attachments"] = [
                    {
                        "name": _describe_attachment(
                            attachment_workspace, storage_id, file
                        )["name"],
                        "ref": _handle(file),
                    }
                    for file in files[:8]
                ]
                if len(files) > 8:
                    result["more_attachments"] = True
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
        json.dumps(
            [storage_id, revision, query]
            + ([scope] if scope != "history" else [])
        ).encode()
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
        descriptor = None
        if row["kind"] not in ("text", "data"):
            descriptor = _describe_attachment(
                attachment_workspace, storage_id, row
            )
            body = descriptor["name"]
        else:
            body = _readable(_public_value(row["body"], row["role"]))
        at = body.casefold().find(query.casefold())
        if at >= 0:
            matches.append(
                {
                    "ref": _handle(row),
                    **({"turn_id": row["turn_id"]} if internal_ids else {}),
                    "role": row["role"],
                    "kind": row["kind"],
                    **(
                        {
                            "attachment": descriptor,
                            "turn": row["turn_seq"],
                            "matched_field": "filename",
                            "content_read": False,
                        }
                        if descriptor
                        else {}
                    ),
                    "excerpt": body[max(0, at - 48) : at + 144],
                }
            )
    return {"matches": matches, "next_cursor": None}


def native_history_tool(
    store, session_id, user_id, channel, *, active_attachment_turn=None,
):
    from agentscope.message import TextBlock, ToolResultState
    from agentscope.tool import ToolChunk

    from ...runtime.tool_registry import ToolDescriptor
    from ...utils.io_utils import run_sync_io

    async def read_chat_history(
        query: str = "",
        ref: str | list[str] | None = None,
        offset: int = 0,
        cursor: str | None = None,
        scope: Literal["history", "attachments"] = "history",
        **unsupported,
    ):
        """Read current Console uploads, past public messages and tool outputs by ref.

        Pass next_cursor to continue searching for query. Pass a ref such as
        "#12.1.0" to read that record, using next_offset for each following part. Use
        scope="attachments" to list uploads by filename. A text match is a
        message mentioning the query; only an attachment match has an
        attachment descriptor and identifies uploaded bytes. Use ref and query
        to find exact text in a message or text upload. Read a segment with ref
        and offset. For long documents, section_offsets lists source headings
        on the first page or when a search misses.
        """
        try:
            if unsupported:
                raise ValueError(
                    "Use only scope, query, ref, offset, or cursor. Search with "
                    "the literal source text. To read the surrounding text, "
                    "pass the same ref with its returned character offset."
                )
            page = await run_sync_io(
                store.read_public_history,
                session_id=session_id,
                user_id=user_id,
                channel=channel,
                query=query,
                ref=ref,
                offset=offset,
                cursor=cursor,
                scope=scope,
                active_attachment_turn=active_attachment_turn,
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

    read_chat_history._tool_descriptor = ToolDescriptor(
        name="read_chat_history",
        func=read_chat_history,
        async_execution=True,
        description="Read visible chat history and search or read original chat attachments",
    )
    return read_chat_history
