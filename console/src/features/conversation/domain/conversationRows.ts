import { retainViewGroupKeys } from "./viewGroupKeys";
import type { HistoryRecord } from "./history";
import {
  isCompleteHistoryMessage,
  getTranscriptTurnId,
} from "./historyFragments";

export interface ConversationRow {
  key: string;
  kind: "request" | "response";
  records: readonly HistoryRecord[];
  turnId?: string;
  partial: boolean;
}

/** Group view records only; a user boundary or explicit different turn ends a reply. */
export function projectConversationRows(
  records: readonly HistoryRecord[],
  previous: readonly ConversationRow[] = [],
  hasNewer = false,
): ConversationRow[] {
  const rows: Array<
    Omit<ConversationRow, "records"> & { records: HistoryRecord[] }
  > = [];
  let anchor: HistoryRecord | undefined;
  let current: (typeof rows)[number] | undefined;
  for (const record of records) {
    const metadata = record.message.metadata as
      | Record<string, unknown>
      | undefined;
    const request =
      record.message.role === "user" && metadata?.input_kind !== "steer";
    const turnId = getTranscriptTurnId(record.message);
    const sameScope = (other?: HistoryRecord) =>
      other?.scope.agentId === record.scope.agentId &&
      other.scope.chatId === record.scope.chatId;
    if (!sameScope(anchor)) anchor = undefined;
    if (request) {
      anchor = record;
      current = undefined;
      rows.push({
        key: record.key,
        kind: "request",
        records: [record],
        turnId,
        partial: !isCompleteHistoryMessage(record.message),
      });
      continue;
    }
    const anchorTurn = anchor && getTranscriptTurnId(anchor.message);
    if (turnId && anchorTurn && turnId !== anchorTurn) anchor = undefined;
    if (turnId && current?.turnId && turnId !== current.turnId)
      anchor = undefined;
    if (
      !current ||
      !sameScope(current.records[0]) ||
      (turnId && current.turnId && turnId !== current.turnId)
    ) {
      current = {
        key: `reply:${record.key}`,
        kind: "response",
        records: [],
        turnId,
        partial: !anchor,
      };
      rows.push(current);
    }
    current.turnId ??= turnId;
    current.records.push(record);
    current.partial ||= !isCompleteHistoryMessage(record.message);
  }
  // The user anchor proves the beginning, but an older window may end
  // between two complete assistant messages in the same reply.
  if (hasNewer && current) current.partial = true;
  return retainViewGroupKeys(rows, previous);
}
