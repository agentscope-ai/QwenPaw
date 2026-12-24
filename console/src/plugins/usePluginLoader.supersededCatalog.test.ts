// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { routeRegistry } from "./registry/store";
import { getPluginSdkDeclaration } from "./registry/pluginSdk";
import {
  __flushLoads,
  fetchFrontendPlugins,
  loadAllPlugins,
  loadPawApp,
  reloadFrontendPlugin,
} from "./usePluginLoader";
import {
  buildPluginRecord,
  createDeferred,
  entryVersionFromUrl,
  jsonResponse,
  mockPluginFetch,
  plugin,
  serveRealSources,
  setupPluginLoaderTest,
  teardownPluginLoaderTest,
} from "./usePluginLoader.testUtils";

vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

describe("frontend plugin loader superseded catalogs", () => {
  beforeEach(async () => {
    await setupPluginLoaderTest({ registerRouteGlobal: true });
  });

  afterEach(async () => {
    await teardownPluginLoaderTest();
  });

  it("keeps the record in hand when the newer list fails", async () => {
    const sources = serveRealSources({ registerRoute: false });
    const second = createDeferred<Response>();
    let listCalls = 0;
    mockPluginFetch({
      entry: (url) =>
        new Response(sources.register(entryVersionFromUrl(url)), {
          status: 200,
        }),
      list: () => {
        listCalls += 1;
        if (listCalls === 1)
          return jsonResponse([buildPluginRecord("A", "1.0.0")]);
        if (listCalls === 2) return second.promise;
        return new Response("boom", { status: 500 });
      },
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });

    const reloadA = reloadFrontendPlugin("A");
    await new Promise((resolve) => setTimeout(resolve, 0));
    await fetchFrontendPlugins().catch(() => undefined);
    second.resolve(jsonResponse([buildPluginRecord("A", "2.0.0")]));

    await expect(reloadA).rejects.toThrow(/superseded/i);
    expect(sources.ran).toEqual(["1.0.0"]);
    sources.restore();
  });

  it.each([
    ["lists an older build", false],
    ["omits the plugin", true],
  ] as const)(
    "resolves the reload to the newest build when a superseded catalog %s",
    async (_label, includesB) => {
      const sources = serveRealSources();
      const initial = includesB
        ? [buildPluginRecord("A", "1.0.0"), plugin("B", "app")]
        : [buildPluginRecord("A", "1.0.0")];
      const latest = includesB
        ? [buildPluginRecord("A", "2.0.0"), plugin("B", "app")]
        : [buildPluginRecord("A", "2.0.0")];
      const second = createDeferred<Response>();
      let listCalls = 0;
      mockPluginFetch({
        entry: (url) =>
          new Response(sources.register(entryVersionFromUrl(url)), {
            status: 200,
          }),
        list: () => {
          listCalls += 1;
          if (listCalls === 1) return jsonResponse(initial);
          if (listCalls === 2) return second.promise;
          return jsonResponse(latest);
        },
      });

      await expect(loadAllPlugins()).resolves.toEqual({
        loaded: includesB ? 2 : 1,
        failed: [],
      });
      const reloadA = reloadFrontendPlugin("A");
      await new Promise((resolve) => setTimeout(resolve, 0));
      if (includesB) {
        await expect(reloadFrontendPlugin("B")).resolves.toBe(true);
      } else {
        await fetchFrontendPlugins();
      }
      second.resolve(
        jsonResponse(
          includesB ? [plugin("B", "app")] : [buildPluginRecord("A", "1.0.0")],
        ),
      );
      await new Promise((resolve) => setTimeout(resolve, 0));
      if (includesB) await fetchFrontendPlugins();

      await expect(reloadA).resolves.toBe(true);
      expect(sources.ran.filter((version) => version !== "index")).toEqual([
        "1.0.0",
        "2.0.0",
      ]);
      expect(routeRegistry.snapshot().map((row) => row.path)).toContain(
        "/apps/A",
      );
      sources.restore();
    },
  );

  it("imports the settled entry when the record went stale mid-fetch", async () => {
    const sources = serveRealSources({ registerRoute: false });
    const heldEntry = createDeferred<Response>();
    let listCalls = 0;
    let entryFetches = 0;
    mockPluginFetch({
      entry: (url) => {
        entryFetches += 1;
        if (entryFetches === 2) return heldEntry.promise;
        return new Response(sources.register(entryVersionFromUrl(url)), {
          status: 200,
        });
      },
      list: () => {
        listCalls += 1;
        if (listCalls === 1)
          return jsonResponse([buildPluginRecord("A", "1.0.0")]);
        if (listCalls === 2)
          return jsonResponse([buildPluginRecord("A", "2.0.0")]);
        return jsonResponse([buildPluginRecord("A", "3.0.0")]);
      },
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    const reloadA = reloadFrontendPlugin("A");
    await new Promise((resolve) => setTimeout(resolve, 0));
    await fetchFrontendPlugins();
    heldEntry.resolve(new Response(sources.register("2.0.0"), { status: 200 }));

    await expect(reloadA).resolves.toBe(true);
    expect(sources.ran).toEqual(["1.0.0", "3.0.0"]);
    sources.restore();
  });

  it("rejects extended roles after reinstalling an id without themeTokens", async () => {
    const sources = serveRealSources({ registerRoute: false });
    const declared = [
      buildPluginRecord("A", "1.2.0", { sdk_capabilities: ["themeTokens"] }),
    ];
    const undeclared = [plugin("A", "app")];
    let listCalls = 0;
    mockPluginFetch({
      entry: () => new Response(sources.register("1.2.0"), { status: 200 }),
      list: () => {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse(declared);
        if (listCalls === 2) return jsonResponse([]);
        return jsonResponse(undeclared);
      },
    });

    await loadAllPlugins();
    expect(getPluginSdkDeclaration("A")?.capabilities).toEqual(["themeTokens"]);
    await expect(loadPawApp("A")).rejects.toThrow(/not found/i);

    listCalls = 2;
    await loadPawApp("A").catch(() => undefined);
    await __flushLoads();
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
    sources.restore();
  });
});
