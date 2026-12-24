# -*- coding: utf-8 -*-
"""Static catalog of known model context windows (input tokens).

The compaction trigger scales with ``model.context_size``
(= ``ModelInfo.max_input_length``), but built-in provider catalogs never set
that field, so every model used to inherit the 128k default — a 1M-context
model compacted exactly like a 128k one. This table supplies real windows
for well-known model families; anything not listed keeps the default.

:func:`resolve_context_window` is the single resolution entry point — both
the compaction path (``Provider._get_context_size`` → ``model.context_size``)
and the display/usage path (``config.get_model_max_input_length``) go through
it, so what the UI reports and when compression fires can never diverge.
Precedence:

1. an explicit per-model ``max_input_length`` configured by the user;
2. context metadata auto-detected from the provider API;
3. a positive non-default ``max_input_length`` from provider/catalog data;
4. this pattern catalog (skipped for local-serving providers such as Ollama,
   the family's cloud window says nothing about a local ``num_ctx``);
5. :data:`DEFAULT_CONTEXT_WINDOW` (128k).

Values are deliberately CONSERVATIVE: a too-small window merely compacts
earlier, while a too-large one lets the live context grow past what the API
accepts and requests start failing. When a family's window varies by
snapshot, the safe lower documented bound is listed (e.g. ``claude-*`` is
200k — the 1M variant is an opt-in beta header the user can express via a
per-model override).

Matching is case-insensitive substring-at-a-word-boundary, so one entry
covers the same model across providers: ``qwen-long``,
``anthropic/claude-sonnet-4.5`` (OpenRouter), ``us.anthropic.claude-...``
(Bedrock) all resolve. The longest pattern wins, so a specific entry
(``claude-2``) beats its family catch-all (``claude``) regardless of the
order entries are written in.
"""

from __future__ import annotations

# The fallback window when nothing else resolves. Also the default of
# ``ModelInfo.max_input_length``. ``ModelInfo.max_input_length_configured``
# keeps an explicit user setting distinguishable from this default, including
# when the user intentionally chooses exactly 128k.
DEFAULT_CONTEXT_WINDOW = 128 * 1024

# Exact full-ID matches (case-insensitive) for newly added models whose
# windows should not rely on broad family prefixes that could misclassify
# unreleased or differently configured gateway snapshots.
_EXACT_CONTEXT_WINDOWS: dict[str, int] = {
    f"qwen4-max": 1_000_000,
    f"qwen4-35b-a3b": 1_000_000,
    f"gpt-6.3-astra": 1_050_000,
    f"gpt-6.2-sol": 1_050_000,
    f"gpt-6.2-astra": 1_050_000,
    f"gpt-6.1-sol": 1_050_000,
    f"gpt-6.1-terra": 1_050_000,
    f"gpt-6-astra": 1_050_000,
    f"gpt-6-luna": 1_050_000,
    f"gpt-6-sol": 1_050_000,
    f"minimax-m4": 1_000_000,
    f"minimax-m4-highspeed": 1_000_000,
    f"deepseek-v4-pro": 1_048_576,
    f"deepseek-flash": 1_048_576,
    f"doubao-seed-evolving": 1_048_576,
    f"doubao-seed-2-2-turbo-261215": 1_048_576,
    f"mimo-v2.6-pro": 1_048_576,
    f"mimo-v2.6-flash": 1_048_576,
    f"mimo-v2.6-pro-ultraspeed": 1_048_576,
}

# (pattern, max input tokens) — longest pattern wins (see _PATTERNS below).
_KNOWN_CONTEXT_WINDOWS: tuple[tuple[str, int], ...] = (
    # --- Qwen / DashScope --------------------------------------------------
    ("qwen-long", 10_000_000),
    ("qwen-flash", 1_000_000),
    ("qwen-turbo-latest", 1_000_000),
    ("qwen-turbo", 131_072),  # stable alias: snapshot windows vary
    ("qwen3.8", 1_000_000),
    ("qwen3.7-max", 1_000_000),
    ("qwen3.7-plus", 1_000_000),
    ("qwen3.6-plus", 1_000_000),
    ("qwen-plus-latest", 1_000_000),
    ("qwen-plus", 131_072),  # stable alias: snapshot windows vary
    ("qwen3-coder-plus", 1_000_000),
    ("qwen3-coder", 262_144),
    ("qwen3-max", 262_144),
    ("qwen-max", 131_072),
    ("qwq", 131_072),
    # --- Anthropic (200k standard; 1M sonnet is a beta-header opt-in) ------
    ("claude-instant", 100_000),  # legacy 100k models still served by
    ("claude-2", 100_000),  # some gateways/Bedrock
    ("claude", 200_000),
    # --- OpenAI -------------------------------------------------------------
    ("gpt-4.1", 1_047_576),
    ("gpt-5", 272_000),
    ("o4-mini", 200_000),
    ("o3", 200_000),
    # --- Google (1.5-pro is 2M; the rest of the family is 1M) --------------
    ("gemini-1.5-pro", 2_097_152),
    ("gemini", 1_048_576),
    # --- MiniMax (M3 is a 1M-context multimodal flagship; the M2.7 series
    #     is 204.8k. Legacy M2.5/M2.1/M2 keep the conservative default.) -----
    ("minimax-m3", 1_000_000),
    ("minimax-m2.7", 204_800),
    # --- Zhipu GLM (windows vary across generations: 4.5v is 64k, 4.6v is
    #     128k, 4.6/4.7/5/5.1 are 200k, and 5.2/5.3/5.4 are 1M) -------------
    (f"glm-5.4", 1_000_000),
    (f"glm-5.3", 1_000_000),
    (f"glm-5.2", 1_000_000),
    (f"glm-5.1", 200_000),
    (f"glm-5", 200_000),
    (f"glm-4.7", 200_000),
    (f"glm-4.6v", 128_000),
    (f"glm-4.6", 200_000),
    (f"glm-4.5v", 64_000),
    # --- Others -------------------------------------------------------------
    ("kimi-k3", 1_000_000),
    ("kimi-k2", 262_144),
    ("grok-4-fast", 2_000_000),
    ("grok-4", 256_000),
)


# Longest pattern first: a specific entry ("claude-2") always beats its
# family catch-all ("claude") no matter where it sits in the table above.
_PATTERNS: tuple[tuple[str, int], ...] = tuple(
    sorted(_KNOWN_CONTEXT_WINDOWS, key=lambda kv: len(kv[0]), reverse=True),
)


def _matches_at_boundary(model_id: str, pattern: str) -> bool:
    """True if ``pattern`` occurs in ``model_id`` at a word boundary.

    Boundary = start of string or preceded by a non-alphanumeric char, so
    ``o3`` matches ``o3-mini`` and ``openai/o3`` but not ``gpt-4o3x``.
    """
    i = model_id.find(pattern)
    while i != -1:
        if i == 0 or not model_id[i - 1].isalnum():
            return True
        i = model_id.find(pattern, i + 1)
    return False


def known_context_size(model_id: str) -> int | None:
    """The cataloged input-context window for ``model_id``, or None.

    None means "not in the table" — the caller falls back to
    :data:`DEFAULT_CONTEXT_WINDOW`.
    """
    normalized = (model_id or "").lower()
    if not normalized:
        return None
    if normalized in _EXACT_CONTEXT_WINDOWS:
        return _EXACT_CONTEXT_WINDOWS[normalized]
    for pattern, tokens in _PATTERNS:
        if _matches_at_boundary(normalized, pattern):
            return tokens
    return None


def resolve_context_window(
    model_id: str,
    *,
    configured: int | None = None,
    configured_is_explicit: bool = False,
    use_catalog: bool = True,
    auto_detected: int | None = None,
) -> int:
    """Resolve a model's input-context window by the canonical precedence.

    Resolution order is an explicit user value, API-detected metadata, a
    positive non-default provider value, the static pattern catalog when
    enabled, and finally :data:`DEFAULT_CONTEXT_WINDOW`. An explicit value
    equal to the default still wins. ``use_catalog`` should be false for
    local-serving providers whose actual runtime context is deployment
    specific.
    """
    if configured is not None and configured_is_explicit:
        return configured
    if auto_detected is not None and auto_detected > 0:
        return auto_detected
    if (
        configured is not None
        and configured > 0
        and configured != DEFAULT_CONTEXT_WINDOW
    ):
        return configured
    if use_catalog:
        known = known_context_size(model_id)
        if known is not None:
            return known
    return DEFAULT_CONTEXT_WINDOW
