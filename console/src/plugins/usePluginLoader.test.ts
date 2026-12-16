// @vitest-environment jsdom
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PluginProvider, usePlugins } from "./PluginContext";
import { chatExtensions } from "./registry/chatExtensions";
import { routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  ensureFrontendPlugin,
  loadAllPlugins,
  loadPawApp,
  PawAppStartingError,
  reloadPawApp,
  resetPawAppLoaderForTests,
} from "./usePluginLoader";

vi.mock("./hostSdk/install", () => ({ installHostSdk: vi.fn() }));
vi.mock("../components/Chat/ToolCards/registerBuiltinCards", () => ({
  registerBuiltinCards: vi.fn(),
}));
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

async function advanceStartup(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
    await vi.dynamicImportSettled();
  });
}

describe("frontend plugin loader", () => {
  beforeEach(() => {
    resetPawAppLoaderForTests();
    routeRegistry.__resetForTests();
    harnessRegistry.syncCatalog([]);
    localStorage.removeItem("qwenpaw_auth_token");
    vi.restoreAllMocks();
    vi.mocked(loadHostUiDependencies).mockReset().mockResolvedValue(undefined);
    URL.createObjectURL = vi.fn(
      () => `data:text/javascript,${encodeURIComponent("export default true")}`,
    );
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    chatExtensions.disposeAll("partial");
    URL.createObjectURL = originalCreateObjectUrl;
    URL.revokeObjectURL = originalRevokeObjectUrl;
    delete (globalThis as typeof globalThis & { __registerNotes?: () => void })
      .__registerNotes;
  });

  it("loads every installed frontend plugin during startup", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock
      .mockResolvedValueOnce(
        jsonResponse([
          plugin("global-tools", "frontend"),
          plugin("notes", "app"),
        ]),
      )
      .mockResolvedValueOnce(jsonResponse({ backends: [] }))
      .mockImplementation(async () => new Response("export default true"));

    await expect(loadAllPlugins()).resolves.toEqual({
      loaded: 2,
      failed: [],
      pending: false,
    });
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(fetchMock.mock.calls[1][0]).toContain("/agents/backends");
    expect(loadHostUiDependencies).toHaveBeenCalledTimes(2);
  });

  it("recovers from a failed list and loads each frontend as it activates", async () => {
    vi.useFakeTimers();
    const early = plugin("early", "frontend");
    const late = plugin("late", "frontend");
    const snapshots = [
      new Response(null, { status: 503 }),
      jsonResponse({ pending: true, plugins: [] }),
      jsonResponse({
        pending: true,
        plugins: [early, { ...late, status: "registered" }],
      }),
      jsonResponse({ pending: false, plugins: [early, late] }),
    ];
    const scripts: string[] = [];
    let requests = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const path = String(url);
      if (path.endsWith("/frontend_plugin?startup=1"))
        return snapshots[requests++];
      if (path.endsWith("/agents/backends"))
        return jsonResponse({ backends: [] });
      scripts.push(path);
      return new Response("export default true");
    });
    const { result } = renderHook(usePlugins, { wrapper: PluginProvider });
    await advanceStartup(1000);
    expect(result.current.loading).toBe(false);
    await advanceStartup(6000);
    expect(scripts).toEqual([expect.stringContaining("/early/files/")]);
    await advanceStartup(3000);
    expect(scripts).toHaveLength(2);
    expect(scripts[1]).toContain("/late/files/");
    await advanceStartup(6000);
    expect(requests).toBe(4);
  });

  it("cleans up partial registrations before retrying a failed script", async () => {
    vi.stubGlobal("registerButton", () =>
      chatExtensions.addSenderPrefix("partial", { id: "edit", node: "Edit" }),
    );
    const plugins = [plugin("partial", "frontend")];
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ pending: true, plugins }))
      .mockResolvedValueOnce(jsonResponse({ backends: [] }))
      .mockResolvedValueOnce(new Response(""))
      .mockResolvedValueOnce(jsonResponse({ pending: false, plugins }))
      .mockResolvedValueOnce(jsonResponse({ backends: [] }))
      .mockResolvedValueOnce(new Response(""));
    const script = "data:text/javascript,globalThis.registerButton()";
    vi.mocked(URL.createObjectURL)
      .mockReturnValueOnce(`${script};throw new Error('failed')`)
      .mockReturnValueOnce(script);
    expect((await loadAllPlugins()).failed).toHaveLength(1);
    expect((await loadAllPlugins()).loaded).toBe(1);
    expect(chatExtensions.getListSnapshot()["sender.prefix"]).toHaveLength(1);
  });

  it("stops startup retries on unmount or timeout", async () => {
    vi.useFakeTimers();
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url) =>
        String(url).endsWith("/agents/backends")
          ? jsonResponse({ backends: [] })
          : jsonResponse({ pending: true, plugins: [] }),
      );
    const first = renderHook(usePlugins, { wrapper: PluginProvider });
    await advanceStartup(1000);
    first.unmount();
    fetchMock.mockClear();
    await advanceStartup(6000);
    expect(fetchMock).not.toHaveBeenCalled();

    renderHook(usePlugins, { wrapper: PluginProvider });
    await advanceStartup(1000);
    vi.setSystemTime(Date.now() + 300_000);
    await advanceStartup(3000);
    fetchMock.mockClear();
    await advanceStartup(6000);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("waits for shared UI dependencies before evaluating a plugin", async () => {
    let ready!: () => void;
    vi.mocked(loadHostUiDependencies).mockReturnValueOnce(
      new Promise<void>((resolve) => {
        ready = resolve;
      }),
    );
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse([plugin("tools", "frontend")]))
      .mockResolvedValueOnce(jsonResponse({ backends: [] }))
      .mockResolvedValueOnce(new Response("export default true"));

    const loading = loadAllPlugins();
    await vi.waitFor(() => expect(loadHostUiDependencies).toHaveBeenCalled());
    const concurrent = ensureFrontendPlugin("tools");
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    ready();
    await concurrent;
    await expect(loading).resolves.toMatchObject({ loaded: 1, failed: [] });
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
  });

  it("reports preparation failures without evaluating the plugin", async () => {
    vi.mocked(loadHostUiDependencies).mockRejectedValueOnce(
      new Error("UI chunk unavailable"),
    );
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse([plugin("tools", "frontend")]))
      .mockResolvedValueOnce(jsonResponse({ backends: [] }))
      .mockResolvedValueOnce(new Response("export default true"));

    const summary = await loadAllPlugins();
    expect(summary.loaded).toBe(0);
    expect(summary.failed).toEqual(["tools: Error: UI chunk unavailable"]);
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });

  it("loads an enabled Harness and skips a disabled Harness", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url) => {
        const path = String(url);
        if (path.endsWith("/frontend_plugin?startup=1")) {
          return jsonResponse([
            {
              ...plugin("active-harness", "general"),
              harnesses: ["active"],
              enabled: true,
              status: "active",
            },
            {
              ...plugin("disabled-harness", "general"),
              harnesses: ["disabled"],
              enabled: false,
              status: "disabled",
            },
          ]);
        }
        if (path.includes("/agents/backends")) {
          return jsonResponse({
            backends: [
              {
                id: "active",
                plugin_id: "active-harness",
                status: "available",
              },
              {
                id: "disabled",
                plugin_id: "disabled-harness",
                status: "disabled",
              },
            ],
          });
        }
        return new Response("export default true");
      });

    await expect(loadAllPlugins()).resolves.toEqual({
      loaded: 1,
      failed: [],
      pending: false,
    });
    const scripts = fetchMock.mock.calls
      .map(([url]) => String(url))
      .filter((url) => url.includes("/files/"));
    expect(scripts).toHaveLength(1);
    expect(scripts[0]).toContain("active-harness/files/");
  });

  it("waits for discovery only on the explicit backend signal", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        Response.json(
          { detail: { code: "PAWAPP_DISCOVERING" } },
          { status: 503 },
        ),
      )
      .mockResolvedValueOnce(jsonResponse([]));

    await expect(loadPawApp("creator")).rejects.toBeInstanceOf(
      PawAppStartingError,
    );
    await expect(loadPawApp("creator")).rejects.toThrow("not found: creator");
    expect(fetchMock).toHaveBeenLastCalledWith(
      expect.stringContaining("/frontend_plugin?pawapp_id=creator"),
      expect.any(Object),
    );
    expect(loadHostUiDependencies).not.toHaveBeenCalled();
  });

  it("reports a registered PawApp as starting without fetching its entry", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        jsonResponse([{ ...plugin("notes", "app"), status: "registered" }]),
      );

    await expect(loadPawApp("notes")).rejects.toMatchObject({
      name: "PawAppStartingError",
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(loadHostUiDependencies).not.toHaveBeenCalled();
  });

  it("loads a newly installed PawApp and exposes its route immediately", async () => {
    const runtimeGlobal = globalThis as typeof globalThis & {
      __registerNotes?: () => void;
    };
    runtimeGlobal.__registerNotes = () => {
      routeRegistry.add("notes", {
        id: "notes.page",
        path: "/apps/notes",
        component: () => null,
      });
    };
    URL.createObjectURL = vi.fn(
      () =>
        `data:text/javascript,${encodeURIComponent(
          "globalThis.__registerNotes()",
        )}`,
    );
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock
      .mockResolvedValueOnce(jsonResponse([plugin("notes", "app")]))
      .mockResolvedValueOnce(jsonResponse({ backends: [] }))
      .mockResolvedValueOnce(new Response("globalThis.__registerNotes()"));

    await expect(loadPawApp("notes")).resolves.toBeUndefined();
    expect(loadHostUiDependencies).toHaveBeenCalledTimes(1);
    expect(routeRegistry.snapshot()).toMatchObject([
      { id: "notes.page", path: "/apps/notes", source: "notes" },
    ]);
  });

  it("deduplicates concurrent loads and allows retry after failure", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock
      .mockResolvedValueOnce(jsonResponse([plugin("notes", "app")]))
      .mockResolvedValueOnce(jsonResponse({ backends: [] }))
      .mockResolvedValueOnce(new Response("missing", { status: 503 }));

    const first = loadPawApp("notes");
    expect(loadPawApp("notes")).toBe(first);
    await expect(first).rejects.toThrow("HTTP 503");

    fetchMock
      .mockResolvedValueOnce(jsonResponse([plugin("notes", "app")]))
      .mockResolvedValueOnce(jsonResponse({ backends: [] }))
      .mockImplementationOnce(async () => {
        routeRegistry.add("notes", {
          id: "notes.page",
          path: "/apps/notes",
          component: () => null,
        });
        return new Response("export default true");
      });

    await expect(loadPawApp("notes")).resolves.toBeUndefined();
  });

  it("force reloads an already registered PawApp route", async () => {
    const oldComponent = () => null;
    const newComponent = () => null;
    routeRegistry.add("notes", {
      id: "notes.page",
      path: "/apps/notes",
      component: oldComponent,
    });
    const runtimeGlobal = globalThis as typeof globalThis & {
      __registerUpdatedNotes?: () => void;
    };
    runtimeGlobal.__registerUpdatedNotes = () => {
      routeRegistry.add("notes", {
        id: "notes.page",
        path: "/apps/notes",
        component: newComponent,
      });
    };
    URL.createObjectURL = vi.fn(
      () =>
        `data:text/javascript,${encodeURIComponent(
          "globalThis.__registerUpdatedNotes()",
        )}`,
    );
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock
      .mockResolvedValueOnce(jsonResponse([plugin("notes", "app")]))
      .mockResolvedValueOnce(jsonResponse({ backends: [] }))
      .mockResolvedValueOnce(new Response("updated"));

    await expect(reloadPawApp("notes")).resolves.toBeUndefined();
    expect(loadHostUiDependencies).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(routeRegistry.snapshot()[0].Component).toBe(newComponent);
    expect(routeRegistry.snapshot()[0].Component).not.toBe(oldComponent);
  });
});
