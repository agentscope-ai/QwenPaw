import type { SteerReceipt } from "../../../pages/Chat/steerTimeline";
import type { ChatMessagePage, ChatUserMessage } from "../../../api/types/chat";
import { navigationRowKey } from "../domain/navigation";
import {
  mergeHistoryRecords,
  readHistoryRecords,
  type ConversationRef,
  type HistoryRecord,
} from "../domain/history";
import type { ReadOnlyHistorySource } from "../transport/history";

export interface HistoryWindowSnapshot {
  records: readonly HistoryRecord[];
  steerReceipts?: readonly SteerReceipt[];
  forkCapabilities?: Readonly<Record<string, boolean>>;
  phase: "idle" | "loading" | "ready" | "error";
  error?: unknown;
  page?: Omit<ChatMessagePage, "messages">;
  hasNewer?: boolean;
  canLoadNewer?: boolean;
}

/** Refresh never appends a new snapshot to old pages. */
export function createHistoryWindow(
  scope: ConversationRef,
  source: ReadOnlyHistorySource,
) {
  const capturedScope = Object.freeze({ ...scope });
  const listeners = new Set<() => void>();
  let snapshot: HistoryWindowSnapshot = { records: [], phase: "idle" };
  let current: AbortController | undefined;
  let sequence = 0;
  let disposed = false;
  type Page = {
    before?: string;
    records: readonly HistoryRecord[];
    metadata: Omit<ChatMessagePage, "messages">;
  };
  let pages: Page[] = [];
  // Only cursors survive eviction; message bodies remain bounded to three pages.
  let newer: (string | undefined)[] = [];
  let anchored = false;
  let navigation = 0;
  let seeking = false;
  const publish = (next: HistoryWindowSnapshot) => {
    snapshot = next;
    listeners.forEach((listener) => listener());
  };

  async function load(
    direction: "latest" | "older" | "newer" | "anchor",
    anchor?: string,
  ): Promise<void> {
    if (disposed) return;
    const before =
      direction === "older"
        ? snapshot.page?.next_before
        : direction === "newer"
        ? newer[newer.length - 1]
        : anchor;
    if ((direction === "older" || direction === "newer") && current) return;
    if (direction === "older" && (!snapshot.page?.has_more || !before)) return;
    if (direction === "newer" && !newer.length) return;
    current?.abort();
    const controller = new AbortController();
    current = controller;
    const requestKey = String(++sequence);
    const previous = snapshot;
    publish({ ...snapshot, phase: "loading", error: undefined });
    try {
      const response = await source.readPage(
        capturedScope,
        controller.signal,
        before ?? undefined,
      );
      if (disposed || current !== controller || controller.signal.aborted)
        return;
      const { messages, ...page } = response;
      // A legacy snapshot is readable on its own, but never as a
      // continuation. Validate before evicting a page or consuming a cursor.
      if (direction === "older" || direction === "newer") {
        if (
          page.migration_pending ||
          previous.page?.migration_pending ||
          !page.snapshot ||
          page.snapshot !== previous.page?.snapshot
        ) {
          throw new Error(
            "History snapshot changed; refresh before loading more",
          );
        }
        const next = page.next_before;
        if (direction === "newer") {
          // A re-read page must lead back to the retained window.
          if (!page.has_more || next !== pages[0].before)
            throw new Error("History page no longer joins the current window");
        } else if (
          page.has_more &&
          (typeof next !== "string" ||
            !next.trim() ||
            next === before ||
            pages.some((item) => item.before === next) ||
            newer.includes(next))
        ) {
          throw new Error("History cursor did not advance");
        }
      }
      const records = readHistoryRecords(capturedScope, messages, requestKey);
      const incoming = { before: before ?? undefined, records, metadata: page };
      if (direction === "latest" || direction === "anchor") {
        pages = [incoming];
        newer = [];
        anchored = direction === "anchor";
      } else if (direction === "older") {
        pages = [...pages, incoming];
        if (pages.length > 3) newer.push(pages.shift()!.before);
      } else {
        pages = [incoming, ...pages].slice(0, 3);
        newer.pop();
      }
      publish({
        records: [...pages]
          .reverse()
          .reduce<readonly HistoryRecord[]>(
            (merged, item) => mergeHistoryRecords(merged, item.records),
            [],
          ),
        steerReceipts: pages.flatMap(({ metadata }) =>
          Object.values(metadata.steer?.receipts_by_turn ?? {}).flat(),
        ),
        forkCapabilities: Object.assign(
          {},
          ...pages.map((item) => item.metadata.turn_fork_capabilities),
          page.turn_fork_capabilities,
        ),
        page: pages[pages.length - 1].metadata,
        hasNewer: anchored || newer.length > 0,
        canLoadNewer: newer.length > 0,
        phase: "ready",
      });
    } catch (error) {
      if (disposed || current !== controller || controller.signal.aborted)
        return;
      publish({ ...previous, phase: "error", error });
    } finally {
      if (current === controller) current = undefined;
    }
  }

  function cancelNavigation() {
    navigation += 1;
    if (!seeking) return;
    seeking = false;
    current?.abort();
    current = undefined;
    if (!disposed && snapshot.phase === "loading")
      publish({ ...snapshot, phase: snapshot.page ? "ready" : "idle" });
  }

  async function seek(item: ChatUserMessage): Promise<string | undefined> {
    cancelNavigation();
    if (disposed || !item.anchor) return;
    const intent = navigation;
    seeking = true;
    const visited = new Set<string>([item.anchor]);
    try {
      await load("anchor", item.anchor);
      while (!disposed && intent === navigation && snapshot.phase === "ready") {
        const key = navigationRowKey(
          {
            messageId: item.message_id,
            clientMessageId: item.client_message_id ?? undefined,
          },
          snapshot.records,
        );
        if (key) return key;
        const before = snapshot.page?.next_before;
        if (!snapshot.page?.has_more || !before || visited.has(before)) return;
        visited.add(before);
        await load("older");
      }
    } finally {
      if (intent === navigation) seeking = false;
    }
  }

  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    refresh: () => {
      cancelNavigation();
      return load("latest");
    },
    loadOlder: () => {
      cancelNavigation();
      return load("older");
    },
    loadNewer: () => {
      cancelNavigation();
      return load("newer");
    },
    seek,
    async returnToLatest() {
      cancelNavigation();
      if (disposed) return false;
      const intent = navigation;
      seeking = true;
      try {
        await load("latest");
        return (
          !disposed &&
          intent === navigation &&
          snapshot.phase === "ready" &&
          !snapshot.hasNewer
        );
      } finally {
        if (intent === navigation) seeking = false;
      }
    },
    isNavigating: () => seeking,
    cancelNavigation,
    dispose() {
      disposed = true;
      cancelNavigation();
      current?.abort();
      current = undefined;
      listeners.clear();
    },
  };
}
