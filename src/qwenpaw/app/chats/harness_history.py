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
    "and copy the complete returned ref. For an upload, use scope=attachments "
    "with its filename as query."
)


class HistoryReadArguments(BaseModel):
    """The same read-only call is exposed natively and over MCP."""

    model_config = ConfigDict(extra="forbid")
    scope: Literal["history", "attachments"] = Field(
        default="history",
        description="Use attachments to find an upload by filename.",
    )
    ref: list[str] | None = Field(
        default=None,
        min_length=4,
        max_length=4,
        description="Copy all four strings from one result to read that exact version.",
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


def request_with_upload_before_choice(db, session_id, storage_id, cutoff, position):
    """Return the text ref of the request answered immediately before a choice.

    Adjacency supplies provenance only. The user may have selected an option
    that does not involve any of the uploads on that request.
    """
    visible = _selection(None)
    reply = db.execute(
        "SELECT t.turn_seq,m.ordinal " + visible
        + " AND m.role='assistant' AND b.kind='text' "
        + " AND (t.turn_seq,m.ordinal)<(?,?) " + _ORDER + "LIMIT 1",
        (session_id, 0, *position[:2]),
    ).fetchone()
    if not reply:
        return None
    request = db.execute(
        f"SELECT {_FIELDS}, EXISTS(SELECT 1 FROM transcript_blocks a "
        "WHERE a.session_id=m.session_id AND a.message_id=m.message_id "
        "AND a.kind IN ('file','image','audio','video')) AS has_upload "
        + visible
        + " AND m.role='user' AND b.kind='text' AND t.turn_seq=? AND m.ordinal<? "
        + " ORDER BY m.ordinal DESC,b.ordinal LIMIT 1",
        (session_id, 0, *reply),
    ).fetchone()
    if request and request["has_upload"]:
        return _reference(cutoff, storage_id, request)
    return None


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


def is_continuation(text):
    return isinstance(text, str) and text.strip().casefold().rstrip(
        "。.!！"
    ) in {"继续", "请继续", "continue", "please continue", "go on"}


def public_handoff(
    db,
    session_id,
    storage_id,
    budget,
    after_turn,
    *,
    foreign_only=False,
    attachment_workspace=None,
    standing_only=False,
    continuing=False,
    native_messages=False,
    active_attachment_turn=None,
):
    """Quote recent completed public blocks, keeping stable source references."""
    if continuing:
        standing_only = False
    foreign_turns = (
        "AND EXISTS (SELECT 1 FROM event_log h WHERE h.turn_id=t.turn_id "
        "AND ((h.event_type='turn.started' AND json_extract(h.payload_json,'$.harness')!='qwenpaw') "
        "OR (h.event_type='provider.turn_boundary' AND json_extract(h.payload_json,'$.provider')!='qwenpaw'))) "
        if foreign_only and not continuing
        else ""
    )
    visible = _selection(attachment_workspace) + foreign_turns
    args = (session_id, 0 if continuing else after_turn)
    total, first, last, uploads = db.execute(
        f"SELECT COUNT(*), MIN(t.turn_seq), MAX(t.turn_seq), "
        f"COUNT(CASE WHEN {_ATTACHMENT} THEN 1 END) " + visible, args
    ).fetchone()
    from .continuity import current_requirements

    cutoff = db.execute(_CLEAR_SEQ).fetchone()[0]
    requirements = current_requirements(db, session_id, storage_id, cutoff)
    uncertain = db.execute(
        "SELECT t.turn_seq FROM transcript_turns t JOIN event_log e ON e.turn_id=t.turn_id "
        "WHERE t.session_id=? AND e.seq>? AND e.event_type='harness.dispatch' "
        "AND t.status IN ('failed','cancelled') AND NOT EXISTS "
        "(SELECT 1 FROM transcript_turns r WHERE r.replaces_turn_id=t.turn_id "
        "AND r.status='completed' AND r.session_id=t.session_id) ORDER BY t.turn_seq",
        (session_id, cutoff),
    )
    pending = [row[0] for row in uncertain]
    current_uploads = []
    if attachment_workspace and active_attachment_turn:
        current_uploads = db.execute(
            f"SELECT {_FIELDS}, t.turn_seq, m.ordinal AS message_seq, b.ordinal AS block_seq,"
            " CASE WHEN b.byte_length<=16384 THEN b.payload_json END AS body "
            + _selection(attachment_workspace, attachments_only=True, current_uploads=True)
            + " AND t.status='running' AND t.turn_id=? ORDER BY m.ordinal,b.ordinal LIMIT 8",
            (session_id, 0, active_attachment_turn, active_attachment_turn),
        ).fetchall()
    if (standing_only or (foreign_only and not total)) and not (
        requirements or pending or current_uploads
    ):
        return [] if native_messages else ""
    header = (
        "Quoted public history from this QwenPaw chat. Later corrections apply "
        "within their scope. Do not repeat completed work. Follow the current "
        "request about which steps to take now and which to defer. If asked "
        "only to agree on a plan, acknowledge it and wait. An upload can be "
        "saved for a later step. Inspect only the sources needed for the "
        "current request. "
    )
    header += (
        "History refs and scope=attachments are available for lookup when needed. "
        if attachment_workspace else
        "History refs are available for message lookup when needed. "
    )
    header += "To locate a passage in an omitted message, use its ref and a literal query.\n"
    if current_uploads:
        header += (
            "Current Console uploads have versioned attachment records below when space permits. "
            "Open an upload using read_chat_history with its ref, or find it by filename with "
            "scope=attachments. Project file tools read the separate project directory.\n"
        )
    if continuing:
        header += (
            "Continue the selected plan through its remaining verifiable steps in this turn. "
            "Check the latest public tool results first. "
        )
        if attachment_workspace:
            header += (
                "When the plan depends on an upload, use the history tool with "
                "scope=attachments and its filename, then ref and query for the cited section. "
            )
        header += (
            "Report the requested facts and identify each source. "
            "Base any pass/fail criterion on the user's words or the selected specification. "
            "A previous assistant's inference is not a requirement. When the requested checks "
            "are complete, finish within the agreed scope. Ask for help only for a concrete blocker.\n"
        )
    footer = "End of quoted history.\n"
    if not foreign_only:
        footer += "\nCurrent user request:\n"
    coverage = f"Turns {first or 0}–{last or 0}: {total} public blocks; "
    if uploads:
        coverage += f"{uploads} uploaded items in that range; "
    if standing_only:
        coverage = ""
    if pending:
        coverage += (
            "Unconfirmed execution in turns "
            + ", ".join(map(str, pending))
            + ". Inspect actual state before any retry. "
        )
    remaining = budget - len(
        (header + coverage + f"{total} omitted.\n" + footer).encode()
    )
    if remaining < 0:
        raise ValueError(
            "The Harness input budget cannot fit the history header."
        )
    columns = (
        f"SELECT {_FIELDS}, t.turn_seq, m.ordinal AS message_seq, "
        "b.ordinal AS block_seq, CASE WHEN b.byte_length<=? "
        "THEN b.payload_json END AS body "
    )
    query = columns + visible
    params = (budget, *args)
    selected = {}
    intact = 0
    user_positions = set()

    durable = {}
    for position, entry in requirements:
        durable.setdefault(position, []).append(entry)
        if entry["topic"] == "selected-plan":
            user_positions.add(position[:2])
    choice_sources = {}
    expanded = {}
    partial = set()

    def encode(record):
        return (
            json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            + "\n"
        )

    # Reserve source-grounded requirements first. Only use surrounding prose
    # once every restriction has room. Include a retrievable source on failure.
    for position, entries in durable.items():
        ref = entries[0]["ref"]
        rules = [
            {k: v for k, v in item.items() if k not in ("ref", "role")}
            for item in entries
        ]
        record = {"ref": ref, "role": "user", "requirements": rules}
        for rule in rules:
            source = rule.pop("request_with_upload", None)
            if source and continuing and attachment_workspace:
                choice_sources[position] = source
        minimal = encode(record)
        body = db.execute(
            "SELECT CASE WHEN byte_length<=2048 THEN payload_json END FROM "
            "transcript_blocks WHERE session_id=? AND message_id=? AND block_id=?",
            (session_id, ref[1], ref[2]),
        ).fetchone()[0]
        full = None
        if body:
            quoted = _public_value(body, "user").get("text")
            if quoted is not None:
                full = encode(
                    {
                        **record,
                        "text": quoted,
                        "requirements": [
                            {k: v for k, v in item.items() if k != "text"}
                            for item in rules
                        ],
                    }
                )
        if full and len(full.encode()) <= len(minimal.encode()):
            minimal = full
        else:
            partial.add(position)
            if full:
                expanded[position] = full
        remaining -= len(minimal.encode())
        if remaining < 0:
            raise ValueError(
                "The Harness input budget cannot fit the current task requirements "
                f"from turn {position[0]}. Narrow or withdraw requirements before continuing."
            )
        selected[position] = minimal
    for position, full in reversed(expanded.items()):
        extra = len(full.encode()) - len(selected[position].encode())
        if extra <= remaining:
            remaining -= extra
            selected[position] = full
            partial.discard(position)

    # The link is optional. Reserve the actual requirements before adding it.
    for position, source in choice_sources.items():
        original = selected[position]
        linked = encode({**json.loads(original), "request_with_upload_before_choice": source})
        cost = len(linked.encode()) - len(original.encode())
        if cost <= remaining:
            selected[position] = linked
            remaining -= cost

    counted = set()

    def keep_user_excerpt(row):
        """Quote both ends of a priority user block within its byte allowance."""
        nonlocal remaining
        position = (row["turn_seq"], row["message_seq"], row["block_seq"])
        old = selected.get(position)
        if not old or remaining < 128:
            return
        record = json.loads(old)
        if (
            "text" in record
            or "excerpts" in record
            or not (record.get("omitted") or position in partial)
        ):
            return
        # Redact the whole source before taking slices. Restrict this optional
        # preview to two bounded reads; larger pastes remain readable by ref.
        body = db.execute(
            "SELECT payload_json FROM transcript_blocks WHERE session_id=? "
            "AND message_id=? AND block_id=? AND byte_length<=1048576",
            (session_id, row["message_id"], row["block_id"]),
        ).fetchone()
        if not body:
            return
        text = _readable(_public_value(body[0], row["role"]))
        allowance = min(remaining, budget // 8, 1024)
        width = min(len(text) // 2, 160)
        while width:
            updated = encode(
                {
                    **record,
                    "omitted": True,
                    "excerpts": [
                        {"offset": 0, "text": text[:width]},
                        {"offset": len(text) - width, "text": text[-width:]},
                    ],
                }
            )
            extra = len(updated.encode()) - len(old.encode())
            if extra <= allowance:
                selected[position] = updated
                remaining -= extra
                partial.add(position)
                return
            width //= 2

    def include(row, *, from_range=True, priority_user=False, allowance=None):
        nonlocal intact, remaining
        position = (row["turn_seq"], row["message_seq"], row["block_seq"])
        if position in selected:
            if (
                from_range
                and position not in counted
                and position not in partial
                and row["body"] is not None
            ):
                counted.add(position)
                intact += 1
            return
        if remaining < 64:
            return
        value = (
            {
                "attachment": _describe_attachment(
                    attachment_workspace, storage_id, row
                )
            }
            if row["kind"] not in ("text", "data")
            else _public_value(row["body"], row["role"])
        )
        record = {
            "ref": _reference(cutoff, storage_id, row),
            "role": row["role"],
            **value,
        }
        if row["turn_status"] in ("failed", "cancelled"):
            record[
                "execution"
            ] = "unconfirmed: inspect actual effects; do not replay"
        line = encode(record)
        size = len(line.encode())
        if priority_user and size > remaining and "text" in record:
            del record["text"]
            record["omitted"] = True
            line = encode(record)
            size = len(line.encode())
        if size <= remaining and (allowance is None or size <= allowance):
            selected[position] = line
            remaining -= size
            if record.get("omitted"):
                partial.add(position)
            elif from_range:
                counted.add(position)
                intact += 1
            if row["role"] == "user":
                user_positions.add(position[:2])

    # Prioritise users before applying a cap to tool traffic. SQL streams
    # bounded-size bodies; retain only rows that fit in the outgoing packet.
    user_query = query + " AND m.role='user' AND b.kind='text' "
    for order, priority_user in (
        ()
        if standing_only
        else (
            (_ORDER + "LIMIT 1", True),
            (" ORDER BY t.turn_seq,m.ordinal,b.ordinal LIMIT 1", True),
            (_ORDER, False),
        )
    ):
        for row in db.execute(user_query + order, params):
            include(row, priority_user=priority_user)
            if priority_user:
                keep_user_excerpt(row)
    # Carry the answer that gave a short reply such as “the second option”
    # its meaning. Several user blocks can refer to the same assistant.
    assistant = query + " AND m.role='assistant' AND b.kind='text' "
    for turn, message in sorted(user_positions, reverse=True):
        linked = (
            columns
            + _selection(attachment_workspace)
            + " AND m.role='assistant' AND b.kind='text' "
        )
        linked_args = (budget, session_id, 0)
        prior = db.execute(
            linked + " AND (t.turn_seq,m.ordinal)<(?,?) " + _ORDER + "LIMIT 1",
            (*linked_args, turn, message),
        ).fetchone()
        if prior is not None:
            for row in db.execute(
                linked + " AND m.message_id=? ORDER BY b.ordinal",
                (*linked_args, prior["message_id"]),
            ):
                include(row, from_range=False)
    # A file in the current message is already visible to the scoped reader.
    # Offer its actual ref before bulk history without reading its contents.
    # Previous user quotations and durable requirements have first claim.
    upload_floor = remaining - min(2048, budget // 4)
    for row in current_uploads:
        include(row, from_range=False, allowance=remaining - upload_floor)
    if continuing:
        # Put the latest assistant checkpoint and its actual tool outcomes
        # ahead of bulk uploads and telemetry, even on an already-bound thread.
        for row in db.execute(assistant + _ORDER + "LIMIT 1", params):
            include(row)
        outcomes = (
            query
            + " AND json_extract(m.envelope_json,'$.type') IN ('plugin_call_output','function_call_output','mcp_tool_call_output') "
        )
        for row in db.execute(outcomes + _ORDER + "LIMIT 4", params):
            include(row)
            # A successful read without its arguments does not identify the
            # file. Match within the same visible turn, before its result.
            position = (row["turn_seq"], row["message_seq"], row["block_seq"])
            if position not in selected:
                continue
            tool = json.loads(selected[position]).get("tool", {})
            if not (
                isinstance(tool.get("call_id"), str)
                and isinstance(tool.get("name"), str)
            ):
                continue
            called = db.execute(
                query
                + " AND t.turn_id=? AND m.role='assistant' AND m.ordinal<?"
                + " AND json_extract(m.envelope_json,'$.type') IN ('plugin_call','function_call','mcp_tool_call')"
                + " AND b.kind='data' AND json_extract(b.payload_json,'$.data.call_id')=?"
                + " AND json_extract(b.payload_json,'$.data.name')=?"
                + _ORDER + "LIMIT 1",
                (*params, row["turn_id"], row["message_seq"],
                 tool["call_id"], tool["name"]),
            ).fetchone()
            if called is not None:
                include(called)

    if attachment_workspace and not standing_only:
        # An upload sent with an included user instruction is a better source
        # than an arbitrary file in a later batch of unrelated attachments.
        for turn, message in sorted(user_positions):
            for row in db.execute(
                query
                + " AND "
                + _ATTACHMENT
                + " AND t.turn_seq=? AND m.ordinal=? ORDER BY b.ordinal",
                (*params, turn, message),
            ):
                include(row)
        for row in db.execute(query + " AND " + _ATTACHMENT + _ORDER, params):
            include(row)
    if not standing_only:
        for row in db.execute(assistant + _ORDER + "LIMIT 1", params):
            include(row)
        for row in db.execute(query + _ORDER + "LIMIT 128", params):
            include(row)
    header += coverage
    if not standing_only:
        header += f"{max(0, total - intact)} omitted.\n"
    lines = (selected[key] for key in sorted(selected))
    if not native_messages:
        return header + "".join(lines) + footer

    def wire_role(line):
        # The envelope role was supplied by the transcript projection. Tool
        # results stay quoted text; a native tool call cannot be fabricated.
        return "user" if json.loads(line)["role"] == "user" else "assistant"

    parts = [
        (role, "".join(group)) for role, group in groupby(lines, wire_role)
    ]
    if not parts:
        return [("user", header + footer)]
    role, first = parts[0]
    parts[0] = (role, header + first)
    role, last_text = parts[-1]
    parts[-1] = (role, last_text + footer)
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
        f"SELECT {_FIELDS},t.turn_seq,CASE WHEN b.kind IN ('text','data') "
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
        if len(ref) != 4 or cursor:
            raise ValueError("Specify a single complete history ref")
        row = db.execute(
            select + " AND t.turn_id=? AND m.message_id=? AND b.block_id=?",
            (*params, *ref[:3]),
        ).fetchone()
        if row is None or _reference(cutoff, storage_id, row) != list(ref):
            raise ValueError(HISTORY_REFERENCE_UNAVAILABLE)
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
                        "ref": _reference(cutoff, storage_id, file),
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
                    "ref": _reference(cutoff, storage_id, row),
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
    discussion_only=False,
):
    from agentscope.message import TextBlock, ToolResultState
    from agentscope.tool import ToolChunk

    from ...runtime.tool_registry import ToolDescriptor
    from ...utils.io_utils import run_sync_io

    async def read_chat_history(
        query: str = "",
        ref: list[str] | None = None,
        offset: int = 0,
        cursor: str | None = None,
        scope: Literal["history", "attachments"] = "history",
        **unsupported,
    ):
        """Read current Console uploads, past public messages and tool outputs by ref.

        Pass next_cursor to continue searching for query. Pass a complete ref
        to read that result, using next_offset for each following part. Use
        scope="attachments" to list uploads by filename. A text match is a
        message mentioning the query; only an attachment match has an
        attachment descriptor and identifies uploaded bytes. Use ref and query
        to find exact text in a message or text upload. Read a segment with ref
        and offset. For long documents, section_offsets lists source headings
        on the first page or when a search misses.
        """
        try:
            if discussion_only and scope == "attachments":
                raise ValueError("This turn is limited to discussing the plan.")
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
                **({"include_attachments": False} if discussion_only else {}),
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
