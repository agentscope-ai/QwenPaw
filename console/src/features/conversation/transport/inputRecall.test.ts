import { readHistoryRecords } from "../domain/history";
import { expect, it, vi } from "vitest";
import { request } from "../../../api/request";
import { createInputRecall } from "./inputRecall";
vi.mock("../../../api/request", () => ({ request: vi.fn() }));
it("loads paginated full user inputs with explicit agent identity and cancellation", async () => {
  vi.mocked(request)
    .mockResolvedValueOnce({
      items: [
        {
          message_id: "new/id",
          preview: "truncated",
          created_at: "",
          anchor: "",
        },
      ],
      has_more: true,
      next_before: "cursor&",
    })
    .mockResolvedValueOnce({ text: "complete newest input" })
    .mockResolvedValueOnce({
      items: [
        { message_id: "old", preview: "truncated", created_at: "", anchor: "" },
      ],
      has_more: false,
    })
    .mockResolvedValueOnce({ text: "complete old input" });
  const abort = new AbortController();
  const recall = createInputRecall(
    { agentId: "explicit", chatId: "chat/id" },
    abort.signal,
  );
  expect(await recall.move(true)).toBe("complete newest input");
  expect(await recall.move(true)).toBe("complete old input");
  const calls = vi.mocked(request).mock.calls;
  expect(calls[0][0]).toBe(
    "/chats/chat%2Fid/user-messages?limit=50&include_app_owned=false",
  );
  expect(calls[1][0]).toBe("/chats/chat%2Fid/user-messages/new%2Fid");
  expect(calls[2][0]).toContain("before=cursor%26");
  for (const [, options] of calls)
    expect(options).toEqual({
      signal: abort.signal,
      headers: { "X-Agent-Id": "explicit" },
    });
});

it("falls back only to complete inputs in the current conversation when the index is empty", async () => {
  vi.mocked(request)
    .mockReset()
    .mockResolvedValue({ items: [], has_more: false });
  const scope = { agentId: "agent", chatId: "chat" };
  const records = readHistoryRecords(
    scope,
    [
      {
        id: "complete",
        role: "user",
        content: [
          { type: "text", text: "complete local input" },
          { type: "image", image_url: "not text" },
        ],
      },
      { id: "assistant", role: "assistant", content: "not a user input" },
      {
        id: "fragment",
        role: "user",
        content: "partial",
        metadata: {
          qwenpaw_history_fragment: {
            content_start: 0,
            content_end: 1,
            content_total: 2,
          },
        },
      },
    ],
    "local",
  );
  records.push(
    ...readHistoryRecords(
      { agentId: "other", chatId: "chat" },
      [{ id: "wrong", role: "user", content: "other agent" }],
      "other",
    ),
  );
  const recall = createInputRecall(
    scope,
    new AbortController().signal,
    records,
  );
  expect(await recall.move(true)).toBe("complete local input");
  expect(await recall.move(true)).toBeUndefined();
  expect(request).toHaveBeenCalledTimes(1);
});

it.each(["index", "text"])(
  "stops a retired recall after a late %s response",
  async (stage) => {
    const owner = new AbortController();
    const api = vi.mocked(request).mockReset();
    api
      .mockImplementationOnce(async () => {
        if (stage === "index") owner.abort();
        return {
          items: [{ message_id: "older" }, { message_id: "latest" }],
          has_more: false,
        };
      })
      .mockImplementationOnce(async () => {
        owner.abort();
        return { text: "" };
      })
      .mockResolvedValue({ text: "old input" });
    const reader = createInputRecall(
      { agentId: "a", chatId: "c" },
      owner.signal,
    );
    await expect(reader.move(true)).rejects.toMatchObject({
      name: "AbortError",
    });
    expect(api).toHaveBeenCalledTimes(stage === "index" ? 1 : 2);
  },
);

it.each([
  { items: [{ message_id: " " }] },
  { items: [{ message_id: 42 }] },
  { items: [{}] },
  { items: [{ message_id: "m" }], has_more: true, next_before: "" },
])(
  "retries an invalid recall index page without fetching a guessed message",
  async (invalid) => {
    const api = vi
      .mocked(request)
      .mockReset()
      .mockResolvedValueOnce(invalid)
      .mockResolvedValueOnce({ items: [{ message_id: "m" }], has_more: false })
      .mockResolvedValueOnce({ text: "retry" });
    const reader = createInputRecall(
      { agentId: "a", chatId: "c" },
      new AbortController().signal,
    );
    await expect(reader.move(true)).rejects.toThrow();
    expect(api).toHaveBeenCalledOnce();
    expect(await reader.move(true)).toBe("retry");
    expect(api.mock.calls[2][0]).toBe("/chats/c/user-messages/m");
  },
);

it("retries malformed input text without skipping the selected message", async () => {
  const api = vi
    .mocked(request)
    .mockReset()
    .mockResolvedValueOnce({
      items: [{ message_id: "old" }, { message_id: "current" }],
      has_more: false,
    })
    .mockResolvedValueOnce({ text: 42 })
    .mockResolvedValueOnce({ text: "correct input" });
  const reader = createInputRecall(
    { agentId: "a", chatId: "c" },
    new AbortController().signal,
  );
  await expect(reader.move(true)).rejects.toThrow();
  expect(await reader.move(true)).toBe("correct input");
  expect(api.mock.calls[2][0]).toBe("/chats/c/user-messages/current");
  expect(await reader.move(false)).toBeNull();
});

it("retries the same index page after a repeated cursor", async () => {
  const api = vi
    .mocked(request)
    .mockReset()
    .mockResolvedValueOnce({
      items: [{ message_id: "m" }],
      has_more: true,
      next_before: "older",
    })
    .mockResolvedValueOnce({ text: "latest" })
    .mockResolvedValueOnce({
      items: [{ message_id: "m" }],
      has_more: true,
      next_before: "older",
    })
    .mockResolvedValueOnce({
      items: [{ message_id: "previous" }],
      has_more: false,
    })
    .mockResolvedValueOnce({ text: "previous input" });
  const reader = createInputRecall(
    { agentId: "a", chatId: "c" },
    new AbortController().signal,
  );
  expect(await reader.move(true)).toBe("latest");
  await expect(reader.move(true)).rejects.toThrow();
  expect(await reader.move(true)).toBe("previous input");
  expect(api.mock.calls[2][0]).toContain("before=older");
  expect(api.mock.calls[3][0]).toBe(api.mock.calls[2][0]);
});
