/**
 * osCleanup.ts — Transactional cleanup of persisted desktop state.
 *
 * Persisted OS state (windows, saved Spaces, icon positions, pending
 * deep-links) is only deleted in response to CONFIRMED removal events:
 *
 *   - a plugin uninstall the backend acknowledged
 *   - a local catalog app uninstall (the toggle itself is the event)
 *   - an agent deletion the backend acknowledged
 *
 * Entries missing from a transient registry or agent-list snapshot are
 * NEVER treated as removals — partial plugin load failures, cached agent
 * lists and failed refreshes leave every persisted layout untouched.
 */
import { useOsWindows } from "./osWindowStore";
import { useOsIcons } from "./osIconStore";
import { useOsRoute } from "./osRouteStore";
import { useOsDock } from "./osDockStore";
import { appsBySource } from "./osAppRegistry";
import {
  consumeUnloadedAppRouteId,
  unloadPluginRuntime,
} from "../plugins/usePluginLoader";

/** Purge desktop state for the given app route ids (confirmed removals). */
export function purgeAppState(routeIds: Iterable<string>): void {
  const ids: ReadonlySet<string> = new Set(routeIds);
  if (ids.size === 0) return;
  useOsWindows.getState().purgeApps(ids);
  useOsIcons.getState().purge(ids);
  useOsRoute.getState().purge(ids);
  useOsDock.getState().purge(ids);
}

/**
 * Purge desktop state for a plugin bundle after a confirmed uninstall.
 * Prefers the live registry mapping; if an immediate uninstall teardown
 * already removed the routes, falls back to the route id captured by the
 * loader so the purge still happens.
 */
export function purgePluginAppState(source: string): void {
  const liveRouteIds = appsBySource(source).map((a) => a.routeId);
  const unloadedRouteId = consumeUnloadedAppRouteId(source);
  purgeAppState(
    liveRouteIds.length > 0 || !unloadedRouteId
      ? liveRouteIds
      : [unloadedRouteId],
  );
}

/** Remove a confirmed PawApp from persisted OS state and live routes. */
export function removePluginAppState(source: string): void {
  purgePluginAppState(source);
  // The desktop's own uninstall entry (App Store, App Center, desktop context
  // menu) reaches this function directly. It has to run the loader's teardown,
  // not just drop the registrations: a startup load may have already fetched
  // this app's entry, and only the generation bump stops it from running after
  // the backend confirmed the uninstall.
  unloadPluginRuntime(source);
}

/** Purge one deleted agent's Space layout after a confirmed deletion. */
export function purgeAgentSpace(agentId: string): void {
  useOsWindows.getState().purgeSpace(agentId);
}
