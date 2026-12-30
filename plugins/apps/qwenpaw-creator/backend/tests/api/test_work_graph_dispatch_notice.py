# -*- coding: utf-8 -*-
"""Manual dispatch rejection text: no internal node ids may leak.

The workbench renders this rejection verbatim in an alert; it used to
concatenate raw dependency ids (field report: "节点 storyboard:elem:s1
的依赖未就绪：script:timeline:main"). These tests pin the user-facing
translation, including the script-drift guidance that points to the
blueprint panel's 更新剧本 action.
"""

from __future__ import annotations

import pytest

from api.work_graph_routes import _missing_dependency_notice

pytestmark = pytest.mark.unit


def test_script_only_rejection_guides_to_blueprint() -> None:
    assert (
        _missing_dependency_notice(("script:timeline:main",))
        == "剧本待同步：请先在蓝图页更新剧本，再重新生成"
    )


def test_mixed_dependencies_use_human_labels() -> None:
    notice = _missing_dependency_notice(
        ("script:timeline:main", "storyboard:elem:s1", "lineup:main"),
    )
    assert notice == "依赖未就绪：剧本、分镜图、角色阵容"


def test_duplicate_labels_are_deduped_and_capped() -> None:
    missing = tuple(f"storyboard:elem:e{index}" for index in range(8))
    assert _missing_dependency_notice(missing) == "依赖未就绪：分镜图"


def test_unknown_prefix_falls_back_to_raw_id() -> None:
    assert _missing_dependency_notice(("gap:research:r1",)) == (
        "依赖未就绪：gap:research:r1"
    )
