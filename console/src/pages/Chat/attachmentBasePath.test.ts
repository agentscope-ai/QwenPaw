import { afterEach, describe, expect, it } from "vitest";
import { chatApi } from "../../api/modules/chat";
import { filePathFromPreviewUrl } from "../../features/files-workspace/internalFileLinks";
import { normalizeContentUrls, toStoredName } from "./utils";

describe("attachment paths under a runtime mount", () => {
  const meta = document.createElement("meta");
  meta.name = "qwenpaw-base-path";
  afterEach(() => meta.remove());

  it.each([
    "",
    "/app",
    "/app/files/preview",
    "/files/preview/tenant",
    "/工作 台/api/files/preview/tenant",
  ])("round-trips an upload under %j for chat and the files panel", (mount) => {
    meta.content = mount;
    document.head.append(meta);
    const path = "/tmp/api/files/preview/文 件.txt";
    const preview = chatApi.filePreviewUrl(path);
    const encodedPath = path
      .split("/")
      .map((segment) => encodeURIComponent(segment))
      .join("/");
    expect(preview).toBe(`${mount}/api/files/preview${encodedPath}`);
    for (const url of [preview, new URL(preview, location.origin).href]) {
      const file_url = `${url}?size=small#page=2`;
      expect(normalizeContentUrls({ type: "file", file_url }).file_url).toBe(
        path,
      );
      expect(toStoredName(file_url)).toBe(path);
      expect(filePathFromPreviewUrl(file_url)).toBe(path);
    }
  });

  it.each(["media#1", "media?1", "media%201", "media 1", "media"])(
    "restores the outgoing attachment path under %s",
    (directory) => {
      const path = `/tmp/${directory}/note.txt`;
      const preview = chatApi.filePreviewUrl(path);

      expect(
        normalizeContentUrls({ type: "file", file_url: preview }).file_url,
      ).toBe(path);
      expect(toStoredName(preview)).toBe(path);
      expect(filePathFromPreviewUrl(preview)).toBe(path);
    },
  );

  it("preserves a drive letter when the mount contains the preview route", () => {
    meta.content = "/api/files/preview/site";
    document.head.append(meta);
    const url = `${meta.content}/api/files/preview/C%3A/Work/example.txt`;
    expect(toStoredName(url)).toBe("C:/Work/example.txt");
    expect(filePathFromPreviewUrl(url)).toBe("C:/Work/example.txt");
  });
});
