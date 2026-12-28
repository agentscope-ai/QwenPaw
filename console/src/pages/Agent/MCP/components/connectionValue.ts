export function readConnection(json: string): Record<string, unknown> | null {
  try {
    const value = JSON.parse(json);
    return value && typeof value === "object" && !Array.isArray(value)
      ? value
      : null;
  } catch {
    return null;
  }
}

export function connectionError(
  config: Record<string, unknown> | null,
): string | null {
  if (!config) return "skills.configInvalidJson";
  if (typeof config.name !== "string" || !config.name.trim())
    return "mcp.form.nameRequired";
  const local = config.transport === "stdio";
  const endpoint = local ? config.command : config.url;
  if (typeof endpoint !== "string" || !endpoint.trim())
    return local ? "mcp.form.commandRequired" : "mcp.form.urlRequired";
  return null;
}

// MCPClientUpdateRequest accepts JSON booleans, 0/1 and these strings.
// Missing/null is a partial update. Reject invalid input without coercing it.
export function enabledEdit(value: unknown, saved: boolean | undefined) {
  if (value == null) return undefined;
  const raw = typeof value === "string" ? value.toLowerCase() : value;
  let enabled: boolean;
  if (
    raw === true ||
    raw === 1 ||
    (typeof raw === "string" &&
      ["1", "true", "on", "yes", "y", "t"].includes(raw))
  )
    enabled = true;
  else if (
    raw === false ||
    raw === 0 ||
    (typeof raw === "string" &&
      ["0", "false", "off", "no", "n", "f"].includes(raw))
  )
    enabled = false;
  else return null;
  return enabled === saved ? undefined : enabled;
}

// Local to one editing session. A valid omission (including null) breaks
// continuity with the sent field without resolving the server-side intent.
export type EnabledDraft = {
  current: boolean | undefined;
  lastSent?: boolean;
  detached?: boolean;
};

export function observeEnabled(draft: EnabledDraft, value: unknown) {
  const next = enabledEdit(value, undefined);
  if (next !== null && next !== draft.lastSent) draft.lastSent = undefined;
}
