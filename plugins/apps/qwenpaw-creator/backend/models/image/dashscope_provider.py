# -*- coding: utf-8 -*-
# flake8: noqa: E501
# pylint: disable=line-too-long,ungrouped-imports,wrong-import-order
"""DashScope multimodal-generation image provider (qwen-image-2.0-pro).

Endpoint:  POST {IMAGE_BASE_URL}
           (the base URL is already the full
           /api/v1/services/aigc/multimodal-generation/generation path)

Reference images must be publicly reachable URLs; local/generated images are
uploaded through DashScope's model-bound temporary storage (official Bailian
temporary-file upload, 48h TTL) and referenced as ``oss://`` URLs resolved by
the ``X-DashScope-OssResourceResolve: enable`` header.

Text-to-image and instruction editing share this endpoint (qwen-image puts
reference image blocks first and the text instruction last); in-image text
translation is a separate async task on
``/services/aigc/image2image/image-synthesis`` served by ``qwen-mt-image``
and polled through the generic ``/tasks/{task_id}`` API.

Generate/edit calls run in async task mode on every endpoint, including
the AgentScope gateway: the same generation endpoint with
``X-DashScope-Async: enable`` returns a ``task_id`` immediately and the
result is fetched from ``{api_root}/tasks/{task_id}``, so no HTTP exchange
ever spans a render and slow models cannot die as client-side read
timeouts. Queued tasks wait server-side (the experience-officer key
queues up to 200 tasks behind its 10 concurrent renders) instead of
failing the synchronous call outright. Accounts whose API rejects the
header (403) fall back to the synchronous transport transparently and
the discovery is cached for the process lifetime; an endpoint that
answers synchronously despite the header is used as-is.
"""

import asyncio

import httpx

import os

from pathlib import Path

from models import config as model_config
from models.media_transport import (
    downscale_image_to_budget,
    read_reference_media,
    reference_media_data_url,
    upload_reference_bytes_for_provider,
    validate_reference_image_bytes,
)
from models.provider_tasks import note_provider_task
from utils.exceptions import ModelError, redact_urls
from utils.logger import setup_logger
from models.image.base import (
    BaseImageModel,
    _configured_int,
    _configured_value,
    _image_api_key,
    download_remote_image,
    format_http_error_detail,
    reference_download_model_error,
)

logger = setup_logger("model.image.dashscope")


# Map aspect ratio → DashScope multimodal size string (WIDTH*HEIGHT).
# qwen-image-2.0-pro accepts total pixels between 512*512 and 2048*2048.
DASHSCOPE_SIZE_MAP = {
    "16:9": "1664*928",
    "9:16": "928*1664",
    "1:1": "1328*1328",
    "4:3": "1472*1104",
    "3:4": "1104*1472",
    "3:2": "1472*976",
    "2:3": "976*1472",
}

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
DEFAULT_MODEL_NAME = "qwen-image-2.0-pro"

_GENERATION_SUFFIX = "/services/aigc/multimodal-generation/generation"
_TRANSLATE_SUBMIT_SUFFIX = "/services/aigc/image2image/image-synthesis"
_TRANSLATE_POLL_INTERVAL_SECONDS = 3.0
_TRANSLATE_RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})

# Generate/edit async-task cadence: cheap GETs against the task endpoint.
# The overall deadline stays the provider timeout, so the knob semantics
# are unchanged.
POLL_INTERVAL_SECONDS = 5
POLL_REQUEST_TIMEOUT = 30
SUBMIT_REQUEST_TIMEOUT = 60

# Server-side queue wait is not render time: with the gateway's 200-deep
# queue behind a 10-render key concurrency, a task can wait long before it
# ever runs. Pending/queued waits draw from this budget; once the task is
# RUNNING the render deadline restarts from that moment.
QUEUE_WAIT_SECONDS = 1800

_TASK_TERMINAL_FAILED = ("FAILED", "CANCELED", "UNKNOWN")
_TASK_QUEUED = ("PENDING", "QUEUED")

# Bailian inlines a Base64 reference image only when the original file is
# under 7MB: Base64 inflates the payload ~33% against the 10MB per-image
# cap, and a 7-10MB image must travel as a public URL instead. Token Plan
# has no upload route to mint that URL, so this is the inline ceiling.
TOKEN_PLAN_INLINE_IMAGE_MAX_BYTES = 7 * 1024 * 1024


class DashScopeImageModel(BaseImageModel):
    """DashScope multimodal-generation format, used by qwen-image-2.0-pro."""

    backend_name = "dashscope-multimodal"
    supported_modes = frozenset({"generate", "edit", "translate"})

    # Discovery cache: once an endpoint rejects the async header
    # (403 "does not support asynchronous calls"), stop paying a probe
    # round-trip per image and go straight to the sync transport.
    # Keyed by (api_root, model_name) so a rejecting gateway cannot strip
    # async from a directly-reachable Bailian endpoint sharing this class,
    # and one model that refuses async cannot poison a sibling model behind
    # the same root: async support is decided per endpoint *and* model, so
    # each pair keeps its own verdict. Process restarts naturally re-probe.
    _async_unsupported: set[tuple[str, str]] = set()

    def __init__(
        self,
        model_name: str,
        api_key: str,
        base_url: str,
        timeout: int,
        concurrency: int = 1,
    ) -> None:
        super().__init__(model_name, api_key, timeout, concurrency)
        # The base URL is already the full multimodal-generation endpoint.
        self.base_url = base_url

    @classmethod
    def from_config(cls) -> "DashScopeImageModel":
        """Build from the dedicated key-config system.

        The image model's key/base_url/model are managed independently by the
        frontend key-management UI, which persists them to the dedicated model
        config file (not .env) and are injected into the request-scoped Tool
        Config. Environment variables remain a standalone/local fallback. The
        generic ``IMAGE_*`` values are accepted after provider selection so an
        existing Creator deployment can use its one explicit image endpoint.
        """
        model_name = _configured_value(
            "model",
            "DASHSCOPE_IMAGE_MODEL_NAME",
            os.environ.get(
                "DASHSCOPE_IMAGE_MODEL_NAME",
                os.environ.get("IMAGE_MODEL_NAME", DEFAULT_MODEL_NAME),
            ),
        )
        api_key = _image_api_key(
            "DASHSCOPE_IMAGE_API_KEY",
            os.environ.get(
                "DASHSCOPE_IMAGE_API_KEY",
                os.environ.get("IMAGE_API_KEY", ""),
            ),
        )
        base_url = _configured_value(
            ("base_url", "endpoint"),
            "DASHSCOPE_IMAGE_BASE_URL",
            os.environ.get(
                "DASHSCOPE_IMAGE_BASE_URL",
                os.environ.get("IMAGE_BASE_URL", DEFAULT_BASE_URL),
            ),
        )
        from models.image.base import _mask_key

        logger.info(
            "DashScopeImageModel.from_config | model=%s, api_key=%s, base_url=%s",
            model_name,
            _mask_key(api_key),
            base_url,
        )
        # qwen-image3 multi-reference identity boards and storyboards routinely
        # take several minutes on the synchronous multimodal endpoint.  A
        # 240-second legacy default caused the caller to abandon a possibly
        # billed render and submit another one.  Other DashScope image families
        # keep the 480s baseline while qwen-image3 gets a production-safe wait.
        default_timeout = (
            900
            if model_name.strip().casefold().startswith("qwen-image-3")
            else 480
        )
        return cls(
            model_name=model_name,
            api_key=api_key,
            base_url=base_url,
            # Async-task transport: the submit returns immediately and
            # polling holds no connection, so the deadline can be
            # generous. Field run 2026-08-24: multi-reference qwen-image
            # renders regularly exceed 4 minutes; a 240s deadline
            # abandoned still-running paid tasks and every retry paid
            # for a fresh render. Other image providers keep the 240s
            # IMAGE_TIMEOUT default on purpose: they hold a synchronous
            # HTTP connection for the whole render, where a longer
            # deadline only pins connections on a hung upstream.
            timeout=_configured_int(
                "timeout",
                "DASHSCOPE_IMAGE_TIMEOUT",
                int(
                    os.environ.get(
                        "DASHSCOPE_IMAGE_TIMEOUT",
                        os.environ.get(
                            "IMAGE_TIMEOUT",
                            str(default_timeout),
                        ),
                    )
                    or default_timeout,
                ),
            ),
            concurrency=_configured_int(
                "concurrency",
                "DASHSCOPE_IMAGE_CONCURRENCY",
                int(
                    os.environ.get(
                        "DASHSCOPE_IMAGE_CONCURRENCY",
                        os.environ.get("IMAGE_CONCURRENCY", "0"),
                    )
                    or 0,
                )
                # The provider semaphore must not default below the
                # scheduler's dispatch cap: a mismatch silently
                # serializes renders behind model_slot("image") while
                # the graph shows parallel RUNNING nodes.
                or model_config.get_media_parallelism(),
            ),
        )

    @property
    def generation_url(self) -> str:
        base = self.base_url.rstrip("/")
        suffix = "/services/aigc/multimodal-generation/generation"
        return base if base.endswith(suffix) else f"{base}{suffix}"

    @property
    def _media_via_platform_proxy(self) -> bool:
        """True when this endpoint is the AgentScope model proxy.

        The proxy now carries the async task transport (submit returns a
        task_id, polling uses the shared ``/tasks/{id}`` route), so it no
        longer opts out of async submission. What stays proxy-specific is
        media transport: its key has no identity on the Bailian temporary
        upload API (measured: ``GET /api/v1/uploads?action=getPolicy``
        answers ``401 InvalidApiKey``), so no ``oss://`` reference can ever
        be minted for it and references leave through the proxy's own
        upload endpoint as public HTTPS URLs.
        """
        return model_config.is_agentscope_gateway(
            protocol=model_config.get_image_protocol(),
            base_url=self.base_url,
        )

    @property
    def api_root(self) -> str:
        """The /api/v1 root shared by task submission and polling URLs."""

        base = self.base_url.rstrip("/")
        if base.endswith(_GENERATION_SUFFIX):
            return base[: -len(_GENERATION_SUFFIX)]
        return base

    async def _public_reference_url(
        self,
        raw_url: str,
        *,
        model_name: str | None = None,
        mode: str = "generate",
    ) -> str | None:
        """Return a provider-resolvable URL for one reference image.

        Public HTTP(S) URLs pass through; local/generated media is uploaded
        to DashScope model-bound temporary storage (``oss://`` + resolve
        header), except on a Token Plan endpoint: it has no upload route and
        takes the bytes inline as a Base64 data URL instead. Corrupt local
        references return ``None`` so a stale project file cannot fail the
        whole request.

        ``model_name`` must be the model that will *consume* the URL: a
        temporary upload is bound to the model its policy was issued for
        (see :mod:`models.media_transport`), so translate uploads bind to
        ``qwen-mt-image`` rather than the generation model.

        ``mode`` decides whether an oversized local reference may be shrunk;
        see :meth:`_fit_token_plan_reference`.
        """

        url = raw_url.strip()
        if not url:
            return None
        if url.startswith(("http://", "https://", "oss://")):
            return url
        media_bytes, filename = await read_reference_media(url)
        try:
            validate_reference_image_bytes(media_bytes)
        except ValueError:
            return None
        if self._is_token_plan_endpoint():
            # A Token Plan key (sk-sp-) has no temporary-upload route: the
            # public dashscope.aliyuncs.com/api/v1/uploads answers it 401
            # and the token-plan host serves no /api/v1/uploads at all
            # (both measured). Its multimodal-generation endpoint accepts a
            # Base64 data URL, but only under the 7MB inline ceiling above.
            if len(media_bytes) >= TOKEN_PLAN_INLINE_IMAGE_MAX_BYTES:
                media_bytes, filename = self._fit_token_plan_reference(
                    media_bytes,
                    filename,
                    mode=mode,
                    model_name=model_name,
                )
            return reference_media_data_url(media_bytes, filename)
        return await upload_reference_bytes_for_provider(
            media_bytes,
            filename,
            api_key=self.api_key,
            model_name=model_name or self.model_name,
            base_url=self.base_url,
            protocol=model_config.get_image_protocol(),
        )

    def _fit_token_plan_reference(
        self,
        media_bytes: bytes,
        filename: str,
        *,
        mode: str,
        model_name: str | None,
    ) -> tuple[bytes, str]:
        """Shrink an oversized local reference, or refuse where pixels matter.

        An ``edit`` or ``translate`` reference *is* the canvas the
        instruction operates on, so it is never silently downscaled: those
        pixels are what the instruction is told to keep. A ``generate``
        reference only has to carry subject and style, so shrinking it beats
        failing a request the provider could have served.

        The re-encoded payload is JPEG whatever the source format was, so the
        filename follows it: ``reference_media_data_url`` takes the MIME type
        from the suffix first and would otherwise label JPEG bytes as PNG.
        """
        effective_model = model_name or self.model_name
        oversized = (
            "Token Plan 图像端点没有本地文件上传通道，参考图只能以 "
            "Base64 内联且原图需小于 7MB（当前约 "
            f"{len(media_bytes) / (1024 * 1024):.1f}MB）。"
        )
        if mode != "generate":
            raise ModelError(
                oversized + f"mode={mode} 的参考图就是指令要操作的画面，不会被自动"
                "降采样。请压缩到 7MB 以内、改用公网图片 URL，或把图像"
                "模型切到百炼直连端点后再用本地参考图。",
                model_name=effective_model,
                retryable=False,
            )
        downscaled = downscale_image_to_budget(
            media_bytes,
            TOKEN_PLAN_INLINE_IMAGE_MAX_BYTES,
            label=filename,
        )
        if downscaled is None:
            # Permanent: the bytes cannot shrink below the inline ceiling,
            # so retrying only burns backoff on a doomed request.
            raise ModelError(
                oversized + "自动降采样后仍然超限。请压缩到 7MB 以内、改用公网图片 "
                "URL，或把图像模型切到百炼直连端点后再用本地参考图。",
                model_name=effective_model,
                retryable=False,
            )
        logger.info(
            "Downscaled an oversized Token Plan image reference | "
            f"filename={filename}, before={len(media_bytes)}, "
            f"after={len(downscaled)}",
        )
        return downscaled, f"{Path(filename).stem}.jpg"

    async def _request(
        self,
        client: httpx.AsyncClient,
        prompt: str,
        aspect_ratio: str,
        clean_reference_urls: list[str],
        mode: str = "generate",
    ) -> httpx.Response:
        """Async-task transport: submit, poll to terminal, return the result.

        The returned response carries the finished task payload, so the
        base-class ``resp.json()`` → ``_decode`` contract is unchanged.
        Accounts whose API rejects the async header fall back to the
        synchronous transport (bounded by ``self.timeout`` as before).
        """
        body = await self._build_body(
            prompt,
            aspect_ratio,
            clean_reference_urls,
            mode,
        )
        from models.image.base import _mask_key

        # The request body embeds the reference image URLs, and an OSS
        # pre-signed URL is a usable grant (OSSAccessKeyId/Signature).
        # Never log the body: keep only non-secret routing facts so a
        # successful request cannot leak credentials into creator.log.
        logger.info(
            "DashScope image request | model=%s, url=%s, api_key=%s, "
            "mode=%s, references=%d",
            self.model_name,
            self.generation_url,
            _mask_key(self.api_key),
            mode,
            len(clean_reference_urls),
        )
        base_headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        if not self._media_via_platform_proxy:
            # Resolve oss:// temp-upload references server-side. The proxy
            # never sees an oss:// reference under this configuration, and
            # sending the header would only suggest that it does.
            base_headers["X-DashScope-OssResourceResolve"] = "enable"
        async_key = (self.api_root, self.model_name)
        if async_key not in type(self)._async_unsupported:
            submit = await client.post(
                self.generation_url,
                headers={
                    **base_headers,
                    # Async task mode: the submit returns a task_id in
                    # seconds; the render never holds an HTTP connection.
                    "X-DashScope-Async": "enable",
                },
                json=body,
                # A gateway build that still answers synchronously needs
                # the full render deadline on this connection (measured
                # 48-59s on the old proxy); an async-capable endpoint
                # returns the task_id in seconds either way.
                timeout=(
                    self.timeout
                    if self._media_via_platform_proxy
                    else SUBMIT_REQUEST_TIMEOUT
                ),
            )
            if self._async_rejected(submit):
                type(self)._async_unsupported.add(async_key)
                logger.warning(
                    "DashScope endpoint rejects async mode; falling back "
                    "to the synchronous image transport",
                )
            else:
                task_id = self._submitted_task_id(submit)
                if task_id is None:
                    # Sync response (endpoint ignored the async header), an
                    # HTTP error, or 429 — hand it to the base-class
                    # envelope untouched.
                    return submit
                # Billed on acceptance: record the id in the paying Task's
                # durable ledger so an interrupted poll stays retrievable.
                # The append is a small durable write; keep it off the loop.
                await asyncio.to_thread(
                    note_provider_task,
                    provider_task_id=task_id,
                    model=self.model_name,
                    kind="image_generation",
                )
                return await self._poll_task(client, task_id)
        # Synchronous fallback: one connection spans the render, so it
        # gets the full render deadline rather than the submit timeout.
        return await client.post(
            self.generation_url,
            headers=base_headers,
            json=body,
            timeout=self.timeout,
        )

    @staticmethod
    def _async_rejected(response: httpx.Response) -> bool:
        """True when the endpoint explicitly refuses the async header."""
        if response.status_code not in (400, 403):
            return False
        return "asynchronous" in response.text.lower()

    @staticmethod
    def _submitted_task_id(response: httpx.Response) -> str | None:
        """Extract the task id from an async-submit acknowledgement."""
        if response.status_code != 200:
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        output = payload.get("output") if isinstance(payload, dict) else None
        if not isinstance(output, dict):
            return None
        task_id = output.get("task_id")
        # A completed payload (choices present) means the endpoint answered
        # synchronously despite the header; use it directly.
        if not task_id or output.get("choices"):
            return None
        return str(task_id)

    async def _poll_task(
        self,
        client: httpx.AsyncClient,
        task_id: str,
    ) -> httpx.Response:
        """Poll the task endpoint until terminal or the wait deadline."""
        started = asyncio.get_running_loop().time()
        queue_deadline = started + QUEUE_WAIT_SECONDS
        render_deadline: float | None = None
        poll_url = f"{self.api_root}/tasks/{task_id}"
        logger.info(
            "Image task submitted | model=%s, task_id=%s",
            self.model_name,
            task_id,
        )
        while True:
            try:
                response = await client.get(
                    poll_url,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    timeout=POLL_REQUEST_TIMEOUT,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                # The render continues server-side; a flaky poll must not
                # fail the task. The deadline below still bounds the wait.
                logger.warning(
                    "Image task poll transport error, retrying | "
                    "task_id=%s: %s",
                    task_id,
                    type(exc).__name__,
                )
                response = None
            if response is not None and response.status_code == 200:
                payload = response.json()
                output = (
                    payload.get("output")
                    if isinstance(payload, dict)
                    else None
                )
                status = (
                    str(output.get("task_status", "")).upper()
                    if isinstance(output, dict)
                    else ""
                )
                if status == "SUCCEEDED":
                    return response
                if status in _TASK_QUEUED:
                    # Waiting for a render slot is not rendering: the
                    # queue budget, not the render deadline, applies.
                    render_deadline = None
                elif status == "RUNNING":
                    # First RUNNING sight: the render clock starts now.
                    if render_deadline is None:
                        render_deadline = (
                            asyncio.get_running_loop().time() + self.timeout
                        )
                else:
                    # Unknown or missing task_status (e.g. a 200 with no
                    # status field): an ambiguous signal must not start — or
                    # shorten — the render clock, or a task still queued
                    # could be cut down to the render budget by a single
                    # malformed poll. Hold the prior timing; the outer
                    # queue+render cap below still bounds the wait.
                    logger.warning(
                        "Image task poll returned unknown status %r; "
                        "holding prior timing | task_id=%s",
                        status,
                        task_id,
                    )
                if status in _TASK_TERMINAL_FAILED:
                    message = ""
                    if isinstance(output, dict):
                        message = str(
                            output.get("message") or output.get("code") or "",
                        )
                    # The task payload echoes the reference URL, and an OSS
                    # pre-signed URL is a usable grant: classify through the
                    # same helper as the sync HTTP branch so a reference
                    # download failure is scrubbed and stays permanent here
                    # too, instead of surfacing the raw URL as retryable.
                    reference_error = reference_download_model_error(
                        message,
                        self.model_name,
                        prefix=f"Image task {task_id} ended {status}",
                    )
                    if reference_error is not None:
                        raise reference_error
                    detail = redact_urls(message)
                    raise ModelError(
                        f"Image task {task_id} ended {status}"
                        + (f": {detail}" if detail else ""),
                        model_name=self.model_name,
                    )
            elif response is not None and (
                response.status_code == 429 or response.status_code >= 500
            ):
                # Transient poll hiccup: the render continues server-side,
                # so keep polling instead of failing the task.
                logger.warning(
                    "Image task poll got %s, retrying | task_id=%s",
                    response.status_code,
                    task_id,
                )
            elif response is not None:
                response.raise_for_status()
            # Queued tasks are bounded by the queue budget; once RUNNING
            # the render deadline applies. The outer cap keeps a task
            # that oscillates between the two states from waiting forever.
            outer = started + QUEUE_WAIT_SECONDS + self.timeout
            deadline = (
                min(queue_deadline, outer)
                if render_deadline is None
                else min(render_deadline, outer)
            )
            if asyncio.get_running_loop().time() >= deadline:
                if render_deadline is None:
                    # Queue budget exhausted before a render slot freed up.
                    # The task was billed on acceptance and is still queued
                    # server-side, so resubmitting would pay a second time
                    # for the same output while the abandoned task keeps
                    # holding one of the scarce render slots. Raise a
                    # non-retryable error whose wording avoids every
                    # transient marker, so neither the scheduler's dispatch
                    # matcher nor the executor's retry-slot probe reopens it
                    # into a paid resubmit; the user retries deliberately.
                    raise ModelError(
                        "Image generation queue wait budget of "
                        f"{QUEUE_WAIT_SECONDS}s was exhausted (task "
                        f"{task_id} still queued server-side); the accepted "
                        "task is billed and will not be resubmitted "
                        "automatically",
                        model_name=self.model_name,
                        retryable=False,
                    )
                # Render deadline: the task reached RUNNING but did not
                # finish within self.timeout. It was billed on acceptance
                # (its id is already in the durable ledger via
                # note_provider_task) and is still rendering server-side, so
                # an automatic resubmit would pay a second time for the same
                # output — the same reasoning as the queue-budget branch
                # above. Raise a non-retryable error whose wording dodges
                # every transient marker (no "timed out"/"timeout") so
                # neither the scheduler's dispatch matcher nor the
                # executor's retry-slot probe reopens it into a paid
                # resubmit, and name the task_id so the still-running render
                # can be recovered by polling that id, not by regenerating.
                raise ModelError(
                    f"Image generation exceeded the {self.timeout}s render "
                    f"budget while task {task_id} is still running "
                    "server-side; the accepted task is billed and will not "
                    f"be resubmitted automatically. Poll task {task_id} for "
                    "the result instead of regenerating.",
                    model_name=self.model_name,
                    retryable=False,
                )
            await asyncio.sleep(POLL_INTERVAL_SECONDS)

    # Keep the provider body interface compatible across operation modes.
    async def _build_body(
        self,
        prompt: str,
        aspect_ratio: str,
        clean_reference_urls: list[str],
        mode: str = "generate",
    ) -> dict:
        # Official qwen-image content order: reference image blocks first, then
        # the single text instruction last (see qwen-image / qwen-image-edit
        # docs). With no references this is a plain text-to-image request;
        # with references it becomes an image-editing request on the same
        # multimodal-generation endpoint.
        content: list[dict] = []
        for raw_url in clean_reference_urls:
            public_url = await self._public_reference_url(
                raw_url,
                mode=mode,
            )
            if public_url is None:
                # Dropping even a middle input changes every later 图N. A
                # generate call with references has the same identity
                # obligation as edit; neither may degrade to text-to-image.
                raise ModelError(
                    "Image reference cannot be read or is not a decodable image",
                    model_name=self.model_name,
                )
            content.append({"image": public_url})
        content.append({"text": prompt})

        return {
            "model": self.model_name,
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": content,
                    },
                ],
            },
            "parameters": {
                "size": DASHSCOPE_SIZE_MAP.get(aspect_ratio, "1328*1328"),
                # Upstream qwen-image sends watermark: false for both t2i
                # and edit; Creator media is watermark-free by default.
                "watermark": False,
            },
        }

    def _is_token_plan_endpoint(self) -> bool:
        return model_config.is_token_plan_endpoint(self.base_url)

    async def _decode(self, data: dict | list) -> dict:
        output = data.get("output") if isinstance(data, dict) else None
        if not isinstance(output, dict):
            raise ModelError(
                f"No output in DashScope response: {data}",
                model_name=self.model_name,
            )
        # Async task results nest the generation payload one level deeper.
        results = output.get("results")
        if isinstance(results, dict) and isinstance(
            results.get("choices"),
            list,
        ):
            output = results
        for choice in output.get("choices") or []:
            message = (
                choice.get("message") if isinstance(choice, dict) else None
            )
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("image"):
                        original_url = str(block["image"])
                        local_url = await download_remote_image(
                            original_url,
                            self.model_name,
                        )
                        return {
                            "url": local_url,
                            "source_url": (
                                original_url
                                if self._is_token_plan_endpoint()
                                else ""
                            ),
                        }
            if isinstance(content, dict) and content.get("image"):
                original_url = str(content["image"])
                local_url = await download_remote_image(
                    original_url,
                    self.model_name,
                )
                return {
                    "url": local_url,
                    "source_url": (
                        original_url if self._is_token_plan_endpoint() else ""
                    ),
                }
        raise ModelError(
            f"No image in DashScope response: {data}",
            model_name=self.model_name,
        )

    async def submit_translate_task(
        self,
        image_url: str,
        *,
        source_lang: str,
        target_lang: str,
    ) -> str:
        """Submit one qwen-mt-image translation and return its task id.

        The task is billed on acceptance, so the id is recorded in the
        paying Task's durable ledger before this returns: recovery resumes
        polling from there after a restart.
        """

        translate_model = model_config.get_image_translate_model_name()
        if self._media_via_platform_proxy:
            # qwen-mt-image is not on the proxy's model allowlist (measured:
            # GET /v1/models lists 15 ids and it is not among them), so the
            # submission would die as a 400 after the upload already happened.
            raise ModelError(
                "图片内文字翻译使用 qwen-mt-image，该模型不在当前模型代理的可用"
                "模型列表中；如需该能力请将图片端点切回百炼直连",
                model_name=translate_model,
                retryable=False,
            )
        # The temporary upload must be bound to the model that resolves it.
        public_url = await self._public_reference_url(
            image_url,
            model_name=translate_model,
            mode="translate",
        )
        if public_url is None:
            raise ModelError(
                f"Image translate input is not a readable image: {image_url[:120]}",
                model_name=translate_model,
            )
        logger.info(
            "Submitting image translate task | model=%s, %s->%s",
            translate_model,
            source_lang,
            target_lang,
        )
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.api_root}{_TRANSLATE_SUBMIT_SUFFIX}",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                    "X-DashScope-Async": "enable",
                    "X-DashScope-OssResourceResolve": "enable",
                },
                json={
                    "model": translate_model,
                    "input": {
                        "image_url": public_url,
                        "source_lang": source_lang,
                        "target_lang": target_lang,
                        "ext": {"config": {"imageSegment": False}},
                    },
                },
            )
            response.raise_for_status()
            submitted = response.json()
        output = (
            submitted.get("output")
            if isinstance(submitted.get("output"), dict)
            else {}
        )
        task_id = str(output.get("task_id") or "").strip()
        if not task_id or len(task_id) > 128:
            raise ModelError(
                f"Image translate returned no task_id: {submitted}",
                model_name=translate_model,
            )
        await asyncio.to_thread(
            note_provider_task,
            provider_task_id=task_id,
            model=translate_model,
            kind="image_translate",
        )
        return task_id

    async def poll_translate_task(self, task_id: str) -> dict:
        """One poll of a translation task.

        Returns ``{"status": ..., "image_url": ..., "error": ...}`` where
        status is ``RUNNING`` / ``SUCCEEDED`` / ``FAILED``; transient
        transport failures surface as ``RUNNING`` with ``transient`` set, so
        a caller (in-process wait or restart recovery) never abandons a paid
        task because of a rate limit.
        """

        translate_model = model_config.get_image_translate_model_name()
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            try:
                poll = await client.get(
                    f"{self.api_root}/tasks/{task_id}",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
            except httpx.TransportError as exc:
                return {
                    "status": "RUNNING",
                    "transient": f"{type(exc).__name__}: {exc}",
                }
            if poll.status_code in _TRANSLATE_RETRY_STATUS:
                return {
                    "status": "RUNNING",
                    "transient": (
                        f"HTTP {poll.status_code} "
                        f"{format_http_error_detail(poll)[:200]}"
                    ),
                }
            if poll.status_code >= 400:
                raise ModelError(
                    f"Image translate poll failed with status "
                    f"{poll.status_code} (task_id={task_id}): "
                    f"{format_http_error_detail(poll)[:400]}",
                    model_name=translate_model,
                )
            payload = poll.json()
        output = (
            payload.get("output")
            if isinstance(payload.get("output"), dict)
            else {}
        )
        status = str(output.get("task_status") or "").upper()
        if status == "SUCCEEDED":
            return {
                "status": "SUCCEEDED",
                "image_url": str(output.get("image_url") or "").strip(),
            }
        if status in {"FAILED", "CANCELED", "UNKNOWN"}:
            return {
                "status": "FAILED",
                "error": str(
                    output.get("message")
                    or output.get("code")
                    or payload.get("message")
                    or status,
                ),
            }
        return {"status": "RUNNING"}

    async def _translate(
        self,
        image_url: str,
        *,
        source_lang: str,
        target_lang: str,
    ) -> str:
        """Translate in-image text with qwen-mt-image (async task + poll).

        Protocol (verified against the Bailian qwen-mt-image API reference
        and the upstream ``qwen_image.py`` tool): submit with
        ``X-DashScope-Async: enable`` to ``image2image/image-synthesis``,
        then poll ``/tasks/{task_id}`` until SUCCEEDED and download
        ``output.image_url`` (24h TTL).

        Submission and polling are separate operations so restart recovery
        can resume the same paid task from the durable ledger.
        """

        translate_model = model_config.get_image_translate_model_name()
        task_id = await self.submit_translate_task(
            image_url,
            source_lang=source_lang,
            target_lang=target_lang,
        )
        deadline = asyncio.get_running_loop().time() + max(self.timeout, 30)
        while True:
            result = await self.poll_translate_task(task_id)
            status = str(result.get("status") or "")
            if status == "SUCCEEDED":
                translated_url = str(result.get("image_url") or "")
                if not translated_url:
                    raise ModelError(
                        "Image translate succeeded without image_url "
                        f"(task_id={task_id})",
                        model_name=translate_model,
                    )
                return await download_remote_image(
                    translated_url,
                    translate_model,
                )
            if status == "FAILED":
                raise ModelError(
                    f"Image translate task failed: {result.get('error')}",
                    model_name=translate_model,
                )
            transient = result.get("transient")
            if transient:
                logger.warning(
                    "Image translate poll failed, retrying | task_id=%s: %s",
                    task_id,
                    transient,
                )
            if asyncio.get_running_loop().time() >= deadline:
                raise ModelError(
                    f"Image translate did not finish within {self.timeout}s "
                    f"(task_id={task_id}); the task is billed, stays "
                    "retrievable for 24h, and Creator resumes polling it on "
                    "restart",
                    model_name=translate_model,
                )
            await asyncio.sleep(_TRANSLATE_POLL_INTERVAL_SECONDS)
