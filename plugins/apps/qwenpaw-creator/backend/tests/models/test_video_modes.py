# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=protected-access
"""Video generation mode matrix: t2v / i2v / video_edit payloads & gating.

Provider HTTP traffic is stubbed; no real model is ever called.
"""

from __future__ import annotations

import asyncio
import base64
import io

import pytest
from PIL import Image

from models import config as model_config
from models import video_model
from models.video_capabilities import (
    configured_mode_segment,
    derive_video_model_name,
    effective_video_model_name,
    validate_video_mode,
    video_backend_key,
    video_generation_max_duration_seconds,
    video_model_capability_payload,
    video_model_duration_guidance,
    video_model_prompt_guidance,
    video_model_supported_modes,
    video_prompt_storyboard_reference_violation,
    video_reference_capability,
)
from utils.exceptions import ModelError


@pytest.mark.parametrize(
    ("model", "rules"),
    [
        (
            "happyhorse-1.1-r2v",
            (
                "不支持的 mode（video_edit, video_extend）",
                "1–9 张图片",
                "3–15 秒",
            ),
        ),
        ("happyhorse-1.0-r2v", ("video_edit：", "只取前 15 秒")),
        (
            "wan2.7-r2v",
            (
                "不支持的 mode（video_edit, video_extend）",
                "`[Image 1]`、`[Image 2]`",
                "图1、图2",
                "视频1、视频2",
                "`Image 1`、`Video 1`",
                "各自类型的出现顺序分别计数",
                "不得使用 Wan 2.6 的 `character1`",
            ),
        ),
        (
            "wan2.6-r2v",
            ("`character1`、`character2`", "图片/视频混合总顺序", "Wan 2.7 的“图1/视频1”"),
        ),
        ("wan3.0-video", ("图1、图2", "图片最多 10 张", "视频最多 5 个", "2–30 秒")),
        (
            "doubao-seedance-2-0-260128",
            (
                "图片最多 9 张",
                "视频最多 3 个",
                "合计最多 12 个",
                "不支持的 mode（video_edit, video_extend）",
                "`image1`",
                "`video1`",
                "中文 Prompt 用“图片1、图片2",
                "不要把 Wan 的“图1”当成统一语法",
                "镜头 1 / 镜头 2",
                "不写时间戳",
                "最终视频不继承宫格、边框、编号、箭头",
            ),
        ),
        (
            "doubao-seedance-2-5-260628",
            (
                "图片最多 30 张",
                "[4, 30] 秒",
                "整数秒时间段",
                "区间必须连续、无空档",
                "不得使用小数秒",
                "3–6 个可执行时间段",
                "每段只写一个核心状态变化",
            ),
        ),
        (
            "veo-3.1-generate-preview",
            (
                "4/6/8 秒",
                "仅支持 1–3 张图片",
                "结构化 `referenceImages`",
                "不要把虚构编号写进最终 Prompt",
            ),
        ),
        ("veo-3.1-lite-generate-preview", ("官方不支持 r2v",)),
        ("S2V-01", ("结构化 `subject_reference`", "没有官方图片序号标记")),
        (
            "vidu/viduq3-mix_reference2video",
            (
                "[1, 16] 秒",
                "“图1为…；图2为…”",
                "不发明 `视频N`",
                "不支持的 mode（t2v, i2v, video_edit, video_extend）",
            ),
        ),
        (
            "viduq3-mix",
            (
                "720p/1080p",
                "结构化 `images`/`videos`",
                "这里不会渲染出任何位置标记",
            ),
        ),
    ],
)
def test_video_prompt_guidance_keeps_provider_authoring_constraints(
    model,
    rules,
):
    guidance = video_model_prompt_guidance(model)
    for rule in rules:
        assert rule in guidance


@pytest.mark.parametrize("version", ["2.6", "2.7"])
@pytest.mark.parametrize("mode", ["i2v", "t2v"])
def test_wan_prompt_guidance_selects_family_for_configured_modes(
    version,
    mode,
):
    guidance = video_model_prompt_guidance(f"wan{version}-{mode}")
    assert f"Wan {version}：" in guidance
    assert "报告阻塞" not in guidance


class _FakeResponse:
    status_code = 200
    # A real httpx response always carries both, and the submit path reads them
    # to decide whether a failure is worth another paid attempt.
    text = ""
    headers: dict = {}

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"output": {"task_id": "task-mode-1"}}


class _FakeAsyncClient:
    def __init__(self, captured: dict, response=None):
        self._captured = captured
        self._response = response or _FakeResponse()

    async def __aenter__(self) -> "_FakeAsyncClient":
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    async def post(self, url, headers=None, json=None):
        self._captured["url"] = url
        self._captured["headers"] = headers
        self._captured["body"] = json
        return self._response


def _bind(
    monkeypatch,
    model: str,
    captured: dict | None = None,
    response=None,
) -> None:
    monkeypatch.setattr(model_config, "get_video_model_name", lambda: model)
    monkeypatch.setattr(model_config, "get_video_backend", lambda: "wan")
    monkeypatch.setattr(model_config, "get_video_api_key", lambda: "sk-test")
    monkeypatch.setattr(
        model_config,
        "get_video_submit_url",
        lambda: "https://bailian.example/api/v1/services/aigc/video-generation/video-synthesis",
    )
    monkeypatch.setattr(model_config, "get_video_submit_timeout", lambda: 5)

    async def fake_resolve(url: str, backend: str):
        assert backend == "wan"
        name = url.rsplit("/", 1)[-1]
        kind = "video" if name.endswith((".mp4", ".mov")) else "image"
        return f"oss://dashscope-instant/{name}", kind

    monkeypatch.setattr(
        video_model,
        "_resolve_reference_media_url",
        fake_resolve,
    )
    if captured is not None:
        monkeypatch.setattr(
            video_model.httpx,
            "AsyncClient",
            lambda timeout: _FakeAsyncClient(captured, response),
        )


# ── model name derivation ────────────────────────────────────────────────────


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_reference_uploads_overlap_but_keep_order_and_stop_together(
    monkeypatch,
    outcome,
):
    async def scenario():
        active = set()
        finished = []
        peak = 0
        first_wave = asyncio.Event()
        release = {str(i): asyncio.Event() for i in range(5)}

        async def upload(url, backend):
            nonlocal peak
            assert backend == "wan"
            active.add(url)
            peak = max(peak, len(active))
            if len(active) == 3:
                first_wave.set()
            try:
                await release[url].wait()
                if url == "2" and outcome == "failure":
                    raise ModelError("upload failed")
                finished.append(url)
                return f"oss://{url}", "image"
            finally:
                active.remove(url)

        monkeypatch.setattr(
            video_model,
            "_resolve_reference_media_url",
            upload,
        )
        pending = asyncio.create_task(
            video_model._resolve_reference_media_urls(list(release), "wan"),
        )
        await asyncio.wait_for(first_wave.wait(), 1)
        assert active == {"0", "1", "2"}
        if outcome == "cancel":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        elif outcome == "failure":
            release["2"].set()
            with pytest.raises(ModelError, match="upload failed"):
                await pending
        else:
            # Complete later references first; prompt image numbering stays.
            for key in reversed(release):
                release[key].set()
                await asyncio.sleep(0)
            assert await pending == [(f"oss://{i}", "image") for i in range(5)]
            assert finished != list(release)
        assert peak == 3
        assert not active

    asyncio.run(scenario())


def test_derive_model_name_appends_or_replaces_mode_segments() -> None:
    for configured, mode, expected in (
        # Base names gain the suffix.
        ("happyhorse-1.1", "t2v", "happyhorse-1.1-t2v"),
        ("happyhorse-1.1", "video_edit", "happyhorse-1.1-video-edit"),
        # An existing mode segment is replaced, not stacked.
        ("happyhorse-1.0-video-edit", "i2v", "happyhorse-1.0-i2v"),
        ("wan2.7-r2v", "i2v", "wan2.7-i2v"),
        # Dated variants keep their tail after the mode segment.
        ("wan2.7-i2v-2026-04-25", "t2v", "wan2.7-t2v-2026-04-25"),
        ("happyhorse-1.1-r2v", "r2v", "happyhorse-1.1-r2v"),
    ):
        assert derive_video_model_name(configured, mode) == expected, (
            configured,
            mode,
        )


def test_configured_mode_segment_detection() -> None:
    assert configured_mode_segment("wan2.7-i2v") == "i2v"
    assert configured_mode_segment("wan2.7-t2v-2026-04-25") == "t2v"
    assert configured_mode_segment("happyhorse-1.0-video-edit") == "video_edit"
    assert configured_mode_segment("happyhorse-1.1") is None
    # A longer hyphen token must not match a shorter mode segment.
    assert configured_mode_segment("wan2.7-r2v2") is None


def test_effective_name_derives_wan_cross_mode_names() -> None:
    """A wan name encoding another mode cannot serve an r2v request as-is."""

    # Review M2: configured wan2.7-i2v + default r2v used to submit the
    # i2v model; it must resolve to the r2v family instead.
    assert (
        effective_video_model_name("wan2.7-i2v", "r2v", "wan") == "wan2.7-r2v"
    )
    assert effective_video_model_name("wan2.7-t2v", "", "wan") == "wan2.7-r2v"
    # Dated variants keep their tail.
    assert (
        effective_video_model_name("wan2.7-i2v-2026-04-25", "r2v", "wan")
        == "wan2.7-r2v-2026-04-25"
    )


def test_effective_name_derives_official_wan_base_for_r2v() -> None:
    assert (
        effective_video_model_name("wan2.7-r2v", "r2v", "wan") == "wan2.7-r2v"
    )
    assert effective_video_model_name("wan2.7", "r2v", "wan") == "wan2.7-r2v"
    # Unknown aliases stay byte-identical and fail closed in mode validation.
    assert (
        effective_video_model_name("wanx-video", "r2v", "wan") == "wanx-video"
    )
    # seedance2 always submits the configured name as-is.
    assert (
        effective_video_model_name(
            "doubao-seedance-2-0-260128",
            "r2v",
            "seedance2",
        )
        == "doubao-seedance-2-0-260128"
    )
    # HappyHorse still derives for every mode, including the default.
    assert (
        effective_video_model_name("happyhorse-1.1", "r2v", "happyhorse")
        == "happyhorse-1.1-r2v"
    )


def test_effective_name_derives_suffix_for_bare_wan_family() -> None:
    # Bare Wan family names (no mode suffix) must derive the mode suffix for
    # r2v mode, because DashScope only recognizes the full IDs like
    # "wan2.7-r2v", not the bare "wan2.7".
    assert effective_video_model_name("wan2.7", "r2v", "wan") == "wan2.7-r2v"
    assert effective_video_model_name("wan2.6", "r2v", "wan") == "wan2.6-r2v"
    # t2v/i2v derive from the same capability declaration.
    assert effective_video_model_name("wan2.7", "t2v", "wan") == "wan2.7-t2v"
    assert effective_video_model_name("wan2.7", "i2v", "wan") == "wan2.7-i2v"
    # Names with an existing suffix are not re-derived.
    assert (
        effective_video_model_name("wan2.7-r2v", "r2v", "wan") == "wan2.7-r2v"
    )
    assert (
        effective_video_model_name("wan2.7-i2v", "r2v", "wan") == "wan2.7-r2v"
    )
    # Opaque names like "wanx-video" keep the historical byte-identical
    # behaviour (no capability declares them, so nothing derives).
    assert (
        effective_video_model_name("wanx-video", "r2v", "wan") == "wanx-video"
    )


# ── capability matrix ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("backend", "model_name", "expected"),
    [
        ("wan", "wan2.7", {"r2v", "t2v", "i2v"}),
        (
            "wan",
            "wan3.0-video",
            {"r2v", "t2v", "i2v", "video_edit", "video_extend"},
        ),
        ("wan", "happyhorse-1.1", {"r2v", "t2v", "i2v"}),
        ("seedance2", "doubao-seedance-2-5-260628", {"r2v", "t2v", "i2v"}),
        ("seedance2", "doubao-seedance-2-0-260128", {"r2v", "t2v", "i2v"}),
        (
            "seedance2",
            "doubao-seedance-2-0-fast-260128",
            {"r2v", "t2v", "i2v"},
        ),
        (
            "seedance2",
            "doubao-seedance-2-0-mini-260615",
            {"r2v", "t2v", "i2v"},
        ),
        ("veo", "veo-3.1-generate-preview", {"r2v", "t2v", "i2v"}),
        ("veo", "veo-3.1-fast-generate-preview", {"r2v", "t2v", "i2v"}),
        ("veo", "veo-3.1-lite-generate-preview", {"t2v", "i2v"}),
        ("minimax", "MiniMax-Hailuo-2.3", {"t2v", "i2v"}),
        ("minimax", "MiniMax-Hailuo-2.3-Fast", {"i2v"}),
        ("minimax", "MiniMax-Hailuo-02", {"t2v", "i2v"}),
        ("minimax", "S2V-01", {"r2v"}),
        ("kling", "kling-3.0-omni", {"r2v", "t2v", "i2v"}),
        ("kling", "kling-2.6", {"t2v", "i2v"}),
        ("vidu", "viduq3-mix", {"r2v"}),
        ("vidu", "viduq3-turbo", {"r2v", "t2v", "i2v"}),
        ("vidu", "viduq3", {"r2v"}),
        ("vidu", "viduq2-pro", {"r2v", "i2v"}),
        ("vidu", "viduq2", {"r2v", "t2v"}),
    ],
)
def test_exact_preset_capability_matrix(backend, model_name, expected) -> None:
    assert video_model_supported_modes(model_name, backend) == expected


def test_hosted_single_model_capabilities_do_not_inherit_provider_union() -> (
    None
):
    assert video_model_supported_modes(
        "kling/kling-v3-video-generation",
        "wan",
    ) == {"t2v", "i2v"}
    assert video_model_supported_modes(
        "vidu/viduq3-mix_reference2video",
        "wan",
    ) == {"r2v"}
    unknown = video_model_capability_payload("private-video-gateway", "wan")
    assert unknown["known"] is False
    assert unknown["supportedModes"] == []


@pytest.mark.parametrize(
    ("model_name", "wrong_protocol"),
    [
        ("kling-3.0-omni", "wan"),
        ("kling/kling-v3-omni-video-generation", "kling"),
        ("viduq3-turbo", "wan"),
        ("vidu/viduq3-mix_reference2video", "vidu"),
        ("veo-3.1-generate-preview", "wan"),
        ("doubao-seedance-2-5-260628", "wan"),
    ],
)
def test_model_id_on_the_wrong_protocol_fails_closed(
    model_name,
    wrong_protocol,
) -> None:
    capability = video_model_capability_payload(
        model_name,
        wrong_protocol,
    )
    assert capability["known"] is False
    assert capability["supportedModes"] == []


def test_backend_key_detection() -> None:
    assert video_backend_key("happyhorse-1.1-r2v") == "happyhorse"
    assert video_backend_key("wan2.7-r2v") == "wan"
    assert video_backend_key("doubao-seedance-2-0-260128") == "seedance2"
    assert video_backend_key("doubao-seedance-2-5-260628") == "seedance2"
    assert video_backend_key("wan2.7-r2v", "seedance2") == "seedance2"
    assert video_backend_key("veo-3.1-generate-preview") == "veo"
    assert video_backend_key("MiniMax-Hailuo-2.3") == "minimax"
    assert video_backend_key("S2V-01") == "minimax"
    # Kling/Vidu map onto one family key regardless of the channel.
    assert (
        video_backend_key("kling/kling-v3-omni-video-generation", "wan")
        == "kling"
    )
    assert video_backend_key("kling-3.0-omni", "kling") == "kling"
    assert (
        video_backend_key("vidu/viduq3-mix_reference2video", "wan") == "vidu"
    )
    assert video_backend_key("viduq3-mix", "vidu") == "vidu"


def test_validate_video_mode_rejects_unsupported_pairs() -> None:
    assert (
        validate_video_mode("happyhorse", "happyhorse-1.0", "video_edit")
        == "video_edit"
    )
    assert validate_video_mode("wan", "wan2.7-r2v", "") == "r2v"
    assert (
        validate_video_mode("seedance2", "doubao-seedance-2-5-260628", "t2v")
        == "t2v"
    )
    with pytest.raises(ValueError, match="不支持 mode=video_edit"):
        validate_video_mode("wan", "wan2.7-r2v", "video_edit")
    with pytest.raises(ValueError, match="不支持 mode=t2v"):
        validate_video_mode("vidu", "vidu/viduq3-mix_reference2video", "t2v")
    with pytest.raises(ValueError, match="未知的视频生成 mode"):
        validate_video_mode("wan", "wan2.7-r2v", "remix")


# ── mode payloads ────────────────────────────────────────────────────────────


def test_happyhorse_video_edit_payload_shape(monkeypatch) -> None:
    captured: dict = {}
    _bind(monkeypatch, "happyhorse-1.0-r2v", captured)

    asyncio.run(
        video_model.submit_video_task(
            "把场景改成黄昏",
            mode="video_edit",
            video_url="/generated/source.mp4",
            reference_image_url_list=["/generated/style.png"],
            resolution="720P",
            generate_audio=False,
        ),
    )

    body = captured["body"]
    assert body["model"] == "happyhorse-1.0-video-edit"
    assert body["input"]["media"] == [
        {"type": "video", "url": "oss://dashscope-instant/source.mp4"},
        {
            "type": "reference_image",
            "url": "oss://dashscope-instant/style.png",
        },
    ]
    # Duration/ratio follow the input video; audio_setting maps
    # generateAudio=False onto keeping the original track.
    assert body["parameters"] == {
        "resolution": "720P",
        "watermark": False,
        "audio_setting": "origin",
    }


def test_wan_video_edit_is_rejected(monkeypatch) -> None:
    _bind(monkeypatch, "wan2.7-r2v")
    with pytest.raises(ModelError, match="不支持 mode=video_edit"):
        asyncio.run(
            video_model.submit_video_task(
                "改成黄昏",
                mode="video_edit",
                video_url="/generated/source.mp4",
            ),
        )


# ── mode input contracts ─────────────────────────────────────────────────────


def test_t2v_rejects_reference_media(monkeypatch) -> None:
    _bind(monkeypatch, "happyhorse-1.1-r2v")
    with pytest.raises(ModelError, match="text-only"):
        asyncio.run(
            video_model.submit_video_task(
                "prompt",
                mode="t2v",
                reference_image_url="/generated/ref.png",
            ),
        )


def test_i2v_requires_first_frame(monkeypatch) -> None:
    _bind(monkeypatch, "happyhorse-1.1-r2v")
    with pytest.raises(ModelError, match="requires firstFrameRef"):
        asyncio.run(video_model.submit_video_task("prompt", mode="i2v"))


def test_video_edit_requires_video(monkeypatch) -> None:
    _bind(monkeypatch, "happyhorse-1.0-r2v")
    with pytest.raises(ModelError, match="requires videoRef"):
        asyncio.run(video_model.submit_video_task("prompt", mode="video_edit"))


def test_i2v_first_frame_must_be_an_image(monkeypatch) -> None:
    _bind(monkeypatch, "happyhorse-1.1-r2v")
    with pytest.raises(ModelError, match="must be an image"):
        asyncio.run(
            video_model.submit_video_task(
                "prompt",
                mode="i2v",
                first_frame_url="/generated/clip.mp4",
            ),
        )


def test_happyhorse_11_video_edit_rejected_before_provider(
    monkeypatch,
) -> None:
    captured: dict = {}
    _bind(monkeypatch, "happyhorse-1.1-r2v", captured)

    with pytest.raises(ModelError, match="不支持 mode=video_edit"):
        asyncio.run(
            video_model.submit_video_task(
                "把场景改成黄昏",
                mode="video_edit",
                video_url="/generated/source.mp4",
                resolution="720P",
            ),
        )
    assert not captured


# ── prompt guidance ──────────────────────────────────────────────────────────


# One matrix test intentionally compares every provider to catch syntax leaks
# between adjacent model families.
# pylint: disable-next=too-many-statements
def test_guidance_describes_the_mode_matrix_per_model() -> None:
    happyhorse = video_model_prompt_guidance("happyhorse-1.1-r2v")
    assert "生成模式矩阵" in happyhorse
    assert "不支持的 mode（video_edit, video_extend" in happyhorse
    assert "`[Image 1]`、`[Image 2]`" in happyhorse
    assert "1–9 张图片" in happyhorse
    assert "3–15 秒" in happyhorse
    assert "分辨率仅支持 720P/1080P" in happyhorse

    happyhorse_10 = video_model_prompt_guidance("happyhorse-1.0-r2v")
    assert "video_edit：" in happyhorse_10
    assert "只取前 15 秒" in happyhorse_10

    wan = video_model_prompt_guidance("wan2.7-r2v")
    assert "不支持的 mode（video_edit, video_extend" in wan
    # Canonical [Image N] is now the authoring form for every model; what
    # differs is the rendered wire syntax the guidance describes below it.
    assert "`[Image 1]`、`[Image 2]`" in wan
    assert "Runtime 会在提交前把它渲染成" in wan
    assert "图1、图2" in wan
    assert "Image 1" in wan
    assert "图片与视频" in wan
    assert "不得使用 Wan 2.6 的 `character1`" in wan
    for configured_suffix in ("i2v", "t2v"):
        configured = video_model_prompt_guidance(
            f"wan2.7-{configured_suffix}",
        )
        assert "Wan 2.7：" in configured
        assert "报告阻塞" not in configured

    wan_26 = video_model_prompt_guidance("wan2.6-r2v")
    assert "`character1`、`character2`" in wan_26
    assert "图片/视频混合总顺序" in wan_26
    assert "Wan 2.7 的“图1/视频1”" in wan_26
    for configured_suffix in ("i2v", "t2v"):
        configured = video_model_prompt_guidance(
            f"wan2.6-{configured_suffix}",
        )
        assert "Wan 2.6：" in configured
        assert "报告阻塞" not in configured

    wan3 = video_model_prompt_guidance("wan3.0-video")
    assert "All-in-One" in wan3
    assert "图1、图2" in wan3
    assert "图片最多 10 张" in wan3
    assert "视频最多 5 个" in wan3
    assert "2–30 秒" in wan3

    seedance = video_model_prompt_guidance("doubao-seedance-2-0-260128")
    assert "图片最多 9 张" in seedance
    assert "视频最多 3 个" in seedance
    assert "合计最多 12 个" in seedance
    assert "不支持的 mode（video_edit, video_extend" in seedance
    assert "`image1`" in seedance
    assert "`video1`" in seedance
    assert "中文 Prompt 用“图片1、图片2" in seedance
    assert "不要把 Wan 的“图1”当成统一语法" in seedance
    assert "镜头 1 / 镜头 2" in seedance
    assert "不写时间戳" in seedance
    assert "最终视频不继承宫格、边框、编号、箭头" in seedance

    seedance_25 = video_model_prompt_guidance("doubao-seedance-2-5-260628")
    assert "图片最多 30 张" in seedance_25
    assert "[4, 30] 秒" in seedance_25
    assert "整数秒时间段" in seedance_25
    assert "区间必须连续、无空档" in seedance_25
    assert "3–6 个可执行时间段" in seedance_25
    assert "每段只写一个核心状态变化" in seedance_25

    veo = video_model_prompt_guidance("veo-3.1-generate-preview")
    assert "4/6/8 秒" in veo
    assert "仅支持 1–3 张图片" in veo
    assert "结构化 `referenceImages`" in veo
    assert "不要把虚构编号写进最终 Prompt" in veo
    veo_lite = video_model_prompt_guidance("veo-3.1-lite-generate-preview")
    assert "官方不支持 r2v" in veo_lite

    # Kling guidance follows the configured channel's contract.
    kling_bailian = video_model_prompt_guidance(
        "kling/kling-v3-omni-video-generation",
    )
    assert "<<<image_N>>>" in kling_bailian
    assert "storyboard 是 `<<<image_1>>>`" in kling_bailian
    assert "图片最多 7 张" in kling_bailian
    kling_direct = video_model_prompt_guidance("kling-3.0-omni")
    assert "@image_N" in kling_direct
    assert "不得使用百炼的三尖括号语法" in kling_direct
    assert "720p/1080p/4k" in kling_direct

    minimax = video_model_prompt_guidance("S2V-01")
    assert "S2V-01" in minimax
    assert "结构化 `subject_reference`" in minimax
    assert "没有官方图片序号标记" in minimax

    vidu_bailian = video_model_prompt_guidance(
        "vidu/viduq3-mix_reference2video",
    )
    assert "[1, 16] 秒" in vidu_bailian
    assert "“图1为…；图2为…”" in vidu_bailian
    assert "不发明 `视频N`" in vidu_bailian
    assert "不支持的 mode（t2v, i2v, video_edit, video_extend" in vidu_bailian
    vidu_direct = video_model_prompt_guidance("viduq3-mix")
    assert "720p/1080p" in vidu_direct
    assert "结构化 `images`/`videos`" in vidu_direct
    assert "这里不会渲染出任何位置标记" in vidu_direct


def test_duration_guidance_has_no_global_creator_default() -> None:
    happyhorse = video_model_duration_guidance("happyhorse-1.1")
    assert "3–15 秒整数" in happyhorse
    assert "3 秒短段合法" in happyhorse
    assert "30 秒单段不合法" in happyhorse

    seedance_25 = video_model_duration_guidance(
        "doubao-seedance-2-5-260628",
    )
    assert "4–30 秒整数" in seedance_25
    assert "30 秒长段" in seedance_25
    assert "不套用 8–10 秒默认值" in seedance_25
    assert "30 秒上限内尽量用一个生成单元完整呈现" in seedance_25
    # Seedance 2.5 rejects 3s; the short-unit floor must follow the model.
    assert "4–6 秒短段" in seedance_25
    assert "3–6 秒短段" not in seedance_25
    # The -1 contract lives in prompt guidance, not duration guidance.
    assert "不使用 -1 自动时长" not in seedance_25
    assert "向上取整" in seedance_25
    assert "按项目实际目标时长计算" in seedance_25
    assert "自然等分也成立" in seedance_25
    # Story-first ordering: hard cuts justify segments, camera moves don't.
    assert "转场进入新空间不算拆段理由" in seedance_25
    assert "不等长是常态" in seedance_25

    happywan = video_model_duration_guidance("happywan-prime")
    assert "2–45 秒整数" in happywan
    assert "45 秒上限内尽量用一个生成单元完整呈现" in happywan
    assert "10 秒左右切断" in happywan
    # Equal-split arithmetic (60/3=20) must not drive unit durations.
    assert "均分反推单段时长" in happywan
    assert "向上取整" in happywan
    assert "按项目实际目标时长计算" in happywan
    assert "3–6 秒短段" in happywan
    # Equal beats are allowed; only arithmetic-derived splits are banned.
    assert "可以合并成接近上限的长单元" in happywan
    assert "自然等分也成立" in happywan
    assert "才算硬切点" in happywan
    assert "二次拆分" in happywan
    assert "相邻段之间没有硬切点时也应合并" in happywan
    happywan_prompt = video_model_prompt_guidance("happywan")
    assert "超过 45 秒时上游自动只取前 45 秒" in happywan_prompt
    assert "超过 15 秒时上游自动只取前 15 秒" not in happywan_prompt

    wan3 = video_model_duration_guidance("wan3.0-video")
    assert "2–30 秒整数" in wan3
    assert "30 秒上限内尽量用一个生成单元完整呈现" in wan3
    assert "均分反推单段时长" in wan3
    assert "向上取整" in wan3
    assert "按项目实际目标时长计算" in wan3
    assert "3–6 秒短段" in wan3
    assert "可以合并成接近上限的长单元" in wan3
    assert "自然等分也成立" in wan3
    assert "转场进入新空间不算拆段理由" in wan3
    assert "不等长是常态" in wan3

    seedance_20 = video_model_duration_guidance(
        "doubao-seedance-2-0-260128",
    )
    assert "上限内尽量" not in seedance_20
    # Low-ceiling families inherit the one-line short-unit cadence instead.
    assert "上限较低（15 秒）" in seedance_20
    assert "才在内部动作闭环处二次拆分" in seedance_20
    assert "不得为了凑满单段而把连续动作切碎" in seedance_20

    veo = video_model_duration_guidance("veo-3.1-generate-preview")
    assert "只支持 4、6 或 8 秒" in veo
    assert "r2v 或 1080p/4k 时必须为 8 秒" in veo
    assert "。 不得" not in veo
    # Short-capability families must not inherit the long-unit cadence.
    assert "上限内尽量" not in veo
    assert "均分反推" not in veo

    vidu = video_model_duration_guidance("VIDUQ2-PRO")
    assert "1–10 秒整数" in vidu
    assert "报告阻塞" not in vidu
    assert "上限内尽量" not in vidu


def test_generation_max_duration_mirrors_duration_guidance_tables() -> None:
    # The render-review cut audit computes ceil(target / cap) from this
    # helper, so it must agree with the guidance tables the planner sees.
    assert video_generation_max_duration_seconds("happywan") == 45.0
    assert video_generation_max_duration_seconds("wan3.0-video") == 30.0
    assert (
        video_generation_max_duration_seconds("doubao-seedance-2-0-260128")
        == 15.0
    )
    assert (
        video_generation_max_duration_seconds("doubao-seedance-2-5-260628")
        == 30.0
    )
    assert (
        video_generation_max_duration_seconds("veo-3.1-generate-preview")
        == 8.0
    )
    assert (
        video_generation_max_duration_seconds(
            "kling/kling-v3-omni-video-generation",
        )
        == 15.0
    )
    # Unknown models have no deterministic table: callers must not guess.
    assert video_generation_max_duration_seconds("mystery-model-9000") is None


def test_generation_max_duration_resolves_minimax_per_model() -> None:
    # MiniMax families differ (the submit-side matrix validates each
    # separately); a flat 10s misprices T2V-01 and the H3 generation.
    assert video_generation_max_duration_seconds("T2V-01") == 6.0
    assert video_generation_max_duration_seconds("I2V-01-Director") == 6.0
    assert video_generation_max_duration_seconds("S2V-01") == 6.0
    assert video_generation_max_duration_seconds("MiniMax-H3") == 15.0
    assert video_generation_max_duration_seconds("MiniMax-H3-Max") == 15.0
    assert video_generation_max_duration_seconds("MiniMax-Hailuo-2.3") == 10.0
    assert video_generation_max_duration_seconds("MiniMax-Hailuo-02") == 10.0
    # An explicit SGLang protocol keeps the same family ceilings.
    assert (
        video_generation_max_duration_seconds("MiniMax-H3", "minimax_sglang")
        == 15.0
    )


def test_minimax_duration_guidance_names_the_h3_range() -> None:
    h3 = video_model_duration_guidance("MiniMax-H3")
    assert "4–15" in h3
    h3_max = video_model_duration_guidance("MiniMax-H3-Max")
    assert "5–15" in h3_max


def test_minimax_sglang_h3_variants_keep_the_h3_contract() -> None:
    # Self-hosted H3-Base variants render 768P at 4-15s; planning must get
    # the same range the audit ceiling (15s) assumes instead of "no table".
    for name in ("MiniMax-H3-fl2va", "MiniMax-H3-ref2va"):
        guidance = video_model_duration_guidance(name, "minimax_sglang")
        assert "4–15" in guidance, name
        assert "没有可注入" not in guidance, name
        assert (
            video_generation_max_duration_seconds(name, "minimax_sglang")
            == 15.0
        )


def test_happywan_prompt_guidance_keeps_timeline_durations_integer() -> None:
    guidance = video_model_prompt_guidance("happywan")
    assert "时间线规划不使用" in guidance
    assert "-1 仅由 Runtime 在 video_edit 入口内部使用" in guidance
    assert "（或 -1 智能时长）" not in guidance


def test_seedance_prompt_guidance_keeps_timeline_durations_integer() -> None:
    guidance = video_model_prompt_guidance(
        "doubao-seedance-2-5-260628",
    )
    assert "时间线规划必须写整数秒" in guidance
    assert "不使用 -1 自动时长" in guidance
    assert "或 -1 表示模型自动规划时长" not in guidance


@pytest.mark.parametrize(
    ("model", "backend", "language", "prompt", "violates"),
    [
        ("happyhorse-1.1", "wan", "zh-CN", "[Image 1] 是分镜。", False),
        ("happyhorse-1.1", "wan", "zh-CN", "图1是分镜。", True),
        ("wan2.7-i2v", "wan", "zh-CN", "图1是分镜。", False),
        ("wan2.6-t2v", "wan", "en-US", "character1 is storyboard.", False),
        (
            "doubao-seedance-2-5-260628",
            "seedance2",
            "zh-CN",
            "图片1提供动作链。",
            False,
        ),
        (
            "kling/kling-v3-omni-video-generation",
            "kling",
            "zh-CN",
            "<<<image_1>>> establishes action.",
            False,
        ),
        (
            "veo-3.1-generate-preview",
            "veo",
            "en-US",
            "The storyboard establishes action.",
            False,
        ),
        (
            # Canonical [Image N] is legitimate even for a structured-reference
            # model: the runtime rewrites it to ordinal prose, so it never
            # reaches the provider as an invented token.
            "veo-3.1-generate-preview",
            "veo",
            "en-US",
            "[Image 1] establishes action.",
            False,
        ),
        (
            # A provider's own token still is invented here.
            "veo-3.1-generate-preview",
            "veo",
            "en-US",
            "图1 establishes action.",
            True,
        ),
        (
            # 地图/构图 are ordinary words; the digit belongs to the prose,
            # not to a reference marker, so scene description must survive.
            "veo-3.1-generate-preview",
            "veo",
            "zh-CN",
            "英雄站在世界地图1角，构图1/3 留白。",
            False,
        ),
        (
            "minimax-hailuo-02",
            "minimax",
            "zh-CN",
            "特写拼图1块被推入画面。",
            False,
        ),
    ],
)
def test_storyboard_reference_authoring_check_is_model_specific(
    model,
    backend,
    language,
    prompt,
    violates,
) -> None:
    result = video_prompt_storyboard_reference_violation(
        prompt,
        model,
        backend,
        language=language,
    )
    assert (result is not None) is violates


# ---------------------------------------------------------------------------
# Backend channel selection follows the user configuration
# ---------------------------------------------------------------------------


def _bind_selection(monkeypatch, *, model="", base_url="", section=None):
    monkeypatch.setattr(
        model_config,
        "get_request_tool_config",
        lambda tool: {},
    )
    monkeypatch.setattr(model_config, "get_video_model_name", lambda: model)
    monkeypatch.setattr(model_config, "get_video_base_url", lambda: base_url)
    monkeypatch.setattr(
        model_config,
        "_get_user_config",
        lambda: {"video": section or {}},
    )


@pytest.mark.parametrize(
    ("protocol", "expected"),
    [
        ("DashScope（百炼）", "wan"),
        ("Aliyun Token Plan", "wan"),
        ("Volcano Engine（火山引擎）", "seedance2"),
        ("Google Gemini（Veo）", "veo"),
        ("MiniMax（海螺）", "minimax"),
        # Contains both "minimax" and "sglang": the sglang check must win.
        ("MiniMax H3（SGLang 自部署）", "minimax_sglang"),
        ("Kling（可灵官方）", "kling"),
        ("Vidu（官方）", "vidu"),
    ],
)
def test_backend_follows_the_saved_protocol(
    monkeypatch,
    protocol,
    expected,
) -> None:
    """The channel is the user's protocol choice, never the model name."""

    _bind_selection(
        monkeypatch,
        # A Kling model name must not override the configured protocol.
        model="kling-3.0-omni",
        section={"enabled": True, "protocol": protocol},
    )
    assert model_config.get_video_backend() == expected


def test_kling_and_vidu_names_do_not_select_a_channel(monkeypatch) -> None:
    # Without a protocol, the configured endpoint host decides — and
    # without either hint the DashScope default wins even for kling/vidu
    # model names.
    _bind_selection(
        monkeypatch,
        model="kling-3.0-omni",
        base_url="https://api-singapore.klingai.com",
    )
    assert model_config.get_video_backend() == "kling"
    _bind_selection(
        monkeypatch,
        model="viduq3-mix",
        base_url="https://api.vidu.com",
    )
    assert model_config.get_video_backend() == "vidu"
    _bind_selection(
        monkeypatch,
        model="kling/kling-v3-omni-video-generation",
        base_url="https://dashscope.aliyuncs.com/api/v1",
    )
    assert model_config.get_video_backend() == "wan"
    _bind_selection(monkeypatch, model="viduq3-mix", base_url="")
    assert model_config.get_video_backend() == "wan"


# ---------------------------------------------------------------------------
# HappyHorse r2v provider
# ---------------------------------------------------------------------------


def test_happyhorse_models_route_to_wan_backend(patch_attributes) -> None:
    token = model_config.set_request_tool_configs({})
    try:
        for model in ("happyhorse-1.1-r2v", "HappyHorse-1.0-R2V"):
            patch_attributes(
                model_config,
                get_video_model_name=lambda value=model: value,
                get_video_base_url=lambda: "https://dashscope.aliyuncs.com/api/v1",
            )
            assert model_config.get_video_backend() == "wan"
    finally:
        model_config.reset_request_tool_configs(token)


def test_file_execution_preserves_distinct_version_slots_with_same_url(
    monkeypatch,
):
    captured = {}
    _bind(monkeypatch, "happyhorse-1.1-r2v", captured)
    asyncio.run(
        video_model.submit_video_task(
            "[Image 2] is the character. [Image 3] is the scene.",
            reference_image_url="/generated/storyboard.png",
            reference_image_url_list=[
                "/generated/same.png",
                "/generated/same.png",
            ],
            preserve_reference_slots=True,
            ratio="16:9",
            duration=5,
            resolution="720p",
        ),
    )
    media = captured["body"]["input"]["media"]
    assert [item["url"] for item in media] == [
        "oss://dashscope-instant/storyboard.png",
        "oss://dashscope-instant/same.png",
        "oss://dashscope-instant/same.png",
    ]


def test_happyhorse_submit_body_omits_prompt_extend(monkeypatch) -> None:
    captured: dict = {}
    _bind(monkeypatch, "happyhorse-1.1-r2v", captured)

    task_id = asyncio.run(
        video_model.submit_video_task(
            "[Image 1]中的角色向前走",
            reference_image_url="/generated/storyboard.png",
            reference_image_url_list=["/generated/anchor.png"],
            ratio="16:9",
            duration=5,
            resolution="720p",
        ),
    )

    assert task_id == "task-mode-1"
    body = captured["body"]
    assert body["model"] == "happyhorse-1.1-r2v"
    assert "prompt_extend" not in body["parameters"]
    assert body["parameters"]["resolution"] == "720P"
    assert body["parameters"]["ratio"] == "16:9"
    assert body["parameters"]["duration"] == 5
    # Without an explicit watermark argument, no provider watermark is added.
    assert body["parameters"]["watermark"] is False
    assert [item["type"] for item in body["input"]["media"]] == [
        "reference_image",
        "reference_image",
    ]
    assert captured["headers"]["X-DashScope-Async"] == "enable"


def test_wan_submit_body_keeps_prompt_extend(monkeypatch) -> None:
    captured: dict = {}
    _bind(monkeypatch, "wan2.7-r2v", captured)

    asyncio.run(
        video_model.submit_video_task(
            "角色向前走",
            reference_image_url="/generated/storyboard.png",
            ratio="16:9",
            duration=5,
            resolution="720p",
        ),
    )

    assert captured["body"]["parameters"]["prompt_extend"] is False


@pytest.mark.parametrize("mode", ["t2v", "i2v", "r2v"])
def test_wan3_all_in_one_payload_uses_official_shared_parameters(
    monkeypatch,
    mode,
) -> None:
    captured: dict = {}
    _bind(monkeypatch, "wan3.0-video", captured)
    kwargs = {
        "mode": mode,
        "ratio": "adaptive",
        "duration": 30,
        "resolution": "480p",
        "generate_audio": False,
    }
    if mode == "i2v":
        kwargs["first_frame_url"] = "/generated/storyboard.png"
    elif mode == "r2v":
        kwargs["reference_image_url_list"] = [
            "/generated/storyboard.png",
            "/generated/anchor.png",
        ]

    asyncio.run(video_model.submit_video_task("镜头缓慢推进", **kwargs))

    body = captured["body"]
    assert body["model"] == "wan3.0-video"
    assert body["parameters"] == {
        "resolution": "480P",
        "ratio": "adaptive",
        "watermark": False,
        "duration": 30,
        "audio": False,
        "prompt_extend": True,
    }
    assert body["parameters"]["prompt_extend"] is True


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"duration": 31}, "duration must"),
        ({"resolution": "4K"}, "resolution must"),
        ({"ratio": "21:9"}, "ratio must"),
    ],
)
def test_wan3_rejects_unsupported_parameters_before_submission(
    monkeypatch,
    kwargs,
    message,
) -> None:
    _bind(monkeypatch, "wan3.0-video")
    with pytest.raises(ModelError, match=message):
        asyncio.run(
            video_model.submit_video_task(
                "prompt",
                mode="t2v",
                **kwargs,
            ),
        )


def test_happyhorse_rejects_video_reference(monkeypatch) -> None:
    _bind(monkeypatch, "happyhorse-1.1-r2v")

    async def fake_resolve(url: str, backend: str):
        del url, backend
        return "oss://dashscope-instant/clip.mp4", "video"

    monkeypatch.setattr(
        video_model,
        "_resolve_reference_media_url",
        fake_resolve,
    )

    with pytest.raises(ModelError, match="不支持参考视频"):
        asyncio.run(
            video_model.submit_video_task(
                "prompt",
                reference_image_url="/generated/clip.mp4",
                ratio="16:9",
                duration=5,
                resolution="720P",
            ),
        )


def test_happyhorse_requires_one_to_nine_references(monkeypatch) -> None:
    _bind(monkeypatch, "happyhorse-1.1-r2v")

    with pytest.raises(ModelError, match="至少需要 1 个参考图像或参考视频"):
        asyncio.run(
            video_model.submit_video_task(
                "prompt",
                ratio="16:9",
                duration=5,
                resolution="720P",
            ),
        )

    too_many = [f"/generated/ref-{index}.png" for index in range(10)]
    with pytest.raises(ModelError, match="参考图像最多 9"):
        asyncio.run(
            video_model.submit_video_task(
                "prompt",
                reference_image_url_list=too_many,
                ratio="16:9",
                duration=5,
                resolution="720P",
            ),
        )


def test_happyhorse_validates_resolution_ratio_and_duration(
    monkeypatch,
) -> None:
    _bind(monkeypatch, "happyhorse-1.1-r2v")

    for match, kwargs in (
        (
            "resolution must be one of",
            {"ratio": "16:9", "duration": 5, "resolution": "480P"},
        ),
        (
            "ratio must be one of",
            {"ratio": "auto", "duration": 5, "resolution": "720P"},
        ),
        (
            "duration must be an integer",
            {"ratio": "16:9", "duration": 2, "resolution": "720P"},
        ),
    ):
        with pytest.raises(ModelError, match=match):
            asyncio.run(
                video_model.submit_video_task(
                    "prompt",
                    reference_image_url="/generated/ref.png",
                    **kwargs,
                ),
            )


# ---------------------------------------------------------------------------
# Reference media transport
# ---------------------------------------------------------------------------


def _png_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (8, 8), color="red").save(output, format="PNG")
    return output.getvalue()


def _noise_png_bytes() -> bytes:
    """Deterministic noise PNG: ~31KB raw, ~11KB as an optimised JPEG.

    The gap lets a test put the inline ceiling between the two, so the
    downscale path is exercised without building a 20MB fixture.
    """
    output = io.BytesIO()
    Image.effect_noise((128, 128), 128).convert("RGB").save(
        output,
        format="PNG",
    )
    return output.getvalue()


def test_seedance_reference_media_becomes_base64_data_url(
    monkeypatch,
    tmp_path,
) -> None:
    image = tmp_path / "ref.png"
    image.write_bytes(_png_bytes())
    monkeypatch.setattr(
        model_config,
        "get_video_model_name",
        lambda: "seedance-2.0",
    )

    url, kind = asyncio.run(
        video_model._resolve_reference_media_url(image.as_uri(), "seedance2"),
    )

    assert url.startswith("data:image/png;base64,")
    assert kind == "image"


def test_seedance_local_reference_video_is_rejected(
    monkeypatch,
    tmp_path,
) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"mp4")
    monkeypatch.setattr(
        model_config,
        "get_video_model_name",
        lambda: "seedance-2.0",
    )

    with pytest.raises(ModelError, match="public HTTP\\(S\\) URLs"):
        asyncio.run(
            video_model._resolve_reference_media_url(
                clip.as_uri(),
                "seedance2",
            ),
        )


def test_token_plan_wan_reference_inlines_base64(
    monkeypatch,
    patch_attributes,
    tmp_path,
) -> None:
    """A Token Plan key has no upload route, so a local wan reference image
    inlines as a Base64 data URL (HappyHorse/Wan media[].url accepts it)."""
    image = tmp_path / "ref.png"
    image.write_bytes(_png_bytes())
    patch_attributes(
        model_config,
        get_video_model_name=lambda: "happyhorse-1.1-i2v",
        get_video_base_url=lambda: "https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1",
    )

    async def refuse_upload(*args, **kwargs):
        raise AssertionError("Token Plan video reference reached uploads")

    monkeypatch.setattr(
        video_model,
        "upload_reference_file_for_provider",
        refuse_upload,
    )

    url, kind = asyncio.run(
        video_model._resolve_reference_media_url(image.as_uri(), "wan"),
    )

    assert url.startswith("data:image/png;base64,")
    assert kind == "image"


def test_token_plan_wan_reference_video_needs_public_url(
    patch_attributes,
    tmp_path,
) -> None:
    """A local reference video/audio has no Base64 channel on Token Plan."""
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"mp4")
    patch_attributes(
        model_config,
        get_video_model_name=lambda: "happyhorse-1.1-i2v",
        get_video_base_url=lambda: "https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1",
    )

    with pytest.raises(ModelError, match="公网"):
        asyncio.run(
            video_model._resolve_reference_media_url(clip.as_uri(), "wan"),
        )


def test_token_plan_wan_oversized_reference_downscales(
    monkeypatch,
    patch_attributes,
    tmp_path,
) -> None:
    """An oversized local reference shrinks instead of failing the request.

    Inlining is the only channel a Token Plan key has, so refusing an image
    the ladder can fit under the 20MB ceiling would lose a generation the
    provider could have served. The payload becomes JPEG, so the data URL
    must say jpeg rather than keep the source PNG suffix.
    """
    patch_attributes(
        model_config,
        get_video_model_name=lambda: "happyhorse-1.1-i2v",
        get_video_base_url=lambda: "https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1",
    )
    monkeypatch.setattr(
        video_model,
        "VIDEO_TOKEN_PLAN_INLINE_IMAGE_MAX_BYTES",
        20_000,
    )

    async def refuse_upload(*args, **kwargs):
        raise AssertionError("Token Plan video reference reached uploads")

    monkeypatch.setattr(
        video_model,
        "upload_reference_file_for_provider",
        refuse_upload,
    )
    raw = _noise_png_bytes()
    assert len(raw) > 20_000
    image = tmp_path / "big.png"
    image.write_bytes(raw)

    url, kind = asyncio.run(
        video_model._resolve_reference_media_url(image.as_uri(), "wan"),
    )

    assert url.startswith("data:image/jpeg;base64,")
    assert kind == "image"
    payload = base64.b64decode(url.split(",", 1)[1])
    assert len(payload) <= 20_000
    assert len(payload) < len(raw)


def test_token_plan_wan_unshrinkable_reference_fails_fast(
    monkeypatch,
    patch_attributes,
    tmp_path,
) -> None:
    """A reference that cannot fit must not be marked retryable.

    The ceiling is a provider constant, so the failure is permanent; a
    retryable verdict would burn MAX_RETRIES x RETRY_BACKOFF_BASE seconds on
    a request that cannot succeed and surface a transport-flavoured message
    instead of the guidance the user can act on.
    """
    patch_attributes(
        model_config,
        get_video_model_name=lambda: "happyhorse-1.1-i2v",
        get_video_base_url=lambda: "https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1",
    )
    # Below the payload size, so the downscale path runs; the bytes are not
    # an image, so no ladder rung can rescue them.
    monkeypatch.setattr(
        video_model,
        "VIDEO_TOKEN_PLAN_INLINE_IMAGE_MAX_BYTES",
        8,
    )
    blob = tmp_path / "ref.bin"
    blob.write_bytes(b"not an image")

    with pytest.raises(ModelError, match="20MB") as excinfo:
        asyncio.run(
            video_model._resolve_reference_media_url(blob.as_uri(), "wan"),
        )

    assert excinfo.value.retryable is False
    assert "transport failed" not in str(excinfo.value)


def test_wan_reference_media_uses_dashscope_temp_upload(
    monkeypatch,
    patch_attributes,
    tmp_path,
) -> None:
    image = tmp_path / "ref.png"
    image.write_bytes(_png_bytes())
    monkeypatch.setattr(
        model_config,
        "get_video_model_name",
        lambda: "wan2.7-r2v",
    )
    monkeypatch.setattr(model_config, "get_video_api_key", lambda: "video-key")
    # The transport is chosen from the endpoint, so pin the section to Bailian:
    # this case is about the model-bound temporary upload staying available.
    patch_attributes(
        model_config,
        get_video_protocol=lambda: "DashScope（百炼）",
        get_video_base_url=lambda: "https://dashscope.aliyuncs.com/api/v1",
    )

    observed = {}

    async def fake_upload(
        path,
        *,
        api_key: str,
        model_name: str,
        media_type: str,
        **_provider,
    ) -> str:
        assert path.read_bytes() == _png_bytes()
        observed["call"] = (path.name, api_key, model_name, media_type)
        return "oss://dashscope-instant/ref.png"

    monkeypatch.setattr(
        video_model,
        "upload_reference_file_for_provider",
        fake_upload,
    )

    url, kind = asyncio.run(
        video_model._resolve_reference_media_url(image.as_uri(), "wan"),
    )

    assert url == "oss://dashscope-instant/ref.png"
    assert kind == "image"
    assert observed["call"] == (
        "ref.png",
        "video-key",
        "wan2.7-r2v",
        "image/png",
    )


# ---------------------------------------------------------------------------
# Official reference-media capability table (fail-closed)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model_name", "expected", "duration_budget"),
    [
        ("happyhorse-1.1-r2v", (9, 0, 9), (None, None)),
        ("wan3.0-video", (10, 5, 15), (15, 30)),
        ("wan2.7-r2v-2026-06-12", (5, 5, 5), (None, None)),
        ("wan2.6-r2v-flash", (5, 3, 5), (None, None)),
        ("doubao-seedance-2-0-260128", (9, 3, 12), (None, None)),
    ],
)
def test_video_reference_capabilities_follow_official_model_limits(
    model_name,
    expected,
    duration_budget,
) -> None:
    capability = video_reference_capability(model_name)

    assert capability is not None
    assert (
        capability.max_reference_images,
        capability.max_reference_videos,
        capability.max_reference_media,
    ) == expected
    assert (
        capability.max_reference_video_duration_seconds,
        capability.max_input_output_duration_seconds,
    ) == duration_budget
    assert capability.documentation_url.startswith("https://")

    # Unknown aliases must stay unknown instead of inheriting Wan guesses.
    assert video_reference_capability("") is None
    assert video_reference_capability("private-video-gateway") is None
    assert video_reference_capability("wan2.8-r2v") is None


@pytest.mark.parametrize(
    ("model_name", "backend", "references", "message"),
    [
        (
            "wan2.7-r2v",
            "wan",
            [f"https://cdn.test/image-{index}.png" for index in range(6)],
            "参考图像最多 5",
        ),
        (
            "wan2.6-r2v",
            "wan",
            [f"https://cdn.test/video-{index}.mp4" for index in range(4)],
            "参考视频最多 3",
        ),
        (
            "doubao-seedance-2-0-260128",
            "seedance2",
            [f"https://cdn.test/video-{index}.mp4" for index in range(4)],
            "参考视频最多 3",
        ),
    ],
)
def test_provider_rejects_video_reference_overflow_before_upload(
    monkeypatch,
    model_name,
    backend,
    references,
    message,
) -> None:
    monkeypatch.setattr(
        model_config,
        "get_video_model_name",
        lambda: model_name,
    )
    monkeypatch.setattr(model_config, "get_video_backend", lambda: backend)
    monkeypatch.setattr(model_config, "get_video_api_key", lambda: "sk-test")

    async def unexpected_upload(*_args, **_kwargs):
        raise AssertionError("reference upload must not run")

    monkeypatch.setattr(
        video_model,
        "_resolve_reference_media_url",
        unexpected_upload,
    )

    with pytest.raises(ModelError, match=message):
        asyncio.run(
            video_model.submit_video_task(
                "prompt",
                reference_image_url_list=references,
            ),
        )


def test_provider_fails_closed_for_unknown_video_model_alias(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        model_config,
        "get_video_model_name",
        lambda: "private-video-gateway",
    )
    monkeypatch.setattr(model_config, "get_video_backend", lambda: "wan")
    monkeypatch.setattr(model_config, "get_video_api_key", lambda: "sk-test")

    with pytest.raises(ModelError, match="VIDEO_MODEL_CAPABILITY_UNKNOWN"):
        asyncio.run(
            video_model.submit_video_task(
                "prompt",
                reference_image_url="https://cdn.test/reference.png",
            ),
        )


def test_wan_remote_reference_passes_through_public_url(monkeypatch) -> None:
    """Public HTTP(S) media is no longer downloaded and re-uploaded.

    DashScope resolves it server-side via X-DashScope-OssResourceResolve,
    which keeps Token Plan API keys (no uploads endpoint access) working.
    """
    monkeypatch.setattr(
        model_config,
        "get_video_model_name",
        lambda: "wan2.7-r2v",
    )
    monkeypatch.setattr(model_config, "get_video_api_key", lambda: "video-key")

    url, kind = asyncio.run(
        video_model._resolve_reference_media_url(
            "https://public.example/remote.mp4",
            "wan",
        ),
    )

    assert url == "https://public.example/remote.mp4"
    assert kind == "video"
