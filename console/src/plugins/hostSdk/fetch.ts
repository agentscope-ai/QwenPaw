/**
 * hostSdk/fetch.ts — auth-aware fetch wrapper for plugins.
 *
 * Reuses `buildAuthHeaders()` which already injects `Authorization`
 * and `X-Agent-Id` from the agent store. Plugin callers pass an API path
 * (e.g. "/console/chat") and get back a normal Response.
 */
import { getApiUrl } from "../../api/config";
import { buildAuthHeaders } from "../../api/authHeaders";
import { getApprovalRequestOwner } from "./approvalRequest";

export async function hostFetch(
  path: string,
  init?: RequestInit,
): Promise<Response> {
  const owner = getApprovalRequestOwner(init);
  if (owner) {
    const headers = new Headers(buildAuthHeaders());
    new Headers(init?.headers).forEach((value, key) => headers.set(key, value));
    headers.set("X-Agent-Id", owner.agentId);
    return owner.execute((signal) =>
      fetch(getApiUrl(path), {
        ...init,
        headers,
        signal: init?.signal ? AbortSignal.any([signal, init.signal]) : signal,
      }),
    );
  }
  const headers: Record<string, string> = {
    ...buildAuthHeaders(),
    ...((init?.headers as Record<string, string>) ?? {}),
  };
  return fetch(getApiUrl(path), { ...init, headers });
}
