# -*- coding: utf-8 -*-
"""Model configuration errors must carry diagnosable detail.

User bug reports that only say "model call failed" are not actionable,
so every model-path error names the protocol, model, endpoint (with
credentials redacted), upstream status and a remediation hint.
"""

# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import logging

import pytest

from models import text_model, vlm_model
from utils.exceptions import (
    ModelError,
    redact_url,
    redact_urls,
    upstream_status_hint,
)

pytestmark = pytest.mark.unit


def test_redact_url_strips_credential_query_parameters() -> None:
    assert redact_url(
        "https://generativelanguage.googleapis.com/v1beta/models"
        "/m:generateContent?key=sk-secret",
    ) == (
        "https://generativelanguage.googleapis.com/v1beta/models"
        "/m:generateContent"
    )
    assert (
        redact_url("https://gw.example.com/v1?key=sk-x&alt=sse")
        == "https://gw.example.com/v1?alt=sse"
    )
    assert (
        redact_url("https://gw.example.com/v1/chat/completions")
        == "https://gw.example.com/v1/chat/completions"
    )


def test_redact_url_covers_object_storage_signatures() -> None:
    """A pre-signed URL grants access without any header credential.

    Issue #8592: provider errors echoed the reference URL and the full
    ``OSSAccessKeyId``/``Signature`` pair reached the task error, trace and
    logs, which is a usable grant for anyone who can read them.
    """
    assert redact_url(
        "https://bucket.oss-cn-hangzhou.aliyuncs.com/a.png"
        "?OSSAccessKeyId=AK123&Expires=1700000000&Signature=SECRET",
    ) == (
        "https://bucket.oss-cn-hangzhou.aliyuncs.com/a.png"
        "?Expires=1700000000"
    )
    assert redact_url(
        "https://bucket.s3.amazonaws.com/a.png"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AK%2Fdate"
        "&X-Amz-Signature=SECRET&X-Amz-Expires=600",
    ) == (
        "https://bucket.s3.amazonaws.com/a.png"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Expires=600"
    )
    # Matching is case-insensitive and survives percent-encoding.
    assert (
        redact_url(
            "https://bucket.example.com/a.png?ossaccesskeyid=AK&signature=S",
        )
        == "https://bucket.example.com/a.png"
    )


def test_redact_url_scrubs_fragment_alongside_query() -> None:
    """OAuth-style URLs carry state in the query and the token after #.

    The fragment must be scrubbed even when a query string precedes it;
    previously it was reattached verbatim and the token leaked.
    """
    assert (
        redact_url("https://gw.example.com/v1?state=ok#access_token=SECRET")
        == "https://gw.example.com/v1?state=ok"
    )
    assert (
        redact_url(
            "https://gw.example.com/v1?alt=sse"
            "#access_token=SECRET&token_type=bearer",
        )
        == "https://gw.example.com/v1?alt=sse#token_type=bearer"
    )
    assert (
        redact_url("https://gw.example.com/v1#access_token=SECRET")
        == "https://gw.example.com/v1"
    )
    # Semicolon-separated parameters are scrubbed too.
    assert (
        redact_url("https://gw.example.com/v1?alt=sse;token=SECRET")
        == "https://gw.example.com/v1?alt=sse"
    )


def test_redact_url_strips_userinfo_password() -> None:
    assert (
        redact_url("https://user:pw-secret@gw.example.com/v1?alt=sse")
        == "https://gw.example.com/v1?alt=sse"
    )
    assert (
        redact_url("https://user:pw-secret@gw.example.com/v1")
        == "https://gw.example.com/v1"
    )
    # An @ in the path is not userinfo and must survive.
    assert (
        redact_url("https://gw.example.com/v1/@me?alt=sse")
        == "https://gw.example.com/v1/@me?alt=sse"
    )


def test_redact_urls_scrubs_urls_embedded_in_provider_text() -> None:
    text = (
        "failed to download image: https://bucket.example.com/a.png"
        "?OSSAccessKeyId=AK123&Signature=SECRET (status 400)"
    )
    scrubbed = redact_urls(text)

    assert "AK123" not in scrubbed
    assert "SECRET" not in scrubbed
    assert "https://bucket.example.com/a.png" in scrubbed
    assert "(status 400)" in scrubbed
    assert redact_urls("") == ""


def test_redact_url_fragment_question_mark_is_not_query_start() -> None:
    """RFC 3986 order: ``#`` splits before ``?``.

    A ``?`` inside the fragment must not hide the fragment token from
    scrubbing, and hash-routed callbacks keep non-secret parameters.
    """
    assert (
        redact_url("https://gw.example.com/v1#access_token=SECRET?x=1")
        == "https://gw.example.com/v1#x=1"
    )
    assert (
        redact_url(
            "https://app.example.com/?x=1" "#/cb?access_token=SECRET&state=ok",
        )
        == "https://app.example.com/?x=1#/cb?state=ok"
    )
    # An @ inside the fragment is not userinfo; the host must survive.
    assert redact_url("https://h#a@b?c") == "https://h#a@b?c"


def test_redact_url_covers_oidc_fragment_tokens() -> None:
    assert (
        redact_url(
            "https://gw.example.com/cb?state=ok"
            "#id_token=SECRET&token_type=bearer",
        )
        == "https://gw.example.com/cb?state=ok#token_type=bearer"
    )


def test_redact_url_strips_scheme_relative_and_ipv6_userinfo() -> None:
    assert (
        redact_url("//user:pw-secret@gw.example.com/v1?alt=sse")
        == "//gw.example.com/v1?alt=sse"
    )
    assert (
        redact_url("https://user:pw-secret@[::1]:8443/v1?alt=sse")
        == "https://[::1]:8443/v1?alt=sse"
    )


def test_redact_urls_scrubs_userinfo_query_and_fragment_in_text() -> None:
    text = (
        "failed: https://user:pw-secret@gw.example.com/a.png"
        "?sig=SECRET#access_token=SECRET retrying"
    )
    scrubbed = redact_urls(text)
    assert "pw-secret" not in scrubbed
    assert "SECRET" not in scrubbed
    assert "https://gw.example.com/a.png" in scrubbed


def test_remote_download_log_redacts_but_transport_gets_raw_url(
    monkeypatch,
    caplog,
    tmp_path,
) -> None:
    """The start log drops userinfo/query; the download uses the raw URL."""
    from utils import remote_download

    seen = {}

    def fake_download(url, temporary, **kwargs):
        seen["url"] = url
        temporary.write_bytes(b"payload")
        return 7, "image/png", url

    monkeypatch.setattr(
        remote_download,
        "safe_download_to_file",
        fake_download,
    )
    # The module logger does not propagate; attach caplog's handler.
    remote_download.logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.INFO):
            remote_download.download_remote_file(
                "https://user:pw-secret@example.com/a.png?sig=SECRET#x",
                str(tmp_path / "a.png"),
            )
    finally:
        remote_download.logger.removeHandler(caplog.handler)

    assert seen["url"] == (
        "https://user:pw-secret@example.com/a.png?sig=SECRET#x"
    )
    assert "pw-secret" not in caplog.text
    assert "SECRET" not in caplog.text
    assert "https://example.com/a.png" in caplog.text
    assert (tmp_path / "a.png").read_bytes() == b"payload"


def test_upstream_status_hint_covers_common_failures() -> None:
    assert "API Key" in upstream_status_hint(401)
    assert "Base URL" in upstream_status_hint(404)
    assert upstream_status_hint(500) == ""


class _FakeResponse:
    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text


def test_text_http_error_includes_context_and_redacts_key() -> None:
    error = text_model._http_error(
        _FakeResponse(401, '{"error": "invalid api key"}'),
        protocol="Google Gemini",
        model_name="gemini-2.5-pro",
        url=(
            "https://generativelanguage.googleapis.com/v1beta/models"
            "/gemini-2.5-pro:generateContent?key=sk-secret"
        ),
    )

    assert isinstance(error, ModelError)
    message = str(error)
    assert "protocol=Google Gemini" in message
    assert "model=gemini-2.5-pro" in message
    assert "HTTP 401" in message
    assert "invalid api key" in message
    assert "鉴权失败" in message
    assert "sk-secret" not in message
    assert not error.retryable


def test_text_http_error_marks_5xx_retryable() -> None:
    error = text_model._http_error(
        _FakeResponse(503, ""),
        protocol="OpenAI-compatible",
        model_name="test-model",
        url="https://gw.example.com/v1/chat/completions",
    )

    assert error.retryable
    assert "上游未返回响应体" in str(error)


@pytest.mark.parametrize(
    "module,prefix,protocol,model_name,base_url,payload,extra",
    [
        (
            text_model,
            "text",
            "Anthropic Claude",
            "claude-sonnet",
            "https://api.anthropic.com",
            "ping",
            "https://api.anthropic.com",
        ),
        (
            vlm_model,
            "vlm",
            "Google Gemini",
            "gemini-2.5-pro",
            "https://generativelanguage.googleapis.com",
            [{"type": "text", "text": "hi"}],
            "VLM_API_KEY",
        ),
    ],
)
def test_missing_key_error_names_configuration(
    monkeypatch,
    module,
    prefix,
    protocol,
    model_name,
    base_url,
    payload,
    extra,
):
    for field, value in {
        "api_key": "",
        "model_name": model_name,
        "protocol": protocol,
        "base_url": base_url,
    }.items():
        monkeypatch.setattr(
            module.model_config,
            f"get_{prefix}_{field}",
            lambda value=value: value,
        )
    with pytest.raises(ModelError) as excinfo:
        asyncio.run(module.chat_completion(payload))
    message = str(excinfo.value)
    assert protocol in message
    assert model_name in message
    assert extra in message
    assert not excinfo.value.retryable


def test_probe_reports_exactly_which_fields_are_missing(
    monkeypatch,
) -> None:
    from api import model_routes

    class _Item:
        api_key = ""
        base_url = ""
        model_name = ""
        protocol = ""
        provider = None
        voice = ""
        reuse_llm_key = False

    class _Config:
        llm = _Item()
        vlm = _Item()
        asr = _Item()
        tts = _Item()
        s2v = _Item()
        image = _Item()
        video = _Item()
        embedding = _Item()

    monkeypatch.setattr(
        model_routes,
        "load_model_config",
        _Config,
    )
    request = model_routes.ModelConnectionTestRequest(
        type="llm",
        base_url="",
        api_key="",
        model_name="",
        protocol="Anthropic Claude",
        provider=None,
        require_api_key=True,
    )

    response = asyncio.run(model_routes.test_model_connection(request))

    assert not response.ok
    assert "Base URL" in response.error
    assert "API Key" in response.error
    assert "模型名称" in response.error
    assert "Anthropic Claude" in response.error
