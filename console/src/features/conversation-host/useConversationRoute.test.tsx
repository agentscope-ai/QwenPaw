import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { chatApi } from "../../api/modules/chat";
import type { ChatResolution, ChatSpec } from "../../api/types/chat";
import { useConversationRoute } from "./useConversationRoute";

afterEach(() => vi.restoreAllMocks());
const chat: ChatSpec = {
  id: "canonical",
  session_id: "shared-runtime",
  user_id: "user",
  channel: "console",
  created_at: null,
  updated_at: null,
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
it("uses an explicit Agent hint only for resolution and rejects late results after the hint changes", async () => {
  const first = deferred<ChatResolution>();
  const second = deferred<ChatResolution>();
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise);
  const view = renderHook(
    ({ hint, selected }) =>
      useConversationRoute("shared-runtime", selected, hint),
    {
      initialProps: { hint: "hint-A", selected: "A" },
    },
  );
  expect(resolve.mock.calls[0][1]?.currentAgentId).toBe("hint-A");
  expect(view.result.current.target).toBeUndefined();
  view.rerender({ hint: "hint-B", selected: "A" });
  expect(resolve.mock.calls[0][1]?.signal?.aborted).toBe(true);
  expect(resolve.mock.calls[1][1]?.currentAgentId).toBe("hint-B");
  await act(async () => first.resolve({ agent_id: "stale-owner", chat }));
  expect(view.result.current.target).toBeUndefined();
  await act(async () => second.resolve({ agent_id: "actual-owner", chat }));
  expect(view.result.current.target).toMatchObject({
    kind: "chat",
    session: { agentId: "actual-owner" },
  });
  view.rerender({ hint: "hint-B", selected: "actual-owner" });
  expect(view.result.current.target).toMatchObject({
    kind: "chat",
    session: { agentId: "actual-owner" },
  });
  expect(resolve).toHaveBeenCalledTimes(2);
  view.unmount();
});
it("uses resolved ownership and canonical identity for an archived chat without confusing the runtime tuple", async () => {
  const archivedChat = {
    ...chat,
    archived: true,
    archived_at: "2026-12-10T00:00:00Z",
  };
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockResolvedValue({ agent_id: "B", chat: archivedChat });
  const { result } = renderHook(() =>
    useConversationRoute("shared-runtime", "A"),
  );
  expect(result.current.resolving).toBe(true);
  expect(result.current.target).toBeUndefined();
  await waitFor(() =>
    expect(result.current.target).toEqual({
      kind: "chat",
      session: {
        agentId: "B",
        chatId: "canonical",
        runtimeSessionId: "shared-runtime",
        userId: "user",
        channel: "console",
      },
    }),
  );
  expect(result.current.chat).toEqual(archivedChat);
  expect(resolve).toHaveBeenCalledWith("shared-runtime", {
    currentAgentId: "A",
    signal: expect.any(AbortSignal),
  });
});
it("hides the departed route immediately and ignores late A results during A-B-A", async () => {
  const first = deferred<ChatResolution>();
  const second = deferred<ChatResolution>();
  const third = deferred<ChatResolution>();
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise)
    .mockReturnValueOnce(third.promise);
  const { result, rerender } = renderHook(
    ({ reference }) => useConversationRoute(reference, "agent"),
    { initialProps: { reference: "A" } },
  );
  rerender({ reference: "B" });
  expect(resolve.mock.calls[0][1]?.signal?.aborted).toBe(true);
  await act(async () =>
    second.resolve({ agent_id: "agent", chat: { ...chat, id: "B" } }),
  );
  expect(result.current.chat?.id).toBe("B");
  rerender({ reference: "A" });
  expect(result.current.target).toBeUndefined();
  await act(async () =>
    first.resolve({ agent_id: "agent", chat: { ...chat, id: "stale-A" } }),
  );
  expect(result.current.target).toBeUndefined();
  await act(async () =>
    third.resolve({ agent_id: "agent", chat: { ...chat, id: "A" } }),
  );
  expect(result.current.chat?.id).toBe("A");
});
it("aborts on agent change and departure, and retries a failed resolution", async () => {
  const pending = deferred<ChatResolution>();
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({ agent_id: "A", chat })
    .mockReturnValueOnce(pending.promise);
  const { result, rerender, unmount } = renderHook(
    ({ agent }) => useConversationRoute("canonical", agent),
    { initialProps: { agent: "A" } },
  );
  await waitFor(() => expect(result.current.error).toBeInstanceOf(Error));
  expect(result.current.resolving).toBe(false);
  act(() => result.current.retry());
  expect(result.current.target).toBeUndefined();
  await waitFor(() => expect(result.current.chat).toEqual(chat));
  rerender({ agent: "B" });
  expect(result.current.target).toBeUndefined();
  expect(resolve.mock.calls[2][1]?.currentAgentId).toBe("B");
  unmount();
  expect(resolve.mock.calls[2][1]?.signal?.aborted).toBe(true);
  await act(async () => pending.resolve({ agent_id: "B", chat }));
});
it("adopts a confirmed creation across its URL change without resolving again, but not on later visits", async () => {
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockResolvedValue({ agent_id: "A", chat });
  const { result, rerender } = renderHook(
    ({ reference }) => useConversationRoute(reference, "A"),
    { initialProps: { reference: undefined as string | undefined } },
  );
  const draft = result.current.target;
  rerender({ reference: "new" });
  expect(result.current.target).toBe(draft);
  expect(resolve).not.toHaveBeenCalled();
  act(() => {
    expect(result.current.adoptCreated(chat)).toBe(true);
  });
  expect(result.current.chat).toEqual(chat);
  rerender({ reference: "canonical" });
  expect(result.current.chat).toEqual(chat);
  expect(resolve).not.toHaveBeenCalled();
  rerender({ reference: undefined });
  expect(result.current.target?.kind).toBe("new");
  expect(result.current.target).not.toBe(draft);
  rerender({ reference: "canonical" });
  expect(result.current.target).toBeUndefined();
  await waitFor(() => expect(resolve).toHaveBeenCalledTimes(1));
});
it("rejects a creation callback captured before changing agents", () => {
  const { result, rerender } = renderHook(
    ({ agent }) => useConversationRoute(undefined, agent),
    { initialProps: { agent: "A" } },
  );
  const adopt = result.current.adoptCreated;
  rerender({ agent: "B" });
  act(() => {
    expect(adopt(chat)).toBe(false);
  });
  expect(result.current.target).toMatchObject({ kind: "new", agentId: "B" });
});

it("creates distinct draft visits for incoming text links and rejects an earlier draft's creation callback", () => {
  const view = renderHook(
    ({ visit }) => useConversationRoute(undefined, "A", undefined, visit),
    {
      initialProps: { visit: "link-one" },
    },
  );
  const first = view.result.current.target;
  const adopt = view.result.current.adoptCreated;
  view.rerender({ visit: "link-two" });
  expect(view.result.current.target).not.toEqual(first);
  act(() => expect(adopt(chat)).toBe(false));
  const second = view.result.current.target;
  view.rerender({ visit: "link-two" });
  expect(view.result.current.target).toBe(second);
  view.unmount();
});

it("keeps a resolved deep link mounted while the host synchronizes selected agent", async () => {
  const resolve = vi
    .spyOn(chatApi, "resolveChat")
    .mockResolvedValue({ agent_id: "B", chat });
  const { result, rerender } = renderHook(
    ({ agent }) => useConversationRoute("canonical", agent),
    { initialProps: { agent: "A" } },
  );
  await waitFor(() => expect(result.current.chat).toEqual(chat));
  const target = result.current.target;
  rerender({ agent: "B" });
  expect(result.current.target).toEqual(target);
  expect(result.current.resolving).toBe(false);
  expect(resolve).toHaveBeenCalledTimes(1);
  act(() => result.current.retry());
  await waitFor(() => expect(resolve).toHaveBeenCalledTimes(2));
});

it.each([
  { agent_id: "  ", chat },
  { agent_id: "A", chat: { ...chat, id: "  " } },
  { agent_id: "A", chat: { ...chat, session_id: "" } },
  { agent_id: "B", chat: { ...chat, session_id: "unrelated-runtime" } },
])(
  "fails closed on an invalid resolved owner or chat, then accepts a valid retry (%j)",
  async (invalid) => {
    const resolve = vi
      .spyOn(chatApi, "resolveChat")
      .mockResolvedValueOnce(invalid)
      .mockResolvedValueOnce({ agent_id: "A", chat });
    const view = renderHook(() => useConversationRoute("shared-runtime", "A"));
    try {
      await waitFor(() => expect(view.result.current.resolving).toBe(false));
      expect(view.result.current.target).toBeUndefined();
      expect(view.result.current.error).toBeDefined();
      act(() => view.result.current.retry());
      await waitFor(() => expect(view.result.current.chat).toEqual(chat));
      expect(resolve).toHaveBeenCalledTimes(2);
    } finally {
      view.unmount();
    }
  },
);

it("supports drafts and persisted routes without randomUUID", async () => {
  vi.stubGlobal("crypto", {
    getRandomValues: crypto.getRandomValues.bind(crypto),
  });
  try {
    vi.spyOn(chatApi, "resolveChat").mockResolvedValue({ agent_id: "A", chat });
    const view = renderHook(
      ({ reference, visit }) =>
        useConversationRoute(reference, "A", undefined, visit),
      { initialProps: { reference: "new", visit: "first" } },
    );
    const first = view.result.current.target;
    expect(first).toMatchObject({ kind: "new", draftId: expect.any(String) });
    view.rerender({ reference: "new", visit: "first" });
    expect(view.result.current.target).toEqual(first);
    view.rerender({ reference: "new", visit: "second" });
    expect(view.result.current.target).not.toEqual(first);
    view.rerender({ reference: chat.id, visit: "second" });
    await waitFor(() =>
      expect(view.result.current.target).toMatchObject({
        kind: "chat",
        session: { chatId: chat.id, runtimeSessionId: chat.session_id },
      }),
    );
  } finally {
    vi.unstubAllGlobals();
  }
});

it.each(["new", "other"])(
  "resolves a canonical return after leaving the alias for %s",
  async (intermediate) => {
    const away = deferred<ChatResolution>();
    const back = deferred<ChatResolution>();
    const resolve = vi
      .spyOn(chatApi, "resolveChat")
      .mockResolvedValueOnce({ agent_id: "A", chat })
      .mockImplementation((reference) =>
        reference === "other" ? away.promise : back.promise,
      );
    const view = renderHook(
      ({ reference }) => useConversationRoute(reference, "A"),
      { initialProps: { reference: chat.session_id } },
    );
    await waitFor(() => expect(view.result.current.chat).toEqual(chat));
    view.rerender({ reference: intermediate });
    expect(view.result.current.chat).toBeUndefined();
    view.rerender({ reference: chat.id });
    expect(view.result.current.target).toBeUndefined();
    expect(view.result.current.resolving).toBe(true);
    expect(resolve).toHaveBeenLastCalledWith(chat.id, expect.anything());
    await act(async () =>
      away.resolve({ agent_id: "B", chat: { ...chat, id: "other" } }),
    );
    expect(view.result.current.chat).toBeUndefined();
    const refreshed = { ...chat, session_id: "reassigned", user_id: "updated" };
    await act(async () => back.resolve({ agent_id: "A", chat: refreshed }));
    expect(view.result.current.chat).toEqual(refreshed);
    view.unmount();
  },
);
