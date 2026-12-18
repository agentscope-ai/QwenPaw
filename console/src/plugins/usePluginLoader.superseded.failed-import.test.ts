// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  ensureFrontendPlugin,
  loadAllPlugins,
  reloadFrontendPlugin,
  reloadPawApp,
  resetPawAppLoaderForTests,
} from "./usePluginLoader";
import {
  clearPluginSdkDeclarations,
  getPluginSdkDeclaration,
} from "./registry/pluginSdk";

vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

const originalCreateObjectUrl = URL.createObjectURL;
const originalRevokeObjectUrl = URL.revokeObjectURL;

/** Module-wide, so two cases cannot share a cached data URL. */
let blobSeq = 0;

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function plugin(id: string, type: string) {
  return {
    id,
    name: id,
    plugin_type: type,
    frontend_entry: "dist/index.js",
  };
}

const RECORD = [
  {
    ...plugin("A", "app"),
    frontend_entry: "dist/index.js",
    sdk_version: "1.2.0",
    sdk_capabilities: ["themeTokens"],
  },
];

describe("frontend plugin loader superseded reloads", () => {
  beforeEach(async () => {
    await __flushLoads();
    resetPawAppLoaderForTests();
    routeRegistry.__resetForTests();
    harnessRegistry.syncCatalog([]);
    clearPluginSdkDeclarations();
    localStorage.removeItem("qwenpaw_auth_token");
    vi.restoreAllMocks();
    vi.mocked(loadHostUiDependencies).mockReset().mockResolvedValue(undefined);
    URL.createObjectURL = vi.fn(
      () => `data:text/javascript,${encodeURIComponent("export default true")}`,
    );
    URL.revokeObjectURL = vi.fn();
    const runtime = globalThis as typeof globalThis & {
      __registerRoute?: (source: string) => void;
      __registerPartial?: () => void;
    };
    runtime.__registerRoute = (source: string) => {
      routeRegistry.add(source, {
        id: `${source}.page`,
        path: `/apps/${source}`,
        component: () => null,
      });
    };
    // A build that gets partway through its own registration before throwing:
    // the route is owned by the same plugin id, so it must go when that build
    // is rejected.
    runtime.__registerPartial = () => {
      routeRegistry.add("A", {
        id: "A.partial",
        path: "/apps/A/partial",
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
    delete (globalThis as typeof globalThis & { __registerPartial?: unknown })
      .__registerPartial;
  });

  it("leaves the plugin uninstalled when the new entry throws on import", async () => {
    // Once the import starts, the old registrations are already gone — a forced
    // reload has to clear them because `route.add` refuses a duplicate id. If
    // the new bundle then throws (a syntax error, a missing export, a CSP
    // rejection), the honest state is "uninstalled": half-restored routes would
    // leave the app in a shape the UI has no way to describe.
    let listCalls = 0;
    let entryFetches = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryFetches += 1;
        return new Response(
          entryFetches === 1
            ? 'globalThis.__registerRoute("A");'
            : 'throw new Error("boom");',
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(RECORD);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    URL.createObjectURL = vi.fn(() => {
      const body =
        entryFetches === 1
          ? 'globalThis.__registerRoute("A");'
          : 'throw new Error("boom");';
      // Each call must be distinct, or the module cache serves the first body
      // and the throwing entry never runs.
      blobSeq += 1;
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(routeRegistry.snapshot().map((row) => row.source)).toEqual(["A"]);
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.2.0");

    await expect(reloadFrontendPlugin("A")).rejects.toThrow(/boom/);

    // Uninstalled, and nothing left claiming otherwise.
    expect(routeRegistry.snapshot()).toEqual([]);
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
    expect(listCalls).toBeGreaterThan(1);
    expect(entryFetches).toBeGreaterThan(1);
  });

  it("keeps the running plugin when the new entry cannot be fetched", async () => {
    // Before the import, nothing has been torn down. A 500 on the entry request
    // says nothing about the build that is running, so that build stays — and
    // so does its declaration. Only a failure *after* the import starts leaves
    // the plugin uninstalled.
    let entryFetches = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryFetches += 1;
        if (entryFetches === 1) {
          return new Response('globalThis.__registerRoute("A");', {
            status: 200,
          });
        }
        return new Response("nope", { status: 500 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(RECORD);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    URL.createObjectURL = vi.fn(() => {
      const body = 'globalThis.__registerRoute("A");';
      blobSeq += 1;
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(routeRegistry.snapshot().map((row) => row.source)).toEqual(["A"]);

    await expect(reloadFrontendPlugin("A")).rejects.toThrow(/500/);

    // The attempt never reached the import, so the live build is untouched.
    expect(routeRegistry.snapshot().map((row) => row.source)).toEqual(["A"]);
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.2.0");
  });

  it("keeps the declaration when a non-forced attempt fails on import", async () => {
    // `ensureFrontendPlugin` re-runs a plugin that may already be installed,
    // and it does not drop the runtime first. A failed import there leaves the
    // running build in place, so its declaration has to stay too: the
    // declaration is only withdrawn when this attempt removed the runtime, and
    // a non-forced attempt never does.
    let entryFetches = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryFetches += 1;
        return new Response(
          entryFetches === 1
            ? 'globalThis.__registerRoute("A");'
            : 'throw new Error("boom");',
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(RECORD);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    URL.createObjectURL = vi.fn(() => {
      const body =
        entryFetches === 1
          ? 'globalThis.__registerRoute("A");'
          : 'throw new Error("boom");';
      blobSeq += 1;
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.2.0");

    await expect(ensureFrontendPlugin("A")).rejects.toThrow(/boom/);

    // Nothing was torn down, so nothing should be withdrawn either.
    expect(routeRegistry.snapshot().map((row) => row.source)).toEqual(["A"]);
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.2.0");
  });

  it("removes the routes a half-registered build left behind", async () => {
    // Reviewer repro: the replacement registers one route and then throws. The
    // old runtime is already gone at that point, but `wasRunning` was true, so
    // the outer handler skipped cleanup and `/apps/A/partial` outlived the
    // build that created it. The condition is whether this attempt dropped the
    // runtime, not whether something was running before it started.
    let entryFetches = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryFetches += 1;
        return new Response(
          entryFetches === 1
            ? 'globalThis.__registerRoute("A");'
            : 'globalThis.__registerPartial(); throw new Error("partial boom");',
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(RECORD);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    URL.createObjectURL = vi.fn(() => {
      const body =
        entryFetches === 1
          ? 'globalThis.__registerRoute("A");'
          : 'globalThis.__registerPartial(); throw new Error("partial boom");';
      blobSeq += 1;
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
      "/apps/A",
    ]);

    await expect(reloadFrontendPlugin("A")).rejects.toThrow(/partial boom/);

    // Both routes belonged to the forced rebuild; neither may survive it.
    expect(routeRegistry.snapshot()).toEqual([]);
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
  });

  it("uninstalls a forced reload that leaves its app route unregistered", async () => {
    // Reviewer repro: the new build imports cleanly but never registers
    // `/apps/A`. The forced reload already removed the old routes, then the
    // route check throws. Cleanup used to be skipped because the plugin was
    // running before the reload, leaving the declaration (and any theme
    // override) of a build that has no route at all.
    let entryFetches = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryFetches += 1;
        return new Response(
          entryFetches === 1
            ? 'globalThis.__registerRoute("A");'
            : "export default true",
          { status: 200 },
        );
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(RECORD);
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    URL.createObjectURL = vi.fn(() => {
      blobSeq += 1;
      const body =
        entryFetches === 1
          ? 'globalThis.__registerRoute("A");'
          : "export default true";
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
      "/apps/A",
    ]);

    await expect(reloadPawApp("A")).rejects.toThrow(/did not register/i);

    // The forced reload replaced the old build, so nothing of the new one may
    // stay behind when it turns out to be unusable.
    expect(routeRegistry.snapshot()).toEqual([]);
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
  });
});
