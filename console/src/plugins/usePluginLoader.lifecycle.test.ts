// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chatExtensions } from "./registry/chatExtensions";
import { routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  fetchFrontendPlugins,
  loadAllPlugins,
  reloadFrontendPlugin,
  reloadPawApp,
  resetPawAppLoaderForTests,
  unloadPluginRuntime,
} from "./usePluginLoader";
import {
  clearPluginSdkDeclarations,
  getPluginSdkDeclaration,
} from "./registry/pluginSdk";
import { installHostSdk } from "./hostSdk/install";
import { installHostExternals } from "./hostExternals";
import { notifyPluginChange } from "../utils/pluginChangeEvents";
import { removePluginAppState } from "../os/osCleanup";

vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

const originalCreateObjectUrl = URL.createObjectURL;
const originalRevokeObjectUrl = URL.revokeObjectURL;

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function plugin(
  id: string,
  type: string,
  entry: string | null = "dist/index.js",
) {
  return {
    id,
    name: id,
    plugin_type: type,
    frontend_entry: entry,
  };
}

let evaluationSequence = 0;

/**
 * Serve the entry bodies the loader builds and record which one actually
 * evaluated. Bodies are filed by byte size, so every body must be unique.
 */
function serveRealSources(): {
  register: (version: string) => string;
  ran: string[];
  restore: () => void;
} {
  const bySize = new Map<number, string>();
  const previous = URL.createObjectURL;
  const ran: string[] = [];
  const runtime = globalThis as typeof globalThis & { __ran?: string[] };
  runtime.__ran = ran;
  let sequence = 0;

  URL.createObjectURL = vi.fn((blob: Blob) => {
    const body = bySize.get(blob.size);
    if (!body) throw new Error(`unrecognised entry body: ${blob.size} bytes`);
    evaluationSequence += 1;
    sequence += 1;
    return `data:text/javascript,${encodeURIComponent(
      body,
    )}//${sequence}-${evaluationSequence}`;
  });

  return {
    register: (version: string) => {
      const base = `globalThis.__registerRoute("A");globalThis.__ran.push(${JSON.stringify(
        version,
      )});export default ${JSON.stringify(version)};`;
      let padded = base;
      while (bySize.has(new Blob([padded]).size)) padded += " ";
      bySize.set(new Blob([padded]).size, padded);
      return padded;
    },
    ran,
    restore: () => {
      URL.createObjectURL = previous;
      delete runtime.__ran;
    },
  };
}

describe("frontend plugin lifecycle teardown", () => {
  beforeEach(async () => {
    await __flushLoads();
    resetPawAppLoaderForTests();
    routeRegistry.__resetForTests();
    harnessRegistry.syncCatalog([]);
    chatExtensions.__resetForTests();
    clearPluginSdkDeclarations();
    (window as unknown as { QwenPaw?: unknown }).QwenPaw = undefined;
    installHostExternals();
    installHostSdk();
    localStorage.removeItem("qwenpaw_auth_token");
    vi.restoreAllMocks();
    vi.mocked(loadHostUiDependencies).mockReset().mockResolvedValue(undefined);
    URL.createObjectURL = vi.fn(
      () => `data:text/javascript,${encodeURIComponent("export default true")}`,
    );
    URL.revokeObjectURL = vi.fn();
    const runtime = globalThis as typeof globalThis & {
      __registerRoute?: (source: string) => void;
    };
    runtime.__registerRoute = (source: string) => {
      routeRegistry.add(source, {
        id: `${source}.page`,
        path: `/apps/${source}`,
        component: () => null,
      });
    };
  });

  afterEach(async () => {
    await __flushLoads();
    URL.createObjectURL = originalCreateObjectUrl;
    URL.revokeObjectURL = originalRevokeObjectUrl;
    delete (globalThis as typeof globalThis & { __registerRoute?: unknown })
      .__registerRoute;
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

    let releaseDependencies!: () => void;
    let dependenciesStarted = false;
    const gate = new Promise<void>((resolve) => {
      releaseDependencies = resolve;
    });
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    while (!dependenciesStarted) await new Promise((r) => setTimeout(r, 0));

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

    let releaseDependencies!: () => void;
    let dependenciesStarted = false;
    const gate = new Promise<void>((resolve) => {
      releaseDependencies = resolve;
    });
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    while (!dependenciesStarted) await new Promise((r) => setTimeout(r, 0));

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

    let releaseDependencies!: () => void;
    let dependenciesStarted = false;
    const gate = new Promise<void>((resolve) => {
      releaseDependencies = resolve;
    });
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    while (!dependenciesStarted) await new Promise((r) => setTimeout(r, 0));

    notifyPluginChange();
    while (lists < 2) await new Promise((r) => setTimeout(r, 0));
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

    let releaseDependencies!: () => void;
    let dependenciesStarted = false;
    const gate = new Promise<void>((resolve) => {
      releaseDependencies = resolve;
    });
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    while (!dependenciesStarted) await new Promise((r) => setTimeout(r, 0));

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

    let releaseOld!: () => void;
    const gate = new Promise<void>((resolve) => {
      releaseOld = resolve;
    });
    vi.mocked(loadHostUiDependencies).mockImplementation(async () => {
      dependencies += 1;
      // Call 1 is the startup load, call 3 the winning reinstall. Call 2 is
      // the previous build, held before its import.
      if (dependencies === 2) await gate;
    });

    await loadAllPlugins();
    expect(sources.ran).toEqual(["1.0.0"]);

    const firstReload = reloadFrontendPlugin("A");
    while (dependencies < 2) await new Promise((r) => setTimeout(r, 0));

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

    let releaseDependencies!: () => void;
    let dependenciesStarted = false;
    const gate = new Promise<void>((resolve) => {
      releaseDependencies = resolve;
    });
    vi.mocked(loadHostUiDependencies).mockImplementationOnce(async () => {
      dependenciesStarted = true;
      await gate;
    });

    const startup = loadAllPlugins();
    while (!dependenciesStarted) await new Promise((r) => setTimeout(r, 0));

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
    while (statuses < 1) await new Promise((r) => setTimeout(r, 0));
    while (lists < 2) await new Promise((r) => setTimeout(r, 0));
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
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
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
    while (!started) await new Promise((r) => setTimeout(r, 0));
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    while (statuses < 1) await new Promise((r) => setTimeout(r, 0));
    while (lists < 2) await new Promise((r) => setTimeout(r, 0));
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
    let releaseEntry!: () => void;
    const entryGate = new Promise<void>((resolve) => {
      releaseEntry = resolve;
    });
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
    while (!started) await new Promise((r) => setTimeout(r, 0));
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    while (statuses < 1) await new Promise((r) => setTimeout(r, 0));
    while (lists < 2) await new Promise((r) => setTimeout(r, 0));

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
    let releaseCatalog!: (value: Response) => void;
    const catalogResponse = new Promise<Response>((resolve) => {
      releaseCatalog = resolve;
    });
    const runtime = globalThis as typeof globalThis & {
      __entryStarted?: () => void;
      __entryGate?: Promise<void>;
    };
    let started = false;
    let releaseEntry!: () => void;
    const entryGate = new Promise<void>((resolve) => {
      releaseEntry = resolve;
    });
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
    while (!started) await new Promise((r) => setTimeout(r, 0));
    const staleCatalog = fetchFrontendPlugins();
    while (lists < 2) await new Promise((r) => setTimeout(r, 0));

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
    let releaseCatalog!: (value: Response) => void;
    const catalogResponse = new Promise<Response>((resolve) => {
      releaseCatalog = resolve;
    });
    let resolveStatus!: (value: Response) => void;
    const statusResponse = new Promise<Response>((resolve) => {
      resolveStatus = resolve;
    });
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
    while (statusCalls < 1) await new Promise((r) => setTimeout(r, 0));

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
    let releaseCatalog!: (value: Response) => void;
    const catalogResponse = new Promise<Response>((resolve) => {
      releaseCatalog = resolve;
    });
    let releaseHarness!: () => void;
    const harnessGate = new Promise<void>((resolve) => {
      releaseHarness = resolve;
    });
    let resolveStatus!: (value: Response) => void;
    const statusResponse = new Promise<Response>((resolve) => {
      resolveStatus = resolve;
    });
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
    let releaseCatalog!: () => void;
    const catalogGate = new Promise<void>((resolve) => {
      releaseCatalog = resolve;
    });
    let resolveFirstStatus!: (value: Response) => void;
    const firstStatus = new Promise<Response>((resolve) => {
      resolveFirstStatus = resolve;
    });
    const runtime = globalThis as typeof globalThis & {
      __entryStarted?: () => void;
      __entryGate?: Promise<void>;
    };
    let started = false;
    let releaseEntry!: () => void;
    const entryGate = new Promise<void>((resolve) => {
      releaseEntry = resolve;
    });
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
    while (!started) await new Promise((r) => setTimeout(r, 0));
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    while (statusCalls < 1) await new Promise((r) => setTimeout(r, 0));
    notifyPluginChange({ pluginId: "A", reason: "disabled" });
    while (statusCalls < 2) await new Promise((r) => setTimeout(r, 0));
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
    let resolveFirstStatus!: (value: Response) => void;
    const firstStatus = new Promise<Response>((resolve) => {
      resolveFirstStatus = resolve;
    });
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
    while (statusCalls < 1) await new Promise((r) => setTimeout(r, 0));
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
});
