export type SteerContent = Array<{ type: string; [key: string]: unknown }>;

export interface SteerReceipt {
  turn_id: string;
  client_message_id: string;
  user_message_id: string;
  content: SteerContent;
  append_seq: number;
  revision: number;
  status: string;
  created_at?: number;
  reason?: string;
  message?: TimelineMessage;
}
export interface TimelineMessage {
  id: string;
  role?: string;
  metadata?: Record<string, unknown>;
  content?: unknown[];
}
export interface SteerResponseMetadata {
  turn_id?: string;
  steer_scope?: string;
  initial_user_message_id?: string;
  qwenpaw_history?: boolean;
  fork_capability_status?: string;
  steer_receipts?: SteerReceipt[];
  steer_receipts_loaded?: boolean;
}

export function selectTurnSteerReceipts(
  allReceipts: SteerReceipt[],
  turnId: string,
  metadata: SteerResponseMetadata | undefined,
  output: TimelineMessage[],
): SteerReceipt[] {
  const live = allReceipts.filter((r) => r.turn_id === turnId);
  const history =
    metadata?.qwenpaw_history ||
    output.some((m) => m.metadata?.qwenpaw_history);
  if (!history || metadata?.fork_capability_status === "in_progress")
    return live;
  // History fragments may recover only the receipts they own.
  if (!metadata?.steer_receipts_loaded) return [];
  return (metadata.steer_receipts || []).map((receipt) => {
    const newer = live.find(
      (r) => r.client_message_id === receipt.client_message_id,
    );
    return newer && newer.revision > receipt.revision ? newer : receipt;
  });
}

export interface TimelineRow<T> {
  kind: "assistant" | "user";
  key: string;
  messages: T[];
  content?: unknown[];
  status?: string;
  createdAt?: number;
  messageId?: string;
  reason?: string;
}
const position = (m: TimelineMessage) =>
  (m.metadata?.qwenpaw_transcript_position as { ordinal?: number } | undefined)
    ?.ordinal;

const messageCreatedAt = (message: TimelineMessage) => {
  const timestamp = message.metadata?.timestamp;
  if (typeof timestamp === "number" && Number.isFinite(timestamp)) {
    return timestamp > 10_000_000_000 ? timestamp / 1000 : timestamp;
  }
  if (typeof timestamp !== "string") return undefined;
  const milliseconds = Date.parse(timestamp);
  return Number.isNaN(milliseconds) ? undefined : milliseconds / 1000;
};

export function projectTurnTimeline<T extends TimelineMessage>(
  messages: T[],
  receipts: SteerReceipt[],
  turnId: string,
): TimelineRow<T>[] {
  const rows: TimelineRow<T>[] = [];
  const segments = new Map<string, TimelineRow<T>>();
  // Segments that speech of a live call has cut off from what follows it. The
  // speech is no input, and it answers none.
  const cut = new Set<string>();
  const addSpeech = (row: TimelineRow<T>) => {
    rows.push(row);
    segments.forEach((_, key) => cut.add(key));
  };
  const seen = new Set<string>();
  const present = new Set(messages.map((m) => m.id));
  const recovered = receipts.flatMap((r) =>
    r.message && !present.has(r.message.id) ? [r.message as T] : [],
  );
  if (recovered.length) messages = [...messages, ...recovered];
  const rank = (m: TimelineMessage) => position(m) ?? Number.MAX_SAFE_INTEGER;
  const ordered = messages.some(
    (m, i) => i > 0 && rank(m) < rank(messages[i - 1]),
  )
    ? [...messages].sort((a, b) => rank(a) - rank(b))
    : messages;
  for (const msg of ordered) {
    if (msg.role === "user") {
      seen.add(msg.id);
      const row: TimelineRow<T> = {
        kind: "user",
        key: String(msg.metadata?.client_message_id || msg.id),
        messageId: msg.id,
        messages: [msg],
        status: "applied",
        createdAt:
          messageCreatedAt(msg) ??
          receipts.find((r) => r.user_message_id === msg.id)?.created_at,
        content: msg.content || [],
      };
      if (msg.metadata?.display_only) addSpeech(row);
      else rows.push(row);
      continue;
    }
    if (msg.metadata?.qwenpaw_voice) {
      addSpeech({
        kind: "assistant",
        key: `voice:${msg.id}`,
        messages: [msg],
      });
      continue;
    }
    const anchor = String(msg.metadata?.after_user_message_id || "initial");
    const key = `${turnId}:${anchor}`;
    let row = segments.get(key);
    if (!row || cut.delete(key)) {
      if (
        !row &&
        segments.size > 0 &&
        !seen.has(anchor) &&
        !receipts.some((r) => r.user_message_id === anchor)
      ) {
        rows.push({
          kind: "user",
          key: `sync:${anchor}`,
          messageId: anchor,
          messages: [],
          status: "syncing",
        });
      }
      row = {
        kind: "assistant",
        key: row ? `${key}:${msg.id}` : key,
        messages: [],
      };
      segments.set(key, row);
      rows.push(row);
    }
    row.messages.push(msg);
  }
  const orderedReceipts = [...receipts].sort(
    (a, b) => a.append_seq - b.append_seq,
  );
  for (const [index, receipt] of orderedReceipts.entries()) {
    if (seen.has(receipt.user_message_id)) continue;
    const row: TimelineRow<T> = {
      kind: "user",
      key: receipt.client_message_id,
      messageId: receipt.user_message_id || receipt.client_message_id,
      messages: [],
      content: receipt.content,
      status: receipt.status === "applied" ? "syncing" : receipt.status,
      createdAt: receipt.created_at,
      reason: receipt.reason,
    };
    const laterIds = new Set(
      orderedReceipts.slice(index).map((r) => r.user_message_id),
    );
    const segmentIndex = rows.findIndex(
      (r) =>
        (r.kind === "user" && laterIds.has(r.messageId || "")) ||
        (r.kind === "assistant" &&
          orderedReceipts
            .slice(index)
            .some((later) => r.key === `${turnId}:${later.user_message_id}`)),
    );
    if (segmentIndex >= 0) rows.splice(segmentIndex, 0, row);
    else rows.push(row);
  }
  const last = rows[rows.length - 1];
  if (
    last?.kind === "user" &&
    last.status === "applied" &&
    !last.messages[0]?.metadata?.display_only
  ) {
    rows.push({
      kind: "assistant",
      key: `${turnId}:${last.messageId}`,
      messages: [],
    });
  }
  return rows;
}
