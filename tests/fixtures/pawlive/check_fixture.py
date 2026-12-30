# -*- coding: utf-8 -*-
"""Optional macOS integration check for the signed, installed PawLive helper."""

import argparse
import asyncio
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path


def native_client(plugin: Path):
    spec = importlib.util.spec_from_file_location(
        "pawlive_native_client",
        plugin / "pawlive/client.py",
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load the PawLive client from {plugin}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Client()


async def check(state: Path, plugin: Path) -> None:
    client = native_client(plugin)
    try:
        await client.start()
        for _ in range(20):
            response = await client.request(
                "resolve",
                app="io.agentscope.qwenpaw.pawlive.fixture",
                title="PawLive A",
            )
            assert not response.get("error"), response.get("error")
            if response["candidates"]:
                break
            await asyncio.sleep(0.1)
        (match,) = response["candidates"]
        current = await client.request("bind", window=match["id"])
        first = current
        h = current["visual"]["height"]

        # The canvas supplies pixels only. All points are relative to the
        # window, including its title bar.
        for action, params in [
            ("move", dict(x=65, y=h - 87, ms=150)),
            ("click", dict(x=65, y=h - 87, modifiers=["shift"])),
            ("drag", dict(x=237, y=h - 87, x2=155, y2=h - 87)),
            ("scroll", dict(x=325, y=h - 77, dx=40, dy=48)),
        ]:
            current = await client.request(
                "act",
                action=action,
                frame=current["visual"]["id"],
                **params,
            )
            assert (
                current["dispatch"] == "sent" and not current["error"]
            ), current["error"]
            assert current["via"] == f"pid_{action}"

        for action, extra in (
            ("type_text", {"text": "PawLive 中文🐾"}),
            ("press_key", {"key": "enter"}),
        ):
            current = await client.request(
                "act",
                action=action,
                frame=current["visual"]["id"],
                **extra,
            )
            assert (
                current["dispatch"] == "sent" and not current["error"]
            ), current["error"]

        observed = json.loads((state / "PawLive A.json").read_text())
        assert observed["window"] == match["id"]
        assert observed["clicks"] == 1 and observed["downs"] == observed["ups"]
        assert (
            observed["shiftClicks"] == 1 and observed["text"] == "PawLive 中文🐾"
        )
        assert (
            observed["submits"] == 1
            and observed["keyDowns"] == observed["keyUps"]
        )
        assert (
            observed["slider"] == 0
            and observed["row"] > 0
            and observed["column"] > 0
        )
        untouched = json.loads((state / "PawLive B.json").read_text())
        assert (
            untouched["downs"] == untouched["clicks"] == untouched["row"] == 0
        )

        assert untouched["keyDowns"] == 0
        a = current
        pending = await client.request(
            "resolve",
            app="io.agentscope.qwenpaw.pawlive.fixture",
            title="PawLive B",
        )
        b = await client.request("bind", window=pending["candidates"][0]["id"])
        assert b["active_target"] != a["active_target"]
        wrong_input = await client.request(
            "act",
            action="press_key",
            frame=b["visual"]["id"],
            key="enter",
        )
        assert wrong_input["error"] == "keyboard_target_unknown", wrong_input[
            "error"
        ]
        current = await client.request("switch", target=a["active_target"])
        assert current["window"]["id"] == match["id"]
        stale = await client.request(
            "act",
            action="click",
            frame=first["visual"]["id"],
            x=65,
            y=h - 87,
        )
        assert stale["error"] == "stale_frame"
        stale = await client.request(
            "act",
            action="type",
            element=b["controls"][0]["id"],
            text="wrong",
        )
        assert stale["error"] == "stale_control"
        current = stale

        for label, action, params, expected in [
            ("正文", "type", {"text": "PawLive B 测试成功"}, "PawLive B 测试成功"),
            ("亮度", "set_value", {"value": "min"}, 10),
            ("样式", "select", {"option": "样式 B"}, "样式 B"),
        ]:
            control = next(
                c
                for c in current["controls"]
                if c["label"] == label and action in c["actions"]
            )
            current = await client.request(
                "act",
                action=action,
                element=control["id"],
                **params,
            )
            assert any(
                item["label"] == label and item["value"] == expected
                for item in current["controls"]
            ), (label, current.get("error"), current.get("surface"))
            assert current["via"].startswith("ax_")
    finally:
        await client.close()


async def check_local(state: Path, plugin: Path) -> None:
    client = native_client(plugin)
    bundle = "io.agentscope.qwenpaw.pawlive.fixture"

    def observed(window):
        return json.loads((state / f"PawLive {window}-local.json").read_text())

    async def select(window, version):
        client.advance_local(version)
        result = await client.request(
            "resolve_local",
            version=version,
            app=bundle,
            title=f"PawLive {window}",
        )
        (candidate,) = result["candidates"]
        result = await client.request(
            "bind_local",
            version=version,
            candidate=candidate["candidate"],
        )
        return result["grant"]

    async def use(window, version, kind, **params):
        return (
            await client.request(
                "use_local",
                version=version,
                grant=window,
                action={"type": kind, **params},
            )
        )["receipt"]

    async def wait_until(check):
        async with asyncio.timeout(3):
            while not check():
                await asyncio.sleep(0.01)

    a_initial, b_initial = observed("A"), observed("B")
    try:
        await client.start()
        await client.request("begin_local")
        a = await select("A", 1)
        assert (await use(a, 1, "check"))["effect"] == "verified"
        for direction, index in (("next", 2), ("previous", 1)):
            result = await use(a, 1, "switch_tab", direction=direction)
            assert result["effect"] == "verified", result
            assert observed("A")["selectedTab"] == index, observed("A")
        assert observed("B") == b_initial
        page = await use(
            a,
            1,
            "scroll",
            direction="down",
            unit="page",
            count=1,
        )
        assert page["dispatch"] == "sent", page
        await wait_until(lambda: observed("A")["row"] > a_initial["row"])
        await asyncio.sleep(0.15)
        a_scrolled = observed("A")

        b = await select("B", 2)
        horizontal = await use(
            b,
            2,
            "scroll",
            direction="right",
            unit="step",
            count=1,
        )
        assert (
            horizontal["dispatch"] == "sent"
            and horizontal["effect"] == "unverified"
        ), horizontal
        await wait_until(lambda: observed("B")["column"] > b_initial["column"])
        baseline = observed("B")["scrollEvents"]
        long_scroll = asyncio.create_task(
            use(b, 2, "scroll", direction="down", unit="page", count=10),
        )
        try:
            await wait_until(lambda: observed("B")["scrollEvents"] > baseline)
        finally:
            client.advance_local(3)
        partial = await long_scroll
        assert (
            partial["dispatch"] == "sent"
            and partial["error"] == "stale_action"
        ), partial
        assert 0 < partial["sent_parts"] < partial["total_parts"], partial
        await wait_until(
            lambda: observed("B")["scrollEvents"]
            >= baseline + partial["sent_parts"],
        )
        after = observed("B")
        await asyncio.sleep(0.2)
        assert after["scrollEvents"] == baseline + partial["sent_parts"], (
            after,
            partial,
        )
        assert observed("B") == after and observed("A") == a_scrolled, (
            observed("B"),
            after,
            observed("A"),
            a_scrolled,
        )
        assert after["becameActive"] == b_initial["becameActive"]
        assert a_scrolled["becameActive"] == a_initial["becameActive"]
        assert (await use(a, 3, "check"))["effect"] == "verified"
        print(
            "Background A → B → A, verified tabs, vertical/horizontal scroll, isolated windows",
        )
        print(
            f"Cancellation stopped scroll after {partial['sent_parts']}/{partial['total_parts']} segments",
        )
    finally:
        await client.close()


async def check_visual(state: Path, plugin: Path) -> None:
    client = native_client(plugin)
    version = 1
    action_id = 0

    def read(name):
        return json.loads((state / f"PawLive {name}.json").read_text())

    async def select(scope):
        params = {"version": version, "scope": scope}
        response = await client.request(
            "resolve_local",
            **params,
            app="io.agentscope.qwenpaw.pawlive.fixture",
            title="PawLive A",
        )
        (candidate,) = response["candidates"]
        return (
            await client.request(
                "bind_local",
                **params,
                candidate=candidate["candidate"],
            )
        )["grant"]

    async def observe(grant):
        for attempt in range(2):
            try:
                return await client.request(
                    "observe_local",
                    version=version,
                    grant=grant,
                )
            except Exception as error:
                if attempt or str(error) != "stale_frame":
                    raise

    async def act(view, kind, **args):
        nonlocal action_id
        action_id += 1
        return (
            await client.request(
                "act_local",
                version=version,
                grant=grant,
                action_id=action_id,
                frame=view["frame"],
                action={"type": kind, **args},
            )
        )["receipt"]

    async def changed(check):
        async with asyncio.timeout(3):
            while not check():
                await asyncio.sleep(0.025)

    await client.start()
    try:
        await client.request("begin_local")
        client.advance_local(version)
        local_grant = await select("local")
        try:
            await observe(local_grant)
        except Exception as error:
            assert str(error) == "visual_approval_required", error
        else:
            raise AssertionError(
                "Visual observation succeeded with a local-only grant",
            )
        grant = await select("visual")

        view = await observe(grant)
        assert view["jpeg"] and view["coordinate_available"]
        controls = {c["label"]: c["ref"] for c in view["controls"]}
        before_a, before_b = read("A-controls"), read("B-controls")
        b_canvas = read("B")
        assert (
            await act(view, "type", ref=controls["正文"], text="PawLive 中文")
        )["effect"] == "verified"
        assert (await act(view, "set_value", ref=controls["亮度"], value=60))[
            "effect"
        ] == "verified"
        await changed(
            lambda: read("A-controls")["text"] == "PawLive 中文"
            and read("A-controls")["slider"] == 60,
        )
        gestures: tuple[
            tuple[str, int, int, dict[str, int], Callable[[], bool]],
            ...,
        ] = (
            ("click", 65, 87, {}, lambda: read("A")["clicks"] == 1),
            ("drag", 238, 87, {"x2": 155}, lambda: read("A")["slider"] < 70),
            (
                "scroll",
                325,
                77,
                {"dx": 0, "dy": 120},
                lambda: read("A")["row"] > 0,
            ),
        )
        for kind, x, y_offset, extra, check in gestures:
            old = view
            view = await observe(grant)
            if kind == "drag":
                extra["y2"] = view["height"] - y_offset
            if kind == "click":
                try:
                    await act(old, kind, x=x, y=old["height"] - y_offset)
                except Exception as error:
                    assert str(error) == "stale_frame", error
                else:
                    raise AssertionError("Outdated window frame was accepted")
            result = await act(
                view,
                kind,
                x=x,
                y=view["height"] - y_offset,
                **extra,
            )
            assert result["dispatch"] == "sent" and not result["error"], result
            await changed(check)
        assert read("A")["downs"] == read("A")["ups"] == 2
        assert read("B") == b_canvas
        assert read("B-controls") == before_b
        assert read("A-controls")["becameActive"] == before_a["becameActive"]
        print(
            "Visual grant, stale frame, background AX input and set, pixel click/drag/scroll, window isolation",
        )
    finally:
        await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument(
        "--plugin",
        type=Path,
        default=Path.home() / ".qwenpaw/plugins/pawlive",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local", action="store_true")
    mode.add_argument("--visual", action="store_true")
    args = parser.parse_args()
    verify = (
        check_visual if args.visual else check_local if args.local else check
    )
    asyncio.run(verify(args.state, args.plugin))
