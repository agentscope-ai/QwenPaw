import type { TFunction } from "i18next";
import { it, expect, vi } from "vitest";
import {
  getPendingUpgradeStorageKey,
  resumePendingPluginInstalls,
} from "./dependencyUpgrade";
import {
  canUninstall,
  reserveCatalog,
  reserveUpdates,
} from "./pluginOperations";
const { fetchUpgrade } = vi.hoisted(() => ({ fetchUpgrade: vi.fn() }));
vi.mock("@/api/modules/plugin", () => ({
  fetchDependencyUpgrade: fetchUpgrade,
}));
vi.mock("antd", () => ({
  Modal: { info: () => ({ destroy: vi.fn(), update: vi.fn() }) },
}));
it("reserves the recovered plugin during dependency application and releases it on completion", async () => {
  vi.useFakeTimers();
  const key = getPendingUpgradeStorageKey();
  const op = {
    id: "resume",
    plugin_id: "plugin",
    changes: [],
    affected_instances: [],
    status: "applying",
  };
  localStorage.setItem(key, JSON.stringify([op.id]));
  fetchUpgrade.mockResolvedValueOnce(op).mockResolvedValueOnce({
    ...op,
    status: "succeeded",
    result: { id: "plugin" },
  });
  const done = vi.fn();
  const fail = vi.fn();
  const stop = resumePendingPluginInstalls(
    ((k: string) => k) as TFunction,
    done,
    fail,
  );
  try {
    await vi.advanceTimersByTimeAsync(0);
    expect(canUninstall("plugin")).toBe(false);
    expect(canUninstall("other")).toBe(true);
    expect(reserveCatalog("plugin")).toBe(false);
    expect(reserveUpdates(["first", "plugin"], true)).toBe(false);
    await vi.advanceTimersByTimeAsync(1500);
    expect(done).toHaveBeenCalledTimes(1);
    expect(fail).not.toHaveBeenCalled();
    expect(canUninstall("plugin")).toBe(true);
  } finally {
    stop();
    localStorage.removeItem(key);
    vi.useRealTimers();
  }
});
