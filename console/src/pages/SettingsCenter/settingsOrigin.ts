import type { SettingsNavigationState } from "./usePluginSettingsNavigation";

// Carry the application return path across settings pages, never a search
// command, plugin context, draft or unrelated history state.
export function settingsOrigin(state: SettingsNavigationState | null) {
  return {
    settingsReturnTo: state?.settingsReturnTo,
    pluginListEntry: state?.pluginListEntry,
  };
}
