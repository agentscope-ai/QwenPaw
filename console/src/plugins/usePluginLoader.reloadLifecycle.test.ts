// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chatExtensions } from "./registry/chatExtensions";
import { routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  ensureEnabledPlugin,
  ensureFrontendPlugin,
  fetchFrontendPlugins,
  loadAllPlugins,
  loadPawApp,
  reloadFrontendPlugin,
  reloadPawApp,
} from "./usePluginLoader";
import { getPluginSdkDeclaration } from "./registry/pluginSdk";
import { notifyPluginChange } from "../utils/pluginChangeEvents";
import {
  createGate,
  jsonResponse,
  nextEntryDataUrl,
  plugin,
  serveEntrySources,
  serveRawEntrySources,
  setupPluginLoaderTest,
  teardownPluginLoaderTest,
  waitForCondition,
} from "./usePluginLoader.testUtils";
vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

describe("frontend plugin reload lifecycle", () => {
  beforeEach(async () => {
    await setupPluginLoaderTest({ resetChat: true, registerRouteGlobal: true });
  });

  afterEach(async () => {
    await teardownPluginLoaderTest();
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
    const oldGate = createGate();
    const releaseOld = oldGate.open;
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
      await waitForCondition(() => oldStarted);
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
    const oldGate = createGate();
    const releaseOld = oldGate.open;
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
      await waitForCondition(() => oldStarted);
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
    let releaseSecond!: (value: Response) => void;
    const firstCatalog = createGate<Response>();
    const releaseFirst = firstCatalog.open;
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
      await waitForCondition(() => listCalls >= 2);
      notifyPluginChange({ pluginId: "B", reason: "enabled" });
      await waitForCondition(() => listCalls >= 3);

      // The stale list lands first; its caller must not read `latestRecords`
      // until the request that superseded it has also settled.
      releaseFirst(jsonResponse([pluginA, pluginB]));
      await new Promise((r) => setTimeout(r, 0));
      releaseSecond(jsonResponse([pluginA, pluginB]));
      await waitForCondition(
        () =>
          ["/apps/A", "/apps/B"].every((path) =>
            routeRegistry.snapshot().some((row) => row.path === path),
          ),
        { timeout: 2000 },
      );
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
    const oldGate = createGate();
    const releaseOld = oldGate.open;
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
      const source = blobs === 1 ? oldSource : newSource;
      return nextEntryDataUrl(source);
    });

    try {
      const startup = loadAllPlugins();
      await waitForCondition(() => oldStarted);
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
      await waitForCondition(() => statusCalls >= 1 && listCalls >= 3);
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
    const oldGate = createGate();
    const releaseOld = oldGate.open;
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
      await waitForCondition(() => oldStarted);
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
    const startedPromise = createGate();
    const started = startedPromise.open;
    const gate = createGate();
    const release = gate.open;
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
    const startedPromise = createGate();
    const started = startedPromise.open;
    const gate = createGate();
    const release = gate.open;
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
    const startedPromise = createGate();
    const started = startedPromise.open;
    const gate = createGate();
    const release = gate.open;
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
    const startedPromise = createGate();
    const started = startedPromise.open;
    const gate = createGate();
    const release = gate.open;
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
    const startedPromise = createGate();
    const started = startedPromise.open;
    const gate = createGate();
    const release = gate.open;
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
    const retryFileStartedPromise = createGate();
    const retryFileStarted = retryFileStartedPromise.open;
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
    const startedPromise = createGate();
    const started = startedPromise.open;
    const gate = createGate();
    const release = gate.open;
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
    const oldStartedPromise = createGate();
    const oldStarted = oldStartedPromise.open;
    const oldGate = createGate();
    const releaseOld = oldGate.open;
    const newStartedPromise = createGate();
    const newStarted = newStartedPromise.open;
    const newGate = createGate();
    const releaseNew = newGate.open;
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
      const fileStartedPromise = createGate();
      const fileStarted = fileStartedPromise.open;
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
    const secondStartedPromise = createGate();
    const secondStarted = secondStartedPromise.open;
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
    const secondStartedPromise = createGate();
    const secondStarted = secondStartedPromise.open;
    const secondGate = createGate();
    const releaseSecond = secondGate.open;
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
    const firstListStartedPromise = createGate();
    const firstListStarted = firstListStartedPromise.open;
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
});
