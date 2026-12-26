/**
 * Session API creation lifecycle and pure transforms. Regression family:
 * owner-epoch concurrent creation, failure retry and late-result isolation,
 * session id resolution (local timestamp ids must never be used as backend
 * UUIDs — 404 loops) and message-to-card conversion (history replay must
 * preserve roles/timestamps/attachments).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

vi.mock("@agentscope-ai/chat", () => ({}));

import sessionApi, { __test__ as T } from "./index";
import {
  captureLiveTurn,
  captureResumedTurn,
  getPendingHistoryWriter,
  hasPendingLiveTurn,
  reconcileHistorySnapshot,
  preserveLiveBubbleIds,
  historyAnchorId,
  historyPagingId,
} from "../chatHistoryRefresh";
import {
  olderBoundary,
  boundHistoryRows,
  splitHistoryMessagesIntoTurnRows,
} from "../historyMessageWindowStore";
import { partialPageOwner, retainReadingWindow } from "../retainReadingWindow";
import { getNavigationUsers } from "../userMessageNavigation";
import { projectTurnTimeline, selectTurnSteerReceipts } from "../steerTimeline";
import api, { type ChatHistory, type ChatSpec } from "../../../api";
import { chatApi } from "../../../api/modules/chat";
import { createSdkSessionAdapter } from "../sdkSessionAdapter";
import { prefetchChatHistory } from "../chatRoutePrefetch";
import { groupChatsByDate } from "../../../utils/chatGroups";
import type { ExtendedSession } from "../../../stores/sessionListStore";
import { useSessionListStore } from "../../../stores/sessionListStore";
import { sessionSwitch } from "../../../stores/sessionSwitchStore";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function createdChat(id: string): ChatSpec {
  return {
    id,
    name: id,
    session_id: `runtime-${id}`,
    user_id: "default",
    channel: "console",
    created_at: "2026-09-09T00:00:00Z",
    updated_at: "2026-09-09T00:00:00Z",
    meta: {},
  };
}

describe("running session discovery", () => {
  beforeEach(() => {
    sessionApi.resetForTests();
    sessionApi.setActiveAgent("A");
  });

  afterEach(() => {
    vi.restoreAllMocks();
    sessionApi.resetForTests();
  });

  it("旧预加载的非取消错误不能释放新切换的轮询锁", async () => {
    const first = sessionApi.startNewSwitch();
    const pending = deferred<never>();
    vi.spyOn(sessionApi, "getSession").mockReturnValueOnce(pending.promise);
    const preload = sessionApi.preloadSession("old", first.signal);
    const second = sessionApi.startNewSwitch();
    pending.reject(new Error("late network failure"));
    await expect(preload).rejects.toMatchObject({ name: "AbortError" });
    sessionApi.finishSessionSwitch(first);
    expect(sessionApi.isSessionSwitching).toBe(true);
    expect(second.signal.aborted).toBe(false);
    sessionApi.finishSessionSwitch(second);
    expect(sessionApi.isSessionSwitching).toBe(false);
  });

  it("换 Agent 同步清理切换意图并作废旧提交版本", () => {
    const version = sessionSwitch.begin({
      owner: sessionApi.getActiveOwner(),
      sourcePath: "/chat/a",
      targetId: "b",
      targetName: "B",
      controller: sessionApi.startNewSwitch(),
    });
    sessionApi.setActiveAgent("B");
    expect(version.controller.signal.aborted).toBe(true);
    expect(sessionSwitch.canSubmit()).toBe(true);
    expect(sessionSwitch.canSubmit(version.requestId)).toBe(false);
    expect(sessionApi.isSessionSwitching).toBe(false);
  });

  it("preserves running discovery and confirmed forks across stale lists and owners", async () => {
    const listChats = vi
      .spyOn(api, "listChats")
      .mockResolvedValue([
        { ...createdChat("running-chat"), status: "running" },
      ]);

    await expect(sessionApi.getSessionList()).resolves.toEqual([
      expect.objectContaining({
        id: "running-chat",
        status: "running",
        generating: true,
      }),
    ]);
    const owner = sessionApi.getActiveOwner();
    const stale = deferred<ChatSpec[]>();
    listChats.mockReturnValueOnce(stale.promise);
    const pending = sessionApi.getSessionList();
    const child = { ...createdChat("fork-chat"), name: "Parent (1)" };
    sessionApi.registerForkedChat(child, owner);
    sessionApi.registerForkedChat(child, owner);
    expect(useSessionListStore.getState().sessions.map((s) => s.id)).toEqual([
      "fork-chat",
      "running-chat",
    ]);
    stale.resolve([]);
    await expect(pending).resolves.toEqual([
      expect.objectContaining({ id: "fork-chat", name: "Parent (1)" }),
      expect.objectContaining({ id: "running-chat", generating: true }),
    ]);
    listChats.mockRejectedValueOnce(new Error("offline"));
    await expect(sessionApi.getSessionList()).rejects.toThrow("offline");
    expect(useSessionListStore.getState().sessions[0].id).toBe("fork-chat");
    sessionApi.setActiveAgent("B");
    const before = useSessionListStore.getState().sessions;
    sessionApi.registerForkedChat(createdChat("late-fork"), owner);
    expect(useSessionListStore.getState().sessions).toBe(before);
  });
});

describe("createSession owner-epoch singleflight", () => {
  beforeEach(() => {
    sessionApi.resetForTests();
    sessionApi.setActiveAgent("A");
  });

  afterEach(() => {
    vi.restoreAllMocks();
    sessionApi.resetForTests();
  });

  it("keeps a live usage turn through first-send URL resolution and history loading", async () => {
    const { useTurnUsageStore } = await import("../turnUsageStore");
    sessionApi.setVisibleSession(null);
    vi.spyOn(sessionApi, "getBackendSessionId").mockReturnValue("runtime-one");
    const turn = useTurnUsageStore.getState().beginTurn("A", "runtime-one");
    const live = { usage: { total_tokens: 125 }, context_usage: null };
    useTurnUsageStore.getState().setSnapshotForTurn(live, turn);
    sessionApi.setVisibleSession("one");
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [],
      status: "idle",
    } as ChatHistory);
    await sessionApi.getSession("one");
    expect(useTurnUsageStore.getState().activeTurn).toEqual(turn);
    expect(useTurnUsageStore.getState().snapshot).toEqual(live);
    sessionApi.setVisibleSession(null);
    expect(useTurnUsageStore.getState().activeTurn).toBeNull();
  });

  it("reuses cold-route history instead of requesting the Chat twice", async () => {
    const history = {
      messages: [],
      status: "idle",
    } as ChatHistory;
    const prefetched = vi.spyOn(chatApi, "getChat").mockResolvedValue(history);
    const fallback = vi.spyOn(api, "getChat").mockResolvedValue(history);
    const controller = new AbortController();

    prefetchChatHistory("prefetched-chat", "A", controller.signal);
    await sessionApi.getSession("prefetched-chat");

    expect(prefetched).toHaveBeenCalledOnce();
    expect(fallback).not.toHaveBeenCalled();
  });

  it.each([false, true])(
    "prepares migrated fork IDs without blocking or replacing history (switch=%s)",
    async (switchAgent) => {
      const pending =
        deferred<Awaited<ReturnType<typeof api.getChatMessages>>>();
      const legacy = msg({
        id: "stable-assistant",
        role: "assistant",
        content: "tool result",
      });
      vi.spyOn(api, "getChat").mockResolvedValue({
        messages: [legacy],
        status: "idle",
        history: { has_more: false, migration_pending: true },
      });
      const pages = vi
        .spyOn(api, "getChatMessages")
        .mockReturnValue(pending.promise);
      const session = await sessionApi.getSession("legacy-chat");
      const visible = JSON.stringify(session?.messages);
      const prepared = sessionApi.getPreparedForkTurnId("legacy-chat", [
        "stable-assistant",
      ]);
      await sessionApi.getSession("legacy-chat");
      expect(pages).toHaveBeenCalledOnce();
      expect(pages).toHaveBeenCalledWith(
        "legacy-chat",
        expect.objectContaining({ wait_for_migration: true, agentId: "A" }),
      );
      if (switchAgent) sessionApi.setActiveAgent("B");
      pending.resolve({
        messages: [
          {
            ...legacy,
            metadata: {
              qwenpaw_transcript_position: {
                turn_id: "legacy:1",
                turn_seq: 1,
                ordinal: 0,
              },
            },
          },
        ],
        has_more: false,
      });
      expect(await prepared).toBe(switchAgent ? undefined : "legacy:1");
      expect(JSON.stringify(session?.messages)).toBe(visible);
      expect(
        await sessionApi.getPreparedForkTurnId("legacy-chat", [
          "unrelated-message",
        ]),
      ).toBeUndefined();
    },
  );

  it("shares concurrent first sends and publishes the created Chat once", async () => {
    const pending = deferred<ChatSpec>();
    const create = vi.spyOn(api, "createChat").mockReturnValue(pending.promise);
    const selected = vi.fn();
    sessionApi.onSessionCreated = selected;
    const bound = sessionApi.bindToOwner();
    const results = Promise.all([
      sessionApi.createSession({ name: "first" }),
      bound.createSession({ name: "second" }),
      sessionApi.createSession({ name: "third" }),
    ]);
    pending.resolve(createdChat("chat-one"));
    const sessions = await results;

    expect(create).toHaveBeenCalledTimes(1);
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({ name: "first" }),
    );
    expect(sessions[1]).toBe(sessions[0]);
    expect(sessions[2]).toBe(sessions[0]);
    sessionApi.activateCreatedSession("chat-one");
    expect(selected).toHaveBeenCalledExactlyOnceWith("chat-one");
    expect(sessions[0]).toMatchObject({
      session: { id: "chat-one", sessionId: "runtime-chat-one" },
      sessions: [{ id: "chat-one" }],
    });
  });

  it("keeps the creation shared while callers prepare the saved Chat", async () => {
    const pending = deferred<ChatSpec>();
    const create = vi.spyOn(api, "createChat").mockReturnValue(pending.promise);
    const stored = deferred<void>();
    const failure = new Error("not stored");
    const first = vi.fn(() => stored.promise);
    const panel = sessionApi.createSession({ name: "voice" }, first);
    pending.resolve(createdChat("chat-one"));
    await vi.waitFor(() => expect(first).toHaveBeenCalledWith("chat-one"));
    // A typed message and another panel join while the first one stores.
    const typed = sessionApi.createSession({ name: "typed" });
    const joined = vi.fn(async () => {});
    const failing = vi.fn(() => Promise.reject(failure));
    const others = Promise.allSettled([
      sessionApi.createSession({ name: "second" }, joined),
      sessionApi.createSession({ name: "third" }, failing),
    ]);
    let published = false;
    void typed.then(() => (published = true));
    await new Promise((resolve) => setTimeout(resolve));
    expect(published).toBe(false);
    expect(joined).not.toHaveBeenCalled();

    stored.resolve();
    const result = await panel;
    expect(await typed).toBe(result);
    expect(await others).toEqual([
      { status: "fulfilled", value: result },
      { status: "rejected", reason: failure },
    ]);
    expect(create).toHaveBeenCalledTimes(1);
    for (const initialize of [first, joined, failing])
      expect(initialize).toHaveBeenCalledExactlyOnceWith("chat-one");
    // The Chat of a failed initializer stays for those who joined.
    expect(result.sessions.map((session) => session.id)).toEqual(["chat-one"]);
  });

  it("runs an initializer that joined as the creation resolved", async () => {
    const pending = deferred<ChatSpec>();
    vi.spyOn(api, "createChat").mockReturnValue(pending.promise);
    const typed = sessionApi.createSession({ name: "typed" });
    const initialize = vi.fn(async () => {});
    const late = pending.promise.then(() =>
      sessionApi.createSession({ name: "voice" }, initialize),
    );
    pending.resolve(createdChat("chat-one"));
    expect(await late).toBe(await typed);
    expect(initialize).toHaveBeenCalledExactlyOnceWith("chat-one");
  });

  it("stops preparing a Chat that its draft has left", async () => {
    vi.spyOn(api, "createChat").mockResolvedValue(createdChat("chat-one"));
    const selected = vi.fn();
    sessionApi.onSessionCreated = selected;
    const stored = deferred<void>();
    const first = vi.fn(() => stored.promise);
    const second = vi.fn(async () => {});
    const results = Promise.allSettled([
      sessionApi.createSession({ name: "voice" }, first),
      sessionApi.createSession({ name: "other" }, second),
    ]);
    await vi.waitFor(() => expect(first).toHaveBeenCalled());
    sessionApi.invalidateSessionCreation();
    stored.resolve();
    for (const result of await results)
      expect(result).toMatchObject({ reason: { name: "AbortError" } });
    expect(second).not.toHaveBeenCalled();
    sessionApi.activateCreatedSession("chat-one");
    expect(selected).not.toHaveBeenCalled();
  });

  it("creates another Chat after the previous creation has completed", async () => {
    const create = vi
      .spyOn(api, "createChat")
      .mockResolvedValueOnce(createdChat("chat-one"))
      .mockResolvedValueOnce(createdChat("chat-two"));
    await sessionApi.createSession({ name: "first" });
    const next = await sessionApi.createSession({ name: "second" });

    expect(create).toHaveBeenCalledTimes(2);
    expect(next.session.id).toBe("chat-two");
    expect(next.sessions.map((session) => session.id)).toEqual([
      "chat-two",
      "chat-one",
    ]);
  });

  it.each([false, true])(
    "keeps the created Chat without activating it after a sidebar switch (canceled=%s)",
    async (cancel) => {
      const pending = deferred<ChatSpec>();
      const create = vi
        .spyOn(api, "createChat")
        .mockReturnValueOnce(pending.promise)
        .mockResolvedValueOnce(createdChat("retry-chat"));
      const selected = vi.fn();
      sessionApi.onSessionCreated = selected;
      const result = sessionApi.createSession({ name: "first message" });
      const rejected = expect(result).rejects.toMatchObject({
        name: "AbortError",
      });
      const intent = sessionSwitch.begin({
        owner: sessionApi.getActiveOwner(),
        sourcePath: "/chat",
        targetId: "existing-chat",
        targetName: "Existing chat",
        controller: sessionApi.startNewSwitch(),
      });
      if (cancel) {
        sessionSwitch.cancel(intent.requestId);
        const retry = await sessionApi.createSession({ name: "retry" });
        expect(retry.session.id).toBe("retry-chat");
        expect(create).toHaveBeenCalledTimes(2);
      }

      pending.resolve(createdChat("saved-chat"));
      await rejected;
      sessionApi.activateCreatedSession("saved-chat");

      expect(selected).not.toHaveBeenCalled();
      expect(sessionSwitch.isCurrent(intent.requestId)).toBe(!cancel);
      expect(useSessionListStore.getState().sessions).toContainEqual(
        expect.objectContaining({ id: "saved-chat" }),
      );
    },
  );

  it("publishes a newly created Chat in Today before any list refresh", async () => {
    const now = new Date().toISOString();
    const chat = {
      ...createdChat("chat-today"),
      created_at: now,
      updated_at: now,
    };
    vi.spyOn(api, "createChat").mockResolvedValue(chat);
    const result = await sessionApi.createSession({ name: "first message" });

    const groups = groupChatsByDate(result.sessions as ExtendedSession[]);
    expect(groups.map((group) => group.key)).toEqual(["today"]);
    expect(result.session).toMatchObject({
      createdAt: chat.created_at,
      updatedAt: chat.updated_at,
    });
  });

  it("rejects all waiters on failure and allows a fresh concurrent retry", async () => {
    const pending = deferred<ChatSpec>();
    const failure = new Error("create failed");
    const create = vi.spyOn(api, "createChat").mockReturnValue(pending.promise);
    const selected = vi.fn();
    sessionApi.onSessionCreated = selected;
    const failed = Promise.allSettled([
      sessionApi.createSession({ name: "first" }),
      sessionApi.createSession({ name: "second" }),
    ]);
    pending.reject(failure);
    expect(await failed).toEqual([
      { status: "rejected", reason: failure },
      { status: "rejected", reason: failure },
    ]);
    expect(selected).not.toHaveBeenCalled();
    const attemptsBeforeRetry = create.mock.calls.length;
    const retry = deferred<ChatSpec>();
    create.mockReturnValue(retry.promise);
    const retried = Promise.all([
      sessionApi.createSession({ name: "retry" }),
      sessionApi.createSession({ name: "retry again" }),
    ]);
    retry.resolve(createdChat("retry-chat"));
    const results = await retried;

    expect(attemptsBeforeRetry).toBe(1);
    expect(create).toHaveBeenCalledTimes(2);
    expect(results[0]).toBe(results[1]);
    sessionApi.activateCreatedSession("retry-chat");
    expect(selected).toHaveBeenCalledExactlyOnceWith("retry-chat");
  });

  it.each(["resolve", "reject"] as const)(
    "does not let an old A %s clear the new A epoch's pending creation",
    async (settle) => {
      const old = deferred<ChatSpec>();
      const current = deferred<ChatSpec>();
      const create = vi.spyOn(api, "createChat").mockReturnValue(old.promise);
      const selected = vi.fn();
      sessionApi.onSessionCreated = selected;
      const oldResult = Promise.allSettled([
        sessionApi.createSession({ name: "old A" }),
      ]);
      const oldBound = sessionApi.bindToOwner();
      sessionApi.setActiveAgent("B");
      sessionApi.setActiveAgent("A");
      create.mockReturnValue(current.promise);
      const newResult = sessionApi.createSession({ name: "new A" });
      const identityBefore =
        sessionApi.getSessionIdentity("fresh-chat").sessionId;
      if (settle === "resolve") old.resolve(createdChat("stale-chat"));
      else old.reject(new Error("old failure"));
      const [stale] = await oldResult;
      expect(stale.status).toBe("rejected");
      if (settle === "resolve" && stale.status === "rejected") {
        expect(stale.reason).toMatchObject({ name: "AbortError" });
      }
      expect(selected).not.toHaveBeenCalled();
      expect(sessionApi.getSessionIdentity("fresh-chat").sessionId).toBe(
        identityBefore,
      );
      await expect(oldBound.createSession({})).rejects.toMatchObject({
        name: "AbortError",
      });
      const joined = sessionApi.createSession({ name: "join new A" });
      current.resolve(createdChat("fresh-chat"));
      const [result, joinedResult] = await Promise.all([newResult, joined]);

      expect(create).toHaveBeenCalledTimes(2);
      expect(joinedResult).toBe(result);
      expect(result.sessions.map((session) => session.id)).toEqual([
        "fresh-chat",
      ]);
      expect(sessionApi.getSessionIdentity("fresh-chat").sessionId).toBe(
        "runtime-fresh-chat",
      );
      sessionApi.activateCreatedSession("fresh-chat");
      expect(selected).toHaveBeenCalledExactlyOnceWith("fresh-chat");
    },
  );

  it("rejects late old-A success after new-A success without changing identity or list", async () => {
    const old = deferred<ChatSpec>();
    const create = vi.spyOn(api, "createChat").mockReturnValue(old.promise);
    const selected = vi.fn();
    sessionApi.onSessionCreated = selected;
    const stale = Promise.allSettled([sessionApi.createSession({})]);
    sessionApi.setActiveAgent("B");
    sessionApi.setActiveAgent("A");
    create.mockResolvedValue(createdChat("fresh-chat"));
    const fresh = await sessionApi.createSession({});
    old.resolve(createdChat("stale-chat"));
    expect(await stale).toEqual([
      {
        status: "rejected",
        reason: expect.objectContaining({ name: "AbortError" }),
      },
    ]);
    expect(sessionApi.getSessionIdentity("fresh-chat").sessionId).toBe(
      "runtime-fresh-chat",
    );
    sessionApi.activateCreatedSession("fresh-chat");
    expect(selected).toHaveBeenCalledExactlyOnceWith("fresh-chat");
    create.mockResolvedValue(createdChat("next-chat"));
    const next = await sessionApi.createSession({});
    expect(fresh.session.id).toBe("fresh-chat");
    expect(next.sessions.map((session) => session.id)).toEqual([
      "next-chat",
      "fresh-chat",
    ]);
  });
});

describe("bound session history owner epochs", () => {
  beforeEach(() => {
    sessionApi.resetForTests();
    sessionApi.setActiveAgent("A");
  });

  afterEach(() => {
    vi.restoreAllMocks();
    sessionApi.resetForTests();
  });

  it("suppresses A1's late idle observer after A -> B -> A2 while preserving direct getSession results", async () => {
    const chatId = "11111111-1111-4111-8111-111111111111";
    const pending = deferred<ChatHistory>();
    const history = vi.spyOn(api, "getChat").mockReturnValue(pending.promise);
    const clearLoading = vi.fn();
    const oldObserver = vi.fn((_id, session) => {
      if (session && !session.generating) clearLoading();
    });
    const oldBound = sessionApi.bindToOwner();
    const oldAdapter = createSdkSessionAdapter(oldBound, oldObserver);
    // Use the real SessionApi and adapter; defer only the backend history.
    const boundResult = oldAdapter.api.getSession(chatId);
    const directResult = sessionApi.getSession(chatId);
    expect(history).toHaveBeenCalledTimes(1);

    sessionApi.setActiveAgent("B");
    sessionApi.setActiveAgent("A");
    history.mockResolvedValue({ messages: [], status: "running" });
    const currentObserver = vi.fn();
    const currentAdapter = createSdkSessionAdapter(
      sessionApi.bindToOwner(),
      currentObserver,
    );
    const current = await currentAdapter.api.getSession(chatId);
    expect(current).toMatchObject({ id: chatId, generating: true });
    expect(currentAdapter.isReady(chatId)).toBe(true);
    expect(currentObserver).toHaveBeenCalledExactlyOnceWith(chatId, current);

    pending.resolve({ messages: [], status: "idle" });
    const [staleBound, staleDirect] = await Promise.all([
      boundResult,
      directResult,
    ]);
    expect(oldObserver).not.toHaveBeenCalled();
    expect(clearLoading).not.toHaveBeenCalled();
    expect(staleBound).toBeUndefined();
    expect(oldAdapter.isReady(chatId)).toBe(false);
    expect(staleDirect).toMatchObject({ id: chatId, generating: false });
    expect(currentAdapter.isReady(chatId)).toBe(true);
    expect(currentObserver).toHaveBeenCalledTimes(1);

    // The original pre-call guard must also reject newly invoked stale APIs.
    await expect(oldBound.getSession(chatId)).resolves.toBeUndefined();
    expect(history).toHaveBeenCalledTimes(2);
  });

  it("still delivers current-owner idle history to the observer", async () => {
    const chatId = "22222222-2222-4222-8222-222222222222";
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [],
      status: "idle",
    });
    const observer = vi.fn();
    const adapter = createSdkSessionAdapter(sessionApi.bindToOwner(), observer);
    const session = await adapter.api.getSession(chatId);

    expect(session).toMatchObject({ id: chatId, generating: false });
    expect(observer).toHaveBeenCalledExactlyOnceWith(chatId, session);
    expect(adapter.isReady(chatId)).toBe(true);
  });
});

describe("durable transcript pagination", () => {
  beforeEach(() => {
    sessionApi.resetForTests();
    sessionApi.setActiveAgent("A");
  });

  afterEach(() => {
    vi.restoreAllMocks();
    sessionApi.resetForTests();
  });

  it("keeps an earlier turn reachable when the latest page moves inside the following reply", async () => {
    const id = "00599551-4444-4111-8111-111111111111";
    const turn = (n: number, count: number) =>
      Array.from({ length: count }, (_, ordinal) =>
        msg({
          id: n + "-" + ordinal,
          role: ordinal ? "assistant" : "user",
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "T" + n,
              turn_seq: n,
              ordinal,
            },
          },
        }),
      );
    const a = turn(1, 2),
      b = turn(2, 38),
      c = turn(3, 3);
    vi.spyOn(api, "getChat")
      .mockResolvedValueOnce({
        status: "idle",
        messages: [...a, ...b],
        history: { has_more: false, snapshot: "old" },
      })
      .mockResolvedValueOnce({
        status: "idle",
        messages: [...b.slice(1), ...c],
        history: { has_more: true, next_before: "before-b", snapshot: "new" },
      });
    const load = vi.spyOn(api, "getChatMessages").mockResolvedValueOnce({
      messages: [...a, b[0]],
      has_more: false,
      snapshot: "new",
    });
    await sessionApi.getSession(id);
    const refreshed = await sessionApi.refreshSession(id);
    expect(refreshed).toMatchObject({
      historyPage: { has_more: true, snapshot: "new" },
    });
    expect(sessionApi.showLatestHistory(id)?.[0]?.id).toBe("2-0");
    const older = await sessionApi.loadOlderHistory(id);
    expect(load).toHaveBeenCalledWith(
      id,
      expect.objectContaining({ before: "before-b" }),
    );
    expect(older.messages[0].id).toBe("1-0");
  });

  it.each(["question", "steer", "uncached"])(
    "keeps a completed 41-block reply on a directory return via %s",
    async (target) => {
      const id = "00599551-4444-4111-8111-111111111111";
      const blocks = Array.from({ length: 41 }, (_, i) => ({
        type: "text",
        text: "block-" + i,
      }));
      const part = (ordinal: number, start = 0, end = 1) =>
        msg({
          id: ["question", "answer", "steer", "final"][ordinal],
          role: ordinal % 2 ? "assistant" : "user",
          content:
            ordinal === 3
              ? blocks.slice(start, end)
              : [{ type: "text", text: "message " + ordinal }],
          metadata: {
            qwenpaw_transcript_position: { turn_id: "B", turn_seq: 2, ordinal },
            qwenpaw_turn_state: { status: "completed" },
            after_user_message_id: ordinal === 3 ? "steer" : "question",
            ...(ordinal === 2
              ? { input_kind: "steer", client_message_id: "client" }
              : {}),
            ...(ordinal === 3
              ? {
                  qwenpaw_history_fragment: {
                    content_start: start,
                    content_end: end,
                    content_total: blocks.length,
                  },
                }
              : {}),
          },
        });
      const tail = {
        messages: [part(3, 1, 41)],
        has_more: true,
        next_before: "split",
      };
      const prefix = {
        messages: [part(0), part(1), part(2), part(3)],
        has_more: true,
        next_before: "older",
      };
      vi.spyOn(api, "getChat").mockResolvedValue({
        messages: tail.messages,
        history: tail,
        status: "idle",
      });
      const load = vi
        .spyOn(api, "getChatMessages")
        .mockResolvedValueOnce(prefix)
        .mockResolvedValueOnce({
          messages: [msg({ id: "A" })],
          has_more: false,
        })
        .mockResolvedValueOnce(tail)
        .mockResolvedValueOnce(prefix);
      await sessionApi.getSession(id);
      await sessionApi.loadOlderHistory(id);
      expect(
        getNavigationUsers(sessionApi.showLatestHistory(id)!).map(
          (m) => m.messageId,
        ),
      ).toEqual(["question", "steer"]);
      await sessionApi.loadHistoryAtAnchor(id, "anchor-A", "A");
      const result = await sessionApi.loadHistoryAtAnchor(
        id,
        "anchor-B",
        target,
        undefined,
        "replace",
        true,
      );
      for (const messages of [
        result.messages,
        (await sessionApi.getSession(id)).messages,
      ]) {
        expect(messages[1].cards![0].data.output.at(-1).content).toEqual(
          blocks,
        );
      }
      expect(load.mock.calls.map(([, opts]) => opts?.before)).toEqual(
        target === "uncached"
          ? ["split", "anchor-A", "anchor-B", "split"]
          : ["split", "anchor-A"],
      );
    },
  );

  it("revalidates an identical serialized tail without sacrificing the last complete range on failure", async () => {
    const id = "00599551-4444-4111-8111-111111111111";
    const tool = (output: string) => ({
      type: "data",
      data: { output, score: 1.0 },
    });
    const raw = '{"type":"data","data":{"output":"FAIL","score":1.0}}';
    const split = raw.indexOf("FAIL") + 4;
    const fragment = (start: number, end: number) =>
      msg({
        id: "result",
        role: "tool",
        type: "plugin_call_output",
        content: [],
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "T",
            turn_seq: 1,
            ordinal: 1,
          },
          qwenpaw_history_fragment: {
            content_start: 0,
            content_end: 1,
            content_total: 1,
            serialized_start: start,
            serialized_end: end,
            serialized_total: raw.length,
            serialized_fragment: raw.slice(start, end),
          },
        },
      });
    const old = fragment(0, split);
    const initial = {
      ...old,
      metadata: {
        qwenpaw_transcript_position: { turn_id: "T", turn_seq: 1, ordinal: 1 },
      },
      content: [tool("PASS")],
    };
    vi.spyOn(api, "getChat")
      .mockResolvedValueOnce({ messages: [initial], status: "idle" })
      .mockResolvedValue({
        messages: [fragment(split, raw.length)],
        status: "idle",
        history: { has_more: true, next_before: "prefix" },
      });
    const load = vi
      .spyOn(api, "getChatMessages")
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ messages: [old], has_more: false });
    await sessionApi.getSession(id);
    await expect(sessionApi.refreshSession(id)).rejects.toThrow("offline");
    const content = () =>
      sessionApi.showLatestHistory(id)?.[0].cards?.[0].data.output[0].content;
    expect(content()).toEqual([tool("PASS")]);
    await sessionApi.refreshSession(id);
    expect(load.mock.calls.map(([, options]) => options?.before)).toEqual([
      "prefix",
      "prefix",
    ]);
    expect(content()).toEqual([tool("FAIL")]);
  });

  it.each([false, true])(
    "shares forward-filled question blocks with the newest range (reply=%s)",
    async (reply) => {
      const id = "00599551-4444-4111-8111-111111111111";
      const blocks = Array.from({ length: 41 }, (_, i) => ({
        type: "text",
        text: "block-" + i,
      }));
      const part = (start: number, end: number) =>
        msg({
          id: "b",
          content: blocks.slice(start, end),
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "B",
              turn_seq: 2,
              ordinal: 0,
            },
            qwenpaw_history_fragment: {
              content_start: start,
              content_end: end,
              content_total: 41,
            },
          },
        });
      const tail = {
        messages: [part(1, 41)],
        has_more: true,
        next_before: "prefix",
      };
      const newest = reply
        ? {
            messages: [
              msg({
                id: "answer",
                role: "assistant",
                metadata: {
                  qwenpaw_transcript_position: {
                    turn_id: "B",
                    turn_seq: 2,
                    ordinal: 1,
                  },
                },
              }),
            ],
            has_more: true,
            next_before: "suffix",
          }
        : tail;
      vi.spyOn(api, "getChat").mockResolvedValue({
        status: "idle",
        messages: newest.messages,
        history: newest,
      });
      const load = vi.spyOn(api, "getChatMessages").mockResolvedValueOnce({
        messages: [msg({ id: "a" })],
        has_more: false,
      });
      if (reply) load.mockResolvedValueOnce(newest);
      load.mockResolvedValueOnce(tail).mockResolvedValueOnce({
        messages: [part(0, 1)],
        has_more: true,
        next_before: "older",
      });
      await sessionApi.getSession(id);
      await sessionApi.loadHistoryAtAnchor(id, "anchor", "a");
      for (const boundary of reply ? ["a", "a", "b"] : ["a", "b"]) {
        await sessionApi.loadHistoryAtAnchor(
          id,
          "",
          boundary,
          undefined,
          "append-newer",
        );
      }
      const latest = reply
        ? (await sessionApi.getSession(id)).messages
        : sessionApi.showLatestHistory(id)!;
      expect(latest.map((m) => m.id)).toEqual(
        reply ? ["b", "history-turn:B"] : ["b"],
      );
      expect(
        latest[0].cards![0].data.input[0].content.map(
          (c: { text: string }) => c.text,
        ),
      ).toEqual(blocks.map((c) => c.text));

      load.mockResolvedValueOnce({
        messages: [msg({ id: "a" })],
        has_more: false,
      });
      await sessionApi.loadHistoryAtAnchor(id, "anchor", "a");
      const calls = load.mock.calls.length;
      const back = await sessionApi.loadHistoryAtAnchor(
        id,
        "last",
        "b",
        undefined,
        "replace",
        true,
      );
      expect(back.messages).toEqual(latest);
      expect(back.noMore).toBe(false);
      expect((await sessionApi.getSession(id)).messages).toEqual(latest);
      expect(load).toHaveBeenCalledTimes(calls);
    },
  );

  it.each(["during", "after"])(
    "preserves the first prepend when an idle poll finishes %s the request",
    async (timing) => {
      const id = "00599551-4444-4111-8111-111111111111";
      const part = (ordinal: number) =>
        msg({
          id: "b" + ordinal,
          role: ordinal ? "assistant" : "user",
          content: "part " + ordinal,
          metadata: {
            qwenpaw_transcript_position: { turn_id: "B", turn_seq: 2, ordinal },
            qwenpaw_turn_state: { status: "completed" },
          },
        });
      const snapshot = {
        status: "idle" as const,
        messages: Array.from({ length: 40 }, (_, i) => part(i + 1)),
        history: { has_more: true, next_before: "same", snapshot: "s" },
      };
      vi.spyOn(api, "getChat").mockResolvedValue(snapshot);
      const pending =
        deferred<Awaited<ReturnType<typeof api.getChatMessages>>>();
      const request = vi
        .spyOn(api, "getChatMessages")
        .mockReturnValueOnce(pending.promise);
      await sessionApi.getSession(id);
      const load = sessionApi.loadOlderHistory(id);
      if (timing === "during") await sessionApi.refreshSession(id);
      pending.resolve({ messages: [part(0)], has_more: false, snapshot: "s" });
      expect((await load).pageMessages?.[0]?.id).toBe("b0");
      if (timing === "after") await sessionApi.refreshSession(id);
      const latest = sessionApi.showLatestHistory(id)!;
      expect(latest.map((m) => m.id)).toEqual(["b0", "history-turn:B"]);
      expect(latest[1].cards![0].data.output).toHaveLength(40);
      expect(request).toHaveBeenCalledTimes(1);

      request.mockResolvedValueOnce({
        messages: [msg({ id: "a" })],
        has_more: false,
      });
      await sessionApi.loadHistoryAtAnchor(id, "anchor", "a");
      const back = await sessionApi.loadHistoryAtAnchor(
        id,
        "last",
        "b0",
        undefined,
        "replace",
        true,
      );
      expect(back.messages).toEqual(latest);
      expect(back.noMore).toBe(true);
      expect(sessionApi.showLatestHistory(id)).toEqual(latest);
      expect(request).toHaveBeenCalledTimes(2);
    },
  );

  it.each([
    ...[false, true].flatMap((captureFirst) =>
      ["same", "live", "history"].map((view) => ({ captureFirst, view })),
    ),
    { captureFirst: true, view: "split-first" },
    { captureFirst: true, view: "failed-next" },
    { captureFirst: true, view: "long-second" },
  ])(
    "rejoins a detached reply and restores the latest page (previous SDK owner=$captureFirst, view=$view)",
    async ({ captureFirst, view }) => {
      const raw = (turn: number, ordinal: number) =>
        msg({
          id: "m" + turn + "-" + ordinal,
          role: ordinal ? "assistant" : "user",
          content: [{ type: "text", text: "part " + ordinal }],
          metadata: {
            qwenpaw_client_message_id: "r" + turn,
            qwenpaw_transcript_position: {
              turn_id: "t" + turn,
              turn_seq: turn,
              ordinal,
            },
            qwenpaw_turn_state: {
              status:
                turn === 3 && view === "failed-next" ? "failed" : "completed",
            },
          },
        });
      const first = Array.from(
        { length: view === "split-first" ? 38 : 2 },
        (_, i) => raw(1, i),
      );
      const second = Array.from(
        { length: view === "long-second" ? 78 : 41 },
        (_, i) => raw(2, i),
      );
      const previous = T.convertMessages(
        structuredClone([...first, ...second]),
        false,
      );
      for (const m of previous) {
        m.id = "sdk-" + m.id;
        const data = m.cards![0].data;
        for (const entry of data.input ?? data.output)
          delete entry.metadata.qwenpaw_transcript_position;
      }
      const visit = {};
      for (const i of captureFirst ? [1, 3] : [3]) {
        const writer = previous[i],
          cards = writer.cards;
        writer.cards = [];
        writer.msgStatus = "generating";
        expect(
          captureLiveTurn(
            previous.slice(0, i + 1),
            previous[i - 1].cards![0].data.input[0],
            i === 1 ? "r1" : "r2",
            visit,
          ),
        ).toBeDefined();
        if (i === 1) {
          writer.cards = cards;
          writer.msgStatus = "finished";
        }
      }
      const disconnected = getPendingHistoryWriter(previous, visit);
      const sessionId = "3b13c44e-5555-4555-8555-555555555555";
      const third =
        view === "same"
          ? []
          : view === "failed-next"
          ? [raw(3, 0)]
          : [raw(3, 0), raw(3, 1)];
      const getChat = vi.spyOn(api, "getChat").mockResolvedValue({
        messages: second.slice(-40),
        status: "idle",
        history: { has_more: true, next_before: "question" },
      });
      const older = [...first, ...second, ...third].slice(0, -40);
      vi.spyOn(api, "getChatMessages").mockResolvedValue({
        messages: older.slice(-40),
        has_more: older.length > 40,
        next_before: older.length > 40 ? "first-turn" : null,
      });
      const snapshot = await sessionApi.getSession(sessionId);
      const latest = reconcileHistorySnapshot(
        previous,
        snapshot.messages,
        true,
        disconnected,
      );
      const visible = reconcileHistorySnapshot(
        previous,
        latest,
        true,
        disconnected,
      );
      let live = visible;
      let newerPage;
      if (third.length) {
        getChat.mockResolvedValueOnce({
          messages: [...second, ...third].slice(-40),
          status: "idle",
          history: { has_more: true, next_before: "first-parts" },
        });
        newerPage = (await sessionApi.refreshSession(sessionId))!.messages;
        const next = reconcileHistorySnapshot(
          visible,
          newerPage,
          true,
          disconnected,
        );
        live = reconcileHistorySnapshot(visible, next, true, disconnected);
      }
      const retained = view === "history";
      if (!retained) sessionApi.syncVisibleHistory(sessionId, live);
      const page = (await sessionApi.loadOlderHistory(sessionId)).pageMessages!;
      const merged = T.mergeHistoryMessages(
        page,
        retained ? visible : live,
        "prepend",
      );
      const extra = T.convertMessages(third, true);
      const expected = [
        ...(captureFirst ? previous : page).slice(0, 2),
        ...previous.slice(2),
        ...(retained ? [] : extra),
      ];
      expect(historyAnchorId("history-turn:t2", visible, merged)).toBe(
        previous[3].id,
      );
      expect(
        historyAnchorId("history-turn:t2", visible, [
          ...merged,
          { ...merged[3], id: "ambiguous" },
        ]),
      ).toBe("history-turn:t2");
      expect(merged.map((m) => m.id)).toEqual(expected.map((m) => m.id));
      expect(
        merged[3].cards![0].data.output.map((o: { id: string }) => o.id),
      ).toEqual(second.slice(1).map((o) => o.id));
      expect(merged[3].cards![0].data.status).toBe("completed");
      expect(previous[3].cards).toEqual([]);
      // A different execution, or a writer that has since received data,
      // must keep its SDK slot even if the page has a matching receipt.
      expect(
        sessionApi.confirmDisconnectedHistory(sessionId, visible, merged, {
          ...disconnected!,
          owner: { ...disconnected!.owner },
        }),
      ).toBe(false);
      expect(
        sessionApi.confirmDisconnectedHistory(
          sessionId,
          visible.map((item) =>
            item === previous[3] ? { ...item, cards: merged[3].cards } : item,
          ),
          merged,
          disconnected!,
        ),
      ).toBe(false);
      expect(
        sessionApi.confirmDisconnectedHistory(
          sessionId,
          live,
          merged,
          disconnected!,
        ),
      ).toBe(true);
      const restored = reconcileHistorySnapshot(
        [],
        sessionApi.showLatestHistory(sessionId)!,
        false,
      );
      expect(restored.map((m) => m.id)).toEqual(
        [...expected, ...(retained ? extra : [])].map((m) => m.id),
      );
      expect(restored[3].cards![0].data.output).toHaveLength(second.length - 1);
      if (view === "failed-next")
        expect(restored[5].cards![0].data.status).toBe("failed");
      expect(hasPendingLiveTurn(restored)).toBe(false);
      const refreshed = reconcileHistorySnapshot(
        restored,
        T.convertMessages(second.slice(-40), true),
      );
      expect(refreshed).toHaveLength(1);
      expect(hasPendingLiveTurn(refreshed)).toBe(false);

      expect(
        T.mergeHistoryMessages(page, merged, "prepend").map((m) => m.id),
      ).toEqual(expected.map((m) => m.id));
    },
  );

  it("replaces the SDK placeholder exactly once when a split question fails before the first event", () => {
    const content = Array.from({ length: 41 }, (_, i) => ({
      type: "text",
      text: "part " + i,
    }));
    const sdk = T.convertMessages(
      [
        msg({ id: "reading" }),
        msg({ id: "previous", role: "assistant" }),
        msg({
          id: "sdk",
          content,
          metadata: { qwenpaw_client_message_id: "receipt" },
        }),
        msg({ id: "pending", role: "assistant" }),
      ],
      false,
    );
    const request = sdk[2];
    const placeholder = sdk[3];
    sdk[1].id = "previous";
    placeholder.id = "pending";
    placeholder.cards = [];
    placeholder.msgStatus = "generating";
    const visit = {};
    captureLiveTurn(sdk, request.cards![0].data.input[0], "receipt", visit);
    const writer = getPendingHistoryWriter(sdk, visit);
    expect(writer?.receipt).toBe("receipt");
    const part = (start: number, end: number) =>
      T.convertMessages(
        [
          msg({
            id: "question",
            content: content.slice(start, end),
            metadata: {
              qwenpaw_client_message_id: "receipt",
              qwenpaw_transcript_position: {
                turn_id: "B",
                turn_seq: 2,
                ordinal: 0,
              },
              qwenpaw_history_fragment: {
                content_start: start,
                content_end: end,
                content_total: 41,
              },
              qwenpaw_turn_state: { status: "failed", error: "failed" },
            },
          }),
        ],
        true,
      );
    const latest = reconcileHistorySnapshot(sdk, part(1, 41), true, writer);
    expect(latest.map((m) => m.id)).toEqual(["sdk", "pending"]);
    const view = retainReadingWindow(sdk, latest, {
      id: "reading",
      offsetTop: -80,
    })!.turnRows.flat();
    for (const messages of [
      view,
      T.mergeHistoryMessages(part(0, 1), view, "prepend"),
    ]) {
      expect(messages.map((m) => m.id)).toEqual([
        "reading",
        "previous",
        "sdk",
        "pending",
      ]);
      expect(messages[3].cards![0].data.status).toBe("failed");
    }
  });

  it("keeps a recovered question prefix when returning to a newer turn", async () => {
    const id = "62555555-5555-4555-8555-555555555555";
    const blocks = Array.from({ length: 41 }, (_, i) => ({
      type: "text",
      text: "block-" + i,
    }));
    const question = (start: number, end: number) =>
      msg({
        id: "question",
        role: "user",
        content: blocks.slice(start, end),
        metadata: {
          qwenpaw_client_message_id: "q",
          qwenpaw_transcript_position: {
            turn_id: "b",
            turn_seq: 2,
            ordinal: 0,
          },
          qwenpaw_history_fragment: {
            content_start: start,
            content_end: end,
            content_total: blocks.length,
          },
        },
      });
    const outputs = Array.from({ length: 40 }, (_, i) =>
      msg({
        id: "output-" + i,
        role: "assistant",
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "b",
            turn_seq: 2,
            ordinal: i + 1,
          },
          qwenpaw_turn_state: { status: "completed" },
        },
      }),
    );
    const newer = ["user", "assistant"].map((role, i) =>
      msg({
        id: "c" + i,
        role,
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "c",
            turn_seq: 3,
            ordinal: i,
          },
        },
      }),
    );
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [...outputs.slice(2), ...newer],
      status: "idle",
      history: { has_more: true, next_before: "outputs" },
    });
    vi.spyOn(api, "getChatMessages")
      .mockResolvedValueOnce({
        messages: outputs.slice(0, 2),
        has_more: true,
        next_before: "suffix",
      })
      .mockResolvedValueOnce({
        messages: [question(1, 41)],
        has_more: true,
        next_before: "prefix",
      })
      .mockResolvedValueOnce({ messages: [question(0, 1)], has_more: false });
    const snapshot = await sessionApi.getSession(id);
    const newest = snapshot.messages;
    const sdk = T.convertMessages(
      [
        msg({ id: "local", content: blocks }),
        msg({ id: "loading", role: "assistant" }),
      ],
      false,
    );
    sdk[1].cards = [];
    sdk[1].msgStatus = "generating";
    const visit = {};
    captureLiveTurn(sdk, sdk[0].cards![0].data.input[0], "q", visit);
    const writer = getPendingHistoryWriter(sdk, visit)!;
    let view = reconcileHistorySnapshot(
      sdk,
      T.convertMessages(outputs, true),
      true,
      writer,
    );
    const live = reconcileHistorySnapshot(view, newest, true, writer);
    for (const cursor of ["outputs", "suffix"]) {
      const page = await sessionApi.loadOlderHistory(
        id,
        undefined,
        false,
        undefined,
        cursor,
      );
      view = T.mergeHistoryMessages(page.pageMessages!, view, "prepend");
    }
    expect(sessionApi.confirmDisconnectedHistory(id, live, view, writer)).toBe(
      true,
    );
    expect(view[0].cards![0].data.input[0].content).toHaveLength(40);
    await sessionApi.loadOlderHistory(
      id,
      undefined,
      false,
      undefined,
      "prefix",
    );
    const latest = sessionApi.showLatestHistory(id)!;
    expect(latest.map((m) => m.id)).toEqual([
      ...sdk.map((m) => m.id),
      "c0",
      "history-turn:c",
    ]);
    expect(
      latest[0].cards![0].data.input[0].content.map(
        (item: { text: string }) => item.text,
      ),
    ).toEqual(blocks.map((item) => item.text));
    expect(latest[1].cards![0].data.output).toHaveLength(40);
    expect(hasPendingLiveTurn(latest)).toBe(false);
  });

  it("loads the complete user index and jumps through an opaque anchor", async () => {
    const chatId = "77777777-7777-4777-8777-777777777777";
    const getUserMessages = vi
      .spyOn(api, "getChatUserMessages")
      .mockResolvedValueOnce({
        items: [
          {
            message_id: "user-3",
            preview: "three",
            created_at: "2026-10-23T03:00:00Z",
            anchor: "anchor-3",
          },
        ],
        has_more: true,
        next_before: "index-cursor",
      })
      .mockResolvedValueOnce({
        items: [
          {
            message_id: "user-1",
            preview: "one",
            created_at: "2026-10-23T01:00:00Z",
            anchor: "anchor-1",
          },
          {
            message_id: "user-2",
            preview: "two",
            created_at: "2026-10-23T02:00:00Z",
            anchor: "anchor-2",
          },
        ],
        has_more: false,
        next_before: null,
      });
    const getMessages = vi.spyOn(api, "getChatMessages").mockResolvedValue({
      messages: [msg({ id: "user-1", content: "one" })],
      has_more: false,
      next_before: null,
    });

    const firstIndexPage = await sessionApi.loadUserMessageIndexPage(chatId);
    expect(getUserMessages).toHaveBeenCalledTimes(1);
    expect(firstIndexPage.items.map((item) => item.messageId)).toEqual([
      "user-3",
    ]);
    const olderIndexPage = await sessionApi.loadUserMessageIndexPage(
      chatId,
      firstIndexPage.before,
    );
    const index = [...olderIndexPage.items, ...firstIndexPage.items];
    const target = await sessionApi.loadHistoryAtAnchor(
      chatId,
      "anchor-1",
      "user-1",
    );

    expect(index.map((item) => item.messageId)).toEqual([
      "user-1",
      "user-2",
      "user-3",
    ]);
    expect(getUserMessages).toHaveBeenNthCalledWith(2, chatId, {
      before: "index-cursor",
      limit: 50,
      signal: undefined,
      include_app_owned: false,
    });
    expect(getMessages).toHaveBeenCalledWith(chatId, {
      before: "anchor-1",
      limit: 5,
      signal: undefined,
      include_app_owned: false,
    });
    expect(target.messages[0]).toMatchObject({
      id: "user-1",
      role: "user",
    });
  });

  it("keeps an anchor opened while a latest refresh is in flight", async () => {
    const chatId = "66666666-6666-4666-8666-666666666666";
    const refresh = deferred<ChatHistory>();
    vi.spyOn(api, "getChat")
      .mockResolvedValueOnce({
        messages: [msg({ id: "latest-before" })],
        status: "idle",
        history: { has_more: true, next_before: "before-refresh" },
      })
      .mockReturnValueOnce(refresh.promise);
    vi.spyOn(api, "getChatMessages").mockResolvedValue({
      messages: [msg({ id: "old-user" })],
      has_more: true,
      next_before: "old-cursor",
    });

    await sessionApi.getSession(chatId);
    const pendingRefresh = sessionApi.refreshSession(chatId);
    await sessionApi.loadHistoryAtAnchor(chatId, "old-anchor", "old-user");
    refresh.resolve({
      messages: [msg({ id: "latest-after" })],
      status: "idle",
      history: { has_more: true, next_before: "after-refresh" },
    });
    await pendingRefresh;

    expect(sessionApi.isBrowsingHistory(chatId)).toBe(true);
    expect(
      sessionApi.showLatestHistory(chatId)?.map((message) => message.id),
    ).toEqual(["latest-after"]);
  });

  it.each([2, 3])(
    "restores a serialized user attachment across %i pages",
    (count) => {
      const image = {
        type: "image",
        image_url: "data:image/png;base64," + "a".repeat(2200000),
      };
      const raw = JSON.stringify(image);
      const pages = Array.from({ length: count }, (_, i) => {
        const start = Math.floor((i * raw.length) / count);
        const end = Math.floor(((i + 1) * raw.length) / count);
        return T.convertMessages(
          [
            msg({
              id: "question",
              content: [],
              metadata: {
                qwenpaw_transcript_position: {
                  turn_id: "turn",
                  turn_seq: 1,
                  ordinal: 0,
                },
                qwenpaw_history_fragment: {
                  content_start: 0,
                  content_end: 1,
                  content_total: 1,
                  serialized_start: start,
                  serialized_end: end,
                  serialized_total: raw.length,
                  serialized_fragment: raw.slice(start, end),
                },
              },
            }),
          ],
          true,
        );
      });
      const merged = pages.reduceRight((newer, older) =>
        T.mergeHistoryMessages(older, newer),
      );
      const parts = merged[0].cards![0].data.input[0].content;
      expect(parts).toHaveLength(1);
      expect(parts[0].type).toBe("image");
      expect(parts[0].image_url === image.image_url).toBe(true);
      expect(parts[0].status).toBe("created");
    },
  );

  it.each(["text", "blocks", "attachment"])(
    "follows the fragment cursor when the last user changes from A to B (%s)",
    async (kind) => {
      const chatId = "a1111111-1111-4111-8111-111111111111";
      const user = (
        id: string,
        turn: number,
        content: unknown,
        fragment?: object,
      ) =>
        msg({
          id,
          content,
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: id,
              turn_seq: turn,
              ordinal: 0,
            },
            qwenpaw_history_fragment: fragment,
          },
        });
      const image = { type: "image", image_url: "data:image/png;base64,QUJD" };
      const raw = kind === "attachment" ? JSON.stringify(image) : "abcdefghi";
      const text = (text: string) => ({ type: "text", text });
      const page = (i: number) => {
        const start = Math.floor((i * raw.length) / 3);
        const end = Math.floor(((i + 1) * raw.length) / 3);
        const part = raw.slice(start, end);
        const block = kind === "blocks";
        return {
          messages: [
            user("B", 2, kind === "attachment" ? [] : [text(part)], {
              content_start: block ? i : 0,
              content_end: block ? i + 1 : 1,
              content_total: block ? 3 : 1,
              ...(block
                ? {}
                : kind === "text"
                ? {
                    text_start: start,
                    text_end: end,
                    text_total: raw.length,
                    text_content_index: 0,
                  }
                : {
                    serialized_start: start,
                    serialized_end: end,
                    serialized_total: raw.length,
                    serialized_fragment: part,
                  }),
            }),
          ],
          has_more: true,
          next_before: i ? "prefix-" + i : "older-turn",
        };
      };
      const fetchPage = vi
        .spyOn(api, "getChatMessages")
        .mockResolvedValueOnce({
          messages: [user("A", 1, "first")],
          has_more: false,
        })
        .mockResolvedValueOnce(page(2))
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValueOnce(page(1))
        .mockResolvedValueOnce(page(0))
        .mockResolvedValueOnce({
          messages: [user("C", 3, "last")],
          has_more: false,
        });
      let { messages } = await sessionApi.loadHistoryAtAnchor(
        chatId,
        "anchor",
        "A",
      );
      const advance = async () => {
        const id = historyPagingId(
          [...messages].reverse().find((m) => m.role === "user"),
        );
        const next = await sessionApi.loadHistoryAtAnchor(
          chatId,
          "",
          id,
          undefined,
          "append-newer",
        );
        messages = T.mergeHistoryMessages(messages, next.messages);
      };
      await advance();
      await expect(advance()).rejects.toThrow("offline");
      await advance();
      await advance();
      await advance();
      expect(
        fetchPage.mock.calls
          .slice(1)
          .map(([, opts]) => [opts?.after_message_id, opts?.before]),
      ).toEqual([
        ["A", undefined],
        [undefined, "prefix-2"],
        [undefined, "prefix-2"],
        [undefined, "prefix-1"],
        ["B", undefined],
      ]);
      expect(messages.map((m) => m.id)).toEqual(["A", "B", "C"]);
      const content = messages[1].cards![0].data.input[0].content;
      expect(content).toMatchObject(
        kind === "attachment"
          ? [image]
          : kind === "blocks"
          ? [text("abc"), text("def"), text("ghi")]
          : [text(raw)],
      );
    },
  );

  it.each(["text", "block"])(
    "reverses direction before the next %s reply is complete",
    async (kind) => {
      const id = "44444444-4444-4444-8444-444444444444";
      const position = (turn_seq: number, ordinal: number) => ({
        turn_seq,
        ordinal,
        turn_id: "t" + turn_seq,
      });
      const question = (i: number) =>
        msg({
          id: "q" + i,
          metadata: { qwenpaw_transcript_position: position(i, 0) },
        });
      const fragment = (part: number) =>
        msg({
          id: "a22",
          role: "assistant",
          content: [{ type: "text", text: part ? "tail" : "head" }],
          metadata: {
            qwenpaw_transcript_position: position(22, 1),
            qwenpaw_history_fragment:
              kind === "text"
                ? {
                    content_start: 0,
                    content_end: 1,
                    content_total: 1,
                    text_content_index: 0,
                    text_start: part * 4,
                    text_end: part * 4 + 4,
                    text_total: 8,
                  }
                : {
                    content_start: part,
                    content_end: part + 1,
                    content_total: 2,
                  },
          },
        });
      const req = vi.spyOn(api, "getChatMessages");
      for (let i = 1; i <= 21; i++)
        req.mockResolvedValueOnce({ messages: [question(i)], has_more: false });
      req
        .mockResolvedValueOnce({
          messages: [fragment(1)],
          has_more: true,
          next_before: "f22",
        })
        .mockResolvedValueOnce({ messages: [question(1)], has_more: false })
        .mockResolvedValueOnce({
          messages: [question(22), fragment(0)],
          has_more: true,
          next_before: "previous",
        });
      let rows = splitHistoryMessagesIntoTurnRows(
        (await sessionApi.loadHistoryAtAnchor(id, "anchor", "q1")).messages,
      );
      for (let i = 1; i <= 21; i++) {
        const { messages } = await sessionApi.loadHistoryAtAnchor(
          id,
          "",
          "q" + i,
          undefined,
          "append-newer",
        );
        rows = boundHistoryRows(
          splitHistoryMessagesIntoTurnRows(
            T.mergeHistoryMessages(rows.flat(), messages),
          ),
          "newest",
          2,
        );
      }
      expect(rows[0][0].id).toBe("q2");
      const before = historyPagingId(olderBoundary(rows));
      const older = await sessionApi.loadOlderHistory(
        id,
        undefined,
        false,
        before,
      );
      expect(older.messages[0]?.id).toBe("q1");
      expect(req).toHaveBeenLastCalledWith(
        id,
        expect.objectContaining({ before_message_id: "q2" }),
      );
      const continuation = await sessionApi.loadHistoryAtAnchor(
        id,
        "",
        "q21",
        undefined,
        "append-newer",
      );
      expect(req).toHaveBeenLastCalledWith(
        id,
        expect.objectContaining({ before: "f22" }),
      );
      const joined = T.mergeHistoryMessages(rows.flat(), continuation.messages);
      expect(
        joined[joined.length - 1]?.cards?.[0]?.data?.output[0].content
          .map((c: { text: string }) => c.text)
          .join(""),
      ).toBe("headtail");
    },
  );

  it("pages forward past turns without a user message", async () => {
    const chatId = "66666666-6666-4666-8666-666666666666";
    const page = (id: string, role: "user" | "assistant") => ({
      messages: [msg({ id, role })],
      has_more: false,
      next_before: null,
    });
    const getMessages = vi
      .spyOn(api, "getChatMessages")
      .mockResolvedValueOnce(page("said-1", "assistant"))
      .mockResolvedValueOnce(page("said-2", "assistant"))
      .mockResolvedValueOnce(page("user-2", "user"))
      .mockResolvedValueOnce(page("said-3", "assistant"));
    // The caller only knows the last user message that it has.
    for (const last of ["user-1", "user-1", "user-1", "user-2"])
      await sessionApi.loadHistoryAtAnchor(
        chatId,
        "",
        last,
        undefined,
        "append-newer",
      );
    expect(
      getMessages.mock.calls.map(([, query]) => query?.after_message_id),
    ).toEqual(["user-1", "said-1", "said-2", "user-2"]);
  });

  // The anchor of a question ends at its own turn. Turns that a voice
  // handoff started come after it and have no directory entry.
  it.each([
    ["one turn after it", ["said-1"], false],
    ["several turns after it", ["said-1", "said-2"], false],
    ["nothing after it", [], false],
    ["the newest page holding it", ["said-1"], true],
  ])("jumps to the last question with %s", async (_name, later, cached) => {
    const chatId = "68686868-6868-4868-8868-686868686868";
    const turns = [["user-1", "answer"], ...later.map((id) => [id])];
    const page = (ids: string[] = []) => ({
      messages: ids.map((id) => {
        const turn = turns.findIndex((items) => items.includes(id));
        return msg({
          id,
          role: id === "user-1" ? "user" : "assistant",
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: `turn-${turn}`,
              turn_seq: turn + 1,
              ordinal: turns[turn].indexOf(id),
            },
          },
        });
      }),
      has_more: false,
      next_before: null,
    });
    const newest = cached ? turns.flat() : turns.flat().slice(-1);
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: page(newest).messages,
      status: "idle",
      history: { has_more: !cached, next_before: cached ? null : "older" },
    });
    const request = vi
      .spyOn(api, "getChatMessages")
      .mockImplementation(async (_id, { before, after_message_id } = {}) =>
        before
          ? page(turns[0])
          : page(
              turns[
                turns.findIndex((turn) => turn.includes(after_message_id!)) + 1
              ],
            ),
      );
    const stored = (rows: { cards?: { data?: unknown }[] }[] | null) =>
      (rows ?? []).flatMap((row) => {
        const { input, output } = row.cards![0].data as Record<
          string,
          { id: string }[] | undefined
        >;
        return (input ?? output ?? []).map((item) => item.id);
      });
    await sessionApi.getSession(chatId);

    // The directory names its last entry. That says nothing of the end.
    const rows = stored(
      (
        await sessionApi.loadHistoryAtAnchor(
          chatId,
          "anchor",
          "user-1",
          undefined,
          "replace",
          true,
        )
      ).messages,
    );
    expect(sessionApi.isBrowsingHistory(chatId)).toBe(!cached);
    for (let more = !cached; more; ) {
      const { messages } = await sessionApi.loadHistoryAtAnchor(
        chatId,
        "",
        "user-1",
        undefined,
        "append-newer",
      );
      rows.push(...stored(messages));
      more = messages.length > 0;
    }

    expect(rows).toEqual(turns.flat());
    expect(
      request.mock.calls.map(
        ([, query]) => query?.before ?? query?.after_message_id,
      ),
    ).toEqual(cached ? [] : ["anchor", "user-1", ...later]);
    expect(stored(sessionApi.showLatestHistory(chatId))).toEqual(newest);
  });

  // A voice handoff starts a turn whose input was stored before it. The
  // store reads one turn here, newest messages first, two to a page.
  it.each([
    ["stored from ordinal 0", [0, 1, 2, 3, 4], false],
    ["whose ordinal 0 was reserved and never stored", [1, 2, 3, 4, 5], false],
    ["whose first message is split", ["head", "tail", 1, 2, 3], false],
    ["the last one, split, stored from ordinal 1", ["head", "tail", 2], true],
  ])(
    "pages forward through a long turn without a user message, %s",
    async (_name, second, last) => {
      const chatId = "77777777-7777-4777-8777-777777777777";
      // A split message has the ordinal before the first whole one.
      const whole = second.find((part) => typeof part === "number") as number;
      const stored = (turn: number, part: number | string, role: string) => {
        const ordinal = typeof part === "number" ? part : whole - 1;
        const slice = { head: 0, tail: 1 }[part];
        return msg({
          id: `${role}-${turn}-${ordinal}`,
          role,
          content: [{ type: "text", text: `${part}` }],
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: `turn-${turn}`,
              turn_seq: turn,
              ordinal,
            },
            ...(slice === undefined
              ? {}
              : {
                  qwenpaw_history_fragment: {
                    content_start: slice,
                    content_end: slice + 1,
                    content_total: 2,
                  },
                }),
          },
        });
      };
      type Raw = ReturnType<typeof stored>;
      const turns = [
        [stored(0, 0, "user"), stored(0, 1, "assistant")],
        second.map((part) => stored(1, part, "assistant")),
        ...(last ? [] : [[stored(2, 0, "user"), stored(2, 1, "assistant")]]),
      ];
      const place = (item: Raw) => {
        const { qwenpaw_transcript_position: at, qwenpaw_history_fragment } =
          item.metadata as unknown as Record<string, Record<string, number>>;
        return [at.ordinal, qwenpaw_history_fragment?.content_start ?? 0];
      };
      const page = (turn: number, items: Raw[], older: boolean) => {
        const messages = items.slice(-2);
        const has_more = older || messages.length < items.length;
        const next_before = has_more
          ? [turn, ...place(messages[0])].join(":")
          : null;
        return { messages, has_more, next_before };
      };
      const empty = { messages: [], has_more: false, next_before: null };
      const request = vi
        .spyOn(api, "getChatMessages")
        .mockImplementation(async (_id, query = {}) => {
          const { before, after_message_id: after } = query;
          if (after) {
            const turn =
              turns.findIndex((items) => items.some((m) => m.id === after)) + 1;
            return turns[turn] ? page(turn, turns[turn], false) : empty;
          }
          if (before === "anchor") return page(0, turns[0], false);
          const [turn, ordinal, slice] = before!.split(":").map(Number);
          // At the first position of a turn the store reads the turn
          // before it. It picks the turn before it filters its messages.
          if (!ordinal && !slice)
            return turn ? page(turn - 1, turns[turn - 1], turn > 1) : empty;
          const items = turns[turn].filter((item) => {
            const [at, start] = place(item);
            return at < ordinal || (at === ordinal && start < slice);
          });
          return items.length ? page(turn, items, turn > 0) : empty;
        });

      let rows = (await sessionApi.loadHistoryAtAnchor(chatId, "anchor", "x"))
        .messages;
      let steps = 0;
      let filling: boolean | undefined;
      for (; steps < 10; steps++) {
        const user = [...rows].reverse().find((item) => item.role === "user");
        const { messages, pendingForwardFill } =
          await sessionApi.loadHistoryAtAnchor(
            chatId,
            "",
            historyPagingId(user),
            undefined,
            "append-newer",
          );
        if (!messages.length) break;
        filling = pendingForwardFill;
        rows = T.mergeHistoryMessages(rows, messages);
      }

      const parts = rows.flatMap((row) => {
        const { input, output } = row.cards![0].data as Record<
          "input" | "output",
          { id: string; content: { text: string }[] }[] | undefined
        >;
        return (input ?? output ?? []).map(({ id, content }) => ({
          id,
          text: content.map((block) => block.text).join(""),
        }));
      });
      const split = typeof second[0] === "string";
      expect(parts.map((part) => part.id)).toEqual([
        "user-0-0",
        "assistant-0-1",
        ...new Set(turns[1].map((item) => item.id)),
        ...(last ? [] : ["user-2-0", "assistant-2-1"]),
      ]);
      if (split) expect(parts[2].text).toBe("headtail");
      // Three pages of the long turn, the turn after it, and the end.
      // The last turn has two pages, and the end comes right after them.
      expect(steps).toBe(last ? 2 : 4);
      // The end is an empty page. The one before it may have asked for more.
      expect(Boolean(filling)).toBe(last);
      const asked = request.mock.calls.map(
        ([, query]) => query?.before ?? query?.after_message_id,
      );
      expect(new Set(asked).size).toBe(asked.length);
    },
  );

  it("continues a split user message and stops at its beginning", async () => {
    const chatId = "44444444-4444-4444-8444-444444444444";
    const fragment = (contentStart: number) =>
      msg({
        id: "target-user",
        metadata: {
          qwenpaw_history_fragment: {
            content_start: contentStart,
            content_end: contentStart + 1,
            content_total: 3,
          },
        },
      });
    const getMessages = vi
      .spyOn(api, "getChatMessages")
      .mockResolvedValueOnce({
        messages: [fragment(1)],
        has_more: true,
        next_before: "user-fragment-cursor",
      })
      .mockResolvedValueOnce({
        messages: [fragment(0)],
        has_more: true,
        next_before: "older-turn-cursor",
      })
      .mockResolvedValueOnce({
        messages: [fragment(1)],
        has_more: true,
        next_before: "user-fragment-cursor",
      });

    await sessionApi.loadHistoryAtAnchor(
      chatId,
      "target-anchor",
      "target-user",
      undefined,
      "append-newer",
    );
    await sessionApi.loadHistoryAtAnchor(
      chatId,
      "target-anchor",
      "target-user",
      undefined,
      "append-newer",
    );
    expect(getMessages).toHaveBeenNthCalledWith(2, chatId, {
      before: "user-fragment-cursor",
      limit: 1,
      signal: undefined,
      include_app_owned: false,
    });

    await sessionApi.loadHistoryAtAnchor(
      chatId,
      "target-anchor",
      "target-user",
      undefined,
      "append-newer",
    );
    expect(getMessages).toHaveBeenNthCalledWith(3, chatId, {
      after_message_id: "target-user",
      limit: 1,
      signal: undefined,
      include_app_owned: false,
    });
  });

  it.each([
    ["text", { text_start: 4, text_end: 8, text_total: 8 }],
    [
      "serialized content",
      { serialized_start: 4, serialized_end: 8, serialized_total: 8 },
    ],
  ])("continues a user fragment split inside %s", async (_kind, offset) => {
    const chatId = "55555555-5555-4555-8555-555555555555";
    const suffix = {
      messages: [
        msg({
          id: "target-user",
          metadata: {
            qwenpaw_history_fragment: {
              content_start: 0,
              content_end: 1,
              content_total: 1,
              ...offset,
            },
          },
        }),
      ],
      has_more: true,
      next_before: "nested-fragment-cursor",
    };
    const getMessages = vi
      .spyOn(api, "getChatMessages")
      .mockResolvedValueOnce(suffix)
      .mockResolvedValueOnce(suffix)
      .mockResolvedValueOnce({
        messages: [msg({ id: "target-user" })],
        has_more: false,
      });
    const next = () =>
      sessionApi.loadHistoryAtAnchor(
        chatId,
        "target-anchor",
        "target-user",
        undefined,
        "append-newer",
      );
    await next();
    await expect(next()).rejects.toThrow("cursor");
    await next();
    expect(getMessages).toHaveBeenNthCalledWith(
      3,
      chatId,
      expect.objectContaining({ before: "nested-fragment-cursor" }),
    );

    expect(getMessages).toHaveBeenNthCalledWith(2, chatId, {
      before: "nested-fragment-cursor",
      limit: 1,
      signal: undefined,
      include_app_owned: false,
    });
  });

  it("retries a stalled forward tool cursor without consuming the older boundary", async () => {
    const id = "55555555-5555-4555-8555-555555555555";
    const raw = JSON.stringify({ type: "data", data: { output: "FAIL" } });
    const fragment = (start: number, end: number) =>
      msg({
        id: "tool",
        role: "tool",
        type: "plugin_call_output",
        content: [],
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "tool-turn",
            turn_seq: 2,
            ordinal: 1,
          },
          qwenpaw_history_fragment: {
            content_start: 0,
            content_end: 1,
            content_total: 1,
            serialized_start: start,
            serialized_end: end,
            serialized_total: raw.length,
            serialized_fragment: raw.slice(start, end),
          },
        },
      });
    const tail = {
      messages: [fragment(10, raw.length)],
      has_more: true,
      next_before: "prefix",
    };
    const request = vi
      .spyOn(api, "getChatMessages")
      .mockResolvedValueOnce({
        messages: [msg({ id: "q1", content: "before" })],
        has_more: true,
        next_before: "older",
      })
      .mockResolvedValueOnce(tail)
      .mockResolvedValueOnce(tail)
      .mockResolvedValueOnce({
        messages: [msg({ id: "q2", content: "?" }), fragment(0, 10)],
        has_more: false,
      })
      .mockResolvedValueOnce({ messages: [], has_more: false });
    await sessionApi.loadHistoryAtAnchor(id, "anchor", "q1");
    const next = () =>
      sessionApi.loadHistoryAtAnchor(id, "", "q1", undefined, "append-newer");
    const suffix = await next();
    await expect(next()).rejects.toThrow("cursor");
    const prefix = await next();
    const merged = T.mergeHistoryMessages(suffix.messages, prefix.messages);
    expect(merged[1].cards?.[0]?.data?.output[0].content).toEqual([
      JSON.parse(raw),
    ]);
    await sessionApi.loadOlderHistory(id);
    expect(
      request.mock.calls.map(
        ([, opts]) => opts?.before ?? opts?.after_message_id,
      ),
    ).toEqual(["anchor", "q1", "prefix", "prefix", "older"]);
  });

  it("loads bidirectional anchor context without skips or duplicate pages", async () => {
    const chatId = "44444444-4444-4444-8444-444444444444";
    const getMessages = vi
      .spyOn(api, "getChatMessages")
      .mockResolvedValueOnce({
        messages: [msg({ id: "assistant-fragment", content: "tail" })],
        has_more: true,
        next_before: "fragment-cursor",
      })
      .mockResolvedValueOnce({
        messages: [msg({ id: "target-user", content: "target" })],
        has_more: true,
        next_before: "older-cursor",
      });

    const target = await sessionApi.loadHistoryAtAnchor(
      chatId,
      "target-anchor",
      "target-user",
    );

    expect(getMessages).toHaveBeenCalledTimes(1);
    expect(target.messages.map((message) => message.id)).toEqual([
      "assistant-fragment",
    ]);
    const resumed = await sessionApi.loadOlderHistory(chatId);
    expect(getMessages).toHaveBeenCalledTimes(2);
    expect(getMessages).toHaveBeenNthCalledWith(2, chatId, {
      before: "fragment-cursor",
      limit: 5,
      signal: undefined,
      include_app_owned: false,
    });
    expect(resumed.messages.map((message) => message.id)).toEqual([
      "target-user",
      "assistant-fragment",
    ]);
    expect(target.noMore).toBe(false);

    getMessages.mockReset();
    getMessages
      .mockResolvedValueOnce({
        messages: [msg({ id: "user-8", content: "eight" })],
        has_more: true,
        next_before: "before-4",
      })
      .mockResolvedValueOnce({
        messages: [msg({ id: "user-13", content: "thirteen" })],
        has_more: true,
        next_before: "before-9",
      })
      .mockResolvedValueOnce({
        messages: [msg({ id: "user-1", content: "one" })],
        has_more: false,
        next_before: null,
      });
    await sessionApi.loadHistoryAtAnchor(chatId, "anchor-8", "user-8");
    await sessionApi.loadHistoryAtAnchor(
      chatId,
      "anchor-13",
      "user-13",
      undefined,
      "append-newer",
    );
    const older = await sessionApi.loadOlderHistory(chatId);
    expect(getMessages).toHaveBeenLastCalledWith(
      chatId,
      expect.objectContaining({ before: "before-4" }),
    );
    expect(older.messages.some((item) => item.id === "user-1")).toBe(true);

    const latestChatId = "33333333-3333-4333-8333-333333333333";
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [msg({ id: "latest-user", content: "latest" })],
      status: "idle",
      history: { has_more: true, next_before: "latest-cursor" },
    });
    getMessages.mockReset();
    getMessages.mockResolvedValue({
      messages: [msg({ id: "old-user", content: "old" })],
      has_more: false,
      next_before: null,
    });
    await sessionApi.getSession(latestChatId);
    await sessionApi.loadHistoryAtAnchor(latestChatId, "anchor-1", "old-user");
    await sessionApi.loadHistoryAtAnchor(latestChatId, "anchor-2", "old-user");
    expect(
      sessionApi.showLatestHistory(latestChatId)?.map((item) => item.id),
    ).toEqual(["latest-user"]);
    const exhausted = await sessionApi.loadOlderHistory(latestChatId);
    expect(getMessages).toHaveBeenLastCalledWith(
      latestChatId,
      expect.objectContaining({ before: "latest-cursor" }),
    );
    expect(exhausted.noMore).toBe(true);
    const calls = getMessages.mock.calls.length;
    expect(await sessionApi.loadOlderHistory(latestChatId)).toEqual({
      messages: [],
      noMore: true,
    });
    expect(getMessages).toHaveBeenCalledTimes(calls);
  });

  it("publishes a split assistant immediately and fetches its prefix separately", async () => {
    const chatId = "33333333-3333-4333-8333-333333333333";
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [msg({ id: "latest", content: "latest" })],
      status: "idle",
      history: { has_more: true, next_before: "start" },
    });
    const tail = deferred<Awaited<ReturnType<typeof api.getChatMessages>>>();
    const getMessages = vi
      .spyOn(api, "getChatMessages")
      .mockResolvedValueOnce({
        messages: [
          msg({ id: "assistant-tail", role: "assistant", content: "tail" }),
        ],
        has_more: true,
        next_before: "middle",
      })
      .mockReturnValueOnce(tail.promise);
    await sessionApi.getSession(chatId);
    const published = vi.fn();
    await sessionApi.loadOlderHistory(chatId).then(published);
    expect(getMessages).toHaveBeenCalledTimes(1);
    expect(published).toHaveBeenCalledOnce();
    const load = sessionApi.loadOlderHistory(chatId);
    await vi.waitFor(() => expect(getMessages).toHaveBeenCalledTimes(2));
    expect(getMessages).toHaveBeenLastCalledWith(
      chatId,
      expect.objectContaining({
        before: "middle",
        limit: 5,
      }),
    );
    tail.resolve({
      messages: [msg({ id: "older-user", content: "question" })],
      has_more: true,
      next_before: "previous-turn",
    });
    const resumed = await load;
    expect(resumed.messages.map((item) => item.id)).toEqual([
      "older-user",
      expect.any(String),
    ]);
    const data = resumed.messages[1].cards?.[0].data as {
      output: { id: string }[];
    };
    expect(data.output[0].id).toBe("assistant-tail");
  });

  it("does not commit a staged partial page when it is canceled", async () => {
    const chatId = "33333333-3333-4333-8333-333333333333";
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [msg({ id: "latest", content: "latest" })],
      status: "idle",
      history: { has_more: true, next_before: "start" },
    });
    const controller = new AbortController();
    const getMessages = vi
      .spyOn(api, "getChatMessages")
      .mockImplementationOnce(async () => {
        controller.abort();
        return {
          messages: [msg({ id: "tail", role: "assistant", content: "tail" })],
          has_more: true,
          next_before: "middle",
        };
      });
    await sessionApi.getSession(chatId);
    await expect(
      sessionApi.loadOlderHistory(chatId, controller.signal),
    ).rejects.toMatchObject({ name: "AbortError" });
    getMessages.mockResolvedValueOnce({ messages: [], has_more: false });
    await sessionApi.loadOlderHistory(chatId);
    expect(getMessages).toHaveBeenLastCalledWith(
      chatId,
      expect.objectContaining({ before: "start" }),
    );
  });

  it("keeps only adjacent pages in the SDK history window", async () => {
    const chatId = "55555555-5555-4555-8555-555555555555";
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [
        msg({ id: "new-user-1", content: "new 1" }),
        msg({ id: "new-user-2", content: "new 2" }),
      ],
      status: "idle",
      history: {
        has_more: true,
        next_before: "3:0",
      },
    });
    const getMessages = vi
      .spyOn(api, "getChatMessages")
      .mockResolvedValueOnce({
        messages: [
          msg({ id: "middle-user-1", content: "middle 1" }),
          msg({ id: "middle-user-2", content: "middle 2" }),
        ],
        has_more: true,
        next_before: "2:0",
      })
      .mockResolvedValueOnce({
        messages: [
          msg({ id: "old-user-1", content: "old 1" }),
          msg({ id: "old-user-2", content: "old 2" }),
        ],
        has_more: false,
        next_before: null,
      });

    await sessionApi.getSession(chatId);
    const middle = await sessionApi.loadOlderHistory(chatId);
    const oldest = await sessionApi.loadOlderHistory(chatId);

    expect(middle.messages.map((message) => message.id)).toEqual([
      "middle-user-1",
      "middle-user-2",
      "new-user-1",
    ]);
    expect(oldest.messages.map((message) => message.id)).toEqual([
      "old-user-1",
      "old-user-2",
      "middle-user-1",
    ]);
    expect(getMessages).toHaveBeenCalledTimes(2);
  });

  it.each([null, "prefix"])(
    "rejects a stalled retained cursor %s and retries the same boundary",
    async (next_before) => {
      const id = "45454545-4444-4444-8444-444444444444";
      const fetchPage = vi
        .spyOn(api, "getChatMessages")
        .mockResolvedValueOnce({
          messages: [msg({ role: "assistant" })],
          has_more: true,
          next_before,
        })
        .mockResolvedValueOnce({
          messages: [msg({ id: "question" })],
          has_more: false,
        });
      const load = () =>
        sessionApi.loadOlderHistory(id, undefined, false, undefined, "prefix");
      await expect(load()).rejects.toThrow("cursor");
      expect((await load()).noMore).toBe(true);
      expect(
        fetchPage.mock.calls.map(([, options]) => options?.before),
      ).toEqual(["prefix", "prefix"]);
    },
  );

  it("stays on the latest page while older turns only extend it", async () => {
    const chatId = "56565656-5656-4565-8565-565656565656";
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [msg({ id: "turn-3", content: "third" })],
      status: "idle",
      history: { has_more: true, next_before: "3:0" },
    });
    vi.spyOn(api, "getChatMessages")
      .mockResolvedValueOnce({
        messages: [msg({ id: "turn-2", content: "second" })],
        has_more: true,
        next_before: "2:0",
      })
      .mockResolvedValue({
        messages: [msg({ id: "turn-1", content: "first" })],
        has_more: false,
        next_before: null,
      });

    await sessionApi.getSession(chatId);
    await sessionApi.loadOlderHistory(chatId, undefined, true);
    expect(sessionApi.isBrowsingHistory(chatId)).toBe(false);
    // A history window pages from its own oldest message.
    await sessionApi.loadOlderHistory(chatId, undefined, true, "turn-2");
    expect(sessionApi.isBrowsingHistory(chatId)).toBe(false);
    expect(
      sessionApi.showLatestHistory(chatId)?.map((item) => item.id),
    ).toEqual(["turn-1", "turn-2", "turn-3"]);

    await sessionApi.loadOlderHistory(chatId, undefined, false, "turn-1");
    expect(sessionApi.isBrowsingHistory(chatId)).toBe(true);
  });

  it("releases a failed page request so an explicit retry can succeed", async () => {
    const chatId = "44444444-4444-4444-8444-444444444444";
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [],
      status: "idle",
      history: {
        has_more: true,
        next_before: "2:0",
      },
    });
    const getMessages = vi
      .spyOn(api, "getChatMessages")
      .mockRejectedValueOnce(new Error("temporarily unavailable"))
      .mockResolvedValueOnce({
        messages: [msg({ id: "old-user", content: "old" })],
        has_more: false,
        next_before: null,
      });

    await sessionApi.getSession(chatId);
    await expect(sessionApi.loadOlderHistory(chatId)).rejects.toThrow(
      "temporarily unavailable",
    );

    const retried = await sessionApi.loadOlderHistory(chatId);

    expect(getMessages).toHaveBeenCalledTimes(2);
    expect(retried.messages).toHaveLength(1);
    expect(retried.noMore).toBe(true);
  });

  it.each([1, 2, 3])(
    "keeps a split turn intact when reading bubble %i during live eviction",
    (anchorIndex) => {
      const part = (turn: number, ordinal: number) =>
        msg({
          id: `m${turn}-${ordinal}`,
          role: ordinal ? "assistant" : "user",
          content: `part ${turn}-${ordinal}`,
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: `t${turn}`,
              turn_seq: turn,
              ordinal,
            },
          },
        });
      const raw = [
        part(1, 0),
        part(1, 1),
        part(2, 0),
        part(2, 1),
        part(2, 2),
        part(3, 0),
        part(3, 1),
        part(4, 0),
      ];
      const previous = T.convertMessages(raw.slice(0, -1), true);
      const latest = reconcileHistorySnapshot(
        previous,
        T.convertMessages(raw.slice(4), true),
      );
      const retained = retainReadingWindow(previous, latest, {
        id: previous[anchorIndex].id,
        offsetTop: -100,
      });
      expect(retained?.canLoadNewer).toBe(false);
      const rows = retained?.turnRows ?? [];
      expect(rows.map((row) => row.map((message) => message.id))).toEqual([
        ["m1-0", "history-turn:t1"],
        ["m2-0", "history-turn:t2"],
        ["m3-0", "history-turn:t3"],
        ["m4-0"],
      ]);
      const data = rows[1][1].cards?.[0]?.data as {
        output: Array<{ id: string }>;
      };
      expect(data.output.map((item) => item.id)).toEqual(["m2-1", "m2-2"]);
    },
  );

  it("merges assistant fragments when one turn spans history pages", () => {
    const fragment = (id: string, ordinal: number) =>
      msg({
        id,
        role: "assistant",
        content: `part ${ordinal}`,
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "turn-1",
            turn_seq: 1,
            ordinal,
          },
        },
      });
    const older = T.convertMessages([fragment("m1", 1), fragment("m2", 2)]);
    const newer = T.convertMessages([fragment("m3", 3), fragment("m4", 4)]);

    const merged = T.mergeHistoryMessages(older, newer);

    expect(merged).toHaveLength(1);
    expect(merged[0].id).toBe("history-turn:turn-1");
    const data = merged[0].cards?.[0]?.data as {
      output?: Array<{ id?: string }>;
    };
    expect(data.output?.map((item) => item.id)).toEqual([
      "m1",
      "m2",
      "m3",
      "m4",
    ]);
  });

  it.each(["user", "assistant"])(
    "merges %s content fragments back into one message",
    (role) => {
      const fragment = (start: number, end: number, labels: string[]) =>
        msg({
          id: "fragmented-message",
          role,
          content: labels.map((text) => ({ type: "text", text })),
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "turn-fragment",
              turn_seq: 1,
              ordinal: role === "user" ? 0 : 1,
            },
            qwenpaw_history_fragment: {
              content_start: start,
              content_end: end,
              content_total: 3,
            },
          },
        });
      const older = T.convertMessages([fragment(0, 1, ["first"])]);
      const newer = T.convertMessages([fragment(1, 3, ["second", "third"])]);

      const merged = T.mergeHistoryMessages(older, newer);
      expect(merged).toHaveLength(1);
      const data = merged[0].cards?.[0]?.data as {
        input?: Array<{ content: Array<{ text: string }> }>;
        output?: Array<{ content: Array<{ text: string }> }>;
      };
      const message = role === "user" ? data.input?.[0] : data.output?.[0];
      expect(message).toBeDefined();
      expect(message?.content.map((item) => item.text)).toEqual([
        "first",
        "second",
        "third",
      ]);
    },
  );

  describe("a complete SDK reply followed by a paged snapshot", () => {
    const text = (value: string) => ({ type: "text", text: value });
    const position = { turn_id: "live", turn_seq: 1, ordinal: 1 };
    const part = (content: unknown[], fragment?: Record<string, unknown>) =>
      T.convertMessages(
        [
          msg({
            id: "output",
            role: "assistant",
            content,
            metadata: {
              qwenpaw_transcript_position: position,
              ...(fragment
                ? { qwenpaw_history_fragment: fragment, source: "server" }
                : {}),
            },
          }),
        ],
        Boolean(fragment),
      );
    const range = { content_start: 1, content_end: 3, content_total: 3 };
    const complete = [text("first"), text("second"), text("third")];
    const live = part(complete);
    const suffix = [text("second"), text("third")];
    const slicedText = {
      ...range,
      text_content_index: 1,
      text_start: 2,
      text_end: 5,
      text_total: 5,
    };

    it("retains the complete reading turn and adopts the snapshot metadata", () => {
      const snapshot = part(
        [{ ...text("second"), status: "completed" }, text("third")],
        range,
      );
      const previous = [
        ...T.convertMessages([msg({ id: "question", content: "?" })]),
        ...live,
      ];
      const retained = retainReadingWindow(
        previous,
        reconcileHistorySnapshot(previous, snapshot),
        { id: live[0].id, offsetTop: -110 },
      );
      const row = retained?.turnRows[0];
      expect(row?.map((item) => item.id)).toEqual(["question", live[0].id]);
      const outputs = row?.[1].cards?.[0]?.data?.output;
      expect(outputs).toHaveLength(1);
      expect(outputs[0].content).toEqual([
        complete[0],
        { ...complete[1], status: "completed" },
        complete[2],
      ]);
      expect(outputs[0].metadata.source).toBe("server");
      expect(outputs[0].metadata.qwenpaw_history_fragment).toBeUndefined();
    });

    it("checks the code-point offset and following blocks of a text suffix", () => {
      const full = [text("first"), text("首🌟汉字尾"), text("third")];
      const snapshot = part([text("汉字尾"), text("third")], slicedText);
      const merged = T.mergeHistoryMessages(part(full), snapshot);
      expect(merged[0].cards?.[0]?.data?.output[0].content).toEqual(full);
      const changed = part([text("汉字尾"), text("other")], slicedText);
      expect(
        T.mergeHistoryMessages(merged, changed)[0].cards?.[0]?.data?.output,
      ).toEqual(changed[0].cards?.[0]?.data?.output);
    });

    it("preserves a single SDK text block only for the exact terminal slice", () => {
      const full = [text("前🌟后半段")];
      const fragment = {
        content_start: 0,
        content_end: 1,
        content_total: 1,
        text_content_index: 0,
        text_start: 2,
        text_end: 5,
        text_total: 5,
      };
      for (const tail of ["后半段", "新半段"]) {
        const snapshot = part([text(tail)], fragment);
        const merged = T.mergeHistoryMessages(part(full), snapshot);
        expect(merged[0].cards?.[0]?.data?.output[0].content).toEqual(
          tail === "后半段" ? full : [text(tail)],
        );
      }
    });

    it("keeps the server tool slice until the prefix arrives even when the suffix matches", () => {
      const tool = { type: "data", data: { name: "test", output: "done" } };
      const raw = JSON.stringify(tool);
      const start = raw.indexOf("done");
      const full = part([tool]);
      for (const tail of [
        raw.slice(start),
        raw.slice(start).replace("done", "edit"),
      ]) {
        const snapshot = part([], {
          content_start: 0,
          content_end: 1,
          content_total: 1,
          serialized_start: start,
          serialized_end: raw.length,
          serialized_total: raw.length,
          serialized_fragment: tail,
        });
        const merged = T.mergeHistoryMessages(full, snapshot);
        expect(merged[0].cards?.[0]?.data?.output).toEqual(
          snapshot[0].cards?.[0]?.data?.output,
        );
        const prefix = part([], {
          content_start: 0,
          content_end: 1,
          content_total: 1,
          serialized_start: 0,
          serialized_end: start,
          serialized_total: raw.length,
          serialized_fragment: raw.slice(0, start),
        });
        const restored = T.mergeHistoryMessages(prefix, merged);
        expect(restored[0].cards?.[0]?.data?.output[0].content).toEqual([
          JSON.parse(raw.slice(0, start) + tail),
        ]);
      }
    });

    it.each(["before", "after", "both", "decimal", "zero"])(
      "reassembles a Python float %s the serialized tool boundary",
      (mode) => {
        // Keep the wire spelling: parsing then stringifying loses the .0.
        const score = mode === "after" ? "1" : "1.0";
        const value = mode === "before" ? "1" : "1.0";
        const raw = `{"type":"data","data":{"score":${score},"output":"工具🌟 \\"1.0\\"","value":${value}}}`;
        const full = part([JSON.parse(raw)]);
        let cut = raw.indexOf("工具");
        if (mode === "decimal") cut = raw.lastIndexOf(".0");
        if (mode === "zero") cut = raw.lastIndexOf("0");
        const tail = raw.slice(cut);
        const snapshot = part([], {
          content_start: 0,
          content_end: 1,
          content_total: 1,
          serialized_start: Array.from(raw.slice(0, cut)).length,
          serialized_end: Array.from(raw).length,
          serialized_total: Array.from(raw).length,
          serialized_fragment: tail,
        });
        const merged = T.mergeHistoryMessages(full, snapshot);
        expect(merged[0].cards?.[0]?.data?.output).toEqual(
          snapshot[0].cards?.[0]?.data?.output,
        );
        const prefix = part([], {
          content_start: 0,
          content_end: 1,
          content_total: 1,
          serialized_start: 0,
          serialized_end: Array.from(raw.slice(0, cut)).length,
          serialized_total: Array.from(raw).length,
          serialized_fragment: raw.slice(0, cut),
        });
        expect(
          T.mergeHistoryMessages(prefix, merged)[0].cards?.[0]?.data?.output[0]
            .content,
        ).toEqual([JSON.parse(raw)]);
      },
    );

    it("keeps distinct turns and ambiguous stored replies separate", () => {
      const page = part(suffix, range);
      const sdk = { ...page[0], id: "sdk-a" };
      const other = T.convertMessages(
        [
          msg({
            id: "output",
            role: "assistant",
            content: suffix,
            metadata: {
              qwenpaw_transcript_position: {
                ...position,
                turn_id: "other",
                turn_seq: 2,
              },
            },
          }),
        ],
        true,
      );
      expect(
        T.mergeHistoryMessages(other, [sdk]).map((item) => item.id),
      ).toEqual(["sdk-a", "history-turn:other"]);
      const ambiguous = [sdk, { ...sdk, id: "sdk-b" }];
      expect(T.mergeHistoryMessages(page, ambiguous)).toHaveLength(3);
      expect(T.mergeHistoryMessages(ambiguous, page)).toHaveLength(3);
    });

    it.each(
      [0, 2, 10, 100000].flatMap((delta) =>
        ["history-turn:live", "sdk-a"].flatMap((id) =>
          ["question", "sdk-u"].map((userId) => ({ delta, id, userId })),
        ),
      ),
    )(
      "discards stale tool results for $userId/$id at length delta $delta and retries the same cursor",
      async ({ delta, id, userId }) => {
        const tool = (output: string) => ({
          type: "data",
          index: 0,
          data: { output },
        });
        const old = tool("PASS" + "x".repeat(220));
        const fresh = tool("FAIL" + "x".repeat(220 + delta));
        const raw = JSON.stringify(fresh);
        const slice = (start: number, end: number) =>
          msg({
            id: "output",
            role: "tool",
            type: "plugin_call_output",
            content: [],
            metadata: {
              qwenpaw_transcript_position: position,
              qwenpaw_history_fragment: {
                content_start: 0,
                content_end: 1,
                content_total: 1,
                serialized_start: start,
                serialized_end: end,
                serialized_total: raw.length,
                serialized_fragment: raw.slice(start, end),
              },
            },
          });
        const chatId = "72555555-5555-4555-8555-555555555555";
        const receipt = { qwenpaw_client_message_id: "client-q" };
        const question = msg({
          id: "question",
          content: "?",
          metadata: {
            metadata: receipt,
            qwenpaw_transcript_position: { ...position, ordinal: 0 },
          },
        });
        const previous = [
          {
            ...T.convertMessages([
              msg({ id: "local", content: "?", metadata: receipt }),
            ])[0],
            id: userId,
          },
          { ...part([old])[0], id },
        ];
        vi.spyOn(api, "getChat").mockResolvedValue({
          messages: [slice(raw.length - 100, raw.length)],
          status: "idle",
          history: { has_more: true, next_before: "middle" },
        });
        const fetchPage = vi
          .spyOn(api, "getChatMessages")
          .mockResolvedValueOnce({
            messages: [slice(raw.length - 200, raw.length - 100)],
            has_more: true,
            next_before: "first",
          })
          .mockRejectedValueOnce(new Error("offline"))
          .mockResolvedValueOnce({
            messages: [question, slice(0, raw.length - 200)],
            has_more: false,
          });
        // Loading a page updates the SDK session cache in place.
        const { messages: tail } = await sessionApi.getSession(chatId);
        const aligned = reconcileHistorySnapshot(previous, tail);
        expect(aligned[0].id).toBe(id);
        sessionApi.syncVisibleHistory(chatId, aligned);
        const retained = retainReadingWindow(previous, aligned, {
          id: previous[1].id,
          offsetTop: -80,
        })!;
        const rows = retained.turnRows.flat();
        expect(rows[1].cards?.[0]?.data?.output).toEqual(
          tail[0].cards?.[0]?.data?.output,
        );
        const middle = await sessionApi.loadOlderHistory(chatId);
        expect(middle.messages.map((item) => item.id)).toEqual([id]);
        expect(middle.pageMessages![0].id).toBe("history-turn:live");
        const partial = T.mergeHistoryMessages(middle.pageMessages!, rows);
        expect(middle.pageMessages![0].id).toBe("history-turn:live");
        expect(partial.map((item) => item.id)).toEqual(
          previous.map((item) => item.id),
        );
        expect(partial[1].cards?.[0]?.data?.output[0].content).toEqual([]);
        await expect(sessionApi.loadOlderHistory(chatId)).rejects.toThrow(
          "offline",
        );
        const first = await sessionApi.loadOlderHistory(chatId);
        expect(fetchPage.mock.calls.map((call) => call[1]?.before)).toEqual([
          "middle",
          "first",
          "first",
        ]);
        const restored = T.mergeHistoryMessages(first.pageMessages!, partial);
        expect(restored.map((item) => item.id)).toEqual(
          previous.map((item) => item.id),
        );
        expect(historyPagingId(restored[0])).toBe("question");
        expect(first.pageMessages![0].id).toBe("question");
        expect(restored[1].cards?.[0]?.data?.output[0].content).toEqual([
          fresh,
        ]);
        for (const start of [aligned, rows]) {
          const forward = T.mergeHistoryMessages(
            T.mergeHistoryMessages(start, middle.pageMessages!),
            first.pageMessages!,
          );
          expect(forward.map((item) => item.id)).toEqual([
            start === rows ? userId : "question",
            id,
          ]);
          expect(historyPagingId(forward[0])).toBe("question");
          expect(forward[1].cards?.[0]?.data?.output[0].content).toEqual([
            fresh,
          ]);
        }
        // A previously reassembled block also has range metadata, but no revision.
        const refreshed = T.mergeHistoryMessages(restored, tail);
        expect(refreshed.map((item) => item.id)).toEqual(
          previous.map((item) => item.id),
        );
        expect(refreshed[1].cards?.[0]?.data?.output[0].content).toEqual([]);
      },
    );

    it.each([
      ["digits in a string", { output: '🌟 "1" 123' }, 2],
      ["one integer cannot account for four characters", { score: 1 }, 4],
      ["fractional offset", { score: 1 }, 1],
      ["shorter JSON", { score: 1 }, -2],
    ] as const)(
      "rejects an unexplained prefix length: %s",
      (_label, data, delta) => {
        const tool = { type: "data", data };
        const raw = JSON.stringify(tool);
        const end = Array.from(raw).length + delta;
        const tail = raw.slice(-2);
        const snapshot = part([], {
          content_start: 0,
          content_end: 1,
          content_total: 1,
          serialized_start: end - tail.length,
          serialized_end: end,
          serialized_total: end,
          serialized_fragment: tail,
        });
        expect(
          T.mergeHistoryMessages(part([tool]), snapshot)[0].cards?.[0]?.data
            ?.output,
        ).toEqual(snapshot[0].cards?.[0]?.data?.output);
      },
    );

    it.each(["number", "string", "offset"])(
      "keeps the incoming slice for a different tool %s",
      (change) => {
        const raw = '{"type":"data","data":{"output":"1.0","score":1.0}}';
        const full = part([JSON.parse(raw)]);
        const start = raw.indexOf("output");
        let tail = raw.slice(start);
        if (change === "number") tail = tail.replace(":1.0", ":2.0");
        if (change === "string") tail = tail.replace('"1.0"', '"1"');
        const snapshot = part([], {
          content_start: 0,
          content_end: 1,
          content_total: 1,
          serialized_start: start + Number(change === "offset"),
          serialized_end: start + tail.length,
          serialized_total: start + tail.length,
          serialized_fragment: tail,
        });
        expect(
          T.mergeHistoryMessages(full, snapshot)[0].cards?.[0]?.data?.output,
        ).toEqual(snapshot[0].cards?.[0]?.data?.output);
      },
    );

    it.each([
      ["changed block", [text("edited"), text("third")], range],
      ["wrong total", suffix, { ...range, content_total: 4 }],
      ["non-terminal range", [text("second")], { ...range, content_end: 2 }],
      ["missing block", [text("second")], range],
      [
        "wrong text offset",
        [text("cond"), text("third")],
        { ...slicedText, text_total: 6, text_end: 6, text_start: 1 },
      ],
      [
        "changed text",
        [text("edit"), text("third")],
        { ...slicedText, text_total: 6, text_end: 6 },
      ],
    ] as const)(
      "uses the server snapshot for %s",
      (_label, content, fragment) => {
        const snapshot = part([...content], fragment);
        expect(
          T.mergeHistoryMessages(live, snapshot)[0].cards?.[0]?.data?.output,
        ).toEqual(snapshot[0].cards?.[0]?.data?.output);
      },
    );
  });

  it.each([false, true])(
    "restores all 41 blocks across the viewport boundary (fill=%s)",
    async (fill) => {
      const chatId = "72555555-5555-4555-8555-555555555555";
      const blocks = Array.from({ length: 41 }, (_, i) => ({
        type: "text",
        text: String(i),
      }));
      const part = (start: number, end: number) =>
        msg({
          id: "answer",
          role: "assistant",
          content: blocks.slice(start, end),
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "turn",
              turn_seq: 1,
              ordinal: 1,
            },
            qwenpaw_history_fragment: {
              content_start: start,
              content_end: end,
              content_total: 41,
            },
          },
        });
      vi.spyOn(api, "getChat").mockResolvedValue({
        messages: [part(1, 41)],
        status: "idle",
        history: { has_more: true, next_before: "prefix" },
      });
      vi.spyOn(api, "getChatMessages").mockResolvedValue({
        messages: [msg({ id: "question", content: "?" }), part(0, 1)],
        has_more: false,
      });
      const latest = await sessionApi.getSession(chatId);
      const page = await sessionApi.loadOlderHistory(chatId, undefined, fill);
      const merged = T.mergeHistoryMessages(
        page.pageMessages ?? page.messages,
        latest.messages,
      );
      expect(merged.map((item) => item.id)).toEqual([
        "question",
        "history-turn:turn",
      ]);
      expect(merged[1].cards?.[0]?.data?.output[0].content).toEqual(blocks);
      expect(
        page.pageMessages?.[1].cards?.[0]?.data?.output[0].content,
      ).toEqual(blocks.slice(0, 1));
    },
  );

  it("merges overlapping, repeated and contained blocks without replacing the prefix", () => {
    const part = (start: number, end: number) =>
      T.convertMessages([
        msg({
          id: "answer",
          role: "assistant",
          content: ["a", "b", "c", "d"]
            .slice(start, end)
            .map((text) => ({ type: "text", text })),
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "turn",
              turn_seq: 1,
              ordinal: 1,
            },
            qwenpaw_history_fragment: {
              content_start: start,
              content_end: end,
              content_total: 4,
            },
          },
        }),
      ]);
    const whole = T.mergeHistoryMessages(part(0, 3), part(2, 4));
    for (const next of [part(1, 3), part(2, 4), whole]) {
      expect(
        T.mergeHistoryMessages(whole, next)[0].cards?.[0]?.data?.output[0]
          .content,
      ).toEqual(["a", "b", "c", "d"].map((text) => ({ type: "text", text })));
    }
  });

  it("keeps a partial text block between other blocks through overlapping Unicode pages", () => {
    const part = (index: number, text: string, start?: number, end?: number) =>
      T.convertMessages([
        msg({
          id: "answer",
          role: "assistant",
          content: [{ type: "text", text }],
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "turn",
              turn_seq: 1,
              ordinal: 1,
            },
            qwenpaw_history_fragment: {
              content_start: index,
              content_end: index + 1,
              content_total: 3,
              ...(start === undefined
                ? {}
                : {
                    text_content_index: index,
                    text_start: start,
                    text_end: end,
                    text_total: 6,
                  }),
            },
          },
        }),
      ]);
    const pages = [
      part(2, "last"),
      part(1, "字🌟尾", 3, 6),
      part(1, "🌟汉字🌟", 1, 5),
      part(1, "首🌟", 0, 2),
      part(0, "first"),
    ];
    const result = pages.reduce((current, page) =>
      T.mergeHistoryMessages(page, current),
    );
    expect(result[0].cards?.[0]?.data?.output[0].content).toEqual(
      ["first", "首🌟汉字🌟尾", "last"].map((text) => ({ type: "text", text })),
    );
  });

  it("merges text slices inside one oversized content block", () => {
    const fragment = (start: number, end: number, text: string) =>
      msg({
        id: "fragmented-text-message",
        role: "assistant",
        content: [{ type: "text", text }],
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "turn-fragment",
            turn_seq: 1,
            ordinal: 1,
          },
          qwenpaw_history_fragment: {
            content_start: 0,
            content_end: 1,
            content_total: 1,
            text_content_index: 0,
            text_start: start,
            text_end: end,
            text_total: 11,
          },
        },
      });
    const older = T.convertMessages([fragment(0, 6, "hello ")]);
    const newer = T.convertMessages([fragment(6, 11, "world")]);

    const merged = T.mergeHistoryMessages(older, newer);
    expect(merged).toHaveLength(1);
    const data = merged[0].cards?.[0]?.data as {
      output?: Array<{
        content: Array<{ text: string }>;
        metadata?: Record<string, unknown>;
      }>;
    };
    expect(data.output?.[0]?.content[0]?.text).toBe("hello world");
    expect(data.output?.[0]?.metadata?.qwenpaw_history_fragment).toEqual({
      content_start: 0,
      content_end: 1,
      content_total: 1,
    });
  });

  it("restores a serialized oversized tool result block", () => {
    const block = JSON.stringify({
      type: "data",
      data: {
        call_id: "call-1",
        name: "large_tool",
        output: "hello world",
      },
    });
    const firstSplit = Math.floor(block.length / 3);
    const secondSplit = Math.floor((block.length * 2) / 3);
    const fragment = (start: number, end: number) =>
      msg({
        id: "fragmented-tool-result",
        role: "assistant",
        content: [],
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "turn-fragment",
            turn_seq: 1,
            ordinal: 1,
          },
          qwenpaw_history_fragment: {
            content_start: 0,
            content_end: 1,
            content_total: 1,
            serialized_start: start,
            serialized_end: end,
            serialized_total: block.length,
            serialized_fragment: block.slice(start, end),
          },
        },
      });
    const oldest = T.convertMessages([fragment(0, firstSplit)]);
    const middle = T.convertMessages([fragment(firstSplit, secondSplit)]);
    const newest = T.convertMessages([fragment(secondSplit, block.length)]);

    const partial = T.mergeHistoryMessages(middle, newest);
    const partialData = partial[0].cards?.[0]?.data as {
      output?: Array<{
        metadata?: {
          qwenpaw_history_fragment?: {
            serialized_fragments?: string[];
          };
        };
      }>;
    };
    expect(
      partialData.output?.[0]?.metadata?.qwenpaw_history_fragment
        ?.serialized_fragments,
    ).toEqual([block.slice(firstSplit, secondSplit), block.slice(secondSplit)]);

    const merged = T.mergeHistoryMessages(oldest, partial);
    expect(merged).toHaveLength(1);
    const data = merged[0].cards?.[0]?.data as {
      output?: Array<{
        content: Array<Record<string, unknown>>;
        metadata?: Record<string, unknown>;
      }>;
    };
    expect(data.output?.[0]?.content).toEqual([JSON.parse(block)]);
    expect(data.output?.[0]?.metadata?.qwenpaw_history_fragment).toEqual({
      content_start: 0,
      content_end: 1,
      content_total: 1,
    });
  });

  it("marks an active history turn for SDK reconnect reuse", () => {
    const messages = T.convertMessages(
      [
        msg({
          id: "active-user",
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "active-turn",
              turn_seq: 1,
              ordinal: 0,
            },
            qwenpaw_turn_state: { status: "running" },
          },
        }),
      ],
      true,
    );
    expect(messages[1]).toMatchObject({
      id: "history-turn:active-turn",
      msgStatus: "generating",
      cards: [{ data: { status: "in_progress" } }],
    });
  });

  it.each(["failed", "canceled"] as const)(
    "keeps empty %s response timestamps stable across reloads",
    (status) => {
      const input = [
        msg({
          metadata: {
            timestamp: "2026-10-26T04:40:18+00:00",
            qwenpaw_turn_state: {
              status,
              finished_at: "2026-10-26T04:40:31+00:00",
            },
          },
        }),
      ];
      const first = T.convertMessages(input, true, "empty-scope")[1].cards?.[0]
        ?.data;
      expect(first).toMatchObject({
        output: [],
        metadata: { steer_scope: "empty-scope", qwenpaw_history: true },
      });
      const now = vi.spyOn(Date, "now").mockReturnValue(2000000000000);
      try {
        const reloaded = T.convertMessages(input, true)[1].cards?.[0]?.data;
        expect(first).toMatchObject({
          created_at: Date.parse("2026-10-26T04:40:18Z") / 1000,
          completed_at: Date.parse("2026-10-26T04:40:31Z") / 1000,
        });
        expect(reloaded).toMatchObject({
          created_at: first.created_at,
          completed_at: first.completed_at,
        });
      } finally {
        now.mockRestore();
      }
    },
  );

  it.each(["failed", "canceled", "completed"] as const)(
    "preserves %s when one turn spans history pages",
    (status) => {
      const transcriptPosition = (ordinal: number) => ({
        turn_id: "turn-terminal",
        turn_seq: 1,
        ordinal,
      });
      const older = T.convertMessages([
        msg({
          id: "terminal-user",
          metadata: {
            qwenpaw_transcript_position: transcriptPosition(0),
            qwenpaw_turn_state: {
              status,
              error: status === "failed" ? { message: "boom" } : null,
            },
          },
        }),
      ]);
      const newer = T.convertMessages([
        msg({
          id: "terminal-assistant",
          role: "assistant",
          content: "partial response",
          metadata: {
            qwenpaw_transcript_position: transcriptPosition(1),
          },
        }),
      ]);

      const merged = T.mergeHistoryMessages(older, newer);
      const response = merged.find((message) => message.role === "assistant");
      const data = response?.cards?.find(
        (card) => card.code === "AgentScopeRuntimeResponseCard",
      )?.data as { status?: string; error?: unknown } | undefined;

      expect(data?.status).toBe(status);
      if (status === "failed") {
        expect(data?.error).toEqual({ message: "boom" });
      }
      expect(response?.msgStatus).toBe(
        status === "canceled" ? "interrupted" : "finished",
      );
    },
  );
});

type SessionLike = {
  id: string;
  name?: string;
  sessionId?: string;
  realId?: string;
};

const msg = (over: Record<string, unknown> = {}) => ({
  id: "m1",
  role: "user",
  type: "message",
  content: "hello",
  metadata: null,
  ...over,
});

describe("parseTimestamp / parseFinishedAt", () => {
  it("parses a metadata timestamp to unix seconds", () => {
    const m = msg({ metadata: { timestamp: "2026-05-27 10:44:53.362" } });
    const sec = T.parseTimestamp(m as never);
    expect(sec).toBe(
      Math.floor(new Date("2026-05-27T10:44:53.362").getTime() / 1000),
    );
  });

  it("returns 0 for missing metadata", () => {
    expect(T.parseTimestamp(msg() as never)).toBe(0);
    expect(T.parseFinishedAt(msg() as never)).toBe(0);
  });

  it("returns 0 for unparseable strings", () => {
    const m = msg({ metadata: { timestamp: "not a date", finished_at: 42 } });
    expect(T.parseTimestamp(m as never)).toBe(0);
    expect(T.parseFinishedAt(m as never)).toBe(0);
  });

  it("reads finished_at independently of timestamp", () => {
    const m = msg({
      metadata: {
        timestamp: "2026-01-01 00:00:00",
        finished_at: "2026-01-02 00:00:00",
      },
    });
    const ts = T.parseTimestamp(m as never);
    const fa = T.parseFinishedAt(m as never);
    expect(fa).toBeGreaterThan(ts);
  });
});

describe("extractTextFromContent", () => {
  it("returns strings as-is", () => {
    expect(T.extractTextFromContent("plain")).toBe("plain");
  });

  it("joins text items and ignores other types", () => {
    expect(
      T.extractTextFromContent([
        { type: "text", text: "a" },
        { type: "image" },
        { type: "text", text: "b" },
        { type: "text" },
      ]),
    ).toBe("a\nb");
  });

  it("stringifies non-array non-string content", () => {
    expect(T.extractTextFromContent(null)).toBe("");
    expect(T.extractTextFromContent(5)).toBe("5");
  });
});

describe("contentToRequestParts", () => {
  it("wraps plain strings into a text part", () => {
    expect(T.contentToRequestParts("hi")).toEqual([
      { type: "text", text: "hi", status: "created" },
    ]);
  });

  it("returns a single empty text part for empty arrays", () => {
    expect(T.contentToRequestParts([])).toEqual([
      { type: "text", text: "", status: "created" },
    ]);
  });

  it("tags every part with created status", () => {
    const parts = T.contentToRequestParts([{ type: "text", text: "x" }]);
    expect(parts[0].status).toBe("created");
  });
});

describe("toOutputMessage", () => {
  it("maps system plugin_call_output to the tool role", () => {
    const out = T.toOutputMessage(
      msg({ role: "system", type: "plugin_call_output" }) as never,
    );
    expect(out.role).toBe("tool");
  });

  it("keeps other roles untouched and nulls missing metadata", () => {
    const out = T.toOutputMessage(
      msg({ role: "assistant", metadata: undefined }) as never,
    );
    expect(out.role).toBe("assistant");
    expect(out.metadata).toBeNull();
  });
});

describe("buildUserCard", () => {
  it("uses the message id and parses the created timestamp", () => {
    const card = T.buildUserCard(
      msg({
        id: "fixed-id",
        metadata: { timestamp: "2026-01-01 00:00:00" },
      }) as never,
    );
    expect(card.id).toBe("fixed-id");
    expect(card.cards?.[0].data.input[0].id).toBeUndefined();
    expect(card.role).toBe("user");
    expect(card.cards![0].code).toBe("AgentScopeRuntimeRequestCard");
    expect(card.cards![0].data.created_at).toBeGreaterThan(0);
    expect(card.cards![0].data.input[0].content).toEqual([
      { type: "text", text: "hello", status: "created" },
    ]);
  });

  it("generates an id when the message has none", () => {
    const card = T.buildUserCard(msg({ id: "" }) as never);
    expect(card.id).toBeTruthy();
  });
});

describe("history bubble identity", () => {
  it("uses the stored message id as the boundary for migrated history", () => {
    const migratedUser = (id: string, ordinal: number) =>
      msg({
        id,
        metadata: {
          original_id: "legacy-user",
          qwenpaw_transcript_position: {
            turn_id: "legacy:1",
            turn_seq: 1,
            ordinal,
          },
        },
      });
    const first = migratedUser("stored-user-1", 0);
    const second = migratedUser("stored-user-2", 1);
    const messages = T.convertMessages([first, second], true);
    const nextPage = T.convertMessages([second], true);

    expect(messages.map(({ id }) => id)).toEqual([
      "stored-user-1",
      "stored-user-2",
    ]);
    expect(
      messages.map((bubble) => bubble.cards?.[0].data.input[0].id),
    ).toEqual(["stored-user-1", "stored-user-2"]);
    expect(T.mergeHistoryMessages(messages, nextPage)).toHaveLength(2);
  });

  it("keeps legacy fallback identity when the API regenerates message ids", () => {
    const read = (suffix: string) =>
      T.convertMessages([
        msg({ id: `user-${suffix}`, metadata: { original_id: "saved-user" } }),
        msg({
          id: `reply-${suffix}`,
          role: "assistant",
          metadata: { original_id: "saved-reply" },
        }),
      ]);

    expect(read("after").map(({ id }) => id)).toEqual(
      read("before").map(({ id }) => id),
    );
  });

  it("gives parts of one stored user message distinct stable IDs", () => {
    const read = (suffix: string) =>
      T.convertMessages(
        [1, 2].map((part) =>
          msg({
            id: `wire-${suffix}-${part}`,
            metadata: { original_id: "saved-user" },
          }),
        ),
      ).map(({ id }) => id);

    expect(new Set(read("first")).size).toBe(2);
    expect(read("next")).toEqual(read("first"));
  });

  it("keeps reply ids when the same turn is refreshed with more output", () => {
    const user = msg({ id: "turn-1" });
    const output = msg({ id: "out-1", role: "assistant" });
    const before = T.convertMessages([user, output]);
    const after = T.convertMessages([
      user,
      output,
      msg({ id: "out-2", role: "assistant" }),
    ]);

    expect(after[1].id).toBe(before[1].id);
    expect(after[1].id).not.toBe(after[0].id);
    expect(after[1].cards?.[0].data.id).toBe(before[1].cards?.[0].data.id);
  });

  it("anchors history before the first user turn to its first output id", () => {
    const output = msg({ id: "out-1", role: "assistant" });
    const before = T.convertMessages([output]);
    const after = T.convertMessages([output, msg({ id: "turn-2" })]);

    expect(after[0].id).toBe(before[0].id);
  });
});

describe("isLocalTimestamp", () => {
  it("recognizes local timestamp-random ids", () => {
    expect(T.isLocalTimestamp("1735689600000-abc12")).toBe(true);
  });

  it("rejects backend UUIDs", () => {
    expect(T.isLocalTimestamp("550e8400-e29b-41d4-a716-446655440000")).toBe(
      false,
    );
    expect(T.isLocalTimestamp("")).toBe(false);
  });
});

describe("isGenerating", () => {
  it("is true only for an explicit running status", () => {
    expect(T.isGenerating({ status: "running" } as never)).toBe(true);
  });

  it("treats missing status as idle (no false reconnects)", () => {
    expect(T.isGenerating({} as never)).toBe(false);
    expect(T.isGenerating({ status: "idle" } as never)).toBe(false);
    expect(T.isGenerating({ status: undefined } as never)).toBe(false);
  });
});

describe("resolveRealId", () => {
  const local = (id: string, over: Partial<SessionLike> = {}) =>
    ({
      id,
      name: id,
      sessionId: undefined,
      realId: undefined,
      ...over,
    }) as SessionLike;

  const LOCAL_ID = "1735689600000-abc12"; // local timestamp-random id

  it("returns an already-resolved realId without mutating the list", () => {
    const list = [local(LOCAL_ID, { realId: "uuid-1" })];
    const { list: out, realId } = T.resolveRealId(list as never, LOCAL_ID);
    expect(realId).toBe("uuid-1");
    expect(out).toBe(list);
  });

  it("links a backend chat whose session_id matches the temp id", () => {
    const placeholder = local(LOCAL_ID);
    const backend = { id: "uuid-2", name: "b", sessionId: LOCAL_ID };
    const { list, realId } = T.resolveRealId(
      [placeholder, backend] as never,
      LOCAL_ID,
    );
    expect(realId).toBe("uuid-2");
    // resolved entry moves to the front and adopts the local id
    expect(list[0].id).toBe(LOCAL_ID);
    expect((list[0] as SessionLike).realId).toBe("uuid-2");
  });

  it("never returns a local timestamp id as the real id", () => {
    const placeholder = local(LOCAL_ID);
    const { realId } = T.resolveRealId([placeholder] as never, LOCAL_ID);
    expect(realId).toBeNull();
  });

  it("returns null when nothing matches", () => {
    const { realId } = T.resolveRealId(
      [local("other-uuid")] as never,
      LOCAL_ID,
    );
    expect(realId).toBeNull();
  });

  it("does not use a placeholder sharing the temp id as the backend uuid", () => {
    const placeholder = local(LOCAL_ID);
    const backendSameId = { id: LOCAL_ID, sessionId: LOCAL_ID };
    const { realId } = T.resolveRealId(
      [placeholder, backendSameId] as never,
      LOCAL_ID,
    );
    // branch 2 skips id===tempSessionId; branch 3 finds the placeholder,
    // whose local-timestamp id must never be treated as a backend UUID.
    expect(realId).toBeNull();
  });
});

describe("normalizeOutputMessageContent", () => {
  it("passes strings through", () => {
    expect(T.normalizeOutputMessageContent("x")).toBe("x");
  });

  it("keeps non-array content unchanged", () => {
    expect(T.normalizeOutputMessageContent(42)).toBe(42);
  });
});

describe("contentToRequestParts", () => {
  it("wraps string content into a created text part", () => {
    expect(T.contentToRequestParts("hi")).toEqual([
      { type: "text", text: "hi", status: "created" },
    ]);
  });

  it("stringifies non-string, non-array content", () => {
    expect(T.contentToRequestParts(null)).toEqual([
      { type: "text", text: "", status: "created" },
    ]);
    expect(T.contentToRequestParts(7)).toEqual([
      { type: "text", text: "7", status: "created" },
    ]);
  });

  it("returns a single empty text part for an empty array", () => {
    expect(T.contentToRequestParts([])).toEqual([
      { type: "text", text: "", status: "created" },
    ]);
  });

  it("resolves image content urls and marks parts created", () => {
    const parts = T.contentToRequestParts([
      { type: "image", image_url: "/files/a.png" },
    ]);
    expect(parts).toHaveLength(1);
    expect(parts[0].status).toBe("created");
    expect(String(parts[0].image_url)).toContain("/files/a.png");
  });

  it("resolves audio data urls", () => {
    const parts = T.contentToRequestParts([
      { type: "audio", data: "/files/b.mp3" },
    ]);
    expect(String(parts[0].data)).toContain("/files/b.mp3");
  });

  it("resolves video urls", () => {
    const parts = T.contentToRequestParts([
      { type: "video", video_url: "/files/c.mp4" },
    ]);
    expect(String(parts[0].video_url)).toContain("/files/c.mp4");
  });

  it("resolves file urls from file_url or file_id with a fallback name", () => {
    const byUrl = T.contentToRequestParts([
      { type: "file", file_url: "/files/d.pdf", filename: "d.pdf" },
    ]);
    expect(String(byUrl[0].file_url)).toContain("/files/d.pdf");
    expect(byUrl[0].file_name).toBe("d.pdf");

    const byId = T.contentToRequestParts([
      { type: "file", file_id: "fid-1", file_name: "named.bin" },
    ]);
    expect(String(byId[0].file_url)).toContain("fid-1");
    expect(byId[0].file_name).toBe("named.bin");

    const unnamed = T.contentToRequestParts([
      { type: "file", file_id: "fid-2" },
    ]);
    expect(unnamed[0].file_name).toBe("file");
  });

  it("passes through content items with no url fields", () => {
    const parts = T.contentToRequestParts([{ type: "text", text: "plain" }]);
    expect(parts[0].text).toBe("plain");
    expect(parts[0].status).toBe("created");
  });
});

describe("creation visit isolation", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    sessionApi.resetForTests();
  });
  it("does not join a prior blank visit or activate a late response", async () => {
    sessionApi.resetForTests();
    const old = deferred<ChatSpec>();
    const fresh = deferred<ChatSpec>();
    const create = vi
      .spyOn(api, "createChat")
      .mockReturnValueOnce(old.promise)
      .mockReturnValueOnce(fresh.promise);
    const selected = vi.fn();
    sessionApi.onSessionCreated = selected;
    const stale = sessionApi.createSession({ name: "old draft" });
    const rejected = expect(stale).rejects.toMatchObject({
      name: "AbortError",
    });
    sessionApi.invalidateSessionCreation();
    const current = sessionApi.createSession({ name: "fresh draft" });
    old.resolve(createdChat("old-chat"));
    await rejected;
    const joined = sessionApi.createSession({ name: "fresh retry" });
    fresh.resolve(createdChat("fresh-chat"));
    expect(await joined).toBe(await current);
    expect(create).toHaveBeenCalledTimes(2);
    expect(selected).not.toHaveBeenCalled();
    sessionApi.activateCreatedSession("old-chat");
    expect(selected).not.toHaveBeenCalled();
    sessionApi.activateCreatedSession("fresh-chat");
    sessionApi.activateCreatedSession("fresh-chat");
    expect(selected).toHaveBeenCalledExactlyOnceWith("fresh-chat");
  });
});

describe("visible session usage ownership", () => {
  beforeEach(() => {
    sessionApi.resetForTests();
    sessionApi.setActiveAgent("A");
  });
  afterEach(() => {
    vi.restoreAllMocks();
    sessionApi.resetForTests();
  });
  it("prefers current context state over historical turn usage", async () => {
    const { useTurnUsageStore } = await import("../turnUsageStore");
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [
        {
          role: "assistant",
          content: [{ type: "text", text: "old turn" }],
          metadata: {
            qwenpaw_turn_usage: {
              context_usage: {
                estimated_tokens: 500,
                max_input_length: 100000,
                context_usage_ratio: 0.5,
              },
            },
          },
        },
      ],
      status: "idle",
      context_state: {
        generation: 1,
        usage: {
          usage: null,
          context_usage: {
            estimated_tokens: 0,
            max_input_length: 100000,
            context_usage_ratio: 0,
          },
        },
      },
    } as ChatHistory);

    sessionApi.setVisibleSession("cleared");
    await sessionApi.getSession("cleared");

    expect(useTurnUsageStore.getState().snapshot?.context_usage).toEqual({
      estimated_tokens: 0,
      max_input_length: 100000,
      context_usage_ratio: 0,
    });
  });
  it("does not project a late history response over the selected session", async () => {
    const { useTurnUsageStore } = await import("../turnUsageStore");
    const history = (tokens: number): ChatHistory =>
      ({
        messages: [
          {
            role: "assistant",
            content: [{ type: "text", text: "done" }],
            metadata: {
              qwenpaw_turn_usage: {
                usage: { total_tokens: tokens },
                context_usage: {
                  estimated_tokens: tokens,
                  max_input_length: 100000,
                  context_usage_ratio: tokens / 1000,
                },
              },
            },
          },
        ],
        status: "idle",
      }) as ChatHistory;
    const slow = deferred<ChatHistory>();
    vi.spyOn(api, "getChat").mockImplementation((id) =>
      id === "one" ? slow.promise : Promise.resolve(history(200)),
    );
    sessionApi.setVisibleSession("one");
    const first = sessionApi.getSession("one");
    sessionApi.setVisibleSession("two");
    await sessionApi.getSession("two");
    expect(
      useTurnUsageStore.getState().snapshot?.context_usage?.estimated_tokens,
    ).toBe(200);
    slow.resolve(history(100));
    await first;
    expect(
      useTurnUsageStore.getState().snapshot?.context_usage?.estimated_tokens,
    ).toBe(200);
    sessionApi.setVisibleSession(null);
    expect(useTurnUsageStore.getState().snapshot).toBeNull();
  });
  it("restores usage when selection hits the preload result cache", async () => {
    const { useTurnUsageStore } = await import("../turnUsageStore");
    vi.spyOn(api, "getChat").mockResolvedValue({
      messages: [
        {
          role: "assistant",
          content: [{ type: "text", text: "done" }],
          metadata: {
            qwenpaw_turn_usage: {
              context_usage: {
                estimated_tokens: 500,
                max_input_length: 100000,
                context_usage_ratio: 0.5,
              },
            },
          },
        },
      ],
      status: "idle",
    } as ChatHistory);
    sessionApi.setVisibleSession(null);
    await sessionApi.preloadSession("cached");
    expect(useTurnUsageStore.getState().snapshot).toBeNull();
    sessionApi.setVisibleSession("cached");
    await sessionApi.getSession("cached");
    expect(
      useTurnUsageStore.getState().snapshot?.context_usage?.estimated_tokens,
    ).toBe(500);
  });
});

it.each(["running", "canceled", "failed", "completed"])(
  "keeps steer users and %s state across bounded history pages",
  (status) => {
    const messages = ["user", "assistant", "user", "assistant"].map(
      (role, ordinal) =>
        msg({
          id: `steer-${ordinal}`,
          role,
          metadata: {
            qwenpaw_transcript_position: {
              turn_id: "steered-turn",
              turn_seq: 1,
              ordinal,
            },
            qwenpaw_turn_state: { status },
            input_kind: ordinal === 2 ? "steer" : undefined,
            client_message_id: ordinal === 2 ? "c1" : undefined,
            after_user_message_id: ordinal === 3 ? "steer-2" : "steer-0",
            steer_scope: "scope",
          },
        }),
    );
    const receipt = {
      turn_id: "steered-turn",
      client_message_id: "c1",
      user_message_id: "steer-2",
      append_seq: 1,
      revision: 2,
      status: "applied" as const,
      content: [
        {
          type: "file" as const,
          file_url: "/media/probe.txt",
          file_name: "probe.txt",
        },
      ],
    };
    const full = T.convertMessages(
      messages,
      true,
      "scope",
      {},
      {
        active_turn_id: null,
        needs_sync: false,
        receipts_by_turn: { "steered-turn": [receipt] },
      },
    );
    expect(full).toHaveLength(2);
    const response = full[1].cards?.[0]?.data as {
      output: Array<{ id: string }>;
      metadata: unknown;
    };
    expect(response.output.map((m) => m.id)).toEqual([
      "steer-1",
      "steer-2",
      "steer-3",
    ]);
    expect(response.metadata).toMatchObject({
      turn_id: "steered-turn",
      steer_scope: "scope",
    });
    const tail = T.convertMessages(
      messages.slice(2),
      true,
      "scope",
      {
        "steered-turn": status !== "running",
      },
      {
        active_turn_id: null,
        needs_sync: false,
        receipts_by_turn: { "steered-turn": [] },
      },
    );
    expect(tail).toHaveLength(1);
    expect(tail[0].id).toBe(full[1].id);
    const expected = status === "running" ? "in_progress" : status;
    expect(tail[0].cards?.[0]?.data).toMatchObject({ status: expected });
    const merged = T.mergeHistoryMessages(full, tail);
    expect(merged[1].cards?.[0]?.data).toMatchObject({
      status: expected,
      metadata: {
        can_fork: status !== "running",
        fork_capability_status: expected,
        steer_receipts_loaded: true,
        steer_receipts: [receipt],
      },
    });
    expect(merged[1].msgStatus).toBe(
      status === "running"
        ? "generating"
        : status === "canceled"
        ? "interrupted"
        : "finished",
    );
    const assistantOnly = T.convertMessages(
      messages.slice(3),
      true,
      "child-scope",
    );
    expect(assistantOnly[0].cards?.[0]?.data).toMatchObject({
      status: expected,
      metadata: { steer_scope: "child-scope" },
    });

    expect(
      (tail[0].cards?.[0]?.data as typeof response).output.map((m) => m.id),
    ).toEqual(["steer-2", "steer-3"]);
  },
);

describe("issue 9071 phase2: handoff identity regression", () => {
  const raw = (id: string, role: string, turn = 1, extra = {}) => ({
    id,
    role,
    content: [{ type: "text", text: "same text" }],
    metadata: {
      qwenpaw_transcript_position: {
        turn_id: `client:r${turn}`,
        turn_seq: turn,
        ordinal: role === "user" ? 0 : 1,
      },
      qwenpaw_client_message_id: `r${turn}`,
      ...extra,
    },
  });
  const livePair = () => {
    const pair = T.convertMessages([raw("u1", "user"), raw("a1", "assistant")]);
    pair[0].id = "local-user";
    pair[1].id = "local-reply";
    return pair.map((m) => ({ ...m, history: false }));
  };

  it("keeps the SDK question and the durable paging ID across split question replays", () => {
    const live = livePair();
    const saved = T.convertMessages(
      [raw("u1", "user"), raw("u1", "user"), raw("a1", "assistant")],
      true,
    );
    const retained = [
      live[0],
      ...reconcileHistorySnapshot(live, saved.slice(-1)),
    ];
    const merged = T.mergeHistoryMessages(saved, retained);
    for (const rows of [
      merged,
      T.mergeHistoryMessages(saved, merged),
      T.mergeHistoryMessages(merged, saved),
    ]) {
      expect(rows.map((m) => m.id)).toEqual([
        "u1",
        "local-user",
        "local-reply",
      ]);
      expect(rows.slice(0, 2).map(historyPagingId)).toEqual(["u1", "u1"]);
    }
  });

  it("keeps separate submissions with matching text, conflicting receipts or distinct turns", () => {
    const live = livePair();
    const reply = T.convertMessages([raw("a1", "assistant")], true);
    const retained = [live[0], ...reconcileHistorySnapshot(live, reply)];
    for (const questions of [
      [raw("u2", "user", 1, { qwenpaw_client_message_id: "another" })],
      [raw("u2", "user", 0, { qwenpaw_client_message_id: "r1" })],
      [raw("u1", "user"), raw("u2", "user")],
    ]) {
      const page = T.convertMessages(questions, true);
      const merged = T.mergeHistoryMessages(page, retained);
      expect(merged.filter((m) => m.role === "user").map((m) => m.id)).toEqual([
        ...questions.map((m) => m.id),
        "local-user",
      ]);
    }
    const page = T.convertMessages([raw("u1", "user")], true);
    expect(T.mergeHistoryMessages(page, retained).map((m) => m.id)).toEqual([
      "local-user",
      "local-reply",
    ]);
  });

  it("keeps four bubbles without alignment; aligned live reply acquires history ownership", () => {
    const live = livePair();
    const saved = T.convertMessages(
      [raw("u1", "user"), raw("a1", "assistant")],
      true,
    );
    expect(T.mergeHistoryMessages(saved, live)).toHaveLength(4);
    const aligned = preserveLiveBubbleIds(live, saved);
    const merged = T.mergeHistoryMessages(aligned, live);
    expect(merged).toHaveLength(2);
    expect(merged[1]).toMatchObject({ id: "local-reply", history: true });
    expect(
      merged.filter((m) => !(m as { history?: boolean }).history),
    ).not.toContainEqual(expect.objectContaining({ id: "local-reply" }));
    expect(historyPagingId(aligned[0])).toBe("u1");
    live[1].cards![0].data.status = "in_progress";
    live[1].msgStatus = "generating";
    captureResumedTurn(live, {});
    const reconciled = reconcileHistorySnapshot(live, saved);
    expect(reconciled).toHaveLength(2);
    expect(reconciled[1]).toBe(live[1]);
    expect(historyPagingId(reconciled[0])).toBe("u1");
  });

  it("projects one steer leaf twice under distinct response parents in assistant-only overlap", () => {
    const steer = raw("steer-1", "user", 1, {
      input_kind: "steer",
      client_message_id: "s1",
      qwenpaw_transcript_position: {
        turn_id: "client:r1",
        turn_seq: 1,
        ordinal: 2,
      },
    });
    const saved = T.convertMessages([raw("a1", "assistant"), steer], true);
    const live = [{ ...saved[0], id: "local-reply", history: false }];
    const aligned = preserveLiveBubbleIds(live, saved);
    expect(aligned[0].id).toBe("local-reply");
    const merged = T.mergeHistoryMessages(saved, live);
    const receipt = {
      turn_id: "client:r1",
      client_message_id: "s1",
      user_message_id: "steer-1",
      content: [],
      append_seq: 1,
      revision: 2,
      status: "applied",
    };
    const leaves = merged.flatMap((m) =>
      projectTurnTimeline(m.cards![0].data.output, [receipt], "client:r1")
        .filter((r) => r.kind === "user")
        .map((r) => ({ parent: m.id, id: r.messageId })),
    );
    expect(leaves).toHaveLength(2); // Negative control: the old union duplicates parents.
    live[0].cards![0].data.status = "in_progress";
    live[0].msgStatus = "generating";
    captureResumedTurn(live, {});
    const reconciled = reconcileHistorySnapshot(live, saved);
    expect(reconciled).toHaveLength(1);
    expect(reconciled[0]).toBe(live[0]);
    expect(
      projectTurnTimeline(
        reconciled[0].cards![0].data.output,
        [receipt],
        "client:r1",
      ).filter((row) => row.kind === "user"),
    ).toHaveLength(1);
  });

  it("keeps empty failed response beside its user in a complete snapshot", () => {
    const saved = T.convertMessages(
      [
        raw("u1", "user", 1, { qwenpaw_turn_state: { status: "failed" } }),
        raw("u2", "user", 2),
        raw("a2", "assistant", 2),
      ],
      true,
    );
    expect(saved.map((m) => m.id)).toEqual([
      "u1",
      "history-turn:client:r1",
      "u2",
      "history-turn:client:r2",
    ]);
    expect(saved[1].cards![0].data.output).toEqual([]);
    // A generic carry-over append would move the failed card after turn 2.
    const pendingFailure = { ...saved[1], id: "local-failed", history: false };
    const carried = T.mergeHistoryMessages(
      saved.filter((_, i) => i !== 1),
      [pendingFailure],
    );
    expect(carried.map((m) => m.id)).toEqual([
      "u1",
      "u2",
      "history-turn:client:r2",
      "local-failed",
    ]);
  });

  it("full legacy snapshots replace cleanly but repeated fragment-style merge accumulates wire IDs", () => {
    const snapshot = (version: number) =>
      T.convertMessages(
        [
          {
            id: `wire-u${version}`,
            role: "user",
            content: "same text",
            metadata: { original_id: "old-user" },
          },
          {
            id: `wire-a${version}`,
            role: "assistant",
            content: "same text",
            metadata: { original_id: "old-reply" },
          },
        ],
        true,
      );
    const first = snapshot(1),
      second = snapshot(2),
      third = snapshot(3);
    expect(first.map((m) => m.id)).toEqual(second.map((m) => m.id));
    expect(third[1].cards![0].data.output).toHaveLength(1);
    const combined = T.mergeHistoryMessages(
      T.mergeHistoryMessages(first, second),
      third,
    );
    expect(combined[1].cards![0].data.output).toHaveLength(3);
    const replaced = reconcileHistorySnapshot(
      reconcileHistorySnapshot(first, second),
      third,
    );
    expect(replaced[1].cards![0].data.output).toHaveLength(1);
  });

  it("latest complete snapshot is bounded while retaining all local terminal turns is not", () => {
    const all = Array.from({ length: 12 }, (_, n) =>
      T.convertMessages([
        raw(`u${n + 1}`, "user", n + 1),
        raw(`a${n + 1}`, "assistant", n + 1),
      ]),
    ).flat();
    const latest = all.slice(-10);
    expect(latest).toHaveLength(10);
    expect(T.mergeHistoryMessages(latest, all)).toHaveLength(24);
    expect(reconcileHistorySnapshot(all, latest)).toHaveLength(10);
    let previous: typeof all = [];
    for (let n = 1; n <= 100; n += 1) {
      const pair = T.convertMessages([
        raw(`u${n}`, "user", n),
        raw(`a${n}`, "assistant", n),
      ]);
      const cards = pair[1].cards;
      pair[1].cards = [];
      pair[1].msgStatus = "generating";
      captureLiveTurn(pair, pair[0].cards![0].data.input[0], `r${n}`, {});
      pair[1].cards = cards;
      pair[1].msgStatus = "finished";
      previous.push(...pair);
      const snapshot = T.convertMessages(
        Array.from({ length: Math.min(n, 5) }, (_, i) => {
          const turn = n - Math.min(n, 5) + i + 1;
          return [
            raw(`u${turn}`, "user", turn),
            raw(`a${turn}`, "assistant", turn),
          ];
        }).flat(),
        true,
      );
      previous = reconcileHistorySnapshot(previous, snapshot);
      expect(hasPendingLiveTurn(previous)).toBe(false);
      expect(previous).toHaveLength(Math.min(n, 5) * 2);
    }
  });
});

it("owns the failed receipt on the retained historical suffix", () => {
  const make = (role: string, text: string, frag = false) =>
    msg({
      role,
      id: role === "user" ? "q" : "a",
      content: [{ type: "text", text }],
      metadata: {
        qwenpaw_transcript_position: {
          turn_id: "t",
          turn_seq: 1,
          ordinal: role === "user" ? 0 : 1,
        },
        qwenpaw_history_fragment: frag
          ? {
              content_start: 0,
              content_end: 1,
              content_total: 1,
              text_start: 2,
              text_end: 4,
              text_total: 4,
              text_content_index: 0,
            }
          : undefined,
      },
    });
  const r = {
    turn_id: "t",
    client_message_id: "c",
    user_message_id: "s",
    append_seq: 1,
    revision: 2,
    status: "failed" as const,
    content: [{ type: "text" as const, text: "followup" }],
  };
  const prev = T.convertMessages(
    [make("user", "question"), make("assistant", "abcd")],
    false,
    "scope",
  ).map((m, i) => ({ ...m, id: i ? "sdk-a" : "sdk-u" }));
  const live = {
    scope: [r, { ...r, client_message_id: "stale", user_message_id: "stale" }],
  };
  for (const receipts of [[r], [], undefined]) {
    const tail = T.convertMessages(
      [make("assistant", "cd", true)],
      true,
      "scope",
      {},
      receipts
        ? {
            active_turn_id: null,
            needs_sync: false,
            receipts_by_turn: { t: receipts },
          }
        : undefined,
    );
    const latest = reconcileHistorySnapshot(prev, tail);
    const merged = retainReadingWindow(prev, latest, {
      id: "sdk-a",
      offsetTop: -80,
    })!.turnRows.flat();
    const { metadata, output } = merged[1].cards![0].data;
    expect(output[0].content[0].text).toBe("abcd");
    expect(selectTurnSteerReceipts(live.scope, "t", metadata, output)).toEqual(
      receipts ?? [],
    );
    expect(getNavigationUsers(merged, live).map((u) => u.messageId)).toEqual([
      "sdk-u",
      ...(receipts ?? []).map((x) => x.user_message_id),
    ]);
  }
});

it.each([false, true])(
  "keeps a retained SDK turn in place across question fragments (include reply=%s)",
  (includeReply) => {
    const reply = msg({
      id: "bresponse",
      role: "assistant",
      content: "response",
      metadata: {
        qwenpaw_transcript_position: { turn_id: "B", turn_seq: 2, ordinal: 1 },
      },
    });
    const previous = T.convertMessages(
      [
        msg({ id: "A", role: "user", content: "first" }),
        msg({ id: "resp", role: "assistant", content: "hello" }),
        msg({
          id: "sdkB",
          role: "user",
          content: "abc",
          metadata: { qwenpaw_client_message_id: "B" },
        }),
        reply,
      ],
      false,
    );
    const latest = reconcileHistorySnapshot(
      previous,
      T.convertMessages([reply], true),
    );
    const retained = retainReadingWindow(previous, latest, {
      id: "A",
      offsetTop: -2,
    })!;
    expect(retained.partialId).toBe("history-turn:B");
    let rows = retained.turnRows;
    for (const start of [2, 1, 0]) {
      const question = msg({
        id: "B",
        role: "user",
        content: [{ type: "text", text: "abc"[start] }],
        metadata: {
          qwenpaw_client_message_id: "B",
          qwenpaw_transcript_position: {
            turn_seq: 2,
            turn_id: "B",
            ordinal: 0,
          },
          qwenpaw_history_fragment: {
            content_start: 0,
            content_end: 1,
            content_total: 1,
            text_content_index: 0,
            text_start: start,
            text_end: start + 1,
            text_total: 3,
          },
        },
      });
      const page = T.convertMessages(
        includeReply && start === 2 ? [question, reply] : [question],
        true,
      );
      rows = splitHistoryMessagesIntoTurnRows(
        T.mergeHistoryMessages(page, rows.flat()),
      );
      expect(partialPageOwner(page[0], rows)).toBe(start ? "sdkB" : undefined);
      expect(rows.flat().map((m) => m.id)).toEqual(previous.map((m) => m.id));
      expect(rows[1][0].cards![0].data.input[0].content[0].text).toBe(
        "abc".slice(start),
      );
    }
  },
);

it.each([
  "completed",
  "streaming",
  "before-first-event",
  "completed-offline",
  "failed-offline",
])(
  "aligns the SDK turn before a split question when its prefix shares a page (%s)",
  (phase) => {
    const offline = phase.endsWith("-offline");
    const running = phase !== "completed" && !offline;
    const visit = {};
    const raw = (
      turn: number,
      role = "user",
      start?: number,
      receipt = "r" + turn,
    ) =>
      msg({
        id: role + turn,
        role,
        content: [
          {
            type: "text",
            text:
              start === undefined ? "abcdef" : "abcdef".slice(start, start + 2),
          },
        ],
        metadata: {
          qwenpaw_transcript_position: {
            turn_id: "t" + turn,
            turn_seq: turn,
            ordinal: role === "user" ? 0 : 1,
          },
          qwenpaw_client_message_id: receipt,
          qwenpaw_turn_state: {
            status:
              turn === 2 && phase === "failed-offline"
                ? "failed"
                : running && turn === 2
                ? "running"
                : "completed",
          },
          qwenpaw_history_fragment:
            start === undefined
              ? undefined
              : {
                  content_start: 0,
                  content_end: 1,
                  content_total: 1,
                  text_start: start,
                  text_end: start + 2,
                  text_total: 6,
                  text_content_index: 0,
                },
        },
      });
    const pair = (i: number) => [raw(i), raw(i, "assistant")];
    const previous = T.convertMessages([...pair(1), ...pair(2)], false);
    for (const m of previous) {
      m.id = "sdk-" + m.id;
      const data = m.cards![0].data;
      delete (data.input ?? data.output)[0].metadata
        .qwenpaw_transcript_position;
    }
    const writer = previous[3];
    if (running || offline) {
      const cards = writer.cards;
      writer.cards = [];
      writer.msgStatus = "generating";
      expect(
        captureLiveTurn(
          previous,
          previous[2].cards![0].data.input[0],
          "r2",
          visit,
        ),
      ).toBeDefined();
      if (phase === "streaming") writer.cards = cards;
    }
    if (phase === "failed-offline") {
      // A fresh SDK request may carry the receipt only on the captured owner.
      delete previous[2].cards![0].data.input[0].metadata
        .qwenpaw_client_message_id;
    }
    const disconnected = offline
      ? getPendingHistoryWriter(previous, visit)
      : undefined;
    if (offline) expect(disconnected?.receipt).toBe("r2");
    const latest = reconcileHistorySnapshot(
      previous,
      T.convertMessages(
        [running ? raw(2, "user", 4) : raw(2, "assistant")],
        true,
      ),
      true,
      disconnected,
    );
    // The session refresh and the window transform both reconcile the snapshot.
    const visible =
      phase === "before-first-event" || offline
        ? reconcileHistorySnapshot(previous, latest, true, disconnected)
        : latest;
    let current = retainReadingWindow(previous, visible, {
      id: previous[1].id,
      offsetTop: -5,
    })!.turnRows.flat();
    for (const start of running ? [2, 0] : [4, 2, 0]) {
      const page = T.convertMessages(
        [...(start === 0 ? pair(1) : []), raw(2, "user", start)],
        true,
      );
      if (offline && start === 4) {
        const unrelated = raw(3, "user", start, "r2");
        const separate = T.mergeHistoryMessages(
          T.convertMessages([unrelated], true),
          current,
          "prepend",
        );
        expect(separate).toContain(writer);
        expect(separate.some((m) => m.id === "history-turn:t2")).toBe(true);
      }
      if (phase === "before-first-event" && start === 2) {
        const unrelated = { ...writer, id: "another-writer" };
        const separate = T.mergeHistoryMessages(
          page,
          [...current.slice(0, 3), unrelated],
          "prepend",
        );
        expect(separate).toContain(unrelated);
        expect(separate.some((m) => m.id === "history-turn:t2")).toBe(true);
      }
      current = T.mergeHistoryMessages(page, current, "prepend");
      expect(current.map((m) => m.id)).toEqual(previous.map((m) => m.id));
      expect(current[2].cards![0].data.input[0].content[0].text).toBe(
        "abcdef".slice(start),
      );
      if (running) expect(current[3]).toBe(writer);
      if (offline) {
        expect(current[3].cards![0].data.status).toBe(
          phase === "failed-offline" ? "failed" : "completed",
        );
        expect(current[3].cards![0].data.output[0].content[0].text).toBe(
          "abcdef",
        );
        expect(writer.cards).toEqual([]);
      }
    }
    expect(historyPagingId(current[0])).toBe("user1");
    expect(current[1].cards![0].data.output).toHaveLength(1);
  },
);
