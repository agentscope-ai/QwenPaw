import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setImmediate } from "node:timers/promises";
import { ChatRunLifecycle } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Execution/runLifecycle";
import { ApiError, request } from "../../api/request";
import {
  startAllBackgroundQueues,
  startBackgroundQueue,
} from "./backgroundQueue";
import {
  useMessageQueueStore,
  withBackgroundSendLock,
  withQueueControlLock,
  withSendLock,
} from "../../stores/messageQueueStore";
import {
  awaitInChatScope,
  awaitQueueAcceptance,
  pauseChatQueue,
  recoverSendingQueueHead,
  waitForChatStatusIdle,
  refreshHostInputs,
  restoreHostQueue,
  resumeChatQueue,
} from "./chatRunLifecycle";
import {
  hasBackgroundQueue,
  stopBackgroundQueue,
} from "./backgroundQueueRegistry";
vi.mock("../../api/request", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/request")>()),
  request: vi.fn(),
}));
vi.mock("./sessionApi", () => ({
  default: {
    getRealIdForSession: vi.fn(),
  },
}));
const key = "chat-a";
function run() {
  return new ChatRunLifecycle({
    runId: "run-a",
    source: "host-queue",
    sessionId: key,
    cancel: vi.fn(),
  });
}
function sendingHead() {
  const store = useMessageQueueStore.getState();
  store.enqueue(key, { text: "first", agentId: "agent-a" });
  store.enqueue(key, { text: "second", agentId: "agent-a" });
  const head = store.getQueue(key)[0];
  store.setItemStatus(key, head.id, "sending");
  return head;
}
beforeEach(() => {
  localStorage.clear();
  useMessageQueueStore.setState({
    queues: {},
    runStates: {},
  });
  vi.mocked(request).mockReset();
});
afterEach(() => vi.unstubAllGlobals());

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

describe("chat scope cancellation", () => {
  it("rejects promptly without waiting for a pending operation, and consumes its late rejection", async () => {
    const controller = new AbortController();
    const operation = deferred<void>();
    const pending = awaitInChatScope(operation.promise, controller.signal);
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    operation.reject(new Error("late network failure"));
    // The promise is already observed by awaitInChatScope; Vitest would report
    // an unhandled rejection if the cancellation path detached its handler.
    await Promise.resolve();
  });

  it("does not accept a resolved value when abort wins before its continuation", async () => {
    const controller = new AbortController();
    const pending = awaitInChatScope(
      Promise.resolve("headers"),
      controller.signal,
    );
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  });

  it("cleans its listener after normal success and propagates non-abort failure", async () => {
    const controller = new AbortController();
    const add = vi.spyOn(controller.signal, "addEventListener");
    const remove = vi.spyOn(controller.signal, "removeEventListener");
    await expect(
      awaitInChatScope(Promise.resolve("ok"), controller.signal),
    ).resolves.toBe("ok");
    expect(remove).toHaveBeenCalledWith("abort", add.mock.calls[0][1]);
    await expect(
      awaitInChatScope(Promise.reject(new Error("offline")), controller.signal),
    ).rejects.toThrow("offline");
    expect(remove).toHaveBeenCalledWith("abort", add.mock.calls[1][1]);
    add.mockRestore();
    remove.mockRestore();
  });
});

describe("lightweight chat status polling", () => {
  it("returns on idle without loading conversation history", async () => {
    const controller = new AbortController();
    vi.mocked(request).mockResolvedValue({ status: "idle" });

    await expect(
      waitForChatStatusIdle("chat/a", controller.signal, "agent-a"),
    ).resolves.toBe(true);
    expect(request).toHaveBeenCalledExactlyOnceWith("/chats/chat%2Fa/status", {
      headers: { "X-Agent-Id": "agent-a" },
      signal: controller.signal,
    });
  });

  it("stops after an in-flight status request is aborted", async () => {
    const controller = new AbortController();
    vi.mocked(request).mockImplementation(async () => {
      controller.abort();
      return { status: "running" };
    });

    await expect(
      waitForChatStatusIdle("chat-a", controller.signal, "agent-a"),
    ).resolves.toBe(false);
    expect(request).toHaveBeenCalledTimes(1);
  });
});

describe("background queue transport handoff", () => {
  let held: Set<string>;
  let workers: Promise<void>[];
  let finishFixtures: Array<() => void>;

  beforeEach(() => {
    held = new Set();
    workers = [];
    finishFixtures = [];
    vi.stubGlobal("navigator", {
      locks: {
        request: async (
          name: string,
          _options: unknown,
          callback: (lock: unknown) => Promise<unknown>,
        ) => {
          if (held.has(name)) return callback(null);
          held.add(name);
          try {
            return await callback({});
          } finally {
            held.delete(name);
          }
        },
      },
    });
    vi.mocked(request).mockResolvedValue({ status: "idle", messages: [] });
    useMessageQueueStore.getState().enqueue(key, {
      text: "first",
      agentId: "agent-a",
      backendSessionId: "runtime-a",
    });
    useMessageQueueStore.getState().enqueue(key, {
      text: "second",
      agentId: "agent-a",
      backendSessionId: "runtime-a",
    });
  });

  afterEach(async () => {
    stopBackgroundQueue();
    finishFixtures.forEach((finish) => finish());
    await Promise.allSettled(workers);
  });

  async function expectReleased() {
    await vi.waitFor(() => expect(held.size).toBe(0), { timeout: 1000 });
    expect(hasBackgroundQueue(key)).toBe(false);
    expect(
      await withBackgroundSendLock(key, () => "foreground acquired both"),
    ).toBe("foreground acquired both");
  }

  it("waits on status only before sending a pending input in another chat", async () => {
    const status = deferred<{ status: "idle" }>();
    vi.mocked(request).mockImplementationOnce(() => status.promise);
    const sent = vi.fn<typeof fetch>(async () => new Response(null));
    vi.stubGlobal("fetch", sent);
    finishFixtures.push(() => status.resolve({ status: "idle" }));
    const worker = startBackgroundQueue(key, "runtime-a", key);
    workers.push(worker);
    await vi.waitFor(() => expect(request).toHaveBeenCalled());
    expect(vi.mocked(request).mock.calls.map(([url]) => url)).toEqual([
      `/chats/${key}/status`,
    ]);
    expect(sent).not.toHaveBeenCalled();
    status.resolve({ status: "idle" });
    await worker;
    expect(sent).toHaveBeenCalledTimes(2);
    expect(vi.mocked(request).mock.calls.map(([url]) => url)).toEqual([
      `/chats/${key}/status`,
      `/chats/${key}/status`,
    ]);
  });

  it.each([200, 503])(
    "releases pending headers, keeps unknown receipt sending and cancels a late HTTP %s body",
    async (status) => {
      const headers = deferred<Response>();
      const fetchFixture = vi.fn<typeof fetch>(() => headers.promise);
      vi.stubGlobal("fetch", fetchFixture);
      const cancelFinished = deferred<void>();
      const cancel = vi.fn(() => cancelFinished.promise);
      const body = new ReadableStream<Uint8Array>({ cancel });
      const response = new Response(body, { status });
      finishFixtures.push(() => {
        cancelFinished.resolve();
        headers.resolve(response);
      });
      workers.push(startBackgroundQueue(key, "runtime-a", key));
      await vi.waitFor(() => expect(fetchFixture).toHaveBeenCalledTimes(1));
      expect(held).toEqual(
        new Set([`qwenpaw:queue-owner:${key}`, `qwenpaw:queue-send:${key}`]),
      );
      expect(fetchFixture).toHaveBeenCalledWith(
        "/api/console/chat",
        expect.objectContaining({ method: "POST" }),
      );
      expect(fetchFixture.mock.calls[0]).toHaveLength(2);
      expect(fetchFixture.mock.calls[0][1]).not.toHaveProperty("signal");
      stopBackgroundQueue(key);
      await expectReleased();
      expect(cancel).not.toHaveBeenCalled();
      expect(
        useMessageQueueStore
          .getState()
          .getQueue(key)
          .map((item) => item.status),
      ).toEqual(["sending", "pending"]);
      headers.resolve(response);
      await vi.waitFor(() => expect(cancel).toHaveBeenCalledTimes(1));
      expect(
        useMessageQueueStore
          .getState()
          .getQueue(key)
          .map((item) => item.status),
      ).toEqual(["sending", "pending"]);
      expect(useMessageQueueStore.getState().getRunState(key)).not.toBe(
        "error",
      );
      expect(fetchFixture).toHaveBeenCalledTimes(1);
    },
  );

  it("cancels a silent reader and releases both locks without awaiting its cancellation hook", async () => {
    const cancelFinished = deferred<void>();
    const cancel = vi.fn(() => cancelFinished.promise);
    const body = new ReadableStream<Uint8Array>({ cancel });
    finishFixtures.push(() => {
      cancelFinished.resolve();
    });
    const fetchFixture = vi.fn(async () => new Response(body));
    vi.stubGlobal("fetch", fetchFixture);
    workers.push(startBackgroundQueue(key, "runtime-a", key));
    await vi.waitFor(() => expect(body.locked).toBe(true));
    expect(held.size).toBe(2);
    stopBackgroundQueue(key);
    await expectReleased();
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(body.locked).toBe(false);
    expect(useMessageQueueStore.getState().getQueue(key)).toMatchObject([
      { text: "second", status: "pending" },
    ]);
    expect(useMessageQueueStore.getState().getQueue(key)).toHaveLength(1);
    expect(useMessageQueueStore.getState().getRunState(key)).not.toBe("error");
    // Only the original POST exists: cancellation did not issue a backend
    // stop request or dispatch the next queued item.
    expect(fetchFixture).toHaveBeenCalledTimes(1);
  });

  it.each([true, false])(
    "reconciles a lost response on background retry (received=%s)",
    async (received) => {
      const store = useMessageQueueStore.getState();
      const [first] = store.getQueue(key);
      const send = vi
        .fn<typeof fetch>()
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValue(new Response(null));
      vi.stubGlobal("fetch", send);
      await startBackgroundQueue(key, "runtime-a", key);
      expect(store.getRunState(key)).toBe("error");

      await resumeChatQueue(key, key, "agent-a", "retry failed");
      vi.mocked(request).mockResolvedValue({
        status: "idle",
        messages: received
          ? [
              {
                role: "user",
                metadata: { qwenpaw_client_message_id: first.clientMessageId },
              },
            ]
          : [],
      });
      await startBackgroundQueue(key, "runtime-a", key);
      expect(
        send.mock.calls.map(
          ([, init]) => JSON.parse(String(init?.body)).input[0].content[0].text,
        ),
      ).toEqual(received ? ["first", "second"] : ["first", "first", "second"]);
      expect(store.getQueue(key)).toEqual([]);
    },
  );

  it("retains an actual pre-acceptance HTTP failure as failed", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(null, { status: 503 })),
    );
    const worker = startBackgroundQueue(key, "runtime-a", key);
    workers.push(worker);
    await worker;
    expect(
      useMessageQueueStore
        .getState()
        .getQueue(key)
        .map((item) => item.status),
    ).toEqual(["failed", "pending"]);
    expect(useMessageQueueStore.getState().getRunState(key)).toBe("error");
    await expectReleased();
  });

  it("sends a saved queue when the browser opens on a different chat", async () => {
    const store = useMessageQueueStore.getState();
    store.enqueue(key, {
      text: "private follow-up",
      agentId: "agent-a",
      channel: "telegram",
      backendSessionId: "runtime-a",
      privateReplyId: "captured-route",
    });
    store.enqueue("another-chat", { text: "foreground" });
    store.enqueue("paused-chat", { text: "paused" });
    store.pauseQueue("paused-chat");
    useMessageQueueStore.setState({ queues: {}, runStates: {} });
    const fetchFixture = vi.fn<typeof fetch>(async () => new Response(null));
    vi.stubGlobal("fetch", fetchFixture);

    startAllBackgroundQueues("another-chat");

    await vi.waitFor(() => expect(fetchFixture).toHaveBeenCalledTimes(3));
    const requests = fetchFixture.mock.calls.map(([, init]) =>
      JSON.parse(String(init?.body)),
    );
    expect(
      requests.map((body) => [
        body.expected_chat_id,
        body.session_id,
        body.input[0].content[0].text,
        body.private_reply_id,
        body.private_reply_question,
      ]),
    ).toEqual([
      [key, "runtime-a", "first", undefined, undefined],
      [key, "runtime-a", "second", undefined, undefined],
      [
        key,
        "runtime-a",
        "private follow-up",
        "captured-route",
        "private follow-up",
      ],
    ]);
    await expectReleased();
    expect(useMessageQueueStore.getState().getQueue(key)).toEqual([]);
  });
});
describe("queue Run handoff", () => {
  it("releases the send lock when switching away from a real disconnected SDK Run", async () => {
    let held = false;
    vi.stubGlobal("navigator", {
      locks: {
        request: async (
          _name: string,
          _options: unknown,
          callback: (lock: unknown) => Promise<unknown>,
        ) => {
          if (held) return callback(null);
          held = true;
          try {
            return await callback({});
          } finally {
            held = false;
          }
        },
      },
    });
    const lifecycle = run();
    lifecycle.markSubmitting();
    lifecycle.markDispatched();
    const controller = new AbortController();
    const locked = withSendLock(key, () =>
      awaitQueueAcceptance(
        Promise.resolve(lifecycle.handle),
        controller.signal,
      ),
    );
    lifecycle.markDisconnected(
      new Error("chat session changed during streaming"),
    );
    expect(await withSendLock(key, () => "next")).toBeNull();
    controller.abort();
    await locked;
    expect(lifecycle.getState()).toBe("disconnected");
    expect(await withSendLock(key, () => "next")).toBe("next");
  });
  it("also leaves an unresolved SDK execution when its Chat scope ends", async () => {
    const controller = new AbortController();
    const pending = awaitQueueAcceptance(
      new Promise(() => {}),
      controller.signal,
    );
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  });
  it("retains normal accepted and rejected SDK results", async () => {
    const accepted = run();
    accepted.markAccepted(key);
    await expect(
      awaitQueueAcceptance(
        Promise.resolve(accepted.handle),
        new AbortController().signal,
      ),
    ).resolves.toMatchObject({ accepted: true });
    const rejected = run();
    rejected.fail(new Error("offline"));
    await expect(
      awaitQueueAcceptance(
        Promise.resolve(rejected.handle),
        new AbortController().signal,
      ),
    ).resolves.toMatchObject({ accepted: false });
  });
});
describe("pausing queued chat inputs", () => {
  it("waits for in-flight admission so Pause includes the submitted input", async () => {
    const store = useMessageQueueStore.getState();
    const item = store.enqueue(key, {
      text: "pending message",
      hostInput: "submitting",
    })!;
    const inputId = item.clientMessageId!;
    const submitted = deferred<void>();
    let admitted = false;
    const admission = withSendLock(inputId, async () => {
      await submitted.promise;
      admitted = true;
      store.setItemStatus(key, item.id, "sending", undefined, "pending");
    });
    vi.mocked(request).mockImplementation(async () =>
      admitted ? [inputId] : [],
    );

    const pause = withQueueControlLock(key, () =>
      pauseChatQueue(key, key, "agent-a"),
    );
    // Keep admission blocked for the current event-loop turn.
    await setImmediate();
    submitted.resolve();
    await Promise.all([admission, pause]);

    expect(request).toHaveBeenCalledOnce();
    expect(store.getRunState(key)).toBe("paused");
    expect(store.getQueue(key)).toMatchObject([
      { id: item.id, hostInput: "paused" },
    ]);
  });

  it("keeps a stale automatic sender from releasing an item after Pause", async () => {
    const store = useMessageQueueStore.getState();
    const item = store.enqueue(key, {
      text: "next input",
      hostInput: "submitting",
    })!;
    store.setItemStatus(key, item.id, "sending", undefined, "paused");
    store.resumeQueue(key);
    const paused = deferred<string[]>();
    vi.mocked(request).mockReturnValue(paused.promise);

    const pause = withQueueControlLock(key, () =>
      pauseChatQueue(key, key, "agent-a"),
    );
    const staleSender = withSendLock(key, () =>
      recoverSendingQueueHead(
        key,
        new AbortController().signal,
        "agent-a",
        key,
        "retry required",
      ),
    );
    paused.resolve([item.clientMessageId!]);
    await Promise.all([pause, staleSender]);

    expect(request).toHaveBeenCalledExactlyOnceWith(
      "/console/chat/queue/chat-a/pause",
      expect.objectContaining({ method: "POST" }),
    );
    expect(store.getRunState(key)).toBe("paused");
    expect(store.getQueue(key)).toMatchObject([
      { id: item.id, hostInput: "paused", resumeRequested: false },
    ]);
  });
});

describe("recovering the result of Resume", () => {
  const store = () => useMessageQueueStore.getState();

  function pausedInputs() {
    const items = ["warranty", "delivery"].map(
      (text) => store().enqueue(key, { text, hostInput: "submitting" })!,
    );
    store().pauseQueue(
      key,
      items.map((item) => item.clientMessageId!),
    );
    return items;
  }

  const resume = () => resumeChatQueue(key, key, "agent-a", "send failed");
  const states = () =>
    store()
      .getQueue(key)
      .map((item) => item.hostInput);

  it.each(["available", "unavailable"])(
    "reconciles Resume before the first poll after Stop when receipts are %s",
    async (availability) => {
      const [first, second] = ["warranty", "delivery"].map((text) => {
        const input = store().enqueue(key, { text, hostInput: "submitting" })!;
        store().setItemStatus(key, input.id, "sending", undefined, "pending");
        return input;
      });
      store().pauseQueue(key);
      const fetch = vi.mocked(request).mockImplementation(async (path) => {
        if (availability === "unavailable")
          throw new TypeError("connection lost");
        const receipt = { status: "paused", disposition: "queued" };
        return path.endsWith("/receipts")
          ? [receipt, receipt]
          : { ...receipt, status: "pending" };
      });

      if (availability === "unavailable") {
        await expect(resume()).rejects.toThrow();
        expect(fetch).toHaveBeenCalledExactlyOnceWith(
          "/console/chat/queue/chat-a/receipts",
          expect.objectContaining({
            body: JSON.stringify([
              first.clientMessageId,
              second.clientMessageId,
            ]),
          }),
        );
        expect(store().getRunState(key)).toBe("paused");
        return;
      }
      await resume();

      expect(fetch).toHaveBeenCalledWith(
        `/console/chat/queue/chat-a/resume?input_id=${first.clientMessageId}&scope=queue`,
        expect.objectContaining({ method: "POST" }),
      );
      expect(states()).toEqual(["pending", "pending"]);
    },
  );

  it.each(["queue", "next"] as const)(
    "uses the host receipts when the %s release response is lost",
    async (scope) => {
      const [warranty, delivery] = pausedInputs();
      const local =
        scope === "next"
          ? store().enqueue(key, { text: "returns" })
          : undefined;
      if (local) store().reorder(key, [warranty, local, delivery]);
      const fetch = vi
        .mocked(request)
        .mockImplementation(async (path, options) => {
          if (!path.endsWith("/receipts"))
            throw new TypeError("connection lost");
          const ids: string[] = JSON.parse(String(options?.body));
          return ids.map((id) => ({
            status: id === warranty.clientMessageId ? "completed" : "pending",
            disposition: "queued",
          }));
        });
      if (scope === "queue") {
        await resume();
      } else {
        // A mixed queue releases one host item when it reaches the front.
        store().resumeQueue(key);
        await recoverSendingQueueHead(
          key,
          new AbortController().signal,
          "agent-a",
          key,
          "send failed",
        );
      }
      expect(store().getQueue(key)).toMatchObject([
        ...(local ? [{ id: local.id, status: "pending" }] : []),
        {
          id: delivery.id,
          hostInput: scope === "queue" ? "pending" : "paused",
        },
      ]);
      expect(store().getRunState(key)).toBe("running");
      const commands = fetch.mock.calls
        .filter(([path]) => !path.endsWith("/receipts"))
        .map(([path]) => path);
      expect(commands).toEqual([
        `/console/chat/queue/chat-a/resume?input_id=${warranty.clientMessageId}&scope=${scope}`,
      ]);
    },
  );

  it.each(["host reachable", "host unreachable"])(
    "keeps the inputs when Resume never reaches the host (%s)",
    async (connection) => {
      pausedInputs();
      const fetch = vi.mocked(request).mockImplementation(async (path) => {
        if (!path.endsWith("/receipts") || connection === "host unreachable")
          throw new TypeError("connection lost");
        return Array(2).fill({ status: "paused", disposition: "queued" });
      });
      await expect(resume()).rejects.toThrow("connection lost");
      if (connection === "host unreachable") {
        expect(states()).toEqual(["unconfirmed", "unconfirmed"]);
        expect(store().getRunState(key)).toBe("running");
        fetch.mockResolvedValue(
          Array(2).fill({ status: "paused", disposition: "queued" }),
        );
        await refreshHostInputs(
          key,
          undefined,
          "agent-a",
          key,
          store().getQueue(key),
          "send failed",
        );
      } else {
        expect(store().getRunState(key)).toBe("paused");
      }
      expect(states()).toEqual(["paused", "paused"]);
    },
  );
});

describe("persisted sending recovery", () => {
  it("removes a confirmed receipt after reload and preserves the next queued task", async () => {
    const head = sendingHead();
    useMessageQueueStore.setState({ queues: {}, runStates: {} });
    useMessageQueueStore.getState().loadFromStorage(key);
    vi.mocked(request).mockResolvedValue({
      status: "idle",
      messages: [
        {
          role: "user",
          metadata: { qwenpaw_client_message_id: head.clientMessageId },
        },
      ],
    });
    await recoverSendingQueueHead(
      key,
      new AbortController().signal,
      "agent-a",
      key,
      "retry required",
    );
    expect(
      useMessageQueueStore
        .getState()
        .getQueue(key)
        .map((item) => [item.text, item.status]),
    ).toEqual([["second", "pending"]]);
    expect(request).toHaveBeenCalledWith(
      "/chats/chat-a",
      expect.objectContaining({ headers: { "X-Agent-Id": "agent-a" } }),
    );
  });
  it("makes an unknown receipt explicitly retryable instead of silently resending", async () => {
    sendingHead();
    vi.mocked(request).mockResolvedValue({ status: "idle", messages: [] });
    await recoverSendingQueueHead(
      key,
      new AbortController().signal,
      "agent-a",
      key,
      "retry required",
    );
    expect(useMessageQueueStore.getState().getQueue(key)[0]).toMatchObject({
      status: "failed",
      errorMessage: "retry required",
    });
    expect(useMessageQueueStore.getState().getRunState(key)).toBe("error");
    expect(useMessageQueueStore.getState().getQueue(key)).toHaveLength(2);
  });
  it("does not mutate a sending item after another Agent switch during recovery", async () => {
    sendingHead();
    const controller = new AbortController();
    vi.mocked(request).mockImplementation(async () => {
      controller.abort();
      return { status: "idle", messages: [] };
    });
    await recoverSendingQueueHead(
      key,
      controller.signal,
      "agent-a",
      key,
      "retry required",
    );
    expect(useMessageQueueStore.getState().getQueue(key)[0].status).toBe(
      "sending",
    );
  });
});

it.each([
  [{ status: "failed", reason: "previous_stop_failed" }, true],
  [{ status: "failed", reason: "start_failed" }, true],
  [{ status: "unconsumed" }, true],
  [{ status: "cancelled", reason: "preceding_run_stopped" }, true],
  [{ status: "cancelled" }, false],
  [null, false],
] as const)(
  "retries with a new identity only for confirmed unstarted input (%o)",
  async (receipt, newId) => {
    const store = useMessageQueueStore.getState();
    const item = store.enqueue(key, {
      text: "follow-up",
      hostInput: "submitting",
      agentId: "agent-a",
    })!;
    vi.mocked(request).mockResolvedValue([
      receipt && { input_id: item.clientMessageId, ...receipt },
    ]);
    await refreshHostInputs(key, undefined, "agent-a", key, [item], "failed");
    if (!receipt) {
      expect(store.getQueue(key)).toEqual([item]);
      vi.mocked(request).mockResolvedValue([{ status: "failed" }]);
      await refreshHostInputs(key, undefined, "agent-a", key, [item], "failed");
    }
    expect(store.getRunState(key)).toBe("error");
    await resumeChatQueue(key, key, "agent-a", "failed");
    const retry = store.claimLocalInput(key, item.id)!;
    expect(retry.text).toBe(item.text);
    expect(retry.clientMessageId).toBeTruthy();
    if (newId) expect(retry.clientMessageId).not.toBe(item.clientMessageId);
    else expect(retry.clientMessageId).toBe(item.clientMessageId);
  },
);

it.each(["offline", "withdrawn", "aborted", "failed", "other-id"])(
  "guards host input recovery when history is %s",
  async (scenario) => {
    const store = useMessageQueueStore.getState();
    const item = store.enqueue(key, {
      text: "200",
      hostInput: "submitting",
      agentId: "agent-a",
    })!;
    const controller = new AbortController();
    const metadata = { qwenpaw_client_message_id: item.clientMessageId };
    store.reconcileHistory(key, "agent-a", [{ role: "user", metadata }]);
    expect(store.getQueue(key)).toEqual([item]);
    vi.mocked(request).mockImplementation(async (path) => {
      if (path.endsWith("/receipts")) return [null];
      if (scenario === "offline") throw new ApiError(503, "offline");
      if (scenario === "withdrawn") store.setItemStatus(key, item.id, "draft");
      if (scenario === "aborted") controller.abort();
      return {
        messages: [
          {
            role: "user",
            content: "200",
            metadata: {
              qwenpaw_client_message_id:
                scenario === "other-id" ? "other" : item.clientMessageId,
              qwenpaw_turn_state: {
                status: scenario === "failed" ? "failed" : "completed",
              },
            },
          },
        ],
      };
    });
    const receipts = await refreshHostInputs(
      key,
      controller.signal,
      "agent-a",
      key,
      [item],
      "failed",
    );
    if (scenario === "failed") {
      expect(receipts.get(item.id)?.status).toBe("failed");
      expect(store.getRunState(key)).toBe("error");
      expect(store.getQueue(key)[0].status).toBe("failed");
    } else {
      expect(receipts.size).toBe(0);
      if (scenario === "withdrawn")
        expect(store.getQueue(key)[0].status).toBe("draft");
      else expect(store.getQueue(key)).toEqual([item]);
    }
  },
);

it.each(["null", "404"])(
  "checks history for %s receipts by identity",
  async (missing) => {
    const store = useMessageQueueStore.getState();
    const items = (["pending", "claimed"] as const).map((phase) => {
      const item = store.enqueue(key, {
        text: "200",
        hostInput: "submitting",
        agentId: "agent-a",
      })!;
      return store.setItemStatus(key, item.id, "sending", undefined, phase)!;
    });
    const history = (index: number, status: string) => ({
      role: "user",
      content: "200",
      metadata: {
        qwenpaw_client_message_id: items[index].clientMessageId,
        qwenpaw_turn_state: { status },
      },
    });
    let state = "running";
    const read = vi.mocked(request).mockImplementation(async (path) => {
      if (path.endsWith("/receipts")) {
        if (missing === "404") throw new ApiError(404, "missing");
        return [null, null];
      }
      return { messages: [history(0, "completed"), history(1, state)] };
    });
    read.mockClear();
    const poll = () =>
      refreshHostInputs(
        key,
        undefined,
        "agent-a",
        key,
        store.getQueue(key),
        "failed",
      );
    expect((await poll()).get(items[0].id)?.status).toBe("completed");
    expect(read).toHaveBeenCalledTimes(2);
    expect(store.getQueue(key)).toEqual([items[1]]);
    state = "completed";
    await poll();
    expect(store.getQueue(key)).toEqual([]);
  },
);

it.each(["paused", "pending"] as const)(
  "reconciles a missing receipt with a %s host input before retry",
  async (status) => {
    const store = useMessageQueueStore.getState();
    const item = store.enqueue(key, {
      text: "follow-up",
      hostInput: "submitting",
      agentId: "agent-a",
      backendSessionId: "s",
    })!;
    const serverRow = {
      input_id: item.clientMessageId,
      status,
      text: item.text,
      received_at: new Date().toISOString(),
      attachments: [],
    };
    vi.mocked(request).mockImplementation(async (path) => {
      if (path.endsWith("/receipts")) return [null];
      if (path.endsWith("/queue/" + key)) return [serverRow];
      if (path.includes("/resume"))
        return { status: "claimed", disposition: "started" };
      return { status: "idle", messages: [] };
    });
    await refreshHostInputs(key, undefined, "agent-a", key, [item], "failed");
    expect(store.getQueue(key)).toEqual([item]);
    // Older clients persisted a failed row before restoring the host queue.
    store.setItemStatus(key, item.id, "failed", "failed");
    expect(store.getRunState(key)).toBe("error");
    await restoreHostQueue(key, "agent-a", key);
    expect(store.getQueue(key)).toMatchObject([
      { id: item.id, hostInput: status },
    ]);
    expect(store.getRunState(key)).toBe(
      status === "paused" ? "paused" : "idle",
    );
    if (status === "pending") return;
    await resumeChatQueue(key, key, "agent-a", "failed");
    expect(store.getQueue(key)).toMatchObject([
      { id: item.id, hostInput: "claimed" },
    ]);
  },
);
