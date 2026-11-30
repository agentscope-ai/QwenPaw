# -*- coding: utf-8 -*-
"""账户资料在 API 与领域服务之间共用的校验。"""

from __future__ import annotations


def normalize_display_name(value: str | None) -> str:
    """昵称必须非空，按去除首尾空白后的内容限制长度。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("display_name_required")
    normalized = value.strip()
    if len(normalized) > 128:
        raise ValueError("display_name_too_long")
    return normalized
