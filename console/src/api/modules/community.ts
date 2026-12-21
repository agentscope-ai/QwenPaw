import { request } from "../request";
import type { InstallationOrigin } from "../types/community";

export interface CommunityConnectionStatus {
  status:
    | "not_configured"
    | "disconnected"
    | "authorizing"
    | "connected"
    | "expired"
    | "unsupported_remote";
  account?: { id: string; display_name: string; avatar_url?: string };
  message_types?: string[];
  sync_enabled: boolean;
  messages_enabled: boolean;
  last_success_at?: number | null;
  last_error?: string | null;
  authorization?: {
    flow_id: string;
    authorize_url: string;
    expires_at: number;
  };
  configured?: boolean;
  local_login_supported?: boolean;
  connection_available?: boolean;
  password_login_supported?: boolean;
  saved_account?: string;
  password_saved?: boolean;
  credential_state?:
    | "active"
    | "paused"
    | "rejected"
    | "cleared"
    | "unreadable";
  managed_by_platform?: boolean;
  platform_url?: string | null;
}

const connectionPath = "/community/connection";
export const communityConnectionApi = {
  connectPassword: (account: string, password: string) =>
    request(`${connectionPath}/password`, {
      method: "POST",
      body: JSON.stringify({ account, password }),
    }),
  connectPlatform: (session: {
    access_token: string;
    refresh_token: string;
    expires_in: number;
    platform_url: string;
  }) =>
    request(`${connectionPath}/platform`, {
      method: "POST",
      body: JSON.stringify(session),
    }),
  clearPassword: () =>
    request(`${connectionPath}/password`, { method: "DELETE" }),
  status: (signal?: AbortSignal) =>
    request<CommunityConnectionStatus>(connectionPath, { signal }),
  start: () =>
    request<{ flow_id: string; authorize_url: string; expires_at: number }>(
      `${connectionPath}/start`,
      { method: "POST" },
    ),
  cancel: (flowId: string) =>
    request(`${connectionPath}/authorization/${encodeURIComponent(flowId)}`, {
      method: "DELETE",
    }),
  disconnect: () => request(connectionPath, { method: "DELETE" }),
  setSync: (enabled: boolean) =>
    request(`${connectionPath}/sync`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    }),
  setMessageTypes: (message_types: string[]) =>
    request(`${connectionPath}/sync`, {
      method: "PATCH",
      body: JSON.stringify({ message_types }),
    }),
  sync: () => request(`${connectionPath}/sync`, { method: "POST" }),
};

export function resolveCommunityFeedbackLink(
  origin: InstallationOrigin,
  signal?: AbortSignal,
): Promise<{ url: string }> {
  return request("/community/feedback-link", {
    method: "POST",
    body: JSON.stringify({ origin }),
    signal,
  });
}
