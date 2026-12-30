import { historyTurnState } from "./history";
import type { ConversationRow } from "./conversationRows";

/** Preserve explicit offsets; legacy unzoned metadata follows browser local time. */
export function messageTimestamp(value: unknown): string | undefined {
  if (
    typeof value !== "string" ||
    !/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$/.test(
      value,
    )
  )
    return;
  const [year, month, day, hour, minute, second] = value
    .match(/\d+/g)!
    .slice(0, 6)
    .map(Number);
  if (
    month < 1 ||
    month > 12 ||
    day < 1 ||
    day > new Date(Date.UTC(year, month, 0)).getUTCDate() ||
    hour > 23 ||
    minute > 59 ||
    second > 59
  )
    return;
  const date = new Date(value.replace(" ", "T"));
  return Number.isFinite(date.getTime()) ? date.toISOString() : undefined;
}

/** Wall-clock labels are independent of execution duration and local timers. */
export function conversationMessageTime(
  row: ConversationRow,
  completedByRecord: Readonly<Record<string, string>> = {},
): string | undefined {
  const completed: string[] = [];
  const recorded: string[] = [];
  for (const record of row.records) {
    const metadata = record.message.metadata as
      | Record<string, unknown>
      | undefined;
    const timestamp = messageTimestamp(metadata?.timestamp);
    if (timestamp) recorded.push(timestamp);
    if (row.kind === "request") continue;
    const state = historyTurnState(record.message);
    const terminal = ["completed", "failed", "canceled", "cancelled"].includes(
      String(state?.status),
    );
    const finish =
      (terminal ? messageTimestamp(state?.finished_at) : undefined) ??
      messageTimestamp(completedByRecord[record.key]) ??
      messageTimestamp(metadata?.finished_at);
    if (finish) completed.push(finish);
  }
  const times = (completed.length ? completed : recorded).sort();
  return times[times.length - 1];
}
