import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useEnterpriseManagementAccess } from "./useEnterpriseManagementAccess";

const mock = vi.hoisted(() => ({
  membership: vi.fn(),
  generation: 0,
  listeners: new Set<() => void>(),
  auth: {
    phase: "authenticated",
    mode: "multi_user",
    user: { id: "manager-a", platform_role: "member" },
  },
}));

vi.mock("../api/modules/knowledge", () => ({
  enterpriseKnowledgeApi: { membership: mock.membership },
}));
vi.mock("../api/authSession", () => ({
  getAccessSessionGeneration: () => mock.generation,
  subscribeAccessSessionGeneration: (listener: () => void) => {
    mock.listeners.add(listener);
    return () => mock.listeners.delete(listener);
  },
}));
vi.mock("../stores/authStore", () => ({
  useAuthStore: Object.assign(
    (selector: (state: typeof mock.auth) => unknown) => selector(mock.auth),
    { getState: () => mock.auth },
  ),
}));

beforeEach(() => {
  vi.useFakeTimers();
  mock.membership.mockReset();
  mock.generation = 0;
  mock.auth = {
    phase: "authenticated",
    mode: "multi_user",
    user: { id: "manager-a", platform_role: "member" },
  };
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it.each([
  ["admin", null, true, true],
  ["admin", null, false, true],
  ["member", "manager", false, true],
  ["member", "member", false, false],
  ["member", null, false, false],
])(
  "gates platform %s and enterprise %s with bootstrap %s",
  async (platformRole, enterpriseRole, canBootstrap, expected) => {
    mock.auth.user.platform_role = platformRole as string;
    mock.membership.mockResolvedValue({
      role: enterpriseRole,
      can_bootstrap: canBootstrap,
    });
    const view = renderHook(useEnterpriseManagementAccess);
    expect(view.result.current).toBe(false);
    await act(async () => {});
    expect(view.result.current).toBe(expected);
  },
);

it("refreshes on returning to the tab and hides access on failure", async () => {
  mock.membership.mockResolvedValue({ role: "manager" });
  const view = renderHook(useEnterpriseManagementAccess);
  await act(async () => {});
  expect(view.result.current).toBe(true);
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  act(() => document.dispatchEvent(new Event("visibilitychange")));
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(mock.membership).toHaveBeenCalledTimes(1);

  mock.membership.mockRejectedValue(new Error("offline"));
  hidden.mockReturnValue(false);
  await act(async () => document.dispatchEvent(new Event("visibilitychange")));
  expect(mock.membership).toHaveBeenCalledTimes(2);
  expect(view.result.current).toBe(false);
});

it("clears eligibility on generation change and ignores the old response", async () => {
  mock.membership.mockResolvedValueOnce({ role: "manager" });
  const view = renderHook(useEnterpriseManagementAccess);
  await act(async () => {});
  expect(view.result.current).toBe(true);
  let resolveOld!: (value: unknown) => void;
  mock.membership.mockImplementationOnce(
    () => new Promise((resolve) => (resolveOld = resolve)),
  );
  await act(() => vi.advanceTimersByTimeAsync(30_000));
  const oldSignal = mock.membership.mock.calls[1][0] as AbortSignal;
  mock.membership.mockReturnValue(new Promise(() => {}));
  act(() => {
    mock.generation++;
    mock.listeners.forEach((listener) => listener());
  });
  expect(view.result.current).toBe(false);
  expect(oldSignal.aborted).toBe(true);
  await act(async () => resolveOld({ role: "manager" }));
  expect(view.result.current).toBe(false);
});

it("does not reuse a manager result for another account", async () => {
  let resolveOld!: (value: unknown) => void;
  mock.membership
    .mockImplementationOnce(
      () => new Promise((resolve) => (resolveOld = resolve)),
    )
    .mockResolvedValue({ role: "member" });
  const view = renderHook(useEnterpriseManagementAccess);
  const oldSignal = mock.membership.mock.calls[0][0] as AbortSignal;
  mock.auth.user = { id: "member-b", platform_role: "member" };
  view.rerender();
  await act(async () => resolveOld({ role: "manager" }));
  expect(oldSignal.aborted).toBe(true);
  expect(view.result.current).toBe(false);
});

it.each([
  ["anonymous", "multi_user"],
  ["authenticated", "legacy"],
])("does not load for %s in %s", (phase, mode) => {
  mock.auth.phase = phase;
  mock.auth.mode = mode;
  const view = renderHook(useEnterpriseManagementAccess);
  expect(view.result.current).toBe(false);
  expect(mock.membership).not.toHaveBeenCalled();
});

it("aborts and removes subscriptions when unmounted", () => {
  mock.membership.mockReturnValue(new Promise(() => {}));
  const view = renderHook(useEnterpriseManagementAccess);
  const signal = mock.membership.mock.calls[0][0] as AbortSignal;
  view.unmount();
  expect(signal.aborted).toBe(true);
  expect(mock.listeners.size).toBe(0);
});
