import { afterEach, expect, it, vi } from "vitest";
import {
  draftKey,
  clearInputDrafts,
  readDraft,
  writeDraft,
} from "./inputDraft";

afterEach(() => {
  vi.restoreAllMocks();
  clearInputDrafts();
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
