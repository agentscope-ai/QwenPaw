# -*- coding: utf-8 -*-
"""Pure Markdown table formatting tests for the WeCom plugin."""

import importlib.util
from pathlib import Path
import unittest


_PATH = (
    Path(__file__).resolve().parents[3]
    / "plugins/channel/wecom/qwenpaw_channel_wecom/utils.py"
)
_SPEC = importlib.util.spec_from_file_location("wecom_table_utils", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_UTILS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_UTILS)


class TestWeComMarkdownTables(unittest.TestCase):
    def test_prose_and_code_fences_are_unchanged(self):
        for text in (
            "either a | b",
            "cat log | grep error | wc -l",
            "The pattern ^(foo|bar)$ matches either.",
            "| just | pipes |",
            "a | b\n| : | : |",
            "```\na | b\n--- | ---\n1 | 2\n```",
        ):
            with self.subTest(text=text):
                self.assertEqual(_UTILS.format_markdown_tables(text), text)

    def test_real_table_is_still_formatted(self):
        text = "either a|b\n| name |\n| :--- |\n| 1 |"
        self.assertEqual(
            _UTILS.format_markdown_tables(text),
            "either a|b\n| name |\n| ---- |\n| 1    |",
        )

    def test_separate_tables_leave_pipe_prose_unchanged(self):
        first = "| a | b |\n| --- | --- |\n1 | 2"
        prose = "Run this | then that"
        second = "| c |\n| --- |\n| 3 |"
        self.assertEqual(
            _UTILS.format_markdown_tables("\n\n".join((first, prose, second))),
            "\n\n".join(
                (
                    "| a | b |\n| --- | --- |\n| 1 | 2 |",
                    prose,
                    second,
                ),
            ),
        )
