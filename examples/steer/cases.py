# -*- coding: utf-8 -*-
"""Exercise the real Console, session inbox, task store and event loop."""

import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from agentscope.formatter import OpenAIChatFormatter
from tokenizers import Tokenizer

from host import SDK_VERSION, V3, demo_host
from ppt import (
    ASSIGNMENTS,
    DECK,
    EARLY,
    FINAL,
    PROGRESS,
    QUESTION,
    REVISION,
    SKIP,
    STATUS,
)
from roles import (
    CHECKS,
    DOCS_FIRST,
    FINDING,
    FOLLOW_UP,
    NEW,
    RECAP,
    REQUESTS,
    RULES,
    STEER,
    Roles,
)

from qwenpaw.app import console_push_store, inbox_store, task_store
from qwenpaw.plugins._messages import to_host
from qwenpaw.runtime.session_input import (
    ExternalNotice,
    InputSource,
    SessionInput,
)


class Case:
    def __init__(self, name, host, main, feed, client, roles):
        self.name = name
        self.host = host
        self.main = main
        self.feed = feed
        self.client = client
        self.roles = roles
        self.roles.scenario = name
        self.control = {}
        self.log = roles.trace

    async def ask(self, prompt):
        self.log("user", prompt)
        response = await self.client.post(
            "/console/chat",
            json={
                "session_id": self.name,
                "user_id": "alice",
                "input": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": prompt}],
                    },
                ],
            },
        )
        response.raise_for_status()
        assert await self.main.sessions.wait_all_done(5)

    async def open(self):
        if self.name.startswith("ppt"):
            with self.roles.ppt.observe_waits():
                async with asyncio.TaskGroup() as group:
                    group.create_task(self.ask(REQUESTS["ppt"]))
                    await self.roles.ppt.waiting.wait()
                    await self.roles.ppt.drafted.wait()
                    await self.control_wait("steer", QUESTION)
                    if self.name in ("ppt-steer", "ppt-stop"):
                        await self.roles.ppt.progress.wait()
                        first = self.control
                        await self.control_wait(self.name.split("-")[1], SKIP)
                        self.control["question"] = first
            answer = EARLY.get(self.name, PROGRESS if V3 else STATUS)
            if answer:
                self.check_answer(answer)
        elif V3 and self.name.startswith("release"):
            await self.open_release()
        else:
            await self.ask(REQUESTS[self.name])
        assert not await self.host.approval_requests(self.name)
        chats = await self.main.chat_manager.list_chats(
            user_id="alice",
            channel="console",
        )
        [self.chat] = [c for c in chats if c.session_id == self.name]
        assert self.chat and not self.main.sessions.active_run(self.chat.id)
        self.path = f"/console/chat/{self.chat.id}/subscriptions"
        if V3:
            rules = await self.rules()
            assert len(rules) == len(RULES.get(self.name, []))
            for spec in RULES.get(self.name, []):
                expected = spec.copy()
                expected.update(expected.pop("lifetime", {}))
                assert any(
                    all(r[k] == v for k, v in expected.items()) for r in rules
                )
            if rules:
                self.log("store", f"已回读 {len(rules)} 条规则，原聊天空闲")

    async def open_release(self):
        """Observe the real wait without replacing its result or clock."""
        from qwenpaw.app import task_runtime

        wait = task_runtime.wait_for_tasks
        qa_done = asyncio.Event()

        async def observe(task_ids, **kwargs):
            assert kwargs["mode"] == "all"
            if self.roles.waiting.is_set():
                assert task_ids == [self.roles.batch["docs"]]
                assert kwargs["timeout"] is None
                self.roles.finish.set()
            else:
                assert set(task_ids) == set(self.roles.batch.values())
                assert kwargs["timeout"] == (
                    1 if self.name == "release-timeout" else None
                )
                self.log("wait", "主助手开始等待两项检查")
                self.roles.waiting.set()
                if self.name == "release-timeout":
                    # Exercise a partial snapshot even on a saturated machine.
                    await qa_done.wait()
            return await wait(task_ids, **kwargs)

        with patch.object(task_runtime, "wait_for_tasks", observe):
            async with asyncio.TaskGroup() as group:
                group.create_task(self.ask(REQUESTS["release"]))
                await self.roles.waiting.wait()
                for started in self.roles.started.values():
                    await started.wait()
                if self.name == "release-stop":
                    await self.control_wait("stop")
                    return
                qa = task_runtime.get(self.roles.batch["qa"])
                if qa:
                    await asyncio.shield(qa.asyncio_task)
                tasks = await self.tasks()
                assert tasks["qa"]["state"] == "completed"
                assert tasks["docs"]["state"] == "running"
                assert self.roles.main_calls == 2
                qa_done.set()
                self.log("wait", "两条进度均未打断等待，QA 已完成，Docs 仍在运行")
                if self.name == "release-steer":
                    await self.control_wait("steer")
                elif self.name == "release":
                    self.roles.finish.set()

    async def control_wait(self, action, prompt=STEER):
        chats = await self.main.chat_manager.list_chats(
            user_id="alice",
            channel="console",
        )
        [chat] = [c for c in chats if c.session_id == self.name]
        run = self.main.sessions.active_run(chat.id)
        target = {"chat_id": chat.id, "expected_run_id": run.run_id}
        if action == "stop":
            self.log("user", "停止当前回合")
            response = await self.client.post(
                "/console/chat/stop",
                params=target,
            )
        else:
            self.log("user", prompt)
            response = await self.client.post(
                "/console/chat/input",
                json={
                    **target,
                    "intent": "steer",
                    "input": [
                        {
                            "role": "user",
                            "content": [{"type": "text", "text": prompt}],
                        },
                    ],
                },
            )
        response.raise_for_status()
        self.control = response.json()
        if action == "stop":
            assert self.control["stopped"]
        else:
            assert self.control["disposition"] == "steer_accepted"
            assert self.control["run_id"] == run.run_id

    async def rules(self):
        response = await self.client.get(self.path)
        response.raise_for_status()
        return response.json()["subscriptions"]

    async def close(self):
        if self.name in EARLY:
            # The snapshot has already been recorded. Retire unfinished work.
            for name, task_id in self.roles.ppt.batch.items():
                if self.control["tasks"][name] != "running":
                    continue
                response = await self.client.post(
                    f"/console/chat/task/{task_id}/cancel",
                    params={
                        "caller_session_id": self.name,
                        "cascade": "terminate",
                    },
                )
                response.raise_for_status()
        if V3 and self.name in RULES:
            for rule in await self.rules():
                response = await self.client.delete(
                    self.path + "/" + rule["id"],
                )
                response.raise_for_status()
            assert not await self.rules() and not self.feed.streams
            self.log("cleanup", "已退订，活动监听为零")
        assert not await console_push_store.take(self.name)

    async def legacy(self, topic, samples):
        # The v2 host adapter has to supply an explicit destination and grant.
        calls = self.roles.main_calls
        receipts = {}
        for key, data in samples:
            notice = SessionInput(
                session_id=self.chat.id,
                source=InputSource(
                    channel="demo",
                    actor="feed",
                    sender="sensor",
                    conversation=topic,
                    event_ids=(key,),
                ),
                payload=ExternalNotice(topic=topic, data=data),
            )
            receipt = await self.main.deliver(
                notice,
                context_grant=lambda c: c.id == self.chat.id,
            )
            assert receipt.status == "pending"
            if key in receipts:
                assert receipts[key] is receipt
            receipts[key] = receipt
            self.log(
                "inject",
                f"{key} {data.get('health') or data['headline']} "
                f"· {receipt.status}",
            )
        assert self.roles.main_calls == calls
        assert not self.main.sessions.active_run(self.chat.id)
        assert not await console_push_store.take(self.name)
        self.log("inbox", f"{len(receipts)} 条资料待处理，主会话未启动，推送 0 条")
        await self.ask(FOLLOW_UP)
        assert all(
            r.status == "applied" for r in receipts.values()
        ) and topic in str(self.roles.hints)
        self.log("inbox", "下一次推理已读到资料，回执 applied")
        self.check_answer(
            "支付服务最近一次健康检查变红。"
            if topic == "deploy.health"
            else "BABA 有新的物流订单，金额未披露。",
        )

    async def tasks(self):
        records, _ = await task_store.list_tasks()
        return {
            r["target_agent_id"]: r
            for r in records
            if r["caller_session_id"] == self.name
        }

    def history(self):
        return self.main.transcript_store.get_page(
            session_id=self.name,
            user_id="alice",
            channel="console",
        ).messages

    def check_answer(self, expected):
        message = self.history()[-1]
        assert (
            message.role == "assistant" and expected in message.content[0].text
        ), message
        self.log("history", message.content[0].text)

    async def reply(self, expected):
        if V3:
            while True:
                events = await inbox_store.list_events(agent_id="main")
                matches = [e for e in events if e["source_id"] == self.chat.id]
                if matches:
                    break
                await asyncio.sleep(0.02)
            [alert] = matches
            assert expected in alert["body"]
            self.log("inbox", alert["body"])
        else:
            while not (pushes := await console_push_store.take(self.name)):
                await asyncio.sleep(0.02)
            self.log("push", " / ".join(p["text"] for p in pushes))
        assert await self.main.sessions.wait_all_done(5)
        self.check_answer(expected)

    async def incident(self):
        samples = [
            (key, {"service": "payments", "health": health})
            for key, health in (("d1", "green"), ("d2", "red"), ("d2", "red"))
        ]
        if not V3:
            await self.legacy("deploy.health", samples)
            return
        for idx, (key, data) in enumerate(samples):
            health = data["health"]
            result = await self.feed.publish(
                "deploy.health",
                data,
                key,
                "main",
            )
            self.log(
                "event",
                f"{key} {health} · matched={result['matched']} "
                f"duplicate={result['duplicate']}",
            )
            assert result["matched"] == int(health == "red")
            assert result["duplicate"] == (idx == 2)
        await self.reply("payments 健康检查变红。建议暂停放量，核对最近部署。")

    async def market(self):
        delivery = "更新了交付计划"
        if not V3:
            await self.legacy(
                "market.news",
                [
                    ("TSLA", {"symbol": "TSLA", "headline": delivery}),
                    ("BABA", {"symbol": "BABA", "headline": NEW}),
                ],
            )
            return

        async def publish(symbol, text):
            while ("main", symbol) not in self.feed.streams:
                await asyncio.sleep(0.01)
            receipt = asyncio.get_running_loop().create_future()
            await self.feed.streams["main", symbol].put(
                (symbol, text, receipt),
            )
            assert (await receipt)["matched"] == 1
            self.log("feed", f"{symbol} · {text}")

        before = self.roles.main_calls
        await publish("TSLA", delivery)
        assert self.roles.main_calls == before
        stream = self.feed.streams["main", "TSLA"]
        [tsla] = [
            rule
            for rule in await self.rules()
            if rule["parameters"]["symbol"] == "TSLA"
        ]
        await publish("BABA", NEW)
        await self.reply(FINDING)
        [remaining] = await self.rules()
        assert remaining["id"] == tsla["id"]
        assert remaining["mode"] == "follow_up"
        assert self.feed.streams["main", "TSLA"] is stream
        assert ("main", "BABA") not in self.feed.streams
        self.log("store", "BABA 已停止，TSLA 改为主动提醒并沿用原监听")
        await self.ask(RECAP)
        self.check_answer(FINDING)

    async def background(self):
        task = (await self.tasks())["audit"]
        assert task["state"] == "running"
        self.log("tasks", "audit 仍在 running，主会话已结束本轮")
        self.roles.read_logs.set()
        answer = "构建日志有两种错误，E404 和 E503。"
        await self.reply(answer)

    async def verify_steer(self):
        receipts = await self.client.post(
            f"/console/chat/queue/{self.chat.id}/receipts",
            json=[self.control["input_id"]],
        )
        receipts.raise_for_status()
        [receipt] = receipts.json()
        assert receipt["status"] == "applied"
        assert receipt["run_id"] == self.control["run_id"]
        self.control["settled"] = receipt
        self.log("steer", "用户更正已在原回合应用")

    async def ppt(self):
        if self.name != "ppt-stop":
            await self.verify_steer()
        if self.name in EARLY:
            from qwenpaw.app import task_runtime

            tasks = await self.tasks()
            assert tasks.keys() == ASSIGNMENTS.keys()
            for name, task in tasks.items():
                if name == "slides" and self.name == "ppt-complete":
                    assert (
                        task["state"] == "completed" and task["collected_at"]
                    )
                else:
                    running = task_runtime.get(task["task_id"])
                    assert (
                        task["state"] == "running" and not task["collected_at"]
                    )
                    assert running and not running.asyncio_task.done()
            self.control["tasks"] = {k: v["state"] for k, v in tasks.items()}
            self.log("tasks", str(self.control["tasks"]))
            return
        script = self.roles.ppt
        with script.observe_waits():
            async with asyncio.TaskGroup() as group:
                group.create_task(self.ask(REVISION))
                await script.finish_after_quote()
        self.check_answer(FINAL)
        saved = self.host.context("demo-office").storage.read_bytes(
            "slides.md",
        )
        assert saved.decode().split("\n\n---\n\n") == DECK
        self.control["deck"] = saved.decode()
        tasks = [await task_store.get_task(i) for i in script.batch.values()]
        assert all(t["state"] == "completed" for t in tasks)
        self.control["tasks"] = script.batch
        self.control["original"] = script.original
        if V3:
            assert script.original == script.batch["slides"]
            assert all(
                t["collected_at"] and not t["follow_up_started_at"]
                for t in tasks
            )
            self.log("tasks", "原任务已改稿，两份结果均已领取")
        else:
            assert (await task_store.get_task(script.original))[
                "state"
            ] == "cancelled"
            self.log("tasks", "旧稿任务已取消，新任务已完成")

    async def release(self):
        answer = "暂缓发布 R42。支付失败 2 项，安装链接应改为 /install。"
        if self.name == "release-stop":
            from qwenpaw.app import task_runtime

            tasks = await self.tasks()
            assert tasks.keys() == CHECKS.keys()
            for item in tasks.values():
                assert item["state"] == "running" and not item["collected_at"]
                running = task_runtime.get(item["task_id"])
                assert running and not running.asyncio_task.done()
            self.control["tasks"] = {k: v["state"] for k, v in tasks.items()}
            self.log("tasks", "主回合已停止，两项独立任务都在运行")
            return
        if self.name == "release-steer":
            await self.verify_steer()
        if V3:
            self.check_answer(
                DOCS_FIRST if self.name == "release-steer" else answer,
            )
            assert not any(
                e["source_id"] == self.chat.id
                for e in await inbox_store.list_events(agent_id="main")
            )
        else:
            for started in self.roles.started.values():
                await started.wait()
            self.roles.finish.set()
            await self.reply(answer)
        tasks = await self.tasks()
        assert tasks.keys() == CHECKS.keys()
        assert all(t["state"] == "completed" for t in tasks.values())
        if V3:
            assert all(
                t["collected_at"] and not t["follow_up_started_at"]
                for t in tasks.values()
            ), tasks
            self.log("tasks", "两份结果均已领取，未启动额外汇报")


async def compare_context(case, tokenizer):
    """Compare transcript text with each scripted model input."""

    def size(data):
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        return len(tokenizer.encode(text, add_special_tokens=False).ids)

    transcript = [
        {"role": m.role, "text": block.text}
        for m in case.history()
        for block in m.content
        if block.type == "text" and block.text
    ]
    # The last model input precedes the final assistant reply.
    if case.name in ("release-stop", "ppt-stop"):
        chat = transcript
    else:
        assert transcript[-1]["role"] == "assistant"
        chat = transcript[:-1]
    steps = []
    formatter = OpenAIChatFormatter()
    for who, request in case.roles.requests:
        messages = [to_host(m) for m in request.messages]
        wire = await formatter.format(messages)
        history = [m for m in wire if m["role"] != "system"]
        steps.append(
            {
                "agent": who,
                "tools": [t["function"]["name"] for t in request.tools],
                "hints": [
                    {"role": m.role, "text": b.text}
                    for m in request.messages
                    for b in m.content
                    if b.type == "hint"
                ],
                "context": [
                    m.model_dump(mode="json", exclude_none=True)
                    for m in messages
                    if m.role != "system"
                ],
                "formatted": history,
                "tokens": {
                    "system": size([m for m in wire if m["role"] == "system"]),
                    "history": size(history),
                    "tools": size(request.tools),
                    "input": size({"messages": wire, "tools": request.tools}),
                },
            },
        )
    if case.name in ("ppt", "ppt-quote-first"):
        assert transcript == [
            {"role": "user", "text": REQUESTS["ppt"]},
            {"role": "user", "text": QUESTION},
            {"role": "assistant", "text": PROGRESS if V3 else STATUS},
            {"role": "user", "text": REVISION},
            {"role": "assistant", "text": FINAL},
        ], transcript
    if V3 and case.name.startswith("release"):
        expected = [REQUESTS["release"]]
        if case.name == "release-steer":
            expected.append(STEER)
        assert chat == [
            {"role": "user", "text": text} for text in expected
        ], chat
        primary = [s for s in steps if s["agent"] == "main"]
        assert (
            len(primary)
            == {
                "release": 3,
                "release-steer": 4,
                "release-timeout": 4,
                "release-stop": 2,
            }[case.name]
        )
    if V3 and case.name in ("release", "release-steer", "release-timeout"):
        history = primary[-1]["formatted"]
        results = [
            m["content"]
            for m in history
            if m.get("role") == "tool" and m.get("name") == "wait_agent"
        ]
        if case.name == "release":
            [both] = results
            assert "支付失败 2 项" in both and "/install" in both
            assert "[WAIT_" not in both
        else:
            first, remaining = results
            assert "支付失败 2 项" in first
            assert "/install" in remaining and "支付失败" not in remaining
            assert "[WAIT_" not in remaining
        signals = [
            block["text"]
            for msg in history
            if msg["role"] == "user"
            for block in msg["content"]
        ]
        progress = [f"[agent from {name}]\n{name} 已开工" for name in CHECKS]
        assert sorted(signals) == sorted(expected + progress), signals
    main = [s["tokens"] for s in steps if s["agent"] == "main"]
    case.log(
        "context",
        f"答复前正文 {size(chat)} · 末步历史 {main[-1]['history']} · 主助手 {len(main)} 步"
        f" · 累计输入约 {sum(s['input'] for s in main)} tokens",
    )
    return {
        "chat": chat,
        "chat_tokens": size(chat),
        "transcript": transcript,
        "control": case.control,
        "steps": steps,
    }


async def run(scenarios):
    events = []
    contexts = {}
    tokenizer = Tokenizer.from_file(
        str(
            Path(__file__).parents[2] / "src/qwenpaw/tokenizer/tokenizer.json",
        ),
    )

    def trace(actor, detail):
        events.append([scenario, actor, detail])
        print(actor, detail, flush=True)

    roles = Roles(trace)
    members = []
    if "background" in scenarios:
        members.append("audit")
    if any(s.startswith("release") for s in scenarios):
        members.extend(CHECKS)
    if any(s.startswith("ppt") for s in scenarios):
        members.extend(ASSIGNMENTS)
    async with demo_host(roles, members) as (host, main, feed, api):
        api.headers["X-Agent-Id"] = "main"
        for scenario in scenarios:
            roles.batch.clear()
            roles.requests.clear()
            async with asyncio.timeout(25):
                case = Case(scenario, host, main, feed, api, roles)
                await case.open()
                await getattr(case, scenario.split("-")[0])()
                contexts[scenario] = await compare_context(case, tokenizer)
                await case.close()
    Path("result.json").write_text(
        json.dumps(
            {"sdk": SDK_VERSION, "events": events, "contexts": contexts},
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    if not __debug__ or os.environ.get("QWENPAW_WORKING_DIR") != str(
        Path.cwd() / "host",
    ):
        raise SystemExit(
            "Use run.py in a Python environment with assertions enabled.",
        )
    asyncio.run(run(sys.argv[1:]))
