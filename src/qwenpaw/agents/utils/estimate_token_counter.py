# -*- coding: utf-8 -*-
"""Estimated token counter implementation."""

import re


# Ranges whose characters real tokenizers spend roughly one token per
# character on — CJK ideographs, kana, and full-width punctuation. In
# UTF-8 these encode to 3 (BMP) or 4 (extension) bytes each, so a plain
# bytes/divisor heuristic dilutes them and underestimates CJK-heavy
# context several-fold (#9295).
_CJK_TOKEN_RE = re.compile(
    "[\u2e80-\u2eff\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf"
    "\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002a6df\uff00-\uffef]+",
)


# Standalone class — qwenpaw's context manager only calls
# ``await counter.count(text)``, so duck typing is enough; no base
# class needed.
class EstimatedTokenCounter:
    """Token counter that estimates tokens using character-based calculation.

    This is a lightweight approximation suitable for cases where exact token
    counting is not critical. For accurate counts, use tiktoken or the
    model's tokenizer directly.
    """

    def __init__(
        self,
        estimate_divisor: float = 4,
        cjk_token_factor: float = 1.0,
    ):
        """Initialize the estimated token counter.

        Args:
            estimate_divisor: The divisor for byte-to-token estimation of
                non-CJK content. Default 4 assumes roughly 4 bytes per
                token. Use 2-3 for Chinese/Japanese text, 4-5 for English.
            cjk_token_factor: Estimated tokens per CJK character
                (ideographs, kana, full-width punctuation). Real
                tokenizers spend about one token per such character, so
                they are counted directly instead of being diluted by the
                byte-based divisor.
        """
        if estimate_divisor <= 0:
            raise ValueError("estimate_divisor cannot be zero")
        if cjk_token_factor <= 0:
            raise ValueError("cjk_token_factor cannot be zero")
        self.estimate_divisor: float = estimate_divisor
        self.cjk_token_factor: float = cjk_token_factor

    async def count(self, text: str, **_kwargs) -> int:
        """Count tokens in the given messages.

        CJK characters are estimated at ``cjk_token_factor`` tokens each;
        the remaining bytes keep the byte-per-divisor heuristic, which is
        accurate for ASCII and preserves the old behaviour for other
        multibyte content such as emoji.

        Args:
            text: The text to count tokens.
            **kwargs: Additional arguments.

        Returns:
            Estimated number of tokens in all messages.
        """
        if not text:
            return 0
        encoded = text.encode("utf-8")
        cjk_matches = _CJK_TOKEN_RE.findall(text)
        if not cjk_matches:
            return int(len(encoded) / self.estimate_divisor + 0.5)
        cjk_bytes = sum(
            len(fragment.encode("utf-8")) for fragment in cjk_matches
        )
        cjk_tokens = sum(len(fragment) for fragment in cjk_matches)
        estimate = (
            len(encoded) - cjk_bytes
        ) / self.estimate_divisor + cjk_tokens * self.cjk_token_factor
        return int(estimate + 0.5)
