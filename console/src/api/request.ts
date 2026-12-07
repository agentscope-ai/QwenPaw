import { getApiUrl, clearAuthToken } from "./config";
import { buildAuthHeaders } from "./authHeaders";
import { getLoginHref, isLoginPath } from "../utils/navigationMode";
import { isPlatformWebApp } from "../features/platform-web/client";
import {
  isRemoteRoute,
  noteRemoteResponse,
  parseRemoteAgentKey,
  remoteChatBody,
  remoteProxyPath,
} from "../features/remote-agents/agentKey";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = "ApiError";
  }
}

function getErrorMessageFromBody(
  text: string,
  contentType: string,
): string | null {
  if (!text) {
    return null;
  }

  if (!contentType.includes("application/json")) {
    return text;
  }

  try {
    const payload = JSON.parse(text) as {
      detail?: unknown;
      message?: unknown;
      error?: unknown;
    };

    if (typeof payload.detail === "string" && payload.detail) {
      return payload.detail;
    }
    if (typeof payload.message === "string" && payload.message) {
      return payload.message;
    }
    if (typeof payload.error === "string" && payload.error) {
      return payload.error;
    }
  } catch {
    return text;
  }

  return text;
}

function buildHeaders(method?: string, extra?: HeadersInit): Headers {
  // Normalize extra to a Headers instance for consistent handling
  const headers = extra instanceof Headers ? extra : new Headers(extra);

  // Only add Content-Type for methods that typically have a body
  if (method && ["POST", "PUT", "PATCH"].includes(method.toUpperCase())) {
    // Don't override if caller explicitly set Content-Type
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
  }

  for (const [key, value] of Object.entries(buildAuthHeaders())) {
    if (!headers.has(key)) {
      headers.set(key, value);
    }
  }

  return headers;
}

/**
 * Bind one call to the service that owns its agent. For a remote agent key,
 * supported operations go through this backend's forwarding entry with the
 * remote agent's original ID; everything else stays on the local backend.
 */
export function resolveApiRequest<B>(
  path: string,
  method: string,
  headers: Headers,
  body?: B,
): { url: string; body: B | undefined; serviceId?: string } {
  const remote = parseRemoteAgentKey(headers.get("X-Agent-Id"));
  if (remote && isRemoteRoute(method, path)) {
    headers.set("X-Agent-Id", remote.agentId);
    return {
      url: getApiUrl(remoteProxyPath(remote.serviceId, path)),
      body: remoteChatBody(path, body, remote.agentId),
      serviceId: remote.serviceId,
    };
  }
  return { url: getApiUrl(path), body };
}

/** fetch() for API paths that need a raw Response, e.g. streaming chat. */
export function apiFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const method = init.method || "GET";
  const headers = new Headers(init.headers);
  for (const [key, value] of Object.entries(buildAuthHeaders())) {
    if (!headers.has(key)) headers.set(key, value);
  }
  const { url, body, serviceId } = resolveApiRequest(
    path,
    method,
    headers,
    init.body,
  );
  return fetch(url, { ...init, headers, body }).then((response) => {
    noteRemoteResponse(serviceId, response);
    return response;
  });
}

export interface RequestOptions extends RequestInit {
  /** Request timeout in milliseconds. Defaults to 30000 (30 seconds). */
  timeout?: number;
  /** Number of retry attempts on timeout. Defaults to 0 (no retry). */
  retries?: number;
  /** Delay between retries in milliseconds. Defaults to 1000 (1 second). */
  retryDelay?: number;
}

const DEFAULT_TIMEOUT_MS = 30000;
const DEFAULT_RETRIES = 0;
const DEFAULT_RETRY_DELAY_MS = 1000;

function isRetryableNetworkError(error: unknown): boolean {
  return error instanceof TypeError;
}

function waitForRetry(
  delay: number,
  signal?: AbortSignal | null,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      reject(new DOMException("The operation was aborted", "AbortError"));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, delay);
    signal?.addEventListener("abort", onAbort, { once: true });
    if (signal?.aborted) onAbort();
  });
}

export async function request<T = unknown>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const method = options.method || "GET";
  const headers = buildHeaders(method, options.headers);
  const { url, body, serviceId } = resolveApiRequest(
    path,
    method,
    headers,
    options.body,
  );
  const {
    timeout = DEFAULT_TIMEOUT_MS,
    retries = DEFAULT_RETRIES,
    retryDelay = DEFAULT_RETRY_DELAY_MS,
    signal: callerSignal,
    ...fetchOptions
  } = options;

  // Early exit: caller's signal already aborted before we even start
  if (callerSignal?.aborted) {
    throw new DOMException("The operation was aborted", "AbortError");
  }

  let lastError: Error | null = null;

  for (let attempt = 0; attempt <= retries; attempt++) {
    if (callerSignal?.aborted) {
      throw new DOMException("The operation was aborted", "AbortError");
    }
    // Create AbortController for timeout handling
    const controller = new AbortController();
    let timedOut = false;
    const timeoutId = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeout);

    // Wire caller's signal to our controller so external abort also works
    let onCallerAbort: (() => void) | undefined;
    if (callerSignal) {
      if (callerSignal.aborted) {
        controller.abort();
      } else {
        onCallerAbort = () => controller.abort();
        callerSignal.addEventListener("abort", onCallerAbort, { once: true });
      }
    }

    try {
      const response = await fetch(url, {
        ...fetchOptions,
        ...(body === undefined ? {} : { body }),
        headers,
        signal: controller.signal,
      });
      noteRemoteResponse(serviceId, response);

      if (!response.ok) {
        if (response.status === 401) {
          if (isPlatformWebApp) throw new Error("Not authenticated");
          clearAuthToken();
          if (!isLoginPath(window.location.pathname)) {
            window.location.href = getLoginHref(window.location);
          }
          throw new Error("Not authenticated");
        }

        const text = await response.text().catch(() => "");
        const contentType = response.headers.get("content-type") || "";
        const errorMessage = getErrorMessageFromBody(text, contentType);

        // Preserve raw body for parseErrorDetail() to extract structured fields
        const finalMessage = errorMessage
          ? `${errorMessage} - ${text}`
          : `Request failed: ${response.status} ${response.statusText}`;

        throw new ApiError(response.status, finalMessage);
      }

      if (response.status === 204) {
        return undefined as T;
      }

      const contentType = response.headers.get("content-type") || "";
      if (!contentType.includes("application/json")) {
        return (await response.text()) as unknown as T;
      }

      return (await response.json()) as T;
    } catch (error) {
      if (callerSignal?.aborted) {
        throw new DOMException("The operation was aborted", "AbortError");
      }
      if (
        error instanceof DOMException &&
        error.name === "AbortError" &&
        !timedOut
      ) {
        // External abort (caller cancelled): do not retry, rethrow as-is
        throw error;
      }

      if (error instanceof DOMException && error.name === "AbortError") {
        // Timeout-triggered abort
        lastError = new Error(
          `Request timeout after ${timeout}ms: ${method} ${path}`,
        );

        // Retry if we have attempts remaining
        if (attempt < retries) {
          await waitForRetry(retryDelay, callerSignal);
          continue;
        }
      } else if (isRetryableNetworkError(error) && attempt < retries) {
        await waitForRetry(retryDelay, callerSignal);
        continue;
      } else {
        throw error;
      }
    } finally {
      clearTimeout(timeoutId);
      if (onCallerAbort && callerSignal) {
        callerSignal.removeEventListener("abort", onCallerAbort);
      }
    }
  }

  // All retries exhausted
  throw lastError;
}
