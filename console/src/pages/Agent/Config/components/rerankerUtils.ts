import type { RerankerConfig } from "@/api/types/agent";

// Keep readiness aligned with the runtime reranker and connectivity probe.
export function isRerankerConfigured(config?: Partial<RerankerConfig>) {
  return Boolean(
    config?.enabled &&
      config?.base_url?.trim() &&
      config?.model_name?.trim() &&
      config?.api_key?.trim(),
  );
}

/**
 * Normalize a timeout to the same six-decimal, trailing-zero-stripped text
 * the backend uses (reranker_history.py::_canonical_timeout).
 */
function canonicalTimeout(timeout: unknown): string {
  const value = typeof timeout === "number" ? timeout : Number(timeout || 0);
  const text = Number.isFinite(value)
    ? value.toFixed(6).replace(/0+$/, "").replace(/\.$/, "")
    : "0";
  return text || "0";
}

/**
 * Stable in-memory identity for manual verdicts and service-scoped history.
 *
 * It is never sent to the server or hashed: history lookup is computed
 * server-side from the saved agent configuration, because `crypto.subtle`
 * is unavailable on a plain-HTTP console served from a non-loopback origin.
 */
export function getRerankerConfigKey(config?: Partial<RerankerConfig>): string {
  if (!config) return "";
  return JSON.stringify([
    config.base_url?.trim().replace(/\/+$/, "") || "",
    config.api_key || "",
    config.model_name?.trim() || "",
    canonicalTimeout(config.timeout),
  ]);
}
