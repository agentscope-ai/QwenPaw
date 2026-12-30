import { describe, expect, it, vi } from "vitest";
import { chatExtensions } from "../../../plugins/registry/chatExtensions";
import { captureSubmissionPreparation } from "./submissionSettings";
import { createActivityGate } from "../../conversation-host/activityGate";
import { createExecutionRuntime, type StreamConsumer } from "./execution";
import {
  executionTransport,
  type ExecutionTransport,
} from "../transport/execution";

const session = {
  agentId: "A",
  chatId: "chat",
  runtimeSessionId: "runtime",
  userId: "user",
  channel: "console",
};
const payload = () => ({
  input: [{ role: "user", content: [{ type: "text", text: "hello" }] }],
});
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}
function setup(consume: StreamConsumer = async () => "terminal") {
  const transport = {
    send: vi.fn<ExecutionTransport["send"]>().mockResolvedValue(new Response()),
    resume: vi
      .fn<ExecutionTransport["resume"]>()
      .mockResolvedValue(new Response()),
    stop: vi
      .fn<ExecutionTransport["stop"]>()
      .mockResolvedValue({ stopped: true }),
    status: vi
      .fn<ExecutionTransport["status"]>()
      .mockResolvedValue({ status: "idle" }),
  };
  const gate = createActivityGate();
  const runtime = createExecutionRuntime(session, transport, consume, gate);
  return { runtime, gate, transport };
}

it("automatically resumes a transient failure only while the same run is active", async () => {
  vi.useFakeTimers();
  const { runtime, transport } = setup();
  try {
    transport.status.mockResolvedValue({ status: "running", run_id: "run" });
    transport.resume.mockResolvedValueOnce(new Response(null, { status: 503 }));
    await runtime.refreshStatus();
    await runtime.resume();
    await vi.advanceTimersByTimeAsync(11200);
    expect(transport.resume).toHaveBeenCalledTimes(2);
    expect(transport.resume.mock.lastCall?.[2]).toBe("run");
    expect(runtime.getSnapshot().tracking).toBe("settled");
    expect(transport.send).not.toHaveBeenCalled();
  } finally {
    runtime.dispose();
    vi.useRealTimers();
  }
});

it.each(["stop", "dispose", "different run", "idle", "manual"])(
  "does not race a pending reconnect probe with %s",
  async (action) => {
    vi.useFakeTimers();
    const { runtime, transport } = setup();
    const pending = deferred<{ status: "running" | "idle"; run_id: string }>();
    try {
      transport.status
        .mockResolvedValueOnce({ status: "running", run_id: "first" })
        .mockReturnValueOnce(pending.promise);
      transport.resume.mockResolvedValueOnce(
        new Response(null, { status: 503 }),
      );
      await runtime.refreshStatus();
      await runtime.resume();
      await vi.advanceTimersByTimeAsync(1000);
      expect(transport.status).toHaveBeenCalledTimes(2);
      if (action === "dispose") runtime.dispose();
      if (action === "stop") await runtime.stop();
      if (action === "manual") await runtime.resume();
      pending.resolve({
        status: action === "idle" ? "idle" : "running",
        run_id: action === "different run" ? "second" : "first",
      });
      await vi.advanceTimersByTimeAsync(30000);
      expect(transport.resume).toHaveBeenCalledTimes(
        action === "manual" ? 2 : 1,
      );
      expect(transport.send).not.toHaveBeenCalled();
    } finally {
      runtime.dispose();
      vi.useRealTimers();
    }
  },
);

it.each([
  [403, 1],
  [503, 5],
])("bounds retries after HTTP %i", async (status, count) => {
  vi.useFakeTimers();
  const { runtime, transport } = setup();
  try {
    transport.status.mockResolvedValue({ status: "running" });
    transport.resume.mockImplementation(
      async () => new Response(null, { status }),
    );
    await runtime.resume();
    await vi.advanceTimersByTimeAsync(60000);
    expect(transport.resume).toHaveBeenCalledTimes(count);
    expect(runtime.getSnapshot().tracking).toBe("unresolved");
  } finally {
    runtime.dispose();
    vi.useRealTimers();
  }
});

it("keeps status errors until a valid observation and rejects invalid admission", async () => {
  const { runtime, transport } = setup();
  transport.status
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({} as never)
    .mockResolvedValueOnce({ status: "paused" } as never);
  await runtime.refreshStatus();
  await runtime.refreshStatus();
  expect(runtime.getSnapshot()).toMatchObject({
    observation: "unknown",
    error: { reason: "status" },
  });
  expect(await runtime.submit(payload())).toBe(false);
  expect(runtime.getSnapshot()).toMatchObject({
    observation: "unknown",
    error: { reason: "status" },
    submission: { outcome: "rejected" },
  });
  expect(transport.send).not.toHaveBeenCalled();
  await runtime.refreshStatus();
  expect(runtime.getSnapshot().observation).toBe("idle");
  expect(runtime.getSnapshot().error).toBeUndefined();
  expect(transport.send).not.toHaveBeenCalled();
  runtime.dispose();
});

it.each(["cycle", "bigint"])(
  "rejects an unencodable %s transform before fetch and allows one explicit retry",
  async (kind) => {
    const { runtime, gate, transport } = setup();
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response());
    transport.send.mockImplementation(executionTransport.send);
    const extra: Record<string, unknown> = {};
    extra.value = kind === "cycle" ? extra : BigInt(1);
    try {
      expect(
        await runtime.submit(payload(), async ({ payload }) => ({
          ...payload,
          request_context: extra,
        })),
      ).toBe(false);
      expect(fetch).not.toHaveBeenCalled();
      expect(runtime.getSnapshot()).toMatchObject({
        submission: { outcome: "rejected" },
        tracking: "none",
        error: { reason: "payload" },
      });
      expect(gate.getOperations(session)).toEqual([]);
      expect(await runtime.submit(payload())).toBe(true);
      expect(fetch).toHaveBeenCalledOnce();
    } finally {
      runtime.dispose();
      fetch.mockRestore();
    }
  },
);

it.each(["send", "resume", "stop"] as const)(
  "rejects a second %s from the admission notification",
  async (command) => {
    const { runtime, gate, transport } = setup();
    if (command === "stop") {
      transport.status.mockResolvedValueOnce({
        status: "running",
        run_id: "active",
      });
      await runtime.refreshStatus();
    }
    const run = () =>
      command === "send" ? runtime.submit(payload()) : runtime[command]();
    let nested!: Promise<boolean>;
    const unsubscribe = gate.subscribe(() => {
      unsubscribe();
      nested = run();
    });
    const first = run();
    expect(await Promise.all([first, nested])).toEqual([true, false]);
    expect(transport[command]).toHaveBeenCalledOnce();
    expect(gate.getOperations(session)).toEqual([]);
    runtime.dispose();
  },
);

it.each(["preparing", "idle"] as const)(
  "honors a stop from the %s notification before dispatch",
  async (phase) => {
    const { runtime, gate, transport } = setup();
    const prepare = vi.fn(async () => payload());
    let stopping!: Promise<boolean>;
    const unsubscribe = runtime.subscribe(() => {
      const snapshot = runtime.getSnapshot();
      if (snapshot.submission?.outcome !== "preparing") return;
      if (phase === "idle" && snapshot.observation !== "idle") return;
      unsubscribe();
      stopping = runtime.stop();
    });
    expect(await runtime.submit(payload(), prepare)).toBe(false);
    expect(await stopping).toBe(true);
    if (phase === "preparing") expect(prepare).not.toHaveBeenCalled();
    expect(transport.send).not.toHaveBeenCalled();
    expect(transport.stop).not.toHaveBeenCalled();
    expect(runtime.getSnapshot().submission?.outcome).toBe("rejected");
    expect(gate.getOperations(session)).toEqual([]);
    expect(await runtime.submit(payload())).toBe(true);
    runtime.dispose();
  },
);

it("does not start a recovery if the visit closes during admission", async () => {
  const { runtime, gate, transport } = setup();
  const unsubscribe = gate.subscribe(() => {
    unsubscribe();
    runtime.dispose();
  });
  expect(await runtime.resume()).toBe(false);
  expect(transport.resume).not.toHaveBeenCalled();
  expect(gate.getOperations(session)).toEqual([]);
});

describe("conversation execution ownership", () => {
  it("keeps an interrupted initial resume retryable without replaying input", async () => {
    const { runtime, transport, gate } = setup();
    transport.resume
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(new Response(null, { status: 503 }));
    for (const expected of [
      { message: "offline" },
      { message: "Chat request failed (503)", reason: "request", status: 503 },
    ]) {
      expect(await runtime.resume()).toBe(false);
      expect(runtime.getSnapshot()).toMatchObject({
        tracking: "unresolved",
        connection: "disconnected",
      });
      expect(runtime.getSnapshot().error).toMatchObject(expected);
      expect(await runtime.submit(payload())).toBe(false);
      expect(gate.getOperations(session)).toEqual([]);
    }
    expect(await runtime.resume()).toBe(true);
    expect(runtime.getSnapshot().tracking).toBe("settled");
    expect(runtime.getSnapshot().error).toBeUndefined();
    expect(transport.send).not.toHaveBeenCalled();
    runtime.dispose();
  });

  it("cancels a pending retry on disposal without stopping the backend", async () => {
    const { runtime, transport } = setup();
    const retry = deferred<Response>();
    transport.resume
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(retry.promise);
    await runtime.resume();
    const pending = runtime.resume();
    expect(await runtime.resume()).toBe(false);
    runtime.dispose();
    expect(transport.resume.mock.calls[1][1].aborted).toBe(true);
    retry.resolve(new Response());
    expect(await pending).toBe(false);
    expect(transport.stop).not.toHaveBeenCalled();
    expect(transport.resume).toHaveBeenCalledTimes(2);
  });

  it.each(["rejection", "offline", "late stream"])(
    "preserves a terminal history receipt over a pending send with %s",
    async (result) => {
      const consume = vi.fn<StreamConsumer>().mockResolvedValue("disconnected");
      const { runtime, transport, gate } = setup(consume);
      const response = deferred<Response>();
      transport.send.mockReturnValueOnce(response.promise);
      const sending = runtime.submit(payload());
      await vi.waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
      const stopping = runtime.stop();
      const id = runtime.getSnapshot().submission!.requestId;
      runtime.confirmPersistedSubmission(id, true);
      if (result === "offline") response.reject(new Error("offline"));
      else
        response.resolve(
          new Response(null, { status: result === "rejection" ? 400 : 200 }),
        );
      await Promise.all([sending, stopping]);
      expect(runtime.getSnapshot()).toMatchObject({
        submission: { outcome: "accepted" },
        tracking: "settled",
        connection: "disconnected",
      });
      expect(runtime.getSnapshot().error).toBeUndefined();
      expect(transport.stop).not.toHaveBeenCalled();
      expect(consume).not.toHaveBeenCalled();
      expect(gate.getOperations(session)).toEqual([]);
      runtime.dispose();
    },
  );

  it("keeps a persisted nonterminal receipt accepted after an HTTP failure", async () => {
    const { runtime, transport } = setup();
    const response = deferred<Response>();
    transport.send.mockReturnValueOnce(response.promise);
    const sending = runtime.submit(payload());
    await vi.waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
    runtime.confirmPersistedSubmission(
      runtime.getSnapshot().submission!.requestId,
      false,
    );
    response.resolve(new Response(null, { status: 503 }));
    await sending;
    expect(runtime.getSnapshot()).toMatchObject({
      submission: { outcome: "accepted" },
      tracking: "unresolved",
      error: { status: 503 },
    });
    expect(await runtime.submit(payload())).toBe(false);
    expect(transport.send).toHaveBeenCalledOnce();
    runtime.dispose();
  });

  it("does not settle a different resumed run from the previous send's receipt", async () => {
    const stream = deferred<"disconnected">();
    const consume = vi
      .fn<StreamConsumer>()
      .mockResolvedValueOnce("terminal")
      .mockReturnValueOnce(stream.promise);
    const { runtime, transport } = setup(consume);
    await runtime.submit(payload());
    const previous = runtime.getSnapshot().submission!.requestId;
    const resumed = runtime.resume();
    await vi.waitFor(() => expect(consume).toHaveBeenCalledTimes(2));
    runtime.confirmPersistedSubmission(previous, true);
    expect(runtime.getSnapshot().tracking).toBe("active");
    stream.resolve("disconnected");
    await resumed;
    runtime.confirmPersistedSubmission(previous, true);
    expect(runtime.getSnapshot().tracking).toBe("unresolved");
    expect(await runtime.submit(payload())).toBe(false);
    expect(transport.send).toHaveBeenCalledOnce();
    runtime.dispose();
  });

  it.each(["failure", "empty stream"])(
    "preserves verified history over a late reconnect %s",
    async (result) => {
      const { runtime, transport, gate } = setup(async () => "disconnected");
      transport.send.mockRejectedValueOnce(new Error("offline"));
      await runtime.submit(payload());
      const id = runtime.getSnapshot().submission!.requestId;
      const retry = deferred<Response>();
      transport.resume.mockReturnValueOnce(retry.promise);
      const pending = runtime.resume();
      const stopping = runtime.stop();
      expect(transport.stop).not.toHaveBeenCalled();
      runtime.confirmPersistedSubmission(id, true);
      if (result === "failure") retry.reject(new Error("late failure"));
      else retry.resolve(new Response());
      await pending;
      expect(transport.stop).not.toHaveBeenCalled();
      expect(await stopping).toBe(false);
      expect(gate.getOperations(session)).toEqual([]);
      expect(runtime.getSnapshot()).toMatchObject({
        tracking: "settled",
        connection: "disconnected",
        submission: { requestId: id, outcome: "accepted" },
      });
      expect(runtime.getSnapshot().error).toBeUndefined();
      expect(transport.send).toHaveBeenCalledTimes(1);
      runtime.dispose();
    },
  );

  it("keeps a queued stop for an unrelated resumed run after an older receipt settles", async () => {
    const stream = deferred<"terminal">();
    const consume = vi
      .fn<StreamConsumer>()
      .mockResolvedValueOnce("terminal")
      .mockReturnValueOnce(stream.promise);
    const { runtime, transport, gate } = setup(consume);
    await runtime.submit(payload());
    const oldId = runtime.getSnapshot().submission!.requestId;
    const response = deferred<Response>();
    transport.resume.mockReturnValueOnce(response.promise);
    const pending = runtime.resume();
    const stopping = runtime.stop();
    runtime.confirmPersistedSubmission(oldId, true);
    expect(transport.stop).not.toHaveBeenCalled();
    response.resolve(
      new Response(null, { headers: { "X-QwenPaw-Run-Id": "resumed" } }),
    );
    expect(await stopping).toBe(true);
    expect(transport.stop).toHaveBeenCalledExactlyOnceWith(session, "resumed");
    stream.resolve("terminal");
    await pending;
    expect(gate.getOperations(session)).toEqual([]);
    runtime.dispose();
  });

  it("keeps preparation cancelable without dispatching or retaining a local operation", async () => {
    const { runtime, transport, gate } = setup();
    const prepared = deferred<Record<string, unknown>>();
    const preparation = vi.fn().mockReturnValue(prepared.promise);
    const submitting = runtime.submit(payload(), preparation);
    expect(runtime.getSnapshot().submission?.outcome).toBe("preparing");
    expect(transport.send).not.toHaveBeenCalled();
    await runtime.stop();
    await submitting;
    expect(transport.stop).not.toHaveBeenCalled();
    expect(runtime.getSnapshot().error).toBeUndefined();
    expect(runtime.getSnapshot().submission?.outcome).toBe("rejected");
    expect(gate.getOperations(session)).toEqual([]);
    prepared.resolve(payload());
    await prepared.promise;
    expect(transport.send).not.toHaveBeenCalled();
    runtime.dispose();
  });

  it("detaches transformed input and context before a retained plugin reference can change them", async () => {
    const { runtime, transport } = setup();
    const original = payload();
    const content = [{ type: "text", text: "transformed" }];
    const extra = { label: "captured" };
    const registration = chatExtensions.addRequestPayloadTransform("retained", {
      id: "temporary",
      transform: ({ payload }) => {
        queueMicrotask(() => {
          content[0].text = "late mutation";
          extra.label = "late mutation";
        });
        return {
          ...payload,
          input: [{ role: "user", content }],
          request_context: { extra },
        };
      },
    });
    try {
      const { prepare } = captureSubmissionPreparation({
        agentId: session.agentId,
        chatId: session.chatId,
        settingsId: session.chatId,
        native: false,
      });
      expect(await runtime.submit(original, prepare)).toBe(true);
      expect(content[0].text).toBe("late mutation");
      expect(extra.label).toBe("late mutation");
      expect(original).toEqual(payload());
      const submission = runtime.getSnapshot().submission!;
      const expected = {
        content: [{ type: "text", text: "transformed" }],
        metadata: { qwenpaw_client_message_id: submission.requestId },
      };
      expect(transport.send).toHaveBeenCalledOnce();
      expect(transport.send.mock.calls[0][1]).toMatchObject({
        input: [expected],
        request_context: { extra: { label: "captured" } },
      });
      expect(submission.message).toMatchObject(expected);
    } finally {
      registration.dispose();
      runtime.dispose();
    }
  });

  it("isolates published input from an in-place transform that fails", async () => {
    const { runtime, transport } = setup();
    const original = payload();
    let published: unknown;
    try {
      const ok = await runtime.submit(original, async ({ payload: body }) => {
        published = runtime.getSnapshot().submission?.message;
        const input = body.input as Array<{
          content: { text: string }[];
          metadata: Record<string, unknown>;
        }>;
        input[0].content[0].text = "plugin edit";
        input[0].metadata.qwenpaw_client_message_id = "wrong";
        throw new Error("transform failed");
      });
      expect(ok).toBe(false);
      expect(transport.send).not.toHaveBeenCalled();
      expect(published).toMatchObject({
        content: [{ text: "hello" }],
        metadata: {
          qwenpaw_client_message_id:
            runtime.getSnapshot().submission!.requestId,
        },
      });
      expect(runtime.getSnapshot().submission?.outcome).toBe("rejected");
      expect(await runtime.submit(original)).toBe(true);
      expect(transport.send).toHaveBeenCalledOnce();
      expect(transport.send.mock.calls[0][1].input).toMatchObject([
        { content: [{ text: "hello" }] },
      ]);
    } finally {
      runtime.dispose();
    }
  });

  it("restores the receipt after preparation replaces user messages and rejects malformed results", async () => {
    const { runtime, transport } = setup();
    let receipt = "";
    await runtime.submit(payload(), async ({ requestId }) => {
      receipt = requestId;
      return {
        input: [
          { role: "user", content: [{ type: "text", text: "transformed" }] },
          {
            role: "system",
            content: [{ type: "text", text: "plugin context" }],
          },
        ],
      };
    });
    const sent = vi.mocked(transport.send).mock.calls[0][1];
    expect(JSON.stringify(sent)).toContain(receipt);
    expect(runtime.getSnapshot().submission?.message.content).toEqual([
      { type: "text", text: "transformed" },
    ]);
    transport.send.mockClear();
    await runtime.submit(payload(), async () => ({ input: [] }));
    expect(transport.send).not.toHaveBeenCalled();
    expect(runtime.getSnapshot().submission?.outcome).toBe("rejected");
    runtime.dispose();
  });

  it("freezes input and blocks concurrent sends while preserving receipt metadata", async () => {
    const response = deferred<Response>();
    const { runtime, transport, gate } = setup();
    transport.send.mockReturnValue(response.promise);
    const input = payload();
    const sending = runtime.submit(input);
    await Promise.resolve();
    input.input[0].content[0].text = "later";
    expect(await runtime.submit(payload())).toBe(false);
    expect(gate.tryFreeze(session)).toBeNull();
    const sent = transport.send.mock.calls[0][1] as {
      input: Array<{ content: unknown; metadata: unknown }>;
    };
    expect(sent.input[0].content).toEqual([{ type: "text", text: "hello" }]);
    expect(sent.input[0].metadata).toEqual({
      qwenpaw_client_message_id: runtime.getSnapshot().submission?.requestId,
    });
    response.resolve(new Response());
    await sending;
    expect(runtime.getSnapshot()).toMatchObject({
      submission: { outcome: "accepted" },
      tracking: "settled",
      connection: "disconnected",
    });
    expect(gate.getOperations(session)).toEqual([]);
  });

  it("does not downgrade accepted requests when their stream disconnects", async () => {
    const { runtime, transport } = setup(async () => {
      throw new Error("stream lost");
    });
    await runtime.submit(payload());
    await runtime.refreshStatus();
    expect(runtime.getSnapshot()).toMatchObject({
      submission: { outcome: "accepted" },
      tracking: "unresolved",
      observation: "idle",
    });
    expect(await runtime.submit(payload())).toBe(false);
    expect(transport.send).toHaveBeenCalledTimes(1);
  });

  it("keeps a network-unknown submission unresolved after observing idle", async () => {
    const { runtime, transport } = setup();
    transport.send.mockRejectedValue(new TypeError("connection lost"));
    await runtime.submit(payload());
    await runtime.refreshStatus();
    expect(runtime.getSnapshot().submission?.outcome).toBe("unknown");
    expect(await runtime.submit(payload())).toBe(false);
    expect(transport.send).toHaveBeenCalledTimes(1);
  });

  it.each([
    [400, "rejected"],
    [408, "unknown"],
    [500, "unknown"],
  ] as const)(
    "classifies HTTP %s without assuming execution success",
    async (status, outcome) => {
      const { runtime, transport } = setup();
      transport.send.mockResolvedValue(new Response(null, { status }));
      await runtime.submit(payload());
      expect(runtime.getSnapshot().submission?.outcome).toBe(outcome);
    },
  );

  it("disposal aborts only the connection and never sends a stop command", async () => {
    const response = deferred<Response>();
    const consume = vi.fn<StreamConsumer>().mockResolvedValue("terminal");
    const { runtime, transport, gate } = setup(consume);
    transport.send.mockReturnValue(response.promise);
    const pending = runtime.submit(payload());
    await Promise.resolve();
    runtime.dispose();
    expect(transport.send.mock.calls[0][2].aborted).toBe(true);
    response.resolve(new Response());
    await pending;
    expect(transport.stop).not.toHaveBeenCalled();
    expect(consume).not.toHaveBeenCalled();
    expect(gate.getOperations(session)).toEqual([]);
  });

  it("allows retry on negative and rejected stop responses without changing the live turn", async () => {
    const stream = deferred<"terminal">();
    const { runtime, transport } = setup(() => stream.promise);
    const submit = runtime.submit(payload());
    await vi.waitFor(() =>
      expect(runtime.getSnapshot().tracking).toBe("active"),
    );
    const failure = new Error("offline");
    transport.stop
      .mockResolvedValueOnce({ stopped: "false" } as never)
      .mockResolvedValueOnce({ stopped: false })
      .mockRejectedValueOnce(failure);
    expect(await runtime.stop()).toBe(false);
    expect(runtime.getSnapshot().stopFailure).toEqual({});
    expect(runtime.getSnapshot().tracking).toBe("active");
    expect(await runtime.stop()).toBe(false);
    expect(runtime.getSnapshot().stopFailure).toEqual({});
    expect(await runtime.stop()).toBe(false);
    expect(runtime.getSnapshot().stopFailure?.error).toBe(failure);
    expect(await runtime.stop()).toBe(true);
    expect(runtime.getSnapshot().stopFailure).toBeUndefined();
    expect(runtime.getSnapshot().tracking).toBe("active");
    expect(transport.send).toHaveBeenCalledOnce();
    stream.resolve("terminal");
    await submit;
    runtime.dispose();
  });
  it("does not show a stale stop failure after the stream finishes", async () => {
    const stream = deferred<"terminal">();
    const stop = deferred<{ stopped: boolean }>();
    const { runtime, transport } = setup(() => stream.promise);
    const submit = runtime.submit(payload());
    await vi.waitFor(() =>
      expect(runtime.getSnapshot().tracking).toBe("active"),
    );
    transport.stop.mockReturnValue(stop.promise);
    const pending = runtime.stop();
    stream.resolve("terminal");
    await submit;
    stop.reject(new Error("late"));
    await pending;
    expect(runtime.getSnapshot().stopFailure).toBeUndefined();
    expect(runtime.getSnapshot().tracking).toBe("settled");
    runtime.dispose();
  });
  it("keeps a stop request in admission until its acknowledgment and does not settle the run", async () => {
    const stop = deferred<{ stopped: boolean }>();
    const { runtime, transport, gate } = setup(async () => "disconnected");
    await runtime.submit(payload());
    transport.stop.mockReturnValue(stop.promise);
    const pending = runtime.stop();
    expect(gate.tryFreeze(session)).toBeNull();
    stop.resolve({ stopped: true });
    await pending;
    expect(runtime.getSnapshot().tracking).toBe("unresolved");
    expect(runtime.getSnapshot().stopping).toBe(false);
  });

  it("blocks both submit and resume when a version switch owns admission", async () => {
    const { runtime, gate, transport } = setup();
    const permit = gate.tryFreeze(session)!;
    expect(await runtime.submit(payload())).toBe(false);
    expect(await runtime.resume()).toBe(false);
    expect(transport.send).not.toHaveBeenCalled();
    expect(transport.resume).not.toHaveBeenCalled();
    permit.release();
  });

  it("does not send when the fresh status check fails or reports a running conversation", async () => {
    const { runtime, transport } = setup();
    transport.status.mockRejectedValueOnce(new Error("offline"));
    expect(await runtime.submit(payload())).toBe(false);
    expect(runtime.getSnapshot().submission?.outcome).toBe("rejected");
    expect(runtime.getSnapshot().error).toMatchObject({
      reason: "status",
      cause: new Error("offline"),
    });
    transport.status.mockResolvedValueOnce({ status: "running" });
    expect(await runtime.submit(payload())).toBe(false);
    expect(runtime.getSnapshot().observation).toBe("running");
    expect(runtime.getSnapshot().error).toMatchObject({ reason: "busy" });
    expect(transport.send).not.toHaveBeenCalled();
    expect(await runtime.submit(payload())).toBe(true);
    expect(transport.status).toHaveBeenCalledTimes(3);
    expect(transport.send).toHaveBeenCalledTimes(1);
    runtime.dispose();
  });

  it.each(["running", "offline"])(
    "ignores an older status observation after submission admission (%s)",
    async (result) => {
      const { runtime, transport } = setup();
      const old = deferred<{ status: "running" }>();
      transport.status.mockReturnValueOnce(old.promise);
      const startup = runtime.refreshStatus();
      const signal = transport.status.mock.calls[0][1];
      expect(await runtime.submit(payload())).toBe(true);
      if (result === "offline") old.reject(new Error("offline"));
      else old.resolve({ status: "running" });
      await startup;
      expect(runtime.getSnapshot()).toMatchObject({
        observation: "idle",
        tracking: "settled",
        error: undefined,
      });
      expect(signal.aborted).toBe(true);
      expect(transport.send).toHaveBeenCalledOnce();
      runtime.dispose();
    },
  );

  it("rechecks status after a recovered execution settles", async () => {
    const { runtime, transport } = setup();
    transport.status.mockResolvedValueOnce({ status: "running" });
    await runtime.refreshStatus();
    await runtime.resume();
    expect(runtime.getSnapshot().tracking).toBe("settled");
    expect(await runtime.submit(payload())).toBe(true);
    expect(transport.status).toHaveBeenCalledTimes(2);
    expect(transport.send).toHaveBeenCalledTimes(1);
    runtime.dispose();
  });

  it("cannot dispatch a prepared request after the user has stopped it", async () => {
    const { runtime, transport } = setup();
    const status = deferred<{ status: "idle" | "running" }>();
    transport.status.mockReturnValue(status.promise);
    const sending = runtime.submit(payload());
    await runtime.stop();
    expect(transport.stop).not.toHaveBeenCalled();
    status.resolve({ status: "idle" });
    expect(await sending).toBe(false);
    expect(transport.send).not.toHaveBeenCalled();
    expect(runtime.getSnapshot().submission?.outcome).toBe("rejected");
  });

  it.each([
    [400, "rejected", 0],
    [408, "unknown", 1],
    [503, "unknown", 1],
  ] as const)(
    "handles queued stop after HTTP %i",
    async (status, outcome, stopCalls) => {
      const { runtime, transport, gate } = setup();
      const response = deferred<Response>();
      transport.send.mockReturnValueOnce(response.promise);
      const sending = runtime.submit(payload());
      await vi.waitFor(() => expect(transport.send).toHaveBeenCalledOnce());
      const stopping = runtime.stop();
      response.resolve(new Response(null, { status }));
      await Promise.all([sending, stopping]);
      expect(transport.stop).toHaveBeenCalledTimes(stopCalls);
      if (stopCalls)
        expect(transport.stop).toHaveBeenCalledWith(
          session,
          undefined,
          runtime.getSnapshot().submission!.requestId,
        );
      expect(runtime.getSnapshot().submission?.outcome).toBe(outcome);
      expect(gate.getOperations(session)).toEqual([]);
    },
  );

  it("invalidates an old idle observation on a failed preflight and permits a fresh status check", async () => {
    const { runtime, transport } = setup();
    await runtime.refreshStatus();
    transport.status.mockRejectedValueOnce(new Error("offline"));
    expect(await runtime.submit(payload())).toBe(false);
    expect(runtime.getSnapshot().observation).toBe("unknown");
    transport.status.mockResolvedValueOnce({ status: "running" });
    expect(await runtime.submit(payload())).toBe(false);
    expect(runtime.getSnapshot().error).toMatchObject({ reason: "busy" });
    transport.status.mockRejectedValueOnce(new Error("offline"));
    await runtime.refreshStatus();
    expect(runtime.getSnapshot().error).toMatchObject({ reason: "status" });
    await runtime.refreshStatus();
    expect(runtime.getSnapshot().error).toBeUndefined();
    expect(runtime.getSnapshot().observation).toBe("idle");
    expect(transport.send).not.toHaveBeenCalled();
    runtime.dispose();
  });

  it("clears only a recovered status observation failure", async () => {
    const { runtime, transport } = setup();
    transport.status.mockRejectedValueOnce(new Error("offline"));
    await runtime.refreshStatus();
    expect(runtime.getSnapshot().error).toBeDefined();
    await runtime.refreshStatus();
    expect(runtime.getSnapshot().error).toBeUndefined();
    transport.send.mockResolvedValueOnce(new Response(null, { status: 400 }));
    await runtime.submit(payload());
    const rejection = runtime.getSnapshot().error;
    expect(rejection).toBeDefined();
    transport.status.mockRejectedValueOnce(new Error("offline"));
    await runtime.refreshStatus();
    await runtime.refreshStatus();
    expect(runtime.getSnapshot().error).toBe(rejection);
  });

  it("waits for dispatch before sending stop so the stop cannot overtake the new run", async () => {
    const { runtime, transport } = setup();
    const response = deferred<Response>();
    transport.send.mockReturnValue(response.promise);
    const sending = runtime.submit(payload());
    await Promise.resolve();
    const stopping = runtime.stop();
    expect(transport.stop).not.toHaveBeenCalled();
    response.resolve(new Response());
    await sending;
    await stopping;
    expect(transport.stop).toHaveBeenCalledExactlyOnceWith(
      session,
      undefined,
      runtime.getSnapshot().submission!.requestId,
    );
  });
});

it.each(["submit", "resume"] as const)(
  "does not dispatch a queued stop after leaving while %s opens",
  async (kind) => {
    const { runtime, gate, transport } = setup();
    const opening = deferred<Response>();
    const request = kind === "submit" ? transport.send : transport.resume;
    request.mockReturnValueOnce(opening.promise);
    const pending =
      kind === "submit" ? runtime.submit(payload()) : runtime.resume();
    await Promise.resolve();
    expect(request).toHaveBeenCalledOnce();
    const stopping = runtime.stop();
    expect(gate.getOperations(session)).toContain("stop");
    runtime.dispose();
    opening.resolve(new Response());
    await pending;
    expect(await stopping).toBe(false);
    expect(transport.stop).not.toHaveBeenCalled();
    expect(gate.getOperations(session)).toEqual([]);
  },
);

it.each(["accepted", "connected"] as const)(
  "releases the unread body if the %s notification closes the visit",
  async (stage) => {
    const consume = vi.fn<StreamConsumer>().mockResolvedValue("terminal");
    const { runtime, gate, transport } = setup(consume);
    const cancel = vi.fn();
    transport.send.mockResolvedValueOnce(
      new Response(new ReadableStream({ cancel })),
    );
    runtime.subscribe(() => {
      const state = runtime.getSnapshot();
      if (
        stage === "accepted"
          ? state.submission?.outcome === "accepted"
          : state.connection === "connected"
      )
        runtime.dispose();
    });
    expect(await runtime.submit(payload())).toBe(false);
    expect(consume).not.toHaveBeenCalled();
    expect(cancel).toHaveBeenCalledOnce();
    expect(gate.getOperations(session)).toEqual([]);
  },
);

it.each([403, 503])(
  "keeps HTTP %i when releasing the unused body fails",
  async (status) => {
    const { runtime, transport } = setup();
    const cancel = vi.fn().mockRejectedValue(new Error("cleanup failed"));
    transport.send.mockResolvedValueOnce(
      new Response(new ReadableStream({ cancel }), { status }),
    );
    expect(await runtime.submit(payload())).toBe(false);
    expect(cancel).toHaveBeenCalledOnce();
    expect(runtime.getSnapshot()).toMatchObject({
      connection: "disconnected",
      error: { reason: "request", status },
      submission: { outcome: status === 403 ? "rejected" : "unknown" },
    });
    expect(transport.send).toHaveBeenCalledOnce();
    runtime.dispose();
    expect(transport.stop).not.toHaveBeenCalled();
  },
);

it("disconnects a rejected submission before the underlying cancellation settles", async () => {
  const { runtime, transport } = setup();
  const cleanup = deferred<void>();
  const cancel = vi.fn(() => cleanup.promise);
  transport.send.mockResolvedValueOnce(
    new Response(new ReadableStream({ cancel }), { status: 400 }),
  );
  const pending = runtime.submit(payload());
  try {
    await vi.waitFor(() => expect(cancel).toHaveBeenCalledOnce());
    expect(runtime.getSnapshot().connection).toBe("disconnected");
  } finally {
    cleanup.resolve();
    await pending;
    runtime.dispose();
  }
});

it("keeps an in-flight status check when a version switch denies resume", async () => {
  const { runtime, gate, transport } = setup();
  const pending = deferred<{ status: "running" }>();
  transport.status.mockReturnValueOnce(pending.promise);
  const refreshing = runtime.refreshStatus();
  const signal = transport.status.mock.calls[0][1];
  const permit = gate.tryFreeze(session);
  expect(permit).not.toBeNull();
  expect(await runtime.resume()).toBe(false);
  expect(transport.resume).not.toHaveBeenCalled();
  expect(signal.aborted).toBe(false);
  pending.resolve({ status: "running" });
  await refreshing;
  expect(runtime.getSnapshot().observation).toBe("running");
  permit?.release();
  runtime.dispose();
});
