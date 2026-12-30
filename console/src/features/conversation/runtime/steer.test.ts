import { beforeEach, describe, expect, it, vi } from "vitest";
import { createConversationSteer } from "./steer";
import { ApiError } from "../../../api/request";
import { createActivityGate } from "../../conversation-host/activityGate";
import type { SteerStatus, SteerTransport } from "../transport/steer";
import type { SteerReceipt } from "../../../pages/Chat/steerTimeline";
const scope = { agentId: "A", chatId: "canonical" };
const input = [{ type: "text", text: "continue" }];
const idleStatus: SteerStatus = {
  scope: "backend-scope",
  turn_id: "turn",
  can_steer: true,
  needs_sync: true,
  receipts: [],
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
function setup(target = scope) {
  const transport = {
    status: vi.fn<SteerTransport["status"]>().mockResolvedValue(idleStatus),
    submit: vi
      .fn<SteerTransport["submit"]>()
      .mockImplementation(async (_scope, body) => ({
        ...body,
        user_message_id: "message",
        append_seq: 1,
        revision: 1,
        status: "accepted",
      })),
  };
  const gate = createActivityGate();
  return {
    transport,
    gate,
    owner: createConversationSteer(target, { transport, gate }),
  };
}
beforeEach(() => sessionStorage.clear());

describe("canonical steer ownership", () => {
  it.each(["started", "followup_queued"])(
    "hands %s to the queue without showing a failed steer",
    async (disposition) => {
      const { transport, owner } = setup();
      transport.submit.mockImplementationOnce(async (_scope, body) => ({
        ...body,
        disposition,
        status: "accepted",
        user_message_id: "",
        append_seq: 1,
        revision: 1,
      }));
      const result = await owner.submit(input, idleStatus, {
        intent: "auto",
        approvalLevel: "AUTO",
      });
      expect(result.outcome).toBe("accepted");
      expect(owner.getSnapshot().queuedId).toBe(
        transport.submit.mock.calls[0][1].client_message_id,
      );
      expect(owner.getSnapshot().receipts).toEqual([]);
      expect(owner.getSnapshot().pending).toBeUndefined();
      owner.dispose();
    },
  );
  it.each([
    { turn_id: "next" },
    { scope: "different" },
    { turn_id: null, can_steer: false },
    { can_steer: false },
  ])("never redirects a known turn on recheck %j", async (patch) => {
    const { owner, transport } = setup();
    await owner.refresh();
    const check = deferred<SteerStatus>();
    transport.status.mockReturnValueOnce(check.promise);
    const result = owner.submit(input);
    check.resolve({ ...idleStatus, ...patch });
    expect(await result).toEqual({ outcome: "rejected" });
    expect(transport.submit).not.toHaveBeenCalled();
    expect(owner.getSnapshot().pending).toBeUndefined();
    expect(sessionStorage.length).toBe(0);
    owner.dispose();
  });

  it("keeps the known target after a failed lookup and allows an explicit retry", async () => {
    const { owner, transport } = setup();
    await owner.refresh();
    transport.status.mockRejectedValueOnce(new Error("offline"));
    expect(await owner.submit(input)).toEqual({ outcome: "rejected" });
    expect(transport.submit).not.toHaveBeenCalled();
    expect(await owner.submit(input)).toEqual({ outcome: "accepted" });
    expect(transport.submit).toHaveBeenCalledOnce();
    expect(transport.submit.mock.calls[0][1].turn_id).toBe("turn");
    owner.dispose();
  });

  it.each([
    { can_steer: "false" },
    { scope: " " },
    { turn_id: "  " },
    { turn_id: 42 },
  ])("rejects invalid admission evidence %j", async (patch) => {
    const { owner, transport } = setup();
    transport.status.mockResolvedValueOnce({
      ...idleStatus,
      ...patch,
    } as SteerStatus);
    expect(await owner.submit(input)).toEqual({ outcome: "rejected" });
    expect(transport.submit).not.toHaveBeenCalled();
    expect(owner.getSnapshot().pending).toBeUndefined();
    expect(await owner.submit(input)).toEqual({ outcome: "accepted" });
  });

  it.each([
    { status: "unknown", revision: 2 },
    { status: "accepted", revision: 0 },
    { status: "failed", revision: -1 },
  ])(
    "retains an unresolved steer across a malformed refresh %j",
    async (patch) => {
      const { owner, transport } = setup();
      transport.submit.mockRejectedValueOnce(new Error("lost"));
      await owner.submit(input);
      const pending = owner.getSnapshot().pending!;
      transport.status.mockResolvedValueOnce({
        ...idleStatus,
        receipts: [{ ...pending.receipt, ...patch }],
      });
      await owner.refresh();
      expect(owner.getSnapshot().pending).toBe(pending);
      expect(owner.getSnapshot().receipts[0].status).toBe("unknown");
      expect(sessionStorage.length).toBe(1);
      expect(await owner.submit(input)).toEqual({ outcome: "rejected" });
      transport.status.mockResolvedValueOnce({
        ...idleStatus,
        receipts: [
          {
            ...pending.receipt,
            status: "applied",
            revision: 2,
            user_message_id: "persisted",
          },
        ],
      });
      await owner.refresh();
      expect(owner.getSnapshot().pending).toBeUndefined();
      expect(transport.submit).toHaveBeenCalledOnce();
    },
  );

  it.each(["status", "pending"])(
    "does not persist or dispatch a steer after leaving during %s notification",
    async (phase) => {
      const { owner, transport, gate } = setup();
      owner.subscribe(() => {
        if (
          phase === "status"
            ? owner.getSnapshot().status
            : owner.getSnapshot().pending
        )
          owner.dispose();
      });
      expect(await owner.submit(input)).toEqual({ outcome: "rejected" });
      expect(transport.submit).not.toHaveBeenCalled();
      expect(sessionStorage.length).toBe(0);
      expect(gate.getOperations(scope)).toEqual([]);
    },
  );

  it("does not clear a newer visit's marker when a matching refresh publishes", async () => {
    const { owner, transport } = setup();
    transport.submit.mockRejectedValueOnce(new Error("lost"));
    await owner.submit(input);
    const pending = owner.getSnapshot().pending!;
    const key = sessionStorage.key(0)!;
    owner.subscribe(() => {
      if (owner.getSnapshot().receipts[0]?.status === "applied") {
        owner.dispose();
        sessionStorage.setItem(key, "newer");
      }
    });
    transport.status.mockResolvedValueOnce({
      ...idleStatus,
      receipts: [
        {
          ...pending.receipt,
          status: "applied",
          revision: 2,
          user_message_id: "persisted",
        },
      ],
    });
    await owner.refresh();
    expect(sessionStorage.getItem(key)).toBe("newer");
  });
  it("isolates late admission across chats sharing one runtime session", async () => {
    const first = { ...scope, runtimeSessionId: "shared" };
    const second = { ...first, chatId: "other" };
    const { transport, gate, owner: previous } = setup(first);
    await previous.refresh();
    const delayed = deferred<SteerStatus>();
    transport.status.mockReturnValueOnce(delayed.promise);
    const pending = previous.submit(input);
    previous.dispose();
    const current = createConversationSteer(second, { transport, gate });
    await current.refresh();
    delayed.resolve(idleStatus);
    expect(await pending).toEqual({ outcome: "rejected" });
    expect(transport.submit).not.toHaveBeenCalled();
    expect(current.getSnapshot().receipts).toHaveLength(0);
    expect(await current.submit(input)).toEqual({ outcome: "accepted" });
    expect(transport.submit).toHaveBeenCalledOnce();
    expect(transport.submit.mock.calls[0][0]).toEqual(second);
    current.dispose();
  });

  it("freezes content and target before admission and retains the gate through acknowledgment", async () => {
    const status = deferred<SteerStatus>();
    const { transport, gate, owner } = setup();
    transport.status.mockReturnValueOnce(status.promise);
    const mutable = structuredClone(input);
    const pending = owner.submit(mutable);
    mutable[0].text = "edited";
    expect(gate.tryFreeze(scope)).toBeNull();
    expect((await owner.submit(input)).outcome).toBe("rejected");
    status.resolve(idleStatus);
    expect(await pending).toEqual({ outcome: "accepted" });
    expect(transport.submit).toHaveBeenCalledWith(
      scope,
      expect.objectContaining({
        turn_id: "turn",
        content: input,
        client_message_id: expect.any(String),
      }),
      expect.any(AbortSignal),
    );
    expect(owner.getSnapshot().pending).toBeUndefined();
    expect(owner.getSnapshot().receipts[0].status).toBe("accepted");
    expect(gate.getOperations(scope)).toEqual([]);
    expect(sessionStorage.length).toBe(0);
    owner.dispose();
  });

  it.each([408, 500])(
    "preserves an ambiguous %s request across reload and only queries its original identity",
    async (code) => {
      const { transport, owner } = setup();
      transport.submit.mockRejectedValue(new ApiError(code, "timeout"));
      expect(await owner.submit(input)).toEqual({ outcome: "unknown" });
      const pending = owner.getSnapshot().pending!;
      owner.dispose();
      const restored = createConversationSteer(scope, { transport });
      expect(restored.getSnapshot().pending?.receipt.client_message_id).toBe(
        pending.receipt.client_message_id,
      );
      expect(await restored.submit(input)).toEqual({ outcome: "rejected" });
      transport.status.mockResolvedValue({
        ...idleStatus,
        turn_id: "new-turn",
        receipts: [],
      });
      await restored.refresh();
      expect(transport.status).toHaveBeenLastCalledWith(
        scope,
        expect.any(AbortSignal),
        "turn",
      );
      expect(restored.getSnapshot().pending).toBeDefined();
      transport.status.mockResolvedValue({
        ...idleStatus,
        receipts: [
          {
            ...pending.receipt,
            status: "applied",
            revision: 2,
            user_message_id: "persisted",
          },
        ],
      });
      await restored.refresh();
      expect(restored.getSnapshot().pending).toBeUndefined();
      expect(restored.getSnapshot().receipts[0].status).toBe("applied");
      expect(transport.submit).toHaveBeenCalledOnce();
      restored.dispose();
    },
  );

  it("keeps rejected input retryable and refuses unavailable or frozen admission", async () => {
    const { transport, gate, owner } = setup();
    const permit = gate.tryFreeze(scope)!;
    expect(await owner.submit(input)).toEqual({ outcome: "rejected" });
    expect(transport.status).not.toHaveBeenCalled();
    permit.release();
    transport.status.mockResolvedValueOnce({
      ...idleStatus,
      can_steer: false,
      reason: "blocking_interaction",
    });
    expect(await owner.submit(input)).toEqual({ outcome: "rejected" });
    expect(transport.submit).not.toHaveBeenCalled();
    transport.submit.mockRejectedValueOnce(new ApiError(409, "no_active_turn"));
    expect(await owner.submit(input)).toEqual({ outcome: "rejected" });
    expect(owner.getSnapshot().pending).toBeUndefined();
    expect(owner.getSnapshot().receipts[0].status).toBe("failed");
    expect(sessionStorage.length).toBe(0);
    owner.dispose();
  });

  it("ignores a stale status and never downgrades a newer receipt revision", async () => {
    const old = deferred<SteerStatus>();
    const { transport, owner } = setup();
    const receipt: SteerReceipt = {
      turn_id: "turn",
      client_message_id: "client",
      user_message_id: "user",
      content: input,
      append_seq: 1,
      revision: 2,
      status: "applied",
    };
    transport.status
      .mockReturnValueOnce(old.promise)
      .mockResolvedValueOnce({ ...idleStatus, receipts: [receipt] })
      .mockResolvedValueOnce({
        ...idleStatus,
        receipts: [{ ...receipt, revision: 1, status: "accepted" }],
      });
    const previous = owner.refresh();
    await owner.refresh();
    old.resolve({ ...idleStatus, receipts: [] });
    await previous;
    await owner.refresh();
    expect(owner.getSnapshot().receipts).toEqual([
      expect.objectContaining({ revision: 2, status: "applied" }),
    ]);
    owner.dispose();
  });

  it("does not write storage again when a departed POST fails late", async () => {
    const result = deferred<SteerReceipt>();
    const { transport, owner } = setup();
    transport.submit.mockReturnValueOnce(result.promise);
    const sending = owner.submit(input);
    await vi.waitFor(() => expect(transport.submit).toHaveBeenCalledOnce());
    const key = sessionStorage.key(0)!;
    owner.dispose();
    sessionStorage.setItem(key, "new owner's marker");
    result.reject(new Error("late timeout"));
    await sending;
    expect(sessionStorage.getItem(key)).toBe("new owner's marker");
  });
});

it("keeps in-memory unknown protection when session storage is unavailable", async () => {
  const transport = {
    status: vi.fn().mockResolvedValue(idleStatus),
    submit: vi.fn().mockRejectedValue(new Error("timeout")),
  };
  const owner = createConversationSteer(scope, {
    transport,
    storage: {
      getItem: () => null,
      setItem: () => {
        throw new Error("storage disabled");
      },
      removeItem: () => {},
    },
  });
  try {
    expect(await owner.submit(input)).toEqual({ outcome: "unknown" });
    expect(owner.getSnapshot().storageError).toBeInstanceOf(Error);
    expect(owner.getSnapshot().pending).toBeDefined();
    expect(await owner.submit(input)).toEqual({ outcome: "rejected" });
    expect(transport.submit).toHaveBeenCalledOnce();
  } finally {
    owner.dispose();
  }
});

it("preserves pending verification across history eviction and merges its result once", async () => {
  const { owner, transport } = setup();
  transport.submit.mockRejectedValueOnce(new Error("offline"));
  await owner.submit(input);
  const pending = owner.getSnapshot().pending!;
  const applied = {
    ...pending.receipt,
    user_message_id: "applied",
    status: "applied",
    revision: 2,
  };
  owner.hydrate([applied]);
  owner.hydrate([]);
  expect(owner.getSnapshot().pending).toBe(pending);
  expect(owner.getSnapshot().receipts).toHaveLength(1);
  transport.status.mockResolvedValue({ ...idleStatus, receipts: [applied] });
  await owner.refresh();
  expect(owner.getSnapshot().pending).toBeUndefined();
  expect(owner.getSnapshot().receipts).toHaveLength(1);
  expect(transport.submit).toHaveBeenCalledOnce();
  owner.dispose();
});

it.each(["accepted", "applied"])(
  "checks newly accepted input before a historical %s receipt",
  async (status) => {
    const { owner, transport } = setup();
    const older: SteerReceipt = {
      turn_id: "past",
      client_message_id: "past-client",
      user_message_id: "past-user",
      revision: status === "accepted" ? 1 : 2,
      status,
      content: input,
      append_seq: 1,
    };
    owner.hydrate([older]);
    await owner.submit(input);
    const current = owner
      .getSnapshot()
      .receipts.find((r) => r.turn_id === "turn")!;
    const applied = {
      ...current,
      status: "applied",
      revision: 2,
      message: { id: current.user_message_id, role: "user", content: input },
    };
    transport.status.mockImplementation(async (_, __, turn) => ({
      ...idleStatus,
      receipts: turn === "turn" ? [applied] : [older],
    }));
    await owner.refresh();
    expect(transport.status).toHaveBeenLastCalledWith(
      scope,
      expect.any(AbortSignal),
      "turn",
    );
    expect(owner.getSnapshot().receipts).toContainEqual(applied);
    await owner.refresh();
    expect(transport.status).toHaveBeenLastCalledWith(
      scope,
      expect.any(AbortSignal),
      "past",
    );
    expect(transport.submit).toHaveBeenCalledOnce();
    owner.dispose();
  },
);

it.each(["history first", "live first"])(
  "reconciles both tracked inputs of a paginated turn (%s)",
  async (order) => {
    const { owner, transport } = setup();
    const first: SteerReceipt = {
      turn_id: "turn",
      client_message_id: "first",
      user_message_id: "first-user",
      append_seq: 1,
      revision: 1,
      status: "accepted",
      content: input,
    };
    if (order === "history first") owner.hydrate([first]);
    await owner.submit(input);
    if (order === "live first") owner.hydrate([first]);
    expect(owner.getSnapshot().receipts).toHaveLength(2);
    const applied = owner.getSnapshot().receipts.map((receipt) => ({
      ...receipt,
      revision: 2,
      status: "applied",
      message: { id: receipt.user_message_id, role: "user", content: input },
    }));
    transport.status.mockResolvedValue({
      ...idleStatus,
      receipts: [
        ...applied,
        {
          ...first,
          client_message_id: "off-page",
          user_message_id: "other",
          status: "failed",
          revision: 2,
        },
      ],
    });
    await owner.refresh();
    expect(owner.getSnapshot().receipts).toEqual(applied);
    owner.dispose();
  },
);

it("continues tracking a local accepted input when a temporary page containing its receipt leaves", async () => {
  const { owner, transport } = setup();
  await owner.submit(input);
  const [accepted] = owner.getSnapshot().receipts;
  owner.hydrate([accepted]);
  owner.hydrate([]);
  expect(owner.getSnapshot().receipts).toEqual([accepted]);
  const terminal = { ...accepted, status: "failed", revision: 2 };
  transport.status.mockResolvedValue({ ...idleStatus, receipts: [terminal] });
  await owner.refresh();
  expect(owner.getSnapshot().receipts).toEqual([terminal]);
  owner.hydrate([terminal]);
  owner.hydrate([]);
  expect(owner.getSnapshot().receipts).toEqual([]);
  owner.dispose();
});

it("allows explicit recovery only after an idle probe, without retrying", async () => {
  const { owner, transport } = setup();
  transport.submit.mockRejectedValueOnce(new Error("offline"));
  await owner.submit(input);
  const id = owner.getSnapshot().pending!.receipt.client_message_id;
  owner.dispose();
  const retry = setup();
  const restore = vi.fn(() => true);
  expect(retry.owner.releasePending(id, restore)).toBe(false);
  retry.transport.status.mockResolvedValueOnce({
    ...idleStatus,
    turn_id: null,
    can_steer: false,
  });
  await retry.owner.refresh();
  expect(retry.owner.releasePending("other", restore)).toBe(false);
  expect(retry.owner.releasePending(id, restore)).toBe(true);
  expect(restore).toHaveBeenCalledWith("continue");
  expect(retry.owner.getSnapshot().pending).toBeUndefined();
  expect(retry.transport.submit).not.toHaveBeenCalled();
  expect(sessionStorage.length).toBe(0);
});
it("prevents a late steer failure from restoring logged-out input", async () => {
  const { clearInputDrafts } = await import("../domain/inputDraft");
  const { owner, transport } = setup();
  const pending = deferred<SteerReceipt>();
  transport.submit.mockReturnValueOnce(pending.promise);
  const sending = owner.submit(input);
  await vi.waitFor(() => expect(transport.submit).toHaveBeenCalledOnce());
  expect(sessionStorage.length).toBe(1);
  clearInputDrafts();
  pending.reject(new Error("offline"));
  await sending;
  expect(sessionStorage.length).toBe(0);
  expect(setup().owner.getSnapshot().pending).toBeUndefined();
});

it.each(["account", "target"])(
  "isolates the same chat after a host %s change",
  async (field) => {
    const context = await import("../../platform-web/context");
    const host = { account: { id: "a" }, target: { id: "one", kind: "node" } };
    const original = context.consoleHost;
    const apply = (value: unknown) =>
      context.setConsoleHost(
        value as Parameters<typeof context.setConsoleHost>[0],
        context.hostRequest,
      );
    try {
      apply(host);
      const { owner, transport } = setup();
      transport.submit.mockRejectedValueOnce(new Error("lost"));
      await owner.submit(input);
      expect(owner.getSnapshot().pending).toBeDefined();
      apply({
        ...host,
        [field]: { ...host[field as keyof typeof host], id: "different" },
      });
      expect(setup().owner.getSnapshot().pending).toBeUndefined();
      owner.dispose();
    } finally {
      apply(original);
    }
  },
);
