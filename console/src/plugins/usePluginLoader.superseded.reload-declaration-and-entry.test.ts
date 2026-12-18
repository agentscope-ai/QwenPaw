// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  __flushLoads,
  ensureFrontendPlugin,
  fetchFrontendPlugins,
  loadAllPlugins,
  reloadFrontendPlugin,
  resetPawAppLoaderForTests,
} from "./usePluginLoader";
import {
  clearPluginSdkDeclarations,
  getPluginSdkDeclaration,
} from "./registry/pluginSdk";

vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

const originalCreateObjectUrl = URL.createObjectURL;
const originalRevokeObjectUrl = URL.revokeObjectURL;

/** Module-wide, so two cases cannot share a cached data URL. */
let blobSeq = 0;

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
function build(version: string, capabilities: string[] = ["themeTokens"]) {
  return [
    {
      ...plugin("A", "app"),
      frontend_entry: `dist/${version}.js`,
      sdk_version: version,
      sdk_capabilities: capabilities,
    },
  ];
}

function undeclared() {
  return [{ ...plugin("A", "app"), frontend_entry: "dist/2.0.0.js" }];
}

const REGISTER_A = 'globalThis.__registerRoute("A");';

describe("frontend plugin loader: the running build owns the declaration", () => {
  const runtime = globalThis as typeof globalThis & {
    __registerRoute?: (source: string) => void;
  };

  beforeEach(async () => {
    await __flushLoads();
    resetPawAppLoaderForTests();
    routeRegistry.__resetForTests();
    harnessRegistry.syncCatalog([]);
    clearPluginSdkDeclarations();
    localStorage.removeItem("qwenpaw_auth_token");
    vi.restoreAllMocks();
    vi.mocked(loadHostUiDependencies).mockReset().mockResolvedValue(undefined);
    URL.createObjectURL = vi.fn(() => {
      blobSeq += 1;
      return `data:text/javascript,${encodeURIComponent(
        REGISTER_A,
      )}//${blobSeq}`;
    });
    URL.revokeObjectURL = vi.fn();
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
    delete (globalThis as typeof globalThis & { __hold?: unknown }).__hold;
    delete (globalThis as typeof globalThis & { __entered?: unknown })
      .__entered;
  });

  it("keeps the running build's declaration when the replacement never loads", async () => {
    // Reviewer repro: the catalog lowers A to 1.1.0 without the capability and
    // the new entry answers 500. The old build keeps running, so the old
    // declaration has to stay; writing the catalog's one on refresh made the
    // live 1.2.0 build answer capability checks as its replacement.
    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        if (url.includes("dist/1.1.0.js"))
          return new Response("nope", { status: 500 });
        return new Response(REGISTER_A, { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse(build("1.2.0"));
        return jsonResponse(build("1.1.0", []));
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.2.0");

    await expect(reloadFrontendPlugin("A")).rejects.toThrow(/500/);

    // Still the running build, still its declaration.
    expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
      "/apps/A",
    ]);
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.2.0");
    expect(getPluginSdkDeclaration("A")?.capabilities).toEqual(["themeTokens"]);
  });

  it("drops the old declaration when a reloaded build declares nothing", async () => {
    // Reviewer repro (the other direction): the new build removes its SDK
    // block. It runs, so it must stop answering capability checks with the
    // capabilities of the build it replaced.
    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) return new Response(REGISTER_A);
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls === 1 ? build("1.2.0") : undeclared());
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.2.0");

    await expect(reloadFrontendPlugin("A")).resolves.toBe(true);

    expect(getPluginSdkDeclaration("A")).toBeUndefined();
  });

  it("retries with the new entry when the old one answers 404", async () => {
    // Reviewer repro: A's entry moves while the old one is being fetched. The
    // old URL 404s, which says nothing about the new build, so the load has to
    // continue from the record the newest catalog carries instead of failing.
    const entryRequests: string[] = [];
    let oldEntryCalls = 0;
    let releaseOld!: (response: Response) => void;
    const heldOld = new Promise<Response>((resolve) => {
      releaseOld = resolve;
    });
    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryRequests.push(url);
        if (url.includes("dist/2.0.0.js"))
          return new Response(REGISTER_A, { status: 200 });
        oldEntryCalls += 1;
        if (oldEntryCalls === 1)
          return new Response(REGISTER_A, { status: 200 });
        if (oldEntryCalls === 2) return heldOld;
        return new Response("gone", { status: 404 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls === 3 ? build("2.0.0") : build("1.0.0"));
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });

    const reloadA = reloadFrontendPlugin("A");
    await new Promise((resolve) => setTimeout(resolve, 0));
    // The catalog moves A to the new entry while its old one is in flight.
    await fetchFrontendPlugins();
    releaseOld(new Response("gone", { status: 404 }));

    await expect(reloadA).resolves.toBe(true);
    expect(entryRequests.some((url) => url.includes("dist/2.0.0.js"))).toBe(
      true,
    );
    expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
      "/apps/A",
    ]);
  });

  it("never requests /files/null when the newest record drops its entry", async () => {
    // Reviewer repro: the record in hand is still 1.0.0 while the newest one
    // has `frontend_entry: null`. The retry used to hand that record straight
    // to the import step, requesting `/files/null` and leaving the old route
    // behind. Both the first attempt and the retry now go through the same
    // "can this record run" check.
    const entryRequests: string[] = [];
    let releaseOld!: (response: Response) => void;
    const heldOld = new Promise<Response>((resolve) => {
      releaseOld = resolve;
    });
    let oldEntryCalls = 0;
    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryRequests.push(url);
        oldEntryCalls += 1;
        if (oldEntryCalls === 1)
          return new Response(REGISTER_A, { status: 200 });
        return heldOld;
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 3)
          return jsonResponse([
            { ...plugin("A", "app"), frontend_entry: null },
          ]);
        return jsonResponse(build("1.0.0"));
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });

    const reloadA = reloadFrontendPlugin("A");
    await new Promise((resolve) => setTimeout(resolve, 0));
    await fetchFrontendPlugins();
    releaseOld(new Response(REGISTER_A, { status: 200 }));

    await expect(reloadA).resolves.toBe(true);
    expect(entryRequests.some((url) => url.includes("/files/null"))).toBe(
      false,
    );
    expect(routeRegistry.snapshot()).toEqual([]);
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
  });

  it("keeps the declaration of the build being imported when a list lands mid-import", async () => {
    // Reviewer repro: a forced reload has already dropped the runtime, so the
    // id is briefly absent from `executedPluginIds` while the new build is
    // being evaluated. A list that lands in that window used to seed its own
    // declaration over the one installed for the build being imported, and the
    // build that finally ran answered capability checks as another version.
    let releaseEntry!: () => void;
    const held = new Promise<void>((resolve) => {
      releaseEntry = resolve;
    });
    let enteredEntry!: () => void;
    const entered = new Promise<void>((resolve) => {
      enteredEntry = resolve;
    });
    const hooks = globalThis as typeof globalThis & {
      __hold?: () => Promise<void>;
      __entered?: () => void;
    };
    hooks.__hold = () => held;
    hooks.__entered = enteredEntry;

    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) return new Response(REGISTER_A);
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse(build("1.0.0"));
        if (listCalls === 2) return jsonResponse(build("1.1.0"));
        return jsonResponse(build("2.0.0"));
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let stage = 0;
    URL.createObjectURL = vi.fn(() => {
      stage += 1;
      // `blobSeq` is module-wide: a per-test counter produced identical data
      // URLs across cases, and the module cache then served the earlier body
      // instead of running this case's entry.
      blobSeq += 1;
      const body =
        stage === 1
          ? REGISTER_A
          : 'globalThis.__registerRoute("A"); globalThis.__entered?.(); await globalThis.__hold?.();';
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.0.0");

    const reloadA = reloadFrontendPlugin("A");
    // Wait for the entry to start evaluating, rather than sleeping a fixed
    // interval and hoping it got there.
    await entered;
    // The catalog moves to 2.0.0 while 1.1.0 is still being evaluated.
    await fetchFrontendPlugins();
    releaseEntry();

    await expect(reloadA).resolves.toBe(true);
    // The build that ran is 1.1.0, so its declaration is the one in force.
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.1.0");
  });

  it('returns to "no declaration" when a non-forced re-run fails', async () => {
    // Reviewer repro: the running build declares nothing and the replacement
    // declares `themeTokens`. `ensureFrontendPlugin` leaves the running build
    // alone when the import fails, so its declaration has to be the one it had
    // — not the one this failed attempt wrote.
    let listCalls = 0;
    let entryCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryCalls += 1;
        return entryCalls === 1
          ? new Response(REGISTER_A, { status: 200 })
          : new Response('throw new Error("boom");', { status: 200 });
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1)
          return jsonResponse([
            { ...plugin("A", "app"), frontend_entry: "dist/1.0.0.js" },
          ]);
        return jsonResponse(build("1.2.0"));
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let stage = 0;
    URL.createObjectURL = vi.fn(() => {
      stage += 1;
      blobSeq += 1;
      const body = stage === 1 ? REGISTER_A : 'throw new Error("boom");';
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(getPluginSdkDeclaration("A")).toBeUndefined();

    await expect(ensureFrontendPlugin("A")).rejects.toThrow(/boom/);

    expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
      "/apps/A",
    ]);
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
  });

  it("uninstalls when the newest list drops the plugin while its old entry 404s", async () => {
    // Reviewer repro: the newest list no longer carries A while A's old entry
    // is in flight, and that entry answers 404. The 200 path already treats a
    // record the newest list dropped as "not installed"; the error path now
    // reaches the same conclusion instead of reporting a 404 and keeping the
    // old route.
    let releaseOld!: (response: Response) => void;
    const heldOld = new Promise<Response>((resolve) => {
      releaseOld = resolve;
    });
    let entryCalls = 0;
    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) {
        entryCalls += 1;
        if (entryCalls === 1) return new Response(REGISTER_A, { status: 200 });
        return heldOld;
      }
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 3) return jsonResponse([]);
        return jsonResponse(build("1.0.0"));
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
      "/apps/A",
    ]);

    const reloadA = reloadFrontendPlugin("A");
    await new Promise((resolve) => setTimeout(resolve, 0));
    // The newest list no longer carries A, then the old entry 404s.
    await fetchFrontendPlugins();
    releaseOld(new Response("gone", { status: 404 }));

    await expect(reloadA).resolves.toBe(true);
    expect(routeRegistry.snapshot()).toEqual([]);
    expect(getPluginSdkDeclaration("A")).toBeUndefined();
  });

  it("does not let a failed startup import roll back a reload's declaration", async () => {
    // Reviewer repro (pre-existing): the startup load imports A directly and a
    // hot reload for the same id runs concurrently — the existing contract
    // allows that, because a late response must never overwrite a newer build.
    // When the older startup script failed afterwards, its rollback put 1.2.0
    // back over the 2.0.0 the reload had just installed: new routes, old
    // declaration.
    let releaseStartup!: () => void;
    const startupGate = new Promise<void>((resolve) => {
      releaseStartup = resolve;
    });
    let enteredStartup!: () => void;
    const startupEntered = new Promise<void>((resolve) => {
      enteredStartup = resolve;
    });
    const hooks = globalThis as typeof globalThis & {
      __holdStartup?: () => Promise<void>;
      __enteredStartup?: () => void;
    };
    hooks.__holdStartup = () => startupGate;
    hooks.__enteredStartup = enteredStartup;

    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) return new Response(REGISTER_A);
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls === 1 ? build("1.2.0") : build("2.0.0"));
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let stage = 0;
    URL.createObjectURL = vi.fn(() => {
      stage += 1;
      blobSeq += 1;
      const body =
        stage === 1
          ? 'globalThis.__registerRoute("A"); globalThis.__enteredStartup?.(); ' +
            'await globalThis.__holdStartup?.(); throw new Error("startup boom");'
          : REGISTER_A;
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    const startup = loadAllPlugins();
    await startupEntered;

    // The reload installs 2.0.0 while the older startup script is still
    // parked. That is the existing contract: a hot reload overtakes a stale
    // startup response.
    await expect(reloadFrontendPlugin("A")).resolves.toBe(true);
    expect(getPluginSdkDeclaration("A")?.version).toBe("2.0.0");

    // Now the older script fails. Its rollback must not touch the declaration
    // the reload installed.
    releaseStartup();
    await startup;
    expect(getPluginSdkDeclaration("A")?.version).toBe("2.0.0");
    expect(routeRegistry.snapshot().map((row) => row.path)).toEqual([
      "/apps/A",
    ]);

    delete (globalThis as typeof globalThis & { __holdStartup?: unknown })
      .__holdStartup;
    delete (globalThis as typeof globalThis & { __enteredStartup?: unknown })
      .__enteredStartup;
  });

  it("keeps the in-flight protection until the last import of an id ends", async () => {
    // Reviewer repro: two imports of A overlap, and they shared one entry in
    // `pendingImports`. The older one finished first and deleted that id, so a
    // list refresh no longer knew A was still being evaluated and seeded 3.0.0
    // over the declaration 2.0.0 was installing.
    let releaseStartup!: () => void;
    const startupGate = new Promise<void>((resolve) => {
      releaseStartup = resolve;
    });
    let enteredStartup!: () => void;
    const startupEntered = new Promise<void>((resolve) => {
      enteredStartup = resolve;
    });
    let releaseReload!: () => void;
    const reloadGate = new Promise<void>((resolve) => {
      releaseReload = resolve;
    });
    let enteredReload!: () => void;
    const reloadEntered = new Promise<void>((resolve) => {
      enteredReload = resolve;
    });
    const hooks = globalThis as typeof globalThis & {
      __holdStartup?: () => Promise<void>;
      __enteredStartup?: () => void;
      __holdReload?: () => Promise<void>;
      __enteredReload?: () => void;
    };
    hooks.__holdStartup = () => startupGate;
    hooks.__enteredStartup = enteredStartup;
    hooks.__holdReload = () => reloadGate;
    hooks.__enteredReload = enteredReload;

    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) return new Response(REGISTER_A);
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        if (listCalls === 1) return jsonResponse(build("1.2.0"));
        if (listCalls === 2) return jsonResponse(build("2.0.0"));
        return jsonResponse(build("3.0.0"));
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let stage = 0;
    URL.createObjectURL = vi.fn(() => {
      stage += 1;
      blobSeq += 1;
      const body =
        stage === 1
          ? 'globalThis.__registerRoute("A"); globalThis.__enteredStartup?.(); ' +
            'await globalThis.__holdStartup?.(); throw new Error("startup boom");'
          : 'globalThis.__registerRoute("A"); globalThis.__enteredReload?.(); ' +
            "await globalThis.__holdReload?.();";
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    const startup = loadAllPlugins();
    await startupEntered;

    const reload = reloadFrontendPlugin("A");
    await reloadEntered;

    // The older import fails while the newer one is still evaluating.
    releaseStartup();
    await startup;

    // A list refresh lands in that window. A is still importing, so the list
    // must not seed its declaration.
    await fetchFrontendPlugins();
    releaseReload();
    await expect(reload).resolves.toBe(true);

    expect(getPluginSdkDeclaration("A")?.version).toBe("2.0.0");

    for (const key of [
      "__holdStartup",
      "__enteredStartup",
      "__holdReload",
      "__enteredReload",
    ] as const) {
      delete (globalThis as Record<string, unknown>)[key];
    }
  });

  it("tells two imports apart when they declare the same thing", async () => {
    // Reviewer repro: ownership was decided by comparing the declaration's
    // contents, so two builds that both declare 2.0.0 + themeTokens looked like
    // the same writer. The older import then failed and put 1.2.0 back.
    let releaseSecond!: () => void;
    const secondGate = new Promise<void>((resolve) => {
      releaseSecond = resolve;
    });
    let enteredSecond!: () => void;
    const secondEntered = new Promise<void>((resolve) => {
      enteredSecond = resolve;
    });
    const hooks = globalThis as typeof globalThis & {
      __holdSecond?: () => Promise<void>;
      __enteredSecond?: () => void;
    };
    hooks.__holdSecond = () => secondGate;
    hooks.__enteredSecond = enteredSecond;

    let listCalls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/files/")) return new Response(REGISTER_A);
      if (url.includes("/frontend_plugin")) {
        listCalls += 1;
        return jsonResponse(listCalls === 1 ? build("1.2.0") : build("2.0.0"));
      }
      if (url.includes("/agents/backends"))
        return jsonResponse({ backends: [] });
      return new Response("export default true", { status: 200 });
    });

    let stage = 0;
    URL.createObjectURL = vi.fn(() => {
      stage += 1;
      blobSeq += 1;
      const body =
        stage === 1
          ? REGISTER_A
          : stage === 2
          ? 'globalThis.__registerRoute("A"); globalThis.__enteredSecond?.(); ' +
            'await globalThis.__holdSecond?.(); throw new Error("second boom");'
          : REGISTER_A;
      return `data:text/javascript,${encodeURIComponent(body)}//${blobSeq}`;
    });

    // A runs 1.2.0.
    await expect(loadAllPlugins()).resolves.toEqual({ loaded: 1, failed: [] });
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.2.0");

    // The catalog moves to 2.0.0 while that build keeps running.
    await fetchFrontendPlugins();
    expect(getPluginSdkDeclaration("A")?.version).toBe("1.2.0");

    // A second startup load evaluates 2.0.0 and parks inside the import.
    const second = loadAllPlugins();
    await secondEntered;

    // A reload of the same build (same version and capabilities) finishes.
    await expect(reloadFrontendPlugin("A")).resolves.toBe(true);
    expect(getPluginSdkDeclaration("A")?.version).toBe("2.0.0");

    // The older import now fails. Identical contents are not the same writer.
    releaseSecond();
    await second;
    expect(getPluginSdkDeclaration("A")?.version).toBe("2.0.0");

    delete (globalThis as typeof globalThis & { __holdSecond?: unknown })
      .__holdSecond;
    delete (globalThis as typeof globalThis & { __enteredSecond?: unknown })
      .__enteredSecond;
  });
});
