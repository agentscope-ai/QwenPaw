# -*- coding: utf-8 -*-
"""Public web search provider contracts."""

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .tools import ConfigField, ToolContext


@dataclass(frozen=True)
class WebSearchContext(ToolContext):
    provider_id: str = ""
    settings: dict[str, Any] = field(
        default_factory=dict,
        repr=False,
    )


@dataclass(frozen=True)
class WebSearchRequest:
    query: str
    max_results: int = 5


@dataclass(frozen=True)
class WebSearchResult:
    title: str
    url: str
    content: str = ""


@dataclass(frozen=True)
class WebSearchSpec:
    id: str
    label: str
    search: Callable[
        [WebSearchContext, WebSearchRequest],
        list[WebSearchResult] | Awaitable[list[WebSearchResult]],
    ]
    description: str = ""
    config_fields: tuple[ConfigField, ...] = ()
    timeout: float | None = None
