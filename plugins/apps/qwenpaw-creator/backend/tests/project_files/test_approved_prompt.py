# -*- coding: utf-8 -*-
"""saved_authorization_prompt mirrors _variant_for() target selection."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from domain.errors import ConflictError
from services.project_files.approved_prompt import saved_authorization_prompt


def _saved(parameters, order=("v0", "v1")):
    items = {v: SimpleNamespace(prompt=f"prompt-{v}") for v in order}
    entity = SimpleNamespace(
        variants=SimpleNamespace(order=list(order), items=items),
    )
    project = SimpleNamespace(
        visual=SimpleNamespace(
            entities=SimpleNamespace(items={"cat": entity}),
        ),
    )
    authorization = SimpleNamespace(
        target_scope=["asset:cat"],
        operation="image_generation",
        scope={"parameters": parameters},
    )
    return saved_authorization_prompt(project, authorization)


def test_prompt_index_selects_the_matching_variant():
    # int() coercion accepted like _variant_for: ints and digit strings.
    for raw in (1, "1"):
        assert _saved({"promptIndex": raw}) == {
            "pointer": "/visual/entities/items/cat/variants/items/v1/prompt",
            "prompt": "prompt-v1",
        }


@pytest.mark.parametrize(
    "parameters",
    [
        {"variantId": "v0", "promptIndex": 1},  # mutually exclusive
        {"promptIndex": 5},
        {"promptIndex": -1},  # out of range
        {"promptIndex": True},  # bool rejected like execution
        {"promptIndex": "x"},  # unparseable
    ],
)
def test_invalid_selectors_fail_closed(parameters):
    with pytest.raises(ConflictError):
        _saved(parameters)


def test_invalid_index_never_falls_back_to_a_single_variant():
    with pytest.raises(ConflictError):
        _saved({"promptIndex": 1}, order=("v0",))
