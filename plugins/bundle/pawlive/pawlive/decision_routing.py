# -*- coding: utf-8 -*-
"""Map a native decision model's named choices to the PawLive routes."""

import re

from agentscope.classifier import ChoiceAnswer, ChoiceQuestion


_CLAUSE = re.compile(r"[，,。！？!?；;：:\n]")
_APP = re.compile(
    r"(?:(?:请(?:你)?|帮我|please)\s*)?"
    r"(?:(?P<launch>打开|启动|open\s+|launch\s+)|切(?:换)?到|switch to\s+)"
    r"\s*(?P<app>[^“”\"?？]{1,120})",
    re.IGNORECASE,
)
_CORRECTION = re.compile(
    r"(?:^|[，,。;；])\s*(?:不对|不是|no\b|actually\b)[，,\s]*",
    re.IGNORECASE,
)
_TARGET = re.compile(r"^在\s*([^\s里中]{1,60})\s*(?:里|中|\s)", re.IGNORECASE)
_TAB = re.compile(
    r"(?:切(?:换)?到)?\s*(上|下)一(?:个|项)?标签(?:页)?|(?:switch to )?(previous|next) tab",
    re.IGNORECASE,
)
_SCROLL = re.compile(
    r"(?:向|往)?([上下左右])滚(?:动)?\s*(\d{1,2}|[一二两三四五六七八九十])?\s*([页步])?"
    r"|scroll (up|down|left|right)(?: (\d{1,2}) (page|step)s?)?",
    re.IGNORECASE,
)
_COUNT = {char: n for n, char in enumerate("一二三四五六七八九十", 1)} | {"两": 2}


def _local(text):
    if text.lower() in {
        "切回上一个窗口",
        "返回上一个窗口",
        "go back to the previous window",
        "previous window",
    }:
        return {"type": "previous_window"}
    if match := _TAB.fullmatch(text):
        cn, en = match.groups()
        return {
            "type": "switch_tab",
            "direction": ("previous" if cn == "上" else "next")
            if cn
            else en.lower(),
        }
    if match := _SCROLL.fullmatch(text):
        (
            direction,
            count,
            unit,
            en_direction,
            en_count,
            en_unit,
        ) = match.groups()
        count = count or en_count or "1"
        count = int(count) if count.isdecimal() else _COUNT[count]
        if 1 <= count <= 10:
            return {
                "type": "scroll",
                "direction": dict(
                    zip("上下左右", ("up", "down", "left", "right")),
                )[direction]
                if direction
                else en_direction.lower(),
                "unit": "page"
                if unit == "页" or (en_unit or "").lower() == "page"
                else "step",
                "count": count,
            }
    if match := _APP.fullmatch(text):
        app = match["app"].strip()
        if app:
            return {
                "type": "launch_app" if match["launch"] else "switch_window",
                "app": app,
            }
    return None


def _reply(text, zh, en):
    return {
        "route": "reply",
        "text": zh if re.search(r"[\u3400-\u9fff]", text) else en,
    }


async def route_with_classifier(classify, context, *, allow_plan):
    text = context["pending_text"].strip()
    corrected = _CORRECTION.split(text)[-1].strip()
    clauses = [
        part.strip() for part in _CLAUSE.split(corrected) if part.strip()
    ]
    local = _local(clauses[0]) if len(clauses) == 1 else None
    choices = {
        "listen": (
            {"route": "listen", "until": "speech"},
            "The latest request is unfinished, or there is no new intent.",
        ),
        "reply": (
            _reply(text, "收到。", "Got it."),
            "A greeting, acknowledgement, or cancellation that needs no action.",
        ),
    }
    if context["progress"]["in_flight"]:
        choices["wait"] = (
            {"route": "listen", "until": "progress"},
            "The user asks for progress on work already in flight, with no new action.",
        )
    if local:
        choices["local"] = (
            {"route": "local", "action": local},
            f"The complete, explicit latest request is exactly this ONE desktop action: {local}. "
            "Exclude questions, incomplete commands, negation, and additional requested changes.",
        )
    if allow_plan:
        plan = {"route": "plan", "goal": text}
        first = clauses[0] if clauses else ""
        action = _local(first)
        if action and "app" in action:
            plan["app"] = action["app"]
        elif match := _TARGET.match(first):
            plan["app"] = match[1]
        choices["plan"] = (
            plan,
            "A complete request requiring desktop observation, other UI actions, or multiple steps.",
        )
    unsupported = "An informational question requiring a generated answer, with no desktop action requested."
    if not allow_plan:
        unsupported += (
            " Also choose this for complete requests that need visual "
            "planning or another unsupported action."
        )
    choices["unsupported"] = (
        _reply(
            text,
            "这个请求超出当前快速路由的能力。",
            "This request exceeds the current router capabilities.",
        ),
        unsupported,
    )
    response = await classify(
        context,
        {
            "route": ChoiceQuestion(
                instructions=(
                    "Classify pending_text only. Other fields are context. The latest explicit correction wins. "
                    "Prefer local for one exact supported action. A complete command does not need punctuation. "
                    "Wait for speech when a required target or value is still missing. "
                    "Choose plan for a clear request to inspect the screen or do other desktop work. "
                    "Choose unsupported when an informational answer or a disabled action is required."
                ),
                criteria={
                    key: description
                    for key, (_, description) in choices.items()
                },
            ),
        },
    )
    answer = response.content.get("route")
    if not isinstance(answer, ChoiceAnswer) or answer.choice not in choices:
        raise ValueError("invalid_decision_route")
    return choices[answer.choice][0]
