// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  fetchFrontendPlugins,
  loadAllPlugins,
  loadPawApp,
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

/**
 * Serve the entry body the loader actually built, and record what ran.
 * Same technique as the other superseded suites: bodies are filed by size.
 *
 * The trailing marker is unique per evaluation, across tests in this file:
 * two cases that both start their sequence at 1 would otherwise build the same
 * data URL, and the module cache would answer the second import with the first
 * case's already evaluated module — the script would not run again.
 */
let evaluationSequence = 0;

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

describe("frontend plugin loader: catalogs that never became the reference", () => {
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

  it("keeps the running build when the newer catalog fails", async () => {
    // Reviewer repro (case 1): the response that superseded this load carried
    // A with `frontend_entry: null`, and that stale record used to remove the
    // runtime even though the newer request returned 503 and no snapshot was
    // accepted.
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        sdk_version: "1.0.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];

    let releaseOwn!: (response: Response) => void;
    const own = new Promise<Response>((resolve) => {
      releaseOwn = resolve;
    });
    let releaseNewer!: (response: Response) => void;
    const newer = new Promise<Response>((resolve) => {
      releaseNewer = resolve;
    });

    let listCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        const m = url.match(/\/frontend_plugin\/([^/]+)\/files\/(.+)$/);
        const version = (m?.[2] ?? "").replace("dist/", "").replace(".js", "");
        return new Response(sources.register(version), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        // 1: loadAllPlugins' own list; 2: the reload's list.
        if (listCalls === 1) return jsonResponse(installed);
        if (listCalls === 2) return own;
        return newer;
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    if (sources.ran.length === 0) await loadPawApp("A");
    const reloadA = reloadFrontendPlugin("A");
    await new Promise((resolve) => setTimeout(resolve, 0));
    const newerList = fetchFrontendPlugins();
    await new Promise((resolve) => setTimeout(resolve, 0));

    // The newer request fails; the superseded one says A lost its entry.
    releaseNewer(new Response("boom", { status: 503 }));
    releaseOwn(jsonResponse([plugin("A", "app", null)]));

    await expect(reloadA).rejects.toThrow(/superseded/);
    await newerList.catch(() => {});
    await __flushLoads();

    // The page the user is on survives, and no replacement build ran.
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    expect(sources.ran).toEqual(["1.0.0"]);
    sources.restore();
  });

  it("keeps the running build when an accepted list predates the superseding request", async () => {
    // Reviewer repro (case 2a): a list that omits A is accepted while A still
    // runs, and only then does a newer request supersede this load and fail.
    // That accepted list is not the settled reference either — the request
    // that replaced it never landed, so nothing confirmed A was removed.
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        sdk_version: "1.0.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];

    const releases: Array<(response: Response) => void> = [];
    const deferred = () =>
      new Promise<Response>((resolve) => {
        releases.push(resolve);
      });
    const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

    let handingOut = false;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        const m = url.match(/\/frontend_plugin\/([^/]+)\/files\/(.+)$/);
        const version = (m?.[2] ?? "").replace("dist/", "").replace(".js", "");
        return new Response(sources.register(version), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        return handingOut ? deferred() : jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    if (sources.ran.length === 0) await loadPawApp("A");
    expect(sources.ran).toEqual(["1.0.0"]);
    handingOut = true;

    const reloadA = reloadFrontendPlugin("A");
    await tick();
    // releases[0] is this load's own list.

    // An intermediate list omits A, and it is the newest request at this
    // point, so it is accepted — while /apps/A keeps running.
    const middle = fetchFrontendPlugins();
    await tick();
    releases[1](jsonResponse([]));
    await middle;
    await tick();
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );

    // A newer request supersedes that list, then this load's own answer
    // arrives and is stale. It reports A without an entry.
    const newer = fetchFrontendPlugins();
    const newerSettled = newer.catch(() => {});
    await tick();
    releases[0](jsonResponse([plugin("A", "app", null)]));
    await tick();

    // The superseding request fails. Its absence is not evidence that A is
    // gone, no matter that an earlier list had already been accepted.
    releases[2](new Response("boom", { status: 503 }));

    await expect(reloadA).rejects.toThrow(/superseded/);
    await newerSettled;
    await __flushLoads();

    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    expect(sources.ran).toEqual(["1.0.0"]);
    sources.restore();
  });

  it("stops waiting once the allowed chain is used up", async () => {
    // Reviewer repro (case 2b): the newest accepted list omits A while /apps/A
    // still runs. Each further list supersedes the previous one, and the
    // request after the last one is never answered. The load must stop once its
    // waits are spent — not hang on the parked request — and must not use any
    // earlier list to remove the running build.
    const sources = serveRealSources();
    const installed = [
      {
        ...plugin("A", "app", "dist/1.0.0.js"),
        sdk_version: "1.0.0",
        sdk_capabilities: ["themeTokens"],
      },
    ];

    const releases: Array<(response: Response) => void> = [];
    const deferred = () =>
      new Promise<Response>((resolve) => {
        releases.push(resolve);
      });
    const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

    let handingOut = false;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        const m = url.match(/\/frontend_plugin\/([^/]+)\/files\/(.+)$/);
        const version = (m?.[2] ?? "").replace("dist/", "").replace(".js", "");
        return new Response(sources.register(version), { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        return handingOut ? deferred() : jsonResponse(installed);
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await loadAllPlugins();
    if (sources.ran.length === 0) await loadPawApp("A");
    expect(sources.ran).toEqual(["1.0.0"]);
    handingOut = true;

    // The accepted list omits A, yet the app route stays registered: a list
    // only rewrites the records, it does not touch a running runtime.
    const omitted = fetchFrontendPlugins();
    await tick();
    releases[0](jsonResponse([]));
    await omitted;
    await tick();
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );

    const reloadA = reloadFrontendPlugin("A");
    await tick();
    // releases[1] is this load's own list.

    // Walk the chain one request at a time: each release lets the loader move
    // to the next request, so every wait really is spent on a request that a
    // later one then replaces.
    const second = fetchFrontendPlugins();
    await tick();
    releases[1](jsonResponse([]));
    await tick();

    const third = fetchFrontendPlugins();
    await tick();
    releases[2](jsonResponse([]));
    await tick();

    const fourth = fetchFrontendPlugins();
    await tick();
    releases[3](jsonResponse([]));

    // The next request is never answered. Once the allowed waits are spent the
    // load must stop anyway: report the reload as superseded, leave the running
    // build alone, and never execute a replacement entry.
    await expect(reloadA).rejects.toThrow(/superseded/);
    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    expect(sources.ran).toEqual(["1.0.0"]);

    // Release the parked request so teardown can drain it.
    releases[4](jsonResponse([]));
    await Promise.allSettled([second, third, fourth]);
    await __flushLoads();

    expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
      "/apps/A",
    );
    expect(sources.ran).toEqual(["1.0.0"]);
    sources.restore();
  });
});
