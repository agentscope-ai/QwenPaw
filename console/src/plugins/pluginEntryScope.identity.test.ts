// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";

import { createScopedPluginScope } from "./pluginEntryScope";
import type { Disposable } from "./registry/types";

function baseWindowWithHost(host: Record<string, unknown>): Window {
  const base = Object.create(window) as Window & { QwenPaw?: unknown };
  Object.defineProperty(base, "QwenPaw", {
    configurable: true,
    value: host,
  });
  return base;
}

describe("scoped plugin SDK wrapper identity", () => {
  it("reuses the bound SDK, namespaces and methods within one entry", () => {
    const registerPage = vi.fn<() => Disposable>(() => ({
      dispose: vi.fn(),
    }));
    const ui = { registerPage, chat: { send: vi.fn() } };
    const rawSdk = { appId: "alpha", ui, api: { get: vi.fn() } };
    const forApp = vi.fn(() => rawSdk);
    const scope = createScopedPluginScope(
      baseWindowWithHost({ paw: { forApp } }),
      "alpha",
      () => true,
    );
    const paw = (
      scope.window as unknown as {
        QwenPaw: {
          paw: { forApp: (appId: string) => Record<string, unknown> };
        };
      }
    ).QwenPaw.paw;
    const first = paw.forApp("alpha") as {
      appId: string;
      ui: { registerPage: () => Disposable; chat: object };
      api: object;
    };
    const second = paw.forApp("alpha") as typeof first;
    expect(first).toBe(second);
    expect(first.ui).toBe(second.ui);
    expect(first.ui.registerPage).toBe(second.ui.registerPage);
    expect(first.ui.chat).toBe(second.ui.chat);
    expect(first.api).toBe(second.api);
    expect(paw.forApp).toBe(paw.forApp);
    expect(forApp).toHaveBeenCalledTimes(2);
  });

  it("keeps wrappers isolated per entry and revokes saved handles", () => {
    let currentA = true;
    const currentB = true;
    const registerPage = vi.fn<() => Disposable>(() => ({
      dispose: vi.fn(),
    }));
    const rawSdk = {
      appId: "alpha",
      ui: { registerPage },
      api: { get: vi.fn() },
    };
    const host = { paw: { forApp: () => rawSdk } };
    const scopeA = createScopedPluginScope(
      baseWindowWithHost(host),
      "alpha",
      () => currentA,
    );
    const scopeB = createScopedPluginScope(
      baseWindowWithHost(host),
      "alpha",
      () => currentB,
    );
    type ScopedPaw = {
      QwenPaw: {
        paw: {
          forApp: (appId: string) => { ui: { registerPage: () => Disposable } };
        };
      };
    };
    const sdkA = (scopeA.window as unknown as ScopedPaw).QwenPaw.paw.forApp(
      "alpha",
    );
    const sdkB = (scopeB.window as unknown as ScopedPaw).QwenPaw.paw.forApp(
      "alpha",
    );
    expect(sdkA).not.toBe(sdkB);
    expect(sdkA.ui.registerPage).not.toBe(sdkB.ui.registerPage);

    sdkA.ui.registerPage();
    expect(registerPage).toHaveBeenCalledTimes(1);
    currentA = false;
    expect(() => sdkA.ui.registerPage()).not.toThrow();
    expect(registerPage).toHaveBeenCalledTimes(1);
    sdkB.ui.registerPage();
    expect(registerPage).toHaveBeenCalledTimes(2);
  });
});
