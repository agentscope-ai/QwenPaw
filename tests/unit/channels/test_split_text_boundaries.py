# -*- coding: utf-8 -*-
"""Chunk boundaries for long single-line replies (WeChat-facing).

Every chunk becomes its own channel message, so a cut inside a sentence is
visible as a message that starts or ends with a fragment.
"""

from __future__ import annotations

import pytest

from qwenpaw.app.channels.utils import split_text

SENTENCE = "这是第{index}句，用来把一段没有换行的长文本凑到上限以上，观察分块是否切在句子中间。"


def _paragraph(count: int) -> str:
    return "".join(SENTENCE.format(index=i) for i in range(1, count + 1))


@pytest.mark.parametrize("limit", [500, 1000, 3000])
def test_long_paragraph_is_cut_after_sentences(limit: int) -> None:
    text = _paragraph(200)
    chunks = split_text(text, max_len=limit)

    assert len(chunks) > 1
    for chunk in chunks[:-1]:
        assert chunk.rstrip().endswith(("。", "！", "？")), chunk[-20:]
    for chunk in chunks:
        assert len(chunk) <= limit


def test_heading_stays_with_the_first_piece_of_a_long_paragraph() -> None:
    text = "### 六问技术简报\n\n" + _paragraph(120)
    chunks = split_text(text, max_len=1000)

    assert chunks[0].startswith("### 六问技术简报")
    assert (
        len(chunks[0]) > 100
    ), "a short heading must not become its own message"


def test_table_rows_are_never_split() -> None:
    header = "| 方案 | 解决 | 代价 |\n| --- | --- | --- |"
    rows = "\n".join(f"| 方案{i} | H1/H4 | 小 |" for i in range(40))
    text = header + "\n" + rows
    chunks = split_text(text, max_len=400)

    for chunk in chunks:
        for line in chunk.splitlines():
            if line.strip().startswith("|"):
                assert line.rstrip().endswith("|"), line
                assert line.count("|") == 4, line


def test_every_chunk_fits_the_budget() -> None:
    text = _paragraph(80) + "\n\n" + _paragraph(80)
    chunks = split_text(text, max_len=700)
    assert all(len(chunk) <= 700 for chunk in chunks)
    assert "".join(chunks).replace("\n", "").startswith("这是第1句")


def test_short_text_is_returned_unchanged() -> None:
    text = "一句话。"
    assert split_text(text, max_len=100) == [text]
