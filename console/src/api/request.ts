import { getApiAuthMode, getApiToken, getApiUrl } from "./config";
import { buildAuthHeaders } from "./authHeaders";
import {
  clearAccessSession,
  getAccessSessionGeneration,
  refreshAccessSession,
} from "./authSession";
import { getLoginHref, isLoginPath } from "../utils/navigationMode";
import {
  errorDetailMessage,
  interactionErrorText,
} from "../utils/interactionText";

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

function buildHeaders(
  method?: string,
  extra?: HeadersInit,
  body?: BodyInit | null,
  includeAgentContext = true,
): Headers {
  // Normalize extra to a Headers instance for consistent handling
  const headers = new Headers(extra);
  // Multi-user credentials belong to the current identity, never the caller's
  // captured options (including after that identity has been cleared).
  if (getApiAuthMode() === "multi_user") headers.delete("Authorization");

  // Only add Content-Type for methods that typically have a body
  if (
    method &&
    ["POST", "PUT", "PATCH"].includes(method.toUpperCase()) &&
    !(body instanceof FormData)
  ) {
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
  if (!includeAgentContext) {
    headers.delete("X-Agent-Id");
    headers.delete("X-Agent-Governance");
  }

  return headers;
}

export interface RequestOptions extends RequestInit {
  /** User-owned resources can opt out of workspace scope. */
  includeAgentContext?: boolean;
  /** Decode an authenticated response inside the same cancellation scope. */
  readResponse?: (response: Response) => Promise<unknown>;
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

export class ApiRequestError extends Error {
  readonly status: number;
  readonly rawMessage: string;
  readonly detail: unknown;
  constructor(message: string, status: number, detail?: unknown) {
    super(interactionErrorText(message, status));
    this.status = status;
    this.rawMessage = message;
    this.detail = detail;
    this.name = "ApiRequestError";
  }
}

export async function request<T = unknown>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const url = getApiUrl(path);
  const method = options.method || "GET";
  const {
    timeout = DEFAULT_TIMEOUT_MS,
    retries = DEFAULT_RETRIES,
    retryDelay = DEFAULT_RETRY_DELAY_MS,
    signal: callerSignal,
    readResponse,
    includeAgentContext,
    ...fetchOptions
  } = options;

  // Early exit: caller's signal already aborted before we even start
  if (callerSignal?.aborted) {
    throw new DOMException("The operation was aborted", "AbortError");
  }

  const sessionGeneration = getAccessSessionGeneration();
  const authMode = getApiAuthMode();
  const assertAuthenticationCurrent = () => {
    if (
      sessionGeneration !== getAccessSessionGeneration() ||
      authMode !== getApiAuthMode() ||
      callerSignal?.aborted
    ) {
      throw new DOMException("Authentication context changed", "AbortError");
    }
  };

  let lastError: Error | null = null;
  let authRetried = false;
  let tokenRetries = 0;
  let sessionRejected = false;

  for (let attempt = 0; attempt <= retries; attempt++) {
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
      let response: Response;
      while (true) {
        assertAuthenticationCurrent();
        if (controller.signal.aborted) {
          throw new DOMException("The operation was aborted", "AbortError");
        }
        const headers = buildHeaders(
          method,
          options.headers,
          fetchOptions.body,
          includeAgentContext,
        );
        const attemptedToken =
          headers.get("Authorization")?.replace(/^Bearer /, "") ?? "";
        response = await fetch(url, {
          ...fetchOptions,
          headers,
          signal: controller.signal,
        });
        if (controller.signal.aborted) {
          throw new DOMException("The operation was aborted", "AbortError");
        }
        assertAuthenticationCurrent();
        if (response.status !== 401 || getApiAuthMode() !== "multi_user") {
          break;
        }
        // A late 401 for a rotated token says nothing about the new session.
        if (getApiToken() && attemptedToken !== getApiToken()) {
          if (tokenRetries++ >= 2)
            throw new ApiRequestError(
              "Session renewed; retry the request",
              503,
            );
          continue;
        }
        if (authRetried) break;
        authRetried = true;
        const refreshed = await refreshAccessSession(attemptedToken);
        assertAuthenticationCurrent();
        if (controller.signal.aborted)
          throw new DOMException("The operation was aborted", "AbortError");
        if (!refreshed) {
          sessionRejected = true;
          break;
        }
      }

      if (!response.ok) {
        if (response.status === 401) {
          assertAuthenticationCurrent();
          // Only a rejected refresh (or legacy authentication) proves logout.
          if (sessionRejected || authMode !== "multi_user") {
            clearAccessSession();
            if (!isLoginPath(window.location.pathname)) {
              window.location.href = getLoginHref(window.location);
            }
          }
          throw new ApiRequestError("Not authenticated", 401);
        }

        const text = await response.text().catch(() => "");
        const contentType = response.headers.get("content-type") || "";
        const errorMessage = getErrorMessageFromBody(text, contentType);

        let detail: unknown;
        try {
          const payload = JSON.parse(text);
          detail = payload.detail ?? payload;
        } catch {
          /* Non-JSON diagnostics stay in rawMessage. */
        }
        const finalMessage = errorDetailMessage(
          detail,
          errorMessage ||
            `Request failed: ${response.status} ${response.statusText}`,
        );
        const error = new ApiRequestError(
          finalMessage,
          response.status,
          detail,
        );
        throw error;
      }

      if (readResponse) {
        const value = await readResponse(response);
        assertAuthenticationCurrent();
        return value as T;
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
          await new Promise((resolve) => setTimeout(resolve, retryDelay));
          continue;
        }
      } else {
        // Non-timeout errors should not retry
        if (error instanceof Error && !(error instanceof ApiRequestError)) {
          throw new ApiRequestError(error.message, 0);
        }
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
