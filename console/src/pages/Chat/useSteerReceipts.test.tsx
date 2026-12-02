import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SteerContent } from "./steerTimeline";
import { useSteerReceipts } from "./useSteerReceipts";
import { useSteerStore } from "../../stores/steerStore";
import { request } from "../../api/request";
import { sessionSwitch } from "../../stores/sessionSwitchStore";

vi.mock("../../api/request", async (original) => ({
  ...(await original<typeof import("../../api/request")>()),
  request: vi.fn(),
}));
const status = {
  scope: "agent:session",
  turn_id: "t1",
  can_steer: true,
  receipts: [],
};
beforeEach(() => {
  sessionStorage.clear();
  useSteerStore.setState({ receipts: {}, retry: {}, historySync: {} });
  vi.mocked(request).mockReset();
});
afterEach(() => {
  cleanup();
  sessionSwitch.cancel();
});

it.each([false, true])(
  "keeps the original pending receipt when switching chats during recovery (cancel=%s)",
  async (cancel) => {
    vi.mocked(request).mockResolvedValue(status);
    const content: SteerContent = [{ type: "text", text: "keep" }];
    const key = "qwenpaw-steer:agent:A";
    const saved = JSON.stringify({
      scope: status.scope,
      receipt: { turn_id: "t1", client_message_id: "original", content },
    });
    sessionStorage.setItem(key, saved);
    const hook = renderHook(() => useSteerReceipts("A", "agent", true));
    await act(async () => {});
    let resolve!: (value: unknown) => void;
    vi.mocked(request).mockImplementationOnce(
      () =>
        new Promise((done) => {
          resolve = done;
        }),
    );
    const pending = hook.result.current(content);
    const intent = sessionSwitch.begin({
      owner: { agentId: "agent", generation: 1 },
      sourcePath: "/chat/A",
      targetId: "B",
      targetName: "B",
      controller: new AbortController(),
    });
    if (cancel) sessionSwitch.cancel(intent.requestId);
    await act(async () => {
      resolve(status);
      expect(await pending).toBe(false);
    });
    expect(
      vi
        .mocked(request)
        .mock.calls.filter(([, options]) => options?.method === "POST"),
    ).toHaveLength(0);
    expect(sessionStorage.getItem(key)).toBe(saved);
  },
);

it("recovers only the saved manual submission with its original turn, identity and attachments", async () => {
  const content: SteerContent = [
    { type: "text", text: "fix" },
    { type: "file", file_url: "/file", file_name: "file" },
  ];
  const receipt = {
    turn_id: "old-turn",
    client_message_id: "old-id",
    content,
    user_message_id: "",
    status: "unknown",
    append_seq: 1,
    revision: 0,
  };
  const key = "qwenpaw-steer:agent:chat";
  sessionStorage.setItem(key, JSON.stringify({ scope: status.scope, receipt }));
  vi.mocked(request).mockImplementation(
    async (_url, options) =>
      (options?.method === "POST"
        ? {
            ...receipt,
            user_message_id: "saved-id",
            status: "accepted",
            revision: 1,
          }
        : status) as never,
  );
  const hook = renderHook(() => useSteerReceipts("chat", "agent", true));
  await act(async () => {
    expect(await hook.result.current(content)).toBe(true);
    expect(
      hook.result.current([{ type: "text", text: "new question" }]),
    ).toBeUndefined();
  });
  const posts = vi
    .mocked(request)
    .mock.calls.filter(([, options]) => options?.method === "POST");
  expect(posts).toHaveLength(1);
  expect(JSON.parse(String(posts[0][1]?.body))).toEqual({
    turn_id: "old-turn",
    client_message_id: "old-id",
    content,
  });
  expect(sessionStorage.getItem(key)).toBeNull();
});

it("stops idle polling, wakes for a run, and retains receipts after settlement", async () => {
  vi.useFakeTimers();
  try {
    const receipt = {
      turn_id: "t1",
      client_message_id: "attachment",
      user_message_id: "s1",
      append_seq: 1,
      revision: 2,
      status: "failed" as const,
      content: [
        {
          type: "file" as const,
          file_url: "/media/test.txt",
          file_name: "test.txt",
        },
      ],
    };
    useSteerStore.getState().hydrateHistory("agent:chat", status.scope, {
      active_turn_id: null,
      needs_sync: false,
      receipts_by_turn: { t1: [receipt] },
    });
    vi.mocked(request).mockResolvedValue({
      ...status,
      needs_sync: false,
      receipts: [receipt],
    });
    const hook = renderHook(
      ({ running }) => useSteerReceipts("chat", "agent", true, running),
      {
        initialProps: { running: false },
      },
    );
    await act(async () => vi.advanceTimersByTimeAsync(6000));
    expect(request).not.toHaveBeenCalled();
    hook.rerender({ running: true });
    await act(async () => vi.advanceTimersByTimeAsync(1500));
    expect(request).toHaveBeenCalledTimes(1);
    hook.rerender({ running: false });
    await act(async () => vi.advanceTimersByTimeAsync(1500));
    const settledCalls = vi.mocked(request).mock.calls.length;
    await act(async () => vi.advanceTimersByTimeAsync(6000));
    expect(request).toHaveBeenCalledTimes(settledCalls);
    expect(useSteerStore.getState().receipts[status.scope]).toEqual([receipt]);
    hook.unmount();
  } finally {
    vi.useRealTimers();
  }
});

it("wakes when a late history page reveals an unsettled attachment", async () => {
  vi.useFakeTimers();
  try {
    vi.mocked(request).mockResolvedValue({ ...status, needs_sync: false });
    const hook = renderHook(() => useSteerReceipts("chat", "agent", true));
    await act(async () => Promise.resolve());
    const receipt = {
      turn_id: "old-turn",
      client_message_id: "late",
      user_message_id: "s",
      append_seq: 1,
      revision: 1,
      status: "accepted" as const,
      content: [
        {
          type: "file" as const,
          file_url: "/media/late.txt",
          file_name: "late.txt",
        },
      ],
    };
    act(() =>
      useSteerStore.getState().hydrateHistory("agent:chat", status.scope, {
        active_turn_id: null,
        needs_sync: true,
        receipts_by_turn: { "old-turn": [receipt] },
      }),
    );
    vi.mocked(request).mockResolvedValue({
      ...status,
      needs_sync: false,
      receipts: [{ ...receipt, status: "failed", revision: 2 }],
    });
    await act(async () => vi.advanceTimersByTimeAsync(1500));
    expect(vi.mocked(request).mock.lastCall?.[0]).toContain("turn_id=old-turn");
    const settledCalls = vi.mocked(request).mock.calls.length;
    await act(async () => vi.advanceTimersByTimeAsync(6000));
    expect(request).toHaveBeenCalledTimes(settledCalls);
    expect(useSteerStore.getState().receipts[status.scope][0].status).toBe(
      "failed",
    );
    hook.unmount();
  } finally {
    vi.useRealTimers();
  }
});

it("settles a missing applied message instead of silently stopping after one read", async () => {
  vi.useFakeTimers();
  try {
    const receipt = {
      turn_id: "t1",
      client_message_id: "missing",
      user_message_id: "s1",
      append_seq: 1,
      revision: 2,
      status: "applied" as const,
      content: [{ type: "text" as const, text: "retained input" }],
    };
    vi.mocked(request).mockImplementation(
      async () =>
        ({
          ...status,
          needs_sync: false,
          receipts: [{ ...receipt }],
        }) as never,
    );
    const hook = renderHook(() => useSteerReceipts("chat", "agent", true));
    await act(async () => vi.advanceTimersByTimeAsync(6000));
    expect(request).toHaveBeenCalledTimes(2);
    expect(useSteerStore.getState().receipts[status.scope][0].status).toBe(
      "sync_failed",
    );
    hook.unmount();
  } finally {
    vi.useRealTimers();
  }
});

it("keeps a newer saved submission when an older recovery finishes", async () => {
  const receipt = {
    turn_id: "t1",
    client_message_id: "old",
    user_message_id: "s1",
    append_seq: 1,
    revision: 1,
    status: "accepted",
    content: [{ type: "text", text: "old" }],
  };
  const key = "qwenpaw-steer:agent:chat";
  sessionStorage.setItem(key, JSON.stringify({ scope: status.scope, receipt }));
  let acknowledge!: (value: unknown) => void;
  vi.mocked(request).mockImplementation(async (_url, options) =>
    options?.method === "POST"
      ? ((await new Promise<unknown>((resolve) => {
          acknowledge = resolve;
        })) as never)
      : (status as never),
  );
  const hook = renderHook(() => useSteerReceipts("chat", "agent", true));
  const recovery = hook.result.current(receipt.content);
  await act(async () => {});
  sessionStorage.setItem(
    key,
    JSON.stringify({
      scope: status.scope,
      receipt: { ...receipt, client_message_id: "new" },
    }),
  );
  await act(async () => {
    acknowledge(receipt);
    expect(await recovery).toBe(true);
  });
  expect(
    JSON.parse(sessionStorage.getItem(key)!).receipt.client_message_id,
  ).toBe("new");
});
