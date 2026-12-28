/**
 * useInboxData — inbox event mapping, polling lifecycle, read/delete
 * bookkeeping. Regression family: inbox badge accuracy and message
 * lifecycle (read state must stay consistent with unread counters).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import i18next from "i18next";
import { renderHook, act, waitFor } from "@testing-library/react";

const mocks = vi.hoisted(() => ({
  getInboxEvents: vi.fn(),
  markInboxRead: vi.fn(),
  deleteInboxEvent: vi.fn(),
  agents: [] as unknown[],
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
    i18n: { language: "en" },
  }),
}));

vi.mock("../../../api", () => ({
  default: {
    getInboxEvents: (...a: unknown[]) => mocks.getInboxEvents(...a),
    markInboxRead: (...a: unknown[]) => mocks.markInboxRead(...a),
    deleteInboxEvent: (...a: unknown[]) => mocks.deleteInboxEvent(...a),
  },
}));

vi.mock("../../../stores/agentStore", () => ({
  useAgentStore: (selector?: (s: { agents: unknown[] }) => unknown) =>
    selector ? selector({ agents: mocks.agents }) : { agents: mocks.agents },
}));

import { mapEventToPushMessage, useInboxData } from "./useInboxData";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, reject, resolve };
}

function event(overrides: Record<string, unknown> = {}) {
  return {
    id: "e-1",
    source_id: "source-1",
    source_type: "cron",
    event_type: "cron",
    title: "Job done",
    body: "Ran successfully duration=1234ms.",
    status: "success",
    severity: "info",
    read: false,
    agent_id: "default",
    created_at: 1000,
    payload: {},
    ...overrides,
  };
}

beforeEach(() => {
  mocks.getInboxEvents.mockReset().mockResolvedValue({
    events: [],
    total: 0,
    unread_count: 0,
  });
  mocks.markInboxRead.mockReset().mockResolvedValue({});
  mocks.deleteInboxEvent.mockReset().mockResolvedValue({ deleted: true });
  mocks.agents = [];
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useInboxData", () => {
  it.each(["read", "all", "delete"])(
    "does not debit a newer poll twice after %s",
    async (action) => {
      const pending = deferred<{ deleted: boolean }>();
      mocks.getInboxEvents.mockResolvedValueOnce({
        events: [event({ id: "a" }), event({ id: "b" })],
        total: 2,
        unread_count: 2,
      });
      const { result } = renderHook(() => useInboxData({}));
      await waitFor(() =>
        expect(result.current.summary.pushMessages.unread).toBe(2),
      );
      mocks.markInboxRead.mockReturnValueOnce(pending.promise);
      mocks.deleteInboxEvent.mockReturnValueOnce(pending.promise);
      const write =
        action === "delete"
          ? result.current.deleteMessages(["a"])
          : action === "all"
          ? result.current.markAllMessagesAsRead()
          : result.current.markMessageAsRead("a");
      const events =
        action === "delete"
          ? [event({ id: "b" })]
          : [
              event({ id: "a", read: true }),
              event({ id: action === "all" ? "new" : "b" }),
            ];
      mocks.getInboxEvents.mockResolvedValueOnce({
        events,
        total: events.length,
        unread_count: 1,
      });
      await act(async () => {
        await result.current.refreshPushMessages();
      });
      mocks.getInboxEvents.mockRejectedValueOnce(new Error("offline"));
      await act(async () => {
        pending.resolve({ deleted: true });
        await write;
      });
      expect(result.current.summary.pushMessages).toEqual({
        total: events.length,
        unread: 1,
      });
      expect(
        result.current.pushMessages.filter((row) => !row.read),
      ).toHaveLength(1);
    },
  );

  it("retains offline data but revokes rows, counts and writes until a successful read", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "a", read: false })],
      total: 1,
      unread_count: 1,
    });
    const { result, rerender } = renderHook(
      (agentId: string) => useInboxData({ agentId }),
      { initialProps: "agent1" },
    );
    await waitFor(() => expect(result.current.pushMessages).toHaveLength(1));
    const refresh = async () =>
      act(async () => {
        await result.current.refreshPushMessages();
      });
    mocks.getInboxEvents.mockRejectedValueOnce(new Error("offline"));
    await refresh();
    expect(result.current.pushMessages).toHaveLength(1);
    mocks.getInboxEvents.mockRejectedValueOnce(
      Object.assign(new Error("denied"), { status: 403 }),
    );
    await refresh();
    expect(result.current.accessLost).toBe(true);
    expect(result.current.pushMessages).toHaveLength(0);
    expect(result.current.summary.pushMessages).toEqual({
      total: 0,
      unread: 0,
    });
    await result.current.markAllMessagesAsRead();
    await result.current.deleteMessages(["a"]);
    expect(mocks.deleteInboxEvent).not.toHaveBeenCalled();
    await refresh();
    expect(result.current.accessLost).toBe(false);
    expect(result.current.summary.pushMessages.unread).toBe(1);
    mocks.getInboxEvents.mockRejectedValueOnce(new Error("offline"));
    rerender("agent2");
    expect(result.current.summary.pushMessages.unread).toBe(0);
    await waitFor(() => expect(result.current.error).toBe("offline"));
    await result.current.markAllMessagesAsRead();
    expect(mocks.markInboxRead).not.toHaveBeenCalled();
  });
  it("keeps local messages and reports an isolated community source failure until recovery", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "local-cron" })],
      total: 1,
      unread_count: 1,
      source_errors: { community: "community_history_unavailable" },
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() =>
      expect(result.current.error).toBe("community_history_unavailable"),
    );
    expect(result.current.pushMessages.map((message) => message.id)).toEqual([
      "local-cron",
    ]);
    expect(result.current.summary.pushMessages).toEqual({
      total: 1,
      unread: 1,
    });

    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "local-cron" })],
      total: 1,
      unread_count: 1,
    });
    await act(async () => {
      await result.current.refreshPushMessages();
    });
    expect(result.current.error).toBeNull();
    expect(result.current.pushMessages[0].id).toBe("local-cron");
  });

  it("never exposes an idle zero total while the next page is pending", async () => {
    const next = deferred<unknown>();
    mocks.getInboxEvents
      .mockResolvedValueOnce({ events: [event()], total: 420 })
      .mockReturnValueOnce(next.promise);
    const frames: Array<[boolean, number]> = [];
    const { result, rerender } = renderHook(
      (page: number) => {
        const data = useInboxData({ page, pageSize: 5 });
        if (page === 84)
          frames.push([
            data.pushMessagesLoading,
            data.summary.pushMessages.total,
          ]);
        return data;
      },
      { initialProps: 1 },
    );
    await waitFor(() =>
      expect(result.current.summary.pushMessages.total).toBe(420),
    );
    rerender(84);
    expect(frames[0]).toEqual([true, 0]);
    expect(mocks.getInboxEvents).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 415 }),
    );
    await act(async () => next.reject(new Error("offline")));
    expect(result.current.pushMessagesLoading).toBe(false);
    expect(result.current.error).toBe("offline");
    mocks.getInboxEvents.mockResolvedValueOnce({ events: [], total: 410 });
    await act(async () => {
      await result.current.refreshPushMessages();
    });
    expect(result.current.summary.pushMessages.total).toBe(410);
    expect(result.current.pushMessagesLoading).toBe(false);
  });

  it("requests the selected server page and preserves totals beyond the old 200-message window", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [
        event({
          id: "old-community",
          source_type: "community",
          agent_id: "",
          event_type: "mention",
          body: "Keep duration=1234ms.",
          payload: { sender: { id: "member-7", name: "Maintainer" } },
        }),
      ],
      total: 405,
      unread_count: 18,
    });
    const { result } = renderHook(() =>
      useInboxData({
        sourceType: "community",
        agentId: "wrong-agent",
        page: 42,
        pageSize: 5,
      }),
    );
    await waitFor(() => expect(result.current.pushMessages).toHaveLength(1));
    expect(mocks.getInboxEvents).toHaveBeenCalledWith(
      expect.objectContaining({
        source_types: ["community"],
        agent_id: undefined,
        offset: 205,
        limit: 5,
        exclude_acl_pending: true,
      }),
    );
    expect(result.current.summary.pushMessages).toEqual({
      total: 405,
      unread: 18,
    });
    const item = result.current.pushMessages[0];
    expect(item.sender.username).toBe("Maintainer");
    expect(item.sender.userId).toBe("member-7");
    expect(item.metadata?.agentId).toBeUndefined();
    expect(item.channelType).toBe("community");
    expect(item.content).toBe("Keep duration=1234ms.");
  });

  it("passes unread_only to the API when unreadOnly is enabled", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "unread-1", read: false })],
      total: 1,
      unread_count: 1,
    });
    const { result } = renderHook(() => useInboxData({ unreadOnly: true }));
    await waitFor(() => expect(result.current.pushMessages).toHaveLength(1));
    expect(mocks.getInboxEvents).toHaveBeenCalledWith(
      expect.objectContaining({ unread_only: true }),
    );
  });

  it("marks all community messages read within the selected source and returns the server's full count", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ source_type: "community", agent_id: "" })],
      total: 450,
      unread_count: 250,
    });
    mocks.markInboxRead.mockResolvedValue({ updated: 250 });
    const { result } = renderHook(() =>
      useInboxData({
        sourceType: "community",
        agentId: "old-agent",
        pageSize: 5,
      }),
    );
    await waitFor(() => expect(result.current.pushMessages).toHaveLength(1));
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ source_type: "community", agent_id: "", read: true })],
      total: 450,
      unread_count: 0,
    });
    let count = 0;
    await act(async () => {
      count = await result.current.markAllMessagesAsRead();
    });
    expect(mocks.markInboxRead).toHaveBeenCalledWith({
      all: true,
      source_types: ["community"],
    });
    expect(count).toBe(250);
  });

  it("ignores an old request after the user changes the source filter", async () => {
    let resolveOld!: (result: unknown) => void;
    mocks.getInboxEvents.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveOld = resolve;
        }),
    );
    const { result, rerender } = renderHook(
      ({ sourceType }) => useInboxData({ sourceType }),
      { initialProps: { sourceType: "cron" } },
    );
    const oldSignal = mocks.getInboxEvents.mock.calls[0][0]
      .signal as AbortSignal;
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "community", source_type: "community" })],
      total: 1,
    });
    rerender({ sourceType: "community" });
    await waitFor(() =>
      expect(result.current.pushMessages[0]?.id).toBe("community"),
    );
    await act(async () => {
      resolveOld({ events: [event({ id: "stale" })], total: 1 });
    });
    expect(oldSignal.aborted).toBe(true);
    expect(result.current.pushMessages[0].id).toBe("community");
  });

  it("acknowledges a notification outside this page once and reconciles from the server", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event()],
      total: 2,
      unread_count: 2,
    });
    mocks.markInboxRead.mockImplementation(async () => {
      mocks.getInboxEvents.mockResolvedValue({
        events: [event()],
        total: 2,
        unread_count: 1,
      });
      return {};
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => expect(result.current.pushMessages).toHaveLength(1));
    await act(async () => {
      await Promise.all([
        result.current.markMessageAsRead("outside"),
        result.current.markMessageAsRead("outside"),
      ]);
    });
    expect(mocks.markInboxRead).toHaveBeenCalledTimes(1);
    expect(mocks.markInboxRead).toHaveBeenCalledWith({
      event_ids: ["outside"],
    });
    await waitFor(() =>
      expect(result.current.summary.pushMessages.unread).toBe(1),
    );
    expect(result.current.pushMessages[0].read).toBe(false);
  });
  it("does not mark a message locally when the server rejects the read", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event()],
      total: 1,
      unread_count: 1,
    });
    mocks.markInboxRead.mockRejectedValue(new Error("offline"));
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => expect(result.current.pushMessages).toHaveLength(1));
    await act(async () => {
      result.current.markMessageAsRead("e-1");
    });
    expect(result.current.pushMessages[0].read).toBe(false);
    expect(result.current.summary.pushMessages.unread).toBe(1);
    expect(result.current.error).toBe("offline");
  });

  it("loads push messages on mount and sorts newest first", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [
        event({ id: "older", created_at: 1000 }),
        event({ id: "newer", created_at: 2000 }),
      ],
      total: 2,
      unread_count: 2,
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(2);
    });
    expect(result.current.pushMessages[0].id).toBe("newer");
    expect(result.current.summary.pushMessages).toEqual({
      total: 2,
      unread: 2,
    });
  });

  it("filters out non-push and ACL-pending events", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [
        event({ id: "keep", source_type: "cron" }),
        event({ id: "not-push", source_type: "other" }),
        event({
          id: "acl-pending",
          source_type: "mail",
          payload: { acl_status: "pending" },
        }),
      ],
      total: 3,
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(1);
    });
    expect(result.current.pushMessages[0].id).toBe("keep");
  });

  it.each([undefined, NaN, 0, Infinity, -1, 1797995769670])(
    "does not invent a creation time for %s",
    (created_at) => {
      const mapped = mapEventToPushMessage(
        event({ created_at }),
        (name) => name,
        i18next.t,
      );
      expect(mapped.createdAt).toBeNull();
    },
  );
  it("localizes only the scheduler-generated agent success body", async () => {
    const body = "Agent cron task finished successfully.";
    mocks.getInboxEvents.mockResolvedValue({
      events: ["agent", "text"].map((task_type) =>
        event({
          id: task_type,
          event_type: "cron_result",
          body,
          payload: { task_type, save_result_to_inbox: true },
        }),
      ),
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => expect(result.current.pushMessages).toHaveLength(2));
    const messages = result.current.pushMessages;
    expect(messages.find((m) => m.id === "agent")?.content).toMatch(
      /^inbox[.]cronAgentSuccess:/,
    );
    expect(messages.find((m) => m.id === "text")?.content).toBe(body);
  });

  it("maps heartbeat events to a status-specific summary", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [
        event({
          id: "hb",
          source_type: "heartbeat",
          status: "success",
          body: "ignored",
        }),
      ],
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(1);
    });
    const msg = result.current.pushMessages[0];
    expect(msg.content).toBe("inbox.heartbeatSuccess");
    expect(msg.channelType).toBe("heartbeat");
    expect(msg.channelName).toBe("Heartbeat");
  });

  it("strips execution-time text from cron message bodies", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "c", body: "All good duration=1234ms." })],
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(1);
    });
    expect(result.current.pushMessages[0].content).toBe("All good");
  });

  it("marks error severity as high priority and error body text too", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [
        event({ id: "sev", severity: "error", body: "boom" }),
        event({ id: "body", body: "❌ something broke" }),
      ],
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(2);
    });
    const byId = Object.fromEntries(
      result.current.pushMessages.map((m) => [m.id, m]),
    );
    expect(byId.sev.metadata!.priority).toBe("high");
    expect(byId.body.metadata!.priority).toBe("high");
  });

  it("maps skill auto-sync events with a sync summary", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [
        event({
          id: "sync",
          source_type: "skill_autoupdate",
          event_type: "auto_sync",
          body: "fallback",
          payload: {
            synced: [{ skill: "weather", agents: ["a1"] }],
            failed: [{ skill: "broken", agents: ["a2"] }],
          },
        }),
      ],
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(1);
    });
    const msg = result.current.pushMessages[0];
    expect(msg.title).toBe("inbox.skillAutoSyncTitle");
    expect(msg.content).toContain("inbox.skillAutoSynced");
    expect(msg.content).toContain("inbox.skillAutoSyncFailed");
    expect(msg.channelType).toBe("skill");
  });

  it("maps builtin auto-update events separately from auto-sync", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [
        event({
          id: "upd",
          source_type: "skill_autoupdate",
          event_type: "auto_update",
          payload: {
            pool_updated: [{ skill: "s1", from_version: "1", to_version: "2" }],
          },
        }),
      ],
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(1);
    });
    const msg = result.current.pushMessages[0];
    expect(msg.title).toBe("inbox.skillBuiltinAutoUpdateTitle");
    expect(msg.content).toContain("inbox.skillBuiltinUpdated");
  });

  it("resolves the agent display name for known agents", async () => {
    // getAgentDisplayName reads agent.name (fallback: id)
    mocks.agents = [{ id: "agent-9", name: "Help Bot" }];
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "x", agent_id: "agent-9" })],
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(1);
    });
    expect(result.current.pushMessages[0].sender.username).toBe("Help Bot");
  });

  it("falls back to the default agent display name", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "x", agent_id: "default" })],
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(1);
    });
    expect(result.current.pushMessages[0].sender.username).toBe(
      "agent.defaultDisplayName",
    );
  });

  it("falls back to the raw agent id for unknown agents", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "x", agent_id: "mystery-agent" })],
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(1);
    });
    expect(result.current.pushMessages[0].sender.username).toBe(
      "mystery-agent",
    );
  });

  it("polls on an interval while visible", async () => {
    vi.useFakeTimers();
    mocks.getInboxEvents.mockResolvedValue({ events: [], total: 0 });
    renderHook(() => useInboxData());
    await act(async () => {
      await Promise.resolve();
    });
    const initialCalls = mocks.getInboxEvents.mock.calls.length;
    await act(async () => {
      vi.advanceTimersByTime(6000);
    });
    expect(mocks.getInboxEvents.mock.calls.length).toBe(initialCalls + 1);
    vi.useRealTimers();
  });

  it("reuses a slow request instead of invalidating it on every poll", async () => {
    vi.useFakeTimers();
    const slowRequest = deferred<{
      events: ReturnType<typeof event>[];
      total: number;
      unread_count: number;
    }>();
    mocks.getInboxEvents.mockReturnValue(slowRequest.promise);
    const { result } = renderHook(() => useInboxData());

    await act(async () => {
      vi.advanceTimersByTime(18000);
    });
    expect(mocks.getInboxEvents).toHaveBeenCalledTimes(1);

    await act(async () => {
      slowRequest.resolve({
        events: [event({ id: "slow-success" })],
        total: 1,
        unread_count: 1,
      });
      await slowRequest.promise;
    });
    expect(result.current.pushMessages.map((message) => message.id)).toEqual([
      "slow-success",
    ]);
    expect(result.current.pushMessagesLoading).toBe(false);

    mocks.getInboxEvents.mockResolvedValue({ events: [], total: 0 });
    await act(async () => {
      vi.advanceTimersByTime(6000);
      await Promise.resolve();
    });
    expect(mocks.getInboxEvents).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });

  it("marks a single message as read and decrements unread", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "m1", read: false })],
      total: 1,
      unread_count: 1,
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.summary.pushMessages.unread).toBe(1);
    });
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "m1", read: true })],
      total: 1,
      unread_count: 0,
    });
    await act(async () => {
      result.current.markMessageAsRead("m1");
      await Promise.resolve();
    });
    expect(mocks.markInboxRead).toHaveBeenCalledWith({ event_ids: ["m1"] });
    expect(result.current.pushMessages[0].read).toBe(true);
    expect(result.current.summary.pushMessages.unread).toBe(0);
  });

  it("marks all messages as read via the backend all flag", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "m1" }), event({ id: "m2", read: true })],
      total: 2,
      unread_count: 1,
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(2);
    });
    mocks.getInboxEvents.mockResolvedValue({
      events: [
        event({ id: "m1", read: true }),
        event({ id: "m2", read: true }),
      ],
      total: 2,
      unread_count: 0,
    });
    let count = -1;
    await act(async () => {
      count = await result.current.markAllMessagesAsRead();
    });
    expect(mocks.markInboxRead).toHaveBeenCalledWith({ all: true });
    expect(count).toBe(1);
    expect(result.current.summary.pushMessages.unread).toBe(0);
    expect(result.current.pushMessages.every((m) => m.read)).toBe(true);
  });

  it("deletes selected messages from the list", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "a", read: false }), event({ id: "b", read: true })],
      total: 2,
      unread_count: 1,
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessages.length).toBe(2);
    });
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "b", read: true })],
      total: 1,
      unread_count: 0,
    });
    await act(async () => {
      await result.current.deleteMessages(["a", " a ", ""]);
    });
    expect(mocks.deleteInboxEvent).toHaveBeenCalledWith("a");
    expect(result.current.pushMessages.map((m) => m.id)).toEqual(["b"]);
  });

  it("does not drop an unconfirmed deletion or report a list load failure", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "a" })],
      total: 1,
      unread_count: 1,
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => expect(result.current.pushMessages).toHaveLength(1));
    mocks.deleteInboxEvent.mockResolvedValueOnce({ deleted: false });
    await act(async () => {
      expect(await result.current.deleteMessages(["a"])).toEqual([]);
    });
    expect(result.current.summary.pushMessages).toEqual({
      total: 1,
      unread: 1,
    });
    expect(result.current.pushMessages[0].id).toBe("a");
    expect(result.current.pushMessagesError).toBeNull();
  });
  it("identifies the successful IDs after a partial deletion", async () => {
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "a" }), event({ id: "b" })],
      total: 2,
      unread_count: 2,
    });
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => expect(result.current.pushMessages).toHaveLength(2));
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "a" })],
      total: 1,
      unread_count: 1,
    });
    mocks.deleteInboxEvent.mockRejectedValueOnce(new Error("offline"));

    await act(async () => {
      expect(await result.current.deleteMessages(["a", "b"])).toEqual(["b"]);
    });
    expect(result.current.pushMessages.map((message) => message.id)).toEqual([
      "a",
    ]);
  });

  it("re-syncs list and badge from server data on the next poll after delete", async () => {
    vi.useFakeTimers();
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "a", read: false }), event({ id: "b", read: true })],
      total: 2,
      unread_count: 1,
    });
    const { result } = renderHook(() => useInboxData());
    await act(async () => {
      for (let i = 0; i < 5; i += 1) await Promise.resolve();
    });
    expect(result.current.pushMessages.length).toBe(2);
    // Server state after the deletion: only message b remains.
    mocks.getInboxEvents.mockResolvedValue({
      events: [event({ id: "b", read: true })],
      total: 1,
      unread_count: 0,
    });
    await act(async () => {
      await result.current.deleteMessages(["a"]);
    });
    expect(result.current.pushMessages.map((m) => m.id)).toEqual(["b"]);
    // The 6s poll rewrites list and badge from the server response,
    // independent of local setState updater timing.
    await act(async () => {
      vi.advanceTimersByTime(6000);
    });
    expect(result.current.summary.pushMessages).toEqual({
      total: 1,
      unread: 0,
    });
    expect(result.current.pushMessages.map((m) => m.id)).toEqual(["b"]);
    vi.useRealTimers();
  });

  it("returns no deleted IDs for an empty id list without API calls", async () => {
    const { result } = renderHook(() => useInboxData());
    await act(async () => {
      expect(await result.current.deleteMessages(["", "  "])).toEqual([]);
    });
    expect(mocks.deleteInboxEvent).not.toHaveBeenCalled();
  });

  it("exposes an initial fetch failure and recovers on retry", async () => {
    const failure = new Error("offline");
    mocks.getInboxEvents.mockRejectedValueOnce(failure).mockResolvedValueOnce({
      events: [event({ id: "recovered" })],
      total: 1,
      unread_count: 1,
    });
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const { result } = renderHook(() => useInboxData());
    await waitFor(() => {
      expect(result.current.pushMessagesLoading).toBe(false);
    });
    expect(result.current.pushMessages).toEqual([]);
    expect(result.current.pushMessagesError).toBe(failure);
    expect(errSpy).toHaveBeenCalled();

    const refresh = result.current.refreshPushMessages;
    await act(async () => {
      await refresh();
    });
    expect(result.current.refreshPushMessages).toBe(refresh);
    expect(result.current.pushMessages.map((message) => message.id)).toEqual([
      "recovered",
    ]);
    expect(result.current.pushMessagesError).toBeNull();
    expect(result.current.pushMessagesLoading).toBe(false);
    errSpy.mockRestore();
  });

  it("ignores an older rejection after a newer retry succeeds", async () => {
    const older = deferred<{
      events: ReturnType<typeof event>[];
      total: number;
      unread_count: number;
    }>();
    const newer = deferred<{
      events: ReturnType<typeof event>[];
      total: number;
      unread_count: number;
    }>();
    mocks.getInboxEvents
      .mockReturnValueOnce(older.promise)
      .mockReturnValueOnce(newer.promise);
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const { result } = renderHook(() => useInboxData());
    const refresh = result.current.refreshPushMessages;

    let retry!: Promise<void>;
    act(() => {
      retry = refresh();
    });
    await act(async () => {
      newer.resolve({
        events: [event({ id: "newer" })],
        total: 1,
        unread_count: 1,
      });
      await retry;
    });
    await act(async () => {
      older.reject(new Error("late failure"));
      await older.promise.catch(() => undefined);
    });

    expect(result.current.refreshPushMessages).toBe(refresh);
    expect(result.current.pushMessages.map((message) => message.id)).toEqual([
      "newer",
    ]);
    expect(result.current.pushMessagesError).toBeNull();
    expect(result.current.pushMessagesLoading).toBe(false);
    expect(errSpy).not.toHaveBeenCalled();
    errSpy.mockRestore();
  });

  it("keeps stale rows after failure and clears the error on the next poll", async () => {
    vi.useFakeTimers();
    const failure = new Error("offline");
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      mocks.getInboxEvents.mockResolvedValueOnce({
        events: [event({ id: "stale" })],
        total: 1,
        unread_count: 1,
      });
      const { result } = renderHook(() => useInboxData());
      await act(async () => {
        for (let i = 0; i < 5; i += 1) await Promise.resolve();
      });
      expect(result.current.pushMessages.map((message) => message.id)).toEqual([
        "stale",
      ]);

      mocks.getInboxEvents.mockRejectedValueOnce(failure);
      await act(async () => {
        await result.current.refreshPushMessages();
      });
      expect(result.current.pushMessages.map((message) => message.id)).toEqual([
        "stale",
      ]);
      expect(result.current.pushMessagesError).toBe(failure);

      mocks.getInboxEvents.mockResolvedValue({
        events: [event({ id: "fresh" })],
        total: 1,
        unread_count: 1,
      });
      await act(async () => {
        vi.advanceTimersByTime(6000);
        for (let i = 0; i < 5; i += 1) await Promise.resolve();
      });
      expect(result.current.pushMessages.map((message) => message.id)).toEqual([
        "fresh",
      ]);
      expect(result.current.pushMessagesError).toBeNull();
    } finally {
      errSpy.mockRestore();
      vi.useRealTimers();
    }
  });

  it("keeps polling across visibility changes", async () => {
    vi.useFakeTimers();
    mocks.getInboxEvents.mockResolvedValue({ events: [], total: 0 });
    renderHook(() => useInboxData());
    await act(async () => {
      await Promise.resolve();
    });
    const callsBefore = mocks.getInboxEvents.mock.calls.length;
    act(() => {
      Object.defineProperty(document, "visibilityState", {
        value: "hidden",
        configurable: true,
      });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await act(async () => {
      vi.advanceTimersByTime(12000);
    });
    // Polling stopped while hidden
    expect(mocks.getInboxEvents.mock.calls.length).toBe(callsBefore);
    act(() => {
      Object.defineProperty(document, "visibilityState", {
        value: "visible",
        configurable: true,
      });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await act(async () => {
      await Promise.resolve();
      vi.advanceTimersByTime(6000);
    });
    // The visibility refresh and simultaneous poll tick share one request.
    expect(mocks.getInboxEvents.mock.calls.length).toBe(callsBefore + 1);
    await act(async () => {
      await Promise.resolve();
      vi.advanceTimersByTime(6000);
    });
    expect(mocks.getInboxEvents.mock.calls.length).toBe(callsBefore + 2);
    vi.useRealTimers();
  });
});
