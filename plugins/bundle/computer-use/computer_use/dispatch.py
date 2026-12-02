# -*- coding: utf-8 -*-
"""Thin tool adapter for the host-managed Computer Use runtime."""

# NOTE: no `from __future__ import annotations` here, deliberately. The tool
# entry point below is handed to the runtime's JSON-schema builder, which
# resolves annotations in a namespace without our typing imports; stringized
# annotations would abort the toolkit build. Under Python 3.11 every
# annotation in this module evaluates fine at definition time.

import asyncio
import json
import logging
import threading
import time
from typing import Any, Literal, Mapping

from agentscope.message import (
    Base64Source,
    DataBlock,
    TextBlock,
    ToolResultState,
    URLSource,
)
from agentscope.tool import ToolChunk

from qwenpaw.runtime.tool_registry import tool_descriptor

from .client import get_computer_use_client
from .feature_state import get_computer_use_feature_state
from .protocol import ComputerUseProtocolError

_LOGGER = logging.getLogger(__name__)
_MAX_ACTIONS_PER_MINUTE = 60
_action_times: list[float] = []
_rate_limit_lock = threading.Lock()
_SCREENSHOT_URL_PLACEHOLDER = "<image delivered as a separate attachment>"
_MAX_ACCESSIBILITY_DEPTH = 40

ComputerUseAction = Literal[
    "list_apps",
    "list_windows",
    "observe_window",
    "launch_app",
    "close_window",
    "click",
    "double_click",
    "right_click",
    "scroll",
    "drag",
    "type",
    "press_key",
    "sequence",
    "invoke",
    "begin_text_edit",
    "set_value",
    "run_steps",
    "fill",
    "choose",
    "check",
    "uncheck",
    "wait",
    "stop",
]
_MAX_BATCH_STEPS = 10
_MAX_BATCH_TEXT = 2000
# What each batch step needs besides ``do``; nothing else is accepted.
_BATCH_FIELDS = {
    "click": ("element_id",),
    "fill": ("element_id", "text"),
    "choose": ("element_id", "option"),
    "check": ("element_id",),
    "uncheck": ("element_id",),
    "press_key": ("key",),
}
# Batch step kinds that also work as a single action: a one-step batch, so
# the model gets the same verified result whichever form it reaches for.
_STEP_ACTIONS = ("fill", "choose", "check", "uncheck")
# Each step waits for the window to settle and is then checked, so a batch
# needs more time than one action; the helper bounds every step itself.
_BATCH_STEP_DEADLINE_MS = 4000
_BATCH_DEADLINE_MS = 60_000


def _check_rate_limit(cost: int = 1) -> None:
    # The tool can be entered from more than one event loop -- the host runs
    # per-workspace loops on their own threads -- so the guard is a threading
    # lock rather than an asyncio one, which serialises only within a single
    # loop. Under the GIL the unguarded check-then-append is narrow enough that
    # overshooting the cap could not be provoked, but that is a property of the
    # interpreter rather than of this code, and a free-threaded build removes
    # it. The body has no await, so the lock is held briefly.
    with _rate_limit_lock:
        now = time.monotonic()
        _action_times[:] = [
            value for value in _action_times if now - value < 60
        ]
        if len(_action_times) + cost > _MAX_ACTIONS_PER_MINUTE:
            raise ComputerUseProtocolError(
                "rate_limited",
                "Computer Use rate limit exceeded; wait before continuing.",
            )
        _action_times.extend([now] * cost)


def _sequence_steps(steps: Any) -> list[dict[str, str]]:
    """Validate the bounded keyboard-only sequence contract."""
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except json.JSONDecodeError as error:
            raise ValueError(
                "sequence steps must be a JSON array.",
            ) from error
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ValueError("sequence requires 1 to 20 steps.")
    normalized = []
    text_length = 0
    for index, step in enumerate(steps):
        if not isinstance(step, Mapping):
            raise ValueError(f"sequence step {index} must be an object.")
        action = str(step.get("action") or "").strip().lower()
        if action not in {"type", "press_key"}:
            raise ValueError(
                f"sequence step {index} must use type or press_key.",
            )
        field = "text" if action == "type" else "key"
        value = step.get(field)
        if (
            not isinstance(value, str)
            or not value
            or (action == "press_key" and not value.strip())
        ):
            raise ValueError(
                f"sequence step {index} requires non-empty {field}.",
            )
        if set(step) != {"action", field}:
            raise ValueError(
                f"sequence step {index} accepts only action and {field}.",
            )
        if action == "type":
            text_length += len(value)
            if text_length > 512:
                raise ValueError("sequence text is limited to 512 characters.")
        normalized.append({"action": action, field: value})
    return normalized


def _batch_steps(steps: Any) -> list[dict[str, str]]:
    """Validate a ``run_steps`` batch before it reaches the helper."""
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except json.JSONDecodeError as error:
            raise ValueError("run_steps steps must be a JSON array.") from error
    if not isinstance(steps, list) or not 1 <= len(steps) <= _MAX_BATCH_STEPS:
        raise ValueError(
            f"run_steps requires 1 to {_MAX_BATCH_STEPS} steps.",
        )
    normalized = []
    text_length = 0
    for index, step in enumerate(steps):
        if not isinstance(step, Mapping):
            raise ValueError(f"run_steps step {index} must be an object.")
        step = dict(step)
        # ``sequence`` names its steps with ``action``; accept that spelling
        # rather than spend a round trip on it.
        if "do" not in step and "action" in step:
            step["do"] = step.pop("action")
        kind = str(step.get("do") or "").strip().lower()
        fields = _BATCH_FIELDS.get(kind)
        if fields is None:
            raise ValueError(
                f"run_steps step {index} must use one of "
                f"{', '.join(_BATCH_FIELDS)}.",
            )
        extra = sorted(set(step) - {"do", *fields})
        if extra:
            raise ValueError(
                f"run_steps step {index} ({kind}) accepts only "
                f"{', '.join(fields)}; remove {', '.join(extra)}.",
            )
        normalized_step = {"do": kind}
        for field in fields:
            value = step.get(field)
            if not isinstance(value, str) or (
                field != "text" and not value.strip()
            ):
                raise ValueError(
                    f"run_steps step {index} ({kind}) requires {field}.",
                )
            normalized_step[field] = value if field == "text" else value.strip()
        text_length += len(normalized_step.get("text", ""))
        if text_length > _MAX_BATCH_TEXT:
            raise ValueError(
                f"run_steps text is limited to {_MAX_BATCH_TEXT} characters.",
            )
        normalized.append(normalized_step)
    return normalized


def _without_screenshot_urls(
    payload: Mapping[str, Any],
    *,
    attached: bool,
) -> Mapping[str, Any]:
    """Remove image data from text output, retaining metadata when attached.

    Screenshots are attached as image blocks; repeating the base64 data
    URL inside the JSON text block would double a multi-megabyte payload
    and pollute the model's text context. Post-action refreshes are semantic
    and do not capture images; a visual target starts with a fresh observation.
    """
    screenshots = payload.get("screenshots")
    if not isinstance(screenshots, list):
        return payload
    if not attached:
        return {
            key: value
            for key, value in payload.items()
            if key != "screenshots"
        }
    sanitized: list[Any] = []
    for screenshot in screenshots:
        if isinstance(screenshot, Mapping) and "url" in screenshot:
            sanitized.append(
                {**screenshot, "url": _SCREENSHOT_URL_PLACEHOLDER},
            )
        else:
            sanitized.append(screenshot)
    return {**payload, "screenshots": sanitized}


def _element_line(element: Mapping[str, Any]) -> str:
    """Render one accessibility element as a single compact line.

    Only the model reads these elements, so the JSON scaffolding around
    them is pure overhead. Coordinates come from the current screenshot;
    accessibility lines expose only semantic element metadata.
    """
    parts = [
        str(element.get("id") or "?"),
        str(element.get("control_type_name") or element.get("role") or "?"),
        f'"{element.get("name") or ""}"',
    ]
    value = element.get("value")
    if isinstance(value, str) and value:
        parts.append(f"={value}")
    identifier = element.get("identifier") or element.get("automation_id")
    if isinstance(identifier, str) and identifier:
        parts.append(f"[identifier={identifier}]")
    # Both states stay visible: an offscreen entry may become reachable
    # after scrolling, and a disabled control tells the model not to try.
    if element.get("enabled") is False:
        parts.append("[disabled]")
    if element.get("offscreen") is True:
        parts.append("[offscreen]")
    if element.get("selected") is True:
        parts.append("[selected]")
    checked = element.get("checked")
    if isinstance(checked, bool):
        parts.append("[checked]" if checked else "[unchecked]")
    if element.get("settable") is True:
        parts.append("[settable]")
    if element.get("resource_backed") is True:
        parts.append("[resource-backed]")
    actions = element.get("actions")
    if isinstance(actions, list):
        names = [str(action) for action in actions if str(action)]
        if names:
            parts.append(f"[actions={','.join(names)}]")
    depth = element.get("depth")
    indent = (
        "  " * min(depth, _MAX_ACCESSIBILITY_DEPTH)
        if isinstance(depth, int) and not isinstance(depth, bool) and depth > 0
        else ""
    )
    return indent + " ".join(parts)


def _with_compact_elements(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Replace the accessibility element objects with one line each."""
    accessibility = payload.get("accessibility")
    if not isinstance(accessibility, Mapping):
        return payload
    elements = accessibility.get("elements")
    if not isinstance(elements, list):
        return payload
    lines = [
        _element_line(element)
        for element in elements
        if isinstance(element, Mapping)
    ]
    compact = {
        key: value for key, value in accessibility.items() if key != "elements"
    }
    compact["elements"] = "\n".join(lines)
    return {**payload, "accessibility": compact}


def _screenshot_source(url: str) -> Base64Source | URLSource:
    header, separator, data = url.partition(",")
    if (
        separator
        and header.casefold().startswith("data:")
        and ";base64" in header.casefold()
    ):
        media_type = header[5:].split(";", 1)[0] or "image/*"
        return Base64Source(data=data, media_type=media_type)
    return URLSource(url=url, media_type="image/*")


def _response(
    payload: Mapping[str, Any],
    *,
    include_images: bool = False,
    state: ToolResultState = ToolResultState.SUCCESS,
) -> ToolChunk:
    content: list[Any] = []
    if include_images:
        for screenshot in payload.get("screenshots", []):
            if isinstance(screenshot, Mapping) and isinstance(
                screenshot.get("url"),
                str,
            ):
                content.append(
                    DataBlock(
                        source=_screenshot_source(screenshot["url"]),
                    ),
                )
    content.append(
        TextBlock(
            type="text",
            text=json.dumps(
                _with_compact_elements(
                    _without_screenshot_urls(payload, attached=include_images),
                ),
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        ),
    )
    return ToolChunk(content=content, state=state, is_last=True)


def _error(code: str, message: str) -> ToolChunk:
    payload = {
        "ok": False,
        "error": {"code": code, "message": message},
    }
    if code in {
        "desktop_busy",
        "focus_failed",
        "input_failed",
        "observation_required",
        "stale_observation",
        "target_not_at_point",
        "unknown_screenshot",
        "user_intervention",
    }:
        payload["requires_observe"] = True
        payload["next_action"] = "observe_window"
    elif code in {"stale_window", "window_not_found"}:
        payload["requires_observe"] = True
        payload["next_action"] = "list_windows"
    return _response(
        payload,
        state=ToolResultState.ERROR,
    )


@tool_descriptor(
    name="computer_use",
    enabled_by_default=True,
    async_execution=True,
    description=(
        "Control approved desktop applications through the native "
        "Computer Use runtime. Observe a window before acting; the runtime "
        "keeps the current observation synchronized between actions."
    ),
    requires_skills=("computer_use",),
)
async def computer_use(
    action: ComputerUseAction,
    app: str = "",
    window_id: str = "",
    screenshot_id: str = "",
    element_id: str = "",
    x: int = 0,
    y: int = 0,
    start_x: int = 0,
    start_y: int = 0,
    end_x: int = 0,
    end_y: int = 0,
    source_element_id: str = "",
    target_element_id: str = "",
    button: str = "left",
    count: int = 1,
    delta_y: int = 0,
    text: str = "",
    value: str = "",
    key: str = "",
    option: str = "",
    steps: list[dict[str, Any]] | str | None = None,
    wait_ms: int = 500,
    timeout_ms: int = 10000,
) -> ToolChunk:
    """Control one observed window at a time.

    Use ``list_apps`` or ``list_windows`` first. Observe a target with
    ``observe_window`` before acting. The client advances the native
    observation after every successful action; native rejects stale state.
    ``launch_app`` accepts an App ID returned by ``list_apps`` or an absolute
    platform-native application path.
    ``observe_window`` returns screenshots and accessibility text.
    Coordinate actions require the ``id`` of an attached screenshot as
    ``screenshot_id``; coordinates are local to that image.
    Inspect the replacement observation after an action changes selection,
    focus, menus, editors, dialogs, or windows. Confirm editable focus before
    typing, and observe again after committing an edit.
    ``run_steps`` performs up to 10 ``steps`` on elements of the current
    observation in order, each an object with ``do`` (``click``, ``fill``,
    ``choose``, ``check``, ``uncheck`` or ``press_key``) plus ``element_id``,
    and ``text`` for fill, ``option`` for choose or ``key`` for press_key.
    ``fill``, ``choose``, ``check`` and ``uncheck`` also work alone, with
    ``element_id`` and ``text`` or ``option``.
    """
    # Each early return maps to one refusal reason the model must be able to
    # tell apart, so they are reported individually rather than merged.
    # pylint: disable=too-many-return-statements
    try:
        action = str(action or "").strip().lower()
        if not action:
            raise ValueError("action is required.")
        if not get_computer_use_feature_state().is_enabled():
            return _error(
                "feature_disabled",
                "Computer Use is turned off. Enable it in the Computer Use "
                "panel to allow desktop automation.",
            )
        if action == "wait":
            _check_rate_limit()
            await asyncio.sleep(max(0, min(wait_ms, 30_000)) / 1000)
            return _response(
                {"ok": True, "action": action, "waited_ms": wait_ms},
            )

        client = get_computer_use_client()
        if action == "stop":
            _check_rate_limit()
            await client.stop_turn()
            return _response({"ok": True, "action": action})

        method, params, include_images = _native_request(
            action,
            app=app,
            window_id=window_id,
            screenshot_id=screenshot_id,
            element_id=element_id,
            x=x,
            y=y,
            start_x=start_x,
            start_y=start_y,
            end_x=end_x,
            end_y=end_y,
            source_element_id=source_element_id,
            target_element_id=target_element_id,
            button=button,
            count=count,
            delta_y=delta_y,
            text=text,
            value=value,
            key=key,
            option=option,
            steps=steps,
        )
        deadline_ms = max(100, min(timeout_ms, 30_000))
        if method in {"sequence", "run_steps"}:
            _check_rate_limit(len(params["steps"]))
        else:
            _check_rate_limit()
        if method == "run_steps":
            deadline_ms = min(
                _BATCH_DEADLINE_MS,
                max(
                    deadline_ms,
                    _BATCH_STEP_DEADLINE_MS * (len(params["steps"]) + 1),
                ),
            )
        result = await client.execute(
            method,
            params,
            deadline_ms=deadline_ms,
        )
        # A single action that brings forward another window of the same
        # application returns that window's observation, screenshots included.
        include_images = include_images or bool(result.get("screenshots"))
        stopped = result.get("stopped")
        failed = (
            action == "sequence"
            and isinstance(
                result.get("error"),
                Mapping,
            )
        ) or (
            method == "run_steps"
            and isinstance(stopped, Mapping)
            and stopped.get("reason") == "step_failed"
        )
        payload = {"ok": not failed, "action": action, **result}
        return _response(
            payload,
            include_images=include_images,
            state=ToolResultState.ERROR if failed else ToolResultState.SUCCESS,
        )
    except ComputerUseProtocolError as error:
        return _error(error.code, str(error))
    except ValueError as error:
        return _error("invalid_request", str(error))
    except (
        Exception
    ) as error:  # noqa: BLE001 - tool calls must not escape errors
        # A tool entry point must not raise, but the errors that reach here are
        # the unexpected ones -- an attribute error, a bad type, a broken
        # import -- not the protocol failures handled above. Collapsing them to
        # one message keeps the turn alive; logging the traceback first keeps
        # them diagnosable rather than lost behind "Computer Use failed".
        _LOGGER.exception("Computer Use tool call failed unexpectedly")
        return _error("tool_failed", f"Computer Use failed: {error}")


def _native_request(
    action: str,
    **values: Any,
) -> tuple[str, dict[str, Any], bool]:
    # One branch per action keeps the whole request contract readable in a
    # single place; splitting it per action would scatter the protocol.
    # pylint: disable=too-many-return-statements
    # pylint: disable=too-many-branches, too-many-statements
    if action == "list_apps":
        return action, {}, False
    if action == "list_windows":
        app = str(values["app"] or "").strip()
        return action, ({"app": app} if app else {}), False
    if action == "launch_app":
        app = str(values["app"] or "").strip()
        if not app:
            raise ValueError(
                "launch_app requires an App ID or an absolute .exe path.",
            )
        return action, {"app": app}, False

    if action == "observe_window":
        window_id = str(values["window_id"] or "").strip()
        if not window_id:
            raise ValueError(
                "observe_window requires window_id from list_windows.",
            )
        return action, {"window_id": window_id}, True
    if action == "close_window":
        return action, {}, False
    if action in {"click", "double_click", "right_click"}:
        params = {}
        element_id = str(values.get("element_id") or "").strip()
        if element_id:
            params["element_id"] = element_id
        else:
            params["screenshot_id"] = _screenshot_id(values)
            params["x"] = values["x"]
            params["y"] = values["y"]
        params["button"] = (
            "right" if action == "right_click" else values["button"]
        )
        params["count"] = 2 if action == "double_click" else values["count"]
        return "click", params, False
    if action == "scroll":
        params = {
            "screenshot_id": _screenshot_id(values),
            "x": values["x"],
            "y": values["y"],
        }
        params["delta_y"] = values["delta_y"]
        return action, params, False
    if action == "drag":
        source_element_id = str(
            values.get("source_element_id") or "",
        ).strip()
        target_element_id = str(
            values.get("target_element_id") or "",
        ).strip()
        if bool(source_element_id) != bool(target_element_id):
            raise ValueError(
                "drag requires both source_element_id and "
                "target_element_id, or neither.",
            )
        params = {}
        if source_element_id:
            params.update(
                source_element_id=source_element_id,
                target_element_id=target_element_id,
            )
        else:
            params.update(
                screenshot_id=_screenshot_id(values),
                start_x=values["start_x"],
                start_y=values["start_y"],
                end_x=values["end_x"],
                end_y=values["end_y"],
            )
        return action, params, False
    if action == "type":
        text = str(values["text"] or "")
        if not text:
            raise ValueError("type requires non-empty text.")
        return (
            "type_text",
            {"text": text},
            False,
        )
    if action in {"invoke", "begin_text_edit", "set_value"}:
        element_id = str(values["element_id"] or "").strip()
        if not element_id:
            raise ValueError(
                f"{action} requires element_id from observe_window.",
            )
        params = {"element_id": element_id}
        if action == "begin_text_edit":
            params["expects_text_input"] = True
        if action == "set_value":
            params["value"] = str(values["value"] or "")
        return (
            (
                "invoke_element"
                if action in {"invoke", "begin_text_edit"}
                else action
            ),
            params,
            False,
        )
    if action == "press_key":
        key = str(values["key"] or "").strip()
        if not key:
            raise ValueError("press_key requires key.")
        return action, {"key": key}, False
    if action == "sequence":
        return action, {"steps": _sequence_steps(values.get("steps"))}, False
    if action == "run_steps":
        # A batch that stops at a new window or popup returns its observation
        # with screenshots, saving the separate observe call.
        return action, {"steps": _batch_steps(values.get("steps"))}, True
    if action in _STEP_ACTIONS:
        element_id = str(values.get("element_id") or "").strip()
        if not element_id:
            raise ValueError(
                f"{action} requires element_id from observe_window.",
            )
        step = {"do": action, "element_id": element_id}
        if action == "fill":
            step["text"] = str(values.get("text") or "")
        if action == "choose":
            option = str(values.get("option") or "").strip()
            if not option:
                raise ValueError("choose requires option, the label to pick.")
            step["option"] = option
        return "run_steps", {"steps": _batch_steps([step])}, True
    raise ValueError(
        "Unknown action. Valid actions: list_apps, list_windows, "
        "observe_window, launch_app, close_window, click, "
        "double_click, right_click, scroll, drag, type, press_key, invoke, "
        "begin_text_edit, set_value, sequence, run_steps, fill, choose, "
        "check, uncheck, wait, stop.",
    )


def _screenshot_id(values: Mapping[str, Any]) -> str:
    screenshot_id = str(values.get("screenshot_id") or "").strip()
    if not screenshot_id:
        raise ValueError(
            "Coordinate input requires screenshot_id from observe_window.",
        )
    return screenshot_id
