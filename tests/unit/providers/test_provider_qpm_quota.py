# -*- coding: utf-8 -*-
"""Requests-per-minute quotas shared by all models of one provider."""
# pylint: disable=protected-access
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from qwenpaw.agents import model_factory
from qwenpaw.app.routers.providers import (
    ProviderConfigRequest,
    configure_provider,
)
from qwenpaw.config.config import ModelSlotConfig
from qwenpaw.providers import rate_limiter
from qwenpaw.providers.openai_provider import OpenAIProvider
from qwenpaw.providers.provider import ModelInfo
from qwenpaw.providers.provider_catalog import PROVIDER_OPENROUTER
from qwenpaw.providers.provider_manager import ProviderManager
from qwenpaw.providers.rate_limiter import (
    LLMRateLimiter,
    get_provider_qpm_window,
)
from qwenpaw.providers.retry_chat_model import (
    RateLimitConfig,
    RetryChatModel,
    RetryConfig,
)

FREE = ModelInfo(id="vendor/a:free", name="A", is_free=True)
PAID = ModelInfo(id="vendor/b", name="B")


class _Clock:
    """Monotonic clock that only advances when the limiter sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture(autouse=True)
def _clean_registries():
    rate_limiter._limiters.clear()
    rate_limiter._provider_windows.clear()
    yield
    rate_limiter._limiters.clear()
    rate_limiter._provider_windows.clear()


@pytest.fixture(name="clock")
def _clock(monkeypatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(
        rate_limiter,
        "time",
        SimpleNamespace(monotonic=clock.monotonic),
    )
    monkeypatch.setattr(
        rate_limiter,
        "asyncio",
        SimpleNamespace(
            sleep=clock.sleep,
            Lock=asyncio.Lock,
            Semaphore=asyncio.Semaphore,
        ),
    )
    return clock


def _provider(**kwargs: Any) -> OpenAIProvider:
    return OpenAIProvider(id="Acme", name="Acme", **kwargs)


# -- which quota applies ----------------------------------------------------


def test_preset_covers_only_free_models() -> None:
    provider = _provider(free_tier_qpm=20)
    assert provider.qpm_quota(FREE) == ("acme:free", 20)
    assert provider.qpm_quota(PAID)[1] == 0
    assert provider.qpm_quota(None)[1] == 0


@pytest.mark.parametrize("limit", [0, 40])
def test_user_limit_replaces_preset_for_every_model(limit: int) -> None:
    provider = _provider(free_tier_qpm=20, max_qpm=limit)
    assert provider.qpm_quota(FREE) == ("acme", limit)
    assert provider.qpm_quota(PAID) == ("acme", limit)


def test_provider_without_preset_has_no_limit() -> None:
    assert _provider().qpm_quota(FREE)[1] == 0


def test_openrouter_ships_documented_free_limit() -> None:
    assert PROVIDER_OPENROUTER.free_tier_qpm == 20
    assert PROVIDER_OPENROUTER.max_qpm is None


# -- shared window ----------------------------------------------------------


async def test_models_share_one_provider_window(clock: _Clock) -> None:
    first, second = LLMRateLimiter(max_qpm=600), LLMRateLimiter(max_qpm=600)
    window = get_provider_qpm_window("acme", 2)

    await first.acquire(window)
    await second.acquire(window)
    assert not clock.sleeps

    await first.acquire(window)
    assert sum(clock.sleeps) == pytest.approx(60.05)


async def test_providers_do_not_share_windows(clock: _Clock) -> None:
    limiter = LLMRateLimiter()
    await limiter.acquire(get_provider_qpm_window("a", 1))
    await limiter.acquire(get_provider_qpm_window("b", 1))
    assert not clock.sleeps


async def test_waiting_for_provider_does_not_claim_model_slot(
    clock: _Clock,
) -> None:
    limiter = LLMRateLimiter(max_qpm=600)
    window = get_provider_qpm_window("acme", 1)
    assert window is not None
    window.request_times.append(clock.now)

    await limiter.acquire(window)

    # The only model slot is the one claimed after the wait.
    assert list(limiter._request_times) == [clock.now]


async def test_stricter_model_limit_still_applies(clock: _Clock) -> None:
    limiter = LLMRateLimiter(max_qpm=1)
    window = get_provider_qpm_window("acme", 100)
    await limiter.acquire(window)
    await limiter.acquire(window)
    assert sum(clock.sleeps) == pytest.approx(60.05)


async def test_concurrent_callers_never_exceed_provider_limit(
    clock: _Clock,
) -> None:
    window = get_provider_qpm_window("acme", 3)
    assert window is not None
    claimed: list[float] = []

    async def call() -> None:
        await LLMRateLimiter(max_qpm=600).acquire(window)
        claimed.append(clock.now)

    await asyncio.gather(*(call() for _ in range(10)))

    assert len(claimed) == 10
    for start in claimed:
        assert sum(start <= at < start + 60 for at in claimed) <= 3


async def test_changed_limit_keeps_counted_requests(clock: _Clock) -> None:
    limiter = LLMRateLimiter()
    for _ in range(4):
        await limiter_acquire(limiter, 10)
        clock.now += 10
    clock.sleeps.clear()

    # Lowered to 2: requests at +0, +10 and +20 must all expire first.
    await limiter_acquire(limiter, 2)
    assert sum(clock.sleeps) == pytest.approx(40.05)


async def limiter_acquire(limiter: LLMRateLimiter, max_qpm: int) -> None:
    await limiter.acquire(get_provider_qpm_window("acme", max_qpm))
    limiter.release()


def test_disabled_limit_has_no_window() -> None:
    assert get_provider_qpm_window("acme", 0) is None
    assert get_provider_qpm_window("", 20) is None


# -- wiring -----------------------------------------------------------------


class _Model:
    stream = False
    context_size = 32768
    parameters = None
    credential = None
    formatter = None
    _provider_id = "acme"

    def __init__(self, name: str, failures: int = 0) -> None:
        self.model = name
        self.failures = failures

    async def __call__(self, *_args: Any, **_kwargs: Any) -> str:
        if self.failures:
            self.failures -= 1
            error = RuntimeError("rate limited")
            error.status_code = 429  # type: ignore[attr-defined]
            raise error
        return "ok"


async def test_every_attempt_counts_against_provider_quota(
    clock: _Clock,
) -> None:
    config = RateLimitConfig(
        pause_seconds=1.0,
        jitter_range=0.0,
        provider_max_qpm=50,
        provider_scope="acme",
    )
    retry = RetryConfig(
        enabled=True,
        max_retries=1,
        backoff_base=0.1,
        backoff_cap=0.5,
    )
    for model in (_Model("a", failures=1), _Model("b")):
        wrapped = RetryChatModel(
            model,  # type: ignore[arg-type]
            retry_config=retry,
            rate_limit_config=config,
        )
        assert await wrapped(messages=[]) == "ok"

    window = rate_limiter._provider_windows["acme"]
    assert len(window.request_times) == 3
    assert clock.sleeps == [pytest.approx(1.0)]


def test_primary_and_fallback_use_their_own_provider_quota() -> None:
    primary = _provider(max_qpm=30, models=[PAID])
    fallback = OpenAIProvider(
        id="other",
        name="Other",
        free_tier_qpm=20,
        models=[FREE],
    )
    providers = {"Acme": primary, "other": fallback}
    settings = model_factory._AgentModelSettings(
        model_slot=ModelSlotConfig(provider_id="Acme", model=PAID.id),
        fallback_enabled=True,
        fallback_slots=[ModelSlotConfig(provider_id="other", model=FREE.id)],
        rate_limit_config=RateLimitConfig(max_qpm=77),
    )
    with (
        patch.object(
            model_factory,
            "_load_agent_model_settings",
            return_value=settings,
        ),
        patch.object(
            model_factory.ProviderManager,
            "get_instance",
            return_value=SimpleNamespace(get_provider=providers.get),
        ),
        patch.object(
            model_factory,
            "RetryChatModel",
            wraps=RetryChatModel,
        ) as retry_model,
    ):
        model_factory.create_model_and_formatter(agent_id="agent")

    configs = [
        call.kwargs["rate_limit_config"] for call in retry_model.call_args_list
    ]
    assert [
        (c.provider_scope, c.provider_max_qpm, c.max_qpm) for c in configs
    ] == [("acme", 30, 77), ("other:free", 20, 77)]


# -- configuration ----------------------------------------------------------


@pytest.fixture(name="secret_dir")
def _secret_dir(monkeypatch, tmp_path):
    path = tmp_path / ".qwenpaw.secret"
    monkeypatch.setattr(
        "qwenpaw.providers.provider_manager.SECRET_DIR",
        path,
    )
    return path


async def _configure(manager: ProviderManager, body: dict) -> Any:
    return await configure_provider(
        background_tasks=SimpleNamespace(  # type: ignore[arg-type]
            add_task=lambda *a, **k: None,
        ),
        manager=manager,
        provider_id="openrouter",
        body=ProviderConfigRequest(auto_discover=False, **body),
    )


# pylint: disable-next=unused-argument
async def test_limit_is_saved_kept_and_reset(secret_dir) -> None:
    manager = ProviderManager()
    info = await _configure(manager, {"max_qpm": 0})
    assert (info.max_qpm, info.free_tier_qpm) == (0, 20)

    # Clients that do not know the field leave it alone.
    await _configure(manager, {"api_key": "sk-or-v1-x"})
    restored = ProviderManager().get_provider("openrouter")
    assert restored is not None
    assert restored.max_qpm == 0
    assert restored.free_tier_qpm == 20

    await _configure(manager, {"max_qpm": None})
    restored = ProviderManager().get_provider("openrouter")
    assert restored is not None
    assert restored.max_qpm is None


def test_inactive_plugin_provider_limit_can_be_reset(secret_dir) -> None:
    manager = ProviderManager()
    path = secret_dir / "providers" / "plugin" / "offline.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": "offline", "name": "Offline"}))

    saved = manager.update_saved_plugin_provider("offline", {"max_qpm": 15})
    assert saved is not None and saved.max_qpm == 15
    saved = manager.update_saved_plugin_provider("offline", {"name": "Kept"})
    assert saved is not None and saved.max_qpm == 15
    saved = manager.update_saved_plugin_provider("offline", {"max_qpm": None})
    assert saved is not None and saved.max_qpm is None


def test_negative_limit_is_rejected() -> None:
    with pytest.raises(ValueError):
        ProviderConfigRequest(max_qpm=-1)
