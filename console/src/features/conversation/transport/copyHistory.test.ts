import { expect, it, vi } from "vitest";
import { readCompleteCopyText } from "./copyHistory";
import { readHistoryRecords } from "../domain/history";
import { projectConversationRows } from "../domain/conversationRows";
import { conversationCopyText } from "../domain/copyText";
import { createConversationActivation } from "../runtime/activation";
import { chatApi } from "../../../api/modules/chat";
const scope = { agentId: "agent", chatId: "chat" };
const user = { id: "u", role: "user", content: "question" };
const answer = {
  id: "a",
  role: "assistant",
  type: "message",
  content: "answer",
};
const row = projectConversationRows(
  readHistoryRecords(scope, [answer], "tail"),
)[0];
it("strips assistant headlines from a reply fetched for a partial copy", async () => {
  const read = vi.fn<typeof chatApi.getChatMessages>().mockResolvedValue({
    messages: [
      user,
      { ...answer, content: ["〚 hidden 〛", "answer\n⟦ pending"] },
    ],
    has_more: false,
  });
  expect(
    await readCompleteCopyText(row, new AbortController().signal, read),
  ).toBe("answer");
});

it("reads backwards with explicit scope and returns only assistant text from the complete reply", async () => {
  const read = vi
    .fn<typeof chatApi.getChatMessages>()
    .mockResolvedValueOnce({
      messages: [answer],
      has_more: true,
      next_before: "older",
      snapshot: "s",
    })
    .mockResolvedValueOnce({
      messages: [
        user,
        {
          id: "tool",
          role: "assistant",
          type: "plugin_call",
          content: "private tool args",
        },
      ],
      has_more: false,
      snapshot: "s",
    });
  const signal = new AbortController().signal;
  expect(await readCompleteCopyText(row, signal, read)).toBe("answer");
  expect(read).toHaveBeenLastCalledWith("chat", {
    agentId: "agent",
    signal,
    before: "older",
    limit: 100,
    include_app_owned: false,
  });
  const grouped = projectConversationRows(
    readHistoryRecords(
      scope,
      [
        user,
        {
          id: "reason",
          role: "assistant",
          type: "reasoning",
          content: "reasoning",
        },
        answer,
        {
          id: "refusal",
          role: "assistant",
          type: "message",
          content: [{ type: "refusal", refusal: "refused" }],
        },
      ],
      "all",
    ),
  );
  expect(conversationCopyText(grouped[1])).toBe("answer\n\nrefused");
});
it("rejects changing snapshots, repeated cursors and missing identities without copying partial text", async () => {
  const read = vi
    .fn<typeof chatApi.getChatMessages>()
    .mockResolvedValueOnce({
      messages: [answer],
      has_more: true,
      next_before: "older",
      snapshot: "s",
    })
    .mockResolvedValueOnce({
      messages: [user],
      has_more: false,
      snapshot: "changed",
    });
  await expect(
    readCompleteCopyText(row, new AbortController().signal, read),
  ).rejects.toThrow("History changed");
  read.mockReset().mockResolvedValue({
    messages: [answer],
    has_more: true,
    next_before: "same",
    snapshot: "s",
  });
  await expect(
    readCompleteCopyText(row, new AbortController().signal, read),
  ).rejects.toThrow("did not advance");
  read.mockClear();
  const unidentified = projectConversationRows(
    readHistoryRecords(
      scope,
      [{ role: "assistant", content: "text" }],
      "anonymous",
    ),
  )[0];
  await expect(
    readCompleteCopyText(unidentified, new AbortController().signal, read),
  ).rejects.toThrow("No reliable");
  expect(read).not.toHaveBeenCalled();
});
it.each(["before import", "during read", "action removed"])(
  "aborts copying on owner disposal or action removal (%s)",
  async (phase) => {
    let finish!: (
      value: Awaited<ReturnType<typeof chatApi.getChatMessages>>,
    ) => void;
    const read = vi.spyOn(chatApi, "getChatMessages").mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const activation = createConversationActivation({
      kind: "chat",
      session: {
        ...scope,
        runtimeSessionId: "runtime",
        userId: "user",
        channel: "console",
      },
    });
    try {
      const action = new AbortController();
      const result = activation.loadCopyText(row, action.signal);
      const rejection = expect(result).rejects.toMatchObject({
        name: "AbortError",
      });
      if (phase === "before import") {
        activation.dispose();
        await rejection;
        expect(read).not.toHaveBeenCalled();
        return;
      }
      await vi.waitFor(() => expect(read).toHaveBeenCalledOnce());
      const signal = read.mock.calls[0][1]!.signal!;
      if (phase === "action removed") action.abort();
      else activation.dispose();
      expect(signal.aborted).toBe(true);
      finish({ messages: [user, answer], has_more: false });
      await rejection;
    } finally {
      activation.dispose();
      read.mockRestore();
    }
  },
);

it.each([false, true])(
  "recognizes fully joined text fragments with an adjacent block: %s",
  async (adjacent) => {
    const fragment = (start: number, end: number, text: string) => ({
      ...answer,
      content: [{ type: "text", text }],
      metadata: {
        qwenpaw_history_fragment: {
          content_start: 0,
          content_end: 1,
          content_total: adjacent ? 2 : 1,
          text_content_index: 0,
          text_start: start,
          text_end: end,
          text_total: 6,
        },
      },
    });
    const read = vi.fn<typeof chatApi.getChatMessages>();
    if (adjacent) {
      read.mockResolvedValueOnce({
        messages: [
          {
            ...answer,
            content: [{ type: "text", text: "following block" }],
            metadata: {
              qwenpaw_history_fragment: {
                content_start: 1,
                content_end: 2,
                content_total: 2,
              },
            },
          },
        ],
        has_more: true,
        next_before: "text-tail",
        snapshot: "s",
      });
    }
    read
      .mockResolvedValueOnce({
        messages: [fragment(3, 6, "wer")],
        has_more: true,
        next_before: "older",
        snapshot: "s",
      })
      .mockResolvedValueOnce({
        messages: [user, fragment(0, 3, "ans")],
        has_more: false,
        snapshot: "s",
      });
    expect(
      await readCompleteCopyText(row, new AbortController().signal, read),
    ).toBe(adjacent ? "answer\n\nfollowing block" : "answer");
    expect(read).toHaveBeenCalledTimes(adjacent ? 3 : 2);
    const captured = JSON.stringify(row);
    read.mockReset().mockResolvedValueOnce({
      messages: [user, fragment(3, 6, "wer")],
      has_more: false,
      snapshot: "s",
    });
    await expect(
      readCompleteCopyText(row, new AbortController().signal, read),
    ).rejects.toThrow("Complete message is unavailable");
    expect(JSON.stringify(row)).toBe(captured);
  },
);

it("keeps an open reply tail while skipping unrelated newer turns", async () => {
  const read = vi
    .fn<typeof chatApi.getChatMessages>()
    .mockResolvedValueOnce({
      messages: [
        { ...answer, id: "tail", content: "tail" },
        { ...user, id: "new-user" },
        { ...answer, id: "new-answer", content: "unrelated" },
      ],
      has_more: true,
      next_before: "older",
      snapshot: "s",
    })
    .mockResolvedValueOnce({
      messages: [user, answer],
      has_more: false,
      snapshot: "s",
    });
  expect(
    await readCompleteCopyText(row, new AbortController().signal, read),
  ).toBe("answer\n\ntail");
});

it("uses only user text for clipboard after loading the missing attachment page", async () => {
  const part = (start: number, block: unknown) => ({
    ...user,
    content: [block],
    metadata: {
      qwenpaw_history_fragment: {
        content_start: start,
        content_end: start + 1,
        content_total: 2,
      },
    },
  });
  const tail = part(1, { type: "file", file_url: "/media/notes.txt" });
  const [captured] = projectConversationRows(
    readHistoryRecords(scope, [tail], "partial"),
  );
  expect(captured.partial).toBe(true);
  const read = vi
    .fn<typeof chatApi.getChatMessages>()
    .mockResolvedValueOnce({
      messages: [tail],
      has_more: true,
      next_before: "older",
      snapshot: "s",
    })
    .mockResolvedValueOnce({
      messages: [part(0, { type: "text", text: "Review this file" })],
      has_more: false,
      snapshot: "s",
    });
  expect(
    await readCompleteCopyText(captured, new AbortController().signal, read),
  ).toBe("Review this file");
  expect(read).toHaveBeenCalledTimes(2);
});

it("keeps visible string blocks on the clipboard while ignoring malformed or non-text blocks", () => {
  const [request, reply] = projectConversationRows(
    readHistoryRecords(
      scope,
      [
        {
          ...user,
          content: [
            null,
            "first",
            { type: "text", text: 42 },
            { type: "text", text: "second" },
          ],
        },
        {
          ...answer,
          content: [
            null,
            "first",
            { type: "data", text: "hidden" },
            { type: "refusal", refusal: "last" },
          ],
        },
      ],
      "page",
    ),
  );
  expect(conversationCopyText(request)).toBe("first\nsecond");
  expect(conversationCopyText(reply)).toBe("first\n\nlast");
});

it.each(["split", "missing", "intact"])(
  "checks the captured reply boundaries after reading a %s history",
  async (mode) => {
    const position = (turn_id: string) => ({
      qwenpaw_transcript_position: { turn_id, turn_seq: 1, ordinal: 1 },
    });
    const gap = { ...answer, id: "gap", content: "first part" };
    const end = {
      ...answer,
      id: "end",
      content: "last part",
      metadata: position("b"),
    };
    const [captured] = projectConversationRows(
      readHistoryRecords(scope, [gap, end], "tail"),
    );
    const read = vi.fn<typeof chatApi.getChatMessages>().mockResolvedValue({
      messages:
        mode === "split"
          ? [user, { ...answer, metadata: position("a") }, gap, end]
          : mode === "missing"
          ? [user, end]
          : [user, gap, end],
      has_more: false,
    });
    const result = readCompleteCopyText(
      captured,
      new AbortController().signal,
      read,
    );
    if (mode === "intact")
      await expect(result).resolves.toBe("first part\n\nlast part");
    else await expect(result).rejects.toThrow("History changed");
  },
);

it("uses the captured turn when persistence assigns a new ID to a live response", async () => {
  const [captured] = projectConversationRows(
    readHistoryRecords(
      scope,
      [
        {
          ...answer,
          id: "temporary",
          metadata: {
            qwenpaw_transcript_position: { turn_id: "current", ordinal: 1 },
          },
        },
      ],
      "live",
    ),
  );
  const read = vi.fn<typeof chatApi.getChatMessages>().mockResolvedValue({
    messages: [
      user,
      {
        ...answer,
        id: "persisted",
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "current",
            turn_seq: 1,
            ordinal: 1,
          },
        },
      },
    ],
    has_more: false,
  });
  await expect(
    readCompleteCopyText(captured, new AbortController().signal, read),
  ).resolves.toBe("answer");
});

it("rejects a partial response when an unpositioned sibling disappears", async () => {
  const [captured] = projectConversationRows(
    readHistoryRecords(scope, [answer, { ...answer, id: "sibling" }], "tail"),
  );
  const read = vi
    .fn<typeof chatApi.getChatMessages>()
    .mockResolvedValue({ messages: [user, answer], has_more: false });
  await expect(
    readCompleteCopyText(captured, new AbortController().signal, read),
  ).rejects.toThrow("History changed");
});
