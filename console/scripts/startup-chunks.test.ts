import { describe, expect, it } from "vitest";
import { withStartupChunks } from "./startup-chunks";

const shell = "/console/src/ConsoleApp.tsx";
const display = "C:\\console\\src\\pages\\ChatNext\\ActiveConversation.tsx";
const vendor = (id: string) =>
  id === "markdown" ? "markdown-vendor" : undefined;

function graph(imports: Record<string, string[]>) {
  return {
    getModuleIds: () => Object.keys(imports),
    getModuleInfo(id: string) {
      return {
        isEntry: id === "main",
        isExternal: false,
        importedIds: imports[id],
      };
    },
  };
}

describe("web startup chunks", () => {
  it("keeps the bootstrap, dynamic pages and shared text dependencies independent", () => {
    const chunk = withStartupChunks(vendor, false)!;
    const modules = graph({
      main: ["host"],
      host: [],
      [display]: ["shared", "markdown"],
      [shell]: ["shared", "host", "parser"],
      shared: [shell],
      markdown: ["parser"],
      parser: [],
      settings: ["shared"],
    });
    expect(chunk(display, modules)).toBe("next-display");
    expect(chunk("shared", modules)).toBe("shell");
    expect(chunk("parser", modules)).toBe("markdown-vendor");
    expect(chunk("host", modules)).toBeUndefined();
    expect(chunk("settings", modules)).toBeUndefined();
  });

  it("does not reuse a previous output graph on rebuild", () => {
    const chunk = withStartupChunks(vendor, false)!;
    expect(chunk("shared", graph({ [shell]: ["shared"], shared: [] }))).toBe(
      "shell",
    );
    expect(chunk("shared", graph({ [shell]: [], shared: [] }))).toBeUndefined();
  });

  it("leaves desktop splitting automatic", () => {
    expect(withStartupChunks(vendor, true)).toBeUndefined();
  });
});
