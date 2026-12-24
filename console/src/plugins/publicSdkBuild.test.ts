// @vitest-environment jsdom
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chatExtensions } from "./registry/chatExtensions";
import { menuRegistry, routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  loadPawApp,
  reloadPawApp,
  resetPawAppLoaderForTests,
  unloadPluginRuntime,
} from "./usePluginLoader";
import { wrapPluginEntrySource } from "./pluginEntryScope";
import { clearPluginSdkDeclarations } from "./registry/pluginSdk";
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

describe("bundled public SDK build product", () => {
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
    await __flushLoads();
    URL.createObjectURL = originalCreateObjectUrl;
    URL.revokeObjectURL = originalRevokeObjectUrl;
    const runtime = globalThis as unknown as Record<string, unknown>;
    delete runtime.__bundledBuiltProduct;
    delete runtime.__builtPageHandle;
    delete runtime.__builtSavedRegister;
    delete runtime.__builtRemoveOldRoute;
  });

  it("inlines runtime helpers and runs a legal page registration through the loader", async () => {
    let consoleRoot = process.cwd();
    while (
      !existsSync(
        path.join(consoleRoot, "node_modules", "esbuild", "bin", "esbuild"),
      )
    ) {
      const parent = path.dirname(consoleRoot);
      if (parent === consoleRoot) throw new Error("Console root not found");
      consoleRoot = parent;
    }
    const resolveDir = path.join(consoleRoot, "src", "plugins");
    const buildScript = `
      const { build } = require("esbuild");
      const fs = require("node:fs");
      build({
        stdin: {
          contents: fs.readFileSync(0, "utf8"),
          resolveDir: process.argv[1],
          sourcefile: "entry.js",
          loader: "js",
        },
        bundle: true,
        write: false,
        format: "esm",
        platform: "browser",
        target: "es2020",
      }).then(
        (result) => process.stdout.write(result.outputFiles[0].text),
        (error) => {
          console.error(error);
          process.exit(1);
        },
      );
    `;
    const built = spawnSync(process.execPath, ["-e", buildScript, resolveDir], {
      cwd: consoleRoot,
      encoding: "utf8",
      input: `
          import { forApp } from "../../../src/qwenpaw/plugins/frontend/index.js";
          const ui = forApp("alpha").ui;
          const page = ui.registerPage({
            path: "/apps/alpha/detail",
            component: () => null,
          });
          globalThis.__builtPageHandle = page;
          globalThis.__builtSavedRegister = () =>
            ui.registerPage({
              path: "/apps/alpha/after-unload",
              component: () => null,
            });
          globalThis.__builtRemoveOldRoute = () =>
            window.QwenPaw.route.remove("pawapp:alpha:/apps/alpha/detail");
          globalThis.__bundledBuiltProduct = true;
        `,
    });
    expect(built.status, built.stderr).toBe(0);
    const source = built.stdout;
    expect(source).not.toMatch(/^\s*import\s/m);
    expect(source).toContain("PawApp host capabilities are unavailable");

    const installed = [
      {
        id: "alpha",
        name: "alpha",
        plugin_type: "app",
        frontend_entry: "dist/index.js",
        enabled: true,
        status: "active",
      },
    ];
    const sources = serveRawEntrySources();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        // Re-register each time in case the same blob size was used before.
        return new Response(sources.register(source), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) return jsonResponse(installed);
      if (url.includes("/agents/backends")) {
        return jsonResponse({ backends: [] });
      }
      return new Response("export default true", { status: 200 });
    });
    try {
      await loadPawApp("alpha", "/apps/alpha/detail");
      await __flushLoads();
      expect(
        routeRegistry
          .snapshot()
          .find((route) => route.path === "/apps/alpha/detail")?.source,
      ).toBe("alpha");
      expect(
        (
          globalThis as typeof globalThis & {
            __bundledBuiltProduct?: boolean;
          }
        ).__bundledBuiltProduct,
      ).toBe(true);

      const builtRuntime = globalThis as typeof globalThis & {
        __builtRemoveOldRoute: () => void;
        __builtSavedRegister: () => unknown;
      };
      const oldRemove = builtRuntime.__builtRemoveOldRoute;
      const oldRegisterAgain = builtRuntime.__builtSavedRegister;

      await reloadPawApp("alpha", "/apps/alpha/detail");
      await __flushLoads();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/detail"),
      ).toBe(true);

      oldRemove();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/detail"),
      ).toBe(true);

      unloadPluginRuntime("alpha");
      expect(routeRegistry.snapshot()).toHaveLength(0);
      oldRegisterAgain();
      expect(
        routeRegistry
          .snapshot()
          .some((route) => route.path === "/apps/alpha/after-unload"),
      ).toBe(false);
    } finally {
      sources.restore();
    }
  });
});
