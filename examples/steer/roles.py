# -*- coding: utf-8 -*-
"""Scripted decisions for the offline demo. Tool calls are real."""

import asyncio
import json

from qwenpaw.plugins.messages import ContentBlock

REQUESTS = {
    "ppt": "请两位同事并行做 BABA 业务介绍 PPT 和查 BABA 模拟股价，收齐一起告诉我。",
    "incident": "帮我盯着支付服务的发布，只在健康检查变红时提醒我。",
    "market": "跟踪 TSLA。BABA 有新订单就提醒一次，之后停掉 BABA，把 TSLA 改为主动提醒。",
    "background": "后台统计这批构建日志里的错误种类，完成后把结果留在这里。",
    "release": "让测试和文档同事并行检查 R42，收齐两份结果再告诉我能否发布。",
}

RULES = {
    "incident": [
        dict(
            source="plugin:demo-feed",
            topic="deploy.health",
            match={"service": "payments", "health": "red"},
        ),
    ],
    "market": [
        dict(
            source="plugin:demo-feed",
            topic="market.news",
            parameters={"symbol": "TSLA"},
            mode="inject",
        ),
        dict(
            source="plugin:demo-feed",
            topic="market.news",
            parameters={"symbol": "BABA"},
        ),
    ],
}

NEW = "新增一份覆盖三个季度的物流订单，未披露金额"
FINDING = "新增跨季度物流订单，金额未披露，无法估计利润贡献。"
RECAP = "刚才有什么重要变化？"
FOLLOW_UP = "有新消息吗？"
LOGS = "统计不同的错误代码：E404 E503 E404"
STEER = "继续等齐两项检查，答复时先说文档问题。"
DOCS_FIRST = "安装链接应改为 /install。支付失败 2 项，暂缓发布 R42。"
CHECKS = {
    "qa": "检查 R42 的回归结果，统计通过与失败的项目。",
    "docs": "检查 R42 安装指南的链接，找出失效地址。",
}


def call(name, key, **args):
    return ContentBlock(
        "tool_call",
        id=key,
        name=name,
        arguments=json.dumps(args),
    )


def text(value):
    return ContentBlock(text=value)


class Roles:
    def __init__(self, trace):
        from ppt import Ppt

        self.ppt = Ppt(self)
        self.trace = trace
        self.reports = False
        self.scenario = ""
        self.waiting = asyncio.Event()
        self.started = {name: asyncio.Event() for name in CHECKS}
        self.finish = asyncio.Event()
        self.read_logs = asyncio.Event()
        self.batch = {}
        self.requests = []
        self.hints = []

    @property
    def main_calls(self):
        return sum(who == "main" for who, _ in self.requests)

    async def worker(self, who, prompt, last):
        if who == "audit":
            await self.read_logs.wait()
            codes = set(prompt.split("：")[-1].split())
            return text(
                f"日志中有 {len(codes)} 种错误：" + "、".join(sorted(codes)) + "。",
            )
        assert "R42" in prompt
        if last.type != "tool_result" and self.reports:
            # Both notices arrive while the parent is already waiting.
            await self.waiting.wait()
            return call(
                "send_message",
                "progress",
                target="parent",
                message=f"{who} 已开工",
            )
        self.started[who].set()
        if self.reports and who == "qa" and self.scenario != "release-stop":
            await self.started["docs"].wait()
        else:
            await self.finish.wait()
        if last.id != "findings":
            return call("inspect_release", "findings")
        summary = last.output[0].text
        self.trace(who, "inspect_release → " + summary)
        return text(summary)

    async def answer(self, who, request):
        if not request.tools:
            assert "title" in request.messages[0].content[0].text.lower()
            message = request.messages[-1].content[0].text
            return text("BABA 公告提醒" if "BABA" in message else "任务进度")
        self.requests.append((who, request))
        prompts = [
            m.content[0].text for m in request.messages if m.role == "user"
        ]
        prompt = prompts[-1]
        blocks = [b for m in request.messages for b in m.content]
        last = next(b for b in reversed(blocks) if b.type != "hint")
        if last.type == "tool_result":
            result = last.output[0].text
            if result.startswith("ERROR") and not (
                self.scenario == "ppt-reject" and last.id == "ask"
            ):
                raise RuntimeError(result)
            if last.id == "progress":
                self.trace(who, "send_message → " + result)

        if self.scenario.startswith("ppt"):
            return await self.ppt.answer(who, prompts, blocks)
        if who != "main":
            return await self.worker(who, prompt, last)

        self.hints = [b.text for b in blocks if b.type == "hint"]
        if prompt == STEER:
            result = next(
                b for b in reversed(blocks) if b.type == "tool_result"
            )
            return self.release(result, blocks, docs_first=True)
        if prompt == RECAP:
            history = str(blocks)
            assert FINDING in history
            assert "更新了交付计划" in history
            return text("TSLA 更新了交付计划。BABA " + FINDING)
        if prompt == FOLLOW_UP:
            if "E503" in str(self.hints):
                return text("构建日志有两种错误，E404 和 E503。")
            if NEW in str(self.hints):
                return text("BABA 有新的物流订单，金额未披露。")
            if "payments" in str(self.hints) and "red" in str(self.hints):
                return text("支付服务最近一次健康检查变红。")
            return text("没有新资料。")
        if (
            self.reports
            and self.hints
            and self.hints[-1].startswith(
                (
                    "[market.news from ",
                    "[deploy.health from ",
                    "[Task ",
                ),
            )
        ):
            return self.react(self.hints, last)
        if prompt == REQUESTS["background"]:
            if last.type == "tool_result":
                return text("日志检查已交给后台。")
            return call(
                "submit_to_agent",
                "assign-audit",
                to_agent="audit",
                text=LOGS,
            )
        if prompt in REQUESTS.values():
            return self.assign(prompt, last, blocks)
        return self.react(self.hints if self.reports else prompts, last)

    def assign(self, prompt, last, blocks):
        """Subscribe to streams or assign the requested checks."""
        scenario = next(k for k, v in REQUESTS.items() if v == prompt)
        if self.reports and scenario in RULES:
            if last.type != "tool_result":
                return call(
                    "manage_subscriptions",
                    "list",
                    action="sources",
                    topic="market" if scenario == "market" else "health",
                )
            if last.id == "list":
                catalog = last.output[0].text
                for rule in RULES[scenario]:
                    assert f"{rule['source']} {rule['topic']}" in catalog
                return tuple(
                    call(
                        "manage_subscriptions",
                        f"rule-{index}",
                        action="subscribe",
                        **item,
                    )
                    for index, item in enumerate(RULES[scenario])
                )
        if scenario != "release":
            return text("关注已建立。" if self.reports else "可以在你追问时读取新资料。")
        return self.release(last, blocks)

    def release(self, last, blocks, docs_first=False):
        """Wait once unless a correction or an explicit deadline returns early."""
        if last.type != "tool_result":
            return tuple(
                call(
                    "submit_to_agent",
                    f"assign-{name}",
                    to_agent=name,
                    text=task,
                )
                for name, task in CHECKS.items()
            )
        short_wait = self.scenario == "release-timeout"
        if last.id.startswith("assign-"):
            for block in blocks:
                if block.type == "tool_result" and block.id.startswith(
                    "assign-",
                ):
                    name = block.id.removeprefix("assign-")
                    result = block.output[0].text
                    assert "[TASK_ID:" in result, result
                    self.batch[name] = result.split("[TASK_ID: ", 1)[1].split(
                        "]",
                        1,
                    )[0]
                    self.trace("delegate", f"{name} → {self.batch[name]}")
            assert self.batch.keys() == CHECKS.keys()
            if not self.reports:
                return text("两项检查已交给后台。")
            return call(
                "wait_agent",
                "both",
                task_ids=list(self.batch.values()),
                **({"timeout": 1} if short_wait else {}),
            )
        if last.id == "both" and (docs_first or short_wait):
            result = last.output[0].text
            reason = (
                "[WAIT_INTERRUPTED: steer]"
                if docs_first
                else "[WAIT_TIMED_OUT: yes]"
            )
            assert reason in result, result
            assert "支付失败 2 项" in result
            assert (
                f"[TASK_ID: {self.batch['docs']}] [STATE: running]" in result
            )
            self.trace("wait", f"{reason} 已收到 QA，继续等待 Docs")
            return call(
                "wait_agent",
                "remaining",
                task_ids=[self.batch["docs"]],
            )
        assert last.id in ("both", "remaining")
        results = [
            b.output[0].text
            for b in blocks
            if b.type == "tool_result" and b.id in ("both", "remaining")
        ]
        return self.react(results, docs_first=docs_first)

    def react(self, messages, last=None, docs_first=False):
        evidence = " ".join(messages)
        if NEW in evidence:
            assert "TSLA" in evidence
            if last.id in ("edit", "stop"):
                return text("BABA：" + FINDING)
            ids = {}
            for message in messages:
                if message.startswith("[market.news from "):
                    header, body = message.split("\n", 1)
                    symbol = body.split("：", 1)[0]
                    ids[symbol] = header.rsplit(" ", 1)[1].rstrip("]")
            return (
                call(
                    "manage_subscriptions",
                    "stop",
                    action="unsubscribe",
                    subscription_id=ids["BABA"],
                ),
                call(
                    "manage_subscriptions",
                    "edit",
                    action="update",
                    subscription_id=ids["TSLA"],
                    mode="follow_up",
                ),
            )
        if "deploy.health" in evidence:
            return text("payments 健康检查变红。建议暂停放量，核对最近部署。")
        if "E503" in evidence:
            return text("构建日志有两种错误，E404 和 E503。")
        if (
            "支付失败 2 项" in evidence
            and "/setup" in evidence
            and "/install" in evidence
        ):
            if docs_first:
                return text(DOCS_FIRST)
            return text("暂缓发布 R42。支付失败 2 项，安装链接应改为 /install。")
        return text("已收到一份结果，等待另一份。")
