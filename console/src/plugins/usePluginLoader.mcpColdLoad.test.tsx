// @vitest-environment jsdom
/**
 * QWEN-102 regression: cold-load /mcp crash.
 *
 * The route-level load path (pages/Agent/MCP/useMCPPlugin.ts ->
 * ensureFrontendPlugin) can evaluate and render a plugin bundle before
 * PluginContext's idle-scheduled installHostSdk() attaches the host hooks.
 * The MCP bundle calls sdk.host.useSelectedAgent() during render
 * (plugins/protocol/mcp/frontend/index.tsx:14), so it throws
 * "useSelectedAgent is not a function" and the route error boundary shows
 * "Something went wrong".
 *
 * These tests pin the host-side ordering contract: once the route-level
 * loader resolves, plugin code must see an installed host SDK. They are
 * expected to FAIL on the unfixed code (red reproduction evidence).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";

import { installHostExternals } from "./hostExternals";
import { harnessRegistry } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import { routeRegistry } from "./registry/store";
import {
  ensureFrontendPlugin,
  resetPawAppLoaderForTests,
} from "./usePluginLoader";

vi.mock("./hostUiDependencies", () => ({
  loadHostUiDependencies: vi.fn(async () => undefined),
}));

const originalCreateObjectUrl = URL.createObjectURL;
const originalRevokeObjectUrl = URL.revokeObjectURL;

// Mirrors plugins/protocol/mcp/frontend/index.tsx:12-15: register a route
// wrap whose component reads the host hook during render.
const BUNDLE = [
  "const sdk = window.QwenPaw;",
  'sdk.route.wrap("qwenpaw-mcp", "core.mcp", () => {',
  "  function MCPManagement() {",
  "    const agent = sdk.host.useSelectedAgent();",
  '    return sdk.host.React.createElement("div", null, agent.id);',
  "  }",
  "  return MCPManagement;",
  "});",
].join("\n");

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function mockFetch(): void {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const path = String(url);
    if (path.endsWith("/frontend_plugin")) {
      return jsonResponse([
        {
          id: "qwenpaw-mcp",
          name: "MCP",
          plugin_type: "general",
          frontend_entry: "dist/index.js",
          enabled: true,
          status: "active",
        },
      ]);
    }
    if (path.includes("/agents/backends")) {
      return jsonResponse({ backends: [] });
    }
    return new Response(BUNDLE);
  });
}

describe("QWEN-102 route-level plugin load vs host SDK install", () => {
  beforeEach(() => {
    resetPawAppLoaderForTests();
    routeRegistry.__resetForTests();
    harnessRegistry.syncCatalog([]);
    localStorage.removeItem("qwenpaw_auth_token");
    vi.restoreAllMocks();
    vi.mocked(loadHostUiDependencies).mockReset().mockResolvedValue(undefined);
    // Startup state: hostExternals attached host (React etc.) but the
    // idle-scheduled installHostSdk() has NOT run yet.
    delete (window as { QwenPaw?: unknown }).QwenPaw;
    installHostExternals();
    routeRegistry.add("core", {
      id: "core.mcp",
      path: "/mcp",
      component: () => null,
    });
    URL.createObjectURL = vi.fn(
      () => `data:text/javascript,${encodeURIComponent(BUNDLE)}`,
    );
    URL.revokeObjectURL = vi.fn();
    mockFetch();
  });

  afterEach(async () => {
    URL.createObjectURL = originalCreateObjectUrl;
    URL.revokeObjectURL = originalRevokeObjectUrl;
    const { cleanup } = await import("@testing-library/react");
    cleanup();
    delete (window as { QwenPaw?: unknown }).QwenPaw;
  });

  it("renders the wrapped MCP route without a TypeError", async () => {
    await ensureFrontendPlugin("qwenpaw-mcp");
    const route = routeRegistry.snapshot().find((r) => r.id === "core.mcp");
    expect(route).toBeDefined();
    const { render } = await import("@testing-library/react");
    expect(() => render(React.createElement(route!.Component))).not.toThrow();
  });

  it("installs host hooks before the route-level load resolves", async () => {
    await ensureFrontendPlugin("qwenpaw-mcp");
    expect(typeof window.QwenPaw.host.useSelectedAgent).toBe("function");
    expect(typeof window.QwenPaw.host.useLocale).toBe("function");
  });
});
