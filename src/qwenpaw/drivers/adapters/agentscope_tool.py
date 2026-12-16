# -*- coding: utf-8 -*-
"""AgentScope runtime adapter for Driver capabilities.

Driver owns capability discovery and policy execution.  This module is the
thin boundary that turns those protocol-neutral capabilities into
AgentScope ``ToolBase`` instances for the agent runtime.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from agentscope.message import (
    Base64Source,
    DataBlock,
    TextBlock,
    ToolResultState,
)
from agentscope.permission import PermissionBehavior
from agentscope.tool import ToolBase, ToolChunk

from ..capabilities import (
    DriverCapability,
    DriverInvocation,
    DriverInvocationResult,
)

logger = logging.getLogger(__name__)

DriverInvoker = Callable[[DriverInvocation], Awaitable[DriverInvocationResult]]


def _text_block(text: str) -> Any:
    return TextBlock(type="text", text=text)


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    model_dump_json = getattr(value, "model_dump_json", None)
    if callable(model_dump_json):
        return model_dump_json(indent=2)
    try:
        return json.dumps(value, ensure_ascii=False, default=str, indent=2)
    except TypeError:
        return str(value)


def _blocks_from_mcp_content(content: Any) -> list[Any]:
    blocks: list[Any] = []
    for item in content or []:
        text = getattr(item, "text", None)
        if text is not None:
            blocks.append(_text_block(str(text)))
            continue

        data = getattr(item, "data", None)
        mime_type = getattr(item, "mimeType", None)
        if data is not None and mime_type:
            blocks.append(
                DataBlock(
                    source=Base64Source(
                        type="base64",
                        media_type=str(mime_type),
                        data=str(data),
                    ),
                ),
            )
            continue

        resource = getattr(item, "resource", None)
        if resource is not None:
            resource_text = getattr(resource, "text", None)
            blocks.append(
                _text_block(
                    (
                        str(resource_text)
                        if resource_text is not None
                        else _stringify(resource)
                    ),
                ),
            )
            continue

        blocks.append(_text_block(_stringify(item)))
    return blocks


def _blocks_from_value(value: Any) -> list[Any]:
    from ...plugins.drivers import DriverCallResult, _thaw
    from ...plugins._messages import _to_block

    if isinstance(value, DriverCallResult):

        def mutable(block):
            return replace(
                block,
                metadata=_thaw(block.metadata),
                attributes=_thaw(block.attributes),
                output=(
                    block.output
                    if isinstance(block.output, str)
                    else [mutable(item) for item in block.output]
                ),
            )

        blocks = []
        for block in value.content:
            # A file can supply both its inline body and an attachment URI.
            # Preserve each through the final consumer boundary.
            if block.type == "file" and block.text:
                blocks.append(_text_block(block.text))
            blocks.append(_to_block(mutable(block)))
        if value.structured_content is not None:
            blocks.append(
                _text_block(_stringify(_thaw(value.structured_content))),
            )
        return blocks or [_text_block("")]
    content = getattr(value, "content", None)
    is_mcp_call_result = content is not None and hasattr(value, "isError")
    if is_mcp_call_result:
        blocks = _blocks_from_mcp_content(content)
        structured = getattr(value, "structuredContent", None)
        if structured is not None:
            blocks.append(_text_block(_stringify(structured)))
        return blocks or [_text_block("")]
    return [_text_block(_stringify(value))]


def _tool_chunk_from_driver_result(result: DriverInvocationResult) -> Any:
    if result.ok:
        from ...plugins.drivers import _thaw

        value = result.value
        state = (
            ToolResultState.ERROR
            if bool(
                getattr(value, "is_error", getattr(value, "isError", False)),
            )
            else ToolResultState.SUCCESS
        )
        return ToolChunk(
            content=_blocks_from_value(value),
            state=state,
            is_last=True,
            metadata={
                **_thaw(dict(getattr(value, "metadata", {}) or {})),
                **dict(result.metadata or {}),
            },
        )

    error_payload = {
        "ok": False,
        "type": result.error_type,
        "message": result.message,
        "metadata": result.metadata,
    }
    return ToolChunk(
        content=[_text_block(_stringify(error_payload))],
        state=ToolResultState.ERROR,
        is_last=True,
        metadata=dict(result.metadata or {}),
    )


def _payload_key(payload: dict[str, Any] | None) -> str:
    data = dict(payload or {})
    try:
        return json.dumps(data, sort_keys=True, default=str)
    except TypeError:
        return repr(sorted(data.items(), key=lambda kv: str(kv[0])))


class DriverCapabilityTool(ToolBase):
    """Expose one Driver capability as an AgentScope ToolBase instance."""

    name = ""
    description = ""
    input_schema: dict[str, Any] = {}
    is_concurrency_safe = False
    is_read_only = False
    is_external_tool = False
    is_state_injected = False
    is_mcp = False
    mcp_name = None

    def __init__(
        self,
        capability: DriverCapability,
        invoker: DriverInvoker,
        request_context: dict[str, str] | None = None,
        governor: Any = None,
        *,
        require_governor: bool = False,
    ) -> None:
        self.name = capability.exposure.tool_name or capability.name
        self.description = capability.description
        self.input_schema = dict(capability.input_schema)
        self._capability = capability
        self._invoker = invoker
        self._request_context = dict(request_context or {})
        self._governor = governor
        self._require_governor = require_governor
        self._governance_checked: dict[str, list[tuple[bool, bool]]] = {}

    async def check_permissions(
        self,
        tool_input: dict[str, Any] | None = None,
        context: Any = None,
        *_args: Any,
        **_kwargs: Any,
    ) -> Any:
        del context
        from ...governance.tool_adapter import check_driver_tool_permissions

        outcome = await check_driver_tool_permissions(
            tool_name=self.name,
            input_data=tool_input,
            governor=self._governor,
            request_context=self._request_context,
            require_governor=self._require_governor,
        )
        if outcome.decision.behavior == PermissionBehavior.ALLOW and (
            outcome.approved_by_user or outcome.jev_assessed
        ):
            key = _payload_key(tool_input)
            self._governance_checked.setdefault(key, []).append(
                (outcome.approved_by_user, outcome.jev_assessed),
            )
        return outcome.decision

    async def __call__(self, **kwargs: Any) -> Any:
        payload = dict(kwargs or {})
        key = _payload_key(payload)
        checks = self._governance_checked.get(key)
        gov_flags = checks.pop(0) if checks else None
        if checks is not None and not checks:
            self._governance_checked.pop(key, None)

        invocation = DriverInvocation(
            capability_id=self._capability.capability_id,
            payload=payload,
            request_context=self._request_context,
        )
        if gov_flags is not None:
            from ..handler import (
                DriverGovernanceCheckState,
                bind_driver_governance_check,
            )

            approved_by_user, jev_assessed = gov_flags
            state = DriverGovernanceCheckState(
                protocol=self._capability.protocol,
                driver_name=self._capability.driver_name,
                capability_name=self._capability.name,
                approved_by_user=approved_by_user,
                jev_assessed=jev_assessed,
            )
            with bind_driver_governance_check(state):
                result = await self._invoker(invocation)
        else:
            result = await self._invoker(invocation)
        return _tool_chunk_from_driver_result(result)


async def build_driver_agent_tools(
    driver_manager: Any | None,
    request_context: dict[str, str],
    governor: Any = None,
    *,
    require_governor: bool = False,
) -> tuple[list[ToolBase], list[str]]:
    """Build AgentScope tools and prompt hints from active Drivers.

    Keeping this assembly here lets ``stream_query`` stay focused on request
    streaming while Driver remains responsible for capability discovery and
    the AgentScope adapter boundary.
    """
    if driver_manager is None:
        return [], []

    try:
        driver_capabilities = await driver_manager.list_capabilities(
            kind="tool",
            request_context=request_context,
        )
        tools: list[ToolBase] = [
            DriverCapabilityTool(
                capability,
                driver_manager.invoke_capability,
                request_context,
                governor=governor,
                require_governor=require_governor,
            )
            for capability in driver_capabilities
            if getattr(capability.exposure, "as_tool", False)
            and getattr(capability, "enabled", True)
        ]
    except Exception:
        logger.debug(
            "Failed to build AgentScope tools from Driver capabilities",
            exc_info=True,
        )
        return [], []

    if not tools:
        return [], []

    from ...agents.prompt import build_driver_policy_recheck_hint

    return tools, [build_driver_policy_recheck_hint()]
