/** Frontend plugin loading utilities. */

import { getApiToken, getApiUrl } from "../api/config";
import { fetchPluginStatus } from "../api/modules/plugin";
import { removePluginRuntime } from "./pluginRuntimeCleanup";
import {
  isRouteRegistrationPending,
  routeRegistry,
  subscribeRouteRegistrationRemovals,
} from "./registry/store";
import {
  subscribeToPluginChanges,
  type PluginChangeDetail,
} from "../utils/pluginChangeEvents";
import { harnessRegistry, refreshHarnessCatalog } from "./harnesses";
import { loadHostUiDependencies } from "./hostUiDependencies";
import {
  createScopedPluginScope,
  ensureScopedEntryUrl,
  registerPluginEntryScope,
  unregisterPluginEntryScope,
  wrapPluginEntrySource,
} from "./pluginEntryScope";
import {
  clearPluginSdkDeclaration,
  getPluginSdkDeclaration,
  replacePluginSdkDeclarations,
  setPluginSdkDeclaration,
  type PluginSdkDeclaration,
} from "./registry/pluginSdk";
import {
  isEmptyDisposable,
  type Disposable,
  type RouteRegistrationIdentity,
} from "./registry/types";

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
  /** The backend is still activating plugins, or the list request failed. */
  pending?: boolean;
}

export class PawAppStartingError extends Error {
  name = "PawAppStartingError";
}

interface PendingPluginLoad {
  generation: number;
  promise: Promise<void>;
  expectedType?: "app";
  entryPage?: string;
}

const loadingPlugins = new Map<string, PendingPluginLoad>();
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
 * Entry executions whose import is still valid and evaluating right now.
 *
 * A revoked candidate may keep running its module (for example, while waiting
 * on a top-level await), but it no longer protects declarations: a catalog
 * refresh must be free to seed or clear a declaration for a plugin whose only
 * pending import has already lost its entry identity. Tokens keep overlapping
 * imports distinct, and a revoked token is removed before the module ends.
 */
const activeImports = new Map<string, Set<symbol>>();

function activateImport(pluginId: string, token: symbol): void {
  const tokens = activeImports.get(pluginId) ?? new Set<symbol>();
  tokens.add(token);
  activeImports.set(pluginId, tokens);
}

function deactivateImport(pluginId: string, token: symbol): void {
  const tokens = activeImports.get(pluginId);
  if (!tokens) return;
  tokens.delete(token);
  if (tokens.size === 0) activeImports.delete(pluginId);
}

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
 * The generation of the runtime that is actually live for each plugin.
 *
 * A forced reload bumps `loadGenerations` before it knows whether the new
 * entry can run. If that attempt fails before tearing down the old runtime,
 * the old build is still the active one and must keep its API access. A
 * superseded script is blocked only when another load generation is current
 * *and* the active runtime belongs to a different generation.
 */
const activeGenerations = new Map<string, number>();

/**
 * Plugins whose unavailability was explicitly confirmed, rather than merely
 * absent from a list.
 *
 * `latestRecords` can still hold the pre-disable record while the refresh is
 * in flight. An entry that finishes importing in that window must use this
 * marker, not that stale record, to know the teardown was authoritative.
 */
const confirmedUnavailable = new Map<string, number>();
/** The live PawApp route id captured before an uninstall drops its routes. */
const unloadedAppRouteIds = new Map<string, string>();

/**
 * The latest authoritative plugin state we have seen outside the catalog.
 * A catalog request that started before this sequence must not apply its
 * disabled-record teardown; the status probe already said the plugin is
 * enabled, and the catalog response is older than that answer.
 */
const confirmedStateSequences = new Map<string, number>();

/**
 * Status probes currently in flight for a plugin, keyed by the change epoch
 * that started them. A catalog must only be filtered by a probe for the
 * current epoch: an older disable probe still waiting for its answer must not
 * stop a newer enable's catalog from restoring the plugin.
 */
const statusProbes = new Map<string, Map<number, number>>();

function beginStatusProbe(pluginId: string, changeEpoch: number): void {
  let probes = statusProbes.get(pluginId);
  if (!probes) {
    probes = new Map();
    statusProbes.set(pluginId, probes);
  }
  probes.set(changeEpoch, (probes.get(changeEpoch) ?? 0) + 1);
}

function endStatusProbe(pluginId: string, changeEpoch: number): void {
  const probes = statusProbes.get(pluginId);
  if (!probes) return;
  const remaining = (probes.get(changeEpoch) ?? 1) - 1;
  if (remaining > 0) probes.set(changeEpoch, remaining);
  else probes.delete(changeEpoch);
  if (probes.size === 0) statusProbes.delete(pluginId);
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

function hasCurrentStatusProbe(pluginId: string): boolean {
  const probes = statusProbes.get(pluginId);
  if (!probes) return false;
  return probes.has(changeEpochs.get(pluginId) ?? 0);
}

function bumpLoadGeneration(pluginId: string): number {
  const next = (loadGenerations.get(pluginId) ?? 0) + 1;
  loadGenerations.set(pluginId, next);
  revokeCandidateEntries(pluginId);
  return next;
}

function isLoadGenerationCurrent(
  pluginId: string,
  generation: number | undefined,
): boolean {
  if (generation === undefined) return true;
  return (loadGenerations.get(pluginId) ?? 0) === generation;
}

interface RegistrationRecord {
  owner: symbol;
  handle: Disposable;
  routePaths: string[];
  routeRegistrations: RouteRegistrationIdentity[];
  disposed: boolean;
  dispose: () => void;
}

interface EntryExecution {
  token: symbol;
  declaration: PluginSdkDeclaration | undefined;
  committed: boolean;
  registrations: RegistrationRecord[];
  declarationToken?: symbol;
  ownsGlobalDeclaration: boolean;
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
 * The declaration token installed by each runtime-slot owner.
 *
 * A late rollback has to tell "the runtime's own declaration" apart from a
 * declaration a newer catalog snapshot or newer runtime has written since.
 * Comparing against this identity prevents the old attempt from deleting the
 * newer answer when it finally finishes.
 */
const runtimeDeclarationTokens = new Map<
  string,
  { runtimeOwner: symbol; declarationToken: symbol }
>();

/**
 * Which load currently owns the plugin's runtime registrations.
 *
 * A load request's generation says whether that request is still allowed to
 * run; it cannot say who owns state that an earlier attempt already registered.
 * A forced reload bumps the generation before it even fetches the catalog, so
 * if that request fails early the previous attempt is still the owner of its
 * half-installed routes and theme. Tracking ownership separately lets that
 * attempt roll its own state back without letting a late failure tear down a
 * newer instance that has already taken over.
 */
const runtimeOwners = new Map<string, symbol>();

/**
 * Entry executions currently allowed to call the plugin registration APIs.
 *
 * Each execution has one of three effective states: candidate (still
 * evaluating and subject to its load generation), committed (a live instance
 * whose callbacks stay usable until it is replaced or unloaded), or revoked
 * (removed from this map). An ordinary re-execution on a healthy runtime adds
 * a second entry instead of replacing the committed one: both instances can
 * remain live, and a candidate's failure only removes its own record.
 */
const entriesByPlugin = new Map<string, Map<symbol, EntryExecution>>();

/** Which registration records own each route path, for commit checks. */
const routeEntryOwners = new Map<
  string,
  Map<string, Set<RegistrationRecord>>
>();

/** Active registry identities currently backing each ownership record. */
const routeRegistrationOwners = new Map<
  symbol,
  { pluginId: string; path: string; record: RegistrationRecord }
>();

subscribeRouteRegistrationRemovals(({ pluginId, path, token }) => {
  forgetRouteRegistration(pluginId, path, token);
});

function getEntry(pluginId: string, token: symbol): EntryExecution | undefined {
  return entriesByPlugin.get(pluginId)?.get(token);
}

function addEntryOwner(
  pluginId: string,
  owner: symbol,
  declaration: PluginSdkDeclaration | undefined,
  declarationToken?: symbol,
  ownsGlobalDeclaration = false,
): EntryExecution {
  const entries = entriesByPlugin.get(pluginId) ?? new Map();
  const entry: EntryExecution = {
    token: owner,
    declaration,
    committed: false,
    registrations: [],
    declarationToken,
    ownsGlobalDeclaration,
  };
  entries.set(owner, entry);
  entriesByPlugin.set(pluginId, entries);
  return entry;
}

function noteRegistrationRoutes(
  pluginId: string,
  record: RegistrationRecord,
): void {
  if (record.routeRegistrations.length === 0) return;
  const byPath = routeEntryOwners.get(pluginId) ?? new Map();
  for (const identity of record.routeRegistrations) {
    routeRegistrationOwners.set(identity.token, {
      pluginId,
      path: identity.path,
      record,
    });
    const records = byPath.get(identity.path) ?? new Set<RegistrationRecord>();
    records.add(record);
    byPath.set(identity.path, records);
  }
  routeEntryOwners.set(pluginId, byPath);
}

function forgetRegistrationRoutes(
  pluginId: string,
  record: RegistrationRecord,
): void {
  for (const identity of record.routeRegistrations) {
    const owner = routeRegistrationOwners.get(identity.token);
    if (owner?.record === record)
      routeRegistrationOwners.delete(identity.token);
  }
  record.routeRegistrations = [];
  record.routePaths = [];
  const byPath = routeEntryOwners.get(pluginId);
  if (!byPath) return;
  for (const [path, records] of byPath) {
    records.delete(record);
    if (records.size === 0) byPath.delete(path);
  }
  if (byPath.size === 0) routeEntryOwners.delete(pluginId);
}

function forgetEntryRoutes(pluginId: string, owner: symbol): void {
  for (const [token, registration] of [...routeRegistrationOwners]) {
    if (
      registration.pluginId === pluginId &&
      registration.record.owner === owner
    ) {
      routeRegistrationOwners.delete(token);
    }
  }
  const byPath = routeEntryOwners.get(pluginId);
  if (byPath) {
    for (const [path, records] of byPath) {
      for (const record of [...records]) {
        if (record.owner !== owner) continue;
        records.delete(record);
        record.routeRegistrations = [];
        record.routePaths = [];
      }
      if (records.size === 0) byPath.delete(path);
    }
    if (byPath.size === 0) routeEntryOwners.delete(pluginId);
  }
}

/** Follow a base route removed outside the loader. */
function forgetRouteRegistration(
  pluginId: string,
  path: string,
  token: symbol,
): void {
  const owner = routeRegistrationOwners.get(token);
  if (!owner || owner.pluginId !== pluginId) return;
  routeRegistrationOwners.delete(token);
  const record = owner.record;
  record.routeRegistrations = record.routeRegistrations.filter(
    (identity) => identity.token !== token,
  );
  record.routePaths = [
    ...new Set(record.routeRegistrations.map((identity) => identity.path)),
  ];
  const byPath = routeEntryOwners.get(pluginId);
  if (!byPath) return;
  const records = byPath.get(path);
  records?.delete(record);
  if (records && records.size === 0) byPath.delete(path);
  if (byPath.size === 0) routeEntryOwners.delete(pluginId);
}

/**
 * A route is committable for the ordinary-load shortcut only when the entry
 * that currently backs it has committed. The registry marks a route as pending
 * while its synchronous notify callbacks run, before the loader has received
 * the returned handle to record ownership; such a registration is still
 * uncommitted during that window.
 *
 * For a given path the effective registration can be a top `route.replace()`
 * override rather than the base route, so ownership is resolved through that
 * override's token when one exists. A registration disposed manually by the
 * plugin leaves the ownership set immediately, and routes added outside a
 * scoped entry (tests and direct host registrations) have no owner and keep
 * their trusted status.
 */
function isRouteCommitted(pluginId: string, path: string): boolean {
  if (isRouteRegistrationPending(path)) return false;
  const effectiveToken = routeRegistry.effectiveRegistrationToken(path);
  if (effectiveToken !== undefined) {
    const owner = routeRegistrationOwners.get(effectiveToken);
    if (owner && owner.record.disposed) return false;
    if (owner && owner.pluginId === pluginId) {
      return Boolean(getEntry(pluginId, owner.record.owner)?.committed);
    }
  }
  const records = routeEntryOwners.get(pluginId)?.get(path);
  if (!records || records.size === 0) return true;
  for (const record of records) {
    if (record.disposed) continue;
    if (getEntry(pluginId, record.owner)?.committed) return true;
  }
  return false;
}

function disposeEntryRegistrations(pluginId: string, owner: symbol): void {
  const entry = getEntry(pluginId, owner);
  if (!entry) return;
  for (const record of [...entry.registrations]) record.dispose();
  entry.registrations.length = 0;
  forgetEntryRoutes(pluginId, owner);
}

function withdrawEntryDeclaration(
  pluginId: string,
  entry: EntryExecution,
): void {
  if (!entry.ownsGlobalDeclaration || entry.declarationToken === undefined) {
    return;
  }
  if (declarationOwners.get(pluginId) !== entry.declarationToken) return;
  clearPluginSdkDeclaration(pluginId);
  declarationOwners.delete(pluginId);
  entry.ownsGlobalDeclaration = false;
}

function removeEntryOwner(pluginId: string, owner: symbol): void {
  disposeEntryRegistrations(pluginId, owner);
  const entries = entriesByPlugin.get(pluginId);
  if (!entries) return;
  entries.delete(owner);
  if (entries.size === 0) entriesByPlugin.delete(pluginId);
  forgetEntryRoutes(pluginId, owner);
}

/**
 * A new forced generation makes every still-uncommitted candidate stale.
 * Withdraw its registrations now, before any retry can mistake a candidate's
 * route for a committed one; committed instances stay untouched until the
 * replacement actually drops the runtime.
 */
function revokeCandidateEntries(pluginId: string): void {
  const entries = entriesByPlugin.get(pluginId);
  if (!entries) return;
  for (const entry of [...entries.values()]) {
    if (entry.committed) continue;
    // Withdraw a declaration this candidate installed before the module is
    // allowed to finish. A module idling on top-level await cannot keep a
    // disabled or superseded build's capability gate open.
    withdrawEntryDeclaration(pluginId, entry);
    deactivateImport(pluginId, entry.token);
    removeEntryOwner(pluginId, entry.token);
  }
}

function clearEntryExecutions(pluginId: string): void {
  const entries = entriesByPlugin.get(pluginId);
  if (entries) {
    for (const entry of [...entries.values()]) {
      deactivateImport(pluginId, entry.token);
      disposeEntryRegistrations(pluginId, entry.token);
    }
  }
  entriesByPlugin.delete(pluginId);
  routeEntryOwners.delete(pluginId);
  for (const [token, registration] of [...routeRegistrationOwners]) {
    if (registration.pluginId === pluginId) {
      routeRegistrationOwners.delete(token);
    }
  }
}

function hasOtherRuntimeOwner(
  pluginId: string,
  runtimeOwner: symbol | undefined,
): boolean {
  if (runtimeOwner === undefined) return false;
  const owner = runtimeOwners.get(pluginId);
  return owner !== undefined && owner !== runtimeOwner;
}

function hasProtectedRuntimeOwner(
  pluginId: string,
  runtimeOwner: symbol | undefined,
  generation: number | undefined,
): boolean {
  if (hasOtherRuntimeOwner(pluginId, runtimeOwner)) return true;
  // A task that never claimed a runtime can still be a superseded attempt
  // (for example, it was still fetching its entry). A stale generation plus
  // any live owner means a newer load has taken over and must be left alone.
  return (
    !isLoadGenerationCurrent(pluginId, generation) &&
    runtimeOwners.has(pluginId)
  );
}

function rollbackFailedLoad(
  pluginId: string,
  runtimeOwner: symbol | undefined,
  catalogSeedOwners: readonly (symbol | undefined)[] = [],
): void {
  if (
    runtimeOwner !== undefined &&
    runtimeOwners.get(pluginId) === runtimeOwner
  ) {
    dropRuntime(pluginId, {
      runtimeOwner,
      preserveForeignDeclaration: true,
    });
  }
  for (const seedOwner of catalogSeedOwners) {
    rollbackCatalogSeedDeclaration(pluginId, seedOwner);
  }
}

/**
 * The declaration identity seeded by the accepted catalog snapshot a record
 * came from. A catalog may advertise an SDK declaration for a plugin that is
 * not running yet; if the first load fails before it installs its own
 * declaration, that prefill is the only thing left to withdraw. It is kept
 * per record, not per id, so a newer accepted snapshot or a newer import that
 * already took over the declaration cannot be mistaken for this one.
 */
const seededDeclarationOwners = new WeakMap<FrontendPluginInfo, symbol>();

function rollbackCatalogSeedDeclaration(
  pluginId: string,
  seedOwner: symbol | undefined,
): void {
  if (!seedOwner) return;
  if (executedPluginIds.has(pluginId)) return;
  if (activeImports.has(pluginId)) return;
  if (declarationOwners.get(pluginId) !== seedOwner) return;
  clearPluginSdkDeclaration(pluginId);
  declarationOwners.delete(pluginId);
}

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
function dropRuntime(
  pluginId: string,
  options: { runtimeOwner?: symbol; preserveForeignDeclaration?: boolean } = {},
): void {
  const currentOwner = declarationOwners.get(pluginId);
  const recorded = options.runtimeOwner
    ? runtimeDeclarationTokens.get(pluginId)
    : undefined;
  const preserveDeclaration = Boolean(
    options.preserveForeignDeclaration &&
      currentOwner !== undefined &&
      (options.runtimeOwner === undefined ||
        recorded?.runtimeOwner !== options.runtimeOwner ||
        recorded.declarationToken !== currentOwner),
  );
  removePluginRuntime(pluginId, {
    preserveSdkDeclaration: preserveDeclaration,
  });
  executedPluginIds.delete(pluginId);
  activeGenerations.delete(pluginId);
  // The declaration describes the build that is running. With the runtime gone
  // there is nothing left for a capability check to answer for, and a caller
  // that reloads later installs the declaration of whatever it evaluates.
  // A late rollback from an old entry must not erase a newer catalog seed or
  // newer runtime declaration that has replaced this one in the meantime.
  if (!preserveDeclaration) {
    clearPluginSdkDeclaration(pluginId);
    declarationOwners.delete(pluginId);
  }
  const activeOwner = runtimeOwners.get(pluginId);
  if (!preserveDeclaration) {
    runtimeDeclarationTokens.delete(pluginId);
  } else if (
    options.runtimeOwner !== undefined &&
    runtimeDeclarationTokens.get(pluginId)?.runtimeOwner ===
      options.runtimeOwner
  ) {
    runtimeDeclarationTokens.delete(pluginId);
  }
  if (
    options.runtimeOwner === undefined ||
    activeOwner === undefined ||
    activeOwner === options.runtimeOwner
  ) {
    runtimeOwners.delete(pluginId);
  }
  clearEntryExecutions(pluginId);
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
  const appRoute = routeRegistry
    .snapshot()
    .find(
      (route) => route.source === pluginId && route.path.startsWith("/apps/"),
    );
  if (appRoute) unloadedAppRouteIds.set(pluginId, appRoute.id);
  const sequence = nextChangeSequence();
  confirmedUnavailable.set(pluginId, sequence);
  confirmedStateSequences.set(pluginId, sequence);
  bumpLoadGeneration(pluginId);
  dropRuntime(pluginId);
}

/** Consume the PawApp route id captured before an uninstall removed routes. */
export function consumeUnloadedAppRouteId(
  pluginId: string,
): string | undefined {
  const routeId = unloadedAppRouteIds.get(pluginId);
  unloadedAppRouteIds.delete(pluginId);
  return routeId;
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
  beginStatusProbe(pluginId, changeEpoch);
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
    endStatusProbe(pluginId, changeEpoch);
  }
}

const CATALOG_RECONCILE_ATTEMPTS = 3;
const CATALOG_RECONCILE_RETRY_DELAYS_MS = [250, 1000];

function waitForCatalogRetry(delayMs: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, delayMs));
}

/**
 * Fetch the catalog for one change notice, retrying a transient failure for
 * cross-tab installs.
 *
 * A first-time install exists only in the backend until this tab's list
 * refresh sees it, so a failed list request would otherwise drop the event
 * forever. Retries are bounded and stop as soon as a newer notice for the
 * same plugin bumps its change epoch: a newer disable, uninstall, or install
 * always wins over the pending retry of an older notice.
 */
async function fetchCatalogForChange(
  change: PluginChangeDetail,
  changeEpoch: number,
): Promise<PluginCatalog | null> {
  const pluginId = change.pluginId;
  const retryable =
    Boolean(pluginId) &&
    change.reason === "installed" &&
    !change.localReloadHandled;
  const attempts = retryable ? CATALOG_RECONCILE_ATTEMPTS : 1;
  let lastError: unknown;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    if (pluginId && !isCurrentChange(pluginId, changeEpoch)) return null;
    try {
      return await fetchCatalog();
    } catch (error) {
      lastError = error;
      if (pluginId && !isCurrentChange(pluginId, changeEpoch)) return null;
      if (attempt >= attempts - 1) break;
      await waitForCatalogRetry(
        CATALOG_RECONCILE_RETRY_DELAYS_MS[attempt] ?? 1000,
      );
      if (pluginId && !isCurrentChange(pluginId, changeEpoch)) return null;
    }
  }
  if (retryable) {
    console.error(
      `[PluginLoader] could not reconcile installed plugin ${pluginId} after ${attempts} attempts:`,
      lastError,
    );
  } else {
    console.warn("[PluginLoader] catalog refresh failed:", lastError);
  }
  return null;
}

function watchChanges(): void {
  if (stopChanges) return;
  const reconcile = (change: PluginChangeDetail = {}) => {
    const changeEpoch = change.pluginId ? bumpChangeEpoch(change.pluginId) : 0;
    if (change.pluginId && change.reason === "uninstalled") {
      // Invalidate pending loads immediately. Waiting for the harness catalog
      // would leave an already-fetched entry able to run while /agents/backends
      // is slow.
      unloadPluginRuntime(change.pluginId);
    }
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
      if (change.pluginId && change.reason === "disabled") {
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
      const catalog = await fetchCatalogForChange(change, changeEpoch);
      if (catalog === null) {
        // No catalog was accepted: either a newer notice owns reconciliation
        // or the refresh exhausted its retries. In both cases the records in
        // `latestRecords` are from an older list and must not drive a reload.
        return;
      }
      // Two tabs can enable plugins concurrently. A stale response must not
      // make this notice read `latestRecords` before the request that
      // superseded it has landed: the plugin it enabled may only appear in
      // that newer list. Wait for the settled snapshot before deciding.
      let catalogSettled = true;
      if (catalog?.stale) {
        catalogSettled = await whenCatalogSettled(catalog.requestId);
      }
      const pendingEnsure = new Map<string, FrontendPluginInfo>();
      const pendingReload = new Set<string>();
      const installedReloadRecords = new Map<string, FrontendPluginInfo>();
      if (
        change.pluginId &&
        change.reason === "enabled" &&
        isCurrentChange(change.pluginId, changeEpoch) &&
        catalogSettled
      ) {
        const record = latestRecords.get(change.pluginId);
        if (
          record &&
          isRunnableRecord(record) &&
          !executedPluginIds.has(record.id)
        ) {
          // Enabling is an ensure, not a forced rebuild: the settings page
          // also loads the plugin it just enabled, and a forced reload here
          // would execute the same entry a second time. An in-flight load is
          // joined and an already-running build is left alone.
          pendingEnsure.set(change.pluginId, record);
        }
      }
      if (
        change.pluginId &&
        change.reason === "installed" &&
        !change.localReloadHandled &&
        isCurrentChange(change.pluginId, changeEpoch) &&
        catalogSettled
      ) {
        const record = latestRecords.get(change.pluginId);
        if (record && isRunnableRecord(record) && !isHarnessFrontend(record)) {
          // A reinstall can keep the same version and entry path, so the
          // catalog cannot tell the builds apart: force a reload instead of
          // joining the old runtime. The initiating tab marks the local event
          // as already handled because its installer reloads the runtime itself.
          pendingReload.add(change.pluginId);
          installedReloadRecords.set(change.pluginId, record);
        }
      }
      for (const row of harnessRegistry.getSnapshot()) {
        if (!row.plugin_id) continue;
        if (row.status !== "available") unloadPluginRuntime(row.plugin_id);
        else if (
          !row.instance_of &&
          !harnessRegistry.getSettings(row.id) &&
          !pendingEnsure.has(row.plugin_id) &&
          !loadingPlugins.has(row.plugin_id)
        ) {
          pendingReload.add(row.plugin_id);
        }
      }
      await Promise.allSettled([
        ...[...pendingEnsure].map(async ([pluginId, record]) => {
          try {
            // The accepted catalog snapshot already contains the enabled
            // record. Reuse it instead of issuing a second list request that
            // can fail with 503 and leave the plugin permanently unloaded.
            return await ensureEnabledPlugin(pluginId, {
              catalogRecord: record,
            });
          } catch (error) {
            if (
              !(error instanceof PluginLoadSuperseded) &&
              isCurrentChange(pluginId, changeEpoch)
            ) {
              console.error(
                `[PluginLoader] could not load enabled plugin ${pluginId}:`,
                error,
              );
            }
            throw error;
          }
        }),
        ...[...pendingReload].map(async (pluginId) => {
          const record = installedReloadRecords.get(pluginId);
          if (!record) return reloadFrontendPlugin(pluginId);
          try {
            // The list request that accepted this install already returned
            // the record; a second list fetch during reload can fail (503)
            // after the install notice was valid. Load from the accepted
            // snapshot and surface a reload failure instead of swallowing it.
            return await reloadFrontendPlugin(pluginId, {
              catalogRecord: record,
            });
          } catch (error) {
            if (
              !(error instanceof PluginLoadSuperseded) &&
              isCurrentChange(pluginId, changeEpoch)
            ) {
              console.error(
                `[PluginLoader] could not load installed plugin ${pluginId}:`,
                error,
              );
            }
            throw error;
          }
        }),
      ]);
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
  /** Plugin activation was still running when this startup list was taken. */
  pending?: boolean;
}

interface CatalogRequestOptions {
  pawAppId?: string;
  /** Ask for activation progress alongside the list. */
  startup?: boolean;
  signal?: AbortSignal;
}

/**
 * Whether an accepted list request may describe this plugin.
 *
 * A request started before a disable/uninstall or before an authoritative
 * status answer is stale for that plugin, even when it is the newest request
 * overall. It must not seed an SDK declaration or replace the catalog record
 * for the plugin; the other plugins in the same response are unaffected.
 */
function isCatalogPluginFresh(
  pluginId: string,
  changeSequenceAtStart: number,
): boolean {
  if (hasCurrentStatusProbe(pluginId)) return false;
  const stateSequence = confirmedStateSequences.get(pluginId);
  if (stateSequence !== undefined && changeSequenceAtStart < stateSequence) {
    return false;
  }
  const marker = confirmedUnavailable.get(pluginId);
  return !(marker !== undefined && changeSequenceAtStart < marker);
}

/**
 * Fetch the plugin list, refusing to act for a caller from a previous
 * generation. Internal: `expectedEpoch` exists so a load started before a test
 * reset cannot advance the request counter that the next case measures
 * against.
 */
async function fetchCatalog(
  expectedEpoch?: number,
  { pawAppId, startup, signal }: CatalogRequestOptions = {},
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
  let query = startup ? "?startup=1" : "";
  if (pawAppId) query = `?pawapp_id=${encodeURIComponent(pawAppId)}`;
  const promise = (async (): Promise<PluginCatalog> => {
    const response = await fetch(getApiUrl(`/frontend_plugin${query}`), {
      headers: authHeaders(),
      ...(startup && { cache: "no-store", signal }),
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
    const data = await response.json();
    // Ordinary requests and older servers return a plain list.
    const { plugins, pending }: Pick<PluginCatalog, "plugins" | "pending"> =
      Array.isArray(data) ? { plugins: data } : data;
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
      const freshPlugins = plugins.filter((plugin) =>
        isCatalogPluginFresh(plugin.id, changeSequenceAtStart),
      );
      const freshPluginIds = new Set(freshPlugins.map((plugin) => plugin.id));
      const seeded = freshPlugins.filter(
        (plugin) =>
          isRunnableRecord(plugin) &&
          !executedPluginIds.has(plugin.id) &&
          !activeImports.has(plugin.id),
      );
      replacePluginSdkDeclarations(
        seeded.map((plugin) => ({
          id: plugin.id,
          sdkVersion: plugin.sdk_version,
          sdkCapabilities: plugin.sdk_capabilities,
        })),
        { keep: [...executedPluginIds, ...activeImports.keys()] },
      );
      // Whatever the list wrote belongs to no import. Only a plugin that is
      // still evaluating keeps its import owner, and the list did not touch
      // it. A revoked import that merely waits for its module to finish must
      // no longer protect its declaration.
      for (const id of [...declarationOwners.keys()]) {
        if (!activeImports.has(id)) declarationOwners.delete(id);
      }
      for (const plugin of seeded) {
        if (!plugin.sdk_version) continue;
        const seedOwner = Symbol(plugin.id);
        seededDeclarationOwners.set(plugin, seedOwner);
        declarationOwners.set(plugin.id, seedOwner);
      }
      const incomingIds = new Set(plugins.map((plugin) => plugin.id));
      for (const id of [...latestRecords.keys()]) {
        if (
          !incomingIds.has(id) &&
          isCatalogPluginFresh(id, changeSequenceAtStart)
        ) {
          latestRecords.delete(id);
        }
      }
      for (const plugin of freshPlugins) {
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
        if (!freshPluginIds.has(plugin.id)) continue;
        // A status probe is the authoritative answer and is still in flight.
        // Do not let a catalog that may predate it unload or mark the plugin.
        if (hasCurrentStatusProbe(plugin.id)) continue;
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
    return { plugins, stale, requestId, pending };
  })();
  latestCatalogRequestInFlight = { requestId, promise };
  return promise;
}

/** Fetch the plugin list with the signature callers already use. */
export async function fetchFrontendPlugins(
  pawAppId?: string,
): Promise<PluginCatalog> {
  return fetchCatalog(undefined, { pawAppId });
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

function hasCommittedPawAppRoute(
  pluginId: string,
  entryPage?: string,
): boolean {
  return routeRegistry
    .snapshot()
    .some(
      (route) =>
        route.source === pluginId &&
        route.path.startsWith("/apps/") &&
        (!entryPage || route.path === entryPage) &&
        isRouteCommitted(pluginId, route.path),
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
  if (hasCommittedPawAppRoute(appId, entryPage)) return;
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
    /** Called when this attempt becomes the owner of the runtime state. */
    onRuntimeOwned?: (owner: symbol) => void;
    /** Postcondition checked before a successful entry is committed. */
    validate?: () => void;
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
  // Parse and wrap before touching the running runtime or declaration: a
  // syntax error in the new entry must leave the old build exactly as it was.
  const wrappedSource = wrapPluginEntrySource(source);
  const previous = getPluginSdkDeclaration(plugin.id);
  const previousOwner = declarationOwners.get(plugin.id);
  // `route.add` refuses a duplicate id, so a forced reload has to clear the old
  // registrations before the new entry can register. Failing after this point
  // leaves the plugin uninstalled rather than half-updated: restoring the old
  // routes would mean re-registering them against a `route.add` that refuses
  // duplicates, and a snapshot cannot carry `meta` and `caseSensitive` back
  // faithfully. An uninstalled plugin is a state the UI already knows how to
  // show; a plugin with some of its routes back is not.
  const runtimeToken = Symbol(plugin.id);
  const ownsRuntime = (): boolean =>
    runtimeOwners.get(plugin.id) === runtimeToken;
  const wasRunning = executedPluginIds.has(plugin.id);
  // Ordinary re-execution on a healthy runtime is a candidate transaction:
  // it must not overwrite the live instance's ownership or identity until its
  // entry and caller postconditions both succeed. Its additions are recorded
  // so a failure withdraws only what it added.
  const candidateOnHealthyRuntime = !options.force && wasRunning;
  let runtimeDropped = false;
  if (options.force) {
    dropRuntime(plugin.id);
    runtimeDropped = true;
    options.onRuntimeDropped?.();
    runtimeOwners.set(plugin.id, runtimeToken);
    options.onRuntimeOwned?.(runtimeToken);
  } else if (!wasRunning) {
    // No committed runtime exists yet. If a superseded attempt still owns the
    // runtime slot, it may have left a route or theme from a half-finished
    // import; that is not a healthy instance and must not make the replacement
    // fail on duplicate routes. Clear only that owned half-state before this
    // attempt claims ownership, then claim before the import rather than only
    // after it succeeds.
    const staleRuntimeOwner = runtimeOwners.get(plugin.id);
    if (staleRuntimeOwner !== undefined) {
      dropRuntime(plugin.id, {
        runtimeOwner: staleRuntimeOwner,
        preserveForeignDeclaration: true,
      });
      runtimeDropped = true;
    }
    runtimeOwners.set(plugin.id, runtimeToken);
    options.onRuntimeOwned?.(runtimeToken);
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
  // A candidate running beside a healthy instance does not replace the
  // plugin-wide declaration while it evaluates: the old instance's SDK calls
  // must keep using the declaration it committed with (the scoped call context
  // supplies that snapshot). Its declaration becomes plugin-wide only when the
  // candidate itself commits.
  if (!candidateOnHealthyRuntime) {
    if (written) {
      setPluginSdkDeclaration(plugin.id, written);
    } else {
      clearPluginSdkDeclaration(plugin.id);
    }
    declarationOwners.set(plugin.id, declarationToken);
    runtimeDeclarationTokens.set(plugin.id, {
      runtimeOwner: runtimeToken,
      declarationToken,
    });
  }
  /**
   * Whether the declaration in force is still the one this attempt wrote.
   *
   * Ownership is by identity, not by content: two builds can declare the same
   * version and capabilities, and comparing values would let an older import
   * that fails afterwards roll back a newer build's identical declaration.
   */
  const stillOurs = (): boolean =>
    declarationOwners.get(plugin.id) === declarationToken;
  const restoreDeclaration = (): void => {
    if (previous) setPluginSdkDeclaration(plugin.id, previous);
    else clearPluginSdkDeclaration(plugin.id);
    if (previousOwner) declarationOwners.set(plugin.id, previousOwner);
    else declarationOwners.delete(plugin.id);
  };
  // Bind this evaluation to its own instance identity. The scope guard checks
  // the entry state and, while it is still a candidate, the load generation.
  // A committed entry is no longer limited by a later request's generation:
  // its live components remain usable until this instance is actually
  // replaced or unloaded. A failed candidate is removed permanently, so its
  // saved callbacks cannot write into an ordinary retry reusing a generation.
  const entry = addEntryOwner(
    plugin.id,
    runtimeToken,
    written,
    declarationToken,
    !candidateOnHealthyRuntime,
  );
  const disposeRegistrations = (): void => {
    disposeEntryRegistrations(plugin.id, runtimeToken);
  };
  const scopedScope = createScopedPluginScope(
    window,
    plugin.id,
    () => {
      const current = getEntry(plugin.id, runtimeToken);
      if (!current) return false;
      if (current.committed) return true;
      return isLoadGenerationCurrent(plugin.id, options.generation);
    },
    (handle, routePaths, routeRegistrations) => {
      const current = getEntry(plugin.id, runtimeToken);
      if (!current) {
        try {
          handle.dispose();
        } catch {
          // A revoked entry's late registration must not survive.
        }
        return handle;
      }
      if (isEmptyDisposable(handle)) return handle;
      const byPath = routeEntryOwners.get(plugin.id);
      const identities: RouteRegistrationIdentity[] =
        routeRegistrations.length > 0
          ? [...routeRegistrations]
          : routePaths.map((path) => ({
              token: Symbol(`route:${path}`),
              path,
            }));
      // Identities carried by the returned handle describe what the registry
      // actually accepted, including a `route.replace()` override that shares
      // a path with the base route. Fallback paths (handles without identity
      // metadata) still skip paths already owned by a live record.
      const registeredIdentities =
        routeRegistrations.length > 0
          ? identities
          : identities.filter((identity) => {
              const existing = byPath?.get(identity.path);
              return (
                !existing || [...existing].every((record) => record.disposed)
              );
            });
      const record: RegistrationRecord = {
        owner: runtimeToken,
        handle,
        routePaths: registeredIdentities.map((identity) => identity.path),
        routeRegistrations: registeredIdentities,
        disposed: false,
        dispose: () => {},
      };
      record.dispose = () => {
        if (record.disposed) return;
        record.disposed = true;
        try {
          handle.dispose();
        } catch {
          // A failed rollback must not hide the entry error.
        }
        forgetRegistrationRoutes(plugin.id, record);
        const index = current.registrations.indexOf(record);
        if (index >= 0) current.registrations.splice(index, 1);
      };
      current.registrations.push(record);
      noteRegistrationRoutes(plugin.id, record);
      return { dispose: () => record.dispose() };
    },
    () => getEntry(plugin.id, runtimeToken)?.declaration,
  );
  let blobUrl: string | undefined;
  activateImport(plugin.id, runtimeToken);
  try {
    const createdUrl = URL.createObjectURL(
      new Blob([wrappedSource], {
        type: "application/javascript",
      }),
    );
    blobUrl = ensureScopedEntryUrl(createdUrl);
    registerPluginEntryScope(blobUrl, scopedScope);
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
      // This import lost its load generation; undo only what this execution
      // added, then let the existing ownership rules decide whether its own
      // runtime slot still needs a full teardown.
      disposeRegistrations();
      removeEntryOwner(plugin.id, runtimeToken);
      const latest = latestRecords.get(plugin.id);
      // `confirmedUnavailable` is the authoritative signal that the teardown
      // was real. `latestRecords` may still hold the old, runnable record
      // while the catalog refresh is in flight; an import that finishes in
      // that window must not use that stale record to decide it is safe to
      // leave its routes registered.
      const activeGeneration = activeGenerations.get(plugin.id);
      const newerRuntimeIsActive =
        activeGeneration !== undefined &&
        activeGeneration !== options.generation;
      // Another attempt already owns the runtime slot. This superseded entry
      // must not clean that instance's routes or theme, even when the list
      // temporarily omitted the plugin.
      const otherRuntimeOwner = hasOtherRuntimeOwner(plugin.id, runtimeToken);
      if (
        !newerRuntimeIsActive &&
        !otherRuntimeOwner &&
        (ownsRuntime() ||
          confirmedUnavailable.has(plugin.id) ||
          !latest ||
          !canExecute(latest))
      ) {
        dropRuntime(plugin.id, {
          runtimeOwner: runtimeToken,
          preserveForeignDeclaration: true,
        });
      } else if (!candidateOnHealthyRuntime && stillOurs()) {
        restoreDeclaration();
      }
      return false;
    }
    // Run the caller's postcondition before committing: a PawApp request for
    // a missing entry page is a failed transaction, not a reason to withdraw
    // the healthy instance whose homepage is already live.
    options.validate?.();
    entry.committed = true;
    if (candidateOnHealthyRuntime) {
      // The candidate is now a live instance too. Its declaration becomes the
      // plugin-wide answer for new callers, while the older committed entry
      // keeps its own declaration snapshot for its still-mounted callbacks.
      if (written) {
        setPluginSdkDeclaration(plugin.id, written);
      } else {
        clearPluginSdkDeclaration(plugin.id);
      }
      declarationOwners.set(plugin.id, declarationToken);
      runtimeDeclarationTokens.set(plugin.id, {
        runtimeOwner: runtimeToken,
        declarationToken,
      });
    } else {
      activeGenerations.set(
        plugin.id,
        options.generation ?? loadGenerations.get(plugin.id) ?? 0,
      );
      executedPluginIds.add(plugin.id);
      runtimeOwners.set(plugin.id, runtimeToken);
      options.onRuntimeOwned?.(runtimeToken);
    }
  } catch (error) {
    disposeRegistrations();
    removeEntryOwner(plugin.id, runtimeToken);
    if (runtimeDropped) {
      // The old runtime is gone and the new script may have registered part of
      // itself before throwing. Both that half-built state and its declaration
      // belong to a build that never finished, so neither may survive — but
      // only while this attempt still owns the runtime and declaration. A
      // superseded request that already failed before taking over does not
      // change that ownership; a newer instance that has taken over does.
      if (stillOurs() && ownsRuntime()) {
        clearPluginSdkDeclaration(plugin.id);
        dropRuntime(plugin.id, {
          runtimeOwner: runtimeToken,
          preserveForeignDeclaration: true,
        });
      }
    } else if (!candidateOnHealthyRuntime && stillOurs()) {
      // Nothing was torn down, so the running build keeps the declaration it
      // had — value and owner alike. A candidate beside a healthy instance
      // never touched the plugin-wide declaration, so it has nothing to undo.
      restoreDeclaration();
    }
    throw error;
  } finally {
    // Two imports of the same id can overlap. Removing only this execution's
    // token keeps the other active import protected until its own module ends.
    deactivateImport(plugin.id, runtimeToken);
    if (blobUrl) {
      unregisterPluginEntryScope(blobUrl);
      URL.revokeObjectURL(blobUrl);
    }
  }
  return true;
}

/**
 * Load newly available frontends from one Console startup snapshot.
 *
 * The caller repeats this while the summary reports `pending`, so each pass
 * must be safe to run after an earlier one.
 */
export async function loadAllPlugins(
  signal?: AbortSignal,
): Promise<PluginLoadSummary> {
  watchChanges();
  let catalog: PluginCatalog;
  const epoch = loaderEpoch;
  try {
    catalog = await fetchCatalog(epoch, { startup: true, signal });
  } catch (error) {
    if (signal?.aborted) return { loaded: 0, failed: [], pending: false };
    console.warn("[PluginLoader] failed to fetch plugin list:", error);
    return { loaded: 0, failed: [], pending: true };
  }

  // SDK Harness entries require the authoritative active owner snapshot.
  await refreshHarnessCatalog().catch(() => {});
  if (signal?.aborted) return { loaded: 0, failed: [], pending: false };
  // Skip the ids that already ran and keep loading the rest. An earlier
  // startup pass may have installed them, and running one again would add its
  // controls twice. A hot reload may also have installed them from a newer
  // list; re-running those would hand `executePluginScript` an older SDK
  // declaration and overwrite the one the reload just registered.
  const loadable = catalog.plugins.filter(
    (plugin) => canExecute(plugin) && !executedPluginIds.has(plugin.id),
  );
  const results = await Promise.allSettled(
    loadable.map(async (plugin) => {
      // The generation this startup load is working from. A forced reload that
      // starts while this entry is in flight bumps it, and this attempt must
      // then step aside instead of importing the old build.
      const generation = loadGenerations.get(plugin.id) ?? 0;
      // This accepted startup snapshot may own the prefill declaration even
      // when the task ends up joining another request's promise.
      const catalogSeedOwner = seededDeclarationOwners.get(plugin);
      let runtimeOwner: symbol | undefined;
      try {
        // A reload of this id may still be running. Its record is newer than
        // the one here, and its id is not in `executedPluginIds` until it
        // finishes, so the filter above cannot see it. Join that reload
        // instead of running the plugin a second time from this older record.
        const inFlight = loadingPlugins.get(plugin.id);
        if (inFlight) {
          await inFlight.promise;
          if (
            executedPluginIds.has(plugin.id) ||
            (loadGenerations.get(plugin.id) ?? 0) !== generation
          ) {
            return;
          }
        }
        // Startup must register its load in the shared table before the first
        // await, exactly like the ordinary path. Otherwise an enabled notice
        // arriving while the entry is in flight sees no pending task and
        // starts a second evaluation of the same entry.
        const entry: PendingPluginLoad = {
          generation,
          promise: Promise.resolve(),
        };
        entry.promise = (async () => {
          if (
            await executePluginScript(plugin, {
              generation,
              onRuntimeOwned: (owner) => {
                runtimeOwner = owner;
              },
            })
          ) {
            return;
          }
          // The record went stale while its script was in flight, so that
          // script was not evaluated. Install the newest one instead: a reload
          // that has already finished is visible in `executedPluginIds`, one
          // that is still running is joined by `ensureFrontendPlugin`. When
          // the generation moved instead, a newer load already owns this
          // plugin; starting one here would race it and could run the entry
          // twice.
          if (
            !executedPluginIds.has(plugin.id) &&
            (loadGenerations.get(plugin.id) ?? 0) === generation
          ) {
            if (loadingPlugins.get(plugin.id) === entry) {
              loadingPlugins.delete(plugin.id);
            }
            await ensureFrontendPlugin(plugin.id);
          }
        })();
        const task = entry.promise;
        loadingPlugins.set(plugin.id, entry);
        try {
          await task;
        } finally {
          if (loadingPlugins.get(plugin.id) === entry) {
            loadingPlugins.delete(plugin.id);
          }
        }
      } catch (error) {
        // Startup failures use the same owner-based rollback as ordinary
        // loads. It also withdraws the declaration seeded by this startup
        // snapshot when a joined request failed and left that prefill behind.
        rollbackFailedLoad(
          plugin.id,
          runtimeOwner,
          catalogSeedOwner ? [catalogSeedOwner] : [],
        );
        throw error;
      }
    }),
  );
  const failed = results.flatMap((result, index) =>
    result.status === "rejected"
      ? [`${loadable[index].id}: ${result.reason}`]
      : [],
  );
  return {
    loaded: loadable.length - failed.length,
    failed,
    pending: catalog.pending,
  };
}

interface LoadPluginOptions {
  force?: boolean;
  expectedType?: "app";
  entryPage?: string;
  catalogRecord?: FrontendPluginInfo;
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
  const currentGeneration = loadGenerations.get(pluginId) ?? 0;
  const pending = loadingPlugins.get(pluginId);
  const registered = () => hasPawAppRoute(pluginId, options.entryPage);
  // A non-forced load reuses a pending task only when it belongs to the current
  // generation. After enable -> disable -> re-enable, the old promise is still
  // waiting on its entry request but can never import anything; returning it as
  // the re-enable task would leave the plugin permanently absent.
  //
  // A forced reload never waits for the superseded task: that task can be
  // paused at a top-level await, and waiting for it would keep the replacement
  // from ever starting. It is invalidated by the generation bump, its late
  // registrations are rejected by the scope guard, and its cleanup checks the
  // entry identity before touching the table.
  if (!options.force && pending && pending.generation === currentGeneration) {
    if (
      options.expectedType !== "app" ||
      (pending.expectedType === "app" &&
        pending.entryPage === options.entryPage)
    ) {
      return pending.promise;
    }
    // A startup load may have been started as a plain frontend plugin. Joining
    // that promise must still enforce the PawApp caller's route expectation;
    // returning the pending promise unchanged reported success without /apps.
    return pending.promise.then(() => {
      if (!registered()) {
        throw new Error(`PawApp ${pluginId} did not register its app route`);
      }
    });
  }

  if (
    !options.force &&
    options.expectedType === "app" &&
    executedPluginIds.has(pluginId) &&
    hasCommittedPawAppRoute(pluginId, options.entryPage)
  ) {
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
  const validate =
    options.expectedType === "app"
      ? () => {
          if (!registered()) {
            throw new Error(
              `PawApp ${pluginId} did not register its app route`,
            );
          }
        }
      : undefined;
  const promise = (async () => {
    let plugin: FrontendPluginInfo | undefined;
    // Whether the record in hand comes from a snapshot that became the
    // reference. Only such a record may decide that a plugin is gone.
    let snapshotAccepted = true;
    let catalogRequestId: number;
    if (options.catalogRecord) {
      // An install or enable notice already accepted this exact catalog
      // record. Reuse it instead of issuing a second list request that can
      // fail after the notice was valid; the freshness checks below still
      // verify it against the current snapshot before anything runs.
      plugin = options.catalogRecord;
      catalogRequestId = acceptedCatalogRequestId;
    } else {
      const catalog = await fetchCatalog(epoch, {
        pawAppId: options.expectedType === "app" ? pluginId : undefined,
      });
      catalogRequestId = catalog.requestId;
      // Wait for whichever request superseded this one and read its records
      // instead of issuing another list request: a new request here would
      // supersede whatever some other reload is waiting on, which is exactly
      // how concurrent reloads kept cancelling each other.
      plugin = catalog.plugins.find((item) => item.id === pluginId);
      snapshotAccepted = !catalog.stale;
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
        catalogRequestId = acceptedCatalogRequestId;
      }
    }
    // Check runtime ownership after the first directory resolution, before
    // any early missing/unavailable branch can call dropRuntime. A superseded
    // request whose catalog response arrives late must not uninstall the
    // newer instance that took over while that request was waiting.
    if (hasProtectedRuntimeOwner(pluginId, undefined, generation)) {
      throw new PluginLoadSuperseded(
        `Plugin load was superseded by another runtime: ${pluginId}`,
      );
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
    // Which accepted snapshot seeded this record's declaration, if any. Only
    // that prefill may be withdrawn when this attempt fails before it installs
    // its own declaration.
    let catalogSeedOwner = seededDeclarationOwners.get(plugin);
    let runtimeOwner: symbol | undefined;
    const onRuntimeOwned = (owner: symbol) => {
      runtimeOwner = owner;
    };
    try {
      if (options.expectedType === "app")
        requirePawAppFrontend(pluginId, plugin);
      if (!plugin?.frontend_entry) {
        dropRuntime(pluginId);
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
        onRuntimeOwned,
        validate,
      });
      if (!executed) {
        // A stale-generation attempt has no authority over another owner's
        // committed or still-installing runtime. Exit before any settled
        // retry or missing-record cleanup can touch that instance.
        if (hasProtectedRuntimeOwner(pluginId, runtimeOwner, generation)) {
          throw new PluginLoadSuperseded(
            `Plugin load was superseded by another runtime: ${pluginId}`,
          );
        }
        // A newer load generation already owns a runnable plugin. Retrying
        // this stale record would fetch another entry that can never import,
        // and it could consume the request the new load is about to serve.
        const newest = latestRecords.get(pluginId);
        if (
          !isLoadGenerationCurrent(pluginId, generation) &&
          newest &&
          isRunnableRecord(newest)
        ) {
          throw new PluginLoadSuperseded(
            `Plugin load was superseded before its script ran: ${pluginId}`,
          );
        }
        // The record in hand is no longer this plugin's newest definition, so
        // the script was refused before it ran. Another list moved this plugin
        // while the entry was being fetched, so run what that list says rather
        // than leave the older build live. If the newer list never landed, the
        // record in hand is the newest one that arrived, and running it
        // again would only be refused again.
        if (!(await whenCatalogSettled(catalogRequestId))) {
          throw new PluginLoadSuperseded(
            `Plugin load was superseded before its script ran: ${pluginId}`,
          );
        }
        if (hasProtectedRuntimeOwner(pluginId, runtimeOwner, generation)) {
          throw new PluginLoadSuperseded(
            `Plugin load was superseded by another runtime: ${pluginId}`,
          );
        }
        const settled = latestRecords.get(pluginId);
        if (!settled) {
          if (hasProtectedRuntimeOwner(pluginId, runtimeOwner, generation)) {
            if (!isLoadGenerationCurrent(pluginId, generation)) {
              throw new PluginLoadSuperseded(
                `Plugin load was superseded by another runtime: ${pluginId}`,
              );
            }
            return;
          }
          dropRuntime(pluginId);
          if (options.expectedType === "app")
            throw new Error(`PawApp frontend plugin not found: ${pluginId}`);
          return;
        }
        catalogSeedOwner = seededDeclarationOwners.get(settled);
        // The retry gets the same usability check the first attempt got: the
        // newest record can have dropped its `frontend_entry` while this load
        // was in flight, and handing that to `executePluginScript` requested
        // `/files/null` against a plugin that was no longer installable.
        if (!canExecute(settled)) {
          if (hasProtectedRuntimeOwner(pluginId, runtimeOwner, generation)) {
            if (!isLoadGenerationCurrent(pluginId, generation)) {
              throw new PluginLoadSuperseded(
                `Plugin load was superseded by another runtime: ${pluginId}`,
              );
            }
            return;
          }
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
          onRuntimeOwned,
          validate,
        });
        if (!executed) {
          throw new PluginLoadSuperseded(
            `Plugin load was superseded before its script ran: ${pluginId}`,
          );
        }
      }
    } catch (error) {
      // Ownership, not the request generation, decides the rollback: only the
      // attempt that still holds the runtime owner may remove its registrations.
      // A failure before claiming ownership leaves a live build untouched; a
      // newer owner that already took over must survive this late failure.
      rollbackFailedLoad(
        pluginId,
        runtimeOwner,
        catalogSeedOwner ? [catalogSeedOwner] : [],
      );
      throw error;
    }
  })();

  const entry: PendingPluginLoad = {
    generation,
    promise,
    expectedType: options.expectedType,
    entryPage: options.entryPage,
  };
  loadingPlugins.set(pluginId, entry);
  const cleanup = () => {
    if (loadingPlugins.get(pluginId) === entry) {
      loadingPlugins.delete(pluginId);
    }
  };
  void promise.then(cleanup, cleanup);
  return promise;
}

/** Load one newly installed PawApp without reloading the page. */
export function loadPawApp(
  appId: string,
  entryPage?: string,
  options: { force?: boolean } = {},
): Promise<void> {
  if (options.force) return reloadPawApp(appId, entryPage);
  return loadFrontendPlugin(appId, {
    expectedType: "app",
    entryPage,
    force: false,
  });
}

/** Force reload an installed PawApp after an update. */
export function reloadPawApp(appId: string, entryPage?: string): Promise<void> {
  // A forced load bumps the generation synchronously before it replaces the
  // table entry; waiting for a pending load could hang on its top-level await.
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

/**
 * Ensure an enabled plugin is live without re-running an already-live build.
 *
 * Both the settings page and the change notice react to the same enable
 * operation. They share this entry so one starts the load and the other joins
 * or sees the runtime that already exists; `ensureFrontendPlugin` keeps its
 * existing re-run semantics for callers that deliberately probe an import.
 */
export function ensureEnabledPlugin(
  pluginId: string,
  options: {
    expectedType?: "app";
    entryPage?: string;
    catalogRecord?: FrontendPluginInfo;
  } = {},
): Promise<void> {
  if (executedPluginIds.has(pluginId)) return Promise.resolve();
  return loadFrontendPlugin(pluginId, options);
}

/** Reload a frontend plugin after installation or update. */
export function reloadFrontendPlugin(
  pluginId: string,
  options: { catalogRecord?: FrontendPluginInfo } = {},
): Promise<boolean> {
  // A reinstall can keep both the manifest version and the entry path, so the
  // catalog cannot tell the builds apart. Bumping the generation is what makes
  // an in-flight load of the previous build step aside; the replacement starts
  // immediately instead of waiting for that load to finish its top-level await.
  return loadFrontendPlugin(pluginId, {
    force: true,
    catalogRecord: options.catalogRecord,
  }).then(() => true);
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
    const pending: Promise<unknown>[] = [...loadingPlugins.values()].map(
      (entry) => entry.promise,
    );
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
  activeImports.clear();
  loadGenerations.clear();
  activeGenerations.clear();
  runtimeOwners.clear();
  runtimeDeclarationTokens.clear();
  entriesByPlugin.clear();
  routeEntryOwners.clear();
  routeRegistrationOwners.clear();
  confirmedUnavailable.clear();
  confirmedStateSequences.clear();
  unloadedAppRouteIds.clear();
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
