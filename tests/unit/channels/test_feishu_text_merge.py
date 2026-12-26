# -*- coding: utf-8 -*-
"""Feishu channel.text_merge.v1 exposure (#9459): the capability is
declared, the config keys exist, and the response policy engages the
host-side buffering exactly like the WeChat channel."""

import json
from pathlib import Path

import pytest

from tests.channel_support.driver import module

_PLUGIN_ROOT = Path(__file__).resolve().parents[3] / "plugins/channel/feishu"


def _driver(config):
    driver_mod = module("feishu")
    driver = object.__new__(driver_mod.FeishuDriver)
    driver._config = config
    driver._route_attrs = lambda handle: {"session_ctx": "{}"}
    return driver


def test_channel_json_declares_text_merge_capability():
    descriptor = json.loads(
        (_PLUGIN_ROOT / "channel.json").read_text(encoding="utf-8"),
    )
    assert "channel.text_merge.v1" in descriptor["capabilities"]
    properties = descriptor["config_schema"]["properties"]
    assert properties["message_merge_enabled"]["default"] is False
    assert properties["message_merge_delay_ms"]["default"] == 0
    for field in ("message_merge_enabled", "message_merge_delay_ms"):
        assert field in descriptor["config_fields"]


def test_merge_disabled_keeps_the_historic_policy():
    driver = _driver({})
    policy = driver.response_policy("h1")
    assert policy.text_merge_delay_ms is None
    assert policy.text_merge_flush_before_media is True
    assert policy.text_merge_separator_newlines == 1
    assert policy.text_merge_format_on_flush is False
    assert policy.streaming is False


def test_merge_enabled_with_zero_delay_buffers_until_finish():
    driver = _driver({"message_merge_enabled": True})
    policy = driver.response_policy("h1")
    assert policy.text_merge_delay_ms == 0
    assert policy.text_merge_flush_before_media is False
    assert policy.text_merge_separator_newlines == 3
    assert policy.text_merge_format_on_flush is True


def test_merge_enabled_with_explicit_delay_debounces():
    driver = _driver(
        {"message_merge_enabled": True, "message_merge_delay_ms": 800}
    )
    policy = driver.response_policy("h1")
    assert policy.text_merge_delay_ms == 800
    assert policy.text_merge_flush_before_media is False
    assert policy.text_merge_format_on_flush is True


def test_streaming_flag_is_untouched_by_merge_config():
    driver = _driver(
        {
            "streaming_enabled": True,
            "message_merge_enabled": True,
        },
    )
    policy = driver.response_policy("h1")
    assert policy.streaming is True
    assert policy.text_merge_delay_ms == 0
