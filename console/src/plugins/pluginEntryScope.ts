/**
 * Per-entry scoping for frontend plugin modules.
 *
 * A plugin entry is evaluated as an ES module, so a top-level `await` can leave
 * an old build paused while a same-version reinstall has already installed a
 * newer runtime. The post-import generation check runs too late for side
 * effects made by that old module during evaluation. Each entry therefore gets
 * its own `window` and `globalThis` bindings whose `QwenPaw` namespace rejects
 * registrations once that entry's generation is no longer usable.
 */

import { parse } from "acorn";

import {
  withPluginSdkDeclarationContext,
  type PluginSdkDeclaration,
} from "./registry/pluginSdk";
import {
  hasRouteRegistrationIdentities,
  menuRegistrationIdentities,
  routeRegistrationIdentities,
  type RouteRegistrationIdentity,
} from "./registry/types";
import { menuRegistry, routeRegistry } from "./registry/store";

interface PluginEntryScope {
  window: Window;
  global: typeof globalThis;
}

type ScopeMap = Map<string, PluginEntryScope>;

const SCOPE_MAP_KEY = "__qwenpawPluginEntryScopes";
const ENTRY_SCOPE_SENTINEL = "/* qwenpaw-entry-scope */\n";

type ScopeHost = typeof globalThis & {
  [SCOPE_MAP_KEY]?: ScopeMap;
};

function scopeMap(): ScopeMap {
  const host = globalThis as ScopeHost;
  if (!host[SCOPE_MAP_KEY]) host[SCOPE_MAP_KEY] = new Map();
  return host[SCOPE_MAP_KEY]!;
}

interface AstNode {
  type: string;
  [key: string]: unknown;
}

function asNode(value: unknown): AstNode | null {
  if (!value || typeof value !== "object") return null;
  const node = value as Partial<AstNode>;
  return typeof node.type === "string" ? (node as AstNode) : null;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function collectPatternNames(node: unknown, names: Set<string>): void {
  const pattern = asNode(node);
  if (!pattern) return;
  switch (pattern.type) {
    case "Identifier":
      if (typeof pattern.name === "string") names.add(pattern.name);
      return;
    case "ObjectPattern":
      for (const property of asArray(pattern.properties)) {
        const entry = asNode(property);
        if (!entry) continue;
        if (entry.type === "RestElement") {
          collectPatternNames(entry.argument, names);
        } else {
          collectPatternNames(entry.value, names);
        }
      }
      return;
    case "ArrayPattern":
      for (const element of asArray(pattern.elements)) {
        collectPatternNames(element, names);
      }
      return;
    case "AssignmentPattern":
      collectPatternNames(pattern.left, names);
      return;
    case "RestElement":
      collectPatternNames(pattern.argument, names);
      return;
    default:
      return;
  }
}

function collectVariableNames(node: AstNode, names: Set<string>): void {
  for (const declarator of asArray(node.declarations)) {
    const entry = asNode(declarator);
    if (entry) collectPatternNames(entry.id, names);
  }
}

/**
 * Collect module-scope bindings from the parsed statement tree.
 *
 * At the top level every declaration binds in the module. Nested blocks only
 * contribute `var` declarations, which hoist to the module scope; `let`,
 * `const`, function and class declarations inside blocks stay block-scoped.
 * Function and class bodies are not entered at all: their internal `var`s
 * belong to the function, not to the module.
 */
function collectStatementBindings(
  node: unknown,
  names: Set<string>,
  topLevel: boolean,
): void {
  const statement = asNode(node);
  if (!statement) return;
  switch (statement.type) {
    case "VariableDeclaration":
      if (topLevel || statement.kind === "var") {
        collectVariableNames(statement, names);
      }
      return;
    case "FunctionDeclaration":
    case "ClassDeclaration": {
      if (!topLevel) return;
      const id = asNode(statement.id);
      if (id && typeof id.name === "string") names.add(id.name);
      return;
    }
    case "ImportDeclaration": {
      if (!topLevel) return;
      for (const specifier of asArray(statement.specifiers)) {
        const entry = asNode(specifier);
        const local = asNode(entry?.local);
        if (local && typeof local.name === "string") names.add(local.name);
      }
      return;
    }
    case "ExportNamedDeclaration":
    case "ExportDefaultDeclaration": {
      const declaration = asNode(statement.declaration);
      if (!declaration) return;
      if (declaration.type === "VariableDeclaration") {
        collectStatementBindings(declaration, names, true);
        return;
      }
      if (
        declaration.type === "FunctionDeclaration" ||
        declaration.type === "ClassDeclaration"
      ) {
        const id = asNode(declaration.id);
        if (id && typeof id.name === "string") names.add(id.name);
      }
      return;
    }
    case "BlockStatement":
      for (const child of asArray(statement.body)) {
        collectStatementBindings(child, names, false);
      }
      return;
    case "IfStatement":
      collectStatementBindings(statement.consequent, names, false);
      collectStatementBindings(statement.alternate, names, false);
      return;
    case "ForStatement":
      collectStatementBindings(statement.init, names, false);
      collectStatementBindings(statement.body, names, false);
      return;
    case "ForInStatement":
    case "ForOfStatement":
      collectStatementBindings(statement.left, names, false);
      collectStatementBindings(statement.body, names, false);
      return;
    case "WhileStatement":
    case "DoWhileStatement":
    case "LabeledStatement":
    case "WithStatement":
      collectStatementBindings(statement.body, names, false);
      return;
    case "SwitchStatement":
      for (const switchCase of asArray(statement.cases)) {
        const entry = asNode(switchCase);
        if (!entry) continue;
        for (const child of asArray(entry.consequent)) {
          collectStatementBindings(child, names, false);
        }
      }
      return;
    case "TryStatement": {
      collectStatementBindings(statement.block, names, false);
      const handler = asNode(statement.handler);
      if (handler) collectStatementBindings(handler.body, names, false);
      collectStatementBindings(statement.finalizer, names, false);
      return;
    }
    default:
      return;
  }
}

/**
 * Read the module's own top-level lexical and hoisted `var` bindings with a
 * real ECMAScript parser. The previous hand-written scanner had to reimplement
 * ASI, comments, nested templates, destructuring and hoisting; missing any one
 * of them either redeclared a binding (`SyntaxError`) or skipped the proxy.
 */
function collectTopLevelBindings(source: string): Set<string> {
  const program = parse(source, {
    ecmaVersion: "latest",
    sourceType: "module",
    allowHashBang: true,
  }) as unknown as AstNode;
  const names = new Set<string>();
  for (const statement of asArray(program.body)) {
    collectStatementBindings(statement, names, true);
  }
  return names;
}

function uniqueLocalName(bindings: Set<string>, base: string): string {
  if (!bindings.has(base)) return base;
  let suffix = 2;
  while (bindings.has(`${base}${suffix}`)) suffix += 1;
  return `${base}${suffix}`;
}

/**
 * Pick a global-object expression that this module does not shadow and that
 * the prelude itself does not declare. Never use `document`, `self`, etc.
 * blindly: a module may legally declare `const document = window.document`.
 */
function globalObjectExpression(bindings: Set<string>): string {
  if (!bindings.has("self")) return "self";
  if (!bindings.has("document")) return "document.defaultView";
  if (!bindings.has("top")) return "top";
  if (!bindings.has("parent")) return "parent";
  return 'Function("return this")()';
}

export const PLUGIN_ENTRY_PREFIX = ENTRY_SCOPE_SENTINEL;

/**
 * Wrap one entry source in its scoped prelude.
 *
 * The generated bindings are chosen after reading the module's own top-level
 * lexical bindings:
 * - declare `window` / `globalThis` only when the entry does not declare them
 *   itself (including destructuring and hoisted `var` declarations);
 * - fetch the scope through a global name the entry does not shadow;
 * - use a unique local name so the prelude cannot collide with plugin code.
 */
export function wrapPluginEntrySource(source: string): string {
  const bindings = collectTopLevelBindings(source);
  const entryName = uniqueLocalName(bindings, "__qwenpawEntry");
  const base = globalObjectExpression(bindings);
  const lines = [
    ENTRY_SCOPE_SENTINEL.trimEnd(),
    `const ${entryName} = ${base}.${SCOPE_MAP_KEY}?.get(import.meta.url);`,
    `if (!${entryName}) throw new Error("QwenPaw plugin entry scope is unavailable");`,
  ];
  if (!bindings.has("globalThis")) {
    lines.push(`const globalThis = ${entryName}.global;`);
  }
  if (!bindings.has("window")) {
    lines.push(`const window = ${entryName}.window;`);
  }
  return `${lines.join("\n")}\n${source}`;
}

export function registerPluginEntryScope(
  url: string,
  scope: PluginEntryScope,
): void {
  scopeMap().set(url, scope);
}

export function unregisterPluginEntryScope(url: string): void {
  scopeMap().delete(url);
}

/**
 * Ensure an entry URL carries the scoping prelude.
 *
 * Production blob URLs already contain the wrapped blob. Tests (and any caller
 * that supplies a data URL directly) may hand back the raw module source; wrap
 * that URL too so the same generation guard applies.
 */
export function ensureScopedEntryUrl(url: string): string {
  const match = /^data:(?:text|application)\/javascript(?:;[^,]*)?,/.exec(url);
  if (!match) return url;
  const header = url.slice(0, match[0].length);
  let source: string;
  try {
    source = decodeURIComponent(url.slice(header.length));
  } catch {
    return url;
  }
  if (source.startsWith(PLUGIN_ENTRY_PREFIX)) return url;
  return `${header}${encodeURIComponent(wrapPluginEntrySource(source))}`;
}

const noopDisposable = { dispose: () => undefined };

function isQwenPawNamespace(
  value: unknown,
): value is Record<PropertyKey, unknown> {
  return value !== null && typeof value === "object";
}

function isConstructorFunction(value: unknown): boolean {
  return (
    typeof value === "function" &&
    Object.prototype.hasOwnProperty.call(value, "prototype")
  );
}

/**
 * Forward a browser-global property without breaking native constructors.
 *
 * Binding `URL` or `Array` removed their static methods (`createObjectURL`,
 * `isArray`), so constructors are passed through untouched. Plain methods keep
 * the real window as receiver, since WebIDL APIs reject the Proxy as `this`.
 */
function forwardWindowProperty(target: object, prop: PropertyKey): unknown {
  const value = Reflect.get(target, prop, target);
  if (typeof value !== "function") return value;
  if (isConstructorFunction(value)) return value;
  return value.bind(target);
}

interface DisposableHandle {
  dispose(): void;
}

function isDisposableHandle(value: unknown): value is DisposableHandle {
  return (
    value !== null &&
    (typeof value === "object" || typeof value === "function") &&
    typeof (value as DisposableHandle).dispose === "function"
  );
}

function registeredRoutePaths(
  apiPath: string,
  args: unknown[],
  defaultPawRoutePath?: string,
): string[] {
  if (apiPath.endsWith("ui.registerPage")) {
    const registration = args[0];
    if (registration && typeof registration === "object") {
      const path = (registration as { path?: unknown }).path;
      if (typeof path === "string" && path.trim()) {
        const trimmed = path.trim();
        return [trimmed.startsWith("/") ? trimmed : `/${trimmed}`];
      }
    }
    return defaultPawRoutePath ? [defaultPawRoutePath] : [];
  }
  if (apiPath !== "route.add" && apiPath !== "registerRoutes") return [];
  const value = args[1];
  const routes = Array.isArray(value) ? value : [value];
  const paths: string[] = [];
  for (const route of routes) {
    if (
      route &&
      typeof route === "object" &&
      typeof (route as { path?: unknown }).path === "string"
    ) {
      paths.push((route as { path: string }).path);
    }
  }
  return paths;
}

export function createScopedPluginScope(
  baseWindow: Window,
  pluginId: string,
  isCurrent: () => boolean,
  onRegistration?: (
    handle: DisposableHandle,
    routePaths: readonly string[],
    routeRegistrations: readonly RouteRegistrationIdentity[],
  ) => DisposableHandle | void,
  getSdkDeclaration?: () => PluginSdkDeclaration | undefined,
): PluginEntryScope {
  const base = baseWindow as Window & { QwenPaw?: unknown };
  const qwenPaw = base.QwenPaw;
  const boundNamespaceCache = new WeakMap<object, Map<string, object>>();
  const boundSdkCache = new WeakMap<object, object>();
  const namespaceProxyCache = new WeakMap<object, Map<string, object>>();
  // Registration identities accepted through this entry. Target-id removal
  // APIs consult these so a still-live entry can clean up its own routes and
  // menu items without deleting a sibling entry's registrations.
  const ownedRouteTokens = new Set<symbol>();
  const ownedMenuTokens = new Set<symbol>();

  function invokeInEntryContext(
    value: (...args: unknown[]) => unknown,
    owner: object,
    args: unknown[],
  ) {
    const invoke = () => Reflect.apply(value, owner, args);
    return getSdkDeclaration
      ? withPluginSdkDeclarationContext(pluginId, getSdkDeclaration(), invoke)
      : invoke();
  }

  function captureRegistration(
    result: unknown,
    fallbackPaths: readonly string[],
  ): unknown {
    if (isDisposableHandle(result)) {
      for (const registration of routeRegistrationIdentities(result)) {
        ownedRouteTokens.add(registration.token);
      }
      for (const registration of menuRegistrationIdentities(result)) {
        ownedMenuTokens.add(registration.token);
      }
    }
    if (!onRegistration || !isDisposableHandle(result)) return result;
    const registrations = routeRegistrationIdentities(result);
    const routePaths = hasRouteRegistrationIdentities(result)
      ? registrations.map((registration) => registration.path)
      : fallbackPaths;
    const wrapped = onRegistration(result, routePaths, registrations);
    return wrapped ?? result;
  }

  /**
   * Whether the target of a target-id removal still belongs to this entry.
   *
   * Once a route/menu id has live registrations, only the entry that owns one
   * of those registration tokens may remove it. An id nobody currently backs
   * is left to the registry's own no-op removal.
   */
  function targetBelongsToEntry(apiPath: string, targetId: string): boolean {
    const currentTokens =
      apiPath === "route.remove"
        ? routeRegistry.registrationTokens(targetId)
        : menuRegistry.registrationTokens(targetId);
    if (currentTokens.length === 0) return true;
    const ownedTokens =
      apiPath === "route.remove" ? ownedRouteTokens : ownedMenuTokens;
    return currentTokens.some((token) => ownedTokens.has(token));
  }

  function wrapBoundFunction(
    value: (...args: unknown[]) => unknown,
    owner: object,
    apiPath: string,
    defaultPawRoutePath?: string,
  ): unknown {
    return (...args: unknown[]) => {
      if (!isCurrent()) return noopDisposable;
      const result = invokeInEntryContext(value, owner, args);
      return captureRegistration(
        result,
        registeredRoutePaths(apiPath, args, defaultPawRoutePath),
      );
    };
  }

  function wrapBoundNamespace(
    owner: object,
    namespacePath: string,
    defaultPawRoutePath?: string,
  ): object {
    const cacheKey = `${namespacePath}\u0000${defaultPawRoutePath ?? ""}`;
    const cachedByPath = boundNamespaceCache.get(owner) ?? new Map();
    const cached = cachedByPath.get(cacheKey);
    if (cached) return cached;
    const methodCache = new Map<
      PropertyKey,
      { raw: unknown; wrapped: unknown }
    >();
    const proxy = new Proxy(owner, {
      get(target, prop) {
        const value = Reflect.get(target, prop, target);
        const segment = String(prop);
        const apiPath = `${namespacePath}.${segment}`;
        if (typeof value === "function") {
          const cachedMethod = methodCache.get(prop);
          if (cachedMethod && cachedMethod.raw === value) {
            return cachedMethod.wrapped;
          }
          const wrapped = wrapBoundFunction(
            value as (...args: unknown[]) => unknown,
            target,
            apiPath,
            defaultPawRoutePath,
          );
          methodCache.set(prop, { raw: value, wrapped });
          return wrapped;
        }
        if (isQwenPawNamespace(value)) {
          return wrapBoundNamespace(value, apiPath, defaultPawRoutePath);
        }
        return value;
      },
    });
    cachedByPath.set(cacheKey, proxy);
    boundNamespaceCache.set(owner, cachedByPath);
    return proxy;
  }

  function bindPawSdk(result: unknown, appId: string): unknown {
    if (!result || typeof result !== "object") return result;
    const sdk = result as Record<PropertyKey, unknown>;
    const cachedSdk = boundSdkCache.get(sdk);
    if (cachedSdk) return cachedSdk;
    const ui = Reflect.get(sdk, "ui", sdk);
    if (!isQwenPawNamespace(ui)) return result;
    const normalizedAppId =
      typeof sdk.appId === "string" && sdk.appId ? sdk.appId : appId;
    const boundUi = wrapBoundNamespace(
      ui,
      "paw.forApp.ui",
      normalizedAppId ? `/apps/${normalizedAppId}` : undefined,
    );
    const proxy = new Proxy(sdk, {
      get(target, prop) {
        if (prop === "ui") return boundUi;
        return Reflect.get(target, prop, target);
      },
    });
    boundSdkCache.set(sdk, proxy);
    return proxy;
  }

  function guardValue(value: unknown, owner: object, apiPath: string): unknown {
    if (typeof value === "function") {
      const callable = value as (...args: unknown[]) => unknown;
      if (apiPath === "route.remove" || apiPath === "menu.remove") {
        return (...args: unknown[]) => {
          // These APIs take a target id, not the owning plugin id, so they
          // need their own entry-validity check. A revoked entry must not be
          // able to delete a live sibling's registration; a live entry may
          // only remove a target that still carries one of its own tokens.
          if (!isCurrent()) return undefined;
          const targetId = typeof args[0] === "string" ? args[0] : "";
          if (!targetId || !targetBelongsToEntry(apiPath, targetId)) {
            return undefined;
          }
          return invokeInEntryContext(callable, owner, args);
        };
      }
      return (...args: unknown[]) => {
        // Registration APIs take the owning plugin id as their first argument.
        // A superseded build may still run after its reload; keep it from
        // overwriting the current runtime's routes, declarations and tokens.
        if (apiPath !== "paw.forApp" && args[0] === pluginId && !isCurrent()) {
          return noopDisposable;
        }
        const result = invokeInEntryContext(callable, owner, args);
        if (apiPath === "paw.forApp") {
          return bindPawSdk(result, typeof args[0] === "string" ? args[0] : "");
        }
        // Most registration calls return a Disposable that removes exactly the
        // registration they added. Record those handles while this entry runs
        // so a failed re-run can undo its own additions without touching the
        // healthy instance that was already live.
        return args[0] === pluginId
          ? captureRegistration(result, registeredRoutePaths(apiPath, args))
          : result;
      };
    }
    if (isQwenPawNamespace(value)) return wrapNamespace(value, false, apiPath);
    return value;
  }

  function wrapNamespace(
    owner: object,
    isRoot: boolean,
    namespacePath = "",
  ): object {
    const cacheKey = `${isRoot ? "root" : "nested"}\u0000${namespacePath}`;
    const cachedByKey = namespaceProxyCache.get(owner) ?? new Map();
    const cached = cachedByKey.get(cacheKey);
    if (cached) return cached;
    const propertyCache = new Map<
      PropertyKey,
      { raw: unknown; wrapped: unknown }
    >();
    const proxy = new Proxy(owner, {
      get(target, prop) {
        const value = Reflect.get(target, prop, target);
        // React, antd and the other shared host dependencies are not plugin
        // registrations; wrapping them would break component identities.
        if (isRoot && prop === "host") return value;
        const cachedProperty = propertyCache.get(prop);
        if (cachedProperty && cachedProperty.raw === value) {
          return cachedProperty.wrapped;
        }
        const segment = String(prop);
        const apiPath = namespacePath ? `${namespacePath}.${segment}` : segment;
        const wrapped = guardValue(value, target, apiPath);
        propertyCache.set(prop, { raw: value, wrapped });
        return wrapped;
      },
    });
    cachedByKey.set(cacheKey, proxy);
    namespaceProxyCache.set(owner, cachedByKey);
    return proxy;
  }

  const scopedQwenPaw = isQwenPawNamespace(qwenPaw)
    ? wrapNamespace(qwenPaw, true)
    : qwenPaw;
  const scopedRefs = {
    window: undefined as unknown as Window,
    global: undefined as unknown as typeof globalThis,
  };

  const windowProxy = new Proxy(baseWindow, {
    get(target, prop) {
      if (prop === "QwenPaw") return scopedQwenPaw;
      if (prop === "window" || prop === "self") return scopedRefs.window;
      if (prop === "globalThis") return scopedRefs.global;
      return forwardWindowProperty(target, prop);
    },
    set(target, prop, value) {
      return Reflect.set(target, prop, value, target);
    },
  });
  scopedRefs.window = windowProxy;

  const globalProxy = new Proxy(baseWindow, {
    get(target, prop) {
      if (prop === "window" || prop === "self") return scopedRefs.window;
      if (prop === "globalThis") return scopedRefs.global;
      if (prop === "QwenPaw") return scopedQwenPaw;
      return forwardWindowProperty(target, prop);
    },
    set(target, prop, value) {
      return Reflect.set(target, prop, value, target);
    },
  });
  const scopedGlobal = globalProxy as unknown as typeof globalThis;
  scopedRefs.global = scopedGlobal;

  return { window: scopedRefs.window, global: scopedGlobal };
}
