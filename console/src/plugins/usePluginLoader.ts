/** Frontend plugin loading utilities. */

import { getApiToken, getApiUrl } from "../api/config";
import { fetchPluginStatus } from "../api/modules/plugin";
import { removePluginRuntime } from "./pluginRuntimeCleanup";
import { routeRegistry } from "./registry/store";
import {
  subscribeToPluginChanges,
  type PluginChangeDetail,
} from "../utils/pluginChangeEvents";
import { harnessRegistry, refreshHarnessCatalog } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  clearPluginSdkDeclaration,
  getPluginSdkDeclaration,
  replacePluginSdkDeclarations,
  setPluginSdkDeclaration,
} from "./registry/pluginSdk";

interface FrontendPluginInfo {
  id: string;
  name: string;
  /** Manifest version. A bump means a different build of the same plugin. */
  version?: string;
  plugin_type?: string;
  frontend_entry?: string;
  enabled?: boolean;
  status?: string;
  harnesses?: string[];
  /** SDK version the plugin declared in its manifest. */
  sdk_version?: string;
  /** SDK capabilities the plugin declared in its manifest. */
  sdk_capabilities?: string[];
}

export interface PluginLoadSummary {
  loaded: number;
  failed: string[];
}

export class PawAppStartingError extends Error {
  name = "PawAppStartingError";
}

const loadingPlugins = new Map<string, Promise<void>>();
let stopChanges: (() => void) | undefined;
/** Monotonic id of the most recently started plugin-list request. */
let latestCatalogRequest = 0;

/**
 * Bumped by `resetPawAppLoaderForTests`. A request or load started before a
 * reset may still resolve afterwards; without this it would write to state that
 * belongs to a different test, which showed up as a fresh case's own catalog
 * being treated as superseded.
 */
let loaderEpoch = 0;
/**
 * Plugin ids whose entry script has been evaluated in this session.
 *
 * A superseded list must not re-run an id that a newer request already
 * installed, but it must still load the ids that newer request did not cover:
 * a hot reload of one plugin says nothing about the rest of the list.
 */
const executedPluginIds = new Set<string>();

/**
 * Plugin ids whose entry script is being evaluated right now, with a count.
 *
 * A forced reload drops the runtime before it imports, so the id is briefly in
 * neither `executedPluginIds` nor a runtime. A list that arrives inside that
 * window must still treat the plugin as live: seeding its declaration from the
 * list would overwrite the one installed for the build being imported, and the
 * build that finally runs would then answer capability checks as a different
 * version.
 *
 * The count matters because two imports of the same id can overlap — a hot
 * reload may start while the startup load is still evaluating. The first one to
 * finish must not clear the protection the other still needs.
 */
const pendingImports = new Map<string, number>();

/**
 * Which load generation each plugin is on.
 *
 * The catalog cannot tell two builds apart when a reinstall keeps the manifest
 * version and the entry path. A forced reload therefore bumps this counter,
 * and every load refuses to import once the counter has moved past the value
 * it captured — regardless of what the catalog records say.
 */
const loadGenerations = new Map<string, number>();

/**
 * Plugins whose unavailability was explicitly confirmed, rather than merely
 * absent from a list.
 *
 * `latestRecords` can still hold the pre-disable record while the refresh is
 * in flight. An entry that finishes importing in that window must use this
 * marker, not that stale record, to know the teardown was authoritative.
 */
const confirmedUnavailable = new Map<string, number>();

/**
 * The latest authoritative plugin state we have seen outside the catalog.
 * A catalog request that started before this sequence must not apply its
 * disabled-record teardown; the status probe already said the plugin is
 * enabled, and the catalog response is older than that answer.
 */
const confirmedStateSequences = new Map<string, number>();

/**
 * Status probes currently in flight for a plugin. While one is running, an
 * accepted catalog must not tear the plugin down: the catalog may predate the
 * status answer and would otherwise unload a plugin that the probe is about to
 * confirm as enabled.
 */
const statusProbes = new Map<string, number>();

function beginStatusProbe(pluginId: string): void {
  statusProbes.set(pluginId, (statusProbes.get(pluginId) ?? 0) + 1);
}

function endStatusProbe(pluginId: string): void {
  const remaining = (statusProbes.get(pluginId) ?? 1) - 1;
  if (remaining > 0) statusProbes.set(pluginId, remaining);
  else statusProbes.delete(pluginId);
}

/**
 * Monotonic sequence for catalog requests and disable confirmations.
 *
 * A catalog request can start before a disable and be accepted after it. If
 * that old request carries the pre-disable runnable record, it must not clear
 * the newer disable marker. Each accepted request compares its start sequence
 * with the marker sequence before changing the marker.
 */
let changeSequence = 0;

function nextChangeSequence(): number {
  changeSequence += 1;
  return changeSequence;
}

/**
 * The newest change notice seen for a plugin.
 *
 * A status probe can outlive the notice that started it. Only the response for
 * the newest notice may set or clear `confirmedUnavailable`; a late response
 * for an older notice is ignored. Without this, a delayed `enabled` answer
 * could clear a newer disable, or a delayed `disabled` answer could unload a
 * plugin that was re-enabled afterwards.
 */
const changeEpochs = new Map<string, number>();

function bumpChangeEpoch(pluginId: string): number {
  const next = (changeEpochs.get(pluginId) ?? 0) + 1;
  changeEpochs.set(pluginId, next);
  return next;
}

function isCurrentChange(pluginId: string, epoch: number): boolean {
  return (changeEpochs.get(pluginId) ?? 0) === epoch;
}

function bumpLoadGeneration(pluginId: string): number {
  const next = (loadGenerations.get(pluginId) ?? 0) + 1;
  loadGenerations.set(pluginId, next);
  return next;
}

function isLoadGenerationCurrent(
  pluginId: string,
  generation: number | undefined,
): boolean {
  if (generation === undefined) return true;
  return (loadGenerations.get(pluginId) ?? 0) === generation;
}

/**
 * Which import wrote each plugin's declaration, by identity rather than value.
 *
 * Two builds can declare the same version and capabilities; comparing the
 * declaration's contents cannot tell them apart, and an older import that fails
 * afterwards would then roll back a newer build's identical declaration. A
 * `symbol` per import answers "is this still mine?" exactly.
 */
const declarationOwners = new Map<string, symbol>();

/**
 * Remove a plugin's runtime and forget that it ever ran.
 *
 * `executedPluginIds` is the `keep` list for SDK declarations, so it has to mean
 * "plugins that currently have a runtime". While it only ever grew, an id stayed
 * behind after its plugin was removed, and a reinstall under the same id that no
 * longer declares `themeTokens` inherited the old declaration — which let it
 * pass the capability gate it should have failed. Every removal goes through
 * here so the two stay in step.
 */
function dropRuntime(pluginId: string): void {
  removePluginRuntime(pluginId);
  executedPluginIds.delete(pluginId);
  // The declaration describes the build that is running. With the runtime gone
  // there is nothing left for a capability check to answer for, and a caller
  // that reloads later installs the declaration of whatever it evaluates.
  clearPluginSdkDeclaration(pluginId);
  declarationOwners.delete(pluginId);
}

/**
 * Stop a plugin the backend has disabled or uninstalled.
 *
 * The settings UI used to call `removePluginRuntime` directly, which left the
 * loader's "this plugin ran" bookkeeping and the SDK declaration in place. The
 * next catalog then kept the declaration alive (`executedPluginIds` is its
 * `keep` list), so a late `overrideTokens()` still passed the capability gate.
 * This is the one teardown every disable, uninstall, and catalog-driven
 * removal goes through.
 *
 * The generation bump also invalidates a startup load that has already fetched
 * this plugin's entry but not yet imported it: the backend has confirmed the
 * plugin is off, so its script must not run and register a page afterwards.
 */
export function unloadPluginRuntime(pluginId: string): void {
  const sequence = nextChangeSequence();
  confirmedUnavailable.set(pluginId, sequence);
  confirmedStateSequences.set(pluginId, sequence);
  bumpLoadGeneration(pluginId);
  dropRuntime(pluginId);
}
/**
 * The newest catalog snapshot, by plugin ID. Only the newest list request may
 * replace it, so an out-of-order response cannot roll it back. A load compares
 * its own record against this entry rather than against the newest request ID:
 * a list fetched for one plugin must not make every other plugin look stale.
 */
const latestRecords = new Map<string, FrontendPluginInfo>();

/**
 * The most recent list request still in flight, if any.
 *
 * A superseded load cannot finish from the response in hand, and it must not
 * fetch again either: another request would supersede whatever some other
 * reload is waiting on, which is how these reloads kept cancelling each other.
 * It waits for this promise instead and then reads the settled records.
 */
let latestCatalogRequestInFlight: {
  requestId: number;
  promise: Promise<PluginCatalog>;
} | null = null;

/**
 * The request id of the snapshot that most recently became the reference in
 * `latestRecords`. A request that resolves with HTTP 200 but was superseded
 * wrote nothing, and a list that a later request has already replaced is not
 * the final word either: callers compare request ids, not a count that any
 * accepted snapshot can advance.
 */
let acceptedCatalogRequestId = 0;

/**
 * How long one wait in `whenCatalogSettled` may take. A list request that never
 * comes back must not hold the reload open forever: the load gives up, reports
 * that nothing newer settled, and keeps the running build. The next plugin
 * change event retries with a fresh list.
 */
const CATALOG_WAIT_TIMEOUT_MS = 2000;

/**
 * Wait until no newer list request is outstanding.
 *
 * Returns true only when the newest accepted snapshot is newer than
 * `sinceRequestId` *and* nothing newer is still outstanding. A list that
 * landed while another request was already pending is not the reference: that
 * later request can still fail, and the records the early list wrote would
 * then describe a state nobody confirmed. Treating it as settled is how a
 * plugin still running got removed.
 */
async function whenCatalogSettled(sinceRequestId: number): Promise<boolean> {
  let pending = latestCatalogRequestInFlight;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    if (!pending) break;
    const current = pending;
    const timedOut = await new Promise<boolean>((resolve) => {
      const timer = setTimeout(() => resolve(true), CATALOG_WAIT_TIMEOUT_MS);
      current.promise.then(
        () => {
          clearTimeout(timer);
          resolve(false);
        },
        () => {
          clearTimeout(timer);
          // The request that superseded us failed. Its records never landed.
          resolve(false);
        },
      );
    });
    if (timedOut) break;
    if (latestCatalogRequestInFlight === current) break;
    pending = latestCatalogRequestInFlight;
  }
  return (
    acceptedCatalogRequestId > sinceRequestId &&
    acceptedCatalogRequestId === latestCatalogRequest
  );
}

/**
 * Confirm that a plugin announced as disabled is really off before removing
 * the runtime another tab is still using.
 *
 * The frontend catalog cannot answer this: `frontend_plugin.py` only lists
 * executable records, so a disabled plugin is omitted, not returned with
 * `enabled: false`. Omission alone is also not a disable signal (a validation
 * failure or a swap can temporarily hide a running plugin). The status
 * endpoint is the authoritative query, and the notification carries the ID
 * that makes it possible.
 */
const STATUS_CHECK_ATTEMPTS = 3;
const STATUS_CHECK_RETRY_DELAYS_MS = [250, 1000];

async function stopDisabledPlugin(
  pluginId: string,
  changeEpoch: number,
): Promise<void> {
  let lastError: unknown;
  beginStatusProbe(pluginId);
  try {
    for (let attempt = 0; attempt < STATUS_CHECK_ATTEMPTS; attempt += 1) {
      if (!isCurrentChange(pluginId, changeEpoch)) return;
      try {
        const status = await fetchPluginStatus(pluginId);
        if (!isCurrentChange(pluginId, changeEpoch)) return;
        if (!status.enabled || status.status === "disabled") {
          unloadPluginRuntime(pluginId);
        } else {
          // A stale notice or a re-enable that raced it: the authoritative
          // status still says the plugin is available.
          confirmedUnavailable.delete(pluginId);
          confirmedStateSequences.set(pluginId, nextChangeSequence());
        }
        return;
      } catch (error) {
        lastError = error;
        // A disabled plugin is absent from the frontend catalog, so there is
        // no later list that can discover it again on its own. Retry the
        // status probe here instead of waiting for another event or a page
        // refresh.
        if (attempt < STATUS_CHECK_ATTEMPTS - 1) {
          await new Promise((resolve) =>
            setTimeout(resolve, STATUS_CHECK_RETRY_DELAYS_MS[attempt]),
          );
        }
      }
    }
    console.warn(
      `[PluginLoader] could not confirm plugin ${pluginId} is disabled after ${STATUS_CHECK_ATTEMPTS} attempts:`,
      lastError,
    );
  } finally {
    endStatusProbe(pluginId);
  }
}

function watchChanges(): void {
  if (stopChanges) return;
  const reconcile = (change: PluginChangeDetail = {}) => {
    const changeEpoch = change.pluginId ? bumpChangeEpoch(change.pluginId) : 0;
    // Start the authoritative status probe before waiting for the harness
    // catalog. A disabled response can arrive during that wait; if the probe
    // has not registered yet, the old catalog can unload the plugin first and
    // the later enabled answer has nothing to preserve.
    const stopProbe =
      change.pluginId && change.reason === "disabled"
        ? stopDisabledPlugin(change.pluginId, changeEpoch)
        : null;
    harnessRegistry.invalidateCatalog();
    void (async () => {
      await refreshHarnessCatalog().catch(() => {});
      if (change.pluginId && change.reason === "uninstalled") {
        if (isCurrentChange(change.pluginId, changeEpoch)) {
          unloadPluginRuntime(change.pluginId);
        }
      } else if (change.pluginId && change.reason === "disabled") {
        if (stopProbe) await stopProbe;
      } else if (change.pluginId && change.reason === "enabled") {
        if (isCurrentChange(change.pluginId, changeEpoch)) {
          confirmedUnavailable.delete(change.pluginId);
          confirmedStateSequences.set(change.pluginId, nextChangeSequence());
        }
      }
      // A change event is the backend telling this tab that a plugin was
      // enabled, disabled, installed, or uninstalled. Reading the list is what
      // turns that notification into a decision the loader can act on: a
      // disable has to invalidate an entry that is already in flight and, for
      // a plugin that is running, go through the same teardown as the settings
      // UI. Without this, only the tab that performed the change learned about
      // it, and another tab's pending script could still register the page.
      await fetchCatalog().catch(() => {});
      const pending = new Set<string>();
      for (const row of harnessRegistry.getSnapshot()) {
        if (!row.plugin_id) continue;
        if (row.status !== "available") unloadPluginRuntime(row.plugin_id);
        else if (!harnessRegistry.getSettings(row.id))
          pending.add(row.plugin_id);
      }
      await Promise.allSettled([...pending].map(reloadFrontendPlugin));
    })().catch((error) =>
      console.warn("[PluginLoader] catalog refresh failed:", error),
    );
  };
  const stopPlugins = subscribeToPluginChanges(reconcile);
  const onAuthChanged = () => reconcile();
  window.addEventListener("qwenpaw:auth-changed", onAuthChanged);
  stopChanges = () => {
    stopPlugins();
    window.removeEventListener("qwenpaw:auth-changed", onAuthChanged);
  };
}

function authHeaders(): Record<string, string> {
  const token = getApiToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

function resolveUrl(pluginId: string, apiPath: string): string {
  return getApiUrl(`frontend_plugin/${pluginId}/files/${apiPath}`);
}

/** One catalog response, together with whether a newer request superseded it. */
export interface PluginCatalog {
  plugins: FrontendPluginInfo[];
  /**
   * A newer list request started while this one was in flight. Its records are
   * stale: a hot reload may already have installed the same plugin ID from the
   * newer list, so executing these would overwrite that declaration.
   */
  stale: boolean;
  /**
   * The id this request was issued with. Callers wait for the *settled* list by
   * comparing against it; a request id is what distinguishes "a newer list was
   * accepted" from "some list landed before my newer one, which then failed".
   */
  requestId: number;
}

/**
 * Fetch the plugin list, refusing to act for a caller from a previous
 * generation. Internal: `expectedEpoch` exists so a load started before a test
 * reset cannot advance the request counter that the next case measures
 * against.
 */
async function fetchCatalog(
  expectedEpoch?: number,
  pawAppId?: string,
): Promise<PluginCatalog> {
  const epoch = loaderEpoch;
  const changeSequenceAtStart = changeSequence;
  // A caller from a previous generation must not advance the request counter:
  // it would supersede the current caller's own list and make that list look
  // stale. Only a reset produces this, and only a test performs one.
  if (expectedEpoch !== undefined && expectedEpoch !== epoch) {
    return { plugins: [], stale: true, requestId: latestCatalogRequest };
  }
  const requestId = latestCatalogRequest + 1;
  latestCatalogRequest = requestId;
  const query = pawAppId ? `?pawapp_id=${encodeURIComponent(pawAppId)}` : "";
  const promise = (async (): Promise<PluginCatalog> => {
    const response = await fetch(getApiUrl(`/frontend_plugin${query}`), {
      headers: authHeaders(),
    });
    if (!response.ok) {
      if (pawAppId && response.status === 503) {
        const body = await response.json().catch(() => null);
        if (body?.detail?.code === "PAWAPP_DISCOVERING") {
          throw new PawAppStartingError(`PawApp is starting: ${pawAppId}`);
        }
      }
      throw new Error(`Failed to list frontend plugins (${response.status})`);
    }
    const plugins: FrontendPluginInfo[] = await response.json();
    // Only the newest request may rewrite the registry: list responses can
    // arrive out of order, and an older one used to clear the declaration a
    // newer list had just installed, leaving the freshly loaded plugin
    // reporting "declares no SDK".
    const stale = epoch !== loaderEpoch || requestId !== latestCatalogRequest;
    if (!stale) {
      // A list describes what a plugin *will* be, so it may only seed the
      // declaration of a plugin that is not running yet. For a running plugin
      // the declaration must stay tied to the build that is actually live:
      // adopting the incoming one early made a failed reload answer capability
      // checks as its replacement. `executePluginScript` installs the new
      // declaration when the new build is about to be evaluated.
      //
      // A disabled plugin is never about to run, so it gets no declaration
      // either: seeding one would let a leftover script answer capability
      // checks for a plugin the catalog has already switched off.
      const seeded = plugins.filter(
        (plugin) =>
          isRunnableRecord(plugin) &&
          !executedPluginIds.has(plugin.id) &&
          !pendingImports.has(plugin.id),
      );
      replacePluginSdkDeclarations(
        seeded.map((plugin) => ({
          id: plugin.id,
          sdkVersion: plugin.sdk_version,
          sdkCapabilities: plugin.sdk_capabilities,
        })),
        { keep: [...executedPluginIds, ...pendingImports.keys()] },
      );
      // Whatever the list wrote belongs to no import. Only a plugin that is
      // still evaluating keeps its owner, and the list did not touch it.
      for (const id of [...declarationOwners.keys()]) {
        if (!pendingImports.has(id)) declarationOwners.delete(id);
      }
      latestRecords.clear();
      for (const plugin of plugins) {
        latestRecords.set(plugin.id, plugin);
      }
      // An accepted list is the backend's confirmation. A plugin it marks as
      // disabled, or that no longer has a frontend entry, must stop now — even
      // when its entry script was fetched earlier and is still waiting to be
      // imported. The generation bump is what refuses that pending import; a
      // plugin that already ran is torn down through the same path the
      // settings UI uses, so its SDK declaration and overrides go with it.
      //
      // Absence is different from an explicit "off": a list can briefly omit a
      // plugin that is still running (a failed validation, a swap window), and
      // that alone must not remove a runtime.
      for (const plugin of plugins) {
        // A status probe is the authoritative answer and is still in flight.
        // Do not let a catalog that may predate it unload or mark the plugin.
        if (statusProbes.has(plugin.id)) continue;
        const stateSequence = confirmedStateSequences.get(plugin.id);
        // The status probe already answered for this plugin after this list
        // request started. Its old disabled record must not undo that answer.
        if (
          stateSequence !== undefined &&
          changeSequenceAtStart < stateSequence
        ) {
          continue;
        }
        const marker = confirmedUnavailable.get(plugin.id);
        if (isRunnableRecord(plugin)) {
          // A runnable record is the backend saying the plugin is available
          // again. It may clear a marker only when this request started after
          // the marker: a request started before the disable still carries the
          // old runnable record and must not resurrect the plugin.
          if (marker === undefined || changeSequenceAtStart >= marker) {
            confirmedUnavailable.delete(plugin.id);
            confirmedStateSequences.set(
              plugin.id,
              Math.max(stateSequence ?? 0, changeSequenceAtStart),
            );
          }
          continue;
        }
        if (marker !== undefined && changeSequenceAtStart < marker) {
          continue;
        }
        confirmedUnavailable.set(plugin.id, changeSequenceAtStart);
        confirmedStateSequences.set(
          plugin.id,
          Math.max(stateSequence ?? 0, changeSequenceAtStart),
        );
        bumpLoadGeneration(plugin.id);
        if (
          executedPluginIds.has(plugin.id) &&
          (plugin.enabled === false ||
            plugin.status === "disabled" ||
            !plugin.frontend_entry)
        ) {
          dropRuntime(plugin.id);
        }
      }
      // The snapshot is now the reference every later load compares against.
      acceptedCatalogRequestId = requestId;
    }
    return { plugins, stale, requestId };
  })();
  latestCatalogRequestInFlight = { requestId, promise };
  return promise;
}

/** Fetch the plugin list with the signature callers already use. */
export async function fetchFrontendPlugins(
  pawAppId?: string,
): Promise<PluginCatalog> {
  return fetchCatalog(undefined, pawAppId);
}

/**
 * Whether a catalog record describes a plugin that may run at all.
 *
 * Kept free of the harness snapshot: this is the part a list alone can decide,
 * and a list refresh uses it to stop plugins the backend has switched off
 * before the harness catalog is refreshed.
 */
function isRunnableRecord(plugin: FrontendPluginInfo): boolean {
  return (
    !!plugin.frontend_entry &&
    plugin.enabled !== false &&
    (plugin.status === undefined || plugin.status === "active")
  );
}

function canExecute(plugin: FrontendPluginInfo): boolean {
  if (!isRunnableRecord(plugin)) return false;
  const catalog = harnessRegistry.getSnapshot();
  const declared =
    plugin.harnesses ??
    catalog.filter((row) => row.plugin_id === plugin.id).map((row) => row.id);
  return declared.every((id) =>
    catalog.some(
      (row) =>
        row.id === id &&
        row.plugin_id === plugin.id &&
        row.status === "available",
    ),
  );
}

function isHarnessFrontend(plugin: FrontendPluginInfo): boolean {
  return (
    Boolean(plugin.harnesses?.length) ||
    harnessRegistry.getSnapshot().some((row) => row.plugin_id === plugin.id)
  );
}

function hasPawAppRoute(pluginId: string, entryPage?: string): boolean {
  return routeRegistry
    .snapshot()
    .some(
      (route) =>
        route.source === pluginId &&
        route.path.startsWith("/apps/") &&
        (!entryPage || route.path === entryPage),
    );
}

function requirePawAppFrontend(pluginId: string, plugin?: FrontendPluginInfo) {
  if (!plugin?.frontend_entry || plugin.plugin_type !== "app") {
    throw new Error(`PawApp frontend plugin not found: ${pluginId}`);
  }
  if (
    plugin.status === "registered" &&
    plugin.enabled !== false &&
    !isHarnessFrontend(plugin)
  ) {
    throw new PawAppStartingError(`PawApp is starting: ${pluginId}`);
  }
  if (
    plugin.enabled === false ||
    (plugin.status !== undefined && plugin.status !== "active")
  ) {
    throw new Error(`PawApp frontend plugin is unavailable: ${pluginId}`);
  }
}

export async function checkPawAppFrontend(
  appId: string,
  entryPage: string,
): Promise<void> {
  if (hasPawAppRoute(appId, entryPage)) return;
  const catalog = await fetchFrontendPlugins(appId);
  requirePawAppFrontend(
    appId,
    catalog.plugins.find((plugin) => plugin.id === appId),
  );
}

/**
 * Whether the newest catalog still describes this plugin exactly as the record
 * being loaded does. A list request issued for another plugin refreshes the
 * snapshot without changing this entry, and must not read as an update.
 *
 * `version` participates: a release can keep the same entry path and the same
 * SDK declaration while changing the code the path serves, and a delayed
 * response carrying the previous build must not evaluate that build after the
 * new one has run.
 */
function matchesLatestDefinition(
  record: FrontendPluginInfo,
  latest: FrontendPluginInfo,
): boolean {
  const sameList = (a: string[] | undefined, b: string[] | undefined) =>
    JSON.stringify([...(a ?? [])].sort()) ===
    JSON.stringify([...(b ?? [])].sort());
  return (
    record.version === latest.version &&
    record.frontend_entry === latest.frontend_entry &&
    record.sdk_version === latest.sdk_version &&
    record.plugin_type === latest.plugin_type &&
    record.enabled === latest.enabled &&
    record.status === latest.status &&
    sameList(record.sdk_capabilities, latest.sdk_capabilities) &&
    sameList(record.harnesses, latest.harnesses)
  );
}

/**
 * Whether this record is still the newest accepted definition for its id.
 *
 * A false result means "this response was superseded", not "the plugin is
 * gone". Callers must not tear down a running plugin on it: the newest catalog
 * may still list the plugin unchanged, and only a load of that newest record
 * may replace or remove it.
 */
function isCurrentDefinition(record: FrontendPluginInfo): boolean {
  const latest = latestRecords.get(record.id);
  return !!latest && matchesLatestDefinition(record, latest);
}

/**
 * A newer catalog or a plugin-change event superseded a load while its entry
 * script was in flight. The stale script is never imported; whoever owns the
 * newest load installs that one instead. Kept distinct from real failures so a
 * plugin that is already running is not torn down for a superseded attempt.
 */
class PluginLoadSuperseded extends Error {}

/**
 * Evaluate one catalog record's entry script.
 *
 * @returns whether the script was evaluated. `false` means the record went
 * stale while its script was in flight and the caller must not import it.
 */
async function executePluginScript(
  plugin: FrontendPluginInfo,
  options: {
    force?: boolean;
    /** Load generation captured by the caller; see `loadGenerations`. */
    generation?: number;
    /** Called once this attempt has removed the previous runtime. */
    onRuntimeDropped?: () => void;
  } = {},
): Promise<boolean> {
  const entryUrl = resolveUrl(plugin.id, plugin.frontend_entry!);
  const response = await fetch(entryUrl, { headers: authHeaders() });
  if (!response.ok) {
    // The catalog can move or remove a plugin while its old entry is in
    // flight. Judge the response against the same definition the 200 path
    // uses: a record the newest list has moved past says nothing about what is
    // running, so the caller retries with the settled records instead of
    // tearing the plugin down over a URL nobody should use anymore.
    if (!isCurrentDefinition(plugin)) return false;
    throw new Error(`HTTP ${response.status} for ${entryUrl}`);
  }

  const source = await response.text();
  // A newer load of the same id — a reinstall that kept the version and entry
  // path, or a disable that has already been confirmed — owns the runtime now.
  // Importing here would run the old build after (or instead of) the new one.
  if (!isLoadGenerationCurrent(plugin.id, options.generation)) return false;
  // Every startup, PawApp install, and reload evaluates through here.
  // Keep availability checks after this await: preparation can be slow.
  await loadHostUiDependencies();
  // The dependency load can take long enough for the plugin to be disabled or
  // replaced in the meantime. Check again, still before the import: a script
  // that runs here registers a page the backend has already removed.
  if (!isLoadGenerationCurrent(plugin.id, options.generation)) return false;
  // Refuse a record the catalog has moved past, before the import rather than
  // after it: importing it now would evaluate an old entry after the new one,
  // and a list that only refreshed the registry would leave that old entry
  // running with nothing left to replace it. Compare against this plugin's
  // newest definition, not the newest request id — a list fetched for one
  // plugin says nothing about whether this one changed.
  if (!isCurrentDefinition(plugin)) {
    return false;
  }
  if (!canExecute(plugin))
    throw new Error(`Plugin became unavailable before execution: ${plugin.id}`);
  // The declaration belongs to the build that is about to run, not to whatever
  // the newest list advertises. A record with no `sdk_version` clears the old
  // declaration: a plugin that dropped its SDK block must stop answering
  // capability checks as if it still declared them. `previous` is put back when
  // this attempt fails without replacing the runtime.
  const previous = getPluginSdkDeclaration(plugin.id);
  // `route.add` refuses a duplicate id, so a forced reload has to clear the old
  // registrations before the new entry can register. Failing after this point
  // leaves the plugin uninstalled rather than half-updated: restoring the old
  // routes would mean re-registering them against a `route.add` that refuses
  // duplicates, and a snapshot cannot carry `meta` and `caseSensitive` back
  // faithfully. An uninstalled plugin is a state the UI already knows how to
  // show; a plugin with some of its routes back is not.
  let runtimeDropped = false;
  if (options.force) {
    dropRuntime(plugin.id);
    runtimeDropped = true;
    options.onRuntimeDropped?.();
  }
  // Install the declaration after the drop: `dropRuntime` withdraws it along
  // with the runtime, and the new build needs it before its script runs.
  const declarationToken = Symbol(plugin.id);
  const written = plugin.sdk_version
    ? {
        version: plugin.sdk_version,
        capabilities: [...(plugin.sdk_capabilities ?? [])],
      }
    : undefined;
  if (written) {
    setPluginSdkDeclaration(plugin.id, written);
  } else {
    clearPluginSdkDeclaration(plugin.id);
  }
  declarationOwners.set(plugin.id, declarationToken);
  /**
   * Whether the declaration in force is still the one this attempt wrote.
   *
   * Ownership is by identity, not by content: two builds can declare the same
   * version and capabilities, and comparing values would let an older import
   * that fails afterwards roll back a newer build's identical declaration.
   */
  const stillOurs = (): boolean =>
    declarationOwners.get(plugin.id) === declarationToken;
  const blobUrl = URL.createObjectURL(
    new Blob([source], { type: "application/javascript" }),
  );
  pendingImports.set(plugin.id, (pendingImports.get(plugin.id) ?? 0) + 1);
  try {
    await import(/* @vite-ignore */ blobUrl);
    // An entry can await while it evaluates, long enough for a disable to
    // arrive after the pre-import checks. Its module has now run and may have
    // registered routes after the teardown, so check the load generation once
    // more. A catalog record alone is not a disable: a list can land mid-import
    // and still need to keep the build that actually ran, so only a generation
    // bump — issued by disable, uninstall, or a forced reload — invalidates this
    // import. If the newest accepted catalog no longer offers a runnable build,
    // remove whatever the stale import left behind; a newer build that does
    // still exist is left to its own load.
    if (!isLoadGenerationCurrent(plugin.id, options.generation)) {
      const latest = latestRecords.get(plugin.id);
      // `confirmedUnavailable` is the authoritative signal that the teardown
      // was real. `latestRecords` may still hold the old, runnable record
      // while the catalog refresh is in flight; an import that finishes in
      // that window must not use that stale record to decide it is safe to
      // leave its routes registered.
      if (
        confirmedUnavailable.has(plugin.id) ||
        !latest ||
        !canExecute(latest)
      ) {
        dropRuntime(plugin.id);
      }
      return false;
    }
    executedPluginIds.add(plugin.id);
  } catch (error) {
    if (runtimeDropped) {
      // The old runtime is gone and the new script may have registered part of
      // itself before throwing. Both that half-built state and its declaration
      // belong to a build that never finished, so neither may survive.
      clearPluginSdkDeclaration(plugin.id);
      dropRuntime(plugin.id);
    } else if (previous) {
      // Nothing was torn down, so the running build keeps the declaration it
      // had — unless another load has already replaced it.
      if (stillOurs()) setPluginSdkDeclaration(plugin.id, previous);
    } else {
      // The running build never declared an SDK. Leave it that way: the
      // declaration written above belongs to the attempt that failed, and is
      // ours to take back only while it is still in force.
      if (stillOurs()) clearPluginSdkDeclaration(plugin.id);
    }
    throw error;
  } finally {
    // Two imports of the same id can overlap. The id stays protected until the
    // last of them finishes, or an earlier failure would expose a build that is
    // still evaluating to a list refresh.
    const remaining = (pendingImports.get(plugin.id) ?? 1) - 1;
    if (remaining > 0) {
      pendingImports.set(plugin.id, remaining);
    } else {
      pendingImports.delete(plugin.id);
    }
    URL.revokeObjectURL(blobUrl);
  }
  return true;
}

/** Load every installed frontend plugin during Console startup. */
export async function loadAllPlugins(): Promise<PluginLoadSummary> {
  watchChanges();
  let plugins: FrontendPluginInfo[];
  let superseded = false;
  const epoch = loaderEpoch;
  try {
    const catalog = await fetchCatalog(epoch);
    // A newer list request superseded this one — a hot reload may have already
    // installed some of these ids from that list. Re-running them would hand
    // `executePluginScript` an older SDK declaration for the same id and
    // overwrite the one the reload just registered. Skip exactly those ids and
    // keep loading the rest: the reload only spoke for the plugin it handled.
    superseded = catalog.stale;
    plugins = catalog.plugins;
  } catch (error) {
    console.warn("[PluginLoader] failed to fetch plugin list:", error);
    return { loaded: 0, failed: [] };
  }

  // SDK Harness entries require the authoritative active owner snapshot.
  await refreshHarnessCatalog().catch(() => {});
  const loadable = plugins
    .filter(canExecute)
    .filter((plugin) => !(superseded && executedPluginIds.has(plugin.id)));
  const results = await Promise.allSettled(
    loadable.map(async (plugin) => {
      // The generation this startup load is working from. A forced reload that
      // starts while this entry is in flight bumps it, and this attempt must
      // then step aside instead of importing the old build.
      const generation = loadGenerations.get(plugin.id) ?? 0;
      // A reload of this id may still be running. Its record is newer than the
      // one here, and its id is not in `executedPluginIds` until it finishes,
      // so the filter above cannot see it. Join that reload instead of running
      // the plugin a second time from this older record.
      const inFlight = loadingPlugins.get(plugin.id);
      if (inFlight) {
        await inFlight;
        return;
      }
      if (await executePluginScript(plugin, { generation })) return;
      // The record went stale while its script was in flight, so that script
      // was not evaluated. Install the newest one instead: a reload that has
      // already finished is visible in `executedPluginIds`, one that is still
      // running is joined by `ensureFrontendPlugin`. When the generation moved
      // instead, a newer load already owns this plugin; starting one here
      // would race it and could run the entry twice.
      if (
        !executedPluginIds.has(plugin.id) &&
        (loadGenerations.get(plugin.id) ?? 0) === generation
      ) {
        await ensureFrontendPlugin(plugin.id);
      }
    }),
  );
  const failed = results.flatMap((result, index) =>
    result.status === "rejected"
      ? [`${loadable[index].id}: ${result.reason}`]
      : [],
  );
  return { loaded: loadable.length - failed.length, failed };
}

interface LoadPluginOptions {
  force?: boolean;
  expectedType?: "app";
  entryPage?: string;
}

function loadFrontendPlugin(
  pluginId: string,
  options: LoadPluginOptions = {},
): Promise<void> {
  watchChanges();
  // A forced reload supersedes every load of this id that is still in flight,
  // including one that has already fetched its entry script. The bump must
  // happen before the pending check: a load waiting on `loadingPlugins` would
  // otherwise import the old build before this call got a chance to start.
  if (options.force) bumpLoadGeneration(pluginId);
  const pending = loadingPlugins.get(pluginId);
  if (pending) {
    if (!options.force) return pending;
    return pending
      .catch(() => {})
      .then(() => loadFrontendPlugin(pluginId, options));
  }
  const registered = () => hasPawAppRoute(pluginId, options.entryPage);

  if (!options.force && options.expectedType === "app" && registered()) {
    return Promise.resolve();
  }

  // Capture the generation synchronously, next to the request epoch: a force
  // reload that starts while this promise is awaiting the catalog must make
  // this attempt step aside before it imports.
  const generation = loadGenerations.get(pluginId) ?? 0;
  // Read the generation now, synchronously: this promise may not start until
  // after a reset, and reading it inside would pick up the new generation and
  // let a stale caller advance the request counter.
  const epoch = loaderEpoch;
  const promise = (async () => {
    const catalog = await fetchCatalog(
      epoch,
      options.expectedType === "app" ? pluginId : undefined,
    );
    // Wait for whichever request superseded this one and read its records
    // instead of issuing another list request: a new request here would
    // supersede whatever some other reload is waiting on, which is exactly how
    // concurrent reloads kept cancelling each other.
    let plugin = catalog.plugins.find((item) => item.id === pluginId);
    // Whether the record in hand comes from a snapshot that became the
    // reference. Only such a record may decide that a plugin is gone.
    let snapshotAccepted = !catalog.stale;
    if (catalog.stale) {
      snapshotAccepted = await whenCatalogSettled(catalog.requestId);
      if (!snapshotAccepted) {
        // No accepted snapshot newer than this load exists. A stale answer
        // that omitted the plugin never proved it was uninstalled, and an
        // HTTP 200 that was superseded never became the reference either.
        throw new PluginLoadSuperseded(
          `Plugin catalog was superseded before loading: ${pluginId}`,
        );
      }
      plugin = latestRecords.get(pluginId);
    }
    if (!plugin?.frontend_entry) {
      // Only an accepted snapshot can say the plugin is gone. Reaching here
      // with an unaccepted record would delete a runtime nobody confirmed was
      // removed, so the running build is kept and the caller retries.
      if (!snapshotAccepted) {
        throw new PluginLoadSuperseded(
          `Plugin catalog was superseded before loading: ${pluginId}`,
        );
      }
      // Neither the newest accepted catalog nor the record in hand can start
      // this plugin: it is gone, disabled, or built without a frontend entry.
      dropRuntime(pluginId);
      if (options.expectedType === "app") {
        throw new Error(`PawApp frontend plugin not found: ${pluginId}`);
      }
      return;
    }
    if (options.expectedType && plugin.plugin_type !== options.expectedType) {
      throw new Error(`PawApp frontend plugin not found: ${pluginId}`);
    }
    // Whether this plugin was live before the attempt. `executePluginScript`
    // drops the runtime and its id before importing, so asking after a failed
    // import would always answer "not running" — and the running build would be
    // torn down exactly when it should have been left alone.
    const wasRunning = executedPluginIds.has(pluginId);
    // Set by `executePluginScript` once it has removed the previous runtime.
    // Cleanup keys off this instead of `wasRunning`: a forced reload that has
    // already dropped the runtime must not leave its replacement half
    // installed, while a failure before the drop must leave the live build
    // alone.
    let runtimeReplaced = false;
    const onRuntimeDropped = () => {
      runtimeReplaced = true;
    };
    try {
      if (options.expectedType === "app")
        requirePawAppFrontend(pluginId, plugin);
      if (!plugin?.frontend_entry) {
        removePluginRuntime(pluginId);
        return;
      }
      await refreshHarnessCatalog().catch(() => {});
      if (!canExecute(plugin)) {
        // Same rule for "disabled" as for "missing": a superseded record must
        // not tear down a plugin the newest catalog still lists as runnable.
        if (!isCurrentDefinition(plugin) || !snapshotAccepted) {
          throw new PluginLoadSuperseded(
            `Plugin catalog was superseded before loading: ${pluginId}`,
          );
        }
        dropRuntime(pluginId);
        if (options.expectedType === "app")
          throw new Error(`PawApp frontend plugin is unavailable: ${pluginId}`);
        return;
      }
      let executed = await executePluginScript(plugin, {
        force: options.force,
        generation,
        onRuntimeDropped,
      });
      if (!executed) {
        // The record in hand is no longer this plugin's newest definition, so
        // the script was refused before it ran. Another list moved this plugin
        // while the entry was being fetched, so run what that list says rather
        // than leave the older build live. If the newer list never landed, the
        // record in hand is still the newest one that arrived, and running it
        // again would only be refused again.
        if (!(await whenCatalogSettled(catalog.requestId))) {
          throw new PluginLoadSuperseded(
            `Plugin load was superseded before its script ran: ${pluginId}`,
          );
        }
        const settled = latestRecords.get(pluginId);
        if (!settled) {
          dropRuntime(pluginId);
          if (options.expectedType === "app")
            throw new Error(`PawApp frontend plugin not found: ${pluginId}`);
          return;
        }
        // The retry gets the same usability check the first attempt got: the
        // newest record can have dropped its `frontend_entry` while this load
        // was in flight, and handing that to `executePluginScript` requested
        // `/files/null` against a plugin that was no longer installable.
        if (!canExecute(settled)) {
          dropRuntime(pluginId);
          if (options.expectedType === "app")
            throw new Error(
              `PawApp frontend plugin is unavailable: ${pluginId}`,
            );
          return;
        }
        executed = await executePluginScript(settled, {
          force: options.force,
          generation,
          onRuntimeDropped,
        });
        if (!executed) {
          throw new PluginLoadSuperseded(
            `Plugin load was superseded before its script ran: ${pluginId}`,
          );
        }
      }
      if (options.expectedType === "app" && !registered()) {
        throw new Error(`PawApp ${pluginId} did not register its app route`);
      }
    } catch (error) {
      // Clean up when this attempt already replaced the running build, or when
      // there was none to begin with. A failure before the replacement — an
      // entry request answering 500, a dependency load throwing — leaves the
      // live build untouched, and tearing it down would punish a plugin that
      // did nothing wrong. A failure after the replacement, including one where
      // the import succeeded but the route never appeared, must leave nothing
      // behind: half-installed is worse than absent.
      if (!(error instanceof PluginLoadSuperseded)) {
        if (runtimeReplaced || !wasRunning) dropRuntime(pluginId);
      }
      throw error;
    }
  })().finally(() => {
    loadingPlugins.delete(pluginId);
  });

  loadingPlugins.set(pluginId, promise);
  return promise;
}

/** Load one newly installed PawApp without reloading the page. */
export function loadPawApp(
  appId: string,
  entryPage?: string,
  options: { force?: boolean } = {},
): Promise<void> {
  if (options.force) return reloadPawApp(appId, entryPage);
  const pending = loadingPlugins.get(appId);
  if (pending) return pending;
  return loadFrontendPlugin(appId, {
    expectedType: "app",
    entryPage,
    force: options.force,
  });
}

/** Force reload an installed PawApp after an update. */
export function reloadPawApp(appId: string, entryPage?: string): Promise<void> {
  // Supersede any load that is still fetching this app's entry, before this
  // reload waits for it. Waiting first let the old build import and register
  // its page just before the replacement ran.
  bumpLoadGeneration(appId);
  const pending = loadingPlugins.get(appId);
  if (pending) {
    // The bump above makes this load step aside, and it may now reject as
    // superseded. Wait for it to unwind either way: its failure is not this
    // reload's failure.
    return pending
      .catch(() => {})
      .then(() =>
        loadFrontendPlugin(appId, {
          expectedType: "app",
          entryPage,
          force: true,
        }),
      );
  }
  return loadFrontendPlugin(appId, {
    expectedType: "app",
    entryPage,
    force: true,
  });
}

/** Ensure a frontend is present, joining any installation reload in flight. */
export function ensureFrontendPlugin(pluginId: string): Promise<void> {
  return loadFrontendPlugin(pluginId);
}

/** Reload a frontend plugin after installation or update. */
export function reloadFrontendPlugin(pluginId: string): Promise<boolean> {
  // A reinstall can keep both the manifest version and the entry path, so the
  // catalog cannot tell the builds apart. Bumping the generation here is what
  // makes an in-flight load of the previous build step aside; without it that
  // load imported after the new one and the old page came back.
  bumpLoadGeneration(pluginId);
  const pending = loadingPlugins.get(pluginId);
  if (pending) {
    return pending
      .catch(() => {})
      .then(() =>
        loadFrontendPlugin(pluginId, { force: true }).then(() => true),
      );
  }
  return loadFrontendPlugin(pluginId, { force: true }).then(() => true);
}

/**
 * Wait for every load and list request still in flight.
 *
 * Tests use this instead of sleeping between cases. Both matter: a load left
 * running writes `latestRecords`, and a list request left running would
 * supersede the next case's own request and make its records look stale. A
 * fixed sleep both slows the suite down and stops being enough on a slower
 * machine.
 */
export async function __flushLoads(): Promise<void> {
  let awaitedRequestId = -1;
  for (let attempt = 0; attempt < 5; attempt += 1) {
    const request = latestCatalogRequestInFlight;
    if (
      !loadingPlugins.size &&
      (!request || request.requestId === awaitedRequestId)
    )
      return;
    const pending: Promise<unknown>[] = [...loadingPlugins.values()];
    if (request) pending.push(request.promise);
    await Promise.allSettled(pending);
    awaitedRequestId = request ? request.requestId : awaitedRequestId;
  }
}

/** Reset pending loads between unit tests. */
export function resetPawAppLoaderForTests(): void {
  loaderEpoch += 1;
  loadingPlugins.clear();
  executedPluginIds.clear();
  pendingImports.clear();
  loadGenerations.clear();
  confirmedUnavailable.clear();
  confirmedStateSequences.clear();
  statusProbes.clear();
  changeEpochs.clear();
  changeSequence = 0;
  declarationOwners.clear();
  latestRecords.clear();
  stopChanges?.();
  stopChanges = undefined;
  latestCatalogRequest = 0;
  latestCatalogRequestInFlight = null;
}
