import { QWENPAW_CLIENT_MESSAGE_ID_KEY } from "../../../utils/clientMessageId";
import type { Message } from "../../../api/types/chat";
import {
  getHistoryContentFragment,
  getTranscriptPosition,
  mergeContentFragments,
} from "./historyFragments";

export interface ConversationRef {
  agentId: string;
  chatId: string;
}

/** Canonical backend envelope, independent of SDK cards and view transforms. */
export interface HistoryRecord {
  scope: Readonly<ConversationRef>;
  key: string;
  identity?: string;
  message: Message;
}

/** Match the transcript and legacy user index: direct receipt first, envelope second. */
export function historyClientMessageId(
  message: Pick<Message, "metadata">,
): string | undefined {
  const metadata = message.metadata as Record<string, unknown> | undefined;
  const nested = metadata?.metadata as Record<string, unknown> | undefined;
  const id =
    metadata?.[QWENPAW_CLIENT_MESSAGE_ID_KEY] ||
    nested?.[QWENPAW_CLIENT_MESSAGE_ID_KEY];
  return typeof id === "string" && id ? id : undefined;
}

/** A nested state cannot settle an unrelated outer receipt. */
export function historyTurnState(message: Pick<Message, "metadata">) {
  const outer = message.metadata as Record<string, unknown> | undefined;
  const nested = outer?.metadata as Record<string, unknown> | undefined;
  const source =
    outer?.[QWENPAW_CLIENT_MESSAGE_ID_KEY] || outer?.qwenpaw_turn_state
      ? outer
      : nested;
  return source?.qwenpaw_turn_state as
    | { status?: unknown; finished_at?: unknown }
    | undefined;
}

export function historyIdentity(message: Message): string | undefined {
  const position = getTranscriptPosition(message);
  if (position)
    return JSON.stringify(["position", position.turn_id, position.ordinal]);
  if (typeof message.id === "string" && message.id)
    return JSON.stringify(["id", message.id]);
  return undefined;
}

export function historyRecordKey(
  scope: ConversationRef,
  identity: string,
): string {
  return JSON.stringify([scope.agentId, scope.chatId, identity]);
}

function covers(whole: Message, part: Message): boolean {
  const a = getHistoryContentFragment(whole);
  const b = getHistoryContentFragment(part);
  if (!a) return true;
  if (
    !b ||
    a.content_total !== b.content_total ||
    a.content_start > b.content_start ||
    a.content_end < b.content_end
  )
    return false;
  if (a.text_start !== undefined) {
    return (
      b.text_start !== undefined &&
      a.text_content_index === b.text_content_index &&
      a.text_total === b.text_total &&
      a.text_start <= b.text_start &&
      a.text_end !== undefined &&
      b.text_end !== undefined &&
      a.text_end >= b.text_end
    );
  }
  if (a.serialized_start !== undefined) {
    return (
      b.serialized_start !== undefined &&
      a.content_start === b.content_start &&
      a.content_end === b.content_end &&
      a.serialized_total === b.serialized_total &&
      a.serialized_start <= b.serialized_start &&
      a.serialized_end !== undefined &&
      b.serialized_end !== undefined &&
      a.serialized_end >= b.serialized_end
    );
  }
  return true;
}

/** Keep unresolved fragments distinct; matching text is never an identity. */
export function mergeHistoryRecords(
  older: readonly HistoryRecord[],
  newer: readonly HistoryRecord[],
): HistoryRecord[] {
  const combined = [...older, ...newer];
  const identities = new Set<string>();
  const hasRepeatedIdentity = combined.some((record) => {
    if (record.identity === undefined) return false;
    if (identities.has(record.identity)) return true;
    identities.add(record.identity);
    return false;
  });
  if (!hasRepeatedIdentity) return combined;
  const result: HistoryRecord[] = [];
  for (const incoming of combined) {
    const index =
      incoming.identity === undefined
        ? -1
        : result.findIndex((item) => item.identity === incoming.identity);
    if (index < 0) {
      result.push(incoming);
      continue;
    }
    const previous = result[index];
    if (covers(incoming.message, previous.message)) {
      result[index] = { ...incoming, key: previous.key };
      continue;
    }
    if (covers(previous.message, incoming.message)) continue;
    const merged =
      mergeContentFragments(previous.message, incoming.message) ??
      mergeContentFragments(incoming.message, previous.message);
    if (merged) {
      result[index] = { ...previous, message: merged };
    } else {
      result.push(incoming);
    }
  }
  // A later page may fill a gap between two previously retained fragments.
  for (let left = 0; left < result.length; left++) {
    for (let right = left + 1; right < result.length; right++) {
      if (
        !result[left].identity ||
        result[left].identity !== result[right].identity
      )
        continue;
      const first = result[left];
      const second = result[right];
      const merged = covers(first.message, second.message)
        ? first.message
        : covers(second.message, first.message)
        ? second.message
        : mergeContentFragments(first.message, second.message) ??
          mergeContentFragments(second.message, first.message);
      if (!merged) continue;
      result[left] = { ...first, message: merged };
      result.splice(right, 1);
      right = left;
    }
  }
  return result.map((record) => {
    if (
      !record.identity ||
      result.filter((item) => item.identity === record.identity).length !== 1
    )
      return record;
    const existing = newer.find((item) => item.identity === record.identity);
    return existing ? { ...record, key: existing.key } : record;
  });
}

export function readHistoryRecords(
  scope: ConversationRef,
  messages: readonly Message[],
  requestKey: string,
): HistoryRecord[] {
  return messages.map((message, index) => {
    const serverIdentity = historyIdentity(message);
    const identity =
      serverIdentity === undefined
        ? undefined
        : historyRecordKey(scope, serverIdentity);
    const fragment = getHistoryContentFragment(message);
    return {
      scope: Object.freeze({ ...scope }),
      identity,
      key: historyRecordKey(
        scope,
        JSON.stringify([
          identity ?? ["local", requestKey, index],
          fragment
            ? [
                fragment.content_start,
                fragment.text_start,
                fragment.serialized_start,
              ]
            : null,
        ]),
      ),
      message: structuredClone(message),
    };
  });
}
