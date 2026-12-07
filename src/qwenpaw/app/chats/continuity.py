# -*- coding: utf-8 -*-
"""Ground explicit task requirements in committed user blocks.

This index records quotations. It cannot grant tool or filesystem permission.
Ambiguous statements stay in the normal searchable conversation.
"""
import hashlib
import json
import re


_SENTENCE = re.compile(r".+?(?:[。！？!?]|\.(?=\s|$)|$)")
_REPORTED = re.compile(
    r"有人|有人说|他说|她说|他们说|建议是|例如|举例|假设|如果|是否|要不要|"
    r"\b(?:suggested|example|suppose|if|whether|they said)\b",
    re.I,
)
_SCOPE = re.compile(
    r"测试环境|生产环境|预发环境|\b(?:staging|production|test environment)\b", re.I
)
_SCOPE_NAMES = {
    "测试环境": "test",
    "test environment": "test",
    "生产环境": "production",
    "预发环境": "staging",
}
_REVOKE = re.compile(
    r"撤销|取消.+要求|不再要求|\b(?:revoke|withdraw|cancel the requirement)\b", re.I
)
_PATH = re.compile(
    r"(?<![\w./-])(?:[\w-]+/)*[A-Za-z0-9_][\w-]*\.[A-Za-z0-9_]+", re.ASCII
)
_DIRECT_READ = re.compile(
    r"^(?:请|现在|本次|仅限|在|只做|只进行|仅做|进入|切换|使用|撤销|取消)|"
    r"禁止|不得|不要|必须|只读检查|只读模式|\b(?:do not|must|only|never|revoke)\b",
    re.I,
)
_QUOTED = re.compile(r"“[^”]*(?:”|$)|「[^」]*(?:」|$)|\"[^\"\n]*(?:\"|$)")
_READ_ONLY = re.compile(
    r"只读|禁止(?:修改|写入|改)|不要(?:修改|写入|改)|\bread.only\b|\bdo not (?:write|edit|modify)\b",
    re.I,
)
_ROLLBACK = re.compile(r"回滚|\brollback\b", re.I)
_CHOICE = re.compile(
    r"^(?:请|就|那就)?(?:用|选|采用|按)(?:第[一二三四五六七八九\d]+[个种项]?方案|方案[一二三四五六七八九\d]+)|"
    r"^(?:use|choose|go with) (?:the )?(?:(?:second|first|third) (?:plan|option)|(?:option|plan) \d)",
    re.I,
)
_EXPLICIT = re.compile(
    r"必须|务必|禁止|不得|不要|只允许|改用|\b(?:must|never|required|instead)\b", re.I
)
_END_TASK = re.compile(
    r"^(?:结束(?:当前|这个|本次)任务|开始(?:一个)?新任务|end (?:this|the current) task|start a new task)[。.!！]?$",
    re.I,
)


def _candidates(text):
    in_fence = False
    offset = 0
    for line in text.splitlines(keepends=True):
        base, offset = offset, offset + len(line)
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or stripped.startswith(">"):
            continue
        masked = _QUOTED.sub(lambda m: " " * len(m[0]), line)
        for match in _SENTENCE.finditer(masked):
            original = line[match.start() : match.end()]
            quote = original.strip()
            if not quote or len(quote) > 1024:
                continue
            if (
                original != match[0]
                or _REPORTED.search(quote)
                or "?" in quote
                or "？" in quote
            ):
                continue
            start = (
                base + match.start() + len(match[0]) - len(match[0].lstrip())
            )
            scope = _SCOPE.search(quote) or _SCOPE.search(
                line[: match.start()]
            )
            scope = (
                _SCOPE_NAMES.get(scope[0].lower(), scope[0].lower())
                if scope
                else "task"
            )
            if _END_TASK.fullmatch(quote):
                yield "task-end", "task", "end", quote, start
                continue
            if _CHOICE.search(quote):
                subject = "selected-plan"
            elif _READ_ONLY.search(quote) and _DIRECT_READ.search(quote):
                subject = "file-access"
                paths = sorted(set(_PATH.findall(quote)))
                if paths:
                    subject += ":" + ",".join(paths)
            elif _ROLLBACK.search(quote) and (
                _EXPLICIT.search(quote) or _REVOKE.search(quote)
            ):
                subject = "rollback"
            elif _EXPLICIT.search(quote) and not _REVOKE.search(quote):
                subject = (
                    "quote:" + hashlib.sha256(quote.encode()).hexdigest()[:16]
                )
            else:
                continue
            yield subject, scope, "revoke" if _REVOKE.search(
                quote
            ) else "set", quote, start


_TASK_READ_ONLY = re.compile(
    r"^(?:(?:现在|本次|接下来|请|仅|只做|仅做|只进行|仅进行|任务期间|从现在起)[，：,: ]*)*"
    r"(?:只读(?:检查|模式)?(?:[，。,.]|$)|(?:不要|禁止|不得)(?:改动|修改|写入)任何文件)"
    r"|^(?:please )?(?:use read.only mode|read.only (?:checks|inspection) only|"
    r"do not (?:modify|edit|write) any files)\b",
    re.I,
)


def effective_read_only(current, user_text):
    """Only a clear, task-wide instruction can narrow the execution preset."""
    for subject, scope, action, quote, _ in _candidates(user_text):
        if action == "end":
            current = False
        elif subject == "file-access" and scope == "task":
            if action == "revoke":
                current = False
            elif _TASK_READ_ONLY.search(quote):
                current = True
    return current


_PLAN_ONLY = re.compile(
    r"(?:请)?(?:这(?:次|轮|会儿)|本(?:次|轮|回合)|今天|现在|目前|暂时)?"
    r"(?:先|只|仅|就)+(?:把(?:方案|计划)(?:定下来|列出来|确定下来)|"
    r"(?:讨论|比较|列出?|梳理|确定|确认|拟定|定)(?:一下)?"
    r"(?:[几两一二三\d]+个)?(?:方案|计划|选项))"
    r"(?:就行|即可|就好)?|"
    r"(?:(?:for now|this turn)\s+)?(?:please\s+)?(?:only|just)\s+"
    r"(?:discuss|compare|list|confirm|agree on|outline|draft)\s+"
    r"(?:the |our |a )?(?:plans?|options?|approach)(?: for now)?",
    re.I,
)
_DEFER = re.compile(
    r"还没(?:来|到|收到|准备好)|留到[^。！？.!?]{1,64}再|等[^。！？.!?]{1,64}再|等我(?:回来|通知|确认)|"
    r"先别(?:动手|执行|操作)|暂不执行|"
    r"\b(?:later|wait for (?:me|my)|hold off|not yet|hasn.t arrived)\b",
    re.I,
)
_DEFER_TAIL = re.compile(
    r"(?:[^。！？.?!，,]{0,32})留到[^。！？.?!，,]{1,24}再(?:读|查|核对|执行|处理)|"
    r"等[\w-]{1,24}?(?:到了?|到齐|就绪|准备好)(?:后|以后)?再(?:读|查|核对|执行|处理)|"
    r"(?:其余|其他|剩下的(?:工作|核对)?)?(?:等我(?:回来|通知|确认)|"
    r"等?我(?:回来|通知|确认)后?再(?:说|读|查|核对|执行|处理))|"
    r"(?:稍后|之后|以后)再?(?:读|查|处理|执行)|先别(?:动手|执行|操作)|暂不执行|"
    r"(?:please )?(?:wait for (?:me|my confirmation)|hold off for now)",
    re.I,
)
_VERSION_NOTE = re.compile(
    r"(?:这[份个张]?)?(?:附件|文件|资料|清单|文档)(?:是|为)"
    r"(?:旧版|新版|初稿|修订稿|修订版|原版|第[一二三四五六七八九\d]+版|v\d+(?:\.\d+)*)",
    re.I,
)
_HOLD = re.compile(
    r"(?:请)?(?:先|暂时)?(?:暂停(?:执行|操作)?|等我(?:回来|通知|确认)|别动手)|"
    r"(?:please )?(?:pause(?: here)?|wait for (?:me|my confirmation))",
    re.I,
)
_CURRENT_ACTION = re.compile(
    r"(?:^(?:请|先|帮我|麻烦|再)*(?:读|查|打开|运行|执行|搜索|核实|核对|检测|"
    r"修改|更新|写入|创建|提交|参考)|(?:根据|参照|结合|基于|查看后|前先)|"
    r"^(?:please |first |also )*(?:read|inspect|check|verify|open|run|"
    r"search|edit|update|write|create|send|deploy)\b|\b(?:based on|by inspecting)\b)",
    re.I,
)


def discussion_only_turn(text):
    """Narrow this invocation on an explicit plan-only instruction.

    A read-only policy can span turns. A request to defer work cannot. Only
    the user's own current prose is considered; mixed work requests retain
    the normal toolkit so they can complete their authorized first step.
    """
    if not text:
        return False
    if (
        _REPORTED.search(text) or _QUOTED.search(text)
        or re.search(r"(?m)^\s*(?:>|\x60{3}|~~~)|[?？]", text)
    ):
        return False
    clauses = [
        part.strip() for part in re.split(r"[。！!，,；;\n]|\.(?=\s|$)", text)
        if part.strip()
    ]
    if any(_CURRENT_ACTION.search(part) for part in clauses):
        return False
    if clauses and all(_HOLD.fullmatch(part) for part in clauses):
        return True
    for index, clause in enumerate(clauses):
        if not _PLAN_ONLY.fullmatch(clause):
            continue
        # A version label describes the upload. It neither requests a read
        # nor establishes a pause on its own.
        tails = [
            tail for tail in clauses[index + 1:]
            if not _VERSION_NOTE.fullmatch(tail)
        ]
        if any(not _DEFER_TAIL.fullmatch(tail) for tail in tails):
            continue
        return bool(
            tails or _DEFER.search(text)
            or re.search(r"只|仅|\b(?:just|only)\b", clause, re.I)
        )
    return False


def register_requirements(store, session_id, turn_id, timestamp):
    from .harness_history import redact_public_text

    rows = store._conn.execute(
        "SELECT m.message_id,b.block_id,b.content_hash,b.payload_json "
        "FROM transcript_messages m JOIN transcript_blocks b USING(session_id,message_id) "
        "WHERE m.session_id=? AND m.turn_id=? AND m.role='user' "
        "AND json_extract(m.envelope_json,'$.type')='message' AND b.kind='text' "
        "AND m.superseded_at IS NULL ORDER BY m.ordinal,b.ordinal",
        (session_id, turn_id),
    )
    for row in rows:
        text = redact_public_text(json.loads(row["payload_json"])["text"])
        for index, (subject, scope, action, quote, start) in enumerate(
            _candidates(text)
        ):
            store._append_fact(
                event_type="continuity.requirement",
                turn_id=turn_id,
                message_id=row["message_id"],
                block_id=row["block_id"],
                payload={
                    "hash": row["content_hash"],
                    "topic": subject,
                    "scope": scope,
                    "action": action,
                    "quote": quote,
                    "offset": start,
                },
                idempotency_key=f"requirement:{turn_id}:{row['message_id']}:{row['block_id']}:{row['content_hash']}:{index}",
                recorded_at=timestamp,
            )


def index_completed_requirements(store):
    """Catch up from public user blocks written by this or an older writer."""
    db = store._conn
    pending = (
        "SELECT e.seq, e.turn_id, e.recorded_at, t.session_id FROM event_log e "
        "JOIN transcript_turns t ON t.session_id=(SELECT session_id "
        "FROM transcript_sessions WHERE storage_id=?) AND t.turn_id=e.turn_id "
        "WHERE e.event_type='turn.completed' AND t.status='completed' "
        "AND e.seq > COALESCE((SELECT last_event_seq FROM projection_watermarks "
        "WHERE projector_name='continuity.requirements'), 0) ORDER BY e.seq"
    )
    identity = (store._storage_id,)
    if db.execute(pending + " LIMIT 1", identity).fetchone() is None:
        return
    # Recheck after acquiring the writer lock. The watermark and all quotes
    # commit together, including when no user sentence in the range qualifies.
    with store._transaction():
        last = None
        for row in db.execute(pending, identity):
            register_requirements(
                store, row["session_id"], row["turn_id"], row["recorded_at"]
            )
            last = row
        if last is not None:
            db.execute(
                "INSERT INTO projection_watermarks VALUES "
                "('continuity.requirements', 1, ?, ?) "
                "ON CONFLICT(projector_name) DO UPDATE SET "
                "last_event_seq=excluded.last_event_seq, updated_at=excluded.updated_at",
                (last["seq"], last["recorded_at"]),
            )


def current_requirements(db, session_id, storage_id, cutoff):
    from .harness_history import _visible, _reference, redact_public_text

    rows = db.execute(
        "SELECT t.turn_id,t.turn_seq,m.message_id,b.block_id,b.content_hash,m.ordinal AS message_seq, "
        "b.ordinal AS block_seq,e.payload_json, "
        "CASE WHEN e.seq IS NULL THEN b.payload_json END AS unindexed_input "
        + _visible(
            "LEFT JOIN event_log e ON e.event_type='continuity.requirement' "
            "AND e.turn_id=t.turn_id AND e.message_id=m.message_id AND e.block_id=b.block_id ",
            dispatched_inputs=True,
        )
        + "AND m.role='user' AND b.kind='text' AND (e.seq>? OR (e.seq IS NULL "
        "AND t.status IN ('failed','cancelled') AND t.replaces_turn_id IS NULL)) "
        "ORDER BY t.turn_seq,m.ordinal,b.ordinal,e.seq",
        (session_id, 0, cutoff),
    )

    def facts():
        for row in rows:
            if row["payload_json"] is not None:
                yield row, json.loads(row["payload_json"])
                continue
            # Existing dispatched inputs may predate failed-turn indexing.
            # Rebuild their quotes in memory, leaving the original log intact.
            text = redact_public_text(
                json.loads(row["unindexed_input"])["text"]
            )
            for topic, scope, action, quote, offset in _candidates(text):
                yield row, dict(
                    hash=row["content_hash"],
                    topic=topic,
                    scope=scope,
                    action=action,
                    quote=quote,
                    offset=offset,
                )

    active = {}
    for row, fact in facts():
        if fact["hash"] != row["content_hash"]:
            continue
        if fact["action"] == "end":
            active.clear()
            continue
        key = fact["scope"], fact["topic"]
        previous = active.get(key)
        if fact["action"] == "revoke" and previous is None:
            continue
        item = {
            "ref": _reference(cutoff, storage_id, row),
            "role": "user",
            "text": fact["quote"],
            "offset": fact.get("offset", 0),
            "length": len(fact["quote"]),
            "topic": fact["topic"],
            "scope": fact["scope"],
            "status": "revoked" if fact["action"] == "revoke" else "active",
        }
        if previous:
            item["supersedes"] = previous[1]["ref"]
            item["previous_text"] = previous[1]["text"]
            item["previous_offset"] = previous[1]["offset"]
        pos = row["turn_seq"], row["message_seq"], row["block_seq"]
        active[key] = pos, item
    from .harness_history import request_with_upload_before_choice

    for position, item in active.values():
        if item["topic"] == "selected-plan" and item["status"] == "active":
            source = request_with_upload_before_choice(
                db, session_id, storage_id, cutoff, position
            )
            if source:
                item["request_with_upload"] = source
    return list(active.values())
