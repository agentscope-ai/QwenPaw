const SESSION_MODEL_CHANGED_EVENT = "session-model-changed";

export interface SessionModelEventScope {
  agentId: string;
  sessionId: string;
  chatId?: string | null;
}

export function dispatchSessionModelChanged(
  scope?: SessionModelEventScope,
): void {
  window.dispatchEvent(
    scope
      ? new CustomEvent(SESSION_MODEL_CHANGED_EVENT, { detail: scope })
      : new Event(SESSION_MODEL_CHANGED_EVENT),
  );
}

export function isSessionModelChangedFor(
  event: Event,
  scope: SessionModelEventScope,
): boolean {
  if (!(event instanceof CustomEvent) || !event.detail) return true;

  const detail = event.detail as Partial<SessionModelEventScope>;
  return (
    detail.agentId === scope.agentId &&
    detail.sessionId === scope.sessionId &&
    (detail.chatId ?? null) === (scope.chatId ?? null)
  );
}

export function isMutatingModelSlashCommand(
  input: ReadonlyArray<Record<string, unknown>> | undefined,
): boolean {
  if (!Array.isArray(input) || input.length === 0) return false;
  const parts = input[input.length - 1]?.content;
  let text = "";
  if (typeof parts === "string") {
    text = parts;
  } else if (Array.isArray(parts)) {
    for (const part of parts) {
      if (
        part &&
        typeof part === "object" &&
        (part as { type?: unknown }).type === "text" &&
        typeof (part as { text?: unknown }).text === "string"
      ) {
        text = (part as { text: string }).text;
        break;
      }
    }
  }
  const trimmed = text.trim();
  if (!trimmed.toLowerCase().startsWith("/model ")) return false;
  const args = trimmed.slice(7).trim().toLowerCase();
  if (!args) return false;
  if (
    args === "list" ||
    args === "help" ||
    args === "-h" ||
    args === "--help" ||
    args === "info" ||
    args.startsWith("info ")
  ) {
    return false;
  }
  return true;
}
