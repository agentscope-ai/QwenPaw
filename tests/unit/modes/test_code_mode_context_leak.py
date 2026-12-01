# -*- coding: utf-8 -*-
"""code-mode 桥的派发路由：残留的 ``_execution_toolkit`` 不能劫持别的工具。

回归 #8954：``_execution_toolkit`` 是模块级 ContextVar，用途是提示「脚本里正在
执行的那个原生工具」。一旦它残留（取消 / 插件重载 / 子会话继承父任务的值），
**外层的** ``run_code`` **调用**会被派发进那个「只装了一个原生工具」的
invocation toolkit —— 那里根本没有 ``run_code``，于是整轮工具层全废::

    ToolNotFoundError: The tool named 'run_code' doesn't exist.

修法：invocation 必须**真的装着**要调用的这个工具，才用它来路由。
"""

from __future__ import annotations

from agentscope.message import ToolCallBlock
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import Toolkit, ToolBase

from qwenpaw.modes.coding.code_mode import (
    CodeModeTool,
    CodeModeToolkit,
    _execution_toolkit,
    _holds_tool,
)


class _StubTool(ToolBase):
    """最小替身工具：路由判断只需要它的名字。"""

    name = "other_tool"
    description = "a stub tool"
    input_schema = {"type": "object", "properties": {}}

    async def __call__(self, **kwargs):
        raise NotImplementedError

    async def check_permissions(self, tool_input, context):
        return PermissionDecision(behavior=PermissionBehavior.ALLOW)


def _call(name: str) -> ToolCallBlock:
    return ToolCallBlock(id="c1", name=name, input="{}")


def test_holds_tool_matches_only_registered_names() -> None:
    """只认真正注册进去的名字。"""
    toolkit = Toolkit(tools=[_StubTool()])
    assert _holds_tool(toolkit, "other_tool") is True
    assert _holds_tool(toolkit, "run_code") is False
    assert _holds_tool(Toolkit(tools=[]), "run_code") is False


def test_route_target_ignores_a_stale_invocation() -> None:
    """残留的 invocation 里没有 run_code → 必须回落到 code 工具本身。"""
    kit = CodeModeToolkit(CodeModeTool(Toolkit(tools=[])))
    stale = Toolkit(tools=[_StubTool()])
    token = _execution_toolkit.set(stale)
    try:
        assert kit._route_target(_call("run_code"), stale) is kit
    finally:
        _execution_toolkit.reset(token)


def test_route_target_uses_the_invocation_holding_the_tool() -> None:
    """正常路径不变：脚本里调用的原生工具仍由 invocation 承载。"""
    kit = CodeModeToolkit(CodeModeTool(Toolkit(tools=[])))
    invocation = Toolkit(tools=[_StubTool()])
    assert kit._route_target(_call("other_tool"), invocation) is invocation


def test_route_target_without_invocation_uses_the_code_toolkit() -> None:
    """没有 invocation 时照旧走 code 工具本身。"""
    kit = CodeModeToolkit(CodeModeTool(Toolkit(tools=[])))
    assert kit._route_target(_call("run_code"), None) is kit
