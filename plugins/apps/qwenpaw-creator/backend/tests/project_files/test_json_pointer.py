# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest

from services.project_files.json_pointer import (
    MISSING,
    JsonChange,
    JsonPointerError,
    apply_changes,
    value_at,
)


@pytest.mark.parametrize("kind", ["update", "create", "delete"])
@pytest.mark.parametrize(
    "pointer",
    [
        "/items/-1/name",
        "/items/+1/name",
        "/items/01/name",
        "/items/ 1 /name",
        "/items/1_0/name",
        "/items/１/name",
    ],
)
def test_non_rfc6901_array_indices_are_rejected_consistently(
    pointer: str,
    kind: str,
) -> None:
    doc = {"items": [{"name": "first"}, {"name": "last"}]}
    assert value_at(doc, pointer) is MISSING
    after = MISSING if kind == "delete" else "mutated"
    with pytest.raises(JsonPointerError):
        apply_changes(doc, [JsonChange(kind, pointer, "last", after)])
    assert doc == {"items": [{"name": "first"}, {"name": "last"}]}
    assert value_at(doc, "/items/0/name") == "first"
    assert value_at(doc, "/items/1/name") == "last"
