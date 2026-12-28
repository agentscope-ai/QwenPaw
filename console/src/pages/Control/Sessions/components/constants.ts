import type { ChatSpec } from "../../../../api/types";

export interface Session extends ChatSpec {
  name?: string;
}

/**
 * Normalize ISO timestamp to ensure UTC timezone is always recognized.
 * Timestamps without timezone suffix (e.g. from datetime.utcnow()) are
 * treated as local time by browsers, causing incorrect display. Appending
 * 'Z' forces UTC interpretation, consistent with timezone-aware timestamps.
 */
export const normalizeTimestamp = (timestamp: string): string => {
  if (/[Z+-]\d{2}:?\d{2}$/.test(timestamp) || timestamp.endsWith("Z")) {
    return timestamp;
  }
  return timestamp + "Z";
};

export const formatTime = (timestamp: string | number | null): string => {
  if (timestamp === null || timestamp === undefined) return "—";
  const normalized =
    typeof timestamp === "string" ? normalizeTimestamp(timestamp) : timestamp;
  const date = new Date(normalized);
  return date.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
};

export type SortKey = "archived_at" | "updated_at" | "created_at";
export type Ordering = { field: SortKey; descending: boolean };
export type Scope = { user: string; channel: string };
export type Operation = "delete" | "archive" | "restore";
export type Decision = { operation: Operation; ids: string[]; batch: boolean };

export function sessionHints(rows: Session[]) {
  const identities = new Set<string>(),
    repeated = new Set<string>();
  const identity = (row: Session) =>
    JSON.stringify([row.name, row.user_id, row.session_id]);
  const names = new Map<string, Map<string, number>>();
  for (const row of rows) {
    if (!row.name) continue;
    const key = identity(row);
    if (identities.has(key)) repeated.add(key);
    identities.add(key);
    const users = names.get(row.name) ?? new Map<string, number>();
    users.set(row.user_id, (users.get(row.user_id) ?? 0) + 1);
    names.set(row.name, users);
  }
  const hints = new Map<string, string>();
  for (const row of rows) {
    const users = row.name ? names.get(row.name) : undefined;
    if (!users) continue;
    if ((users.get(row.user_id) ?? 0) > 1)
      hints.set(
        row.id,
        [
          row.user_id,
          row.session_id,
          repeated.has(identity(row)) ? row.id : null,
        ]
          .filter(Boolean)
          .join(" · "),
      );
    else if (users.size > 1)
      hints.set(row.id, row.user_id || row.session_id || row.id);
  }
  return hints;
}

export function sessionResults(
  rows: Session[],
  title: string,
  scope: Scope,
  order: Ordering,
) {
  const query = title.toLowerCase(),
    user = scope.user.toLowerCase();
  const time = (row: Session) => {
    const value = row[order.field];
    return value ? Date.parse(normalizeTimestamp(value)) || 0 : 0;
  };
  return rows
    .filter(
      (row) =>
        (!query || row.name?.toLowerCase().includes(query)) &&
        (!user || row.user_id?.toLowerCase().includes(user)) &&
        (!scope.channel || scope.channel === row.channel),
    )
    .sort((a, b) => (time(a) - time(b)) * (order.descending ? -1 : 1));
}
