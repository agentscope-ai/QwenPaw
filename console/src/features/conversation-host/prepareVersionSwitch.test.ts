import { describe, expect, it, vi } from "vitest";
import { createActivityGate } from "./activityGate";
import {
  prepareVersionSwitch,
  type LocalSwitchState,
} from "./prepareVersionSwitch";

function setup() {
  const gate = createActivityGate();
  const controller = new AbortController();
  let local: LocalSwitchState = { hasUnsentContent: false, contentRevision: 0 };
  return {
    gate,
    controller,
    setLocal: (value: LocalSwitchState) => {
      local = value;
    },
    options: {
      gate,
      scope: { agentId: "agent", chatId: "chat" },
      signal: controller.signal,
      isCurrent: vi.fn(() => true),
      readLocal: () => local,
      readStatus: vi.fn(async () => "idle" as "idle" | "running"),
      confirmDiscard: vi.fn(async () => true),
    },
  };
}

describe("idle version switch preparation", () => {
  it.each(["running", "draft", "aborted", "replaced", "abandon"])(
    "rechecks the local page after an SDK observation retry (%s)",
    async (phase) => {
      const { options, gate, controller, setLocal } = setup();
      const retryExecutionLookup = vi.fn(async () => {
        expect(gate.isFrozen()).toBe(true);
        if (phase === "replaced") options.isCurrent.mockReturnValue(false);
        if (phase === "aborted") controller.abort();
        setLocal({
          blocker: phase === "running" ? "running" : undefined,
          hasUnsentContent: phase === "draft",
          contentRevision: 1,
        });
      });
      setLocal({
        blocker: "session-transition",
        retryExecutionLookup,
        hasUnsentContent: false,
        contentRevision: 0,
      });
      options.confirmDiscard.mockResolvedValue(false);
      const result = await prepareVersionSwitch({
        ...options,
        confirmAbandon: phase === "abandon" ? vi.fn() : undefined,
      });
      expect(retryExecutionLookup).toHaveBeenCalledTimes(
        phase === "abandon" ? 0 : 1,
      );
      expect(options.confirmDiscard).toHaveBeenCalledTimes(
        phase === "draft" ? 1 : 0,
      );
      expect(options.readStatus).not.toHaveBeenCalled();
      expect(gate.isFrozen()).toBe(false);
      if (phase === "running" || phase === "abandon")
        expect(result).toEqual({
          status: "blocked",
          reason: phase === "running" ? "running" : "session-transition",
        });
      else expect(result.status).toBe("canceled");
    },
  );

  it.each(["stable", "confirmation", "status"])(
    "confirms file-only edits and rechecks them after %s",
    async (stage) => {
      const { options, setLocal } = setup();
      const local = {
        hasUnsentContent: false,
        contentRevision: 0,
        hasUnsavedFiles: true,
        workspaceRevision: 1,
      };
      setLocal(local);
      options.confirmDiscard.mockImplementation(async () => {
        if (stage === "confirmation")
          setLocal({ ...local, workspaceRevision: 2 });
        return true;
      });
      options.readStatus.mockImplementation(async () => {
        if (stage === "status") setLocal({ ...local, workspaceRevision: 2 });
        return "idle";
      });
      const result = await prepareVersionSwitch(options);
      expect(options.confirmDiscard).toHaveBeenCalledOnce();
      if (stage === "stable") {
        expect(result.status).toBe("ready");
        if (result.status === "ready") result.permit.release();
      } else
        expect(result).toEqual({
          status: "blocked",
          reason: "content-changed",
        });
    },
  );
  it("retains the freeze after an idle check until mounting releases it", async () => {
    const { gate, options } = setup();
    const result = await prepareVersionSwitch(options);
    expect(result.status).toBe("ready");
    expect(gate.begin(options.scope, "submit")).toBeNull();
    if (result.status !== "ready") throw new Error("Expected permit");
    expect(result.permit.isCurrent()).toBe(true);
    result.permit.release();
    expect(result.permit.isCurrent()).toBe(false);
    expect(gate.isFrozen()).toBe(false);
  });

  it("does not query idle while a local operation is still in flight", async () => {
    const { gate, options } = setup();
    const operation = gate.begin(options.scope, "prepare")!;
    expect(await prepareVersionSwitch(options)).toEqual({
      status: "blocked",
      reason: "busy",
    });
    expect(options.readStatus).not.toHaveBeenCalled();
    operation.release();
  });

  it.each([
    "running",
    "unresolved-submission",
    "uploading",
    "recording",
    "editing-attachment",
    "composing",
    "session-transition",
  ] as const)(
    "does not use backend idle to bypass local %s",
    async (blocker) => {
      const { gate, options, setLocal } = setup();
      setLocal({ blocker, hasUnsentContent: false, contentRevision: 0 });
      expect(await prepareVersionSwitch(options)).toEqual({
        status: "blocked",
        reason: blocker,
      });
      expect(options.readStatus).not.toHaveBeenCalled();
      expect(gate.isFrozen()).toBe(false);
    },
  );

  it("rechecks backend status after a discard confirmation", async () => {
    const { gate, options, setLocal } = setup();
    setLocal({ hasUnsentContent: true, contentRevision: 1 });
    options.confirmDiscard.mockImplementation(async () => {
      options.readStatus.mockResolvedValue("running");
      return true;
    });
    expect(await prepareVersionSwitch(options)).toEqual({
      status: "blocked",
      reason: "running",
    });
    expect(gate.isFrozen()).toBe(false);
  });

  it("does not discard new input that arrived during the status request", async () => {
    const { options, setLocal } = setup();
    setLocal({ hasUnsentContent: true, contentRevision: 1 });
    options.readStatus.mockImplementation(async () => {
      setLocal({ hasUnsentContent: true, contentRevision: 2 });
      return "idle";
    });
    expect(await prepareVersionSwitch(options)).toEqual({
      status: "blocked",
      reason: "content-changed",
    });
  });

  it("releases a canceled check even if the status transport ignores abort", async () => {
    const { gate, options, controller } = setup();
    options.readStatus.mockImplementation(() => new Promise(() => {}));
    const pending = prepareVersionSwitch(options);
    controller.abort();
    expect(await pending).toEqual({ status: "canceled" });
    expect(gate.isFrozen()).toBe(false);
  });

  it("does not allow an idle result for an obsolete route", async () => {
    const { gate, options } = setup();
    options.readStatus.mockImplementation(async () => {
      options.isCurrent.mockReturnValue(false);
      return "idle";
    });
    expect(await prepareVersionSwitch(options)).toEqual({ status: "canceled" });
    expect(gate.isFrozen()).toBe(false);
  });

  it("keeps input when discard is declined and does not query status", async () => {
    const { gate, options, setLocal } = setup();
    setLocal({ hasUnsentContent: true, contentRevision: 1 });
    options.confirmDiscard.mockResolvedValue(false);
    expect(await prepareVersionSwitch(options)).toEqual({ status: "canceled" });
    expect(options.readStatus).not.toHaveBeenCalled();
    expect(options.readLocal().hasUnsentContent).toBe(true);
    expect(gate.isFrozen()).toBe(false);
  });

  it.each(["abort", "replace"])(
    "stops before reading a page lost during freeze notification (%s)",
    async (reason) => {
      const { gate, controller, options, setLocal } = setup();
      setLocal({ hasUnsentContent: true, contentRevision: 1 });
      const readLocal = vi.fn(options.readLocal);
      const detach = gate.subscribe(() => {
        if (reason === "abort") controller.abort();
        else options.isCurrent.mockReturnValue(false);
      });
      const result = await prepareVersionSwitch({ ...options, readLocal });
      detach();
      expect(result.status).toBe("canceled");
      expect(gate.isFrozen()).toBe(false);
      expect(readLocal).not.toHaveBeenCalled();
      expect(options.confirmDiscard).not.toHaveBeenCalled();
      expect(options.readStatus).not.toHaveBeenCalled();
    },
  );

  it("checks the latest activity and file edits until the host accepts the permit", async () => {
    const { gate, options, setLocal } = setup();
    const readLocal = vi.fn(options.readLocal);
    const result = await prepareVersionSwitch({ ...options, readLocal });
    if (result.status !== "ready") throw new Error("Expected permit");
    const empty = { hasUnsentContent: false, contentRevision: 0 };
    setLocal({ ...empty, blocker: "running" });
    expect(result.recheck()).toEqual({ status: "blocked", reason: "running" });
    setLocal({ ...empty, hasUnsavedFiles: true });
    expect(result.recheck()).toEqual({
      status: "blocked",
      reason: "content-changed",
    });
    readLocal.mockImplementationOnce(() => {
      throw new Error("disposed");
    });
    expect(result.recheck()).toEqual({
      status: "blocked",
      reason: "status-unavailable",
    });
    expect(options.readStatus).toHaveBeenCalledOnce();
    result.permit.release();
    expect(result.recheck()).toEqual({ status: "canceled" });
    expect(gate.isFrozen()).toBe(false);
  });

  it("revokes a ready permit when its owner is disposed", async () => {
    const { gate, options, controller } = setup();
    const result = await prepareVersionSwitch(options);
    if (result.status !== "ready") throw new Error("Expected permit");
    controller.abort();
    expect(result.permit.isCurrent()).toBe(false);
    expect(gate.isFrozen()).toBe(false);
  });

  it("does not release a newer check when an aborted response arrives late", async () => {
    const { gate, options, controller } = setup();
    let resolveStatus!: (status: "idle") => void;
    options.readStatus.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveStatus = resolve;
        }),
    );
    const pending = prepareVersionSwitch(options);
    controller.abort();
    expect(await pending).toEqual({ status: "canceled" });
    const next = await prepareVersionSwitch({
      ...options,
      signal: new AbortController().signal,
    });
    if (next.status !== "ready") throw new Error("Expected permit");
    resolveStatus("idle");
    await Promise.resolve();
    expect(next.permit.isCurrent()).toBe(true);
    expect(gate.isFrozen()).toBe(true);
    next.permit.release();
  });

  it("fails closed and releases admission when status fails", async () => {
    const { gate, options } = setup();
    options.readStatus.mockRejectedValue(new Error("offline"));
    expect(await prepareVersionSwitch(options)).toEqual({
      status: "blocked",
      reason: "status-unavailable",
    });
    expect(gate.isFrozen()).toBe(false);
  });

  it("skips a nonexistent backend chat only when local state permits", async () => {
    const { options, setLocal } = setup();
    options.scope.chatId = "";
    setLocal({
      blocker: "unresolved-submission",
      hasUnsentContent: false,
      contentRevision: 0,
    });
    expect((await prepareVersionSwitch(options)).status).toBe("blocked");
    setLocal({ hasUnsentContent: false, contentRevision: 0 });
    const result = await prepareVersionSwitch(options);
    expect(result.status).toBe("ready");
    expect(options.readStatus).not.toHaveBeenCalled();
    if (result.status === "ready") result.permit.release();
  });
});

it("requires explicit abandonment and two idle observations without rewriting the unresolved state", async () => {
  const { gate, options, setLocal } = setup();
  const local: LocalSwitchState = Object.freeze({
    blocker: "unresolved-submission",
    canAbandonTracking: true,
    hasUnsentContent: true,
    contentRevision: 4,
  });
  setLocal(local);
  expect(await prepareVersionSwitch(options)).toEqual({
    status: "blocked",
    reason: "unresolved-submission",
  });
  const confirmAbandon = vi.fn(async () => {
    expect(options.readStatus).toHaveBeenCalledOnce();
    expect(gate.isFrozen()).toBe(true);
    return true;
  });
  const result = await prepareVersionSwitch({ ...options, confirmAbandon });
  expect(result.status).toBe("ready");
  expect(options.readStatus).toHaveBeenCalledTimes(2);
  expect(options.confirmDiscard).not.toHaveBeenCalled();
  expect(options.readLocal()).toBe(local);
  if (result.status === "ready") result.permit.release();
});

it.each(["running", "in-flight", "no-chat", "not-eligible"])(
  "does not offer abandonment confirmation for %s",
  async (reason) => {
    const { gate, options, setLocal } = setup();
    setLocal({
      blocker: "unresolved-submission",
      canAbandonTracking: reason !== "not-eligible",
      hasUnsentContent: false,
      contentRevision: 0,
    });
    if (reason === "running") options.readStatus.mockResolvedValue("running");
    if (reason === "no-chat") options.scope.chatId = "";
    const operation =
      reason === "in-flight" ? gate.begin(options.scope, "resume") : null;
    const confirmAbandon = vi.fn(async () => true);
    expect(
      (await prepareVersionSwitch({ ...options, confirmAbandon })).status,
    ).toBe("blocked");
    expect(confirmAbandon).not.toHaveBeenCalled();
    operation?.release();
    expect(gate.isFrozen()).toBe(false);
  },
);

it.each(["cancel", "backend-started", "new-draft"])(
  "abandons no state when confirmation encounters %s",
  async (reason) => {
    const { gate, options, setLocal } = setup();
    const local: LocalSwitchState = {
      blocker: "unresolved-submission",
      canAbandonTracking: true,
      hasUnsentContent: true,
      contentRevision: 0,
    };
    setLocal(local);
    const result = await prepareVersionSwitch({
      ...options,
      confirmAbandon: async () => {
        if (reason === "backend-started")
          options.readStatus.mockResolvedValue("running");
        if (reason === "new-draft") setLocal({ ...local, contentRevision: 1 });
        return reason !== "cancel";
      },
    });
    expect(result.status).toBe(reason === "cancel" ? "canceled" : "blocked");
    expect(gate.isFrozen()).toBe(false);
    expect(options.readLocal().blocker).toBe("unresolved-submission");
  },
);

it.each(["confirmation", "last idle check"])(
  "cancels stale abandonment when history settles during %s without a render",
  async (stage) => {
    const { gate, options, setLocal } = setup();
    const idle = { hasUnsentContent: false, contentRevision: 0 };
    setLocal({
      ...idle,
      blocker: "unresolved-submission",
      canAbandonTracking: true,
    });
    const result = await prepareVersionSwitch({
      ...options,
      confirmAbandon: async () => {
        if (stage === "confirmation") setLocal(idle);
        else
          options.readStatus.mockImplementationOnce(async () => {
            setLocal(idle);
            return "idle";
          });
        return true;
      },
    });
    expect(result.status).toBe("canceled");
    expect(options.readStatus).toHaveBeenCalledTimes(
      stage === "confirmation" ? 1 : 2,
    );
    expect(gate.isFrozen()).toBe(false);
  },
);
