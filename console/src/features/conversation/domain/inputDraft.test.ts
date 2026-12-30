import { afterEach, expect, it, vi } from "vitest";
import {
  draftKey,
  clearInputDrafts,
  queueAttempt,
  readDraft,
  writeDraft,
} from "./inputDraft";

afterEach(() => {
  vi.restoreAllMocks();
  clearInputDrafts();
});

it("keeps retries across edits but isolates replacement drafts and logout", () => {
  const key = draftKey("a", "chat", "");
  const old = queueAttempt(key, "A", []);
  old.remember("first");
  writeDraft(key, { text: "B", start: 1, end: 1 });
  expect(queueAttempt(key, "B", []).previous).toBeUndefined();
  expect(queueAttempt(key, "A", []).previous).toBe("first");
  writeDraft(key, { text: "", start: 0, end: 0 });
  expect(queueAttempt(key, "A", []).previous).toBeUndefined();
  queueAttempt(key, "A", []).remember("second");
  old.forget("first");
  old.confirm("first");
  expect(queueAttempt(key, "A", []).previous).toBe("second");
  clearInputDrafts();
  expect(queueAttempt(key, "A", []).previous).toBeUndefined();
});

it("ends only the confirmed retry cycle and preserves edits and selection", () => {
  const key = draftKey("a", "chat", "");
  const other = draftKey("a", "other", "");
  const draft = { text: "A", start: 0, end: 1 };
  queueAttempt(other, "A", []).remember("other");
  queueAttempt(key, "A", []).remember("first");
  const pending = queueAttempt(key, "B", [{ type: "image" }]);
  pending.remember("second");
  writeDraft(key, draft);
  pending.confirm("stale");
  expect(queueAttempt(key, "A", []).previous).toBe("first");
  expect(sessionStorage.getItem(key + ":queue")).toContain("first");
  pending.confirm("second");
  expect(sessionStorage.getItem(key + ":queue")).toBeNull();
  expect(queueAttempt(key, "A", []).previous).toBeUndefined();
  expect(readDraft(key).value).toEqual(draft);
  expect(queueAttempt(other, "A", []).previous).toBe("other");
});

it("retains retries in memory on quota failure without storing attachments", () => {
  const key = draftKey("a", "chat", "");
  const files = [{ type: "image", url: "private" }];
  queueAttempt(key, "A", files).remember("file");
  const save = vi.spyOn(Storage.prototype, "setItem");
  queueAttempt(key, "A", []).remember("text");
  expect(save.mock.calls[0][1]).not.toContain("private");
  save.mockImplementation(() => {
    throw new DOMException("quota");
  });
  queueAttempt(key, "B", []).remember("other");
  expect(queueAttempt(key, "B", []).previous).toBe("other");
  queueAttempt(key, "B", []).forget("other");
  expect(queueAttempt(key, "B", []).previous).toBeUndefined();
  expect(queueAttempt(key, "A", files).previous).toBe("file");
  expect(queueAttempt(key, "A", []).previous).toBe("text");
});

it("isolates visits, agents and chats and migrates the exact selection", () => {
  const source = draftKey("a", "", "visit");
  const chat = draftKey("a", "real", "visit");
  const draft = { text: "草稿 text", start: 1, end: 4 };
  writeDraft(source, draft);
  for (const key of [
    chat,
    draftKey("a", "", "other"),
    draftKey("b", "", "visit"),
  ])
    expect(readDraft(key)).toEqual({});
  writeDraft(chat, draft, source);
  expect(readDraft(source)).toEqual({});
  expect(readDraft(draftKey("a", "real", "later")).value).toEqual(draft);
  clearInputDrafts();
  expect(readDraft(chat)).toEqual({});
});

it("keeps the source if migration fails and reports corrupt storage", () => {
  const source = draftKey("a", "", "visit");
  const target = draftKey("a", "chat", "visit");
  sessionStorage.setItem(source, "{");
  expect(readDraft(source).failed).toBe(true);
  const draft = { text: "keep", start: 0, end: 0 };
  writeDraft(source, draft);
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("quota");
  });
  expect(writeDraft(target, draft, source)).toBe(false);
  expect(readDraft(source).value).toEqual(draft);
});
