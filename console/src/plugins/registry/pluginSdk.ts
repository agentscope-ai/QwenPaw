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
