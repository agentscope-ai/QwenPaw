import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { AgentSummary } from "../api/types/agents";
import { agentsApi } from "../api/modules/agents";
import {
  remoteAgentsApi,
  type RemoteAgentsState,
} from "../api/modules/remoteAgents";
import {
  isRemoteAgentKey,
  REMOTE_SERVICE_ERROR_EVENT,
  remoteAgentKey,
  type RemoteServiceErrorDetail,
} from "../features/remote-agents/agentKey";
import { isPlatformWebApp } from "../features/platform-web/client";
import { menuRegistry } from "../plugins/registry/store";

/**
 * Storage key used by both sessionStorage (per-tab state) and localStorage
 * (cross-tab shared state).
 */
const STORAGE_KEY = "qwenpaw-agent-storage";

/**
 * localStorage key that remembers the last-used agent across browser sessions.
 * New tabs read this to set their initial selectedAgent.
 */
const LAST_USED_AGENT_KEY = "qwenpaw-last-used-agent";

/** Returns true for temporary local session ids like 1785114733908-0l0jmai. */
const isLocalTimestamp = (id: string): boolean => /^\d+-[a-z0-9]+$/.test(id);

let agentRefreshPromise: Promise<void> | null = null;

/**
 * Console controls whose data lives on this service (workspace files, local
 * skills/tools/MCP). A remote agent keeps them on its own console.
 */
const LOCAL_ONLY_CAPABILITIES = {
  workspace_ui: false,
  native_skills_ui: false,
  native_tools_ui: false,
  native_mcp_ui: false,
} as const;

/** Remote entries saved by this service, shown beside local agents. */
export function remoteAgentSummaries(state: RemoteAgentsState): AgentSummary[] {
  const services = new Map(state.services.map((s) => [s.id, s]));
  return state.agents.flatMap((entry) => {
    const service = services.get(entry.service_id);
    if (!service) return [];
    return [
      {
        id: remoteAgentKey(entry.service_id, entry.agent_id),
        name: entry.name,
        description: entry.description ?? "",
        workspace_dir: "",
        enabled: entry.enabled ?? true,
        startup_status:
          service.state === "ready"
            ? "running"
            : service.state === "idle"
            ? "pending"
            : "failed",
        // The backend the remote reports (e.g. Codex), not this service's.
        backend: entry.backend || "qwenpaw",
        backend_status: entry.backend_status,
        backend_capabilities: {
          ...entry.backend_capabilities,
          ...LOCAL_ONLY_CAPABILITIES,
        },
        backend_model: entry.backend_model ?? null,
        backend_reasoning_effort: entry.backend_reasoning_effort ?? null,
        available_in_chat: true,
        remote: {
          service_id: service.id,
          agent_id: entry.agent_id,
          host: service.host,
          port: service.port,
          state: service.state,
          error_code: service.error_code,
          error_message: service.error_message,
        },
      },
    ];
  });
}

/** Service state implied by a failure code from the forwarding entry. */
function remoteStateFor(code: string): string {
  if (code === "remote_login_required") return "login_required";
  if (code === "ssh_disconnected") return "disconnected";
  return "error";
}

/** Mark one service's entries blocked after a failed forwarded call. */
export function applyRemoteServiceError(
  agents: AgentSummary[],
  detail: RemoteServiceErrorDetail,
): AgentSummary[] {
  if (detail.code === "remote_operation_not_supported") return agents;
  if (detail.code === "unknown_remote_agent") return agents;
  const state = remoteStateFor(detail.code);
  let changed = false;
  const next = agents.map((agent) => {
    const remote = agent.remote;
    if (!remote || remote.service_id !== detail.serviceId) return agent;
    if (remote.state === state && remote.error_code === detail.code)
      return agent;
    changed = true;
    return {
      ...agent,
      startup_status: "failed" as const,
      remote: {
        ...remote,
        state,
        error_code: detail.code,
        error_message: detail.message,
      },
    };
  });
  return changed ? next : agents;
}

async function loadRemoteAgents(): Promise<AgentSummary[]> {
  if (isPlatformWebApp) return [];
  try {
    return remoteAgentSummaries(await remoteAgentsApi.state());
  } catch {
    // Unavailable to this caller (hosted runtime, network visitor, or an
    // older backend): the local list stays as before.
    return [];
  }
}

interface AgentStore {
  selectedAgent: string;
  agents: AgentSummary[];
  /** Per-agent last active chat ID for restoring on agent switch */
  lastChatIdByAgent: Record<string, string>;
  /**
   * The most recent local agent. Chat links without an owner are local, so
   * they resolve here even while a remote agent is selected.
   */
  lastLocalAgent: string;
  setSelectedAgent: (agentId: string) => void;
  setAgents: (agents: AgentSummary[]) => void;
  refreshAgents: () => Promise<void>;
  addAgent: (agent: AgentSummary) => void;
  removeAgent: (agentId: string) => void;
  updateAgent: (agentId: string, updates: Partial<AgentSummary>) => void;
  setLastChatId: (agentId: string, chatId: string) => void;
  removeLastChatId: (agentId: string) => void;
  getLastChatId: (agentId: string) => string | undefined;
}

/**
 * Determines the initial selectedAgent for this tab.
 *
 * Priority:
 *  1. sessionStorage (returning to a tab that already picked an agent)
 *  2. localStorage lastUsedAgent (new tab inherits the most recent choice)
 *  3. "default"
 */
function getInitialSelectedAgent(): string {
  // 1. sessionStorage: returning to a tab that already picked an agent
  try {
    const sessionValue = sessionStorage.getItem(STORAGE_KEY);
    if (sessionValue) {
      const parsed = JSON.parse(sessionValue);
      const agent = parsed?.state?.selectedAgent;
      if (agent) return agent;
    }
  } catch {
    /* ignore */
  }
  // 2. Dedicated localStorage key (written by setSelectedAgent)
  try {
    const lastUsed = localStorage.getItem(LAST_USED_AGENT_KEY);
    if (lastUsed) return lastUsed;
  } catch {
    /* ignore */
  }
  // 3. Shared localStorage state (written by persist middleware)
  try {
    const shared = localStorage.getItem(STORAGE_KEY);
    if (shared) {
      const parsed = JSON.parse(shared);
      const agent = parsed?.state?.selectedAgent;
      if (agent) return agent;
    }
  } catch {
    /* ignore */
  }
  return "default";
}

export const useAgentStore = create<AgentStore>()(
  persist(
    (set, get) => ({
      selectedAgent: getInitialSelectedAgent(),
      agents: [],
      lastChatIdByAgent: {},
      lastLocalAgent: isRemoteAgentKey(getInitialSelectedAgent())
        ? "default"
        : getInitialSelectedAgent(),

      setSelectedAgent: (agentId) => {
        set(
          isRemoteAgentKey(agentId)
            ? { selectedAgent: agentId }
            : { selectedAgent: agentId, lastLocalAgent: agentId },
        );
        menuRegistry.refresh();
        // Persist to localStorage so new tabs inherit this choice
        try {
          localStorage.setItem(LAST_USED_AGENT_KEY, agentId);
        } catch {
          /* ignore */
        }
      },

      setAgents: (agents) => set({ agents }),

      refreshAgents: async () => {
        if (agentRefreshPromise !== null) {
          return agentRefreshPromise;
        }

        agentRefreshPromise = Promise.all([
          agentsApi.listAgents(),
          loadRemoteAgents(),
        ]).then(([response, remote]) => {
          set({ agents: [...response.agents, ...remote] });
        });
        try {
          await agentRefreshPromise;
        } finally {
          agentRefreshPromise = null;
        }
      },

      addAgent: (agent) =>
        set((state) => ({
          agents: [...state.agents, agent],
        })),

      removeAgent: (agentId) => {
        const shouldRefresh = get().selectedAgent === agentId;
        set((state) => {
          const remainingChatIds = { ...state.lastChatIdByAgent };
          delete remainingChatIds[agentId];
          return {
            agents: state.agents.filter((a) => a.id !== agentId),
            lastChatIdByAgent: remainingChatIds,
            ...(state.selectedAgent === agentId
              ? { selectedAgent: "default" }
              : {}),
          };
        });
        if (shouldRefresh) menuRegistry.refresh();
      },

      updateAgent: (agentId, updates) =>
        set((state) => ({
          agents: state.agents.map((a) =>
            a.id === agentId ? { ...a, ...updates } : a,
          ),
        })),

      setLastChatId: (agentId, chatId) => {
        // Never persist a temporary local timestamp id. These ids only exist
        // in memory before the first message is sent and should not be
        // restored on agent switch.
        if (isLocalTimestamp(chatId)) {
          set((state) => {
            const remainingChatIds = { ...state.lastChatIdByAgent };
            delete remainingChatIds[agentId];
            return { lastChatIdByAgent: remainingChatIds };
          });
          return;
        }
        set((state) => ({
          lastChatIdByAgent: { ...state.lastChatIdByAgent, [agentId]: chatId },
        }));
      },

      removeLastChatId: (agentId) =>
        set((state) => {
          const remainingChatIds = { ...state.lastChatIdByAgent };
          delete remainingChatIds[agentId];
          return { lastChatIdByAgent: remainingChatIds };
        }),

      getLastChatId: (agentId) => get().lastChatIdByAgent[agentId],
    }),
    {
      name: STORAGE_KEY,
      storage: {
        getItem: (name) => {
          try {
            // Read per-tab state from sessionStorage
            const value = sessionStorage.getItem(name);
            if (value) return JSON.parse(value);
          } catch {
            /* ignore */
          }
          // Fall back to localStorage for shared data (agents list, etc.)
          try {
            const shared = localStorage.getItem(name);
            return shared ? JSON.parse(shared) : null;
          } catch (error) {
            console.error(`Failed to parse agent storage "${name}":`, error);
            localStorage.removeItem(name);
            return null;
          }
        },
        setItem: (name, value) => {
          try {
            // Per-tab state (includes selectedAgent)
            sessionStorage.setItem(name, JSON.stringify(value));
          } catch {
            /* ignore */
          }
          try {
            // Shared state (agents list, lastChatIdByAgent)
            localStorage.setItem(name, JSON.stringify(value));
          } catch (error) {
            console.error(`Failed to save agent storage "${name}":`, error);
          }
        },
        removeItem: (name) => {
          sessionStorage.removeItem(name);
          localStorage.removeItem(name);
        },
      },
    },
  ),
);

if (typeof window !== "undefined") {
  window.addEventListener(REMOTE_SERVICE_ERROR_EVENT, (event) => {
    const detail = (event as CustomEvent<RemoteServiceErrorDetail>).detail;
    if (!detail) return;
    const { agents } = useAgentStore.getState();
    const next = applyRemoteServiceError(agents, detail);
    if (next !== agents) useAgentStore.setState({ agents: next });
  });
}
