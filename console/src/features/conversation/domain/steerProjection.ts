import { messageTimestamp } from "./messageTime";
import type { SteerReceipt } from "../../../pages/Chat/steerTimeline";
import type { Message } from "../../../api/types/chat";
import {
  historyClientMessageId,
  readHistoryRecords,
  type ConversationRef,
  type HistoryRecord,
} from "./history";
import {
  getTranscriptTurnId,
  isCompleteHistoryMessage,
} from "./historyFragments";

export function receiptAnchor(receipt: SteerReceipt) {
  return (
    "steer:" + JSON.stringify([receipt.turn_id, receipt.client_message_id])
  );
}

export function visibleReceipts(
  records: readonly HistoryRecord[],
  receipts: readonly SteerReceipt[],
) {
  const turns = new Map<string, SteerReceipt[]>();
  for (const receipt of receipts) {
    if (records.some((record) => matchesSteerMessage(record, receipt)))
      continue;
    const group = turns.get(receipt.turn_id) ?? [];
    group.push(receipt);
    turns.set(receipt.turn_id, group);
  }
  return [...turns.values()].flatMap((group) =>
    group.sort((a, b) => a.append_seq - b.append_seq),
  );
}

export function matchesSteerMessage(
  record: HistoryRecord,
  receipt: SteerReceipt,
): boolean {
  const turn = getTranscriptTurnId(record.message);
  return (
    record.message.role === "user" &&
    (!turn || turn === receipt.turn_id) &&
    Boolean(
      (receipt.user_message_id &&
        record.message.id === receipt.user_message_id) ||
        historyClientMessageId(record.message) === receipt.client_message_id,
    )
  );
}
const ordinal = (message: Message) => {
  const position = (message.metadata as Record<string, unknown> | undefined)
    ?.qwenpaw_transcript_position as { ordinal?: unknown } | undefined;
  return typeof position?.ordinal === "number" &&
    Number.isFinite(position.ordinal)
    ? position.ordinal
    : undefined;
};

function withReceiptTime(record: HistoryRecord, seconds?: number) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds)) return record;
  const metadata = record.message.metadata as
    | Record<string, unknown>
    | undefined;
  if (messageTimestamp(metadata?.timestamp)) return record;
  const date = new Date(seconds * 1000);
  if (!Number.isFinite(date.getTime())) return record;
  return {
    ...record,
    message: {
      ...record.message,
      metadata: { ...metadata, timestamp: date.toISOString() },
    },
  };
}

/** Receipt-provided canonical messages fill live/history gaps using identity and transcript order. */
export function projectSteerRecords(
  scope: ConversationRef,
  records: readonly HistoryRecord[],
  receipts: readonly SteerReceipt[],
): HistoryRecord[] {
  const result = [...records];
  for (const receipt of receipts) {
    if (receipt.status !== "applied") continue;
    const sameScope = (record: HistoryRecord) =>
      record.scope.agentId === scope.agentId &&
      record.scope.chatId === scope.chatId;
    const matches = result.flatMap((record, index) =>
      sameScope(record) && matchesSteerMessage(record, receipt) ? [index] : [],
    );
    if (matches.length > 1) continue;
    const indexOfMatch = matches[0];
    const existing = result[indexOfMatch];
    if (existing && isCompleteHistoryMessage(existing.message)) {
      result[indexOfMatch] = withReceiptTime(existing, receipt.created_at);
      continue;
    }
    if (
      receipt.message?.role !== "user" ||
      !Array.isArray(receipt.message.content)
    )
      continue;
    const [record] = readHistoryRecords(
      scope,
      [{ ...receipt.message, role: "user", content: receipt.message.content }],
      "steer-receipt",
    );
    const recovered = withReceiptTime(record, receipt.created_at);
    if (existing) {
      result[indexOfMatch] = { ...recovered, key: existing.key };
      continue;
    }
    const turn = getTranscriptTurnId(recovered.message);
    const position = ordinal(recovered.message);
    const inTurn = result.flatMap((record, index) =>
      sameScope(record) && turn && getTranscriptTurnId(record.message) === turn
        ? [index]
        : [],
    );
    const after =
      position === undefined
        ? undefined
        : inTurn.find((index) => {
            const value = ordinal(result[index].message);
            return value !== undefined && value > position;
          });
    const index =
      after ?? (inTurn.length ? inTurn[inTurn.length - 1] + 1 : result.length);
    result.splice(index, 0, recovered);
  }
  return result;
}
