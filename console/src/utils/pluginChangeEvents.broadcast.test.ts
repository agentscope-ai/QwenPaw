// @vitest-environment jsdom
import { BroadcastChannel as NodeBroadcastChannel } from "node:worker_threads";

import { afterEach, describe, expect, it, vi } from "vitest";

describe("pluginChangeEvents BroadcastChannel transport", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("delivers the changed plugin id to another channel listener", async () => {
    vi.stubGlobal("BroadcastChannel", NodeBroadcastChannel);
    const { notifyPluginChange, subscribeToPluginChanges } = await import(
      "./pluginChangeEvents"
    );

    const other = new NodeBroadcastChannel("qwenpaw:plugins-changed");
    const received = new Promise((resolve) => {
      other.addEventListener(
        "message",
        (event: unknown) => resolve((event as { data: unknown }).data),
        { once: true },
      );
    });

    const listener = vi.fn();
    const stop = subscribeToPluginChanges(listener);

    notifyPluginChange({ pluginId: "A", reason: "disabled" });

    await expect(received).resolves.toEqual({
      pluginId: "A",
      reason: "disabled",
    });
    expect(listener).toHaveBeenCalledWith({
      pluginId: "A",
      reason: "disabled",
    });

    stop();
    other.close();
  });
});
