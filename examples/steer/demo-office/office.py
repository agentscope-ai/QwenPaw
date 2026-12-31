# -*- coding: utf-8 -*-
"""Local Markdown slide deck and a fixed, fictional quote."""

from qwenpaw.plugins.tools import ToolResult, ToolSpec


class Office:
    def register(self, ctx):
        def read_slides(call, args):
            data = ctx.storage.read_bytes("slides.md").decode()
            count = len(data.split("\n\n---\n\n"))
            language = "英文" if data.isascii() else "中文"
            return ToolResult.text(f"已保存 {count} 页{language}稿")

        def write_slides(call, args):
            data = "\n\n---\n\n".join(args["slides"])
            ctx.storage.write_bytes("slides.md", data.encode())
            return read_slides(call, args)

        def read_quote(call, args):
            return ToolResult.text("BABA 模拟报价 123.45 美元")

        for tool, description in (
            (write_slides, "Save the Markdown slides"),
            (read_slides, "Check the saved deck"),
            (read_quote, "Read the sample BABA quote"),
        ):
            schema = {"type": "object", "additionalProperties": False}
            if tool is write_slides:
                schema["properties"] = {
                    "slides": {"type": "array", "items": {"type": "string"}},
                }
                schema["required"] = ["slides"]
            ctx.register_tool(
                ToolSpec(
                    tool.__name__,
                    description,
                    schema,
                    tool,
                    enabled=True,
                ),
            )


plugin = Office()
