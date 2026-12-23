// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chatExtensions } from "./registry/chatExtensions";
import { routeRegistry } from "./registry/store";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  ensureEnabledPlugin,
  fetchFrontendPlugins,
  loadAllPlugins,
  reloadFrontendPlugin,
  reloadPawApp,
  unloadPluginRuntime,
} from "./usePluginLoader";
import { getPluginSdkDeclaration } from "./registry/pluginSdk";
import { notifyPluginChange } from "../utils/pluginChangeEvents";
import { removePluginAppState } from "../os/osCleanup";
import {
  createGate,
  jsonResponse,
  plugin,
  serveRawEntrySources,
  serveRealSources,
  setupPluginLoaderTest,
  teardownPluginLoaderTest,
  waitForCondition,
} from "./usePluginLoader.testUtils";
vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

describe("frontend plugin change notices and lifecycle teardown", () => {
  beforeEach(async () => {
    await setupPluginLoaderTest({ resetChat: true, registerRouteGlobal: true });
  });

  afterEach(async () => {
    await teardownPluginLoaderTest();
  });

  it("does not run a startup entry after the plugin is disabled mid-fetch", async () => {
    // Reviewer repro: startup fetched A's entry, the backend confirmed the
    // disable, and the script still ran and registered the page.
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        return new Response(sources.register("1.0.0"), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let dependenciesStarted = false;
    const gate = createGate();
    const releaseDependencies = gate.open;
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    await waitForCondition(() => dependenciesStarted);

    // The disable was confirmed and the settings UI tore the plugin down while
    // its entry was already in memory.
    unloadPluginRuntime("A");
    releaseDependencies();
    await startup;
    await __flushLoads();

    expect(sources.ran).toEqual([]);
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
    sources.restore();
  });

  it("does not run a startup entry after an accepted catalog disables it", async () => {
    // Same window, but the confirmation arrives as a catalog response instead
    // of a settings action.
    const sources = serveRealSources();
    const enabled = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        enabled: true,
        status: "active",
      },
    ];
    const disabled = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        enabled: false,
        status: "disabled",
      },
    ];
    let lists = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        return new Response(sources.register("1.0.0"), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return jsonResponse(lists === 1 ? enabled : disabled);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let dependenciesStarted = false;
    const gate = createGate();
    const releaseDependencies = gate.open;
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    await waitForCondition(() => dependenciesStarted);

    await fetchFrontendPlugins();
    releaseDependencies();
    await startup;
    await __flushLoads();

    expect(sources.ran).toEqual([]);
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("does not run a startup entry after a plugin-change event confirms the disable", async () => {
    // Another tab disabled the plugin. The local tab only learns about it from
    // the change event, which has to refresh the catalog — otherwise the entry
    // it already fetched still runs and registers the page.
    const sources = serveRealSources();
    const enabled = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        enabled: true,
        status: "active",
      },
    ];
    const disabled = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        enabled: false,
        status: "disabled",
      },
    ];
    let lists = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        return new Response(sources.register("1.0.0"), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return jsonResponse(lists === 1 ? enabled : disabled);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let dependenciesStarted = false;
    const gate = createGate();
    const releaseDependencies = gate.open;
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    await waitForCondition(() => dependenciesStarted);

    notifyPluginChange();
    await waitForCondition(() => lists >= 2);
    await new Promise((r) => setTimeout(r, 10));
    releaseDependencies();
    await startup;
    await __flushLoads();

    expect(sources.ran).toEqual([]);
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("does not run a startup entry after the desktop uninstalls the PawApp", async () => {
    // The desktop has its own uninstall entry (`removePluginAppState`) used by
    // the App Store, App Center, and context menu. It must join the same
    // generation invalidation as the settings plugin manager.
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        enabled: true,
        status: "active",
      },
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        return new Response(sources.register("1.0.0"), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let dependenciesStarted = false;
    const gate = createGate();
    const releaseDependencies = gate.open;
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    await waitForCondition(() => dependenciesStarted);

    removePluginAppState("A");
    releaseDependencies();
    await startup;
    await __flushLoads();

    expect(sources.ran).toEqual([]);
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("refuses the old entry when a same-version reinstall supersedes it", async () => {
    // Reviewer repro: the manifest version and entry path did not change, so
    // every catalog field matched and the first build still imported after the
    // second one had already run.
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend", "dist/index.js"),
        version: "1.0.0",
        enabled: true,
        status: "active",
      },
    ];
    let entryCalls = 0;
    let dependencies = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryCalls += 1;
        const body = ["1.0.0-old", "1.0.1-new"][entryCalls - 2] ?? "1.0.0";
        return new Response(sources.register(body), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    const gate = createGate();
    const releaseOld = gate.open;
    vi.mocked(loadHostUiDependencies).mockImplementation(async () => {
      dependencies += 1;
      // Call 1 is the startup load, call 3 the winning reinstall. Call 2 is
      // the previous build, held before its import.
      if (dependencies === 2) await gate;
    });

    await loadAllPlugins();
    expect(sources.ran).toEqual(["1.0.0"]);

    const firstReload = reloadFrontendPlugin("A");
    await waitForCondition(() => dependencies >= 2);

    // The reinstall starts while the previous build is still waiting to be
    // imported. Same version, same entry path.
    const secondReload = reloadFrontendPlugin("A");
    releaseOld();

    await expect(firstReload).rejects.toThrow(/superseded/);
    await expect(secondReload).resolves.toBe(true);
    await __flushLoads();

    // The replacement ran exactly once, and the older build never ran after it.
    expect(sources.ran).toEqual(["1.0.0", "1.0.1-new"]);
    expect(
      routeRegistry.snapshot().filter((row) => row.source === "A"),
    ).toHaveLength(1);
    sources.restore();
  });

  it("finishes a PawApp reload after superseding the startup load", async () => {
    // The forced reload bumps the generation, so the startup load it was
    // waiting for rejects as superseded. The reload must wait for it to unwind
    // and then install the new build, not inherit that rejection.
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        enabled: true,
        status: "active",
      },
    ];
    let entryCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryCalls += 1;
        return new Response(
          sources.register(entryCalls === 1 ? "1.0.0" : "1.0.1"),
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let dependenciesStarted = false;
    const gate = createGate();
    const releaseDependencies = gate.open;
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    await waitForCondition(() => dependenciesStarted);

    const reload = reloadPawApp("A");
    releaseDependencies();
    await startup;
    await expect(reload).resolves.toBeUndefined();
    await __flushLoads();

    expect(sources.ran).toEqual(["1.0.1"]);
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("revokes the SDK declaration and overrides when a plugin is disabled", async () => {
    // Reviewer repro: the route and existing overrides went away, but the
    // declaration stayed, so a late `overrideTokens` call still passed the
    // capability gate.
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    const accent = {
      accent: { light: "#ff0000", dark: "#ff1111" },
    };
    window.QwenPaw.chat!.theme.overrideTokens("A", accent);
    expect(chatExtensions.getThemeTokenSnapshot().accent).toBeDefined();
    expect(getPluginSdkDeclaration("A")?.capabilities).toEqual(["themeTokens"]);

    unloadPluginRuntime("A");

    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("A", accent),
    ).toThrow(/declares no SDK/);
    sources.restore();
  });

  it("retires a running plugin when an accepted catalog disables it", async () => {
    // The same revocation has to happen when the confirmation arrives as a
    // catalog response, not through the settings UI.
    const sources = serveRealSources();
    const enabled = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const disabled = [
      {
        ...plugin("A", "frontend"),
        enabled: false,
        status: "disabled",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    let lists = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return jsonResponse(lists === 1 ? enabled : disabled);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    const accent = {
      accent: { light: "#00ff00", dark: "#11ff11" },
    };
    window.QwenPaw.chat!.theme.overrideTokens("A", accent);

    await fetchFrontendPlugins();

    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("A", accent),
    ).toThrow(/declares no SDK/);
    sources.restore();
  });

  it("retires a running plugin when another tab reports a disable the catalog omits", async () => {
    // Reviewer path: `frontend_plugin.py` skips non-executable records, so a
    // disabled plugin is absent from the list rather than returned with
    // `enabled: false`. Omission alone must stay harmless (it can be a
    // transient validation/swap window), so the notification carries the ID
    // and the loader asks the status endpoint before tearing the runtime down.
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    let lists = 0;
    let statuses = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return jsonResponse(lists === 1 ? installed : []);
      }
      if (url.includes("/plugins/A/status")) {
        statuses += 1;
        return jsonResponse({
          id: "A",
          enabled: false,
          loaded: false,
          status: "disabled",
        });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );

    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await waitForCondition(() => statuses >= 1);
    await waitForCondition(() => lists >= 2);
    await new Promise((r) => setTimeout(r, 10));

    expect(statuses).toBe(1);
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
    sources.restore();
  });

  it("retries a status probe that fails before unloading a disabled plugin", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let lists = 0;
    let statuses = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return jsonResponse(lists === 1 ? installed : []);
      }
      if (url.includes("/plugins/A/status")) {
        statuses += 1;
        if (statuses < 3) throw new Error("temporary status failure");
        return jsonResponse({
          id: "A",
          enabled: false,
          loaded: false,
          status: "disabled",
        });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await new Promise((r) => setTimeout(r, 1600));
    await __flushLoads();

    expect(statuses).toBe(3);
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("removes routes registered by an import that finishes after a disable", async () => {
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let lists = 0;
    let statuses = 0;
    const runtime = globalThis as typeof globalThis & {
      __entryStarted?: () => void;
      __entryGate?: Promise<void>;
    };
    let started = false;
    const gate = createGate();
    const release = gate.open;
    runtime.__entryStarted = () => {
      started = true;
    };
    runtime.__entryGate = gate;
    const source = `
      globalThis.__entryStarted();
      await globalThis.__entryGate;
      globalThis.__registerRoute("A");
      export default true;
    `;
    const previousCreateObjectUrl = URL.createObjectURL;
    URL.createObjectURL = vi.fn(
      () => `data:text/javascript,${encodeURIComponent(source)}`,
    );
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) return new Response(source, { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return jsonResponse(lists === 1 ? installed : []);
      }
      if (url.includes("/plugins/A/status")) {
        statuses += 1;
        return jsonResponse({
          id: "A",
          enabled: false,
          loaded: false,
          status: "disabled",
        });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    const startup = loadAllPlugins();
    await waitForCondition(() => started);
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await waitForCondition(() => statuses >= 1);
    await waitForCondition(() => lists >= 2);
    release();
    await startup;
    await __flushLoads();

    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    URL.createObjectURL = previousCreateObjectUrl;
    delete runtime.__entryStarted;
    delete runtime.__entryGate;
  });

  it("removes a late import even before the post-disable catalog returns", async () => {
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let lists = 0;
    let statuses = 0;
    let releaseCatalog!: () => void;
    const catalogGate = new Promise<Response>((resolve) => {
      releaseCatalog = () => resolve(jsonResponse([]));
    });
    const runtime = globalThis as typeof globalThis & {
      __entryStarted?: () => void;
      __entryGate?: Promise<void>;
    };
    let started = false;
    const entryGate = createGate();
    const releaseEntry = entryGate.open;
    runtime.__entryStarted = () => {
      started = true;
    };
    runtime.__entryGate = entryGate;
    const source = `/* late-import-before-catalog ${Date.now()}-${Math.random()} */
      globalThis.__entryStarted();
      await globalThis.__entryGate;
      globalThis.__registerRoute("A");
      export default true;
    `;
    const previousCreateObjectUrl = URL.createObjectURL;
    URL.createObjectURL = vi.fn(
      () => `data:text/javascript,${encodeURIComponent(source)}`,
    );
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) return new Response(source, { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return lists === 1 ? jsonResponse(installed) : catalogGate;
      }
      if (url.includes("/plugins/A/status")) {
        statuses += 1;
        return jsonResponse({
          id: "A",
          enabled: false,
          loaded: false,
          status: "disabled",
        });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    const startup = loadAllPlugins();
    await waitForCondition(() => started);
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await waitForCondition(() => statuses >= 1);
    await waitForCondition(() => lists >= 2);

    // The disable is confirmed, but its catalog refresh is still pending.
    // Finish the import now: the old runnable record is still in
    // `latestRecords`, so only the confirmed-disable marker can clean this up.
    releaseEntry();
    await startup;
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );

    releaseCatalog();
    await __flushLoads();
    URL.createObjectURL = previousCreateObjectUrl;
    delete runtime.__entryStarted;
    delete runtime.__entryGate;
  });

  it("does not let a pre-disable catalog response clear the disable marker", async () => {
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let lists = 0;
    const catalogResponse = createGate<Response>();
    const releaseCatalog = catalogResponse.open;
    const runtime = globalThis as typeof globalThis & {
      __entryStarted?: () => void;
      __entryGate?: Promise<void>;
    };
    let started = false;
    const entryGate = createGate();
    const releaseEntry = entryGate.open;
    runtime.__entryStarted = () => {
      started = true;
    };
    runtime.__entryGate = entryGate;
    const source = `
      /* pre-disable-catalog ${Date.now()}-${Math.random()} */
      globalThis.__entryStarted();
      await globalThis.__entryGate;
      globalThis.__registerRoute("A");
      export default true;
    `;
    const previousCreateObjectUrl = URL.createObjectURL;
    URL.createObjectURL = vi.fn(
      () => `data:text/javascript,${encodeURIComponent(source)}`,
    );
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) return new Response(source, { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return lists === 1 ? jsonResponse(installed) : catalogResponse;
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    const startup = loadAllPlugins();
    await waitForCondition(() => started);
    const staleCatalog = fetchFrontendPlugins();
    await waitForCondition(() => lists >= 2);

    // This request started before the disable. Its response is still the
    // newest accepted list until a follow-up request starts, but it must not
    // clear the marker that the disable has just set.
    unloadPluginRuntime("A");
    releaseCatalog(jsonResponse(installed));
    await staleCatalog;

    releaseEntry();
    await startup;
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    URL.createObjectURL = previousCreateObjectUrl;
    delete runtime.__entryStarted;
    delete runtime.__entryGate;
  });

  it("keeps a running plugin when an old disabled catalog arrives during a status probe", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    const disabled = [
      {
        ...plugin("A", "frontend"),
        enabled: false,
        status: "disabled",
      },
    ];
    let lists = 0;
    let statusCalls = 0;
    const catalogResponse = createGate<Response>();
    const releaseCatalog = catalogResponse.open;
    const statusResponse = createGate<Response>();
    const resolveStatus = statusResponse.open;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        if (lists === 1) return jsonResponse(installed);
        if (lists === 2) return catalogResponse;
        return jsonResponse(installed);
      }
      if (url.includes("/plugins/A/status")) {
        statusCalls += 1;
        return statusResponse;
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );

    const oldCatalog = fetchFrontendPlugins();
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await waitForCondition(() => statusCalls >= 1);

    // The probe is still in flight; this older disabled list must not unload
    // the runtime before the probe can answer enabled.
    releaseCatalog(jsonResponse(disabled));
    const catalog = await oldCatalog;
    expect(catalog.stale).toBe(false);
    await new Promise((r) => setTimeout(r, 10));
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );

    resolveStatus(
      jsonResponse({
        id: "A",
        enabled: true,
        loaded: true,
        status: "active",
      }),
    );
    await new Promise((r) => setTimeout(r, 10));

    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("starts the status probe before waiting for the harness catalog", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    const disabled = [
      {
        ...plugin("A", "frontend"),
        enabled: false,
        status: "disabled",
      },
    ];
    let lists = 0;
    let statusCalls = 0;
    let backendCalls = 0;
    const catalogResponse = createGate<Response>();
    const releaseCatalog = catalogResponse.open;
    const harnessGate = createGate();
    const releaseHarness = harnessGate.open;
    const statusResponse = createGate<Response>();
    const resolveStatus = statusResponse.open;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        if (lists === 1) return jsonResponse(installed);
        if (lists === 2) return catalogResponse;
        return jsonResponse(installed);
      }
      if (url.includes("/agents/backends")) {
        backendCalls += 1;
        if (backendCalls >= 2) await harnessGate;
        return jsonResponse({ backends: [] });
      }
      if (url.includes("/plugins/A/status")) {
        statusCalls += 1;
        return statusResponse;
      }
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );

    const oldCatalog = fetchFrontendPlugins();
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await new Promise((r) => setTimeout(r, 0));

    // The harness refresh is still pending, but the probe must already be
    // running so an older disabled catalog cannot unload the runtime.
    expect(statusCalls).toBe(1);
    releaseCatalog(jsonResponse(disabled));
    const catalog = await oldCatalog;
    expect(catalog.stale).toBe(false);
    await new Promise((r) => setTimeout(r, 10));
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );

    releaseHarness();
    await new Promise((r) => setTimeout(r, 0));
    resolveStatus(
      jsonResponse({
        id: "A",
        enabled: true,
        loaded: true,
        status: "active",
      }),
    );
    await new Promise((r) => setTimeout(r, 10));

    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("ignores a late enabled status response after a newer disable was confirmed", async () => {
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let lists = 0;
    let statusCalls = 0;
    const catalogGate = createGate();
    const releaseCatalog = catalogGate.open;
    const firstStatus = createGate<Response>();
    const resolveFirstStatus = firstStatus.open;
    const runtime = globalThis as typeof globalThis & {
      __entryStarted?: () => void;
      __entryGate?: Promise<void>;
    };
    let started = false;
    const entryGate = createGate();
    const releaseEntry = entryGate.open;
    runtime.__entryStarted = () => {
      started = true;
    };
    runtime.__entryGate = entryGate;
    const source = `
      /* out-of-order-enabled ${Date.now()}-${Math.random()} */
      globalThis.__entryStarted();
      await globalThis.__entryGate;
      globalThis.__registerRoute("A");
      export default true;
    `;
    const previousCreateObjectUrl = URL.createObjectURL;
    URL.createObjectURL = vi.fn(
      () => `data:text/javascript,${encodeURIComponent(source)}`,
    );
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) return new Response(source, { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        if (lists === 1) return jsonResponse(installed);
        await catalogGate;
        return jsonResponse([]);
      }
      if (url.includes("/plugins/A/status")) {
        statusCalls += 1;
        if (statusCalls === 1) return firstStatus;
        return jsonResponse({
          id: "A",
          enabled: false,
          loaded: false,
          status: "disabled",
        });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    const startup = loadAllPlugins();
    await waitForCondition(() => started);
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await waitForCondition(() => statusCalls >= 1);
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await waitForCondition(() => statusCalls >= 2);
    await new Promise((r) => setTimeout(r, 0));

    // The newer notice confirmed the disable and set the marker. The older
    // notice now answers "enabled"; it must not clear that marker.
    resolveFirstStatus(
      jsonResponse({
        id: "A",
        enabled: true,
        loaded: false,
        status: "active",
      }),
    );
    await new Promise((r) => setTimeout(r, 0));

    releaseEntry();
    await startup;
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );

    releaseCatalog();
    await __flushLoads();
    URL.createObjectURL = previousCreateObjectUrl;
    delete runtime.__entryStarted;
    delete runtime.__entryGate;
  });

  it("ignores a late disabled status response after a newer enable", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let statusCalls = 0;
    const firstStatus = createGate<Response>();
    const resolveFirstStatus = firstStatus.open;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/plugins/A/status")) {
        statusCalls += 1;
        return firstStatus;
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );

    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await waitForCondition(() => statusCalls >= 1);
    notifyPluginChange({ pluginId: "A", reason: "enabled" });
    await new Promise((r) => setTimeout(r, 0));

    // The older probe still answers "disabled"; the newer enable owns the
    // state now, so the route must stay.
    resolveFirstStatus(
      jsonResponse({
        id: "A",
        enabled: false,
        loaded: false,
        status: "disabled",
      }),
    );
    await new Promise((r) => setTimeout(r, 10));

    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("keeps a running plugin when the catalog omits it without a disable notice", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let lists = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return jsonResponse(lists === 1 ? installed : []);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    await fetchFrontendPlugins();

    expect(lists).toBe(2);
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("does not let a stale catalog response restore a disabled plugin's theme capability", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    let lists = 0;
    const catalogGate = createGate<Response>();
    const releaseCatalog = catalogGate.open;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        if (lists === 1) return jsonResponse(installed);
        if (lists === 2) return catalogGate;
        return jsonResponse([]);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(getPluginSdkDeclaration("A")?.capabilities).toEqual(["themeTokens"]);

    const staleCatalog = fetchFrontendPlugins();
    await waitForCondition(() => lists >= 2);
    unloadPluginRuntime("A");
    expect(getPluginSdkDeclaration("A")).toBeUndefined();

    releaseCatalog(jsonResponse(installed));
    await staleCatalog;

    expect(getPluginSdkDeclaration("A")).toBeUndefined();
    const accent = {
      accent: { light: "#ff0000", dark: "#ff1111" },
    };
    expect(() =>
      window.QwenPaw.chat!.theme.overrideTokens("A", accent),
    ).toThrow(/declares no SDK/);
    expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();

    await fetchFrontendPlugins();
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
    sources.restore();
  });

  it("restores an ordinary frontend plugin when another tab re-enables it", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let lists = 0;
    let catalog: typeof installed = installed;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        lists += 1;
        return jsonResponse(catalog);
      }
      if (url.includes("/plugins/A/status"))
        return jsonResponse({
          id: "A",
          enabled: false,
          loaded: false,
          status: "disabled",
        });
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    const ranBefore = sources.ran.length;

    catalog = [];
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    await waitForCondition(
      () =>
        lists >= 2 &&
        !routeRegistry.snapshot().some((row) => row.path === "/apps/A"),
    );
    await __flushLoads();

    catalog = installed;
    notifyPluginChange({ pluginId: "A", reason: "enabled" });
    await waitForCondition(() =>
      routeRegistry.snapshot().some((row) => row.path === "/apps/A"),
    );
    await __flushLoads();

    expect(sources.ran.length).toBeGreaterThan(ranBefore);
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("reloads an ordinary frontend plugin when another tab upgrades it", async () => {
    const sources = serveRealSources();
    let sourceVersion = "1.0.0";
    let catalog = [
      {
        ...plugin("A", "frontend"),
        version: "1.0.0",
        enabled: true,
        status: "active",
      },
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register(sourceVersion), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(catalog);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(sources.ran).toEqual(["1.0.0"]);

    // Another tab upgrades A. Its installed event reaches this tab without the
    // initiating tab's localReloadHandled marker, so this tab must reload.
    sourceVersion = "2.0.0";
    catalog = [
      {
        ...plugin("A", "frontend"),
        version: "2.0.0",
        enabled: true,
        status: "active",
      },
    ];
    notifyPluginChange({ pluginId: "A", reason: "installed" });
    await waitForCondition(() => sources.ran.length >= 2);
    await __flushLoads();

    expect(sources.ran).toEqual(["1.0.0", "2.0.0"]);
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("reloads a same-version reinstall announced by another tab", async () => {
    const sources = serveRealSources();
    let sourceVersion = "1.0.0";
    const installed = [
      {
        ...plugin("A", "frontend"),
        version: "1.0.0",
        enabled: true,
        status: "active",
      },
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register(sourceVersion), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(sources.ran).toEqual(["1.0.0"]);

    // Same manifest version and entry path: only the entry bytes changed.
    sourceVersion = "1.0.0-reinstalled";
    notifyPluginChange({ pluginId: "A", reason: "installed" });
    await waitForCondition(() => sources.ran.length >= 2);
    await __flushLoads();

    expect(sources.ran).toEqual(["1.0.0", "1.0.0-reinstalled"]);
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("does not reload again in the tab that initiated an install", async () => {
    const sources = serveRealSources();
    let sourceVersion = "1.0.0";
    let catalog = [
      {
        ...plugin("A", "frontend"),
        version: "1.0.0",
        enabled: true,
        status: "active",
      },
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register(sourceVersion), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(catalog);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(sources.ran).toEqual(["1.0.0"]);

    sourceVersion = "2.0.0";
    catalog = [
      {
        ...plugin("A", "frontend"),
        version: "2.0.0",
        enabled: true,
        status: "active",
      },
    ];
    notifyPluginChange({
      pluginId: "A",
      reason: "installed",
      localReloadHandled: true,
    });
    await new Promise((r) => setTimeout(r, 30));
    await __flushLoads();
    expect(sources.ran).toEqual(["1.0.0"]);

    await reloadFrontendPlugin("A");
    await __flushLoads();
    expect(sources.ran).toEqual(["1.0.0", "2.0.0"]);
    sources.restore();
  });

  it("retries a first-time install whose first catalog request fails with 503", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        version: "1.0.0",
        enabled: true,
        status: "active",
      },
    ];
    let listCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse([]);
        if (listCalls === 2)
          return new Response("service unavailable", { status: 503 });
        return jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(sources.ran).toEqual([]);

    notifyPluginChange({ pluginId: "A", reason: "installed" });
    await waitForCondition(() => sources.ran.length, { timeout: 5000 });
    await __flushLoads();

    expect(sources.ran).toEqual(["1.0.0"]);
    expect(listCalls).toBeGreaterThanOrEqual(3);
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("surfaces an install that still cannot reconcile after bounded retries", async () => {
    const sources = serveRealSources();
    let listCalls = 0;
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse([]);
        return new Response("service unavailable", { status: 503 });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    notifyPluginChange({ pluginId: "A", reason: "installed" });
    await waitForCondition(() => errorSpy.mock.calls.length, { timeout: 5000 });
    await __flushLoads();

    expect(listCalls).toBe(4);
    expect(sources.ran).toEqual([]);
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    expect(errorSpy).toHaveBeenCalledWith(
      expect.stringContaining(
        "could not reconcile installed plugin A after 3 attempts",
      ),
      expect.any(Error),
    );
    errorSpy.mockRestore();
    sources.restore();
  });

  it("lets a newer uninstall supersede a pending install retry", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        version: "1.0.0",
        enabled: true,
        status: "active",
      },
    ];
    let listCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1 || listCalls === 3) return jsonResponse([]);
        if (listCalls === 2)
          return new Response("service unavailable", { status: 503 });
        return jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    notifyPluginChange({ pluginId: "A", reason: "installed" });
    await waitForCondition(() => listCalls >= 2);

    notifyPluginChange({ pluginId: "A", reason: "uninstalled" });
    await waitForCondition(() => listCalls >= 3);
    // Wait past the first retry delay: the abandoned attempt must not issue
    // another catalog request or reload the uninstalled plugin.
    await new Promise((resolve) => setTimeout(resolve, 500));
    await __flushLoads();

    expect(listCalls).toBe(3);
    expect(sources.ran).toEqual([]);
    expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
      "/apps/A",
    );
    sources.restore();
  });

  it("does not reload from stale records after an upgrade catalog refresh exhausts its retries", async () => {
    const sources = serveRealSources();
    const initial = [
      {
        ...plugin("A", "frontend"),
        version: "1.0.0",
        enabled: true,
        status: "active",
      },
    ];
    const upgraded = [
      {
        ...plugin("A", "frontend"),
        version: "2.0.0",
        enabled: true,
        status: "active",
      },
    ];
    let sourceVersion = "1.0.0";
    let listCalls = 0;
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register(sourceVersion), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse(initial);
        if (listCalls <= 4)
          return new Response("service unavailable", { status: 503 });
        sourceVersion = "2.0.0";
        return jsonResponse(upgraded);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(sources.ran).toEqual(["1.0.0"]);
    expect(listCalls).toBe(1);

    notifyPluginChange({ pluginId: "A", reason: "installed" });
    await waitForCondition(() => errorSpy.mock.calls.length, { timeout: 5000 });
    await new Promise((resolve) => setTimeout(resolve, 50));
    await __flushLoads();

    expect(errorSpy).toHaveBeenCalledWith(
      expect.stringContaining(
        "could not reconcile installed plugin A after 3 attempts",
      ),
      expect.any(Error),
    );
    expect(listCalls).toBe(4);
    expect(sources.ran).toEqual(["1.0.0"]);
    errorSpy.mockRestore();
    sources.restore();
  });

  it("does not retry or report an error when the initiating tab's install notice gets 503", async () => {
    const sources = serveRealSources();
    let listCalls = 0;
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse([]);
        return new Response("service unavailable", { status: 503 });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(listCalls).toBe(1);

    notifyPluginChange({
      pluginId: "A",
      reason: "installed",
      localReloadHandled: true,
    });
    await new Promise((resolve) => setTimeout(resolve, 1500));
    await __flushLoads();

    expect(listCalls).toBe(2);
    expect(errorSpy).not.toHaveBeenCalled();
    expect(warnSpy).toHaveBeenCalled();
    errorSpy.mockRestore();
    warnSpy.mockRestore();
    sources.restore();
  });

  it("loads an installed plugin from the accepted catalog even if the next list request would fail", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        version: "1.0.0",
        enabled: true,
        status: "active",
      },
    ];
    let listCalls = 0;
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse([]);
        if (listCalls === 2) return jsonResponse(installed);
        return new Response("service unavailable", { status: 503 });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    notifyPluginChange({ pluginId: "A", reason: "installed" });
    await waitForCondition(() => sources.ran.length, { timeout: 2000 });
    await __flushLoads();

    expect(listCalls).toBe(2);
    expect(sources.ran).toEqual(["1.0.0"]);
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    expect(errorSpy).not.toHaveBeenCalled();
    errorSpy.mockRestore();
    sources.restore();
  });

  it("lets a newer enable restore a plugin while an older disable probe is still pending", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let catalog: typeof installed = [];
    let statusCalls = 0;
    const pendingStatus = createGate<Response>();
    const resolveStatus = pendingStatus.open;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register("1.0.0"), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(catalog);
      if (url.includes("/plugins/A/status")) {
        statusCalls += 1;
        return pendingStatus;
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let statusResolved = false;
    const finishStatus = () => {
      if (statusResolved) return;
      statusResolved = true;
      resolveStatus(
        jsonResponse({
          id: "A",
          enabled: false,
          loaded: false,
          status: "disabled",
        }),
      );
    };
    try {
      await loadAllPlugins();
      notifyPluginChange({ pluginId: "A", reason: "disabled" });
      await waitForCondition(() => statusCalls >= 1, { timeout: 2000 });
      expect(statusCalls).toBeGreaterThanOrEqual(1);

      catalog = installed;
      notifyPluginChange({ pluginId: "A", reason: "enabled" });
      await waitForCondition(
        () => routeRegistry.snapshot().some((row) => row.path === "/apps/A"),
        { timeout: 2000 },
      );

      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
      finishStatus();
      await new Promise((resolve) => setTimeout(resolve, 20));
      await __flushLoads();
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
    } finally {
      finishStatus();
      sources.restore();
    }
  });

  it("does not log an installed reload that was superseded by a direct reload", async () => {
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        version: "1.0.0",
        enabled: true,
        status: "active",
      },
    ];
    let listCalls = 0;
    let fileCalls = 0;
    const firstEntryGate = createGate();
    const releaseFirstEntry = firstEntryGate.open;
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileCalls += 1;
        if (fileCalls === 1) {
          await firstEntryGate;
          return new Response(sources.register("stale"), { status: 200 });
        }
        return new Response(sources.register("fresh"), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls === 1 ? [] : installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      notifyPluginChange({ pluginId: "A", reason: "installed" });
      await waitForCondition(() => fileCalls >= 1, { timeout: 2000 });
      expect(fileCalls).toBeGreaterThanOrEqual(1);

      await reloadFrontendPlugin("A");
      await waitForCondition(() => sources.ran.includes("fresh"), {
        timeout: 2000,
      });
      releaseFirstEntry();
      await new Promise((resolve) => setTimeout(resolve, 30));
      await __flushLoads();

      expect(sources.ran).toContain("fresh");
      expect(errorSpy).not.toHaveBeenCalled();
    } finally {
      releaseFirstEntry();
      errorSpy.mockRestore();
      sources.restore();
    }
  });

  it("keeps a re-enabled runtime when a superseded cross-tab request answers HTTP 500", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const newSource = `globalThis.__registerRoute("A");window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});export default "new";`;
    let listCalls = 0;
    let statusCalls = 0;
    let fileFetches = 0;
    const startedPromise = createGate();
    const started = startedPromise.open;
    const gate = createGate();
    const release = gate.open;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1) {
          started();
          await gate;
          return new Response("old cross-tab request failed", { status: 500 });
        }
        return new Response(sources.register(newSource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls === 1 ? [] : installed);
      }
      if (url.includes("/plugins/A/status")) {
        statusCalls += 1;
        return jsonResponse({
          id: "A",
          enabled: false,
          loaded: false,
          status: "disabled",
        });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      notifyPluginChange({ pluginId: "A", reason: "enabled" });
      await startedPromise;
      notifyPluginChange({ pluginId: "A", reason: "disabled" });
      await waitForCondition(() => statusCalls >= 1 && listCalls >= 3);
      await new Promise((r) => setTimeout(r, 10));

      notifyPluginChange({ pluginId: "A", reason: "enabled" });
      await expect(ensureEnabledPlugin("A")).resolves.toBeUndefined();
      release();
      await __flushLoads();

      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);
    } finally {
      release();
      sources.restore();
    }
  });
});
