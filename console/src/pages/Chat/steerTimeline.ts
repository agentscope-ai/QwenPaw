export type SteerContent = Array<{ type: string; [key: string]: unknown }>;

export interface SteerReceipt {
  disposition?: string;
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
