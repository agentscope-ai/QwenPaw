# -*- coding: utf-8 -*-
"""Credential matching must agree across chunk boundaries."""

import pytest

from qwenpaw.security.secret_redaction import SecretTextStream, redact_text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("密钥sk-fake-test-abc123.", "密钥[REDACTED]."),
        ("NVIDIA `nvapi-fake-example`", "NVIDIA `[REDACTED]`"),
        (
            '{"api_key": "dummy", "count": 2}',
            '{"api_key": "[REDACTED]", "count": 2}',
        ),
        (
            "Authorization: Bearer demo-token",
            "Authorization: Bearer [REDACTED]",
        ),
        ("key = aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0uV", "key = [REDACTED]"),
        (
            "commit 09735616365180bee2298869c196b3d87ea1e5dc",
            "commit 09735616365180bee2298869c196b3d87ea1e5dc",
        ),
        (
            "model /tmp/long_snake_case_filename_12345.txt",
            "model /tmp/long_snake_case_filename_12345.txt",
        ),
    ],
)
def test_masking_agrees_with_streaming_at_every_split(text, expected):
    assert redact_text(text) == expected
    for index in range(len(text) + 1):
        stream = SecretTextStream()
        assert (
            stream.push(text[:index])
            + stream.push(text[index:])
            + stream.finish()
            == expected
        )


def test_incomplete_tokens_are_withheld_from_live_snapshots():
    assert redact_text("key sk-fake", partial=True) == "key "
    assert redact_text("key sk-fake-test-abc123.", partial=True) == "key "
    assert (
        redact_text("key sk-fake-test-abc123\n", partial=True)
        == "key [REDACTED]\n"
    )
