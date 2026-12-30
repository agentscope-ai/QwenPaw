# -*- coding: utf-8 -*-
"""Redact tool arguments and results before sharing history with a Harness.

Apply the summary rules to the whole input first. Walk the original and
redacted JSON together so even nested documents use the original field
names to identify secrets. Only the redacted values may be shared.

Hide the affected text in full if the rules erased a field or broke its
quoting, or if the document is too deeply nested. A quoted sensitive key
in a log, truncated document or code sample also hides that text, even
when the code only mentions a key such as ``"Authorization":``.

Free text, including user and assistant messages, gets only the summary
rules. They can miss bare DB_PASSWORD= or AWS_SECRET_ACCESS_KEY= assignments,
single-quoted Python dicts, JSON pasted into messages and credentials split
across fields such as ``{"name":"password","value":"…"}``.
"""

import json
import re

from ...agents.context.scroll.continuation_summary import redact_secrets

_HIDDEN = "[secret redacted]"

# Ignore case and separators, including within a word. Only whole normalized
# names can be exceptions, so SPLUNK_TOKEN cannot match UNK_TOKEN.
_SEPARATORS = re.compile(r"[\W_]+")
_SECRET_NAME = re.compile(
    r"pass(?:word|wd|phrase|code)|secret(?!ar[iy])|credential"
    r"|(?:api|access|auth|private|signing|encryption|master|ssh)key"
    r"|(?:api|access|auth|refresh|bearer)tokens$"
    r"|token(?:value)?$"
    r"|(?:authorization|cookies?|jwt|pwd|(?:basic|proxy)auth)$"
    r"|(?:db|user|smtp|mysql|ssh)pass$",
)
# Whole names that end in "token" and are no secrets: the special tokens of a
# tokenizer, and where the next page of a list starts.
_PLAIN_NAMES = frozenset(
    word + "token"
    for word in (
        *("bos", "eos", "unk", "sep", "pad", "cls", "mask", "stop"),
        *("next", "page", "nextpage", "prevpage", "previouspage"),
        *("startpage", "newstartpage"),
    )
)


def _base(name):
    normalized = _SEPARATORS.sub("", name.casefold())
    # Remove a trailing version (token2, tokenV2) in a single backwards pass.
    base = normalized.rstrip("0123456789")
    return base if base == normalized else base.removesuffix("v")


def _names_secret(name):
    # In a path such as tokenizer.pad_token, the last part can be plain.
    last = name.rpartition(".")[2]
    if last in ("PWD", "OLDPWD"):
        # The working directories of a shell.
        return False
    base = _base(name)
    if base in _PLAIN_NAMES or _base(last) in _PLAIN_NAMES:
        return False
    return bool(_SECRET_NAME.search(base))


# A name in double quotes, which a string around it can have escaped. The name
# then ends with the backslashes of its last quote.
_QUOTED_NAME = re.compile(r'"([\w.\\/-]+)"\s*:')


class _NumberLiteral(str):
    """Preserve the JSON spelling of numbers without rounding or overflow."""


def without_secrets(value):
    """Return the arguments or the output of a tool as it may leave the chat.

    What is not text becomes compact JSON. An empty value, a number and a
    boolean stay what they are, and so does a text with nothing to hide.
    """
    if not value or isinstance(value, (int, float)):
        return value
    if not isinstance(value, str):
        try:
            value = _dump(value)
        except RecursionError:
            return _HIDDEN
    return _redact_text(value, value)


def _redact_text(written, seen):
    """Compare the original text with what survived redaction of its parent."""
    safe = redact_secrets(seen)
    try:
        original = _parse(written)
    except RecursionError:
        return _HIDDEN
    except ValueError:
        # Some serializers write a quote in a string as \u0022.
        names = _QUOTED_NAME.findall(written.replace("\\u0022", '"'))
        secret = any(_names_secret(name.rstrip("\\")) for name in names)
        return _HIDDEN if secret else safe
    try:
        redacted = original if safe == written else _parse(safe)
        shown = _redact_node(original, redacted)
        if safe == written and shown == original:
            # Keep the spelling of numbers and the space between the fields.
            return written
        return _write(shown)
    except (ValueError, RecursionError):
        return _HIDDEN


def _redact_node(original, safe):
    """Redact a part of a document, given as written and as redacted so far.

    Raise ``ValueError`` if the two differ in structure. A value could then
    stand under the name of another.
    """
    if type(original) is not type(safe):
        raise ValueError("The redaction changed a value into another type.")
    if isinstance(original, _NumberLiteral):
        return safe
    if isinstance(original, str):
        return _redact_text(original, safe)
    if isinstance(original, list):
        pairs = zip(original, safe, strict=True)
        return [_redact_node(*pair) for pair in pairs]
    if isinstance(original, tuple):
        pairs = zip(original, safe, strict=True)
        return tuple(_redact_field(*pair) for pair in pairs)
    return safe


def _redact_field(original, safe):
    (name, value), (seen_name, seen) = original, safe
    shown_name = redact_secrets(name)
    if seen_name not in (name, shown_name):
        raise ValueError("The redaction moved a value to another name.")
    # That no secret is set, or only whether one is, stays visible.
    unset = value is None or value == "" or isinstance(value, bool)
    if _names_secret(name) and not unset:
        return shown_name, _HIDDEN
    return shown_name, _redact_node(value, seen)


def _parse(text):
    """Read JSON with each object as a tuple of its (name, value) pairs.

    A name can be there twice, or read like another once it is redacted.
    """
    return json.loads(
        text,
        object_pairs_hook=tuple,
        parse_int=_NumberLiteral,
        parse_float=_NumberLiteral,
    )


def _write(node):
    """Write what ``_parse`` reads."""
    if isinstance(node, _NumberLiteral):
        return node
    if isinstance(node, tuple):
        fields = (f"{_dump(name)}:{_write(value)}" for name, value in node)
        return "{" + ",".join(fields) + "}"
    if isinstance(node, list):
        return "[" + ",".join(map(_write, node)) + "]"
    return _dump(node)


def _dump(value):
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    # Half of a surrogate pair has no UTF-8. It stays the escape it was.
    return text.encode("utf-8", "backslashreplace").decode("utf-8")
