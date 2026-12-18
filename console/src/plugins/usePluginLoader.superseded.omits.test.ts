// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  fetchFrontendPlugins,
  loadAllPlugins,
  reloadFrontendPlugin,
  resetPawAppLoaderForTests,
} from "./usePluginLoader";
import { wrapPluginEntrySource } from "./pluginEntryScope";
import { clearPluginSdkDeclarations } from "./registry/pluginSdk";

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
      // `index` is B's entry; only A registers the route under test.
      const base =
        version === "index"
          ? `globalThis.__ran.push("index");export default "index";`
          : `globalThis.__registerRoute("A");globalThis.__ran.push(${JSON.stringify(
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

  it("loads the newest record when a superseded catalog omits the plugin", async () => {
    // Reviewer repro (case 2): B's catalog request records the current version
    // of A, then A's own list arrives stale and predates A's install. That
    // response used to end the reload — the caller saw a rejection while the
    // older build stayed live, with no signal about which one was running. The
    // reload now waits for the request that superseded it and runs that record.
    const sources = serveRealSources();

    const both = (version = "1.0.0") => [
      {
        ...plugin("A", "app"),
        frontend_entry: `dist/${version}.js`,
        sdk_version: version,
        sdk_capabilities: ["themeTokens"],
      },
      plugin("B", "app"),
    ];

    let releaseSecond!: (response: Response) => void;
    const second = new Promise<Response>((resolve) => {
      releaseSecond = resolve;
    });

    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        const m = url.match(/\/frontend_plugin\/([^/]+)\/files\/(.+)$/);
        const version = (m?.[2] ?? "").replace("dist/", "").replace(".js", "");
        return new Response(sources.register(version), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse(both("1.0.0"));
        if (listCalls === 2) return second; // A's list, held
        return jsonResponse(both("2.0.0")); // every later list keeps A current
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 2, failed: [] });
    const reloadA = reloadFrontendPlugin("A");
    await new Promise((resolve) => setTimeout(resolve, 0));
    await expect(reloadFrontendPlugin("B")).resolves.toBe(true);

    // A's list is stale and omits A entirely; another list keeps A current.
    releaseSecond(jsonResponse([plugin("B", "app")]));
    await new Promise((resolve) => setTimeout(resolve, 0));
    await fetchFrontendPlugins();

    await expect(reloadA).resolves.toBe(true);
    // Both builds of A ran, each exactly once: 1.0.0 at startup, 2.0.0 for the
    // reload. The stale list that omitted A never removed it.
    expect(sources.ran.filter((v) => v !== "index")).toEqual([
      "1.0.0",
      "2.0.0",
    ]);
    // A list that omits A is not evidence that A is gone: the page the caller
    // navigates to has to survive the reload.
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    sources.restore();
  });
});
