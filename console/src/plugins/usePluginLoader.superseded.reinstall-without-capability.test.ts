// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  loadAllPlugins,
  loadPawApp,
  resetPawAppLoaderForTests,
} from "./usePluginLoader";
import { wrapPluginEntrySource } from "./pluginEntryScope";
import {
  clearPluginSdkDeclarations,
  getPluginSdkDeclaration,
} from "./registry/pluginSdk";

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

function plugin(id: string, type: string) {
  return {
    id,
    name: id,
    plugin_type: type,
    frontend_entry: "dist/index.js",
  };
}

/**
 * Serve the entry body the loader actually built, and record what ran.
 *
 * `createObjectURL` only ever sees an opaque Blob, so the body is filed under
 * its byte length. `register` pads each body until that length is unique, which
 * is what stops two builds of equal size from overwriting each other's entry.
 *
 * Each body pushes its build onto `__ran` when it runs, so a test can assert
 * which builds executed and how many times, not merely which record was chosen.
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
    sequence += 1;
    // A repeated data URL is served from the module cache and its body never
    // runs again, which would make a forced reload look like a no-op.
    return `data:text/javascript,${encodeURIComponent(body)}//${sequence}`;
  });

  return {
    register: (version: string) => {
      const base = `globalThis.__ran.push(${JSON.stringify(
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
  });

  afterEach(async () => {
    await __flushLoads();
    URL.createObjectURL = originalCreateObjectUrl;
    URL.revokeObjectURL = originalRevokeObjectUrl;
  });

  it("rejects extended roles after reinstalling an id without themeTokens", async () => {
    // The bypass zz asked to close: a plugin declares themeTokens, is removed,
    // and is reinstalled under the same id without that capability. An id left
    // in the keep list would carry the old declaration over, and the new
    // install would pass a gate it never asked for.
    const sources = serveRealSources();

    const declared = [
      {
        ...plugin("A", "app"),
        sdk_version: "1.2.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];
    const undeclared = [plugin("A", "app")];

    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        return new Response(sources.register("1.2.0"), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        // 1: installed with the capability. 2: gone, so the runtime is dropped.
        // 3+: reinstalled without it.
        if (listCalls === 1) return jsonResponse(declared);
        if (listCalls === 2) return jsonResponse([]);
        return jsonResponse(undeclared);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    expect(getPluginSdkDeclaration("A")?.capabilities).toEqual(["themeTokens"]);

    // Uninstall: the list no longer has A, so the loader removes its runtime
    // and drops the id from the keep list. `loadPawApp` reports the plugin as
    // gone, which is the real uninstall path rather than a direct call.
    await expect(loadPawApp("A")).rejects.toThrow(/not found/i);

    // Reinstall under the same id, without themeTokens.
    listCalls = 2;
    await loadPawApp("A").catch(() => undefined);
    await __flushLoads();

    // No declaration survives the reinstall, which is exactly what the
    // capability gate reads. Had the id stayed in the keep list, the old
    // `themeTokens` entry would still be here and the gate would let it through.
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
    sources.restore();
  });
});
