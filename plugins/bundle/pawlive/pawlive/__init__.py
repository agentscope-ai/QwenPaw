# -*- coding: utf-8 -*-
"""Operate approved windows during a console request and refresh it automatically."""

import asyncio
import json
from typing import Literal

from agentscope.message import TextBlock, ToolResultState
from agentscope.tool import ToolChunk

from qwenpaw.app.agent_context import get_current_channel
from qwenpaw.app.desktop_media import clear_clip, get_turn_id, put_clip

from .client import NativeError
from .session import WINDOW_ACTIONS, Turn


_turns: dict[str, Turn] = {}
_active_plugin = True
_MESSAGES = {
    "pawlive_helper_missing": "请安装包含原生应用的 PawLive macOS 构建目录。",
    "pawlive_request_context_missing": (
        "当前 Console 会话没有收到 PawLive 的本轮标识。"
        "如果刚更新代码，请重启 QwenPaw 共享后端，再在同一个 Chat 里重试。"
    ),
    "screen_recording_permission_required": "请在系统设置中给 QwenPaw PawLive 授予屏幕录制权限后重试。",
    "accessibility_permission_required": "请在系统设置中给 QwenPaw PawLive 授予辅助功能权限后重试。",
    "event_post_permission_required": "请在系统设置中给 PawLive 授予事件投递权限。",
    "no_progress": "同一目标连续操作后没有确认到变化。请选用不同且受支持的步骤，或报告未完成。",
    "no_progress_terminal": "重复操作已停止，本轮 PawLive 已关闭。",
    "stale_frame": "窗口画面已变化，请以本次返回的最新视频定位。",
    "target_in_use": "目标应用正在前台使用。PawLive 已暂停写入。",
    "target_not_active": "本次动作指定的窗口未绑定为当前目标。请先使用 switch。",
    "target_changed": "目标窗口已变化或关闭。请重新确认窗口。",
    "protocol_mismatch": "PawLive 原生进程版本不匹配。请安装同版本的插件和原生程序。",
    "keyboard_target_unknown": "无法确认这个窗口会收到键盘事件。请定位输入目标后重试。",
    "menu_selection_unverified": "已尝试选中菜单项。请用当前菜单和控件检查选择是否提交。",
    "effect_unknown": "动作可能已执行。只刷新并确认结果，避免重发。",
}
_TERMINAL = {
    "desktop_locked",
    "permissions_revoked",
    "protocol_mismatch",
    "native_connection_lost",
    "invalid_native_response",
}


def enable() -> None:
    global _active_plugin
    _active_plugin = True


async def close_turn(turn_id: str | None) -> None:
    clear_clip(turn_id, "pawlive")
    if turn_id is not None and (turn := _turns.get(turn_id)) is not None:
        try:
            await turn.client.close()
        finally:
            _turns.pop(turn_id, None)


async def close_all() -> None:
    global _active_plugin
    _active_plugin = False
    await asyncio.gather(*(close_turn(turn_id) for turn_id in tuple(_turns)))


def _chunk(**reply) -> ToolChunk:
    message = _MESSAGES.get(reply.get("error"))
    if message:
        reply["message"] = message
    return ToolChunk(
        content=[TextBlock(text=json.dumps(reply, ensure_ascii=False))],
        is_last=True,
        state=(
            ToolResultState.ERROR
            if reply.get("error") and reply.get("dispatch", "none") == "none"
            else ToolResultState.SUCCESS
        ),
    )


def _action_valid(action: str, params: dict) -> bool:
    if action in WINDOW_ACTIONS:
        allowed, required = {
            "list_apps": ({"query", "cursor"}, set()),
            "list_windows": ({"app", "cursor"}, {"app"}),
            "launch": ({"app", "open"}, {"app"}),
            "attach": ({"app", "title", "window", "open"}, {"app"}),
            "switch": ({"target"}, {"target"}),
            "detach": ({"target"}, {"target"}),
        }[action]
        return (
            required <= params.keys() <= allowed
            and not ("open" in params and {"window", "title"} & params.keys())
            and ("window" not in params or 0 < params["window"] <= 2**32 - 1)
        )
    if action == "wait":
        return params.keys() <= {"ms"} and 0 <= params.get("ms", 0) <= 1500
    if "element" in params:
        extra = {
            "click": (),
            "type": ("text",),
            "select": ("option",),
            "set_value": ("value",),
            "confirm": (),
            "scroll": (),
            "press_key": ("key",),
        }.get(action)
        required = {
            "type": "text",
            "set_value": "value",
            "press_key": "key",
        }.get(action)
        return (
            extra is not None
            and params.keys() <= {"element", "frame", *extra}
            and (required is None or required in params)
        )
    if action in ("type_text", "press_key", "hotkey"):
        return params.keys() == {
            "frame",
            "text" if action == "type_text" else "key",
        }
    extra = {
        "click": ("button", "count", "modifiers"),
        "move": ("ms",),
        "drag": ("x2", "y2", "button", "modifiers"),
        "scroll": ("dx", "dy"),
    }.get(action)
    required = {"frame", "x", "y"}
    if action == "drag":
        required.update(("x2", "y2"))
    return (
        extra is not None
        and required <= params.keys() <= required | set(extra)
        and 0 <= params.get("ms", 0) <= 1500
        and all(abs(params.get(k, 0)) <= 2400 for k in ("dx", "dy"))
        and all(0 <= params[k] <= 2**32 - 1 for k in required - {"frame"})
    )


async def pawlive(
    action: Literal[
        "attach",
        "type",
        "click",
        "wait",
        "move",
        "drag",
        "scroll",
        "select",
        "set_value",
        "confirm",
        "press_key",
        "type_text",
        "hotkey",
        "list_apps",
        "list_windows",
        "launch",
        "switch",
        "detach",
    ],
    app: str | None = None,
    title: str | None = None,
    window: int | None = None,
    open: Literal["blank_rtf", "launch"] | None = None,
    element: str | None = None,
    text: str | None = None,
    frame: str | None = None,
    x: int | None = None,
    y: int | None = None,
    x2: int | None = None,
    y2: int | None = None,
    button: Literal["left", "right", "middle"] | None = None,
    count: Literal[1, 2] | None = None,
    dx: int | None = None,
    dy: int | None = None,
    ms: int | None = None,
    option: str | None = None,
    key: str | None = None,
    value: str | float | None = None,
    target: str | None = None,
    query: str | None = None,
    cursor: str | None = None,
    modifiers: list[Literal["shift", "ctrl", "alt", "cmd"]] | None = None,
) -> ToolChunk:
    """Operate an approved macOS window in the background with video feedback.

    Use list_apps(query) for app names/IDs and list_windows(app) for windows.
    Launch(app) opens an installed app in the background. Attach(app, window)
    approves a specific window. Attach by app alone for a unique match. When
    several candidates match, use the intended window's numeric ID. Each
    attached window returns active_target, which switch(target) reselects and
    detach(target) releases. Switch refreshes IDs for the selected window.
    Attach(open='blank_rtf') remains available for an empty TextEdit document.

    For physical mouse input use frame, x and y from the latest video's final
    frame. Set frame to the visual.id in the latest PawLive result.
    Coordinate click uses mouse events even when AX is available.
    Drag adds x2 and y2. Scroll uses dx and dy in points (positive right/down).
    Move supports an optional hover duration ms. Click and drag support modifiers.

    For AX use a current element ID and a supported action, with no coordinates.
    Use select on rows
    or select with an exact option label for a menu. Use set_value with a
    number, 'min', 'max', or a text value for an editable field. Use type on a
    text area without clicking it first. To style existing rich text, select
    the text area (select without option selects all text), apply the style,
    then check the text area's text_format. If insertion readback differs from
    the intended style, apply the style to the existing selected text.
    Press_key(element,key) uses the identified focused control.
    Press_key(frame,key), hotkey(frame,key), and type_text(frame,text) target
    the verified keyboard window, even if there is no editable AX control.
    After menus appear, prefer the latest menu's AX controls. For mouse
    coordinates on a separate menu, wait for an available menu video.
    Wait only for an asynchronous change. Check actual
    navigation and values in feedback before claiming success. Never repeat
    an uncertain write simply because the video or controls did not change.
    If macOS denies screen recording, Accessibility, or event posting, stop
    the test and report the permission error.
    """
    if not _active_plugin:
        return _chunk(error="pawlive_stopped")
    if get_current_channel() != "console":
        return _chunk(error="pawlive_requires_console_chat")
    turn_id = get_turn_id()
    if not turn_id:
        return _chunk(error="pawlive_request_context_missing")
    turn = _turns.get(turn_id)
    if turn is None:
        if action not in WINDOW_ACTIONS:
            return _chunk(error="attach_required")
        if _turns:
            return _chunk(error="pawlive_busy")
        turn = _turns[turn_id] = Turn()
    if turn.busy:
        return _chunk(error="pawlive_busy")

    if turn.terminal:
        return _chunk(error="no_progress_terminal")
    turn.busy = True
    mutates = (
        action not in (WINDOW_ACTIONS | {"wait"})
        or action == "launch"
        or open is not None
    )
    try:
        args = {
            "app": app,
            "title": title,
            "window": window,
            "open": open,
            "target": target,
            "query": query,
            "cursor": cursor,
            "element": element,
            "text": text,
            "frame": frame,
            "x": x,
            "y": y,
            "x2": x2,
            "y2": y2,
            "button": button,
            "count": count,
            "modifiers": modifiers,
            "dx": dx,
            "dy": dy,
            "ms": ms,
            "option": option,
            "key": key,
            "value": value,
        }
        params = {k: v for k, v in args.items() if v is not None}
        previous = turn.active
        if action not in WINDOW_ACTIONS:
            # Models may echo the active route alongside the action.
            params.pop("app", None)
            if params.pop("target", previous) != previous:
                return _chunk(
                    error="target_not_active",
                    active_target=previous,
                )
        if action == "launch":
            params.setdefault("open", "launch")
        if not _action_valid(action, params):
            return _chunk(error="invalid_action", active_target=previous)
        if action in WINDOW_ACTIONS:
            result = await turn.windows(action, params)
        elif not previous:
            result = {"error": "attach_required", "active_target": None}
        else:
            result = await turn.client.request("act", action=action, **params)
            turn.active = result.setdefault("active_target", previous)
            if previous != turn.active:
                turn.forget(previous)
        encoded = result.pop("video_b64", None)
        if turn.client.closed:
            return _chunk(
                error="pawlive_stopped",
                dispatch=result.get("dispatch", "unknown"),
            )
        if encoded:
            put_clip(turn_id, "pawlive", result["visual"]["id"], encoded)
        elif previous != turn.active or "visual" in result:
            clear_clip(turn_id, "pawlive")
        if result.get("error") in _TERMINAL:
            await close_turn(turn_id)
        if result.get("error") == "no_progress_terminal":
            turn.terminal = True
            await turn.client.close()
            clear_clip(turn_id, "pawlive")
            result.pop("visual", None)
        return _chunk(**result)
    except asyncio.CancelledError:
        await close_turn(turn_id)
        raise
    except (OSError, NativeError) as exc:
        await close_turn(turn_id)
        error = (
            str(exc)
            if isinstance(exc, NativeError)
            else "pawlive_helper_unavailable"
        )
        uncertain = mutates and error in _TERMINAL
        return _chunk(error=error, dispatch="unknown" if uncertain else "none")
    finally:
        turn.busy = False
