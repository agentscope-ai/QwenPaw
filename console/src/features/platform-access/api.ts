import { request } from "../../api/request";

export interface PlatformConnection {
  status:
    | "not_connected"
    | "authorization_pending"
    | "connected"
    | "recovery_required";
  platform_url: string | null;
  node_id: string | null;
  account_id: string | null;
  account_name: string | null;
  authorization_url: string | null;
  logged_in: boolean;
  transport_status:
    | "stopped"
    | "connecting"
    | "online"
    | "reconnecting"
    | "authorization_required";
  transport_error: {
    reason: "authorization" | "network" | "closed" | "service" | "unknown";
    occurred_at: number;
  } | null;
}

interface NodeBindings {
  quota: { used: number; limit: number; can_bind: boolean };
  nodes: { id: string; name: string; created_at: string }[];
}

export interface MobileLogin {
  request_id: string;
  url: string;
  expires_at: number;
}

export interface MobileLoginStatus {
  status: "created" | "claimed" | "approved" | "exchanged";
  verification_code: string | null;
  device_name: string | null;
  expires_at: number;
}

const base = "/remote-access/platform";
export const platformAccessApi = {
  status: () => request<PlatformConnection>(base),
  login: (name: string) =>
    request<PlatformConnection>(`${base}/login`, {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  logout: () => request(`${base}/logout`, { method: "POST", body: "{}" }),
  reconnect: () => request<void>(`${base}/reconnect`, { method: "POST" }),
  bind: () => request(`${base}/bind`, { method: "POST", body: "{}" }),
  nodes: () => request<NodeBindings>(`${base}/nodes`),
  nodeStatus: () => request<Record<string, boolean>>(`${base}/nodes/status`),
  revokeNode: (id: string) =>
    request<void>(`${base}/nodes/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  disconnect: () =>
    request<{ remote_cleanup_confirmed: boolean }>(base, { method: "DELETE" }),
  mobile: () =>
    request<MobileLogin>(`${base}/mobile`, { method: "POST", body: "{}" }),
  mobileStatus: (id: string) =>
    request<MobileLoginStatus>(`${base}/mobile/${encodeURIComponent(id)}`),
  approve: (id: string, verification_code: string) =>
    request(`${base}/mobile/${encodeURIComponent(id)}/approve`, {
      method: "POST",
      body: JSON.stringify({ verification_code }),
    }),
  cancel: (id: string) =>
    request(`${base}/mobile/${encodeURIComponent(id)}`, { method: "DELETE" }),
};
