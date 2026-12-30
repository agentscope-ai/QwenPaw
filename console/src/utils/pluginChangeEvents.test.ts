import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  notifyPluginChange,
  subscribeToPluginChanges,
} from "./pluginChangeEvents";

describe("pluginChangeEvents", () => {
  beforeEach(() => {
    vi.stubGlobal("BroadcastChannel", undefined);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.clearAllMocks();
    localStorage.clear();
  });

  it("notifies the current tab without waiting for a storage round trip", () => {
    const listener = vi.fn();
    const stop = subscribeToPluginChanges(listener);

    notifyPluginChange({ pluginId: "A", reason: "disabled" });

    expect(listener).toHaveBeenCalledTimes(1);
    expect(listener).toHaveBeenCalledWith({
      pluginId: "A",
      reason: "disabled",
    });
    stop();
  });

  it("keeps the local reload marker out of cross-tab storage delivery", () => {
    vi.stubGlobal("BroadcastChannel", undefined);
    const listener = vi.fn();
    const stop = subscribeToPluginChanges(listener);

    notifyPluginChange({
      pluginId: "A",
      reason: "installed",
      localReloadHandled: true,
    });

    expect(listener).toHaveBeenCalledWith({
      pluginId: "A",
      reason: "installed",
      localReloadHandled: true,
    });
    expect(localStorage.setItem).toHaveBeenCalledWith(
      "qwenpaw:plugins-changed-at",
      expect.not.stringContaining("localReloadHandled"),
    );
    stop();
  });

  it("broadcasts the plugin id through storage when BroadcastChannel is unavailable", () => {
    vi.stubGlobal("BroadcastChannel", undefined);
    const listener = vi.fn();
    const stop = subscribeToPluginChanges(listener);

    notifyPluginChange({ pluginId: "A", reason: "uninstalled" });
    expect(listener).toHaveBeenCalledTimes(1);
    expect(localStorage.setItem).toHaveBeenCalledWith(
      "qwenpaw:plugins-changed-at",
      expect.stringContaining('"pluginId":"A"'),
    );

    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "qwenpaw:plugins-changed-at",
        newValue: JSON.stringify({
          detail: { pluginId: "A", reason: "uninstalled" },
          nonce: "other-tab",
        }),
      }),
    );
    expect(listener).toHaveBeenLastCalledWith({
      pluginId: "A",
      reason: "uninstalled",
    });

    stop();
  });

  it("stops listening to storage events after unsubscribe", () => {
    vi.stubGlobal("BroadcastChannel", undefined);
    const listener = vi.fn();
    const stop = subscribeToPluginChanges(listener);
    stop();

    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "qwenpaw:plugins-changed-at",
        newValue: "changed",
      }),
    );

    expect(listener).not.toHaveBeenCalled();
  });
});
