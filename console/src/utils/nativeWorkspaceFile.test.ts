import { beforeEach, describe, expect, it, vi } from "vitest";

const invoke = vi.hoisted(() => vi.fn());
vi.mock("@tauri-apps/api/core", () => ({ invoke }));
vi.mock("../api/authHeaders", () => ({
  buildAuthHeaders: () => ({ Authorization: "Bearer test" }),
}));

import {
  isLaunchableFileError,
  revealLabelKey,
  runNativeFileAction,
} from "./nativeWorkspaceFile";

describe("runNativeFileAction", () => {
  beforeEach(() => {
    invoke.mockReset().mockResolvedValue(undefined);
  });

  it.each([
    ["open", "open_workspace_item"],
    ["reveal", "reveal_workspace_item"],
  ] as const)("sends %s to the desktop shell", async (action, command) => {
    await runNativeFileAction(action, {
      path: "docs/Q3 #1.docx",
      root: "workspace",
      chatId: "chat-1",
      projectDirOverride: "/ignored",
    });

    expect(invoke).toHaveBeenCalledTimes(1);
    const [name, args] = invoke.mock.calls[0];
    expect(name).toBe(command);
    const url = new URL(args.url, "http://127.0.0.1");
    expect(url.pathname).toBe("/api/workspace/local-file");
    expect(url.searchParams.get("path")).toBe("docs/Q3 #1.docx");
    expect(url.searchParams.get("root")).toBe("workspace");
    expect(args.headers).toEqual({
      Authorization: "Bearer test",
      "X-Chat-Id": "chat-1",
    });
  });

  it("sends the pending project directory before a chat exists", async () => {
    await runNativeFileAction("open", {
      path: "a.docx",
      projectDirOverride: "/data/proj",
    });
    const { url, headers } = invoke.mock.calls[0][1];
    expect(url).toContain("root=project");
    expect(headers["X-Session-Project-Dir"]).toBe("/data/proj");
  });

  it("passes shell errors to the caller", async () => {
    invoke.mockRejectedValue("launchable_file");
    const error = await runNativeFileAction("open", { path: "a.exe" }).catch(
      (reason) => reason,
    );
    expect(isLaunchableFileError(error)).toBe(true);
    expect(isLaunchableFileError(new Error("other"))).toBe(false);
  });
});

describe("revealLabelKey", () => {
  it.each([
    ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", "files.revealInFinder"],
    ["Mozilla/5.0 (Windows NT 10.0; Win64)", "files.revealInExplorer"],
    ["Mozilla/5.0 (X11; Linux x86_64)", "files.revealInFileManager"],
  ])("names the file manager for %s", (userAgent, key) => {
    expect(revealLabelKey(userAgent)).toBe(key);
  });
});
