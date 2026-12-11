# -*- coding: utf-8 -*-
"""AliyunPlan service capabilities and request policy."""

from typing import ClassVar

from ..openai_provider import OpenAIProvider
from ..typesafe_provider import SystemOneDecisionProviderMixin


class AliyunPlanProvider(OpenAIProvider):
    """Keep service-specific policy separate from wire protocol support."""

    cache_modes: ClassVar[frozenset[str]] = frozenset([f"implicit"])
    cache_documentation: ClassVar[str | None] = (
        f"https://docs.modelstudio.console.alibabacloud.com"
        f"/en/model-studio/context-cache"
    )


class AliyunTokenPlanProvider(
    SystemOneDecisionProviderMixin,
    AliyunPlanProvider,
):
    """Add SystemOne decision support to Aliyun Token Plan endpoints."""

    def _decision_model_base_url(self) -> str | None:
        """Remove the chat API version before SDK path construction."""
        base_url = self.base_url.strip().rstrip("/")
        if base_url.endswith("/v1"):
            base_url = base_url[:-3]
        return base_url or None
