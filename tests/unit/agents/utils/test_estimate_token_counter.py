# -*- coding: utf-8 -*-
"""Tests for qwenpaw.agents.utils.estimate_token_counter."""
# pylint: disable=protected-access

import pytest

from qwenpaw.agents.utils.estimate_token_counter import (
    EstimatedTokenCounter,
)


class TestEstimatedTokenCounterInit:
    """Tests for EstimatedTokenCounter.__init__."""

    def test_default_divisor(self):
        counter = EstimatedTokenCounter()
        assert counter.estimate_divisor == 4.0

    def test_custom_divisor(self):
        counter = EstimatedTokenCounter(estimate_divisor=2.0)
        assert counter.estimate_divisor == 2.0

    def test_zero_divisor_raises(self):
        with pytest.raises(ValueError, match="cannot be zero"):
            EstimatedTokenCounter(estimate_divisor=0)

    def test_negative_divisor_raises(self):
        with pytest.raises(ValueError, match="cannot be zero"):
            EstimatedTokenCounter(estimate_divisor=-1)


class TestEstimatedTokenCounterCount:
    """Tests for EstimatedTokenCounter.count."""

    @pytest.mark.asyncio
    async def test_empty_string(self):
        counter = EstimatedTokenCounter()
        result = await counter.count("")
        assert result == 0

    @pytest.mark.asyncio
    async def test_ascii_text(self):
        counter = EstimatedTokenCounter(estimate_divisor=4)
        # "hello" = 5 bytes / 4 = 1.25 -> round(1.25) = 1
        result = await counter.count("hello")
        assert result == 1

    @pytest.mark.asyncio
    async def test_longer_text(self):
        counter = EstimatedTokenCounter(estimate_divisor=4)
        # 16 bytes / 4 = 4.0 -> round(4.0) = 4
        result = await counter.count("a" * 16)
        assert result == 4

    @pytest.mark.asyncio
    async def test_chinese_text_counts_per_character(self):
        """CJK characters are counted at the CJK factor, not diluted by
        their 3-byte UTF-8 encoding through the byte divisor (#9295)."""
        counter = EstimatedTokenCounter(estimate_divisor=2)
        text = "你好"
        result = await counter.count(text)
        assert result == 2

    @pytest.mark.asyncio
    async def test_cjk_factor_scales_the_estimate(self):
        text = "你好世界"
        counter_f1 = EstimatedTokenCounter(cjk_token_factor=1.0)
        counter_f2 = EstimatedTokenCounter(cjk_token_factor=2.0)
        assert await counter_f1.count(text) == 4
        assert await counter_f2.count(text) == 8

    @pytest.mark.asyncio
    async def test_mixed_cjk_ascii_uses_byte_partition(self):
        counter = EstimatedTokenCounter(estimate_divisor=4)
        # 4 ASCII bytes / 4 = 1 token, plus 2 CJK chars at factor 1.
        text = "abcd你好"
        result = await counter.count(text)
        assert result == 3

    @pytest.mark.asyncio
    async def test_non_cjk_multibyte_keeps_byte_heuristic(self):
        """Emoji and other non-CJK multibyte content keeps the original
        byte-per-divisor accounting."""
        counter = EstimatedTokenCounter(estimate_divisor=4)
        text = "\U0001F600"  # one emoji, 4 UTF-8 bytes
        result = await counter.count(text)
        assert result == 1

    @pytest.mark.asyncio
    async def test_full_width_punctuation_counts_as_cjk(self):
        counter = EstimatedTokenCounter(estimate_divisor=4)
        # U+FF0C full-width comma sits in the CJK ranges.
        result = await counter.count("，")
        assert result == 1

    @pytest.mark.asyncio
    async def test_zero_cjk_factor_raises(self):
        with pytest.raises(ValueError, match="cannot be zero"):
            EstimatedTokenCounter(cjk_token_factor=0)

    @pytest.mark.asyncio
    async def test_custom_divisor_affects_count(self):
        text = "test text here"
        counter_d4 = EstimatedTokenCounter(estimate_divisor=4)
        counter_d2 = EstimatedTokenCounter(estimate_divisor=2)
        r4 = await counter_d4.count(text)
        r2 = await counter_d2.count(text)
        assert r2 > r4

    @pytest.mark.asyncio
    async def test_kwargs_ignored(self):
        counter = EstimatedTokenCounter()
        result = await counter.count("hello", extra_arg="ignored")
        assert result > 0
