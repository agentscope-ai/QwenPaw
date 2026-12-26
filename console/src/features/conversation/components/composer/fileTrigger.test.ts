import { setPendingProjectDirectory } from "../../../project-directory/pendingProjectDirectory";
import { act, renderHook } from "@testing-library/react";
import { useFileTrigger } from "../../hooks/useFileTrigger";
import { notifyProjectDirectoryChanged } from "../../../project-directory/projectDirectoryChangeEvent";
import { afterEach, expect, it, vi } from "vitest";
import { request } from "../../../../api/request";
import { createFileTrigger } from "./fileTrigger";
import { matchComposerTrigger } from "./triggers";
import { splitFileReferences } from "../../../../pages/Chat/fileReferenceFormatting";
vi.mock("../../../../api/request", () => ({ request: vi.fn() }));
afterEach(() => vi.resetAllMocks());
it("uses explicit scope, follows pages, and inserts a complete quoted absolute reference", async () => {
  vi.mocked(request).mockImplementation(async (url) => {
    if (String(url).includes("project-dir"))
      return { project_dir: "C:\\Work Space" };
    return String(url).includes("cursor=next")
      ? {
          entries: [
            {
              name: "alpha notes.txt",
              path: "src/alpha notes.txt",
              kind: "file",
            },
          ],
          has_more: false,
        }
      : {
          entries: [{ name: "unmatched", path: "src/unmatched", kind: "file" }],
          has_more: true,
          next_cursor: "next",
        };
  });
  const trigger = createFileTrigger({
    agentId: "A",
    chatId: "canonical",
    settingsId: "settings",
  });
  const signal = new AbortController().signal;
  const items = await trigger.search("src/al", signal);
  expect(items).toHaveLength(1);
  expect(
    splitFileReferences(items[0].insertText.trim())[0].reference?.path,
  ).toBe("C:/Work Space/src/alpha notes.txt");
  for (const [, options] of vi.mocked(request).mock.calls)
    expect(options).toMatchObject({
      headers: { "X-Agent-Id": "A", "X-Chat-Id": "canonical" },
      signal,
    });
  expect(vi.mocked(request).mock.calls[1][0]).toContain("path=src");
});
it("continues directory completion with spaces but does not re-open an inserted mention", async () => {
  vi.mocked(request).mockImplementation(async (url) =>
    String(url).includes("project-directory")
      ? { path: "/work" }
      : {
          entries: [
            { name: "project notes", path: "project notes", kind: "directory" },
          ],
          has_more: false,
        },
  );
  const trigger = createFileTrigger({ agentId: "A", settingsId: "draft" });
  const [item] = await trigger.search("pro", new AbortController().signal);
  expect(item).toMatchObject({
    continueQuery: true,
    insertText: "@project notes/",
  });
  expect(
    matchComposerTrigger(item.insertText, item.insertText.length, [trigger])
      ?.query,
  ).toBe("project notes/");
  const inserted = '@ "/work/project notes/file.txt" ';
  expect(
    matchComposerTrigger(inserted, inserted.length, [trigger]),
  ).toBeUndefined();
});
it.each([
  "@scope",
  "packages/@scope",
  "project notes/@scope",
  "docs/release@2",
])("keeps the original trigger while completing %s", async (path) => {
  vi.mocked(request).mockImplementation(async (url) =>
    String(url).includes("project-directory")
      ? { path: "/work" }
      : {
          entries: [
            { name: "index.ts", path: path + "/index.ts", kind: "file" },
          ],
          has_more: false,
        },
  );
  const trigger = createFileTrigger({ agentId: "A", settingsId: "draft" });
  const prefix = "read ";
  const query = path + "/ind";
  const value = prefix + "@" + query;
  const match = matchComposerTrigger(value, value.length, [trigger]);
  expect(match).toMatchObject({ start: prefix.length, query });
  const [file] = await trigger.search(
    match!.query,
    new AbortController().signal,
  );
  expect(splitFileReferences(file.insertText.trim())[0].reference?.path).toBe(
    "/work/" + path + "/index.ts",
  );
  expect(
    matchComposerTrigger(file.insertText, file.insertText.length, [trigger]),
  ).toBeUndefined();
});

it("drops late results on cancellation and rejects parent-directory traversal without requests", async () => {
  const trigger = createFileTrigger({ agentId: "A", settingsId: "draft" });
  expect(await trigger.search("../file", new AbortController().signal)).toEqual(
    [],
  );
  expect(request).not.toHaveBeenCalled();
  let finish!: (page: unknown) => void;
  vi.mocked(request).mockImplementation(async (url) =>
    String(url).includes("project-directory")
      ? { path: "/work" }
      : new Promise((resolve) => {
          finish = resolve;
        }),
  );
  const controller = new AbortController();
  const search = trigger.search("", controller.signal);
  controller.abort();
  finish({
    entries: [{ name: "late", path: "late", kind: "file" }],
    has_more: false,
  });
  expect(await search).toEqual([]);
});

it("invalidates only matching project scopes and performs no startup file requests", () => {
  const { result, rerender } = renderHook(
    ({ agent }) => useFileTrigger(agent, "draft"),
    { initialProps: { agent: "A" } },
  );
  const original = result.current;
  act(() =>
    notifyProjectDirectoryChanged({
      kind: "session",
      agentId: "B",
      sessionId: "draft",
    }),
  );
  expect(result.current).toBe(original);
  act(() =>
    notifyProjectDirectoryChanged({
      kind: "session",
      agentId: "A",
      sessionId: "draft",
    }),
  );
  expect(result.current).not.toBe(original);
  const changed = result.current;
  rerender({ agent: "B" });
  expect(result.current).not.toBe(changed);
  expect(request).not.toHaveBeenCalled();
});

it.each(["/demo/中文", "/demo/space ", "/demo/line\nbreak"])(
  "never looks up a different root when the pending path cannot round-trip through headers: %j",
  async (path) => {
    const scope = { agentId: "A", settingsId: "pending" };
    setPendingProjectDirectory("A", "pending", [{ path, label: null }]);
    try {
      const signal = new AbortController().signal;
      await expect(createFileTrigger(scope).search("", signal)).rejects.toThrow(
        "Pending project path",
      );
      expect(request).not.toHaveBeenCalled();
      vi.mocked(request).mockImplementation(async (url) =>
        String(url).includes("project-dir")
          ? { project_dir: "/demo/中文" }
          : {
              entries: [{ kind: "file", name: "文档.md", path: "文档.md" }],
              has_more: false,
            },
      );
      const [item] = await createFileTrigger({
        ...scope,
        chatId: "chat",
      }).search("", signal);
      expect(item.description).toBe("/demo/中文/文档.md");
      for (const [, options] of vi.mocked(request).mock.calls) {
        expect(options?.headers).toEqual({
          "X-Agent-Id": "A",
          "X-Chat-Id": "chat",
        });
      }
    } finally {
      setPendingProjectDirectory("A", "pending", null);
    }
  },
);
