// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { routeRegistry } from "./registry/store";
import { loadHostUiDependencies } from "./hostUiDependencies";
import { __flushLoads, loadAllPlugins } from "./usePluginLoader";
import { notifyPluginChange } from "../utils/pluginChangeEvents";
import {
  buildPluginRecord,
  createDeferred,
  jsonResponse,
  mockPluginFetch,
  serveRealSources,
  setupPluginLoaderTest,
  teardownPluginLoaderTest,
  waitForCondition,
} from "./usePluginLoader.testUtils";

vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

describe("frontend plugin cross-tab notices", () => {
  beforeEach(async () => {
    await setupPluginLoaderTest({ registerRouteGlobal: true });
  });

  afterEach(async () => {
    await teardownPluginLoaderTest();
  });

  it("invalidates a pending entry immediately on an uninstall notice", async () => {
    const sources = serveRealSources();
    const installed = [
      buildPluginRecord("A", "1.0.0", {
        plugin_type: "frontend",
        enabled: true,
        status: "active",
      }),
    ];
    let blockBackends = false;
    let backendsBlocked = false;
    const backendsStarted = createDeferred();
    const backendsGate = createDeferred();
    const backendsFinished = createDeferred();
    const depsStarted = createDeferred();
    const depsGate = createDeferred();

    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      depsStarted.resolve();
      await depsGate.promise;
    });
    mockPluginFetch({
      list: () => jsonResponse(installed),
      entry: () => new Response(sources.register("1.0.0"), { status: 200 }),
      backends: async () => {
        if (blockBackends) {
          backendsBlocked = true;
          backendsStarted.resolve();
          await backendsGate.promise;
          backendsFinished.resolve();
        }
        return jsonResponse({ backends: [] });
      },
    });

    try {
      const startup = loadAllPlugins();
      await depsStarted.promise;

      blockBackends = true;
      notifyPluginChange({ pluginId: "A", reason: "uninstalled" });
      await backendsStarted.promise;

      // The entry already fetched its body and is waiting on host deps.
      // Release it while /agents/backends remains blocked: the uninstall
      // notice must already have invalidated this generation.
      depsGate.resolve();
      await startup;
      await __flushLoads();

      expect(sources.ran).toEqual([]);
      expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
        "/apps/A",
      );
    } finally {
      depsGate.resolve();
      backendsGate.resolve();
      if (backendsBlocked) await backendsFinished.promise;
      await __flushLoads();
      sources.restore();
    }
  });

  it("reuses the accepted catalog record for a cross-tab enable", async () => {
    const sources = serveRealSources();
    const enabled = {
      ...buildPluginRecord("A", "1.0.0", {
        plugin_type: "frontend",
        enabled: true,
        status: "active",
      }),
    };
    let catalog: (typeof enabled)[] = [];
    let listCalls = 0;
    mockPluginFetch({
      list: () => {
        listCalls += 1;
        if (listCalls > 2) {
          return new Response("service unavailable", { status: 503 });
        }
        return jsonResponse(catalog);
      },
      entry: () => new Response(sources.register("1.0.0"), { status: 200 }),
    });

    try {
      await loadAllPlugins();
      catalog = [enabled];
      notifyPluginChange({ pluginId: "A", reason: "enabled" });

      await waitForCondition(() =>
        routeRegistry.snapshot().some((row) => row.path === "/apps/A"),
      );
      await __flushLoads();

      expect(listCalls).toBe(2);
      expect(sources.ran).toEqual(["1.0.0"]);
    } finally {
      sources.restore();
    }
  });

  it("surfaces a non-superseded cross-tab enable load failure", async () => {
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const enabled = {
      ...buildPluginRecord("A", "1.0.0", {
        plugin_type: "frontend",
        enabled: true,
        status: "active",
      }),
    };
    let catalog: (typeof enabled)[] = [];
    mockPluginFetch({
      list: () => jsonResponse(catalog),
      entry: () => new Response("entry failed", { status: 500 }),
    });

    await loadAllPlugins();
    catalog = [enabled];
    notifyPluginChange({ pluginId: "A", reason: "enabled" });

    await waitForCondition(() => errorSpy.mock.calls.length > 0);
    expect(errorSpy).toHaveBeenCalledWith(
      expect.stringContaining("could not load enabled plugin A"),
      expect.anything(),
    );
    await __flushLoads();
    errorSpy.mockRestore();
  });

  it("does not report a superseded cross-tab enable as a load failure", async () => {
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const sources = serveRealSources();
    const enabled = {
      ...buildPluginRecord("A", "1.0.0", {
        plugin_type: "frontend",
        enabled: true,
        status: "active",
      }),
    };
    let catalog: (typeof enabled)[] = [];
    const depsStarted = createDeferred();
    const depsGate = createDeferred();
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      depsStarted.resolve();
      await depsGate.promise;
    });
    mockPluginFetch({
      list: () => jsonResponse(catalog),
      entry: () => new Response(sources.register("1.0.0"), { status: 200 }),
    });

    try {
      await loadAllPlugins();
      catalog = [enabled];
      notifyPluginChange({ pluginId: "A", reason: "enabled" });
      await depsStarted.promise;

      catalog = [];
      notifyPluginChange({ pluginId: "A", reason: "uninstalled" });
      depsGate.resolve();
      await new Promise((resolve) => setTimeout(resolve, 20));
      await __flushLoads();

      expect(sources.ran).toEqual([]);
      expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
        "/apps/A",
      );
      expect(errorSpy).not.toHaveBeenCalled();
    } finally {
      depsGate.resolve();
      errorSpy.mockRestore();
      sources.restore();
    }
  });
});
