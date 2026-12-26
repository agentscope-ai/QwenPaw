import { afterEach, expect, it, vi } from "vitest";
import { chatApi } from "../../../api/modules/chat";
import {
  conversationHistorySource,
  conversationUserMessageIndexSource,
} from "./history";

afterEach(() => vi.restoreAllMocks());

it("reads the user-message index with canonical scope and no transcript or execution side requests", async () => {
  const get = vi
    .spyOn(chatApi, "getChatUserMessages")
    .mockResolvedValue({ items: [], has_more: false });
  const messages = vi.spyOn(chatApi, "getChatMessages");
  const signal = new AbortController().signal;
  await conversationUserMessageIndexSource.readPage(
    { agentId: "owner", chatId: "canonical" },
    signal,
    "cursor",
  );
  expect(get).toHaveBeenCalledExactlyOnceWith("canonical", {
    agentId: "owner",
    signal,
    before: "cursor",
    limit: 50,
    include_app_owned: false,
  });
  expect(messages).not.toHaveBeenCalled();
});

it("reads an explicit chat and agent without enabling migration or execution", async () => {
  const get = vi
    .spyOn(chatApi, "getChatMessages")
    .mockResolvedValue({ messages: [], has_more: false });
  const signal = new AbortController().signal;
  await conversationHistorySource.readPage(
    { agentId: "A", chatId: "uuid" },
    signal,
    "opaque-cursor",
  );
  expect(get).toHaveBeenCalledExactlyOnceWith("uuid", {
    agentId: "A",
    signal,
    before: "opaque-cursor",
    limit: 5,
    include_app_owned: false,
  });
  await conversationHistorySource.readAfter!(
    { agentId: "A", chatId: "uuid" },
    signal,
    "boundary",
    "opaque-snapshot",
  );
  expect(get).toHaveBeenLastCalledWith("uuid", {
    agentId: "A",
    signal,
    after_message_id: "boundary",
    snapshot: "opaque-snapshot",
    limit: 1,
    include_app_owned: false,
  });
  expect(Object.keys(conversationHistorySource)).toEqual([
    "readAfter",
    "readPage",
  ]);
});
