# -*- coding: utf-8 -*-
"""RFC 6901 array-index parsing for Project field-CAS pointers."""

from __future__ import annotations

import pytest

from services.project_files.json_pointer import (
    MISSING,
    JsonChange,
    JsonPointerError,
    apply_changes,
    value_at,
)

INVALID_INDEX_TOKENS = (
    "-1",
    "+1",
    "01",
    "00",
    " 1",
    "1 ",
    "1_0",
    "１",
    "١",
    "1.0",
    "-",
    "",
)


def _document(count: int = 12) -> dict:
    return {
        "items": [{"name": f"item-{index}"} for index in range(count)],
    }


def test_valid_canonical_array_indices_still_resolve_and_patch() -> None:
    document = _document()

    assert value_at(document, "/items/0/name") == "item-0"
    assert value_at(document, "/items/11/name") == "item-11"

    updated = apply_changes(
        document,
        [JsonChange("update", "/items/1/name", "item-1", "changed")],
    )
    assert updated["items"][1]["name"] == "changed"
    assert document["items"][1]["name"] == "item-1"

    appended = apply_changes(
        document,
        [JsonChange("create", "/items/12", MISSING, {"name": "item-12"})],
    )
    assert appended["items"][-1] == {"name": "item-12"}
    assert len(appended["items"]) == 13


@pytest.mark.parametrize("token", INVALID_INDEX_TOKENS)
def test_value_at_returns_missing_for_non_rfc6901_array_indices(
    token: str,
) -> None:
    document = _document()

    assert value_at(document, f"/items/{token}/name") is MISSING
    assert value_at(document, f"/items/{token}") is MISSING


@pytest.mark.parametrize("token", INVALID_INDEX_TOKENS)
@pytest.mark.parametrize("kind", ("create", "update", "delete"))
def test_apply_changes_rejects_non_rfc6901_parent_array_indices(
    token: str,
    kind: str,
) -> None:
    document = _document()
    child = "new_name" if kind == "create" else "name"
    change = JsonChange(
        kind,
        f"/items/{token}/{child}",
        {"name": "item-11"},
        "mutated",
    )

    with pytest.raises(JsonPointerError, match="array index"):
        apply_changes(document, [change])
    assert document == _document()


@pytest.mark.parametrize("token", INVALID_INDEX_TOKENS)
@pytest.mark.parametrize("kind", ("create", "update", "delete"))
def test_apply_changes_rejects_non_rfc6901_leaf_array_indices(
    token: str,
    kind: str,
) -> None:
    document = _document()
    change = JsonChange(
        kind,
        f"/items/{token}",
        {"name": "item-11"},
        {"name": "mutated"},
    )

    with pytest.raises(JsonPointerError, match="array index"):
        apply_changes(document, [change])
    assert document == _document()


def test_huge_array_index_is_rejected_without_crashing() -> None:
    document = _document()
    token = "9" * 5000

    assert value_at(document, f"/items/{token}") is MISSING
    with pytest.raises(JsonPointerError, match="array index"):
        apply_changes(
            document,
            [JsonChange("update", f"/items/{token}/name", None, None)],
        )
