import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { request } from "./request";

vi.mock("@tauri-apps/api/core", () => ({ isTauri: () => true }));
vi.mock("./config", () => ({ getApiUrl: (path: string) => `/api${path}` }));
vi.mock("./authHeaders", () => ({
  buildAuthHeaders: () => ({ "X-Agent-Id": "default" }),
}));

const state = vi.hoisted(() => ({
  selectedAgent: "default",
  agents: [{ id: "default", startup_status: "running" }],
  refreshAgents: async () => {
    state.agents = [{ id: "default", startup_status: "starting" }];
  },
}));
vi.mock("../stores/agentStore", () => ({
  useAgentStore: { getState: () => ({ ...state }) },
}));

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn());
  state.selectedAgent = "default";
  state.agents = [{ id: "default", startup_status: "running" }];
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
  state.agents = [{ id: "default", startup_status: "running" }];
  await vi.advanceTimersByTimeAsync(2000);
  await expect(result).resolves.toEqual({ ready: true });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each(["cancel", "switch", "failed"])(
  "stops desktop recovery on %s",
  async (action) => {
    const controller = new AbortController();
    vi.mocked(fetch).mockRejectedValue(new TypeError("offline"));
    const result = request("/chats", { signal: controller.signal });
    const check = expect(result).rejects.toThrow(
      action === "cancel" ? "aborted" : "offline",
    );
    await vi.dynamicImportSettled();
    await vi.advanceTimersByTimeAsync(1000);
    if (action === "cancel") controller.abort();
    if (action === "switch") state.selectedAgent = "other";
    if (action === "failed") state.agents[0].startup_status = "failed";
    await vi.advanceTimersByTimeAsync(2000);
    await check;
    expect(fetch).toHaveBeenCalledTimes(1);
  },
);

it("never replays a chat creation", async () => {
  vi.mocked(fetch).mockRejectedValue(new TypeError("offline"));
  await expect(request("/chats", { method: "POST" })).rejects.toThrow(
    "offline",
  );
  expect(fetch).toHaveBeenCalledTimes(1);
});
