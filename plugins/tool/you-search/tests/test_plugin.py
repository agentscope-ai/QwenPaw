# -*- coding: utf-8 -*-
"""Offline tests for the you-search MCP plugin (no network, no API key)."""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import unittest
from types import SimpleNamespace
from unittest import mock

import httpx
import jsonschema

from qwenpaw.plugins.storage import PluginConfig

PLUGIN_DIR = pathlib.Path(__file__).resolve().parents[1]

_SPEC = importlib.util.spec_from_file_location(
    "you_search_plugin_main",
    PLUGIN_DIR / "main.py",
)
main = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(main)

WEB_EVIDENCE = {
    "kind": "web_highlight",
    "source_id": "source-1",
    "url": "https://example.com/notice",
    "domain": "example.com",
    "title": "Notice",
    "highlights": "First passage.",
    "matched_query": "notice",
    "page_age": "2026-01-02",
}

KNOWLEDGE_EVIDENCE = {
    "kind": "knowledge",
    "title": "Acme Corp",
    "type": "company",
    "as_of": "2026-01-01",
    "description": "Description of the company.",
    "matched_query": "acme",
    "attribution": ["Provider A", "Provider B"],
    "data": {"rows": [{"name": "Acme"}], "total_rows": 1, "truncated": False},
}

DOCUMENT = {
    "source_id": "source-1",
    "url": "https://example.com/notice",
    "document_intent": "Find the effective date.",
    "title": "Notice",
    "extracted": True,
    "intent_match_score": 0.82,
    "meets_intent": True,
    "markdown": "The effective date is 2026-02-01.",
}


def _context(api_key=None, base_url=None):
    values = {}
    if api_key is not None:
        values["api_key"] = api_key
    if base_url is not None:
        values["base_url"] = base_url
    return SimpleNamespace(
        config=PluginConfig(values, {"secrets": ["api_key"]}),
    )


def _tool_result(structured=None, text_payload=None, is_error=False):
    result = {"isError": is_error}
    if structured is not None:
        result["structuredContent"] = structured
    if text_payload is not None:
        result["content"] = [{"type": "text", "text": json.dumps(text_payload)}]
    elif is_error:
        result["content"] = [{"type": "text", "text": "upstream failure"}]
    return result


def _raw_text_result(text, *, is_error=False):
    return {"isError": is_error, "content": [{"type": "text", "text": text}]}


FREE_WEB_ITEM = {
    "title": "What's New In Python 3.13",
    "url": "https://docs.python.org/3/whatsnew/3.13.html",
    "description": "Release notes.",
    "snippets": ["Python 3.13 was released on October 7, 2024."],
}


class FakeServer:
    """Minimal MCP server driven through httpx.MockTransport."""

    def __init__(
        self,
        result=None,
        *,
        status=200,
        tool_statuses=None,
        error_body=None,
        sse=False,
        session_id="",
        rpc_error=None,
        initialize_error=None,
        network_error=None,
        raw_body=None,
    ):
        self.result = result if result is not None else _tool_result({})
        self.status = status
        self.tool_statuses = list(tool_statuses or [])
        self.error_body = error_body
        self.sse = sse
        self.session_id = session_id
        self.rpc_error = rpc_error
        self.initialize_error = initialize_error
        self.network_error = network_error
        self.raw_body = raw_body
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if self.network_error is not None:
            raise self.network_error
        body = json.loads(request.content.decode() or "{}")
        method = body.get("method")
        if method == "initialize":
            if self.initialize_error is not None:
                return self._respond(body.get("id"), None, error=self.initialize_error)
            headers = {"mcp-session-id": self.session_id} if self.session_id else {}
            return self._respond(
                body.get("id"),
                {
                    "protocolVersion": main.PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "You.com", "version": "5.0.0"},
                },
                headers=headers,
            )
        if method == "notifications/initialized":
            return httpx.Response(202, headers={"content-type": "application/json"})
        if method == "tools/call":
            status = self.tool_statuses.pop(0) if self.tool_statuses else self.status
            if status != 200:
                return httpx.Response(
                    status,
                    json=self.error_body
                    or {"error": {"message": f"http {status}"}},
                )
            if self.rpc_error is not None:
                return self._respond(body.get("id"), None, error=self.rpc_error)
            return self._respond(body.get("id"), self.result)
        return httpx.Response(404, json={"error": "unknown method"})

    def _respond(self, request_id, result, *, error=None, headers=None):
        message = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result
        headers = dict(headers or {})
        if self.raw_body is not None:
            headers["content-type"] = "application/json"
            return httpx.Response(200, headers=headers, text=self.raw_body)
        if self.sse:
            headers["content-type"] = "text/event-stream"
            payload = json.dumps(message)
            return httpx.Response(
                200,
                headers=headers,
                text=f"event: message\ndata: {payload}\n\n",
            )
        headers["content-type"] = "application/json"
        return httpx.Response(200, headers=headers, json=message)

    def bodies(self):
        return [json.loads(request.content.decode()) for request in self.requests]

    def methods(self):
        return [body.get("method") for body in self.bodies()]

    def tool_call(self, name, index=0):
        matches = [
            body
            for body in self.bodies()
            if body.get("method") == "tools/call"
            and (body.get("params") or {}).get("name") == name
        ]
        if len(matches) <= index:
            raise AssertionError(f"no tools/call #{index} for {name}")
        return matches[index]

    def tool_request(self, name, index=0):
        matches = [
            request
            for request, body in zip(self.requests, self.bodies())
            if body.get("method") == "tools/call"
            and (body.get("params") or {}).get("name") == name
        ]
        if len(matches) <= index:
            raise AssertionError(f"no tools/call #{index} for {name}")
        return matches[index]

    def tool_call_count(self):
        return sum(1 for body in self.bodies() if body.get("method") == "tools/call")


def _patch(server):
    real_client = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(server)
        return real_client(*args, **kwargs)

    return mock.patch.object(main.httpx, "AsyncClient", factory)


async def _run(tool, arguments, server, *, context=None, env=None):
    plugin = main.Plugin()
    with mock.patch.dict(os.environ, env or {}, clear=True):
        with _patch(server):
            return await getattr(plugin, tool)(context or _context(), arguments)


def _search_arguments(**overrides):
    arguments = {"query": "revised filing deadline", "intent": "Find the date."}
    arguments.update(overrides)
    return arguments


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.context = SimpleNamespace(tools=[], skills=[])
        self.context.register_tool = self.context.tools.append
        self.context.register_skills = self.context.skills.append
        main.plugin.register(self.context)

    def _spec(self, name):
        for spec in self.context.tools:
            if spec.name == name:
                return spec
        raise AssertionError(f"tool {name} not registered")

    def test_registers_both_tools_and_the_skill_directory(self):
        self.assertEqual(
            [spec.name for spec in self.context.tools],
            ["you_search", "you_extract"],
        )
        for spec in self.context.tools:
            self.assertTrue(spec.name.isidentifier())
            self.assertTrue(spec.enabled)
            self.assertEqual(
                [field["name"] for field in spec.config_fields],
                ["api_key", "base_url"],
            )
        self.assertEqual(self.context.skills[0].directory, "skills")

    def test_search_schema_requires_query_and_intent(self):
        schema = self._spec("you_search").input_schema
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)
        validator.validate(_search_arguments())
        validator.validate(_search_arguments(count=3, extraction="highlights"))
        for invalid in (
            {"query": "q"},
            {"intent": "i"},
            _search_arguments(count=0),
            _search_arguments(count=101),
            _search_arguments(extraction="markdown"),
            _search_arguments(offset=10),
            _search_arguments(unknown="x"),
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(jsonschema.ValidationError):
                    validator.validate(invalid)

    def test_extract_schema_bounds_requests(self):
        schema = self._spec("you_extract").input_schema
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)
        validator.validate(
            {
                "requests": [
                    {"url": "https://a", "document_intent": "find x"},
                ],
            },
        )
        for invalid in (
            {},
            {"requests": []},
            {"requests": [{"url": "https://a"}]},
            {"requests": [{"url": "https://a", "document_intent": "x"}]},
            {
                "requests": [
                    {"url": f"https://{index}", "document_intent": "find x"}
                    for index in range(7)
                ],
            },
            {
                "requests": [
                    {
                        "url": "https://a",
                        "document_intent": "find x",
                        "formats": ["pdf"],
                    },
                ],
            },
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(jsonschema.ValidationError):
                    validator.validate(invalid)


class SearchRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_initialize_then_tools_call(self):
        server = FakeServer(_tool_result({"intent": "i", "evidence": []}))
        await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertEqual(
            server.methods(),
            ["initialize", "notifications/initialized", "tools/call"],
        )
        initialize, notification = server.bodies()[0], server.bodies()[1]
        self.assertEqual(initialize["jsonrpc"], "2.0")
        self.assertEqual(initialize["params"]["protocolVersion"], main.PROTOCOL_VERSION)
        self.assertEqual(initialize["params"]["clientInfo"]["name"], "qwenpaw-you-search")
        self.assertEqual(notification["jsonrpc"], "2.0")
        self.assertEqual(notification["method"], "notifications/initialized")
        self.assertNotIn("id", notification)
        call = server.tool_call("you-search")
        self.assertEqual(call["jsonrpc"], "2.0")
        self.assertEqual(
            call["params"]["arguments"],
            {"query": "revised filing deadline", "intent": "Find the date.", "count": 5},
        )
        headers = server.tool_request("you-search").headers
        self.assertEqual(headers["authorization"], "Bearer env-key")
        self.assertEqual(headers["accept"], "application/json, text/event-stream")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["user-agent"], main.USER_AGENT)
        self.assertEqual(
            headers["mcp-protocol-version"],
            main.PROTOCOL_VERSION,
        )
        self.assertEqual(
            str(server.tool_request("you-search").url),
            main.DEFAULT_BASE_URL,
        )
        self.assertNotIn("mcp-protocol-version", server.requests[0].headers)
        self.assertEqual(
            server.requests[1].headers["mcp-protocol-version"],
            main.PROTOCOL_VERSION,
        )

    async def test_optional_arguments_are_forwarded(self):
        server = FakeServer(_tool_result({"intent": "i", "evidence": []}))
        await _run(
            "you_search",
            _search_arguments(
                count=3,
                freshness="week",
                offset=2,
                extraction="full_page",
                extraction_source="fetch",
                knowledge={"mode": "pro", "count": 5},
                safesearch="moderate",
                exclude_domains=["spam.example"],
            ),
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertEqual(
            server.tool_call("you-search")["params"]["arguments"],
            {
                "query": "revised filing deadline",
                "intent": "Find the date.",
                "count": 3,
                "freshness": "week",
                "offset": 2,
                "extraction": "full_page",
                "extraction_source": "fetch",
                "knowledge": {"mode": "pro", "count": 5},
                "safesearch": "moderate",
                "exclude_domains": ["spam.example"],
            },
        )

    async def test_query_and_intent_are_stripped(self):
        server = FakeServer(_tool_result({"intent": "i", "evidence": []}))
        await _run(
            "you_search",
            {"query": "  q  ", "intent": "  i  "},
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        arguments = server.tool_call("you-search")["params"]["arguments"]
        self.assertEqual(arguments["query"], "q")
        self.assertEqual(arguments["intent"], "i")

    async def test_blank_query_or_intent_is_rejected(self):
        server = FakeServer()
        result = await _run(
            "you_search",
            {"query": "   ", "intent": "i"},
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertTrue(result.is_error)
        self.assertEqual(server.requests, [])

    async def test_handshake_is_reused_for_a_second_call(self):
        server = FakeServer(_tool_result({"intent": "i", "evidence": []}))
        plugin = main.Plugin()
        with mock.patch.dict(os.environ, {"YDC_API_KEY": "env-key"}, clear=True):
            with _patch(server):
                await plugin.you_search(_context(), _search_arguments())
                await plugin.you_search(_context(), _search_arguments())
        self.assertEqual(
            server.methods(),
            [
                "initialize",
                "notifications/initialized",
                "tools/call",
                "tools/call",
            ],
        )

    async def test_session_id_is_replayed(self):
        server = FakeServer(
            _tool_result({"intent": "i", "evidence": []}),
            session_id="session-42",
        )
        await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertNotIn("mcp-session-id", server.requests[0].headers)
        self.assertEqual(server.requests[1].headers["mcp-session-id"], "session-42")
        self.assertEqual(
            server.tool_request("you-search").headers["mcp-session-id"],
            "session-42",
        )

    async def test_alternate_endpoint(self):
        server = FakeServer(_tool_result({"intent": "i", "evidence": []}))
        await _run(
            "you_search",
            _search_arguments(),
            server,
            context=_context(api_key="config-key", base_url=main.ALT_BASE_URL),
        )
        self.assertEqual(
            str(server.tool_request("you-search").url),
            main.ALT_BASE_URL,
        )

    async def test_streamable_http_response(self):
        server = FakeServer(
            _tool_result({"intent": "i", "evidence": [WEB_EVIDENCE]}),
            sse=True,
        )
        result = await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertFalse(result.is_error)
        self.assertIn("[1] Notice", result.content[0].text)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def test_cache_key_hashes_the_credential(self):
        key = main._cache_key(main.DEFAULT_BASE_URL, "secret-key")
        self.assertNotIn("secret-key", key)
        self.assertEqual(key, main._cache_key(main.DEFAULT_BASE_URL, "secret-key"))
        self.assertNotEqual(key, main._cache_key(main.DEFAULT_BASE_URL, "other-key"))
        self.assertNotEqual(
            key,
            main._cache_key(main.ALT_BASE_URL, "secret-key"),
        )

    async def test_sessions_are_not_shared_between_credentials(self):
        server = FakeServer(
            _tool_result({"intent": "i", "evidence": []}),
            session_id="session-42",
        )
        plugin = main.Plugin()
        with mock.patch.dict(os.environ, {}, clear=True):
            with _patch(server):
                await plugin.you_search(
                    _context(api_key="key-a"),
                    _search_arguments(),
                )
                await plugin.you_search(
                    _context(api_key="key-b"),
                    _search_arguments(),
                )
        self.assertEqual(
            server.methods(),
            [
                "initialize",
                "notifications/initialized",
                "tools/call",
                "initialize",
                "notifications/initialized",
                "tools/call",
            ],
        )

    async def test_expired_session_reconnects_once(self):
        server = FakeServer(
            _tool_result({"intent": "i", "evidence": [WEB_EVIDENCE]}),
            session_id="session-42",
            tool_statuses=[404, 200],
        )
        result = await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertFalse(result.is_error)
        self.assertIn("[1] Notice", result.content[0].text)
        self.assertEqual(server.tool_call_count(), 2)
        self.assertEqual(
            server.methods(),
            [
                "initialize",
                "notifications/initialized",
                "tools/call",
                "initialize",
                "notifications/initialized",
                "tools/call",
            ],
        )

    async def test_session_error_body_triggers_a_reconnect(self):
        server = FakeServer(
            _tool_result({"intent": "i", "evidence": []}),
            tool_statuses=[400, 200],
            error_body={"error": {"message": "Session not found"}},
        )
        result = await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertFalse(result.is_error)
        self.assertEqual(server.tool_call_count(), 2)

    async def test_reconnect_is_bounded_to_one_retry(self):
        server = FakeServer(tool_statuses=[404, 404])
        result = await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertTrue(result.is_error)
        self.assertEqual(server.tool_call_count(), 2)
        self.assertIn("could not be re-established", result.content[0].text)

    async def test_unrelated_bad_request_is_not_retried(self):
        server = FakeServer(
            tool_statuses=[400],
            error_body={"error": {"message": "invalid arguments"}},
        )
        result = await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertTrue(result.is_error)
        self.assertEqual(server.tool_call_count(), 1)
        self.assertIn("invalid arguments", result.content[0].text)


class SearchOutputTests(unittest.IsolatedAsyncioTestCase):
    async def _text(self, result):
        return (await _run(
            "you_search",
            _search_arguments(),
            result,
            env={"YDC_API_KEY": "env-key"},
        )).content[0].text

    async def test_web_evidence_layout(self):
        text = await self._text(
            FakeServer(
                _tool_result(
                    {"intent": "Find the date.", "evidence": [WEB_EVIDENCE]},
                ),
            ),
        )
        self.assertEqual(
            text,
            "Intent: Find the date.\n"
            "\n"
            "[1] Notice\n"
            "    URL: https://example.com/notice\n"
            "    Domain: example.com\n"
            "    Published: 2026-01-02\n"
            "    First passage.",
        )

    async def test_knowledge_evidence_layout(self):
        text = await self._text(
            FakeServer(
                _tool_result({"intent": "i", "evidence": [KNOWLEDGE_EVIDENCE]}),
            ),
        )
        self.assertEqual(
            text,
            "Intent: i\n"
            "\n"
            "[1] Acme Corp\n"
            "    Type: company\n"
            "    As of: 2026-01-01\n"
            "    Description of the company.\n"
            "    Attribution: Provider A; Provider B\n"
            '    Rows: 1\n'
            '    - {"name": "Acme"}',
        )

    async def test_text_projection_is_used_without_structured_content(self):
        text = await self._text(
            FakeServer(
                _tool_result(
                    text_payload={
                        "intent": "i",
                        "evidence": [
                            {
                                "kind": "web_highlight",
                                "url": "https://example.com/a",
                                "title": "A",
                                "highlights": ["one", "two"],
                            },
                        ],
                    },
                ),
            ),
        )
        self.assertEqual(
            text,
            "Intent: i\n"
            "\n"
            "[1] A\n"
            "    URL: https://example.com/a\n"
            "    one\n"
            "    two",
        )

    async def test_zero_result_guidance(self):
        text = await self._text(
            FakeServer(
                _tool_result(
                    {
                        "intent": "i",
                        "evidence": [],
                        "zero_result_guidance": "Drop the quoted phrase.",
                    },
                ),
            ),
        )
        self.assertEqual(text, "Intent: i\n\nDrop the quoted phrase.")

    async def test_empty_evidence_without_guidance(self):
        text = await self._text(
            FakeServer(_tool_result({"intent": "", "evidence": []})),
        )
        self.assertEqual(text, "No results found.")

    async def test_warnings_are_appended(self):
        text = await self._text(
            FakeServer(
                _tool_result(
                    {"intent": "i", "evidence": [], "warnings": ["relaxed query"]},
                ),
            ),
        )
        self.assertTrue(text.endswith("Warning: relaxed query"))

    async def test_malformed_evidence_entries_are_skipped(self):
        text = await self._text(
            FakeServer(
                _tool_result(
                    {
                        "intent": "i",
                        "evidence": ["oops", None, 42, WEB_EVIDENCE],
                    },
                ),
            ),
        )
        self.assertEqual(text.count("["), 1)
        self.assertIn("[1] Notice", text)


class ExtractTests(unittest.IsolatedAsyncioTestCase):
    REQUESTS = [
        {"url": "https://example.com/a", "document_intent": "Find the date."},
        {"url": "https://example.com/b", "document_intent": "Find the table."},
    ]

    async def test_request_format_and_multi_document_output(self):
        markdown = "x" * 5000
        server = FakeServer(
            _tool_result(
                {
                    "documents_requested": 2,
                    "documents_meeting_intent": 1,
                    "results": [
                        dict(DOCUMENT, markdown=markdown),
                        {
                            "url": "https://example.com/b",
                            "document_intent": "Find the table.",
                            "extracted": False,
                            "error": "crawl failed",
                            "hint": {
                                "action": "search_site_scoped",
                                "domain": "example.com",
                                "suggested_query": "table",
                            },
                        },
                    ],
                },
            ),
        )
        result = await _run(
            "you_extract",
            {"requests": self.REQUESTS},
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        call = server.tool_call("you-extract")
        self.assertEqual(call["params"]["arguments"], {"requests": self.REQUESTS})
        text = result.content[0].text
        self.assertFalse(result.is_error)
        self.assertIn("Documents requested: 2, meeting intent: 1", text)
        self.assertIn("[1] https://example.com/notice", text)
        self.assertIn("    Title: Notice", text)
        self.assertIn("    Intent: Find the effective date.", text)
        self.assertIn("    Extracted: yes", text)
        self.assertIn("    Intent match: 0.82 (meets intent: yes)", text)
        self.assertIn(markdown, text)
        self.assertIn("[2] https://example.com/b", text)
        self.assertIn("    Extracted: no", text)
        self.assertIn("    Error: crawl failed", text)
        self.assertIn(
            "    Hint: search_site_scoped | example.com | table",
            text,
        )

    async def test_empty_results(self):
        server = FakeServer(_tool_result({"results": []}))
        result = await _run(
            "you_extract",
            {"requests": self.REQUESTS},
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertEqual(result.content[0].text, "No documents returned.")

    async def test_invalid_requests_are_rejected(self):
        server = FakeServer()
        result = await _run(
            "you_extract",
            {"requests": []},
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertTrue(result.is_error)
        self.assertEqual(server.requests, [])


class ErrorTests(unittest.IsolatedAsyncioTestCase):
    async def _search(self, server, **kwargs):
        return await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "env-key"},
            **kwargs,
        )

    async def test_unauthorized(self):
        for status in (401, 403):
            with self.subTest(status=status):
                result = await self._search(FakeServer(status=status))
                self.assertTrue(result.is_error)
                self.assertIn("API key", result.content[0].text)

    async def test_rate_limited(self):
        result = await self._search(FakeServer(status=429))
        self.assertTrue(result.is_error)
        self.assertEqual(
            result.content[0].text,
            "You.com rate limit exceeded. Retry shortly.",
        )

    async def test_server_error_includes_detail(self):
        result = await self._search(FakeServer(status=500))
        self.assertTrue(result.is_error)
        self.assertEqual(
            result.content[0].text,
            "You.com MCP error (500): http 500",
        )

    async def test_tool_error_result(self):
        result = await self._search(FakeServer(_tool_result(is_error=True)))
        self.assertTrue(result.is_error)
        self.assertEqual(
            result.content[0].text,
            "You.com MCP tool error: upstream failure",
        )

    async def test_json_rpc_error(self):
        result = await self._search(
            FakeServer(rpc_error={"code": -32602, "message": "invalid arguments"}),
        )
        self.assertTrue(result.is_error)
        self.assertEqual(
            result.content[0].text,
            "You.com MCP error (-32602): invalid arguments",
        )

    async def test_initialize_error(self):
        result = await self._search(
            FakeServer(initialize_error={"code": -32600, "message": "bad request"}),
        )
        self.assertTrue(result.is_error)
        self.assertIn("initialize failed", result.content[0].text)

    async def test_non_json_body(self):
        result = await self._search(FakeServer(raw_body="not json"))
        self.assertTrue(result.is_error)
        self.assertIn("non-JSON", result.content[0].text)

    async def test_network_error(self):
        result = await self._search(
            FakeServer(network_error=httpx.ConnectError("connection refused")),
        )
        self.assertTrue(result.is_error)
        self.assertIn("request failed", result.content[0].text)

    async def test_timeout(self):
        result = await self._search(
            FakeServer(network_error=httpx.ReadTimeout("too slow")),
        )
        self.assertTrue(result.is_error)
        self.assertIn("timed out", result.content[0].text)

    async def test_extract_never_raises(self):
        server = FakeServer(network_error=httpx.ConnectError("connection refused"))
        result = await _run(
            "you_extract",
            {"requests": [{"url": "https://a", "document_intent": "find x"}]},
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertTrue(result.is_error)


class ApiKeyTests(unittest.IsolatedAsyncioTestCase):
    async def _headers(self, context, env):
        server = FakeServer(_tool_result({"intent": "i", "evidence": []}))
        await _run("you_search", _search_arguments(), server, context=context, env=env)
        return server

    async def test_config_secret_wins_over_environment(self):
        server = await self._headers(
            _context(api_key="from-config"),
            {"YDC_API_KEY": "from-env"},
        )
        self.assertEqual(
            server.tool_request("you-search").headers["authorization"],
            "Bearer from-config",
        )

    async def test_environment_is_used_without_config_secret(self):
        server = await self._headers(_context(), {"YDC_API_KEY": "from-env"})
        self.assertEqual(
            server.tool_request("you-search").headers["authorization"],
            "Bearer from-env",
        )

    async def test_blank_config_secret_falls_back_to_environment(self):
        server = await self._headers(
            _context(api_key="   "),
            {"YDC_API_KEY": "from-env"},
        )
        self.assertEqual(
            server.tool_request("you-search").headers["authorization"],
            "Bearer from-env",
        )

    async def test_missing_key_uses_the_free_endpoint(self):
        server = FakeServer(_tool_result({"results": {"web": []}}))
        result = await _run("you_search", _search_arguments(), server, env={})
        self.assertFalse(result.is_error)
        request = server.tool_request("you-search")
        self.assertEqual(
            str(request.url),
            main.DEFAULT_BASE_URL + main.FREE_SUFFIX,
        )
        self.assertNotIn("authorization", request.headers)

    async def test_blank_environment_key_uses_the_free_endpoint(self):
        server = FakeServer(_tool_result({"results": {"web": []}}))
        result = await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "   "},
        )
        self.assertFalse(result.is_error)
        self.assertNotIn(
            "authorization",
            server.tool_request("you-search").headers,
        )


class FreeModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_free_search_sends_only_query_count_and_freshness(self):
        server = FakeServer(_tool_result({"results": {"web": [FREE_WEB_ITEM]}}))
        result = await _run(
            "you_search",
            _search_arguments(
                count=3,
                freshness="week",
                offset=2,
                extraction="full_page",
                knowledge={"mode": "pro"},
                exclude_domains=["spam.example"],
            ),
            server,
            env={},
        )
        self.assertFalse(result.is_error)
        self.assertEqual(
            server.tool_call("you-search")["params"]["arguments"],
            {"query": "revised filing deadline", "count": 3, "freshness": "week"},
        )
        request = server.tool_request("you-search")
        self.assertEqual(
            str(request.url),
            main.DEFAULT_BASE_URL + main.FREE_SUFFIX,
        )
        self.assertNotIn("authorization", request.headers)

    async def test_free_search_defaults_count_to_five(self):
        server = FakeServer(_tool_result({"results": {"web": []}}))
        await _run("you_search", _search_arguments(), server, env={})
        self.assertEqual(
            server.tool_call("you-search")["params"]["arguments"],
            {"query": "revised filing deadline", "count": 5},
        )

    async def test_free_search_output_parses_results_web(self):
        server = FakeServer(
            _tool_result({"results": {"web": [FREE_WEB_ITEM, "oops"]}}),
        )
        result = await _run("you_search", _search_arguments(), server, env={})
        text = result.content[0].text
        self.assertTrue(text.startswith(main.FREE_SEARCH_NOTICE))
        self.assertIn("[1] What's New In Python 3.13", text)
        self.assertIn("    URL: https://docs.python.org/3/whatsnew/3.13.html", text)
        self.assertIn("    Python 3.13 was released on October 7, 2024.", text)
        self.assertTrue(text.endswith(main.FREE_FOOTER))
        self.assertEqual(text.count("["), 1)

    async def test_free_search_description_fallback_and_empty_results(self):
        server = FakeServer(
            _tool_result(
                {
                    "results": {
                        "web": [
                            {
                                "title": "T",
                                "url": "https://u",
                                "description": "only description",
                            },
                        ],
                    },
                },
            ),
        )
        result = await _run("you_search", _search_arguments(), server, env={})
        self.assertIn("    only description", result.content[0].text)

        empty = FakeServer(_tool_result({"results": {"web": []}}))
        result = await _run("you_search", _search_arguments(), empty, env={})
        self.assertIn("No results found.", result.content[0].text)

    async def test_free_extract_reads_a_single_url(self):
        markdown = "# Page\n\n" + "y" * 3000
        server = FakeServer(_raw_text_result(markdown))
        result = await _run(
            "you_extract",
            {
                "requests": [
                    {
                        "url": "https://docs.python.org/3/whatsnew/3.13.html",
                        "document_intent": "Find the release date.",
                        "formats": ["markdown"],
                        "extraction_source": "fetch",
                        "timeout": 30,
                        "parse_effort": "lite",
                    },
                ],
            },
            server,
            env={},
        )
        self.assertFalse(result.is_error)
        self.assertEqual(
            server.tool_call("you-extract")["params"]["arguments"],
            {"url": "https://docs.python.org/3/whatsnew/3.13.html"},
        )
        text = result.content[0].text
        self.assertTrue(text.startswith(main.FREE_EXTRACT_NOTICE))
        self.assertIn("[1] https://docs.python.org/3/whatsnew/3.13.html", text)
        self.assertIn(markdown, text)
        self.assertNotIn("Intent match:", text)
        self.assertNotIn("meets intent:", text)
        self.assertNotIn("Extracted:", text)
        self.assertTrue(text.endswith(main.FREE_FOOTER))

    async def test_free_extract_rejects_more_than_one_url(self):
        server = FakeServer()
        result = await _run(
            "you_extract",
            {
                "requests": [
                    {"url": "https://a", "document_intent": "find x"},
                    {"url": "https://b", "document_intent": "find y"},
                ],
            },
            server,
            env={},
        )
        self.assertTrue(result.is_error)
        self.assertIn("1 URL", result.content[0].text)
        self.assertIn("API key", result.content[0].text)
        self.assertEqual(server.requests, [])

    async def test_free_http_rate_limit(self):
        server = FakeServer(status=429)
        result = await _run("you_search", _search_arguments(), server, env={})
        self.assertTrue(result.is_error)
        self.assertEqual(result.content[0].text, main.FREE_RATE_LIMIT_MESSAGE)

    async def test_free_tool_rate_limit_text(self):
        server = FakeServer(
            _raw_text_result(
                "Error: Rate limited by You.com API. Please try again later.",
                is_error=True,
            ),
        )
        result = await _run("you_search", _search_arguments(), server, env={})
        self.assertTrue(result.is_error)
        self.assertEqual(result.content[0].text, main.FREE_RATE_LIMIT_MESSAGE)

    async def test_free_rate_limit_text_without_is_error(self):
        server = FakeServer(
            _raw_text_result("Rate limited by You.com API. Please try again later."),
        )
        result = await _run("you_search", _search_arguments(), server, env={})
        self.assertTrue(result.is_error)
        self.assertEqual(result.content[0].text, main.FREE_RATE_LIMIT_MESSAGE)

    async def test_keyed_rate_limit_message_is_unchanged(self):
        server = FakeServer(status=429)
        result = await _run(
            "you_search",
            _search_arguments(),
            server,
            env={"YDC_API_KEY": "env-key"},
        )
        self.assertTrue(result.is_error)
        self.assertEqual(
            result.content[0].text,
            "You.com rate limit exceeded. Retry shortly.",
        )

    async def test_explicit_free_endpoint_ignores_the_key(self):
        server = FakeServer(_tool_result({"results": {"web": []}}))
        await _run(
            "you_search",
            _search_arguments(),
            server,
            context=_context(
                api_key="config-key",
                base_url=main.ALT_BASE_URL + main.FREE_SUFFIX,
            ),
        )
        request = server.tool_request("you-search")
        self.assertEqual(
            str(request.url),
            main.ALT_BASE_URL + main.FREE_SUFFIX,
        )
        self.assertNotIn("authorization", request.headers)

    async def test_free_and_keyed_sessions_are_isolated(self):
        server = FakeServer(_tool_result({"results": {"web": []}}))
        plugin = main.Plugin()
        with mock.patch.dict(os.environ, {}, clear=True):
            with _patch(server):
                await plugin.you_search(
                    _context(api_key="key-a"),
                    _search_arguments(),
                )
                await plugin.you_search(_context(), _search_arguments())
        self.assertEqual(
            server.methods(),
            [
                "initialize",
                "notifications/initialized",
                "tools/call",
                "initialize",
                "notifications/initialized",
                "tools/call",
            ],
        )
        self.assertIn("authorization", server.tool_request("you-search", 0).headers)
        self.assertNotIn(
            "authorization",
            server.tool_request("you-search", 1).headers,
        )


class BaseUrlTests(unittest.IsolatedAsyncioTestCase):
    async def test_endpoint_outside_allowlist_is_rejected(self):
        server = FakeServer()
        result = await _run(
            "you_search",
            _search_arguments(),
            server,
            context=_context(
                api_key="config-key",
                base_url="https://evil.example.com/mcp",
            ),
        )
        self.assertTrue(result.is_error)
        self.assertIn("not an allowed endpoint", result.content[0].text)
        self.assertNotIn("config-key", result.content[0].text)
        self.assertEqual(server.requests, [])

    async def test_blank_endpoint_falls_back_to_default(self):
        server = FakeServer(_tool_result({"intent": "i", "evidence": []}))
        await _run(
            "you_search",
            _search_arguments(),
            server,
            context=_context(api_key="config-key", base_url="   "),
        )
        self.assertEqual(
            str(server.tool_request("you-search").url),
            main.DEFAULT_BASE_URL,
        )


if __name__ == "__main__":
    unittest.main()
