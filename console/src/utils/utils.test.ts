import { describe, it, expect } from "vitest";
import { getAgentDisplayName } from "./agentDisplayName";
import {
  escapeSingleTildes,
  parseMarkdownFrontmatter,
  stripFrontmatter,
} from "./markdown";

// ---------------------------------------------------------------------------
// getAgentDisplayName
// ---------------------------------------------------------------------------

const t = (key: string) => key; // test t function: returns the key as-is

describe("getAgentDisplayName", () => {
  it('returns i18n key when id is "default" and name is the default placeholder', () => {
    expect(
      getAgentDisplayName({ id: "default", name: "Default Agent" }, t as any),
    ).toBe("agent.defaultDisplayName");
  });

  it('returns i18n key when id is "default" and name is empty', () => {
    expect(getAgentDisplayName({ id: "default", name: "" }, t as any)).toBe(
      "agent.defaultDisplayName",
    );
  });

  it('returns custom name when id is "default" but name is customized', () => {
    expect(
      getAgentDisplayName({ id: "default", name: "My Custom Name" }, t as any),
    ).toBe("My Custom Name");
  });

  it('returns name when id is not "default"', () => {
    expect(
      getAgentDisplayName({ id: "agent-1", name: "My Agent" }, t as any),
    ).toBe("My Agent");
  });

  it("falls back to id when name is empty", () => {
    expect(getAgentDisplayName({ id: "agent-1", name: "" }, t as any)).toBe(
      "agent-1",
    );
  });

  it("falls back to id when name is undefined", () => {
    expect(
      getAgentDisplayName({ id: "agent-1", name: undefined as any }, t as any),
    ).toBe("agent-1");
  });
});

// ---------------------------------------------------------------------------
// stripFrontmatter
// ---------------------------------------------------------------------------

describe("stripFrontmatter", () => {
  it("removes standard YAML frontmatter", () => {
    const input = "---\ntitle: Test\ndate: 2024-01-01\n---\n# Hello";
    expect(stripFrontmatter(input)).toBe("# Hello");
  });

  it("returns input unchanged when no frontmatter", () => {
    const input = "# Hello\nsome content";
    expect(stripFrontmatter(input)).toBe(input);
  });

  it("returns empty string for empty input", () => {
    expect(stripFrontmatter("")).toBe("");
  });

  it("preserves all content after frontmatter", () => {
    const input = "---\nkey: value\n---\nline1\nline2\n\nline3";
    expect(stripFrontmatter(input)).toBe("line1\nline2\n\nline3");
  });

  it("returns empty string when only frontmatter with no body", () => {
    const input = "---\ntitle: Only\n---\n";
    expect(stripFrontmatter(input)).toBe("");
  });

  it("handles Windows line endings \\r\\n", () => {
    const input = "---\r\ntitle: Test\r\n---\r\n# Hello";
    expect(stripFrontmatter(input)).toBe("# Hello");
  });
});

describe("parseMarkdownFrontmatter", () => {
  it("preserves block lists and nested metadata values", () => {
    const input = [
      "---",
      "memory_tags:",
      "- 赵六",
      "- 上海示例科技有限公司",
      "source:",
      "  path: memory/note.md",
      "---",
      "## Body",
    ].join("\n");
    expect(parseMarkdownFrontmatter(input)).toEqual({
      body: "## Body",
      entries: [
        { key: "memory_tags", value: "- 赵六\n- 上海示例科技有限公司" },
        { key: "source", value: "path: memory/note.md" },
      ],
    });
  });

  it("returns ordered metadata entries and the Markdown body", () => {
    const input =
      "---\ndescription: Memory Search: query guidance\nname: memory-search\n---\n## Body";

    expect(parseMarkdownFrontmatter(input)).toEqual({
      body: "## Body",
      entries: [
        { key: "description", value: "Memory Search: query guidance" },
        { key: "name", value: "memory-search" },
      ],
    });
  });
});

// ---------------------------------------------------------------------------
// escapeSingleTildes
// ---------------------------------------------------------------------------

describe("escapeSingleTildes", () => {
  it("escapes single tildes in numeric ranges", () => {
    expect(escapeSingleTildes("600~1500 t/s and 64~128G")).toBe(
      "600\\~1500 t/s and 64\\~128G",
    );
  });

  it("keeps double-tilde strikethrough intact", () => {
    expect(escapeSingleTildes("~~gone~~ and ~5 min")).toBe(
      "~~gone~~ and \\~5 min",
    );
  });

  it("leaves inline code spans untouched", () => {
    expect(escapeSingleTildes("`a~b` and c~d")).toBe("`a~b` and c\\~d");
  });

  it("leaves fenced code blocks untouched", () => {
    expect(escapeSingleTildes("```\na~b\n```\nc~d")).toBe(
      "```\na~b\n```\nc\\~d",
    );
    expect(escapeSingleTildes("~~~\na~b\n~~~\nc~d")).toBe(
      "~~~\na~b\n~~~\nc\\~d",
    );
  });

  it("does not double-escape an already escaped tilde", () => {
    expect(escapeSingleTildes("a\\~b")).toBe("a\\~b");
  });

  it("leaves indented and blockquoted code untouched", () => {
    expect(escapeSingleTildes("    cd ~/demo\nrange 1~2")).toBe(
      "    cd ~/demo\nrange 1\\~2",
    );
    expect(escapeSingleTildes(">     cd ~/demo\n> range 1~2")).toBe(
      ">     cd ~/demo\n> range 1\\~2",
    );
    expect(escapeSingleTildes("> ```\n> cd ~/demo\n> ```\n1~2")).toBe(
      "> ```\n> cd ~/demo\n> ```\n1\\~2",
    );
  });

  it("does not escape tildes inside URLs or link destinations", () => {
    expect(
      escapeSingleTildes("see https://example.org/~alice/docs and 1~2"),
    ).toBe("see https://example.org/~alice/docs and 1\\~2");
    expect(escapeSingleTildes("[alice](https://example.org/~alice) ~5")).toBe(
      "[alice](https://example.org/~alice) \\~5",
    );
  });

  it("returns content without tildes unchanged", () => {
    expect(escapeSingleTildes("plain text")).toBe("plain text");
  });
});
