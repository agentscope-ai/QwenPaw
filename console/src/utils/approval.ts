import type { TFunction } from "i18next";

export const NATIVE_APPROVAL_MODES = {
  STRICT: "ask",
  EDITS: "workspace-ask",
  AUTO: "auto",
  SMART: null,
  JEV: null,
  OFF: "full-access",
} as const;
export type ToolExecutionLevel = keyof typeof NATIVE_APPROVAL_MODES;

export function nativeApprovalName(t: TFunction, level: ToolExecutionLevel) {
  const mode = NATIVE_APPROVAL_MODES[level];
  if (mode) return t(`harnessSettings.permissions.${mode}.name`);
  return t(`agentConfig.toolExecutionLevel.${level.toLowerCase()}`, level);
}

export const LEVELS: readonly ToolExecutionLevel[] = [
  "STRICT",
  "EDITS",
  "AUTO",
  "SMART",
  "JEV",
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
