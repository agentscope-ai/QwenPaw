import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useBackendCapabilities } from "../../../utils/agentBackend";
import { useAppMessage } from "../../../hooks/useAppMessage";
import api from "../../../api";
import { request } from "../../../api/request";
import type {
  MCPAccessPolicy,
  MCPClientInfo,
  MCPClientUpdateRequest,
} from "../../../api/types";
import { useTranslation } from "react-i18next";
import { useAgentStore } from "../../../stores/agentStore";
import {
  harnessApi,
  type HarnessDiscoveredMCPServer,
} from "../../../api/modules/harness";

import {
  enabledEdit,
  rejectedFields,
  observeEnabled,
  pendingMetadata,
  type Metadata,
  type EnabledDraft,
  type SettleEdit,
  type queuedChanges,
} from "./components/connectionValue";

const RECOVERY_CHECKS = 4;

export type MCPDraftUpdate = Omit<MCPClientUpdateRequest, "enabled"> & {
  enabled?: unknown;
};

export type PendingEditor = {
  key: string;
  editor: EnabledDraft;
  changes: () => ReturnType<typeof queuedChanges>;
  flush: () => Promise<boolean>;
};

type MutationOwner = {
  agentId: string;
  generation: number;
  view: object;
  editor?: EnabledDraft;
  removed?: boolean;
  client?: {
    key: string;
    identity: object | undefined;
    clearPending: () => boolean;
  };
  cancelDeparture?: () => void;
  recovery?: Recovery;
};

// A later receipt cannot prove an interrupted request stopped. Keep the
// client in absolute-write mode for this window, even after reconciliation.
// Only an outstanding intent has a target. Never retain the editor payload.
type SwitchGuard = { target?: boolean; repairName?: boolean };
const switchGuards = new Map<string, Map<string, SwitchGuard>>();

function markInterrupted(agent: string, key: string, target: boolean) {
  const guards = switchGuards.get(agent) ?? new Map<string, SwitchGuard>();
  guards.set(key, { ...guards.get(key), target });
  switchGuards.set(agent, guards);
}

function confirmState(agent: string, key: string) {
  const guards = switchGuards.get(agent);
  if (guards?.has(key)) guards.set(key, {});
}

function watchGrant(agent: string, onRevoke?: () => void) {
  const controller = new AbortController();
  const cancel = () => {
    if (controller.signal.aborted) return;
    controller.abort();
    unsubscribe();
    onRevoke?.();
  };
  const unsubscribe = useAgentStore.subscribe((next) => {
    if ((next.selectedAgent || "default") !== agent) cancel();
  });
  for (const event of ["qwenpaw:auth-changed", "qwenpaw:mcp-plugin-changed"])
    window.addEventListener(event, cancel, { signal: controller.signal });
  const { signal } = controller;
  window.addEventListener(
    "qwenpaw:plugins-changed",
    (event) => {
      const id = (event as CustomEvent<{ pluginId?: string }>).detail?.pluginId;
      if (!id || id === "qwenpaw-mcp") cancel();
    },
    { signal },
  );
  return { signal, cancel };
}

// A refused change is safe to abandon. A missing receipt still goes
// through the separate interrupted-write guard even after dismissal.
type Decision = {
  agent: string;
  key: string;
  target: boolean;
  clear: () => void;
};
const decisions = new Map<string, Decision>();
type Recovery = {
  agent: string;
  key: string;
  values: Metadata;
  clear: () => void;
};
const unfinished = new Map<string, Recovery>();

// A response belongs to the departing editor, not whatever happens
// to have the same key when it arrives.
function reconcileRecovery(draft: Recovery, client: MCPClientInfo) {
  if (client.key !== draft.key) return;
  draft.values = pendingMetadata(draft.values, client);
  if (!Object.keys(draft.values).length) draft.clear();
}

function invalidateEditor(owner: MutationOwner) {
  owner.client?.clearPending();
  owner.cancelDeparture?.();
  owner.recovery?.clear();
  if (owner.editor) {
    owner.editor.invalidated = true;
    owner.editor.rejected?.withdraw?.();
  }
}

const decisionKey = (agent: string, key: string) =>
  JSON.stringify([agent, key]);

// Record the withheld action before sending the other fields. That PUT
// may finish after this page is gone. A new view shows the decision only
// against a loaded row and verifies the target again before applying it.
function publishDecision(owner: MutationOwner, key: string) {
  const rejected = owner.editor?.rejected;
  if (!rejected) return;
  const agent = owner.agentId;
  const id = decisionKey(agent, key);
  decisions.get(id)?.clear();
  const { cancel } = watchGrant(agent, () => decisions.delete(id));
  rejected.withdraw = cancel;
  decisions.set(id, { agent, key, target: rejected.target, clear: cancel });
}

function httpStatus(error: unknown) {
  if (
    error !== null &&
    typeof error === "object" &&
    "status" in error &&
    typeof error.status === "number"
  )
    return error.status;
  if (error instanceof Error && error.message === "Not authenticated")
    return 401;
}

function invalidatesEdit(error: unknown) {
  return [401, 403, 404].includes(httpStatus(error) ?? 0);
}

function rejectedWrite(error: unknown) {
  return [400, 401, 403, 404, 405, 409, 422, 429].includes(
    httpStatus(error) ?? 0,
  );
}

// Record the outcome even when the originating view is already gone.
async function putClient(
  owner: MutationOwner,
  key: string,
  payload: MCPClientUpdateRequest,
) {
  const { agentId: agent } = owner;
  const target = payload.enabled;
  if (target === undefined) return api.updateMCPClient(key, payload);
  try {
    const updated = await api.updateMCPClient(key, payload);
    if (owner.removed) return updated;
    const confirmed = updated?.key === key && updated.enabled === target;
    if (confirmed) confirmState(agent, key);
    else markInterrupted(agent, key, target);
    return updated;
  } catch (error) {
    if (!owner.removed && !rejectedWrite(error))
      markInterrupted(agent, key, target);
    throw error;
  }
}

async function saveEdit(
  owner: MutationOwner,
  key: string,
  changes: MCPClientUpdateRequest,
) {
  const saved = await putClient(owner, key, changes);
  if (owner.recovery && saved) reconcileRecovery(owner.recovery, saved);
  return saved;
}

type SwitchWrite = { owner: MutationOwner; source: "editor" | "toggle" };
const switchWrites = new Map<string, Map<string, SwitchWrite>>();
const switchReaders = new Set<
  (agent: string, key: string, owner: MutationOwner | null) => void
>();

// Only an authoritative removal invalidates all editors. Late observations
// may retire the captured action but must not invalidate a new grant.
const removalReaders = new Set<
  (agent: string, key: string, late?: "missing" | "denied") => void
>();

function clearDepartedAction(
  owner: MutationOwner,
  reason: "missing" | "denied",
) {
  if (!owner.client?.clearPending()) return;
  for (const remove of removalReaders)
    remove(owner.agentId, owner.client.key, reason);
}

// A denial may arrive after navigation. Retire only actions that belonged
// to this request. Never look up a replacement's actions on a late failure.
function capturePending(agent: string, key: string) {
  const id = decisionKey(agent, key);
  const decision = decisions.get(id);
  const draft = unfinished.get(id);
  const guard = switchGuards.get(agent)?.get(key);
  return () => {
    const sameDecision = decision && decisions.get(id) === decision;
    const sameDraft = draft && unfinished.get(id) === draft;
    const sameTarget =
      guard?.target !== undefined &&
      switchGuards.get(agent)?.get(key) === guard;
    if (sameDecision) decision.clear();
    if (sameDraft) draft.clear();
    if (sameTarget) confirmState(agent, key);
    return Boolean(sameDecision || sameDraft || sameTarget);
  };
}

function retireClient(agent: string, key: string) {
  const write = switchWrites.get(agent)?.get(key);
  if (write) {
    write.owner.removed = true;
    invalidateEditor(write.owner);
  }
  confirmState(agent, key);
  const id = decisionKey(agent, key);
  decisions.get(id)?.clear();
  unfinished.get(id)?.clear();
  for (const remove of removalReaders) remove(agent, key);
}

// Snapshot identities before a full list read. Later work may belong to a
// replacement with the same key. A queued write need not have a draft.
function observeClients(agent: string) {
  const writes = new Map(switchWrites.get(agent));
  const guards = new Map(switchGuards.get(agent));
  const drafts = [...unfinished.values()].filter(
    (item) => item.agent === agent,
  );
  const choices = [...decisions.values()].filter(
    (item) => item.agent === agent,
  );

  return (clients: MCPClientInfo[], changed: Set<string>) => {
    const rows = new Map(clients.map((client) => [client.key, client]));
    const active = switchWrites.get(agent);
    // An older list must not unmount a newer editor or clear its retry.
    active?.forEach((write, key) => {
      if (writes.get(key) !== write) changed.add(key);
    });
    const missing = (key: string) => !changed.has(key) && !rows.has(key);
    for (const [key, write] of writes) {
      if (missing(key) && active?.get(key) === write && !write.owner.removed)
        retireClient(agent, key);
    }
    for (const [key, guard] of guards) {
      if (
        guard.target !== undefined &&
        missing(key) &&
        switchGuards.get(agent)?.get(key) === guard
      )
        confirmState(agent, key);
    }
    for (const draft of drafts) {
      const { key } = draft;
      if (changed.has(key) || unfinished.get(decisionKey(agent, key)) !== draft)
        continue;
      const current = rows.get(key);
      if (!current) draft.clear();
      else if (!active?.has(key)) reconcileRecovery(draft, current);
    }
    for (const decision of choices) {
      const { key } = decision;
      if (
        changed.has(key) ||
        decisions.get(decisionKey(agent, key)) !== decision
      )
        continue;
      if (
        missing(key) ||
        (!active?.has(key) && rows.get(key)?.enabled === decision.target)
      )
        decision.clear();
    }
    return rows;
  };
}

function startSwitchWrite(
  owner: MutationOwner,
  key: string,
  source: SwitchWrite["source"],
) {
  const { agentId } = owner;
  const pending = switchWrites.get(agentId) ?? new Map<string, SwitchWrite>();
  pending.set(key, { owner, source });
  switchWrites.set(agentId, pending);
  for (const notify of switchReaders) notify(agentId, key, null);
  return () => {
    pending.delete(key);
    if (!pending.size) switchWrites.delete(agentId);
    for (const notify of switchReaders) notify(agentId, key, owner);
  };
}

// Only keep the extra revision in the departing hook. The shared write
// registry holds the lock and a cancellation handle, never client JSON.
function watchDeparture(
  owner: MutationOwner,
  getChanges: PendingEditor["changes"],
) {
  const { signal, cancel } = watchGrant(owner.agentId);
  owner.cancelDeparture = cancel;
  const current = () =>
    !owner.removed &&
    !signal.aborted &&
    (useAgentStore.getState().selectedAgent || "default") === owner.agentId;
  return {
    owner,
    async save(key: string) {
      let admitted = false;
      try {
        if (!current()) return;
        // A preceding PUT may have been rejected after the user left.
        const plan = getChanges();
        if (!plan) return "mcp.updateError";
        let changes: MCPClientUpdateRequest = plan.fields;
        if (changes.enabled === undefined) publishDecision(owner, key);
        else decisions.get(decisionKey(owner.agentId, key))?.clear();
        if (!Object.keys(changes).length) return;
        // Verify the original workspace and admission again after navigation.
        const grant = await request<{
          workspace_id: string;
          plugin_id: string;
        }>(
          "/qwenpaw-mcp/management?agent_id=" +
            encodeURIComponent(owner.agentId),
          { signal },
        );
        if (!current()) return;
        if (
          grant?.workspace_id !== owner.agentId ||
          grant.plugin_id !== "qwenpaw-mcp"
        ) {
          invalidateEditor(owner);
          return "mcp.accessDenied";
        }
        admitted = true;
        if (plan.reconcile) {
          const currentClient = await api.getMCPClient(key);
          if (!current()) return;
          if (currentClient?.key !== key) {
            invalidateEditor(owner);
            return "mcp.loadError";
          }
          const rebased = plan.reconcile(currentClient);
          if (!rebased) return "mcp.loadError";
          changes = rebased;
          if (!Object.keys(changes).length) return;
        }
        const saved = await saveEdit(owner, key, changes);
        if (
          current() &&
          (saved?.key !== key ||
            (changes.enabled !== undefined &&
              changes.enabled !== saved.enabled))
        )
          return "mcp.updateError";
      } catch (error) {
        if (!current()) return;
        if (admitted && httpStatus(error) === 404)
          retireClient(owner.agentId, key);
        else if (invalidatesEdit(error)) invalidateEditor(owner);
        return [401, 403].includes(httpStatus(error) ?? 0)
          ? "mcp.accessDenied"
          : "mcp.updateError";
      } finally {
        cancel();
      }
    },
  };
}

function useProviderMCP(agentId: string, backend: string | null) {
  const { t } = useTranslation();
  // A renewed grant must never reuse the previous grant's snapshot.
  const scope = useMemo(() => ({ agentId, backend }), [agentId, backend]);
  const active = useRef<typeof scope | null>(null);
  const request = useRef(0);
  const [snapshot, setSnapshot] = useState<{
    scope: typeof scope;
    servers: HarnessDiscoveredMCPServer[];
    warning: string | null;
    failed: boolean;
  } | null>(null);

  useLayoutEffect(() => {
    active.current = scope;
    return () => {
      active.current = null;
      request.current += 1;
    };
  }, [scope]);

  const refreshProvider = useCallback(async () => {
    const isActive = () =>
      active.current === scope &&
      (useAgentStore.getState().selectedAgent || "default") === scope.agentId;
    if (!scope.backend || !isActive()) return;
    const id = ++request.current;
    const current = () => id === request.current && isActive();
    setSnapshot(null);
    try {
      const discovery = await harnessApi.listMCP(scope.backend);
      if (!current()) return;
      setSnapshot({
        scope,
        servers: discovery.servers,
        warning: discovery.message ?? null,
        failed: false,
      });
    } catch {
      if (!current()) return;
      setSnapshot({ scope, servers: [], warning: null, failed: true });
    }
  }, [scope]);

  useEffect(() => {
    if (scope.backend) void refreshProvider();
    else setSnapshot(null);
  }, [scope, refreshProvider]);

  const visible = scope.backend && snapshot?.scope === scope ? snapshot : null;
  return {
    providerServers: visible?.servers ?? [],
    providerLoading: Boolean(scope.backend && !visible),
    providerError: visible?.failed ? t("mcp.providerLoadError") : null,
    providerWarning: visible?.warning ?? null,
    refreshProvider,
  };
}

export function useMCP(pendingCheck?: () => Promise<boolean> | undefined) {
  const { t } = useTranslation();
  const { selectedAgent, agents, refreshAgents } = useAgentStore();
  // Mobile direct navigation can mount without the sidebar agent picker.
  const [agentLookupFailed, setAgentLookupFailed] = useState(false);
  const [lookupRevision, setLookupRevision] = useState(0);
  useEffect(() => {
    if (agents.length) return;
    let active = true;
    setAgentLookupFailed(false);
    void refreshAgents().catch(() => {
      if (active) setAgentLookupFailed(true);
    });
    return () => {
      active = false;
    };
  }, [agents.length, refreshAgents, lookupRevision]);
  const identity = useMemo(
    () => ({ active: true, agentId: selectedAgent }),
    [selectedAgent],
  );
  const currentIdentity = useRef(identity);
  currentIdentity.current = identity;
  const isCurrent = useCallback(
    () => identity.active && currentIdentity.current === identity,
    [identity],
  );
  const editorFlush = useRef<PendingEditor | null>(null);
  const departure = useRef<ReturnType<typeof watchDeparture>>();
  const recoveryChecks = useRef(new Map<string, number>());
  const pendingReconnects = useRef(new Map<string, MutationOwner>());
  const revoked = useRef(false);
  const mutationGeneration = useRef(0);
  // PATCH reverses the server value. Never repeat a lost acknowledgement
  // until a read started after that loss confirms the current state.
  const [pendingKeys, setPendingKeys] = useState<ReadonlySet<string>>(
    new Set(),
  );
  const uncertain = useRef(new Set<string>());
  // A recovery rename must not filter out the card owning a queued edit.
  const deferredRows = useRef(new Set<string>());
  const [unconfirmed, setUnconfirmed] = useState<ReadonlySet<string>>(
    new Set(),
  );
  useLayoutEffect(() => {
    const checks = recoveryChecks.current;
    const reconnects = pendingReconnects.current;
    const unknown = uncertain.current;
    const deferred = deferredRows.current;
    identity.active = true;
    revoked.current = false;
    return () => {
      // The editor's passive autosave runs after this grant has expired.
      // Start only the unsent edit while its original owner can still verify it.
      const pending = editorFlush.current;
      if (pending && isCurrent() && !revoked.current) {
        // Only dispatch or a verified no-op consumes a revision. While
        // verifying or saving, keep the latest unsent fields with its owner.
        void pending.flush();
        const agent = identity.agentId || "default";
        const owner = switchWrites.get(agent)?.get(pending.key)?.owner;
        if (
          editorFlush.current === pending &&
          owner?.editor === pending.editor &&
          owner.view === identity &&
          owner.generation === mutationGeneration.current &&
          (useAgentStore.getState().selectedAgent || "default") === agent
        )
          departure.current = watchDeparture(owner, pending.changes);
      }
      editorFlush.current = null;
      identity.active = false;
      checks.clear();
      reconnects.clear();
      unknown.clear();
      deferred.clear();
      mutationGeneration.current += 1;
    };
  }, [identity, isCurrent]);
  const [loadedOwner, setLoadedOwner] = useState<{
    identity: typeof identity;
    generation: number;
  } | null>(null);
  const selectedAgentInfo = agents.find((item) => item.id === selectedAgent);
  const selectedBackend = selectedAgentInfo?.backend ?? "qwenpaw";
  const capabilities = useBackendCapabilities(selectedAgentInfo);
  const [clients, setClients] = useState<MCPClientInfo[]>([]);
  // A delayed callback (including a policy autosave) must not acquire a
  // new grant by looking up the same key after removal. Keep identity
  // through ordinary refreshes and filters, but never across an absence.
  const currentMembers = useRef(new Map<string, object>());
  const members = useMemo(
    () =>
      new Map(
        clients.map(
          ({ key }) => [key, currentMembers.current.get(key) ?? {}] as const,
        ),
      ),
    [clients],
  );
  useLayoutEffect(() => {
    currentMembers.current = members;
  }, [members]);
  const [loadingAgent, setLoadingAgent] = useState<string | null>(null);
  const [loadedAgent, setLoadedAgent] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<{
    agentId: string;
    message: string;
  } | null>(null);
  const { message } = useAppMessage();
  // Only the latest list may publish. Keep acknowledgements made after
  // that request started, without discarding unrelated list changes.
  const confirmedDuringRead = useRef(new Set<string>());
  const requestGeneration = useRef(0);
  const loadedAgentRef = useRef<string | null>(null);
  const agentId = selectedAgent || "default";

  const blocked = useCallback(
    (key: string, except?: MutationOwner) => {
      const pending = switchWrites.get(agentId)?.get(key);
      return (
        uncertain.current.has(key) ||
        (pending !== undefined && pending.owner !== except)
      );
    },
    [agentId],
  );

  const provider = useProviderMCP(
    agentId,
    selectedBackend !== "qwenpaw" &&
      capabilities?.provider_mcp_discovery === true
      ? selectedBackend
      : null,
  );

  const invalidateForbidden = useCallback(
    (error: unknown) => {
      // The embedded request adapter emits a plain Error for HTTP 401.
      const status = httpStatus(error);
      if (status !== 401 && status !== 403) return false;
      revoked.current = true;
      for (const draft of unfinished.values())
        if (draft.agent === agentId) draft.clear();
      for (const decision of decisions.values())
        if (decision.agent === agentId) decision.clear();
      switchWrites
        .get(agentId)
        ?.forEach(({ owner }) => owner.cancelDeparture?.());
      // Revoke saved callbacks, pending writes and any older list response.
      mutationGeneration.current += 1;
      requestGeneration.current += 1;
      recoveryChecks.current.clear();
      pendingReconnects.current.clear();
      uncertain.current.clear();
      deferredRows.current.clear();
      setUnconfirmed(new Set());
      loadedAgentRef.current = null;
      setLoadedOwner(null);
      setLoadedAgent(null);
      setLoadingAgent(null);
      setClients([]);
      setLoadError({ agentId, message: t("mcp.accessDenied") });
      return true;
    },
    [agentId, t],
  );

  const ownsMutation = useCallback(
    (owner: MutationOwner) =>
      !owner.removed &&
      (!owner.client ||
        currentMembers.current.get(owner.client.key) ===
          owner.client.identity) &&
      mutationGeneration.current === owner.generation &&
      loadedAgentRef.current === owner.agentId &&
      (useAgentStore.getState().selectedAgent || "default") === owner.agentId,
    [],
  );

  const captureMutationOwner = useCallback((): MutationOwner | null => {
    if (!isCurrent() || loadedOwner?.identity !== identity) return null;
    const owner = {
      agentId,
      generation: loadedOwner.generation,
      view: identity,
    };
    return ownsMutation(owner) ? owner : null;
  }, [agentId, identity, isCurrent, loadedOwner, ownsMutation]);

  const captureClient = useCallback(
    (key: string) => {
      const owner = captureMutationOwner();
      if (!owner) return null;
      owner.client = {
        key,
        identity: members.get(key),
        clearPending: capturePending(owner.agentId, key),
      };
      return ownsMutation(owner) ? owner : null;
    },
    [captureMutationOwner, members, ownsMutation],
  );

  useLayoutEffect(() => {
    const remove = (
      agent: string,
      key: string,
      late?: "missing" | "denied",
    ) => {
      if (agent !== agentId || !isCurrent()) return;
      // Another view lost a specific pending action. Refresh the controls,
      // but never unmount a newer edit or revoke this view's grant.
      if (late) {
        const id = decisionKey(agent, key);
        setUnconfirmed(new Set(uncertain.current));
        if (
          late !== "missing" ||
          editorFlush.current?.key === key ||
          switchWrites.get(agent)?.has(key) ||
          decisions.has(id) ||
          unfinished.has(id) ||
          switchGuards.get(agent)?.get(key)?.target !== undefined
        )
          return;
      }
      // Fence callbacks immediately, without mutating their captured map.
      const next = new Map(currentMembers.current);
      next.delete(key);
      currentMembers.current = next;
      const pending = editorFlush.current;
      if (pending?.key === key) pending.editor.invalidated = true;
      confirmedDuringRead.current.add(key);
      pendingReconnects.current.delete(key);
      recoveryChecks.current.delete(key);
      deferredRows.current.delete(key);
      if (uncertain.current.delete(key))
        setUnconfirmed(new Set(uncertain.current));
      setClients((rows) => rows.filter((row) => row.key !== key));
    };
    removalReaders.add(remove);
    return () => {
      removalReaders.delete(remove);
    };
  }, [agentId, isCurrent]);

  // Only calls addressed to the client can signal its disappearance.
  const handleClientError = useCallback(
    (owner: MutationOwner, error: unknown) => {
      const key = owner.client?.key;
      const current = ownsMutation(owner);
      const status = httpStatus(error);
      if (key !== undefined && status === 404 && !owner.removed) {
        const writer = switchWrites.get(owner.agentId)?.get(key)?.owner;
        if (writer === owner || current) {
          if (writer !== owner) {
            owner.client?.clearPending();
            // A newer decision was created after this read started.
            if (decisions.has(decisionKey(owner.agentId, key))) return true;
          }
          retireClient(owner.agentId, key);
          if (current) message.error(t("mcp.loadError"));
          return true;
        }
      }
      if (!current && invalidatesEdit(error))
        clearDepartedAction(owner, status === 404 ? "missing" : "denied");
      return !current || invalidateForbidden(error);
    },
    [invalidateForbidden, ownsMutation, message, t],
  );

  const markUnknown = useCallback((key: string) => {
    uncertain.current.add(key);
    setUnconfirmed(new Set(uncertain.current));
  }, []);

  const loadClients = useCallback(async () => {
    if (!isCurrent()) return;
    const generation = ++requestGeneration.current;
    const requestedAgent = selectedAgent || "default";
    const isCurrentRequest = () =>
      isCurrent() &&
      generation === requestGeneration.current &&
      (useAgentStore.getState().selectedAgent || "default") === requestedAgent;

    if (!isCurrentRequest()) return;
    if (revoked.current) {
      switchGuards.get(requestedAgent)?.forEach((edit, key) => {
        if (edit.target !== undefined) uncertain.current.add(key);
      });
    }
    revoked.current = false;
    const reconcile = observeClients(requestedAgent);
    const verifying = new Set(uncertain.current);
    confirmedDuringRead.current.clear();
    setLoadingAgent(requestedAgent);
    setLoadError(null);
    try {
      const data = await api.listMCPClients(requestedAgent);
      if (!isCurrentRequest()) return;
      const changed = new Set(confirmedDuringRead.current);
      const rows = reconcile(data, changed);
      for (const key of verifying) {
        if (changed.has(key)) continue;
        const item = rows.get(key);
        const edit = switchGuards.get(requestedAgent)?.get(key);
        if (edit?.target !== undefined) {
          if (
            switchWrites.get(requestedAgent)?.has(key) ||
            item?.enabled !== edit.target
          )
            continue;
          confirmState(requestedAgent, key);
        }
        if (!item || typeof item.enabled === "boolean")
          uncertain.current.delete(key);
      }
      setUnconfirmed(new Set(uncertain.current));
      setClients((current) => {
        if (!changed.size) return data;
        const confirmed = current.filter((item) => changed.has(item.key));
        const byKey = new Map(confirmed.map((item) => [item.key, item]));
        return [
          ...data
            .filter((item) => !changed.has(item.key) || byKey.has(item.key))
            .map((item) => byKey.get(item.key) ?? item),
          ...confirmed.filter((item) => !rows.has(item.key)),
        ];
      });
      loadedAgentRef.current = requestedAgent;
      setLoadedAgent(requestedAgent);
      const grant = mutationGeneration.current;
      setLoadedOwner((previous) =>
        previous?.identity === identity && previous.generation === grant
          ? previous
          : { identity, generation: grant },
      );
    } catch (error) {
      if (!isCurrentRequest()) return;
      if (invalidateForbidden(error)) return;
      const errorMessage = t("mcp.loadError");
      setLoadError({ agentId: requestedAgent, message: errorMessage });
    } finally {
      if (isCurrentRequest()) setLoadingAgent(null);
    }
  }, [invalidateForbidden, identity, isCurrent, selectedAgent, t]);

  useEffect(() => {
    void loadClients();
    return () => {
      requestGeneration.current += 1;
    };
  }, [loadClients]);

  useLayoutEffect(() => {
    const sameView = (owner: MutationOwner) =>
      !owner.editor?.detached &&
      owner.view === identity &&
      owner.generation === mutationGeneration.current;
    const syncPending = () => {
      const keys = new Set<string>();
      switchWrites.get(agentId)?.forEach(({ owner, source }, key) => {
        // readOnly unmounts the modal. Keep its own serialized edits alive.
        if (source !== "editor" || !sameView(owner)) keys.add(key);
      });
      setPendingKeys(keys);
    };
    syncPending();
    switchGuards.get(agentId)?.forEach((edit, key) => {
      if (edit.target !== undefined) uncertain.current.add(key);
    });
    setUnconfirmed(new Set(uncertain.current));
    const observe = (
      agent: string,
      key: string,
      owner: MutationOwner | null,
    ) => {
      if (agent !== agentId || !isCurrent()) return;
      const writing = switchWrites.get(agent)?.get(key);
      if (!owner && writing?.source === "editor" && sameView(writing.owner))
        return;
      syncPending();
      if (!owner || sameView(owner) || revoked.current) return;
      // This view may have read the old value before the remote write.
      // A denied grant stays denied until the user explicitly retries.
      if (!owner.removed) markUnknown(key);
      void loadClients();
    };
    switchReaders.add(observe);
    return () => {
      switchReaders.delete(observe);
    };
  }, [agentId, identity, isCurrent, loadClients, markUnknown]);

  // A filter or a close is not a route departure. Only hand off the
  // latest independent fields when this editor leaves with its page.
  const releaseEditor = useCallback(
    (key: string, editor: EnabledDraft, values?: Metadata) => {
      editor.detached = true;
      const pending = switchWrites.get(agentId)?.get(key);
      // A route change can bypass the dialog's discard decision. A new
      // editor must explicitly resume the remaining edits after a fresh read.
      if (
        !identity.active &&
        !editor.invalidated &&
        !revoked.current &&
        currentIdentity.current === identity &&
        (useAgentStore.getState().selectedAgent || "default") === agentId &&
        values &&
        Object.keys(values).length
      ) {
        const id = decisionKey(agentId, key);
        unfinished.get(id)?.clear();
        const { cancel } = watchGrant(agentId, () => unfinished.delete(id));
        const draft = { agent: agentId, key, values, clear: cancel };
        unfinished.set(id, draft);
        if (pending?.owner.editor === editor) pending.owner.recovery = draft;
      }
      if (!captureMutationOwner() || !currentMembers.current.has(key)) return;
      deferredRows.current.delete(key);
      if (pending?.owner.editor === editor) {
        // Lock the replacement card now. Its reader will verify on settlement.
        for (const notify of switchReaders) notify(agentId, key, null);
      } else if (
        editor.current === undefined &&
        !pending &&
        !uncertain.current.has(key)
      ) {
        markUnknown(key);
        void loadClients();
      }
    },
    [agentId, captureMutationOwner, identity, loadClients, markUnknown],
  );

  // Refresh connection state without unmounting an open policy editor.
  useEffect(() => {
    const owner = captureMutationOwner();
    if (!owner) return;
    const checks = recoveryChecks.current;
    const connecting = new Set(
      clients
        .filter((client) => client.connection_status === "connecting")
        .map((client) => client.key),
    );
    const targets = new Set(connecting);
    for (const key of checks.keys()) {
      if (connecting.has(key)) continue;
      const client = clients.find((item) => item.key === key);
      const status = client?.connection_status;
      if (client?.enabled && (status === "failed" || status === "inactive")) {
        targets.add(key);
      } else {
        checks.delete(key);
      }
    }
    if (!targets.size || loadingAgent === agentId) return;
    let cancelled = false;
    let delay = 1000;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const generation = requestGeneration.current;
      const reconcile = observeClients(agentId);
      const latest = await api
        .listMCPClients(agentId)
        .catch((error: unknown) => {
          if (!cancelled && ownsMutation(owner)) invalidateForbidden(error);
          return null;
        });
      if (
        cancelled ||
        generation !== requestGeneration.current ||
        !isCurrent() ||
        !ownsMutation(owner)
      )
        return;
      for (const [key, remaining] of checks) {
        if (connecting.has(key)) continue;
        if (remaining === 1) checks.delete(key);
        else checks.set(key, remaining - 1);
      }
      if (latest === null) {
        if (!connecting.size && !checks.size) return;
        delay = Math.min(delay * 2, 8000);
        timer = setTimeout(poll, delay);
        return;
      }
      const changed = new Set<string>();
      const byKey = reconcile(latest, changed);
      setClients((current) => {
        if (current !== clients) return current;
        return current
          .filter((client) => changed.has(client.key) || byKey.has(client.key))
          .map((client) => {
            const fresh = byKey.get(client.key);
            if (changed.has(client.key) || !targets.has(client.key) || !fresh)
              return client;
            if (!deferredRows.current.has(client.key)) return fresh;
            // Poll status normally without publishing the intermediate rename.
            return {
              ...client,
              connection_status: fresh.connection_status,
              connection_error: fresh.connection_error,
            };
          });
      });
    };
    timer = setTimeout(poll, delay);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [
    agentId,
    clients,
    loadingAgent,
    identity,
    isCurrent,
    captureMutationOwner,
    ownsMutation,
    invalidateForbidden,
  ]);

  const refreshConnection = useCallback(
    async (client: MCPClientInfo) => {
      const owner = captureClient(client.key);
      if (!owner || !client.enabled || blocked(client.key)) return;
      const latest = await api
        .getMCPClient(client.key)
        .catch((error: unknown) => {
          handleClientError(owner, error);
          return null;
        });
      if (!latest || !ownsMutation(owner)) return;
      setClients((current) =>
        current.includes(client)
          ? current.map((item) => (item === client ? latest : item))
          : current,
      );
    },
    [blocked, captureClient, ownsMutation, handleClientError],
  );

  const reconnectClient = useCallback(
    async (key: string) => {
      const owner = captureClient(key);
      if (!owner || blocked(key)) return;
      const reconnects = pendingReconnects.current;
      reconnects.set(key, owner);
      const isLatest = () =>
        reconnects.get(key) === owner && ownsMutation(owner);
      try {
        const updated = await api.reconnectMCPClient(key);
        if (!isLatest()) return;
        confirmedDuringRead.current.add(key);
        setClients((current) =>
          current.map((item) =>
            item.key === key && item.enabled
              ? {
                  ...item,
                  connection_status: updated.connection_status,
                  connection_error: updated.connection_error,
                }
              : item,
          ),
        );
        return updated.connection_status;
      } catch (error) {
        // A superseded reconnect cannot affect a newer row. A departed
        // view can still release its own pending decision.
        if (!isLatest() && ownsMutation(owner)) return;
        if (!handleClientError(owner, error))
          message.error(t("mcp.connection.retryError"));
      } finally {
        if (reconnects.get(key) === owner) reconnects.delete(key);
      }
    },
    [blocked, captureClient, handleClientError, message, ownsMutation, t],
  );

  const createClient = useCallback(
    async (
      key: string,
      clientData: {
        name: string;
        description?: string;
        command: string;
        enabled?: boolean;
        transport?: "stdio" | "streamable_http" | "sse";
        url?: string;
        headers?: Record<string, string>;
        args?: string[];
        env?: Record<string, string>;
        cwd?: string;
        http_timeout?: number;
      },
    ) => {
      const owner = captureMutationOwner();
      if (!owner || blocked(key)) return false;
      pendingReconnects.current.delete(key);
      try {
        await api.createMCPClient({
          client_key: key,
          client: clientData,
        });
        if (!ownsMutation(owner)) return false;
        recoveryChecks.current.set(key, RECOVERY_CHECKS);
        message.success(t("mcp.createSuccess"));
        await loadClients();
        if (!ownsMutation(owner)) return false;
        return true;
      } catch (error) {
        if (!ownsMutation(owner)) return false;
        if (invalidateForbidden(error)) return false;
        const errorMsg =
          error instanceof Error &&
          !("status" in error) &&
          !/[{}]/.test(error.message)
            ? error.message
            : t("mcp.createError");
        message.error(errorMsg);
        return false;
      }
    },
    [
      blocked,
      captureMutationOwner,
      invalidateForbidden,
      loadClients,
      message,
      ownsMutation,
      t,
    ],
  );

  const updateClient = useCallback(
    async (
      key: string,
      updates: MCPDraftUpdate,
      verifyForDraft?: () => boolean,
      savedEnabled?: EnabledDraft,
      write?: {
        retry: boolean;
        reconcile?: (current: MCPClientInfo) => MCPClientUpdateRequest | null;
        consume(sending: boolean): SettleEdit | undefined;
      },
    ) => {
      const owner = captureClient(key);
      if (!owner || blocked(key)) return false;
      const { enabled: raw, ...rest } = updates;
      let enabled = enabledEdit(raw, savedEnabled?.current);
      if (enabled === null) {
        message.error(t("mcp.updateError"));
        return false;
      }
      if (savedEnabled) observeEnabled(savedEnabled, raw);
      const previous = switchGuards.get(owner.agentId)?.get(key);
      let reading = false;
      let settle: SettleEdit | undefined;
      let finish: (() => void) | undefined;
      pendingReconnects.current.delete(key);
      let payload: MCPClientUpdateRequest = rest;
      try {
        if (enabled !== undefined) payload.enabled = enabled;
        // Verification and dispatch have the same owner. A remount must
        // not unlock the client while the original read is still pending.
        if (enabled !== undefined || savedEnabled) {
          owner.editor = savedEnabled;
          finish = startSwitchWrite(owner, key, "editor");
        }
        let verified: MCPClientInfo | undefined;
        if (verifyForDraft) {
          // The last explicit switch edit has no receipt. A rename alone
          // must not replay it, nor may the opening snapshot swallow an undo.
          reading = true;
          const current = await api.getMCPClient(key);
          if (current?.key !== key || typeof current.enabled !== "boolean")
            throw new Error("Invalid MCP client state");
          reading = false;
          if (
            !ownsMutation(owner) ||
            savedEnabled?.detached ||
            blocked(key, owner) ||
            !verifyForDraft()
          )
            return false;
          if (write?.reconcile) {
            const rebased = write.reconcile(current);
            if (!rebased) {
              message.error(t("mcp.loadError"));
              return false;
            }
            payload = { ...rebased };
            if (enabled !== undefined) payload.enabled = enabled;
          }
          verified = current;
          if (previous?.target === current.enabled)
            confirmState(owner.agentId, key);
          // An unrelated edit is not permission to resend the failed switch.
          if (payload.enabled === current.enabled) delete payload.enabled;
          else if (
            enabled === savedEnabled?.lastSent &&
            (enabled === previous?.target || write?.retry === false)
          ) {
            if (enabled !== undefined) publishDecision(owner, key);
            delete payload.enabled;
            enabled = undefined;
          }
        }
        const admission = pendingCheck?.();
        if (admission) {
          const allowed = await admission;
          if (
            !ownsMutation(owner) ||
            savedEnabled?.detached ||
            blocked(key, owner) ||
            verifyForDraft?.() === false
          )
            return false;
          if (!allowed) {
            message.error(t("mcp.loadError"));
            return false;
          }
        }
        // Only consume this revision after verification. An empty editor
        // patch would still reload the driver. Publish the verified row instead.
        const noChange = !!write && Object.keys(payload).length === 0;
        settle = write?.consume(!noChange);
        if (noChange && !verified) return true;
        if (savedEnabled && enabled !== undefined)
          savedEnabled.current =
            verified?.enabled === enabled ? enabled : undefined;
        if (savedEnabled && payload.enabled !== undefined) {
          savedEnabled.lastSent = payload.enabled;
          savedEnabled.rejected = undefined;
          decisions.get(decisionKey(owner.agentId, key))?.clear();
        }
        if (verifyForDraft && savedEnabled && enabled === undefined)
          deferredRows.current.add(key);
        let updated = verified;
        if (!noChange) {
          updated = await saveEdit(owner, key, payload);
          settle?.(updated?.key === key ? updated : "unknown");
          settle = undefined;
        }
        if (!ownsMutation(owner)) return false;
        if (enabled !== undefined)
          decisions.get(decisionKey(owner.agentId, key))?.clear();
        // Only advance the editor's baseline on a matching receipt or read.
        // An ambiguous response must never trigger another write here.
        if (
          enabled !== undefined &&
          (updated?.key !== key || updated.enabled !== enabled)
        ) {
          if (blocked(key, owner)) return false;
          reading = true;
          updated = await api.getMCPClient(key);
          reading = false;
          if (!ownsMutation(owner) || blocked(key, owner)) return false;
          if (updated?.key !== key || updated.enabled !== enabled) {
            message.error(t("mcp.updateError"));
            return false;
          }
        }
        if (enabled !== undefined) {
          confirmState(owner.agentId, key);
          if (savedEnabled) savedEnabled.current = enabled;
        }
        confirmedDuringRead.current.add(key);
        // Let the queued revision publish the row, or refresh on discard.
        if (
          enabled === undefined &&
          verifyForDraft &&
          !savedEnabled?.detached &&
          !verifyForDraft()
        )
          return true;
        deferredRows.current.delete(key);
        recoveryChecks.current.set(key, RECOVERY_CHECKS);
        setClients((current) =>
          current.map((item) =>
            item.key === key ? updated ?? { ...item, ...payload } : item,
          ),
        );
        return true;
      } catch (error) {
        if (
          settle &&
          savedEnabled &&
          payload.enabled !== undefined &&
          savedEnabled.lastSent === payload.enabled &&
          rejectedWrite(error) &&
          !invalidatesEdit(error)
        )
          savedEnabled.rejected = { target: payload.enabled };
        if (rejectedWrite(error))
          settle?.(
            "rejected",
            rejectedFields(error),
            httpStatus(error) === 422 ? payload.enabled : undefined,
          );
        else settle?.("unknown");
        // Report a detached save to the original agent even if removing
        // the missing client synchronously cancels the departing editor.
        const departed = !ownsMutation(owner);
        const notify =
          departed &&
          !owner.removed &&
          owner.editor?.detached &&
          !identity.active &&
          (useAgentStore.getState().selectedAgent || "default") ===
            owner.agentId;
        const handled = handleClientError(owner, error);
        if (invalidatesEdit(error)) invalidateEditor(owner);
        if (departed && reading) owner.cancelDeparture?.();
        if (!handled || notify)
          message.error(
            t(
              [401, 403].includes(httpStatus(error) ?? 0)
                ? "mcp.accessDenied"
                : reading
                ? "mcp.loadError"
                : "mcp.updateError",
            ),
          );
        return false;
      } finally {
        // Keep the client locked through the last edit and refresh once.
        const next = departure.current;
        try {
          if (next?.owner === owner) {
            departure.current = undefined;
            const failure = await next.save(key);
            if (failure) message.error(t(failure));
          }
        } finally {
          finish?.();
        }
      }
    },
    [
      blocked,
      captureClient,
      identity,
      handleClientError,
      message,
      pendingCheck,
      ownsMutation,
      t,
    ],
  );

  // A rejected absolute retry can require fixing the display name, even
  // for an otherwise valid PATCH client. Repair only that field. Neither
  // replay JSON nor combine a correction with another switch attempt.
  const recoverSwitch = useCallback(
    async (key: string, target: boolean, name?: string) => {
      const owner = captureClient(key);
      if (!owner) return;
      const { agentId: agent } = owner;
      const guard = switchGuards.get(agent)?.get(key);
      const decision = decisions.get(decisionKey(agent, key));
      const uncertainWrite = uncertain.current.has(key);
      if (
        (uncertainWrite ? guard?.target : decision?.target) !== target ||
        switchWrites.get(agent)?.has(key) ||
        (name !== undefined && (!guard?.repairName || !name))
      )
        return;
      const finish = startSwitchWrite(owner, key, "toggle");
      let reading = true;
      try {
        let current = await api.getMCPClient(key);
        const admission = pendingCheck?.();
        if (admission && !(await admission)) return;
        if (
          !ownsMutation(owner) ||
          (uncertainWrite
            ? switchGuards.get(agent)?.get(key) !== guard
            : decisions.get(decisionKey(agent, key)) !== decision)
        )
          return;
        if (current?.key !== key || typeof current.enabled !== "boolean") {
          message.error(t("mcp.loadError"));
          return;
        }
        reading = false;
        if (name !== undefined) {
          // A previous repair may have succeeded despite a lost receipt.
          if (current.name !== name) {
            await api.updateMCPClient(key, { name });
            if (!ownsMutation(owner)) return;
            reading = true;
            current = await api.getMCPClient(key);
            if (!ownsMutation(owner)) return;
            if (
              current?.key !== key ||
              current.name !== name ||
              typeof current.enabled !== "boolean"
            ) {
              message.error(t("mcp.loadError"));
              return;
            }
          }
          if (guard) guard.repairName = false;
        } else if (current.enabled !== target) {
          current = await putClient(owner, key, { enabled: target });
          if (!ownsMutation(owner)) return;
          if (current?.key !== key || current.enabled !== target) {
            if (decision) {
              decision.clear();
              markUnknown(key);
            }
            message.error(t("mcp.updateError"));
            return;
          }
        }
        if (current.enabled === target) {
          decision?.clear();
          confirmState(agent, key);
          uncertain.current.delete(key);
          setUnconfirmed(new Set(uncertain.current));
        }
        confirmedDuringRead.current.add(key);
        recoveryChecks.current.set(key, RECOVERY_CHECKS);
        setClients((items) =>
          items.map((item) => (item.key === key ? current : item)),
        );
      } catch (error) {
        if (
          !reading &&
          guard &&
          uncertainWrite &&
          [400, 409, 422].includes(httpStatus(error) ?? 0)
        )
          guard.repairName = true;
        if (
          decision &&
          ownsMutation(owner) &&
          !reading &&
          !rejectedWrite(error)
        ) {
          decision.clear();
          markUnknown(key);
        }
        if (!handleClientError(owner, error))
          message.error(t(reading ? "mcp.loadError" : "mcp.updateError"));
      } finally {
        finish();
      }
    },
    [
      captureClient,
      pendingCheck,
      ownsMutation,
      handleClientError,
      message,
      t,
      markUnknown,
    ],
  );

  const toggleEnabled = useCallback(
    async (client: MCPClientInfo) => {
      const owner = captureClient(client.key);
      if (!owner || blocked(client.key)) return;
      const guard = switchGuards.get(owner.agentId)?.get(client.key);
      if (guard?.target !== undefined) return;
      const target = !client.enabled;
      if (
        decisions.get(decisionKey(owner.agentId, client.key))?.target === target
      ) {
        await recoverSwitch(client.key, target);
        return;
      }
      const finish = startSwitchWrite(owner, client.key, "toggle");
      pendingReconnects.current.delete(client.key);
      try {
        // The normal PATCH preserves the driver card. PUT revalidates and
        // rebuilds it, so reserve it for keys at risk of an out-of-order write.
        const updated = guard
          ? await putClient(owner, client.key, { enabled: target })
          : await api.toggleMCPClient(client.key);
        if (!ownsMutation(owner)) return;
        if (
          guard &&
          (updated?.key !== client.key || updated.enabled !== target)
        ) {
          message.error(t("mcp.updateError"));
          markUnknown(client.key);
          return;
        }
        confirmedDuringRead.current.add(client.key);
        if (updated?.enabled ?? !client.enabled)
          recoveryChecks.current.set(client.key, RECOVERY_CHECKS);
        setClients((current) =>
          current.map((item) =>
            item.key === client.key
              ? updated ?? { ...item, enabled: !client.enabled }
              : item,
          ),
        );
      } catch (error) {
        if (!owner.removed && !guard && !rejectedWrite(error))
          markInterrupted(owner.agentId, client.key, target);
        if (handleClientError(owner, error)) return;
        message.error(t("mcp.updateError"));
        markUnknown(client.key);
      } finally {
        finish();
      }
    },
    [
      blocked,
      captureClient,
      handleClientError,
      markUnknown,
      recoverSwitch,
      message,
      ownsMutation,
      t,
    ],
  );

  const deleteClient = useCallback(
    async (client: MCPClientInfo) => {
      const owner = captureClient(client.key);
      if (!owner || blocked(client.key)) return;
      pendingReconnects.current.delete(client.key);
      try {
        await api.deleteMCPClient(client.key);
        if (!ownsMutation(owner)) {
          clearDepartedAction(owner, "missing");
          return;
        }
        retireClient(owner.agentId, client.key);
        message.success(t("mcp.deleteSuccess"));
        await loadClients();
        if (!ownsMutation(owner)) return;
      } catch (error) {
        if (handleClientError(owner, error)) return;
        message.error(t("mcp.deleteError"));
      }
    },
    [
      blocked,
      captureClient,
      handleClientError,
      loadClients,
      message,
      ownsMutation,
      t,
    ],
  );

  const updatePolicy = useCallback(
    async (clientKey: string, policy: MCPAccessPolicy) => {
      const owner = captureClient(clientKey);
      if (!owner || blocked(clientKey)) return false;
      try {
        const saved = await api.updateMCPPolicy(clientKey, policy);
        if (!ownsMutation(owner)) return false;
        confirmedDuringRead.current.add(clientKey);
        recoveryChecks.current.set(clientKey, RECOVERY_CHECKS);
        const summary = {
          default_effect: saved.default_effect,
          overrides_count:
            saved.client_overrides.length +
            saved.tool_defaults.length +
            saved.tool_overrides.length,
        };
        setClients((current) =>
          current.map((client) =>
            client.key === clientKey
              ? { ...client, access_summary: summary }
              : client,
          ),
        );
        message.success(t("mcp.access.saveSuccess"));
        return true;
      } catch (error) {
        if (!handleClientError(owner, error))
          message.error(t("mcp.access.saveError"));
        return false;
      }
    },
    [blocked, captureClient, handleClientError, message, ownsMutation, t],
  );

  // Capture before the request. A response can outlive both the modal
  // and its page; looking up the key then could target a replacement.
  const captureAccessError = useCallback(
    (key?: string) => {
      const owner =
        key === undefined ? captureMutationOwner() : captureClient(key);
      return (error: unknown) => {
        if (owner) handleClientError(owner, error);
      };
    },
    [captureClient, captureMutationOwner, handleClientError],
  );
  const canStillEdit = useCallback(
    () => captureMutationOwner() !== null,
    [captureMutationOwner],
  );
  const ready = loadedAgent === agentId && loadedOwner?.identity === identity;
  const error = loadError?.agentId === agentId ? loadError.message : null;
  const loading = loadingAgent === agentId || (!ready && !error);

  return {
    agentId,
    clients: ready ? clients : [],
    unconfirmed,
    unfinishedEdit: (key: string) => unfinished.get(decisionKey(agentId, key)),
    declinedTarget: (key: string) =>
      decisions.get(decisionKey(agentId, key))?.target,
    dismissSwitch: (key: string) => {
      if (!captureClient(key) || blocked(key)) return;
      decisions.get(decisionKey(agentId, key))?.clear();
      setUnconfirmed(new Set(uncertain.current));
    },
    retrySwitch: (key: string, target: boolean) => recoverSwitch(key, target),
    canRepairName: (key: string) =>
      unconfirmed.has(key) &&
      switchGuards.get(agentId)?.get(key)?.repairName === true,
    repairName: (key: string, target: boolean, name: string) =>
      recoverSwitch(key, target, name.trim()),
    retryTarget: (key: string) =>
      unconfirmed.has(key)
        ? switchGuards.get(agentId)?.get(key)?.target
        : undefined,
    pendingKeys,
    ...provider,
    ...(agentLookupFailed && agents.length === 0
      ? {
          providerError: t("mcp.providerLoadError"),
          refreshProvider: async () => setLookupRevision((value) => value + 1),
        }
      : {}),
    loading,
    error,
    ready,
    canStillEdit,
    editorFlush,
    markUnknown,
    releaseEditor,
    captureAccessError,
    createClient,
    refreshConnection,
    reconnectClient,
    updateClient,
    updatePolicy,
    toggleEnabled,
    deleteClient,
    refreshClients: loadClients,
  };
}
