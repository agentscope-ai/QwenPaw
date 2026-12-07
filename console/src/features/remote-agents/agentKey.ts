/**
 * A remote agent is selected under a composite key that combines the stable
 * service identity with the agent's original ID. Local IDs never contain ":",
 * so existing selections, history keys and links stay local.
 */
const PREFIX = "remote:";

export interface RemoteAgentRef {
  serviceId: string;
  agentId: string;
}

export function remoteAgentKey(serviceId: string, agentId: string): string {
  return `${PREFIX}${serviceId}:${agentId}`;
}

export function parseRemoteAgentKey(key: unknown): RemoteAgentRef | null {
  if (typeof key !== "string" || !key.startsWith(PREFIX)) return null;
  const rest = key.slice(PREFIX.length);
  const split = rest.lastIndexOf(":");
  if (split <= 0 || split === rest.length - 1) return null;
  return { serviceId: rest.slice(0, split), agentId: rest.slice(split + 1) };
}

export function isRemoteAgentKey(key: string | null | undefined): boolean {
  return parseRemoteAgentKey(key) !== null;
}

/** Operations forwarded to the remote service (mirrors the backend list). */
const REMOTE_ROUTES: Array<[ReadonlySet<string>, RegExp]> = [
  [new Set(["GET", "POST", "PUT", "DELETE"]), /^\/chats(\/[^?#]*)?$/],
  [new Set(["POST"]), /^\/console\/chat$/],
  [new Set(["POST"]), /^\/console\/chat\/stop$/],
  [new Set(["POST"]), /^\/console\/upload$/],
  [new Set(["GET", "HEAD"]), /^\/files\/preview\/.+$/],
];

export function isRemoteRoute(method: string, path: string): boolean {
  const bare = path.split(/[?#]/, 1)[0];
  const upper = method.toUpperCase();
  return REMOTE_ROUTES.some(
    ([methods, pattern]) => methods.has(upper) && pattern.test(bare),
  );
}

/** Local path of the backend's forwarding entry for one remote service. */
export function remoteProxyPath(serviceId: string, path: string): string {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return `/remote-agents/services/${encodeURIComponent(
    serviceId,
  )}/proxy${normalized}`;
}

/** Context keys that name paths on this machine, meaningless remotely. */
const LOCAL_ONLY_CONTEXT = ["session_project_dirs", "session_project_dir"];

/**
 * A chat turn for a remote agent: its `request_context.agent_id` must be the
 * agent's original ID on that service (the request builders use the
 * composite selection key), and local project directories stay here.
 */
export function remoteChatBody<T>(path: string, body: T, agentId: string): T {
  if (path.split(/[?#]/, 1)[0] !== "/console/chat") return body;
  if (typeof body !== "string") return body;
  let payload: unknown;
  try {
    payload = JSON.parse(body);
  } catch {
    return body;
  }
  if (!payload || typeof payload !== "object") return body;
  const context = (payload as { request_context?: unknown }).request_context;
  if (!context || typeof context !== "object") return body;
  const next: Record<string, unknown> = { ...context };
  for (const key of LOCAL_ONLY_CONTEXT) delete next[key];
  if ("agent_id" in next) next.agent_id = agentId;
  return JSON.stringify({ ...payload, request_context: next }) as T;
}

/** A forwarded call found its remote service unavailable. */
export const REMOTE_SERVICE_ERROR_EVENT = "qwenpaw:remote-service-error";

export interface RemoteServiceErrorDetail {
  serviceId: string;
  code: string;
  message?: string;
}

/** Remote service failures the forwarding entry reports, by HTTP status. */
const REMOTE_FAILURE_STATUSES = new Set([404, 424, 502]);

/**
 * Let the Console show why a remote agent is blocked without polling: the
 * forwarding entry answers with a stable code when SSH, the remote service
 * or its sign-in is unavailable.
 */
export function noteRemoteResponse(
  serviceId: string | undefined,
  response: Response,
): void {
  if (!serviceId || !REMOTE_FAILURE_STATUSES.has(response.status)) return;
  if (typeof window === "undefined" || typeof response.clone !== "function")
    return;
  void response
    .clone()
    .json()
    .then((body: { code?: unknown; detail?: unknown }) => {
      if (typeof body?.code !== "string") return;
      window.dispatchEvent(
        new CustomEvent<RemoteServiceErrorDetail>(REMOTE_SERVICE_ERROR_EVENT, {
          detail: {
            serviceId,
            code: body.code,
            message: typeof body.detail === "string" ? body.detail : undefined,
          },
        }),
      );
    })
    .catch(() => undefined);
}
