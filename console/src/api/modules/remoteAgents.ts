import { request } from "../request";
import type { AgentSummary } from "../types/agents";

export type RemoteServiceState =
  | "idle"
  | "ready"
  | "login_required"
  | "disconnected"
  | "error";

export interface RemoteService {
  id: string;
  host: string;
  port: number;
  state: RemoteServiceState;
  error_code?: string;
  error_message?: string;
}

/** What the remote agent list said about the agent when last seen. */
export interface RemoteAgentMeta {
  description?: string;
  backend?: string;
  backend_status?: AgentSummary["backend_status"];
  backend_capabilities?: AgentSummary["backend_capabilities"];
  backend_model?: string;
  backend_reasoning_effort?: string;
  enabled?: boolean;
}

export interface RemoteAgentEntry extends RemoteAgentMeta {
  service_id: string;
  agent_id: string;
  name: string;
}

export interface RemoteAgentsState {
  services: RemoteService[];
  agents: RemoteAgentEntry[];
}

export interface RemoteAgentCandidate extends RemoteAgentMeta {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
}

export interface RemoteAgentsCapability {
  available: boolean;
  reason?: string;
  origin?: { host: string; user: string };
}

const BASE = "/remote-agents";
const service = (id: string) => `${BASE}/services/${encodeURIComponent(id)}`;
const post = (body: unknown) => ({
  method: "POST",
  body: JSON.stringify(body),
});

/** Remote agents reached over the SSH identity of this QwenPaw service. */
export const remoteAgentsApi = {
  capability: () => request<RemoteAgentsCapability>(`${BASE}/capability`),
  state: () => request<RemoteAgentsState>(BASE),
  sshHosts: () => request<{ hosts: string[] }>(`${BASE}/ssh-hosts`),
  connect: (host: string, port: number) =>
    request<RemoteService>(`${BASE}/services`, {
      ...post({ host, port }),
      // SSH may need several seconds to open the forward.
      timeout: 60000,
    }),
  reconnect: (serviceId: string) =>
    request<RemoteService>(`${service(serviceId)}/reconnect`, {
      method: "POST",
      timeout: 60000,
    }),
  login: (serviceId: string, username: string, password: string) =>
    request<RemoteService>(`${service(serviceId)}/login`, {
      ...post({ username, password }),
      timeout: 60000,
    }),
  listRemoteAgents: (serviceId: string) =>
    request<{ agents: RemoteAgentCandidate[] }>(
      `${service(serviceId)}/agents`,
      { timeout: 60000 },
    ),
  addAgents: (serviceId: string, agents: { id: string; name: string }[]) =>
    request<RemoteAgentsState>(
      `${service(serviceId)}/agents`,
      post({ agents }),
    ),
  /** Close a dialog connection when none of its agents were added. */
  releaseService: (serviceId: string) =>
    request<RemoteAgentsState>(service(serviceId), { method: "DELETE" }),
  removeAgent: (serviceId: string, agentId: string) =>
    request<RemoteAgentsState>(
      `${service(serviceId)}/agents/${encodeURIComponent(agentId)}`,
      { method: "DELETE" },
    ),
};
