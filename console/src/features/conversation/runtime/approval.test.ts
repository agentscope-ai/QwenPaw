import { expect, it, vi } from "vitest";
import { ApiError } from "../../../api/request";
import { createActivityGate } from "../../conversation-host/activityGate";
import { createApprovalDecision } from "./approval";
import { approvalTransport } from "../transport/approval";

const scope = { agentId: "owner", chatId: "canonical" };
const identity = {
  agentId: "owner",
  executorId: "child",
  sessionId: "child-session",
  toolName: "execute",
  createdAt: 100,
  rootSessionId: "runtime",
  requestId: "id",
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}
function setup(deadline = () => Date.now() + 60000) {
  const gate = createActivityGate();
  const target = { ...identity };
  const transport = {
    decide: vi
      .fn<typeof approvalTransport.decide>()
      .mockResolvedValue({ success: true, message: "ok" }),
    isPending: vi
      .fn<typeof approvalTransport.isPending>()
      .mockResolvedValue(true),
  };
  return {
    gate,
    target,
    transport,
    owner: createApprovalDecision(scope, target, { gate, transport, deadline }),
  };
}

it("reserves the approval before a gate subscriber can submit a competing decision", async () => {
  const { owner, transport, gate } = setup();
  let competing!: Promise<void>;
  const release = gate.subscribe(() => {
    release();
    competing = owner.decide("deny");
  });
  const first = owner.decide("approve");
  const results = await Promise.allSettled([first, competing]);
  expect(results.map((result) => result.status)).toEqual([
    "fulfilled",
    "rejected",
  ]);
  expect(transport.decide).toHaveBeenCalledOnce();
  expect(owner.getSnapshot().status).toBe("approved");
  expect(gate.getOperations(scope)).toEqual([]);
});

it.each(["gate", "submitting"] as const)(
  "rejects a plugin decision if a conflict appears during %s notification",
  async (phase) => {
    const { owner, gate } = setup();
    const send = vi.fn().mockResolvedValue(Response.json({ resolved: true }));
    const release = (phase === "gate" ? gate : owner).subscribe(() => {
      release();
      owner.reportConflict();
    });
    await expect(owner.executePlugin(send)).rejects.toThrow("归属");
    expect(send).not.toHaveBeenCalled();
    expect(gate.getOperations(scope)).toEqual([]);
    expect(owner.getSnapshot()).toMatchObject({
      status: "pending",
      conflict: true,
    });
    await owner.check();
    await owner.executePlugin(send);
    expect(send).toHaveBeenCalledOnce();
  },
);

it("does not send a decision when the owner is closed during admission", async () => {
  const { owner, gate, transport } = setup();
  const release = gate.subscribe(() => {
    release();
    owner.dispose();
  });
  await expect(owner.decide("deny")).rejects.toMatchObject({
    name: "AbortError",
  });
  expect(transport.decide).not.toHaveBeenCalled();
  expect(gate.getOperations(scope)).toEqual([]);
});

it("preserves plugin responses and keeps success uncertain until the plugin confirms its own schema", async () => {
  const { gate, owner } = setup();
  const response = Response.json({ resolved: true });
  const send = vi.fn(async () => {
    expect(gate.tryFreeze(scope)).toBeNull();
    return response;
  });
  expect(await owner.executePlugin(send)).toBe(response);
  expect(owner.getSnapshot().status).toBe("unknown");
  expect(await response.json()).toEqual({ resolved: true });
  await expect(owner.executePlugin(send)).rejects.toThrow("核对");
  owner.confirmPluginResolved();
  expect(owner.getSnapshot().status).toBe("resolved");
  expect(send).toHaveBeenCalledTimes(1);
  owner.dispose();
});

it("keeps plugin transport failure unknown and requires a read before another deliberate command", async () => {
  const { owner, transport } = setup();
  const send = vi.fn().mockRejectedValue(new TypeError("lost"));
  await expect(owner.executePlugin(send)).rejects.toThrow("lost");
  owner.confirmPluginResolved();
  expect(owner.getSnapshot().status).toBe("unknown");
  await expect(owner.executePlugin(send)).rejects.toThrow("核对");
  expect(send).toHaveBeenCalledTimes(1);
  transport.isPending.mockResolvedValueOnce(true);
  await owner.check();
  const refusal = new Response(null, { status: 403 });
  expect(await owner.executePlugin(async () => refusal)).toBe(refusal);
  expect(owner.getSnapshot().status).toBe("rejected");
  owner.confirmPluginResolved();
  expect(owner.getSnapshot().status).toBe("rejected");
  owner.dispose();
});

it.each([408, 503])(
  "ignores plugin completion after HTTP %s even following a successful attempt",
  async (status) => {
    const { owner } = setup();
    await owner.executePlugin(async () => new Response(null));
    await owner.check();
    await owner.executePlugin(async () => new Response(null, { status }));
    owner.confirmPluginResolved();
    expect(owner.getSnapshot().status).toBe("unknown");
    owner.dispose();
  },
);

it("freezes approval identity and holds admission through a decision, rejecting duplicate or concurrent checks", async () => {
  const { gate, target, transport, owner } = setup();
  const pending = deferred<{ success: boolean; message: string }>();
  transport.decide.mockReturnValueOnce(pending.promise);
  const decision = owner.decide("approve", "similar");
  target.requestId = "other";
  expect(gate.tryFreeze(scope)).toBeNull();
  await expect(owner.decide("deny")).rejects.toThrow();
  await expect(owner.check()).rejects.toThrow();
  expect(transport.decide).toHaveBeenCalledWith(
    identity,
    "approve",
    expect.any(AbortSignal),
    "similar",
  );
  pending.resolve({ success: true, message: "ok" });
  await decision;
  expect(owner.getSnapshot().status).toBe("approved");
  expect(gate.getOperations(scope)).toEqual([]);
  await expect(owner.decide("approve")).rejects.toThrow();
  await expect(owner.check()).rejects.toThrow("已结束");
  owner.dispose();
});

it.each([408, 500])(
  "keeps an uncertain HTTP %s decision unknown until explicit read-only verification",
  async (code) => {
    const { transport, owner } = setup();
    transport.decide.mockRejectedValueOnce(new ApiError(code, "uncertain"));
    await expect(owner.decide("deny")).rejects.toThrow("uncertain");
    expect(owner.getSnapshot().status).toBe("unknown");
    await expect(owner.decide("approve")).rejects.toThrow("核对");
    transport.isPending.mockRejectedValueOnce(new TypeError("offline"));
    await expect(owner.check()).rejects.toThrow("offline");
    expect(owner.getSnapshot()).toMatchObject({
      status: "unknown",
      checking: false,
    });
    transport.isPending.mockResolvedValueOnce(false);
    expect(await owner.check()).toBe(false);
    expect(owner.getSnapshot().status).toBe("unavailable");
    expect(transport.decide).toHaveBeenCalledTimes(1);
    owner.dispose();
  },
);

it("permits a deliberate decision after a pending check and distinguishes explicit rejection", async () => {
  const { transport, owner } = setup();
  transport.decide.mockRejectedValueOnce(new TypeError("lost"));
  await expect(owner.decide("approve")).rejects.toThrow();
  expect(await owner.check()).toBe(true);
  transport.decide.mockRejectedValueOnce(new ApiError(403, "forbidden"));
  await expect(owner.decide("deny")).rejects.toThrow("forbidden");
  expect(owner.getSnapshot().status).toBe("rejected");
  transport.decide.mockRejectedValueOnce(new ApiError(409, "resolved"));
  await expect(owner.decide("deny")).rejects.toThrow("resolved");
  expect(owner.getSnapshot().status).toBe("unavailable");
  owner.dispose();
});

it("blocks admission during switching and retains in-flight protection after unmount without late publication", async () => {
  const { gate, transport, owner } = setup();
  const permit = gate.tryFreeze(scope)!;
  await expect(owner.decide("approve")).rejects.toThrow("切换");
  expect(transport.decide).not.toHaveBeenCalled();
  permit.release();
  const pending = deferred<{ success: boolean; message: string }>();
  transport.decide.mockReturnValueOnce(pending.promise);
  const listener = vi.fn();
  owner.subscribe(listener);
  const decision = owner.decide("deny");
  const signal = transport.decide.mock.calls[0][2];
  owner.dispose();
  const calls = listener.mock.calls.length;
  expect(signal.aborted).toBe(true);
  expect(gate.tryFreeze(scope)).toBeNull();
  pending.resolve({ success: true, message: "late" });
  await decision;
  expect(listener).toHaveBeenCalledTimes(calls);
  expect(gate.getOperations(scope)).toEqual([]);
  await expect(owner.check()).rejects.toThrow();
});

it.each([0, -1, NaN, Infinity])(
  "refuses expired or invalid approval deadlines (%s) without blocking verification",
  async (offset) => {
    const cutoff = Date.now() + offset;
    const { gate, owner, transport } = setup(() => cutoff);
    const send = vi.fn().mockResolvedValue(Response.json({ resolved: true }));
    await expect(owner.executePlugin(send)).rejects.toThrow();
    await expect(owner.decide("approve")).rejects.toThrow();
    await expect(owner.decide("deny")).rejects.toThrow();
    expect(send).not.toHaveBeenCalled();
    expect(transport.decide).not.toHaveBeenCalled();
    expect(gate.getOperations(scope)).toEqual([]);
    expect(owner.getSnapshot()).toMatchObject({
      status: "pending",
      checking: false,
    });
    transport.isPending.mockResolvedValueOnce(false);
    expect(await owner.check()).toBe(false);
    expect(owner.getSnapshot().status).toBe("unavailable");
    owner.dispose();
  },
);

it("keeps decisions locked if a conflicting poll overtakes a manual check", async () => {
  const { owner, transport } = setup();
  const pending = deferred<boolean>();
  transport.isPending.mockReturnValueOnce(pending.promise);
  const check = owner.check();
  owner.reportConflict();
  pending.resolve(true);
  await expect(check).rejects.toThrow("归属");
  const send = vi.fn();
  await expect(owner.executePlugin(send)).rejects.toThrow();
  await expect(owner.decide("approve")).rejects.toThrow();
  expect(send).not.toHaveBeenCalled();
  expect(transport.decide).not.toHaveBeenCalled();
  expect(await owner.check()).toBe(true);
  await owner.decide("deny");
  expect(transport.decide).toHaveBeenCalledTimes(1);
});
