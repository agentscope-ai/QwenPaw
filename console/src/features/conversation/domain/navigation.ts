import type { SteerReceipt } from "../../../pages/Chat/steerTimeline";
import { receiptAnchor, visibleReceipts } from "./steerProjection";
import { messageTimestamp } from "./messageTime";
import type { ChatUserMessage } from "../../../api/types/chat";
import { historyClientMessageId, type HistoryRecord } from "./history";
import { getHistoryContentFragment } from "./historyFragments";

export interface NavigationItem {
  key: string;
  messageId?: string;
  clientMessageId?: string;
  rowKey?: string;
  anchor?: string;
  preview: string;
  steer?: boolean;
  timestamp?: string;
}

type NavigationTarget = Pick<
  NavigationItem,
  "messageId" | "clientMessageId" | "rowKey"
>;

function startsMessage(record: HistoryRecord) {
  const fragment = getHistoryContentFragment(record.message);
  return (
    !fragment ||
    (fragment.content_start === 0 &&
      (fragment.text_start ?? 0) === 0 &&
      (fragment.serialized_start ?? 0) === 0)
  );
}

function matches(item: NavigationTarget, record: HistoryRecord) {
  const id = record.message.id;
  if (item.messageId && id) return item.messageId === id;
  return (
    item.rowKey === record.key ||
    Boolean(
      item.clientMessageId &&
        item.clientMessageId === historyClientMessageId(record.message),
    )
  );
}

/** A client receipt is not unique across stored messages. */
export function navigationRowKey(
  item: NavigationTarget,
  records: readonly HistoryRecord[],
) {
  const candidates = records.filter(
    (record) =>
      record.message.role === "user" &&
      matches(item, record) &&
      startsMessage(record),
  );
  const exact =
    candidates.find(
      (record) => item.messageId && record.message.id === item.messageId,
    ) ?? candidates.find((record) => record.key === item.rowKey);
  return (
    exact?.key ?? (candidates.length === 1 ? candidates[0].key : undefined)
  );
}

/** Directory cursors belong to persisted identities; local keys only locate rendered rows. */
export function projectNavigationItems(
  index: readonly ChatUserMessage[],
  records: readonly HistoryRecord[],
  receipts: readonly SteerReceipt[] = [],
): NavigationItem[] {
  const items = index.map(
    (item): NavigationItem => ({
      key: `message:${item.message_id}`,
      messageId: item.message_id,
      clientMessageId: item.client_message_id ?? undefined,
      anchor: item.anchor,
      preview: item.preview,
    }),
  );
  const loaded = records.filter(({ message }) => message.role === "user");
  // Both sources can be paginated, so neither alone proves a receipt unique.
  const owners = new Map<string, string | null>();
  const register = (receipt: string | undefined, id: unknown) => {
    if (!receipt || typeof id !== "string" || !id) return;
    const owner = owners.get(receipt);
    owners.set(receipt, owner === undefined || owner === id ? id : null);
  };
  for (const item of items) register(item.clientMessageId, item.messageId);
  for (const { message } of loaded)
    register(historyClientMessageId(message), message.id);
  const belongsTo = (item: NavigationItem, record: HistoryRecord) => {
    if (
      (!record.message.id || !item.messageId) &&
      item.clientMessageId &&
      owners.get(item.clientMessageId) === null
    )
      return item.rowKey === record.key;
    return matches(item, record);
  };
  for (let i = 0; i < loaded.length; i++) {
    const record = loaded[i];
    const rowKey = startsMessage(record) ? record.key : undefined;
    const metadata = record.message.metadata as
      | Record<string, unknown>
      | undefined;
    const extra =
      metadata?.input_kind === "steer"
        ? { steer: true, timestamp: messageTimestamp(metadata.timestamp) }
        : {};
    const existing = items.find((item) => belongsTo(item, record));
    if (existing) {
      if (rowKey) existing.rowKey = rowKey;
      if (extra.steer && !existing.timestamp) Object.assign(existing, extra);
      continue;
    }
    const blocks = Array.isArray(record.message.content)
      ? record.message.content
      : [record.message.content];
    const preview = blocks
      .flatMap((block) =>
        typeof block === "string"
          ? [block]
          : block && typeof block === "object" && typeof block.text === "string"
          ? [block.text]
          : [],
      )
      .join(" ")
      .slice(0, 160);
    const item: NavigationItem = {
      ...extra,
      key: `row:${record.key}`,
      rowKey,
      messageId:
        typeof record.message.id === "string" ? record.message.id : undefined,
      clientMessageId: historyClientMessageId(record.message),
      preview,
    };
    // Preserve the relative order of loaded messages around known index entries.
    const following = loaded
      .slice(i + 1)
      .map((row) => items.findIndex((entry) => belongsTo(entry, row)))
      .find((position) => position >= 0);
    const preceding = loaded
      .slice(0, i)
      .reverse()
      .map((row) => items.findIndex((entry) => belongsTo(entry, row)))
      .find((position) => position >= 0);
    items.splice(
      following ?? (preceding === undefined ? items.length : preceding + 1),
      0,
      item,
    );
  }
  for (const receipt of visibleReceipts(records, receipts)) {
    const rowKey = receiptAnchor(receipt);
    const time = new Date((receipt.created_at ?? NaN) * 1000);
    const existing =
      receipt.user_message_id &&
      items.find((item) => item.messageId === receipt.user_message_id);
    const extra = {
      steer: true,
      rowKey,
      timestamp: Number.isFinite(time.getTime())
        ? time.toISOString()
        : undefined,
    };
    if (existing) {
      Object.assign(existing, extra);
    } else {
      items.push({
        ...extra,
        key: rowKey,
        clientMessageId: receipt.client_message_id,
        preview: receipt.content
          .map((block) => block.text ?? block.file_name ?? "")
          .join(" ")
          .slice(0, 160),
      });
    }
  }
  return items;
}
