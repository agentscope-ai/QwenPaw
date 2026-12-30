import { createToolCallControls } from "../runtime/toolControls";
import { createBackgroundTasks } from "../runtime/backgroundTasks";
import { createActivityGate } from "../../conversation-host/activityGate";
import { afterEach, expect, it, vi } from "vitest";
import { request } from "../../../api/request";
import type { ToolCallInfo } from "../../../api/modules/toolCalls";
import { createBackgroundTaskTransport } from "./backgroundTasks";

vi.mock("../../../api/request", async (original) => ({
  ...(await original<typeof import("../../../api/request")>()),
  request: vi.fn(),
}));
afterEach(() => {
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

const session = {
  agentId: "A",
  chatId: "chat-A",
  runtimeSessionId: "shared/runtime",
  userId: "user",
  channel: "console",
};
const info: ToolCallInfo = {
  tool_call_id: "tool/A",
  tool_name: "shell",
  agent_id: "A",
  session_id: "shared/runtime",
  status: "offloaded",
  elapsed: 2,
  offload_remaining: null,
  kill_remaining: null,
};
function setup() {
  const known = new Set([info.tool_call_id]);
  const controller = new AbortController();
  return {
    known,
    controller,
    signal: controller.signal,
    transport: createBackgroundTaskTransport(session, (id) => known.has(id)),
  };
}

it("filters a shared runtime list by explicit Agent and chat-owned tool identities", async () => {
  const { transport, signal } = setup();
  vi.mocked(request).mockResolvedValue({
    items: [
      info,
      { ...info, agent_id: "B" },
      { ...info, tool_call_id: "other-chat" },
      { ...info, session_id: "other-runtime" },
      { ...info, agent_id: undefined },
    ],
    total: 5,
  });
  await expect(transport.list(signal)).resolves.toEqual({
    items: [info],
    unassignedCount: 4,
  });
  expect(request).toHaveBeenCalledWith(
    "/tool-calls/shared%2Fruntime?chat_id=chat-A",
    {
      headers: { "X-Agent-Id": "A" },
      signal,
      cache: "no-store",
      retries: 0,
    },
  );
});

const tracked = { ...info, started_at: 42 };
const finished = { ...tracked, status: "completed", end_state: "success" };

async function trackOffloaded() {
  const { transport } = setup();
  const tasks = createBackgroundTasks(session, transport, createActivityGate());
  vi.mocked(request).mockResolvedValueOnce({ items: [tracked] });
  await tasks.refresh();
  expect(tasks.getSwitchState()).toBe("running");
  return tasks;
}

it("confirms a finalized task from the detail cache after it leaves the active list", async () => {
  const tasks = await trackOffloaded();
  vi.mocked(request)
    .mockResolvedValueOnce({ items: [{ ...info, tool_call_id: "unrelated" }] })
    .mockResolvedValueOnce(finished)
    .mockResolvedValueOnce({ items: [] });
  await tasks.refresh();
  expect(tasks.getSnapshot()).toMatchObject({
    tasks: [{ info: finished, available: true }],
    unassignedCount: 1,
  });
  expect(tasks.getSwitchState()).toBeUndefined();
  await tasks.refresh();
  expect(tasks.getSnapshot().tasks[0]).toMatchObject({
    info: finished,
    available: true,
  });
  expect(request).toHaveBeenCalledTimes(4);
  expect(vi.mocked(request).mock.calls[2][0]).toBe(
    "/tool-calls/shared%2Fruntime/tool%2FA?chat_id=chat-A",
  );
  tasks.dispose();
});

it.each([
  { agent_id: "other" },
  { session_id: "other" },
  { tool_call_id: "other" },
  { started_at: 43 },
  { status: "offloaded" },
])("keeps missing task unresolved on conflicting detail %o", async (change) => {
  const tasks = await trackOffloaded();
  vi.mocked(request)
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce({ ...finished, ...change });
  await tasks.refresh();
  expect(tasks.getSwitchState()).toBe("unknown");
  expect(tasks.getSnapshot().tasks[0].available).toBe(false);
  await expect(tasks.cancel(info.tool_call_id)).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(3);
  tasks.dispose();
});

it("rechecks missing detail on demand without polling it indefinitely", async () => {
  const tasks = await trackOffloaded();
  vi.mocked(request)
    .mockResolvedValueOnce({ items: [] })
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce(finished);
  await tasks.refresh();
  await tasks.refresh();
  expect(request).toHaveBeenCalledTimes(4);
  expect(tasks.getSwitchState()).toBe("unknown");
  await tasks.refresh({ verifyMissing: true });
  expect(tasks.getSwitchState()).toBeUndefined();
  expect(request).toHaveBeenCalledTimes(6);
  tasks.dispose();
});

it("ignores a late completed detail after observation stops", async () => {
  const tasks = await trackOffloaded();
  let resolve!: (value: ToolCallInfo) => void;
  vi.mocked(request)
    .mockResolvedValueOnce({ items: [] })
    .mockReturnValueOnce(
      new Promise((done) => {
        resolve = done;
      }),
    );
  const pending = tasks.refresh();
  await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  tasks.setObserving(false);
  expect(vi.mocked(request).mock.calls[2][1]?.signal?.aborted).toBe(true);
  resolve(finished);
  await pending;
  expect(tasks.getSwitchState()).toBe("running");
  expect(tasks.getSnapshot().checking).toBe(false);
  tasks.dispose();
});

it("keeps final output visible after a subsequent empty active list", async () => {
  const tasks = await trackOffloaded();
  vi.mocked(request)
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce(finished)
    .mockResolvedValueOnce(finished)
    .mockResolvedValueOnce({
      tool_call_id: info.tool_call_id,
      is_closed: true,
      content: [{ text: "final" }],
    })
    .mockResolvedValueOnce({ items: [] });
  await tasks.refresh();
  await tasks.openOutput(info.tool_call_id);
  await vi.waitFor(() => expect(tasks.getSnapshot().checking).toBe(false));
  expect(tasks.getSnapshot().output).toMatchObject({
    phase: "closed",
    text: "final",
  });
  expect(request).toHaveBeenCalledTimes(6);
  tasks.dispose();
});

it("refuses unknown IDs before requests and mismatched ownership before cancelling", async () => {
  const { transport, signal } = setup();
  await expect(transport.cancel("other-chat", signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
  for (const mismatch of [
    { agent_id: "B" },
    { session_id: "other" },
    { tool_call_id: "other-chat" },
    { agent_id: undefined },
  ]) {
    vi.mocked(request).mockResolvedValue({ ...info, ...mismatch });
    await expect(transport.cancel(info.tool_call_id, signal)).rejects.toThrow();
  }
  expect(request).toHaveBeenCalledTimes(4);
  expect(
    vi.mocked(request).mock.calls.every(([, options]) => !options?.method),
  ).toBe(true);
});

it("does not send a cancel after ownership changes or the pending check is aborted", async () => {
  for (const abort of [false, true]) {
    const { transport, known, controller, signal } = setup();
    let resolve!: (value: ToolCallInfo) => void;
    vi.mocked(request).mockReturnValueOnce(
      new Promise((done) => {
        resolve = done;
      }),
    );
    const pending = transport.cancel(info.tool_call_id, signal);
    if (abort) controller.abort();
    else known.clear();
    resolve(info);
    await expect(pending).rejects.toThrow();
  }
  expect(request).toHaveBeenCalledTimes(2);
});

it("allows manual retry after a failed ownership read, but not after losing the POST reply", async () => {
  const { transport } = setup();
  const gate = createActivityGate();
  const runtime = createBackgroundTasks(session, transport, gate);
  const api = vi.mocked(request);
  const posts = () =>
    api.mock.calls.filter(([, options]) => options?.method === "POST");
  api.mockResolvedValue({ items: [info], total: 1 });
  await runtime.refresh();
  api.mockRejectedValueOnce(new TypeError("offline"));
  await expect(runtime.cancel(info.tool_call_id)).rejects.toThrow();
  expect(runtime.getSnapshot().tasks[0].cancel).toBe("notSent");
  expect(posts()).toHaveLength(0);
  expect(gate.getOperations(session)).toEqual([]);
  api
    .mockResolvedValueOnce(info)
    .mockRejectedValueOnce(new TypeError("reply lost"));
  await expect(runtime.cancel(info.tool_call_id)).rejects.toThrow();
  expect(runtime.getSnapshot().tasks[0].cancel).toBe("unknown");
  await expect(runtime.cancel(info.tool_call_id)).rejects.toThrow();
  expect(posts()).toHaveLength(1);
  runtime.dispose();
});

it("withdraws a reused tool ID when the observed start changes within one visit", async () => {
  const { transport, signal } = setup();
  const original = { ...info, started_at: 10 };
  const reused = { ...info, started_at: 12 };
  vi.mocked(request)
    .mockResolvedValueOnce({ items: [original], total: 1 })
    .mockResolvedValueOnce(reused);
  expect((await transport.list(signal)).items).toEqual([original]);
  await expect(transport.cancel(info.tool_call_id, signal)).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(2);
  vi.mocked(request).mockResolvedValue({ items: [reused], total: 1 });
  await expect(transport.list(signal)).resolves.toEqual({
    items: [],
    unassignedCount: 1,
  });
  await expect(
    transport.getOutput(info.tool_call_id, signal),
  ).rejects.toThrow();
  const controls = createToolCallControls(
    session,
    transport,
    createActivityGate(),
  );
  await expect(controls.cancel(info.tool_call_id, signal)).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(3);
});

it("rejects a changed tool name even if the start time and ID are unchanged", async () => {
  const { transport, signal } = setup();
  const original = { ...info, started_at: 10 };
  vi.mocked(request)
    .mockResolvedValueOnce({ items: [original], total: 1 })
    .mockResolvedValueOnce({ ...original, tool_name: "other" });
  expect((await transport.list(signal)).items).toEqual([original]);
  await expect(transport.cancel(info.tool_call_id, signal)).rejects.toThrow();
  await expect(
    transport.getOutput(info.tool_call_id, signal),
  ).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(2);
  expect(transport.ownsToolCall(info.tool_call_id)).toBe(false);
});

it("excludes both entries when one list contradicts its own start time", async () => {
  const { transport, signal } = setup();
  vi.mocked(request).mockResolvedValue({
    items: [
      { ...info, started_at: 1 },
      { ...info, started_at: 2 },
    ],
    total: 2,
  });
  await expect(transport.list(signal)).resolves.toEqual({
    items: [],
    unassignedCount: 2,
  });
});

it("posts one explicitly scoped cancel after checking ownership and preserves acceptance", async () => {
  const { transport, signal } = setup();
  const accepted = { status: "accepted", tool_call_id: info.tool_call_id };
  vi.mocked(request)
    .mockResolvedValueOnce(info)
    .mockResolvedValueOnce(accepted);
  await expect(transport.cancel(info.tool_call_id, signal)).resolves.toEqual(
    accepted,
  );
  expect(request).toHaveBeenNthCalledWith(
    2,
    "/tool-calls/shared%2Fruntime/tool%2FA/cancel?chat_id=chat-A",
    {
      headers: { "X-Agent-Id": "A" },
      signal,
      cache: "no-store",
      retries: 0,
      method: "POST",
    },
  );
});

it("verifies output identity and rejects late reads after the view is disposed", async () => {
  const { transport, signal, controller } = setup();
  vi.mocked(request)
    .mockResolvedValueOnce(info)
    .mockResolvedValueOnce({ tool_call_id: "other" });
  await expect(transport.getOutput(info.tool_call_id, signal)).rejects.toThrow(
    "输出身份",
  );
  let resolve!: (value: unknown) => void;
  vi.mocked(request).mockReturnValueOnce(
    new Promise((done) => {
      resolve = done;
    }),
  );
  const pending = transport.list(signal);
  controller.abort();
  resolve({ items: [info], total: 1 });
  await expect(pending).rejects.toThrow();
});

it("distinguishes explicit output closure from EOF and never uses the ambient Agent", async () => {
  const { transport, signal } = setup();
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  vi.mocked(request).mockResolvedValue(info);
  for (const closed of [false, true]) {
    const onChunk = vi.fn();
    fetchMock.mockResolvedValueOnce(
      new Response(
        'data: {"type":"chunk","data":{"text":"output"}}\r\n\r\n' +
          (closed ? 'data: {"type":"done"}\n\n' : ""),
      ),
    );
    await expect(
      transport.readStream(info.tool_call_id, signal, onChunk),
    ).resolves.toBe(closed ? "closed" : "disconnected");
    expect(onChunk).toHaveBeenCalledExactlyOnceWith({ text: "output" });
  }
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/tool-calls/shared%2Fruntime/tool%2FA/stream?chat_id=chat-A",
    expect.objectContaining({
      signal,
      headers: expect.objectContaining({ "X-Agent-Id": "A" }),
    }),
  );
});

it("reports a verified silent stream as open before the first output chunk", async () => {
  const { transport, signal, controller } = setup();
  vi.mocked(request).mockResolvedValue(info);
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(new ReadableStream())),
  );
  let established = false;
  const onChunk = vi.fn();
  const pending = transport.readStream(
    info.tool_call_id,
    signal,
    onChunk,
    () => {
      established = true;
    },
  );
  try {
    await vi.waitFor(() => expect(established).toBe(true));
    expect(onChunk).not.toHaveBeenCalled();
  } finally {
    controller.abort();
    await expect(pending).rejects.toThrow();
  }
});

it("rejects stream chunks after ownership is lost and releases its reader", async () => {
  const { transport, signal, known } = setup();
  vi.mocked(request).mockResolvedValue(info);
  let enqueue!: (text: string) => void;
  const cancel = vi.fn();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      enqueue = (text) => controller.enqueue(new TextEncoder().encode(text));
    },
    cancel,
  });
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(body)));
  const onChunk = vi.fn();
  const pending = transport.readStream(info.tool_call_id, signal, onChunk);
  await vi.waitFor(() => expect(body.locked).toBe(true));
  known.clear();
  enqueue('data: {"type":"chunk","data":"stale"}\n\n');
  await expect(pending).rejects.toThrow();
  expect(onChunk).not.toHaveBeenCalled();
  expect(cancel).toHaveBeenCalledTimes(1);
  expect(body.locked).toBe(false);
});

it("releases a late stream response after cancellation without delivering output", async () => {
  const { transport, signal, controller } = setup();
  vi.mocked(request).mockResolvedValue(info);
  let resolve!: (response: Response) => void;
  const fetchMock = vi.fn().mockReturnValue(
    new Promise<Response>((done) => {
      resolve = done;
    }),
  );
  vi.stubGlobal("fetch", fetchMock);
  const cancel = vi.fn();
  const response = new Response(new ReadableStream({ cancel }));
  const onChunk = vi.fn();
  const pending = transport.readStream(info.tool_call_id, signal, onChunk);
  await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  controller.abort();
  resolve(response);
  await expect(pending).rejects.toThrow();
  expect(cancel).toHaveBeenCalledTimes(1);
  expect(onChunk).not.toHaveBeenCalled();
});

it.each([
  ["cancel", "cancel", undefined],
  ["offload", "offload", undefined],
  [
    "preventOffload",
    "extend-deadline",
    { target: "offload", no_deadline: true },
  ],
  ["extendOffload", "extend-deadline", { target: "offload", seconds: 30 }],
  ["extendKill", "extend-deadline", { target: "kill", seconds: 30 }],
] as const)(
  "attributes and gates tool control %s across ownership check and mutation",
  async (method, action, body) => {
    const gate = createActivityGate();
    const { signal } = setup();
    const controls = createToolCallControls(
      session,
      createBackgroundTaskTransport(session, (id) => id === info.tool_call_id),
      gate,
    );
    let finish!: (value: unknown) => void;
    const pending = new Promise((resolve) => {
      finish = resolve;
    });
    vi.mocked(request).mockImplementation(async (_path, options) => {
      expect(gate.tryFreeze(session)).toBeNull();
      expect(gate.getOperations(session)).toContain("tool-control");
      return options?.method === "POST"
        ? pending
        : { ...info, chat_id: session.chatId, instance_id: "run" };
    });
    const result = controls[method](info.tool_call_id, signal);
    await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2));
    expect(request).toHaveBeenLastCalledWith(
      `/tool-calls/shared%2Fruntime/tool%2FA/${action}?chat_id=chat-A&instance_id=run`,
      {
        headers: { "X-Agent-Id": "A" },
        signal,
        cache: "no-store",
        retries: 0,
        method: "POST",
        ...(body ? { body: JSON.stringify(body) } : {}),
      },
    );
    finish({ status: "accepted" });
    await expect(result).resolves.toEqual({ status: "accepted" });
    expect(gate.getOperations(session)).toEqual([]);
    const permit = gate.tryFreeze(session);
    expect(permit).not.toBeNull();
    permit?.release();
  },
);

it("refuses frozen, wrong-owner and cancelled tool controls without a mutation and releases admission", async () => {
  const gate = createActivityGate();
  const { controller, signal } = setup();
  const controls = createToolCallControls(
    session,
    createBackgroundTaskTransport(session, (id) => id === info.tool_call_id),
    gate,
  );
  const permit = gate.tryFreeze(session)!;
  await expect(controls.offload(info.tool_call_id, signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
  permit.release();
  const settings = gate.begin(session, "agent-settings")!;
  await expect(controls.cancel(info.tool_call_id, signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
  settings.release();
  await expect(controls.cancel("other-chat", signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
  vi.mocked(request).mockResolvedValue({ ...info, agent_id: "B" });
  await expect(
    controls.extendKill(info.tool_call_id, signal),
  ).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(1);
  expect(gate.getOperations(session)).toEqual([]);
  vi.mocked(request).mockImplementation(async () => {
    controller.abort();
    return info;
  });
  await expect(
    controls.preventOffload(info.tool_call_id, signal),
  ).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(2);
  expect(gate.getOperations(session)).toEqual([]);
  expect(
    vi
      .mocked(request)
      .mock.calls.every(([, options]) => options?.method !== "POST"),
  ).toBe(true);
});

it("scopes tool policy reads and releases the control gate after a failed mutation", async () => {
  const gate = createActivityGate();
  const { signal } = setup();
  const controls = createToolCallControls(
    session,
    createBackgroundTaskTransport(session, () => true),
    gate,
  );
  vi.mocked(request).mockResolvedValueOnce({ default_action: "offload" });
  await expect(controls.getOffloadPolicy(signal)).resolves.toEqual({
    default_action: "offload",
  });
  expect(request).toHaveBeenLastCalledWith("/settings/offload-policy", {
    headers: { "X-Agent-Id": "A" },
    signal,
    cache: "no-store",
    retries: 0,
  });
  vi.mocked(request)
    .mockResolvedValueOnce(info)
    .mockRejectedValueOnce(new Error("network failed"));
  await expect(controls.cancel(info.tool_call_id, signal)).rejects.toThrow(
    "network failed",
  );
  expect(gate.getOperations(session)).toEqual([]);
  expect(request).toHaveBeenCalledTimes(3);
});

it("reports the output HTTP status even when cleanup rejects", async () => {
  const { transport, signal } = setup();
  vi.mocked(request).mockResolvedValue(info);
  const cancel = vi.fn().mockRejectedValue(new Error("cleanup failed"));
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(
        new Response(new ReadableStream({ cancel }), { status: 502 }),
      ),
  );
  await expect(
    transport.readStream(info.tool_call_id, signal, vi.fn()),
  ).rejects.toThrow("502");
  expect(cancel).toHaveBeenCalledOnce();
});

it("pins detail and cancellation to the listed instance", async () => {
  const { transport, signal } = setup();
  const item = { ...tracked, chat_id: session.chatId, instance_id: "first" };
  vi.mocked(request)
    .mockResolvedValueOnce({ items: [item, { ...item, chat_id: "B" }] })
    .mockResolvedValueOnce(item)
    .mockResolvedValueOnce({ status: "accepted" });
  expect((await transport.list(signal)).items).toEqual([item]);
  await transport.cancel(item.tool_call_id, signal);
  const base = "/tool-calls/shared%2Fruntime/tool%2FA";
  const query = "?chat_id=chat-A&instance_id=first";
  expect(
    vi
      .mocked(request)
      .mock.calls.slice(1)
      .map(([url]) => url),
  ).toEqual([base + query, base + "/cancel" + query]);
  vi.mocked(request).mockResolvedValueOnce({ ...item, instance_id: "new" });
  await expect(transport.cancel(item.tool_call_id, signal)).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(4);
});

it("pins output and stream to the same verified instance", async () => {
  const { transport, signal } = setup();
  const item = { ...tracked, chat_id: session.chatId, instance_id: "run" };
  const id = item.tool_call_id;
  vi.mocked(request)
    .mockResolvedValueOnce(item)
    .mockResolvedValueOnce({ tool_call_id: id })
    .mockResolvedValueOnce(item);
  const fetchMock = vi
    .fn()
    .mockResolvedValue(new Response("", { status: 409 }));
  vi.stubGlobal("fetch", fetchMock);
  await transport.getOutput(id, signal);
  await expect(transport.readStream(id, signal, vi.fn())).rejects.toThrow(
    "409",
  );
  const query = "?chat_id=chat-A&instance_id=run";
  expect(vi.mocked(request).mock.calls[1][0]).toContain("/output" + query);
  expect(fetchMock.mock.calls[0][0]).toContain("/stream" + query);
});

it("keeps both same-ID background rows independently controllable", async () => {
  const { transport } = setup();
  const items = ["first", "second"].map((instance_id) => ({
    ...tracked,
    chat_id: session.chatId,
    instance_id,
  }));
  vi.mocked(request).mockResolvedValueOnce({ items });
  const owner = createBackgroundTasks(session, transport, createActivityGate());
  await owner.refresh();
  expect(owner.getSnapshot().tasks.map((t) => t.info.instance_id)).toEqual([
    "first",
    "second",
  ]);
  expect(transport.ownsToolCall(info.tool_call_id)).toBe(false);
  const { taskKey } = await import("./backgroundTaskHints");
  vi.mocked(request)
    .mockResolvedValueOnce(items[1])
    .mockResolvedValueOnce({
      status: "accepted",
      tool_call_id: info.tool_call_id,
    })
    .mockResolvedValue({ items });
  await owner.cancel(taskKey(items[1]));
  expect(vi.mocked(request).mock.calls[2][0]).toContain(
    "/cancel?chat_id=chat-A&instance_id=second",
  );
  expect(owner.getSnapshot().tasks[0].cancel).toBeUndefined();
  owner.dispose();
});
