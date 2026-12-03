"""Compare Jev on/off in the installed Chrome bookmark manager.

Uses QwenPaw's configured DashScope and TypeSafe providers, Playwright, and a
fresh Chrome profile per arm. Run from the QwenPaw Python environment:
    python scripts/dev/benchmark_jev_chrome.py --repeat 2 --output runs.jsonl
The profiles are reopened to check the persisted folder, names and URLs.
"""

import argparse
import asyncio
import copy
import json
import sys
import tempfile
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from openai import AsyncOpenAI
from playwright.async_api import Error, async_playwright

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "plugins/bundle/computer-use")
)
from computer_use import then  # noqa: E402

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
MANAGER = "chrome://bookmarks/"
FOLDER = "QwenPaw 入职资料"
REPO = "https://github.com/agentscope-ai/QwenPaw"
BOOKMARKS = [
    ("项目首页", REPO),
    ("贡献指南", REPO + "/blob/main/CONTRIBUTING.md"),
    ("安全政策", REPO + "/blob/main/SECURITY.md"),
    ("许可证", REPO + "/blob/main/LICENSE"),
    ("中文说明", REPO + "/blob/main/README_zh.md"),
]
ROLES = {
    "button",
    "menuitem",
    "treeitem",
    "textbox",
    "searchbox",
    "option",
    "listitem",
    "row",
}
SYSTEM = (
    "你在操作真实 Chrome 中文书签管理器。根据当前无障碍观察，用 act 按控件编号点击、双击或填写。"
    "双击书签列表中的文件夹行可进入文件夹。press_key 可发送 Escape 关闭菜单，不需要控件编号。"
    "同一窗口中可以批量操作。如果某次点击之后要做的事情已经确定，可以把后续步骤放在 then，"
    "用预期控件名称描述接下来的菜单、对话框和页面操作；每一层都重新定位。拿不准时可以先看再操作。"
    "用尽量少的调用正确完成用户任务，注意当前选中的文件夹。完成后调用 finish。"
)
COMPLETE_HANDOFFS = (
    "用户已经给全了名称和网址。对可预见的流程，尽量把从打开菜单到填写对话框、"
    "保存的一整段写进 then。重复操作可以在同一计划中继续，最多 30 步。"
    "可以复用之前观察到的准确控件名；中途交回后，基于新观察继续。"
)


def step_list(address, kinds):
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "do": {"type": "string", "enum": [*kinds, "press_key"]},
                address: {"type": "string"},
                "text": {"type": "string"},
                "key": {
                    "type": "string",
                    "enum": [
                        "Escape",
                        "Enter",
                        "Tab",
                        "ArrowDown",
                        "ArrowUp",
                        "ArrowRight",
                        "ArrowLeft",
                    ],
                },
            },
            "required": ["do"],
            "additionalProperties": False,
        },
    }


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "act",
            "description": "Operate visible IDs; optional then is a plan for subsequent surfaces.",
            "parameters": {
                "type": "object",
                "properties": {
                    "steps": step_list(
                        "element_id", ["click", "double_click", "fill"]
                    ),
                    "then": step_list("target", ["click", "fill"]),
                },
                "required": ["steps"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "Report that the requested bookmarks have been filed.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


@asynccontextmanager
async def chrome(playwright, profile):
    context = await playwright.chromium.launch_persistent_context(
        str(profile),
        executable_path=CHROME,
        headless=False,
        chromium_sandbox=True,
        args=[
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
        ],
    )
    try:
        page = context.pages[0]
        await page.goto(MANAGER)
        await page.get_by_role("button", name="整理", exact=True).wait_for()
        yield page
    finally:
        await context.close()


async def tree(page):
    # Inspection only. Every write goes through a visible Chrome control.
    roots = await page.evaluate("() => chrome.bookmarks.getTree()")

    def item(node):
        if "url" in node:
            return {"title": node["title"], "url": node["url"]}
        return {
            "title": node["title"],
            "children": [item(n) for n in node["children"]],
        }

    return {r["id"]: item(r) for r in roots[0]["children"]}


class Manager:
    def __init__(self, page, session):
        self.page = page
        self.session = session
        self.aliases = {}
        self.locators = {}

    async def observe(self):
        nodes = (await self.session.send("Accessibility.getFullAXTree"))[
            "nodes"
        ]
        rows, locators, occurrences = [], {}, Counter()
        title = await self.page.title()
        for node in nodes:
            if node["ignored"]:
                continue
            role = node["role"]["value"]
            name = node.get("name", {}).get("value", "")
            if role in {"menu", "dialog"}:
                title += " / " + (name or role)
            if role not in ROLES or not node.get("backendDOMNodeId"):
                continue
            number = occurrences[role, name]
            occurrences[role, name] += 1
            token = self.aliases.setdefault(
                node["backendDOMNodeId"], f"e{len(self.aliases) + 1}"
            )
            properties = {
                p["name"]: p["value"].get("value")
                for p in node.get("properties", [])
            }
            row = {
                "id": token,
                "role": role,
                "name": name,
                "enabled": not properties.get("disabled", False),
                "actions": ["click"],
                "settable": role in {"textbox", "searchbox"},
            }
            for prop in ("selected", "expanded"):
                if prop in properties:
                    row[prop] = properties[prop]
            if "value" in node:
                row["value"] = node["value"].get("value", "")
            rows.append(row)
            locators[token] = self.page.get_by_role(
                role, name=name, exact=True
            ).nth(number)
        self.locators = locators
        return {
            "window": {"title": title},
            "accessibility": {"elements": rows},
        }

    async def execute(self, steps, observed):
        receipts = []
        view = observed
        for step in steps:
            target = step.get("element_id")
            locator = self.locators.get(target)
            if not locator and step.get("do") != "press_key":
                error = "Control is absent from this surface"
            else:
                try:
                    kind = step["do"]
                    if kind == "press_key":
                        key = step.get("key")
                        if key not in {
                            "Escape",
                            "Enter",
                            "Tab",
                            "ArrowDown",
                            "ArrowUp",
                            "ArrowRight",
                            "ArrowLeft",
                        }:
                            raise ValueError("Unsupported key")
                        await self.page.keyboard.press(key)
                    elif kind == "fill":
                        await locator.fill(step["text"], timeout=2000)
                    elif kind == "click":
                        await locator.click(timeout=2000)
                    elif kind == "double_click":
                        await locator.dblclick(timeout=2000)
                    else:
                        raise ValueError("Unsupported action")
                    await self.page.wait_for_timeout(180)
                    after = await self.observe()
                    if kind == "fill" and not any(
                        r["id"] == target and r.get("value") == step["text"]
                        for r in after["accessibility"]["elements"]
                    ):
                        raise ValueError("The field did not retain its value")
                    receipts.append(
                        {"element_id": target, "result": "executed"}
                    )
                    changed = after["window"] != view["window"] or [
                        r["id"] for r in after["accessibility"]["elements"]
                    ] != [r["id"] for r in view["accessibility"]["elements"]]
                    view = after
                    if changed and kind != "fill":
                        return {
                            **view,
                            "steps": receipts,
                            "surface_changed": True,
                        }
                    continue
                except (Error, KeyError, ValueError) as exc:
                    error = str(exc).splitlines()[0]
            return {
                **await self.observe(),
                "steps": receipts,
                "stopped": {"reason": "step_failed", "message": error},
            }
        return {**view, "steps": receipts}


async def chat(client, model, messages):
    response = await client.chat.completions.create(
        model=model,
        messages=messages,
        tools=TOOLS,
        tool_choice="required",
        parallel_tool_calls=False,
        temperature=0,
        max_tokens=1800,
        extra_body={"enable_thinking": False},
    )
    message = response.choices[0].message
    (call,) = message.tool_calls
    return {
        "role": "assistant",
        "content": message.content,
        "tool_calls": [call.model_dump(exclude_none=True)],
    }


def compact(view):
    return {
        "surface": view["window"]["title"],
        "controls": [
            {
                k: v
                for k, v in r.items()
                if k not in ("actions", "settable")
                and not (k == "enabled" and v)
            }
            for r in view["accessibility"]["elements"]
        ],
    }


async def arm(
    pw,
    profile,
    client,
    model,
    use_jev,
    n,
    opening,
    classifier,
    decision,
    complete,
):
    task = f"请在书签栏新建文件夹「{FOLDER}」，把以下 {n} 个书签放进去，使用指定名称和网址。\n" + "\n".join(
        f"{name} {url}" for name, url in BOOKMARKS[:n]
    )
    trace, asks = [], []

    async def ask(state, questions):
        if not use_jev:
            return None, 0, None
        decision_log = {
            "surface": state["window"],
            "questions": len(questions),
        }
        asks.append(decision_log)
        response = await classifier.evaluate(
            state=state, questions=questions, model=decision, timeout=15
        )
        decision_log["answered"] = True
        return response, 0, None

    async with chrome(pw, profile) as page:
        initial = await tree(page)
        session = await page.context.new_cdp_session(page)
        version = (await session.send("Browser.getVersion"))["product"]
        ui = Manager(page, session)
        view = await ui.observe()
        start = compact(view)
        messages = [
            {
                "role": "system",
                "content": SYSTEM + (COMPLETE_HANDOFFS if complete else ""),
            },
            {
                "role": "user",
                "content": task + "\n" + json.dumps(start, ensure_ascii=False),
            },
        ]
        if opening is None:
            opening = (start, await chat(client, model, messages))
        elif opening[0] != start:
            raise ValueError("The paired starting observations differ")
        done = False
        for turn in range(1, 16 + 6 * n):
            msg = (
                opening[1]
                if turn == 1
                else await chat(client, model, messages)
            )
            messages.append(msg)
            call = msg["tool_calls"][0]
            fn = call["function"]
            args = json.loads(fn["arguments"])
            record = {
                "tool": fn["name"],
                "surface": view["window"]["title"],
                "controls": compact(view)["controls"],
                "args": args,
            }
            trace.append(record)
            if fn["name"] == "finish":
                done = True
                break
            try:
                steps = args["steps"]
                if not steps or not all(isinstance(s, dict) for s in steps):
                    raise ValueError("Use a nonempty array of visible steps")
                plan = (
                    then.then_steps(args["then"]) if args.get("then") else []
                )
                before = view["accessibility"]["elements"]
                view = await ui.execute(steps, view)
                report = view.get("stopped")
                if plan and not report and len(view["steps"]) == len(steps):
                    with patch.object(then, "_ask", ask), patch.object(
                        then,
                        "_log",
                        lambda event: record.update(grounding=event["trace"]),
                    ):
                        view, report, _ = await then.run_then(
                            view, plan, execute_batch=ui.execute, before=before
                        )
                record["report"] = report
            except (KeyError, ValueError) as exc:
                record["report"] = str(exc)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(
                        {**compact(view), "report": record["report"]},
                        ensure_ascii=False,
                    ),
                }
            )

    async with chrome(pw, profile) as reopened:
        actual = await tree(reopened)
    expected = copy.deepcopy(initial)
    expected["1"]["children"].append(
        {
            "title": FOLDER,
            "children": [{"title": k, "url": v} for k, v in BOOKMARKS[:n]],
        }
    )

    def normalize(item):
        if "children" in item:
            item["children"] = sorted(
                (normalize(v) for v in item["children"]),
                key=lambda v: (v["title"], v.get("url", "")),
            )
        return item

    correct = done and {k: normalize(v) for k, v in actual.items()} == {
        k: normalize(v) for k, v in expected.items()
    }
    return opening, dict(
        main=len(trace),
        jev=len(asks),
        correct=correct,
        finished=done,
        chrome=version,
        persisted=actual,
        trace=trace,
        decisions=asks,
    )


async def main():
    from qwenpaw.providers.provider_manager import ProviderManager
    from qwenpaw.providers.typesafe_provider import resolve_decision_model

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sizes", type=int, nargs="+", default=[1, 3, 5], choices=[1, 3, 5]
    )
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--model", default="qwen3.7-plus")
    parser.add_argument(
        "--complete-handoffs",
        action="store_true",
        help="Encourage longer handoffs in both arms.",
    )
    args = parser.parse_args()
    provider = ProviderManager.get_instance().get_provider("dashscope")
    classifier, decision = resolve_decision_model(
        None, default_model="jev-latest"
    )
    if (
        classifier.id != "typesafe"
        or not classifier.api_key
        or not provider.api_key
    ):
        parser.error("Configure DashScope and TypeSafe in QwenPaw")
    async with AsyncOpenAI(
        base_url=provider.base_url,
        api_key=provider.api_key,
        max_retries=0,
        timeout=60,
    ) as client, async_playwright() as pw:
        with args.output.open("x") as log, tempfile.TemporaryDirectory(
            prefix="jev-chrome-"
        ) as directory:
            for sample in range(args.repeat):
                for n in args.sizes:
                    opening = None
                    for label in (
                        ("on", "off") if sample % 2 else ("off", "on")
                    ):
                        profile = Path(directory) / f"{n}-{sample}-{label}"
                        opening, result = await arm(
                            pw,
                            profile,
                            client,
                            args.model,
                            label == "on",
                            n,
                            opening,
                            classifier,
                            decision,
                            args.complete_handoffs,
                        )
                        entry = dict(
                            size=n,
                            sample=sample + 1,
                            arm=label,
                            planning="complete"
                            if args.complete_handoffs
                            else "default",
                            model=args.model,
                            decision=decision,
                            **result,
                        )
                        print(
                            json.dumps(entry, ensure_ascii=False),
                            file=log,
                            flush=True,
                        )
                        print(
                            n,
                            sample + 1,
                            label,
                            result["main"],
                            result["jev"],
                            result["correct"],
                            flush=True,
                        )


if __name__ == "__main__":
    asyncio.run(main())
