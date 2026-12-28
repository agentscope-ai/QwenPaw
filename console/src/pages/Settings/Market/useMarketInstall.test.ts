/**
 * Market skill install queue — enqueue/cancel/retry lifecycle for pool and
 * workspace targets, including poll-driven workspace installs, timeout
 * aborts and cache invalidation on success.
 * Regression family: settings round-trip (installed skill must show up
 * immediately) and install-status UI consistency.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { renderHook, act } from "@testing-library/react";

const mocks = vi.hoisted(() => ({
  operationScope: vi.fn(async (agent: string) => agent),
  startHubSkillInstall: vi.fn(),
  getHubSkillInstallStatus: vi.fn(),
  cancelHubSkillInstall: vi.fn(),
  importPoolSkillFromHub: vi.fn(),
  invalidateSkillCache: vi.fn(),
  notifySkillChange: vi.fn(),
}));

vi.mock("../../../api", () => ({
  default: {
    startHubSkillInstall: (...a: unknown[]) => mocks.startHubSkillInstall(...a),
    getHubSkillInstallStatus: (...a: unknown[]) =>
      mocks.getHubSkillInstallStatus(...a),
    cancelHubSkillInstall: (...a: unknown[]) =>
      mocks.cancelHubSkillInstall(...a),
    importPoolSkillFromHub: (...a: unknown[]) =>
      mocks.importPoolSkillFromHub(...a),
  },
}));

vi.mock("../../../api/modules/skill", () => ({
  invalidateSkillCache: (...a: unknown[]) => mocks.invalidateSkillCache(...a),
}));

vi.mock("../../../utils/skillChangeEvents", () => ({
  notifySkillChange: (...a: unknown[]) => mocks.notifySkillChange(...a),
}));

vi.mock("../../../utils/operationScope", () => ({
  operationScope: mocks.operationScope,
}));
import { useMarketInstall } from "./useMarketInstall";

const skillResult = {
  source: "github",
  slug: "cool-skill",
  source_url: "https://example.com/cool-skill.zip",
  version: "1.2.0",
  name: "Cool Skill",
  description: null,
  author: null,
  icon_url: null,
  stats: null,
};

async function flush() {
  await act(async () => {
    for (let i = 0; i < 6; i++) await Promise.resolve();
  });
}

async function advance(ms: number) {
  await act(async () => {
    vi.advanceTimersByTime(ms);
  });
  await flush();
}

function mount(hooks?: {
  onSuccess?: (item: unknown) => void;
  onError?: (item: unknown) => void;
}) {
  return renderHook(() =>
    useMarketInstall({
      selectedAgent: "agent-1",
      onSuccess: hooks?.onSuccess,
      onError: hooks?.onError,
    } as never),
  );
}

describe("useMarketInstall — pool installs", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("completes a pool install and fires onSuccess", async () => {
    const onSuccess = vi.fn();
    mocks.importPoolSkillFromHub.mockResolvedValue({ name: "cool-skill" });
    const { result } = mount({ onSuccess });

    act(() => {
      result.current.enqueue([skillResult], "pool");
    });
    await flush();

    expect(result.current.queue).toHaveLength(1);
    expect(result.current.queue[0].status).toBe("completed");
    expect(result.current.queue[0].installedName).toBe("cool-skill");
    expect(onSuccess).toHaveBeenCalledTimes(1);
    expect(mocks.invalidateSkillCache).toHaveBeenCalledWith({ pool: true });
    expect(mocks.importPoolSkillFromHub).toHaveBeenCalledWith(
      expect.objectContaining({ provider_key: skillResult.source }),
    );
  });

  it("marks a failed pool install with the server message", async () => {
    const onError = vi.fn();
    mocks.importPoolSkillFromHub.mockRejectedValue(new Error("scan blocked"));
    const { result } = mount({ onError });

    act(() => {
      result.current.enqueue([skillResult], "pool");
    });
    await flush();

    expect(result.current.queue[0].status).toBe("failed");
    expect(result.current.queue[0].message).toBe("scan blocked");
    expect(onError).toHaveBeenCalledTimes(1);
  });

  it("cancels an in-flight pool install after import resolves", async () => {
    let resolveImport!: (v: unknown) => void;
    mocks.importPoolSkillFromHub.mockReturnValue(
      new Promise((res) => {
        resolveImport = res;
      }),
    );
    const { result } = mount();

    let itemId = "";
    act(() => {
      const items = result.current.enqueue([skillResult], "pool");
      itemId = items[0].id;
    });
    await flush();
    expect(result.current.queue[0].status).toBe("installing");

    act(() => {
      result.current.cancel(itemId);
    });
    await act(async () => {
      resolveImport({ name: "cool-skill" });
    });
    await flush();

    expect(result.current.queue[0].status).toBe("cancelled");
    expect(mocks.invalidateSkillCache).not.toHaveBeenCalled();
  });

  it("cancels a queued (not yet started) item immediately", async () => {
    let resolveFirst!: (v: unknown) => void;
    mocks.importPoolSkillFromHub.mockImplementation(() => {
      if (mocks.importPoolSkillFromHub.mock.calls.length === 1) {
        return new Promise((res) => {
          resolveFirst = res;
        });
      }
      return Promise.resolve({ name: "second" });
    });
    const { result } = mount();

    let secondId = "";
    act(() => {
      const items = result.current.enqueue(
        [
          { ...skillResult, slug: "one" },
          { ...skillResult, slug: "two" },
        ],
        "pool",
      );
      secondId = items[1].id;
    });
    await flush();

    act(() => {
      result.current.cancel(secondId);
    });
    await flush();
    expect(result.current.queue.find((it) => it.id === secondId)?.status).toBe(
      "cancelled",
    );

    await act(async () => {
      resolveFirst({ name: "first" });
    });
    await flush();
    // The cancelled item never runs; queue drains.
    expect(result.current.queue[0].status).toBe("completed");
    expect(mocks.importPoolSkillFromHub).toHaveBeenCalledTimes(1);
  });

  it("installs queued items sequentially", async () => {
    mocks.importPoolSkillFromHub
      .mockResolvedValueOnce({ name: "first" })
      .mockResolvedValueOnce({ name: "second" });
    const { result } = mount();

    act(() => {
      result.current.enqueue(
        [
          { ...skillResult, slug: "one" },
          { ...skillResult, slug: "two" },
        ],
        "pool",
      );
    });
    await flush();

    expect(mocks.importPoolSkillFromHub).toHaveBeenCalledTimes(2);
    expect(result.current.queue.map((it) => it.status)).toEqual([
      "completed",
      "completed",
    ]);
  });

  it("retry re-queues a failed item and reruns it", async () => {
    const onSuccess = vi.fn();
    mocks.importPoolSkillFromHub
      .mockRejectedValueOnce(new Error("transient"))
      .mockResolvedValueOnce({ name: "cool-skill" });
    const { result } = mount({ onSuccess });

    let itemId = "";
    act(() => {
      const items = result.current.enqueue([skillResult], "pool");
      itemId = items[0].id;
    });
    await flush();
    expect(result.current.queue[0].status).toBe("failed");

    act(() => {
      result.current.retry(itemId);
    });
    await flush();

    expect(result.current.queue[0].status).toBe("completed");
    expect(onSuccess).toHaveBeenCalledTimes(1);
  });

  it("retry is a no-op for unknown ids", async () => {
    mocks.importPoolSkillFromHub.mockResolvedValue({ name: "x" });
    const { result } = mount();
    act(() => {
      result.current.enqueue([skillResult], "pool");
    });
    await flush();
    const before = result.current.queue;
    act(() => {
      result.current.retry("nope");
    });
    await flush();
    expect(result.current.queue).toEqual(before);
  });

  it("clearFinished keeps queued and installing items only", async () => {
    let hangResolve!: (v: unknown) => void;
    mocks.importPoolSkillFromHub.mockImplementation(() => {
      if (mocks.importPoolSkillFromHub.mock.calls.length === 1) {
        return new Promise((res) => {
          hangResolve = res;
        });
      }
      return Promise.resolve({ name: "later" });
    });
    const { result } = mount();

    act(() => {
      result.current.enqueue(
        [
          { ...skillResult, slug: "hang" },
          { ...skillResult, slug: "done" },
        ],
        "pool",
      );
    });
    await flush();
    // First item is installing (hung), second is queued behind it.
    expect(result.current.queue.map((it) => it.status)).toEqual([
      "installing",
      "queued",
    ]);

    act(() => {
      result.current.clearFinished();
    });
    expect(result.current.queue.map((it) => it.status)).toEqual([
      "installing",
      "queued",
    ]);

    await act(async () => {
      hangResolve({ name: "done-hang" });
    });
    await flush();

    act(() => {
      result.current.clearFinished();
    });
    expect(result.current.queue).toHaveLength(0);
  });
});

describe("useMarketInstall — workspace installs (polling)", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.stubGlobal("navigator", {
      locks: {
        request: async (
          _: string,
          _opts: unknown,
          fn: (lock: object) => Promise<void>,
        ) => fn({}),
      },
    });
    vi.useFakeTimers();
    mocks.cancelHubSkillInstall.mockResolvedValue({ status: "cancelled" });
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  function switchable() {
    return renderHook(
      (selectedAgent: string) => useMarketInstall({ selectedAgent }),
      { initialProps: "a" },
    );
  }

  it.each(["offline", "blank", "missing", "gateway"])(
    "reserves the target without a receipt: %s",
    async (mode) => {
      const { result, rerender } = switchable();
      if (mode === "offline")
        mocks.startHubSkillInstall.mockRejectedValueOnce(
          new TypeError("network"),
        );
      else if (mode === "gateway")
        mocks.startHubSkillInstall.mockRejectedValueOnce({ status: 502 });
      else
        mocks.startHubSkillInstall.mockResolvedValueOnce(
          mode === "blank" ? { task_id: "  " } : {},
        );
      act(() => {
        result.current.enqueue([skillResult], "workspace");
      });
      await flush();
      const item = result.current.queue[0];
      expect(item).toMatchObject({ status: "unverified", agentId: "a" });
      expect(item.resumeTaskId).toBeUndefined();
      rerender("b");
      act(() => {
        result.current.retry(item.id);
        result.current.cancel(item.id);
        result.current.clearFinished();
      });
      rerender("a");
      act(() => {
        result.current.enqueue([skillResult], "workspace");
      });
      await flush();
      expect(result.current.queue).toHaveLength(1);
      expect(mocks.startHubSkillInstall).toHaveBeenCalledTimes(1);
      expect(mocks.getHubSkillInstallStatus).not.toHaveBeenCalled();
    },
  );

  it("reserves a lost start across remounts until explicitly checked", async () => {
    mocks.startHubSkillInstall.mockRejectedValueOnce(new TypeError("offline"));
    const a = switchable();
    act(() => {
      a.result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    a.unmount();
    const b = switchable();
    act(() => {
      b.result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    const item = b.result.current.queue[0];
    expect(item.canRelease).toBe(true);
    act(() => b.result.current.retry(item.id, true));
    await flush();
    expect(b.result.current.queue).toHaveLength(0);
    expect(mocks.startHubSkillInstall).toHaveBeenCalledTimes(1);
  });
  it("recovers a task after remount and never resubmits on expired status", async () => {
    mocks.startHubSkillInstall.mockResolvedValueOnce({ task_id: "saved" });
    mocks.getHubSkillInstallStatus
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce({ status: 404 });
    for (let i = 0; i < 2; i++) {
      const tab = switchable();
      act(() => {
        tab.result.current.enqueue([skillResult], "workspace");
      });
      await flush();
      expect(tab.result.current.queue[0].status).toBe("unverified");
      if (i) expect(tab.result.current.queue[0].canRelease).toBe(true);
      tab.unmount();
    }
    expect(mocks.startHubSkillInstall).toHaveBeenCalledTimes(1);
    expect(mocks.getHubSkillInstallStatus.mock.calls).toEqual([
      ["saved", "a"],
      ["saved", "a"],
    ]);
  });
  it("does not send a start without an atomic browser lock", async () => {
    vi.stubGlobal("navigator", {});
    const tab = switchable();
    act(() => {
      tab.result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    const first = tab.result.current.queue[0];
    expect(first.status).toBe("failed");
    expect(first.message).toBe("__NO_WEB_LOCKS__");
    expect(mocks.startHubSkillInstall).not.toHaveBeenCalled();
    act(() => tab.result.current.retry(first.id));
    await flush();
    expect(tab.result.current.queue[0]).toMatchObject({
      status: "failed",
      message: "__NO_WEB_LOCKS__",
    });
    expect(mocks.startHubSkillInstall).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
  });

  it("never turns a busy status check into a start after another tab finishes", async () => {
    mocks.startHubSkillInstall.mockResolvedValueOnce({ task_id: "existing" });
    mocks.getHubSkillInstallStatus.mockRejectedValueOnce(new Error("offline"));
    const tab = switchable();
    act(() => {
      tab.result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    const id = tab.result.current.queue[0].id;
    const lock = vi
      .spyOn(navigator.locks, "request")
      .mockImplementationOnce(async (_name, _opts, callback) => callback(null));
    act(() => tab.result.current.retry(id));
    await flush();
    expect(tab.result.current.queue[0].resumeTaskId).toBe("existing");
    expect(tab.result.current.queue[0].message).toBe("__GUARD__");
    lock.mockRestore();
    localStorage.clear();
    act(() => tab.result.current.retry(id));
    await flush();
    expect(tab.result.current.queue[0].canRelease).toBe(true);
    expect(mocks.startHubSkillInstall).toHaveBeenCalledTimes(1);
  });
  it("retains the in-memory receipt if saving its task ID fails", async () => {
    mocks.startHubSkillInstall.mockResolvedValueOnce({ task_id: "live" });
    mocks.getHubSkillInstallStatus
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({
        status: "completed",
        result: { installed: true, name: "demo" },
      });
    const write = Storage.prototype.setItem;
    const spy = vi
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(function (this: Storage, k, v) {
        if (v.includes('"taskId"')) throw new Error("quota");
        write.call(this, k, v);
      });
    try {
      const tab = switchable();
      act(() => {
        tab.result.current.enqueue([skillResult], "workspace");
      });
      await flush();
      expect(tab.result.current.queue[0].resumeTaskId).toBe("live");
      act(() => tab.result.current.retry(tab.result.current.queue[0].id));
      await flush();
      expect(tab.result.current.queue[0].status).toBe("completed");
      expect(mocks.startHubSkillInstall).toHaveBeenCalledTimes(1);
    } finally {
      spy.mockRestore();
    }
  });

  it("allows a new start after explicit rejection", async () => {
    mocks.startHubSkillInstall
      .mockRejectedValueOnce(
        Object.assign(new Error("invalid"), { status: 422 }),
      )
      .mockResolvedValueOnce({ task_id: "ok" });
    mocks.getHubSkillInstallStatus.mockResolvedValueOnce({
      status: "completed",
      result: { installed: true, name: "ok" },
    });
    const { result } = switchable();
    act(() => {
      result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    expect(result.current.queue[0].status).toBe("failed");
    act(() => result.current.retry(result.current.queue[0].id));
    await flush();
    expect(result.current.queue[0].status).toBe("completed");
  });

  it("rechecks the original task after an outage, even after changing agents", async () => {
    const done = vi.fn();
    const { result, rerender } = renderHook(
      (selectedAgent: string) =>
        useMarketInstall({ selectedAgent, onSuccess: done }),
      { initialProps: "a" },
    );
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "t1" });
    mocks.getHubSkillInstallStatus
      .mockRejectedValueOnce(new Error("503"))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({
        status: "completed",
        result: { installed: true, name: "ready" },
      });
    act(() => {
      result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    const id = result.current.queue[0].id;
    expect(result.current.queue[0]).toMatchObject({
      status: "unverified",
      resumeTaskId: "t1",
    });
    act(() => {
      result.current.clearFinished();
      result.current.enqueue([skillResult], "workspace");
    });
    expect(result.current.queue).toHaveLength(1);
    rerender("b");
    act(() => {
      result.current.retry(id);
      result.current.retry(id);
    });
    await flush();
    expect(result.current.queue[0].status).toBe("unverified");
    act(() => result.current.retry(id));
    await flush();
    expect(mocks.getHubSkillInstallStatus.mock.calls).toEqual([
      ["t1", "a"],
      ["t1", "a"],
      ["t1", "a"],
    ]);
    expect(mocks.startHubSkillInstall).toHaveBeenCalledTimes(1);
    expect(result.current.queue[0].status).toBe("completed");
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("pins queued starts, polling, retries, notifications and cache to the enqueue agent", async () => {
    const { result, rerender } = switchable();
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "a-task" });
    mocks.getHubSkillInstallStatus
      .mockResolvedValueOnce({ status: "pending" })
      .mockResolvedValueOnce({ status: "failed", error: "network" })
      .mockResolvedValue({
        status: "completed",
        result: { installed: true, name: "ok" },
      });
    act(() => {
      result.current.enqueue(
        [skillResult, { ...skillResult, slug: "next" }],
        "workspace",
      );
    });
    rerender("b");
    await flush();
    await advance(1000);
    expect(result.current.queue.map((q) => q.status)).toEqual([
      "failed",
      "completed",
    ]);
    act(() => result.current.retry(result.current.queue[0].id));
    await flush();
    expect(
      mocks.startHubSkillInstall.mock.calls.map((args) => args[1]),
    ).toEqual(["a", "a", "a"]);
    expect(
      mocks.getHubSkillInstallStatus.mock.calls.map((args) => args[1]),
    ).toEqual(["a", "a", "a", "a"]);
    expect(mocks.invalidateSkillCache.mock.calls).toEqual([
      [{ agentId: "a", workspaces: true }],
      [{ agentId: "a", workspaces: true }],
    ]);
    expect(mocks.notifySkillChange.mock.calls).toEqual([["a"], ["a"]]);
  });

  it("reserves one active task per source, slug, version and destination even before start resolves", async () => {
    const { result, rerender } = switchable();
    mocks.startHubSkillInstall.mockReturnValue(new Promise(() => {}));
    const save = () => result.current.enqueue([skillResult], "workspace")[0];
    act(() => {
      const first = save();
      result.current.cancel(first.id);
      expect(save().id).toBe(first.id);
      result.current.enqueue(
        [
          { ...skillResult, version: "2" },
          { ...skillResult, slug: "other" },
          { ...skillResult, source: "other" },
        ],
        "workspace",
      );
      result.current.enqueue([skillResult, skillResult], "pool");
      result.current.clearFinished();
    });
    rerender("b");
    act(() => {
      save();
      result.current.enqueue([skillResult], "pool");
    });
    expect(result.current.queue).toHaveLength(6);
    expect(result.current.queue[0].status).toBe("cancelling");
    expect(result.current.queue[5].agentId).toBe("b");
    const old = result.current.queue[1];
    act(() => {
      result.current.cancel(old.id);
      result.current.enqueue([old.result], "workspace");
    });
    rerender("a");
    act(() => {
      const [fresh] = result.current.enqueue([old.result], "workspace");
      result.current.retry(old.id);
      expect(fresh.id).not.toBe(old.id);
    });
    expect(result.current.reveal?.id).toBe(
      result.current.queue[result.current.queue.length - 1].id,
    );
    expect(result.current.queue[1].status).toBe("cancelled");
    await flush();
    expect(result.current.queue[0].status).toBe("cancelled");
  });

  it("cancels once with the original agent and retains a failed cancellation until recovery", async () => {
    const { result, rerender } = switchable();
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "t" });
    mocks.getHubSkillInstallStatus.mockResolvedValue({ status: "pending" });
    mocks.cancelHubSkillInstall.mockRejectedValueOnce(new Error("offline"));
    act(() => {
      result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    rerender("b");
    const cancel = () => result.current.cancel(result.current.queue[0].id);
    act(() => {
      cancel();
      cancel();
    });
    await advance(1000);
    expect(result.current.queue[0]).toMatchObject({
      status: "installing",
      message: expect.stringContaining("offline"),
    });
    act(cancel);
    await advance(1000);
    expect(mocks.cancelHubSkillInstall.mock.calls).toEqual([
      ["t", "a"],
      ["t", "a"],
    ]);
    expect(result.current.queue[0].status).toBe("cancelled");
  });

  it.each(["identity", "lock"])(
    "cancels before sending while waiting for the %s check and drains the queue",
    async (stage) => {
      let release!: () => void;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      const lock = vi.spyOn(navigator.locks, "request");
      if (stage === "identity") {
        mocks.operationScope.mockImplementationOnce(async (agent) => {
          await gate;
          return agent;
        });
      } else {
        lock.mockImplementationOnce(async (name, _opts, callback) => {
          await gate;
          return callback({ name, mode: "exclusive" });
        });
      }
      mocks.startHubSkillInstall.mockResolvedValue({ task_id: "unexpected" });
      mocks.importPoolSkillFromHub.mockResolvedValueOnce({ name: "next" });
      const { result } = switchable();
      const write = vi.spyOn(Storage.prototype, "setItem");
      try {
        act(() => {
          result.current.enqueue([skillResult], "workspace");
          result.current.enqueue([skillResult], "pool");
        });
        await flush();
        expect(mocks.operationScope).toHaveBeenCalledWith("a");
        expect(lock).toHaveBeenCalledTimes(stage === "identity" ? 0 : 1);
        expect(mocks.startHubSkillInstall).not.toHaveBeenCalled();
        act(() => result.current.cancel(result.current.queue[0].id));
        expect(result.current.queue[0].status).toBe("cancelling");
        await act(async () => release());
        await flush();

        expect(result.current.queue.map((q) => q.status)).toEqual([
          "cancelled",
          "completed",
        ]);
        expect(mocks.startHubSkillInstall).not.toHaveBeenCalled();
        expect(mocks.cancelHubSkillInstall).not.toHaveBeenCalled();
        expect(mocks.getHubSkillInstallStatus).not.toHaveBeenCalled();
        expect(write).not.toHaveBeenCalled();
        expect(result.current.queue[0].receipt).toBeUndefined();
      } finally {
        write.mockRestore();
        lock.mockRestore();
      }
    },
  );

  it.each(["known", "unknown"])(
    "reconciles a %s remote task when cancelled during recovery",
    async (state) => {
      mocks.startHubSkillInstall.mockResolvedValueOnce(
        state === "known" ? { task_id: "saved" } : {},
      );
      if (state === "known")
        mocks.getHubSkillInstallStatus.mockRejectedValueOnce(
          new Error("offline"),
        );
      const first = switchable();
      act(() => {
        first.result.current.enqueue([skillResult], "workspace");
      });
      await flush();
      expect(first.result.current.queue[0].status).toBe("unverified");
      first.unmount();

      const { result } = switchable();
      act(() => {
        const [item] = result.current.enqueue([skillResult], "workspace");
        result.current.cancel(item.id);
      });
      await flush();
      expect(mocks.startHubSkillInstall).toHaveBeenCalledTimes(1);
      if (state === "known") {
        expect(mocks.cancelHubSkillInstall.mock.calls).toEqual([
          ["saved", "a"],
        ]);
        expect(result.current.queue[0].status).toBe("cancelled");
        expect(localStorage.length).toBe(0);
      } else {
        expect(mocks.cancelHubSkillInstall).not.toHaveBeenCalled();
        expect(result.current.queue[0]).toMatchObject({
          status: "unverified",
          canRelease: true,
        });
        expect(localStorage.length).toBe(1);
      }
    },
  );

  it("keeps a pending start reserved through cancellation after switching agents", async () => {
    let release!: (value: { task_id: string }) => void;
    mocks.startHubSkillInstall.mockReturnValue(
      new Promise((resolve) => {
        release = resolve;
      }),
    );
    const { result, rerender } = switchable();
    act(() => {
      result.current.enqueue([skillResult], "workspace", "First (a)");
    });
    await flush();
    expect(mocks.startHubSkillInstall).toHaveBeenCalledTimes(1);
    act(() => {
      result.current.cancel(result.current.queue[0].id);
      result.current.enqueue([skillResult], "workspace", "Renamed");
    });
    rerender("b");
    await flush();
    await act(async () => release({ task_id: "late" }));
    await flush();
    expect(mocks.cancelHubSkillInstall.mock.calls).toEqual([["late", "a"]]);
    expect(result.current.queue).toEqual([
      expect.objectContaining({
        agentId: "a",
        agentLabel: "First (a)",
        status: "cancelled",
      }),
    ]);
    expect(mocks.getHubSkillInstallStatus).not.toHaveBeenCalled();
  });

  it("keeps a failed retry scoped to the old agent while a new agent installs the same skill", async () => {
    const { result, rerender } = switchable();
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "task" });
    mocks.getHubSkillInstallStatus
      .mockResolvedValueOnce({
        status: "failed",
        error: 'blocked - {"detail":"blocked"}',
      })
      .mockResolvedValue({ status: "pending" });
    act(() => {
      result.current.enqueue([skillResult], "workspace", "First");
    });
    await flush();
    expect(result.current.queue[0].message).toBe("blocked");
    rerender("b");
    act(() => {
      result.current.enqueue([skillResult], "workspace", "Second");
      result.current.retry(result.current.queue[0].id);
    });
    expect(
      result.current.queue.map((q) => [q.agentId, q.agentLabel, q.status]),
    ).toEqual([
      ["a", "First", "queued"],
      ["b", "Second", "installing"],
    ]);
    await flush();
    act(() => result.current.cancel(result.current.queue[1].id));
    await advance(1000);
    expect(
      mocks.startHubSkillInstall.mock.calls.map((args) => args[1]),
    ).toEqual(["a", "b", "a"]);
  });

  it("polls until completion, notifies skill change", async () => {
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "t1" });
    mocks.getHubSkillInstallStatus
      .mockResolvedValueOnce({ status: "installing" })
      .mockResolvedValueOnce({
        status: "completed",
        result: { installed: true, name: "cool-skill" },
      });
    const onSuccess = vi.fn();
    const { result } = mount({ onSuccess });

    act(() => {
      result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    expect(result.current.queue[0].status).toBe("installing");

    await advance(1000);
    await advance(1000);

    expect(result.current.queue[0].status).toBe("completed");
    expect(result.current.queue[0].installedName).toBe("cool-skill");
    expect(mocks.notifySkillChange).toHaveBeenCalledWith("agent-1");
    expect(mocks.startHubSkillInstall).toHaveBeenCalledWith(
      expect.objectContaining({ provider_key: skillResult.source }),
      "agent-1",
    );
    expect(mocks.invalidateSkillCache).toHaveBeenCalledWith({
      agentId: "agent-1",
      workspaces: true,
    });
    expect(onSuccess).toHaveBeenCalledTimes(1);
  });

  it("surfaces the server error on a failed poll", async () => {
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "t1" });
    mocks.getHubSkillInstallStatus.mockResolvedValue({
      status: "failed",
      error: "dependency missing",
    });
    const onError = vi.fn();
    const { result } = mount({ onError });

    act(() => {
      result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    await advance(1000);

    expect(result.current.queue[0].status).toBe("failed");
    expect(result.current.queue[0].message).toBe("dependency missing");
    expect(onError).toHaveBeenCalledTimes(1);
  });

  it("treats a server-side cancel as cancelled", async () => {
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "t1" });
    mocks.getHubSkillInstallStatus.mockResolvedValue({ status: "cancelled" });
    const { result } = mount();

    act(() => {
      result.current.enqueue([skillResult], "workspace");
    });
    await flush();
    await advance(1000);

    expect(result.current.queue[0].status).toBe("cancelled");
  });

  it("cancels the running task when the user cancels mid-poll", async () => {
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "t1" });
    mocks.getHubSkillInstallStatus.mockResolvedValue({ status: "installing" });
    const { result } = mount();

    let itemId = "";
    act(() => {
      const items = result.current.enqueue([skillResult], "workspace");
      itemId = items[0].id;
    });
    await flush();
    expect(result.current.queue[0].status).toBe("installing");

    act(() => {
      result.current.cancel(itemId);
    });
    await advance(1000);

    expect(mocks.cancelHubSkillInstall).toHaveBeenCalledWith("t1", "agent-1");
    expect(result.current.queue[0].status).toBe("cancelled");
  });

  it("times out after 90s and aborts the task", async () => {
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "t1" });
    mocks.getHubSkillInstallStatus.mockResolvedValue({ status: "installing" });
    const { result, rerender } = renderHook(
      (selectedAgent: string) => useMarketInstall({ selectedAgent }),
      { initialProps: "agent-1" },
    );

    act(() => {
      result.current.enqueue([skillResult], "workspace");
    });
    await flush();

    rerender("agent-2");
    // Drive past the 90s timeout in 15s steps.
    for (let i = 0; i < 7; i++) await advance(15_000);

    expect(mocks.cancelHubSkillInstall).toHaveBeenCalledWith("t1", "agent-1");
    expect(result.current.queue[0].status).toBe("failed");
    expect(result.current.queue[0].message).toBe("__TIMED_OUT__");
  });

  it("passes override name and version to the installer", async () => {
    mocks.startHubSkillInstall.mockResolvedValue({ task_id: "t1" });
    mocks.getHubSkillInstallStatus.mockResolvedValue({
      status: "completed",
      result: { installed: true, name: "renamed" },
    });
    const { result } = mount();

    act(() => {
      result.current.enqueue([{ ...skillResult, version: "" }], "workspace");
    });
    await flush();
    await advance(1000);

    expect(mocks.startHubSkillInstall).toHaveBeenCalledWith(
      expect.objectContaining({
        bundle_url: skillResult.source_url,
        enable: true,
      }),
      "agent-1",
    );
    // Empty version normalizes to undefined
    const args = mocks.startHubSkillInstall.mock.calls[0][0];
    expect(args.version).toBeUndefined();
  });
});
