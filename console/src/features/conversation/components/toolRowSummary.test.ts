import { createInstance } from "i18next";
import { beforeAll, expect, it } from "vitest";
import zh from "../../../locales/zh.json";
import { toolRowSummary } from "./toolRowSummary";

const i18n = createInstance();
beforeAll(async () => {
  await i18n.init({ lng: "zh", resources: { zh: { translation: zh } } });
});

function summary(
  name: string,
  args: unknown,
  output?: unknown,
  success = true,
) {
  return toolRowSummary(name, args, output, success, i18n.t);
}

it("shows only the relevant arguments, even in truncated tool calls", () => {
  expect(summary("shell", { command: "ls", title: "列目录" }).title).toContain(
    "列目录",
  );
  const command = "head " + "a".repeat(500) + " tail";
  expect(summary("shell", { command }).title).toMatch(/head .+ … .+ tail/);
  expect(
    summary("shell", { command: command + " --password=abc" }).title,
  ).not.toContain("head");
  expect(summary("memory_search", { query: "政策", limit: 3 }).title).toContain(
    "政策 · limit=3",
  );
  expect(
    summary("run_tool_batch", { file_path: "dir/steps.yml" }).title,
  ).toContain("steps.yml");
  expect(summary("grep_search", { pattern: "logs" }, "a\nb").badge).toBe(
    "2匹配",
  );
  expect(
    summary("glob_search", {}, "No matches found for pattern: *.log").badge,
  ).toBeUndefined();
  expect(summary("custom", '{"incomplete":').title).toContain("custom");
  expect(
    summary("get_current_time", {}, [{ type: "text", text: "09:00" }]).badge,
  ).toBe("09:00");
});

it("counts only text and suppresses preview actions without a usable file", () => {
  const params = { file_path: "notes.md" };
  expect(
    summary("read_file", params, '[{"type":"text","text":"hello\\nworld"}]'),
  ).toEqual({ badge: "2行", path: "notes.md" });
  expect(summary("read_file", params, "error", false)).toEqual({});
  expect(
    summary("edit_file", { ...params, old_text: "a", new_text: "b\nc" }).badge,
  ).toBe("+2行 -1行");
  expect(
    summary("append_file", { path: "https://example.org/a", content: "x" })
      .path,
  ).toBeUndefined();
  expect(summary("read_file", { path: 42 }).path).toBeUndefined();
});
