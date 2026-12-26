import { ApiError } from "../../../api/request";
import type { SteerReceipt } from "../../../pages/Chat/steerTimeline";
import type {
  ChatMessagePage,
  ChatUserMessage,
  Message,
} from "../../../api/types/chat";
import { navigationRowKey } from "../domain/navigation";
import { getTranscriptPosition } from "../domain/historyFragments";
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
  newerNeedsRelocate?: boolean;
  snapshotExhausted?: boolean;
  operation?: "older" | "newer" | "latest" | "anchor";
}

class InvalidHistoryContinuation extends Error {}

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
    after?: string;
    trimThrough?: string;
    prefixTurn?: string;
    navigation?: boolean;
    bytes?: number;
    records: readonly HistoryRecord[];
    metadata: Omit<ChatMessagePage, "messages">;
  };
  let pages: Page[] = [];
  // A tool-heavy turn can span many block-limited responses. Count a pure
  // prefix with its adjacent suffix, within the transcript page byte budget.
  const pageBytes = (item: Page) =>
    (item.bytes ??= new TextEncoder().encode(
      JSON.stringify(item.records.map((r) => r.message)),
    ).byteLength);
  function exceedsWindow() {
    if (pages.length <= 3) return false;
    let count = 1;
    let bytes = 0;
    let turns = 1;
    for (let i = 1; i < pages.length; i++) {
      const suffix = pages[i - 1];
      const prefix = pages[i];
      const turn = getTranscriptPosition(suffix.records[0]?.message)?.turn_id;
      const first = getTranscriptPosition(prefix.records[0]?.message)?.turn_id;
      // Forward reads carry one turn; five fit a normal page budget.
      const adjacent = prefix.after && suffix.after && turns < 5;
      if (
        turn &&
        first &&
        (turn === first || adjacent) &&
        prefix.records.every(
          (r) => getTranscriptPosition(r.message)?.turn_id === first,
        )
      ) {
        bytes = (bytes || pageBytes(suffix)) + pageBytes(prefix);
        if (bytes <= 2 * 1024 * 1024) {
          if (turn !== first) turns++;
          continue;
        }
      }
      turns = 1;
      bytes = 0;
      if (++count > 3) return true;
    }
    return false;
  }
  // Only cursors survive eviction; message bodies remain bounded to three pages.
  type Cursor = Pick<
    Page,
    "before" | "after" | "trimThrough" | "prefixTurn" | "navigation"
  >;
  const cursorOf = ({
    before,
    after,
    trimThrough,
    prefixTurn,
    navigation,
  }: Page): Cursor => ({
    before,
    after,
    trimThrough,
    prefixTurn,
    navigation,
  });
  let newer: Cursor[] = [];
  let older: Cursor[] = [];
  let anchored = false;
  let navigation = 0;
  let seeking = false;
  let paging = false;
  let pendingSeek: HistoryWindowSnapshot | undefined;
  let rollback: (() => void) | undefined;
  const publish = (next: HistoryWindowSnapshot) => {
    snapshot = next;
    if (pendingSeek) return;
    listeners.forEach((listener) => listener());
  };

  async function load(
    direction: "latest" | "older" | "newer" | "anchor",
    anchor?: string,
  ): Promise<void> {
    if (disposed) return;
    const replay =
      direction === "older" ? older[older.length - 1] : newer[newer.length - 1];
    const boundary = pages[0]?.records[pages[0].records.length - 1]?.message.id;
    const after =
      direction === "newer"
        ? replay
          ? replay.after
          : anchored &&
            !snapshot.snapshotExhausted &&
            source.readAfter &&
            typeof boundary === "string"
          ? boundary
          : undefined
        : direction === "older"
        ? replay?.after
        : undefined;
    const before =
      direction === "older"
        ? replay
          ? replay.before
          : snapshot.page?.next_before
        : direction === "newer"
        ? replay?.before
        : anchor;
    if ((direction === "older" || direction === "newer") && current) return;
    if (snapshot.newerNeedsRelocate && (direction === "newer" || after)) return;
    if (
      direction === "older" &&
      !replay &&
      (!snapshot.page?.has_more || !before)
    )
      return;
    if (direction === "newer" && !replay && !after) return;
    current?.abort();
    const controller = new AbortController();
    current = controller;
    paging = direction === "older" || direction === "newer";
    const requestKey = String(++sequence);
    const previous = snapshot;
    publish({
      ...snapshot,
      phase: "loading",
      operation: direction,
      error: undefined,
    });
    try {
      // Replay with the original block budget to preserve page boundaries.
      const batch = replay ? replay.navigation : !!pendingSeek;
      const watermark = previous.page?.snapshot;
      if (after && !watermark)
        throw new InvalidHistoryContinuation("Missing history snapshot");
      const response =
        after && source.readAfter && watermark
          ? await source.readAfter(
              capturedScope,
              controller.signal,
              after,
              watermark,
            )
          : await source.readPage(
              capturedScope,
              controller.signal,
              before ?? undefined,
              ...(batch ? [true] : []),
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
          throw new InvalidHistoryContinuation(
            "History snapshot changed; refresh before loading more",
          );
        }
        const next = page.next_before;
        if (after) {
          if (!messages.length) {
            if (replay || page.has_more)
              throw new InvalidHistoryContinuation("Missing adjacent history");
            publish({
              ...previous,
              phase: "ready",
              error: undefined,
              snapshotExhausted: true,
              canLoadNewer: false,
            });
            return;
          }
          if (messages.some((m) => m.id === after))
            throw new InvalidHistoryContinuation(
              "History boundary did not advance",
            );
        } else if (direction === "newer" && !pages[0].after) {
          // A re-read page must lead back to the retained window.
          if (!page.has_more || next !== pages[0].before)
            throw new InvalidHistoryContinuation(
              "History page no longer joins the current window",
            );
        } else if (
          !replay &&
          page.has_more &&
          (typeof next !== "string" ||
            !next.trim() ||
            next === before ||
            pages.some((item) => item.before === next) ||
            newer.some((cursor) => cursor.before === next))
        ) {
          throw new Error("History cursor did not advance");
        }
      }
      const inTurn = (message: Message, turn: string) =>
        getTranscriptPosition(message)?.turn_id === turn;
      const skip = replay?.trimThrough
        ? messages.findIndex((m) => m.id === replay.trimThrough) + 1
        : 0;
      const replayTurn = replay?.prefixTurn;
      const accepted = replayTurn
        ? messages.filter((m) => inTurn(m, replayTurn))
        : messages.slice(skip);
      if ((replay?.trimThrough && !skip) || (replay && !accepted.length))
        throw new InvalidHistoryContinuation("History prefix boundary changed");
      const records = readHistoryRecords(capturedScope, accepted, requestKey);
      let incoming: Page = {
        before: before ?? undefined,
        after,
        trimThrough: replay?.trimThrough,
        prefixTurn: replay?.prefixTurn,
        navigation: batch,
        records,
        metadata: page,
      };
      // Read a split following turn from its prefix, replaying suffixes on demand.
      const tail: Cursor[] = [];
      if (after && !replay) {
        // A legacy before page may also contain older turns outside this seam.
        const prefixTurn = getTranscriptPosition(messages[0])?.turn_id;
        const visited = new Set<string>();
        while (incoming.metadata.has_more) {
          const cursor = incoming.metadata.next_before;
          if (!cursor || visited.has(cursor))
            throw new InvalidHistoryContinuation(
              "Repeated continuation cursor",
            );
          visited.add(cursor);
          tail.push(cursorOf(incoming));
          const { messages: part, ...metadata } = await source.readPage(
            capturedScope,
            controller.signal,
            cursor,
          );
          if (disposed || current !== controller || controller.signal.aborted)
            return;
          if (
            metadata.snapshot !== page.snapshot ||
            metadata.migration_pending ||
            !part.length
          )
            throw new InvalidHistoryContinuation(
              "History continuation changed",
            );
          const start = part.findIndex((m) => m.id === after);
          const rest = prefixTurn
            ? part.filter((m) => inTurn(m, prefixTurn))
            : part.slice(start + 1);
          if (!rest.length) {
            tail.pop();
            break;
          }
          incoming = {
            before: cursor,
            trimThrough: !prefixTurn && start >= 0 ? after : undefined,
            prefixTurn,
            records: readHistoryRecords(
              capturedScope,
              rest,
              String(++sequence),
            ),
            metadata,
          };
          if (prefixTurn ? rest.length !== part.length : start >= 0) break;
        }
      }
      if (direction === "latest" || direction === "anchor") {
        pages = [incoming];
        newer = [];
        older = [];
        anchored = direction === "anchor";
      } else if (direction === "older") {
        if (replay) older.pop();
        pages = [...pages, incoming];
        while (exceedsWindow()) {
          const evicted = pages.shift()!;
          newer.push(cursorOf(evicted));
        }
      } else {
        pages = [incoming, ...pages];
        while (exceedsWindow()) {
          const evicted = pages.pop()!;
          older.push(cursorOf(evicted));
        }
        if (replay) newer.pop();
        else newer = tail;
      }
      const continued = direction === "older" || direction === "newer";
      const snapshotExhausted = continued && previous.snapshotExhausted;
      const newerNeedsRelocate = continued && previous.newerNeedsRelocate;
      publish({
        snapshotExhausted,
        newerNeedsRelocate,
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
        page: older.length
          ? { ...pages[pages.length - 1].metadata, has_more: true }
          : pages[pages.length - 1].metadata,
        hasNewer: anchored || newer.length > 0,
        canLoadNewer:
          !newerNeedsRelocate &&
          (newer.length > 0 ||
            Boolean(
              anchored &&
                !snapshotExhausted &&
                source.readAfter &&
                pages[0]?.records[pages[0].records.length - 1]?.message.id,
            )),
        phase: "ready",
      });
    } catch (error) {
      if (disposed || current !== controller || controller.signal.aborted)
        return;
      const needsRelocate =
        (direction === "newer" || !!after) &&
        (error instanceof InvalidHistoryContinuation ||
          (error instanceof ApiError && error.status === 409));
      publish({
        ...previous,
        phase: "error",
        operation: direction,
        error,
        ...(needsRelocate && {
          newerNeedsRelocate: true,
          canLoadNewer: false,
        }),
      });
    } finally {
      if (current === controller) current = undefined;
    }
  }

  function cancelNavigation(includePaging = false) {
    navigation += 1;
    if (!seeking && !(includePaging && paging && current)) return;
    seeking = false;
    current?.abort();
    current = undefined;
    if (rollback) {
      rollback();
      return;
    }
    if (!disposed && snapshot.phase === "loading")
      publish({ ...snapshot, phase: snapshot.page ? "ready" : "idle" });
  }

  async function seek(
    item: ChatUserMessage,
    nearby = false,
  ): Promise<string | undefined> {
    cancelNavigation();
    if (disposed || !item.anchor) return;
    const intent = navigation;
    seeking = true;
    // Keep partial tool fragments off screen until the user row is present.
    const original = snapshot;
    const retained = { pages, newer: [...newer], older: [...older], anchored };
    pendingSeek = { ...original, phase: "loading", error: undefined };
    rollback = () => {
      ({ pages, newer, older, anchored } = retained);
      pendingSeek = undefined;
      rollback = undefined;
      publish(original);
    };
    listeners.forEach((listener) => listener());
    let found = false;
    const visited = new Set<string>([item.anchor]);
    try {
      if (nearby && original.page?.has_more && !original.hasNewer)
        await load("older");
      else await load("anchor", item.anchor);
      while (!disposed && intent === navigation && snapshot.phase === "ready") {
        const key = navigationRowKey(
          {
            messageId: item.message_id,
            clientMessageId: item.client_message_id ?? undefined,
          },
          snapshot.records,
        );
        if (key) {
          found = true;
          return key;
        }
        const before = snapshot.page?.next_before;
        if (!snapshot.page?.has_more || !before || visited.has(before)) return;
        visited.add(before);
        await load("older");
      }
    } finally {
      if (intent === navigation) {
        seeking = false;
        if (!found) {
          ({ pages, newer, older, anchored } = retained);
          snapshot =
            snapshot.phase === "error"
              ? { ...original, phase: "error", error: snapshot.error }
              : original;
        }
        pendingSeek = undefined;
        rollback = undefined;
        publish(snapshot);
      }
    }
  }

  return {
    getSnapshot: () => pendingSeek ?? snapshot,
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
