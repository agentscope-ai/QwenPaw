import {
  getTranscriptTurnId,
  isCompleteHistoryMessage,
} from "./historyFragments";
import { historyClientMessageId, type HistoryRecord } from "./history";

const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === "object" ? (value as Record<string, unknown>) : {};

function sameMessage(left: HistoryRecord, right: HistoryRecord): boolean {
  if (
    left.scope.agentId !== right.scope.agentId ||
    left.scope.chatId !== right.scope.chatId ||
    left.message.role !== right.message.role
  )
    return false;
  const leftTurn = getTranscriptTurnId(left.message);
  const rightTurn = getTranscriptTurnId(right.message);
  if (leftTurn && rightTurn && leftTurn !== rightTurn) return false;
  if (left.message.role === "user") {
    const a = historyClientMessageId(left.message);
    const b = historyClientMessageId(right.message);
    if (a && b) return a === b;
  }
  const ids = (item: HistoryRecord) =>
    [item.message.id, record(item.message.metadata).original_id].filter(
      (id): id is string => typeof id === "string" && Boolean(id),
    );
  return ids(left).some((id) => ids(right).includes(id));
}

/** Index only identity candidates; sameMessage still decides scope and turn validity. */
function indexCandidates(records: readonly HistoryRecord[]) {
  const keys = (item: HistoryRecord) => {
    const metadata = record(item.message.metadata);
    const prefix = [item.scope.agentId, item.scope.chatId];
    const ids = [item.message.id, metadata.original_id]
      .filter((id): id is string => typeof id === "string" && Boolean(id))
      .map((id) => JSON.stringify([...prefix, "id", id]));
    const receipt =
      item.message.role === "user"
        ? historyClientMessageId(item.message)
        : undefined;
    if (receipt) ids.push(JSON.stringify([...prefix, "receipt", receipt]));
    return new Set(ids);
  };
  const index = new Map<string, number[]>();
  records.forEach((item, position) => {
    for (const key of keys(item)) {
      const bucket = index.get(key);
      if (bucket) bucket.push(position);
      else index.set(key, [position]);
    }
  });
  return (item: HistoryRecord) => {
    const candidates = new Set<number>();
    for (const key of keys(item)) {
      for (const candidate of index.get(key) ?? []) candidates.add(candidate);
    }
    return [...candidates]
      .map((position) => records[position])
      .filter((candidate) => sameMessage(item, candidate));
  };
}

/** A partial history window cannot delete unmatched live messages. */
export function reconcileConversationRecords(
  history: readonly HistoryRecord[],
  live: readonly HistoryRecord[],
  liveSettled: boolean,
): { records: HistoryRecord[]; unconfirmed: HistoryRecord[] } {
  if (!live.length) return { records: [...history], unconfirmed: [] };
  const findLive = indexCandidates(live);
  const findHistory = indexCandidates(history);
  const remaining = new Set(live);
  const ambiguous = new Set<HistoryRecord>();
  const unconfirmed: HistoryRecord[] = [];
  const records: HistoryRecord[] = [];
  for (const persisted of history) {
    const matches = findLive(persisted);
    if (matches.length !== 1 || ambiguous.has(matches[0])) {
      records.push(persisted);
      continue;
    }
    const current = matches[0];
    if (!remaining.has(current)) continue;
    const candidates = findHistory(current);
    // An alias may span turns. Only fragments of one identity can share a live record.
    if (
      candidates.length > 1 &&
      (!persisted.identity ||
        candidates.some((item) => item.identity !== persisted.identity))
    ) {
      ambiguous.add(current);
      records.push(persisted);
      continue;
    }
    remaining.delete(current);
    const completeMatches = candidates.filter((item) =>
      isCompleteHistoryMessage(item.message),
    );
    if (liveSettled && completeMatches.length === 1) {
      records.push({ ...completeMatches[0], key: current.key });
    } else {
      unconfirmed.push(current);
      records.push(current);
    }
  }
  for (const current of remaining) {
    records.push(current);
    unconfirmed.push(current);
  }
  return { records, unconfirmed };
}
