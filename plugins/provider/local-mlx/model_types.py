# -*- coding: utf-8 -*-
"""Values used by the MLX runtime manager and its management API."""

from dataclasses import dataclass
from enum import Enum
from typing import Literal


class DownloadSource(str, Enum):
    HUGGINGFACE = "huggingface"
    AUTO = "auto"


@dataclass(frozen=True)
class LocalModelConfig:
    port: int | None = None
    auto_update: bool = False


@dataclass
class LocalModelInfo:
    """Local MLX model files, download source and server capability probes."""

    id: str
    name: str
    size_bytes: int = 0
    downloaded: bool = False
    source: DownloadSource = DownloadSource.HUGGINGFACE
    supports_multimodal: bool | None = None
    supports_image: bool | None = None
    supports_video: bool | None = None
    probe_source: str | None = None
    model_type: Literal["chat", "decision"] = "chat"
    format: Literal["mlx"] = "mlx"
    local_path: str | None = None


@dataclass(frozen=True)
class LocalServerInfo:
    port: int
    model_info: LocalModelInfo
