import type { TFunction } from "i18next";

/** Stable error codes from the remote agents API, if present. */
export function remoteErrorCode(value: unknown): string | null {
  if (value && typeof value === "object" && "code" in value) {
    const code = (value as { code?: unknown }).code;
    if (typeof code === "string") return code;
  }
  const message = value instanceof Error ? value.message : String(value ?? "");
  const match = /"code"\s*:\s*"([a-z_]+)"/.exec(message);
  return match ? match[1] : null;
}

/** Localized explanation for a failed remote agent operation. */
export function remoteErrorText(value: unknown, t: TFunction): string {
  const code = remoteErrorCode(value);
  if (code?.startsWith("remote_agents_")) return t("remoteAgents.unavailable");
  if (code) {
    const key = `remoteAgents.errors.${code}`;
    const text = t(key);
    if (text !== key) return text;
  }
  if (value && typeof value === "object" && "message" in value) {
    const message = (value as { message?: unknown }).message;
    if (typeof message === "string" && message) return message;
  }
  if (code) return code;
  return value instanceof Error ? value.message : String(value ?? "");
}
