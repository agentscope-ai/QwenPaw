import { getApiBaseUrl } from "../api/config";
import { authApi } from "../api/modules/auth";
import { hubApi } from "../api/modules/hub";

export async function operationScope(agent: string) {
  const status = await authApi.getStatus();
  const user =
    status.mode === "hub"
      ? (await hubApi.me()).user_id
      : status.enabled
      ? (await authApi.getCurrentUser()).username
      : null;
  if ((status.enabled || status.mode === "hub") && !user)
    throw new Error("Missing execution identity");
  const url = new URL(getApiBaseUrl() || "/", location.origin);
  return JSON.stringify([
    url.origin,
    url.pathname,
    status.mode ?? "local",
    user,
    agent,
  ]);
}
