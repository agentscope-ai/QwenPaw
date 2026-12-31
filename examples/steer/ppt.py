# -*- coding: utf-8 -*-
"""Scripted coworkers. Only the environment controls when work can finish."""

import asyncio
import json
from contextlib import contextmanager
from unittest.mock import patch

from roles import call, text

ASSIGNMENTS = {
    "slides": "制作 BABA 业务介绍 PPT，先写中文初稿。",
    "quote": "查一下 BABA 的模拟股价。",
}
QUESTION = "PPT 做到哪了？先告诉我进度。"
REVISION = "PPT 改成英文 10 页，等两项都完成再一起回答。"
PROGRESS = "PPT 已保存 2 页中文稿。"
SKIP = "先不用等进度，两项工作都继续。"
EARLY = {
    "ppt-reject": "进度查询未送达。",
    "ppt-complete": "制稿同事已交付 2 页中文稿。",
    "ppt-steer": "不再等进度，两项工作继续。",
    "ppt-stop": None,
}
STATUS = "PPT 任务仍在运行，目前只能查到任务状态。"
FINAL = "PPT 已保存 10 页英文稿。BABA 模拟报价 123.45 美元。"
DRAFT = ["# 阿里巴巴\n业务概览", "# 零售\n线上交易平台"]
DECK = [
    "# Alibaba\nA business overview",
    "# Domestic commerce\nTaobao and Tmall connect buyers and sellers.",
    "# International commerce\nAliExpress serves cross-border shoppers.",
    "# Wholesale\nAlibaba.com connects businesses with suppliers.",
    "# Logistics\nCainiao supports parcel delivery.",
    "# Cloud\nAlibaba Cloud offers computing and storage.",
    "# Merchants\nAdvertising helps sellers reach customers.",
    "# Customers\nProduct search supports discovery.",
    "# Risks\nCompetition can put pressure on margins.",
    "# Summary\nCommerce and cloud serve different customer needs.",
]


class Ppt:
    def __init__(self, roles):
        self.roles = roles
        self.batch = {}
        self.waiting = asyncio.Event()
        self.progress = asyncio.Event()
        self.revised = asyncio.Event()
        self.finish = asyncio.Event()
        self.drafted = asyncio.Event()

    @contextmanager
    def observe_waits(self):
        from qwenpaw.app import task_runtime
        from qwenpaw.app.routers import console

        owner, name = (
            (task_runtime, "wait_for_tasks")
            if self.roles.reports
            else (console, "_wait_for_tasks")
        )
        wait = getattr(owner, name)

        async def observe(task_ids, **kwargs):
            if kwargs.get("after") is not None:
                assert task_ids == [self.original]
                assert isinstance(kwargs["after"], int)
                self.progress.set()
            else:
                assert set(task_ids) == set(self.batch.values())
                assert kwargs["mode"] == "all"
                if self.waiting.is_set():
                    self.revised.set()
                else:
                    self.waiting.set()
            return await wait(task_ids, **kwargs)

        with patch.object(owner, name, observe):
            yield

    async def quote_done(self):
        from qwenpaw.app import task_runtime, task_store

        quote = self.batch["quote"]
        worker = task_runtime.get(quote)
        if worker:
            await asyncio.shield(worker.asyncio_task)
        assert (await task_store.get_task(quote))["state"] == "completed"
        assert (await task_store.get_task(self.batch["slides"]))[
            "state"
        ] == "running"
        self.roles.trace("tasks", "报价已完成，PPT 仍在制作")

    async def finish_after_quote(self):
        await self.revised.wait()
        if self.roles.scenario != "ppt-quote-first":
            await self.quote_done()
        self.finish.set()

    async def answer(self, who, prompts, blocks):
        last = next(
            (b for b in reversed(blocks) if b.type == "tool_result"),
            None,
        )
        if who == "main":
            return self.main(prompts[-1], last, blocks)
        if who == "quote":
            if last is None:
                if self.roles.scenario == "ppt-quote-first":
                    await self.progress.wait()
                else:
                    await self.revised.wait()
                return call("read_quote", "quote")
            return text(last.output[0].text)

        assert who == "slides"
        if last is None and REVISION not in prompts[-1]:
            return call("write_slides", "draft", slides=DRAFT)
        if last and last.id == "draft":
            assert "已保存 2 页中文稿" in last.output[0].text
            self.drafted.set()
            await self.progress.wait()
            if self.roles.scenario in ("ppt-steer", "ppt-stop"):
                await self.finish.wait()
            if self.roles.scenario == "ppt-quote-first":
                await self.quote_done()
            return call("read_slides", "proof")
        if last and last.id == "proof":
            assert QUESTION in str(blocks)
            assert "已保存 2 页中文稿" in last.output[0].text
            if self.roles.scenario == "ppt-complete":
                return text(last.output[0].text)
            return call(
                "send_message",
                "sent",
                target="parent",
                mode="inject",
                message=PROGRESS,
            )
        if last and last.id == "sent":
            await self.revised.wait()
            return call("read_slides", "resume")
        if last and last.id == "english":
            assert "已保存 10 页英文稿" in last.output[0].text
            return text(last.output[0].text)
        assert REVISION in str(blocks)
        await self.finish.wait()
        return call("write_slides", "english", slides=DECK)

    def main(self, prompt, last, blocks):
        v3 = self.roles.reports
        if last is None:
            return tuple(
                call(
                    "submit_to_agent",
                    f"assign-{name}",
                    to_agent=name,
                    text=task,
                )
                for name, task in ASSIGNMENTS.items()
            )
        result = last.output[0].text
        if last.id.startswith("assign-"):
            for b in blocks:
                if b.type == "tool_result" and b.id.startswith("assign-"):
                    name = b.id.removeprefix("assign-")
                    self.batch[name] = (
                        b.output[0].text.split("[TASK_ID: ")[1].split("]")[0]
                    )
            self.original = self.batch["slides"]
            return self.wait("initial")
        if last.id == "initial" and prompt == QUESTION:
            if v3:
                assert "[WAIT_INTERRUPTED: steer]" in result, result
                return self.steer("ask", QUESTION)
            assert "[WAIT_TIMED_OUT: yes]" in result, result
            assert (
                f"[TASK_ID: {self.original}] [STATE: running]" in result
            ), result
            return text(STATUS)
        case = self.roles.scenario
        if last.id == "ask" and case in EARLY:
            if case == "ppt-reject":
                assert "message rejected (404)" in result, result
                assert not self.progress.is_set()
            elif case == "ppt-complete":
                assert (
                    "[STATE: completed]" in result and "已保存 2 页中文稿" in result
                ), result
            else:
                assert (
                    prompt == SKIP and "[WAIT_INTERRUPTED: steer]" in result
                ), result
            return text(EARLY[case])
        if prompt == QUESTION:
            assert last.id == "ask" and "Message received." in result, result
            assert any(b.type == "hint" and PROGRESS in b.text for b in blocks)
            return text(PROGRESS)
        assert prompt == REVISION, prompt
        if last.id == "ask":
            return self.steer("change", REVISION)
        if last.id == "initial":
            return call(
                "cancel_agent_task",
                "cancel",
                task_id=self.original,
                cascade="terminate",
            )
        if last.id == "cancel":
            assert "[CANCELLED: yes]" in result, result
            return call(
                "submit_to_agent",
                "replace",
                to_agent="slides",
                text="BABA 业务介绍。" + REVISION,
            )
        if last.id == "replace":
            self.batch["slides"] = result.split("[TASK_ID: ")[1].split("]")[0]
        if last.id in ("change", "replace"):
            return self.wait("final")
        assert last.id == "final", last
        assert "已保存 10 页英文稿" in result and "123.45" in result, result
        return text(FINAL)

    def wait(self, key):
        ids = list(self.batch.values())
        if self.roles.reports:
            return call("wait_agent", key, task_ids=ids)
        return call(
            "wait_agent_tasks",
            key,
            task_ids=json.dumps(ids),
            **({"timeout": 3} if key == "initial" else {}),
        )

    def steer(self, key, message):
        return call(
            "send_message",
            key,
            target="task-000000000000"
            if self.roles.scenario == "ppt-reject"
            else self.original,
            message=message,
            mode="steer",
            **({"wait": True} if key == "ask" else {}),
        )
