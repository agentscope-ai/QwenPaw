import remarkGfm from "remark-gfm";
import remarkParse from "remark-parse";
import { unified, type Plugin } from "unified";
import { expect, it, vi } from "vitest";
import { createToolMarkdownParser } from "./toolMarkdownParser";

it("reuses only the latest bounded source and isolates tool and transform mutations", () => {
  const parse = vi.fn((value: string) => ({ type: "text", value }));
  const parser: Plugin = function () {
    this.parser = parse;
  };
  const cache = createToolMarkdownParser();
  const read = (source: string, plugin = cache) =>
    unified().use(parser).use(plugin).parse(source);
  const text = "log line\n".repeat(1000);
  read(text).type = "changed";
  expect(read(text).type).toBe("text");
  expect(parse).toHaveBeenCalledTimes(1);
  read(text, createToolMarkdownParser());
  read(text + "new");
  read(text);
  expect(parse).toHaveBeenCalledTimes(4);
  for (const source of ["short", "x".repeat(131073)]) {
    read(source);
    read(source);
  }
  expect(parse).toHaveBeenCalledTimes(8);
});

it("renders dense tool tables without retaining their expanded syntax trees", () => {
  const source =
    "|" +
    "col|".repeat(10) +
    "\n|" +
    "---|".repeat(10) +
    "\n" +
    ("|" + "abc|".repeat(10) + "\n").repeat(300);
  const markdown = unified().use(remarkParse).use(remarkGfm);
  const parse = vi.fn((text: string) => markdown.parse(text));
  const parser: Plugin = function () {
    this.parser = parse;
  };
  const processor = unified().use(parser).use(createToolMarkdownParser());
  for (let i = 0; i < 2; i++) {
    const table = processor.parse(source);
    expect(table).toHaveProperty("children.0.type", "table");
    expect(table).toHaveProperty("children.0.children.length", 301);
  }
  expect(parse).toHaveBeenCalledTimes(2);
});
