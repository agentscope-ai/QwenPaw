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

type MessageInputItem = {
  content?: unknown;
};

function extractLastMessageText(
  input: ReadonlyArray<MessageInputItem> | undefined,
): string {
  if (!Array.isArray(input) || input.length === 0) return "";
  const parts = input[input.length - 1]?.content;
  if (typeof parts === "string") {
    return parts;
  }
  if (Array.isArray(parts)) {
    for (const part of parts) {
      if (
        part &&
        typeof part === "object" &&
        (part as { type?: unknown }).type === "text" &&
        typeof (part as { text?: unknown }).text === "string"
      ) {
        return (part as { text: string }).text;
      }
    }
  }
  return "";
}

export function isModelSlashCommand(
  input: ReadonlyArray<MessageInputItem> | undefined,
): boolean {
  const trimmed = extractLastMessageText(input).trim();
  return /^\/model(?:\s|$)/i.test(trimmed);
}

export function isMutatingModelSlashCommand(
  input: ReadonlyArray<MessageInputItem> | undefined,
): boolean {
  const trimmed = extractLastMessageText(input).trim();
  if (!/^\/model\s+/i.test(trimmed)) return false;
  const args = trimmed.slice(6).trim().toLowerCase();
  if (!args) return false;
  if (
    args === "list" ||
    args === "help" ||
    args === "-h" ||
    args === "--help" ||
    /^info(?:\s|$)/.test(args)
  ) {
    return false;
  }
  return true;
}
