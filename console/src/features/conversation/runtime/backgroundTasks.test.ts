import { expect, it, vi } from "vitest";
import { createActivityGate } from "../../conversation-host/activityGate";
import { createBackgroundTasks } from "./backgroundTasks";
import type { ToolCallInfo } from "../../../api/modules/toolCalls";

const scope = { agentId: "A", chatId: "chat" };
const info: ToolCallInfo = {
  tool_call_id: "tool",
  tool_name: "shell",
  status: "offloaded",
  elapsed: 1,
  offload_remaining: null,
  kill_remaining: null,
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
function setup() {
  const transport = {
    readStream: vi.fn().mockResolvedValue("disconnected"),
    getOutput: vi.fn().mockResolvedValue({
      tool_call_id: "tool",
      is_closed: true,
      final_state: "success",
      content: [{ text: "final output" }],
    }),
    list: vi.fn().mockResolvedValue({ items: [info], unassignedCount: 2 }),
    cancel: vi
      .fn()
      .mockResolvedValue({ status: "accepted", tool_call_id: "tool" }),
  };
  const gate = createActivityGate();
  return {
    transport,
    gate,
    runtime: createBackgroundTasks(scope, transport, gate),
  };
}

it("guards switching for foreground work without exposing background actions", async () => {
  const { runtime, transport } = setup();
  const running = { ...info, status: "running" };
  transport.list.mockResolvedValueOnce({
    items: [running],
    unassignedCount: 1,
  });
  await runtime.refresh();
  expect(runtime.getSwitchState()).toBe("running");
  expect(runtime.getSnapshot().tasks).toEqual([]);
  await expect(runtime.cancel("tool")).rejects.toThrow();
  expect(transport.cancel).not.toHaveBeenCalled();
  transport.list.mockRejectedValueOnce(new Error("offline"));
  await runtime.refresh();
  expect(runtime.getSwitchState()).toBe("unknown");
  await runtime.refresh();
  expect(runtime.getSwitchState()).toBe("running");
  expect(runtime.getSnapshot().tasks).toHaveLength(1);
  transport.list.mockResolvedValueOnce({
    items: [{ ...info, status: "completed" }],
    unassignedCount: 1,
  });
  await runtime.refresh();
  expect(runtime.getSwitchState()).toBeUndefined();
  runtime.dispose();
});

it("rechecks foreground ownership after withdrawal without locking on foreign tools", async () => {
  const { runtime, transport } = setup();
  transport.list.mockResolvedValue({
    items: [{ ...info, status: "running" }],
    unassignedCount: 0,
  });
  await runtime.refresh();
  const observed = vi.fn(() => runtime.getSwitchState());
  runtime.subscribe(observed);
  runtime.withdraw("tool");
  expect(observed).toHaveReturnedWith("unknown");
  await runtime.refresh();
  expect(runtime.getSwitchState()).toBeUndefined();
  expect(runtime.getSnapshot().unassignedCount).toBe(1);
  runtime.dispose();
});

it("does not restore a withdrawn tool from an older list or lose unrelated tools", async () => {
  const { runtime, transport } = setup();
  await runtime.refresh();
  const page = deferred<{ items: ToolCallInfo[]; unassignedCount: number }>();
  transport.list.mockReturnValueOnce(page.promise);
  const refresh = runtime.refresh();
  runtime.withdraw("tool");
  page.resolve({
    items: [info, { ...info, tool_call_id: "other" }],
    unassignedCount: 1,
  });
  await refresh;
  expect(runtime.getSnapshot()).toMatchObject({
    tasks: [
      { info: { tool_call_id: "tool" }, available: false },
      { info: { tool_call_id: "other" }, available: true },
    ],
    unassignedCount: 2,
  });
  await expect(runtime.cancel("tool")).rejects.toThrow();
  expect(transport.cancel).not.toHaveBeenCalled();
  runtime.dispose();
});

it("loads output only on demand, bounds live text, and ignores chunks after collapse", async () => {
  const { runtime, transport } = setup();
  await runtime.refresh();
  expect(transport.readStream).not.toHaveBeenCalled();
  let chunk!: (data: unknown) => void;
  const stream = deferred<string>();
  transport.readStream.mockImplementationOnce((_id, _signal, accept) => {
    chunk = accept;
    return stream.promise;
  });
  const opened = runtime.openOutput("tool");
  chunk({ content: [{ text: "x".repeat(80_001) }] });
  expect(runtime.getSnapshot().output?.text).toHaveLength(80_000);
  expect(runtime.getSnapshot().output?.truncated).toBe(true);
  runtime.closeOutput();
  expect(transport.readStream.mock.calls[0][1].aborted).toBe(true);
  chunk("late");
  stream.resolve("closed");
  await opened;
  expect(runtime.getSnapshot().output).toBeUndefined();
  expect(transport.getOutput).not.toHaveBeenCalled();
  runtime.dispose();
});

it("does not mark a disconnected task completed and replaces a closed stream with final output", async () => {
  const { runtime, transport } = setup();
  await runtime.refresh();
  await runtime.openOutput("tool");
  expect(runtime.getSnapshot().output?.phase).toBe("disconnected");
  expect(runtime.getSnapshot().tasks[0].info.status).toBe("offloaded");
  expect(transport.getOutput).not.toHaveBeenCalled();
  transport.readStream.mockResolvedValueOnce("closed");
  await runtime.openOutput("tool");
  expect(runtime.getSnapshot().output).toMatchObject({
    text: "final output",
    phase: "closed",
  });
  expect(runtime.getSnapshot().tasks[0].info.status).toBe("offloaded");
  runtime.dispose();
});

it("starts only when asked, retains missing tasks as unavailable and never infers completion", async () => {
  const { runtime, transport } = setup();
  expect(transport.list).not.toHaveBeenCalled();
  await runtime.refresh();
  expect(runtime.getSnapshot()).toMatchObject({
    unassignedCount: 2,
    tasks: [{ info, available: true }],
  });
  expect(runtime.getSwitchState()).toBe("running");
  transport.list.mockResolvedValueOnce({ items: [], unassignedCount: 0 });
  await runtime.refresh();
  expect(runtime.getSnapshot().tasks[0]).toMatchObject({
    info,
    available: false,
  });
  expect(runtime.getSwitchState()).toBe("unknown");
  await expect(runtime.cancel("tool")).rejects.toThrow();
  transport.list.mockRejectedValueOnce(new Error("offline"));
  await runtime.refresh();
  expect(runtime.getSnapshot().error).toBeInstanceOf(Error);
  expect(runtime.getSnapshot().tasks[0].info.status).toBe("offloaded");
  runtime.dispose();
});

it("holds the switch lease through cancellation, keeps accepted nonterminal, and blocks duplicate sends", async () => {
  const { runtime, transport, gate } = setup();
  await runtime.refresh();
  const pending = deferred<{ status: string; tool_call_id: string }>();
  transport.cancel.mockReturnValueOnce(pending.promise);
  const cancel = runtime.cancel("tool");
  expect(gate.tryFreeze(scope)).toBeNull();
  await expect(runtime.cancel("tool")).rejects.toThrow();
  pending.resolve({ status: "accepted", tool_call_id: "tool" });
  await cancel;
  expect(runtime.getSnapshot().tasks[0]).toMatchObject({
    cancel: "accepted",
    info: { status: "offloaded" },
  });
  await expect(runtime.cancel("tool")).rejects.toThrow();
  expect(transport.cancel).toHaveBeenCalledTimes(1);
  expect(gate.getOperations(scope)).toEqual([]);
  runtime.dispose();
});

it("refuses frozen commands and keeps unknown outcomes until terminal evidence arrives", async () => {
  const { runtime, transport, gate } = setup();
  await runtime.refresh();
  const permit = gate.tryFreeze(scope)!;
  await expect(runtime.cancel("tool")).rejects.toThrow();
  expect(transport.cancel).not.toHaveBeenCalled();
  permit.release();
  transport.cancel.mockRejectedValueOnce(new TypeError("connection lost"));
  await expect(runtime.cancel("tool")).rejects.toThrow();
  expect(runtime.getSnapshot().tasks[0].cancel).toBe("unknown");
  await expect(runtime.cancel("tool")).rejects.toThrow();
  transport.list.mockResolvedValue({
    items: [{ ...info, status: "completed", end_state: "interrupted" }],
    unassignedCount: 0,
  });
  await runtime.refresh();
  expect(runtime.getSnapshot().tasks[0]).toMatchObject({
    cancel: undefined,
    info: { status: "completed", end_state: "interrupted" },
  });
  runtime.removeFinished();
  await runtime.refresh();
  expect(runtime.getSnapshot().tasks).toEqual([]);
  runtime.dispose();
});

it("disposes connections without issuing cancellation and keeps pending leases until settle", async () => {
  const { runtime, transport, gate } = setup();
  await runtime.refresh();
  const pending = deferred<{ status: string; tool_call_id: string }>();
  transport.cancel.mockReturnValueOnce(pending.promise);
  const operation = runtime.cancel("tool");
  const before = runtime.getSnapshot();
  runtime.dispose();
  expect(transport.cancel.mock.calls[0][1].aborted).toBe(true);
  expect(gate.tryFreeze(scope)).toBeNull();
  pending.resolve({ status: "accepted", tool_call_id: "tool" });
  await operation;
  expect(runtime.getSnapshot()).toBe(before);
  expect(gate.getOperations(scope)).toEqual([]);
  expect(transport.cancel).toHaveBeenCalledTimes(1);
  expect(transport.list).toHaveBeenCalledTimes(1);
});

it("ignores a late list response superseded by a cancellation", async () => {
  const { runtime, transport } = setup();
  await runtime.refresh();
  const pending = deferred<{
    items: ToolCallInfo[];
    unassignedCount: number;
  }>();
  transport.list.mockReturnValueOnce(pending.promise);
  const read = runtime.refresh();
  await runtime.cancel("tool");
  pending.resolve({
    items: [{ ...info, status: "completed" }],
    unassignedCount: 99,
  });
  await read;
  expect(runtime.getSnapshot().tasks[0].info.status).toBe("offloaded");
  expect(runtime.getSnapshot().unassignedCount).toBe(2);
  runtime.dispose();
});

it("suspends observation without aborting a submitted cancel or restarting reads on its completion", async () => {
  const { runtime, transport, gate } = setup();
  await runtime.refresh();
  const pending = deferred<{ status: string; tool_call_id: string }>();
  transport.cancel.mockReturnValueOnce(pending.promise);
  const command = runtime.cancel("tool");
  runtime.setObserving(false);
  expect(transport.cancel.mock.calls[0][1].aborted).toBe(false);
  expect(gate.tryFreeze(scope)).toBeNull();
  pending.resolve({ status: "accepted", tool_call_id: "tool" });
  await command;
  await runtime.refresh();
  await runtime.openOutput("tool");
  expect(transport.list).toHaveBeenCalledTimes(1);
  expect(transport.readStream).not.toHaveBeenCalled();
  expect(gate.getOperations(scope)).toEqual([]);
  runtime.setObserving(true);
  await runtime.refresh();
  expect(transport.list).toHaveBeenCalledTimes(2);
  expect(transport.cancel).toHaveBeenCalledTimes(1);
  runtime.dispose();
});

it("reconciles a live output once when polling sees completion before the stream closes", async () => {
  const { runtime, transport } = setup();
  const stream = deferred<string>();
  const result = deferred<unknown>();
  transport.readStream.mockReturnValueOnce(stream.promise);
  transport.getOutput.mockReturnValueOnce(result.promise);
  await runtime.refresh();
  const opened = runtime.openOutput("tool");
  const [, signal, chunk] = transport.readStream.mock.calls[0];
  chunk("partial");
  transport.list.mockResolvedValue({
    items: [{ ...info, status: "completed" }],
    unassignedCount: 0,
  });
  await runtime.refresh();
  expect(signal.aborted).toBe(true);
  expect(runtime.getSnapshot().output?.text).toBe("partial");
  chunk("late");
  stream.resolve("closed");
  await opened;
  await runtime.refresh();
  expect(transport.getOutput).toHaveBeenCalledTimes(1);
  result.resolve({ is_closed: true, content: [{ text: "final" }] });
  await vi.waitFor(() =>
    expect(runtime.getSnapshot().output?.text).toBe("final"),
  );
  expect(transport.cancel).not.toHaveBeenCalled();
  runtime.dispose();
});

it("drops the selected output and stops its stream if the task can no longer be attributed", async () => {
  const { runtime, transport } = setup();
  const stream = deferred<string>();
  transport.readStream.mockReturnValueOnce(stream.promise);
  await runtime.refresh();
  const opened = runtime.openOutput("tool");
  const [, signal, chunk] = transport.readStream.mock.calls[0];
  transport.list.mockResolvedValue({ items: [], unassignedCount: 1 });
  await runtime.refresh();
  expect(signal.aborted).toBe(true);
  chunk("late");
  stream.resolve("closed");
  await opened;
  expect(runtime.getSnapshot().output).toBeUndefined();
  expect(runtime.getSwitchState()).toBe("unknown");
  expect(transport.getOutput).not.toHaveBeenCalled();
  runtime.dispose();
});

it("keeps the visible tail on a failed final read and clears truncation when retried", async () => {
  const { runtime, transport } = setup();
  transport.readStream.mockImplementationOnce(async (_id, _signal, chunk) => {
    chunk("x".repeat(80_001));
    return "disconnected";
  });
  await runtime.refresh();
  await runtime.openOutput("tool");
  transport.list.mockResolvedValue({
    items: [{ ...info, status: "completed" }],
    unassignedCount: 0,
  });
  transport.getOutput.mockRejectedValueOnce(new Error("offline"));
  await runtime.refresh();
  await vi.waitFor(() =>
    expect(runtime.getSnapshot().output?.phase).toBe("error"),
  );
  expect(runtime.getSnapshot().output?.text).toHaveLength(80_000);
  expect(runtime.getSnapshot().output?.truncated).toBe(true);
  await runtime.refresh();
  expect(transport.getOutput).toHaveBeenCalledTimes(1);
  await runtime.openOutput("tool");
  expect(runtime.getSnapshot().output).toMatchObject({
    text: "final output",
    truncated: false,
    phase: "closed",
  });
  runtime.dispose();
});

it("retains bounded live output through failed reconnects until a final snapshot replaces it", async () => {
  const { runtime, transport } = setup();
  transport.readStream
    .mockImplementationOnce(async (_id, _signal, chunk) => {
      chunk("x".repeat(80_001));
      return "disconnected";
    })
    .mockRejectedValueOnce(new Error("offline"));
  await runtime.refresh();
  await runtime.openOutput("tool");
  await runtime.openOutput("tool");
  expect(runtime.getSnapshot().output?.text).toHaveLength(80_000);
  expect(runtime.getSnapshot().output).toMatchObject({
    phase: "error",
    truncated: true,
  });
  const connection = deferred<string>();
  transport.readStream.mockReturnValueOnce(connection.promise);
  const reading = runtime.openOutput("tool");
  const chunk = transport.readStream.mock.calls[2][2];
  expect(runtime.getSnapshot().output?.text).toHaveLength(80_000);
  chunk("recent");
  expect(runtime.getSnapshot().output?.text).toBe(
    "x".repeat(79_991) + "\n…\nrecent",
  );
  expect(runtime.getSnapshot().output).toMatchObject({
    phase: "streaming",
    truncated: true,
    gap: true,
  });
  connection.resolve("closed");
  await reading;
  expect(runtime.getSnapshot().output).toMatchObject({
    phase: "closed",
    text: "final output",
    truncated: false,
    gap: false,
  });
  runtime.dispose();
});

it("never carries a disconnected task's output across selection or explicit close", async () => {
  const { runtime, transport } = setup();
  transport.list.mockResolvedValue({
    items: [info, { ...info, tool_call_id: "other" }],
    unassignedCount: 0,
  });
  transport.readStream.mockImplementation(async (id, _signal, chunk) => {
    chunk(id);
    return "disconnected";
  });
  await runtime.refresh();
  await runtime.openOutput("tool");
  await runtime.openOutput("other");
  expect(runtime.getSnapshot().output?.text).toBe("other");
  runtime.closeOutput();
  await runtime.openOutput("other");
  expect(runtime.getSnapshot().output?.text).toBe("other");
  runtime.dispose();
});
