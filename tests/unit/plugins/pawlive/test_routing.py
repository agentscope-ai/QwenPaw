# -*- coding: utf-8 -*-
import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError


@pytest.fixture
def router(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[4] / "plugins/bundle/pawlive"),
    )
    from pawlive import routing

    return routing


@pytest.mark.asyncio
async def test_app_inference_uses_only_numbered_display_and_package_names(
    router,
):
    catalog = [
        {
            "id": "app:/PrivateFolder/System Settings.app",
            "app": "系统设置",
            "bundle": "com.apple.systempreferences",
        },
        {
            "id": "app:/Some.app/Contents/XPCServices/Helper.xpc",
            "app": "设置",
            "bundle": "example.helper",
        },
    ]

    async def ask(messages):
        payload = json.loads(messages[1].content[0].text)
        assert payload == {
            "requested_app": "设置",
            "installed_apps": [[1, "系统设置", "System Settings"]],
        }
        return "1"

    assert await router.propose_app(ask, "设置", catalog) == catalog[0]

    async def invalid(_messages):
        return "2"

    with pytest.raises(ValueError, match="invalid_app_candidate"):
        await router.propose_app(invalid, "设置", catalog)


def test_prompt_and_parser_agree_on_four_routes(router):
    routes = set()
    for line in router.SYSTEM_PROMPT.splitlines():
        if line.startswith('{"route"'):
            routes.add(router.parse_decision(line).route)
    assert routes == {"listen", "reply", "local", "plan"}
    for invalid in (
        '{"route":"local","action":{"type":"scroll","direction":"down","unit":"page","count":11}}',
        '{"route":"local","action":{"type":"switch_window","app":"Safari","x":3}}',
        '{"route":"local","action":{"type":"switch_window"}}',
        '{"route":"listen","until":"speech"}{}',
    ):
        with pytest.raises(ValidationError):
            router.parse_decision(invalid)


@pytest.mark.asyncio
async def test_decision_router_offers_local_action_without_a_frame(router):
    from agentscope.classifier import ChoiceAnswer
    from types import SimpleNamespace
    from pawlive.scheduler import LatestInput, Scheduler, Speech

    speech = Speech(text="打开日历。")
    inbox = LatestInput()
    states = asyncio.Queue()
    offered = []

    async def classify(context, questions):
        assert context["pending_text"] == speech.text
        assert set(context) == {
            "transcript",
            "pending_text",
            "added_text",
            "last_decision",
            "progress",
        }
        assert set(questions["route"].criteria) == {
            "local",
            "listen",
            "reply",
            "unsupported",
        }
        return SimpleNamespace(
            content={"route": ChoiceAnswer("local", 1, {"local": 1})},
        )

    def offer(_packet, decision, request):
        offered.append((decision.action.app, request))
        return True

    worker = router.FastRouter(
        inbox,
        classify,
        lambda: speech,
        states.put_nowait,
        offer_local=offer,
        decision_model=True,
    )
    task = asyncio.create_task(worker.run())
    try:
        Scheduler("test", 1, inbox).publish(1, 1000, speech)
        assert (await asyncio.wait_for(states.get(), 1))["phase"] == "running"
        assert (await asyncio.wait_for(states.get(), 1))["decision"]["action"][
            "type"
        ] == "launch_app"
        assert offered == [("日历", speech.text)]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_decision_router_passes_compound_goal_to_visual_planner(router):
    from agentscope.classifier import ChoiceAnswer
    from types import SimpleNamespace
    from pawlive.decision_routing import route_with_classifier

    async def classify(_context, questions):
        assert "local" not in questions["route"].criteria
        assert "plan" in questions["route"].criteria
        return SimpleNamespace(
            content={"route": ChoiceAnswer("plan", 1, {"plan": 1})},
        )

    goal = "打开日历，找到12月25日，创建日程"
    decision = await route_with_classifier(
        classify,
        {"pending_text": goal, "progress": {"in_flight": ()}},
        allow_plan=True,
    )
    assert decision == {"route": "plan", "goal": goal, "app": "日历"}


@pytest.mark.asyncio
async def test_router_waits_and_retries_only_when_requested(router):
    from pawlive.scheduler import Frame, LatestInput, Scheduler, Speech

    inbox = LatestInput()
    states = asyncio.Queue()
    results = iter(
        (
            '{"route":"listen","until":"speech"}',
            "bad json",
            '{"route":"reply","text":"收到"}',
        ),
    )
    calls = []
    speech = Speech(text="帮我把")

    async def ask(messages):
        calls.append(messages)
        return next(results)

    worker = router.FastRouter(inbox, ask, lambda: speech, states.put_nowait)
    task = asyncio.create_task(worker.run())
    scheduler = Scheduler("test", 1, inbox)

    async def publish(tick):
        scheduler.accept_frame(Frame(tick, 0, 0, (0, 0, 2, 2), 2, 2, b"test"))
        scheduler.publish(tick, tick * 1000, speech)
        await asyncio.sleep(0)

    try:
        await publish(1)
        assert states.get_nowait()["phase"] == "running"
        assert states.get_nowait()["decision"]["route"] == "listen"
        await publish(2)
        assert len(calls) == 1
        speech = replace(speech, text="帮我把这句话复述一遍")
        await publish(3)
        assert states.get_nowait()["phase"] == "running"
        assert states.get_nowait()["error"] == "router_invalid_output"
        await publish(4)
        assert len(calls) == 2
        worker.retry()
        await publish(5)
        assert states.get_nowait()["phase"] == "running"
        assert states.get_nowait()["decision"]["text"] == "收到"
        await publish(6)
        assert len(calls) == 3
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("allow_plan", [False, True])
async def test_visual_plan_is_disabled_by_default_and_reversible(
    router,
    allow_plan,
):
    from pawlive.scheduler import Frame, LatestInput, Scheduler, Speech

    inbox = LatestInput()
    states = asyncio.Queue()
    offered = []
    speech = Speech(text="切到 Safari 并搜索 2048")
    response = '{"route":"plan","goal":"切到 Safari 搜索 2048"}'

    async def ask(messages):
        prompt = messages[0].content[0].text
        options = {
            json.loads(line)["route"]
            for line in prompt.splitlines()
            if line.startswith('{"route"')
        }
        assert options == (
            {"listen", "reply", "local", "plan"}
            if allow_plan
            else {"listen", "reply", "local"}
        )
        return response

    def offer_plan(packet, decision, request):
        offered.append(decision)
        return True

    kwargs = {"allow_plan": True} if allow_plan else {}
    worker = router.FastRouter(
        inbox,
        ask,
        lambda: speech,
        states.put_nowait,
        offer_plan=offer_plan,
        **kwargs,
    )
    task = asyncio.create_task(worker.run())
    scheduler = Scheduler("test", 1, inbox)
    try:
        scheduler.accept_frame(Frame(1, 0, 0, (0, 0, 2, 2), 2, 2, b"test"))
        scheduler.publish(1, 1000, speech)
        assert (await asyncio.wait_for(states.get(), 1))["phase"] == "running"
        state = await asyncio.wait_for(states.get(), 1)
        if allow_plan:
            assert state["decision"]["route"] == "plan" and len(offered) == 1
        else:
            assert state["error"] == "router_invalid_output" and not offered
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
