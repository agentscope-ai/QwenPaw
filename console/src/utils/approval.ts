export type ToolExecutionLevel = "STRICT" | "SMART" | "JEV" | "AUTO" | "OFF";

export const LEVELS: readonly ToolExecutionLevel[] = [
  "STRICT",
  "SMART",
  "JEV",
  "AUTO",
  "OFF",
];

export function approvalStorageKey(sessionId: string): string {
  return `approval_level-${sessionId}`;
}

export function savedApprovalLevel(sessionId: string) {
  const saved = localStorage.getItem(approvalStorageKey(sessionId));
  return LEVELS.find((level) => level === saved) ?? null;
}

export function normalizeLevel(raw: string | undefined): ToolExecutionLevel {
  const upper = (raw || "AUTO").toUpperCase();
  return LEVELS.includes(upper as ToolExecutionLevel)
    ? (upper as ToolExecutionLevel)
    : "AUTO";
}
