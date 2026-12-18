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

/** One record per version, so a test can name the build it expects to run. */
function build(version: string) {
  return [
    {
      ...plugin("A", "app"),
      frontend_entry: `dist/${version}.js`,
      sdk_version: version,
      sdk_capabilities: ["themeTokens"],
    },
  ];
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

  it("keeps the record in hand when the newer list fails", async () => {
    // The list that superseded this one never lands. `latestRecords` then still
    // holds the previous catalog, which is older than the record in hand.
    // Trading the known record for that older one would quietly downgrade the
    // plugin, so the reload must stop instead of installing the older build.
    const sources = serveRealSources();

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
        if (listCalls === 1) return jsonResponse(build("1.0.0"));
        if (listCalls === 2) return second; // the reload's own list
        // Every later list fails: nothing newer ever reaches the registry.
        return new Response("boom", { status: 500 });
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });

    const reloadA = reloadFrontendPlugin("A");
    await new Promise((resolve) => setTimeout(resolve, 0));
    // A newer list is requested and fails.
    await fetchFrontendPlugins().catch(() => undefined);
    // The reload's own list arrives with 2.0.0, but 1.0.0 is the newest that
    // ever made it into the registry.
    releaseSecond(jsonResponse(build("2.0.0")));

    // Refusing is correct: the older registered build must not be installed in
    // place of the newer record that is in hand, and only 1.0.0 ever ran.
    await expect(reloadA).rejects.toThrow(/superseded/i);
    expect(sources.ran).toEqual(["1.0.0"]);
    sources.restore();
  });
});
