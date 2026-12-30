# -*- coding: utf-8 -*-
"""Tests for the grounded actions: ``then``, ``carry_out`` and matching."""

# Tests reach into module internals, and their fakes accept arguments they
# ignore to match real signatures.
# pylint: disable=protected-access, unused-argument

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agentscope.message import ToolResultState
import computer_use.carry as carry_module
import computer_use.dispatch as dispatch_module
import computer_use.then as then_module
from computer_use.carry import carry_items, run_carry
from computer_use.dispatch import computer_use
from computer_use.then import _code_match, _norm, _rows, run_then, then_steps


def _element(element_id: str, role: str, name: str, **extra: Any) -> dict:
    return {
        "id": element_id,
        "role": role,
        "name": name,
        "enabled": True,
        **extra,
    }


def _view(*elements: dict, **extra: Any) -> dict[str, Any]:
    return {
        "window": {"id": "w1", "title": "Wizard"},
        "accessibility": {"elements": list(elements)},
        **extra,
    }


def _answers(mapping: dict[str, tuple[str, float]]) -> SimpleNamespace:
    """A decision-model response: question key -> (choice, probability)."""
    return SimpleNamespace(
        content={
            key: SimpleNamespace(choice=choice, probabilities={choice: p})
            for key, (choice, p) in mapping.items()
        },
    )


def test_view_signature_ignores_repaints_but_tracks_selected_objects():
    def signature(element_id, name, clock):
        result = _view(
            _element(element_id, "row", name, selected=True),
            _element("status", "text", clock),
            ok=True,
        )
        chunk = dispatch_module._response(result)
        return chunk.metadata["computer_use_view"]["signature"]

    original = signature("r1", "First", "12:00")
    assert signature("r2", "First", "12:01") == original
    assert signature("r1", "Second", "12:00") != original


@pytest.mark.asyncio
async def test_visible_item_label_matches_locally_and_respects_scope(
    monkeypatch,
):
    async def unexpected(*args):
        pytest.fail(
            "no external decision needed for exact or duplicated labels"
        )

    monkeypatch.setattr(then_module, "_ask", unexpected)
    label = "Item_07"
    items = [
        _element("l", "list", "Primary"),
        _element(
            "a",
            "Edit",
            "",
            value=label,
            settable=False,
            resource_backed=True,
            actions=["open"],
            depth=1,
        ),
        _element("g", "tree", "Secondary"),
        _element("b", "tree item", "", value=label, settable=False, depth=1),
    ]
    view = _view(*items, surface_changed=True)
    visible = dispatch_module._with_compact_elements(view)["accessibility"][
        "elements"
    ]
    assert (
        f'a Edit "{label}"' in visible and f'b tree item "{label}"' in visible
    )
    step = {"do": "click", "target": label}
    _, report, _ = await run_then(view, [step], execute_batch=unexpected)
    assert report["stopped"]["reason"] == "no_confident_match"
    candidates = then_module.handoff_candidates(view, step)["candidates"]
    assert [r["element_id"] for r in candidates] == ["a", "b"]
    assert all(label in r["description"] for r in candidates)

    rows = _rows(items)
    assert _code_match(rows, {**step, "target": "Item07"}) is None
    assert _code_match(rows, {**step, "within": "Secondary"}) == "b"
    assert label not in then_module._row_line(rows[1], rows)
    assert label not in then_module._describe(rows, rows[1])

    async def execute(batch, _observed):
        assert batch == [{"do": "click", "element_id": "a"}]
        return _view(steps=[{"element_id": "a", "result": "unverified"}])

    _, report, _ = await run_then(
        view, [{**step, "within": "Primary"}], execute_batch=execute
    )
    assert report["done"][0]["element_id"] == "a"


@pytest.mark.parametrize(
    "attrs",
    [
        {"role": "list item", "settable": True},
        {"role": "list item"},
        {"role": "text", "settable": False},
        {"role": "Edit", "settable": False, "resource_backed": True},
        {"role": "list item", "settable": False, "value": "line 1\nline 2"},
        {"role": "list item", "settable": False, "name": "Actual name"},
    ],
)
def test_field_values_are_distinct_from_labels(attrs):
    element = {
        "id": "a",
        "name": "",
        "value": "field content",
        "actions": ["open"],
        **attrs,
    }
    row = _rows([element])[0]
    assert row["display_label"] == element["name"]
    assert (
        _code_match([row], {"do": "click", "target": element["value"]}) is None
    )
    assert f'={element["value"]}' in dispatch_module._element_line(element)


def test_item_selection_uses_display_label_and_observed_control_type():
    item = {
        "id": "first",
        "control_type_name": "DataItem",
        "value": "Report",
        "settable": False,
    }
    button = {"id": "open", "control_type_name": "Button", "name": "Report"}
    selected = {**item, "id": "new-id", "selected": True}
    assert then_module._became_selected(
        [item, button], [selected, button], "first"
    )
    assert not then_module._became_selected(
        [item, button], [item, {**button, "selected": True}], "first"
    )


@pytest.mark.asyncio
async def test_selection_can_continue_with_scoped_target_without_jev(
    monkeypatch,
):
    async def unexpected(*args):
        pytest.fail("an exact target in a named section needs no Jev request")

    monkeypatch.setattr(then_module, "_ask", unexpected)
    before = [
        _element("a", "row", "Item", selected=False),
        _element("billing", "group", "Billing"),
        _element("b", "button", "Details", depth=1),
        _element("shipping", "group", "Shipping"),
        _element("s", "button", "Details", depth=1),
    ]
    after = [{**before[0], "id": "new-a", "selected": True}, *before[1:]]

    async def execute(batch, _observed):
        assert batch == [{"do": "click", "element_id": "s"}]
        return _view(steps=[{"element_id": "s", "result": "unverified"}])

    _, report, _ = await run_then(
        _view(*after),
        then_steps(
            [{"do": "click", "target": "Details", "within": "Shipping"}]
        ),
        before=before,
        clicked_id="a",
        execute_batch=execute,
    )
    assert report["done"][0]["element_id"] == "s"
    assert "stopped" not in report
    assert (
        then_module.handoff_candidates(
            _view(*after), {"do": "click", "target": "Details"}
        )["candidate_count"]
        == 2
    )
    assert not then_module._became_selected(before, after, "unrelated")
    assert not then_module._became_selected(after, after, "new-a")


@pytest.mark.asyncio
async def test_missing_scope_cannot_select_a_control_from_another_section(
    monkeypatch,
):
    async def unexpected(*args):
        pytest.fail("there is no eligible candidate")

    monkeypatch.setattr(then_module, "_ask", unexpected)
    view = _view(_element("b", "button", "Save"), window_changed=True)
    _, report, _ = await run_then(
        view,
        [{"do": "click", "target": "Save", "within": "Missing"}],
        execute_batch=unexpected,
    )
    assert report["done"] == []
    assert report["stopped"]["reason"] == "no_confident_match"


@pytest.mark.asyncio
async def test_carry_completes_exact_fields_without_asking_for_navigation(
    monkeypatch,
):
    async def unexpected(*args):
        pytest.fail("no navigation decision was needed")

    monkeypatch.setattr(carry_module, "_ask", unexpected)
    view = _view(
        _element("t", "text", "Amount", settable=True),
        _element("n", "button", "Next"),
    )

    async def execute(batch, _observed):
        assert batch == [{"do": "fill", "text": "20", "element_id": "t"}]
        return _view(steps=[{"element_id": "t", "result": "verified"}])

    _, report = await run_carry(
        view,
        carry_items([{"do": "fill", "what": "Amount", "text": "20"}]),
        execute_batch=execute,
    )
    assert report["done"][0]["result"] == "verified"


@pytest.mark.asyncio
async def test_partial_batch_resolves_remaining_controls_on_the_fresh_view():
    def page(first, second, **extra):
        return _view(
            _element(first, "check box", "First"),
            _element(second, "check box", "Second"),
            **extra,
        )

    batches = []

    async def execute(batch, _observed):
        ids = [step["element_id"] for step in batch]
        batches.append(ids)
        # Both controls still look the same, but their IDs have swapped.
        return page(
            "b",
            "a",
            steps=[{"element_id": ids[0], "result": "verified"}],
        )

    _, report = await run_carry(
        page("a", "b"),
        carry_items(
            [{"do": "check", "what": name} for name in ("First", "Second")]
        ),
        execute_batch=execute,
    )
    assert batches == [["a", "b"], ["a"]]
    assert [step["what"] for step in report["done"]] == ["First", "Second"]


# ----------------------------------------------------------------- inputs


def test_then_steps_validates_each_step() -> None:
    assert then_steps('[{"do": "click", "target": "Save"}]') == [
        {"do": "click", "target": "Save"},
    ]
    assert then_steps([{"action": "fill", "target": "Name", "text": ""}]) == [
        {"do": "fill", "target": "Name", "text": ""},
    ]
    for bad in (
        [],
        [{"do": "drag", "target": "x"}],
        [{"do": "click"}],
        [{"do": "click", "target": "x", "element_id": "a"}],
        [{"do": "choose", "target": "Size"}],
    ):
        with pytest.raises(ValueError):
            then_steps(bad)


def test_carry_items_validates_each_item() -> None:
    items = carry_items(
        [
            {"do": "fill", "what": "name", "text": "A"},
            {"do": "click", "what": "keep format", "if_shown": True},
        ],
    )

    assert items[0] == {"do": "fill", "what": "name", "n": 0, "text": "A"}
    assert items[1]["if_shown"] is True
    for bad in (
        [],
        [{"do": "fill", "what": "name"}],
        [{"do": "choose", "what": "size"}],
        [{"do": "check", "what": "logo", "if_shown": True}],
        [{"do": "press_key", "what": "Enter"}],
        [{"do": "click"}],
    ):
        with pytest.raises(ValueError):
            carry_items(bad)


# --------------------------------------------------------------- matching


@pytest.mark.parametrize(
    ("label", "plain"),
    [
        ("文件(F)", "文件"),
        ("_File", "file"),
        ("&Save && Close", "save & close"),
        ("Next >", "next"),
        ("Save As...", "save as"),
        ("Name:", "name"),
    ],
)
def test_labels_are_compared_as_people_read_them(
    label: str,
    plain: str,
) -> None:
    assert _norm(label) == plain


def test_an_unnamed_field_matches_the_label_beside_it() -> None:
    rows = _rows(
        [
            _element("l1", "label", "Name:", bounds=[10, 10, 60, 30]),
            _element(
                "t1",
                "text",
                "",
                settable=True,
                bounds=[70, 10, 300, 30],
            ),
            _element("l2", "label", "City:", bounds=[10, 40, 60, 60]),
            _element(
                "t2",
                "text",
                "",
                settable=True,
                bounds=[70, 40, 300, 60],
            ),
            _element("b1", "push button", "OK"),
            _element("b2", "push button", "OK"),
        ],
    )

    assert _code_match(rows, {"do": "fill", "target": "City"}) == "t2"
    # Two controls with the same name cannot be told apart by name.
    assert _code_match(rows, {"do": "click", "target": "OK"}) is None


# ------------------------------------------------------------------- then


@pytest.mark.asyncio
async def test_then_runs_the_steps_it_matches_on_the_new_dialog() -> None:
    dialog = _view(
        _element("l1", "label", "File name:", bounds=[10, 10, 80, 30]),
        _element("t1", "text", "", settable=True, bounds=[90, 10, 300, 30]),
        _element("b1", "push button", "Save"),
        window_changed=True,
    )
    batches: list[list[dict]] = []

    async def execute_batch(batch, observed):
        batches.append(batch)
        return _view(
            _element("x", "push button", "New"),
            steps=[{"element_id": s["element_id"]} for s in batch],
            window_changed=True,
        )

    _, report, moved = await run_then(
        dialog,
        [
            {"do": "fill", "target": "File name", "text": "a.txt"},
            {"do": "click", "target": "Save"},
        ],
        execute_batch=execute_batch,
    )

    assert batches == [
        [
            {"do": "fill", "element_id": "t1", "text": "a.txt"},
            {"do": "click", "element_id": "b1"},
        ],
    ]
    assert len(report["done"]) == 2 and "not_done" not in report
    assert moved is True


@pytest.mark.asyncio
async def test_then_falls_back_to_names_without_a_decision_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _unconfigured(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("Configure a decision model")

    monkeypatch.setattr(
        "qwenpaw.providers.typesafe_provider.resolve_decision_model",
        _unconfigured,
    )
    batches: list[list[dict]] = []

    async def execute_batch(batch, observed):
        batches.append(batch)
        return observed

    _, report, _moved = await run_then(
        _view(_element("b1", "push button", "Apply"), window_changed=True),
        [{"do": "click", "target": "OK"}],
        execute_batch=execute_batch,
    )

    assert batches == []
    assert report["stopped"]["reason"] == "no_confident_match"


@pytest.mark.asyncio
async def test_then_stops_when_the_action_opened_nothing() -> None:
    view = _view(_element("b1", "push button", "OK"))

    async def execute_batch(batch, observed):
        raise AssertionError("nothing should run")

    _, report, _moved = await run_then(
        view,
        [{"do": "click", "target": "OK"}],
        execute_batch=execute_batch,
        before=view["accessibility"]["elements"],
    )

    assert report["stopped"] == {"reason": "nothing_opened"}


# --------------------------------------------------------------- carry_out


class _Wizard:
    """Three pages; Next moves on, and the decision model is scripted."""

    PAGES = {
        1: [
            _element("a1", "check box", "Footer", checked=True),
            _element("a2", "check box", "Logo", checked=True),
            _element("nx", "push button", "Next"),
            _element("fin", "push button", "Finish"),
        ],
        2: [
            _element("b1", "text", "Name", settable=True),
            _element("nx", "push button", "Next"),
            _element("fin", "push button", "Finish"),
        ],
        3: [
            _element("c1", "check box", "Include page number", checked=True),
            _element("fin", "push button", "Finish"),
        ],
    }

    def __init__(self, item_answers):
        self.page = 1
        self.item_answers = item_answers  # page -> {item n: (choice, p)}
        self.batches: list[tuple[int, list[dict]]] = []

    def view(self, **extra: Any) -> dict[str, Any]:
        return _view(*self.PAGES[self.page], **extra)

    async def ask(self, state, questions):
        mapping = {}
        for key in questions:
            if key == "way":
                mapping[key] = (
                    ("nx", 0.97) if self.page < 3 else ("none", 0.95)
                )
            else:
                mapping[key] = self.item_answers[self.page].get(
                    int(key[1:]),
                    ("not_here", 0.99),
                )
        return _answers(mapping), 5, None

    async def execute_batch(self, batch, observed):
        self.batches.append((self.page, batch))
        if any(step.get("element_id") == "nx" for step in batch):
            self.page += 1
        steps = [{"element_id": s.get("element_id")} for s in batch]
        return self.view(steps=steps)


_ITEMS = [
    {"do": "uncheck", "what": "company logo"},
    {"do": "uncheck", "what": "page number in the footer"},
    {"do": "fill", "what": "name", "text": "Ada"},
    {"do": "click", "what": "Finish"},
]


@pytest.mark.asyncio
async def test_carry_out_passes_over_an_unsure_item_and_finds_it_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wizard = _Wizard(
        {
            # On page 1 the footer item is unsure (0.63), so it waits.
            1: {0: ("a2", 0.95), 1: ("not_here", 0.63)},
            2: {1: ("not_here", 0.9)},
            3: {1: ("c1", 0.93)},
        },
    )
    monkeypatch.setattr(carry_module, "_ask", wizard.ask)

    _, report = await run_carry(
        wizard.view(),
        carry_items(_ITEMS),
        execute_batch=wizard.execute_batch,
    )

    assert wizard.batches == [
        (1, [{"do": "uncheck", "element_id": "a2"}]),
        (1, [{"do": "click", "element_id": "nx"}]),
        (2, [{"do": "fill", "element_id": "b1", "text": "Ada"}]),
        (2, [{"do": "click", "element_id": "nx"}]),
        (
            3,
            [
                {"do": "uncheck", "element_id": "c1"},
                {"do": "click", "element_id": "fin"},
            ],
        ),
    ]
    assert len(report["done"]) == 4
    assert "not_done" not in report and "stopped" not in report
    assert report["pages"] == 3


@pytest.mark.asyncio
async def test_carry_out_hands_back_what_it_never_placed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wizard = _Wizard(
        {
            1: {0: ("a2", 0.95), 1: ("not_here", 0.63)},
            2: {1: ("not_here", 0.9)},
            3: {1: ("not_here", 0.9)},
        },
    )
    monkeypatch.setattr(carry_module, "_ask", wizard.ask)

    _, report = await run_carry(
        wizard.view(),
        carry_items(_ITEMS),
        execute_batch=wizard.execute_batch,
    )

    # Finish waits for every item before it, so it is never pressed.
    assert all(
        step.get("element_id") != "fin"
        for _page, batch in wizard.batches
        for step in batch
    )
    assert report["stopped"]["reason"] == "no_way_forward"
    assert report["not_done"] == [
        {"do": "uncheck", "what": "page number in the footer"},
        {"do": "click", "what": "Finish"},
    ]
    assert report["passed_over"] == [
        {"do": "uncheck", "what": "page number in the footer", "page": 1},
    ]


@pytest.mark.asyncio
async def test_carry_out_stops_at_a_disabled_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def ask(state, questions):
        return _answers({"i0": ("t1", 0.9), "way": ("none", 0.9)}), 5, None

    monkeypatch.setattr(carry_module, "_ask", ask)

    async def execute_batch(batch, observed):
        raise AssertionError("nothing should run")

    _, report = await run_carry(
        _view(_element("t1", "text", "Street", settable=True, enabled=False)),
        carry_items([{"do": "fill", "what": "sender street", "text": "x"}]),
        execute_batch=execute_batch,
    )

    assert report["stopped"]["reason"] == "control_disabled"
    assert report["stopped"]["element_id"] == "t1"


@pytest.mark.asyncio
async def test_carry_out_uses_names_alone_without_a_decision_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unavailable(state, questions):
        return None, 0, "TypeSafeEvaluationError: Configure a decision model"

    monkeypatch.setattr(carry_module, "_ask", unavailable)
    wizard = _Wizard({})

    _, report = await run_carry(
        wizard.view(),
        carry_items(
            [
                {"do": "uncheck", "what": "Logo"},
                {"do": "uncheck", "what": "company slogan"},
            ],
        ),
        execute_batch=wizard.execute_batch,
    )

    assert wizard.batches == [(1, [{"do": "uncheck", "element_id": "a2"}])]
    assert report["not_done"] == [{"do": "uncheck", "what": "company slogan"}]
    assert report["stopped"]["reason"] == "no_confident_match"


# --------------------------------------------------------------- dispatch


class _Enabled:
    @staticmethod
    def is_enabled() -> bool:
        return True


@pytest.fixture(name="desktop")
def _desktop(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    """A fake helper with one check box; returns the calls it received."""
    calls: list[tuple[str, dict]] = []
    page = [_element("a2", "check box", "Logo", checked=True)]

    class _Client:
        @staticmethod
        async def execute(method, params, **_kwargs):
            calls.append((method, params))
            if method == "run_steps":
                return _view(
                    *page,
                    steps=[
                        {"element_id": s["element_id"], "result": "verified"}
                        for s in params["steps"]
                    ],
                )
            return _view(*page, screenshots=[])

    monkeypatch.setattr(dispatch_module, "_check_rate_limit", lambda *_: None)
    monkeypatch.setattr(
        dispatch_module,
        "get_computer_use_feature_state",
        lambda: _Enabled(),
    )
    monkeypatch.setattr(
        dispatch_module,
        "get_computer_use_client",
        lambda: _Client(),
    )
    return calls


@pytest.mark.asyncio
async def test_carry_out_needs_the_flow_window(desktop) -> None:
    response = await computer_use(
        action="carry_out",
        items=[{"do": "check", "what": "logo"}],
    )

    assert response.state == ToolResultState.ERROR
    assert "window_id" in response.content[-1].text
    assert desktop == []


@pytest.mark.asyncio
async def test_then_is_refused_on_an_action_that_opens_nothing(
    desktop,
) -> None:
    response = await computer_use(
        action="observe_window",
        window_id="w1",
        then=[{"do": "click", "target": "OK"}],
    )

    assert response.state == ToolResultState.ERROR
    assert "then works with" in response.content[-1].text
    assert desktop == []


@pytest.mark.asyncio
async def test_carry_out_reports_what_it_did(desktop) -> None:
    response = await computer_use(
        action="carry_out",
        window_id="w1",
        items=[{"do": "uncheck", "what": "Logo"}],
    )

    text = response.content[-1].text
    assert response.state != ToolResultState.ERROR
    assert '"action":"carry_out"' in text
    assert '"what":"Logo"' in text and '"not_done"' not in text
    assert (
        "run_steps",
        {"steps": [{"do": "uncheck", "element_id": "a2"}]},
    ) in (desktop)


@pytest.mark.asyncio
async def test_then_continues_on_the_dialog_a_click_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class _Client:
        @staticmethod
        async def execute(method, params, **_kwargs):
            calls.append(method)
            if method == "run_steps":
                return _view(
                    _element("n1", "push button", "New"),
                    steps=[
                        {"element_id": s["element_id"], "result": "verified"}
                        for s in params["steps"]
                    ],
                    window_changed=True,
                    screenshots=[],
                )
            return _view(
                _element("b1", "push button", "Save"),
                window_changed=method == "click",
                screenshots=[],
            )

    monkeypatch.setattr(dispatch_module, "_check_rate_limit", lambda *_: None)
    monkeypatch.setattr(
        dispatch_module,
        "get_computer_use_feature_state",
        lambda: _Enabled(),
    )
    monkeypatch.setattr(
        dispatch_module,
        "get_computer_use_client",
        lambda: _Client(),
    )

    response = await computer_use(
        action="click",
        element_id="m1",
        then=[{"do": "click", "target": "Save"}],
    )

    text = response.content[-1].text
    assert response.state != ToolResultState.ERROR
    assert calls[:2] == ["click", "run_steps"]
    assert '"then":{"done":[' in text and '"not_done"' not in text
