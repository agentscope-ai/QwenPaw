// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chatExtensions } from "./registry/chatExtensions";
import { routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  checkPawAppFrontend,
  fetchFrontendPlugins,
  loadAllPlugins,
  loadPawApp,
  reloadFrontendPlugin,
  resetPawAppLoaderForTests,
} from "./usePluginLoader";
import { wrapPluginEntrySource } from "./pluginEntryScope";
import {
  clearPluginSdkDeclarations,
  getPluginSdkDeclaration,
} from "./registry/pluginSdk";
import { installHostSdk } from "./hostSdk/install";
import { installHostExternals } from "./hostExternals";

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

function serveRawEntrySources(): {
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

describe("frontend plugin lifecycle review round", () => {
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
  });

  afterEach(async () => {
    await __flushLoads();
    URL.createObjectURL = originalCreateObjectUrl;
    URL.revokeObjectURL = originalRevokeObjectUrl;
  });

  it("records only routes the registry accepted from a mixed batch", async () => {
    const sources = serveRawEntrySources();
    routeRegistry.add("external", {
      id: "alpha.home",
      path: "/apps/alpha/external-home",
      component: () => null,
    });
    const installed = [
      {
        ...plugin("alpha", "app", "dist/batch.js"),
        enabled: true,
        status: "active",
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __detailStarted?: boolean;
      __detailGate?: Promise<void>;
    };
    let releaseDetail!: () => void;
    runtime.__detailGate = new Promise<void>((resolve) => {
      releaseDetail = resolve;
    });
    const batchSource = `
      window.QwenPaw.route.add("alpha", [
        { id: "alpha.home", path: "/apps/alpha/detail", component: () => null },
        { id: "alpha.other", path: "/apps/alpha/other", component: () => null },
      ]);
    `;
    const detailSource = `
      window.QwenPaw.paw.forApp("alpha").ui.registerPage({
        path: "/apps/alpha/detail",
        component: () => null,
      });
      globalThis.__detailStarted = true;
      await globalThis.__detailGate;
    `;
    let listCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("batch.js")) {
        return new Response(sources.register(batchSource), { status: 200 });
      }
      if (url.includes("detail.js")) {
        return new Response(sources.register(detailSource), { status: 200 });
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
          .some((route) => route.path === "/apps/alpha/detail"),
      ).toBe(false);
      installed[0].frontend_entry = "dist/detail.js";
      const pending = loadPawApp("alpha", "/apps/alpha/detail");
      while (!runtime.__detailStarted) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      const before = listCalls;
      await checkPawAppFrontend("alpha", "/apps/alpha/detail");
      expect(listCalls).toBe(before + 1);
      releaseDetail();
      await pending;
      await __flushLoads();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/detail"),
      ).toBe(true);
    } finally {
      releaseDetail();
      sources.restore();
      delete runtime.__detailStarted;
      delete runtime.__detailGate;
    }
  });

  it("drops route ownership when the public route.remove API removes a base", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("alpha", "app", "dist/old.js"),
        enabled: true,
        status: "active",
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __rehomeStarted?: boolean;
      __rehomeGate?: Promise<void>;
    };
    let releaseRehome!: () => void;
    runtime.__rehomeGate = new Promise<void>((resolve) => {
      releaseRehome = resolve;
    });
    const oldSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
    `;
    const rehomeSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
      globalThis.__rehomeStarted = true;
      await globalThis.__rehomeGate;
    `;
    let listCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("old.js")) {
        return new Response(sources.register(oldSource), { status: 200 });
      }
      if (url.includes("rehome.js")) {
        return new Response(sources.register(rehomeSource), { status: 200 });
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
      (
        window as unknown as {
          QwenPaw: { route: { remove(id: string): void } };
        }
      ).QwenPaw.route.remove("alpha.home");
      expect(routeRegistry.snapshot()).toHaveLength(0);
      installed[0].frontend_entry = "dist/rehome.js";
      const pending = loadPawApp("alpha", "/apps/alpha");
      while (!runtime.__rehomeStarted) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      const before = listCalls;
      await checkPawAppFrontend("alpha", "/apps/alpha");
      expect(listCalls).toBe(before + 1);
      releaseRehome();
      await pending;
      await __flushLoads();
      expect(
        routeRegistry.snapshot().some((route) => route.path === "/apps/alpha"),
      ).toBe(true);
    } finally {
      releaseRehome();
      sources.restore();
      delete runtime.__rehomeStarted;
      delete runtime.__rehomeGate;
    }
  });

  it("records a trailing-space PawApp path exactly as the registry stores it", async () => {
    const sources = serveRawEntrySources();
    const installed = [
      {
        ...plugin("alpha", "app", "dist/home.js"),
        enabled: true,
        status: "active",
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __spaceStarted?: boolean;
      __spaceGate?: Promise<void>;
    };
    let releaseSpace!: () => void;
    runtime.__spaceGate = new Promise<void>((resolve) => {
      releaseSpace = resolve;
    });
    const homeSource = `window.QwenPaw.route.add("alpha", { id: "alpha.home", path: "/apps/alpha", component: () => null });`;
    const spaceSource = `
      window.QwenPaw.paw.forApp("alpha").ui.registerPage({
        path: "/apps/alpha/detail ",
        component: () => null,
      });
      globalThis.__spaceStarted = true;
      await globalThis.__spaceGate;
    `;
    let listCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("home.js")) {
        return new Response(sources.register(homeSource), { status: 200 });
      }
      if (url.includes("space.js")) {
        return new Response(sources.register(spaceSource), { status: 200 });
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
      installed[0].frontend_entry = "dist/space.js";
      const pending = loadPawApp("alpha", "/apps/alpha/detail ");
      while (!runtime.__spaceStarted) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      const before = listCalls;
      await checkPawAppFrontend("alpha", "/apps/alpha/detail ");
      expect(listCalls).toBe(before + 1);
      releaseSpace();
      await pending;
      await __flushLoads();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/detail "),
      ).toBe(true);
    } finally {
      releaseSpace();
      sources.restore();
      delete runtime.__spaceStarted;
      delete runtime.__spaceGate;
    }
  });

  it.each(["end", "throw"] as const)(
    "keeps a newer catalog-seeded declaration when an old entry finally %ss",
    async (ending) => {
      const sources = serveRawEntrySources();
      const installed = [
        {
          ...plugin("A", "frontend", "dist/slow.js"),
          version: "1.0.0",
          enabled: true,
          status: "active",
          sdk_version: "1.2.0",
          sdk_capabilities: ["themeTokens"],
        },
      ];
      const runtime = globalThis as typeof globalThis & {
        __slowStarted?: () => void;
        __slowGate?: Promise<void>;
      };
      let started!: () => void;
      const startedPromise = new Promise<void>((resolve) => {
        started = resolve;
      });
      runtime.__slowStarted = started;
      let releaseSlow!: () => void;
      runtime.__slowGate = new Promise<void>((resolve) => {
        releaseSlow = resolve;
      });
      const slowSource = `
        globalThis.__slowStarted();
        await globalThis.__slowGate;
        ${ending === "throw" ? 'throw new Error("old entry failed");' : ""}
      `;
      let failFiles = false;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        if (url.includes("/files/")) {
          if (failFiles) return new Response("failed", { status: 500 });
          return new Response(sources.register(slowSource), { status: 200 });
        }
        if (url.includes("/frontend_plugin")) return jsonResponse(installed);
        if (url.includes("/agents/backends"))
          return jsonResponse({ backends: [] });
        return new Response("export default true", { status: 200 });
      });

      try {
        const startup = loadAllPlugins();
        await startedPromise;
        failFiles = true;
        await expect(reloadFrontendPlugin("A")).rejects.toThrow(/500/);
        expect(getPluginSdkDeclaration("A")).toBeUndefined();
        expect(runtime.__slowGate).toBeDefined();

        installed[0] = {
          ...installed[0],
          version: "2.0.0",
          sdk_capabilities: [],
        };
        await fetchFrontendPlugins();
        expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([]);

        releaseSlow();
        await startup;
        await __flushLoads();
        expect(getPluginSdkDeclaration("A")?.capabilities).toEqual([]);
      } finally {
        releaseSlow();
        sources.restore();
        delete runtime.__slowStarted;
        delete runtime.__slowGate;
      }
    },
  );

  it("does not infer ownership for rejected legacy registerRoutes ids", async () => {
    const sources = serveRawEntrySources();
    routeRegistry.add("external", {
      id: "legacy:alpha:apps/alpha/other",
      path: "/apps/alpha/external-other",
      component: () => null,
    });
    const installed = [
      {
        ...plugin("alpha", "app", "dist/legacy.js"),
        enabled: true,
        status: "active",
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __legacyOtherStarted?: boolean;
      __legacyOtherGate?: Promise<void>;
    };
    let releaseOther!: () => void;
    runtime.__legacyOtherGate = new Promise<void>((resolve) => {
      releaseOther = resolve;
    });
    const legacySource = `
      window.QwenPaw.registerRoutes("alpha", [
        { path: "/apps/alpha/detail", component: () => null },
        { path: "/apps/alpha/other", component: () => null },
      ]);
    `;
    const pendingOtherSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.candidate-other",
        path: "/apps/alpha/other",
        component: () => null,
      });
      globalThis.__legacyOtherStarted = true;
      await globalThis.__legacyOtherGate;
    `;
    let listCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("legacy.js")) {
        return new Response(sources.register(legacySource), { status: 200 });
      }
      if (url.includes("legacy-other.js")) {
        return new Response(sources.register(pendingOtherSource), {
          status: 200,
        });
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
          .some((route) => route.path === "/apps/alpha/other"),
      ).toBe(false);
      installed[0].frontend_entry = "dist/legacy-other.js";
      const pending = loadPawApp("alpha", "/apps/alpha/other");
      while (!runtime.__legacyOtherStarted) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      const before = listCalls;
      await checkPawAppFrontend("alpha", "/apps/alpha/other");
      expect(listCalls).toBe(before + 1);
      releaseOther();
      await pending;
      await __flushLoads();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/other"),
      ).toBe(true);
    } finally {
      releaseOther();
      sources.restore();
      delete runtime.__legacyOtherStarted;
      delete runtime.__legacyOtherGate;
    }
  });
});
