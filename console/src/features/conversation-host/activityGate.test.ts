import { describe, expect, it, vi } from "vitest";
import {
  conversationActivity,
  createActivityGate,
  trackConversationOperation,
} from "./activityGate";

const scope = { agentId: "agent", chatId: "chat" };

describe("conversation activity admission", () => {
  it("serializes agent settings with submissions across chats without blocking stops or other agents", () => {
    const gate = createActivityGate();
    const settings = gate.begin(
      { agentId: "agent", chatId: "" },
      "agent-settings",
    )!;
    expect(gate.begin(scope, "submit")).toBeNull();
    expect(gate.begin(scope, "approval")).toBeNull();
    expect(gate.begin({ ...scope, chatId: "other" }, "prepare")).toBeNull();
    expect(gate.tryFreeze(scope)).toBeNull();
    const stop = gate.begin(scope, "stop")!;
    const other = gate.begin({ agentId: "other", chatId: "chat" }, "submit")!;
    expect(stop).not.toBeNull();
    expect(other).not.toBeNull();
    settings.release();
    stop.release();
    const submit = gate.begin(scope, "submit")!;
    expect(
      gate.begin({ agentId: "agent", chatId: "" }, "agent-settings"),
    ).toBeNull();
    submit.release();
    other.release();
    expect(
      gate.begin({ agentId: "agent", chatId: "" }, "agent-settings"),
    ).not.toBeNull();
  });
  it("releases failed asynchronous operations without swallowing their error", async () => {
    const failure = new Error("network failed");
    const action = trackConversationOperation(
      () => scope,
      "submit",
      async () => {
        expect(conversationActivity.tryFreeze(scope)).toBeNull();
        throw failure;
      },
    );
    await expect(action()).rejects.toBe(failure);
    expect(conversationActivity.getOperations(scope)).toEqual([]);
  });

  it("does not call the transport when switching has frozen admission", async () => {
    let calls = 0;
    const action = trackConversationOperation(
      () => scope,
      "submit",
      async (value: string) => {
        calls += 1;
        return value;
      },
    );
    const permit = conversationActivity.tryFreeze(scope)!;
    try {
      await expect(action("message")).rejects.toMatchObject({
        name: "AbortError",
      });
      expect(calls).toBe(0);
    } finally {
      permit.release();
    }
    await expect(action("message")).resolves.toBe("message");
    expect(conversationActivity.getOperations(scope)).toEqual([]);
  });

  it("cannot freeze between concurrent operations until every operation settles", () => {
    const gate = createActivityGate();
    const submit = gate.begin(scope, "submit")!;
    const stop = gate.begin(scope, "stop")!;
    expect(gate.tryFreeze(scope)).toBeNull();
    submit.release();
    submit.release();
    expect(gate.getOperations(scope)).toEqual(["stop"]);
    expect(gate.tryFreeze(scope)).toBeNull();
    stop.release();
    expect(gate.tryFreeze(scope)?.isCurrent()).toBe(true);
  });

  it("holds admission closed throughout an asynchronous backend status check", async () => {
    const gate = createActivityGate();
    const permit = gate.tryFreeze(scope)!;
    await Promise.resolve();
    for (const operation of [
      "prepare",
      "create",
      "submit",
      "steer",
      "approval",
      "stop",
      "resume",
    ] as const) {
      expect(gate.begin(scope, operation)).toBeNull();
    }
    expect(gate.tryFreeze(scope)).toBeNull();
    permit.release();
    expect(gate.begin(scope, "submit")).not.toBeNull();
  });

  it("does not let stale cleanup release a newer switch", () => {
    const gate = createActivityGate();
    const oldPermit = gate.tryFreeze(scope)!;
    oldPermit.release();
    const newPermit = gate.tryFreeze(scope)!;
    oldPermit.release();
    expect(oldPermit.isCurrent()).toBe(false);
    expect(newPermit.isCurrent()).toBe(true);
    expect(gate.begin(scope, "resume")).toBeNull();
  });

  it("tracks the captured scope and keeps tuple identities distinct", () => {
    const gate = createActivityGate();
    const first = { agentId: "a:b", chatId: "c" };
    const second = { agentId: "a", chatId: "b:c" };
    const lease = gate.begin(first, "prepare")!;
    first.chatId = "changed";
    expect(gate.tryFreeze(second)).not.toBeNull();
    lease.release();
    expect(gate.getOperations({ agentId: "a:b", chatId: "c" })).toEqual([]);
  });

  it("keeps activity releasable when a subscriber throws", () => {
    const gate = createActivityGate();
    const failure = new Error("observer failed");
    const report = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      gate.subscribe(() => {
        throw failure;
      });
      const observed: boolean[] = [];
      gate.subscribe(() => observed.push(gate.isFrozen()));
      const operation = gate.begin(scope, "submit")!;
      expect(gate.tryFreeze(scope)).toBeNull();
      operation.release();
      const permit = gate.tryFreeze(scope)!;
      expect(gate.begin(scope, "submit")).toBeNull();
      permit.release();
      expect(observed).toEqual([false, false, true, false]);
      expect(report).toHaveBeenCalledWith(expect.any(String), failure);
      expect(gate.isFrozen()).toBe(false);
      expect(gate.getOperations(scope)).toEqual([]);
    } finally {
      report.mockRestore();
    }
  });

  it("does not notify newly mounted or detached owners in the same pass", () => {
    const gate = createActivityGate();
    const next = vi.fn();
    const old = vi.fn();
    const attach = gate.subscribe(() => {
      attach();
      detach();
      gate.subscribe(next);
      gate.subscribe(old);
    });
    const detach = gate.subscribe(old);
    const permit = gate.tryFreeze(scope)!;
    expect(old).not.toHaveBeenCalled();
    expect(next).not.toHaveBeenCalled();
    permit.release();
    expect(old).toHaveBeenCalledOnce();
    expect(next).toHaveBeenCalledOnce();
  });

  it("notifies on meaningful changes and allows subscribers to detach", () => {
    const gate = createActivityGate();
    const revisions: number[] = [];
    const unsubscribe = gate.subscribe(() =>
      revisions.push(gate.getRevision()),
    );
    const lease = gate.begin(scope, "create")!;
    expect(gate.tryFreeze(scope)).toBeNull();
    lease.release();
    lease.release();
    unsubscribe();
    gate.tryFreeze(scope);
    expect(revisions).toEqual([1, 2]);
  });
});
