// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chatExtensions } from "./registry/chatExtensions";
import { menuRegistry, routeRegistry } from "./registry/store";
import {
  __flushLoads,
  checkPawAppFrontend,
  ensureFrontendPlugin,
  fetchFrontendPlugins,
  loadAllPlugins,
  loadPawApp,
  reloadFrontendPlugin,
  reloadPawApp,
  unloadPluginRuntime,
} from "./usePluginLoader";
import { getPluginSdkDeclaration } from "./registry/pluginSdk";
import { pluginSystem } from "./hostExternals";
import {
  createGate,
  jsonResponse,
  plugin,
  serveRawEntrySources,
  setupPluginLoaderTest,
  teardownPluginLoaderTest,
  waitForCondition,
} from "./usePluginLoader.testUtils";

vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

describe("frontend plugin entry scope and registrations", () => {
  beforeEach(async () => {
    await setupPluginLoaderTest({ resetChat: true, registerRouteGlobal: true });
  });

  afterEach(async () => {
    await teardownPluginLoaderTest();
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
    const oldGate = createGate();
    const releaseOld = oldGate.open;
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
    const candidateStartedPromise = createGate();
    const candidateStarted = candidateStartedPromise.open;
    const candidateGate = createGate();
    const releaseCandidate = candidateGate.open;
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
    const candidateStartedPromise = createGate();
    const candidateStarted = candidateStartedPromise.open;
    const candidateGate = createGate();
    const releaseCandidate = candidateGate.open;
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
    const startedPromise = createGate();
    const started = startedPromise.open;
    const gate = createGate();
    const release = gate.open;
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
    const pageGate = createGate();
    const releasePage = pageGate.open;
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
      await waitForCondition(
        () =>
          (globalThis as typeof globalThis & { __pendingPageStarted?: boolean })
            .__pendingPageStarted,
      );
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
    const slowGate = createGate();
    const releaseSlow = slowGate.open;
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
      await waitForCondition(
        () =>
          (globalThis as typeof globalThis & { __slowEntryStarted?: boolean })
            .__slowEntryStarted,
      );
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
    const slowGate = createGate();
    const releaseSlow = slowGate.open;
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
      await waitForCondition(
        () =>
          (globalThis as typeof globalThis & { __firstSlowStarted?: boolean })
            .__firstSlowStarted,
      );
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
    const hangingGate = createGate();
    const releaseHanging = hangingGate.open;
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
      await waitForCondition(
        () =>
          (
            globalThis as typeof globalThis & {
              __forcedReplacementStarted?: boolean;
            }
          ).__forcedReplacementStarted,
      );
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
      await waitForCondition(() => runtime.__detailCandidateStarted);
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
});
