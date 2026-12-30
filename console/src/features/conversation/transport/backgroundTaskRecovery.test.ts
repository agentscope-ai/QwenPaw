import { afterEach, expect, it, vi } from "vitest";
import { ApiError, request } from "../../../api/request";
import { createBackgroundTasks } from "../runtime/backgroundTasks";
import { createBackgroundTaskTransport } from "./backgroundTasks";

vi.mock("../../../api/request", async (original) => ({
  ...(await original<typeof import("../../../api/request")>()),
  request: vi.fn(),
}));

const session = {
  agentId: "A",
  chatId: "chat",
  runtimeSessionId: "shared",
  channel: "console",
  userId: "u",
};
const active = {
  tool_call_id: "task",
  tool_name: "shell",
  instance_id: "one",
  session_id: "shared",
  agent_id: "A",
  chat_id: "chat",
  started_at: 10,
  status: "offloaded",
  offload_reason: "user",
  extra: { command: "private data" },
};
const done = { ...active, status: "completed", end_state: "interrupted" };
const api = vi.mocked(request);
function visit(scope = session, owns = () => true) {
  const transport = createBackgroundTaskTransport(scope, owns);
  return createBackgroundTasks(scope, transport);
}
async function remember(item: object = active) {
  const owner = visit();
  api.mockResolvedValueOnce({ items: [item] });
  await owner.refresh();
  owner.dispose();
  api.mockClear();
}
afterEach(() => {
  vi.restoreAllMocks();
  vi.resetAllMocks();
  vi.useRealTimers();
  sessionStorage.clear();
});

it("recovers a cancelled instance once and honors clearing after reload", async () => {
  await remember();
  expect(JSON.stringify(sessionStorage)).not.toContain("private data");
  const owner = visit();
  api.mockResolvedValueOnce({ items: [] }).mockResolvedValueOnce(done);
  await owner.refresh();
  expect(owner.getSnapshot().tasks).toMatchObject([{ info: done }]);
  expect(api.mock.calls[1][0]).toBe(
    "/tool-calls/shared/task?chat_id=chat&instance_id=one",
  );
  api.mockResolvedValueOnce({ items: [] });
  await owner.refresh();
  expect(api).toHaveBeenCalledTimes(3);
  owner.removeFinished();
  owner.dispose();
  api.mockResolvedValueOnce({ items: [] });
  await visit().refresh();
  expect(api).toHaveBeenCalledTimes(4);
});

it("waits for history evidence and never uses another scope", async () => {
  await remember();
  api.mockResolvedValue({ items: [] });
  for (const key of Object.keys(session)) {
    await visit({ ...session, [key]: "other" }).refresh();
  }
  let known = false;
  const owner = visit(session, () => known);
  await owner.refresh();
  expect(api).toHaveBeenCalledTimes(6);
  known = true;
  api.mockResolvedValueOnce({ items: [] }).mockResolvedValueOnce(done);
  await owner.refresh();
  expect(owner.getSnapshot().tasks).toHaveLength(1);
});

it.each(["expired", "disposed", "revoked"])(
  "ignores a late recovery when the candidate is %s",
  async (reason) => {
    vi.useFakeTimers();
    await remember();
    let known = true;
    const owner = visit(session, () => known);
    let resolve!: (value: typeof done) => void;
    const pending = new Promise<typeof done>((finish) => {
      resolve = finish;
    });
    api.mockResolvedValueOnce({ items: [] }).mockReturnValueOnce(pending);
    const refreshing = owner.refresh();
    await Promise.resolve();
    expect(api).toHaveBeenCalledTimes(2);
    if (reason === "expired") vi.advanceTimersByTime(60_001);
    if (reason === "disposed") owner.dispose();
    if (reason === "revoked") known = false;
    resolve(done);
    await refreshing;
    expect(owner.getSnapshot().tasks).toEqual([]);
  },
);

it("retries a temporary detail failure without losing the active list", async () => {
  await remember();
  const other = { ...active, tool_call_id: "other", instance_id: "two" };
  api
    .mockResolvedValueOnce({ items: [other] })
    .mockRejectedValueOnce(new ApiError(503, "unavailable"))
    .mockResolvedValueOnce({ items: [other] })
    .mockResolvedValueOnce(done);
  const owner = visit();
  await owner.refresh();
  expect(owner.getSnapshot().tasks).toMatchObject([{ info: other }]);
  await owner.refresh();
  expect(owner.getSnapshot().tasks).toMatchObject([
    { info: other },
    { info: done },
  ]);
});

it.each([404, 409])(
  "drops a stale hint on %i without retrying each poll",
  async (status) => {
    await remember();
    api
      .mockResolvedValueOnce({ items: [] })
      .mockRejectedValueOnce(new ApiError(status, "unavailable"))
      .mockResolvedValueOnce({ items: [] });
    const owner = visit();
    await owner.refresh();
    await owner.refresh();
    expect(api).toHaveBeenCalledTimes(3);
    expect(owner.getSnapshot().tasks).toEqual([]);
  },
);

it("rejects duplicate hints rather than picking a matching instance", async () => {
  await remember();
  const key = sessionStorage.key(0)!;
  const [hint] = JSON.parse(sessionStorage.getItem(key)!);
  sessionStorage.setItem(key, JSON.stringify([hint, { ...hint }]));
  api.mockResolvedValueOnce({ items: [] });
  await visit().refresh();
  expect(api).toHaveBeenCalledTimes(1);
});

it("revalidates detail before loading a recovered result", async () => {
  await remember();
  const owner = visit();
  api
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce(done)
    .mockResolvedValueOnce(done)
    .mockResolvedValueOnce({
      tool_call_id: "task",
      content: [],
      is_closed: true,
    })
    .mockResolvedValueOnce({ items: [] });
  await owner.refresh();
  await owner.openOutput("task");
  expect(api.mock.calls[3][0]).toBe(
    "/tool-calls/shared/task/output?chat_id=chat&instance_id=one",
  );
});

it.each([
  { instance_id: "two" },
  { instance_id: undefined },
  { chat_id: "other" },
  { session_id: "other" },
  { agent_id: "B" },
  { tool_name: "other" },
  { tool_call_id: "other" },
  { offload_reason: null },
  { status: "running" },
])("rejects an unverified completion %j", async (change) => {
  await remember();
  const owner = visit();
  api
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce({ ...done, ...change });
  await owner.refresh();
  expect(api).toHaveBeenCalledTimes(2);
  expect(owner.getSnapshot().tasks).toEqual([]);
});

it("expires hints and excludes legacy and foreground calls", async () => {
  vi.useFakeTimers();
  await remember();
  vi.advanceTimersByTime(60_001);
  api.mockResolvedValue({ items: [] });
  await visit().refresh();
  expect(api).toHaveBeenCalledTimes(1);
  for (const change of [
    { instance_id: undefined },
    { status: "running", offload_reason: null },
  ]) {
    await remember({ ...active, ...change });
    await visit().refresh();
    expect(api).toHaveBeenCalledTimes(1);
  }
});

it("keeps a current instance separate from a verified completion and tolerates blocked storage", async () => {
  await remember();
  const newer = { ...active, instance_id: "two" };
  api.mockResolvedValueOnce({ items: [newer] }).mockResolvedValueOnce(done);
  const owner = visit();
  await owner.refresh();
  expect(api).toHaveBeenCalledTimes(2);
  expect(owner.getSnapshot().tasks).toMatchObject([
    { info: newer },
    { info: done },
  ]);
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  api.mockResolvedValueOnce({ items: [newer] });
  await owner.refresh();
  expect(owner.getSnapshot().error).toBeUndefined();
});
