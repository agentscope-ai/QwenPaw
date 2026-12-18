// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, renderHook } from "@testing-library/react";

import { chatExtensions } from "./registry/chatExtensions";
import { menuRegistry, routeRegistry, subscribe } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  checkPawAppFrontend,
  ensureFrontendPlugin,
  loadAllPlugins,
  loadPawApp,
  reloadPawApp,
  reloadFrontendPlugin,
  resetPawAppLoaderForTests,
  unloadPluginRuntime,
} from "./usePluginLoader";
import { wrapPluginEntrySource } from "./pluginEntryScope";
import { useRoutes } from "./registry/hooks";
import { clearPluginSdkDeclarations } from "./registry/pluginSdk";
import { installHostSdk } from "./hostSdk/install";
import { installHostExternals } from "./hostExternals";

vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

const originalCreateObjectUrl = URL.createObjectURL;
const originalRevokeObjectUrl = URL.revokeObjectURL;
// ES module URLs are cached for the lifetime of the test file. Every entry
// body must get a globally fresh URL so an identical source in a later test
// is evaluated again instead of returning the cached module namespace.
let entryUrlSequence = 0;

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
  URL.createObjectURL = vi.fn((blob: Blob) => {
    const body = bySize.get(blob.size);
    if (!body) throw new Error(`unrecognised entry body: ${blob.size} bytes`);
    entryUrlSequence += 1;
    return `data:text/javascript,${encodeURIComponent(
      body,
    )}//${entryUrlSequence}`;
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

function serveEntryMap(entries: Record<string, string>, installed: unknown[]) {
  const sources = serveRawEntrySources();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    for (const [file, source] of Object.entries(entries)) {
      if (url.includes(file)) {
        return new Response(sources.register(source), { status: 200 });
      }
    }
    if (url.includes("/frontend_plugin")) return jsonResponse(installed);
    if (url.includes("/agents/backends")) return jsonResponse({ backends: [] });
    return new Response("export default true", { status: 200 });
  });
  return sources;
}

describe("frontend plugin lifecycle review round 14", () => {
  beforeEach(async () => {
    await __flushLoads();
    resetPawAppLoaderForTests();
    routeRegistry.__resetForTests();
    harnessRegistry.syncCatalog([]);
    chatExtensions.__resetForTests();
    menuRegistry.__resetForTests();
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
    cleanup();
    await __flushLoads();
    URL.createObjectURL = originalCreateObjectUrl;
    URL.revokeObjectURL = originalRevokeObjectUrl;
    const runtime = globalThis as unknown as Record<string, unknown>;
    for (const key of [
      "__oldRouteRemove",
      "__oldMenuRemove",
      "__oldRemoveSaved",
      "__builtRemoveOldRoute",
      "__builtSavedRegister",
      "__builtPageHandle",
      "__candidateStarted",
      "__candidateGate",
      "__candidateRemove",
      "__replaceStarted",
      "__replaceGate",
      "__bundledBuiltProduct",
    ]) {
      delete runtime[key];
    }
  });

  it("ignores route.remove from an entry revoked by a force reload", async () => {
    const installed = [
      {
        ...plugin("alpha", "app", "dist/old.js"),
        enabled: true,
        status: "active",
      },
    ];
    const oldSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
      globalThis.__oldRouteRemove = () =>
        window.QwenPaw.route.remove("alpha.home");
    `;
    const newSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
    `;
    const sources = serveEntryMap(
      { "old.js": oldSource, "new.js": newSource },
      installed,
    );
    try {
      await loadAllPlugins();
      installed[0].frontend_entry = "dist/new.js";
      await reloadPawApp("alpha", "/apps/alpha");
      await __flushLoads();
      expect(
        routeRegistry.snapshot().some((route) => route.path === "/apps/alpha"),
      ).toBe(true);
      (
        globalThis as unknown as { __oldRouteRemove: () => void }
      ).__oldRouteRemove();
      expect(
        routeRegistry.snapshot().some((route) => route.path === "/apps/alpha"),
      ).toBe(true);
    } finally {
      sources.restore();
    }
  });

  it("keeps the new route in a live subscription view after old cleanup", async () => {
    const installed = [
      {
        ...plugin("alpha", "app", "dist/old.js"),
        enabled: true,
        status: "active",
      },
    ];
    const oldSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
      globalThis.__oldRouteRemove = () =>
        window.QwenPaw.route.remove("alpha.home");
    `;
    const newSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
    `;
    const sources = serveEntryMap(
      { "old.js": oldSource, "new.js": newSource },
      installed,
    );
    try {
      await loadAllPlugins();
      const { result, unmount } = renderHook(() => useRoutes());
      expect(result.current.map((route) => route.path)).toContain(
        "/apps/alpha",
      );
      installed[0].frontend_entry = "dist/new.js";
      await reloadPawApp("alpha", "/apps/alpha");
      await __flushLoads();
      act(() => {
        (
          globalThis as unknown as { __oldRouteRemove: () => void }
        ).__oldRouteRemove();
      });
      expect(result.current.map((route) => route.path)).toContain(
        "/apps/alpha",
      );
      unmount();
    } finally {
      sources.restore();
    }
  });

  it("ignores old route.remove after an unload and reinstall", async () => {
    const installed = [
      {
        ...plugin("alpha", "app", "dist/old.js"),
        enabled: true,
        status: "active",
      },
    ];
    const oldSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
      globalThis.__oldRemoveSaved = () =>
        window.QwenPaw.route.remove("alpha.home");
    `;
    const newSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
    `;
    const sources = serveEntryMap(
      { "old.js": oldSource, "new.js": newSource },
      installed,
    );
    try {
      await loadAllPlugins();
      unloadPluginRuntime("alpha");
      expect(routeRegistry.snapshot()).toHaveLength(0);
      installed[0].frontend_entry = "dist/new.js";
      await loadPawApp("alpha", "/apps/alpha");
      await __flushLoads();
      expect(
        routeRegistry.snapshot().some((route) => route.path === "/apps/alpha"),
      ).toBe(true);
      (
        globalThis as unknown as { __oldRemoveSaved: () => void }
      ).__oldRemoveSaved();
      expect(
        routeRegistry.snapshot().some((route) => route.path === "/apps/alpha"),
      ).toBe(true);
    } finally {
      sources.restore();
    }
  });

  it("ignores menu.remove from an old entry after a force reload", async () => {
    const installed = [
      {
        ...plugin("alpha", "frontend", "dist/old.js"),
        enabled: true,
        status: "active",
      },
    ];
    const oldSource = `
      window.QwenPaw.menu.add("alpha", { id: "alpha.item", label: "Old" });
      globalThis.__oldMenuRemove = () =>
        window.QwenPaw.menu.remove("alpha.item");
    `;
    const newSource = `
      window.QwenPaw.menu.add("alpha", { id: "alpha.item", label: "New" });
    `;
    const sources = serveEntryMap(
      { "old.js": oldSource, "new.js": newSource },
      installed,
    );
    try {
      await loadAllPlugins();
      expect(
        menuRegistry.snapshot().find((item) => item.id === "alpha.item")?.label,
      ).toBe("Old");
      installed[0].frontend_entry = "dist/new.js";
      await reloadFrontendPlugin("alpha");
      await __flushLoads();
      (
        globalThis as unknown as { __oldMenuRemove: () => void }
      ).__oldMenuRemove();
      expect(
        menuRegistry.snapshot().find((item) => item.id === "alpha.item")?.label,
      ).toBe("New");
    } finally {
      sources.restore();
    }
  });

  it("keeps registrations when a failed candidate's saved callback runs", async () => {
    const installed = [
      {
        ...plugin("alpha", "frontend", "dist/old.js"),
        enabled: true,
        status: "active",
      },
    ];
    const oldSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
    `;
    const candidateSource = `
      globalThis.__candidateRemove = () =>
        window.QwenPaw.route.remove("alpha.home");
      throw new Error("candidate failed");
    `;
    const sources = serveEntryMap(
      { "old.js": oldSource, "candidate.js": candidateSource },
      installed,
    );
    try {
      await loadAllPlugins();
      installed[0].frontend_entry = "dist/candidate.js";
      await expect(ensureFrontendPlugin("alpha")).rejects.toThrow(
        /candidate failed/,
      );
      await __flushLoads();
      expect(
        routeRegistry.snapshot().some((route) => route.id === "alpha.home"),
      ).toBe(true);
      (
        globalThis as unknown as { __candidateRemove: () => void }
      ).__candidateRemove();
      expect(
        routeRegistry.snapshot().some((route) => route.id === "alpha.home"),
      ).toBe(true);
    } finally {
      sources.restore();
    }
  });

  it("keeps registrations when a superseded candidate's callback runs", async () => {
    const installed = [
      {
        ...plugin("alpha", "app", "dist/old.js"),
        enabled: true,
        status: "active",
      },
    ];
    const runtime = globalThis as typeof globalThis & {
      __candidateStarted?: boolean;
      __candidateGate?: Promise<void>;
      __candidateRemove?: () => void;
    };
    let releaseGate!: () => void;
    runtime.__candidateGate = new Promise<void>((resolve) => {
      releaseGate = resolve;
    });
    const oldSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
    `;
    const candidateSource = `
      globalThis.__candidateRemove = () =>
        window.QwenPaw.route.remove("alpha.home");
      globalThis.__candidateStarted = true;
      await globalThis.__candidateGate;
    `;
    const newSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
    `;
    const sources = serveEntryMap(
      {
        "old.js": oldSource,
        "candidate.js": candidateSource,
        "new.js": newSource,
      },
      installed,
    );
    try {
      await loadAllPlugins();
      installed[0].frontend_entry = "dist/candidate.js";
      const pending = reloadFrontendPlugin("alpha");
      void pending.catch(() => undefined);
      while (!runtime.__candidateStarted) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      installed[0].frontend_entry = "dist/new.js";
      await reloadFrontendPlugin("alpha");
      runtime.__candidateRemove?.();
      expect(
        routeRegistry.snapshot().some((route) => route.path === "/apps/alpha"),
      ).toBe(true);
      releaseGate();
      await pending.catch(() => undefined);
      await __flushLoads();
      expect(
        routeRegistry.snapshot().some((route) => route.path === "/apps/alpha"),
      ).toBe(true);
    } finally {
      releaseGate();
      sources.restore();
    }
  });

  it("lets an active entry remove its own route and menu item", async () => {
    const installed = [
      {
        ...plugin("alpha", "frontend", "dist/owns.js"),
        enabled: true,
        status: "active",
      },
    ];
    const source = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.gone",
        path: "/apps/alpha/gone",
        component: () => null,
      });
      window.QwenPaw.menu.add("alpha", { id: "alpha.gone", label: "Gone" });
      globalThis.__oldRemoveSaved = () => {
        window.QwenPaw.route.remove("alpha.gone");
        window.QwenPaw.menu.remove("alpha.gone");
      };
    `;
    const sources = serveEntryMap({ "owns.js": source }, installed);
    try {
      await loadAllPlugins();
      expect(
        routeRegistry.snapshot().some((route) => route.id === "alpha.gone"),
      ).toBe(true);
      expect(
        menuRegistry.snapshot().some((item) => item.id === "alpha.gone"),
      ).toBe(true);
      (
        globalThis as unknown as { __oldRemoveSaved: () => void }
      ).__oldRemoveSaved();
      expect(
        routeRegistry.snapshot().some((route) => route.id === "alpha.gone"),
      ).toBe(false);
      expect(
        menuRegistry.snapshot().some((item) => item.id === "alpha.gone"),
      ).toBe(false);
    } finally {
      sources.restore();
    }
  });

  it("keeps a sibling live entry's route when two entries coexist", async () => {
    const installed = [
      {
        ...plugin("alpha", "frontend", "dist/old.js"),
        enabled: true,
        status: "active",
      },
    ];
    const oldSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha/home",
        component: () => null,
      });
      globalThis.__oldRemoveSaved = () => {
        window.QwenPaw.route.remove("alpha.other");
      };
    `;
    const candidateSource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.other",
        path: "/apps/alpha/other",
        component: () => null,
      });
    `;
    const sources = serveEntryMap(
      { "old.js": oldSource, "candidate.js": candidateSource },
      installed,
    );
    try {
      await loadAllPlugins();
      installed[0].frontend_entry = "dist/candidate.js";
      await ensureFrontendPlugin("alpha");
      await __flushLoads();
      expect(
        routeRegistry.snapshot().some((route) => route.id === "alpha.other"),
      ).toBe(true);
      (
        globalThis as unknown as { __oldRemoveSaved: () => void }
      ).__oldRemoveSaved();
      expect(
        routeRegistry.snapshot().some((route) => route.id === "alpha.other"),
      ).toBe(true);
    } finally {
      sources.restore();
    }
  });

  it("treats a route.replace override as uncommitted for the app precheck", async () => {
    const installed = [
      {
        ...plugin("alpha", "app", "dist/replace.js"),
        enabled: true,
        status: "active",
      },
    ];
    const baseComponent = () => null;
    routeRegistry.add("external", {
      id: "external.detail",
      path: "/apps/alpha/detail",
      component: baseComponent,
    });
    const runtime = globalThis as typeof globalThis & {
      __replaceStarted?: boolean;
      __replaceGate?: Promise<void>;
    };
    let releaseGate!: () => void;
    runtime.__replaceGate = new Promise<void>((resolve) => {
      releaseGate = resolve;
    });
    const replaceSource = `
      window.QwenPaw.route.replace("alpha", "external.detail", () => null);
      globalThis.__replaceStarted = true;
      await globalThis.__replaceGate;
    `;
    let listCalls = 0;
    const sources = serveRawEntrySources();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("replace.js")) {
        return new Response(sources.register(replaceSource), { status: 200 });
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
      const pending = loadPawApp("alpha", "/apps/alpha/detail");
      while (!runtime.__replaceStarted) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
      expect(
        routeRegistry
          .snapshot()
          .find((route) => route.path === "/apps/alpha/detail")?.source,
      ).toBe("alpha");
      const before = listCalls;
      await checkPawAppFrontend("alpha", "/apps/alpha/detail");
      expect(listCalls).toBe(before + 1);
      releaseGate();
      await pending;
      await __flushLoads();
    } finally {
      releaseGate();
      sources.restore();
    }
  });

  it("restores the base component when a candidate replace fails", async () => {
    const installed = [
      {
        ...plugin("alpha", "app", "dist/failing-replace.js"),
        enabled: true,
        status: "active",
      },
    ];
    const baseComponent = () => null;
    routeRegistry.add("external", {
      id: "external.detail",
      path: "/apps/alpha/detail",
      component: baseComponent,
    });
    const failingSource = `
      window.QwenPaw.route.replace("alpha", "external.detail", () => null);
      throw new Error("replace candidate failed");
    `;
    const sources = serveEntryMap(
      { "failing-replace.js": failingSource },
      installed,
    );
    try {
      await expect(loadPawApp("alpha", "/apps/alpha/detail")).rejects.toThrow(
        /replace candidate failed/,
      );
      const route = routeRegistry
        .snapshot()
        .find((item) => item.path === "/apps/alpha/detail");
      expect(route?.source).toBe("external");
      expect(route?.Component).toBe(baseComponent);
    } finally {
      sources.restore();
    }
  });

  it("marks a route uncommitted while its registration notification runs", async () => {
    const installed = [
      {
        ...plugin("alpha", "app", "dist/notify.js"),
        enabled: true,
        status: "active",
      },
    ];
    const notifySource = `
      window.QwenPaw.route.add("alpha", {
        id: "alpha.home",
        path: "/apps/alpha",
        component: () => null,
      });
    `;
    let listCalls = 0;
    const sources = serveRawEntrySources();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("notify.js")) {
        return new Response(sources.register(notifySource), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });
    let prechecks = 0;
    const unsubscribe = subscribe(() => {
      const hasRoute = routeRegistry
        .snapshot()
        .some(
          (route) => route.path === "/apps/alpha" && route.source === "alpha",
        );
      if (!hasRoute) return;
      prechecks += 1;
      void checkPawAppFrontend("alpha", "/apps/alpha");
    });
    try {
      await loadPawApp("alpha", "/apps/alpha");
      await __flushLoads();
      expect(prechecks).toBe(1);
      // One list request for loadPawApp itself and one from the synchronous
      // precheck that ran while the route was still being announced.
      expect(listCalls).toBe(2);
    } finally {
      unsubscribe();
      sources.restore();
    }
  });
});
