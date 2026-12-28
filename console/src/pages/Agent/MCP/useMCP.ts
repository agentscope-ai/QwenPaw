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
  observeEnabled,
  type EnabledDraft,
} from "./components/connectionValue";

const RECOVERY_CHECKS = 4;

export type MCPDraftUpdate = Omit<MCPClientUpdateRequest, "enabled"> & {
  enabled?: unknown;
};

type MutationOwner = {
  agentId: string;
  generation: number;
  view: object;
  editor?: EnabledDraft;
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

function rejectedWrite(error: unknown) {
  return [400, 401, 403, 404, 405, 409, 422, 429].includes(
    httpStatus(error) ?? 0,
  );
}

// Record the outcome even when the originating view is already gone.
async function putClient(
  agent: string,
  key: string,
  payload: MCPClientUpdateRequest,
) {
  const target = payload.enabled;
  if (target === undefined) return api.updateMCPClient(key, payload);
  try {
    const updated = await api.updateMCPClient(key, payload);
    const confirmed = updated?.key === key && updated.enabled === target;
    if (confirmed) confirmState(agent, key);
    else markInterrupted(agent, key, target);
    return updated;
  } catch (error) {
    if (!rejectedWrite(error)) markInterrupted(agent, key, target);
    throw error;
  }
}

type SwitchWrite = { owner: MutationOwner; source: "editor" | "toggle" };
const switchWrites = new Map<string, Map<string, SwitchWrite>>();
const switchReaders = new Set<
  (agent: string, key: string, owner: MutationOwner | null) => void
>();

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

export function useMCP() {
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
      identity.active = false;
      checks.clear();
      reconnects.clear();
      unknown.clear();
      deferred.clear();
      mutationGeneration.current += 1;
    };
  }, [identity]);
  const [loadedOwner, setLoadedOwner] = useState<{
    identity: typeof identity;
    generation: number;
  } | null>(null);
  const selectedAgentInfo = agents.find((item) => item.id === selectedAgent);
  const selectedBackend = selectedAgentInfo?.backend ?? "qwenpaw";
  const capabilities = useBackendCapabilities(selectedAgentInfo);
  const [clients, setClients] = useState<MCPClientInfo[]>([]);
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
    const verifying = new Set(uncertain.current);
    confirmedDuringRead.current.clear();
    setLoadingAgent(requestedAgent);
    setLoadError(null);
    try {
      const data = await api.listMCPClients(requestedAgent);
      if (!isCurrentRequest()) return;
      for (const key of verifying) {
        const item = data.find((entry) => entry.key === key);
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
      const changed = new Set(confirmedDuringRead.current);
      setClients((current) => {
        if (!changed.size) return data;
        const confirmed = current.filter((item) => changed.has(item.key));
        const byKey = new Map(confirmed.map((item) => [item.key, item]));
        const listed = new Set(data.map((item) => item.key));
        return [
          ...data.map((item) => byKey.get(item.key) ?? item),
          ...confirmed.filter((item) => !listed.has(item.key)),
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
      syncPending();
      if (!owner || sameView(owner) || revoked.current) return;
      // This view may have read the old value before the remote write.
      // A denied grant stays denied until the user explicitly retries.
      markUnknown(key);
      void loadClients();
    };
    switchReaders.add(observe);
    return () => {
      switchReaders.delete(observe);
    };
  }, [agentId, identity, isCurrent, loadClients, markUnknown]);

  // The editor may disappear independently of this page. Hand off only
  // its own unresolved switch, never the JSON or a previous agent's draft.
  const releaseEditor = useCallback(
    (key: string, editor: EnabledDraft) => {
      editor.detached = true;
      if (!captureMutationOwner()) return;
      deferredRows.current.delete(key);
      const pending = switchWrites.get(agentId)?.get(key);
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
    [agentId, captureMutationOwner, loadClients, markUnknown],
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
    if (!targets.size) return;
    let cancelled = false;
    let delay = 1000;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const latest = await api
        .listMCPClients(agentId)
        .catch((error: unknown) => {
          if (!cancelled && ownsMutation(owner)) invalidateForbidden(error);
          return null;
        });
      if (cancelled || !isCurrent() || !ownsMutation(owner)) return;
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
      const byKey = new Map(latest.map((client) => [client.key, client]));
      setClients((current) => {
        if (current !== clients) return current;
        return current.map((client) => {
          if (!targets.has(client.key)) return client;
          const fresh = byKey.get(client.key);
          if (!fresh) return { ...client, connection_status: "inactive" };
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
    identity,
    isCurrent,
    captureMutationOwner,
    ownsMutation,
    invalidateForbidden,
  ]);

  const refreshConnection = useCallback(
    async (client: MCPClientInfo) => {
      const owner = captureMutationOwner();
      if (!owner || !client.enabled || blocked(client.key)) return;
      const latest = await api
        .getMCPClient(client.key)
        .catch((error: unknown) => {
          if (ownsMutation(owner)) invalidateForbidden(error);
          return null;
        });
      if (!latest || !ownsMutation(owner)) return;
      setClients((current) =>
        current.includes(client)
          ? current.map((item) => (item === client ? latest : item))
          : current,
      );
    },
    [blocked, captureMutationOwner, ownsMutation, invalidateForbidden],
  );

  const reconnectClient = useCallback(
    async (key: string) => {
      const owner = captureMutationOwner();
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
        if (isLatest() && !invalidateForbidden(error))
          message.error(t("mcp.connection.retryError"));
      } finally {
        if (reconnects.get(key) === owner) reconnects.delete(key);
      }
    },
    [
      blocked,
      captureMutationOwner,
      invalidateForbidden,
      message,
      ownsMutation,
      t,
    ],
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
    ) => {
      const owner = captureMutationOwner();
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
      let finish: (() => void) | undefined;
      pendingReconnects.current.delete(key);
      try {
        const payload: MCPClientUpdateRequest = rest;
        if (enabled !== undefined) payload.enabled = enabled;
        if (verifyForDraft) {
          // The last explicit switch edit has no receipt. A rename alone
          // must not replay it, nor may the opening snapshot swallow an undo.
          reading = true;
          const current = await api.getMCPClient(key);
          reading = false;
          if (!ownsMutation(owner) || blocked(key) || !verifyForDraft())
            return false;
          if (current?.key !== key || typeof current.enabled !== "boolean") {
            message.error(t("mcp.loadError"));
            return false;
          }
          if (previous?.target === current.enabled)
            confirmState(owner.agentId, key);
          // An unrelated edit is not permission to resend the failed switch.
          if (payload.enabled === current.enabled) delete payload.enabled;
          else if (
            enabled === previous?.target &&
            enabled === savedEnabled?.lastSent
          ) {
            delete payload.enabled;
            enabled = undefined;
          }
        }
        if (savedEnabled && enabled !== undefined)
          savedEnabled.current = undefined;
        if (payload.enabled !== undefined) {
          if (savedEnabled) savedEnabled.lastSent = payload.enabled;
          owner.editor = savedEnabled;
          finish = startSwitchWrite(owner, key, "editor");
        }
        if (verifyForDraft && savedEnabled && enabled === undefined)
          deferredRows.current.add(key);
        let updated = await putClient(owner.agentId, key, payload);
        if (!ownsMutation(owner)) return false;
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
        if (!ownsMutation(owner)) return false;
        if (!invalidateForbidden(error))
          message.error(t(reading ? "mcp.loadError" : "mcp.updateError"));
        return false;
      } finally {
        finish?.();
      }
    },
    [
      blocked,
      captureMutationOwner,
      invalidateForbidden,
      message,
      ownsMutation,
      t,
    ],
  );

  // A rejected absolute retry can require fixing the display name, even
  // for an otherwise valid PATCH client. Repair only that field. Neither
  // replay JSON nor combine a correction with another switch attempt.
  const recoverSwitch = useCallback(
    async (key: string, target: boolean, name?: string) => {
      const owner = captureMutationOwner();
      if (!owner || !uncertain.current.has(key)) return;
      const { agentId: agent } = owner;
      const guard = switchGuards.get(agent)?.get(key);
      if (
        guard?.target !== target ||
        switchWrites.get(agent)?.has(key) ||
        (name !== undefined && (!guard.repairName || !name))
      )
        return;
      const finish = startSwitchWrite(owner, key, "toggle");
      let reading = true;
      try {
        let current = await api.getMCPClient(key);
        if (!ownsMutation(owner)) return;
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
          guard.repairName = false;
        } else if (current.enabled !== target) {
          current = await putClient(agent, key, { enabled: target });
          if (!ownsMutation(owner)) return;
          if (current?.key !== key || current.enabled !== target) {
            message.error(t("mcp.updateError"));
            return;
          }
        }
        if (current.enabled === target) {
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
        if (!reading && [400, 409, 422].includes(httpStatus(error) ?? 0))
          guard.repairName = true;
        if (ownsMutation(owner) && !invalidateForbidden(error))
          message.error(t(reading ? "mcp.loadError" : "mcp.updateError"));
      } finally {
        finish();
      }
    },
    [captureMutationOwner, ownsMutation, invalidateForbidden, message, t],
  );

  const toggleEnabled = useCallback(
    async (client: MCPClientInfo) => {
      const owner = captureMutationOwner();
      if (!owner || blocked(client.key)) return;
      const guard = switchGuards.get(owner.agentId)?.get(client.key);
      if (guard?.target !== undefined) return;
      const target = !client.enabled;
      const finish = startSwitchWrite(owner, client.key, "toggle");
      pendingReconnects.current.delete(client.key);
      try {
        // The normal PATCH preserves the driver card. PUT revalidates and
        // rebuilds it, so reserve it for keys at risk of an out-of-order write.
        const updated = guard
          ? await putClient(owner.agentId, client.key, { enabled: target })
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
        if (!guard && !rejectedWrite(error))
          markInterrupted(owner.agentId, client.key, target);
        if (!ownsMutation(owner)) return;
        if (invalidateForbidden(error)) return;
        message.error(t("mcp.updateError"));
        markUnknown(client.key);
      } finally {
        finish();
      }
    },
    [
      blocked,
      captureMutationOwner,
      invalidateForbidden,
      markUnknown,
      message,
      ownsMutation,
      t,
    ],
  );

  const deleteClient = useCallback(
    async (client: MCPClientInfo) => {
      const owner = captureMutationOwner();
      if (!owner || blocked(client.key)) return;
      pendingReconnects.current.delete(client.key);
      try {
        await api.deleteMCPClient(client.key);
        if (!ownsMutation(owner)) return;
        pendingReconnects.current.delete(client.key);
        recoveryChecks.current.delete(client.key);
        setClients((current) =>
          current.filter((item) => item.key !== client.key),
        );
        message.success(t("mcp.deleteSuccess"));
        await loadClients();
        if (!ownsMutation(owner)) return;
      } catch (error) {
        if (!ownsMutation(owner)) return;
        invalidateForbidden(error);
        message.error(t("mcp.deleteError"));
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

  const updatePolicy = useCallback(
    async (clientKey: string, policy: MCPAccessPolicy) => {
      const owner = captureMutationOwner();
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
        if (!ownsMutation(owner)) return false;
        if (!invalidateForbidden(error))
          message.error(t("mcp.access.saveError"));
        return false;
      }
    },
    [
      blocked,
      captureMutationOwner,
      invalidateForbidden,
      message,
      ownsMutation,
      t,
    ],
  );

  const handleAccessReadError = useCallback(
    (error: unknown) => {
      // A late denial from a previous workspace or grant cannot revoke this one.
      if (captureMutationOwner()) invalidateForbidden(error);
    },
    [captureMutationOwner, invalidateForbidden],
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
    markUnknown,
    releaseEditor,
    handleAccessReadError,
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
