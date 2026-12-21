/**
 * pluginSdk.ts — what SDK each plugin said it was built against.
 *
 * The console cannot infer a plugin's `sdk.version` from its bundle, so the
 * backend forwards the manifest declaration alongside the frontend plugin
 * list. Theme-role checks use it to tell "this plugin may use the semantic
 * colour surface" apart from "it only ever asked for the original six roles".
 *
 * Unknown plugins stay unknown on purpose: a missing declaration is treated as
 * "did not ask for the newer surface", never as "probably new enough".
 */

export interface PluginSdkDeclaration {
  version: string;
  capabilities: readonly string[];
}

const declarations = new Map<string, PluginSdkDeclaration>();

/**
 * Declaration context for synchronous calls made through one entry's scoped
 * `window.QwenPaw` namespace.
 *
 * A plugin can have more than one live entry: an older committed instance and
 * a newer ordinary re-execution still awaiting its top-level evaluation. Each
 * instance must answer capability checks with the declaration it committed
 * with, not whichever declaration is currently stored for the plugin id in the
 * catalog. The scope wrapper binds this context around each host API call;
 * callers outside a scope keep reading the plugin-wide declaration.
 */
let activeDeclarationContext:
  | { pluginId: string; declaration: PluginSdkDeclaration | undefined }
  | undefined;

export function withPluginSdkDeclarationContext<T>(
  pluginId: string,
  declaration: PluginSdkDeclaration | undefined,
  run: () => T,
): T {
  const previous = activeDeclarationContext;
  activeDeclarationContext = { pluginId, declaration };
  try {
    return run();
  } finally {
    activeDeclarationContext = previous;
  }
}

export function setPluginSdkDeclaration(
  pluginId: string,
  declaration: PluginSdkDeclaration,
): void {
  declarations.set(pluginId, {
    version: declaration.version,
    capabilities: [...declaration.capabilities],
  });
}

/**
 * Replace the registry with the declarations from one plugin list.
 *
 * `keep` names plugins whose runtime is still loaded. Their declarations
 * survive even when this list omits them: a list can briefly lack a plugin that
 * is running (a failed validation, a swap window), and clearing its entry would
 * make its next `overrideTokens` call report "declares no SDK" even though its
 * own manifest was never in question.
 */
export function replacePluginSdkDeclarations(
  rows: readonly {
    id: string;
    sdkVersion?: string;
    sdkCapabilities?: readonly string[];
  }[],
  options: { keep?: readonly string[] } = {},
): void {
  const keep = new Set(options.keep ?? []);
  for (const id of [...declarations.keys()]) {
    if (!keep.has(id)) declarations.delete(id);
  }
  for (const row of rows) {
    if (!row.sdkVersion) continue;
    declarations.set(row.id, {
      version: row.sdkVersion,
      capabilities: [...(row.sdkCapabilities ?? [])],
    });
  }
}

export function getPluginSdkDeclaration(
  pluginId: string,
): PluginSdkDeclaration | undefined {
  if (activeDeclarationContext?.pluginId === pluginId) {
    return activeDeclarationContext.declaration;
  }
  return declarations.get(pluginId);
}

/**
 * Drop one plugin's declaration.
 *
 * Used when a plugin stops being installed: a failed import leaves nothing
 * running, so leaving its declaration behind would keep answering capability
 * checks for a plugin that is not there.
 */
export function clearPluginSdkDeclaration(id: string): void {
  declarations.delete(id);
}

export function clearPluginSdkDeclarations(): void {
  declarations.clear();
}
