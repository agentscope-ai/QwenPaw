import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useAgentStore } from "../stores/agentStore";
import type { AgentSummary } from "./types/agents";
import { request } from "./request";

vi.mock("@tauri-apps/api/core", () => ({ isTauri: () => true }));
vi.mock("./config", () => ({ getApiUrl: (path: string) => `/api${path}` }));
vi.mock("./authHeaders", () => ({
  buildAuthHeaders: () => ({ "X-Agent-Id": "default" }),
}));

const listAgents = vi.hoisted(() => vi.fn());
vi.mock("./modules/agents", () => ({ agentsApi: { listAgents } }));
vi.mock("../plugins/registry/store", () => ({
  menuRegistry: { refresh: vi.fn() },
}));

const agent = (startup_status: AgentSummary["startup_status"]) =>
  ({ id: "default", startup_status }) as AgentSummary;

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn());
  useAgentStore.setState({
    selectedAgent: "default",
    agents: [agent("running")],
  });
  listAgents.mockReset().mockResolvedValue({ agents: [agent("starting")] });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it.each([
  "/chats/thinking-default",
  "/workspace/project-directory/dirs",
  "/chats?archived=false",
])("recovers %s after a slow desktop startup", async (path) => {
  vi.mocked(fetch)
    .mockImplementationOnce(
      (_, init) =>
        new Promise(
          (_, reject) =>
            init?.signal?.addEventListener("abort", () =>
              reject(new DOMException("Timeout", "AbortError")),
            ),
        ),
    )
    .mockResolvedValueOnce(Response.json({ ready: true }));
  const result = request(path);
  await vi.advanceTimersByTimeAsync(31000);
  await vi.dynamicImportSettled();
  await vi.advanceTimersByTimeAsync(70000);
  expect(fetch).toHaveBeenCalledTimes(1);
  listAgents.mockResolvedValue({ agents: [agent("running")] });
  await useAgentStore.getState().refreshAgents();
  await vi.advanceTimersByTimeAsync(2000);
  await expect(result).resolves.toEqual({ ready: true });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("ignores local edits while the first server refresh is pending", async () => {
  let release!: () => void;
  listAgents.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        release = () => resolve({ agents: [agent("starting")] });
      }),
  );
  vi.mocked(fetch)
    .mockRejectedValueOnce(new TypeError("offline"))
    .mockResolvedValueOnce(Response.json({ ready: true }));
  const result = request("/chats");
  await vi.dynamicImportSettled();
  await vi.advanceTimersByTimeAsync(1000);
  useAgentStore.getState().updateAgent("default", { pinned: true });
  await vi.advanceTimersByTimeAsync(2000);
  const attempts = vi.mocked(fetch).mock.calls.length;
  release();
  await vi.advanceTimersByTimeAsync(1000);
  expect(attempts).toBe(1);
  expect(fetch).toHaveBeenCalledTimes(1);
  listAgents.mockResolvedValue({ agents: [agent("running")] });
  await useAgentStore.getState().refreshAgents();
  await vi.advanceTimersByTimeAsync(1000);
  await expect(result).resolves.toEqual({ ready: true });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each([
  "cancel",
  "switch",
  "failed",
  "disabled",
  "missing",
  "unknown",
] as const)("stops desktop recovery on %s", async (action) => {
  const controller = new AbortController();
  vi.mocked(fetch).mockRejectedValue(new TypeError("offline"));
  const result = request("/chats", { signal: controller.signal });
  const check = expect(result).rejects.toThrow(
    action === "cancel" ? "aborted" : "offline",
  );
  await vi.dynamicImportSettled();
  await vi.advanceTimersByTimeAsync(1000);
  if (action === "cancel") controller.abort();
  else if (action === "switch")
    useAgentStore.setState({ selectedAgent: "other" });
  else {
    const agents =
      action === "missing"
        ? []
        : [agent(action === "unknown" ? undefined : action)];
    listAgents.mockResolvedValue({ agents });
    await useAgentStore.getState().refreshAgents();
  }
  await vi.advanceTimersByTimeAsync(2000);
  await check;
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("never replays a chat creation", async () => {
  vi.mocked(fetch).mockRejectedValue(new TypeError("offline"));
  await expect(request("/chats", { method: "POST" })).rejects.toThrow(
    "offline",
  );
  expect(fetch).toHaveBeenCalledTimes(1);
});
