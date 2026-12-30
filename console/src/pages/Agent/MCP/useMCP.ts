import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useBackendCapabilities } from "../../../utils/agentBackend";
import { useAppMessage } from "../../../hooks/useAppMessage";
import api from "../../../api";
import type {
  MCPAccessPolicy,
  MCPClientInfo,
  MCPContextArgumentField,
} from "../../../api/types";
import { useTranslation } from "react-i18next";
import { useAgentStore } from "../../../stores/agentStore";
import {
  harnessApi,
  type HarnessDiscoveredMCPServer,
} from "../../../api/modules/harness";

type MutationOwner = {
  agentId: string;
  generation: number;
};

// Allow two watcher intervals for a saved client to start reconnecting.
const RECOVERY_CHECKS = 4;

export function useMCP() {
  const { t } = useTranslation();
  const { selectedAgent, agents } = useAgentStore();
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
  useEffect(() => {
    identity.active = true;
    return () => {
      identity.active = false;
    };
  }, [identity]);
  const [loadedIdentity, setLoadedIdentity] = useState<typeof identity | null>(
    null,
  );
  const selectedAgentInfo = agents.find((item) => item.id === selectedAgent);
  const selectedBackend = selectedAgentInfo?.backend ?? "qwenpaw";
  const capabilities = useBackendCapabilities(selectedAgentInfo);
  const canDiscoverProviderMCP = Boolean(capabilities?.provider_mcp_discovery);
  const [clients, setClients] = useState<MCPClientInfo[]>([]);
  const recoveryChecks = useRef(new Map<string, number>());
  const pendingReconnects = useRef(new Map<string, MutationOwner>());
  const [providerServers, setProviderServers] = useState<
    HarnessDiscoveredMCPServer[]
  >([]);
  const [loadingAgent, setLoadingAgent] = useState<string | null>(null);
  const [loadedAgent, setLoadedAgent] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<{
    agentId: string;
    message: string;
  } | null>(null);
  const { message } = useAppMessage();
  const requestGeneration = useRef(0);
  const mutationGeneration = useRef(0);
  const loadedAgentRef = useRef<string | null>(null);
  const agentId = selectedAgent || "default";

  const ownsMutation = useCallback(
    (owner: MutationOwner) =>
      mutationGeneration.current === owner.generation &&
      loadedAgentRef.current === owner.agentId &&
      (useAgentStore.getState().selectedAgent || "default") === owner.agentId,
    [],
  );

  const captureMutationOwner = useCallback((): MutationOwner | null => {
    if (!isCurrent() || loadedIdentity !== identity) return null;
    const owner = {
      agentId,
      generation: mutationGeneration.current,
    };
    return ownsMutation(owner) ? owner : null;
  }, [agentId, identity, isCurrent, loadedIdentity, ownsMutation]);

  const loadClients = useCallback(async () => {
    if (!isCurrent()) return;
    const generation = ++requestGeneration.current;
    const requestedAgent = selectedAgent || "default";
    const isCurrentRequest = () =>
      isCurrent() &&
      generation === requestGeneration.current &&
      (useAgentStore.getState().selectedAgent || "default") === requestedAgent;

    if (!isCurrentRequest()) return;
    setLoadingAgent(requestedAgent);
    setLoadError(null);
    try {
      const data = await api.listMCPClients(requestedAgent);
      if (!isCurrentRequest()) return;
      let discoveredServers: HarnessDiscoveredMCPServer[] = [];
      let discoveryWarning = "";
      if (selectedBackend !== "qwenpaw" && canDiscoverProviderMCP) {
        try {
          const discovered = await harnessApi.listMCP(selectedBackend);
          discoveredServers = discovered.servers;
          discoveryWarning = discovered.message ?? "";
        } catch (error) {
          if (!isCurrentRequest()) return;
          console.warn("Failed to discover Provider MCP servers:", error);
        }
      }
      if (!isCurrentRequest()) return;
      setClients(data);
      setProviderServers(discoveredServers);
      loadedAgentRef.current = requestedAgent;
      setLoadedAgent(requestedAgent);
      setLoadedIdentity(identity);
      if (discoveryWarning) message.warning(discoveryWarning);
    } catch (error) {
      if (!isCurrentRequest()) return;
      console.error("Failed to load MCP clients:", error);
      const errorMessage = t("mcp.loadError");
      setLoadError({ agentId: requestedAgent, message: errorMessage });
      message.error(errorMessage);
    } finally {
      if (isCurrentRequest()) setLoadingAgent(null);
    }
  }, [
    canDiscoverProviderMCP,
    identity,
    isCurrent,
    message,
    selectedAgent,
    selectedBackend,
    t,
  ]);

  useEffect(() => {
    const checks = recoveryChecks.current;
    const reconnects = pendingReconnects.current;
    void loadClients();
    return () => {
      checks.clear();
      reconnects.clear();
      requestGeneration.current += 1;
      mutationGeneration.current += 1;
    };
  }, [loadClients]);

  // Refresh connection state without unmounting an open policy editor.
  useEffect(() => {
    if (loadedIdentity !== identity) return;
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
      const latest = await api.listMCPClients(agentId).catch(() => null);
      if (cancelled || !isCurrent()) return;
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
        return current.map((client) =>
          targets.has(client.key)
            ? byKey.get(client.key) ?? {
                ...client,
                connection_status: "inactive",
              }
            : client,
        );
      });
    };
    timer = setTimeout(poll, delay);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [agentId, clients, identity, isCurrent, loadedIdentity]);

  const refreshConnection = useCallback(
    async (client: MCPClientInfo) => {
      const owner = captureMutationOwner();
      if (!owner || !client.enabled) return;
      const latest = await api.getMCPClient(client.key).catch(() => null);
      if (!latest || !ownsMutation(owner)) return;
      setClients((current) =>
        current.includes(client)
          ? current.map((item) => (item === client ? latest : item))
          : current,
      );
    },
    [captureMutationOwner, ownsMutation],
  );

  const reconnectClient = useCallback(
    async (key: string) => {
      const owner = captureMutationOwner();
      if (!owner) return;
      const reconnects = pendingReconnects.current;
      reconnects.set(key, owner);
      const isLatest = () =>
        reconnects.get(key) === owner && ownsMutation(owner);
      try {
        const updated = await api.reconnectMCPClient(key);
        if (!isLatest()) return;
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
      } catch {
        if (isLatest()) message.error(t("mcp.connection.retryError"));
      } finally {
        if (reconnects.get(key) === owner) reconnects.delete(key);
      }
    },
    [captureMutationOwner, message, ownsMutation, t],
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
        context_arguments?: Record<string, MCPContextArgumentField>;
      },
    ) => {
      const owner = captureMutationOwner();
      if (!owner) return false;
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
        const errorMsg =
          error instanceof Error ? error.message : t("mcp.createError");
        message.error(errorMsg);
        return false;
      }
    },
    [captureMutationOwner, loadClients, message, ownsMutation, t],
  );

  const updateClient = useCallback(
    async (
      key: string,
      updates: {
        name?: string;
        description?: string;
        command?: string;
        enabled?: boolean;
        transport?: "stdio" | "streamable_http" | "sse";
        url?: string;
        headers?: Record<string, string>;
        args?: string[];
        env?: Record<string, string>;
        cwd?: string;
        http_timeout?: number;
        context_arguments?: Record<string, MCPContextArgumentField>;
      },
    ) => {
      const owner = captureMutationOwner();
      if (!owner) return false;
      pendingReconnects.current.delete(key);
      try {
        const updated = await api.updateMCPClient(key, updates);
        if (!ownsMutation(owner)) return false;
        recoveryChecks.current.set(key, RECOVERY_CHECKS);
        setClients((current) =>
          current.map((item) =>
            item.key === key ? updated ?? { ...item, ...updates } : item,
          ),
        );
        return true;
      } catch (error) {
        if (!ownsMutation(owner)) return false;
        const errorMsg =
          error instanceof Error ? error.message : t("mcp.updateError");
        message.error(errorMsg);
        return false;
      }
    },
    [captureMutationOwner, message, ownsMutation, t],
  );

  const toggleEnabled = useCallback(
    async (client: MCPClientInfo) => {
      const owner = captureMutationOwner();
      if (!owner) return;
      pendingReconnects.current.delete(client.key);
      try {
        const updated = await api.toggleMCPClient(client.key);
        if (!ownsMutation(owner)) return;
        if (updated?.enabled ?? !client.enabled)
          recoveryChecks.current.set(client.key, RECOVERY_CHECKS);
        setClients((current) =>
          current.map((item) =>
            item.key === client.key
              ? updated ?? { ...item, enabled: !client.enabled }
              : item,
          ),
        );
      } catch {
        if (!ownsMutation(owner)) return;
        message.error(t("mcp.toggleError"));
      }
    },
    [captureMutationOwner, message, ownsMutation, t],
  );

  const deleteClient = useCallback(
    async (client: MCPClientInfo) => {
      const owner = captureMutationOwner();
      if (!owner) return;
      pendingReconnects.current.delete(client.key);
      try {
        await api.deleteMCPClient(client.key);
        if (!ownsMutation(owner)) return;
        message.success(t("mcp.deleteSuccess"));
        await loadClients();
        if (!ownsMutation(owner)) return;
      } catch {
        if (!ownsMutation(owner)) return;
        message.error(t("mcp.deleteError"));
      }
    },
    [captureMutationOwner, loadClients, message, ownsMutation, t],
  );

  const updatePolicy = useCallback(
    async (clientKey: string, policy: MCPAccessPolicy) => {
      const owner = captureMutationOwner();
      if (!owner) return false;
      try {
        const saved = await api.updateMCPPolicy(clientKey, policy);
        if (!ownsMutation(owner)) return false;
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
        const errorMsg =
          error instanceof Error ? error.message : t("mcp.access.saveError");
        message.error(errorMsg);
        return false;
      }
    },
    [captureMutationOwner, message, ownsMutation, t],
  );

  const ready = loadedAgent === agentId && loadedIdentity === identity;
  const error = loadError?.agentId === agentId ? loadError.message : null;
  const loading = loadingAgent === agentId || (!ready && !error);

  return {
    agentId,
    clients: ready ? clients : [],
    providerServers: ready ? providerServers : [],
    loading,
    error,
    ready,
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
