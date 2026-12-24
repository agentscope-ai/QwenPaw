import { expect, vi } from "vitest";

import { chatExtensions } from "./registry/chatExtensions";
import { menuRegistry, routeRegistry } from "./registry/store";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import { __flushLoads, resetPawAppLoaderForTests } from "./usePluginLoader";
import { wrapPluginEntrySource } from "./pluginEntryScope";
import { clearPluginSdkDeclarations } from "./registry/pluginSdk";
import { installHostSdk } from "./hostSdk/install";
import { installHostExternals } from "./hostExternals";

const originalCreateObjectUrl = URL.createObjectURL;
const originalRevokeObjectUrl = URL.revokeObjectURL;
let entryUrlSequence = 0;

export function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

export function plugin(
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

export function buildPluginRecord(
  id: string,
  version: string,
  overrides: Record<string, unknown> = {},
) {
  return {
    ...plugin(id, "app"),
    frontend_entry: `dist/${version}.js`,
    sdk_version: version,
    sdk_capabilities: ["themeTokens"],
    ...overrides,
  };
}

export interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T | PromiseLike<T>) => void;
  reject: (reason?: unknown) => void;
}

export interface Gate<T> extends Promise<T> {
  open: (value?: T) => void;
}

export function createGate<T = void>(): Gate<T> {
  let open!: (value?: T) => void;
  const gate = new Promise<T>((resolve) => {
    open = (value) => resolve(value as T | PromiseLike<T>);
  }) as Gate<T>;
  gate.open = open;
  return gate;
}

export function entryVersionFromUrl(url: string): string {
  const match = url.match(/\/frontend_plugin\/([^/]+)\/files\/(.+)$/);
  return (match?.[2] ?? "").replace("dist/", "").replace(".js", "");
}

export function createDeferred<T = void>(): Deferred<T> {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

export async function waitForCondition(
  condition: () => unknown,
  options: { timeout?: number; interval?: number } = {},
): Promise<void> {
  const { timeout = 5000, interval = 5 } = options;
  await vi.waitFor(
    () => {
      expect(condition()).toBeTruthy();
    },
    { timeout, interval },
  );
}

export interface PluginFetchRoutes {
  list?: () => Response | Promise<Response>;
  entry?: (url: string) => Response | Promise<Response>;
  status?: (url: string) => Response | Promise<Response>;
  backends?: () => Response | Promise<Response>;
  other?: (url: string) => Response | Promise<Response>;
}

export function mockPluginFetch(routes: PluginFetchRoutes = {}) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.includes("/files/")) {
      return routes.entry
        ? await routes.entry(url)
        : new Response("export default true", { status: 200 });
    }
    if (url.includes("/frontend_plugin")) {
      return routes.list ? await routes.list() : jsonResponse([]);
    }
    if (url.includes("/plugins/") && url.includes("/status")) {
      return routes.status
        ? await routes.status(url)
        : jsonResponse({ enabled: true, status: "active" });
    }
    if (url.includes("/agents/backends")) {
      return routes.backends
        ? await routes.backends()
        : jsonResponse({ backends: [] });
    }
    return routes.other
      ? await routes.other(url)
      : new Response("export default true", { status: 200 });
  });
}

export interface EntrySourceServer {
  register: (source: string) => string;
  restore: () => void;
}

export function nextEntryDataUrl(body: string): string {
  entryUrlSequence += 1;
  return `data:text/javascript,${encodeURIComponent(
    body,
  )}//shared-${entryUrlSequence}`;
}

function padEntrySource(source: string, bySize: Map<number, string>): string {
  let padded = source;
  let wrapped = wrapPluginEntrySource(padded);
  while (bySize.has(new Blob([wrapped]).size)) {
    padded += " ";
    wrapped = wrapPluginEntrySource(padded);
  }
  bySize.set(new Blob([wrapped]).size, wrapped);
  return padded;
}

function createEntrySourceServer(
  buildBody: (source: string) => string = (source) => source,
): EntrySourceServer {
  const bySize = new Map<number, string>();
  const previous = URL.createObjectURL;
  URL.createObjectURL = vi.fn((blob: Blob) => {
    const body = bySize.get(blob.size);
    if (!body) throw new Error(`unrecognised entry body: ${blob.size} bytes`);
    return nextEntryDataUrl(body);
  });
  return {
    register: (source: string) => padEntrySource(buildBody(source), bySize),
    restore: () => {
      URL.createObjectURL = previous;
    },
  };
}

export function serveRawEntrySources(): EntrySourceServer {
  return createEntrySourceServer();
}

export const serveEntrySources = serveRawEntrySources;

export function serveRealSources(
  options: { registerRoute?: boolean } = {},
): EntrySourceServer & { ran: string[] } {
  const { registerRoute = true } = options;
  const ran: string[] = [];
  const runtime = globalThis as typeof globalThis & { __ran?: string[] };
  runtime.__ran = ran;
  const sources = createEntrySourceServer((version) => {
    if (version === "index") {
      return `globalThis.__ran.push("index");export default "index";`;
    }
    const route = registerRoute ? 'globalThis.__registerRoute("A");' : "";
    return `${route}globalThis.__ran.push(${JSON.stringify(
      version,
    )});export default ${JSON.stringify(version)};`;
  });
  return {
    ...sources,
    ran,
    restore: () => {
      sources.restore();
      delete runtime.__ran;
    },
  };
}

export function serveEntryMap(
  entries: Record<string, string>,
  installed: unknown[],
) {
  const sources = serveRawEntrySources();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    for (const [file, source] of Object.entries(entries)) {
      if (url.includes(file)) {
        return new Response(sources.register(source), { status: 200 });
      }
    }
    if (url.includes("/frontend_plugin")) return jsonResponse(installed);
    if (url.includes("/agents/backends")) return jsonResponse({ backends: [] });
    return new Response("export default true", { status: 200 });
  });
  return sources;
}

export interface PluginLoaderTestSetupOptions {
  resetChat?: boolean;
  resetMenu?: boolean;
  registerRouteGlobal?: boolean;
  defaultEntrySource?: string;
}

export async function setupPluginLoaderTest(
  options: PluginLoaderTestSetupOptions = {},
): Promise<void> {
  const {
    resetChat = false,
    resetMenu = false,
    registerRouteGlobal = false,
    defaultEntrySource = "export default true",
  } = options;
  await __flushLoads();
  resetPawAppLoaderForTests();
  routeRegistry.__resetForTests();
  harnessRegistry.syncCatalog([]);
  if (resetChat) chatExtensions.__resetForTests();
  if (resetMenu) menuRegistry.__resetForTests();
  clearPluginSdkDeclarations();
  (window as unknown as { QwenPaw?: unknown }).QwenPaw = undefined;
  installHostExternals();
  installHostSdk();
  localStorage.removeItem("qwenpaw_auth_token");
  vi.restoreAllMocks();
  vi.mocked(loadHostUiDependencies).mockReset().mockResolvedValue(undefined);
  URL.createObjectURL = vi.fn(() => nextEntryDataUrl(defaultEntrySource));
  URL.revokeObjectURL = vi.fn();
  if (registerRouteGlobal) {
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
  }
}

export async function teardownPluginLoaderTest(): Promise<void> {
  await __flushLoads();
  URL.createObjectURL = originalCreateObjectUrl;
  URL.revokeObjectURL = originalRevokeObjectUrl;
  delete (globalThis as typeof globalThis & { __registerRoute?: unknown })
    .__registerRoute;
}
