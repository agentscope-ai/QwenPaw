// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chatExtensions } from "./registry/chatExtensions";
import { menuRegistry, routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  checkPawAppFrontend,
  ensureEnabledPlugin,
  ensureFrontendPlugin,
  fetchFrontendPlugins,
  loadAllPlugins,
  loadPawApp,
  reloadFrontendPlugin,
  reloadPawApp,
  resetPawAppLoaderForTests,
  unloadPluginRuntime,
} from "./usePluginLoader";
import { wrapPluginEntrySource } from "./pluginEntryScope";
import {
  clearPluginSdkDeclarations,
  getPluginSdkDeclaration,
} from "./registry/pluginSdk";
import { installHostSdk } from "./hostSdk/install";
import { installHostExternals, pluginSystem } from "./hostExternals";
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
 * Serve arbitrary entry bodies through the loader's Blob URL path. Each body
 * must be unique because the fake URL factory identifies it by byte length.
 */
function serveEntrySources(): {
  register: (source: string) => string;
  restore: () => void;
} {
  const bySize = new Map<number, string>();
  const previous = URL.createObjectURL;
  let sequence = 0;

  URL.createObjectURL = vi.fn((blob: Blob) => {
    const body = bySize.get(blob.size);
    if (!body) throw new Error(`unrecognised entry body: ${blob.size} bytes`);
    sequence += 1;
    return `data:text/javascript,${encodeURIComponent(body)}//${sequence}`;
  });

  return {
    register: (source: string) => {
      let padded = source;
      let wrapped = wrapPluginEntrySource(padded);
      while (bySize.has(new Blob([wrapped]).size)) {
        padded += " ";
        wrapped = wrapPluginEntrySource(padded);
      }
      bySize.set(new Blob([wrapped]).size, wrapped);
      return padded;
    },
    restore: () => {
      URL.createObjectURL = previous;
    },
  };
}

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
      let wrapped = wrapPluginEntrySource(padded);
      while (bySize.has(new Blob([wrapped]).size)) {
        padded += " ";
        wrapped = wrapPluginEntrySource(padded);
      }
      bySize.set(new Blob([wrapped]).size, wrapped);
      return padded;
    },
    ran,
    restore: () => {
      URL.createObjectURL = previous;
      delete runtime.__ran;
    },
  };
}

function serveRawEntrySources(): {
  register: (source: string) => string;
  restore: () => void;
} {
  const bySize = new Map<number, string>();
  const previous = URL.createObjectURL;
  URL.createObjectURL = vi.fn((blob: Blob) => {
    const body = bySize.get(blob.size);
    if (!body) throw new Error(`unrecognised entry body: ${blob.size} bytes`);
    evaluationSequence += 1;
    return `data:text/javascript,${encodeURIComponent(
      body,
    )}//${evaluationSequence}`;
  });
  return {
    register: (source: string) => {
      let padded = source;
      let wrapped = wrapPluginEntrySource(padded);
      while (bySize.has(new Blob([wrapped]).size)) {
        padded += " ";
        wrapped = wrapPluginEntrySource(padded);
      }
      bySize.set(new Blob([wrapped]).size, wrapped);
      return padded;
    },
    restore: () => {
      URL.createObjectURL = previous;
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
    let releaseCatalog!: (value: Response) => void;
    const catalogGate = new Promise<Response>((resolve) => {
      releaseCatalog = resolve;
    });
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
    while (lists < 2) await new Promise((r) => setTimeout(r, 0));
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
    while (
      lists < 2 ||
      routeRegistry.snapshot().some((row) => row.path === "/apps/A")
    ) {
      await new Promise((r) => setTimeout(r, 0));
    }
    await __flushLoads();

    catalog = installed;
    notifyPluginChange({ pluginId: "A", reason: "enabled" });
    while (!routeRegistry.snapshot().some((row) => row.path === "/apps/A")) {
      await new Promise((r) => setTimeout(r, 0));
    }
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
    while (sources.ran.length < 2) await new Promise((r) => setTimeout(r, 0));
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
    while (sources.ran.length < 2) await new Promise((r) => setTimeout(r, 0));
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

  it("prevents a superseded module from overwriting the new theme after evaluation resumes", async () => {
    const installed = [
      {
        ...plugin("A", "frontend", "dist/index.js"),
        enabled: true,
        status: "active",
        version: "1.0.0",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
      __newRan?: number;
    };
    let oldStarted = false;
    let releaseOld!: () => void;
    const oldGate = new Promise<void>((resolve) => {
      releaseOld = resolve;
    });
    runtime.__oldStarted = () => {
      oldStarted = true;
    };
    runtime.__oldGate = oldGate;
    const oldSource = `
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      export default "old";
    `;
    const newSource = `
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
      globalThis.__newRan = (globalThis.__newRan ?? 0) + 1;
      export default "new";
    `;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(fileFetches === 1 ? oldSource : newSource, {
          status: 200,
        });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    const previousCreateObjectUrl = URL.createObjectURL;
    let blobCount = 0;
    URL.createObjectURL = vi.fn(() => {
      blobCount += 1;
      const source = blobCount === 1 ? oldSource : newSource;
      return `data:text/javascript,${encodeURIComponent(source)}//${blobCount}`;
    });

    try {
      const startup = loadAllPlugins();
      while (!oldStarted) await new Promise((r) => setTimeout(r, 0));
      await reloadFrontendPlugin("A");
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      expect(runtime.__newRan).toBe(1);

      releaseOld();
      await startup;
      await __flushLoads();

      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      expect(runtime.__newRan).toBe(1);
    } finally {
      URL.createObjectURL = previousCreateObjectUrl;
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
      delete runtime.__newRan;
    }
  });

  it("prevents a superseded module using the official getHost path from overwriting the new theme", async () => {
    const installed = [
      {
        ...plugin("A", "frontend", "dist/index.js"),
        enabled: true,
        status: "active",
        version: "1.0.0",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
      __newRan?: number;
    };
    let oldStarted = false;
    let releaseOld!: () => void;
    const oldGate = new Promise<void>((resolve) => {
      releaseOld = resolve;
    });
    runtime.__oldStarted = () => {
      oldStarted = true;
    };
    runtime.__oldGate = oldGate;
    const oldSource = `
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      const host = globalThis.window?.QwenPaw;
      host.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      export default "old";
    `;
    const newSource = `
      globalThis.window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
      globalThis.__newRan = (globalThis.__newRan ?? 0) + 1;
      export default "new";
    `;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(fileFetches === 1 ? oldSource : newSource, {
          status: 200,
        });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    const previousCreateObjectUrl = URL.createObjectURL;
    let blobCount = 0;
    URL.createObjectURL = vi.fn(() => {
      blobCount += 1;
      const source = blobCount === 1 ? oldSource : newSource;
      return `data:text/javascript,${encodeURIComponent(source)}//${blobCount}`;
    });

    try {
      const startup = loadAllPlugins();
      while (!oldStarted) await new Promise((r) => setTimeout(r, 0));
      await reloadFrontendPlugin("A");
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      expect(runtime.__newRan).toBe(1);

      releaseOld();
      await startup;
      await __flushLoads();

      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      expect(runtime.__newRan).toBe(1);
    } finally {
      URL.createObjectURL = previousCreateObjectUrl;
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
      delete runtime.__newRan;
    }
  });

  it("keeps browser natives and a module-local window binding working inside an entry", async () => {
    const sources = serveEntrySources();
    const runtime = globalThis as typeof globalThis & {
      __nativeResult?: {
        hasStatic: boolean;
        isArray: boolean;
        hasHost: boolean;
        url: string;
      };
    };
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const source = `
      const window = globalThis.window;
      const parsed = new window.URL("https://example.com/a");
      globalThis.__nativeResult = {
        hasStatic: typeof window.URL.createObjectURL === "function",
        isArray: window.Array.isArray([1, 2]),
        hasHost: Boolean(window.QwenPaw),
        url: parsed.hostname,
      };
      export default "native";
    `;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register(source), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      expect(runtime.__nativeResult).toEqual({
        hasStatic: true,
        isArray: true,
        hasHost: true,
        url: "example.com",
      });
    } finally {
      sources.restore();
      delete runtime.__nativeResult;
    }
  });

  it("lets a live plugin update its theme after a reload fails before teardown", async () => {
    const sources = serveEntrySources();
    const runtime = globalThis as typeof globalThis & {
      __oldUpdate?: () => void;
    };
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const oldSource = `
      globalThis.window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__oldUpdate = () => {
        globalThis.window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#bbbbbb", dark: "#bbbbbb" },
        });
      };
      export default "old";
    `;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(oldSource), { status: 200 });
        return new Response("boom", { status: 500 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#aaaaaa",
        dark: "#aaaaaa",
      });

      await expect(reloadFrontendPlugin("A")).rejects.toThrow(/HTTP 500/);
      runtime.__oldUpdate?.();

      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
    } finally {
      sources.restore();
      delete runtime.__oldUpdate;
    }
  });

  it("loads both plugins when concurrent enable notices produce overlapping catalogs", async () => {
    const sources = serveEntrySources();
    const pluginA = {
      ...plugin("A", "frontend"),
      enabled: true,
      status: "active",
    };
    const pluginB = {
      ...plugin("B", "frontend"),
      enabled: true,
      status: "active",
    };
    let listCalls = 0;
    let releaseFirst!: (value: Response) => void;
    let releaseSecond!: (value: Response) => void;
    const firstCatalog = new Promise<Response>((resolve) => {
      releaseFirst = resolve;
    });
    const secondCatalog = new Promise<Response>((resolve) => {
      releaseSecond = resolve;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        const id = url.includes("/frontend_plugin/A/") ? "A" : "B";
        const body = `globalThis.__registerRoute(${JSON.stringify(
          id,
        )});export default ${JSON.stringify(id)};`;
        return new Response(sources.register(body), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse([]);
        if (listCalls === 2) return firstCatalog;
        if (listCalls === 3) return secondCatalog;
        return jsonResponse([pluginA, pluginB]);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      expect(listCalls).toBe(1);

      notifyPluginChange({ pluginId: "A", reason: "enabled" });
      while (listCalls < 2) await new Promise((r) => setTimeout(r, 0));
      notifyPluginChange({ pluginId: "B", reason: "enabled" });
      while (listCalls < 3) await new Promise((r) => setTimeout(r, 0));

      // The stale list lands first; its caller must not read `latestRecords`
      // until the request that superseded it has also settled.
      releaseFirst(jsonResponse([pluginA, pluginB]));
      await new Promise((r) => setTimeout(r, 0));
      releaseSecond(jsonResponse([pluginA, pluginB]));

      const deadline = Date.now() + 2000;
      while (
        Date.now() < deadline &&
        !["/apps/A", "/apps/B"].every((path) =>
          routeRegistry.snapshot().some((row) => row.path === path),
        )
      ) {
        await new Promise((r) => setTimeout(r, 0));
      }
      await __flushLoads();

      expect(
        routeRegistry
          .snapshot()
          .map((row) => row.path)
          .sort(),
      ).toEqual(expect.arrayContaining(["/apps/A", "/apps/B"]));
    } finally {
      sources.restore();
    }
  });

  it("evaluates an enabled plugin only once when the local page and change notice both load it", async () => {
    const sources = serveEntrySources();
    const runtime = globalThis as typeof globalThis & { __enableRuns?: number };
    runtime.__enableRuns = 0;
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    let listCalls = 0;
    const body = `globalThis.__registerRoute("A");globalThis.__enableRuns = (globalThis.__enableRuns ?? 0) + 1;export default "A";`;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register(body), { status: 200 });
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
      notifyPluginChange({ pluginId: "A", reason: "enabled" });
      await ensureEnabledPlugin("A");
      await __flushLoads();

      expect(runtime.__enableRuns).toBe(1);
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
    } finally {
      sources.restore();
      delete runtime.__enableRuns;
    }
  });

  it("keeps entry-local window injection when comments or nested scopes mention it", async () => {
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        version: "1.0.0",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
      __newRan?: number;
    };
    let oldStarted = false;
    let releaseOld!: () => void;
    const oldGate = new Promise<void>((resolve) => {
      releaseOld = resolve;
    });
    runtime.__oldStarted = () => {
      oldStarted = true;
    };
    runtime.__oldGate = oldGate;
    const oldSource = `
      // const window = globalThis.window;
      function makeLocalWindow() {
        const window = { QwenPaw: null };
        return window;
      }
      void makeLocalWindow();
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      export default "old";
    `;
    const newSource = `
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
      globalThis.__newRan = (globalThis.__newRan ?? 0) + 1;
      export default "new";
    `;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(fileFetches === 1 ? oldSource : newSource, {
          status: 200,
        });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });
    const previousCreateObjectUrl = URL.createObjectURL;
    let blobs = 0;
    URL.createObjectURL = vi.fn(() => {
      blobs += 1;
      evaluationSequence += 1;
      const source = blobs === 1 ? oldSource : newSource;
      return `data:text/javascript,${encodeURIComponent(
        source,
      )}//${blobs}-${evaluationSequence}`;
    });

    try {
      const startup = loadAllPlugins();
      while (!oldStarted) await new Promise((r) => setTimeout(r, 0));
      await reloadFrontendPlugin("A");
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      releaseOld();
      await startup;
      await __flushLoads();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
    } finally {
      releaseOld();
      URL.createObjectURL = previousCreateObjectUrl;
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
      delete runtime.__newRan;
    }
  });

  it("accepts a top-level destructuring declaration of window", async () => {
    const sources = serveEntrySources();
    const runtime = globalThis as typeof globalThis & {
      __destructuredWindow?: boolean;
    };
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const source = `
      const { window } = globalThis;
      globalThis.__destructuredWindow = Boolean(window.QwenPaw);
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
      export default "destructured";
    `;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register(source), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const summary = await loadAllPlugins();
      expect(summary.failed).toEqual([]);
      expect(runtime.__destructuredWindow).toBe(true);
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
    } finally {
      sources.restore();
      delete runtime.__destructuredWindow;
    }
  });

  it("does not read a module-shadowed document in the scope prelude", async () => {
    const sources = serveEntrySources();
    const runtime = globalThis as typeof globalThis & { __docOk?: boolean };
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const source = `
      const document = window.document;
      globalThis.__docOk = document === window.document;
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
      export default "document";
    `;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register(source), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const summary = await loadAllPlugins();
      expect(summary.failed).toEqual([]);
      expect(runtime.__docOk).toBe(true);
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
    } finally {
      sources.restore();
      delete runtime.__docOk;
    }
  });

  it("joins a startup entry load when an enabled notice arrives mid-fetch", async () => {
    const sources = serveEntrySources();
    const runtime = globalThis as typeof globalThis & {
      __startupRuns?: number;
    };
    runtime.__startupRuns = 0;
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    const body = `globalThis.__registerRoute("A");globalThis.__startupRuns = (globalThis.__startupRuns ?? 0) + 1;export default "A";`;
    let fileFetches = 0;
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1) {
          started();
          await gate;
        }
        return new Response(sources.register(body), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const startup = loadAllPlugins();
      await startedPromise;
      notifyPluginChange({ pluginId: "A", reason: "enabled" });
      await new Promise((r) => setTimeout(r, 20));
      expect(fileFetches).toBe(1);
      release();
      await startup;
      await __flushLoads();
      expect(runtime.__startupRuns).toBe(1);
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
    } finally {
      release();
      sources.restore();
      delete runtime.__startupRuns;
    }
  });

  it("starts a fresh load after enable, disable and re-enable while the first entry is pending", async () => {
    const sources = serveEntrySources();
    const runtime = globalThis as typeof globalThis & {
      __reenableRuns?: number;
    };
    runtime.__reenableRuns = 0;
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const body = `globalThis.__registerRoute("A");globalThis.__reenableRuns = (globalThis.__reenableRuns ?? 0) + 1;window.QwenPaw.chat.theme.overrideTokens("A", { accent: { light: "#bbbbbb", dark: "#bbbbbb" } });export default "A";`;
    let listCalls = 0;
    let statusCalls = 0;
    let fileFetches = 0;
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1) {
          started();
          await gate;
        }
        return new Response(sources.register(body), { status: 200 });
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
      while (statusCalls < 1 || listCalls < 3)
        await new Promise((r) => setTimeout(r, 0));
      await new Promise((r) => setTimeout(r, 10));

      notifyPluginChange({ pluginId: "A", reason: "enabled" });
      const ensure = ensureEnabledPlugin("A");
      await new Promise((r) => setTimeout(r, 20));
      release();
      await expect(ensure).resolves.toBeUndefined();
      await __flushLoads();

      expect(runtime.__reenableRuns).toBe(1);
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
    } finally {
      release();
      sources.restore();
      delete runtime.__reenableRuns;
    }
  });

  it("ensures a harness frontend on enable without a superseding forced reload", async () => {
    const sources = serveEntrySources();
    const runtime = globalThis as typeof globalThis & {
      __harnessRuns?: number;
    };
    runtime.__harnessRuns = 0;
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        harnesses: ["h"],
      },
    ];
    const harnessRow = {
      id: "h",
      label: "Harness",
      plugin_id: "A",
      status: "available",
      capabilities: {},
      config_fields: [],
    };
    const body = `globalThis.__harnessRuns = (globalThis.__harnessRuns ?? 0) + 1;
      window.QwenPaw.harnesses.register("A", {
        backendId: "h",
        SettingsComponent: () => null,
      });
      export default "A";`;
    let listCalls = 0;
    let fileFetches = 0;
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1) {
          started();
          await gate;
        }
        return new Response(sources.register(body), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls === 1 ? [] : installed);
      }
      if (url.includes("/agents/backends")) {
        return jsonResponse({ backends: [harnessRow] });
      }
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      notifyPluginChange({ pluginId: "A", reason: "enabled" });
      const ensure = ensureEnabledPlugin("A");
      await startedPromise;
      await new Promise((r) => setTimeout(r, 20));
      release();
      await expect(ensure).resolves.toBeUndefined();
      await __flushLoads();

      expect(runtime.__harnessRuns).toBe(1);
      expect(harnessRegistry.getSettings("h")).toBeTruthy();
    } finally {
      release();
      sources.restore();
      delete runtime.__harnessRuns;
    }
  });

  it("keeps a newer runtime when a superseded forced reload throws after its await", async () => {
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
    const runtime = globalThis as typeof globalThis & {
      __oldStarted3?: () => void;
      __oldGate3?: Promise<void>;
    };
    let oldStarted = false;
    let releaseOld!: () => void;
    const oldGate = new Promise<void>((resolve) => {
      releaseOld = resolve;
    });
    runtime.__oldStarted3 = () => {
      oldStarted = true;
    };
    runtime.__oldGate3 = oldGate;
    const initialSource = `globalThis.__registerRoute("A");window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#111111",dark:"#111111"}});export default "initial";`;
    const oldSource = `
      globalThis.__oldStarted3();
      await globalThis.__oldGate3;
      throw new Error("late old failure");
    `;
    const newSource = `globalThis.__registerRoute("A");window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});export default "new";`;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1) {
          return new Response(sources.register(initialSource), { status: 200 });
        }
        if (fileFetches === 2) {
          return new Response(sources.register(oldSource), { status: 200 });
        }
        return new Response(sources.register(newSource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      const firstReload = reloadFrontendPlugin("A");
      while (!oldStarted) await new Promise((r) => setTimeout(r, 0));
      await expect(reloadFrontendPlugin("A")).resolves.toBe(true);
      releaseOld();
      await expect(firstReload).rejects.toThrow(/late old failure/);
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
      releaseOld();
      sources.restore();
      delete runtime.__oldStarted3;
      delete runtime.__oldGate3;
    }
  });

  it("keeps a newer runtime when a superseded initial load answers HTTP 500", async () => {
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
    let fileFetches = 0;
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1) {
          started();
          await gate;
          return new Response("old request failed", { status: 500 });
        }
        return new Response(sources.register(newSource), { status: 200 });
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
      const oldEnsure = ensureEnabledPlugin("A");
      await startedPromise;
      await expect(reloadFrontendPlugin("A")).resolves.toBe(true);
      release();
      await expect(oldEnsure).rejects.toThrow(/500/);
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

  it("rolls back a forced reload when the next reload fails before takeover", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
    };
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    runtime.__oldStarted = started;
    runtime.__oldGate = gate;
    const initialSource = `globalThis.__registerRoute("A");export default "initial";`;
    const oldSource = `
      globalThis.__registerRoute("A");
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      throw new Error("old reload failed");
    `;
    const retrySource = `globalThis.__registerRoute("A");window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});export default "retry";`;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(initialSource), { status: 200 });
        if (fileFetches === 2)
          return new Response(sources.register(oldSource), { status: 200 });
        return new Response(sources.register(retrySource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 3)
          return new Response("catalog unavailable", { status: 500 });
        return jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      const oldReload = reloadPawApp("A");
      await startedPromise;
      await expect(reloadPawApp("A")).rejects.toThrow();
      release();
      await expect(oldReload).rejects.toThrow(/old reload failed/);
      await __flushLoads();

      expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
        "/apps/A",
      );
      expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();

      await expect(loadPawApp("A")).resolves.toBeUndefined();
      await __flushLoads();
      expect(fileFetches).toBeGreaterThanOrEqual(3);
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
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
    }
  });

  it("rolls back an initial load when the next reload fails before takeover", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
    };
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    runtime.__oldStarted = () => started?.();
    runtime.__oldGate = gate;
    const oldSource = `
      globalThis.__registerRoute("A");
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      throw new Error("old initial load failed");
    `;
    const retrySource = `globalThis.__registerRoute("A");window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});export default "retry";`;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(oldSource), { status: 200 });
        return new Response(sources.register(retrySource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse([]);
        if (listCalls === 3)
          return new Response("catalog unavailable", { status: 500 });
        return jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      const oldLoad = ensureEnabledPlugin("A");
      await startedPromise;
      await expect(reloadPawApp("A")).rejects.toThrow();
      release();
      await expect(oldLoad).rejects.toThrow(/old initial load failed/);
      await __flushLoads();

      expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
        "/apps/A",
      );
      expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();

      await expect(loadPawApp("A")).resolves.toBeUndefined();
      await __flushLoads();
      expect(fileFetches).toBeGreaterThanOrEqual(2);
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
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
    }
  });

  it("keeps a running plugin's declaration when the new entry drops it and fails to parse", async () => {
    const sources = serveRawEntrySources();
    const runtime = globalThis as typeof globalThis & {
      __oldUpdate?: () => void;
    };
    const oldRecord = {
      ...plugin("A", "frontend"),
      enabled: true,
      status: "active",
      sdk_version: "1.2.0",
      sdk_capabilities: ["themeTokens"],
    };
    const newRecord = {
      ...plugin("A", "frontend"),
      enabled: true,
      status: "active",
    };
    const oldSource = `
      globalThis.__registerRoute("A");
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__oldUpdate = () => {
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#bbbbbb", dark: "#bbbbbb" },
        });
      };
      export default "old";
    `;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(oldSource), { status: 200 });
        return new Response("const broken = ;", { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls === 1 ? [oldRecord] : [newRecord]);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#aaaaaa",
        dark: "#aaaaaa",
      });
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);

      await expect(ensureFrontendPlugin("A")).rejects.toThrow();
      await __flushLoads();

      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);
      runtime.__oldUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
    } finally {
      sources.restore();
      delete runtime.__oldUpdate;
    }
  });

  it("keeps a running plugin without a declaration when the new entry adds one and fails to parse", async () => {
    const sources = serveRawEntrySources();
    const oldRecord = {
      ...plugin("A", "frontend"),
      enabled: true,
      status: "active",
    };
    const newRecord = {
      ...plugin("A", "frontend"),
      enabled: true,
      status: "active",
      sdk_version: "1.2.0",
      sdk_capabilities: ["themeTokens"],
    };
    const oldSource = `globalThis.__registerRoute("A");export default "old";`;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(oldSource), { status: 200 });
        return new Response("export default ;", { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls === 1 ? [oldRecord] : [newRecord]);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();

      await expect(ensureFrontendPlugin("A")).rejects.toThrow();
      await __flushLoads();

      expect(getPluginSdkDeclaration("A")).toBeUndefined();
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
    } finally {
      sources.restore();
    }
  });

  it("rolls back a superseded first load when a newer reload fails before replacing it", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
    };
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    runtime.__oldStarted = started;
    runtime.__oldGate = gate;
    const oldSource = `
      globalThis.__registerRoute("A");
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      export default "old finished";
    `;
    const retrySource = `globalThis.__registerRoute("A");window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});export default "retry";`;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(oldSource), { status: 200 });
        if (fileFetches === 2)
          return new Response("entry unavailable", { status: 500 });
        return new Response(sources.register(retrySource), { status: 200 });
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
      const oldLoad = ensureEnabledPlugin("A");
      await startedPromise;
      await expect(reloadPawApp("A")).rejects.toThrow(/HTTP 500/);
      release();
      await expect(oldLoad).rejects.toThrow(/superseded/i);
      await __flushLoads();

      expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
        "/apps/A",
      );
      expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();

      await expect(loadPawApp("A")).resolves.toBeUndefined();
      await __flushLoads();
      expect(fileFetches).toBeGreaterThanOrEqual(3);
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
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
    }
  });

  it("starts a normal retry while the superseded entry still owns a half-built route", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
    };
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    runtime.__oldStarted = started;
    runtime.__oldGate = gate;
    const oldSource = `
      globalThis.__registerRoute("A");
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      throw new Error("old late failure");
    `;
    const retrySource = `globalThis.__registerRoute("A");window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});export default "retry";`;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(oldSource), { status: 200 });
        if (fileFetches === 2)
          return new Response("entry unavailable", { status: 500 });
        return new Response(sources.register(retrySource), { status: 200 });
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
      const oldLoad = ensureEnabledPlugin("A");
      await startedPromise;
      await expect(reloadPawApp("A")).rejects.toThrow(/HTTP 500/);
      await expect(loadPawApp("A")).resolves.toBeUndefined();
      await __flushLoads();

      expect(fileFetches).toBeGreaterThanOrEqual(3);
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

      release();
      await expect(oldLoad).rejects.toThrow(/old late failure/);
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
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
    }
  });

  it("keeps a newer runtime when the superseded entry finishes normally", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
    };
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    runtime.__oldStarted = started;
    runtime.__oldGate = gate;
    const oldSource = `
      globalThis.__registerRoute("A");
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      export default "old finished";
    `;
    const newSource = `globalThis.__registerRoute("A");window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});export default "new";`;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(oldSource), { status: 200 });
        return new Response(sources.register(newSource), { status: 200 });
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
      const oldLoad = ensureEnabledPlugin("A");
      await startedPromise;
      await expect(reloadPawApp("A")).resolves.toBeUndefined();
      await __flushLoads();
      release();
      await expect(oldLoad).rejects.toThrow(/superseded/i);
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
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
    }
  });

  it.each([
    "entry-http-500",
    "dependency-load",
    "syntax-error",
    "blob-url",
    "entry-throw",
  ] as const)(
    "withdraws a catalog-seeded SDK declaration when the first load fails at %s",
    async (mode) => {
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
      const normalSource = `globalThis.__registerRoute("A");export default "ok";`;
      const throwingSource = `globalThis.__registerRoute("A");throw new Error("entry execution failed");`;
      const source = mode === "entry-throw" ? throwingSource : normalSource;
      const registered =
        mode === "syntax-error" ? undefined : sources.register(source);
      if (mode === "dependency-load") {
        vi.mocked(loadHostUiDependencies).mockRejectedValueOnce(
          new Error("UI dependencies failed"),
        );
      }
      if (mode === "blob-url") {
        URL.createObjectURL = vi.fn(() => {
          throw new Error("blob URL failed");
        });
      }
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        if (url.includes("/files/")) {
          if (mode === "entry-http-500")
            return new Response("entry unavailable", { status: 500 });
          if (mode === "syntax-error")
            return new Response("const broken = ;", { status: 200 });
          return new Response(registered, { status: 200 });
        }
        if (url.includes("/frontend_plugin")) return jsonResponse(installed);
        if (url.includes("/agents/backends"))
          return jsonResponse({ backends: [] });
        return new Response("export default true", { status: 200 });
      });

      try {
        await expect(ensureEnabledPlugin("A")).rejects.toThrow();
        await __flushLoads();

        expect(getPluginSdkDeclaration("A")).toBeUndefined();
        expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
          "/apps/A",
        );
        expect(() =>
          window.QwenPaw.chat!.theme.overrideTokens("A", {
            accent: { light: "#aaaaaa", dark: "#aaaaaa" },
          }),
        ).toThrow(/declares no SDK/);
      } finally {
        sources.restore();
      }
    },
  );

  it.each(["entry-http-500", "syntax-error"] as const)(
    "does not revive an old failed entry's callback when a retry fails at %s",
    async (mode) => {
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
      const runtime = globalThis as typeof globalThis & {
        __oldUpdate?: () => void;
      };
      const oldSource = `
        globalThis.__registerRoute("A");
        globalThis.__oldUpdate = () => {
          window.QwenPaw.chat.theme.overrideTokens("A", {
            accent: { light: "#aaaaaa", dark: "#aaaaaa" },
          });
        };
        throw new Error("initial entry failed");
      `;
      let fileFetches = 0;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        if (url.includes("/files/")) {
          fileFetches += 1;
          if (fileFetches === 1)
            return new Response(sources.register(oldSource), { status: 200 });
          if (mode === "entry-http-500")
            return new Response("entry unavailable", { status: 500 });
          return new Response("const broken = ;", { status: 200 });
        }
        if (url.includes("/frontend_plugin")) return jsonResponse(installed);
        if (url.includes("/agents/backends"))
          return jsonResponse({ backends: [] });
        return new Response("export default true", { status: 200 });
      });

      try {
        await expect(ensureEnabledPlugin("A")).rejects.toThrow(
          /initial entry failed/,
        );
        await __flushLoads();
        expect(getPluginSdkDeclaration("A")).toBeUndefined();
        expect(() => runtime.__oldUpdate?.()).not.toThrow();
        expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();

        await expect(ensureFrontendPlugin("A")).rejects.toThrow();
        await __flushLoads();
        expect(getPluginSdkDeclaration("A")).toBeUndefined();
        expect(() => runtime.__oldUpdate?.()).not.toThrow();
        expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
      } finally {
        sources.restore();
        delete runtime.__oldUpdate;
      }
    },
  );

  it("keeps a failed entry's callback disabled while an ordinary retry is pending and after it succeeds", async () => {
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
    const runtime = globalThis as typeof globalThis & {
      __oldUpdate?: () => void;
    };
    const oldSource = `
      globalThis.__oldUpdate = () => {
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#aaaaaa", dark: "#aaaaaa" },
        });
      };
      throw new Error("initial entry failed");
    `;
    const retrySource = `window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});export default "retry";`;
    let fileFetches = 0;
    let retryFileStarted!: () => void;
    const retryFileStartedPromise = new Promise<void>((resolve) => {
      retryFileStarted = resolve;
    });
    let releaseRetry!: (response: Response) => void;
    const retryResponse = new Promise<Response>((resolve) => {
      releaseRetry = resolve;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(oldSource), { status: 200 });
        retryFileStarted();
        return retryResponse;
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let retry: Promise<void> | undefined;
    try {
      await expect(ensureEnabledPlugin("A")).rejects.toThrow(
        /initial entry failed/,
      );
      await __flushLoads();

      retry = ensureEnabledPlugin("A");
      await retryFileStartedPromise;
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);

      runtime.__oldUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();

      releaseRetry(
        new Response(sources.register(retrySource), { status: 200 }),
      );
      await expect(retry).resolves.toBeUndefined();
      await __flushLoads();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });

      runtime.__oldUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
    } finally {
      releaseRetry(new Response("late", { status: 500 }));
      await retry?.catch(() => undefined);
      sources.restore();
      delete runtime.__oldUpdate;
    }
  });

  it("keeps a newer runtime when a superseded entry finishes after the catalog omits the plugin", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
    };
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    runtime.__oldStarted = started;
    runtime.__oldGate = gate;
    const oldSource = `
      globalThis.__registerRoute("A");
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      export default "old";
    `;
    const newSource = `globalThis.__registerRoute("A");window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});export default "new";`;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(
          sources.register(fileFetches === 1 ? oldSource : newSource),
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls <= 2 ? installed : []);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const oldLoad = ensureEnabledPlugin("A");
      await startedPromise;
      await expect(reloadPawApp("A")).resolves.toBeUndefined();
      await fetchFrontendPlugins();
      await __flushLoads();

      release();
      await expect(oldLoad).rejects.toThrow(/superseded/i);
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
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
    }
  });

  it("does not let a superseded entry clean up a newer entry that is still importing", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldStarted?: () => void;
      __oldGate?: Promise<void>;
      __newStarted?: () => void;
      __newGate?: Promise<void>;
    };
    let oldStarted!: () => void;
    const oldStartedPromise = new Promise<void>((resolve) => {
      oldStarted = resolve;
    });
    let releaseOld!: () => void;
    const oldGate = new Promise<void>((resolve) => {
      releaseOld = resolve;
    });
    let newStarted!: () => void;
    const newStartedPromise = new Promise<void>((resolve) => {
      newStarted = resolve;
    });
    let releaseNew!: () => void;
    const newGate = new Promise<void>((resolve) => {
      releaseNew = resolve;
    });
    runtime.__oldStarted = oldStarted;
    runtime.__oldGate = oldGate;
    runtime.__newStarted = newStarted;
    runtime.__newGate = newGate;
    const oldSource = `
      globalThis.__registerRoute("A");
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__oldStarted();
      await globalThis.__oldGate;
      export default "old";
    `;
    const newSource = `
      globalThis.__newStarted();
      await globalThis.__newGate;
      globalThis.__registerRoute("A");
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
      export default "new";
    `;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(
          sources.register(fileFetches === 1 ? oldSource : newSource),
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls <= 2 ? installed : []);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const oldLoad = ensureEnabledPlugin("A");
      await oldStartedPromise;
      const reload = reloadPawApp("A");
      await newStartedPromise;
      await fetchFrontendPlugins();

      releaseOld();
      await expect(oldLoad).rejects.toThrow(/superseded/i);
      releaseNew();
      await expect(reload).resolves.toBeUndefined();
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
      releaseOld();
      releaseNew();
      sources.restore();
      delete runtime.__oldStarted;
      delete runtime.__oldGate;
      delete runtime.__newStarted;
      delete runtime.__newGate;
    }
  });

  it.each(["sync-throw", "async-throw"] as const)(
    "rolls back routes and theme when a startup entry fails after registering: %s",
    async (mode) => {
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
      const failure =
        mode === "sync-throw"
          ? 'throw new Error("startup entry failed");'
          : 'await Promise.resolve(); throw new Error("startup entry failed");';
      const source = `
        globalThis.__registerRoute("A");
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#aaaaaa", dark: "#aaaaaa" },
        });
        ${failure}
      `;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        if (url.includes("/files/"))
          return new Response(sources.register(source), { status: 200 });
        if (url.includes("/frontend_plugin")) return jsonResponse(installed);
        if (url.includes("/agents/backends"))
          return jsonResponse({ backends: [] });
        return new Response("export default true", { status: 200 });
      });

      try {
        const summary = await loadAllPlugins();
        await __flushLoads();

        expect(summary.failed).toHaveLength(1);
        expect(summary.failed[0]).toContain("startup entry failed");
        expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
          "/apps/A",
        );
        expect(chatExtensions.getThemeTokenSnapshot().accent).toBeUndefined();
        expect(getPluginSdkDeclaration("A")).toBeUndefined();
      } finally {
        sources.restore();
      }
    },
  );

  it.each(["entry-http-500", "syntax-error"] as const)(
    "withdraws the startup snapshot's seeded declaration when a joined request fails: %s",
    async (mode) => {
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
      let listCalls = 0;
      let fileFetches = 0;
      let fileStarted!: () => void;
      const fileStartedPromise = new Promise<void>((resolve) => {
        fileStarted = resolve;
      });
      let releaseFile!: (response: Response) => void;
      const fileResponse = new Promise<Response>((resolve) => {
        releaseFile = resolve;
      });
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        if (url.includes("/files/")) {
          fileFetches += 1;
          if (fileFetches === 1) {
            fileStarted();
            return fileResponse;
          }
          return new Response("unexpected retry", { status: 200 });
        }
        if (url.includes("/frontend_plugin")) {
          listCalls += 1;
          return jsonResponse(installed);
        }
        if (url.includes("/agents/backends"))
          return jsonResponse({ backends: [] });
        return new Response("export default true", { status: 200 });
      });

      try {
        const ordinary = ensureEnabledPlugin("A");
        await fileStartedPromise;
        const startup = loadAllPlugins();
        await vi.waitFor(() => expect(listCalls).toBeGreaterThanOrEqual(2));
        await new Promise((resolve) => setTimeout(resolve, 10));

        releaseFile(
          mode === "entry-http-500"
            ? new Response("entry unavailable", { status: 500 })
            : new Response("const broken = ;", { status: 200 }),
        );
        await expect(ordinary).rejects.toThrow();
        const summary = await startup;
        await __flushLoads();

        expect(summary.failed).toHaveLength(1);
        expect(getPluginSdkDeclaration("A")).toBeUndefined();
        expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
          "/apps/A",
        );
      } finally {
        releaseFile(new Response("late", { status: 500 }));
        sources.restore();
      }
    },
  );

  it("keeps a healthy entry's SDK updates usable during and after an ordinary re-execution", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldUpdate?: () => void;
    };
    let secondStarted!: () => void;
    const secondStartedPromise = new Promise<void>((resolve) => {
      secondStarted = resolve;
    });
    let releaseSecond!: (response: Response) => void;
    const secondResponse = new Promise<Response>((resolve) => {
      releaseSecond = resolve;
    });
    const firstSource = `
      window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
      globalThis.__oldUpdate = () => {
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#cccccc", dark: "#cccccc" },
        });
      };
    `;
    const secondSource = `
      window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
      window.QwenPaw.route.add("A", { id: "A.detail", path: "/apps/A/detail", component: () => null });
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#dddddd", dark: "#dddddd" },
      });
    `;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1) {
          return new Response(sources.register(firstSource), { status: 200 });
        }
        secondStarted();
        return secondResponse;
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await expect(loadAllPlugins()).resolves.toEqual({
        loaded: 1,
        failed: [],
      });
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });

      const rerun = ensureFrontendPlugin("A");
      await secondStartedPromise;
      runtime.__oldUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#cccccc",
        dark: "#cccccc",
      });

      releaseSecond(
        new Response(sources.register(secondSource), { status: 200 }),
      );
      await expect(rerun).resolves.toBeUndefined();
      await __flushLoads();

      expect(routeRegistry.snapshot().map((row) => row.path)).toEqual(
        expect.arrayContaining(["/apps/A", "/apps/A/detail"]),
      );
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#dddddd",
        dark: "#dddddd",
      });
      runtime.__oldUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#cccccc",
        dark: "#cccccc",
      });
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);
    } finally {
      releaseSecond(new Response("late", { status: 500 }));
      sources.restore();
      delete runtime.__oldUpdate;
    }
  });

  it("keeps a healthy entry's callback usable while an ordinary re-execution is pending and after it fails", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldUpdate?: () => void;
    };
    let secondStarted!: () => void;
    const secondStartedPromise = new Promise<void>((resolve) => {
      secondStarted = resolve;
    });
    let releaseSecond!: () => void;
    const secondGate = new Promise<void>((resolve) => {
      releaseSecond = resolve;
    });
    const runtimeHooks = globalThis as typeof globalThis & {
      __secondEntryStarted?: () => void;
      __secondEntryGate?: Promise<void>;
    };
    runtimeHooks.__secondEntryStarted = secondStarted;
    runtimeHooks.__secondEntryGate = secondGate;
    const firstSource = `
      window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
      globalThis.__oldUpdate = () => {
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#cccccc", dark: "#cccccc" },
        });
      };
    `;
    const secondSource = `
      window.QwenPaw.route.add("A", { id: "A.detail.pending", path: "/apps/A/detail", component: () => null });
      globalThis.__secondEntryStarted();
      await globalThis.__secondEntryGate;
      throw new Error("pending rerun failed");
    `;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(
          sources.register(fileFetches === 1 ? firstSource : secondSource),
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let rerun: Promise<unknown> | undefined;
    try {
      await expect(loadAllPlugins()).resolves.toEqual({
        loaded: 1,
        failed: [],
      });
      rerun = ensureFrontendPlugin("A");
      await secondStartedPromise;
      // The candidate entry is already executing and waiting at its top-level
      // await: its scope, candidate identity and declaration context exist.
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A/detail",
      );
      runtime.__oldUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#cccccc",
        dark: "#cccccc",
      });

      releaseSecond();
      await expect(rerun).rejects.toThrow(/pending rerun failed/);
      await __flushLoads();

      expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
        "/apps/A",
      ]);
      runtime.__oldUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#cccccc",
        dark: "#cccccc",
      });
    } finally {
      releaseSecond();
      await rerun?.catch(() => undefined);
      sources.restore();
      delete runtime.__oldUpdate;
      delete runtimeHooks.__secondEntryStarted;
      delete runtimeHooks.__secondEntryGate;
    }
  });

  it("keeps a healthy PawApp instance when an ordinary load misses its requested route", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __oldUpdate?: () => void;
      __secondRan?: boolean;
    };
    const firstSource = `
      window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
      globalThis.__oldUpdate = () => {
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#cccccc", dark: "#cccccc" },
        });
      };
    `;
    const secondSource = `
      globalThis.__secondRan = true;
      window.QwenPaw.route.add("A", { id: "A.other", path: "/apps/A/other", component: () => null });
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
    `;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(
          sources.register(fileFetches === 1 ? firstSource : secondSource),
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await expect(loadAllPlugins()).resolves.toEqual({
        loaded: 1,
        failed: [],
      });
      await expect(loadPawApp("A", "/apps/A/detail")).rejects.toThrow(
        /did not register its app route/,
      );
      await __flushLoads();

      expect(runtime.__secondRan).toBe(true);
      expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
        "/apps/A",
      ]);
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);
      runtime.__oldUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#cccccc",
        dark: "#cccccc",
      });
    } finally {
      sources.restore();
      delete runtime.__oldUpdate;
      delete runtime.__secondRan;
    }
  });

  it.each(["ensure-frontend", "load-all", "load-paw-app"] as const)(
    "rolls back only a failed ordinary re-execution's additions (%s)",
    async (mode) => {
      const sources = serveRawEntrySources();
      const installed = [
        {
          ...plugin("A", "app"),
          enabled: true,
          status: "active",
          sdk_version: "1.2.0",
          sdk_capabilities: ["themeTokens"],
        },
      ];
      const runtime = globalThis as typeof globalThis & {
        __oldUpdate?: () => void;
      };
      const firstSource = `
        window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#bbbbbb", dark: "#bbbbbb" },
        });
        globalThis.__oldUpdate = () => {
          window.QwenPaw.chat.theme.overrideTokens("A", {
            accent: { light: "#cccccc", dark: "#cccccc" },
          });
        };
      `;
      const failingSource = `
        window.QwenPaw.route.add("A", { id: "A.detail", path: "/apps/A/detail", component: () => null });
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#aaaaaa", dark: "#aaaaaa" },
        });
        throw new Error("re-run entry failed");
      `;
      const recoverySource = `
        window.QwenPaw.route.add("A", { id: "A.detail", path: "/apps/A/detail", component: () => null });
      `;
      let fileFetches = 0;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        if (url.includes("/files/")) {
          fileFetches += 1;
          const body =
            fileFetches === 1
              ? firstSource
              : fileFetches === 2
              ? failingSource
              : recoverySource;
          return new Response(sources.register(body), { status: 200 });
        }
        if (url.includes("/frontend_plugin")) return jsonResponse(installed);
        if (url.includes("/agents/backends"))
          return jsonResponse({ backends: [] });
        return new Response("export default true", { status: 200 });
      });

      try {
        await expect(loadAllPlugins()).resolves.toEqual({
          loaded: 1,
          failed: [],
        });

        if (mode === "ensure-frontend") {
          await expect(ensureFrontendPlugin("A")).rejects.toThrow(
            /re-run entry failed/,
          );
        } else if (mode === "load-all") {
          const summary = await loadAllPlugins();
          expect(summary.failed).toHaveLength(1);
          expect(summary.failed[0]).toContain("re-run entry failed");
        } else {
          await expect(loadPawApp("A", "/apps/A/detail")).rejects.toThrow(
            /re-run entry failed/,
          );
        }
        await __flushLoads();

        expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
          "/apps/A",
        ]);
        expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
          light: "#bbbbbb",
          dark: "#bbbbbb",
        });
        expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
          "themeTokens",
        ]);
        runtime.__oldUpdate?.();
        expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
          light: "#cccccc",
          dark: "#cccccc",
        });

        const beforeRecovery = fileFetches;
        await expect(
          loadPawApp("A", "/apps/A/detail"),
        ).resolves.toBeUndefined();
        await __flushLoads();
        expect(fileFetches).toBe(beforeRecovery + 1);
        expect(routeRegistry.snapshot().map((row) => row.path)).toEqual(
          expect.arrayContaining(["/apps/A", "/apps/A/detail"]),
        );
      } finally {
        sources.restore();
        delete runtime.__oldUpdate;
      }
    },
  );

  it("keeps a newer runtime when a superseded request resolves its catalog after the plugin is omitted", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    let firstListStarted!: () => void;
    const firstListStartedPromise = new Promise<void>((resolve) => {
      firstListStarted = resolve;
    });
    let releaseFirstList!: (response: Response) => void;
    const firstList = new Promise<Response>((resolve) => {
      releaseFirstList = resolve;
    });
    const reloadSource = `
      window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#bbbbbb", dark: "#bbbbbb" },
      });
    `;
    let listCalls = 0;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(sources.register(reloadSource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) {
          firstListStarted();
          return firstList;
        }
        if (listCalls === 2) return jsonResponse(installed);
        return jsonResponse([]);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let oldLoad: Promise<void> | undefined;
    try {
      oldLoad = ensureFrontendPlugin("A");
      await firstListStartedPromise;
      await expect(reloadFrontendPlugin("A")).resolves.toBe(true);
      await fetchFrontendPlugins();

      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
      releaseFirstList(jsonResponse(installed));
      await expect(oldLoad).rejects.toThrow(/superseded/);
      await __flushLoads();

      expect(fileFetches).toBe(1);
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
      releaseFirstList(jsonResponse(installed));
      await oldLoad?.catch(() => undefined);
      sources.restore();
    }
  });

  it("parses missing-semicolon and block-hoisted module declarations", async () => {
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
    const source = `({}).toString()
const pluginId = "A"
const self = globalThis.self
if (true) { var window = globalThis.window; }
window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});
export default pluginId;`;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/"))
        return new Response(sources.register(source), { status: 200 });
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const summary = await loadAllPlugins();
      expect(summary.failed).toEqual([]);
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
    } finally {
      sources.restore();
    }
  });

  it("ignores window-looking text in nested templates and comma expressions", async () => {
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
    const runtime = globalThis as typeof globalThis & {
      __oldStarted4?: () => void;
      __oldGate4?: Promise<void>;
      __newRan4?: number;
    };
    let oldStarted = false;
    let releaseOld!: () => void;
    const oldGate = new Promise<void>((resolve) => {
      releaseOld = resolve;
    });
    runtime.__oldStarted4 = () => {
      oldStarted = true;
    };
    runtime.__oldGate4 = oldGate;
    const oldSource = `
      export default \`Example: \${\`const { window } = obj;\`}\`;
      globalThis.__oldStarted4();
      await globalThis.__oldGate4;
      const msg = "ready"
      console.debug(msg), window.QwenPaw.chat.theme.overrideTokens("A", { accent: { light: "#aaaaaa", dark: "#aaaaaa" } });
    `;
    const newSource = `window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#bbbbbb",dark:"#bbbbbb"}});globalThis.__newRan4=(globalThis.__newRan4??0)+1;export default "new";`;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(
          sources.register(fileFetches === 1 ? oldSource : newSource),
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const startup = loadAllPlugins();
      while (!oldStarted) await new Promise((r) => setTimeout(r, 0));
      await reloadFrontendPlugin("A");
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      releaseOld();
      await startup;
      await __flushLoads();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });
      expect(runtime.__newRan4).toBe(1);
    } finally {
      releaseOld();
      sources.restore();
      delete runtime.__oldStarted4;
      delete runtime.__oldGate4;
      delete runtime.__newRan4;
    }
  });

  it("rolls back legacy registerRoutes entries when a candidate fails and lets a retry register them", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
      },
    ];
    const homeSource = `
      window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
    `;
    const legacyFailure = `
      window.QwenPaw.registerRoutes("A", [
        { path: "/apps/A/detail", component: () => null, title: "Detail" },
        { path: "/legacy-A-only", component: () => null, label: "Legacy", icon: "L" },
      ]);
      throw new Error("legacy rollback");
    `;
    const retrySource = `
      window.QwenPaw.route.add("A", { id: "A.detail.retry", path: "/apps/A/detail", component: () => null });
      globalThis.__retryRan = true;
    `;
    const runtime = globalThis as typeof globalThis & { __retryRan?: boolean };
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        const source =
          fileFetches === 1
            ? homeSource
            : fileFetches === 2
            ? legacyFailure
            : retrySource;
        return new Response(sources.register(source), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await expect(loadAllPlugins()).resolves.toEqual({
        loaded: 1,
        failed: [],
      });
      await expect(loadPawApp("A", "/apps/A/detail")).rejects.toThrow(
        /legacy rollback/,
      );
      expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
        "/apps/A/detail",
      );
      expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
        "/legacy-A-only",
      );
      expect(
        pluginSystem.getRoutes().some((row) => row.path === "/legacy-A-only"),
      ).toBe(false);
      expect(
        menuRegistry
          .snapshot("primary.settings")
          .some((row) => row.id === "legacy:A:legacy-A-only"),
      ).toBe(false);

      await expect(loadPawApp("A", "/apps/A/detail")).resolves.toBeUndefined();
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A/detail",
      );
      expect(runtime.__retryRan).toBe(true);
    } finally {
      sources.restore();
      delete runtime.__retryRan;
    }
  });

  it("keeps committed home and detail callbacks usable after later forced reloads fail early", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __homeUpdate?: () => void;
      __detailUpdate?: () => void;
    };
    const homeSource = `
      window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
      globalThis.__homeUpdate = () => {
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#111111", dark: "#111111" },
        });
      };
    `;
    const detailSource = `
      window.QwenPaw.route.add("A", { id: "A.detail", path: "/apps/A/detail", component: () => null });
      globalThis.__detailUpdate = () => {
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: "#222222", dark: "#222222" },
        });
      };
    `;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(homeSource), { status: 200 });
        if (fileFetches === 2)
          return new Response("first forced reload failed", { status: 500 });
        if (fileFetches === 3)
          return new Response(sources.register(detailSource), { status: 200 });
        return new Response("second forced reload failed", { status: 500 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await expect(loadAllPlugins()).resolves.toEqual({
        loaded: 1,
        failed: [],
      });
      await expect(reloadPawApp("A")).rejects.toThrow(/HTTP 500/);
      await expect(loadPawApp("A", "/apps/A/detail")).resolves.toBeUndefined();
      await expect(reloadPawApp("A")).rejects.toThrow(/HTTP 500/);

      runtime.__homeUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#111111",
        dark: "#111111",
      });
      runtime.__detailUpdate?.();
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#222222",
        dark: "#222222",
      });
    } finally {
      sources.restore();
      delete runtime.__homeUpdate;
      delete runtime.__detailUpdate;
    }
  });

  it("does not let a stale candidate route satisfy a later PawApp load", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app"),
        enabled: true,
        status: "active",
      },
    ];
    let candidateStarted!: () => void;
    const candidateStartedPromise = new Promise<void>((resolve) => {
      candidateStarted = resolve;
    });
    let releaseCandidate!: () => void;
    const candidateGate = new Promise<void>((resolve) => {
      releaseCandidate = resolve;
    });
    const runtime = globalThis as typeof globalThis & {
      __candidateStarted?: () => void;
      __candidateGate?: Promise<void>;
      __retryRuns?: number;
    };
    runtime.__candidateStarted = candidateStarted;
    runtime.__candidateGate = candidateGate;
    const homeSource = `
      window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
    `;
    const candidateSource = `
      window.QwenPaw.route.add("A", { id: "A.detail.candidate", path: "/apps/A/detail", component: () => null });
      globalThis.__candidateStarted();
      await globalThis.__candidateGate;
      export default "stale candidate";
    `;
    const retrySource = `
      window.QwenPaw.route.add("A", { id: "A.detail.retry", path: "/apps/A/detail", component: () => null });
      globalThis.__retryRuns = (globalThis.__retryRuns ?? 0) + 1;
      export default "retry";
    `;
    let fileFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        if (fileFetches === 1)
          return new Response(sources.register(homeSource), { status: 200 });
        if (fileFetches === 2)
          return new Response(sources.register(candidateSource), {
            status: 200,
          });
        if (fileFetches === 3)
          return new Response("forced reload failed", { status: 500 });
        return new Response(sources.register(retrySource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let candidate: Promise<unknown> | undefined;
    try {
      await expect(loadAllPlugins()).resolves.toEqual({
        loaded: 1,
        failed: [],
      });
      candidate = ensureFrontendPlugin("A");
      await candidateStartedPromise;
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A/detail",
      );

      await expect(reloadPawApp("A")).rejects.toThrow(/HTTP 500/);
      expect(routeRegistry.snapshot().map((row) => row.path)).not.toContain(
        "/apps/A/detail",
      );

      const retry = loadPawApp("A", "/apps/A/detail");
      releaseCandidate();
      await expect(retry).resolves.toBeUndefined();
      await expect(candidate).rejects.toThrow(/superseded/i);
      await __flushLoads();

      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A/detail",
      );
      expect(runtime.__retryRuns).toBe(1);
    } finally {
      releaseCandidate();
      await candidate?.catch(() => undefined);
      sources.restore();
      delete runtime.__candidateStarted;
      delete runtime.__candidateGate;
      delete runtime.__retryRuns;
    }
  });

  it("keeps a committed entry's SDK declaration while an ordinary candidate changes capabilities", async () => {
    const sources = serveRawEntrySources();
    let installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    let candidateStarted!: () => void;
    const candidateStartedPromise = new Promise<void>((resolve) => {
      candidateStarted = resolve;
    });
    let releaseCandidate!: () => void;
    const candidateGate = new Promise<void>((resolve) => {
      releaseCandidate = resolve;
    });
    const runtime = globalThis as typeof globalThis & {
      __candidateStarted?: () => void;
      __candidateGate?: Promise<void>;
      __homeUpdate?: (color: string) => void;
    };
    runtime.__candidateStarted = candidateStarted;
    runtime.__candidateGate = candidateGate;
    const homeSource = `
      window.QwenPaw.route.add("A", { id: "A.home", path: "/apps/A", component: () => null });
      window.QwenPaw.chat.theme.overrideTokens("A", {
        accent: { light: "#aaaaaa", dark: "#aaaaaa" },
      });
      globalThis.__homeUpdate = (color) => {
        window.QwenPaw.chat.theme.overrideTokens("A", {
          accent: { light: color, dark: color },
        });
      };
    `;
    const candidateSource = `
      globalThis.__candidateStarted();
      await globalThis.__candidateGate;
      throw new Error("candidate failed");
    `;
    let fileFetches = 0;
    let listCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        fileFetches += 1;
        return new Response(
          sources.register(fileFetches === 1 ? homeSource : candidateSource),
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let candidate: Promise<unknown> | undefined;
    try {
      await expect(loadAllPlugins()).resolves.toEqual({
        loaded: 1,
        failed: [],
      });
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#aaaaaa",
        dark: "#aaaaaa",
      });
      installed = [
        {
          ...plugin("A", "frontend"),
          enabled: true,
          status: "active",
          sdk_version: "1.2.0",
          sdk_capabilities: [],
        },
      ];
      candidate = ensureFrontendPlugin("A");
      await candidateStartedPromise;

      // The candidate has not committed. Its capability change must not take
      // away the healthy instance's declaration while it is still evaluating.
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);
      runtime.__homeUpdate?.("#bbbbbb");
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#bbbbbb",
        dark: "#bbbbbb",
      });

      releaseCandidate();
      await expect(candidate).rejects.toThrow(/candidate failed/);
      await __flushLoads();

      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);
      runtime.__homeUpdate?.("#cccccc");
      expect(chatExtensions.getThemeTokenSnapshot().accent?.value).toEqual({
        light: "#cccccc",
        dark: "#cccccc",
      });
      expect(listCalls).toBeGreaterThanOrEqual(2);
    } finally {
      releaseCandidate();
      await candidate?.catch(() => undefined);
      sources.restore();
      delete runtime.__candidateStarted;
      delete runtime.__candidateGate;
      delete runtime.__homeUpdate;
    }
  });

  it("checks a joined PawApp route after a plain startup load", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "frontend"),
        enabled: true,
        status: "active",
      },
    ];
    const source = `export default "plain";`;
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        started();
        await gate;
        return new Response(sources.register(source), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const startup = loadAllPlugins();
      await startedPromise;
      const paw = loadPawApp("A", "/apps/A");
      release();
      await startup;
      await __flushLoads();
      await expect(paw).rejects.toThrow(/did not register its app route/);
    } finally {
      release();
      sources.restore();
    }
  });

  it("tracks PawApp SDK page registrations through candidate retries and unload", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("alpha", "app", "dist/home.js"),
        enabled: true,
        status: "active",
      },
    ];
    const homeSource =
      'window.QwenPaw.route.add("alpha",{id:"alpha.home",path:"/apps/alpha",component:()=>null});' +
      'globalThis.__savedPawUi=window.QwenPaw.paw.forApp("alpha").ui;';
    const failSource =
      'window.QwenPaw.paw.forApp("alpha").ui.registerPage({path:"/apps/alpha/detail",component:()=>null});' +
      'throw new Error("page candidate failed");';
    const retrySource =
      'window.QwenPaw.paw.forApp("alpha").ui.registerPage({path:"/apps/alpha/detail",component:()=>null});' +
      "globalThis.__retriedPawPage=true;";
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("home.js")) {
        return new Response(sources.register(homeSource), { status: 200 });
      }
      if (url.includes("fail.js")) {
        return new Response(sources.register(failSource), { status: 200 });
      }
      if (url.includes("retry.js")) {
        return new Response(sources.register(retrySource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      installed[0].frontend_entry = "dist/fail.js";
      await expect(loadPawApp("alpha", "/apps/alpha/detail")).rejects.toThrow(
        /page candidate failed/,
      );
      await __flushLoads();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/detail"),
      ).toBe(false);

      installed[0].frontend_entry = "dist/retry.js";
      await loadPawApp("alpha", "/apps/alpha/detail");
      await __flushLoads();
      expect(
        (globalThis as typeof globalThis & { __retriedPawPage?: boolean })
          .__retriedPawPage,
      ).toBe(true);
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/detail"),
      ).toBe(true);

      const savedUi = (
        globalThis as typeof globalThis & {
          __savedPawUi?: { registerPage: (value: unknown) => unknown };
        }
      ).__savedPawUi!;
      unloadPluginRuntime("alpha");
      expect(routeRegistry.snapshot()).toHaveLength(0);
      (
        globalThis as typeof globalThis & { __registerStalePage?: () => void }
      ).__registerStalePage = () =>
        savedUi.registerPage({
          path: "/apps/alpha/stale",
          component: () => null,
        });
      (globalThis as typeof globalThis & { __registerStalePage?: () => void })
        .__registerStalePage!();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/stale"),
      ).toBe(false);
    } finally {
      sources.restore();
      delete (
        globalThis as typeof globalThis & {
          __savedPawUi?: unknown;
          __retriedPawPage?: unknown;
          __registerStalePage?: unknown;
        }
      ).__savedPawUi;
      delete (globalThis as typeof globalThis & { __retriedPawPage?: unknown })
        .__retriedPawPage;
      delete (
        globalThis as typeof globalThis & { __registerStalePage?: unknown }
      ).__registerStalePage;
    }
  });

  it("does not skip page preflight for a pending PawApp SDK registration", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("alpha", "app", "dist/home.js"),
        enabled: true,
        status: "active",
      },
    ];
    const homeSource =
      'window.QwenPaw.route.add("alpha",{id:"alpha.home",path:"/apps/alpha",component:()=>null});';
    const pendingSource =
      'window.QwenPaw.paw.forApp("alpha").ui.registerPage({path:"/apps/alpha/detail",component:()=>null});' +
      "globalThis.__pendingPageStarted=true;" +
      "await globalThis.__pendingPageGate;" +
      'throw new Error("pending page failed");';
    let listCalls = 0;
    let releasePage!: () => void;
    const pageGate = new Promise<void>((resolve) => {
      releasePage = resolve;
    });
    (
      globalThis as typeof globalThis & { __pendingPageGate?: Promise<void> }
    ).__pendingPageGate = pageGate;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("home.js")) {
        return new Response(sources.register(homeSource), { status: 200 });
      }
      if (url.includes("pending.js")) {
        return new Response(sources.register(pendingSource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      installed[0].frontend_entry = "dist/pending.js";
      const pending = loadPawApp("alpha", "/apps/alpha/detail");
      while (
        !(
          globalThis as typeof globalThis & {
            __pendingPageStarted?: boolean;
          }
        ).__pendingPageStarted
      ) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      const before = listCalls;
      await checkPawAppFrontend("alpha", "/apps/alpha/detail");
      expect(listCalls).toBe(before + 1);
      releasePage();
      await expect(pending).rejects.toThrow(/pending page failed/);
      await __flushLoads();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/detail"),
      ).toBe(false);
    } finally {
      releasePage();
      sources.restore();
      delete (
        globalThis as typeof globalThis & {
          __pendingPageStarted?: unknown;
          __pendingPageGate?: unknown;
        }
      ).__pendingPageStarted;
      delete (globalThis as typeof globalThis & { __pendingPageGate?: unknown })
        .__pendingPageGate;
    }
  });

  it("withdraws a pending first-install declaration when the plugin is disabled", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app", "dist/slow.js"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const slowSource =
      'window.QwenPaw.route.add("A",{id:"A.home",path:"/apps/A",component:()=>null});' +
      'window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#111111",dark:"#111111"}});' +
      "globalThis.__slowEntryStarted=true;" +
      "await globalThis.__slowEntryGate;";
    let releaseSlow!: () => void;
    const slowGate = new Promise<void>((resolve) => {
      releaseSlow = resolve;
    });
    (
      globalThis as typeof globalThis & { __slowEntryGate?: Promise<void> }
    ).__slowEntryGate = slowGate;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("slow.js")) {
        return new Response(sources.register(slowSource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const startup = loadAllPlugins();
      while (
        !(
          globalThis as typeof globalThis & {
            __slowEntryStarted?: boolean;
          }
        ).__slowEntryStarted
      ) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);

      installed.splice(0, 1, {
        ...installed[0],
        enabled: false,
        status: "disabled",
      });
      await fetchFrontendPlugins();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();
      expect(routeRegistry.snapshot()).toHaveLength(0);
      expect(() =>
        window.QwenPaw.chat!.theme.overrideTokens("A", {
          accent: { light: "#222222", dark: "#222222" },
        }),
      ).toThrow(/declares no SDK/);

      await fetchFrontendPlugins();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();

      releaseSlow();
      await startup.catch(() => undefined);
      await __flushLoads();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();
      expect(routeRegistry.snapshot()).toHaveLength(0);
    } finally {
      releaseSlow();
      sources.restore();
      delete (
        globalThis as typeof globalThis & {
          __slowEntryStarted?: unknown;
          __slowEntryGate?: unknown;
        }
      ).__slowEntryStarted;
      delete (globalThis as typeof globalThis & { __slowEntryGate?: unknown })
        .__slowEntryGate;
    }
  });

  it("clears a pending first-install declaration when a forced reload fails at entry fetch", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app", "dist/slow.js"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const slowSource =
      'window.QwenPaw.route.add("A",{id:"A.home",path:"/apps/A",component:()=>null});' +
      'window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#111111",dark:"#111111"}});' +
      "globalThis.__firstSlowStarted=true;" +
      "await globalThis.__firstSlowGate;";
    let slowFetches = 0;
    let releaseSlow!: () => void;
    const slowGate = new Promise<void>((resolve) => {
      releaseSlow = resolve;
    });
    (
      globalThis as typeof globalThis & { __firstSlowGate?: Promise<void> }
    ).__firstSlowGate = slowGate;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("slow.js")) {
        slowFetches += 1;
        if (slowFetches === 1) {
          return new Response(sources.register(slowSource), { status: 200 });
        }
        return new Response("forced entry failed", { status: 500 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      const startup = loadAllPlugins();
      while (
        !(
          globalThis as typeof globalThis & {
            __firstSlowStarted?: boolean;
          }
        ).__firstSlowStarted
      ) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);

      await expect(
        loadPawApp("A", "/apps/A", { force: true }),
      ).rejects.toThrow();
      await __flushLoads();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();
      expect(routeRegistry.snapshot()).toHaveLength(0);

      releaseSlow();
      await startup.catch(() => undefined);
      await __flushLoads();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();
      expect(routeRegistry.snapshot()).toHaveLength(0);
    } finally {
      releaseSlow();
      sources.restore();
      delete (
        globalThis as typeof globalThis & {
          __firstSlowStarted?: unknown;
          __firstSlowGate?: unknown;
        }
      ).__firstSlowStarted;
      delete (globalThis as typeof globalThis & { __firstSlowGate?: unknown })
        .__firstSlowGate;
    }
  });

  it("clears a forced replacement declaration when the next forced reload fails at entry fetch", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app", "dist/home.js"),
        enabled: true,
        status: "active",
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const homeSource =
      'window.QwenPaw.route.add("A",{id:"A.home",path:"/apps/A",component:()=>null});' +
      'window.QwenPaw.chat.theme.overrideTokens("A",{accent:{light:"#111111",dark:"#111111"}});';
    const hangingSource =
      'window.QwenPaw.route.add("A",{id:"A.home",path:"/apps/A",component:()=>null});' +
      "globalThis.__forcedReplacementStarted=true;" +
      "await globalThis.__forcedReplacementGate;";
    let releaseHanging!: () => void;
    const hangingGate = new Promise<void>((resolve) => {
      releaseHanging = resolve;
    });
    (
      globalThis as typeof globalThis & {
        __forcedReplacementGate?: Promise<void>;
      }
    ).__forcedReplacementGate = hangingGate;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("home.js")) {
        return new Response(sources.register(homeSource), { status: 200 });
      }
      if (url.includes("hang.js")) {
        return new Response(sources.register(hangingSource), { status: 200 });
      }
      if (url.includes("fail.js")) {
        return new Response("forced entry failed", { status: 500 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);

      installed[0].frontend_entry = "dist/hang.js";
      const hanging = loadPawApp("A", "/apps/A", { force: true });
      while (
        !(
          globalThis as typeof globalThis & {
            __forcedReplacementStarted?: boolean;
          }
        ).__forcedReplacementStarted
      ) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([
        "themeTokens",
      ]);

      installed[0].frontend_entry = "dist/fail.js";
      await expect(
        loadPawApp("A", "/apps/A", { force: true }),
      ).rejects.toThrow();
      await __flushLoads();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();
      expect(routeRegistry.snapshot()).toHaveLength(0);

      releaseHanging();
      await hanging.catch(() => undefined);
      await __flushLoads();
      expect(getPluginSdkDeclaration("A")).toBeUndefined();
      expect(routeRegistry.snapshot()).toHaveLength(0);
    } finally {
      releaseHanging();
      sources.restore();
      delete (
        globalThis as typeof globalThis & {
          __forcedReplacementStarted?: unknown;
          __forcedReplacementGate?: unknown;
        }
      ).__forcedReplacementStarted;
      delete (
        globalThis as typeof globalThis & {
          __forcedReplacementGate?: unknown;
        }
      ).__forcedReplacementGate;
    }
  });

  it("refreshes PawApp validation after a committed page handle is disposed", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("A", "app", "dist/home.js"),
        enabled: true,
        status: "active",
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __detailPageHandle?: { dispose(): void };
      __detailCandidateStarted?: boolean;
      __detailCandidateGate?: Promise<void>;
    };
    let releaseCandidate!: () => void;
    runtime.__detailCandidateGate = new Promise<void>((resolve) => {
      releaseCandidate = resolve;
    });
    const source =
      'window.QwenPaw.route.add("A",{id:"A.home",path:"/apps/A",component:()=>null});' +
      'globalThis.__detailPageHandle=window.QwenPaw.route.add("A",{id:"A.detail",path:"/apps/A/detail",component:()=>null});';
    const candidateSource =
      'window.QwenPaw.route.add("A",{id:"A.detail",path:"/apps/A/detail",component:()=>null});' +
      "globalThis.__detailCandidateStarted=true;" +
      "await globalThis.__detailCandidateGate;";
    let listCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("home.js")) {
        return new Response(sources.register(source), { status: 200 });
      }
      if (url.includes("candidate.js")) {
        return new Response(sources.register(candidateSource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    try {
      await loadAllPlugins();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/A/detail"),
      ).toBe(true);
      (
        globalThis as typeof globalThis & {
          __detailPageHandle?: { dispose(): void };
        }
      ).__detailPageHandle!.dispose();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/A/detail"),
      ).toBe(false);

      const before = listCalls;
      await checkPawAppFrontend("A", "/apps/A/detail");
      expect(listCalls).toBe(before + 1);

      installed[0].frontend_entry = "dist/candidate.js";
      const pending = loadPawApp("A", "/apps/A/detail");
      while (!runtime.__detailCandidateStarted) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      const beforeCandidate = listCalls;
      await checkPawAppFrontend("A", "/apps/A/detail");
      expect(listCalls).toBe(beforeCandidate + 1);
      releaseCandidate();
      await pending;
      await __flushLoads();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/A/detail"),
      ).toBe(true);
    } finally {
      releaseCandidate();
      sources.restore();
      delete runtime.__detailPageHandle;
      delete runtime.__detailCandidateStarted;
      delete runtime.__detailCandidateGate;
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
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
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
      while (statusCalls < 1 || listCalls < 3)
        await new Promise((r) => setTimeout(r, 0));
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
