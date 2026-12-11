# -*- coding: utf-8 -*-
"""Model wrapper that records token usage from LLM responses."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timezone
from typing import Any, AsyncGenerator, Iterator, Literal

from agentscope.model import ChatModelBase
from agentscope.model._model_response import ChatResponse
from agentscope.model._model_usage import ChatUsage

from ..runtime.turn_context import current_acp_turn_token_counts
from ..utils.model_response import safe_attr
from . import calibration
from .buffer import _UsageEvent
from .counter import record_session_tokens
from .manager import _usage_agent_id, get_token_usage_manager

_auxiliary_usage = ContextVar(f"auxiliary_token_usage", default=False)


def set_conversation_context_tokens(tokens: int | None) -> None:
    """Capture message/summary size for the current model invocation."""
    from ..app.agent_context import get_current_session_id

    session_id = get_current_session_id()
    if session_id and not _auxiliary_usage.get():
        snapshots = (
            TokenRecordingModelWrapper._usage_buffer()
        )  # pylint: disable=protected-access
        snapshots[session_id] = {
            **(snapshots.get(session_id) or {}),
            f"context_tokens": tokens,
        }


@contextmanager
def auxiliary_model_usage() -> Iterator[None]:
    """Bill auxiliary calls without replacing conversation context metrics."""
    token = _auxiliary_usage.set(True)
    try:
        yield
    finally:
        _auxiliary_usage.reset(token)


# AgentScope does not expose provider cache semantics through a public
# capability API. These prefixes therefore depend on its concrete adapter MRO
# module paths. Unknown or renamed paths intentionally fail closed so cache
# metrics disappear instead of being reported with an invalid denominator.
_CACHE_USAGE_MODEL_MODULES = (
    "agentscope.model._anthropic",
    "agentscope.model._dashscope",
    "agentscope.model._deepseek",
    "agentscope.model._gemini",
    "agentscope.model._moonshot",
    "agentscope.model._openai_chat",
    "agentscope.model._openai_response",
    "agentscope.model._xai",
)


_scoped_usage: ContextVar[dict[str, dict[str, Any]] | None] = ContextVar(
    "scoped_turn_usage",
    default=None,
)


@contextmanager
def capture_turn_token_counts() -> Iterator[dict[str, int]]:
    """Count model usage independently of the streamed usage snapshots."""
    counts = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_read_tokens": 0,
        "cached_write_tokens": 0,
    }
    token = current_acp_turn_token_counts.set(counts)
    try:
        yield counts
    finally:
        current_acp_turn_token_counts.reset(token)


def has_isolated_turn_usage() -> bool:
    return _scoped_usage.get() is not None


@contextmanager
def isolated_turn_usage() -> Iterator[None]:
    """Keep staged usage private to one background run."""
    usage: dict[str, dict[str, Any]] = {}
    token = _scoped_usage.set(usage)
    try:
        yield
    finally:
        usage.clear()
        _scoped_usage.reset(token)


def _cache_usage_modules(model: Any) -> set[str]:
    """Return the AgentScope model modules behind a wrapped model."""
    return {
        cls.__module__
        for cls in type(model).__mro__
        if isinstance(getattr(cls, "__module__", None), str)
    }


def _reports_cache_separately(model: Any) -> bool:
    """Whether the provider reports the cached part outside input_tokens.

    Anthropic reports only the uncached part of the prompt in
    ``input_tokens`` and the cached part in its own cache counters, so the
    full prompt is the sum of the two. OpenAI-style providers already
    count the cached tokens in ``prompt_tokens``.
    """
    return any(
        module.startswith("agentscope.model._anthropic")
        for module in _cache_usage_modules(model)
    )


def _cache_usage_metrics(
    model: Any,
    prompt_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> tuple[bool, int]:
    """Return whether cache usage is supported and its input denominator.

    The denominator is the cache-rate metric: the number of input tokens
    the provider could have cached. It is deliberately computed apart from
    the full prompt size the context meter shows, so that a change in how
    a provider normalizes cache counters cannot move the context meter.
    """
    modules = _cache_usage_modules(model)
    observed = any(
        module.startswith(prefix)
        for module in modules
        for prefix in _CACHE_USAGE_MODEL_MODULES
    )
    if not observed:
        return False, 0
    if _reports_cache_separately(model):
        return (
            True,
            prompt_tokens + cache_read_tokens + cache_write_tokens,
        )
    if cache_read_tokens + cache_write_tokens > prompt_tokens:
        return False, 0
    return True, prompt_tokens


def _full_prompt_tokens(
    model: Any,
    prompt_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> int:
    """Return the full prompt the provider processed.

    This is the context-size metric: Anthropic's ``input_tokens`` covers
    only the uncached part, so the cached part is added back, while
    OpenAI-style ``prompt_tokens`` already includes it. It is computed
    independently of the cache-rate denominator so that a provider-specific
    change to cache normalization cannot shrink the reported context.
    """
    if _reports_cache_separately(model):
        return prompt_tokens + cache_read_tokens + cache_write_tokens
    return prompt_tokens


class TokenRecordingModelWrapper(ChatModelBase):
    """Wraps a ChatModelBase to record token usage on each call."""

    _usage_by_session: dict[str, dict[str, Any]] = {}

    def __init__(
        self,
        provider_id: str,
        model: ChatModelBase,
        compact_threshold: float | None = None,
    ) -> None:
        # agentscope 2.0 ChatModelBase requires credential/model/parameters.
        # Forward the wrapped model's own values so the base attributes stay
        # consistent (some downstream code reads ``self.model`` for logging).
        super().__init__(
            credential=getattr(model, "credential", None),
            model=getattr(model, "model", "unknown"),
            parameters=getattr(model, "parameters", None)
            or ChatModelBase.Parameters(),
            stream=getattr(model, "stream", True),
            context_size=getattr(model, "context_size", 32768),
        )
        self._model = model
        # AgentScope 2.0.6 consults ``agent.model.formatter`` before the
        # model call to validate incoming media blocks.  ChatModelBase does
        # not define that attribute itself, so transparent wrappers must
        # preserve the concrete provider model's formatter explicitly.
        formatter = getattr(model, "formatter", None)
        if formatter is not None:
            self.formatter = formatter
        self._provider_id = provider_id
        # Auto-compaction threshold (fraction of the window) for the UI, or
        # None when compaction is disabled/unknown.
        self._compact_threshold = compact_threshold

    @property
    def model_key(self) -> str:
        """Expose routing identity even without an outer retry wrapper."""
        return f"{self._provider_id}:{self.model}"

    @property
    def formatter(self) -> Any:
        """Expose the wrapped model's formatter to AgentScope."""
        return self._model.formatter

    @formatter.setter
    def formatter(self, value: Any) -> None:
        """Keep formatter updates synchronized with the wrapped model."""
        self._model.formatter = value

    def _record_usage(
        self,
        usage: ChatUsage | None,
        estimate: int = 0,
    ) -> None:
        """Enqueue a usage event synchronously — never blocks the caller."""
        if usage is None:
            return
        pt = max(int(getattr(usage, "input_tokens", 0) or 0), 0)
        ct = max(int(getattr(usage, "output_tokens", 0) or 0), 0)
        cache_read = max(
            int(getattr(usage, "cache_input_tokens", 0) or 0),
            0,
        )
        cache_write = max(
            int(
                getattr(usage, "cache_creation_input_tokens", 0) or 0,
            ),
            0,
        )
        if pt <= 0 and ct <= 0:
            return
        cache_observed, cache_eligible = _cache_usage_metrics(
            self._model,
            pt,
            cache_read,
            cache_write,
        )
        metadata = getattr(usage, f"metadata", None)
        if (
            isinstance(metadata, dict)
            and metadata.get(f"cache_usage_observed") is False
        ):
            cache_observed = False
            cache_eligible = 0
        if not cache_observed:
            cache_read = 0
            cache_write = 0
        if estimate > 0:
            # Anthropic reports cache reads/writes outside ``input_tokens``;
            # its real prompt is their sum. Elsewhere ``cache_eligible`` is
            # either the prompt itself or 0.
            calibration.record(
                self.model_key,
                estimate,
                max(pt, cache_eligible),
            )

        event = _UsageEvent(
            provider_id=self._provider_id,
            model_name=self.model,
            prompt_tokens=pt,
            completion_tokens=ct,
            date_str=date.today().isoformat(),
            now_iso=datetime.now(tz=timezone.utc).isoformat(
                timespec="seconds",
            ),
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            cache_eligible_input_tokens=cache_eligible,
            cache_observed=cache_observed,
            agent_id=_usage_agent_id(),
        )
        # Fire-and-forget: synchronous put_nowait, ~100 ns, no await needed.
        get_token_usage_manager().enqueue(event)

        # The context meter shows this value per request, so it must be the
        # full prompt the provider processed: Anthropic reports only the
        # uncached part in ``input_tokens`` and its cache read/write counters
        # separately, while OpenAI-style ``prompt_tokens`` already includes
        # cached tokens. It is computed on its own, not taken from the
        # cache-rate denominator, so the two metrics cannot drift apart.
        full_prompt_tokens = _full_prompt_tokens(
            self._model,
            pt,
            cache_read,
            cache_write,
        )
        counts = current_acp_turn_token_counts.get()
        if counts is not None:
            counts["input_tokens"] += (
                full_prompt_tokens - cache_read - cache_write
            )
            counts["output_tokens"] += ct
            counts["cached_read_tokens"] += cache_read
            counts["cached_write_tokens"] += cache_write

        usage_data = {
            "provider_id": self._provider_id,
            "model_name": self.model,
            "prompt_tokens": pt,
            "last_prompt_tokens": full_prompt_tokens,
            "completion_tokens": ct,
            "total_tokens": pt + ct,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "cache_eligible_input_tokens": cache_eligible,
            "cache_observed": cache_observed,
            "cache_hit_rate": (
                cache_read / cache_eligible * 100
                if cache_eligible > 0
                else None
            ),
            # Model window used as the denominator for message/summary usage.
            # Provider prompt tokens remain separate billing data.
            "context_size": int(getattr(self._model, "context_size", 0) or 0),
            # Auto-compaction threshold (fraction of the window) so the UI can
            # mark where context gets evicted. None = disabled/unknown.
            "compact_threshold": self._compact_threshold,
        }
        self._store_usage(usage_data)

    @classmethod
    def _usage_buffer(cls) -> dict[str, dict[str, Any]]:
        scoped = _scoped_usage.get()
        return cls._usage_by_session if scoped is None else scoped

    @classmethod
    def peek_usage_for_session(cls, session_id: str) -> dict[str, Any] | None:
        """Read the latest cumulative snapshot without consuming it."""
        return cls._usage_buffer().get(session_id)

    @classmethod
    def pop_usage_for_session(cls, session_id: str) -> dict[str, Any] | None:
        usage = cls._usage_buffer().pop(session_id, None)
        if usage is not None and set(usage) == {f"context_tokens"}:
            return None
        return usage

    def _store_usage(self, usage: dict[str, Any] | None) -> None:
        from ..app.agent_context import get_current_session_id

        session_id = get_current_session_id()
        if session_id and usage:
            record_session_tokens(session_id, int(usage[f"total_tokens"]))
            buffer = TokenRecordingModelWrapper._usage_buffer()
            previous = buffer.get(session_id)
            usage[f"context_tokens"] = (previous or {}).get(f"context_tokens")
            if _auxiliary_usage.get():
                for key in (
                    f"last_prompt_tokens",
                    f"context_tokens",
                    f"context_size",
                    f"compact_threshold",
                    f"provider_id",
                    f"model_name",
                ):
                    usage.pop(key, None)
                    if previous is not None and key in previous:
                        usage[key] = previous[key]
            if previous is None:
                buffer[session_id] = usage
                return
            for key in (
                "prompt_tokens",
                "completion_tokens",
                "cache_read_tokens",
                "cache_write_tokens",
                "cache_eligible_input_tokens",
            ):
                usage[key] = int(previous.get(key, 0) or 0) + int(
                    usage.get(key, 0) or 0,
                )
            usage["total_tokens"] = (
                usage["prompt_tokens"] + usage["completion_tokens"]
            )
            usage["cache_observed"] = bool(
                previous.get("cache_observed", False)
                or usage.get("cache_observed", False),
            )
            cache_eligible = usage["cache_eligible_input_tokens"]
            usage["cache_hit_rate"] = (
                usage["cache_read_tokens"] / cache_eligible * 100
                if cache_eligible > 0
                else None
            )
            buffer[session_id] = usage

    async def generate_structured_output(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        result = await self._model.generate_structured_output(*args, **kwargs)
        self._record_usage(safe_attr(result, "usage"))
        return result

    async def _estimate_prompt_tokens(
        self,
        messages: Any,
        tools: list[dict] | None,
    ) -> int:
        """Estimate the prompt the provider is about to tokenize.

        Calibration is best-effort: callers that hand over already-formatted
        wire dictionaries cannot be estimated here, so recording is skipped
        instead of failing the request.
        """
        if not isinstance(messages, list) or not messages:
            return 0
        try:
            return int(
                await self._model.count_tokens(
                    messages=messages,
                    tools=tools,
                ),
            )
        except Exception:  # noqa: BLE001 - calibration must not break calls
            return 0

    async def __call__(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: Literal["auto", "none", "required"] | str | None = None,
        **kwargs: Any,
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        # agentscope 2.0 routes structured output through
        # ``generate_structured_output`` instead of a ``__call__`` kwarg, and
        # provider SDKs (anthropic, openai) reject unknown kwargs. Drop the
        # 1.x ``structured_model`` if a caller still passes it.
        kwargs.pop("structured_model", None)

        # Fix: Omit tool_choice="auto" for vLLM compatibility
        # vLLM without --enable-auto-tool-choice will reject requests when
        # tool_choice="auto" is present, even if tools are provided.
        # By omitting tool_choice when it's "auto", we bypass the check
        # while keeping tools available for correct tool calling behavior.
        if tool_choice == "auto":
            tool_choice = None

        estimate = await self._estimate_prompt_tokens(messages, tools)
        result = await self._model(
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            **kwargs,
        )

        if isinstance(result, AsyncGenerator):
            return self._wrap_stream(result, estimate)
        self._record_usage(safe_attr(result, "usage"), estimate)
        return result

    async def _wrap_stream(
        self,
        stream: AsyncGenerator[ChatResponse, None],
        estimate: int = 0,
    ) -> AsyncGenerator[ChatResponse, None]:
        last_usage: ChatUsage | None = None
        try:
            async for chunk in stream:
                usage = safe_attr(chunk, "usage")
                if usage is not None:
                    last_usage = usage
                yield chunk
        finally:
            await stream.aclose()
            self._record_usage(last_usage, estimate)
