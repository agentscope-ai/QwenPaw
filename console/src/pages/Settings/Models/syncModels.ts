import api from "@/api";

// Retry and the model manager can overlap while the user changes views.
const pending = new Map<string, ReturnType<typeof api.discoverModels>>();

export function syncModels(providerId: string) {
  const active = pending.get(providerId);
  if (active) return active;
  const request = api
    .discoverModels(providerId, undefined, true)
    .finally(() => pending.delete(providerId));
  pending.set(providerId, request);
  return request;
}
