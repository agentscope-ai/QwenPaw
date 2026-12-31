# -*- coding: utf-8 -*-
"""Cross-model fallback wrapper for transient pre-output failures."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token
from typing import Any, AsyncGenerator

from agentscope.model import ChatModelBase
from agentscope.model._model_response import ChatResponse

from .model_cooldown import (
    CooldownPolicy,
    cooldown_failure_seq,
    cooldown_remaining,
    is_on_cooldown,
    model_cooldown_key,
    provider_cooldown_epoch,
    record_model_failure,
    record_model_success,
)
from .model_error_policy import (
    ModelErrorDecision,
    classify_model_error,
)
from .model_info import ModelInfo
from .stream_progress import has_meaningful_stream_content

logger = logging.getLogger(__name__)

_FALLBACK_NOTICE_SINK: ContextVar[dict[str, Any] | None] = ContextVar(
    "qwenpaw_fallback_notice_sink",
    default=None,
)


def install_fallback_notice_sink() -> dict[str, Any]:
    """Install a per-request sink for model-fallback transparency data.

    The pinned agentscope release drops ``ChatResponse.metadata`` when
    converting model output into agent events, so annotating responses
    alone never reaches the Console or channel notifiers.  The reply
    loop installs this sink before iterating events (same task context
    as the model call); ``FallbackChatModel`` publishes each fallback
    into it, and the agent re-attaches the data onto outgoing events.
    """
    sink: dict[str, Any] = {"events": [], "actual_model": None}
    _FALLBACK_NOTICE_SINK.set(sink)
    return sink


def get_fallback_notice_sink() -> dict[str, Any] | None:
    """Return the current request's fallback sink, if installed."""
    return _FALLBACK_NOTICE_SINK.get()


def get_model_identity(model: ChatModelBase) -> tuple[str, str]:
    """Resolve identity for retry, fallback, and token-recording wrappers."""
    key = str(getattr(model, "model_key", "") or "")
    name = str(getattr(model, "model", "unknown") or "unknown")
    if ":" not in key:
        provider_id = str(getattr(model, "_provider_id", "") or "")
        return provider_id, key or name
    provider_id, model_id = key.split(":", maxsplit=1)
    return provider_id, model_id


class FallbackChatModel(ChatModelBase):
    """Try configured models in order before any response becomes visible.

    Cooling candidates move to the back of the per-request plan rather than
    dropping out, so cooldown reorders attempts without reducing availability.
    """

    def __init__(
        self,
        models: list[ChatModelBase],
        *,
        fallback_on_any_error: bool = False,
        cooldown: CooldownPolicy | None = None,
    ) -> None:
        """Wrap an ordered candidate chain (``cooldown=None`` enables defaults)."""
        if not models:
            raise ValueError("FallbackChatModel requires at least one model")
        primary = models[0]
        self._active_model_var: ContextVar[ChatModelBase | None] = ContextVar(
            f"fallback_active_model_{id(self)}",
            default=None,
        )
        self._default_model = getattr(primary, "model", "unknown")
        self._default_context_size = getattr(
            primary,
            "context_size",
            32_768,
        )
        self._models = models
        self._fallback_on_any_error = fallback_on_any_error
        self._cooldown = cooldown or CooldownPolicy()
        self._cooldown_keys: tuple[str | None, ...] = tuple(
            self._key_for(model) for model in models
        )
        # Prefer the epoch bound to each candidate's provider snapshot.
        self._cooldown_epochs = self._snapshot_cooldown_epochs(
            models,
            self._cooldown_keys,
        )
        self._thinking_omit_ids: set[str] = set()
        super().__init__(
            credential=getattr(primary, "credential", None),
            model=getattr(primary, "model", "unknown"),
            parameters=getattr(primary, "parameters", None)
            or ChatModelBase.Parameters(),
            stream=getattr(primary, "stream", True),
            context_size=getattr(primary, "context_size", 32_768),
        )

    def without_models(
        self,
        identities: set[tuple[str, str]],
    ) -> ChatModelBase | None:
        """Copy a fallback tree without excluded models, retaining policies."""
        candidates = []
        for model in self._models:
            if isinstance(model, FallbackChatModel):
                candidate = model.without_models(identities)
                if candidate is not None:
                    candidates.append(candidate)
            elif get_model_identity(model) not in identities:
                candidates.append(model)
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        filtered = FallbackChatModel(
            candidates,
            fallback_on_any_error=self._fallback_on_any_error,
            cooldown=self._cooldown,
        )
        # Filtering reuses the original candidates, not new connections.
        for key in filtered._cooldown_epochs:
            if key in self._cooldown_epochs:
                filtered._cooldown_epochs[key] = self._cooldown_epochs[key]
        return filtered

    def inherit_cooldown_epoch(
        self,
        candidate: ChatModelBase,
        source: FallbackChatModel,
    ) -> None:
        """Keep a reused leaf's connection epoch after deduplication."""
        key = self._key_for(candidate)
        if key is not None and key in source._cooldown_epochs:
            self._cooldown_epochs[key] = source._cooldown_epochs[key]

    @property
    def _active_model(self) -> ChatModelBase:
        """Return the active request model, or the next planned start model."""
        active = self._active_model_var.get()
        if active is not None:
            return active
        return self._models[self._request_plan()[0]]

    @_active_model.setter
    def _active_model(self, model: ChatModelBase) -> None:
        self._active_model_var.set(model)

    @property
    def _inner(self) -> ChatModelBase:
        """Expose the request-local active model for wrapper traversal."""
        return self._active_model

    @_inner.setter
    def _inner(self, model: ChatModelBase) -> None:
        self._active_model = model

    @property
    def formatter(self) -> Any:
        """Expose the serving or next-start model's formatter to AgentScope.

        AgentScope reads media support and formats messages off the
        outermost model, which is this class once fallbacks are
        configured.  ``ChatModelBase`` defines no formatter of its own, so
        without this forwarding the attribute lookup raises.
        """
        return self._active_model.formatter

    @formatter.setter
    def formatter(self, value: Any) -> None:
        """Route formatter installs down to the serving model."""
        self._active_model.formatter = value

    @property
    def model(self) -> str:
        """Return the current request's or next planned start model name."""
        return str(getattr(self._active_model, f"model", self._default_model))

    @model.setter
    def model(self, value: str) -> None:
        self._default_model = value

    @property
    def context_size(self) -> int:
        """Return the active or planned start window, capped at the primary's.

        Capping at the primary's window prevents a larger fallback from
        leaving an oversized history once cooldown ends, because context
        overflow does not engage fallback.
        """
        size = int(
            getattr(
                self._active_model,
                f"context_size",
                self._default_context_size,
            ),
        )
        return min(size, self._default_context_size)

    @context_size.setter
    def context_size(self, value: int) -> None:
        self._default_context_size = value

    def _activate_model(self, model: ChatModelBase) -> None:
        """Expose routing metadata from the model handling the request."""
        self._active_model = model
        self._apply_thinking_omit_ids(model)

    @staticmethod
    def _set_model_thinking_omit_ids(
        model: ChatModelBase,
        block_ids: set[str],
    ) -> bool:
        """Apply omission state to one candidate's concrete formatter."""
        formatter = getattr(model, "formatter", None)
        if formatter is None:
            return False
        setter = getattr(formatter, "set_thinking_omit_ids", None)
        if callable(setter):
            return bool(setter(set(block_ids)))
        setattr(formatter, "_qwenpaw_omit_thinking_ids", set(block_ids))
        return True

    def _apply_thinking_omit_ids(self, model: ChatModelBase) -> bool:
        """Apply the current request-time omission state to one candidate."""
        return self._set_model_thinking_omit_ids(
            model,
            self._thinking_omit_ids,
        )

    def set_thinking_omit_ids(self, block_ids: set[str]) -> bool:
        """Persist omissions and apply them to the currently visible model."""
        self._thinking_omit_ids = {str(item) for item in block_ids}
        return self._apply_thinking_omit_ids(self._active_model)

    @staticmethod
    def _key_for(model: ChatModelBase) -> str | None:
        """Return the cooldown key for a leaf candidate, or None if nested."""
        if isinstance(model, FallbackChatModel):
            return None
        return model_cooldown_key(*get_model_identity(model))

    def _is_candidate_cooling(
        self,
        model: ChatModelBase,
        key: str | None,
    ) -> bool:
        """Return whether a leaf or nested candidate has no ready leaves."""
        if isinstance(model, FallbackChatModel):
            return model._is_all_cooling()
        return key is not None and is_on_cooldown(key, self._cooldown)

    def _is_all_cooling(self) -> bool:
        """Return whether every candidate in this chain is cooling down."""
        if not self._cooldown.is_active:
            return False
        return all(
            self._is_candidate_cooling(model, key)
            for model, key in zip(self._models, self._cooldown_keys)
        )

    def _request_plan(self) -> tuple[int, ...]:
        """Return candidate indexes: healthy first, cooling as last resort."""
        if not self._cooldown.is_active:
            return tuple(range(len(self._models)))
        ready: list[int] = []
        cooling: list[int] = []
        for index, (model, key) in enumerate(
            zip(self._models, self._cooldown_keys),
        ):
            if self._is_candidate_cooling(model, key):
                cooling.append(index)
            else:
                ready.append(index)
        return tuple(ready) + tuple(cooling)

    @staticmethod
    def _snapshot_cooldown_epochs(
        models: list[ChatModelBase],
        keys: tuple[str | None, ...],
    ) -> dict[str, int]:
        """Resolve each leaf candidate's bound or current cooldown epoch."""
        epochs: dict[str, int] = {}
        for model, key in zip(models, keys):
            if key is None:
                continue
            bound = getattr(model, f"_cooldown_epoch", None)
            epochs[key] = (
                bound
                if isinstance(bound, int)
                else provider_cooldown_epoch(key.partition(f":")[0])
            )
        return epochs

    def _record_failure(
        self,
        index: int,
        error: Exception | ModelErrorDecision,
    ) -> None:
        """Cool down a leaf candidate after an eligible failure."""
        key = self._cooldown_keys[index]
        if key is None:
            return
        record_model_failure(
            key,
            error,
            self._cooldown,
            snapshot=self._cooldown_epochs,
        )

    def _record_success(
        self,
        index: int,
        attempt_seq: int | None = None,
    ) -> None:
        """Record the serving leaf even when cooldown tracking is disabled."""
        key = self._cooldown_keys[index]
        if key is None:
            return
        sink = get_fallback_notice_sink()
        if sink is not None and f"served_formatter" in sink:
            sink[f"served_formatter"] = getattr(
                self._models[index],
                f"formatter",
                None,
            )
        if not self._cooldown.is_active:
            return
        record_model_success(
            key,
            snapshot=self._cooldown_epochs,
            max_failure_seq=attempt_seq,
        )

    def _begin_request(self) -> tuple[Token, tuple[int, ...]]:
        """Plan this request and snapshot the pre-request active model."""
        plan = self._request_plan()
        token = self._active_model_var.set(self._models[plan[0]])
        return token, plan

    def _end_request(self, token: Token) -> None:
        """Clear the per-request active model override back to ``None``.

        Explicitly clears after ``reset(token)`` because out-of-order close
        of an abandoned stream silently restores a stale snapshot.
        """
        try:
            self._active_model_var.reset(token)
        except ValueError:
            pass
        if self._active_model_var.get() is not None:
            self._active_model_var.set(None)

    @property
    def model_key(self) -> str:
        """Return the key for the model handling the current request."""
        key = getattr(self._active_model, "model_key", None)
        name = getattr(self._active_model, "model", None)
        return str(key or name or self.model)

    @property
    def display_name(self) -> str | None:
        """Return the active or planned model's display name."""
        return getattr(self._active_model, f"display_name", None)

    @property
    def resolved_model_info(self) -> ModelInfo | None:
        """Return the active or planned model's capabilities."""
        return getattr(self._active_model, f"resolved_model_info", None)

    async def _invoke_with_fallback(
        self,
        invoke: Callable[[ChatModelBase], Awaitable[Any]],
        *,
        stream_args: tuple[tuple[Any, ...], dict[str, Any]] | None = None,
    ) -> Any:
        """Run *invoke* across the request plan with fallback and cooldown."""
        errors: dict[int, Exception] = {}
        fallback_events: list[dict[str, str]] = []
        # Recovery retries share the sink with earlier successful calls.
        sink = get_fallback_notice_sink()
        if sink is not None:
            event_count = len(sink[f"events"])
            previous_model = sink[f"actual_model"]

        def restore_notices() -> None:
            if sink is not None:
                del sink[f"events"][event_count:]
                sink[f"actual_model"] = previous_model

        token: Token | None
        token, plan = self._begin_request()
        try:
            self._seed_cooldown_event(plan, fallback_events)
            for position, index in enumerate(plan):
                model = self._models[index]
                self._activate_model(model)
                attempt_seq = cooldown_failure_seq()
                try:
                    response = await invoke(model)
                except Exception as exc:
                    errors[index] = exc
                    decision = classify_model_error(exc)
                    if not self._can_try_next(position, plan, decision):
                        selected = self._finish_failed_attempt(
                            index,
                            errors,
                            exc,
                            decision,
                        )
                        if selected is exc:
                            raise
                        raise selected
                    fallback_events.append(
                        self._record_fallback(
                            index,
                            plan[position + 1],
                            exc,
                            decision,
                        ),
                    )
                    continue
                if stream_args is not None and isinstance(
                    response,
                    AsyncGenerator,
                ):
                    stream_token = token
                    assert stream_token is not None
                    token = None  # the stream wrapper owns the reset now
                    return self._consume_with_fallback(
                        response,
                        position,
                        plan,
                        stream_args[0],
                        stream_args[1],
                        fallback_events,
                        stream_token,
                        errors,
                        attempt_seq,
                        restore_notices,
                    )
                self._record_success(index, attempt_seq)
                return self._annotate_response(
                    response,
                    fallback_events,
                    model,
                )
            raise AssertionError(f"Unreachable fallback loop exit")
        except Exception:
            restore_notices()
            raise
        finally:
            if token is not None:
                self._end_request(token)

    async def __call__(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> ChatResponse | AsyncGenerator[ChatResponse, None]:
        return await self._invoke_with_fallback(
            lambda model: model(*args, **kwargs),
            stream_args=(args, kwargs),
        )

    async def _consume_with_fallback(
        self,
        stream: AsyncGenerator[ChatResponse, None],
        position: int,
        plan: tuple[int, ...],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        fallback_events: list[dict[str, str]],
        reset_token: Token,
        errors: dict[int, Exception],
        attempt_seq: int,
        restore_notices: Callable[[], None],
    ) -> AsyncGenerator[ChatResponse, None]:
        emitted = False
        try:
            current = stream
            current_position = position
            current_index = plan[position]
            current_model = self._models[current_index]
            current_attempt_seq = attempt_seq
            while True:
                fallback_error: Exception | None = None
                fallback_decision: ModelErrorDecision | None = None
                try:
                    async for chunk in current:
                        emitted = emitted or has_meaningful_stream_content(
                            chunk.content,
                        )
                        yield self._annotate_response(
                            chunk,
                            fallback_events,
                            current_model,
                        )
                        fallback_events = []
                    self._record_success(current_index, current_attempt_seq)
                    return
                except Exception as exc:
                    if emitted:
                        raise
                    errors[current_index] = exc
                    decision = classify_model_error(exc)
                    if not self._can_try_next(
                        current_position,
                        plan,
                        decision,
                    ):
                        selected = self._finish_failed_attempt(
                            current_index,
                            errors,
                            exc,
                            decision,
                        )
                        if selected is exc:
                            raise
                        raise selected
                    fallback_error = exc
                    fallback_decision = decision
                finally:
                    await current.aclose()
                assert fallback_error is not None
                assert fallback_decision is not None
                (
                    response,
                    current_position,
                    current_attempt_seq,
                ) = await self._start_fallback(
                    current_position,
                    plan,
                    fallback_error,
                    fallback_decision,
                    args,
                    kwargs,
                    fallback_events,
                    errors,
                )
                current_index = plan[current_position]
                current_model = self._models[current_index]
                if not isinstance(response, AsyncGenerator):
                    self._record_success(current_index, current_attempt_seq)
                    yield self._annotate_response(
                        response,
                        fallback_events,
                        current_model,
                    )
                    return
                current = response
        except Exception:
            if not emitted:
                restore_notices()
            raise
        finally:
            self._end_request(reset_token)

    async def _start_fallback(
        self,
        current_position: int,
        plan: tuple[int, ...],
        error: Exception,
        decision: ModelErrorDecision,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        fallback_events: list[dict[str, str]],
        errors: dict[int, Exception],
    ) -> tuple[ChatResponse | AsyncGenerator[ChatResponse, None], int, int]:
        """Start the next usable fallback, skipping pre-stream failures."""
        last_error = error
        last_decision = decision
        for next_position in range(current_position + 1, len(plan)):
            current_index = plan[next_position - 1]
            next_index = plan[next_position]
            next_model = self._models[next_index]
            fallback_events.append(
                self._record_fallback(
                    current_index,
                    next_index,
                    last_error,
                    last_decision,
                ),
            )
            self._activate_model(next_model)
            attempt_seq = cooldown_failure_seq()
            try:
                return (
                    await next_model(*args, **kwargs),
                    next_position,
                    attempt_seq,
                )
            except Exception as exc:
                last_error = exc
                last_decision = classify_model_error(exc)
                errors[next_index] = exc
                if not self._can_try_next(next_position, plan, last_decision):
                    selected = self._finish_failed_attempt(
                        next_index,
                        errors,
                        exc,
                        last_decision,
                    )
                    if selected is exc:
                        raise
                    raise selected
        raise AssertionError(f"Unreachable fallback loop exit")

    def _finish_failed_attempt(
        self,
        index: int,
        errors: dict[int, Exception],
        exc: Exception,
        decision: ModelErrorDecision,
    ) -> Exception:
        """Record terminal candidate health and select the error to raise."""
        if not self._allows_fallback(index, decision):
            return exc
        self._record_failure(index, decision)
        # Every earlier hop was fallback-eligible, so configured order ends
        # on the highest-indexed attempted candidate.
        return errors[max(errors)]

    def _allows_fallback(
        self,
        index: int,
        decision: ModelErrorDecision,
    ) -> bool:
        """Return whether *decision* on candidate *index* permits skipping."""
        # Only the configured primary's error class gates fallback; secondary
        # candidates never block healthy models behind them, regardless of
        # where cooldown placed them in the plan.
        return (
            self._fallback_on_any_error
            or index > 0
            or decision.fallback_eligible
        )

    def _can_try_next(
        self,
        position: int,
        plan: tuple[int, ...],
        decision: ModelErrorDecision,
    ) -> bool:
        return position + 1 < len(plan) and self._allows_fallback(
            plan[position],
            decision,
        )

    def _record_fallback(
        self,
        current_index: int,
        following_index: int,
        exc: Exception,
        decision: ModelErrorDecision,
    ) -> dict[str, str]:
        """Log one hop, cool the skipped model, and publish the hop."""
        current = self._models[current_index]
        following = self._models[following_index]
        self._log_fallback(current, following, exc)
        self._record_failure(current_index, decision)
        event = self._event(current, following, decision.kind)
        self._publish_fallback(event, following)
        return event

    def _seed_cooldown_event(
        self,
        plan: tuple[int, ...],
        fallback_events: list[dict[str, str]],
    ) -> None:
        """Publish a notice when cooldown starts the request on a fallback."""
        if plan[0] == 0:
            return
        primary = self._models[0]
        following = self._models[plan[0]]
        primary_key = self._cooldown_keys[0]
        following_key = self._cooldown_keys[plan[0]] or model_cooldown_key(
            *get_model_identity(following),
        )
        if primary_key is None:
            logger.info(
                f"All models in the primary chain are cooling down; "
                f"starting from %s",
                following_key,
            )
        else:
            logger.info(
                f"Primary model %s is cooling down (%.1fs left); "
                f"starting from %s",
                primary_key,
                cooldown_remaining(primary_key, self._cooldown),
                following_key,
            )
        event = self._event(primary, following, f"cooldown")
        self._publish_fallback(event, following)
        fallback_events.append(event)

    def _publish_fallback(
        self,
        event: dict[str, str],
        following: ChatModelBase,
    ) -> None:
        """Publish one hop to the per-request notice sink."""
        sink = _FALLBACK_NOTICE_SINK.get()
        if sink is None:
            return
        sink["events"].append(dict(event))
        sink["actual_model"] = self._actual_model_dict(following)

    @staticmethod
    def _event(
        current: ChatModelBase,
        following: ChatModelBase,
        reason_kind: str,
    ) -> dict[str, str]:
        from_provider_id, from_model_id = get_model_identity(current)
        to_provider_id, to_model_id = get_model_identity(following)
        return {
            f"type": f"model_fallback",
            f"from_provider_id": from_provider_id,
            f"from_model_id": from_model_id,
            f"to_provider_id": to_provider_id,
            f"to_model_id": to_model_id,
            f"reason_kind": reason_kind,
        }

    @staticmethod
    def _actual_model_dict(active_model: ChatModelBase) -> dict[str, Any]:
        provider_id, model_id = get_model_identity(active_model)
        return {
            "provider_id": provider_id,
            "model_id": model_id,
            "context_size": getattr(
                active_model,
                "context_size",
                32_768,
            ),
        }

    @staticmethod
    def _annotate_response(
        response: ChatResponse,
        events: list[dict[str, str]],
        active_model: ChatModelBase | None = None,
    ) -> ChatResponse:
        if not events and active_model is None:
            return response
        metadata = dict(getattr(response, "metadata", None) or {})
        nested = isinstance(active_model, FallbackChatModel)
        if events:
            inner_events = (
                metadata.get("qwenpaw_model_fallbacks", []) if nested else []
            )
            metadata["qwenpaw_model_fallbacks"] = [*events, *inner_events]
        if active_model is not None and not (
            nested and "qwenpaw_actual_model" in metadata
        ):
            metadata[
                "qwenpaw_actual_model"
            ] = FallbackChatModel._actual_model_dict(active_model)
        response.metadata = metadata
        return response

    @staticmethod
    def _log_fallback(
        current: ChatModelBase,
        following: ChatModelBase,
        exc: Exception,
    ) -> None:
        logger.warning(
            "Model %s failed before output; falling back to %s: %s",
            getattr(current, "model", "unknown"),
            getattr(following, "model", "unknown"),
            exc,
        )

    async def generate_structured_output(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        return await self._invoke_with_fallback(
            lambda model: model.generate_structured_output(*args, **kwargs),
        )
