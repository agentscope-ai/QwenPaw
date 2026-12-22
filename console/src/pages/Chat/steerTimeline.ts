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
  createdAt?: number;
  messageId?: string;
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
  turnId: string,
): TimelineRow<T>[] {
  const rows: TimelineRow<T>[] = [];
  const segments = new Map<string, TimelineRow<T>>();
  const rank = (m: TimelineMessage) => position(m) ?? Number.MAX_SAFE_INTEGER;
  const ordered = messages.some(
    (m, i) => i > 0 && rank(m) < rank(messages[i - 1]),
  )
    ? [...messages].sort((a, b) => rank(a) - rank(b))
    : messages;
  for (const msg of ordered) {
    if (msg.role === "user") {
      rows.push({
        kind: "user",
        key: String(msg.metadata?.client_message_id || msg.id),
        messageId: msg.id,
        messages: [msg],
        createdAt: messageCreatedAt(msg),
        content: msg.content || [],
      });
      continue;
    }
    const anchor = String(msg.metadata?.after_user_message_id || "initial");
    const key = `${turnId}:${anchor}`;
    let row = segments.get(key);
    if (!row) {
      row = { kind: "assistant", key, messages: [] };
      segments.set(key, row);
      rows.push(row);
    }
    row.messages.push(msg);
  }
  const last = rows[rows.length - 1];
  if (last?.kind === "user") {
    rows.push({
      kind: "assistant",
      key: `${turnId}:${last.messageId}`,
      messages: [],
    });
  }
  return rows;
}
