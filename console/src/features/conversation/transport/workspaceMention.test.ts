import { afterEach, expect, it, vi } from "vitest";
import { request } from "../../../api/request";
import { splitRichComposerValue } from "../../../pages/Chat/fileReferenceFormatting";
import {
  resolveWorkspaceMention,
  resolveReferencePreview,
} from "./workspaceMention";

vi.mock("../../../api/request", () => ({ request: vi.fn() }));
afterEach(() => vi.resetAllMocks());
const scope = { agentId: "A", chatId: "chat/id" };
const signal = () => new AbortController().signal;

it.each([
  "/Project/A b.ts",
  "C:\\Project\\A b.ts",
  "\\\\server\\share\\A b.ts",
])(
  "preserves the absolute path %s through capsule serialization without consulting global agent state",
  async (path) => {
    const text = await resolveWorkspaceMention(
      { source: "attachment", path },
      scope,
      signal(),
    );
    expect(splitRichComposerValue(text)[0]).toMatchObject({
      kind: "file",
      reference: { path },
    });
    expect(request).not.toHaveBeenCalled();
  },
);

it("resolves primary and extra project roots without confusing equal filenames", async () => {
  vi.mocked(request).mockResolvedValue({ project_dir: "/Primary" });
  const abort = signal();
  expect(
    await resolveWorkspaceMention(
      { source: "workspace", path: "same.ts" },
      scope,
      abort,
    ),
  ).toBe("@ /Primary/same.ts ");
  expect(request).toHaveBeenCalledExactlyOnceWith(
    "/chats/chat%2Fid/project-dir",
    { signal: abort, headers: { "X-Agent-Id": "A", "X-Chat-Id": "chat/id" } },
  );
  expect(
    await resolveWorkspaceMention(
      { source: "workspace", path: "same.ts", root: "project:C:\\Extra" },
      scope,
      signal(),
    ),
  ).toBe("@ C:/Extra/same.ts ");
  expect(request).toHaveBeenCalledTimes(1);
});

it("uses the pending draft root and requires an actual workspace root instead of a project fallback", async () => {
  expect(
    await resolveWorkspaceMention(
      { source: "workspace", path: "same.ts" },
      { agentId: "A", projectDirOverride: "/Pending" },
      signal(),
    ),
  ).toBe("@ /Pending/same.ts ");
  vi.mocked(request).mockResolvedValue({
    path: "/Project",
    workspace_dir: "/Agent",
  });
  expect(
    await resolveWorkspaceMention(
      { source: "workspace", root: "workspace", path: "same.ts" },
      scope,
      signal(),
    ),
  ).toBe("@ /Agent/same.ts ");
  vi.mocked(request).mockResolvedValue({ path: "/Project" });
  await expect(
    resolveWorkspaceMention(
      { source: "workspace", root: "workspace", path: "same.ts" },
      scope,
      signal(),
    ),
  ).rejects.toThrow("根目录");
});

it.each(["profile", "memory", "daily", "digest"] as const)(
  "resolves %s references only through the source's authoritative file list",
  async (source) => {
    vi.mocked(request).mockResolvedValue([
      { filename: "note.md", path: "/Agent/Memory/note.md" },
    ]);
    const text = await resolveWorkspaceMention(
      { source, path: "note.md", line: 2, endLine: 4 },
      scope,
      signal(),
    );
    expect(text).toBe("\n/Agent/Memory/note.md:2-4\n");
    expect(splitRichComposerValue(text)).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          kind: "file",
          reference: {
            kind: "editor",
            path: "/Agent/Memory/note.md",
            startLine: 2,
            endLine: 4,
          },
        }),
      ]),
    );
    expect(request).toHaveBeenCalledWith(
      source === "profile"
        ? "/workspace/files"
        : `/workspace/memory${source === "memory" ? "" : `?section=${source}`}`,
      expect.objectContaining({
        headers: { "X-Agent-Id": "A", "X-Chat-Id": "chat/id" },
      }),
    );
  },
);

it("rejects ambiguous names, unsafe relative paths, missing attachment provenance and invalid line ranges", async () => {
  vi.mocked(request).mockResolvedValue([
    { filename: "same.md", path: "/A/same.md" },
    { filename: "same.md", path: "/B/same.md" },
  ]);
  await expect(
    resolveWorkspaceMention(
      { source: "profile", path: "same.md" },
      scope,
      signal(),
    ),
  ).rejects.toThrow("唯一");
  await expect(
    resolveWorkspaceMention(
      { source: "workspace", path: "../other" },
      scope,
      signal(),
    ),
  ).rejects.toThrow("相对");
  await expect(
    resolveWorkspaceMention(
      { source: "attachment", path: "file.txt" },
      scope,
      signal(),
    ),
  ).rejects.toThrow("绝对路径");
  await expect(
    resolveWorkspaceMention(
      { source: "workspace", path: "/file", line: 4, endLine: 2 },
      scope,
      signal(),
    ),
  ).rejects.toThrow("行范围");
});

it("captures scope and rejects a late root after cancellation even if the transport ignores abort", async () => {
  let done!: (value: unknown) => void;
  vi.mocked(request).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        done = resolve;
      }),
  );
  const mutable = { ...scope };
  const abort = new AbortController();
  const pending = resolveWorkspaceMention(
    { source: "workspace", path: "file" },
    mutable,
    abort.signal,
  );
  mutable.agentId = "B";
  abort.abort();
  done({ project_dir: "/A" });
  await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  expect(request).toHaveBeenCalledWith(
    "/chats/chat%2Fid/project-dir",
    expect.objectContaining({
      headers: { "X-Agent-Id": "A", "X-Chat-Id": "chat/id" },
    }),
  );
});

it("previews a draft reference under the selected Windows project without a global lookup", async () => {
  const draft = { agentId: "A", projectDirOverride: "C:\\My Project" };
  const preview = await resolveReferencePreview(
    "src\\a#1.txt",
    draft,
    signal(),
  );
  expect(preview).toMatchObject({
    path: "C:/My Project/src/a#1.txt",
    name: "a#1.txt",
  });
  expect(preview.url).toContain(
    "/files/preview/C%3A/My%20Project/src/a%231.txt",
  );
  for (const path of ["../other.txt", "/work/../other.txt", "C:relative.txt"]) {
    await expect(
      resolveReferencePreview(path, draft, signal()),
    ).rejects.toThrow();
  }
  expect(request).not.toHaveBeenCalled();
});
