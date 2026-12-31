// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/pluginBusy", () => ({
  requestWithPluginBusyConfirmation: vi.fn(
    async (request: (interruptTasks: boolean) => Promise<Response>) =>
      request(false),
  ),
}));
vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

import { uninstallPlugin } from "../api/modules/plugin";
import { removePluginAppState } from "../os/osCleanup";
import { useOsDock } from "../os/osDockStore";
import { useOsIcons } from "../os/osIconStore";
import { useOsWindows } from "../os/osWindowStore";
import { routeRegistry } from "./registry/store";
import { loadAllPlugins } from "./usePluginLoader";
import {
  buildPluginRecord,
  jsonResponse,
  mockPluginFetch,
  serveRealSources,
  setupPluginLoaderTest,
  teardownPluginLoaderTest,
} from "./usePluginLoader.testUtils";

describe("plugin uninstall cleanup", () => {
  beforeEach(async () => {
    await setupPluginLoaderTest({ registerRouteGlobal: true });
  });

  afterEach(async () => {
    await teardownPluginLoaderTest();
  });

  it("purges desktop state during the local uninstall sequence", async () => {
    const sources = serveRealSources();
    const installed = [
      buildPluginRecord("A", "1.0.0", {
        plugin_type: "frontend",
        enabled: true,
        status: "active",
      }),
    ];
    let catalog = installed;
    mockPluginFetch({
      list: () => jsonResponse(catalog),
      entry: () => new Response(sources.register("1.0.0"), { status: 200 }),
    });

    try {
      await loadAllPlugins();
      expect(routeRegistry.snapshot().some((row) => row.source === "A")).toBe(
        true,
      );
      useOsWindows.getState().open("A.page");
      useOsIcons.getState().setPosition("A.page", 10, 20);
      useOsDock.getState().pin("A.page");
      expect(useOsWindows.getState().windows["A.page"]).toBeDefined();

      catalog = [];
      await uninstallPlugin("A");
      removePluginAppState("A");

      expect(useOsWindows.getState().windows["A.page"]).toBeUndefined();
      expect(useOsIcons.getState().positions["A.page"]).toBeUndefined();
      expect(useOsDock.getState().pinned).not.toContain("A.page");
      expect(routeRegistry.snapshot().some((row) => row.source === "A")).toBe(
        false,
      );
    } finally {
      sources.restore();
    }
  });
});
