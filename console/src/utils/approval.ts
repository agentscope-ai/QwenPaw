import type { TFunction } from "i18next";

export type ToolExecutionLevel = (typeof LEVELS)[number];

export function nativeApprovalName(t: TFunction, level: ToolExecutionLevel) {
  return t(`agentConfig.toolExecutionLevel.${level.toLowerCase()}`, level);
}

export const LEVELS = ["STRICT", "SMART", "JEV", "AUTO", "OFF"] as const;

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
