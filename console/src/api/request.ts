import { isTauri } from "@tauri-apps/api/core";
import { getApiUrl, clearAuthToken } from "./config";
import { buildAuthHeaders } from "./authHeaders";
import { getLoginHref, isLoginPath } from "../utils/navigationMode";
import { isPlatformWebApp } from "../features/platform-web/client";

export class ApiError extends Error {
  readonly status: number;

  // An HTTP status alone cannot certify rollback of a non-idempotent write.
  declare readonly bodyUnavailable?: true;

  constructor(status: number, message: string, bodyUnavailable = false) {
    super(message);
    this.status = status;
    if (bodyUnavailable) this.bodyUnavailable = true;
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

const startupReads = new Set([
  "/chats",
  "/chats/groups",
  "/chats/thinking-default",
  "/workspace/project-directory",
  "/workspace/project-directory/dirs",
]);

async function waitForDesktopAgent(
  agentId: string,
  signal?: AbortSignal | null,
) {
  // The agent controller already polls the backend. Share its status and
  // keep the first request immediate so it can start a lazy workspace.
  const { useAgentStore, getLastAgentRefresh } = await import(
    "../stores/agentStore"
  );
  if (useAgentStore.getState().selectedAgent !== agentId) return false;
  // The persisted list may still say "running" from the previous process.
  // refreshAgents shares the in-flight status request across all callers.
  const deadline = Date.now() + 180_000;
  const initialVersion = getLastAgentRefresh().version;
  let lastVersion = initialVersion;
  let nextRefresh = 0;
  while (Date.now() < deadline) {
    const { selectedAgent, refreshAgents } = useAgentStore.getState();
    if (selectedAgent !== agentId) return false;
    const { version, agents } = getLastAgentRefresh();
    if (version !== initialVersion) {
      const status = agents.find((agent) => agent.id === agentId)
        ?.startup_status;
      if (status !== "pending" && status !== "starting") {
        return status === "running";
      }
    }
    // Recover even if the first list request failed before polling began.
    if (Date.now() >= nextRefresh) {
      if (lastVersion === version) void refreshAgents().catch(() => {});
      lastVersion = version;
      nextRefresh = Date.now() + 5000;
    }
    await waitForRetry(1000, signal);
  }
  return false;
}

export async function request<T = unknown>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  let url = getApiUrl(path);
  const method = options.method || "GET";
  const headers = buildHeaders(method, options.headers);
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

  let attempts = retries + 1;
  for (let attempt = 0; attempt < attempts; attempt++) {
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
        headers,
        signal: controller.signal,
      });

      if (!response.ok) {
        if (response.status === 401) {
          if (isPlatformWebApp) throw new ApiError(401, "Not authenticated");
          clearAuthToken();
          if (!isLoginPath(window.location.pathname)) {
            window.location.href = getLoginHref(window.location);
          }
          throw new ApiError(401, "Not authenticated");
        }

        const text = await response.text().catch(() => "");
        const contentType = response.headers.get("content-type") || "";
        const errorMessage = getErrorMessageFromBody(text, contentType);

        // Preserve raw body for parseErrorDetail() to extract structured fields
        const finalMessage = errorMessage
          ? `${errorMessage} - ${text}`
          : `Request failed: ${response.status} ${response.statusText}`;

        throw new ApiError(response.status, finalMessage, !text.trim());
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

      if (
        attempt === 0 &&
        options.retries === undefined &&
        options.timeout === undefined &&
        method === "GET" &&
        startupReads.has(path.split("?")[0]) &&
        (timedOut || isRetryableNetworkError(error)) &&
        isTauri() &&
        (await waitForDesktopAgent(
          headers.get("X-Agent-Id") || "default",
          callerSignal,
        ))
      ) {
        // A desktop reconnect can publish a different backend port.
        url = getApiUrl(path);
        attempts++;
        continue;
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
