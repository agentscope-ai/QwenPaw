# -*- coding: utf-8 -*-
"""A read-only SDK tool over a bundled CI export and site index."""

import json
from pathlib import Path

from qwenpaw.plugins.tools import ToolResult, ToolSpec


class Release:
    def register(self, ctx):
        snapshot = json.loads(
            Path(__file__).with_name("r42.json").read_text(encoding="utf-8"),
        )

        def inspect_release(call, args):
            if call.workspace_id == "qa":
                qa = snapshot["qa"]
                failed = len(qa["failures"])
                return ToolResult.text(
                    f"R42 测试通过 {qa['passed']} 项，支付失败 {failed} 项。",
                )
            if call.workspace_id == "docs":
                site = snapshot["docs"]
                missing = set(site["links"]) - set(site["pages"])
                added = set(site["pages"]) - set(site["links"])
                return ToolResult.text(
                    "R42 文档缺失 "
                    + ", ".join(sorted(missing))
                    + "，新增 "
                    + ", ".join(sorted(added))
                    + "。",
                )
            return ToolResult.text("ERROR: No release check assigned")

        ctx.register_tool(
            ToolSpec(
                "inspect_release",
                "Read this worker's R42 release check",
                {"type": "object", "additionalProperties": False},
                inspect_release,
                enabled=True,
            ),
        )


plugin = Release()
