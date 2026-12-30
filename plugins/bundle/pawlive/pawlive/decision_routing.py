# -*- coding: utf-8 -*-
"""Map a native decision model's named choices to the PawLive routes."""

import re
from urllib.parse import urlsplit

from agentscope.classifier import ChoiceAnswer, ChoiceQuestion

from .transcript import count_value

_CLAUSE = re.compile(
    r"[，,。！？!?；;：:\n]|\.(?=\s)|然后|接着|\b(?:and\s+)?then\b",
    re.I,
)
_OPENING_BOUNDARY = re.compile(r"[，,。]|[.!](?=\s)")
_APP = re.compile(
    r"(?:(?:请(?:你)?|帮我|please)\s*)?"
    r"(?:(?P<launch>打开|启动|open\s+|launch\s+)|切(?:换)?到|switch to\s+)"
    r"\s*(?P<app>[^“”\"?？]{1,120})",
    re.IGNORECASE,
)
_UI_TARGET = re.compile(
    r"(?:工具栏|侧边栏|菜单|对话框|面板|选项卡|标签页|搜索框|查找栏|"
    r"\b(?:toolbar|sidebar|bar|menu|dialog|panel|tab|field|popup))[。.]*$",
    re.I,
)
_CORRECTION = re.compile(
    r"(?:^|[，,。;；.])\s*(?:不对|不(?=[，,])|改成|no(?=,)|actually\b)[，,\s]*",
    re.IGNORECASE,
)
_STOP = re.compile(
    r"(?:^|[，,。;；])\s*(?:请)?(?:先|暂时)?(?:不要|不用|别|取消|算了|等一下|停下|停止|do not\b|don't\b|stop\b|cancel\b)",
    re.I,
)
_TARGET = re.compile(r"^在\s*([^\s里中]{1,60})\s*(?:里|中|\s)", re.IGNORECASE)
_WINDOW = re.compile(
    r"(?:请\s*)?在\s*(?P<app>\w[\w .-]{0,59}?)\s*的\s*"
    r"(?P<title>\S[^，,。\n]{0,119}?)\s*窗口(?:中|里)?",
)
_TAB = re.compile(
    r"(?:切(?:换)?到)?\s*(上|下)一(?:个|项)?标签(?:页)?|(?:switch to )?(previous|next) tab",
    re.IGNORECASE,
)
_SCROLL = re.compile(
    r"(?:向|往)?([上下左右])滚(?:动)?\s*(\d{1,2}|[一二两三四五六七八九十])?\s*([页步])?"
    r"|scroll (up|down|left|right)(?: (\d{1,2}) (page|step)s?)?",
    re.IGNORECASE,
)
READ_VIEW = re.compile(
    r"(?:what (?:does|do) [^,;?!]+ (?:say|read|show|display)|"
    r"tell me (?:the )?(?:result|output) (?:on|in) (?:the )?(?:screen|window|page)|"
    r"(?:请)?告诉我(?:屏幕|窗口|页面)(?:上|里|中)?的(?:结果|输出|内容)|"
    r"(?:请|帮我)?(?:读出|念出|读一下)[^，。；！？]+|"
    r"[^，。；！？]+(?:显示|写着|写的)(?:的是|了|是)?什么)[?？。.]*",
    re.I,
)
SINGLE_BUTTON = re.compile(
    r"(?!.*(?:\b(?:then|and|twice|again)\b|然后|接着|再点击|两次|多次))"
    r"(?:(?:click|press) (?:the )?([\w -]+) button|(?:请)?(?:单击|点击|按下)([\w -]+)按钮)[。.]*",
    re.I,
)
_LITERAL = re.compile(
    r"(?:点击|输入|搜索|(?:click|type|search for)\s+)\s*"
    r'(?:"[^"\r\n]+"|“[^“”\r\n]+”)',
    re.I,
)
URL = re.compile(r'https?://(?:[^\s，。；、"<>,]|,(?!\s))+')
NEW_GRID = re.compile(
    r"(?:(?:新建|另建|创建)(?:一个|一份)?(?:空白)?(?:表格|工作簿|电子表格)"
    r"|create (?:a )?new (?:blank )?(?:workbook|spreadsheet))"
    r"(?:[，,]\s*(?:(?:随机)?(?:填[写入]|填(?![写入])|写入|录入)"
    r"|(?:randomly )?(?:fill|enter)\b)\s*\w.*)?[。. ]*",
    re.I,
)
SETTING = re.compile(
    r"(?:进入|切换到|切换至|启用|switch to |enter )\s*"
    r"([\w -]{1,40}?)\s*(模式|布局|视图|主题|\bmode|\blayout|\bview|\btheme)",
    re.I,
)


def final_button(request):
    """A separate, explicit final instruction to press one named button."""
    parts = [part.strip() for part in _CLAUSE.split(request) if part.strip()]
    if len(parts) == 2 and (match := SINGLE_BUTTON.fullmatch(parts[-1])):
        return (match[1] or match[2]).strip().casefold()
    return None


def visit_url(request):
    urls = URL.findall(request)
    if len(urls) == 1 and len(urls[0]) <= 300:
        try:
            url = urlsplit(urls[0])
            if url.hostname and url.username is None and "\\" not in urls[0]:
                return urls[0]
        except ValueError:
            pass
    return None


def explicit_visit(text, url):
    """Only an explicit navigation clause can skip the first model call."""
    if not url.isascii() or url.endswith((",", ".", "?", "!")):
        return False
    verb, address, tail = text.partition(url)
    return bool(
        address
        and re.fullmatch(
            r"(?:重新)?(?:进入|访问|打开)|(?:re)?visit|go to|navigate to",
            verb.strip(),
            re.I,
        )
        and re.match(r"^\s*(?:页面|网页)?\s*(?:$|[，,。])", tail),
    )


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
        count = count_value(count or en_count or "1")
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
        if app and not _UI_TARGET.search(app):
            return {
                "type": "launch_app" if match["launch"] else "switch_window",
                "app": app,
            }
    return None


def simple_action(text):
    """Only one complete, explicit local instruction."""
    request = text.strip().rstrip("。.!！")
    if _CLAUSE.search(request) or re.search(r"[?？]|[吗么呢]$", request):
        return None
    return _local(request)


def interrupted(text):
    return bool(_CORRECTION.search(text) or _STOP.search(text))


def opening_action(text, *, allow_window=False):
    """Only prepare an explicit app clause after hearing a continuation."""
    boundary = _OPENING_BOUNDARY.search(text)
    if not boundary or interrupted(text):
        return None
    tail = text[boundary.end() :].strip()
    if len(tail) < 2:
        return None
    if re.match(
        r"不|别|先[别不]|等|改|停|取消|算了|错|"
        r"(?:no|wait|stop|cancel|actually|instead|do not|don't)\b",
        tail,
        re.I,
    ):
        return None
    first = text[: boundary.start()].strip()
    if allow_window and (window := _WINDOW.fullmatch(first)):
        return {"type": "switch_window", **window.groupdict()}
    action = _local(first)
    if action and re.fullmatch(r"[\w .-]{1,48}", action.get("app", "")):
        return action
    return None


def current_request(text, *, standalone=False):
    """A full replacement names its own app. A revised detail needs context."""
    parts = _CORRECTION.split(text)
    if len(parts) > 1 and not re.search(r'["“”]', "".join(parts[:-1])):
        latest = parts[-1].lstrip()
        if (standalone and simple_action(latest)) or opening_action(
            latest,
            allow_window=True,
        ):
            return latest
    return text


def direct_route(text, progress):
    """Route complete commands on a selected target without guessing intent."""
    if not progress.active_app or progress.in_flight:
        return None
    request = text.strip()
    if opening := opening_action(request):
        app = opening["app"]
        if app.casefold() not in {
            progress.active_app.casefold(),
            (progress.active_alias or "").casefold(),
        }:
            return None
        # Match only an explicit setup request. The planner still checks
        # the actual window and controls before preparing its first action.
        text = re.split("[，,]", request, maxsplit=1)[1].strip()
        url = visit_url(text)
        if not re.search(r"[?？]|(?:吗|么|呢)[。.]?$", text) and (
            url
            and explicit_visit(text, url)
            or NEW_GRID.fullmatch(text)
            or SETTING.fullmatch(
                re.split("[，,。]", text, maxsplit=1)[0].strip(),
            )
        ):
            return {"route": "plan", "goal": request, "app": app}
    text = text.strip().rstrip("。.")
    if not interrupted(text) and (
        _LITERAL.fullmatch(text)
        or READ_VIEW.fullmatch(text)
        or SINGLE_BUTTON.fullmatch(text)
        or not _CLAUSE.search(text)
        and _APP.fullmatch(text)
        and _UI_TARGET.search(text)
    ):
        return {"route": "plan", "goal": text}
    action = _local(text)
    if action and action["type"] in {"scroll", "switch_tab"}:
        return {"route": "local", "action": action}
    return None


def _reply(text, zh, en):
    return {
        "route": "reply",
        "text": zh if re.search(r"[\u3400-\u9fff]", text) else en,
    }


async def route_with_classifier(classify, context, *, allow_plan):
    text = context["pending_text"].strip()
    request = _CORRECTION.split(text)[-1].strip()
    clauses = [part.strip() for part in _CLAUSE.split(request) if part.strip()]
    if (
        clauses
        and _STOP.match(clauses[-1])
        and (
            len(clauses) == 1
            or (
                len(clauses) == 2
                and _APP.fullmatch(clauses[0])
                and not re.match(r"(?:取消|cancel\b)", clauses[-1], re.I)
            )
            or re.fullmatch(
                r"(?:先|暂时)?(?:不要操作|别动|别操作|取消|算了|等一下|停下|停止|stop|cancel)",
                clauses[-1],
                re.I,
            )
        )
    ):
        return _reply(text, "已停止。", "Stopped.")
    local = _local(clauses[0]) if len(clauses) == 1 else None
    choices = {
        "listen": (
            {"route": "listen", "until": "speech"},
            "Wait for speech when the user has yet to state a complete actionable request.",
        ),
        "reply": (
            _reply(text, "收到。", "Got it."),
            "Greeting, acknowledgement or cancellation.",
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
        elif match := _WINDOW.fullmatch(first):
            plan.update(match.groupdict())
        elif match := _TARGET.match(first):
            plan["app"] = match[1]
        choices["plan"] = (
            plan,
            "Carry out a clear interactive or multi-step task. Use this even if some "
            "later steps depend on future screen or sound cues.",
        )
    unsupported = "Needs a generated answer" + (
        " without UI work." if allow_plan else " or visual planning."
    )
    choices["unsupported"] = (
        _reply(
            text,
            "这个请求超出当前快速路由的能力。",
            "This request exceeds the current router capabilities.",
        ),
        unsupported,
    )
    progress = context["progress"]
    state = {"pending_text": text}
    for key in ("active_app", "in_flight", "last_result"):
        if progress.get(key):
            state[key] = progress[key]
    if context.get("last_decision"):
        state["last_decision"] = context["last_decision"]
    response = await classify(
        state,
        {
            "route": ChoiceQuestion(
                instructions=(
                    "Classify pending_text. Latest correction wins. "
                    "Listen if incomplete. Reply to cancellations and negations. "
                    "Prefer local for one exact action. "
                    "No punctuation required."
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
