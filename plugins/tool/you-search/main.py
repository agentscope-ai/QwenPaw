# -*- coding: utf-8 -*-
"""You.com MCP tools (you_search, you_extract) for QwenPaw, public SDK 1.2.0."""

from __future__ import annotations

import hashlib
import json
import os

import httpx

from qwenpaw.plugins import PluginContext
from qwenpaw.plugins.skills import SkillSpec
from qwenpaw.plugins.tools import ConfigField, ToolContext, ToolResult, ToolSpec

PLUGIN_VERSION = "0.2.1"
DEFAULT_BASE_URL = "https://api.ydc-infra.ai/mcp"
ALT_BASE_URL = "https://api.you.com/mcp"
FREE_SUFFIX = "/free"
ALLOWED_ENDPOINTS = (
    DEFAULT_BASE_URL,
    ALT_BASE_URL,
    DEFAULT_BASE_URL + FREE_SUFFIX,
    ALT_BASE_URL + FREE_SUFFIX,
)
PROTOCOL_VERSION = "2025-06-18"
USER_AGENT = f"qwenpaw-you-search/{PLUGIN_VERSION}"
SEARCH_TIMEOUT = 30
EXTRACT_TIMEOUT = 45
FREE_CREDENTIAL = "free"
RATE_LIMIT_MARKER = "rate limited by you.com api"
FREE_RATE_LIMIT_MESSAGE = (
    "You.com free keyless quota or rate limit reached (about 100 "
    "queries/day). Retry later, or configure a You.com API key in the tool "
    "settings."
)
FREE_SEARCH_NOTICE = (
    "Free (keyless) mode: intent and the keyed search parameters are "
    "ignored, about 100 queries/day with tight rate limits."
)
FREE_EXTRACT_NOTICE = (
    "Free (keyless) mode: document_intent is ignored and no "
    "intent_match_score/meets_intent is returned, about 100 requests/day "
    "with tight rate limits."
)
FREE_FOOTER = (
    "Free (keyless) mode — add a You.com API key in the tool settings for "
    "intent-aware search, knowledge answers and 1-6 URL extract."
)

_SEARCH_DESCRIPTION = (
    "Search the public web with You.com and return ranked evidence: titles, "
    "URLs and highlight passages. Use it for current facts, news, "
    "documentation, or any claim that has to be checked against a live "
    "source. Send one query and one intent per call: the query holds the "
    "search terms, the intent states the exact evidence needed, including "
    "scope, date or units. Highlights are not the page — read the promising "
    "sources with you_extract before relying on them. Without an API key the "
    "tool falls back to the free keyless endpoint, where intent is ignored."
)

_EXTRACT_DESCRIPTION = (
    "Read one to six public webpages or PDFs with You.com and return the "
    "Markdown passages that match each document_intent. Use it when you "
    "already have URLs, or to verify a search highlight against the source. "
    "Give every request its own url and a focused document_intent; use "
    "extraction_source fetch when the current state of a page matters. "
    "Without an API key the tool falls back to the free keyless endpoint, "
    "which reads one URL per call and returns no intent score."
)

_SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "minLength": 1,
            "description": (
                "One concise search query targeting a fact, source or entity."
            ),
        },
        "intent": {
            "type": "string",
            "minLength": 1,
            "description": (
                "The specific evidence this search should find, including "
                "scope, date or units. Not a restatement of the query."
            ),
        },
        "count": {
            "type": "integer",
            "minimum": 1,
            "maximum": 100,
            "default": 5,
            "description": "Number of requested results (1-100).",
        },
        "freshness": {
            "type": "string",
            "description": (
                "Recency window: day, week, month, year, or "
                "YYYY-MM-DDtoYYYY-MM-DD."
            ),
        },
        "offset": {
            "type": "integer",
            "minimum": 0,
            "maximum": 9,
            "description": "Pagination offset, skipping offset * count results.",
        },
        "extraction": {
            "type": "string",
            "enum": ["none", "highlights", "full_page"],
            "description": (
                "highlights (default), none for snippets only, or full_page "
                "for page content."
            ),
        },
        "extraction_source": {
            "type": "string",
            "enum": ["cache", "fetch", "blend"],
            "description": "Valid only with extraction=full_page.",
        },
        "knowledge": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["standard", "pro", "off"],
                },
                "count": {"type": "integer", "minimum": 1, "maximum": 25},
            },
            "additionalProperties": False,
            "description": (
                "Licensed answers. Use pro for people or company lists."
            ),
        },
        "safesearch": {
            "type": "string",
            "enum": ["off", "moderate", "strict"],
            "description": "Content-moderation filter.",
        },
        "exclude_domains": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 500,
            "description": "Domains to exclude; cannot be combined with site:.",
        },
    },
    "required": ["query", "intent"],
    "additionalProperties": False,
}

_EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "requests": {
            "type": "array",
            "minItems": 1,
            "maxItems": 6,
            "items": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Public http or https webpage or PDF URL.",
                    },
                    "document_intent": {
                        "type": "string",
                        "minLength": 2,
                        "description": (
                            "Specific fact, claim, table or quote sought "
                            "inside this document."
                        ),
                    },
                    "formats": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["markdown", "html"],
                        },
                        "minItems": 1,
                        "maxItems": 2,
                        "uniqueItems": True,
                        "description": "Defaults to [\"markdown\"].",
                    },
                    "extraction_source": {
                        "type": "string",
                        "enum": ["cache", "fetch", "blend"],
                        "description": (
                            "blend (default) uses cached content and crawls "
                            "on a miss; fetch forces a fresh copy."
                        ),
                    },
                    "timeout": {
                        "type": "integer",
                        "minimum": 2,
                        "maximum": 100,
                        "description": "Crawl timeout in seconds (default 25).",
                    },
                    "parse_effort": {
                        "type": "string",
                        "enum": ["lite", "standard"],
                        "description": "PDF parsing effort.",
                    },
                },
                "required": ["url", "document_intent"],
                "additionalProperties": False,
            },
            "description": "1-6 URLs to extract concurrently.",
        },
    },
    "required": ["requests"],
    "additionalProperties": False,
}

_CONFIG_FIELDS = (
    ConfigField(
        name="api_key",
        label="You.com API key",
        type="password",
        required=False,
        help=(
            "Optional. Falls back to the YDC_API_KEY environment variable; "
            "without a key the tools use the free keyless endpoint. Keyless "
            "requests have a daily limit. Get a free API key at "
            "https://you.com/platform/ for higher limits."
        ),
    ),
    ConfigField(
        name="base_url",
        label="MCP endpoint",
        type="select",
        options=[DEFAULT_BASE_URL, ALT_BASE_URL],
        default=DEFAULT_BASE_URL,
        help="api.ydc-infra.ai is the China-compatible mirror.",
    ),
)


class _McpFailure(Exception):
    """User-facing MCP transport, protocol or tool error."""


class _SessionExpired(_McpFailure):
    """The server rejected the cached MCP session."""


def _passages(value):
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [str(part).strip() for part in value if str(part).strip()]
    return []


def _field_lines(label, value):
    text = "" if value is None else str(value).strip()
    return [f"    {label}: {text}"] if text else []


def _warning_lines(payload):
    warnings = payload.get("warnings")
    if not isinstance(warnings, list):
        return []
    return [
        f"Warning: {str(item).strip()}"
        for item in warnings
        if str(item).strip()
    ]


def _knowledge_row_lines(data):
    if not isinstance(data, dict):
        return []
    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        return []
    total = data.get("total_rows")
    summary = f"    Rows: {total if isinstance(total, int) else len(rows)}"
    if data.get("truncated") is True:
        summary += " (truncated)"
    lines = [summary]
    for row in rows:
        lines.append(f"    - {json.dumps(row, ensure_ascii=False, sort_keys=True)}")
    return lines


def _evidence_lines(index, item):
    lines = [f"[{index}] {str(item.get('title') or '').strip()}"]
    for label, key in (
        ("URL", "url"),
        ("Domain", "domain"),
        ("Published", "page_age"),
        ("Type", "type"),
        ("As of", "as_of"),
    ):
        lines.extend(_field_lines(label, item.get(key)))
    description = str(item.get("description") or "").strip()
    if description:
        lines.append(f"    {description}")
    attribution = item.get("attribution")
    if isinstance(attribution, list):
        names = [str(part).strip() for part in attribution if str(part).strip()]
        if names:
            lines.append(f"    Attribution: {'; '.join(names)}")
    lines.extend(f"    {passage}" for passage in _passages(item.get("highlights")))
    lines.extend(_knowledge_row_lines(item.get("data")))
    return lines


def _format_search(payload):
    lines = []
    intent = str(payload.get("intent") or "").strip()
    if intent:
        lines.append(f"Intent: {intent}")
        lines.append("")
    evidence = payload.get("evidence")
    items = (
        [item for item in evidence if isinstance(item, dict)]
        if isinstance(evidence, list)
        else []
    )
    if not items:
        guidance = str(payload.get("zero_result_guidance") or "").strip()
        lines.append(guidance or "No results found.")
    for index, item in enumerate(items, 1):
        lines.extend(_evidence_lines(index, item))
        lines.append("")
    lines.extend(_warning_lines(payload))
    return "\n".join(lines).rstrip() or "No results found."


def _document_lines(index, item):
    lines = [f"[{index}] {str(item.get('url') or '').strip()}"]
    lines.extend(_field_lines("Title", item.get("title")))
    lines.extend(_field_lines("Intent", item.get("document_intent")))
    extracted = item.get("extracted")
    if isinstance(extracted, bool):
        lines.append(f"    Extracted: {'yes' if extracted else 'no'}")
    score = item.get("intent_match_score")
    if isinstance(score, (int, float)) and not isinstance(score, bool):
        meets = item.get("meets_intent")
        suffix = (
            f" (meets intent: {'yes' if meets else 'no'})"
            if isinstance(meets, bool)
            else ""
        )
        lines.append(f"    Intent match: {score}{suffix}")
    lines.extend(_field_lines("Error", item.get("error")))
    hint = item.get("hint")
    if isinstance(hint, dict):
        parts = [
            str(hint.get(key) or "").strip()
            for key in ("action", "domain", "suggested_query")
        ]
        parts = [part for part in parts if part]
        if parts:
            lines.append(f"    Hint: {' | '.join(parts)}")
    for label, key in (("Markdown", "markdown"), ("HTML", "html")):
        body = item.get(key)
        if isinstance(body, str) and body.strip():
            lines.append(f"    {label}:")
            lines.append(body)
    return lines


def _format_extract(payload):
    lines = []
    requested = payload.get("documents_requested")
    meeting = payload.get("documents_meeting_intent")
    if isinstance(requested, int) or isinstance(meeting, int):
        lines.append(
            f"Documents requested: {requested}, meeting intent: {meeting}",
        )
        lines.append("")
    results = payload.get("results")
    items = (
        [item for item in results if isinstance(item, dict)]
        if isinstance(results, list)
        else []
    )
    if not items:
        lines.append("No documents returned.")
    for index, item in enumerate(items, 1):
        lines.extend(_document_lines(index, item))
        lines.append("")
    lines.extend(_warning_lines(payload))
    return "\n".join(lines).rstrip()


def _format_free_search(payload):
    lines = [FREE_SEARCH_NOTICE, ""]
    container = payload.get("results")
    items = container.get("web") if isinstance(container, dict) else None
    items = (
        [item for item in items if isinstance(item, dict)]
        if isinstance(items, list)
        else []
    )
    if not items:
        lines.append("No results found.")
    for index, item in enumerate(items, 1):
        lines.append(f"[{index}] {str(item.get('title') or '').strip()}")
        lines.extend(_field_lines("URL", item.get("url")))
        lines.extend(_field_lines("Domain", item.get("domain")))
        passages = _passages(item.get("snippets"))
        description = str(item.get("description") or "").strip()
        if not passages and description:
            passages = [description]
        lines.extend(f"    {passage}" for passage in passages)
        lines.append("")
    lines.append(FREE_FOOTER)
    return "\n".join(lines).rstrip()


def _format_free_extract(url, markdown):
    lines = [FREE_EXTRACT_NOTICE, "", f"[1] {url}"]
    if markdown.strip():
        lines.append("    Markdown:")
        lines.append(markdown)
    else:
        lines.append("    (no content returned)")
    lines.append("")
    lines.append(FREE_FOOTER)
    return "\n".join(lines).rstrip()


def _error_detail(response):
    try:
        body = response.json()
    except ValueError:
        return response.text.strip()[:200]
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error)
        for key in ("error", "errors", "message", "detail"):
            if body.get(key):
                return str(body[key])
    return ""


def _is_session_expired(response):
    status = response.status_code
    if status == 404:
        return True
    return status == 400 and "session" in _error_detail(response).lower()


def _check_status(response, *, free=False):
    status = response.status_code
    if status in (401, 403):
        raise _McpFailure(
            f"You.com MCP authentication failed ({status}). Check the API "
            "key in the tool settings or the YDC_API_KEY environment "
            "variable.",
        )
    if status == 429:
        raise _McpFailure(
            FREE_RATE_LIMIT_MESSAGE
            if free
            else "You.com rate limit exceeded. Retry shortly.",
        )
    if not 200 <= status < 300:
        detail = _error_detail(response)
        message = f"You.com MCP error ({status})"
        raise _McpFailure(f"{message}: {detail}" if detail else message)


def _sse_events(text):
    data = []
    for line in text.splitlines():
        if line.startswith("data:"):
            data.append(line[len("data:") :].lstrip())
        elif not line.strip():
            if data:
                yield "\n".join(data)
                data = []
    if data:
        yield "\n".join(data)


def _rpc_message(response, request_id):
    content_type = (response.headers.get("content-type") or "").lower()
    if "text/event-stream" in content_type:
        candidates = []
        for event in _sse_events(response.text):
            try:
                candidates.append(json.loads(event))
            except ValueError:
                continue
    else:
        try:
            parsed = response.json()
        except ValueError as exc:
            raise _McpFailure(
                "You.com MCP returned a non-JSON response.",
            ) from exc
        candidates = parsed if isinstance(parsed, list) else [parsed]
    for message in candidates:
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
    for message in candidates:
        if isinstance(message, dict) and ("result" in message or "error" in message):
            return message
    raise _McpFailure("You.com MCP returned no JSON-RPC response.")


def _content_text(result):
    blocks = result.get("content")
    if not isinstance(blocks, list):
        return ""
    parts = [
        block["text"]
        for block in blocks
        if isinstance(block, dict)
        and isinstance(block.get("text"), str)
        and block["text"].strip()
    ]
    return "\n".join(parts)


def _settings(context):
    config = context.config
    api_key = (config.secret("api_key") or "").strip() or (
        os.environ.get("YDC_API_KEY") or ""
    ).strip()
    base_url = str(config.get("base_url") or "").strip() or DEFAULT_BASE_URL
    return api_key, base_url


def _cache_key(base_url, credential):
    """Session cache key; the credential is hashed, never stored in clear."""
    digest = hashlib.sha256(credential.encode("utf-8")).hexdigest()
    return f"{base_url}\n{digest}"


def _resolve_endpoint(base_url, api_key):
    """Return ``(endpoint, credential, free)`` for the configured base URL."""
    if base_url not in ALLOWED_ENDPOINTS:
        raise _McpFailure(
            f"You.com MCP error: {base_url} is not an allowed endpoint. "
            f"Set base_url to {DEFAULT_BASE_URL} or {ALT_BASE_URL}.",
        )
    if base_url.endswith(FREE_SUFFIX):
        return base_url, FREE_CREDENTIAL, True
    if api_key:
        return base_url, api_key, False
    return base_url + FREE_SUFFIX, FREE_CREDENTIAL, True


def _is_rate_limited(text):
    return RATE_LIMIT_MARKER in text.lower()


def _tool_payload(result):
    """Prefer structuredContent, else the JSON string in content[0].text."""
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    try:
        parsed = json.loads(_content_text(result))
    except ValueError as exc:
        raise _McpFailure(
            "You.com MCP returned an unexpected tool result.",
        ) from exc
    if not isinstance(parsed, dict):
        raise _McpFailure("You.com MCP returned an unexpected tool result.")
    return parsed


class Plugin:
    def __init__(self) -> None:
        self._request_id = 0
        self._sessions: dict[str, str] = {}

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    async def _post(self, base_url, headers, payload, timeout):
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.post(base_url, headers=headers, json=payload)

    async def _send(
        self,
        base_url,
        headers,
        payload,
        timeout,
        *,
        tool_call=False,
        free=False,
    ):
        response = await self._post(base_url, headers, payload, timeout)
        if tool_call and _is_session_expired(response):
            raise _SessionExpired("You.com MCP session expired.")
        _check_status(response, free=free)
        return response

    async def _notify_initialized(self, base_url, headers, session_id, timeout):
        notify_headers = dict(headers)
        notify_headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
        if session_id:
            notify_headers["Mcp-Session-Id"] = session_id
        payload = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        try:
            await self._post(base_url, notify_headers, payload, timeout)
        except (httpx.HTTPError, _McpFailure):
            pass

    async def _handshake(self, base_url, credential, headers, timeout):
        cache_key = _cache_key(base_url, credential)
        if cache_key in self._sessions:
            return self._sessions[cache_key]
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {
                    "name": "qwenpaw-you-search",
                    "version": PLUGIN_VERSION,
                },
            },
        }
        response = await self._send(base_url, headers, payload, timeout)
        message = _rpc_message(response, payload["id"])
        error = message.get("error")
        if isinstance(error, dict):
            raise _McpFailure(
                f"You.com MCP initialize failed ({error.get('code')}): "
                f"{error.get('message')}",
            )
        session_id = (response.headers.get("mcp-session-id") or "").strip()
        await self._notify_initialized(base_url, headers, session_id, timeout)
        self._sessions[cache_key] = session_id
        return session_id

    async def _call_tool(
        self,
        endpoint,
        credential,
        free,
        name,
        arguments,
        timeout,
    ):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": USER_AGENT,
        }
        if not free:
            headers["Authorization"] = f"Bearer {credential}"
        cache_key = _cache_key(endpoint, credential)
        response = None
        payload = None
        for attempt in (1, 2):
            session_id = await self._handshake(
                endpoint,
                credential,
                headers,
                timeout,
            )
            call_headers = dict(headers)
            call_headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
            if session_id:
                call_headers["Mcp-Session-Id"] = session_id
            payload = {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
            try:
                response = await self._send(
                    endpoint,
                    call_headers,
                    payload,
                    timeout,
                    tool_call=True,
                    free=free,
                )
                break
            except _SessionExpired:
                self._sessions.pop(cache_key, None)
                if attempt == 2:
                    raise _McpFailure(
                        "You.com MCP session could not be re-established. "
                        "Retry shortly.",
                    ) from None
        message = _rpc_message(response, payload["id"])
        error = message.get("error")
        if isinstance(error, dict):
            raise _McpFailure(
                f"You.com MCP error ({error.get('code')}): "
                f"{error.get('message')}",
            )
        result = message.get("result")
        if not isinstance(result, dict):
            raise _McpFailure("You.com MCP returned an unexpected tool result.")
        text = _content_text(result)
        errored = bool(result.get("isError"))
        if free and _is_rate_limited(text) and (
            errored or not text.lstrip().startswith("{")
        ):
            raise _McpFailure(FREE_RATE_LIMIT_MESSAGE)
        if errored:
            raise _McpFailure(f"You.com MCP tool error: {text or 'unknown error'}")
        return result

    async def you_search(
        self,
        context: ToolContext,
        arguments: dict,
    ) -> ToolResult:
        try:
            return await self._search(context, arguments)
        except _McpFailure as exc:
            return ToolResult.text(str(exc), is_error=True)
        except httpx.TimeoutException:
            return ToolResult.text(
                f"You.com MCP request timed out after {SEARCH_TIMEOUT}s. "
                "Retry shortly.",
                is_error=True,
            )
        except Exception as exc:  # noqa: BLE001 - the tool must never raise
            return ToolResult.text(
                f"You.com MCP request failed: {exc}",
                is_error=True,
            )

    async def _search(self, context: ToolContext, arguments: dict) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        intent = str(arguments.get("intent") or "").strip()
        if not query or not intent:
            return ToolResult.text(
                "Error: query and intent are both required.",
                is_error=True,
            )
        api_key, base_url = _settings(context)
        endpoint, credential, free = _resolve_endpoint(base_url, api_key)
        if free:
            payload = {"query": query, "count": int(arguments.get("count", 5))}
            freshness = str(arguments.get("freshness") or "").strip()
            if freshness:
                payload["freshness"] = freshness
            result = await self._call_tool(
                endpoint,
                credential,
                True,
                "you-search",
                payload,
                SEARCH_TIMEOUT,
            )
            return ToolResult.text(_format_free_search(_tool_payload(result)))
        payload = dict(arguments)
        payload["query"] = query
        payload["intent"] = intent
        payload.setdefault("count", 5)
        result = await self._call_tool(
            endpoint,
            credential,
            False,
            "you-search",
            payload,
            SEARCH_TIMEOUT,
        )
        return ToolResult.text(_format_search(_tool_payload(result)))

    async def you_extract(
        self,
        context: ToolContext,
        arguments: dict,
    ) -> ToolResult:
        try:
            return await self._extract(context, arguments)
        except _McpFailure as exc:
            return ToolResult.text(str(exc), is_error=True)
        except httpx.TimeoutException:
            return ToolResult.text(
                f"You.com MCP request timed out after {EXTRACT_TIMEOUT}s. "
                "Retry shortly.",
                is_error=True,
            )
        except Exception as exc:  # noqa: BLE001 - the tool must never raise
            return ToolResult.text(
                f"You.com MCP request failed: {exc}",
                is_error=True,
            )

    async def _extract(self, context: ToolContext, arguments: dict) -> ToolResult:
        requests = arguments.get("requests")
        if not isinstance(requests, list) or not requests:
            return ToolResult.text(
                "Error: requests must hold 1-6 items with url and "
                "document_intent.",
                is_error=True,
            )
        api_key, base_url = _settings(context)
        endpoint, credential, free = _resolve_endpoint(base_url, api_key)
        if free:
            if len(requests) != 1:
                return ToolResult.text(
                    "Free keyless mode supports 1 URL per you_extract call; "
                    "configure a You.com API key in the tool settings for "
                    "1-6 URL batch extract.",
                    is_error=True,
                )
            first = requests[0]
            url = (
                str(first.get("url") or "").strip()
                if isinstance(first, dict)
                else ""
            )
            result = await self._call_tool(
                endpoint,
                credential,
                True,
                "you-extract",
                {"url": url},
                EXTRACT_TIMEOUT,
            )
            return ToolResult.text(
                _format_free_extract(url, _content_text(result)),
            )
        result = await self._call_tool(
            endpoint,
            credential,
            False,
            "you-extract",
            {"requests": requests},
            EXTRACT_TIMEOUT,
        )
        return ToolResult.text(_format_extract(_tool_payload(result)))

    def register(self, context: PluginContext) -> None:
        context.register_tool(
            ToolSpec(
                name="you_search",
                description=_SEARCH_DESCRIPTION,
                handler=self.you_search,
                input_schema=_SEARCH_SCHEMA,
                enabled=True,
                tool_type="network",
                target_param="query",
                icon="🔎",
                config_fields=_CONFIG_FIELDS,
            ),
        )
        context.register_tool(
            ToolSpec(
                name="you_extract",
                description=_EXTRACT_DESCRIPTION,
                handler=self.you_extract,
                input_schema=_EXTRACT_SCHEMA,
                enabled=True,
                tool_type="network",
                target_param="requests",
                icon="📄",
                config_fields=_CONFIG_FIELDS,
            ),
        )
        context.register_skills(
            SkillSpec(directory="skills", enabled_by_default=True),
        )


plugin = Plugin()
