/**
 * Background task watcher — SSE/poll dual-leg tracking of offloaded tool
 * calls, user cancel, session-switch teardown, and panel rehydration.
 * Regression family: cross-agent switch isolation (watchers must not leak
 * into other sessions) and cancel-path consistency.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

// ---- Hoisted mocks ---------------------------------------------------------

const mocks = vi.hoisted(() => ({
  getOutput: vi.fn(),
  getInfo: vi.fn(),
  cancel: vi.fn(),
  list: vi.fn(),
  subscribe: vi.fn(),
  extractOutputText: vi.fn(),
  resolveBackendSessionId: vi.fn(),
  message: { success: vi.fn(), info: vi.fn(), error: vi.fn() },
}));

vi.mock("antd", () => ({ message: mocks.message }));
vi.mock("../i18n", () => ({
  default: {
    t: (key: string, opts?: { defaultValue?: string }) =>
      opts?.defaultValue ?? key,
  },
}));
vi.mock("../api/modules/toolCalls", () => ({
  toolCallsApi: {
    getOutput: (...a: unknown[]) => mocks.getOutput(...a),
    getInfo: (...a: unknown[]) => mocks.getInfo(...a),
    cancel: (...a: unknown[]) => mocks.cancel(...a),
    list: (...a: unknown[]) => mocks.list(...a),
  },
  subscribeToolCallStream: (...a: unknown[]) => mocks.subscribe(...a),
  extractOutputText: (...a: unknown[]) => mocks.extractOutputText(...a),
}));
vi.mock("../utils/resolveBackendSessionId", () => ({
  resolveBackendSessionId: (...a: unknown[]) =>
    mocks.resolveBackendSessionId(...a),
}));

import { backgroundTaskKey } from "../stores/backgroundTasksStore";

interface StreamHandlers {
  onChunk: (payload: unknown) => void;
  onDone: () => void;
  onError: () => void;
}

// Mutable holder: the subscribe mock fills `.handlers` when the watcher
// registers, so tests must read `ctl.handlers` AFTER registration.
function makeSubscribe() {
  const ctl: {
    handlers: StreamHandlers | null;
    abort: ReturnType<typeof vi.fn>;
  } = { handlers: null, abort: vi.fn() };
  mocks.subscribe.mockImplementation(
    (_sid: string, _tcid: string, h: StreamHandlers) => {
      ctl.handlers = h;
      return ctl.abort;
    },
  );
  return ctl;
}

async function loadModule() {
  const mod = await import("./useBackgroundTaskWatcher");
  const { useBackgroundTasksStore } = await import(
    "../stores/backgroundTasksStore"
  );
  return { ...mod, useBackgroundTasksStore };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  vi.resetModules();
  mocks.resolveBackendSessionId.mockImplementation(
    (s?: string) => s ?? "sess-1",
  );
  mocks.cancel.mockResolvedValue(undefined);
  mocks.getOutput.mockResolvedValue({ final_state: "completed" });
  mocks.extractOutputText.mockReturnValue("");
});

afterEach(() => {
  vi.clearAllTimers();
  vi.useRealTimers();
});

describe("registerBackgroundTask", () => {
  it("tracks status without eagerly opening the output stream", async () => {
    mocks.getInfo.mockResolvedValue({ status: "running" });
    const { registerBackgroundTask } = await loadModule();
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc-lazy",
      toolName: "shell",
    });

    expect(mocks.subscribe).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(3000);
    expect(mocks.getInfo).toHaveBeenCalledWith("s", "tc-lazy", undefined);
  });

  it("ignores empty tool call ids", async () => {
    const { registerBackgroundTask, useBackgroundTasksStore } =
      await loadModule();
    registerBackgroundTask({ sessionId: "s", toolCallId: "", toolName: "t" });
    expect(useBackgroundTasksStore.getState().tasks).toHaveLength(0);
  });

  it("enqueues the task with resolved session id", async () => {
    const { registerBackgroundTask, useBackgroundTasksStore } =
      await loadModule();
    registerBackgroundTask({
      sessionId: "local-1",
      toolCallId: "tc1",
      toolName: "shell",
      startTime: 123,
    });
    const task = useBackgroundTasksStore.getState().tasks[0];
    expect(task.toolCallId).toBe("tc1");
    expect(task.toolName).toBe("shell");
    expect(task.sessionId).toBe("local-1");
    expect(task.status).toBe("running");
  });

  it("falls back to the tool call id when the name is empty", async () => {
    const { registerBackgroundTask, useBackgroundTasksStore } =
      await loadModule();
    registerBackgroundTask({ sessionId: "s", toolCallId: "tc9", toolName: "" });
    expect(useBackgroundTasksStore.getState().tasks[0].toolName).toBe("tc9");
  });

  it("retries session resolution when it starts empty", async () => {
    mocks.resolveBackendSessionId
      .mockReturnValueOnce("")
      .mockReturnValue("late-sess");
    const { registerBackgroundTask, useBackgroundTasksStore } =
      await loadModule();
    registerBackgroundTask({ sessionId: "", toolCallId: "tc1", toolName: "t" });
    expect(mocks.subscribe).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(300);
    expect(mocks.subscribe).not.toHaveBeenCalled();
    const task = useBackgroundTasksStore
      .getState()
      .tasks.find((t) => t.toolCallId === "tc1");
    expect(task?.sessionId).toBe("late-sess");
    await vi.advanceTimersByTimeAsync(3000);
    expect(mocks.getInfo).toHaveBeenCalledWith("late-sess", "tc1", undefined);
  });

  it("drops pending session resolution when the user leaves the chat", async () => {
    const { registerBackgroundTask, stopBackgroundWatchersNotInSession } =
      await loadModule();
    mocks.resolveBackendSessionId
      .mockReturnValueOnce("")
      .mockReturnValue("other-chat");
    registerBackgroundTask({
      sessionId: "",
      toolCallId: "call",
      toolName: "shell",
    });
    stopBackgroundWatchersNotInSession("other-chat");
    await vi.advanceTimersByTimeAsync(3500);
    expect(mocks.getInfo).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("hydrates already-completed tasks immediately", async () => {
    const { registerBackgroundTask, useBackgroundTasksStore } =
      await loadModule();
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
      alreadyCompleted: true,
    });
    await Promise.resolve();
    await Promise.resolve();
    const task = useBackgroundTasksStore
      .getState()
      .tasks.find((t) => t.toolCallId === "tc1");
    expect(task?.status).toBe("done");
    expect(mocks.subscribe).not.toHaveBeenCalled();
  });
});

describe("background task status and output tracking", () => {
  it("appends streamed chunks to live output", async () => {
    const {
      registerBackgroundTask,
      startBackgroundTaskStream,
      useBackgroundTasksStore,
    } = await loadModule();
    const sub = makeSubscribe();
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    sub.handlers!.onChunk({ data: "hello " });
    sub.handlers!.onChunk({ data: { text: "world" } });
    sub.handlers!.onChunk({ data: { content: [{ text: "!" }] } });
    const task = useBackgroundTasksStore
      .getState()
      .tasks.find((t) => t.toolCallId === "tc1");
    expect(task?.liveOutput).toBe("hello world!");
  });

  it("finalizes as done with a toast when the stream completes", async () => {
    const {
      registerBackgroundTask,
      startBackgroundTaskStream,
      useBackgroundTasksStore,
    } = await loadModule();
    const sub = makeSubscribe();
    mocks.extractOutputText.mockReturnValue("final output");
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "shell",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    sub.handlers!.onDone();
    await Promise.resolve();
    await Promise.resolve();
    const task = useBackgroundTasksStore
      .getState()
      .tasks.find((t) => t.toolCallId === "tc1");
    expect(task?.status).toBe("done");
    expect(task?.result).toBe("final output");
    expect(mocks.message.success).toHaveBeenCalledTimes(1);
  });

  it("marks the task cancelled when final state is interrupted", async () => {
    const {
      registerBackgroundTask,
      startBackgroundTaskStream,
      useBackgroundTasksStore,
    } = await loadModule();
    const sub = makeSubscribe();
    mocks.getOutput.mockResolvedValue({ final_state: "interrupted" });
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    sub.handlers!.onDone();
    await Promise.resolve();
    await Promise.resolve();
    const task = useBackgroundTasksStore
      .getState()
      .tasks.find((t) => t.toolCallId === "tc1");
    expect(task?.status).toBe("cancelled");
    expect(mocks.message.info).toHaveBeenCalledTimes(1);
    expect(mocks.message.success).not.toHaveBeenCalled();
  });

  it("does not double-finalize or double-toast", async () => {
    const { registerBackgroundTask, startBackgroundTaskStream } =
      await loadModule();
    const sub = makeSubscribe();
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    sub.handlers!.onDone();
    sub.handlers!.onDone();
    await Promise.resolve();
    await Promise.resolve();
    expect(mocks.message.success).toHaveBeenCalledTimes(1);
    expect(mocks.getOutput).toHaveBeenCalledTimes(1);
  });

  it("opens at most one output stream per tool call id", async () => {
    const { registerBackgroundTask, startBackgroundTaskStream } =
      await loadModule();
    makeSubscribe();
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    expect(mocks.subscribe).toHaveBeenCalledTimes(1);
  });

  it("keeps status polling when the output stream errors", async () => {
    const {
      registerBackgroundTask,
      startBackgroundTaskStream,
      useBackgroundTasksStore,
    } = await loadModule();
    const sub = makeSubscribe();
    mocks.getInfo.mockResolvedValue({ status: "running" });
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    sub.handlers!.onError();
    await vi.advanceTimersByTimeAsync(3000);
    expect(mocks.getInfo).toHaveBeenCalledTimes(1);

    mocks.getInfo.mockResolvedValue({ status: "done", end_state: "completed" });
    await vi.advanceTimersByTimeAsync(3000);
    const task = useBackgroundTasksStore
      .getState()
      .tasks.find((t) => t.toolCallId === "tc1");
    expect(task?.status).toBe("done");
  });

  it("confirms task absence before treating a poll error as completion", async () => {
    const { registerBackgroundTask, useBackgroundTasksStore } =
      await loadModule();
    mocks.getInfo.mockRejectedValue(new Error("404"));
    mocks.list.mockResolvedValue({ items: [], total: 0 });
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    await vi.advanceTimersByTimeAsync(3000);
    const task = useBackgroundTasksStore
      .getState()
      .tasks.find((t) => t.toolCallId === "tc1");
    expect(task?.status).toBe("done");
  });

  it("keeps polling after a transient status error", async () => {
    const { registerBackgroundTask, useBackgroundTasksStore } =
      await loadModule();
    mocks.getInfo
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValue({ status: "running" });
    mocks.list.mockRejectedValue(new Error("network down"));
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });

    await vi.advanceTimersByTimeAsync(3000);
    expect(useBackgroundTasksStore.getState().tasks[0].status).toBe("running");
    expect(useBackgroundTasksStore.getState().tasks[0].observationFailed).toBe(
      true,
    );
    await vi.advanceTimersByTimeAsync(3000);
    expect(mocks.getInfo).toHaveBeenCalledTimes(2);
    expect(useBackgroundTasksStore.getState().tasks[0].status).toBe("running");
    expect(useBackgroundTasksStore.getState().tasks[0].observationFailed).toBe(
      false,
    );
  });

  it("recovers only the matching task and ignores a stopped watcher's reply", async () => {
    const {
      registerBackgroundTask,
      stopBackgroundTaskWatcher,
      useBackgroundTasksStore,
    } = await loadModule();
    let recoverStopped!: () => void;
    let recovery = false;
    mocks.list.mockRejectedValue(new Error("list unavailable"));
    mocks.getInfo.mockImplementation((sid, _id, runId) => {
      if (!recovery || sid !== "s" || runId === "still-offline")
        return Promise.reject(new Error("status unavailable"));
      if (runId === "stopped")
        return new Promise((resolve) => {
          recoverStopped = () => resolve({ status: "offloaded" });
        });
      return Promise.resolve({ status: "offloaded" });
    });
    const call = { sessionId: "s", toolCallId: "shared", toolName: "shell" };
    for (const runId of ["recovered", "still-offline", "stopped"]) {
      registerBackgroundTask({ ...call, runId });
    }
    registerBackgroundTask({ ...call, sessionId: "other", runId: "recovered" });
    const observations = () =>
      useBackgroundTasksStore
        .getState()
        .tasks.map(({ observationFailed }) => observationFailed);
    await vi.advanceTimersByTimeAsync(3000);
    expect(observations()).toEqual([true, true, true, true]);

    recovery = true;
    await vi.advanceTimersByTimeAsync(3000);
    stopBackgroundTaskWatcher(backgroundTaskKey({ ...call, runId: "stopped" }));
    recoverStopped();
    await vi.advanceTimersByTimeAsync(0);
    expect(observations()).toEqual([false, true, true, true]);
  });

  it("does not overlap slow status polls", async () => {
    let resolveInfo: ((value: { status: string }) => void) | undefined;
    mocks.getInfo.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveInfo = resolve;
        }),
    );
    const { registerBackgroundTask } = await loadModule();
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });

    await vi.advanceTimersByTimeAsync(9000);
    expect(mocks.getInfo).toHaveBeenCalledTimes(1);
    resolveInfo?.({ status: "running" });
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(3000);
    expect(mocks.getInfo).toHaveBeenCalledTimes(2);
  });

  it("marks the poll result cancelled for interrupted end state", async () => {
    const { registerBackgroundTask, useBackgroundTasksStore } =
      await loadModule();
    mocks.getInfo.mockResolvedValue({
      status: "done",
      end_state: "interrupted",
    });
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    await vi.advanceTimersByTimeAsync(3000);
    const task = useBackgroundTasksStore
      .getState()
      .tasks.find((t) => t.toolCallId === "tc1");
    expect(task?.status).toBe("cancelled");
  });
});

describe("stopBackgroundTaskWatcher", () => {
  it("aborts the stream without changing task status", async () => {
    const {
      registerBackgroundTask,
      startBackgroundTaskStream,
      stopBackgroundTaskWatcher,
      useBackgroundTasksStore,
    } = await loadModule();
    const sub = makeSubscribe();
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    stopBackgroundTaskWatcher(
      backgroundTaskKey({ sessionId: "s", toolCallId: "tc1" }),
    );
    expect(sub.abort).toHaveBeenCalledTimes(1);
    expect(useBackgroundTasksStore.getState().tasks[0].status).toBe("running");
  });

  it("ignores late chunks after the visible output stream stops", async () => {
    mocks.getInfo.mockResolvedValue({ status: "running" });
    const {
      registerBackgroundTask,
      startBackgroundTaskStream,
      stopBackgroundTaskStream,
      useBackgroundTasksStore,
    } = await loadModule();
    const sub = makeSubscribe();
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    stopBackgroundTaskStream(
      backgroundTaskKey({ sessionId: "s", toolCallId: "tc1" }),
    );
    sub.handlers!.onChunk({ data: "late" });

    expect(sub.abort).toHaveBeenCalledTimes(1);
    expect(useBackgroundTasksStore.getState().tasks[0].liveOutput).toBe("");
    await vi.advanceTimersByTimeAsync(3000);
    expect(mocks.getInfo).toHaveBeenCalledWith("s", "tc1", undefined);
  });
});

describe("cancelBackgroundTask", () => {
  it("rejects a blank session id with an error toast", async () => {
    const { cancelBackgroundTask } = await loadModule();
    await expect(
      cancelBackgroundTask({ sessionId: "  ", toolCallId: "tc1" }),
    ).rejects.toThrow("Missing backend session id");
    expect(mocks.message.error).toHaveBeenCalledTimes(1);
  });

  it("preserves cancellation and partial output if the final result arrives late", async () => {
    const {
      registerBackgroundTask,
      cancelBackgroundTask,
      startBackgroundTaskStream,
      useBackgroundTasksStore,
    } = await loadModule();
    const sub = makeSubscribe();
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    sub.handlers!.onChunk({ data: "partial" });
    let finish!: (output: unknown) => void;
    mocks.getOutput.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    sub.handlers!.onDone();
    await cancelBackgroundTask({ sessionId: "s", toolCallId: "tc1" });
    finish({ final_state: "completed" });
    await Promise.resolve();
    expect(mocks.message.success).not.toHaveBeenCalled();
    expect(mocks.cancel).toHaveBeenCalledWith("s", "tc1", undefined);
    const task = useBackgroundTasksStore
      .getState()
      .tasks.find((t) => t.toolCallId === "tc1");
    expect(task?.status).toBe("cancelled");
    expect(task?.result).toBe("partial");
  });

  it("resumes the watcher when the cancel API fails", async () => {
    const {
      registerBackgroundTask,
      cancelBackgroundTask,
      startBackgroundTaskStream,
    } = await loadModule();
    const sub = makeSubscribe();
    mocks.cancel.mockRejectedValue(new Error("backend down"));
    registerBackgroundTask({
      sessionId: "s",
      toolCallId: "tc1",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s", toolCallId: "tc1" });
    await expect(
      cancelBackgroundTask({ sessionId: "s", toolCallId: "tc1" }),
    ).rejects.toThrow("backend down");
    expect(sub.abort).toHaveBeenCalledTimes(1); // first watcher stopped
    expect(mocks.subscribe).toHaveBeenCalledTimes(2); // resumed watcher
    expect(mocks.message.error).toHaveBeenCalledTimes(1);
  });
});

describe("stopBackgroundWatchersNotInSession", () => {
  it("drops tasks and watchers from other sessions", async () => {
    const {
      registerBackgroundTask,
      startBackgroundTaskStream,
      stopBackgroundWatchersNotInSession,
      useBackgroundTasksStore,
    } = await loadModule();
    const sub = makeSubscribe();
    registerBackgroundTask({
      sessionId: "s1",
      toolCallId: "tc1",
      toolName: "t",
    });
    registerBackgroundTask({
      sessionId: "s2",
      toolCallId: "tc2",
      toolName: "t",
    });
    startBackgroundTaskStream({ sessionId: "s2", toolCallId: "tc2" });
    stopBackgroundWatchersNotInSession("s1");
    const ids = useBackgroundTasksStore
      .getState()
      .tasks.map((t) => t.toolCallId);
    expect(ids).toEqual(["tc1"]);
    expect(sub.abort).toHaveBeenCalledTimes(1);
  });

  it("tears down everything for an empty session id", async () => {
    const {
      registerBackgroundTask,
      stopBackgroundWatchersNotInSession,
      useBackgroundTasksStore,
    } = await loadModule();
    makeSubscribe();
    registerBackgroundTask({
      sessionId: "s1",
      toolCallId: "tc1",
      toolName: "t",
    });
    registerBackgroundTask({
      sessionId: "s2",
      toolCallId: "tc2",
      toolName: "t",
    });
    stopBackgroundWatchersNotInSession("");
    expect(useBackgroundTasksStore.getState().tasks).toHaveLength(0);
  });
});

describe("hydrateBackgroundTasksForSession", () => {
  it("registers only still-offloaded tool calls", async () => {
    const { hydrateBackgroundTasksForSession, useBackgroundTasksStore } =
      await loadModule();
    makeSubscribe();
    mocks.list.mockResolvedValue({
      items: [
        {
          status: "offloaded",
          tool_call_id: "tc1",
          tool_name: "shell",
          session_id: "s1",
          elapsed: 12.5,
        },
        { status: "done", tool_call_id: "tc2", tool_name: "x" },
      ],
    });
    const leaving = new AbortController();
    const stale = hydrateBackgroundTasksForSession("s1", leaving.signal);
    leaving.abort();
    await stale;
    expect(useBackgroundTasksStore.getState().tasks).toEqual([]);
    await hydrateBackgroundTasksForSession("s1");
    expect(useBackgroundTasksStore.getState().tasks).toMatchObject([
      { toolCallId: "tc1", startTime: Date.now() - 12500 },
    ]);
  });

  it("streams and cancels the selected run when the session reuses a call ID", async () => {
    const {
      hydrateBackgroundTasksForSession,
      startBackgroundTaskStream,
      cancelBackgroundTask,
      useBackgroundTasksStore,
      stopBackgroundWatchersNotInSession,
    } = await loadModule();
    const sub = makeSubscribe();
    mocks.list.mockResolvedValue({
      items: ["first", "second"].map((run_id) => ({
        run_id,
        status: "offloaded",
        tool_call_id: "same",
        tool_name: "shell",
      })),
    });
    try {
      await hydrateBackgroundTasksForSession("s");
      const { tasks } = useBackgroundTasksStore.getState();
      expect(tasks.map((task) => task.runId)).toEqual(["first", "second"]);
      startBackgroundTaskStream(tasks[0]);
      expect(mocks.subscribe).toHaveBeenCalledWith(
        "s",
        "same",
        expect.any(Object),
        "first",
      );
      sub.handlers!.onChunk({ data: "first output" });
      await cancelBackgroundTask(tasks[1]);
      expect(mocks.cancel).toHaveBeenCalledWith("s", "same", "second");
      expect(sub.abort).not.toHaveBeenCalled();
      expect(
        useBackgroundTasksStore
          .getState()
          .tasks.map((t) => [t.liveOutput, t.status]),
      ).toEqual([
        ["first output", "running"],
        ["", "cancelled"],
      ]);
      sub.handlers!.onDone();
      expect(mocks.getOutput).toHaveBeenCalledWith("s", "same", "first");
    } finally {
      stopBackgroundWatchersNotInSession("");
    }
  });

  it("is a no-op for an empty session id", async () => {
    const { hydrateBackgroundTasksForSession } = await loadModule();
    await hydrateBackgroundTasksForSession("");
    expect(mocks.list).not.toHaveBeenCalled();
  });

  it("swallows list failures", async () => {
    const { hydrateBackgroundTasksForSession } = await loadModule();
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    mocks.list.mockRejectedValue(new Error("backend down"));
    await expect(
      hydrateBackgroundTasksForSession("s1"),
    ).resolves.toBeUndefined();
    errSpy.mockRestore();
  });
});
