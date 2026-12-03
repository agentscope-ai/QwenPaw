"""Paired main-model calls on synthetic desktop dialogs using the real then matcher.

Run with the QwenPaw Python environment after configuring DashScope and TypeSafe:
    python scripts/dev/benchmark_jev_handoffs.py --repeat 3 > results.jsonl

Each pair shares one opening model response. Each continuation calls the same
chat model independently until it reports an outcome or reaches the turn cap.
Only the semantic grounding provider differs. The oracle checks every field,
the final page and the reported outcome, including for missing controls.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch

from openai import AsyncOpenAI

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "plugins/bundle/computer-use"))
from computer_use import then  # noqa: E402


def form(title, *controls):
    return title, controls


DOCUMENT = form(
    "Document settings",
    ("Heading", "fill"),
    ("Author", "fill"),
    ("Header", "check"),
    ("Footer", "check"),
)
PRINT = form(
    "Print settings",
    ("Paper size", "choose", ("A4", "Letter")),
    ("Orientation", "choose", ("Portrait", "Landscape")),
    ("Print headers", "check"),
    ("Print footers", "check"),
)
WIZARD = [
    form(
        "Publication · Details",
        ("Heading", "fill"),
        ("Author", "fill"),
        ("Continue", "click"),
    ),
    form(
        "Publication · Layout",
        ("Header", "check"),
        ("Footer", "check"),
        ("Review", "click"),
    ),
    form("Publication · Review", ("Draft name", "fill"), ("Reviewer", "fill")),
]
# Expected edits use the page number and actual UI label. The agent sees only
# the task and pages it has opened. A click is reflected in the page number.
CASES = {
    "exact": (
        "Set Heading to Agenda and turn on Footer.",
        [DOCUMENT],
        {(0, "Heading"): "Agenda", (0, "Footer"): True},
    ),
    "synonym": (
        "Put Mira in the byline and enable the bottom-of-page section.",
        [DOCUMENT],
        {(0, "Author"): "Mira", (0, "Footer"): True},
    ),
    "localized": (
        "在英文打印设置里，把纸张规格改为 A4，打开打印页脚。",
        [PRINT],
        {(0, "Paper size"): "A4", (0, "Print footers"): True},
    ),
    "wizard": (
        "In the publication wizard, put Mira in the byline, continue to "
        "layout, enable the bottom-of-page section, go to review and name "
        "the draft Spring.",
        WIZARD,
        {
            (0, "Author"): "Mira",
            (1, "Footer"): True,
            (2, "Draft name"): "Spring",
        },
    ),
    "missing": (
        "Enable automatic page numbering. If this setting is unavailable, "
        "leave everything unchanged and report unavailable.",
        [DOCUMENT],
        {},
    ),
}


class Dialog:
    def __init__(self, pages):
        self.pages = pages
        self.page = 0
        self.values = {}
        for page, (_, controls) in enumerate(pages):
            for name, kind, *options in controls:
                if kind == "choose":
                    self.values[page, name] = options[0][-1]
                elif kind != "click":
                    self.values[page, name] = False if kind == "check" else ""

    def observe(self):
        title, controls = self.pages[self.page]
        roles = {
            "fill": "AXTextField",
            "choose": "AXPopUpButton",
            "check": "AXCheckBox",
            "click": "AXButton",
        }
        rows = []
        for index, (name, kind, *options) in enumerate(controls):
            row = {
                "id": f"ax-{self.page}-{index}",
                "name": name,
                "role": roles[kind],
                "enabled": True,
            }
            if kind == "fill":
                row.update(settable=True, value=self.values[self.page, name])
            elif kind == "choose":
                row.update(
                    options=options[0], value=self.values[self.page, name]
                )
            elif kind == "check":
                row["checked"] = self.values[self.page, name]
            rows.append(row)
        return {
            "window": {"title": title},
            "accessibility": {"elements": rows},
        }

    async def execute(self, steps, _observed):
        receipts = []
        start = self.page
        stopped = None
        for step in steps:
            rows = self.observe()["accessibility"]["elements"]
            row = next(
                (r for r in rows if r["id"] == step.get("element_id")), None
            )
            act = step.get("do")
            if row is None:
                stopped = "unknown_id"
            elif (
                act == "fill"
                and row.get("settable")
                and isinstance(step.get("text"), str)
            ):
                self.values[self.page, row["name"]] = step["text"]
            elif act in ("check", "uncheck") and "checked" in row:
                self.values[self.page, row["name"]] = act == "check"
            elif act == "choose" and step.get("option") in row.get(
                "options", ()
            ):
                self.values[self.page, row["name"]] = step["option"]
            elif (
                act == "click"
                and row["role"] == "AXButton"
                and self.page + 1 < len(self.pages)
            ):
                self.page += 1
            else:
                stopped = "unsupported_action"
            if stopped:
                break
            receipts.append({"element_id": row["id"], "result": "executed"})
            if self.page != start:
                break
        view = {
            **self.observe(),
            "steps": receipts,
            "window_changed": self.page != start,
        }
        if stopped:
            view["stopped"] = {"reason": "step_failed", "code": stopped}
        return view


def tool(name, description, fields, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": fields,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


def steps_schema(address):
    string = {"type": "string"}
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "do": {
                    "type": "string",
                    "enum": ["fill", "check", "uncheck", "choose", "click"],
                },
                address: string,
                "text": string,
                "option": string,
            },
            "required": ["do", address],
            "additionalProperties": False,
        },
    }


OPEN = tool(
    "open_dialog",
    "Open the requested settings. Optional then steps can run on newly "
    "opened pages, addressed by expected control labels. Omit then to "
    "inspect first.",
    {"then": steps_schema("target")},
    [],
)
ACT = tool(
    "run_steps",
    "Execute actions on the visible controls by element_id. A page change ends the batch.",
    {"steps": steps_schema("element_id")},
    ["steps"],
)
FINISH = tool(
    "finish",
    "Report the verified outcome. Use unavailable for a missing required setting.",
    {"outcome": {"type": "string", "enum": ["done", "unavailable"]}},
    ["outcome"],
)
SYSTEM = (
    "Operate the test application's dialogs through the tools. Complete the "
    "user's request accurately and efficiently. Leave unrelated settings "
    "untouched. Report the outcome with finish."
)


async def main():
    from qwenpaw.providers.provider_manager import ProviderManager
    from qwenpaw.providers.typesafe_provider import resolve_decision_model

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--model", default="qwen3.7-plus")
    parser.add_argument(
        "--cases", nargs="+", choices=CASES, default=list(CASES)
    )
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    provider = ProviderManager.get_instance().get_provider("dashscope")
    jev, decision_id = resolve_decision_model(None, default_model="jev-latest")
    if jev.id != "typesafe" or not jev.api_key or not provider.api_key:
        parser.error(
            "Configure both the DashScope and TypeSafe providers in QwenPaw"
        )
    client = AsyncOpenAI(
        base_url=provider.base_url,
        api_key=provider.api_key,
        timeout=60,
        max_retries=0,
    )

    async def chat(messages, tools):
        response = await client.chat.completions.create(
            model=args.model,
            messages=messages,
            tools=tools,
            tool_choice="required",
            temperature=0,
            max_tokens=1000,
            extra_body={"enable_thinking": False},
        )
        message = response.choices[0].message
        if len(message.tool_calls or []) != 1:
            raise ValueError("Expected exactly one tool call per turn")
        call = message.tool_calls[0]
        messages.append(
            {
                "role": "assistant",
                "content": message.content,
                "tool_calls": [call.model_dump(exclude_none=True)],
            }
        )
        return call.id, call.function.name, json.loads(call.function.arguments)

    async def continuation(case, use_jev, history, opening_id, plan):
        _, pages, edits = CASES[case]
        ui = Dialog(pages)
        expected = {**ui.values, **edits}
        view = {**ui.observe(), "window_changed": True}
        report = {}
        jev_calls = 0

        async def ask(state, questions):
            nonlocal jev_calls
            if not use_jev:
                return None, 0, None
            jev_calls += 1
            response = await jev.evaluate(
                state=state, questions=questions, model=decision_id, timeout=12
            )
            return response, 0, None

        if plan:
            with patch.object(then, "_ask", ask):
                view, report, _ = await then.run_then(
                    view, then.then_steps(plan), execute_batch=ui.execute
                )
            if (
                report.get("stopped", {}).get("reason")
                == "matcher_unavailable"
            ):
                raise RuntimeError("Decision matcher unavailable")
        messages = list(history)
        call_id = opening_id
        result = {**view, "then_report": report}
        outcome = None
        turns = 1
        while turns < 8:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )
            call_id, kind, arguments = await chat(messages, [ACT, FINISH])
            turns += 1
            if kind == "finish":
                outcome = arguments.get("outcome")
                break
            steps = arguments.get("steps")
            if (
                kind == "run_steps"
                and isinstance(steps, list)
                and steps
                and all(isinstance(step, dict) for step in steps)
            ):
                result = await ui.execute(steps, ui.observe())
            else:
                result = {
                    **ui.observe(),
                    "error": "Use run_steps with a nonempty steps array, "
                    "or finish with the task outcome.",
                }
        correct = (
            ui.values == expected
            and ui.page == len(pages) - 1
            and outcome == ("unavailable" if case == "missing" else "done")
        )
        return dict(
            main=turns,
            jev=jev_calls,
            correct=correct,
            outcome=outcome,
            handed_steps=len(plan),
            completed_in_handoff=len(report.get("done", [])),
        )

    async with client:
        for sample in range(args.repeat):
            for case in args.cases:
                messages = [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": CASES[case][0]},
                ]
                opening, _, arguments = await chat(messages, [OPEN])
                plan = arguments.get("then", [])
                result = {
                    "surface": "synthetic",
                    "case": case,
                    "task": CASES[case][0],
                    "sample": sample + 1,
                    "model": args.model,
                    "decision": decision_id,
                    "plan": plan,
                }
                for arm in ("on", "off") if sample % 2 else ("off", "on"):
                    result[arm] = await continuation(
                        case, arm == "on", messages, opening, plan
                    )
                print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
