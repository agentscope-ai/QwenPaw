import { chatExtensions } from "./registry/chatExtensions";
import {
  prepareBrowserSession,
  usesBrowserSession,
} from "./pawapp-sdk/browserSession";
/**
 * hostExternals.ts
 *
 * Exposes shared host dependencies and a reactive plugin registry on
 * `window.QwenPaw` so plugin bundles can register routes and tool renderers
 * without bundling their own copies of React / antd.
 *
 * Call `installHostExternals()` once at application startup (main.tsx).
 */

import React from "react";
import type { harnessNamespace } from "./harnesses";
import i18n from "../i18n";
import ReactDOM from "react-dom";
import type * as antd from "antd";
import type * as antdIcons from "@ant-design/icons";
import { getHostUiDependencies } from "./hostUiDependencies";
import { getApiUrl, getApiToken, getApiBaseUrl } from "../api/config";
import {
  buildAuditNamespace,
  buildMenuNamespace,
  buildRouteNamespace,
  buildSlotNamespace,
  type QwenPawAuditNamespace,
  type QwenPawMenuNamespace,
  type QwenPawRouteNamespace,
  type QwenPawSlotNamespace,
} from "./registry/sdk";
import { menuRegistry, routeRegistry } from "./registry/store";
import { combineDisposables, type Disposable } from "./registry/types";
import type {
  Localized,
  HostAgentInfo,
  HostSessionInfo,
  HostThemeMode,
  QwenPawChatNamespace,
} from "./types/qwenpaw";
import { pawSdkFactory } from "./pawapp-sdk";
import type { PawSdkFactory } from "./pawapp-sdk/types";
import {
  memoryBackendNamespace,
  type MemoryBackendNamespace,
} from "./memoryBackends";
import {
  settingsSearchNamespace,
  type SettingsSearchNamespace,
} from "./settingsSearch";

// ─────────────────────────────────────────────────────────────────────────────
// Public types
// ─────────────────────────────────────────────────────────────────────────────

/** Shared host dependencies exposed to plugin bundles via `window.QwenPaw.host`. */
export interface HostExternals {
  React: typeof React;
  ReactDOM: typeof ReactDOM;
  antd: typeof antd;
  antdIcons: typeof antdIcons;
  apiBaseUrl: string;
  getApiUrl: typeof getApiUrl;
  getApiToken: typeof getApiToken;
  prepareBrowserSession: typeof prepareBrowserSession;
  usesBrowserSession: typeof usesBrowserSession;
  // ── Hooks + helpers attached later by installHostSdk() ─────────────────────
  useTheme?: () => HostThemeMode;
  useLocale?: () => string;
  useSelectedAgent?: () => HostAgentInfo;
  useCurrentSession?: () => HostSessionInfo | null;
  getSelectedAgentId?: () => string;
  getCurrentSessionId?: () => string | null;
  openExternalLink?: (url: string) => void;
  fetch?: (path: string, init?: RequestInit) => Promise<Response>;
}

export interface PluginRouteDeclaration {
  /** Full URL path, e.g. "/plugin/my-plugin/dashboard". */
  path: string;
  component: React.ComponentType;
  /** Sidebar label, resolved in the current Console language. */
  label: Localized<string>;
  /** Optional page/browser title; older declarations retain the path fallback. */
  title?: Localized<string>;
  /** Emoji or short icon text. */
  icon?: string;
  /** Lower number = appears earlier in sidebar. Defaults to 0. */
  priority?: number;
}

export interface PluginRouteEntry {
  route: PluginRouteDeclaration;
  registrationId: symbol;
}

/** Internal per-plugin registration record. */
export interface PluginRegistration {
  pluginId: string;
  /** When true, this plugin's tool renderers are treated as fallback defaults.
   *  External (non-builtin) renderers for the same tool name take priority. */
  isBuiltin: boolean;
  routes: PluginRouteEntry[];
  toolRenderers: Record<string, React.FC<any>>;
}

// ─────────────────────────────────────────────────────────────────────────────
// PluginSystem — reactive singleton
// ─────────────────────────────────────────────────────────────────────────────

class PluginSystem {
  private records = new Map<string, PluginRegistration>();
  private listeners = new Set<() => void>();

  // ── Write API ───────────────────────────────────────────────────────────

  addRoutes(pluginId: string, routes: PluginRouteDeclaration[]): Disposable {
    const rec = this._record(pluginId);
    const added: PluginRouteEntry[] = routes.map((route) => ({
      route,
      registrationId: Symbol("legacy-route"),
    }));
    rec.routes.push(...added);
    this._notify();
    let disposed = false;
    return {
      dispose: () => {
        if (disposed) return;
        disposed = true;
        let changed = false;
        for (const entry of added) {
          const index = rec.routes.findIndex(
            (candidate) => candidate.registrationId === entry.registrationId,
          );
          if (index >= 0) {
            rec.routes.splice(index, 1);
            changed = true;
          }
        }
        if (changed) this._notify();
      },
    };
  }

  addToolRenderers(
    pluginId: string,
    renderers: Record<string, React.FC<any>>,
    options?: { isBuiltin?: boolean },
  ): void {
    const rec = this._record(pluginId);
    if (options?.isBuiltin) rec.isBuiltin = true;
    Object.assign(rec.toolRenderers, renderers);
    this._notify();
  }

  removePlugin(pluginId: string): void {
    if (this.records.delete(pluginId)) this._notify();
  }

  // ── Read API (consumed by PluginContext / usePlugins) ────────────────────

  /** Merged map of all tool renderers across all plugins.
   *  Builtin renderers are applied first, then external plugin renderers
   *  overlay on top — so external plugins take priority over builtins. */
  getToolRenderConfig(): Record<string, React.FC<any>> {
    const builtinRenderers: Record<string, React.FC<any>> = {};
    const externalRenderers: Record<string, React.FC<any>> = {};
    for (const rec of this.records.values()) {
      const target = rec.isBuiltin ? builtinRenderers : externalRenderers;
      Object.assign(target, rec.toolRenderers);
    }
    const renderers = { ...builtinRenderers, ...externalRenderers };
    for (const entry of chatExtensions.getListSnapshot().customToolRender) {
      renderers[entry.item.toolName] = entry.item.render;
    }
    return renderers;
  }

  /** Flat list of all page routes across all plugins, sorted by priority. */
  getRoutes(): PluginRouteDeclaration[] {
    const out: PluginRouteDeclaration[] = [];
    for (const rec of this.records.values()) {
      out.push(...rec.routes.map((entry) => entry.route));
    }
    return out.sort((a, b) => (a.priority ?? 0) - (b.priority ?? 0));
  }

  // ── Subscription ─────────────────────────────────────────────────────────

  /** Subscribe to any registration change. Returns an unsubscribe function. */
  subscribe(fn: () => void): () => void {
    this.listeners.add(fn);
    let tools = chatExtensions.getListSnapshot().customToolRender;
    const unsubscribeTools = chatExtensions.subscribe(() => {
      const next = chatExtensions.getListSnapshot().customToolRender;
      if (next === tools) return;
      tools = next;
      fn();
    });
    return () => {
      this.listeners.delete(fn);
      unsubscribeTools();
    };
  }

  // ── Internals ────────────────────────────────────────────────────────────

  private _record(pluginId: string): PluginRegistration {
    if (!this.records.has(pluginId)) {
      this.records.set(pluginId, {
        pluginId,
        isBuiltin: false,
        routes: [],
        toolRenderers: {},
      });
    }
    return this.records.get(pluginId)!;
  }

  private _notify(): void {
    this.listeners.forEach((fn) => fn());
  }
}

/** Global singleton — imported by PluginContext to subscribe to changes. */
export const pluginSystem = new PluginSystem();

// ─────────────────────────────────────────────────────────────────────────────
// Global declarations
// ─────────────────────────────────────────────────────────────────────────────

/** Namespace object. */
export interface WindowNamespace {
  /** Shared host dependencies (React, antd, API helpers). */
  host: HostExternals;
  /**
   * Mutable module registry. Host modules are registered at startup.
   * Plugins can access and modify module exports to monkey-patch host functions.
   */
  modules: Record<string, Record<string, unknown>>;
  /** Register page routes for a plugin. Translates to menu.add + route.add. */
  registerRoutes?: (
    pluginId: string,
    routes: PluginRouteDeclaration[],
  ) => Disposable;
  /** Register tool-call renderers for a plugin. */
  registerToolRender?: (
    pluginId: string,
    renderers: Record<string, React.FC<any>>,
  ) => void;
  /** Console-wide plugin Menu API. Attached by installHostExternals(). */
  menu?: QwenPawMenuNamespace;
  /** Console-wide plugin Route API. */
  route?: QwenPawRouteNamespace;
  /** Console-wide plugin Slot API (header.left, sider.bottom, …). */
  slot?: QwenPawSlotNamespace;
  /** Chat-surface customization API. Attached by installHostSdk(). */
  chat?: QwenPawChatNamespace;
  /** Override audit log (debug). Attached by installHostExternals(). */
  audit?: QwenPawAuditNamespace;
  /** App-scoped PawApp SDK. */
  paw?: PawSdkFactory;
  /** Memory backend configuration UI contributed by memory plugins. */
  memoryBackends?: MemoryBackendNamespace;
  /** Backend-owned settings, attached by installHostSdk(). */
  harnesses?: typeof harnessNamespace;
  /** Searchable settings metadata contributed by plugins. */
  settingsSearch?: SettingsSearchNamespace;
}

declare global {
  interface Window {
    QwenPaw: WindowNamespace;
  }
}

// ─────────────────────────────────────────────────────────────────────────────
// Install (call once in main.tsx)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Synthesize the `plugins-group` parent menu the first time a legacy
 * `registerRoutes` call lands. Idempotent via menuRegistry snapshot check —
 * if a plugin (or test) has already created `plugins-group` (via the new API
 * or a prior synthesis call), we skip. No mutable module flag, so behaviour
 * is correct under test reset / hot reload.
 */
function ensurePluginsGroup(): void {
  const exists = menuRegistry
    .snapshot("primary.settings")
    .some((i) => i.id === "plugins-group");
  if (exists) return;
  menuRegistry.addBuiltin([
    {
      id: "plugins-group",
      location: "primary.settings",
      label: "Plugins",
      isGroup: true,
      order: 999,
    },
  ]);
}

export function installHostExternals(): void {
  if (!window.QwenPaw) {
    (window as any).QwenPaw = {} as WindowNamespace;
  }

  if (!window.QwenPaw.host) {
    window.QwenPaw.host = {
      React,
      ReactDOM,
      get antd() {
        return getHostUiDependencies().antd;
      },
      get antdIcons() {
        return getHostUiDependencies().antdIcons;
      },
      get apiBaseUrl() {
        return getApiBaseUrl();
      },
      getApiUrl,
      getApiToken,
      prepareBrowserSession,
      usesBrowserSession,
    };
  }

  // ── Console-wide extension API ─────────────────────────────────────────
  if (!window.QwenPaw.menu) window.QwenPaw.menu = buildMenuNamespace();
  if (!window.QwenPaw.route) window.QwenPaw.route = buildRouteNamespace();
  if (!window.QwenPaw.slot) window.QwenPaw.slot = buildSlotNamespace();
  if (!window.QwenPaw.audit) window.QwenPaw.audit = buildAuditNamespace();
  if (!window.QwenPaw.paw) window.QwenPaw.paw = pawSdkFactory;
  if (!window.QwenPaw.memoryBackends) {
    window.QwenPaw.memoryBackends = memoryBackendNamespace;
  }
  if (!window.QwenPaw.settingsSearch) {
    window.QwenPaw.settingsSearch = settingsSearchNamespace;
  }

  // ── Back-compat shim ───────────────────────────────────────────────────
  // Legacy registerRoutes(pluginId, routes[]) fans out to:
  //   1. route.add with id = `legacy:<pluginId>:<path>`
  //   2. menu.add under the synthesized `plugins-group` (settings location).
  // Visual output matches the pre-refactor Sidebar plugins-group rendering.
  //
  // EXCEPTION: PawApp routes (path starting with `/apps/`) register the
  // route only — NO sidebar menu entry. PawApps are reachable exclusively
  // through the App Center, which renders them inline via routeRegistry.
  if (!window.QwenPaw.registerRoutes) {
    window.QwenPaw.registerRoutes = (pluginId, routes) => {
      const disposables: Disposable[] = [];
      try {
        for (const r of routes) {
          if (!r || typeof r.path !== "string") {
            throw new TypeError("registerRoutes requires a route.path string");
          }
          const id = `legacy:${pluginId}:${r.path.replace(/^\//, "")}`;
          disposables.push(
            routeRegistry.add(pluginId, {
              id,
              path: r.path,
              component: r.component,
              meta:
                r.title === undefined
                  ? undefined
                  : {
                      domain: "extensions",
                      title: r.title,
                      scope: "global",
                      layout: "standard",
                      navigation: "settings",
                    },
            }),
          );

          // PawApp pages are surfaced only in the App Center — never as a
          // standalone sidebar menu item.
          if (/^\/apps\//.test(r.path)) continue;

          ensurePluginsGroup();
          const label = r.label;
          disposables.push(
            menuRegistry.add(pluginId, {
              id,
              location: "primary.settings",
              parentId: "plugins-group",
              label:
                typeof label === "function"
                  ? () => label(i18n.resolvedLanguage ?? i18n.language ?? "en")
                  : label,
              // Emoji string in original API → wrap to match prior Sidebar font-size styling.
              icon: React.createElement(
                "span",
                { style: { fontSize: 16 } },
                r.icon,
              ),
              route: id,
              order: r.priority ?? 0,
            }),
          );
        }
        // Keep the legacy pluginSystem in sync so usePlugins().pluginRoutes still works
        // for any consumer that has not migrated yet (e.g. the chat-extension branch).
        disposables.push(pluginSystem.addRoutes(pluginId, routes));
        console.info(
          `[plugin:${pluginId}] registerRoutes → ${routes.length} route(s) (translated to menu+route)`,
        );
        return combineDisposables(...disposables);
      } catch (error) {
        for (const disposable of disposables.reverse()) {
          try {
            disposable.dispose();
          } catch {
            // Keep the original registration error.
          }
        }
        throw error;
      }
    };
  }

  if (!window.QwenPaw.registerToolRender) {
    window.QwenPaw.registerToolRender = (pluginId, renderers) => {
      pluginSystem.addToolRenderers(pluginId, renderers);
      console.info(
        `[plugin:${pluginId}] registerToolRender → ${Object.keys(
          renderers,
        ).join(", ")}`,
      );
    };
  }
}
