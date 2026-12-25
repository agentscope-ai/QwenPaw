import type { IAgentScopeRuntimeWebUIMessage } from "@agentscope-ai/chat";
import { extractClientMessageId } from "../../utils/clientMessageId";
import { projectTurnTimeline, type TimelineMessage } from "./steerTimeline";
import type { HistoryUserMessage } from "./historyMessageWindowStore";

export function activeUserAtScrollPosition(
  users: Array<{ id: string; top: number }>,
  visibleTop: number,
  atBottom: boolean,
): string | undefined {
  const ordered = [...users].sort((left, right) => left.top - right.top);
  if (atBottom) return ordered[ordered.length - 1]?.id;
  return (
    [...ordered].reverse().find((item) => item.top <= visibleTop)?.id ??
    ordered[0]?.id
  );
}

export type NavigationUser = HistoryUserMessage & {
  responseId?: string;
  after?: string;
  restoreFrom?: HistoryUserMessage;
  ownerMessageId?: string;
  historyFollowUp?: boolean;
};

export function getNavigationUsers(
  messages: IAgentScopeRuntimeWebUIMessage[],
): NavigationUser[] {
  return messages.flatMap((item, cardIndex): NavigationUser[] => {
    if (item.role !== "user") {
      const response = item.cards?.find(
        (card) => card.code === "AgentScopeRuntimeResponseCard",
      )?.data as
        | {
            metadata?: {
              turn_id?: string;
              initial_user_message_id?: string;
              qwenpaw_history?: boolean;
            };
            output?: TimelineMessage[];
          }
        | undefined;
      if (!response) return [];
      const output = response.output || [];
      const metadata = response.metadata;
      const turnId = metadata?.turn_id || item.id;
      const request = messages[cardIndex - 1];
      const initial =
        metadata?.initial_user_message_id ??
        (request?.role === "user" ? request.id : undefined);
      // A follow-up can precede its index entry. Keep its display
      // predecessor separate from the first user owning this segment.
      let owner = initial;
      let previous: string | undefined;
      return projectTurnTimeline(output, turnId).flatMap(
        (row): NavigationUser[] => {
          if (row.kind === "assistant") {
            const id = row.messages[0]?.metadata?.after_user_message_id;
            if (typeof id === "string" && id) owner = id;
            return [];
          }
          if (!row.content?.length) return [];
          const after = previous ?? owner;
          previous = row.messageId || row.key;
          return [
            {
              messageId: previous,
              clientMessageId: row.key,
              responseId: item.id,
              after,
              ...(owner ? { ownerMessageId: owner } : {}),
              ...(metadata?.qwenpaw_history ? { historyFollowUp: true } : {}),
              preview: (
                (row.content || []) as Array<{
                  text?: string;
                  file_name?: string;
                  filename?: string;
                }>
              )
                .map((c) => c.text || c.file_name || c.filename || "")
                .join(" ")
                .slice(0, 160),
              createdAt: row.createdAt
                ? new Date(row.createdAt * 1000).toISOString()
                : "",
              anchor: "",
            },
          ];
        },
      );
    }

    const request = item.cards?.find(
      (card) => card.code === "AgentScopeRuntimeRequestCard",
    )?.data as
      | {
          created_at?: number;
          input?: Array<{
            metadata?: { qwenpaw_client_message_id?: string };
            content?: Array<{ text?: string; filename?: string }>;
          }>;
        }
      | undefined;
    const timestamp = request?.created_at;
    return [
      {
        messageId: item.id,
        clientMessageId: extractClientMessageId(request?.input?.[0]?.metadata),
        preview: (request?.input ?? [])
          .flatMap((input) => input.content ?? [])
          .map((content) => content.text || content.filename || "")
          .join(" ")
          .replace(/\s+/g, " ")
          .trim()
          .slice(0, 160),
        createdAt: timestamp
          ? new Date(
              timestamp < 1e10 ? timestamp * 1000 : timestamp,
            ).toISOString()
          : "",
        anchor: "",
      },
    ];
  });
}

// Persisted IDs and optimistic SDK IDs can differ for the same user input.
export function mergeNavigationUsers(
  persisted: HistoryUserMessage[],
  visible: HistoryUserMessage[],
): HistoryUserMessage[] {
  const result = [...persisted];
  const identities = new Set(
    persisted
      .flatMap((item) => [item.messageId, item.clientMessageId])
      .filter(Boolean),
  );
  for (const item of visible) {
    if (
      identities.has(item.messageId) ||
      (item.clientMessageId && identities.has(item.clientMessageId))
    )
      continue;
    result.push(item);
    identities.add(item.messageId);
    if (item.clientMessageId) identities.add(item.clientMessageId);
  }
  return result;
}

// Keep the server's turn/ordinal order. Only place rows absent from the index.
export function navigationDirectory(
  persisted: HistoryUserMessage[],
  history: NavigationUser[],
  visible: NavigationUser[],
) {
  const local = [...history, ...visible];
  const clientIds = new Map(
    local.map((item) => [
      item.messageId,
      item.clientMessageId ?? item.messageId,
    ]),
  );
  const matchesMessage = (item: HistoryUserMessage, id: string) =>
    item.messageId === id ||
    Boolean(
      item.clientMessageId &&
        item.clientMessageId === (clientIds.get(id) ?? id),
    );

  const extras: NavigationUser[] = mergeNavigationUsers(persisted, local).slice(
    persisted.length,
  );
  const items: NavigationUser[] = [...persisted];
  const live = new Set(
    visible.flatMap((item) =>
      [item.messageId, item.clientMessageId].filter(Boolean),
    ),
  );
  const newest = Date.parse(persisted[persisted.length - 1]?.createdAt ?? "");
  let extraCount = 0;
  for (const item of extras) {
    const time = Date.parse(item.createdAt);
    const after = item.after;
    const previous = after
      ? items.findIndex((other) => matchesMessage(other, after))
      : -1;
    // Prefer the projected turn order. A response-only fragment may have
    // no predecessor, in which case compare instants, not ISO strings.
    const isLive = live.has(item.messageId) || live.has(item.clientMessageId);
    let position = items.length;
    if (previous >= 0) position = previous + 1;
    else if (!isLive && !item.responseId) {
      // Missing indexed history belongs before the loaded suffix.
      position = persisted.length ? items.indexOf(persisted[0]) : items.length;
    } else if (Number.isFinite(time)) {
      const later = items.findIndex(
        (other) => Date.parse(other.createdAt) > time,
      );
      if (later >= 0) position = later;
    }
    // Only an explicit predecessor belongs to this turn. Never borrow an
    // anchor from a neighbour inferred by timestamp or across a page gap.
    const predecessor = items[previous];
    const restoreFrom = predecessor?.anchor
      ? predecessor
      : predecessor?.restoreFrom;
    items.splice(
      position,
      0,
      item.responseId && restoreFrom ? { ...item, restoreFrom } : item,
    );
    if (
      item.responseId ||
      (isLive &&
        (!Number.isFinite(newest) || !Number.isFinite(time) || time >= newest))
    )
      extraCount++;
  }
  const first = persisted.length ? items.indexOf(persisted[0]) : items.length;
  const indexOf = (id?: string) => {
    if (!id) return items.length - 1;
    const index = items.findIndex((item) => matchesMessage(item, id));
    // An unindexed tail can still move back into known history.
    return index < 0 ? items.length : index;
  };
  const adjacent = (
    index: number,
    direction: -1 | 1,
    hasOlder: boolean,
  ): HistoryUserMessage | "loadOlder" | undefined => {
    // A follow-up may not have an index entry yet. Fetch only if the requested step
    // reaches beyond the contiguous part of the loaded directory.
    if (
      hasOlder &&
      index < items.length &&
      Math.min(index, index + direction) < first
    )
      return "loadOlder";
    return items[index + direction];
  };
  return { items, extraCount, matchesMessage, indexOf, adjacent };
}
