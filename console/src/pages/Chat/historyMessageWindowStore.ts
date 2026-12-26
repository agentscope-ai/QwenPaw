import type { IAgentScopeRuntimeWebUIMessage } from "@agentscope-ai/chat";
import {
  getHistoryContentFragment,
  needsEarlierContent,
  isPreview,
} from "./sessionApi/historyFragments";
import type { MessageScrollAnchor } from "./messageScroll";

export const HISTORY_MESSAGE_WINDOW_CARD = "QwenPawHistoryMessageWindow";

export interface HistoryUserMessage {
  clientMessageId?: string | null;
  messageId: string;
  preview: string;
  createdAt: string;
  anchor: string;
}

export type HistoryNavigationMode = "replace" | "append-newer";

// A forward page may leave the next turn's assistant tail beside the
// previous question. Only the oldest turn owns the backward boundary.
export function olderBoundary(rows: IAgentScopeRuntimeWebUIMessage[][]) {
  const first = rows[0];
  const user = first?.find((item) => item.role === "user");
  if (!user) return;
  const input = user.cards?.[0]?.data?.input?.[0];
  if (needsEarlierContent(input)) return;
  const turn = input?.metadata?.qwenpaw_transcript_position?.turn_id;
  for (const item of first) {
    if (item.role !== "assistant") continue;
    const data = item.cards?.[0]?.data;
    const replyTurn = data?.metadata?.turn_id;
    if (turn && replyTurn && turn !== replyTurn) continue;
    if (data?.output?.some(needsEarlierContent)) return;
  }
  return user;
}

export function hasPendingToolFragment(
  rows: IAgentScopeRuntimeWebUIMessage[][],
) {
  return rows.some((row) =>
    row.some((item) =>
      [
        ...(item.cards?.[0]?.data?.input ?? []),
        ...(item.cards?.[0]?.data?.output ?? []),
      ].some(
        (part) =>
          isPreview(part) ||
          Boolean(getHistoryContentFragment(part)?.serialized_start),
      ),
    ),
  );
}

export function splitHistoryMessagesIntoTurnRows(
  messages: IAgentScopeRuntimeWebUIMessage[],
): IAgentScopeRuntimeWebUIMessage[][] {
  if (messages.length === 0) return [];
  const rowsFromNewest: IAgentScopeRuntimeWebUIMessage[][] = [];
  let turnEnd = messages.length;
  for (let index = messages.length - 1; index >= 0; index--) {
    if (messages[index].role !== "user") continue;
    rowsFromNewest.push(messages.slice(index, turnEnd));
    turnEnd = index;
  }
  for (let index = turnEnd - 1; index >= 0; index--) {
    rowsFromNewest.push([messages[index]]);
  }
  return rowsFromNewest.reverse();
}

/** Bound cached history while keeping complete turns and scroll anchors.
 * Oversized turns and the incoming page plus its scroll anchor stay intact. */
export function boundHistoryRows(
  rows: IAgentScopeRuntimeWebUIMessage[][],
  keep: "oldest" | "newest",
  minimumRows = 1,
): IAgentScopeRuntimeWebUIMessage[][] {
  const selected: IAgentScopeRuntimeWebUIMessage[][] = [];
  let bytes = 0;
  const candidates = keep === "oldest" ? rows : [...rows].reverse();
  for (const row of candidates) {
    const size = JSON.stringify(row).length * 2;
    if (
      selected.length >= minimumRows &&
      (selected.length >= 20 || bytes + size > 8 * 1024 * 1024)
    )
      break;
    selected.push(row);
    bytes += size;
  }
  return keep === "oldest" ? selected : selected.reverse();
}

export interface HistoryWindowSnapshot {
  sessionId: string;
  liveVisit?: object;
  turnRows: IAgentScopeRuntimeWebUIMessage[][];
  activeMessageId?: string;
  initialScrollAnchor?: MessageScrollAnchor;
  loading: boolean;
  canLoadOlder: boolean;
  canLoadNewer?: boolean;
  newerLoadFailed?: boolean;
  livePending?: boolean;
  pendingForwardFill?: boolean;
  olderContinuation?: { id: string; before: string };
  focusOnMount?: boolean;
  userMessages: HistoryUserMessage[];
  onLoadOlder: (target: HTMLElement) => void;
  onFillOlder: (target: HTMLElement) => void;
  onNavigateToUserMessage: (
    message: HistoryUserMessage,
    mode: HistoryNavigationMode,
    /** The window only fills its viewport. The reader did not ask for it. */
    fill?: boolean,
  ) => void;
  onCancelPending: () => void;
  onReturnToLatest?: () => void;
}

let snapshot: HistoryWindowSnapshot | null = null;
const listeners = new Set<() => void>();

function publish(next: HistoryWindowSnapshot | null) {
  snapshot = next;
  listeners.forEach((listener) => listener());
}

export const historyMessageWindow = {
  begin(
    next: Omit<
      HistoryWindowSnapshot,
      "loading" | "userMessages" | "onNavigateToUserMessage" | "onCancelPending"
    > &
      Partial<
        Pick<
          HistoryWindowSnapshot,
          "userMessages" | "onNavigateToUserMessage" | "onCancelPending"
        >
      >,
  ) {
    publish({
      ...next,
      loading: true,
      userMessages: next.userMessages ?? [],
      onNavigateToUserMessage:
        next.onNavigateToUserMessage ?? (() => undefined),
      onCancelPending: next.onCancelPending ?? (() => undefined),
    });
  },
  setTurnRows(
    sessionId: string,
    turnRows: IAgentScopeRuntimeWebUIMessage[][],
    canLoadOlder: boolean,
    pendingForwardFill = false,
    olderContinuation?: HistoryWindowSnapshot["olderContinuation"],
  ) {
    if (snapshot?.sessionId === sessionId) {
      publish({
        ...snapshot,
        turnRows,
        canLoadOlder,
        pendingForwardFill,
        olderContinuation,
      });
    }
  },
  setLoading(sessionId: string, loading: boolean) {
    if (snapshot?.sessionId === sessionId && snapshot.loading !== loading) {
      publish({ ...snapshot, loading });
    }
  },
  consumeFocusOnMount(sessionId: string) {
    if (snapshot?.sessionId !== sessionId || !snapshot.focusOnMount)
      return false;
    publish({ ...snapshot, focusOnMount: false });
    return true;
  },
  setActiveMessage(sessionId: string, activeMessageId: string | undefined) {
    if (
      snapshot?.sessionId === sessionId &&
      snapshot.activeMessageId !== activeMessageId
    ) {
      publish({ ...snapshot, activeMessageId });
    }
  },
  setReturnToLatest(
    sessionId: string,
    onReturnToLatest: HistoryWindowSnapshot["onReturnToLatest"],
  ) {
    if (snapshot?.sessionId === sessionId)
      publish({ ...snapshot, onReturnToLatest });
  },
  setCanLoadNewer(sessionId: string, canLoadNewer: boolean) {
    // Past the end nothing is left to fill, whatever the last page asked for.
    if (snapshot?.sessionId === sessionId)
      publish({
        ...snapshot,
        canLoadNewer,
        pendingForwardFill: canLoadNewer && snapshot.pendingForwardFill,
      });
  },
  setNewerLoadFailed(sessionId: string, newerLoadFailed: boolean) {
    if (snapshot?.sessionId === sessionId)
      publish({ ...snapshot, newerLoadFailed });
  },
  setUserMessages(sessionId: string, userMessages: HistoryUserMessage[]) {
    if (snapshot?.sessionId === sessionId) {
      publish({ ...snapshot, userMessages });
    }
  },
  end(sessionId?: string) {
    if (!sessionId || snapshot?.sessionId === sessionId) publish(null);
  },
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  getSnapshot() {
    return snapshot;
  },
};

export function createHistoryMessageWindowCard(
  sessionId: string,
): IAgentScopeRuntimeWebUIMessage {
  return {
    id: `qwenpaw-history-window-${sessionId}`,
    role: "assistant",
    history: true,
    cards: [
      {
        code: HISTORY_MESSAGE_WINDOW_CARD,
        data: { sessionId },
      },
    ],
  } as IAgentScopeRuntimeWebUIMessage;
}
