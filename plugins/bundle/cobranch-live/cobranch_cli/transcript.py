# -*- coding: utf-8 -*-
"""Publish only visible messages belonging to an opted-in work session."""

from http.client import HTTPException
import json
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import parse_qsl, quote, urlsplit


MAX_TEXT_BYTES = 32 * 1024
MAX_BATCH_ITEMS = 50
MAX_BATCH_BYTES = (1 << 20) - 128
SUBMISSION_ROLES = {"user", "assistant", "tool"}
REDACTED = "[redacted]"
CREDENTIAL = re.compile(
    r"\b(?:cb_(?:live|work|agent|claim|device|session)_[\w-]+"
    r"|(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{16,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16})\b",
    re.ASCII | re.IGNORECASE,
)
PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)
AUTHORIZATION = re.compile(
    r"(\b(?:proxy-)?authorization[ \t]*:[ \t]*)[^\r\n]*",
    re.ASCII | re.IGNORECASE,
)
DOUBLE_QUOTED_BODY = r'(?:\\[^\r\n]|[^"\\\r\n])*'
SINGLE_QUOTED_BODY = r"(?:\\[^\r\n]|[^'\\\r\n])*"
DOUBLE_QUOTED_VALUE = 'b?"' + DOUBLE_QUOTED_BODY
SINGLE_QUOTED_VALUE = "b?'" + SINGLE_QUOTED_BODY
QUOTED_VALUE = rf"""(?:{DOUBLE_QUOTED_VALUE}"?|{SINGLE_QUOTED_VALUE}'?)"""
QUOTED_AUTHORIZATION = re.compile(
    r"""((["'])(?:proxy-)?authorization["'][ \t\r\n]*:[ \t\r\n]*)"""
    rf"""(?:{QUOTED_VALUE}"""
    rf"""|\[(?:[ \t\r\n,]|{DOUBLE_QUOTED_VALUE}"|{SINGLE_QUOTED_VALUE}')*\])""",
    re.IGNORECASE,
)
SECRET_FIELD_NAMES = (
    r"API[_-]?KEY|SECRET[_-]?ACCESS[_-]?KEY|ACCESS[_-]?KEY[_-]?(?:ID|SECRET)"
    r"|ACCOUNT[_-]?KEY|SHARED[_-]?ACCESS[_-]?SIGNATURE"
    r"|(?:ACCESS|AUTH|REFRESH|SESSION|SECURITY)[_-]?TOKEN|TOKEN"
    r"|CLIENT[_-]?SECRET|SECRET|PASSWORD|PASS[_-]?PHRASE"
)
SECRET_FIELD_PREFIX = (
    r"(\b(?:[a-z0-9_]+[_-])?(?:(?:AWS|AZURE|ALIBABA[_-]?CLOUD|ALICLOUD|ALIYUN)[_-]?)?"
    rf"""(?:{SECRET_FIELD_NAMES})\b["']?\s*[:=]\s*)"""
)
QUOTED_SECRET_FIELD = re.compile(
    SECRET_FIELD_PREFIX + QUOTED_VALUE,
    re.ASCII | re.IGNORECASE,
)
LEGACY_SECRET_FIELD = re.compile(
    SECRET_FIELD_PREFIX + r"\[redacted\]",
    re.ASCII | re.IGNORECASE,
)
QUOTED_ENDS = (
    re.compile(DOUBLE_QUOTED_BODY + '"'),
    re.compile(SINGLE_QUOTED_BODY + "'"),
)
FIELD_BOUNDARY = re.compile(
    r"""[ \t]*(?:,?[ \t]*\r?$|[}\]](?:[\s,}\].;]|$)|;[ \t]*(?:[a-zA-Z0-9_.-]+[ \t]*=|["']|\r?$)|,[ \t]*"""
    rf"""(?:{DOUBLE_QUOTED_VALUE}"|{SINGLE_QUOTED_VALUE}')[ \t]*:)""",
    re.MULTILINE,
)
PRIVATE_BLOCK = re.compile(
    r"\[cobranch-private\].*?(?:\[/cobranch-private\]|\Z)",
    re.DOTALL | re.IGNORECASE,
)
LINK_OR_UNQUOTED_SECRET = re.compile(
    r"""(?:\b[a-z][a-z0-9+.-]*://|//|\bwww\.)[^\s<>"'`，。；！？、（）]+|(?a:"""
    + SECRET_FIELD_PREFIX
    + r"""(?:\[(?:redacted|私密链接已隐藏|私密内容已隐藏|共知凭据已隐藏)\]|[^\s,;`'"}\]，。；！？]+))""",
    re.IGNORECASE,
)
PAIRING_PATH = re.compile(
    r"""/connect/[a-z0-9_-]+(?:[?#][^\s<>"'`，。；！？、（）)\]]*)?""",
    re.IGNORECASE,
)
PROJECT_PATH = re.compile(r"/projects/[a-f0-9]{32}/?")
EMAIL = re.compile(
    r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}",
    re.IGNORECASE | re.ASCII,
)
PHONE = re.compile(
    r"(?:(?:\+?86[ -]?)?\b1[3-9][0-9]{9}\b|\+[1-9][0-9]{0,2}[ -](?:[0-9][ -]?){6,13}[0-9]\b)",
    re.ASCII,
)
PRIVATE_LINK = "[私密链接已隐藏]"
TRUNCATED = "\n[其余内容过长，已省略]"


def public_query(name, value):
    return (
        (
            name == "view"
            and value
            in {
                "overview",
                "main",
                "discussion",
                "repository",
                "tasks",
                "live",
            }
        )
        or (name == "repoTab" and value in {"files", "commits", "pulls"})
        or (name == "pull" and re.fullmatch(r"[0-9]{1,10}", value))
    )


def redact_link_or_field(match, site):
    if match[1] is not None:
        return match[1] + REDACTED
    raw = match[0].rstrip(".,;!?)]}*")
    suffix = match[0][len(raw) :]
    try:
        url = urlsplit(raw)
        if (
            site
            and url.scheme in {"https", "http"}
            and url.netloc.lower() == site
            and (PROJECT_PATH.fullmatch(url.path) or url.path == "/skill.md")
            and all(
                public_query(*pair)
                for pair in parse_qsl(
                    url.query,
                    keep_blank_values=True,
                    strict_parsing=True,
                )
            )
        ):
            return raw.split("#", 1)[0] + suffix
    except ValueError:
        pass
    return PRIVATE_LINK + suffix


def redact_legacy_tails(text):
    # Older clients removed the opening quote but left the tail after an escaped quote.
    if REDACTED not in text:
        return text
    parts = []
    copied = 0
    for field in LEGACY_SECRET_FIELD.finditer(text):
        if field.start() < copied or FIELD_BOUNDARY.match(text, field.end()):
            continue
        end = field.end()
        for pattern in QUOTED_ENDS:
            quote = pattern.match(text, field.end())
            if (
                quote
                and quote.end() > field.end() + 1
                and FIELD_BOUNDARY.match(text, quote.end())
            ):
                end = max(end, quote.end())
        if end > field.end():
            parts.append(text[copied : field.end()])
            copied = end
    parts.append(text[copied:])
    return "".join(parts)


def redact(text, secrets=(), *, site=""):
    host = urlsplit(site).netloc.lower() if site else ""
    text = PRIVATE_BLOCK.sub("[私密内容已隐藏]", text)
    text = PRIVATE_KEY.sub(REDACTED, text)
    text = QUOTED_AUTHORIZATION.sub(r"\g<1>\g<2>" + REDACTED + r"\g<2>", text)
    text = AUTHORIZATION.sub(r"\g<1>" + REDACTED, text)
    text = redact_legacy_tails(text)
    # Quoted values come first to protect escapes. For bare values and links,
    # whichever starts first wins, including when a base64 value contains //.
    text = QUOTED_SECRET_FIELD.sub(r"\g<1>" + REDACTED, text)
    text = LINK_OR_UNQUOTED_SECRET.sub(
        lambda match: redact_link_or_field(match, host),
        text,
    )
    text = PAIRING_PATH.sub(PRIVATE_LINK, text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    text = CREDENTIAL.sub(REDACTED, text)
    text = EMAIL.sub("[邮箱已隐藏]", text)
    return PHONE.sub("[手机号已隐藏]", text)


def public_message(role, text, secrets=(), *, site=""):
    if role == "tool":
        return "[工具输出已隐藏]"
    text = redact(text.replace("\x00", ""), secrets, site=site)
    data = text.encode("utf-8")
    if len(data) > MAX_TEXT_BYTES:
        return (
            data[: MAX_TEXT_BYTES - len(TRUNCATED.encode("utf-8"))].decode(
                "utf-8",
                errors="ignore",
            )
            + TRUNCATED
        )
    return text


def endpoint(sessions_path, session):
    return f"{sessions_path}/{quote(session, safe='')}/transcript"


def retry_idempotent(operation):
    try:
        return operation()
    except HTTPError as error:
        if error.code not in {408, 429, 500, 502, 503, 504}:
            raise
        error.close()
    except (OSError, HTTPException, json.JSONDecodeError):
        pass
    return operation()


def send(client, path, handoff_code, items):
    body = {"handoff_code": handoff_code, "items": items}
    result = retry_idempotent(
        lambda: client.request("POST", path, body, timeout=12),
    )
    after = result.get("next_after") if isinstance(result, dict) else None
    if type(after) is not int or after < items[-1]["sequence"]:
        raise ValueError(
            "CoBranch did not confirm receipt of the conversation items.",
        )
    return {"next_after": after}


def read_items(filename, secrets, site=""):
    value = json.loads(Path(filename).read_text(encoding="utf-8"))
    items = value.get("items") if isinstance(value, dict) else None
    if not isinstance(items, list) or not items:
        raise ValueError(
            "Provide JSON with a nonempty 'items' list of visible conversation messages.",
        )
    previous = None
    for item in items:
        if not isinstance(item, dict) or set(item) != {
            "sequence",
            "role",
            "text",
        }:
            raise ValueError(
                "Each conversation item must contain only sequence, role, and text.",
            )
        sequence, role, text = item["sequence"], item["role"], item["text"]
        if (
            type(sequence) is not int
            or sequence < 1
            or (previous is not None and sequence != previous + 1)
        ):
            raise ValueError(
                "Conversation sequence numbers must be positive and consecutive.",
            )
        if not isinstance(role, str) or role not in SUBMISSION_ROLES:
            raise ValueError(
                "Conversation role must be user, assistant, or tool.",
            )
        if not isinstance(text, str) or not text or "\x00" in text:
            raise ValueError(
                "Conversation text must be a nonempty string without null characters.",
            )
        item["text"] = public_message(role, text, secrets, site=site)
        previous = sequence
    return items


def batches(items):
    batch = []
    size = 0
    for item in items:
        item_bytes = len(json.dumps(item)) + 2
        if (
            len(batch) == MAX_BATCH_ITEMS
            or size + item_bytes > MAX_BATCH_BYTES
        ):
            yield batch
            batch, size = [], 0
        batch.append(item)
        size += item_bytes
    yield batch


def publish(client, path, handoff_code, filename):
    items = read_items(
        filename,
        (client.config.get("token"), handoff_code),
        client.config.get("url", ""),
    )
    client.request("GET", path, timeout=12)
    for batch in batches(items):
        result = send(client, path, handoff_code, batch)
    return result
