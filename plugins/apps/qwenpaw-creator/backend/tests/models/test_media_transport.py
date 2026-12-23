# -*- coding: utf-8 -*-
# flake8: noqa: E501
# The two host predicates are private to their modules on purpose, and these
# tests call them directly to pin which transport each host is classified
# into, which is the decision the review asked to see covered.
# pylint: disable=protected-access
from __future__ import annotations

import asyncio
import base64
import io

import pytest
from PIL import Image

from models import config as model_config
from models import image as image_backend
from models import media_transport, video_model, vlm_model
from models.media_transport import (
    SEEDANCE_REFERENCE_IMAGE_MAX_BYTES,
    _fetch_dashscope_upload_policy,
    _mask_key,
    _upload_local_file_to_dashscope_temp_sync,
    read_reference_media,
    reference_media_data_url,
)


def test_media_transport_api_key_mask_never_reveals_a_secret_fragment() -> (
    None
):
    secret = "sk-sensitive-prefix-and-private-suffix"

    assert _mask_key(secret) == "[redacted]"
    assert _mask_key("") == "(empty)"


def test_upload_policy_log_never_contains_temporary_credentials(
    monkeypatch,
) -> None:
    temporary_secret = "temporary-policy-signature-must-not-reach-logs"
    emitted: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        media_transport.logger,
        "info",
        lambda *args, **_kwargs: emitted.append(args),
    )

    class PolicyClient:
        def get(self, *_args, **_kwargs):
            response = _FakeResponse(
                {
                    "data": {
                        "max_file_size_mb": 1024,
                        "upload_dir": "dashscope-instant/account/date/id",
                        "upload_host": "https://upload.example.test",
                        "oss_access_key_id": "temporary-access",
                        "signature": temporary_secret,
                        "policy": "temporary-policy",
                    },
                },
            )
            response.text = temporary_secret
            return response

    policy = _fetch_dashscope_upload_policy(
        PolicyClient(),
        api_key="provider-key",
        model_name="qwen-image-2.0-pro",
        size=128,
    )

    assert policy["signature"] == temporary_secret
    assert temporary_secret not in repr(emitted)
    assert "provider-key" not in repr(emitted)


def _png_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (8, 8), color="blue").save(output, format="PNG")
    return output.getvalue()


class _FakeResponse:
    def __init__(self, payload=None):
        self.payload = payload or {}
        self.status_code = 200
        self.text = ""

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _FakeUploadClient:
    """Shared policy-GET + upload-POST stub for the dashscope temp endpoint."""

    def __init__(self, observed: dict):
        self.observed = observed

    def __call__(self, **kwargs):
        self.observed["client_kwargs"] = kwargs
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def get(self, url, *, params, headers):
        self.observed["policy_request"] = (url, params, headers)
        return _FakeResponse(
            {
                "data": {
                    "max_file_size_mb": 1024,
                    "upload_dir": "dashscope-instant/account/date/id",
                    "upload_host": "https://upload.example.test",
                    "oss_access_key_id": "temporary-access",
                    "signature": "temporary-signature",
                    "policy": "temporary-policy",
                },
            },
        )

    def post(self, url, *, data, files):
        filename, file_source, media_type = files["file"]
        is_bytes = isinstance(file_source, (bytes, bytearray))
        self.observed["upload"] = {
            "url": url,
            "data": dict(data),
            "filename": filename,
            "media_type": media_type,
            "file_source": file_source,
            "is_bytes": is_bytes,
            # the handle is only readable while the upload is in flight
            "first_byte": None if is_bytes else file_source.read(1),
        }
        return _FakeResponse()


def test_dashscope_temporary_upload_streams_file_handle_instead_of_loading_bytes(
    tmp_path,
    monkeypatch,
) -> None:
    video = tmp_path / "large-local-video.mp4"
    with video.open("wb") as stream:
        stream.seek(64 * 1024 * 1024 - 1)
        stream.write(b"\0")
    observed: dict = {}
    monkeypatch.setattr(
        "models.media_transport.httpx.Client",
        _FakeUploadClient(observed),
    )

    url = _upload_local_file_to_dashscope_temp_sync(
        video,
        api_key="test-api-key",
        model_name="qwen3.7-plus",
        media_type="video/mp4",
    )

    assert url.startswith("oss://dashscope-instant/account/date/id/")
    assert observed["policy_request"][1] == {
        "action": "getPolicy",
        "model": "qwen3.7-plus",
    }
    upload = observed["upload"]
    assert upload["is_bytes"] is False
    assert upload["first_byte"] == b"\0"
    assert upload["filename"].endswith(".mp4")
    assert upload["media_type"] == "video/mp4"
    assert upload["data"]["success_action_status"] == "200"


def test_reference_media_data_url_inlines_png_for_seedance() -> None:
    content = _png_bytes()

    data_url = reference_media_data_url(content, "reference.png")

    prefix = "data:image/png;base64,"
    assert data_url.startswith(prefix)
    assert base64.b64decode(data_url[len(prefix) :]) == content
    # Without an extension the media type is sniffed from the magic bytes.
    assert reference_media_data_url(content, "reference").startswith(prefix)


def test_reference_media_data_url_rejects_oversized_media() -> None:
    oversized = b"\0" * SEEDANCE_REFERENCE_IMAGE_MAX_BYTES

    with pytest.raises(RuntimeError, match="30MB"):
        reference_media_data_url(oversized, "reference.png")


def test_reference_media_uses_bounded_safe_remote_download(
    monkeypatch,
) -> None:
    observed = {}

    def download(url, *, max_bytes, timeout):
        observed.update(url=url, max_bytes=max_bytes, timeout=timeout)
        return _png_bytes()

    monkeypatch.setattr("models.media_transport.safe_download_bytes", download)

    content, filename = asyncio.run(
        read_reference_media(
            "https://public.example/reference.png",
            max_bytes=1234,
        ),
    )

    assert content == _png_bytes()
    assert filename == "reference.png"
    assert observed == {
        "url": "https://public.example/reference.png",
        "max_bytes": 1234,
        "timeout": 60.0,
    }


def test_reference_media_checks_local_size_before_reading(tmp_path) -> None:
    reference = tmp_path / "too-large.png"
    reference.write_bytes(b"123456")

    with pytest.raises(ValueError, match="exceeds 5 bytes"):
        asyncio.run(read_reference_media(reference.as_uri(), max_bytes=5))


@pytest.mark.parametrize(
    ("values", "expected_status"),
    [
        (("", "", ""), "absent"),
        (("id", "secret", "https://oss.example.test"), "ready"),
        (("id", "", ""), "invalid"),
    ],
)
def test_creator_oss_readiness_has_explicit_three_states(
    patch_attributes,
    values,
    expected_status,
) -> None:
    access_id, access_secret, endpoint = values
    patch_attributes(
        media_transport.model_config,
        get_oss_access_key_id=lambda: access_id,
        get_oss_access_key_secret=lambda: access_secret,
        get_oss_endpoint=lambda: endpoint,
        get_oss_bucket=lambda default: default,
        get_oss_public_base_url=lambda: "",
    )

    readiness = media_transport.creator_oss_readiness()

    assert readiness["status"] == expected_status


MAAS_HOST_CASES = {
    # A regional MaaS deployment serves the DashScope API under its own host.
    "https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1": True,
    "https://maas.aliyuncs.com": True,
    # The bare host is what config stores for some endpoints.
    "maas.aliyuncs.com": True,
    "https://dashscope.aliyuncs.com/compatible-mode/v1": False,
    # Lookalikes must not select the DashScope transport: doing so would hand
    # the bearer key to whoever owns the real host of the request.
    "https://evil.example/.maas.aliyuncs.com": False,
    "https://maas.aliyuncs.com.evil.com/api/v1": False,
    "https://user:maas.aliyuncs.com@evil.com/v1": False,
    "not a url at all": False,
    "": False,
}


def test_maas_endpoint_predicate_is_one_hostname_decision() -> None:
    """The MaaS match reads the host, and reads it the same way everywhere.

    It lives in ``model_config`` because the media transport and the image
    backend both have to agree on which endpoint owns the temporary upload;
    two private substring matches is how they started disagreeing.
    """

    for base_url, expected in MAAS_HOST_CASES.items():
        assert model_config.is_maas_endpoint(base_url) is expected, base_url
        assert image_backend._is_maas_endpoint(base_url) is expected, base_url


def test_independent_media_section_with_no_protocol_keeps_its_maas_transport(
    monkeypatch,
) -> None:
    host = "https://ws-1.cn-beijing.maas.aliyuncs.com/api/v1"
    monkeypatch.setattr(
        model_config,
        "get_vlm_protocol",
        lambda: "Aliyun Token Plan",
    )
    assert vlm_model.uses_dashscope_transport(host, "") is True
    assert vlm_model.uses_dashscope_transport(host) is False


def test_dashscope_transport_covers_maas_without_trusting_lookalikes() -> None:
    """MaaS media travels by the temporary upload; lookalikes do not."""

    dashscope_transport_cases = {
        "https://dashscope.aliyuncs.com/compatible-mode/v1": True,
        "https://dashscope-intl.aliyuncs.com/api/v1": True,
        "https://api.openai.example/v1": False,
        "https://evil.example/.maas.aliyuncs.com": False,
        "https://maas.aliyuncs.com.evil.com/api/v1": False,
        "": False,
    }
    for base_url, expected in dashscope_transport_cases.items():
        selected = vlm_model._is_dashscope_provider(base_url, "DashScope")
        assert selected is expected, base_url

    # A MaaS host proves the wire format, not the upload identity, so the
    # protocol label has to be able to take the ``oss://`` route back away.
    maas = "https://ws-1.cn-beijing.maas.aliyuncs.com/api/v1"
    assert vlm_model._is_dashscope_provider(maas, "DashScope") is True
    assert vlm_model._is_dashscope_provider(maas, "Aliyun Token Plan") is False


def test_token_plan_media_stays_on_the_inline_budget(tmp_path, monkeypatch):
    """Token Plan credentials must never be offered the Bailian upload API.

    Reproduced from the review: a small PNG under a Token Plan MaaS
    configuration used to travel inline and reach the model. Treating every
    ``maas.aliyuncs.com`` host as upload-capable sent it to
    ``dashscope.aliyuncs.com/api/v1/uploads`` instead, which answers that key
    401 and turns a working configuration into a ModelError.
    """

    async def refuse_upload(path, **kwargs):
        del path, kwargs
        raise AssertionError("a Token Plan key reached the upload API")

    maas = "https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1"
    monkeypatch.setattr(
        media_transport,
        "upload_local_file_to_dashscope_temp",
        refuse_upload,
    )
    monkeypatch.setattr(
        vlm_model,
        "upload_local_file_to_dashscope_temp",
        refuse_upload,
    )
    image = tmp_path / "frame.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

    url = asyncio.run(
        vlm_model.transport_local_media_url(
            image,
            api_key="sk-token-plan",
            model_name="qwen3-vl-plus",
            base_url=maas,
            protocol="Aliyun Token Plan",
        ),
    )

    assert str(url).startswith("data:image/png;base64,")


def test_oversized_local_video_is_refused_before_its_bytes_are_read(
    tmp_path,
    monkeypatch,
) -> None:
    """An over-budget non-image is refused on its declared type alone.

    Only an image can come back smaller from the downscaling ladder, and
    finding that out costs reading the whole file: measured against the merge
    base, a 128MiB clip peaked at ~134MB of Python allocations before raising
    the very same refusal, which defeats the budget that exists to bound
    inline memory. ``read_bytes`` is patched to record every call, so this
    fails again the moment the payload is pulled in first.
    """
    import os
    from pathlib import Path as _Path

    from utils.exceptions import ModelError

    video = tmp_path / "clip.mp4"
    video.touch()
    os.truncate(video, 64 * 1024 * 1024)  # sparse: size without the bytes
    monkeypatch.setattr(
        vlm_model.model_config,
        "get_vlm_max_inline_bytes",
        lambda: 1024,
    )
    reads: list[str] = []
    real_read_bytes = _Path.read_bytes

    def record_read(self, *args, **kwargs):
        reads.append(self.name)
        return real_read_bytes(self, *args, **kwargs)

    monkeypatch.setattr(_Path, "read_bytes", record_read)

    with pytest.raises(ModelError, match="inline size limit exceeded"):
        asyncio.run(
            vlm_model.transport_local_media_url(
                video,
                api_key="vlm-key",
                model_name="qwen-vl-max",
                media_type="video/mp4",
                base_url="https://openai-compatible.example/v1",
                protocol="\u81ea\u5b9a\u4e49",
            ),
        )

    assert not reads


@pytest.mark.parametrize(
    "service_host",
    ["voice.example", "dashscope.example", "dashscope.voice.oss.aliyuncs.com"],
)
def test_custom_provider_keeps_local_audio_and_key_on_its_own_route(
    tmp_path,
    monkeypatch,
    service_host,
):
    async def forbid_bailian(*args, **kwargs):
        pytest.fail(
            "A custom provider credential reached the Bailian uploader",
        )

    monkeypatch.setattr(
        media_transport,
        "upload_local_file_to_dashscope_temp",
        forbid_bailian,
    )
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"provider audio")
    reference = asyncio.run(
        media_transport.upload_reference_file_for_provider(
            audio,
            api_key="fixture",
            model_name="asr",
            media_type="audio/wav",
            base_url=f"https://{service_host}/v1",
            protocol="DashScope",
        ),
    )
    prefix, payload = reference.split(",", 1)
    assert prefix in {"data:audio/wav;base64", "data:audio/x-wav;base64"}
    assert base64.b64decode(payload) == audio.read_bytes()


def test_preparing_asr_reference_keeps_audio_bytes_out_of_logs(
    tmp_path,
    monkeypatch,
):
    from unittest.mock import Mock

    from models import asr_model

    audio = tmp_path / "reference.wav"
    audio.write_bytes(b"private sample")
    monkeypatch.setattr(
        model_config,
        "get_asr_base_url",
        lambda: "https://voice.example",
    )
    monkeypatch.setattr(model_config, "get_asr_protocol", lambda: "OpenAI")
    log = Mock()
    monkeypatch.setattr(asr_model, "logger", log)
    url = asyncio.run(
        asr_model._fun_asr_file_url(audio.as_uri(), "fixture", "asr"),
    )
    assert url.startswith("data:audio/")
    assert url.split(",", 1)[1] not in str(log.mock_calls)


@pytest.mark.parametrize("name", ["cat.jpg", "猫咪 photo #1.jpg"])
def test_wan_upload_receives_native_file_path(
    tmp_path,
    monkeypatch,
    patch_attributes,
    name,
):
    photo = tmp_path / name
    photo.write_bytes(b"photo-reference")
    patch_attributes(
        video_model.model_config,
        get_video_model_name=lambda: "wan3.0-video-prime",
        get_video_api_key=lambda: "test-key",
    )

    async def upload(path, **_kwargs):
        assert path == photo
        assert path.read_bytes() == b"photo-reference"
        return "oss://test/cat.jpg"

    monkeypatch.setattr(
        video_model,
        "upload_reference_file_for_provider",
        upload,
    )
    assert asyncio.run(
        video_model._resolve_reference_media_url(photo.as_uri(), "wan"),
    ) == (
        "oss://test/cat.jpg",
        "image",
    )


# ── AgentScope model-proxy transport ─────────────────────────────────────────


def test_agentscope_gateway_identity_is_parsed_not_substring_matched() -> None:
    cases = {
        "https://platform.agentscope.io/v1": True,
        "https://platform.agentscope.io/v1/services/aigc/video-generation/video-synthesis": True,
        "https://agentscope.io": True,
        "https://dashscope.aliyuncs.com/api/v1": False,
        "https://evil.example/agentscope.io": False,
        "https://platform.agentscope.io.evil.com/v1": False,
        "": False,
    }
    for base_url, expected in cases.items():
        assert (
            model_config.is_agentscope_endpoint(base_url) is expected
        ), base_url

    assert model_config.is_agentscope_gateway(protocol="AgentScope Platform")
    assert model_config.is_agentscope_gateway(
        base_url="https://platform.agentscope.io/v1",
    )
    # The saved label may still say DashScope; the host is what decides.
    assert model_config.is_agentscope_gateway(
        protocol="DashScope（百炼）",
        base_url="https://platform.agentscope.io/v1",
    )
    assert not model_config.is_agentscope_gateway(
        protocol="DashScope（百炼）",
        base_url="https://dashscope.aliyuncs.com/api/v1",
    )


def test_platform_media_upload_url_is_rebuilt_from_the_origin() -> None:
    expected = "https://platform.agentscope.io/v1/media/uploads"
    assert (
        media_transport.platform_media_upload_url(
            "https://platform.agentscope.io/v1",
        )
        == expected
    )
    assert (
        media_transport.platform_media_upload_url(
            "https://platform.agentscope.io/v1/services/aigc/"
            "video-generation/video-synthesis",
        )
        == expected
    )
    with pytest.raises(RuntimeError):
        media_transport.platform_media_upload_url("")


def test_agentscope_file_reference_uses_the_proxy_upload(
    tmp_path,
    monkeypatch,
) -> None:
    calls: dict = {}

    async def proxy_upload(path, *, api_key, base_url, media_type):
        calls.update(
            path=path,
            api_key=api_key,
            base_url=base_url,
            media_type=media_type,
        )
        return "https://platform.agentscope.io/media/seg.mp4"

    async def refuse(*_args, **_kwargs):
        raise AssertionError(
            "an AgentScope reference reached the Bailian upload API",
        )

    monkeypatch.setattr(
        media_transport,
        "upload_local_file_to_platform_media",
        proxy_upload,
    )
    monkeypatch.setattr(
        media_transport,
        "upload_local_file_to_dashscope_temp",
        refuse,
    )
    segment = tmp_path / "seg.mp4"
    segment.write_bytes(b"segment-bytes")

    url = asyncio.run(
        media_transport.upload_reference_file_for_provider(
            segment,
            api_key="sk-as-test",
            model_name="wan3.0-video",
            media_type="video/mp4",
            base_url="https://platform.agentscope.io/v1",
            protocol="DashScope（百炼）",
        ),
    )

    assert url == "https://platform.agentscope.io/media/seg.mp4"
    assert calls == {
        "path": segment,
        "api_key": "sk-as-test",
        "base_url": "https://platform.agentscope.io/v1",
        "media_type": "video/mp4",
    }


def test_agentscope_bytes_reference_uses_the_proxy_upload(monkeypatch) -> None:
    calls: dict = {}

    async def proxy_upload(
        content,
        filename,
        *,
        api_key,
        base_url,
        media_type,
    ):
        calls.update(
            content=content,
            filename=filename,
            api_key=api_key,
            base_url=base_url,
            media_type=media_type,
        )
        return "https://platform.agentscope.io/media/ref.png"

    async def refuse(*_args, **_kwargs):
        raise AssertionError(
            "an AgentScope reference reached the Bailian upload API",
        )

    monkeypatch.setattr(
        media_transport,
        "upload_reference_bytes_to_platform_media",
        proxy_upload,
    )
    monkeypatch.setattr(
        media_transport,
        "upload_reference_bytes_to_dashscope_temp",
        refuse,
    )
    content = b"\x89PNG\r\n\x1a\n" + b"0" * 16

    url = asyncio.run(
        media_transport.upload_reference_bytes_for_provider(
            content,
            "ref.png",
            api_key="sk-as-test",
            model_name="qwen-image-3.0",
            base_url="https://platform.agentscope.io/v1",
        ),
    )

    assert url == "https://platform.agentscope.io/media/ref.png"
    assert calls == {
        "content": content,
        "filename": "ref.png",
        "api_key": "sk-as-test",
        "base_url": "https://platform.agentscope.io/v1",
        "media_type": "image/png",
    }


def test_unknown_gateway_bytes_fall_back_to_inline_base64() -> None:
    url = asyncio.run(
        media_transport.upload_reference_bytes_for_provider(
            b"\x89PNG\r\n\x1a\n" + b"0" * 16,
            "ref.png",
            api_key="key",
            model_name="model",
            base_url="https://custom-gateway.example/v1",
            protocol="自定义",
        ),
    )
    assert url.startswith("data:image/png;base64,")
