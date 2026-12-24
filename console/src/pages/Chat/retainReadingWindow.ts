import type { IAgentScopeRuntimeWebUIMessage as Bubble } from "@agentscope-ai/chat";
import type { MessageScrollAnchor } from "./messageScroll";
import {
  boundHistoryRows,
  splitHistoryMessagesIntoTurnRows,
} from "./historyMessageWindowStore";
import { historyPagingId, responseTurnId } from "./chatHistoryRefresh";
import { needsEarlierContent } from "./sessionApi/historyFragments";
import { mergeHistoryMessages } from "./sessionApi";

export function partialPageOwner(first: Bubble | undefined, rows: Bubble[][]) {
  if (!first) return;
  const user = first.role === "user";
  if (user && !needsEarlierContent(first.cards?.[0]?.data?.input?.[0])) return;
  const durable = user ? historyPagingId : responseTurnId;
  const key = durable(first);
  return rows
    .flat()
    .find(
      (item) =>
        item.role === first.role &&
        (item.id === first.id || (key && key === durable(item))),
    )?.id;
}

// Keep the old range only up to the new page boundary. Inside the new
// snapshot, omissions are authoritative. Disjoint ranges stay disjoint.
export function retainReadingWindow(
  previous: Bubble[],
  latest: Bubble[],
  anchor: MessageScrollAnchor,
) {
  const rows = splitHistoryMessagesIntoTurnRows(previous);
  const reading = rows.findIndex((row) => row.some((m) => m.id === anchor.id));
  if (reading < 0) return;
  const ids = new Set(latest.map((m) => m.id));
  const boundary = rows.findIndex((row) => row.some((m) => ids.has(m.id)));
  const first = latest[0];
  const row = rows[boundary];
  const owner = row && partialPageOwner(first, [row]);
  const partial = owner ? row.findIndex((m) => m.id === owner) : -1;
  if (
    boundary >= 0 &&
    (reading > boundary || (reading === boundary && partial < 0))
  )
    return;
  const joined =
    boundary < 0
      ? rows
      : [
          ...rows.slice(0, boundary),
          ...splitHistoryMessagesIntoTurnRows(
            partial >= 0
              ? [
                  // Only the prefix through the split message is missing.
                  // The snapshot already resolved any following SDK writer.
                  ...mergeHistoryMessages(
                    row.slice(0, partial + 1),
                    [first],
                    "retain",
                  ),
                  ...latest.slice(1),
                ]
              : latest,
          ),
        ];
  const start = Math.max(0, reading - 1);
  const turnRows = boundHistoryRows(
    joined.slice(start),
    "oldest",
    reading - start + 1,
  );
  return {
    turnRows,
    canLoadNewer: boundary < 0 || start + turnRows.length < joined.length,
    partialId: boundary >= 0 ? partialPageOwner(first, turnRows) : undefined,
  };
}
