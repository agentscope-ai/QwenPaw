# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=line-too-long
"""Web search and fetch tools.

web_search delegates to the selected built-in or plugin provider.
web_fetch uses direct HTTP GET + a stdlib HTML-to-Markdown converter.
"""

import logging
import re
import ssl

from urllib.parse import urlparse

import httpx

from agentscope.message import TextBlock
from agentscope.tool import ToolChunk
from agentscope.message import ToolResultState

from ...plugins._web_search import InvalidSearchResult
from ...plugins.errors import StaleContextError
from ...runtime.tool_registry import tool_descriptor
from ...utils.io_utils import run_sync_io
from ._html_to_markdown import html_to_markdown
from .websearch import format_search_results, get_search_provider
from .websearch.credentials import InvalidSettings
from .websearch.plugin import PluginSearchProvider

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 30

_SEARCH_FALLBACK_HINT = (
    "Search services may have rate limits. "
    "Try again later, or fall back to "
    "execute_shell_command with curl as a last resort."
)

_FETCH_FALLBACK_HINT = "Try execute_shell_command with curl as a last resort."

_FETCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
}


def _is_ssl_error(exc: BaseException) -> bool:
    """Check if exc (or its cause chain) is SSL-related."""
    cur: BaseException | None = exc
    while cur is not None:
        if isinstance(cur, ssl.SSLError):
            return True
        if "SSL" in type(cur).__name__:
            return True
        cur = cur.__cause__
    return False


async def _fetch_html(url: str) -> str:
    """Fetch raw HTML from *url* with SSL-verification fallback."""
    try:
        async with httpx.AsyncClient(
            timeout=_DEFAULT_TIMEOUT,
            follow_redirects=True,
        ) as client:
            resp = await client.get(
                url,
                headers=_FETCH_HEADERS,
            )
    except Exception as first_exc:
        if not _is_ssl_error(first_exc):
            raise
        logger.warning(
            f"SSL verify failed for {url}, retrying",
        )
        async with httpx.AsyncClient(
            timeout=_DEFAULT_TIMEOUT,
            follow_redirects=True,
            verify=False,
        ) as client:
            resp = await client.get(
                url,
                headers=_FETCH_HEADERS,
            )
    resp.raise_for_status()
    ct = (resp.headers.get("content-type") or "").lower()
    if ct and not any(
        ct.startswith(t)
        for t in ("text/", "application/xhtml", "application/xml")
    ):
        raise ValueError(
            f"Unsupported Content-Type: {ct}",
        )
    return resp.text


def _extract_title(html_content: str) -> str:
    """Best-effort <title> extraction as fallback."""
    m = re.search(
        r"<title[^>]*>(.*?)</title>",
        html_content,
        re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return ""
    raw = m.group(1)
    title = re.sub(r"\s+", " ", raw).strip()
    return title[:200]


def _html_to_text(html_content: str) -> str:
    """Convert HTML to readable markdown.

    Always prepends the <title> as a heading when present.
    """
    title = _extract_title(html_content)
    body = html_to_markdown(html_content)
    if title and body:
        return f"# {title}\n\n{body}"
    if title:
        return f"# {title}"
    return body


@tool_descriptor(
    async_execution=True,
    tool_type="network",
    target_param="search_term",
    policy_name="WebSearch",
    default_policy="allow",
    policy_reason="Allow web search",
    ui_description="Search the web for real-time information",
    ui_icon="🔎",
)
async def web_search(search_term: str) -> ToolChunk:
    """Search the web for real-time information about any topic. Returns summarized information from search results and relevant URLs.

    Use this tool when you need up-to-date information that might not be available or correct in your training data, or when you need to verify current facts.
    This includes queries about:
    - Libraries, frameworks, and tools whose APIs, best practices, or usage instructions are frequently updated.
    - Current events or technology news.
    - Informational queries similar to what you might search on the web.

    Availability and rate limits depend on the selected provider.

    Args:
        search_term: The search term to look up on the web. Be specific and include relevant keywords for better results. For technical queries, include version numbers or dates if relevant.

    Returns:
        `ToolChunk`: Search results with titles, URLs, and content snippets.
    """
    query = (search_term or "").strip()
    if not query:
        return ToolChunk(
            is_last=True,
            state=ToolResultState.ERROR,
            content=[
                TextBlock(
                    type="text",
                    text="Error: search_term is empty.",
                ),
            ],
        )

    provider = None
    try:
        provider = await run_sync_io(get_search_provider)
        results = await provider.search(
            query,
            max_results=5,
        )
        text = format_search_results(results)
        if not text:
            text = "No content searched."
        return ToolChunk(
            is_last=True,
            state=ToolResultState.SUCCESS,
            content=[TextBlock(type="text", text=text)],
        )
    except Exception as exc:
        if provider is None:
            reason = (
                "Search plugin unavailable"
                if type(exc) is LookupError
                else "Cannot read search configuration"
            )
        elif isinstance(exc, InvalidSettings):
            reason = "Invalid search settings"
        elif isinstance(provider, PluginSearchProvider):
            reason = "Plugin search failed"
            if isinstance(exc, InvalidSearchResult):
                reason = "Invalid plugin search response"
            elif isinstance(exc, TimeoutError):
                reason = "Plugin search timed out"
            elif isinstance(exc, StaleContextError):
                reason = "Search plugin unavailable"
        else:
            reason = f"{exc}\n\n{_SEARCH_FALLBACK_HINT}"
        text = f"web_search failed: {reason}"
        logger.warning("web_search failed: %s", reason)

    return ToolChunk(
        is_last=True,
        state=ToolResultState.ERROR,
        content=[TextBlock(type="text", text=text)],
    )


@tool_descriptor(
    async_execution=True,
    tool_type="network",
    target_param="url",
    policy_name="WebFetch",
    default_policy="allow",
    policy_reason="Allow web fetch",
    ui_description="Fetch and read content from a URL",
    ui_icon="📥",
)
async def web_fetch(url: str) -> ToolChunk:
    """Fetch content from a specified URL and return its contents in a readable format. Use this tool when you need to retrieve and analyze webpage content.

    - The URL must be a fully-formed, valid URL.
    - This tool is read-only and will not work for requests intended to have side effects.
    - Authentication is not supported, and an error will be returned if the URL requires authentication.
    - This tool does not support fetching binary content, e.g. media or PDFs.
    - For static assets and non-webpage URLs, use execute_shell_command with curl instead.

    FALLBACK - If this tool returns an error or empty content, fall back to execute_shell_command with curl.

    Args:
        url: The URL to fetch. The content will be converted to a readable text format.

    Returns:
        `ToolChunk`: The extracted text content of the page.
    """
    target = (url or "").strip()
    if not target:
        return ToolChunk(
            is_last=True,
            state=ToolResultState.ERROR,
            content=[
                TextBlock(
                    type="text",
                    text="Error: url is empty.",
                ),
            ],
        )

    parsed = urlparse(target)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ToolChunk(
            is_last=True,
            state=ToolResultState.ERROR,
            content=[
                TextBlock(
                    type="text",
                    text=f"Error: Invalid URL format: {target}. URL must start with http:// or https:// and include a hostname.",
                ),
            ],
        )

    try:
        raw_html = await _fetch_html(target)
        text = _html_to_text(raw_html)
        if not text:
            text = "No content extracted from the page."
        return ToolChunk(
            is_last=True,
            state=ToolResultState.SUCCESS,
            content=[TextBlock(type="text", text=text)],
        )
    except Exception as exc:
        logger.warning(f"web_fetch failed: {exc}")
        text = f"web_fetch failed: {exc}\n\n" f"{_FETCH_FALLBACK_HINT}"

    return ToolChunk(
        is_last=True,
        state=ToolResultState.ERROR,
        content=[TextBlock(type="text", text=text)],
    )
