import { ApiError, request } from "../../api/request";

export function hostedPlatformOrigin(origin: string): string | null {
  const match =
    /^https:\/\/[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.qwenpaw\.(platform\.agentscope\.io)$/.exec(
      origin,
    );
  return match ? `https://${match[1]}` : null;
}

const hostedOrigin = hostedPlatformOrigin(window.location.origin);
export const isHostedConsole = hostedOrigin !== null;

export interface PlatformConnection {
  status:
    | "not_connected"
    | "authorization_pending"
    | "connected"
    | "recovery_required";
  platform_url: string | null;
  node_id: string | null;
  deployment_id?: string;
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

async function access<T>(path: string, method = "GET", body?: object) {
  const options = { method, body: body && JSON.stringify(body) };
  if (!hostedOrigin) {
    return request<T>(`/remote-access/platform${path}`, options);
  }
  // Only the account host receives its HttpOnly grant, never a Runtime Bearer.
  const response = await fetch(`${hostedOrigin}/api/v1/qwenpaw/hosted${path}`, {
    ...options,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    credentials: "include",
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(30000),
  });
  if (!response.ok) {
    const expired = response.status === 401 && path.startsWith("/mobile/");
    throw new ApiError(
      expired ? 410 : response.status,
      response.statusText || `Platform request failed (${response.status})`,
    );
  }
  return ((await response.json()) as { data: T }).data;
}

async function status(): Promise<PlatformConnection> {
  if (!hostedOrigin) return access<PlatformConnection>("");
  const account = await access<{
    deployment_id: string;
    account_id: string;
    account_name: string;
  }>("/session");
  if (!account?.account_id || !account.deployment_id) {
    throw new ApiError(403, "Invalid Platform session");
  }
  return {
    ...account,
    platform_url: hostedOrigin,
    logged_in: true,
    status: "connected",
    node_id: null,
    authorization_url: null,
    transport_status: "stopped",
    transport_error: null,
  };
}

export const platformAccessApi = {
  status,
  login: (name: string) =>
    access<PlatformConnection>("/login", "POST", { name }),
  logout: () => access("/logout", "POST", {}),
  reconnect: () => access<void>("/reconnect", "POST"),
  bind: () => access("/bind", "POST", {}),
  nodes: () => access<NodeBindings>("/nodes"),
  nodeStatus: () => access<Record<string, boolean>>("/nodes/status"),
  revokeNode: (id: string) =>
    access<void>(`/nodes/${encodeURIComponent(id)}`, "DELETE"),
  disconnect: () => access<{ remote_cleanup_confirmed: boolean }>("", "DELETE"),
  mobile: () => access<MobileLogin>("/mobile", "POST", {}),
  mobileStatus: (id: string) =>
    access<MobileLoginStatus>(`/mobile/${encodeURIComponent(id)}`),
  approve: (id: string, verification_code: string) =>
    access(`/mobile/${encodeURIComponent(id)}/approve`, "POST", {
      verification_code,
    }),
  cancel: (id: string) => access(`/mobile/${encodeURIComponent(id)}`, "DELETE"),
};
